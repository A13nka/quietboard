"""Jobs über die Oberfläche: Formularwerte ↔ Healthchecks-Check (Name, Zeitplan, Karenz, Tags).

Ein Job ist ein Healthchecks-Check mit dem Namen `<host>/<job>` und Tags:
    host:<host> typ:<typ> prio:<prio> src:<hc|url|pve|pbs> [ev:<typ,…> job:<id> ds:<datastore>]
`src` sagt, wie sich der Job meldet: `hc` (Helfer auf dem Host), `url` (andere Software mit Ping-URL),
`pve`/`pbs` (Proxmox-Webhook; `ev`, `job`, `ds` wählen die passenden Ereignisse aus).
checks.yaml bleibt als Alternative erhalten; dort definierte Checks werden wie bisher abgeglichen.
"""

from __future__ import annotations

import re

from . import config

PRIOS = ("kritisch", "normal", "info")
TYPES = ("backup", "sync", "zertifikat", "skript", "wartung", "verify", "gc", "prune", "sonstiges")
SOURCES = ("hc", "url", "pve", "pbs")
MANAGED_TAGS = ("host", "typ", "prio", "src", "ev", "job", "ds")
DEFAULT_CHANNELS = {"kritisch": ["E-Mail"], "normal": ["E-Mail"], "info": []}

_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,47}")
_TAGVAL = re.compile(r"[A-Za-z0-9._:,-]{1,80}")
DESC_MAX = 10_000  # Beschreibung: lieber ablehnen als still kürzen (übernommene Checks haben oft lange Notizen)
_MIN, _MAX = 60, 365 * 86400


class JobError(ValueError):
    """Ungültige Eingabe – Text geht als Fehlermeldung an die Oberfläche."""


def _dur(value: object, what: str) -> int:
    try:
        sec = config.seconds(str(value).strip())
    except ValueError:
        raise JobError(f"{what}: Zeitangabe wie 30m, 2h oder 1d") from None
    if not _MIN <= sec <= _MAX:
        raise JobError(f"{what}: zwischen 1 Minute und 365 Tagen")
    return sec


_CRON_FIELDS = (("Minute", 0, 59), ("Stunde", 0, 23), ("Tag", 1, 31), ("Monat", 1, 12), ("Wochentag", 0, 7))
_CRON_NAMES = (
    {},
    {},
    {},
    {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))},
    {d: i for i, d in enumerate(("sun", "mon", "tue", "wed", "thu", "fri", "sat"))},
)


def cron_check(expr: str) -> None:
    """Cron mit 5 Feldern prüfen – dieselben Regeln wie die Hilfe in der Oberfläche (app/static/index.html, cronParse).

    Erlaubt: *, Zahl, a-b, Schritte (*/n, a-b/n, a/n), Listen, Namen (jan, mon); zusätzlich L im Tag und n#k/nL im
    Wochentag, wie Healthchecks sie kennt."""
    fields = expr.split()
    if len(fields) != 5:
        raise JobError('Zeitplan: Cron mit 5 Feldern, z. B. "0 3 * * *" (täglich 3:00)')
    for i, field in enumerate(fields):
        what = _CRON_FIELDS[i][0]
        for part in field.split(","):
            if i == 2 and part.upper() == "L" or i == 4 and re.fullmatch(r"[0-7](#[1-5]|L)", part, re.I):
                continue
            rng, _, step = part.partition("/")
            if step and (not step.isdigit() or not 1 <= int(step) <= _CRON_FIELDS[i][2]):
                raise JobError(f"Zeitplan: {what} „{field}“ – Schritt nach / ungültig")
            if rng == "*":
                continue
            a, dash, b = rng.partition("-")
            if not a or (dash and not b):
                raise JobError(f"Zeitplan: {what} „{field}“ ist kein gültiger Wert")
            if dash and _cron_num(a, i, field) > _cron_num(b, i, field):
                raise JobError(f"Zeitplan: {what} „{field}“ – Bereich rückwärts")
            _cron_num(a, i, field)


def _cron_num(v: str, i: int, field: str) -> int:
    what, lo, hi = _CRON_FIELDS[i]
    n = _CRON_NAMES[i].get(v.lower()) if v.isalpha() else (int(v) if v.isdigit() else None)
    if n is None or not lo <= n <= hi:
        raise JobError(f"Zeitplan: {what} „{field}“ – erlaubt {lo}–{hi}")
    return n


def script_path(value: object) -> str:
    """Optionaler Pfad zum Skript (mit Argumenten) für die fertigen Befehle der Anleitung.

    Absolut, eine Zeile, ohne ' (steht in einfachen Anführungszeichen) und ohne % (Cron macht daraus einen Zeilenumbruch)."""
    s = str(value or "").strip()
    if not s:
        return ""
    if len(s) > 300 or not s.startswith("/") or any(ch in s for ch in "'%\n\r\t") or not s.isprintable():
        raise JobError("Pfad zum Skript: absolut (beginnt mit /), eine Zeile, ohne ' und %")
    return s


