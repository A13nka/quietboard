"""QuietBoard: Ansicht über Healthchecks, Beszel, PBS und Update-Meldungen.

Nur lesend gegenüber den Motoren. Eigene Aufgaben:
- Morgenmeldung (Web Push, optional Signal)
- Ingest: Update-Berichte der Hosts, PVE/PBS-Webhooks (→ Healthchecks-Ping), Beszel-Alarme, generische Meldungen
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
import jwt
import yaml
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from . import alerts, auth, bootstrap, config, engines, hostscripts, i18n, mfa, push, remote, security
from . import jobs as jobs_mod
from .i18n import tr
from .sources import TAG_RE, _fingerprint, _ver, fetch_pbs, pbs_verify  # noqa: F401 (TAG_RE, _fingerprint: Altnamen)

log = logging.getLogger("status")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")

# ---------------------------------------------------------------- Einstellungen
# Zugänge zu Diensten, die woanders laufen (Einrichtungsassistent, /data/engines.json) – .env geht vor
FROM_SETUP = engines.apply_to_environ()
E = os.getenv
TZ = ZoneInfo(E("TZ", "UTC"))
DATA = Path(E("DATA_DIR", "/data"))
STATIC = Path(__file__).parent / "static"
HOSTS_DIR = Path(E("HOSTS_DIR", str(Path(__file__).resolve().parents[1] / "hosts")))
HOST_SCRIPTS = hostscripts.load(HOSTS_DIR)  # signierte Host-Skripte in diesem Image, None im Entwicklungsstand
POLL = int(E("POLL_SECONDS", "60"))

HC_URL = E("HC_URL", "http://healthchecks:8000").rstrip("/")
HC_PUBLIC = E("HC_PUBLIC_URL", "").rstrip("/")

BESZEL_URL = E("BESZEL_URL", "http://beszel:8090").rstrip("/")
BESZEL_PUBLIC = E("BESZEL_PUBLIC_URL", "").rstrip("/")
# Zugänge zu den Motoren: Umgebung oder automatische Einrichtung (app/bootstrap.py)
CREDS = bootstrap.load()

# PBS_TARGETS="pbs1|https://pbs1.example.lan:8007|status@pbs!app|SECRET[|prüfung];pbs2|https://...|...|..."
# prüfung (optional): SHA-256-Fingerprint des Zertifikats (PBS-Dashboard → „Fingerprint anzeigen“),
# ca:/pfad/zur/ca.pem oder verify (System-CAs). Ohne Angabe wird das Zertifikat nicht geprüft (Warnung im Log).
PBS_TARGETS = [(t.split("|") + [""])[:5] for t in E("PBS_TARGETS", "").split(";") if t.count("|") in (3, 4)]

SIGNAL_URL = E("SIGNAL_URL", "http://signal-api:8080").rstrip("/")
SIGNAL_NUMBER = E("SIGNAL_NUMBER", "")
SIGNAL_RECIPIENT = E("SIGNAL_RECIPIENT", "")  # group.xxxxx oder Telefonnummer

INGEST_TOKEN = E("INGEST_TOKEN", "")
# Zusätzlich erlaubte Absendernetze für den Beszel-Webhook (Standard: keine – nur der Beszel-Container selbst)
INTERNAL_NETS = [ipaddress.ip_network(n) for n in E("INTERNAL_NETS", "").split(",") if n.strip()]
BESZEL_HOST = urlparse(BESZEL_URL).hostname or "beszel"

ACCESS_TEAM = E("ACCESS_TEAM", "")  # <team>.cloudflareaccess.com -> nur <team>
ACCESS_AUD = E("ACCESS_AUD", "")
ALLOW_NO_AUTH = E("ALLOW_NO_AUTH", "0") == "1"  # nur für lokale Tests
APP_VERSION = E("APP_VERSION", "dev")
# Mail (gleicher SMTP-Block wie Healthchecks)
SMTP = {
    "host": E("SMTP_HOST", ""),
    "port": int(E("SMTP_PORT", "587") or 587),
    "user": E("SMTP_USER", ""),
    "password": E("SMTP_PASSWORD", ""),
    "from": E("SMTP_FROM", ""),
    "tls": E("SMTP_TLS", "True").lower() in ("1", "true", "yes"),
}
SMTP["ssl"] = SMTP["port"] == 465
SMTP_FROM_ENV = bool(SMTP["host"])  # steht SMTP_HOST in .env, gilt .env – die Oberfläche zeigt die Werte nur an
DEMO = E("DEMO", "0").lower() in ("1", "true", "yes")  # Beispieldaten statt Motoren
SITE_NAME = E("SITE_NAME", "Homelab")

PUSH_PRIOS = ("kritisch", "normal")
# Adresse der Oberfläche für Links in Signal/Mail (optional; Push öffnet die App ohnehin)
PUBLIC_URL = (E("PUBLIC_URL", "") or E("PUBLIC_ORIGINS", "").split(",")[0]).strip().rstrip("/")

DEDUP_SECONDS = 1800
# Keine Verbindungs-Wiederverwendung: Healthchecks v5 (gunicorn sync) schließt ohnehin nach jeder Anfrage;
# v4 (uWSGI) brach wiederverwendete Verbindungen hart ab. Siehe docs/decisions/0005-keepalive-healthchecks.md
NO_KEEPALIVE = httpx.Limits(max_keepalive_connections=0)

# ---------------------------------------------------------------- Persistenz
DATA.mkdir(parents=True, exist_ok=True)
STORE = auth.Store(DATA / "quietboard.db")  # Konten, Sitzungen, Einstellungen


def load_vapid() -> push.Vapid | None:
    """Schlüssel für Web Push: VAPID_PRIVATE_KEY aus .env, sonst /data/vapid.key (beim ersten Start erzeugt)."""
    key, source = E("VAPID_PRIVATE_KEY"), "VAPID_PRIVATE_KEY in .env"
    if not key:
        source = str(DATA / push.KEY_FILE)
        try:
            key = push.stored_key(DATA / push.KEY_FILE)
        except OSError as exc:
            log.error("Push aus: %s lässt sich nicht anlegen (%s)", source, exc)
            return None
    try:
        return push.Vapid(key, E("VAPID_SUBJECT", "mailto:admin@example.org"))
    except ValueError:
        log.error("Push aus: Schlüssel ungültig (%s)", source)
        return None


VAPID = load_vapid()


SMTP_SECURITY = ("starttls", "ssl", "none")


def apply_smtp_settings() -> None:
    """Mailserver aus der Oberfläche übernehmen (Einstellung `smtp`), sofern .env keinen vorgibt."""
    if SMTP_FROM_ENV:
        return
    c = STORE.get_setting("smtp") or {}
    sec = c.get("security", "starttls")
    SMTP.update(
        host=c.get("host", ""),
        port=int(c.get("port") or 587),
        user=c.get("user", ""),
        password=c.get("password", ""),
        tls=sec == "starttls",
        ssl=sec == "ssl",
    )
    SMTP["from"] = c.get("from", "")


apply_smtp_settings()

MFA = mfa.Mfa(STORE, E("SITE_NAME", "Homelab"))  # zweiter Faktor (Passkey, Authenticator-App)
REMOTE = remote.Remote(STORE)  # Update-Anforderungen an Hosts (v0.10)
i18n.set_language_source(lambda: STORE.get_setting("language") or (E("LANGUAGE", "") or "de")[:2])


def _load(name: str, default):
    p = DATA / name
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception as exc:  # beschädigte Datei nicht crashen lassen – und nicht beim nächsten Speichern überschreiben
        keep = p.with_name(f"{name}.kaputt-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}")
        try:
            p.replace(keep)
            log.error("Kann %s nicht lesen (%s) – beiseitegelegt als %s, starte leer", name, exc, keep.name)
        except OSError:
            log.error("Kann %s nicht lesen: %s", name, exc)
        return default


def _save(name: str, obj, indent: int | None = 1) -> None:
    """Atomar und dauerhaft: erst vollständig in eine Temp-Datei (fsync), dann umbenennen (auch nach Stromausfall
    liegt entweder der alte oder der neue Stand vor, nie ein halber)."""
    p = DATA / name
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, indent=indent))
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(p)
    with contextlib.suppress(OSError):
        fd = os.open(DATA, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


updates: dict = _load("updates.json", {})  # key "<host>|<kind>" -> Bericht
events: list = _load("events.json", [])  # neueste zuerst, max 300
flags: dict = _load("flags.json", {})  # host -> {reboot, checked, sec_alerted}
SEC_GRACE_H = 48  # Security-Update gilt danach als überfällig
REPORT_STALE_H = 72  # Update-Bericht eines Hosts gilt danach als veraltet
digest_state: dict = _load("digest.json", {})
push_subs: dict = _load("push.json", {})  # endpoint -> Subscription
push_state: dict = _load("push_state.json", {})  # check-uuid -> letzter gemeldeter Status
alert_state: dict = _load("alerts.json", {"down_since": {}})  # wann ein Job rot wurde (für „war … ausgefallen“)
# Unterdrückung gleicher Meldungen: Schlüssel -> {fp: Inhalt/Zustand, ts}. In einer Datei, damit ein Neustart
# (z. B. durch ein nächtliches Backup) nicht dieselbe Meldung erneut auslöst.
dedup: dict = _load("dedup.json", {})

state: dict = {"generated": None, "checks": [], "hosts": [], "pbs": {}, "errors": {}, "error_since": {}, "heartbeat": None}
cfg: dict = {
    "settings": {},
    "hosts": {},
    "checks": [],
    "watch_images": [],
    "_problems": [],
}  # bis checks.yaml geladen ist (oder wenn sie fehlerhaft ist)


def now() -> dt.datetime:
    return dt.datetime.now(TZ)


def add_event(source: str, title: str, message: str, prio: str = "info") -> None:
    events.insert(
        0, {"ts": now().isoformat(timespec="seconds"), "source": source, "title": title[:200], "message": message[:4000], "prio": prio}
    )
    del events[300:]
    _save("events.json", events, indent=None)  # bis ~1 MB: ohne Einrückung gut ein Drittel kleiner, schneller geschrieben


# ---------------------------------------------------------------- Signal
async def push_all(title: str, body: str = "", url: str = "/", tag: str | None = None) -> int:
    """Web-Push an alle registrierten Geräte. Rückgabe: Anzahl erfolgreich zugestellt."""
    if not (VAPID and push_subs):
        return 0
    msg = {"title": title, "body": body, "url": url, "tag": tag or title[:60]}
    ok, dead = 0, []

    async def one(cli: httpx.AsyncClient, ep: str, sub: dict) -> None:
        nonlocal ok
        try:
            r = await cli.post(**push.request_args(VAPID, sub, msg))
            if r.status_code in (404, 410):
                dead.append(ep)
            elif r.status_code >= 400:
                log.warning("Push an %s: HTTP %s %s", urlparse(ep).hostname, r.status_code, r.text[:200])
            else:
                ok += 1
        except Exception as exc:
            log.warning("Push fehlgeschlagen: %s", exc)

    # Alle Geräte gleichzeitig: ein langsamer Push-Dienst hält die anderen nicht auf
    async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=5)) as cli:
        await asyncio.gather(*(one(cli, ep, sub) for ep, sub in list(push_subs.items())))
    for ep in dead:
        push_subs.pop(ep, None)
    if dead:
        _save("push.json", push_subs)
        log.info("%d abgelaufene Push-Registrierung(en) entfernt", len(dead))
    return ok


def mail_recipients() -> list[str]:
    return [m for m in STORE.get_setting("mail_to", []) if m]


def _send_mail_sync(to: list[str], subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = SMTP["from"] or SMTP["user"]
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg.set_content(body)
    if SMTP["ssl"]:
        with smtplib.SMTP_SSL(SMTP["host"], SMTP["port"], timeout=20, context=ssl.create_default_context()) as srv:
            if SMTP["user"]:
                srv.login(SMTP["user"], SMTP["password"])
            srv.send_message(msg)
        return
    with smtplib.SMTP(SMTP["host"], SMTP["port"], timeout=20) as srv:
        if SMTP["tls"]:
            srv.starttls(context=ssl.create_default_context())
        if SMTP["user"]:
            srv.login(SMTP["user"], SMTP["password"])
        srv.send_message(msg)


async def send_mail(subject: str, body: str, to: list[str] | None = None) -> bool:
    to = to or mail_recipients()
    if not (SMTP["host"] and to):
        return False
    try:
        await asyncio.to_thread(_send_mail_sync, to, subject, body)
        return True
    except Exception as exc:
        log.error("Mail-Versand fehlgeschlagen: %s", exc)
        return False


def channels_configured() -> bool:
    """Gibt es überhaupt einen Weg, eine Meldung zuzustellen?"""
    return bool((VAPID and push_subs) or (SMTP["host"] and mail_recipients()) or (SIGNAL_NUMBER and SIGNAL_RECIPIENT))


def _dedup_hit(key: str, fp: str) -> bool:
    e = dedup.get(key)
    return bool(e) and e.get("fp") == fp and time.time() - e.get("ts", 0) < DEDUP_SECONDS


def _dedup_note(key: str, fp: str) -> None:
    t = time.time()
    for k in [k for k, e in dedup.items() if t - e.get("ts", 0) > DEDUP_SECONDS * 4]:
        dedup.pop(k)
    dedup[key] = {"fp": fp, "ts": t}
    _save("dedup.json", dedup)


async def send_signal(text: str, dedup_key: str | None = None, url: str = "/", fp: str | None = None, mail_text: str | None = None) -> bool:
    """Meldung an alle Kanäle: Web Push, Mail, Signal (Name historisch). True, wenn mindestens ein Kanal zugestellt hat.

    Dedup: Gleicher Schlüssel UND gleicher Inhalt (fp, Standard: erste Zeile) innerhalb von 30 min wird unterdrückt.
    Ein anderer Zustand (z. B. „down“ nach „up“) kommt immer durch. Gemerkt wird erst nach erfolgreicher Zustellung –
    schlägt alles fehl, darf der nächste Versuch durch."""
    lines = text.strip().splitlines() or [""]
    fp = fp if fp is not None else lines[0]
    if dedup_key and _dedup_hit(dedup_key, fp):
        log.info("Meldung unterdrückt (gleiche Meldung vor weniger als %d min): %s", DEDUP_SECONDS // 60, dedup_key)
        return False
    delivered = await push_all(lines[0], "\n".join(lines[1:]), url)
    subject = lines[0] if SITE_NAME in lines[0] else f"[{SITE_NAME}] {lines[0]}"
    delivered += int(await send_mail(subject, mail_text or text))
    if SIGNAL_NUMBER and SIGNAL_RECIPIENT:
        body = {"message": text, "number": SIGNAL_NUMBER, "recipients": [SIGNAL_RECIPIENT]}
        try:
            async with httpx.AsyncClient(timeout=30) as cli:
                r = await cli.post(f"{SIGNAL_URL}/v2/send", json=body)
                r.raise_for_status()
            delivered += 1
        except Exception as exc:
            log.error("Signal-Versand fehlgeschlagen: %s", exc)
    if not delivered:
        log.warning("Kein Kanal hat zugestellt: %s", text[:80])
        return False
    if dedup_key:
        _dedup_note(dedup_key, fp)
    return True


async def _last_ping_info(uuid: str) -> dict:
    """Letzter Ping eines Jobs: Fehler gemeldet? Zeitpunkt, Log. Leer, wenn Healthchecks nicht antwortet."""
    try:
        async with httpx.AsyncClient(timeout=10, headers={"X-Api-Key": CREDS.hc_api_key}, limits=NO_KEEPALIVE) as cli:
            pings = (await cli.get(f"{HC_URL}/api/v3/checks/{uuid}/pings/")).raise_for_status().json().get("pings", [])
            p = next((p for p in pings if p.get("type") not in ("start", "log")), None)
            if not p:
                return {}
            body = None
            if p.get("body_url"):
                b = await cli.get(f"{HC_URL}{urlparse(p['body_url']).path}")
                body = b.text[-20000:] if b.status_code == 200 else None
            return {"failed": p.get("type") == "fail", "date": p.get("date"), "body": body}
    except Exception as exc:
        log.warning("Letzter Ping von %s nicht lesbar: %s", uuid, exc)
        return {}


async def check_transitions() -> None:
    """Statuswechsel der Jobs melden (grün→rot, rot→grün).

    Modus "app": QuietBoard meldet über alle eigenen Kanäle (Push, Mail, Signal), mehrere Ausfälle eines Abrufs in einer
    Nachricht. Der Zustand gilt erst als gemeldet, wenn ein Kanal zugestellt hat – sonst nächster Versuch beim nächsten
    Abruf. Modus "hc": Healthchecks meldet über seine Integrationen, QuietBoard schickt zusätzlich nur Web Push."""
    if not state["checks"]:
        return
    first = not push_state  # allererster Lauf: nur merken, nichts melden
    now_ = now()
    since = alert_state.setdefault("down_since", {})
    downs, ups, changed = [], [], False
    for c in state["checks"]:
        cur, uid = c["status"], c["uuid"]
        if cur == "started":  # Laufzustand nicht merken, sonst geht rot→läuft→grün verloren
            continue
        prev = push_state.get(uid)
        if prev == cur:
            # Nie gemeldeter Ausfall, der sich von selbst erledigt hat: Beginn vergessen (sonst später „War 3 d ausgefallen“)
            if cur != "down" and since.pop(uid, None):
                changed = True
            continue
        if cur == "down" and prev != "down":
            since.setdefault(uid, now_.isoformat(timespec="seconds"))
        alert = not first and c["prio"] in PUSH_PRIOS
        if alert and cur == "down":
            downs.append(c)  # auch neue Jobs (prev None), die gleich ausfallen
        elif alert and prev == "down" and cur == "up":
            ups.append(c)
        else:
            push_state[uid] = cur
            changed = True
            if cur != "down":
                since.pop(uid, None)
    if job_alerts_mode() == "hc":
        for c in downs:
            await push_all(
                "🔴 " + tr("{name} ausgefallen", name=c["name"]),
                tr("Kein Ping zur erwarteten Zeit oder Fehler gemeldet."),
                f"/?c={c['uuid']}",
                c["uuid"],
            )
        for c in ups:
            await push_all("✅ " + tr("{name} wieder OK", name=c["name"]), "", f"/?c={c['uuid']}", c["uuid"])
        delivered = {c["uuid"] for c in downs + ups}
    else:
        delivered = set()
        if downs:
            got = await asyncio.gather(*(_last_ping_info(c["uuid"]) for c in downs))
            infos = {c["uuid"]: i for c, i in zip(downs, got, strict=True)}
            text, mail, url = alerts.down_message(downs, infos, now_, PUBLIC_URL)
            if await send_signal(text, url=url, mail_text=mail) or not channels_configured():
                delivered |= {c["uuid"] for c in downs}
        if ups:
            text, url = alerts.up_message(ups, since, now_)
            if await send_signal(text, url=url) or not channels_configured():
                delivered |= {c["uuid"] for c in ups}
    for c in downs + ups:
        if c["uuid"] in delivered:
            push_state[c["uuid"]] = c["status"]
            changed = True
            if c["status"] == "up":
                since.pop(c["uuid"], None)
    known = {c["uuid"] for c in state["checks"]}
    for uid in [u for u in push_state if u not in known]:  # gelöschte Jobs vergessen
        push_state.pop(uid)
        since.pop(uid, None)
        changed = True
    if changed:
        _save("push_state.json", push_state)
        _save("alerts.json", alert_state)


# ---------------------------------------------------------------- Datenquellen
async def fetch_checks(cli: httpx.AsyncClient) -> list[dict]:
    r = await cli.get(f"{HC_URL}/api/v3/checks/", headers={"X-Api-Key": CREDS.hc_api_key})
    r.raise_for_status()
    prio = {c["name"]: c["prio"] for c in cfg.get("checks", [])}
    out = []
    scripts = job_scripts()
    for c in r.json()["checks"]:
        tags = dict(t.split(":", 1) for t in c.get("tags", "").split() if ":" in t)
        if tags.get("src") == "app":  # Lebenszeichen von QuietBoard selbst – kein Job
            state["heartbeat"] = {"uuid": c.get("uuid") or c.get("unique_key"), "status": c.get("status"), "last_ping": c.get("last_ping")}
            continue
        status = c.get("status")
        if c.get("started") and status not in ("down",):
            status = "started"
        out.append(
            {
                "uuid": c.get("uuid") or c.get("unique_key"),
                "name": c["name"],
                "status": status,
                "last_ping": c.get("last_ping"),
                "next_ping": c.get("next_ping"),
                "last_duration": c.get("last_duration"),
                "schedule": c.get("schedule"),
                "tz": c.get("tz"),
                "timeout": c.get("timeout"),
                "grace": c.get("grace"),
                "host": tags.get("host", ""),
                "typ": tags.get("typ", ""),
                "prio": tags.get("prio") or prio.get(c["name"], "normal"),  # Healthchecks-Tag gewinnt (GUI ändert dort)
                "slug": c.get("slug") or config.slug(c["name"]),
                "src": tags.get("src", ""),
                "match": jobs_mod.match_from_tags(tags),
                "script": scripts.get(c.get("uuid") or c.get("unique_key") or "", ""),
            }
        )
    return out


def job_scripts() -> dict:
    """Pfad zum Skript je Job (uuid → Pfad) – nur für die fertigen Befehle der Anleitung, Healthchecks kennt ihn nicht."""
    v = STORE.get_setting("job_scripts", {})
    return v if isinstance(v, dict) else {}


def set_job_script(uuid: str, path: str) -> None:
    scripts = job_scripts()
    if path:
        scripts[uuid] = path
    else:
        scripts.pop(uuid, None)
    STORE.set_setting("job_scripts", scripts)


_beszel_auth = {"user": "", "token": ""}  # Anmeldung bei Beszel zwischengespeichert (sonst bcrypt auf dem Hub je Abruf)


async def fetch_hosts(cli: httpx.AsyncClient) -> list[dict]:
    for attempt in (1, 2):
        if not _beszel_auth["token"] or _beszel_auth["user"] != CREDS.beszel_user:
            login = await cli.post(
                f"{BESZEL_URL}/api/collections/users/auth-with-password",
                json={"identity": CREDS.beszel_user, "password": CREDS.beszel_pass},
            )
            login.raise_for_status()
            _beszel_auth.update(user=CREDS.beszel_user, token=login.json()["token"])
        r = await cli.get(
            f"{BESZEL_URL}/api/collections/systems/records",
            params={"perPage": 200, "sort": "name"},
            headers={"Authorization": _beszel_auth["token"]},
        )
        if r.status_code in (401, 403) and attempt == 1:  # Token abgelaufen oder widerrufen: einmal neu anmelden
            _beszel_auth["token"] = ""
            continue
        r.raise_for_status()
        break
    out = []
    for s in r.json().get("items", []):
        info = s.get("info") or {}
        out.append(
            {
                "id": s.get("id"),
                "name": s.get("name"),
                "status": s.get("status"),
                "cpu": info.get("cpu"),
                "mem": info.get("mp"),
                "disk": info.get("dp"),
                "uptime": info.get("u"),
                "agent": info.get("v"),
                "updated": s.get("updated"),
            }
        )
    return out


async def check_watch_images(cli: httpx.AsyncClient) -> None:
    """Docker-Hub-Images aus checks.yaml (watch_images) auf neuere Tags gleichen Schemas prüfen."""
    seen: set[str] = set()
    for w in cfg.get("watch_images", []) or []:
        image, _, tag = w["image"].rpartition(":")
        cur = _ver(tag)
        if not cur:
            continue
        repo = image if "/" in image else f"library/{image}"
        # schon hier als gesehen merken: ein Fehler von Docker Hub (z. B. 429) darf bekannte Updates nicht löschen
        seen.add(f"{w.get('host', 'registry')}|{w.get('kind', 'docker')}:{w.get('label', image)}")
        try:
            r = await cli.get(f"https://hub.docker.com/v2/repositories/{repo}/tags", params={"page_size": 100, "ordering": "last_updated"})
            r.raise_for_status()
        except Exception as exc:
            state["errors"][f"registry:{image}"] = str(exc)
            continue
        state["errors"].pop(f"registry:{image}", None)
        best = None
        ignore = {str(x) for x in (w.get("ignore") or [])}
        for t in r.json().get("results", []):
            if t["name"] in ignore:
                continue
            v = _ver(t["name"])
            if v and v[0] == cur[0] and v[2] == cur[2] and len(v[1]) == len(cur[1]) and v[1] > cur[1]:
                if not best or v[1] > best[1]:
                    best = (t["name"], v[1])
        key = f"{w.get('host', 'registry')}|{w.get('kind', 'docker')}:{w.get('label', image)}"
        if best:
            updates[key] = {
                "host": w.get("host", "registry"),
                "kind": w.get("kind", "docker"),
                "checked": now().isoformat(timespec="seconds"),
                "items": [{"pkg": w.get("label", image), "from": tag, "to": best[0], "security": False}],
            }
        else:
            updates.pop(key, None)
        seen.add(key)
    for key in set(digest_state.get("watch_keys", [])) - seen:  # aus watch_images entfernte Einträge
        updates.pop(key, None)
    digest_state["watch_keys"] = sorted(seen)
    _save("updates.json", updates)


BESZEL_WEBHOOK = E("BESZEL_WEBHOOK", "generic://status:8080/api/ingest/beszel?template=json&disabletls=yes")
BESZEL_ALERT_DOWN_MIN = int(E("BESZEL_ALERT_DOWN_MIN", "5") or 5)


async def ensure_alerts() -> None:
    """Neue Hosts bekommen Standard-Alarme, Beszel meldet an die App (→ Push, Mail, Signal)."""
    admin_email, admin_password = engines.beszel_admin()
    ids = {h["id"] for h in state["hosts"] if h.get("id")}
    new = ids - bootstrap.alerts_done()
    if not (new and admin_email and admin_password and CREDS.beszel_ready):
        return
    try:
        done = await bootstrap.ensure_beszel_alerts(BESZEL_URL, admin_email, admin_password, new, BESZEL_WEBHOOK, BESZEL_ALERT_DOWN_MIN)
        bootstrap.mark_alerts_done(done)
        log.info("Beszel-Alarme für %d neue(n) Host(s) eingerichtet", len(done))
    except Exception as exc:
        log.warning("Beszel-Alarme: %s", exc)


_last_refresh = 0.0
_refresh_lock = asyncio.Lock()
_bg_tasks: set[asyncio.Task] = set()  # Referenzen halten, sonst kann der GC laufende Tasks einsammeln


_refresh_started = 0  # Zahl der begonnenen Abrufe
_refresh_finished = 0  # Nummer des zuletzt beendeten Abrufs
_deliver_task: asyncio.Task | None = None


async def refresh(fresh: bool = False) -> None:
    """Nie zwei Abrufe gleichzeitig (sonst z. B. doppelte Beszel-Alarme oder konkurrierende Einrichtung).
    Läuft schon einer, wartet der Aufrufer auf dessen Ergebnis statt einen zweiten zu starten.

    fresh=True (nach Schreibaktionen): Der Stand muss von einem Abruf stammen, der *nach* dem Aufruf begonnen hat –
    ein schon laufender Abruf hat die Änderung womöglich noch nicht gesehen."""
    global _refresh_started, _refresh_finished
    if _refresh_lock.locked() and not fresh:
        async with _refresh_lock:
            return
    wanted = _refresh_started + 1
    async with _refresh_lock:
        if _refresh_finished >= wanted:  # während des Wartens hat ein späterer Abruf schon alles geholt
            return
        _refresh_started += 1
        gen = _refresh_started
        try:
            await _refresh()
        finally:
            _refresh_finished = gen


async def _deliver() -> None:
    """Zustandswechsel auswerten und melden. Läuft außerhalb des Abruf-Locks: Ein hängender Mailserver oder ein
    langsamer Push-Dienst hält weder den nächsten Abruf noch Schreibaktionen auf."""
    try:
        await check_transitions()
        await check_sec_overdue()
    except Exception:
        log.exception("Push-Auswertung fehlgeschlagen")
    try:
        await check_source_outage()
    except Exception:
        log.exception("Quellen-Auswertung fehlgeschlagen")


def _schedule_delivery() -> None:
    """Nie zwei Auswertungen gleichzeitig (sonst doppelte Meldungen). Läuft noch eine, wertet der nächste Abruf den
    dann aktuellen Stand aus – gemerkt wird ohnehin erst nach Zustellung."""
    global _deliver_task
    if _deliver_task and not _deliver_task.done():
        return
    _deliver_task = asyncio.create_task(_deliver())


async def deliveries_done() -> None:
    """Auf eine laufende Auswertung warten (Tests, Herunterfahren)."""
    if _deliver_task and not _deliver_task.done():
        await asyncio.shield(_deliver_task)


def refresh_soon(delay: float) -> None:
    """Abruf in `delay` Sekunden anstoßen (z. B. nach einem Ingest), mit gehaltener Task-Referenz."""

    def start():
        t = asyncio.create_task(refresh())
        _bg_tasks.add(t)
        t.add_done_callback(_bg_tasks.discard)

    asyncio.get_running_loop().call_later(delay, start)


async def _refresh() -> None:
    global cfg, _last_refresh
    _last_refresh = time.monotonic()
    try:
        cfg = config.load()
        if cfg["_problems"]:
            state["errors"]["checks.yaml"] = "; ".join(cfg["_problems"][:5])
        else:
            state["errors"].pop("checks.yaml", None)  # repariert → Warnung weg
    except Exception as exc:
        state["errors"]["checks.yaml"] = str(exc)
    if DEMO:
        from . import demo

        demo.apply(state, updates, flags, events, now())
        state["generated"] = now().isoformat(timespec="seconds")
        return
    await bootstrap.ensure(CREDS)
    async with httpx.AsyncClient(timeout=15, limits=NO_KEEPALIVE) as cli:
        jobs = {
            "healthchecks": fetch_checks(cli) if CREDS.hc_api_key else None,
            "beszel": fetch_hosts(cli) if CREDS.beszel_user else None,
        }
        for name, coro in jobs.items():
            if coro is None:
                state["errors"][name] = CREDS.errors.get(name, "nicht konfiguriert")
                continue
            try:
                result = await coro
                state["checks" if name == "healthchecks" else "hosts"] = result
                state["errors"].pop(name, None)
            except Exception as exc:
                state["errors"][name] = f"nicht erreichbar: {type(exc).__name__} {exc}".strip()
                log.warning("%s: %s %s", name, type(exc).__name__, exc)
                if name == "healthchecks" and isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403):
                    CREDS.hc_rejected = True
                if (
                    name == "beszel"
                    and isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code in (400, 401, 403)
                    and not E("BESZEL_USER")
                ):
                    # Gespeicherter App-Zugang gilt nicht mehr (z. B. Beszel-Daten zurückgespielt): neu einrichten lassen
                    log.warning("Beszel: App-Zugang abgelehnt – wird beim nächsten Abruf neu eingerichtet")
                    CREDS.beszel_user = CREDS.beszel_pass = ""
        if "healthchecks" not in state["errors"]:
            try:
                await ensure_job_alert_mode()
                await ensure_heartbeat()
            except Exception as exc:
                log.warning("Job-Alarme/Lebenszeichen einrichten: %s", exc)
        await ensure_alerts()
        _schedule_delivery()
        for name, url, tid, sec, check in PBS_TARGETS:
            try:
                state["pbs"][name] = await fetch_pbs(name, url, tid, sec, check)
            except Exception as exc:
                if isinstance(exc, ValueError):
                    log.warning("%s", exc)
                prev = state["pbs"].get(name, {})
                state["pbs"][name] = {**prev, "online": False, "running": []}  # offline: keine "laufenden" Tasks anzeigen
        watch_cfg = json.dumps(cfg.get("watch_images"), sort_keys=True)
        if digest_state.get("watch_checked") != now().date().isoformat() or digest_state.get("watch_cfg") != watch_cfg:
            try:
                await check_watch_images(cli)
            except Exception as exc:
                log.warning("watch_images: %s", exc)
            digest_state["watch_checked"] = now().date().isoformat()
            digest_state["watch_cfg"] = watch_cfg
            _save("digest.json", digest_state)
    state["generated"] = now().isoformat(timespec="seconds")
    await ping_heartbeat()


# ---------------------------------------------------------------- Job-Alarme: Modus, Lebenszeichen, Quellen
HEARTBEAT_NAME, HEARTBEAT_SLUG = "quietboard/app", "quietboard-app"
SOURCE_ALERT_MIN = 15  # so lange darf eine Quelle (Healthchecks, Beszel) gestört sein, bevor gemeldet wird
SOURCES_WATCHED = ("healthchecks", "beszel")


async def ensure_job_alert_mode() -> None:
    """Beim ersten Start mit dieser Version festlegen, wer Job-Ausfälle meldet.
    QuietBoard ("app"), wenn Healthchecks nur die eigene Integration „E-Mail“ hat und kein Job Kanäle trägt (neue
    Installation) – sonst bleibt es bei Healthchecks ("hc"), damit sich bei übernommenen Installationen nichts
    ändert und nichts doppelt kommt. Umstellen: System → Benachrichtigungen."""
    if STORE.get_setting("job_alerts") in ("app", "hc"):
        return
    chans = (await _hc("GET", "/api/v3/channels/")).json()["channels"]
    foreign = [c for c in chans if not (c.get("kind") == "email" and c.get("name") == "E-Mail")]
    checks = (await _hc("GET", "/api/v3/checks/")).json()["checks"]
    assigned = [c for c in checks if c.get("channels") and "src:app" not in c.get("tags", "")]
    mode = "hc" if foreign or assigned else "app"
    STORE.set_setting("job_alerts", mode)
    log.info(
        "Job-Alarme über: %s (%d weitere Integrationen, %d Jobs mit Kanälen)",
        "Healthchecks" if mode == "hc" else "QuietBoard",
        len(foreign),
        len(assigned),
    )


async def ensure_heartbeat() -> None:
    """Check quietboard/app anlegen: QuietBoard pingt ihn bei jedem Abruf. Bleibt der Ping aus, meldet Healthchecks
    selbst über seine Integrationen – so fällt auch ein Ausfall von QuietBoard auf. Fehlt er (gelöscht, Healthchecks
    neu aufgesetzt), wird er neu angelegt. Abschalten: HEARTBEAT=0 in .env."""
    if state.get("heartbeat") or not (CREDS.hc_api_key and CREDS.hc_ping_key) or E("HEARTBEAT", "1") == "0":
        return
    if STORE.get_setting("heartbeat_created"):
        log.warning("Lebenszeichen %s fehlt in Healthchecks – lege es neu an (abschalten: HEARTBEAT=0)", HEARTBEAT_NAME)
    body = {
        "name": HEARTBEAT_NAME,
        "slug": HEARTBEAT_SLUG,
        "tags": "host:quietboard typ:wartung prio:kritisch src:app",
        "desc": tr("Lebenszeichen von QuietBoard. Wird rot, wenn die App nicht mehr läuft."),
        "timeout": 300,
        "grace": 600,
        "channels": "*",  # alle Integrationen von Healthchecks: der einzige Alarm, der ohne QuietBoard funktioniert
        "unique": ["slug"],
    }
    c = (await _hc("POST", "/api/v3/checks/", json=body)).json()
    STORE.set_setting("heartbeat_created", True)
    state["heartbeat"] = {"uuid": c.get("uuid") or c.get("unique_key"), "status": c.get("status"), "last_ping": None}
    log.info("Lebenszeichen %s in Healthchecks angelegt", HEARTBEAT_NAME)


async def ping_heartbeat() -> None:
    if not (state.get("heartbeat") and CREDS.hc_ping_key) or DEMO:
        return
    try:
        async with httpx.AsyncClient(timeout=10, limits=NO_KEEPALIVE) as cli:
            await cli.post(f"{HC_URL}/ping/{CREDS.hc_ping_key}/{HEARTBEAT_SLUG}", content=APP_VERSION.encode())
    except Exception as exc:
        log.warning("Lebenszeichen nicht gesendet: %s", exc)


SETUP_PENDING = ("Einrichtung ausstehend", "nicht konfiguriert")  # noch nicht eingerichtet: kein Ausfall


def source_error(name: str) -> str | None:
    """Störung einer Quelle – ohne „noch nicht eingerichtet“ (das zeigt der Einrichtungsassistent)."""
    err = state["errors"].get(name)
    return None if not err or err.startswith(SETUP_PENDING) else err


async def check_source_outage() -> None:
    """Healthchecks oder Beszel länger als SOURCE_ALERT_MIN gestört → einmal melden, bei Rückkehr Entwarnung."""
    track = state.setdefault("error_since", {})
    t = now()
    for name in SOURCES_WATCHED:
        err = source_error(name)
        entry = track.get(name)
        if err and not entry:
            track[name] = {"since": t.isoformat(timespec="seconds"), "alerted": False}
        elif err and not entry["alerted"]:
            minutes = (t - dt.datetime.fromisoformat(entry["since"])).total_seconds() / 60
            if minutes >= SOURCE_ALERT_MIN and await send_signal(
                "🟠 " + tr("{q} gestört seit {m} min", q=name, m=int(minutes)) + f"\n{err[:300]}",
                dedup_key=f"src:{name}",
                fp="down",
                url="/?t=sy",
            ):
                entry["alerted"] = True
        elif not err and entry:
            track.pop(name)
            if entry["alerted"]:
                await send_signal("✅ " + tr("{q} wieder erreichbar", q=name), dedup_key=f"src:{name}", fp="up", url="/?t=sy")


# ---------------------------------------------------------------- Auswertung
def host_cfg(name: str) -> dict:
    return (cfg.get("hosts") or {}).get(name, {})


def _overdue(i: dict) -> bool:
    try:
        return bool(i.get("security")) and (now() - dt.datetime.fromisoformat(i["since"])).total_seconds() > SEC_GRACE_H * 3600
    except Exception:
        return False


def host_updates() -> list[dict]:
    """Updates je Host zusammengefasst, sortiert nach Dringlichkeit."""
    hosts: dict = {}

    def h_(name):
        return hosts.setdefault(
            name, {"host": name, "packages": 0, "security": 0, "sec_overdue": 0, "sec_overdue_pkgs": [], "kinds": [], "reboot": False}
        )

    for u in updates.values():
        h = h_(u["host"])
        h["packages"] += len(u["items"])
        if u["kind"] not in h["kinds"]:  # z. B. mehrere Docker-Image-Berichte → ein Schild „docker“
            h["kinds"].append(u["kind"])
        for i in u["items"]:
            if i.get("security"):
                h["security"] += 1
                if _overdue(i):
                    h["sec_overdue"] += 1
                    h["sec_overdue_pkgs"].append(i["pkg"])
    for name, f in flags.items():
        if f.get("reboot"):
            h_(name)["reboot"] = True
    return sorted(hosts.values(), key=lambda h: (-h["sec_overdue"], -h["security"], -int(h["reboot"]), -h["packages"], h["host"]))


def report_problems() -> dict[str, str]:
    """Hosts, deren Update-Bericht fehlschlug oder seit REPORT_STALE_H nicht kam (nur dauerhaft laufende, bekannte Hosts)."""
    out = {}
    known = {h["name"] for h in state["hosts"] if host_extra(h["name"])["always_on"]}
    limit = now() - dt.timedelta(hours=REPORT_STALE_H)
    for name, f in flags.items():
        if f.get("report_error"):
            out[name] = tr("Fehler beim Prüfen: {msg}", msg=f["report_error"]["msg"])
            continue
        last = max(f.get("reported") or "", f.get("checked") or "")
        if name in known and last:
            try:
                if dt.datetime.fromisoformat(last) < limit:
                    out[name] = tr("veraltet, letzter Bericht {t}", t=last[:16].replace("T", " "))
            except ValueError:
                pass
    return out


async def check_sec_overdue() -> None:
    """Einmalige Meldung, wenn Security-Updates länger als SEC_GRACE_H offen sind (Automatik hat nicht gegriffen)."""
    overdue = {h["host"]: h for h in host_updates() if h["sec_overdue"]}
    changed = False
    for name, h in overdue.items():
        sig = ",".join(sorted(h["sec_overdue_pkgs"]))
        f = flags.setdefault(name, {})
        if f.get("sec_alerted") != sig:
            sent = await send_signal(
                "🟠 "
                + tr("{name}: {n} Security-Update(s) seit über {h} h offen", name=name, n=h["sec_overdue"], h=SEC_GRACE_H)
                + "\n"
                + ", ".join(h["sec_overdue_pkgs"][:6]),
                url="/?t=up",
            )
            if sent or not channels_configured():  # erst nach Zustellung merken – sonst nächster Abruf erneut
                f["sec_alerted"] = sig
                changed = True
    for name, f in flags.items():
        if f.get("sec_alerted") and name not in overdue:
            f.pop("sec_alerted")
            changed = True
    if changed:
        _save("flags.json", flags)


def attention() -> list[dict]:
    items = []
    for c in state["checks"]:
        if c["status"] in ("down", "grace"):
            items.append(
                {
                    "level": "bad" if c["status"] == "down" else "warn",
                    "kind": "check",
                    "title": c["name"],
                    "detail": tr("überfällig/fehlgeschlagen") if c["status"] == "down" else tr("Karenzzeit läuft"),
                    "uuid": c["uuid"],
                }
            )
    for h in state["hosts"]:
        if host_extra(h["name"])["always_on"] and h["status"] not in ("up", "paused"):
            items.append({"level": "bad", "kind": "host", "title": tr("{name} offline", name=h["name"]), "detail": h["status"]})
        if (h.get("disk") or 0) >= 90:
            items.append({"level": "warn", "kind": "host", "title": f"{h['name']} · Disk", "detail": f"{h['disk']:.0f} %"})
    for h in host_updates():
        if h["sec_overdue"]:
            items.append(
                {
                    "level": "bad",
                    "kind": "update",
                    "title": tr("{host} · Security-Update überfällig", host=h["host"]),
                    "detail": tr("seit über {h} h offen: {pkgs}", h=SEC_GRACE_H, pkgs=", ".join(h["sec_overdue_pkgs"][:3])),
                }
            )
    for name, msg in report_problems().items():
        items.append({"level": "warn", "kind": "update", "title": tr("{host} · Update-Bericht", host=name), "detail": msg})
    cutoff = now() - dt.timedelta(hours=24)
    for ev in events:
        # Als Zeitpunkt vergleichen, nicht als Text: um die Zeitumstellung (+01:00/+02:00) läge der Text bis 1 h daneben
        if _ts(ev["ts"]) < cutoff:
            continue  # nicht break: die Liste ist nicht garantiert sortiert (Demo, Import)
        # Alle Quellen (pve, pbs, notify, dockhand, nas, synology, …); Beszel-Meldungen stecken schon im Host-Status
        if ev["prio"] in ("kritisch", "normal") and ev["source"] != "beszel":
            items.append({"level": "warn", "kind": "event", "title": ev["title"], "detail": ev["message"][:300]})
    for name in SOURCES_WATCHED:  # ohne Quelle ist „alles grün“ keine Aussage
        if source_error(name):
            items.insert(
                0, {"level": "bad", "kind": "source", "title": tr("{q} nicht erreichbar", q=name), "detail": state["errors"][name][:200]}
            )
    return items


def _ts(value: str) -> dt.datetime:
    """Zeitstempel aus Ereignissen/Beszel lesen; ohne Zeitzone gilt UTC (PocketBase), Unlesbares als sehr alt."""
    try:
        t = dt.datetime.fromisoformat(str(value).replace(" ", "T").replace("Z", "+00:00"))
    except ValueError:
        return dt.datetime.min.replace(tzinfo=dt.UTC)
    return t if t.tzinfo else t.replace(tzinfo=dt.UTC)


def summary() -> dict:
    checks = state["checks"]
    ok = sum(1 for c in checks if c["status"] in ("up", "started", "new", "paused"))
    # Alle Hosts zählen, außer solchen mit Zeitfenster (checks.yaml: always_on: false)
    hosts = [h for h in state["hosts"] if host_extra(h["name"])["always_on"]]
    up = sum(1 for h in hosts if h["status"] == "up")
    hu = host_updates()
    return {
        "checks_ok": ok,
        "checks_total": len(checks),
        "hosts_up": up,
        "hosts_total": len(hosts),
        "updates": sum(h["packages"] for h in hu),
        "security": sum(h["security"] for h in hu),
        "sec_overdue": sum(h["sec_overdue"] for h in hu),
        "upd_hosts": sum(1 for h in hu if h["packages"]),
        "reboot_hosts": sum(1 for h in hu if h["reboot"]),
    }


def digest_text() -> str:
    s = summary()
    att = attention()
    head = (
        "☀️ " + SITE_NAME + " " + now().strftime("%H:%M") + " – " + (tr("alles grün") if not att else tr("{n} Punkt(e) offen", n=len(att)))
    )
    lines = [head]
    for a in att[:8]:
        lines.append(("🔴 " if a["level"] == "bad" else "🟡 ") + f"{a['title']}: {a['detail']}")
    lines.append(f"Jobs {s['checks_ok']}/{s['checks_total']} · Hosts {s['hosts_up']}/{s['hosts_total']}")
    for h in state["hosts"]:  # Hosts mit Zeitfenster (always_on: false): wann zuletzt gesehen
        if not host_extra(h["name"])["always_on"] and h.get("updated"):
            lines.append(tr("{name} zuletzt gesehen: {t}", name=h["name"], t=alerts.when(h["updated"], now())))
    lines.append(
        tr("Updates: {h} Hosts · {p} Pakete · Security {s}", h=s["upd_hosts"], p=s["updates"], s=s["security"])
        + (tr(" (überfällig {n})", n=s["sec_overdue"]) if s["sec_overdue"] else "")
        + (tr(" · Neustart nötig: {n}", n=s["reboot_hosts"]) if s["reboot_hosts"] else "")
    )
    if state["errors"]:
        lines.append("⚠️ " + tr("Quellen: {q}", q=", ".join(state["errors"])))
    hb = state.get("heartbeat") or {}
    if hb and hb.get("status") == "down":
        lines.append("⚠️ " + tr("Lebenszeichen {n} war ausgefallen", n=HEARTBEAT_NAME))
    return "\n".join(lines)


# ---------------------------------------------------------------- Hintergrund
async def poller() -> None:
    while True:
        try:
            await refresh()
        except Exception:
            log.exception("refresh fehlgeschlagen")
        try:
            await remote_expire()
        except Exception:
            log.exception("Fernupdates: Ablauf prüfen fehlgeschlagen")
        await asyncio.sleep(POLL)


DIGEST_WINDOW_MIN = 120  # nach der eingestellten Zeit höchstens so lange nachholen (z. B. nach einem Neustart)


def digest_due(t: str, current: dt.datetime, sent_on: str | None) -> bool:
    """Morgenmeldung fällig? Nur im Fenster [t, t + 2 h] und höchstens einmal am Tag –
    sonst käme nach einer Installation am Abend sofort eine "Morgenmeldung"."""
    try:
        hh, mm = (int(x) for x in t.split(":"))
    except ValueError:
        hh, mm = 7, 0
    start = current.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return sent_on != current.date().isoformat() and start <= current < start + dt.timedelta(minutes=DIGEST_WINDOW_MIN)


DIGEST_RETRY_MIN = (5, 15, 30)  # Wartezeit nach dem 1., 2., 3.+ gescheiterten Versuch


async def digest_loop() -> None:
    """Morgenmeldung im Fenster nach der eingestellten Zeit. Stellt kein Kanal zu, wird nicht alle 30 s neu versucht
    (Log voller Warnungen, je Versuch bis zu 20 s SMTP), sondern nach 5, 15, 30 min; ohne Kanal gar nicht."""
    failed, retry_at = 0, 0.0
    while True:
        try:
            t = STORE.get_setting("digest_time") or config._hhmm((cfg.get("settings") or {}).get("digest_time", "07:00"))
            today = now().date().isoformat()
            due = digest_due(t, now(), digest_state.get("sent")) and state["generated"]
            if not due:
                failed, retry_at = 0, 0.0
            elif channels_configured() and time.monotonic() >= retry_at:
                if await send_signal(digest_text()):
                    digest_state["sent"] = today
                    _save("digest.json", digest_state)
                    failed = 0
                else:
                    retry_at = time.monotonic() + 60 * DIGEST_RETRY_MIN[min(failed, len(DIGEST_RETRY_MIN) - 1)]
                    failed += 1
        except Exception:
            log.exception("Morgenmeldung fehlgeschlagen")
        await asyncio.sleep(30)


def log_setup_problems() -> list[dict]:
    """Fehlende Pflichtwerte und Rechte-Probleme – im Log und im Einrichtungsassistenten."""
    found = engines.problems()
    for p in found:
        log.error("Einrichtung: %s – beheben: %s", p["text"].format(key=p["key"], what=p["what"]), p["fix"])
    return found


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    if not engines.hc_remote():
        try:
            engines.write_hc_files()
        except OSError as exc:
            log.error("Startskript für Healthchecks nicht ablegbar (%s): %s", engines.SETUP_DIR, exc)
    log_setup_problems()
    STORE.ensure_setup_code()
    tasks = [asyncio.create_task(poller()), asyncio.create_task(digest_loop())]
    yield
    for t in tasks:
        t.cancel()


SESSION_COOKIE = "qb_session"
# Ohne Anmeldung erreichbar: Gesundheitsprüfung, Ingest/Installer (eigener Token), Anmeldeseiten und statische Dateien
PUBLIC_PATHS = (
    "/healthz",
    "/login",
    "/setup",
    "/invite",
    "/sw.js",
    "/manifest.webmanifest",
    "/api/auth/state",
    "/api/auth/login",
    "/api/auth/setup",
    "/api/auth/invite",
    "/api/auth/invite/info",
)
PUBLIC_PREFIXES = ("/api/ingest/", "/api/install/", "/static/")
UNSAFE = ("POST", "PUT", "PATCH", "DELETE")


def _is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def _route_guard(request: Request) -> None:
    """Zweite Verteidigungslinie je Route: entscheidet nach der Route, die der Router tatsächlich gewählt hat –
    unabhängig davon, was die Middleware gesehen hat. Nicht öffentliche Routen brauchen einen angemeldeten Benutzer."""
    route = request.scope.get("route")
    if _is_public(getattr(route, "path", "")):
        return
    if not getattr(request.state, "user", None):
        raise HTTPException(401, "Anmeldung erforderlich")


app = FastAPI(title="Status", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan, dependencies=[Depends(_route_guard)])


# ---------------------------------------------------------------- Zugriffsschutz
_jwk = jwt.PyJWKClient(f"https://{ACCESS_TEAM}.cloudflareaccess.com/cdn-cgi/access/certs") if ACCESS_TEAM else None
# Zusätzliche Adressen, unter denen die Oberfläche aufgerufen wird (nur nötig, wenn ein Proxy den Host-Header ändert)
PUBLIC_ORIGIN_HOSTS = {urlparse(o.strip()).netloc for o in E("PUBLIC_ORIGINS", "").split(",") if o.strip()}


def _access_user(request: Request) -> dict | None:
    """Cloudflare Access als vorgeschaltete Anmeldung (optional): gültiges JWT = Admin."""
    token = request.headers.get("cf-access-jwt-assertion") or request.cookies.get("CF_Authorization")
    if not (_jwk and ACCESS_AUD and token):
        return None
    try:
        key = _jwk.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=ACCESS_AUD, issuer=f"https://{ACCESS_TEAM}.cloudflareaccess.com")
        return {"id": 0, "email": claims.get("email", "access"), "name": "", "role": "admin", "via": "access"}
    except Exception as exc:
        log.warning("Access-JWT abgelehnt: %s", exc)
        return None


def _same_origin(request: Request) -> bool:
    """Schutz gegen fremde Seiten, die im Namen des Browsers schreiben (CSRF).

    Sec-Fetch-Site setzt der Browser selbst (fremde Seiten können es nicht fälschen) – das gilt zuerst und funktioniert
    auch hinter Proxys, die den Host-Header ändern. Ältere Browser: Origin/Referer gegen Host (bzw. X-Forwarded-Host
    eines vertrauten Proxys oder PUBLIC_ORIGINS). Ganz ohne Herkunftsangabe: ablehnen."""
    sfs = request.headers.get("sec-fetch-site")
    if sfs:
        return sfs in ("same-origin", "none")
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin:
        return False
    allowed = {request.headers.get("host", ""), request.scope.get("qb_forwarded_host", "")} | PUBLIC_ORIGIN_HOSTS
    return urlparse(origin).netloc in allowed - {""}


def _has_body(request: Request) -> bool:
    return request.headers.get("content-length", "0") not in ("", "0") or "transfer-encoding" in request.headers


WARNINGS: dict = {}  # einmalige Betriebshinweise für System → Übersicht (z. B. nicht eingetragener Proxy)


@app.middleware("http")
async def access_guard(request: Request, call_next):
    # Nicht request.url.path: die URL setzt Starlette aus dem Host-Header zusammen – ein Header wie
    # "Host: x/healthz?" ließe den Wächter einen öffentlichen Pfad sehen. scope["path"] ist, was der Router bedient.
    path = request.scope["path"]
    request.state.user = None
    if request.scope.get("qb_untrusted_forward") and not WARNINGS.get("untrusted_proxy"):
        WARNINGS["untrusted_proxy"] = request.scope.get("qb_peer") or "?"
        log.warning(
            "Anfrage über einen Proxy (%s), der nicht in TRUSTED_PROXIES steht: X-Forwarded-* werden ignoriert, die "
            "Verbindung gilt als http (Cookies ohne Secure, Adressen mit http://). Proxy eintragen – Doku: Netzwerk.",
            WARNINGS["untrusted_proxy"],
        )
    if _is_public(path):
        return await call_next(request)
    if ALLOW_NO_AUTH:
        # Ohne Anmeldung (nur für Tests/Demo): Browser-Anfragen fremder Seiten trotzdem abweisen – sonst könnte jede
        # Webseite über den Browser eines Nutzers im LAN Admin-Aktionen auslösen. Skripte ohne Origin dürfen.
        if (
            request.method in UNSAFE
            and (request.headers.get("origin") or request.headers.get("sec-fetch-site"))
            and not _same_origin(request)
        ):
            return JSONResponse({"detail": "Anfrage von fremder Seite abgelehnt"}, status_code=403)
        request.state.user = {"id": 0, "email": "ohne-anmeldung", "name": "", "role": "admin", "via": "none"}
        return await call_next(request)
    user = _access_user(request)
    bearer = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if user is None and bearer.startswith("qb_"):
        user = STORE.token_user(bearer)  # API-Token: kein Cookie, daher keine CSRF-Prüfung nötig
        if user is None:
            return JSONResponse({"detail": "API-Token ungültig oder widerrufen"}, status_code=401)
    if user is None:
        user = STORE.session_user(request.cookies.get(SESSION_COOKIE))
    if user is None:
        if request.method == "GET" and not path.startswith("/api/"):
            return RedirectResponse("/setup" if not STORE.has_users() else "/login", status_code=303)
        return JSONResponse({"detail": "Anmeldung erforderlich", "setup": not STORE.has_users()}, status_code=401)
    # Sitzungs-Cookie und Cloudflare Access schickt der Browser von selbst mit – auch für fremde Seiten. Deshalb für
    # schreibende Anfragen Herkunft prüfen und nur JSON annehmen (ein Formular einer fremden Seite kann kein JSON senden).
    if user.get("via") != "token" and request.method in UNSAFE:
        if not _same_origin(request):
            log.warning(
                "Schreibende Anfrage abgelehnt (Herkunft): %s %s, Origin=%s, Host=%s, Sec-Fetch-Site=%s",
                request.method,
                path,
                request.headers.get("origin", "-"),
                request.headers.get("host", "-"),
                request.headers.get("sec-fetch-site", "-"),
            )
            return JSONResponse({"detail": "Anfrage von fremder Seite abgelehnt"}, status_code=403)
        if _has_body(request) and not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"detail": "Nur JSON erlaubt"}, status_code=415)
    request.state.user = user
    return await call_next(request)


# Vor allem anderen (äußerste Schicht): vertraute Proxys, Größenlimit, Sicherheits-Header
app.add_middleware(
    security.ShieldMiddleware,
    trusted=security.TrustedProxies(E("TRUSTED_PROXIES", "cloudflared")),
    cloudflare=security.TrustedProxies(E("CLOUDFLARE_PROXIES", "cloudflared")),
)
security.install_log_filter()


class UserError(HTTPException):
    """Fehler mit Text-Vorlage und Werten: `detail` bleibt ein fertiger (deutscher) Text für Skripte, dazu kommen
    `msg` (Vorlage) und `args`, damit die Oberfläche auch zusammengesetzte Texte übersetzen kann."""

    def __init__(self, status_code: int, template: str, /, **args):
        super().__init__(status_code, template.format(**args))
        self.msg, self.msg_args = template, {k: str(v) for k, v in args.items()}


@app.exception_handler(UserError)
async def _user_error(request: Request, exc: UserError):
    return JSONResponse({"detail": exc.detail, "msg": exc.msg, "args": exc.msg_args}, status_code=exc.status_code)


def require_admin(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user or user.get("role") != "admin":
        raise HTTPException(403, "Nur für Admins")
    return user


def legacy_ingest_allowed() -> bool:
    """Gemeinsames INGEST_TOKEN (alle Hosts) – gilt, bis der Admin es unter System abschaltet."""
    return bool(STORE.get_setting("legacy_ingest_token", True))


legacy_use: dict = _load("legacy_use.json", {})  # "<ip> <pfad>" -> letzte Nutzung des gemeinsamen Tokens


def _note_legacy(request: Request) -> None:
    peer = request.scope.get("qb_peer") or (request.client.host if request.client else "?")
    path = security.mask_tokens(request.url.path)
    key = f"{peer} {path}"
    t = now().isoformat(timespec="seconds")
    if (legacy_use.get(key) or "")[:13] != t[:13]:  # höchstens einmal pro Stunde speichern
        legacy_use[key] = t
        for k in sorted(legacy_use, key=legacy_use.get)[:-100]:
            legacy_use.pop(k)
        _save("legacy_use.json", legacy_use)


def _identity(*given: str) -> dict | None:
    """Wer meldet? {"kind": "host", "host": name} | {"kind": "installer"} | {"kind": "legacy"} oder None.
    Das gemeinsame Token wird zeitkonstant verglichen; Host- und Installer-Tokens nur als Hash gespeichert."""
    for g in given:
        if not g:
            continue
        host = STORE.host_for_token(g)
        if host:
            return {"kind": "host", "host": host}
        if STORE.installer_ok(g):
            return {"kind": "installer"}
    if INGEST_TOKEN and legacy_ingest_allowed():
        want = INGEST_TOKEN.encode()
        if any([hmac.compare_digest(g.encode(), want) for g in given if g]):
            return {"kind": "legacy"}
    return None


def require_token(request: Request, *, installer: bool = False) -> dict:
    """Ingest-Zugang: Token per Bearer-Header, X-Token-Header oder ?token= (für Absender ohne eigene Header, z. B. Bridges).
    Installer-Tokens gelten nur dort, wo `installer=True` (Host-Installer und Anmeldung)."""
    candidates = (
        request.headers.get("authorization", "").removeprefix("Bearer ").strip(),
        request.headers.get("x-token", ""),
        request.query_params.get("token", ""),
    )
    who = _identity(*candidates)
    if not who or (who["kind"] == "installer" and not installer):
        raise HTTPException(401, "Token fehlt oder falsch")
    if who["kind"] == "legacy":
        _note_legacy(request)
    return who


def _token_ok(*given: str, request: Request | None = None) -> bool:
    """Für den Token im Pfad (Bridge): gemeinsames Token oder Host-Token. Nutzung des gemeinsamen Tokens wird wie
    bei `require_token` vermerkt, damit die Liste vor dem Abschalten auch Bridges zeigt."""
    who = _identity(*given)
    if who and who["kind"] == "legacy" and request is not None:
        _note_legacy(request)
    return bool(who) and who["kind"] != "installer"


_BESZEL_PEERS = security.TrustedProxies(BESZEL_HOST)  # Name → IPs, im Hintergrund aufgelöst (keine DNS-Wartezeit)


def _beszel_ips() -> set[str]:
    return _BESZEL_PEERS.ips()


async def require_beszel(request: Request) -> None:
    """Beszel-Webhook: nur vom Beszel-Container (per Namensauflösung), aus INTERNAL_NETS oder mit Ingest-Token.
    Ein pauschales "privates Netz" reicht nicht – sonst dürfte jedes Gerät im LAN Meldungen einspielen.
    Geprüft wird die echte Gegenstelle der Verbindung, nie eine weitergeleitete Adresse (X-Forwarded-For)."""
    client = request.scope.get("qb_peer") or (request.client.host if request.client else "")
    await _BESZEL_PEERS.ready()
    if client and client in _beszel_ips():
        return
    try:
        if any(ipaddress.ip_address(client) in n for n in INTERNAL_NETS):
            return
    except ValueError:
        pass
    require_token(request)


# ---------------------------------------------------------------- API
@app.get("/healthz")
async def healthz():
    age = None
    if state["generated"]:
        age = (now() - dt.datetime.fromisoformat(state["generated"])).total_seconds()
    ok = age is not None and age < POLL * 5
    return JSONResponse({"ok": ok, "age": age, "errors": list(state["errors"])}, status_code=200 if ok else 503)


_PRIV = re.compile(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.)|\.(lokal|local|lan|fritz\.box|home\.arpa)$|\.lokal\.|^[^.]+$")


def host_settings() -> dict:
    """In der Oberfläche gesetzte Host-Einstellungen {name: {always_on, links: [{label, url}]}}."""
    return STORE.get_setting("hosts", {}) or {}


def host_extra(beszel_name: str, gui: dict | None = None) -> dict:
    """always_on und Weblinks: Oberfläche (settings.hosts) vor checks.yaml (hosts.<name>.url: str oder {Label: URL})."""
    conf = next((v for v in (cfg.get("hosts") or {}).values() if v.get("beszel") == beszel_name), {})
    g = (host_settings() if gui is None else gui).get(beszel_name, {})
    url = conf.get("url") or {}
    if isinstance(url, str):
        url = {"Weboberfläche": url}
    if not isinstance(url, dict):
        url = {}
    if "links" in g:
        url = {li["label"]: li["url"] for li in g["links"]}
    links = []
    for label, u in url.items():
        if not _URL.fullmatch(str(u)):  # nur http(s) – auch aus checks.yaml
            continue
        hostpart = re.sub(r"^\w+://", "", str(u)).split("/")[0].split(":")[0]
        links.append({"label": str(label), "url": str(u), "vpn": bool(_PRIV.search(hostpart))})
    return {"always_on": g.get("always_on", conf.get("always_on", True)), "links": links, "custom": bool(g)}


def engine_links(request: Request) -> dict:
    """Adressen von Healthchecks und Beszel für Links in der Oberfläche. Ohne HC_PUBLIC_URL/BESZEL_PUBLIC_URL in .env:
    derselbe Name, unter dem die App gerade geöffnet ist, mit den Standard-Ports."""
    host = request.url.hostname or "localhost"
    host = f"[{host}]" if ":" in host else host
    return {
        "hc": HC_PUBLIC or f"http://{host}:{E('HC_PORT', '8000')}",
        "beszel": BESZEL_PUBLIC or f"http://{host}:{E('BESZEL_PORT', '8090')}",
    }


@app.get("/api/state")
async def api_state(request: Request, fresh: int = 0):
    """fresh=1 (Knopf ↻): Daten sofort neu holen statt bis zur nächsten Abfrage zu warten – höchstens alle 10 s."""
    if fresh and not DEMO:
        if time.monotonic() - _last_refresh >= 10:
            await refresh()
        elif _refresh_lock.locked():
            await refresh()  # wartet auf den laufenden Abruf
    hs = host_settings()
    return {
        "generated": state["generated"],
        "summary": summary(),
        "attention": attention(),
        "checks": state["checks"],
        "hosts": [{**h, **host_extra(h["name"], hs)} for h in state["hosts"]],
        "pbs": state["pbs"],
        "updates": sorted(updates.values(), key=lambda u: (u["kind"], u["host"])),
        "host_updates": host_updates(),
        "remote": remote_overview(),
        "host_scripts": host_scripts_info(),
        "events": events[:40],
        "errors": state["errors"],
        "links": engine_links(request),
    }


HOST_FILES = (
    "hc",
    "updates-report",
    "updates-report.service",
    "updates-report.timer",
    "qb-remote",
    "qb-remote.service",
    "qb-remote.timer",
    "unattended-security.sh",
    "install-host.sh",
    "synology-setup.sh",
    "dsm-report",
)


def _sh_quote(v: str) -> str:
    return "'" + v.replace("'", "'\\''") + "'"


_LOCAL_NAMES = ("localhost", "127.0.0.1", "::1")
# Adresse der App für Hosts: nur Schema, Name und Port – sie landet in einem Shell-Befehl
_HOST_URL = re.compile(r"https?://(?:[A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\])(?::[0-9]{1,5})?")


def host_url() -> str:
    """Eigene Adresse für Hosts (System → Host hinzufügen oder HOST_URL in .env). Nötig, wenn die App im Browser unter
    einer Adresse läuft, die Hosts nicht erreichen, z. B. hinter Cloudflare Access."""
    u = str(STORE.get_setting("host_url") or E("HOST_URL", "")).strip().rstrip("/")
    return u if _HOST_URL.fullmatch(u) else ""


def hosts_base(request: Request) -> str:
    return host_url() or str(request.base_url).rstrip("/")


def hub_url(base: str) -> str:
    """Beszel, wie die Agents es erreichen. Mit eigener Adresse für Hosts gilt deren Name: BESZEL_PUBLIC_URL ist dann
    die Adresse für den Browser. Bei https bleibt BESZEL_PUBLIC_URL, dort passt der Standard-Port nicht."""
    u = urlparse(base)
    name = f"[{u.hostname}]" if ":" in (u.hostname or "") else u.hostname
    if BESZEL_PUBLIC and not (host_url() and u.scheme == "http"):
        return BESZEL_PUBLIC
    return f"{u.scheme}://{name}:{E('BESZEL_PORT', '8090')}"


def ping_base(base: str) -> str:
    """Ping-Adresse von Healthchecks, wie die Hosts sie erreichen. HC_PING_ENDPOINT gewinnt – außer es zeigt auf
    localhost: Das gilt auf jedem Host für ihn selbst, alle Pings gingen ins Leere (Review 3b-N6). Dann wie die
    Adresse, unter der die App gerade aufgerufen wurde, Port 8000."""
    p = E("HC_PING_ENDPOINT", "").rstrip("/")
    if p and urlparse(p).hostname not in _LOCAL_NAMES:
        return p
    if p:
        log.warning("HC_PING_ENDPOINT zeigt auf localhost – Hosts bekommen stattdessen die Adresse der App (Port 8000)")
    host = urlparse(base).hostname or ""
    allowed = [h.strip().lower() for h in E("HC_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if allowed and "*" not in allowed and host.lower() not in allowed and not WARNINGS.get("hc_name"):
        # Healthchecks nimmt nur Namen aus HC_ALLOWED_HOSTS an – Pings unter diesem Namen gingen ins Leere
        WARNINGS["hc_name"] = host
        log.warning("App über %s geöffnet, Healthchecks nimmt diesen Namen aber nicht an: in HC_ALLOWED_HOSTS ergänzen", host)
    return f"{urlparse(base).scheme}://{urlparse(base).hostname}:8000/ping"


@app.get("/api/install/host.sh")
async def install_host_script(request: Request):
    """Fertig ausgefüllter Host-Installer – ein Befehl pro Host:
        curl -fsSL -H "Authorization: Bearer <INGEST_TOKEN>" http://<server>:8088/api/install/host.sh | bash
    Als root läuft es direkt, als normaler Benutzer holt es sich die Rechte per sudo.
    Der Token steht im Header, nicht in der URL (sonst landet er im Zugriffslog).
    Optional vor `bash` (z. B. `| QB_HOST=nas bash`): QB_HOST=name, QB_AGENT_MODE=docker|binary, QB_SECURITY_UPDATES=0."""
    who = require_token(request, installer=True)
    if who["kind"] == "host":  # ein Host-Token darf keine Zugangsdaten anderer Hosts laden
        raise HTTPException(403, "Mit einem Host-Token gibt es keinen Installer – Befehl aus „Host hinzufügen“ verwenden")
    if not (CREDS.hc_ping_key and CREDS.agent_token and CREDS.hub_key):
        raise HTTPException(503, "Healthchecks/Beszel noch nicht eingerichtet")
    base = hosts_base(request)
    presented = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or request.headers.get("x-token", "")
    values = {
        "QB_PING_BASE": ping_base(base),
        "QB_PING_KEY": CREDS.hc_ping_key,
        "QB_INGEST_URL": f"{base}/api/ingest/updates",
        # Der Host holt sich bei der Installation sein eigenes Token (QB_REGISTER_URL). Das gemeinsame Token steht
        # nur noch als Rückfall drin, wenn der Befehl damit aufgerufen wurde.
        "QB_INGEST_TOKEN": INGEST_TOKEN if who["kind"] == "legacy" else "",
        "QB_REGISTER_URL": f"{base}/api/install/register",
        "QB_INSTALL_TOKEN": presented,
        "QB_HUB_URL": hub_url(base),
        "QB_AGENT_KEY": CREDS.hub_key,
        "QB_AGENT_TOKEN": CREDS.agent_token,
    }
    lines = [
        "#!/usr/bin/env bash",
        f"# QuietBoard – Host-Installer, erzeugt {now().isoformat(timespec='seconds')} von {base}",
        "# Enthält Zugangsdaten für diesen Server: nicht weitergeben, nicht speichern.",
        "set -euo pipefail",
        # Vorgabe, außer der Aufrufer setzt den Wert selbst (z. B. sudo QB_HUB_URL=… bash)
        *(f"{k}=${{{k}:-{_sh_quote(v)}}}; export {k}" for k, v in values.items()),
        "QB_FILES=$(mktemp -d); trap 'rm -rf \"$QB_FILES\"' EXIT",
    ]
    for name in (*HOST_FILES, *(n for n in (hostscripts.SIGNERS, hostscripts.MANIFEST) if (HOSTS_DIR / n).is_file())):
        data = base64.b64encode((HOSTS_DIR / name).read_bytes()).decode()
        lines += [f"base64 -d > \"$QB_FILES/{name}\" <<'QB_EOF'", *(data[i : i + 76] for i in range(0, len(data), 76)), "QB_EOF"]
    lines += [
        'chmod +x "$QB_FILES"/*',
        "# Als root direkt; sonst Rechte per sudo holen (QB_*-Werte als Datei mitgeben, sudo setzt die Umgebung zurück)",
        'if [ "$(id -u)" = 0 ]; then',
        '  bash "$QB_FILES/install-host.sh"',
        "else",
        '  command -v sudo >/dev/null || { echo "QuietBoard: bitte als root ausführen (sudo fehlt)" >&2; exit 1; }',
        # Werte als Datei (nur für diesen Benutzer lesbar), nicht als Argumente – sonst in der Prozessliste sichtbar
        '  (umask 077; for v in ${!QB_@}; do printf "%s=%q\\n" "$v" "${!v}"; done > "$QB_FILES/qb.env")',
        '  sudo bash "$QB_FILES/install-host.sh" --env "$QB_FILES/qb.env"',
        "fi",
        "",
    ]
    return Response("\n".join(lines), media_type="text/x-shellscript", headers={"Cache-Control": "no-store"})


@app.post("/api/install/register")
async def install_register(request: Request):
    """Host anmelden: gibt ein eigenes Melde-Token für genau diesen Host zurück (ein früheres wird ungültig).
    Mit Installer-Token oder – solange erlaubt – dem gemeinsamen Token. Body: {"host": "<name>"}."""
    who = require_token(request, installer=True)
    if who["kind"] == "host":
        raise HTTPException(403, "Mit einem Host-Token kann kein Host angemeldet werden")
    b = await _body(request)
    host = b.get("host")
    if not isinstance(host, str) or not HOST_RE.fullmatch(host):
        raise HTTPException(400, "host fehlt oder ungültig")
    token = STORE.create_host_token(host)
    log.info("Host %s angemeldet (eigenes Melde-Token, über %s)", host, who["kind"])
    return {"host": host, "token": token}


@app.get("/api/host-tokens")
async def host_tokens_list(request: Request):
    require_admin(request)
    return {"tokens": STORE.list_host_tokens(), "legacy_allowed": legacy_ingest_allowed(), "legacy_use": legacy_use}


@app.delete("/api/host-tokens/{host}")
async def host_tokens_delete(host: str, request: Request):
    require_admin(request)
    if not STORE.delete_host_token(host):
        raise HTTPException(404, "Kein Token für diesen Host")
    return {"ok": True}


@app.post("/api/hosts/installer-token")
async def install_token(request: Request):
    """Admin: kurzlebiges Installer-Token (1 h) und den fertigen Befehl für „Host hinzufügen“."""
    me = require_admin(request)
    token, expires = STORE.create_installer_token(str(me.get("email") or me.get("id")))
    base = hosts_base(request)
    cmd = f'curl -fsSL -H "Authorization: Bearer {token}" {base}/api/install/host.sh | bash'
    return {"command": cmd, "expires": dt.datetime.fromtimestamp(expires, TZ).isoformat(timespec="seconds")}


@app.get("/api/agent")
async def api_agent(request: Request):
    """Zugangsdaten für neue Beszel-Agents (Grundlage für den Kopier-Block "Host hinzufügen")."""
    require_admin(request)
    if not (CREDS.agent_token and CREDS.hub_key):
        raise HTTPException(503, CREDS.errors.get("beszel", "Beszel noch nicht eingerichtet"))
    return {"hub_url": hub_url(host_url()) if host_url() else BESZEL_PUBLIC or BESZEL_URL, "key": CREDS.hub_key, "token": CREDS.agent_token}


@app.get("/api/check/{uuid}/log")
async def api_check_log(uuid: str):
    if not re.fullmatch(r"[0-9a-f-]{36}", uuid):
        raise HTTPException(400)
    async with httpx.AsyncClient(timeout=15, headers={"X-Api-Key": CREDS.hc_api_key}, limits=NO_KEEPALIVE) as cli:
        r = await cli.get(f"{HC_URL}/api/v3/checks/{uuid}/pings/")
        r.raise_for_status()
        pings = r.json().get("pings", [])
        if not pings:
            return {"text": "Noch keine Pings.", "date": None, "type": None}
        p = pings[0]
        text = ""
        if p.get("body_url"):
            path = urlparse(p["body_url"]).path  # absolute URL zeigt auf SITE_ROOT, intern abrufen
            b = await cli.get(f"{HC_URL}{path}")
            if b.status_code == 200:
                text = b.text
        return {
            "text": text[-4000:] or "(kein Log übermittelt)",
            "date": p.get("date"),
            "type": p.get("type"),
            "duration": p.get("duration"),
        }


# ---------------------------------------------------------------- Ingest (über WireGuard, Token)
HOST_RE = re.compile(r"[A-Za-z0-9._-]{1,80}")


async def _json_or_text(request: Request) -> dict:
    """Body als Objekt; kein JSON oder kein Objekt (Liste, Text) → {"message": <Text>} statt Fehler 500."""
    try:
        b = await request.json()
    except Exception:
        return {"message": (await request.body()).decode(errors="replace")}
    return b if isinstance(b, dict) else {"message": json.dumps(b, ensure_ascii=False)[:4000]}


KIND_RE = re.compile(r"[a-z0-9_-]{1,20}")
MAX_KINDS_PER_HOST = 10  # apt, mailcow, dsm, … – mehr hat kein Host
MAX_REPORT_HOSTS = 500


@app.post("/api/ingest/updates")
async def ingest_updates(request: Request):
    """Body: {host, kind: apt|dsm|docker|scanner|mailcow, items: [{pkg, from, to, security}], reboot?: bool}"""
    who = require_token(request)
    try:
        b = await request.json()
    except Exception:
        raise HTTPException(400, "Kein gültiges JSON") from None
    if not isinstance(b, dict) or not isinstance(b.get("host"), str) or not HOST_RE.fullmatch(b["host"]):
        raise HTTPException(400, "host fehlt oder ungültig")
    if not isinstance(b.get("items", []), list):
        raise HTTPException(400, "items muss eine Liste sein")
    if who["kind"] == "host" and b["host"] != who["host"]:
        raise UserError(403, "Dieses Token gilt nur für den Host {host}", host=who["host"])
    host, kind = b["host"], str(b.get("kind", "apt"))
    if not KIND_RE.fullmatch(kind):
        raise HTTPException(400, "kind ungültig (a-z, 0-9, - und _, höchstens 20 Zeichen)")
    key = f"{host}|{kind}"
    # Obergrenzen: ein fehlerhaftes Skript mit wechselndem kind oder Hostnamen darf updates.json nicht unbegrenzt
    # wachsen lassen (liegt komplett im RAM und wird bei jedem Bericht neu geschrieben)
    if key not in updates and host not in flags and len({u["host"] for u in updates.values()} | set(flags)) >= MAX_REPORT_HOSTS:
        raise UserError(400, "Zu viele Hosts mit Update-Berichten (höchstens {n}) – alte Hosts unter Updates entfernen", n=MAX_REPORT_HOSTS)
    if key not in updates and sum(1 for u in updates.values() if u["host"] == host) >= MAX_KINDS_PER_HOST:
        raise UserError(400, "Zu viele Berichtsarten für {host} (höchstens {n})", host=host, n=MAX_KINDS_PER_HOST)
    ts = now().isoformat(timespec="seconds")
    f = flags.setdefault(host, {})
    if b.get("error"):
        # Host konnte den Stand nicht ermitteln (z. B. apt kaputt): letzten Bericht behalten, Fehler anzeigen
        f["report_error"] = {"kind": kind, "msg": str(b["error"])[:200], "ts": ts}
        _save("flags.json", flags)
        return {"ok": True, "count": None}
    if (f.get("report_error") or {}).get("kind") == kind:
        f.pop("report_error")
    f["reported"] = ts
    prev = {i["pkg"]: i.get("since") for i in updates.get(key, {}).get("items", [])}
    items = []
    for i in [i for i in (b.get("items") or []) if isinstance(i, dict)][:500]:
        it = {
            "pkg": str(i.get("pkg", ""))[:120],
            "from": str(i.get("from", ""))[:60],
            "to": str(i.get("to", ""))[:60],
            "security": bool(i.get("security")),
        }
        it["since"] = prev.get(it["pkg"]) or ts  # seit wann offen (für "überfällig")
        items.append(it)
    if items:
        updates[key] = {"host": host, "kind": kind, "checked": ts, "items": items}
    else:
        updates.pop(key, None)
    _save("updates.json", updates)
    if "reboot" in b:
        f.update({"reboot": bool(b["reboot"]), "checked": ts})
    if "remote" in b and who["kind"] == "host":
        # Freigabe für Updates aus der App (QB_REMOTE_* in /etc/hc.conf). Nur der Host selbst kann sie melden; die App
        # zeigt danach die passenden Knöpfe. Ausführen prüft der Host trotzdem noch einmal selbst.
        f["remote"] = remote.parse_perm(b["remote"])
        f["scripts"] = hostscripts.clean(b.get("scripts"))
    _save("flags.json", flags)
    if not DEMO and host not in {h["name"] for h in state["hosts"]}:
        # Neuer Host (erster Bericht direkt nach der Installation): gleich nachsehen, ob sein Agent schon da ist
        refresh_soon(5)
    return {"ok": True, "count": len(items)}


@app.post("/api/ingest/pve")
async def ingest_pve(request: Request, source: str = "pve", host: str = "pve"):
    """PVE/PBS-Webhook. Query: source=pve|pbs, host=<name aus checks.yaml match.host>."""
    require_token(request)
    try:
        b = await request.json()
    except Exception:
        # Kein gültiges JSON (z. B. bei sehr langem Log gekürzt): Schweregrad und Titel aus dem Text lesen,
        # damit ein Fehler trotzdem als Fehler gilt.
        raw = (await request.body()).decode(errors="replace")
        sev = re.search(r'"severity"\s*:\s*"(\w+)"', raw)
        ttl = re.search(r'"title"\s*:\s*"([^"]{1,200})"', raw)
        b = {"severity": sev.group(1) if sev else "unknown", "title": ttl.group(1) if ttl else "unlesbares Event", "message": raw}
    if not isinstance(b, dict):
        b = {"severity": "unknown", "title": "unlesbares Event", "message": json.dumps(b, ensure_ascii=False)[:4000]}
    severity = str(b.get("severity", "info")).lower()
    fields = b.get("fields") if isinstance(b.get("fields"), dict) else {}
    title, message = str(b.get("title", "")), str(b.get("message", ""))
    hits = config.match_event(cfg, source, host, fields)
    seen = {c["slug"] for c in hits}
    gui_jobs = {"checks": [c for c in state["checks"] if c.get("match")]}  # in der Oberfläche angelegte Jobs
    hits += [c for c in config.match_event(gui_jobs, source, host, fields) if c["slug"] not in seen]
    failed = severity == "error"
    pinged, lost = [], []
    if hits and CREDS.hc_ping_key:
        async with httpx.AsyncClient(timeout=15, limits=NO_KEEPALIVE) as cli:
            for c in hits:
                url = f"{HC_URL}/ping/{CREDS.hc_ping_key}/{c['slug']}" + ("/fail" if failed else "")
                try:
                    r = await cli.post(url, content=f"{title}\n\n{message}"[:90000].encode())
                    # 404 = Check fehlt in Healthchecks, 409 = Slug doppelt: Meldung käme nirgends an
                    (pinged if r.status_code < 300 else lost).append((c, f"HTTP {r.status_code}"))
                except Exception as exc:
                    lost.append((c, type(exc).__name__))
                    log.error("Ping %s fehlgeschlagen: %s", c["slug"], exc)
    if pinged:
        add_event(source, f"{host}: {title}", message, "info")
        refresh_soon(2)  # Job-Status gleich anzeigen
    if lost:
        # Job passt, aber Healthchecks hat die Meldung nicht angenommen: selbst melden, nie still verschlucken
        names = ", ".join(f"{c['name']} ({why})" for c, why in lost)
        prio = "normal" if failed or severity == "unknown" else "info"
        add_event(source, tr("{host}: {title} (Job nicht erreichbar)", host=host, title=title), f"{names}\n\n{message}", prio)
        if failed or severity == "unknown":
            await send_signal(
                f"🔴 {host}: {title}\n" + tr("Healthchecks hat die Meldung nicht angenommen: {names}", names=names),
                dedup_key=f"pve:{host}:{title}",
            )
    if not hits or (not pinged and not lost):
        # Unbekanntes Event: nie still verschlucken, wenn es ein Fehler ist
        prio = "normal" if failed or severity == "unknown" else "info"
        add_event(source, tr("{host}: {title} (ohne Check)", host=host, title=title), message, prio)
        if failed or severity == "unknown":
            await send_signal(
                f"🔴 {host}: {title}\n(" + tr("kein passender Job – unter Jobs anlegen") + ")", dedup_key=f"pve:{host}:{title}"
            )
    return {"ok": True, "matched": [c["name"] for c in hits]}


@app.post("/api/ingest/beszel")
async def ingest_beszel(request: Request):
    """Beszel-Benachrichtigung (Shoutrrr generic, template=json). Nur vom Beszel-Container oder mit Token."""
    await require_beszel(request)
    b = await _json_or_text(request)
    title, message = str(b.get("title", "Beszel")), str(b.get("message", ""))
    add_event("beszel", title, message, "normal")
    # Schlüssel ohne Zustandswort: „web01 is down“ und „web01 is up“ gehören zusammen; gleicher Zustand innerhalb
    # von 30 min wird unterdrückt, ein Wechsel kommt immer durch (auch down → up → down).
    subject = re.sub(r"\b(is\s+)?(down|up)\b|[^\w .:/-]", "", title, flags=re.I).strip() or title
    await send_signal(f"🖥️ {title}\n{message}", dedup_key=f"beszel:{subject}", fp=title)
    return {"ok": True}


ERROR_WORDS = re.compile(r"fehl|error|fail|❌|🔴|critical|kritisch|abgebrochen|rollback", re.I)


@app.post("/api/ingest/notify")
async def ingest_notify(request: Request):
    """Generische Meldung. Body: {source, title, message, prio: kritisch|normal|info}
    Versteht auch den signal-api-Body {"message": ...} (für bestehende Bridges).
    Query: ?source=…&prio=… überschreiben; ohne prio: Fehlerwörter → normal, sonst info."""
    require_token(request)
    b = await _json_or_text(request)
    message = str(b.get("message", ""))
    title = str(b.get("title") or (message.strip().splitlines() or ["Meldung"])[0])[:200]
    prio = (
        request.query_params.get("prio") or str(b.get("prio") or "") or ("normal" if ERROR_WORDS.search(title + " " + message) else "info")
    )
    source = request.query_params.get("source") or str(b.get("source", "notify"))
    add_event(source, title, message, prio)
    if prio in ("kritisch", "normal"):
        # gleicher Titel von verschiedenen Hosts (z. B. „Backup fehlgeschlagen“) unterscheidet sich im Text
        await send_signal(
            f"{'🔴' if prio == 'kritisch' else '🟡'} {title}\n{message}"[:2000], dedup_key=f"n:{source}:{title}", fp=message[:1000]
        )
    return {"ok": True}


@app.post("/api/ingest/signal/{token}")
@app.post("/api/ingest/signal/{token}/v2/send")
async def ingest_signal_compat(token: str, request: Request):
    """Drop-in für Absender, die signal-api erwarten (z. B. dockhand-signal-bridge).
    SIGNAL_API_URL=http://<server>:8088/api/ingest/signal/<INGEST_TOKEN>  (Bridge hängt /v2/send an)."""
    if not _token_ok(token, request=request):
        raise HTTPException(401, "Token fehlt oder falsch")
    b = await _json_or_text(request)
    message = str(b.get("message", ""))
    title = (message.strip().splitlines() or ["Meldung"])[0][:200]
    prio = request.query_params.get("prio") or ("normal" if ERROR_WORDS.search(message) else "info")
    source = request.query_params.get("source", "dockhand")
    add_event(source, title, message, prio)
    if prio in ("kritisch", "normal"):
        await send_signal(f"{'🔴' if prio == 'kritisch' else '🟡'} {message}"[:2000], dedup_key=f"n:{source}:{title}", fp=message[:1000])
    return {"timestamp": str(int(time.time() * 1000))}


