"""Zugänge zu den Motoren: aus der Umgebung, sonst automatisch eingerichtet.

- Healthchecks: Keys aus .env (HC_API_KEY/HC_PING_KEY, Bestand), sonst die von der App erzeugten
  (/data/healthchecks.json, Einrichtungsassistent – app/engines.py). Ältere Installationen: /bootstrap/healthchecks.json.
- Beszel: Den Superuser legt Beszel beim ersten Start selbst an (USER_EMAIL/USER_PASSWORD aus BESZEL_ADMIN_*; Bestand:
  ADMIN_EMAIL/ADMIN_PASSWORD). Fehlte das Passwort beim ersten Start, richtet die App das Konto über Beszels
  Ersteinrichtung ein (`/api/beszel/create-user`, nur solange es keinen Benutzer gibt). Die App richtet damit per API ein:
  Admin-Benutzer, readonly-Benutzer für die App, dauerhaften Universal-Token für Agents und liest den
  öffentlichen Schlüssel des Hubs. Ergebnis in /data/beszel.json (Rechte 600).

Alles ist idempotent. Werte aus der Umgebung (Bestandsinstallationen) haben Vorrang.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .engines import beszel_admin, beszel_admin_ok, beszel_admins

log = logging.getLogger("status.bootstrap")

BOOTSTRAP_DIR = Path(os.getenv("BOOTSTRAP_DIR", "/bootstrap"))
DATA = Path(os.getenv("DATA_DIR", "/data"))


@dataclass
class Credentials:
    hc_api_key: str = ""
    hc_ping_key: str = ""
    beszel_user: str = ""
    beszel_pass: str = ""
    agent_token: str = ""
    hub_key: str = ""
    errors: dict[str, str] = field(default_factory=dict)
    hc_rejected: bool = False  # Healthchecks hat den API-Key abgelehnt → beim nächsten Abruf aus der Datei neu lesen

    @property
    def hc_ready(self) -> bool:
        return bool(self.hc_api_key)

    @property
    def beszel_ready(self) -> bool:
        return bool(self.beszel_user and self.beszel_pass)


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as exc:
        log.error("Kann %s nicht lesen: %s", path, exc)
        return {}


def _write_private(path: Path, obj: dict) -> None:
    """Zugangsdaten atomar und dauerhaft schreiben, von Anfang an nur für den Besitzer lesbar."""
    tmp = path.with_suffix(".tmp")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()  # O_EXCL: nie in eine fremde, schon offene Datei schreiben
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, indent=1))
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)


def load(env=os.environ) -> Credentials:
    """Bekannte Zugänge ohne Netzwerkzugriff zusammenstellen."""
    hc = _read_json(DATA / "healthchecks.json")
    if hc.get("pending"):  # Einrichtung angestoßen, von Healthchecks noch nicht bestätigt
        hc = {}
    hc = hc or _read_json(BOOTSTRAP_DIR / "healthchecks.json")
    bz = _read_json(DATA / "beszel.json")
    return Credentials(
        hc_api_key=env.get("HC_API_KEY") or hc.get("api_key", ""),
        hc_ping_key=env.get("HC_PING_KEY") or hc.get("ping_key", ""),
        beszel_user=env.get("BESZEL_USER") or env.get("BESZEL_APP_USER") or bz.get("user", ""),
        beszel_pass=env.get("BESZEL_PASS") or env.get("BESZEL_APP_PASS") or bz.get("password", ""),
        agent_token=bz.get("agent_token", ""),
        hub_key=bz.get("hub_key", ""),
    )


def _app_email(admin_email: str) -> str:
    domain = admin_email.rsplit("@", 1)[-1] if "@" in admin_email else "example.org"
    return f"quietboard-app@{domain}"


async def _auth(cli: httpx.AsyncClient, collection: str, email: str, password: str) -> dict:
    r = await cli.post(f"/api/collections/{collection}/auth-with-password", json={"identity": email, "password": password})
    r.raise_for_status()
    return r.json()


async def _find_user(cli: httpx.AsyncClient, headers: dict, email: str) -> dict | None:
    r = await cli.get("/api/collections/users/records", params={"filter": f"email={json.dumps(email)}", "perPage": 1}, headers=headers)
    r.raise_for_status()
    items = r.json().get("items", [])
    return items[0] if items else None


async def _ensure_user(cli: httpx.AsyncClient, headers: dict, email: str, password: str, role: str) -> dict:
    user = await _find_user(cli, headers, email)
    body = {"password": password, "passwordConfirm": password, "role": role, "verified": True}
    if user is None:
        r = await cli.post("/api/collections/users/records", json={"email": email, **body}, headers=headers)
    else:
        r = await cli.patch(f"/api/collections/users/records/{user['id']}", json=body, headers=headers)
    r.raise_for_status()
    return r.json()


async def _agent_creds(cli: httpx.AsyncClient, headers: dict, admin_id: str, admin_email: str, admin_password: str) -> tuple[str, str]:
    """Universal-Token für Agents (vorhandenen nehmen, sonst anlegen) und öffentlichen Schlüssel des Hubs."""
    r = await cli.get(
        "/api/collections/universal_tokens/records", params={"filter": f"user={json.dumps(admin_id)}", "perPage": 1}, headers=headers
    )
    r.raise_for_status()
    items = r.json().get("items", [])
    if items:
        token = items[0]["token"]
    else:
        token = secrets.token_urlsafe(32)
        r = await cli.post("/api/collections/universal_tokens/records", json={"user": admin_id, "token": token}, headers=headers)
        r.raise_for_status()
    user_auth = await _auth(cli, "users", admin_email, admin_password)
    r = await cli.get("/api/beszel/getkey", headers={"Authorization": user_auth["token"]})
    r.raise_for_status()
    return token, r.json()["key"]


async def fetch_agent_creds(base_url: str, admin_email: str, admin_password: str) -> tuple[str, str]:
    """Nur Agent-Token und Hub-Schlüssel holen – für Installationen, deren App-Zugang aus der Umgebung kommt
    (BESZEL_USER/BESZEL_PASS). Ändert keine Benutzer und Passwörter."""
    async with httpx.AsyncClient(base_url=base_url, timeout=15) as cli:
        su = await _superuser(cli, admin_email, admin_password)
        headers = {"Authorization": su["token"]}
        admin = await _find_user(cli, headers, admin_email)
        if not admin:
            raise RuntimeError("Beszel-Admin fehlt")
        return await _agent_creds(cli, headers, admin["id"], admin_email, admin_password)


class BeszelTaken(RuntimeError):
    """Beszel ist schon eingerichtet, aber nicht mit ADMIN_EMAIL/ADMIN_PASSWORD."""


async def _superuser(cli: httpx.AsyncClient, email: str, password: str) -> dict:
    """Als Superuser anmelden; bei einem frischen Beszel vorher das erste Konto anlegen."""
    try:
        return await _auth(cli, "_superusers", email, password)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (400, 401, 403):
            raise
    r = await cli.get("/api/beszel/first-run")
    r.raise_for_status()
    if not r.json().get("firstRun"):
        raise BeszelTaken(
            "Beszel ist schon eingerichtet, aber mit einem anderen Superuser als in .env "
            "(BESZEL_ADMIN_PASSWORD bzw. ADMIN_EMAIL/ADMIN_PASSWORD) – Login prüfen; "
            "bei einer neuen Installation: Volume beszel-data löschen und neu starten"
        )
    r = await cli.post("/api/beszel/create-user", json={"email": email, "password": password})
    r.raise_for_status()
    log.info("Beszel: erstes Konto angelegt (%s)", email)
    try:
        return await _auth(cli, "_superusers", email, password)
    except httpx.HTTPStatusError as exc:  # jemand war schneller
        raise BeszelTaken("Beszel wurde gleichzeitig von jemand anderem eingerichtet – Volume beszel-data löschen") from exc


async def setup_beszel(base_url: str, admin_email: str, admin_password: str, client: httpx.AsyncClient | None = None) -> dict:
    """Beszel per API einrichten. Rückgabe wie /data/beszel.json."""
    path = DATA / "beszel.json"
    saved = _read_json(path)
    own = client is None
    cli = client or httpx.AsyncClient(base_url=base_url, timeout=15)
    try:
        if saved.get("user") and saved.get("password") and saved.get("agent_token") and saved.get("hub_key"):
            try:  # schon eingerichtet und der App-Zugang funktioniert → nichts tun
                await _auth(cli, "users", saved["user"], saved["password"])
                return saved
            except httpx.HTTPStatusError:
                log.warning("Beszel: gespeicherter App-Zugang ungültig, richte neu ein")

        su = await _superuser(cli, admin_email, admin_password)
        headers = {"Authorization": su["token"]}
        admin = await _ensure_user(cli, headers, admin_email, admin_password, "admin")

        app_email = saved.get("user") or _app_email(admin_email)
        app_pass = secrets.token_urlsafe(24)
        await _ensure_user(cli, headers, app_email, app_pass, "readonly")

        token, hub_key = await _agent_creds(cli, headers, admin["id"], admin_email, admin_password)

        result = {"user": app_email, "password": app_pass, "agent_token": token, "hub_key": hub_key}
        _write_private(path, result)
        log.info("Beszel eingerichtet: App-Benutzer %s, Universal-Token für Agents aktiv", app_email)
        return result
    finally:
        if own:
            await cli.aclose()


async def ensure(creds: Credentials, env=os.environ) -> Credentials:
    """Fehlende Zugänge nachladen bzw. einrichten. Fehler landen in creds.errors, nie als Ausnahme."""
    fresh = load(env)
    if creds.hc_rejected and fresh.hc_api_key:
        # Healthchecks hat den Key abgelehnt (z. B. neu eingerichtet): neu einlesen
        creds.hc_api_key, creds.hc_ping_key, creds.hc_rejected = fresh.hc_api_key, fresh.hc_ping_key or creds.hc_ping_key, False
    creds.hc_api_key = creds.hc_api_key or fresh.hc_api_key
    creds.hc_ping_key = creds.hc_ping_key or fresh.hc_ping_key
    if not creds.hc_ready:
        creds.errors["healthchecks"] = "Einrichtung ausstehend (System → Einrichtung)"
    else:
        creds.errors.pop("healthchecks", None)

    admin_email, admin_password = beszel_admin(env)
    if creds.beszel_ready and not (creds.agent_token and creds.hub_key) and admin_email and admin_password:
        # App-Zugang aus der Umgebung: „Host hinzufügen“ braucht trotzdem Agent-Token und Hub-Schlüssel
        try:
            creds.agent_token, creds.hub_key = await fetch_agent_creds(
                env.get("BESZEL_URL", "http://beszel:8090").rstrip("/"), admin_email, admin_password
            )
            data = _read_json(DATA / "beszel.json")
            _write_private(DATA / "beszel.json", {**data, "agent_token": creds.agent_token, "hub_key": creds.hub_key})
        except Exception as exc:
            log.warning("Beszel: Agent-Token nicht abrufbar: %s", exc)
    if not creds.beszel_ready:
        if not (admin_email and admin_password):
            creds.errors["beszel"] = "nicht konfiguriert (BESZEL_ADMIN_PASSWORD fehlt in .env)"
            return creds
        last: Exception | None = None
        for pair in beszel_admins(env) or [(admin_email, admin_password)]:
            try:
                bz = await setup_beszel(env.get("BESZEL_URL", "http://beszel:8090").rstrip("/"), *pair)
            except BeszelTaken as exc:  # anderer Superuser – nächsten Kandidaten probieren
                last = exc
                continue
            except Exception as exc:
                last = exc
                break
            beszel_admin_ok(pair, env)
            creds.beszel_user, creds.beszel_pass = bz["user"], bz["password"]
            creds.agent_token, creds.hub_key = bz["agent_token"], bz["hub_key"]
            creds.errors.pop("beszel", None)
            last = None
            break
        if last is not None:
            creds.errors["beszel"] = f"Einrichtung fehlgeschlagen: {last}"
            log.warning("Beszel-Einrichtung: %s", last)
    return creds


# ---------------------------------------------------------------- Beszel-Alarme
# Standardgrenzen je System (Konzept: Status 5 min · Disk > 90 % 10 min · RAM > 95 % 15 min)
def default_alerts(down_min: int) -> list[dict]:
    return [
        {"name": "Status", "value": 0, "min": down_min},
        {"name": "Disk", "value": 90, "min": 10},
        {"name": "Memory", "value": 95, "min": 15},
    ]


async def ensure_personal_user(base_url: str, admin_email: str, admin_password: str, email: str, password: str) -> None:
    """Persönlicher Login in Beszel (Mail/Passwort aus dem Einrichtungsassistenten), Rolle admin."""
    async with httpx.AsyncClient(base_url=base_url, timeout=15) as cli:
        su = await _superuser(cli, admin_email, admin_password)
        await _ensure_user(cli, {"Authorization": su["token"]}, email.strip().lower(), password, "admin")


class AmbiguousSystem(Exception):
    """Mehrere Einträge mit diesem Namen, aber keine id angegeben."""


async def delete_beszel_system(base_url: str, admin_email: str, admin_password: str, name: str, sid: str = "") -> tuple[bool, int]:
    """Einen Host aus Beszel entfernen (Superuser), samt Verlauf. Rückgabe: (entfernt, übrige Einträge mit dem Namen).
    Steht der Name mehrfach da, entscheidet die id – ohne sie wird nichts gelöscht (AmbiguousSystem)."""
    async with httpx.AsyncClient(base_url=base_url, timeout=15) as cli:
        su = await _superuser(cli, admin_email, admin_password)
        h = {"Authorization": su["token"]}
        r = await cli.get("/api/collections/systems/records", params={"filter": f"name={json.dumps(name)}", "perPage": 100}, headers=h)
        r.raise_for_status()
        items = r.json().get("items", [])
        hit = [it for it in items if it["id"] == sid] if sid else items
        if len(hit) > 1:
            raise AmbiguousSystem
        for it in hit:
            (await cli.delete(f"/api/collections/systems/records/{it['id']}", headers=h)).raise_for_status()
        return bool(hit), len(items) - len(hit)


async def ensure_beszel_alerts(
    base_url: str,
    admin_email: str,
    admin_password: str,
    system_ids: set[str],
    webhook: str,
    down_min: int = 5,
    client: httpx.AsyncClient | None = None,
) -> set[str]:
    """Webhook an die App eintragen und für neue Systeme die Standard-Alarme anlegen.
    Rückgabe: System-IDs, die jetzt versorgt sind. Bestehende Alarme und weitere Webhooks bleiben unberührt.
    Hinweis: Beszel überschreibt beim Anlegen von user_settings die Werte – deshalb anlegen, dann aktualisieren."""
    own = client is None
    cli = client or httpx.AsyncClient(base_url=base_url, timeout=15)
    try:
        su = await _superuser(cli, admin_email, admin_password)
        h = {"Authorization": su["token"]}
        admin = await _find_user(cli, h, admin_email)
        if not admin:
            raise RuntimeError("Beszel-Admin fehlt")
        uid = admin["id"]

        r = await cli.get("/api/collections/user_settings/records", params={"filter": f"user='{uid}'", "perPage": 1}, headers=h)
        r.raise_for_status()
        items = r.json().get("items", [])
        if not items:
            r = await cli.post("/api/collections/user_settings/records", json={"user": uid, "settings": {}}, headers=h)
            r.raise_for_status()
            items = [r.json()]
        rec = items[0]
        settings = dict(rec.get("settings") or {})
        hooks = list(settings.get("webhooks") or [])
        # Schon ein Webhook zur App vorhanden (z. B. einer Vorgänger-App unter „status-app“)? Dann keinen zweiten,
        # sonst käme jeder Alarm doppelt an.
        has_app_hook = any("/api/ingest/beszel" in h for h in hooks)
        if not has_app_hook or settings.get("emails"):
            settings.update(webhooks=hooks if has_app_hook else [*hooks, webhook], emails=[])  # Mails verschickt die App
            settings.setdefault("chartTime", "1h")
            r = await cli.patch(f"/api/collections/user_settings/records/{rec['id']}", json={"settings": settings}, headers=h)
            r.raise_for_status()
            log.info("Beszel: Benachrichtigungen gehen an die App (%s)", webhook.split("?")[0])

        done: set[str] = set()
        for sid in sorted(system_ids):
            r = await cli.get(
                "/api/collections/alerts/records", params={"filter": f"system='{sid}' && user='{uid}'", "perPage": 50}, headers=h
            )
            r.raise_for_status()
            have = {a["name"] for a in r.json().get("items", [])}
            for alert in default_alerts(down_min):
                if alert["name"] not in have:
                    r = await cli.post("/api/collections/alerts/records", json={"user": uid, "system": sid, **alert}, headers=h)
                    r.raise_for_status()
            done.add(sid)
        return done
    finally:
        if own:
            await cli.aclose()


def alerts_done() -> set[str]:
    return set(_read_json(DATA / "beszel.json").get("alerts_for", []))


def mark_alerts_done(ids: set[str]) -> None:
    path = DATA / "beszel.json"
    data = _read_json(path)  # auch ohne beszel.json (App-Zugang aus der Umgebung) merken – sonst jedes Mal von vorn
    data["alerts_for"] = sorted(set(data.get("alerts_for", [])) | ids)
    _write_private(path, data)