def human(sec: int | None) -> str:
    """3600 → 1h, 5400 → 90m, 86400 → 1d (für das Bearbeiten-Formular)."""
    if not sec:
        return ""
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if sec % n == 0:
            return f"{sec // n}{unit}"
    return f"{sec}s"


def _tags(tag_str: str) -> dict:
    return dict(t.split(":", 1) for t in (tag_str or "").split() if ":" in t)


def _plain_tags(tag_str: str) -> list[str]:
    """Tags ohne Doppelpunkt (z. B. „wichtig“, „offsite“) – gehören dem Benutzer und bleiben beim Bearbeiten erhalten."""
    return [t for t in (tag_str or "").split() if ":" not in t]


def prio_of(check: dict) -> str:
    return _tags(check.get("tags", "")).get("prio", "normal")


def match_from_tags(tags: dict) -> dict | None:
    """Tags eines GUI-Jobs → match-Block wie in checks.yaml (für PVE/PBS-Webhooks)."""
    src = tags.get("src")
    if src not in ("pve", "pbs"):
        return None
    m: dict = {"source": src, "host": tags.get("host", "")}
    if tags.get("ev"):
        m["type"] = tags["ev"].split(",")
    if tags.get("job"):
        m["job_id"] = tags["job"]
    if tags.get("ds"):
        m["datastore"] = tags["ds"]
    return m


def build(d: dict, tz: str, current: dict | None = None, extra_tags: dict | None = None) -> tuple[dict, str]:
    """Formular → Healthchecks-Body. Beim Bearbeiten (current = Check aus Healthchecks) bleiben Name und Slug.

    Gibt (body, prio) zurück; die Kanäle setzt der Aufrufer passend zur Priorität."""
    if current:
        name = current["name"]
        host = _tags(current.get("tags", "")).get("host") or name.split("/", 1)[0]
    else:
        host = str(d.get("host", "")).strip().lower()
        job = str(d.get("job", "")).strip().lower()
        if not _NAME.fullmatch(host):
            raise JobError("Host: Kleinbuchstaben, Ziffern, Punkt, Binde- oder Unterstrich")
        if not _NAME.fullmatch(job):
            raise JobError("Name: Kleinbuchstaben, Ziffern, Punkt, Binde- oder Unterstrich, z. B. restic-offsite")
        name = f"{host}/{job}"

    prio = d.get("prio") or "normal"
    if prio not in PRIOS:
        raise JobError("Priorität: kritisch, normal oder info")
    typ = str(d.get("typ") or "skript").strip().lower()
    if not _NAME.fullmatch(typ):
        raise JobError("Art: ein Wort, z. B. " + ", ".join(TYPES[:4]))
    src = d.get("src") or "hc"
    if src not in SOURCES:
        raise JobError("Meldeweg unbekannt")

    tags = {k: v for k, v in _tags((current or {}).get("tags", "")).items() if k not in MANAGED_TAGS}
    tags.update({str(k): str(v) for k, v in (extra_tags or {}).items() if k not in MANAGED_TAGS and _TAGVAL.fullmatch(str(v))})
    tags.update(host=host, typ=typ, prio=prio, src=src)
    if src in ("pve", "pbs"):
        ev = str(d.get("ev") or "").strip().lower().replace(" ", "")
        if not ev or not _TAGVAL.fullmatch(ev):
            raise JobError("Ereignis: z. B. vzdump (PVE) oder verify, gc, prune, sync (PBS)")
        tags["ev"] = ev
        for key, field in (("job", "job_id"), ("ds", "ds")):
            val = str(d.get(field) or "").strip()
            if val:
                if not _TAGVAL.fullmatch(val):
                    raise JobError("Job-ID/Datastore: nur Buchstaben, Ziffern, Punkt, Binde- oder Unterstrich")
                tags[key] = val

    desc = str(d.get("desc") or "")
    if len(desc) > DESC_MAX:
        raise JobError("Beschreibung: höchstens 10 000 Zeichen")
    plain = [t for t in _plain_tags((current or {}).get("tags", "")) if t not in tags]
    body: dict = {
        "name": name,
        "tags": " ".join([config.tag_string(tags), *plain]).strip(),
        "desc": desc,
        "grace": _dur(d.get("grace") or "1h", "Darf dauern"),
    }
    if not current:
        body["slug"] = config.slug(name)
    if (d.get("mode") or "cron") == "cron":
        raw = str(d.get("schedule") or "").strip()
        # Cron (5 Felder) oder OnCalendar (systemd-Syntax, z. B. übernommene Checks) – Healthchecks prüft genau
        schedule = " ".join(raw.split()) if len(raw.split()) == 5 else raw
        oncalendar = re.search(r"[0-9*]|\b(minutely|hourly|daily|weekly|monthly|quarterly|semiannually|yearly|annually)\b", schedule)
        if not schedule or len(schedule) > 100 or (len(schedule.split()) != 5 and not oncalendar):
            raise JobError('Zeitplan: Cron mit 5 Feldern, z. B. "0 3 * * *" (täglich 3:00)')
        if len(schedule.split()) == 5 and not re.search(r"[:.]", schedule):  # OnCalendar enthält : oder .
            cron_check(schedule)
        body.update(schedule=schedule, tz=str(d.get("tz") or tz))
    else:
        body["timeout"] = _dur(d.get("period"), "Intervall")
    return body, prio