@app.get("/api/push/key")
async def push_key():
    if not VAPID:
        raise HTTPException(503, "Push ist aus: kein Schlüssel (siehe Log der App)")
    return {"key": VAPID.public_b64}


PUSH_PER_USER = 10


@app.post("/api/push/subscribe")
async def push_subscribe(request: Request):
    b = await _body(request)
    sub = {"endpoint": b.get("endpoint"), "keys": b.get("keys") if isinstance(b.get("keys"), dict) else {}}
    if not isinstance(sub["endpoint"], str) or not push.valid_subscription(sub):
        raise HTTPException(400, "ungültige Push-Registrierung")
    user = getattr(request.state, "user", None) or {}
    owner = str(user.get("email") or user.get("id") or "")
    known = push_subs.get(sub["endpoint"])
    if not known and owner and sum(1 for s in push_subs.values() if s.get("owner") == owner) >= PUSH_PER_USER:
        raise HTTPException(400, "Höchstens 10 Geräte pro Konto – Mitteilungen auf einem alten Gerät ausschalten")
    push_subs[sub["endpoint"]] = {
        **sub,
        "since": (known or {}).get("since") or now().isoformat(timespec="seconds"),
        "ua": request.headers.get("user-agent", "")[:120],
        "owner": owner,
    }
    _save("push.json", push_subs)
    if not known:
        log.info("Neues Push-Gerät registriert (%d gesamt)", len(push_subs))
    return {"ok": True, "count": len(push_subs)}


