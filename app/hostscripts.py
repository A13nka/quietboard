"""Signierte Host-Skripte, die QuietBoard an Hosts ausliefert (Entscheidung 0009).

Die App liefert nur aus: Vertrauen entsteht auf dem Host, der die Signatur über `scripts.manifest` mit seinem eigenen
Schlüssel prüft. Passen Manifest und Dateien nicht zusammen oder fehlt die Signatur (Entwicklungsstand), bietet die App
die Aktion gar nicht erst an – der Host würde sie ohnehin ablehnen.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

MANIFEST, SIGNATURE, SIGNERS = "scripts.manifest", "scripts.manifest.sig", "release-signers"
LINE = re.compile(r"([0-9a-f]{64})  ([a-z][a-z.-]{0,60})")
VERSION = re.compile(r"\d{1,5}(\.\d{1,5}){1,3}")


def load(folder: Path) -> dict | None:
    """{"version", "files"}: alles, was ein Host abrufen darf. None, wenn kein gültiger signierter Stand dabei ist."""
    try:
        if not (folder / SIGNATURE).read_bytes().strip():
            return None
        version, files = "", []
        for line in (folder / MANIFEST).read_text(encoding="utf-8").splitlines():
            if line.startswith("version "):
                version = line[8:].strip()
            elif m := LINE.fullmatch(line):
                if hashlib.sha256((folder / m[2]).read_bytes()).hexdigest() != m[1]:
                    return None
                files.append(m[2])
    except (OSError, UnicodeDecodeError):
        return None
    if not files or not VERSION.fullmatch(version):
        return None
    return {"version": version, "files": (MANIFEST, SIGNATURE, *files)}


def clean(version) -> str:
    """Version aus dem Bericht eines Hosts, sonst leer (= unbekannt, also älter als jede bekannte)."""
    v = str(version or "").strip()
    return v if VERSION.fullmatch(v) else ""


def older(version: str, than: str) -> bool:
    def key(v: str) -> tuple[int, ...]:
        n = [int(x) for x in v.split(".")] if clean(v) else []
        while n and n[-1] == 0:
            n.pop()
        return tuple(n)

    return key(version) < key(than)