def to_form(c: dict) -> dict:
    """Healthchecks-Check → Werte fürs Bearbeiten-Formular."""
    tags = _tags(c.get("tags", ""))
    host, _, job = c["name"].partition("/")
    cron = bool(c.get("schedule"))
    return {
        "host": tags.get("host", host),
        "job": job or c["name"],
        "mode": "cron" if cron else "period",
        "schedule": c.get("schedule", "") if cron else "",
        "tz": c.get("tz", ""),
        "period": "" if cron else human(c.get("timeout")),
        "grace": human(c.get("grace")),
        "prio": tags.get("prio", "normal"),
        "typ": tags.get("typ", "skript"),
        "src": tags.get("src", "hc"),
        "ev": tags.get("ev", ""),
        "job_id": tags.get("job", ""),
        "ds": tags.get("ds", ""),
        "desc": c.get("desc", ""),
        "slug": c.get("slug") or config.slug(c["name"]),
    }


# ---------------------------------------------------------------- YAML (checks.yaml-Format)
def to_yaml_check(c: dict, tz: str) -> dict:
    """Healthchecks-Check → Eintrag für checks.yaml (auch mit hc_sync nutzbar)."""
    tags = _tags(c.get("tags", ""))
    out: dict = {"name": c["name"], "tags": {k: v for k, v in tags.items() if k not in ("ev", "job", "ds")}}
    if tags.get("src") == "hc":
        out["tags"].pop("src")
    if c.get("schedule"):
        out["schedule"] = c["schedule"]
        if c.get("tz") and c["tz"] != tz:
            out["tz"] = c["tz"]
    else:
        out["period"] = human(c.get("timeout"))
    out["grace"] = human(c.get("grace"))
    if c.get("desc"):
        out["desc"] = c["desc"]
    m = match_from_tags(tags)
    if m:
        if len(m.get("type", [])) == 1:
            m["type"] = m["type"][0]
        out["match"] = m
    return out


def from_yaml_check(c: dict, tz: str, current: dict | None = None) -> tuple[dict, str]:
    """Eintrag aus checks.yaml → Healthchecks-Body (wie build, PVE/PBS-match wird zu Tags).

    current = vorhandener Check gleichen Namens: Name und Slug bleiben, wie sie sind (auch mit Großbuchstaben oder
    Leerzeichen aus übernommenen Installationen); nur neue Checks müssen dem Namensschema folgen."""
    if not isinstance(c, dict) or not c.get("name"):
        raise JobError("Eintrag ohne name")
    if not isinstance(c.get("tags") or {}, dict) or not isinstance(c.get("match") or {}, dict):
        raise JobError("tags und match müssen Blöcke sein")
    name = str(c["name"]).strip().lower()
    host, sep, job = name.partition("/")
    if not sep:
        host, job = (c.get("tags") or {}).get("host", "sonstige"), name
    tags = {str(k): str(v) for k, v in (c.get("tags") or {}).items()}
    m = c.get("match") or {}
    types = m.get("type")
    d = {
        "host": host,
        "job": job,
        "mode": "cron" if c.get("schedule") else "period",
        "schedule": c.get("schedule", ""),
        "tz": c.get("tz") or tz,
        "period": c.get("period", "1d"),
        "grace": c.get("grace", "1h"),
        "prio": tags.get("prio", "normal"),
        "typ": tags.get("typ", "skript"),
        "src": tags.get("src") or m.get("source") or "hc",
        "ev": ",".join(types) if isinstance(types, list) else (types or ""),
        "job_id": m.get("job_id", ""),
        "ds": m.get("datastore", ""),
        "desc": c.get("desc", ""),
    }
    if d["src"] in ("pve", "pbs") and not d["ev"]:
        d["ev"] = "vzdump" if d["src"] == "pve" else "verify"
    extra = {k: v for k, v in tags.items() if k != "host"}
    if current:
        body, prio = build(d, tz, current=current, extra_tags=extra)
        body.pop("slug", None)
        return body, prio
    body, prio = build(d, tz, extra_tags=extra)
    body["name"] = str(c["name"]).strip()  # Name wie in der Datei
    body["slug"] = config.slug(body["name"])
    return body, prio