@app.post("/api/push/unsubscribe")
async def push_unsubscribe(request: Request):
    b = await _body(request)
    push_subs.pop(str(b.get("endpoint")), None)
    _save("push.json", push_subs)
    return {"ok": True, "count": len(push_subs)}


@app.post("/api/push/test")
async def push_test(request: Request):
    require_admin(request)
    return {"sent": await push_all("🔔 Test", tr("Mitteilungen von QuietBoard funktionieren."), "/", "test"), "devices": len(push_subs)}


@app.post("/api/digest/test")
async def digest_test(request: Request):
    """Morgenmeldung sofort senden (geschützt durch Access)."""
    require_admin(request)
    return {"sent": await send_signal(digest_text()), "text": digest_text()}


# ---------------------------------------------------------------- Konten
def _cookie(resp: Response, request: Request, token: str) -> None:
    resp.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=auth.SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


def _public_user(u: dict | None) -> dict | None:
    return {k: u.get(k) for k in ("id", "email", "name", "role", "via")} if u else None


# Passwort-Hashing (scrypt, 16 MB je Lauf) nicht in der Event-Loop und höchstens zweimal gleichzeitig –
# sonst legen ein paar Login-Versuche die ganze App lahm bzw. sprengen mem_limit.
_SCRYPT_SLOTS = asyncio.Semaphore(2)


async def _hashing(fn, *args):
    async with _SCRYPT_SLOTS:
        return await asyncio.to_thread(fn, *args)


async def _body(request: Request) -> dict:
    try:
        b = await request.json()
        return b if isinstance(b, dict) else {}
    except Exception:
        return {}


@app.get("/api/auth/state")
async def auth_state(request: Request):
    user = None
    if ALLOW_NO_AUTH:
        user = {"id": 0, "email": "ohne-anmeldung", "role": "admin", "via": "none"}
    else:
        user = _access_user(request) or STORE.session_user(request.cookies.get(SESSION_COOKIE))
    setup_needed = not STORE.has_users()
    out = {"setup_needed": setup_needed, "user": _public_user(user), "site": SITE_NAME}
    if setup_needed:  # nur vor dem ersten Konto: was in .env noch fehlt (Namen, keine Werte)
        out["problems"] = [{"key": p["key"], "text": p["text"], "what": p["what"], "fix": p["fix"]} for p in engines.problems()]
    return out


@app.post("/api/auth/setup")
async def auth_setup(request: Request):
    b = await _body(request)
    try:
        name = b.get("name", "")
        user = await _hashing(
            STORE.complete_setup, b.get("code", ""), b.get("email", ""), b.get("password", ""), name if isinstance(name, str) else ""
        )
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from None
    if b.get("email") and not STORE.get_setting("mail_to"):
        STORE.set_setting("mail_to", [user["email"]])  # Alarm-Mails zunächst an den Admin
    if "@" in (user.get("email") or ""):
        # Nur jetzt liegt das Passwort im Klartext vor: Logins in Healthchecks und Beszel gleich mit anlegen
        t = asyncio.create_task(_auto_logins(user["email"], b.get("password", "")))
        _bg_tasks.add(t)
        t.add_done_callback(_bg_tasks.discard)
    resp = JSONResponse({"ok": True, "user": _public_user(user)})
    _cookie(resp, request, STORE.create_session(user["id"], request.headers.get("user-agent", "")))
    return resp


@app.post("/api/auth/login")
async def auth_login(request: Request):
    b = await _body(request)
    try:
        user = await _hashing(STORE.login, b.get("email", ""), b.get("password", ""), request.client.host if request.client else "")
    except auth.AuthError as exc:
        raise HTTPException(401, str(exc)) from None
    resp = JSONResponse({"ok": True, "user": _public_user(user)})
    _cookie(resp, request, STORE.create_session(user["id"], request.headers.get("user-agent", "")))
    return resp


@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    STORE.end_session(request.cookies.get(SESSION_COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@app.post("/api/auth/password")
async def auth_password(request: Request):
    user = request.state.user
    if not user.get("id"):
        raise HTTPException(400, "Dieses Konto wird außerhalb von QuietBoard verwaltet")
    b = await _body(request)
    try:
        revoked = await _hashing(
            STORE.change_password,
            user["id"],
            b.get("old", ""),
            b.get("new", ""),
            request.cookies.get(SESSION_COOKIE),
            b.get("revoke_tokens") is True,
        )
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"ok": True, "tokens_revoked": revoked}


@app.get("/api/users")
async def users_list(request: Request):
    require_admin(request)
    return {"users": STORE.list_users()}


@app.post("/api/users")
async def users_create(request: Request):
    require_admin(request)
    b = await _body(request)
    try:
        name = b.get("name", "")
        user = await _hashing(
            STORE.create_user, b.get("email", ""), b.get("password", ""), b.get("role", "viewer"), name if isinstance(name, str) else ""
        )
        return {"user": user}
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from None


@app.patch("/api/users/{uid}")
async def users_update(uid: int, request: Request):
    me = require_admin(request)
    b = await _body(request)
    if not STORE.get_user(uid):
        raise HTTPException(404, "Benutzer nicht gefunden")
    try:
        if "password" in b:
            await _hashing(STORE.set_password, uid, b["password"])
        if "role" in b:
            STORE.set_role(uid, b["role"], me.get("id", 0))
        if "name" in b:
            STORE.set_name(uid, b["name"])
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"user": STORE.get_user(uid)}


@app.post("/api/users/{uid}/reset-password")
async def users_reset_password(uid: int, request: Request):
    """Admin: neues Einmal-Passwort erzeugen (einmal angezeigt), alle Sitzungen des Kontos enden.
    Body (optional): {"revoke_tokens": true} widerruft zusätzlich alle API-Tokens des Kontos."""
    me = require_admin(request)
    user = STORE.get_user(uid)
    if not user:
        raise HTTPException(404, "Benutzer nicht gefunden")
    if uid == me.get("id"):
        raise HTTPException(400, "Eigenes Passwort unter System → Konto ändern")
    b = await _body(request)
    pw = secrets.token_urlsafe(12)
    revoked = await _hashing(STORE.set_password, uid, pw, b.get("revoke_tokens") is True)
    log.info("Passwort von %s zurückgesetzt (durch %s), API-Tokens widerrufen: %d", user["email"], me.get("email"), revoked)
    return {"password": pw, "tokens_revoked": revoked}


# ---------------------------------------------------------------- Einladungen
INVITE_MAIL = (
    "{who} lädt dich zu QuietBoard ({site}) ein.\n\nKonto anlegen (Passwort selbst wählen):\n{link}\n\nDer Link gilt einmal, bis {until}."
)


@app.get("/api/invites")
async def invites_list(request: Request):
    require_admin(request)
    return {"invites": STORE.list_invites(), "mail": bool(SMTP["host"])}


@app.post("/api/invites")
async def invites_create(request: Request):
    """Einladung anlegen: Link (einmal angezeigt) und – wenn ein Mailserver da ist und send=true – per Mail."""
    me = require_admin(request)
    b = await _body(request)
    name = b.get("name", "")
    try:
        token, expires = STORE.create_invite(
            b.get("email", ""), b.get("role", "viewer"), name if isinstance(name, str) else "", str(me.get("email") or me.get("id"))
        )
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from None
    email = auth.normalize_email(b.get("email", ""))
    link = f"{str(request.base_url).rstrip('/')}/invite#{token}"  # Token im Fragment: landet nicht im Log eines Proxys
    until = dt.datetime.fromtimestamp(expires, TZ)
    sent = None
    if b.get("send") and SMTP["host"]:
        who = me.get("name") or me.get("email") or "Admin"
        body = tr(
            INVITE_MAIL,
            who=who,
            site=SITE_NAME,
            link=link,
            until=until.strftime("%d.%m.%Y %H:%M"),
        )
        sent = await send_mail(tr("[{site}] Einladung zu QuietBoard", site=SITE_NAME), body, to=[email])
    log.info("Einladung für %s angelegt (durch %s, Mail: %s)", email, me.get("email"), sent)
    return {"link": link, "expires": until.isoformat(timespec="seconds"), "sent": sent}


@app.delete("/api/invites/{invite_id}")
async def invites_delete(invite_id: int, request: Request):
    require_admin(request)
    if not STORE.delete_invite(invite_id):
        raise HTTPException(404, "Einladung nicht gefunden")
    return {"ok": True}


@app.post("/api/auth/invite/info")
async def invite_info(request: Request):
    b = await _body(request)
    inv = STORE.invite_info(b.get("token"))
    if not inv:
        raise HTTPException(404, "Einladung ungültig oder abgelaufen – bitte neu einladen lassen")
    return {"email": inv["email"], "name": inv["name"], "role": inv["role"], "site": SITE_NAME}


@app.post("/api/auth/invite")
async def invite_accept(request: Request):
    b = await _body(request)
    try:
        user = await _hashing(STORE.accept_invite, b.get("token"), b.get("password", ""), b.get("name"))
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from None
    resp = JSONResponse({"ok": True, "user": _public_user(user)})
    _cookie(resp, request, STORE.create_session(user["id"], request.headers.get("user-agent", "")))
    return resp


@app.delete("/api/users/{uid}")
async def users_delete(uid: int, request: Request):
    me = require_admin(request)
    user = STORE.get_user(uid)
    if not user:
        raise HTTPException(404, "Benutzer nicht gefunden")
    try:
        STORE.delete_user(uid, me.get("id", 0))
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from None
    # Geräte des gelöschten Kontos bekommen keine Alarme mehr
    gone = [e for e, s in push_subs.items() if s.get("owner") in (user["email"], str(uid))]
    for e in gone:
        push_subs.pop(e)
    if gone:
        _save("push.json", push_subs)
    return {"ok": True}


# ---------------------------------------------------------------- Einstellungen, Kanäle, System
def _settings() -> dict:
    return {
        "mail_to": mail_recipients(),
        "digest_time": STORE.get_setting("digest_time") or config._hhmm((cfg.get("settings") or {}).get("digest_time", "07:00")),
        "channels": {"mail": bool(SMTP["host"]), "push": bool(VAPID), "signal": bool(SIGNAL_NUMBER and SIGNAL_RECIPIENT)},
        "language": i18n.lang(),
        "job_alerts": job_alerts_mode(),
        "host_url": host_url(),
        "legacy_ingest_token": legacy_ingest_allowed(),
        "hc_channels_backup": (DATA / HC_CHANNELS_BACKUP).exists(),
    }


@app.get("/api/tokens")
async def tokens_list(request: Request):
    user = request.state.user
    if user.get("via") in ("none", "access") or not user.get("id"):
        return {"tokens": [], "available": False}
    mine = STORE.list_api_tokens(user["id"])
    others = [t for t in STORE.list_api_tokens() if t["id"] not in {m["id"] for m in mine}] if user["role"] == "admin" else []
    return {"tokens": mine, "others": others, "available": True}


@app.post("/api/tokens")
async def tokens_create(request: Request):
    user = request.state.user
    if user.get("via") == "token":
        raise HTTPException(403, "Tokens nur in der Oberfläche anlegen")
    if not user.get("id"):
        raise HTTPException(400, "API-Tokens gibt es nur mit lokalen Konten")
    try:
        token, info = STORE.create_api_token(user["id"], (await _body(request)).get("name", ""))
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from None
    log.info("API-Token angelegt: %s (%s)", info["name"], user["email"])
    return {"token": token, "info": info}


@app.delete("/api/tokens/{tid}")
async def tokens_delete(tid: int, request: Request):
    user = request.state.user
    try:
        STORE.delete_api_token(tid, user.get("id", 0), user.get("role") == "admin")
    except auth.AuthError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"ok": True}


@app.get("/api/settings")
async def settings_get():
    return _settings()


@app.put("/api/settings")
async def settings_put(request: Request):
    require_admin(request)
    b = await _body(request)
    if "mail_to" in b:
        raw = b["mail_to"] if isinstance(b["mail_to"], list) else str(b["mail_to"]).replace(";", ",").split(",")
        try:
            STORE.set_setting("mail_to", sorted({auth.normalize_email(m) for m in raw if str(m).strip()}))
        except auth.AuthError as exc:
            raise HTTPException(400, str(exc)) from None
    if "digest_time" in b:
        t = str(b["digest_time"]).strip()
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
            raise HTTPException(400, "Uhrzeit im Format HH:MM")
        STORE.set_setting("digest_time", t)
    if "language" in b:
        if b["language"] not in i18n.LANGUAGES:
            raise HTTPException(400, "Sprache: de oder en")
        STORE.set_setting("language", b["language"])
    if "host_url" in b:
        u = str(b["host_url"] or "").strip().rstrip("/")
        if u and (not _HOST_URL.fullmatch(u) or urlparse(u).hostname in _LOCAL_NAMES):
            raise HTTPException(400, "Adresse für Hosts: http://name:port oder https://name, ohne Pfad und nicht localhost")
        STORE.set_setting("host_url", u)
    if "legacy_ingest_token" in b:
        if not isinstance(b["legacy_ingest_token"], bool):
            raise HTTPException(400, "legacy_ingest_token: true oder false")
        STORE.set_setting("legacy_ingest_token", b["legacy_ingest_token"])
    if "job_alerts" in b:
        mode = b["job_alerts"]
        if mode not in ("app", "hc"):
            raise HTTPException(400, "Job-Alarme: app oder hc")
        before = job_alerts_mode()
        STORE.set_setting("job_alerts", mode)  # vorher setzen: die Kanalwahl für "hc" hängt am Modus
        try:
            if mode == "app" and b.get("detach_hc_channels"):
                await _detach_hc_channels()
            if mode == "hc" and b.get("restore_hc_channels"):
                await _restore_hc_channels()
            if mode == "hc" and before == "app":
                # Jobs, die im Modus „QuietBoard“ angelegt wurden, haben keine Integration – sonst blieben sie stumm
                await _fill_empty_channels()
        except httpx.HTTPError as exc:
            STORE.set_setting("job_alerts", before)
            raise _hc_error(exc) from None
        log.info("Job-Alarme über: %s", "QuietBoard" if mode == "app" else "Healthchecks")
    return _settings()


HC_CHANNELS_BACKUP = "hc-channels-backup.json"


async def _detach_hc_channels() -> int:
    """Integrationen von allen Jobs lösen (außer dem Lebenszeichen), damit nichts doppelt kommt. Die Integrationen
    bleiben in Healthchecks; die bisherige Zuordnung wird gesichert (Zurück: _restore_hc_channels)."""
    checks = (await _hc("GET", "/api/v3/checks/")).json()["checks"]
    path = DATA / HC_CHANNELS_BACKUP
    backup = _load(HC_CHANNELS_BACKUP, {}) if path.exists() else {}
    n = 0
    for c in checks:
        uid = c.get("uuid") or c.get("unique_key")
        if "src:app" in c.get("tags", "") or not c.get("channels"):
            continue
        backup.setdefault(uid, c["channels"])  # erste Sicherung gewinnt (mehrfaches Umschalten verliert nichts)
        _save(HC_CHANNELS_BACKUP, backup)  # vor jeder Änderung sichern
        await _hc("POST", f"/api/v3/checks/{uid}", json={"channels": ""})
        n += 1
    log.info("Integrationen von %d Job(s) gelöst, Zuordnung gesichert in %s", n, HC_CHANNELS_BACKUP)
    return n


async def _fill_empty_channels() -> int:
    """Allen Jobs ohne Integration die Standard-Integrationen ihrer Priorität geben (nicht dem Lebenszeichen)."""
    n = 0
    for c in (await _hc("GET", "/api/v3/checks/")).json()["checks"]:
        uid = c.get("uuid") or c.get("unique_key")
        if not uid or "src:app" in (c.get("tags") or "").split() or (c.get("channels") or ""):
            continue
        ids = await _channel_ids(jobs_mod.prio_of(c))
        if ids:
            await _hc("POST", f"/api/v3/checks/{uid}", json={"channels": ids})
            n += 1
    if n:
        log.info("Integrationen für %d Job(s) ohne Kanal gesetzt", n)
    return n


async def _restore_hc_channels() -> int:
    if not (DATA / HC_CHANNELS_BACKUP).exists():
        return 0
    backup = _load(HC_CHANNELS_BACKUP, {})
    known = {c.get("uuid") or c.get("unique_key") for c in (await _hc("GET", "/api/v3/checks/")).json()["checks"]}
    n = 0
    for uid, channels in backup.items():
        if uid in known:
            await _hc("POST", f"/api/v3/checks/{uid}", json={"channels": channels})
            n += 1
    (DATA / HC_CHANNELS_BACKUP).rename(DATA / (HC_CHANNELS_BACKUP + ".restored"))
    log.info("Integrationen von %d Job(s) wiederhergestellt", n)
    return n


@app.post("/api/notify/test")
async def notify_test(request: Request):
    b = await _body(request)
    require_admin(request)
    channel = b.get("channel")
    if channel == "push":
        return {"ok": bool(await push_all("🔔 Test", tr("Mitteilungen von QuietBoard funktionieren."), "/", "test"))}
    if channel == "mail":
        if not SMTP["host"]:
            raise HTTPException(400, "Kein Mailserver eingerichtet (System → Benachrichtigungen → Mailserver)")
        if not mail_recipients():
            raise HTTPException(400, "Keine Empfänger eingetragen")
        ok = await send_mail(f"[{SITE_NAME}] Test", tr("Mails von QuietBoard kommen an."))
        if not ok:
            raise HTTPException(502, "Versand fehlgeschlagen – Log der App prüfen")
        return {"ok": True}
    if channel == "signal":
        if not (SIGNAL_NUMBER and SIGNAL_RECIPIENT):
            raise HTTPException(400, "Signal nicht eingerichtet")
        return {"ok": await send_signal("🔔 " + tr("Test von QuietBoard"))}
    raise HTTPException(400, "Unbekannter Kanal")


def _smtp_public() -> dict:
    """Mailserver für die Oberfläche – das Passwort nie, nur ob eins gesetzt ist."""
    sec = "ssl" if SMTP["ssl"] else ("starttls" if SMTP["tls"] else "none")
    return {
        "source": "env" if SMTP_FROM_ENV else ("ui" if SMTP["host"] else ""),
        "host": SMTP["host"],
        "port": SMTP["port"],
        "user": SMTP["user"],
        "from": SMTP["from"],
        "security": sec,
        "password_set": bool(SMTP["password"]),
    }


def _smtp_check_sync(c: dict) -> None:
    """Verbindung und Anmeldung prüfen, ohne etwas zu senden."""
    if c["security"] == "ssl":
        with smtplib.SMTP_SSL(c["host"], c["port"], timeout=15, context=ssl.create_default_context()) as srv:
            if c["user"]:
                srv.login(c["user"], c["password"])
        return
    with smtplib.SMTP(c["host"], c["port"], timeout=15) as srv:
        if c["security"] == "starttls":
            srv.starttls(context=ssl.create_default_context())
        if c["user"]:
            srv.login(c["user"], c["password"])


@app.get("/api/smtp")
async def smtp_get(request: Request):
    require_admin(request)
    return _smtp_public()


@app.put("/api/smtp")
async def smtp_put(request: Request):
    """Mailserver in der Oberfläche speichern – erst nach erfolgreicher Anmeldung am Server. Passwort leer = behalten."""
    me = require_admin(request)
    if SMTP_FROM_ENV:
        raise HTTPException(409, "Der Mailserver steht in .env (SMTP_HOST) – dort ändern")
    b = await _body(request)
    host = str(b.get("host") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host):
        raise HTTPException(400, "Server: Name oder IP, z. B. smtp.example.org")
    try:
        port = int(b.get("port") or 587)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise HTTPException(400, "Port: 1–65535 (meist 587 oder 465)")
    sec = b.get("security") or "starttls"
    if sec not in SMTP_SECURITY:
        raise HTTPException(400, "Verschlüsselung: starttls, ssl oder none")
    user, sender = str(b.get("user") or "").strip()[:200], str(b.get("from") or "").strip()[:200]
    pw = b.get("password")
    if not isinstance(pw, str) or not pw:
        pw = (STORE.get_setting("smtp") or {}).get("password", "") if user else ""
    if sender and not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+|[^<>]*<[^@\s<>]+@[^@\s<>]+>", sender):
        raise HTTPException(400, "Absender: Mail-Adresse, z. B. quietboard@example.org oder QuietBoard <quietboard@example.org>")
    if not sender and "@" not in user:
        raise HTTPException(400, "Absender angeben (der Benutzer ist keine Mail-Adresse)")
    c = {"host": host, "port": port, "security": sec, "user": user, "password": pw, "from": sender}
    try:
        await asyncio.to_thread(_smtp_check_sync, c)
    except smtplib.SMTPAuthenticationError as exc:
        raise UserError(400, "Anmeldung abgelehnt: {err}", err=_smtp_reason(exc)) from None
    except (OSError, smtplib.SMTPException) as exc:
        raise UserError(400, "Mailserver nicht erreichbar oder Verschlüsselung passt nicht: {err}", err=_smtp_reason(exc)) from None
    STORE.set_setting("smtp", c)
    apply_smtp_settings()
    log.info("Mailserver in der Oberfläche gespeichert: %s:%d (%s)", host, port, sec)
    sent = None
    if b.get("test"):
        to = [me["email"]] if "@" in (me.get("email") or "") else mail_recipients()
        sent = bool(to) and await send_mail(f"[{SITE_NAME}] Test", tr("Mails von QuietBoard kommen an."), to=to)
    return _smtp_public() | {"test_sent": sent}


@app.delete("/api/smtp")
async def smtp_delete(request: Request):
    require_admin(request)
    if SMTP_FROM_ENV:
        raise HTTPException(409, "Der Mailserver steht in .env (SMTP_HOST) – dort ändern")
    STORE.set_setting("smtp", {})
    apply_smtp_settings()
    return _smtp_public()


