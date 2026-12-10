"""Bootstrap: Zugänge laden und Beszel per API einrichten (gegen eine simulierte Beszel-API)."""

import asyncio
import json
import re
import stat

import httpx
import pytest

from app import bootstrap


def _vals(f: str) -> list[str]:
    """Werte aus einem PocketBase-Filter, egal ob in einfachen oder doppelten Anführungszeichen."""
    return [a or b for a, b in re.findall(r"'([^']*)'|\"([^\"]*)\"", f)]


class FakeBeszel:
    """Minimaler PocketBase/Beszel-Ersatz für die Aufrufe aus app/bootstrap.py."""

    def __init__(self):
        self.superusers = {"admin@example.org": "su-pass"}
        self.users: dict[str, dict] = {}
        self.tokens: list[dict] = []
        self.settings: dict[str, dict] = {}
        self.alerts: list[dict] = []
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.calls.append(f"{method} {path}")
        body = json.loads(request.content) if request.content else {}
        if path == "/api/beszel/first-run":
            return httpx.Response(200, json={"firstRun": not self.users})
        if path == "/api/beszel/create-user" and method == "POST":
            if self.users or self.superusers:
                return httpx.Response(404, json={})
            self.superusers[body["email"]] = body["password"]
            self.users["u0"] = {"id": "u0", "email": body["email"], "password": body["password"], "role": "admin"}
            return httpx.Response(200, json={"msg": "ok"})
        if path == "/api/collections/_superusers/auth-with-password":
            ok = self.superusers.get(body["identity"]) == body["password"]
            return httpx.Response(200, json={"token": "su-token"}) if ok else httpx.Response(400, json={})
        if path == "/api/collections/users/auth-with-password":
            u = next((u for u in self.users.values() if u["email"] == body["identity"]), None)
            if u and u["password"] == body["password"]:
                return httpx.Response(200, json={"token": f"user-token-{u['id']}"})
            return httpx.Response(400, json={})
        if path == "/api/collections/users/records" and method == "GET":
            email = _vals(request.url.params["filter"])[0]
            return httpx.Response(200, json={"items": [u for u in self.users.values() if u["email"] == email]})
        if path == "/api/collections/users/records" and method == "POST":
            uid = f"u{len(self.users) + 1}"
            self.users[uid] = {"id": uid, "email": body["email"], "password": body["password"], "role": body["role"]}
            return httpx.Response(200, json=self.users[uid])
        if path.startswith("/api/collections/users/records/") and method == "PATCH":
            u = self.users[path.rsplit("/", 1)[-1]]
            u.update(password=body["password"], role=body["role"])
            return httpx.Response(200, json=u)
        if path == "/api/collections/universal_tokens/records" and method == "GET":
            uid = _vals(request.url.params["filter"])[0]
            return httpx.Response(200, json={"items": [t for t in self.tokens if t["user"] == uid]})
        if path == "/api/collections/universal_tokens/records" and method == "POST":
            self.tokens.append(body)
            return httpx.Response(200, json=body)
        if path == "/api/collections/user_settings/records" and method == "GET":
            uid = _vals(request.url.params["filter"])[0]
            return httpx.Response(200, json={"items": [v for v in self.settings.values() if v["user"] == uid]})
        if path == "/api/collections/user_settings/records" and method == "POST":
            rid = f"s{len(self.settings) + 1}"
            email = next(u["email"] for u in self.users.values() if u["id"] == body["user"])
            # echtes Beszel-Verhalten: beim Anlegen werden die Werte durch Vorgaben ersetzt
            self.settings[rid] = {"id": rid, "user": body["user"], "settings": {"chartTime": "1h", "emails": [email]}}
            return httpx.Response(200, json=self.settings[rid])
        if path.startswith("/api/collections/user_settings/records/") and method == "PATCH":
            rec = self.settings[path.rsplit("/", 1)[-1]]
            rec["settings"] = body["settings"]
            return httpx.Response(200, json=rec)
        if path == "/api/collections/alerts/records" and method == "GET":
            f = request.url.params["filter"]
            sid, uid = _vals(f)[:2]
            return httpx.Response(200, json={"items": [a for a in self.alerts if a["system"] == sid and a["user"] == uid]})
        if path == "/api/collections/alerts/records" and method == "POST":
            self.alerts.append(body)
            return httpx.Response(200, json=body)
        if path == "/api/beszel/getkey":
            return httpx.Response(200, json={"key": "ssh-ed25519 AAAAhubkey", "v": "0.21.2"})
        return httpx.Response(404, json={})


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "DATA", tmp_path / "data")
    monkeypatch.setattr(bootstrap, "BOOTSTRAP_DIR", tmp_path / "bootstrap")
    (tmp_path / "data").mkdir()
    (tmp_path / "bootstrap").mkdir()
    return tmp_path


