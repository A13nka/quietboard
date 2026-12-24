"""Lokale Konten: Benutzer, Sitzungen, Einrichtungscode, Einstellungen (SQLite in /data/quietboard.db).

- Erster Start ohne Benutzer: Einrichtungscode im Log (docker compose logs status). Wer ihn kennt, legt den Admin an.
- Passwörter: scrypt (hashlib, ohne Zusatzpakete). Sitzungen: zufälliges Token im Cookie, in der DB nur als SHA-256.
- Rollen: admin (alles), viewer (nur lesen, eigenes Passwort, eigene Push-Geräte).
- API-Tokens für eigene Skripte (`qb_…`): gehören einem Benutzer, haben dessen Rolle, in der DB nur als SHA-256.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

log = logging.getLogger("status.auth")

ROLES = ("admin", "viewer")
SESSION_DAYS = 30
MIN_PASSWORD = 10
MAX_PASSWORD = 1024
INVITE_DAYS = 7  # scrypt über riesige Eingaben wäre eine billige Last für Angreifer
FAIL_WINDOW = 900  # Sekunden
FAIL_PER_CLIENT = 10  # Fehlversuche je Adresse+Konto bzw. je Adresse im Fenster
FAIL_PER_ACCOUNT = 20  # Fehlversuche je Konto im Fenster, unabhängig von der Adresse – danach nur noch gebremst
ACCOUNT_SLOW_SECONDS = 30  # gebremstes Konto: höchstens ein Versuch je 30 s (keine Dauersperre von außen)
FAIL_KEYS_MAX = 5000  # Obergrenze der gemerkten Schlüssel (Speicher)
SETUP_CODE_TRIES = 20  # danach neuer Einrichtungscode
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # ohne 0/O, 1/I/L


class AuthError(Exception):
    """Fehler mit Meldung für die Oberfläche."""


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, dklen=32, maxmem=64 * 1024 * 1024, **_SCRYPT)
    return "scrypt${n}${r}${p}${s}${h}".format(**_SCRYPT, s=base64.b64encode(salt).decode(), h=base64.b64encode(dk).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32, maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(dk, base64.b64decode(digest))
    except Exception:
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


_DUMMY_HASH: str | None = None


def dummy_hash() -> str:
    """Einmal berechneter Hash für unbekannte Konten (gleiche Laufzeit wie ein echtes Konto, ohne Mehrarbeit)."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    return _DUMMY_HASH