def _smtp_reason(exc: Exception) -> str:
    """Kurzer Grund ohne Zugangsdaten (z. B. „535 Authentication failed“, „ConnectionRefusedError“)."""
    if isinstance(exc, smtplib.SMTPResponseException):
        msg = exc.smtp_error.decode(errors="replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        return f"{exc.smtp_code} {msg.splitlines()[0][:120] if msg else ''}".strip()
    return type(exc).__name__ + (f": {exc}"[:120] if isinstance(exc, OSError) and str(exc) else "")


@app.get("/api/system")
async def system_info(request: Request):
    hc_err, bz_err = state["errors"].get("healthchecks"), state["errors"].get("beszel")
    links = engine_links(request)
    return {
        "version": APP_VERSION,
        "generated": state["generated"],
        "engines": {
            "app": {"ok": state["generated"] is not None, "detail": "läuft"},
            "healthchecks": {"ok": not hc_err, "detail": hc_err or f"{len(state['checks'])} Checks", "url": links["hc"]},
            "beszel": {"ok": not bz_err, "detail": bz_err or f"{len(state['hosts'])} Hosts", "url": links["beszel"]},
        },
        "push_devices": len(push_subs),
        "warnings": WARNINGS,
        "heartbeat": state.get("heartbeat"),
        "job_alerts": job_alerts_mode(),
        "auth": "access" if _jwk else ("none" if ALLOW_NO_AUTH else "local"),
        "users": len(STORE.list_users()),
    }


_URL = re.compile(r"https?://[^\s\"'<>]{1,300}")


@app.put("/api/hosts/{name}/settings")
async def host_settings_put(name: str, request: Request):
    """Host-Einstellungen aus der Oberfläche: {always_on: bool, links: [{label, url}]}."""
    require_admin(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name):
        raise HTTPException(400, "Ungültiger Hostname")
    b = await _body(request)
    links = []
    for li in (b.get("links") or [])[:10]:
        label, url = str(li.get("label", "")).strip()[:40], str(li.get("url", "")).strip()
        if not url:
            continue
        if not _URL.fullmatch(url):
            raise UserError(400, "Link muss mit http:// oder https:// beginnen: {url}", url=url[:60])
        links.append({"label": label or "Weboberfläche", "url": url})
    hs = host_settings()
    hs[name] = {"always_on": bool(b.get("always_on", True)), "links": links}
    STORE.set_setting("hosts", hs)
    return {"ok": True, "host": host_extra(name)}


@app.delete("/api/hosts/{name}")
async def host_delete(name: str, request: Request, id: str = ""):
    """Host vergessen: aus Beszel entfernen, Update-Berichte und Einstellungen löschen. Agent vorher deinstallieren,
    sonst meldet er sich mit dem Universal-Token gleich wieder an.
    Steht der Name in Beszel mehrfach, geht nur der Eintrag mit dieser id weg; Berichte und Einstellungen bleiben für den
    anderen. Ohne id gibt es dann 409, damit nicht der richtige samt Verlauf verschwindet."""
    require_admin(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name):
        raise HTTPException(400, "Ungültiger Hostname")
    if id and not re.fullmatch(r"[A-Za-z0-9]{1,32}", id):
        raise HTTPException(400, "Ungültige id")
    removed, left = False, 0
    if not DEMO:
        try:
            removed, left = await bootstrap.delete_beszel_system(BESZEL_URL, *engines.beszel_admin(), name, id)
        except bootstrap.AmbiguousSystem:
            raise HTTPException(409, "Den Host gibt es in Beszel mehrfach – Seite neu laden und den Eintrag einzeln entfernen") from None
        except Exception as exc:
            raise HTTPException(502, f"Beszel: {type(exc).__name__}") from None
    if left:  # ein gleichnamiger Eintrag bleibt: Berichte, Freigaben und Einstellungen gehören jetzt zu ihm
        await refresh(fresh=True)
        return {"ok": True, "beszel": removed, "left": left}
    for key in [k for k, u in updates.items() if u["host"] == name]:
        updates.pop(key)
    _save("updates.json", updates)
    if flags.pop(name, None) is not None:
        _save("flags.json", flags)
    hs = host_settings()
    if hs.pop(name, None) is not None:
        STORE.set_setting("hosts", hs)
    await refresh(fresh=True)
    return {"ok": True, "beszel": removed, "left": 0}


@app.get("/api/hosts/install-command")
async def host_install_command(request: Request):
    """Der eine Befehl für "Host hinzufügen" – nur für Admins. Solange das gemeinsame Token erlaubt ist, enthält er
    dieses; sonst ein Installer-Token, das nach 1 h abläuft.
    In beiden Fällen holt sich der Host bei der Installation sein eigenes Melde-Token."""
    me = require_admin(request)
    if not (CREDS.hc_ping_key and CREDS.agent_token and CREDS.hub_key):
        raise HTTPException(503, "Healthchecks/Beszel noch nicht eingerichtet")
    base = hosts_base(request)
    expires = None
    if legacy_ingest_allowed() and INGEST_TOKEN:
        token = INGEST_TOKEN
    else:
        token, exp = STORE.create_installer_token(str(me.get("email") or me.get("id")))
        expires = dt.datetime.fromtimestamp(exp, TZ).isoformat(timespec="seconds")
    cmd = f'curl -fsSL -H "Authorization: Bearer {token}" {base}/api/install/host.sh | bash'
    # Über Cloudflare Access geöffnet: Unter dieser Adresse bekäme der Host die Anmeldeseite statt des Skripts
    blocked = me.get("via") == "access" and not host_url()
    return {"command": cmd, "base": base, "expires": expires, "host_url": host_url(), "blocked": blocked}


# ---------------------------------------------------------------- Einrichtungsassistent
# Schritte: Konto · Grundlagen (.env, Rechte) · Healthchecks · Beszel · Benachrichtigungen (optional) · erster Host.
# Lokale Dienste richtet die App ein (app/engines.py), für Dienste woanders gibt man Adresse und Zugang ein.
SETUP_TASKS: dict = {}  # "hc": {"since", "done", "error"} – laufende Einrichtung von Healthchecks
HC_SETUP_WAIT = 180  # Sekunden, die Healthchecks für Datenbank, Einrichtung und Start bekommt


def _set_engine_urls() -> None:
    """Adressen nach einer Änderung im Assistenten neu übernehmen (Werte stehen dann in os.environ)."""
    global HC_URL, HC_PUBLIC, BESZEL_URL, BESZEL_PUBLIC, BESZEL_HOST, _BESZEL_PEERS
    HC_URL = E("HC_URL", "http://healthchecks:8000").rstrip("/")
    HC_PUBLIC = E("HC_PUBLIC_URL", "").rstrip("/")
    BESZEL_URL = E("BESZEL_URL", "http://beszel:8090").rstrip("/")
    BESZEL_PUBLIC = E("BESZEL_PUBLIC_URL", "").rstrip("/")
    BESZEL_HOST = urlparse(BESZEL_URL).hostname or "beszel"
    _BESZEL_PEERS = security.TrustedProxies(BESZEL_HOST)


async def _setup_password(user: dict, b: dict) -> str:
    """Passwort für den Login in Healthchecks/Beszel: das eigene QuietBoard-Passwort (wird geprüft). Wer über
    Cloudflare Access angemeldet ist, hat keins – dann gilt das eingegebene, sofern es die Regeln erfüllt."""
    pw = b.get("password")
    if not isinstance(pw, str) or not pw:
        raise HTTPException(400, "Passwort angeben")
    if user.get("via") in ("access", "none") or not user.get("id"):
        try:
            auth.check_password_rules(pw)
        except auth.AuthError as exc:
            raise HTTPException(400, str(exc)) from None
    elif not await _hashing(STORE.check_own_password, user["id"], pw):
        raise HTTPException(400, "Passwort stimmt nicht mit deinem QuietBoard-Konto überein")
    return pw


def _url(b: dict, key: str, required: bool = True) -> str:
    v = b.get(key) or ""
    if not isinstance(v, str) or (required and not v) or (v and not re.fullmatch(r"https?://[^\s/]+(/[^\s]*)?", v.strip())):
        raise HTTPException(400, "Adresse muss mit http:// oder https:// beginnen")
    return v.strip().rstrip("/")


async def _await_hc_setup(api_key: str, ping_key: str) -> None:
    """Warten, bis Healthchecks die Einrichtung übernommen hat (start.sh), dann die Keys in Betrieb nehmen."""
    task = SETUP_TASKS["hc"]
    deadline = time.monotonic() + HC_SETUP_WAIT
    async with httpx.AsyncClient(timeout=5, limits=NO_KEEPALIVE) as cli:
        while time.monotonic() < deadline:
            try:
                r = await cli.get(f"{HC_URL}/api/v3/checks/", headers={"X-Api-Key": api_key})
                if r.status_code == 200:
                    engines.finish_hc_setup()
                    CREDS.hc_api_key, CREDS.hc_ping_key, CREDS.hc_rejected = api_key, ping_key, False
                    CREDS.errors.pop("healthchecks", None)
                    task.update(done=True, error=None)
                    log.info("Healthchecks eingerichtet (Einrichtungsassistent)")
                    refresh_soon(0)
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(3)
    task["error"] = "Healthchecks hat die Einrichtung nicht übernommen – Log prüfen: docker compose logs healthchecks"
    log.warning("Healthchecks-Einrichtung: keine Antwort nach %d s", HC_SETUP_WAIT)


def _notify_ready() -> bool:
    return bool(push_subs) or bool(SMTP["host"] and STORE.get_setting("mail_to")) or bool(SIGNAL_NUMBER and SIGNAL_RECIPIENT)


@app.get("/api/setup")
async def setup_state(request: Request):
    """Stand des Einrichtungsassistenten – je Schritt erledigt oder nicht, mit Ursache und nächstem Schritt."""
    require_admin(request)
    probs = engines.problems()
    for p in probs:  # fertige Zeile zum Kopieren in .env (nur hier, für angemeldete Admins)
        if p["key"] in engines.SECRETS:
            p["line"] = f"{p['key']}={engines.suggestion(p['key'])}"
    hc_remote, bz_remote = engines.hc_remote(), engines.beszel_remote()
    hc_task = SETUP_TASKS.get("hc") or {}
    hc_ok = CREDS.hc_ready and "healthchecks" not in state["errors"]
    bz_ok = CREDS.beszel_ready and "beszel" not in state["errors"]
    steps = [
        {"id": "account", "ok": True},
        {"id": "basics", "ok": not probs, "problems": probs},
        {
            "id": "healthchecks",
            "ok": hc_ok,
            "mode": "remote" if engines.remote().get("hc") else ("env" if engines.hc_adopted() else ("remote" if hc_remote else "local")),
            "found": (not hc_remote) and await engines.resolvable(urlparse(HC_URL).hostname or "healthchecks"),
            "url": HC_URL,
            "pending": bool(hc_task) and not hc_task.get("done") and not hc_task.get("error"),
            "error": None if hc_ok else (hc_task.get("error") or state["errors"].get("healthchecks")),
        },
        {
            "id": "beszel",
            "ok": bz_ok,
            "mode": "remote"
            if engines.remote().get("beszel")
            else ("env" if E("ADMIN_PASSWORD") else ("remote" if bz_remote else "local")),
            "found": (not bz_remote) and await engines.resolvable(BESZEL_HOST),
            "url": BESZEL_URL,
            "login": STORE.get_setting("beszel_login"),
            "error": None if bz_ok else state["errors"].get("beszel"),
        },
        {"id": "notify", "ok": _notify_ready(), "optional": True},
        {"id": "host", "ok": bool(state["hosts"])},
    ]
    return {"steps": steps, "complete": all(s["ok"] for s in steps if not s.get("optional"))}


@app.post("/api/setup/healthchecks")
async def setup_healthchecks(request: Request):
    """mode=local: Admin (Mail und Passwort des Kontos), Projekt und Keys im lokalen Healthchecks anlegen.
    mode=remote: Healthchecks läuft woanders – Adresse, API-Key (Schreibrecht) und Ping-Key prüfen und übernehmen."""
    me = require_admin(request)
    b = await _body(request)
    if b.get("mode") == "remote":
        url, public = _url(b, "url"), _url(b, "public_url", required=False)
        key, ping = str(b.get("api_key") or "").strip(), str(b.get("ping_key") or "").strip()
        if not re.fullmatch(r"hcw_[A-Za-z0-9]{28}", key) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", ping):
            raise HTTPException(400, "API-Key (hcw_…, Schreibrecht) und Ping-Key aus den Projekt-Einstellungen eintragen")
        try:
            async with httpx.AsyncClient(timeout=10, limits=NO_KEEPALIVE) as cli:
                r = await cli.get(f"{url}/api/v3/checks/", headers={"X-Api-Key": key})
        except httpx.HTTPError as exc:
            raise HTTPException(400, tr("Healthchecks nicht erreichbar: {err}", err=type(exc).__name__)) from None
        if r.status_code != 200:
            raise HTTPException(400, tr("Healthchecks lehnt den Zugang ab (HTTP {code})", code=r.status_code))
        engines.save_remote("hc", {"url": url, "public_url": public or url, "api_key": key, "ping_key": ping})
        os.environ.update(HC_URL=url, HC_PUBLIC_URL=public or url, HC_API_KEY=key, HC_PING_KEY=ping)
        _set_engine_urls()
        CREDS.hc_api_key, CREDS.hc_ping_key, CREDS.hc_rejected = key, ping, False
        CREDS.errors.pop("healthchecks", None)
        refresh_soon(0)
        return {"ok": True}
    if b.get("mode") != "local":
        raise HTTPException(400, "mode: local oder remote")
    if engines.hc_adopted():
        raise HTTPException(409, "Healthchecks ist über .env angebunden (HC_API_KEY) – hier ist nichts einzurichten")
    if not E("HC_SECRET_KEY", ""):
        raise HTTPException(400, "HC_SECRET_KEY fehlt in .env – eintragen, dann docker compose up -d")
    if not await engines.resolvable(urlparse(HC_URL).hostname or "healthchecks"):
        raise HTTPException(400, "Kein Healthchecks im Docker-Netz gefunden – läuft er woanders, dort Adresse und Keys eintragen")
    if _hc_setup_running():
        return {"ok": True, "pending": True}
    pw = await _setup_password(me, b)
    email = me.get("email") or ""
    if "@" not in email:
        raise HTTPException(400, "Dein Konto hat keine Mail-Adresse – unter System → Konto eintragen")
    try:
        await _start_hc_setup(email, pw)
    except OSError as exc:
        raise HTTPException(500, tr("Einrichtung nicht ablegbar: {err}", err=str(exc))) from None
    return {"ok": True, "pending": True}


def _hc_setup_running() -> bool:
    task = SETUP_TASKS.get("hc") or {}
    return bool(task.get("since")) and not task.get("done") and not task.get("error")


async def _start_hc_setup(email: str, pw: str) -> None:
    """Einrichtung für Healthchecks ablegen (start.sh übernimmt sie) und im Hintergrund auf das Ergebnis warten."""
    keys = await asyncio.to_thread(engines.prepare_hc_setup, email, pw, SITE_NAME, E("HC_SECRET_KEY", ""))
    SETUP_TASKS["hc"] = {"since": time.time(), "done": False, "error": None}
    t = asyncio.create_task(_await_hc_setup(keys["api_key"], keys["ping_key"]))
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


AUTO_LOGIN_WAIT = 180  # Sekunden, die Beszel nach dem ersten Konto zum Starten bekommt


async def _auto_logins(email: str, pw: str) -> None:
    """Nach dem ersten Konto: Logins in Healthchecks und Beszel mit Mail und Passwort des Kontos anlegen – wie die
    Knöpfe im Assistenten, nur ohne Klick. Nicht, wenn .env einen eigenen Login vorgibt (ADMIN_EMAIL/ADMIN_PASSWORD)
    oder der Dienst woanders läuft; klappt es nicht, bleibt der Knopf im Assistenten. Das Passwort bleibt im Speicher."""
    if not pw or (E("ADMIN_EMAIL") and E("ADMIN_PASSWORD")):
        return
    done: dict = {}
    try:
        if (
            not engines.remote().get("hc")
            and not engines.hc_adopted()
            and not engines.hc_remote()
            and E("HC_SECRET_KEY", "")
            and not CREDS.hc_api_key
            and not _hc_setup_running()
            and await engines.resolvable(urlparse(HC_URL).hostname or "healthchecks")
            and engines.writable(engines.SETUP_DIR)
        ):
            await _start_hc_setup(email, pw)
            done["healthchecks"] = "gestartet"
    except Exception as exc:  # noqa: BLE001 – Rückfallweg ist der Knopf im Assistenten
        log.warning("Healthchecks-Login automatisch: %s", exc)
    admin_email, admin_pw = engines.beszel_admin()
    if not engines.remote().get("beszel") and not engines.beszel_remote() and admin_pw:
        deadline = time.monotonic() + AUTO_LOGIN_WAIT
        while True:
            try:
                await bootstrap.ensure_personal_user(BESZEL_URL, admin_email, admin_pw, email, pw)
                STORE.set_setting("beszel_login", email)
                done["beszel"] = email
                log.info("Beszel: persönlicher Login für %s angelegt (erstes Konto)", email)
                break
            except bootstrap.BeszelTaken as exc:
                log.warning("Beszel-Login automatisch: %s", exc)
                break
            except httpx.HTTPError as exc:
                if time.monotonic() > deadline:
                    log.warning("Beszel-Login automatisch: %s – im Assistenten erneut versuchen", type(exc).__name__)
                    break
                await asyncio.sleep(5)
    if done:
        STORE.set_setting("auto_logins", done)


@app.post("/api/setup/beszel")
async def setup_beszel_step(request: Request):
    """mode=local: persönlichen Login in Beszel anlegen (Mail und Passwort des Kontos) – der App-Zugang entsteht
    ohnehin beim Start mit dem Superuser aus .env. mode=remote: Beszel woanders – Adresse und Superuser prüfen."""
    me = require_admin(request)
    b = await _body(request)
    if b.get("mode") == "remote":
        url, public = _url(b, "url"), _url(b, "public_url", required=False)
        email, pw = str(b.get("email") or "").strip(), b.get("password")
        if "@" not in email or not isinstance(pw, str) or not pw:
            raise HTTPException(400, "Mail und Passwort des Beszel-Superusers eintragen")
        try:
            async with httpx.AsyncClient(base_url=url, timeout=10) as cli:
                await bootstrap._superuser(cli, email, pw)
        except httpx.HTTPError as exc:
            raise HTTPException(400, tr("Beszel lehnt die Anmeldung ab oder ist nicht erreichbar: {err}", err=type(exc).__name__)) from None
        except bootstrap.BeszelTaken:
            raise HTTPException(400, "Beszel lehnt die Anmeldung ab – Superuser (nicht ein normaler Benutzer) eintragen") from None
        engines.save_remote("beszel", {"url": url, "public_url": public or url, "email": email, "password": pw})
        os.environ.update(BESZEL_URL=url, BESZEL_PUBLIC_URL=public or url, BESZEL_ADMIN_EMAIL=email, BESZEL_ADMIN_PASSWORD=pw)
        os.environ.pop("ADMIN_EMAIL", None)
        os.environ.pop("ADMIN_PASSWORD", None)
        _set_engine_urls()
        CREDS.beszel_user = CREDS.beszel_pass = CREDS.agent_token = CREDS.hub_key = ""
        refresh_soon(0)
        return {"ok": True}
    if b.get("mode") != "local":
        raise HTTPException(400, "mode: local oder remote")
    pw = await _setup_password(me, b)
    email = me.get("email") or ""
    if "@" not in email:
        raise HTTPException(400, "Dein Konto hat keine Mail-Adresse – unter System → Konto eintragen")
    admin_email, admin_pw = engines.beszel_admin()
    if not admin_pw:
        raise HTTPException(400, "BESZEL_ADMIN_PASSWORD fehlt in .env – eintragen, dann docker compose up -d")
    try:
        await bootstrap.ensure_personal_user(BESZEL_URL, admin_email, admin_pw, email, pw)
    except bootstrap.BeszelTaken as exc:
        raise HTTPException(502, str(exc)) from None
    except httpx.HTTPError as exc:
        raise HTTPException(502, tr("Beszel: {err}", err=type(exc).__name__)) from None
    STORE.set_setting("beszel_login", email)
    return {"ok": True}


# ---------------------------------------------------------------- Check-Regeln (pausieren, Priorität)
PRIOS = ("kritisch", "normal", "info")


async def _hc(method: str, path: str, **kw) -> httpx.Response:
    async with httpx.AsyncClient(timeout=15, headers={"X-Api-Key": CREDS.hc_api_key}, limits=NO_KEEPALIVE) as cli:
        r = await cli.request(method, f"{HC_URL}{path}", **kw)
        r.raise_for_status()
        return r


def _hc_error(exc: httpx.HTTPError) -> HTTPException:
    """Fehler von Healthchecks verständlich weitergeben (400 = ungültige Eingabe, z. B. Cron)."""
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 400:
        try:
            msg = exc.response.json().get("error", "")
        except Exception:
            msg = exc.response.text[:200]
        return UserError(400, "Healthchecks lehnt ab: {msg}", msg=msg)
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
        return HTTPException(404, "Job nicht gefunden (inzwischen gelöscht?)")
    return UserError(502, "Healthchecks nicht erreichbar: {e}", e=type(exc).__name__)


def job_alerts_mode() -> str:
    """Wer meldet Job-Ausfälle: "app" (QuietBoard über alle eigenen Kanäle) oder "hc" (Integrationen von Healthchecks).
    Solange nichts festgelegt ist: "hc" – so verhielt sich QuietBoard bisher."""
    m = STORE.get_setting("job_alerts")
    return m if m in ("app", "hc") else "hc"


async def _managed_ids(prio: str) -> set[str]:
    """Integrationen, die QuietBoard einer Priorität zuordnet (settings.channels bzw. Standard „E-Mail“).
    Im Modus "app" keine: Dann meldet QuietBoard selbst, Healthchecks soll für Jobs still bleiben."""
    if job_alerts_mode() == "app":
        return set()
    names = ((cfg.get("settings") or {}).get("channels") or jobs_mod.DEFAULT_CHANNELS).get(prio, [])
    if not names:
        return set()
    by_name = {c["name"]: c["id"] for c in (await _hc("GET", "/api/v3/channels/")).json()["channels"]}
    return {by_name[n] for n in names if n in by_name}


async def _channel_ids(prio: str) -> str:
    """Kanäle für einen NEUEN Job."""
    return ",".join(sorted(await _managed_ids(prio)))


async def _channels_after_prio(current: dict, new_prio: str) -> str | None:
    """Kanäle nach einer Prioritätsänderung: nur die von QuietBoard verwalteten austauschen, alle anderen (von Hand
    in Healthchecks zugewiesenen) bleiben. None = nichts ändern."""
    old_prio = jobs_mod.prio_of(current)
    if old_prio == new_prio or job_alerts_mode() == "app":
        return None
    have = {c for c in (current.get("channels") or "").split(",") if c}
    return ",".join(sorted((have - await _managed_ids(old_prio)) | await _managed_ids(new_prio)))


def _slug_taken(slug: str, except_name: str | None = None) -> str | None:
    """Name eines anderen Jobs mit demselben Slug (Healthchecks könnte Pings dann keinem zuordnen: 409)."""
    return next((c["name"] for c in state["checks"] if c.get("slug") == slug and c["name"] != except_name), None)


def _tz() -> str:
    return (cfg.get("settings") or {}).get("tz") or E("TZ", "") or "UTC"


def _uuid_ok(uuid: str) -> None:
    if not re.fullmatch(r"[0-9a-f-]{36}", uuid):
        raise HTTPException(400)


@app.get("/api/jobs/help")
async def jobs_help(request: Request):
    """Alles, was die Oberfläche für Anleitungen braucht (Ping-Adresse, Webhook, bekannte Hosts)."""
    require_admin(request)
    base = hosts_base(request)
    hosts = sorted({h["name"] for h in state["hosts"]} | {c["host"] for c in state["checks"] if c.get("host")})
    ping = ping_base(base)
    return {
        "hosts": hosts,
        "ping_url": f"{ping}/{CREDS.hc_ping_key or '<ping-key>'}",
        "webhook": f"{base}/api/ingest/pve",
        "token": INGEST_TOKEN,
        "tz": _tz(),
        "types": jobs_mod.TYPES,
    }


@app.post("/api/checks")
async def check_create(request: Request):
    require_admin(request)
    if not CREDS.hc_api_key:
        raise HTTPException(503, "Healthchecks ist noch nicht eingerichtet")
    data = await _body(request)
    try:
        body, prio = jobs_mod.build(data, _tz())
        script = jobs_mod.script_path(data.get("script"))
    except jobs_mod.JobError as exc:
        raise HTTPException(400, str(exc)) from None
    if any(c["name"] == body["name"] for c in state["checks"]):
        raise UserError(409, "Job {name} gibt es schon", name=body["name"])
    other = _slug_taken(body["slug"])
    if other:
        raise UserError(409, "Ping-Adresse {slug} gehört schon zu {other} – bitte anderen Namen wählen", slug=body["slug"], other=other)
    try:
        body["channels"] = await _channel_ids(prio)
        created = (await _hc("POST", "/api/v3/checks/", json=body)).json()
    except httpx.HTTPError as exc:
        raise _hc_error(exc) from None
    uuid = created.get("uuid") or created.get("unique_key")
    if uuid and script:
        set_job_script(uuid, script)
    await refresh(fresh=True)
    form = jobs_mod.to_form(created) | {"script": script}
    return {"ok": True, "check": next((c for c in state["checks"] if c["uuid"] == uuid), None), "form": form}


@app.get("/api/checks/{uuid}")
async def check_get(uuid: str, request: Request):
    require_admin(request)
    _uuid_ok(uuid)
    try:
        return jobs_mod.to_form((await _hc("GET", f"/api/v3/checks/{uuid}")).json()) | {"script": job_scripts().get(uuid, "")}
    except httpx.HTTPError as exc:
        raise _hc_error(exc) from None


@app.put("/api/checks/{uuid}")
async def check_update(uuid: str, request: Request):
    require_admin(request)
    _uuid_ok(uuid)
    try:
        data = await _body(request)
        script = jobs_mod.script_path(data.get("script")) if "script" in data else None
        current = (await _hc("GET", f"/api/v3/checks/{uuid}")).json()
        body, prio = jobs_mod.build(data, _tz(), current=current)
        channels = await _channels_after_prio(current, prio)  # sonst bleiben die Kanäle, wie sie sind
        if channels is not None:
            body["channels"] = channels
        await _hc("POST", f"/api/v3/checks/{uuid}", json=body)
        if script is not None:
            set_job_script(uuid, script)
    except jobs_mod.JobError as exc:
        raise HTTPException(400, str(exc)) from None
    except httpx.HTTPError as exc:
        raise _hc_error(exc) from None
    await refresh(fresh=True)
    return {"ok": True, "check": next((c for c in state["checks"] if c["uuid"] == uuid), None)}


@app.delete("/api/checks/{uuid}")
async def check_delete(uuid: str, request: Request):
    require_admin(request)
    _uuid_ok(uuid)
    try:
        await _hc("DELETE", f"/api/v3/checks/{uuid}")
    except httpx.HTTPError as exc:
        raise _hc_error(exc) from None
    if uuid in job_scripts():
        set_job_script(uuid, "")
    await refresh(fresh=True)
    return {"ok": True}


@app.get("/api/config/export")
async def config_export(request: Request):
    """Jobs und Host-Einstellungen als checks.yaml-Datei (Import: System → Konfiguration oder hc_sync)."""
    require_admin(request)
    tz = _tz()
    try:
        checks = (await _hc("GET", "/api/v3/checks/")).json()["checks"] if CREDS.hc_api_key else []
    except httpx.HTTPError as exc:
        raise _hc_error(exc) from None
    checks = [c for c in checks if "src:app" not in c.get("tags", "")]  # Lebenszeichen gehört nicht in die Datei
    hs = host_settings()
    hosts = {}
    for name in sorted({h["name"] for h in state["hosts"]} | set(hs)):
        x = host_extra(name, hs)
        if x["custom"] or not x["always_on"] or x["links"]:
            hosts[name] = {"beszel": name, "always_on": x["always_on"]} | (
                {"url": {li["label"]: li["url"] for li in x["links"]}} if x["links"] else {}
            )
    doc = {
        "settings": {"tz": tz} | ({"channels": cfg["settings"]["channels"]} if (cfg.get("settings") or {}).get("channels") else {}),
        "hosts": hosts,
        "checks": [jobs_mod.to_yaml_check(c, tz) for c in sorted(checks, key=lambda c: c["name"])],
    }
    head = (
        f"# QuietBoard – Jobs und Hosts, exportiert {now().strftime('%d.%m.%Y %H:%M')}\n"
        "# Import: System → Konfiguration (legt an und aktualisiert, löscht nie)\n"
    )
    text = head + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=140)
    return Response(text, media_type="application/yaml", headers={"Content-Disposition": 'attachment; filename="quietboard-config.yaml"'})