def run(fake, **kw):
    async def go():
        async with httpx.AsyncClient(base_url="http://beszel", transport=httpx.MockTransport(fake.handler)) as cli:
            return await bootstrap.setup_beszel("http://beszel", "admin@example.org", "su-pass", client=cli, **kw)

    return asyncio.run(go())


def test_setup_creates_users_token_and_key(dirs):
    fake = FakeBeszel()
    result = run(fake)
    roles = sorted(u["role"] for u in fake.users.values())
    assert roles == ["admin", "readonly"]
    assert result["user"] == "quietboard-app@example.org"
    assert result["hub_key"].startswith("ssh-ed25519")
    assert len(fake.tokens) == 1 and fake.tokens[0]["token"] == result["agent_token"]
    saved = dirs / "data" / "beszel.json"
    assert json.loads(saved.read_text()) == result
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600


def test_second_run_changes_nothing(dirs):
    fake = FakeBeszel()
    first = run(fake)
    fake.calls.clear()
    second = run(fake)
    assert second == first
    assert fake.calls == ["POST /api/collections/users/auth-with-password"]  # nur Login-Prüfung
    assert len(fake.tokens) == 1


def test_existing_token_is_reused(dirs):
    fake = FakeBeszel()
    first = run(fake)
    (dirs / "data" / "beszel.json").unlink()  # App-Volume verloren
    second = run(fake)
    assert second["agent_token"] == first["agent_token"]
    assert len(fake.tokens) == 1


def test_fresh_beszel_gets_first_account_from_app(dirs):
    fake = FakeBeszel()
    fake.superusers = {}  # frisches Beszel: nur der interne Installations-Superuser, kein Benutzer
    result = run(fake)
    assert fake.superusers == {"admin@example.org": "su-pass"}
    assert "POST /api/beszel/create-user" in fake.calls
    assert sorted(u["role"] for u in fake.users.values()) == ["admin", "readonly"]
    assert result["agent_token"] and result["hub_key"]


def test_beszel_set_up_by_someone_else_is_reported(dirs):
    fake = FakeBeszel()
    fake.superusers = {"fremd@example.org": "x"}
    fake.users = {"u9": {"id": "u9", "email": "fremd@example.org", "password": "x", "role": "admin"}}
    with pytest.raises(bootstrap.BeszelTaken, match="schon eingerichtet"):
        run(fake)
    assert "POST /api/beszel/create-user" not in fake.calls


def test_load_prefers_environment(dirs):
    (dirs / "bootstrap" / "healthchecks.json").write_text(json.dumps({"api_key": "hcw_file", "ping_key": "pk"}))
    creds = bootstrap.load({"HC_API_KEY": "hcw_env"})
    assert creds.hc_api_key == "hcw_env"
    assert creds.hc_ping_key == "pk"


def test_ensure_reports_missing_admin(dirs):
    creds = asyncio.run(bootstrap.ensure(bootstrap.Credentials(), env={}))
    assert "healthchecks" in creds.errors and "beszel" in creds.errors


def run_alerts(fake, ids, webhook="generic://status:8080/api/ingest/beszel?template=json"):
    async def go():
        async with httpx.AsyncClient(base_url="http://beszel", transport=httpx.MockTransport(fake.handler)) as cli:
            return await bootstrap.ensure_beszel_alerts("http://beszel", "admin@example.org", "su-pass", ids, webhook, 5, client=cli)

    return asyncio.run(go())


def test_alerts_webhook_and_defaults(dirs):
    fake = FakeBeszel()
    run(fake)  # Admin anlegen
    done = run_alerts(fake, {"sys1", "sys2"})
    assert done == {"sys1", "sys2"}
    rec = next(iter(fake.settings.values()))["settings"]
    assert rec["webhooks"] == ["generic://status:8080/api/ingest/beszel?template=json"]
    assert rec["emails"] == []  # Mails verschickt die App, nicht Beszel
    names = sorted((a["system"], a["name"], a["min"]) for a in fake.alerts)
    assert ("sys1", "Status", 5) in names and ("sys2", "Disk", 10) in names
    assert len(fake.alerts) == 6


def test_alerts_idempotent_and_keep_user_settings(dirs):
    fake = FakeBeszel()
    run(fake)
    run_alerts(fake, {"sys1"})
    rec = next(iter(fake.settings.values()))
    rec["settings"]["webhooks"].append("ntfy://eigener-kanal")  # vom Nutzer ergänzt
    fake.alerts = [a for a in fake.alerts if a["name"] != "Memory"]  # vom Nutzer gelöscht … wird ergänzt
    run_alerts(fake, {"sys1"})
    assert rec["settings"]["webhooks"] == ["generic://status:8080/api/ingest/beszel?template=json", "ntfy://eigener-kanal"]
    assert sorted(a["name"] for a in fake.alerts) == ["Disk", "Memory", "Status"]


