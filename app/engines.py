"""Healthchecks und Beszel anbinden und einrichten – Grundlage des Einrichtungsassistenten.

Was wo herkommt (Werte aus der Umgebung/.env gehen immer vor):
- Pflicht in .env: HC_SECRET_KEY (Healthchecks selbst; die App braucht ihn, um den API-Key so abzulegen, wie
  Healthchecks es tut), BESZEL_ADMIN_PASSWORD (Superuser, den Beszel beim ersten Start anlegt), VAPID_PRIVATE_KEY.
- Bestand: HC_API_KEY/HC_PING_KEY und ADMIN_EMAIL/ADMIN_PASSWORD in .env – dann richtet die App nichts neu ein.
- Lokaler Healthchecks: Die App erzeugt API- und Ping-Key selbst (/data/healthchecks.json) und legt Healthchecks
  über das gemeinsame Volume Startskript und Einrichtungsdaten hin (/healthchecks-setup → dort /quietboard).
  Es fließt nichts zurück: Healthchecks bekommt nur Hashes und den Ping-Key.
- Dienste, die woanders laufen: Adresse und Zugang aus dem Assistenten in /data/engines.json.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import socket
import string
import uuid
from pathlib import Path

DATA = Path(os.getenv("DATA_DIR", "/data"))
SETUP_DIR = Path(os.getenv("HC_SETUP_DIR", "/healthchecks-setup"))
HCFILES = Path(__file__).parent / "hcfiles"
HC_KEYS = "healthchecks.json"
ENGINES = "engines.json"
BESZEL_DEFAULT_ADMIN = "quietboard@admin.local"
_ALNUM = string.ascii_letters + string.digits

# Pflicht-Secrets: Name → (wofür, Befehl zum Erzeugen)
SECRETS = {
    "HC_SECRET_KEY": ("Healthchecks", "openssl rand -hex 32"),
    "BESZEL_ADMIN_PASSWORD": ("Beszel", "openssl rand -hex 24"),
    "VAPID_PRIVATE_KEY": ("Push", "docker compose run --rm --no-deps status python -m app.push genkey"),
}


# Vorschläge für fehlende Secrets: frisch erzeugt, bis zum Neustart der App gleich (der Assistent zeigt sie nur
# angemeldeten Admins – nie auf der öffentlichen Seite für das erste Konto).
_SUGGESTED: dict[str, str] = {}


def _vapid_key() -> str:
    """Privater P-256-Schlüssel, roh (32 Byte) als base64url – wie `python -m app.push genkey`."""
    from cryptography.hazmat.primitives.asymmetric import ec

    k = ec.generate_private_key(ec.SECP256R1())
    return base64.urlsafe_b64encode(k.private_numbers().private_value.to_bytes(32, "big")).rstrip(b"=").decode()


def suggestion(key: str) -> str:
    makers = {
        "HC_SECRET_KEY": lambda: secrets.token_hex(32),
        "BESZEL_ADMIN_PASSWORD": lambda: secrets.token_hex(24),
        "VAPID_PRIVATE_KEY": _vapid_key,
    }
    if key not in _SUGGESTED:
        _SUGGESTED[key] = makers[key]()
    return _SUGGESTED[key]


# ---------------------------------------------------------------- Dateien in /data
def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, obj: dict, mode: int = 0o600) -> None:
    """Atomar schreiben, von Anfang an mit den richtigen Rechten."""
    tmp = path.with_name(f".{path.name}.tmp")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, mode)  # umask darf die Rechte nicht verkleinern (Healthchecks muss 0644 lesen)
    tmp.replace(path)


def remote() -> dict:
    """Zugänge zu Diensten, die woanders laufen (aus dem Assistenten)."""
    return _read(DATA / ENGINES)


def save_remote(kind: str, values: dict) -> None:
    data = remote()
    data[kind] = values
    _write(DATA / ENGINES, data)


def apply_to_environ(env=os.environ) -> list[str]:
    """Beim Start: Zugänge aus dem Assistenten übernehmen, wo die Umgebung nichts vorgibt."""
    r = remote()
    mapping = {
        "HC_URL": r.get("hc", {}).get("url"),
        "HC_PUBLIC_URL": r.get("hc", {}).get("public_url"),
        "HC_API_KEY": r.get("hc", {}).get("api_key"),
        "HC_PING_KEY": r.get("hc", {}).get("ping_key"),
        "BESZEL_URL": r.get("beszel", {}).get("url"),
        "BESZEL_PUBLIC_URL": r.get("beszel", {}).get("public_url"),
        "BESZEL_ADMIN_EMAIL": r.get("beszel", {}).get("email"),
        "BESZEL_ADMIN_PASSWORD": r.get("beszel", {}).get("password"),
    }
    taken = []
    for k, v in mapping.items():
        if v and not env.get(k):
            env[k] = v
            taken.append(k)
    return taken


# ---------------------------------------------------------------- Zugänge
_BESZEL_WORKING: dict = {}  # Superuser, mit dem die Anmeldung zuletzt geklappt hat (Schlüssel: Kandidaten)


def beszel_admins(env=os.environ) -> list[tuple[str, str]]:
    """Mögliche Superuser für Beszel, in dieser Reihenfolge: Bestand (ADMIN_EMAIL/ADMIN_PASSWORD), dann BESZEL_ADMIN_*
    (so legt die Compose ihn bei einem frischen Beszel an). Beide zu probieren hilft, wenn eine alte .env mit ADMIN_*
    auf ein neu aufgesetztes Beszel trifft."""
    out = []
    if env.get("ADMIN_EMAIL") and env.get("ADMIN_PASSWORD"):
        out.append((env["ADMIN_EMAIL"], env["ADMIN_PASSWORD"]))
    pair = (env.get("BESZEL_ADMIN_EMAIL") or BESZEL_DEFAULT_ADMIN, env.get("BESZEL_ADMIN_PASSWORD", ""))
    if pair[1] and pair not in out:
        out.append(pair)
    return out


def beszel_admin(env=os.environ) -> tuple[str, str]:
    """Superuser für Beszel: der zuletzt erfolgreiche Kandidat, sonst der erste (siehe beszel_admins)."""
    cands = beszel_admins(env)
    hit = _BESZEL_WORKING.get(tuple(cands))
    if hit in cands:
        return hit
    return cands[0] if cands else (env.get("BESZEL_ADMIN_EMAIL") or BESZEL_DEFAULT_ADMIN, "")


def beszel_admin_ok(pair: tuple[str, str], env=os.environ) -> None:
    _BESZEL_WORKING.clear()
    _BESZEL_WORKING[tuple(beszel_admins(env))] = pair


def hc_adopted(env=os.environ) -> bool:
    """Bestehende Installation: Keys stehen in .env – die App richtet Healthchecks nicht ein."""
    return bool(env.get("HC_API_KEY") and env.get("HC_PING_KEY"))


def hc_remote(env=os.environ) -> bool:
    return bool(remote().get("hc")) or not _default_url(env.get("HC_URL", ""), "healthchecks")


def beszel_remote(env=os.environ) -> bool:
    return bool(remote().get("beszel")) or not _default_url(env.get("BESZEL_URL", ""), "beszel")


def _default_url(url: str, name: str) -> bool:
    return not url or url.rstrip("/") in (f"http://{name}:8000", f"http://{name}:8090")


async def resolvable(host: str) -> bool:
    """Läuft ein Dienst dieses Namens im Docker-Netz? (Die compose.yaml selbst sieht der Container nicht.)"""
    try:
        await asyncio.wait_for(asyncio.to_thread(socket.getaddrinfo, host, None), 3)
        return True
    except (OSError, TimeoutError):
        return False


# ---------------------------------------------------------------- Pflichtwerte und Rechte
def problems(env=os.environ) -> list[dict]:
    """Was fehlt bzw. nicht stimmt – je Eintrag Schlüssel, Text und Befehl zur Behebung."""
    out = []

    def need(key: str) -> None:
        what, cmd = SECRETS[key]
        out.append({"key": key, "text": "{key} fehlt in .env ({what})", "what": what, "fix": cmd})

    if not env.get("HC_SECRET_KEY") and not hc_remote(env):
        need("HC_SECRET_KEY")
    if not beszel_admin(env)[1] and not beszel_remote(env):
        need("BESZEL_ADMIN_PASSWORD")
    if not env.get("VAPID_PRIVATE_KEY"):
        need("VAPID_PRIVATE_KEY")
    if not writable(DATA):
        out.append(
            {
                "key": "STATUS_DATA",
                "text": "Datenordner der App nicht beschreibbar (UID 10001)",
                "what": "/data",
                "fix": "docker run --rm -v <pfad>:/d alpine:3.22 chown -R 10001 /d",
            }
        )
    if not hc_remote(env) and not writable(SETUP_DIR):
        out.append(
            {
                "key": "healthchecks-setup",
                "text": "Volume healthchecks-setup nicht beschreibbar (UID 10001)",
                "what": "/healthchecks-setup",
                "fix": "docker compose down && docker volume rm quietboard_healthchecks-setup && docker compose up -d",
            }
        )
    return out


def writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".quietboard-schreibtest"
        probe.write_text("x")
        probe.unlink()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- Healthchecks: Keys und Einrichtung
def _token(n: int, alphabet: str = _ALNUM) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(n))


def new_api_key() -> str:
    """Schreib-Key im Format von Healthchecks: hcw_ + 28 Zeichen ohne - und _."""
    return "hcw_" + _token(28)


def api_key_hash(key: str, secret_key: str) -> str:
    """So speichert Healthchecks den Key (hc/accounts/models.py, Project._make_api_key): 8 Zeichen des Zufallsteils,
    Punkt, HMAC-SHA256 mit SECRET_KEY über den ganzen Key."""
    digest = hmac.digest(secret_key.encode(), key.encode(), "sha256")
    return key[4:12] + "." + digest.hex()


def new_ping_key() -> str:
    return _token(22, string.ascii_lowercase + string.digits)


def password_hash(password: str, iterations: int = 1_000_000) -> str:
    """Passwort im Format von Django (pbkdf2_sha256) – Healthchecks bekommt nur diesen Hash."""
    salt = _token(22)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${base64.b64encode(dk).decode()}"


def hc_keys() -> dict:
    return _read(DATA / HC_KEYS)


def write_hc_files(env=os.environ) -> None:
    """Startskript und Einrichtungsskript für Healthchecks bereitlegen (bei jedem Start, neueste Fassung)."""
    for name in ("start.sh", "setup.py"):
        tmp = SETUP_DIR / f".{name}.tmp"
        tmp.write_bytes((HCFILES / name).read_bytes())
        os.chmod(tmp, 0o644)
        tmp.replace(SETUP_DIR / name)
    marker = SETUP_DIR / "adopt"
    if hc_adopted(env):
        marker.write_text("Keys der bestehenden Installation stehen in .env\n")
        os.chmod(marker, 0o644)
    else:
        with contextlib.suppress(FileNotFoundError):
            marker.unlink()


def prepare_hc_setup(email: str, password: str, site_name: str, secret_key: str) -> dict:
    """Keys erzeugen (vorhandene bleiben – Hosts nutzen den Ping-Key) und die Einrichtung für Healthchecks
    bereitlegen. Gespeichert wird sofort, damit ein Neustart mittendrin keine neuen Keys erzeugt."""
    keys = hc_keys()
    keys.setdefault("project", str(uuid.uuid4()))
    keys.setdefault("api_key", new_api_key())
    keys.setdefault("ping_key", new_ping_key())
    keys["pending"] = True
    _write(DATA / HC_KEYS, keys)
    _write(
        SETUP_DIR / "setup.json",
        {
            "project": keys["project"],
            "site_name": site_name,
            "email": email,
            "password_hash": password_hash(password),
            "api_key_hash": api_key_hash(keys["api_key"], secret_key),
            "ping_key": keys["ping_key"],
        },
        mode=0o644,  # Healthchecks (UID 999) liest; enthält nur Hashes und den Ping-Key
    )
    return keys


def finish_hc_setup() -> None:
    """Healthchecks hat die Keys angenommen: Einrichtungsdaten wieder entfernen."""
    keys = hc_keys()
    keys.pop("pending", None)
    _write(DATA / HC_KEYS, keys)
    with contextlib.suppress(FileNotFoundError):
        (SETUP_DIR / "setup.json").unlink()