class _NoAliasLoader(yaml.SafeLoader):
    """Wie safe_load, aber ohne Aliase (*name): Verschachtelte Aliase wachsen beim Auswerten exponentiell."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("Aliase (*name) sind im Import nicht erlaubt")
        return super().compose_node(parent, index)


@app.post("/api/config/import")
async def config_import(request: Request):
    """Body: {"yaml": "...", "dry": true|false}. Legt Jobs an/aktualisiert sie und übernimmt Host-Einstellungen – löscht nie.
    Erst wird alles geprüft; gibt es einen Fehler, wird nichts geschrieben (kein halber Import)."""
    require_admin(request)
    b = await _body(request)
    text = b.get("yaml", "")
    if not isinstance(text, str) or len(text) > 200_000:
        raise HTTPException(400, "YAML fehlt oder ist zu groß (höchstens 200 000 Zeichen)")
    try:
        # Im Thread: reines Python-YAML braucht bei großen Dateien spürbar CPU, die App soll derweil antworten
        doc = await asyncio.to_thread(yaml.load, text, _NoAliasLoader) or {}
    except yaml.YAMLError as exc:
        raise UserError(400, "YAML fehlerhaft: {e}", e=str(exc).splitlines()[0]) from None
    if (
        not isinstance(doc, dict)
        or not isinstance(doc.get("checks") or [], list)
        or not isinstance(doc.get("hosts") or {}, dict)
        or not isinstance(doc.get("settings") or {}, dict)
    ):
        raise HTTPException(400, "Erwartet: settings, hosts, checks wie in checks.yaml")
    dry = bool(b.get("dry", True))
    tz = str((doc.get("settings") or {}).get("tz") or _tz())
    checks_in = doc.get("checks") or []
    if checks_in and not CREDS.hc_api_key:
        raise HTTPException(503, "Healthchecks ist noch nicht eingerichtet")
    try:
        existing = {c["name"]: c for c in (await _hc("GET", "/api/v3/checks/")).json()["checks"]} if checks_in else {}
    except httpx.HTTPError as exc:
        raise _hc_error(exc) from None

    # 1. Prüfen
    actions, plan, slugs = [], [], {}
    for c in checks_in:
        label = str(c.get("name", "?")).strip() if isinstance(c, dict) else "?"
        cur = existing.get(label)
        try:
            body, prio = jobs_mod.from_yaml_check(c, tz, current=cur)
        except jobs_mod.JobError as exc:
            actions.append({"name": label, "action": "Fehler", "detail": str(exc)})
            continue
        slug = (cur or {}).get("slug") or body.get("slug") or config.slug(label)
        clash = slugs.get(slug) or next((n for n, e in existing.items() if (e.get("slug") or config.slug(n)) == slug and n != label), None)
        if clash:
            actions.append({"name": label, "action": "Fehler", "detail": f"Ping-Adresse {slug} gehört schon zu {clash}"})
            continue
        slugs[slug] = label
        plan.append((label, body, prio, cur))
        actions.append({"name": label, "action": "aktualisieren" if cur else "anlegen"})
    hosts, hs = [], host_settings()
    for key, h in (doc.get("hosts") or {}).items():
        h = h if isinstance(h, dict) else {}
        name = str(h.get("beszel") or key)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name):
            actions.append({"name": f"Host {name[:40]}", "action": "Fehler", "detail": "Ungültiger Hostname"})
            continue
        url = h.get("url") or {}
        if isinstance(url, str):
            url = {"Weboberfläche": url}
        if not isinstance(url, dict):
            url = {}
        links = [{"label": str(k)[:40], "url": str(v)} for k, v in list(url.items())[:10] if _URL.fullmatch(str(v))]
        hosts.append({"name": name, "always_on": bool(h.get("always_on", True)), "links": len(links)})
        hs[name] = {"always_on": bool(h.get("always_on", True)), "links": links}
    has_errors = any(a["action"] == "Fehler" for a in actions)
    if dry or has_errors:
        return {"dry": True, "checks": actions, "hosts": hosts, "applied": False}

    # 2. Schreiben
    done = {}
    for label, body, prio, cur in plan:
        try:
            if cur:
                channels = await _channels_after_prio(cur, prio)  # sonst bleiben die Kanäle des Checks
                if channels is not None:
                    body["channels"] = channels
                await _hc("POST", f"/api/v3/checks/{cur.get('uuid') or cur.get('unique_key')}", json=body)
            else:
                body["channels"] = await _channel_ids(prio)
                await _hc("POST", "/api/v3/checks/", json=body)
        except httpx.HTTPError as exc:
            done[label] = {"name": label, "action": "Fehler", "detail": _hc_error(exc).detail}
    actions = [done.get(a["name"], a) for a in actions]
    if hosts:
        STORE.set_setting("hosts", hs)
    await refresh(fresh=True)
    return {"dry": False, "checks": actions, "hosts": hosts, "applied": True}


@app.post("/api/checks/{uuid}/{action}")
async def check_action(uuid: str, action: str, request: Request):
    require_admin(request)
    if not re.fullmatch(r"[0-9a-f-]{36}", uuid):
        raise HTTPException(400)
    try:
        if action in ("pause", "resume"):
            await _hc("POST", f"/api/v3/checks/{uuid}/{action}")
        elif action == "prio":
            prio = (await _body(request)).get("prio")
            if prio not in PRIOS:
                raise HTTPException(400, "Priorität: kritisch, normal oder info")
            current = (await _hc("GET", f"/api/v3/checks/{uuid}")).json()
            tags = [t for t in current.get("tags", "").split() if not t.startswith("prio:")] + [f"prio:{prio}"]
            upd = {"tags": " ".join(tags)}
            channels = await _channels_after_prio(current, prio)
            if channels is not None:
                upd["channels"] = channels
            await _hc("POST", f"/api/v3/checks/{uuid}", json=upd)
        else:
            raise HTTPException(404)
    except httpx.HTTPError as exc:
        raise _hc_error(exc) from None
    await refresh(fresh=True)
    return {"ok": True, "check": next((c for c in state["checks"] if c["uuid"] == uuid), None)}


# ---------------------------------------------------------------- Zweiter Faktor (Passkey, Authenticator-App)
def _owner(request: Request) -> str:
    """Wem gehören die Faktoren: lokales Konto, Access-Identität oder (nur Tests/Demo) ohne Anmeldung."""
    user = getattr(request.state, "user", None) or {}
    via = user.get("via")
    if via == "token":
        raise HTTPException(403, "Mit einem API-Token nicht möglich – in der Oberfläche anmelden")
    if via == "access":
        return f"a:{str(user.get('email', '')).lower()}"
    if via == "none":
        return "none"
    return f"u:{user.get('id')}"


def _origin(request: Request) -> str:
    """Herkunft, wie der Browser sie sieht – für Passkeys muss sie genau stimmen.

    Schreibende Anfragen des Browsers tragen sie im Origin-Header; der Zugriffsschutz hat sie da schon als „gleiche
    Seite“ geprüft. Das ist zuverlässiger als Host und Protokoll, die ein Proxy umschreiben kann. Einen gefälschten
    Origin (z. B. per curl) nützt nichts: Ein Passkey unterschreibt nur für seine echte Adresse."""
    o = request.headers.get("origin", "").rstrip("/")
    if o and o != "null" and request.method in UNSAFE:
        return o
    host = request.scope.get("qb_forwarded_host") or request.headers.get("host", "")
    return f"{request.url.scheme}://{host}"


def _mfa_call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except mfa.MfaError as exc:
        raise HTTPException(400, str(exc)) from None


def _later(*args, **kw) -> BackgroundTask:
    """Meldung erst nach der Antwort zustellen: Ein langsamer Mailserver oder Push-Dienst hält die Oberfläche
    (und den Host, der ein Ergebnis meldet) nicht auf."""
    return BackgroundTask(send_signal, *args, **kw)


def _factor_changed(request: Request, text: str) -> BackgroundTask:
    user = request.state.user or {}
    who = user.get("email") or "?"
    add_event("sicherheit", text, tr("Konto: {who}", who=who), "normal")
    return _later(f"🔐 {text}\n{tr('Konto: {who}', who=who)}", url="/#sy")


@app.get("/api/mfa")
async def mfa_state(request: Request):
    owner = _owner(request)
    origin = _origin(request)
    return {"factors": MFA.factors(owner), "passkeys_possible": mfa.passkeys_possible(origin), "rp_id": mfa.rp_from(origin)}


@app.post("/api/mfa/enroll-code")
async def mfa_enroll_code(request: Request):
    """Einrichtungscode für den ersten Faktor ins Server-Log schreiben."""
    owner = _owner(request)
    if not MFA.enroll_code(owner, (request.state.user or {}).get("email") or owner):
        raise HTTPException(400, "Es gibt schon einen Faktor – mit ihm bestätigen")
    return {"ok": True}


@app.post("/api/mfa/challenge")
async def mfa_challenge(request: Request):
    return _mfa_call(MFA.challenge, _owner(request), _origin(request))


@app.post("/api/mfa/confirm")
async def mfa_confirm(request: Request):
    """Body: {passkey: <Antwort von navigator.credentials.get>} | {totp: "123456"} | {code: "ABCD-EFGH"} → {grant}."""
    b = await _body(request)
    pk = b.get("passkey") if isinstance(b.get("passkey"), dict) else None
    return _mfa_call(
        MFA.confirm, _owner(request), passkey=pk, totp_code=str(b.get("totp") or "") or None, code=str(b.get("code") or "") or None
    )


@app.post("/api/mfa/passkey/options")
async def mfa_passkey_options(request: Request):
    """Body: {grant} – vorab bestätigen (so macht es die Oberfläche), sonst grant erst bei POST /api/mfa/passkey."""
    user = request.state.user or {}
    b = await _body(request)
    return _mfa_call(
        MFA.register_options,
        _owner(request),
        _origin(request),
        user.get("email") or "admin",
        user.get("name") or "",
        str(b.get("grant") or ""),
    )


@app.post("/api/mfa/passkey")
async def mfa_passkey_add(request: Request):
    b = await _body(request)
    if not isinstance(b.get("credential"), dict):
        raise HTTPException(400, "credential fehlt")
    f = _mfa_call(MFA.register_finish, _owner(request), b["credential"], str(b.get("name") or ""), str(b.get("grant") or ""))
    return JSONResponse(f, background=_factor_changed(request, tr("Passkey „{name}“ hinzugefügt", name=f["name"])))


@app.post("/api/mfa/totp/begin")
async def mfa_totp_begin(request: Request):
    """Body: {grant} – vorab bestätigen (so macht es die Oberfläche), sonst grant erst bei POST /api/mfa/totp."""
    user = request.state.user or {}
    b = await _body(request)
    return _mfa_call(MFA.totp_begin, _owner(request), user.get("email") or "admin", str(b.get("grant") or ""))


@app.post("/api/mfa/totp")
async def mfa_totp_add(request: Request):
    b = await _body(request)
    f = _mfa_call(MFA.totp_finish, _owner(request), str(b.get("code") or ""), str(b.get("name") or ""), str(b.get("grant") or ""))
    return JSONResponse(f, background=_factor_changed(request, tr("Authenticator-App „{name}“ hinzugefügt", name=f["name"])))


@app.post("/api/mfa/{fid}/delete")
async def mfa_delete(fid: int, request: Request):
    owner = _owner(request)
    b = await _body(request)
    _mfa_call(MFA.use_grant, str(b.get("grant") or ""), owner)
    f = MFA.remove(owner, fid)
    if not f:
        raise HTTPException(404, "Faktor nicht gefunden")
    return JSONResponse({"ok": True}, background=_factor_changed(request, tr("Zweiter Faktor „{name}“ entfernt", name=f["name"])))


# ---------------------------------------------------------------- Updates aus der App (v0.10)
ACTION_LABEL = {"security": "Sicherheitsupdates", "all": "alle Updates", "reboot": "Neustart", "scripts": "Host-Skripte"}


def _remote_call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except remote.RemoteError as exc:
        raise UserError(exc.status, exc.msg, **exc.args_) from None


def remote_overview() -> dict:
    """Je Host: Freigabe (aus dem letzten Bericht) und letzte Anforderung – für die Oberfläche."""
    latest = REMOTE.latest()
    out = {}
    for name in set(flags) | set(latest):
        perm = (flags.get(name) or {}).get("remote")
        if perm or name in latest:
            out[name] = {
                "perm": remote.parse_perm(perm) if perm else None,
                "last": latest.get(name),
                "polled": REMOTE.polled.get(name),
                "scripts": (flags.get(name) or {}).get("scripts", ""),
                "scripts_old": bool(perm) and scripts_old(name),
            }
    return out


def scripts_old(host: str) -> bool:
    """Bringt dieses Image neuere signierte Host-Skripte mit, als der Host zuletzt gemeldet hat?"""
    return bool(HOST_SCRIPTS) and hostscripts.older((flags.get(host) or {}).get("scripts", ""), HOST_SCRIPTS["version"])


def host_scripts_info() -> dict | None:
    """Version in diesem Image; package = Release, aus dem Hosts das Paket einmal von Hand laden können."""
    if not HOST_SCRIPTS:
        return None
    return {"version": HOST_SCRIPTS["version"], "package": APP_VERSION if re.fullmatch(r"v\d+\.\d+\.\d+", APP_VERSION) else None}


async def remote_expire() -> None:
    for j in REMOTE.expire():
        what = tr(ACTION_LABEL[j["action"]])
        if j["status"] == "expired":
            add_event(
                "fernupdate",
                tr("{what} für {host} nicht abgeholt", what=what, host=j["host"]),
                tr("Anforderung nach 1 h verfallen"),
                "info",
            )
        else:
            text = tr("{what} auf {host}: keine Rückmeldung", what=what, host=j["host"])
            add_event("fernupdate", text, j["note"], "normal")
            await send_signal(f"🔴 {text}", dedup_key=f"remote:{j['id']}", url="/#up")


@app.get("/api/remote")
async def remote_list(request: Request, host: str = "", limit: int = 50):
    admin = (request.state.user or {}).get("role") == "admin"
    return {"jobs": REMOTE.list(host or None, limit, with_log=admin), "hosts": remote_overview()}


@app.get("/api/remote/{jid}")
async def remote_get(jid: str, request: Request):
    require_admin(request)
    j = REMOTE.get(jid)
    if not j:
        raise HTTPException(404, "Anforderung nicht gefunden")
    return j


@app.post("/api/hosts/{name}/remote")
async def remote_request(name: str, request: Request):
    """Body: {action: security|all|reboot|scripts, grant}. Nur Admins, nur mit Bestätigung durch einen zweiten Faktor."""
    user = require_admin(request)
    owner = _owner(request)
    b = await _body(request)
    action = str(b.get("action") or "")
    if action not in remote.ACTIONS:
        raise HTTPException(400, "action muss security, all, reboot oder scripts sein")
    if not HOST_RE.fullmatch(name):
        raise HTTPException(400, "Ungültiger Hostname")
    perm = (flags.get(name) or {}).get("remote")
    if not remote.allowed(perm, action):
        raise UserError(400, "{host} erlaubt das nicht (Freigabe in /etc/hc.conf: qb-remote --status)", host=name)
    if action == "scripts" and not HOST_SCRIPTS:
        raise HTTPException(409, "Dieses Image enthält keine signierten Host-Skripte")
    if REMOTE.open_for(name):
        raise UserError(409, "Für {host} ist schon eine Anforderung offen", host=name)
    _mfa_call(MFA.use_grant, str(b.get("grant") or ""), owner)
    j = _remote_call(REMOTE.create, name, action, user.get("email") or owner)
    text = tr("{what} für {host} angefordert", what=tr(ACTION_LABEL[action]), host=name)
    add_event("fernupdate", text, tr("von {who} – der Host holt die Anforderung innerhalb von 5 min ab", who=j["requested_by"]), "info")
    log.info("Fernupdate angefordert: %s %s von %s (%s)", name, action, j["requested_by"], j["id"])
    return JSONResponse(j, background=_later(f"🛠 {text}\n{tr('von {who}', who=j['requested_by'])}", url="/#up"))


@app.post("/api/remote/scripts")
async def remote_scripts_all(request: Request):
    """Body: {grant}. Host-Skripte auf allen Hosts mit alter Fassung aktualisieren, die es erlauben – eine Bestätigung."""
    user = require_admin(request)
    owner = _owner(request)
    b = await _body(request)
    if not HOST_SCRIPTS:
        raise HTTPException(409, "Dieses Image enthält keine signierten Host-Skripte")
    names = [n for n in sorted(flags) if remote.allowed(flags[n].get("remote"), "scripts") and scripts_old(n) and not REMOTE.open_for(n)]
    if not names:
        raise HTTPException(409, "Kein Host mit älteren Skripten, der das erlaubt")
    _mfa_call(MFA.use_grant, str(b.get("grant") or ""), owner)
    who = user.get("email") or owner
    for n in names:
        _remote_call(REMOTE.create, n, "scripts", who)
    text = tr("{what} für {host} angefordert", what=tr(ACTION_LABEL["scripts"]), host=", ".join(names))
    add_event("fernupdate", text, tr("von {who} – der Host holt die Anforderung innerhalb von 5 min ab", who=who), "info")
    log.info("Host-Skripte angefordert: %s von %s", ", ".join(names), who)
    return JSONResponse({"hosts": names}, background=_later(f"🛠 {text}\n{tr('von {who}', who=who)}", url="/#up"))


@app.post("/api/remote/{jid}/cancel")
async def remote_cancel(jid: str, request: Request):
    user = require_admin(request)
    j = _remote_call(REMOTE.cancel, jid)
    add_event(
        "fernupdate", tr("Anforderung für {host} zurückgezogen", host=j["host"]), tr("von {who}", who=user.get("email") or "?"), "info"
    )
    return j


def _host_only(request: Request) -> str:
    """Abruf der Anforderungen nur mit dem eigenen Host-Token – nicht mit dem gemeinsamen Token."""
    who = require_token(request)
    if who["kind"] != "host":
        raise HTTPException(403, "Nur mit dem eigenen Melde-Token des Hosts (upgrade-host.sh --register)")
    return who["host"]


@app.get("/api/ingest/remote/next")
async def remote_next(request: Request):
    host = _host_only(request)
    j = REMOTE.next_for(host)
    if not j:
        return Response(status_code=204)
    return j


@app.get("/api/ingest/remote/scripts/{name}")
async def remote_scripts_file(name: str, request: Request):
    """Signierte Host-Skripte für qb-remote. Öffentlicher Inhalt; der Host prüft die Signatur selbst."""
    _host_only(request)
    if not HOST_SCRIPTS or name not in HOST_SCRIPTS["files"]:
        raise HTTPException(404, "Datei nicht gefunden")
    return Response((HOSTS_DIR / name).read_bytes(), media_type="application/octet-stream")


@app.post("/api/ingest/remote/{jid}/start")
async def remote_start(jid: str, request: Request):
    host = _host_only(request)
    j = _remote_call(REMOTE.start, jid, host)
    log.info("Fernupdate gestartet: %s %s (%s)", host, j["action"], jid)
    return {"ok": True, "action": j["action"]}


@app.post("/api/ingest/remote/{jid}/progress")
async def remote_progress(jid: str, request: Request):
    """Body: {phase: download|install, pct: 0–100, item} – Zwischenstand, nur für die Anzeige."""
    host = _host_only(request)
    b = await _body(request)
    _remote_call(REMOTE.progress, jid, host, b.get("phase"), b.get("pct"), b.get("item"))
    return {"ok": True}


@app.post("/api/ingest/remote/{jid}/result")
async def remote_result(jid: str, request: Request):
    """Body: {status: done|failed|refused, rc, log, note}"""
    host = _host_only(request)
    b = await _body(request)
    rc = b.get("rc")
    rc = rc if isinstance(rc, int) and not isinstance(rc, bool) else None
    j = _remote_call(REMOTE.finish, jid, host, str(b.get("status") or ""), rc, str(b.get("log") or ""), str(b.get("note") or ""))
    what = tr(ACTION_LABEL[j["action"]])
    if j["status"] == "done":
        text = tr("{what} auf {host} eingespielt", what=what, host=host) if j["action"] != "reboot" else tr("{host} startet neu", host=host)
        add_event("fernupdate", text, j["note"] or tr("Anforderung von {who}", who=j["requested_by"]), "info")
        note = _later(f"✅ {text}", dedup_key=f"remote:{jid}", url="/#up")
    else:
        text = (
            tr("{what} auf {host} abgelehnt", what=what, host=host)
            if j["status"] == "refused"
            else tr("{what} auf {host} fehlgeschlagen", what=what, host=host)
        )
        detail = j["note"] or (f"Exit {rc}" if rc is not None else "")
        add_event("fernupdate", text, detail, "normal")
        note = _later(f"🔴 {text}\n{detail}".strip(), dedup_key=f"remote:{jid}", url="/#up")
    log.info("Fernupdate %s: %s %s (%s, rc=%s)", j["status"], host, j["action"], jid, rc)
    return JSONResponse({"ok": True}, background=note)


@app.get("/login")
async def login_page():
    return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-cache"})


@app.get("/invite")
async def invite_page():
    return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-cache", "Referrer-Policy": "no-referrer"})


@app.get("/setup")
async def setup_page():
    if STORE.has_users():
        return RedirectResponse("/login", status_code=303)
    STORE.ensure_setup_code()  # Code erneut ins Log, falls er dort schon weggescrollt ist
    return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------- Frontend
@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/sw.js")
async def sw():
    return FileResponse(STATIC / "sw.js", media_type="application/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
async def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