def check_password_rules(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise AuthError(f"Passwort zu kurz (mindestens {MIN_PASSWORD} Zeichen)")
    if len(password) > MAX_PASSWORD:
        raise AuthError(f"Passwort zu lang (höchstens {MAX_PASSWORD} Zeichen)")


def normalize_email(email: str) -> str:
    email = (email if isinstance(email, str) else "").strip().lower()
    if "@" not in email or email.startswith("@") or email.endswith("@") or len(email) > 254:
        raise AuthError("Ungültige E-Mail-Adresse")
    return email


class Store:
    """Kleine SQLite-Ablage. Ein Prozess, wenige Schreibzugriffe – eine Verbindung mit Lock reicht."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL, pw_hash TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created REAL NOT NULL, expires REAL NOT NULL, ua TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS api_tokens (
                    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL,
                    hint TEXT NOT NULL, created REAL NOT NULL, last_used REAL);
                CREATE TABLE IF NOT EXISTS host_tokens (
                    host TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, hint TEXT NOT NULL,
                    created REAL NOT NULL, last_used REAL);
                CREATE TABLE IF NOT EXISTS installer_tokens (
                    token_hash TEXT PRIMARY KEY, created REAL NOT NULL, expires REAL NOT NULL, created_by TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS invites (
                    id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL DEFAULT '', role TEXT NOT NULL,
                    token_hash TEXT UNIQUE NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, created_by TEXT NOT NULL DEFAULT '');
                """
            )
            cols = {r["name"] for r in self._db.execute("PRAGMA table_info(users)").fetchall()}
            if "last_login" not in cols:  # ab v0.9.6
                self._db.execute("ALTER TABLE users ADD COLUMN last_login REAL")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        self.setup_code: str | None = None
        self._setup_logged = float("-inf")
        self._setup_tries = 0
        self._failures: dict[str, list[float]] = {}
        self._acct_last: dict[str, float] = {}
        self._fail_lock = threading.Lock()

    # ------------------------------------------------------------ Hilfen
    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            cur = self._db.execute(sql, args)
            return cur.lastrowid or cur.rowcount

    def _n(self, sql: str, args: tuple = ()) -> int:
        """Anzahl geänderter Zeilen (UPDATE/DELETE). _x gibt bei UPDATE die ID des letzten INSERT zurück."""
        with self._lock:
            return self._db.execute(sql, args).rowcount

    # ------------------------------------------------------------ Einrichtung
    def has_users(self) -> bool:
        return bool(self._q("SELECT 1 FROM users LIMIT 1"))

    def ensure_setup_code(self) -> str | None:
        """Erzeugt bei Bedarf einen Einrichtungscode und schreibt ihn ins Log. None, wenn schon Benutzer existieren."""
        if self.has_users():
            self.setup_code = None
            return None
        new = not self.setup_code
        if new:
            raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
            self.setup_code = f"{raw[:4]}-{raw[4:]}"
        # Höchstens einmal pro Minute ins Log (neuer Code: immer): GET /setup ist ohne Anmeldung erreichbar und
        # dürfte das Log sonst beliebig fluten (Review 3a-N2)
        if new or time.monotonic() - self._setup_logged >= 60:
            self._setup_logged = time.monotonic()
            log.warning("Einrichtungscode: %s  – im Browser eingeben, um das Admin-Konto anzulegen", self.setup_code)
        return self.setup_code

    def complete_setup(self, code: str, email: str, password: str, name: str = "") -> dict:
        if self.has_users():
            raise AuthError("Bereits eingerichtet – bitte anmelden")
        given = (code if isinstance(code, str) else "")[:20].strip().upper().replace(" ", "")
        if len(given) == 8:
            given = f"{given[:4]}-{given[4:]}"
        if not (self.setup_code and hmac.compare_digest(given.encode(), self.setup_code.encode())):
            self._setup_tries += 1
            if self._setup_tries >= SETUP_CODE_TRIES:  # Raten zwecklos machen: neuer Code ins Log
                self._setup_tries, self.setup_code = 0, None
                self.ensure_setup_code()
            raise AuthError("Einrichtungscode falsch – er steht im Log: docker compose logs status")
        user = self.create_user(email, password, "admin", name)
        self.touch_login(user["id"])
        self.setup_code = None
        log.info("Einrichtung abgeschlossen: Admin %s angelegt", user["email"])
        return user

    # ------------------------------------------------------------ Benutzer
    def create_user(self, email: str, password: str, role: str, name: str = "") -> dict:
        email = normalize_email(email)
        check_password_rules(password)
        if role not in ROLES:
            raise AuthError("Unbekannte Rolle")
        if self._q("SELECT 1 FROM users WHERE email=?", (email,)):
            raise AuthError("E-Mail-Adresse ist schon vergeben")
        uid = self._x(
            "INSERT INTO users(email, name, role, pw_hash, created) VALUES (?,?,?,?,?)",
            (email, name.strip()[:80], role, hash_password(password), time.time()),
        )
        return self.get_user(uid)

    def get_user(self, uid: int) -> dict | None:
        rows = self._q("SELECT id, email, name, role, created, last_login FROM users WHERE id=?", (uid,))
        return dict(rows[0]) if rows else None

    def list_users(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT id, email, name, role, created, last_login FROM users ORDER BY email")]

    def set_name(self, uid: int, name: str) -> dict:
        if not isinstance(name, str) or len(name.strip()) > 80:
            raise AuthError("Name: höchstens 80 Zeichen")
        self._x("UPDATE users SET name=? WHERE id=?", (name.strip(), uid))
        return self.get_user(uid)

    def touch_login(self, uid: int) -> None:
        self._x("UPDATE users SET last_login=? WHERE id=?", (time.time(), uid))

    # ------------------------------------------------------------ Einladungen
    # Link mit Token (nur der Hash liegt hier), einmal gültig; das Konto entsteht erst, wenn der Eingeladene sein
    # Passwort setzt. Eine neue Einladung an dieselbe Adresse ersetzt die alte.
    def create_invite(self, email: str, role: str, name: str = "", created_by: str = "", days: int = INVITE_DAYS) -> tuple[str, float]:
        email = normalize_email(email)
        if role not in ROLES:
            raise AuthError("Unbekannte Rolle")
        if self._q("SELECT 1 FROM users WHERE email=?", (email,)):
            raise AuthError("E-Mail-Adresse ist schon vergeben")
        token = secrets.token_urlsafe(32)
        now = time.time()
        self._x("DELETE FROM invites WHERE email=? OR expires < ?", (email, now))
        self._x(
            "INSERT INTO invites(email, name, role, token_hash, created, expires, created_by) VALUES (?,?,?,?,?,?,?)",
            (email, (name or "").strip()[:80], role, _token_hash(token), now, now + days * 86400, created_by[:120]),
        )
        return token, now + days * 86400

    def list_invites(self) -> list[dict]:
        self._x("DELETE FROM invites WHERE expires < ?", (time.time(),))
        return [dict(r) for r in self._q("SELECT id, email, name, role, created, expires, created_by FROM invites ORDER BY created")]

    def delete_invite(self, invite_id: int) -> bool:
        return self._x("DELETE FROM invites WHERE id=?", (invite_id,)) > 0

    def invite_info(self, token: str | None) -> dict | None:
        if not isinstance(token, str) or not 20 <= len(token) <= 100:
            return None
        rows = self._q(
            "SELECT id, email, name, role, expires FROM invites WHERE token_hash=? AND expires >= ?", (_token_hash(token), time.time())
        )
        return dict(rows[0]) if rows else None

    def accept_invite(self, token: str | None, password: str, name: str | None = None) -> dict:
        inv = self.invite_info(token)
        if not inv:
            raise AuthError("Einladung ungültig oder abgelaufen – bitte neu einladen lassen")
        user = self.create_user(inv["email"], password, inv["role"], name if isinstance(name, str) and name.strip() else inv["name"])
        self._x("DELETE FROM invites WHERE id=?", (inv["id"],))
        self.touch_login(user["id"])
        log.info("Einladung angenommen: %s (%s)", user["email"], user["role"])
        return self.get_user(user["id"])

    def delete_user(self, uid: int, acting_uid: int) -> None:
        user = self.get_user(uid)
        if not user:
            raise AuthError("Benutzer nicht gefunden")
        if uid == acting_uid:
            raise AuthError("Eigenes Konto kann nicht gelöscht werden")
        if user["role"] == "admin" and self._q("SELECT COUNT(*) c FROM users WHERE role='admin'")[0]["c"] <= 1:
            raise AuthError("Der letzte Admin kann nicht gelöscht werden")
        self._x("DELETE FROM sessions WHERE user_id=?", (uid,))
        self._x("DELETE FROM api_tokens WHERE user_id=?", (uid,))
        self._x("DELETE FROM users WHERE id=?", (uid,))

    def set_role(self, uid: int, role: str, acting_uid: int) -> dict:
        if role not in ROLES:
            raise AuthError("Unbekannte Rolle")
        user = self.get_user(uid)
        if not user:
            raise AuthError("Benutzer nicht gefunden")
        if uid == acting_uid and role != "admin":
            raise AuthError("Eigene Admin-Rechte können nicht entzogen werden")
        if user["role"] == "admin" and role != "admin" and self._q("SELECT COUNT(*) c FROM users WHERE role='admin'")[0]["c"] <= 1:
            raise AuthError("Der letzte Admin kann nicht herabgestuft werden")
        self._x("UPDATE users SET role=? WHERE id=?", (role, uid))
        return self.get_user(uid)

    def change_password(self, uid: int, old: str, new: str, keep_session: str | None = None, revoke_tokens: bool = False) -> int:
        """Eigenes Passwort ändern. Alle anderen Sitzungen enden (die aktuelle bleibt); auf Wunsch auch alle API-Tokens
        des Kontos. Rückgabe: Anzahl widerrufener API-Tokens."""
        rows = self._q("SELECT pw_hash FROM users WHERE id=?", (uid,))
        if not isinstance(old, str) or len(old) > MAX_PASSWORD or not rows or not verify_password(old, rows[0]["pw_hash"]):
            raise AuthError("Bisheriges Passwort falsch")
        check_password_rules(new)
        self._x("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(new), uid))
        keep = _token_hash(keep_session) if keep_session else ""
        self._x("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (uid, keep))
        return self.revoke_api_tokens(uid) if revoke_tokens else 0

    def check_own_password(self, uid: int, password: str) -> bool:
        """Passwort des Kontos prüfen, ohne anzumelden (z. B. Einrichtungsassistent: gleicher Login für die Motoren)."""
        rows = self._q("SELECT pw_hash FROM users WHERE id=?", (uid,))
        return isinstance(password, str) and len(password) <= MAX_PASSWORD and bool(rows) and verify_password(password, rows[0]["pw_hash"])

    def set_password(self, uid: int, new: str, revoke_tokens: bool = False) -> int:
        """Admin setzt ein Passwort zurück (oder CLI). Alle Sitzungen enden, auf Wunsch auch alle API-Tokens.
        Rückgabe: Anzahl widerrufener API-Tokens."""
        check_password_rules(new)
        self._x("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(new), uid))
        self._x("DELETE FROM sessions WHERE user_id=?", (uid,))
        return self.revoke_api_tokens(uid) if revoke_tokens else 0

    def revoke_api_tokens(self, uid: int) -> int:
        """Alle API-Tokens eines Kontos widerrufen (z. B. nach einer Passwortänderung wegen Verdacht)."""
        n = len(self._q("SELECT id FROM api_tokens WHERE user_id=?", (uid,)))
        self._x("DELETE FROM api_tokens WHERE user_id=?", (uid,))
        return n

    # ------------------------------------------------------------ Anmeldung
    def _count(self, key: str, now: float) -> int:
        """Fehlversuche im Fenster. Legt nichts an (nur echte Fehlversuche werden gemerkt)."""
        recent = [t for t in self._failures.get(key, ()) if now - t < FAIL_WINDOW]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return len(recent)

    def _note_failure(self, keys: tuple[str, ...], now: float) -> None:
        room = max(0, FAIL_KEYS_MAX - len(keys))
        if len(self._failures) > room:  # abgelaufene wegräumen, notfalls die ältesten
            for k in [k for k, ts in self._failures.items() if not ts or now - ts[-1] >= FAIL_WINDOW]:
                del self._failures[k]
            while len(self._failures) > room:
                del self._failures[min(self._failures, key=lambda k: self._failures[k][-1])]
        for k in keys:
            self._failures.setdefault(k, []).append(now)

    def login(self, email: str, password: str, client: str = "") -> dict:
        email = (email if isinstance(email, str) else "").strip().lower()
        password = password if isinstance(password, str) else ""
        if len(email) > 254 or len(password) > MAX_PASSWORD:
            raise AuthError("E-Mail oder Passwort falsch")
        keys = (f"c|{client}|{email}", f"c|{client}", f"a|{email}")
        now = time.time()
        with self._fail_lock:
            limited = self._count(keys[0], now) >= FAIL_PER_CLIENT or self._count(keys[1], now) >= FAIL_PER_CLIENT
            # Viele Fehlversuche auf ein Konto von verschiedenen Adressen: nicht sperren (sonst könnte jeder von außen
            # das Konto dauerhaft blockieren), sondern bremsen – ein Versuch je ACCOUNT_SLOW_SECONDS für alle.
            slowed = False
            if not limited and self._count(keys[2], now) >= FAIL_PER_ACCOUNT:
                last = self._acct_last.get(email, 0.0)
                slowed = now - last < ACCOUNT_SLOW_SECONDS
                if not slowed:
                    self._acct_last[email] = now
        if limited:
            raise AuthError("Zu viele Fehlversuche – in 15 Minuten erneut versuchen")
        if slowed:
            raise AuthError("Viele Fehlversuche auf dieses Konto – bitte 30 Sekunden warten")
        rows = self._q("SELECT id, pw_hash FROM users WHERE email=?", (email,))
        # Unbekanntes Konto: gleich teure Prüfung gegen einen festen Hash (keine Rückschlüsse über die Laufzeit)
        ok = verify_password(password, rows[0]["pw_hash"] if rows else dummy_hash()) and bool(rows)
        if not ok:
            with self._fail_lock:
                self._note_failure(keys, now)
            raise AuthError("E-Mail oder Passwort falsch")
        with self._fail_lock:
            self._failures.pop(keys[0], None)
        self.touch_login(rows[0]["id"])
        return self.get_user(rows[0]["id"])

    def create_session(self, uid: int, ua: str = "") -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        self._x(
            "INSERT INTO sessions(token_hash, user_id, created, expires, ua) VALUES (?,?,?,?,?)",
            (_token_hash(token), uid, now, now + SESSION_DAYS * 86400, ua[:120]),
        )
        self._x("DELETE FROM sessions WHERE expires < ?", (now,))
        return token

    def session_user(self, token: str | None) -> dict | None:
        if not token:
            return None
        rows = self._q(
            "SELECT u.id, u.email, u.name, u.role FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash=? AND s.expires > ?",
            (_token_hash(token), time.time()),
        )
        return dict(rows[0]) if rows else None

    def end_session(self, token: str | None) -> None:
        if token:
            self._x("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))

    # ------------------------------------------------------------ API-Tokens
    def create_api_token(self, uid: int, name: str) -> tuple[str, dict]:
        name = (name or "").strip()[:60]
        if not name:
            raise AuthError("Bitte einen Namen angeben, z. B. „Backup-Skript nas“")
        if len(self._q("SELECT id FROM api_tokens WHERE user_id=?", (uid,))) >= 20:
            raise AuthError("Höchstens 20 Tokens pro Benutzer")
        token = "qb_" + secrets.token_urlsafe(32)
        tid = self._x(
            "INSERT INTO api_tokens(user_id, name, token_hash, hint, created) VALUES (?,?,?,?,?)",
            (uid, name, _token_hash(token), token[:7] + "…" + token[-4:], time.time()),
        )
        return token, self.list_api_tokens(uid, tid=tid)[0]

    def list_api_tokens(self, uid: int | None = None, tid: int | None = None) -> list[dict]:
        sql = "SELECT t.id, t.name, t.hint, t.created, t.last_used, u.email FROM api_tokens t JOIN users u ON u.id = t.user_id"
        cond, args = [], []
        if uid is not None:
            cond.append("t.user_id=?")
            args.append(uid)
        if tid is not None:
            cond.append("t.id=?")
            args.append(tid)
        return [dict(r) for r in self._q(sql + (" WHERE " + " AND ".join(cond) if cond else "") + " ORDER BY t.created", tuple(args))]

    def delete_api_token(self, tid: int, uid: int, is_admin: bool) -> None:
        rows = self._q("SELECT user_id FROM api_tokens WHERE id=?", (tid,))
        if not rows or (rows[0]["user_id"] != uid and not is_admin):
            raise AuthError("Token nicht gefunden")
        self._x("DELETE FROM api_tokens WHERE id=?", (tid,))

    def token_user(self, token: str | None) -> dict | None:
        if not token or not token.startswith("qb_"):
            return None
        rows = self._q(
            "SELECT t.id tid, u.id, u.email, u.name, u.role FROM api_tokens t JOIN users u ON u.id = t.user_id WHERE t.token_hash=?",
            (_token_hash(token),),
        )
        if not rows:
            return None
        self._x("UPDATE api_tokens SET last_used=? WHERE id=?", (time.time(), rows[0]["tid"]))
        user = dict(rows[0])
        user.pop("tid")
        return user | {"via": "token"}

    # ------------------------------------------------------------ Host- und Installer-Tokens
    def create_host_token(self, host: str) -> str:
        """Neues Melde-Token für genau einen Host; ein vorhandenes für denselben Host wird ungültig."""
        token = "qbh_" + secrets.token_urlsafe(32)
        self._x(
            "INSERT INTO host_tokens(host, token_hash, hint, created) VALUES (?,?,?,?) "
            "ON CONFLICT(host) DO UPDATE SET token_hash=excluded.token_hash, hint=excluded.hint, created=excluded.created, last_used=NULL",
            (host, _token_hash(token), token[:8] + "…" + token[-4:], time.time()),
        )
        return token

    def host_for_token(self, token: str | None) -> str | None:
        if not token or not token.startswith("qbh_"):
            return None
        rows = self._q("SELECT host FROM host_tokens WHERE token_hash=?", (_token_hash(token),))
        if not rows:
            return None
        self._x("UPDATE host_tokens SET last_used=? WHERE host=?", (time.time(), rows[0]["host"]))
        return rows[0]["host"]

    def list_host_tokens(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT host, hint, created, last_used FROM host_tokens ORDER BY host")]

    def delete_host_token(self, host: str) -> bool:
        if not self._q("SELECT 1 FROM host_tokens WHERE host=?", (host,)):
            return False
        self._x("DELETE FROM host_tokens WHERE host=?", (host,))
        return True

    def create_installer_token(self, created_by: str, ttl: float = 3600) -> tuple[str, float]:
        """Kurzlebiges Token zum Laden des Host-Installers und Anmelden eines Hosts."""
        t = time.time()
        self._x("DELETE FROM installer_tokens WHERE expires < ?", (t,))
        token = "qbi_" + secrets.token_urlsafe(32)
        self._x(
            "INSERT INTO installer_tokens(token_hash, created, expires, created_by) VALUES (?,?,?,?)",
            (_token_hash(token), t, t + ttl, created_by),
        )
        return token, t + ttl

    def installer_ok(self, token: str | None) -> bool:
        if not token or not token.startswith("qbi_"):
            return False
        return bool(self._q("SELECT 1 FROM installer_tokens WHERE token_hash=? AND expires >= ?", (_token_hash(token), time.time())))

    # ------------------------------------------------------------ Einstellungen
    def get_setting(self, key: str, default=None):
        rows = self._q("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set_setting(self, key: str, value) -> None:
        self._x(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )
