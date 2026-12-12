"""Zweiter Faktor: Passkeys (WebAuthn) und Codes aus einer Authenticator-App (TOTP, RFC 6238).

Wofür: Bestätigung heikler Aktionen (v0.10: Updates auf Hosts auslösen, Faktoren verwalten). Grundlage für den Login
mit zweitem Faktor (v0.11).

- Faktoren gehören einem „Besitzer“: lokales Konto `u:<id>` oder Cloudflare-Access-Identität `a:<email>`.
- Den **ersten** Faktor einrichten geht nur mit einem Einrichtungscode aus dem Server-Log – eine übernommene Sitzung
  allein kann also keinen eigenen Faktor eintragen. Weitere hinzufügen oder entfernen nur mit einem vorhandenen.
- Eine Bestätigung (`confirm`) liefert eine Freigabe („grant“), die genau eine Aktion erlaubt und nach 2 min verfällt.
- Notfall (alle Geräte verloren): `python -m app.mfa reset <email|u:id>` im Container.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import logging
import secrets
import struct
import sys
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import quote

log = logging.getLogger("status.mfa")

TOTP_STEP = 30
TOTP_DIGITS = 6
TOTP_WINDOW = 1  # ± Schritte (Uhrabweichung)
CHALLENGE_TTL = 180  # Sekunden für Passkey-Abfrage bzw. TOTP-Einrichtung
GRANT_TTL = 120
REGISTER_TTL = 600  # so lange gilt die Bestätigung fürs Anlegen eines Passkeys (PIN am Schlüssel festlegen, neuer Versuch)
ENROLL_CODE_TTL = 900
ENROLL_CODE_TRIES = 10
FAIL_WINDOW = 900
FAIL_MAX = 5  # Fehlversuche je Besitzer im Fenster, danach gesperrt bis zum Ende des Fensters
MAX_FACTORS = 10
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

SCHEMA = """
CREATE TABLE IF NOT EXISTS mfa_factors (
    id INTEGER PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
    cred_id TEXT UNIQUE, public_key BLOB, sign_count INTEGER NOT NULL DEFAULT 0,
    secret TEXT, last_step INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, last_used REAL);
CREATE INDEX IF NOT EXISTS mfa_owner ON mfa_factors(owner);
"""


class MfaError(Exception):
    """Fehler mit Meldung für die Oberfläche."""


# ------------------------------------------------------------ TOTP
def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _b32(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def totp(secret: str, step: int) -> str:
    digest = hmac.new(_b32(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[off : off + 4])[0] & 0x7FFFFFFF) % 10**TOTP_DIGITS
    return str(code).zfill(TOTP_DIGITS)


def totp_match(secret: str, code: str, last_step: int, at: float | None = None) -> int | None:
    """Zeitschritt des passenden Codes oder None. Ein Code gilt nur einmal (Schritt muss neuer sein als last_step)."""
    code = (code or "").strip().replace(" ", "")
    if not (len(code) == TOTP_DIGITS and code.isdigit()):
        return None
    now_step = int((time.time() if at is None else at) // TOTP_STEP)
    for step in range(now_step - TOTP_WINDOW, now_step + TOTP_WINDOW + 1):
        if step > last_step and hmac.compare_digest(totp(secret, step), code):
            return step
    return None


def otpauth_uri(secret: str, account: str, issuer: str) -> str:
    label = quote(f"{issuer}:{account}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_STEP}"


def qr_svg(text: str) -> str:
    import segno

    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=5, border=2, dark="#000", light="#fff", xmldecl=False, svgns=True)
    return buf.getvalue().decode()


# ------------------------------------------------------------ Hilfen
def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def rp_from(origin: str) -> str:
    """RP-ID (Domain) aus der Herkunft, z. B. https://status.example.org:8443 → status.example.org."""
    host = origin.split("://", 1)[-1].split("/", 1)[0]
    return host.rsplit(":", 1)[0] if not host.endswith("]") else host


def passkeys_possible(origin: str) -> bool:
    """WebAuthn gibt es nur in sicherem Kontext: HTTPS oder localhost."""
    rp = rp_from(origin)
    return origin.startswith("https://") or rp in ("localhost", "127.0.0.1") or rp.endswith(".localhost")