def test_alerts_done_is_persisted(dirs):
    fake = FakeBeszel()
    run(fake)
    bootstrap.mark_alerts_done({"sys1"})
    bootstrap.mark_alerts_done({"sys2"})
    assert bootstrap.alerts_done() == {"sys1", "sys2"}


def test_alerts_keep_existing_app_webhook_of_predecessor(dirs):
    """Übernahme: Ein vorhandener Webhook zur App (alter Containername) wird nicht verdoppelt."""
    fake = FakeBeszel()
    run(fake)
    run_alerts(fake, {"sys1"}, webhook="generic://status-app:8080/api/ingest/beszel?template=json")
    run_alerts(fake, {"sys2"})  # QuietBoard mit seinem eigenen Webhook-Namen
    rec = next(iter(fake.settings.values()))["settings"]
    assert rec["webhooks"] == ["generic://status-app:8080/api/ingest/beszel?template=json"]


def test_rejected_hc_key_is_reloaded(tmp_path, monkeypatch):
    """Review 3b-N7: Healthchecks neu aufgesetzt (neue Keys in der Datei) → die App liest sie nach einer Ablehnung neu
    ein, statt bis zum Neustart mit 401 zu laufen."""
    monkeypatch.setattr(bootstrap, "BOOTSTRAP_DIR", tmp_path)
    (tmp_path / "healthchecks.json").write_text('{"api_key": "neu", "ping_key": "ping-neu"}')
    creds = bootstrap.Credentials(hc_api_key="alt", hc_ping_key="ping-alt")
    asyncio.run(bootstrap.ensure(creds, env={}))
    assert creds.hc_api_key == "alt"  # nicht abgelehnt: nichts ändern
    creds.hc_rejected = True
    asyncio.run(bootstrap.ensure(creds, env={}))
    assert (creds.hc_api_key, creds.hc_ping_key, creds.hc_rejected) == ("neu", "ping-neu", False)


def test_private_file_mode(tmp_path):
    p = tmp_path / "beszel.json"
    bootstrap._write_private(p, {"user": "a"})
    assert p.stat().st_mode & 0o777 == 0o600 and json.loads(p.read_text()) == {"user": "a"}


def test_personal_user_gets_admin_role(dirs, monkeypatch):
    fake = FakeBeszel()
    orig = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: orig(transport=httpx.MockTransport(fake.handler), **kw))
    asyncio.run(bootstrap.ensure_personal_user("http://beszel", "admin@example.org", "su-pass", "Du@Example.org", "pw-123456789"))
    u = next(u for u in fake.users.values() if u["email"] == "du@example.org")
    assert u["role"] == "admin" and u["password"] == "pw-123456789"
    # zweiter Lauf (z. B. neues Passwort) ändert den vorhandenen Benutzer statt einen zweiten anzulegen
    asyncio.run(bootstrap.ensure_personal_user("http://beszel", "admin@example.org", "su-pass", "du@example.org", "neu-123456789"))
    assert [u["password"] for u in fake.users.values() if u["email"] == "du@example.org"] == ["neu-123456789"]


def beszel_systems(monkeypatch, *ids):
    """Beszel mit mehreren Einträgen gleichen Namens; merkt sich die gelöschten."""
    left, real = list(ids), httpx.AsyncClient

    def handler(request):
        if request.url.path.endswith("auth-with-password"):
            return httpx.Response(200, json={"token": "su"})
        if request.method == "DELETE":
            left.remove(request.url.path.rsplit("/", 1)[1])
            return httpx.Response(204)
        return httpx.Response(200, json={"items": [{"id": i, "name": "web01"} for i in left]})

    monkeypatch.setattr(bootstrap.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return left


def delete_system(sid=""):
    return asyncio.run(bootstrap.delete_beszel_system("http://beszel", "a@example.org", "pw", "web01", sid))


def test_delete_removes_only_the_chosen_entry(monkeypatch):
    left = beszel_systems(monkeypatch, "alt", "neu")
    assert delete_system("neu") == (True, 1) and left == ["alt"]
    assert delete_system() == (True, 0) and left == []


def test_delete_without_id_refuses_duplicates(monkeypatch):
    left = beszel_systems(monkeypatch, "alt", "neu")
    with pytest.raises(bootstrap.AmbiguousSystem):
        delete_system()
    assert delete_system("fremd") == (False, 2) and left == ["alt", "neu"]
