"""Updates auf Hosts aus der App anfordern (v0.10).

Die App schickt keine Befehle. Ein Admin legt eine Anforderung an; der Host (`qb-remote`, Timer alle 5 min) fragt mit
seinem eigenen Token nach, führt nur fest eingebaute Aktionen aus – und nur, soweit `/etc/hc.conf` sie freigibt – und
meldet das Ergebnis. Die Tabelle ist zugleich das Protokoll jeder Anforderung.

Zustände: pending → running → done | failed;  pending → refused | cancelled | expired;  running → failed (Zeitlimit)
"""

from __future__ import annotations

import secrets
import time

ACTIONS = ("security", "all", "reboot", "scripts")
LEVELS = ("no", "security", "all")
PENDING_TTL = 3600  # nicht abgeholt → verfällt (ein ausgeschalteter Host soll nicht Tage später loslegen)
RUNNING_TTL = 3 * 3600  # läuft ohne Ergebnis → fehlgeschlagen
KEEP = 1000
LOG_MAX = 8000
OPEN = ("pending", "running")
PHASES = ("download", "install")

SCHEMA = """
CREATE TABLE IF NOT EXISTS remote_jobs (
    id TEXT PRIMARY KEY, host TEXT NOT NULL, action TEXT NOT NULL, requested_by TEXT NOT NULL,
    requested_at REAL NOT NULL, status TEXT NOT NULL, started_at REAL, finished_at REAL, rc INTEGER,
    log TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS remote_host ON remote_jobs(host, requested_at);
"""


class RemoteError(Exception):
    def __init__(self, status: int, msg: str, **args):
        super().__init__(msg.format(**args))
        self.status, self.msg, self.args_ = status, msg, args


def parse_perm(raw) -> dict:
    """Freigabe aus dem Update-Bericht des Hosts: {"update": no|security|all, "reboot": bool, "docker": bool, "scripts": bool}."""
    raw = raw if isinstance(raw, dict) else {}
    level = str(raw.get("update", "no")).strip().lower()
    return {"update": level if level in LEVELS else "no", **{k: raw.get(k) is True for k in ("reboot", "docker", "scripts")}}


def allowed(perm: dict | None, action: str) -> bool:
    perm = parse_perm(perm)
    if action in ("reboot", "scripts"):
        return perm[action]
    if action not in ACTIONS:
        return False
    return LEVELS.index(perm["update"]) >= LEVELS.index(action)


def _row(r, with_log: bool = True) -> dict:
    d = dict(r)
    if not with_log:
        d.pop("log", None)
    return d


class Remote:
    def __init__(self, store):
        self.store = store
        # Fortschritt laufender Anforderungen, nur im Speicher: Der Host meldet alle paar Sekunden neu, nach dem Ende
        # zählt das Ergebnis
        self._progress: dict[str, dict] = {}
        self.polled: dict[str, float] = {}  # Host → letzte Nachfrage (für „holt sie in etwa n min ab“)
        with store._lock:
            store._db.executescript(SCHEMA)

    def get(self, jid: str) -> dict | None:
        rows = self.store._q("SELECT * FROM remote_jobs WHERE id=?", (jid,))
        return _row(rows[0]) if rows else None

    def list(self, host: str | None = None, limit: int = 50, with_log: bool = False) -> list[dict]:
        limit = max(1, min(int(limit), 500))
        if host:
            rows = self.store._q("SELECT * FROM remote_jobs WHERE host=? ORDER BY requested_at DESC LIMIT ?", (host, limit))
        else:
            rows = self.store._q("SELECT * FROM remote_jobs ORDER BY requested_at DESC LIMIT ?", (limit,))
        return [_row(r, with_log) for r in rows]

    def latest(self) -> dict[str, dict]:
        """Letzte Anforderung je Host (ohne Protokoll) – für die Übersicht."""
        rows = self.store._q(
            "SELECT * FROM remote_jobs r WHERE requested_at = (SELECT MAX(requested_at) FROM remote_jobs WHERE host=r.host)"
        )
        return {r["host"]: self._with_progress(_row(r, False)) for r in rows}

    def _with_progress(self, j: dict) -> dict:
        p = self._progress.get(j["id"]) if j["status"] == "running" else None
        return {**j, "progress": p} if p else j

    def open_for(self, host: str) -> dict | None:
        rows = self.store._q("SELECT * FROM remote_jobs WHERE host=? AND status IN ('pending','running') LIMIT 1", (host,))
        return _row(rows[0]) if rows else None

    def create(self, host: str, action: str, by: str) -> dict:
        if action not in ACTIONS:
            raise RemoteError(400, "Unbekannte Aktion {action}", action=action)
        if self.open_for(host):
            raise RemoteError(409, "Für {host} ist schon eine Anforderung offen", host=host)
        jid = secrets.token_hex(8)
        self.store._x(
            "INSERT INTO remote_jobs (id, host, action, requested_by, requested_at, status) VALUES (?,?,?,?,?, 'pending')",
            (jid, host, action, by[:254], time.time()),
        )
        self.store._n("DELETE FROM remote_jobs WHERE id NOT IN (SELECT id FROM remote_jobs ORDER BY requested_at DESC LIMIT ?)", (KEEP,))
        return self.get(jid)

    def next_for(self, host: str) -> dict | None:
        self.polled[host] = time.time()
        self.expire()
        rows = self.store._q("SELECT id, action FROM remote_jobs WHERE host=? AND status='pending' ORDER BY requested_at LIMIT 1", (host,))
        return dict(rows[0]) if rows else None

    def _own(self, jid: str, host: str) -> dict:
        j = self.get(jid)
        if not j or j["host"] != host:
            raise RemoteError(404, "Anforderung nicht gefunden")
        return j

    def start(self, jid: str, host: str) -> dict:
        self._own(jid, host)
        if not self.store._n("UPDATE remote_jobs SET status='running', started_at=? WHERE id=? AND status='pending'", (time.time(), jid)):
            raise RemoteError(409, "Anforderung ist nicht mehr offen")
        return self.get(jid)

    def progress(self, jid: str, host: str, phase, pct, item="") -> None:
        """Zwischenstand vom Host: Phase (download|install), Prozent dieser Phase, Datei n/m bzw. Paketname."""
        if self._own(jid, host)["status"] != "running":
            raise RemoteError(409, "Anforderung ist nicht mehr offen")
        if phase not in PHASES or isinstance(pct, bool) or not isinstance(pct, int | float) or not 0 <= pct <= 100:
            raise RemoteError(400, "phase muss download oder install sein, pct 0 bis 100")
        self._progress = {k: v for k, v in self._progress.items() if v["at"] > time.time() - RUNNING_TTL}
        self._progress[jid] = {"phase": phase, "pct": int(pct), "item": str(item or "")[:100], "at": time.time()}

    def finish(self, jid: str, host: str, status: str, rc: int | None, log: str, note: str = "") -> dict:
        j = self._own(jid, host)
        if status not in ("done", "failed", "refused"):
            raise RemoteError(400, "status muss done, failed oder refused sein")
        allowed_from = ("pending",) if status == "refused" else ("running",)
        if j["status"] not in allowed_from:
            raise RemoteError(409, "Anforderung ist nicht mehr offen")
        self._progress.pop(jid, None)
        log = (log or "")[-LOG_MAX:]
        self.store._n(
            "UPDATE remote_jobs SET status=?, finished_at=?, rc=?, log=?, note=? WHERE id=? AND status=?",
            (status, time.time(), rc, log, (note or "")[:200], jid, j["status"]),
        )
        return self.get(jid)

    def cancel(self, jid: str) -> dict:
        j = self.get(jid)
        if not j:
            raise RemoteError(404, "Anforderung nicht gefunden")
        if not self.store._n(
            "UPDATE remote_jobs SET status='cancelled', finished_at=? WHERE id=? AND status='pending'", (time.time(), jid)
        ):
            raise RemoteError(409, "Nur offene, noch nicht gestartete Anforderungen lassen sich zurückziehen")
        return self.get(jid)

    def expire(self, at: float | None = None) -> list[dict]:
        """Verfallene Anforderungen abschließen. Rückgabe: geänderte (für Ereignis und Meldung)."""
        t = time.time() if at is None else at
        changed = []
        for r in self.store._q("SELECT * FROM remote_jobs WHERE status='pending' AND requested_at < ?", (t - PENDING_TTL,)):
            if self.store._n(
                "UPDATE remote_jobs SET status='expired', finished_at=?, note='nicht abgeholt' WHERE id=? AND status='pending'",
                (t, r["id"]),
            ):
                changed.append(self.get(r["id"]))
        for r in self.store._q("SELECT * FROM remote_jobs WHERE status='running' AND started_at < ?", (t - RUNNING_TTL,)):
            if self.store._n(
                "UPDATE remote_jobs SET status='failed', finished_at=?, note='keine Rückmeldung vom Host' WHERE id=? AND status='running'",
                (t, r["id"]),
            ):
                changed.append(self.get(r["id"]))
        return changed