@dataclass
class _Pending:
    purpose: str  # "confirm" | "register" | "totp"
    expires: float
    challenge: bytes = b""
    origin: str = ""
    secret: str = ""
    approved: str = ""  # totp: womit die Einrichtung vorab bestätigt wurde ("code" | "totp" | "passkey")


@dataclass
class _Grant:
    owner: str
    how: str  # "passkey" | "totp" | "code"
    expires: float
    register_only: bool = False  # gilt nur noch zum Anlegen eines Passkeys


@dataclass
class Mfa:
    """Faktoren in der SQLite-Datenbank des Stores, Abfragen und Freigaben im Speicher (ein Prozess)."""

    store: object
    site: str = "QuietBoard"
    _pending: dict = field(default_factory=dict)  # (owner, purpose) -> _Pending
    _grants: dict = field(default_factory=dict)  # grant -> _Grant
    _codes: dict = field(default_factory=dict)  # owner -> [code, expires, tries, logged]
    _fails: dict = field(default_factory=dict)  # owner -> [zeitpunkte]
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self):
        with self.store._lock:
            self.store._db.executescript(SCHEMA)

    # ---------------------------------------------------------- Faktoren
    def factors(self, owner: str) -> list[dict]:
        rows = self.store._q("SELECT id, kind, name, created, last_used FROM mfa_factors WHERE owner=? ORDER BY created", (owner,))
        return [dict(r) for r in rows]

    def has_factor(self, owner: str) -> bool:
        return bool(self.store._q("SELECT 1 FROM mfa_factors WHERE owner=? LIMIT 1", (owner,)))

    def _add(self, owner: str, kind: str, name: str, **cols) -> dict:
        if len(self.factors(owner)) >= MAX_FACTORS:
            raise MfaError(f"Höchstens {MAX_FACTORS} Faktoren")
        name = (name or "").strip()[:60] or ("Passkey" if kind == "passkey" else "Authenticator-App")
        keys = ["owner", "kind", "name", "created", *cols]
        vals = [owner, kind, name, time.time(), *cols.values()]
        fid = self.store._x(f"INSERT INTO mfa_factors ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})", tuple(vals))
        return {"id": fid, "kind": kind, "name": name}

    def remove(self, owner: str, fid: int) -> dict | None:
        rows = self.store._q("SELECT id, kind, name FROM mfa_factors WHERE id=? AND owner=?", (fid, owner))
        if not rows:
            return None
        self.store._n("DELETE FROM mfa_factors WHERE id=? AND owner=?", (fid, owner))
        return dict(rows[0])

    def reset(self, owner: str) -> int:
        return self.store._n("DELETE FROM mfa_factors WHERE owner=?", (owner,))

    # ---------------------------------------------------------- Sperre bei Fehlversuchen
    def _check_locked(self, owner: str) -> None:
        t = time.time()
        fails = [x for x in self._fails.get(owner, []) if t - x < FAIL_WINDOW]
        self._fails[owner] = fails
        if len(fails) >= FAIL_MAX:
            raise MfaError(f"Zu viele Fehlversuche – in {int((FAIL_WINDOW - (t - fails[0])) // 60) + 1} min erneut versuchen")

    def _fail(self, owner: str, msg: str) -> MfaError:
        self._fails.setdefault(owner, []).append(time.time())
        log.warning("Zweiter Faktor: Bestätigung fehlgeschlagen für %s (%s)", owner, msg)
        return MfaError(msg)

    # ---------------------------------------------------------- Einrichtungscode (erster Faktor)
    def enroll_code(self, owner: str, label: str) -> bool:
        """Code ins Log schreiben (höchstens einmal je Minute). False, wenn der Besitzer schon einen Faktor hat."""
        if self.has_factor(owner):
            return False
        t = time.time()
        with self._lock:
            c = self._codes.get(owner)
            if not c or c[1] < t or c[2] >= ENROLL_CODE_TRIES:
                raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
                c = self._codes[owner] = [f"{raw[:4]}-{raw[4:]}", t + ENROLL_CODE_TTL, 0, 0.0]
            if t - c[3] >= 60:
                c[3] = t
                log.warning(
                    "Einrichtungscode für den zweiten Faktor (%s): %s – gültig %d min, in der App unter System → Sicherheit eingeben",
                    label,
                    c[0],
                    ENROLL_CODE_TTL // 60,
                )
        return True

    # ---------------------------------------------------------- Passkey registrieren
    def register_options(self, owner: str, origin: str, user_name: str, display: str = "", grant: str = "") -> dict:
        """Mit grant wird die Bestätigung gegen eine getauscht, die nur noch fürs Anlegen gilt, dafür 10 min und bis es
        klappt (`grant` in der Antwort): Bricht man am Gerät ab, muss man nicht von vorn bestätigen."""
        import webauthn
        from webauthn.helpers import structs

        if not passkeys_possible(origin):
            raise MfaError("Passkeys gehen nur über HTTPS – stattdessen die Authenticator-App nutzen")
        ticket = self._register_ticket(grant, owner) if grant else ""
        existing = self.store._q("SELECT cred_id FROM mfa_factors WHERE owner=? AND kind='passkey'", (owner,))
        opts = webauthn.generate_registration_options(
            rp_id=rp_from(origin),
            rp_name=self.site,
            user_id=hashlib.sha256(owner.encode()).digest()[:16],
            user_name=user_name,
            user_display_name=display or user_name,
            authenticator_selection=structs.AuthenticatorSelectionCriteria(
                resident_key=structs.ResidentKeyRequirement.PREFERRED,
                user_verification=structs.UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=[structs.PublicKeyCredentialDescriptor(id=unb64u(r["cred_id"])) for r in existing],
            timeout=CHALLENGE_TTL * 1000,
        )
        self._pending[(owner, "register")] = _Pending("register", time.time() + CHALLENGE_TTL, opts.challenge, origin)
        out = json.loads(webauthn.options_to_json(opts))
        return {**out, "grant": ticket} if ticket else out

    def register_finish(self, owner: str, credential: dict, name: str, grant: str) -> dict:
        import webauthn

        first = not self.has_factor(owner)
        with self._lock:
            g = self._grants.get(grant or "")
        if not (g and g.register_only):  # gewöhnliche Freigabe: gilt für genau einen Versuch
            self._use_grant(grant, owner, allow_code=first)
        else:
            self._check_grant(g, owner, allow_code=first)
        p = self._pending.pop((owner, "register"), None)
        if not p or p.expires < time.time():
            raise MfaError("Anfrage abgelaufen – bitte erneut versuchen")
        try:
            v = webauthn.verify_registration_response(
                credential=credential,
                expected_challenge=p.challenge,
                expected_rp_id=rp_from(p.origin),
                expected_origin=p.origin,
                require_user_verification=True,
            )
        except Exception as exc:
            raise MfaError(f"Passkey nicht angenommen: {exc}") from None
        if g and g.register_only:  # erst jetzt verbraucht, und nur einmal
            self._use_grant(grant, owner, allow_code=first, register=True)
        return self._add(owner, "passkey", name, cred_id=b64u(v.credential_id), public_key=v.credential_public_key, sign_count=v.sign_count)

    # ---------------------------------------------------------- TOTP einrichten
    def totp_begin(self, owner: str, account: str, grant: str = "") -> dict:
        """Mit grant gilt die Einrichtung als bestätigt: So kommt der Einrichtungscode vor dem QR-Code dran, und der
        6-stellige Code läuft nicht ab, während man im Server-Log sucht."""
        approved = self._use_grant(grant, owner, allow_code=not self.has_factor(owner)) if grant else ""
        secret = new_totp_secret()
        self._pending[(owner, "totp")] = _Pending("totp", time.time() + CHALLENGE_TTL * 3, secret=secret, approved=approved)
        uri = otpauth_uri(secret, account, self.site)
        return {"secret": secret, "uri": uri, "qr": qr_svg(uri)}

    def totp_finish(self, owner: str, code: str, name: str, grant: str) -> dict:
        p = self._pending.get((owner, "totp"))
        if not p or p.expires < time.time():
            raise MfaError("Einrichtung abgelaufen – bitte neu beginnen")
        if not p.approved:
            self._use_grant(grant, owner, allow_code=not self.has_factor(owner))
        elif p.approved == "code" and self.has_factor(owner):  # inzwischen gibt es einen Faktor
            raise MfaError("Mit dem Einrichtungscode lässt sich nur der erste Faktor einrichten")
        step = totp_match(p.secret, code, 0)
        if step is None:
            raise MfaError("Code passt nicht – Uhrzeit des Telefons prüfen und den aktuellen Code eingeben")
        self._pending.pop((owner, "totp"), None)
        return self._add(owner, "totp", name, secret=p.secret, last_step=step)

    # ---------------------------------------------------------- Bestätigen → Freigabe
    def challenge(self, owner: str, origin: str) -> dict:
        """Was zur Bestätigung möglich ist. Für Passkeys mit den Optionen für navigator.credentials.get()."""
        import webauthn
        from webauthn.helpers import structs

        rows = self.store._q("SELECT kind, name, cred_id FROM mfa_factors WHERE owner=? ORDER BY created", (owner,))
        creds = [r["cred_id"] for r in rows if r["kind"] == "passkey"]
        out = {"factors": bool(rows), "totp": any(r["kind"] == "totp" for r in rows), "passkey": None}
        out["passkey_names"] = [r["name"] for r in rows if r["kind"] == "passkey"]  # damit klar ist, welcher gemeint ist
        if creds and passkeys_possible(origin):
            opts = webauthn.generate_authentication_options(
                rp_id=rp_from(origin),
                allow_credentials=[structs.PublicKeyCredentialDescriptor(id=unb64u(c)) for c in creds],
                user_verification=structs.UserVerificationRequirement.REQUIRED,
                timeout=CHALLENGE_TTL * 1000,
            )
            self._pending[(owner, "confirm")] = _Pending("confirm", time.time() + CHALLENGE_TTL, opts.challenge, origin)
            out["passkey"] = json.loads(webauthn.options_to_json(opts))
        return out

    def confirm(self, owner: str, *, passkey: dict | None = None, totp_code: str | None = None, code: str | None = None) -> dict:
        """Prüft genau eine Antwort und gibt eine Freigabe zurück: {"grant", "how"}."""
        self._check_locked(owner)
        if passkey:
            how = self._confirm_passkey(owner, passkey)
        elif totp_code:
            how = self._confirm_totp(owner, totp_code)
        elif code:
            how = self._confirm_code(owner, code)
        else:
            raise MfaError("Bestätigung fehlt")
        g = secrets.token_urlsafe(24)
        t = time.time()
        with self._lock:
            for k in [k for k, v in self._grants.items() if v.expires < t]:
                self._grants.pop(k)
            self._grants[g] = _Grant(owner, how, t + GRANT_TTL)
        self._fails.pop(owner, None)
        return {"grant": g, "how": how}

    def _confirm_passkey(self, owner: str, cred: dict) -> str:
        import webauthn

        p = self._pending.pop((owner, "confirm"), None)
        if not p or p.expires < time.time():
            raise MfaError("Anfrage abgelaufen – bitte erneut versuchen")
        cid = str(cred.get("id") or cred.get("rawId") or "")
        rows = self.store._q(
            "SELECT id, public_key, sign_count FROM mfa_factors WHERE owner=? AND kind='passkey' AND cred_id=?", (owner, cid)
        )
        if not rows:
            raise self._fail(owner, "Unbekannter Passkey")
        r = rows[0]
        try:
            v = webauthn.verify_authentication_response(
                credential=cred,
                expected_challenge=p.challenge,
                expected_rp_id=rp_from(p.origin),
                expected_origin=p.origin,
                credential_public_key=r["public_key"],
                credential_current_sign_count=r["sign_count"],
                require_user_verification=True,
            )
        except Exception as exc:
            raise self._fail(owner, f"Passkey nicht bestätigt: {exc}") from None
        self.store._n("UPDATE mfa_factors SET sign_count=?, last_used=? WHERE id=?", (v.new_sign_count, time.time(), r["id"]))
        return "passkey"

    def _confirm_totp(self, owner: str, code: str) -> str:
        rows = self.store._q("SELECT id, secret, last_step FROM mfa_factors WHERE owner=? AND kind='totp'", (owner,))
        for r in rows:
            step = totp_match(r["secret"], code, r["last_step"])
            if step is not None:
                # Nur übernehmen, wenn niemand denselben Code inzwischen genutzt hat (zwei Anfragen gleichzeitig)
                if self.store._n(
                    "UPDATE mfa_factors SET last_step=?, last_used=? WHERE id=? AND last_step<?", (step, time.time(), r["id"], step)
                ):
                    return "totp"
        raise self._fail(owner, "Code falsch oder schon benutzt" if rows else "Keine Authenticator-App eingerichtet")

    def _confirm_code(self, owner: str, code: str) -> str:
        if self.has_factor(owner):
            raise MfaError("Es gibt schon einen Faktor – mit ihm bestätigen")
        with self._lock:
            c = self._codes.get(owner)
            if not c or c[1] < time.time() or c[2] >= ENROLL_CODE_TRIES:
                raise MfaError("Kein gültiger Einrichtungscode – neuen anfordern (steht dann im Server-Log)")
            c[2] += 1
            ok = hmac.compare_digest(c[0], (code or "").strip().upper())
            if ok:
                self._codes.pop(owner, None)
        if not ok:
            raise self._fail(owner, "Einrichtungscode falsch")
        return "code"

    @staticmethod
    def _check_grant(g: _Grant | None, owner: str, *, allow_code: bool = False) -> _Grant:
        if not g or g.owner != owner or g.expires < time.time():
            raise MfaError("Bestätigung fehlt oder abgelaufen – bitte erneut bestätigen")
        if g.how == "code" and not allow_code:
            raise MfaError("Mit dem Einrichtungscode lässt sich nur der erste Faktor einrichten")
        return g

    def _use_grant(self, grant: str, owner: str, *, allow_code: bool = False, register: bool = False) -> str:
        with self._lock:
            g = self._grants.pop(grant or "", None)
        if g and g.register_only and not register:  # für nichts anderes als das Anlegen eines Passkeys
            g = None
        return self._check_grant(g, owner, allow_code=allow_code).how

    def _register_ticket(self, grant: str, owner: str) -> str:
        first = not self.has_factor(owner)
        with self._lock:
            g = self._grants.get(grant)
        if g and g.register_only:  # neuer Versuch mit derselben Bestätigung
            self._check_grant(g, owner, allow_code=first)
            return grant
        how = self._use_grant(grant, owner, allow_code=first)
        ticket = secrets.token_urlsafe(24)
        with self._lock:
            self._grants[ticket] = _Grant(owner, how, time.time() + REGISTER_TTL, register_only=True)
        return ticket

    def use_grant(self, grant: str, owner: str) -> str:
        """Freigabe für eine heikle Aktion einlösen (nur mit echtem Faktor, nicht mit dem Einrichtungscode)."""
        return self._use_grant(grant, owner)


# ------------------------------------------------------------ Notfall-Befehl
def _main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "reset":
        print("Aufruf: python -m app.mfa reset <email | u:<konto-id>>", file=sys.stderr)
        return 2
    import os
    from pathlib import Path

    from app import auth

    who = argv[1].strip()
    store = auth.Store(Path(os.environ.get("DATA_DIR", "/data")) / "quietboard.db")
    m = Mfa(store)
    owners = [who] if who.startswith(("u:", "a:")) else []
    if not owners:
        email = who.lower()
        owners.append(f"a:{email}")
        rows = store._q("SELECT id FROM users WHERE email=?", (email,))
        owners += [f"u:{r['id']}" for r in rows]
    n = sum(m.reset(o) for o in owners)
    print(f"{n} Faktor(en) entfernt für {', '.join(owners)}. Neu einrichten: System → Sicherheit (Code steht dann im Log).")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(_main(sys.argv[1:]))
