"""Startpunkt des Containers (uvicorn app.entry:app): erst den Datenordner prüfen, dann die App laden.

Ist /data nicht beschreibbar (eigener Pfad mit falschem Besitzer), kann die App weder Konten noch Einstellungen
speichern. Statt abzubrechen (Neustart-Schleife ohne Erklärung) startet dann eine Seite, die Ursache und Befehl zeigt.
"""

from __future__ import annotations

import html
import logging
import os
from pathlib import Path

DATA = Path(os.getenv("DATA_DIR", "/data"))
FIX = "docker run --rm -v <pfad>:/d alpine:3.22 chown -R 10001 /d"


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".quietboard-schreibtest"
        probe.write_text("x")
        probe.unlink()
        return True
    except OSError:
        return False


def _broken_app():
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, JSONResponse

    uid = os.getuid() if hasattr(os, "getuid") else "?"
    text = (
        f"Der Datenordner {DATA} ist für die App (UID {uid}) nicht beschreibbar. Liegt er in einem eigenen Pfad "
        f"(STATUS_DATA in .env), einmal ausführen: {FIX} – dann: docker compose up -d. "
        f"The data folder {DATA} is not writable for the app (UID {uid}); run the command above, then docker compose up -d."
    )
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("status").error(text)
    page = (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        "<title>QuietBoard – Einrichtung</title><body style='font:16px system-ui;max-width:42rem;margin:2rem auto;padding:0 1rem'>"
        "<h1>QuietBoard kann nicht starten</h1>"
        f"<p>Der Datenordner <code>{html.escape(str(DATA))}</code> ist für die App (UID {uid}) nicht beschreibbar.</p>"
        "<p>Liegt er in einem eigenen Pfad (<code>STATUS_DATA</code> in <code>.env</code>), einmal auf dem Server ausführen:</p>"
        f"<pre style='white-space:pre-wrap;background:#eee;padding:.6rem'>{html.escape(FIX)}</pre>"
        "<p>Danach <code>docker compose up -d</code>. Mehr: Doku „Daten in eigenen Ordnern“.</p>"
    )
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    def healthz():
        return JSONResponse({"ok": False, "error": "data_not_writable"}, status_code=503)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def everything(path: str):
        if path.startswith("api/"):
            return JSONResponse({"detail": text}, status_code=503)
        return HTMLResponse(page, status_code=503)

    return app


if _writable(DATA):
    from .main import app  # noqa: F401
else:
    app = _broken_app()
