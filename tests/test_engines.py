"""Einrichtung von Healthchecks und Beszel (app/engines.py) und der Einrichtungsassistent (/api/setup)."""

import base64
import hashlib
import hmac
import json
import stat

import httpx
import pytest
from fastapi.testclient import TestClient

from app import auth, bootstrap, engines, entry, main

PW = "richtig-langes-passwort"


def _mode(p) -> int:
    return stat.S_IMODE(p.stat().st_mode)


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "DATA", tmp_path / "data")
    monkeypatch.setattr(engines, "SETUP_DIR", tmp_path / "setup")
    monkeypatch.setattr(bootstrap, "DATA", tmp_path / "data")
    monkeypatch.setattr(bootstrap, "BOOTSTRAP_DIR", tmp_path / "bootstrap")
    (tmp_path / "data").mkdir()
    (tmp_path / "setup").mkdir()
    return tmp_path


# ---------------------------------------------------------------- Keys im Format von Healthchecks
def test_api_key_and_hash_match_healthchecks():
    key = engines.new_api_key()
    assert key.startswith("hcw_") and len(key) == 32 and key[4:].isalnum()  # Healthchecks prüft len == 32
    secret = "geheimer-secret-key"
    # Nachbau von hc/accounts/models.py (Project._make_api_key / compare_api_key)
    expected = key[4:][:8] + "." + hmac.new(secret.encode(), key.encode(), hashlib.sha256).hexdigest()
    assert engines.api_key_hash(key, secret) == expected


def test_ping_key_format():
    k = engines.new_ping_key()
    assert len(k) == 22 and k.isalnum() and k == k.lower()


def test_password_hash_is_django_pbkdf2():
    h = engines.password_hash("mein-passwort", iterations=1000)
    algo, it, salt, digest = h.split("$")
    assert algo == "pbkdf2_sha256" and it == "1000"
    # so prüft Django (django/contrib/auth/hashers.py, PBKDF2PasswordHasher.verify)
    dk = hashlib.pbkdf2_hmac("sha256", b"mein-passwort", salt.encode(), 1000)
    assert base64.b64encode(dk).decode() == digest


# ---------------------------------------------------------------- Pflichtwerte
def test_problems_on_empty_env(dirs):
    keys = {p["key"] for p in engines.problems({})}
    assert keys == {"HC_SECRET_KEY", "BESZEL_ADMIN_PASSWORD", "VAPID_PRIVATE_KEY"}
    p = next(p for p in engines.problems({}) if p["key"] == "HC_SECRET_KEY")
    assert "openssl rand" in p["fix"] and "{key}" in p["text"]


def test_problems_with_all_values(dirs):
    env = {"HC_SECRET_KEY": "x", "BESZEL_ADMIN_PASSWORD": "y", "VAPID_PRIVATE_KEY": "z"}
    assert engines.problems(env) == []


def test_existing_install_uses_admin_login_for_beszel(dirs):
    env = {"HC_SECRET_KEY": "x", "VAPID_PRIVATE_KEY": "z", "ADMIN_EMAIL": "a@example.org", "ADMIN_PASSWORD": "alt"}
    assert engines.problems(env) == []
    assert engines.beszel_admin(env) == ("a@example.org", "alt")
    assert engines.beszel_admin({"BESZEL_ADMIN_PASSWORD": "p"}) == (engines.BESZEL_DEFAULT_ADMIN, "p")


def test_remote_services_need_no_local_secrets(dirs):
    engines.save_remote("hc", {"url": "http://hc.lan:8000", "api_key": "k", "ping_key": "p"})
    engines.save_remote("beszel", {"url": "http://bz.lan:8090", "email": "su@example.org", "password": "pw"})
    keys = {p["key"] for p in engines.problems({"VAPID_PRIVATE_KEY": "z"})}
    assert keys == set()
    assert _mode(dirs / "data" / "engines.json") == 0o600


def test_unwritable_data_dir_is_reported(dirs, monkeypatch):
    monkeypatch.setattr(engines, "writable", lambda p: p != engines.DATA)
    p = next(p for p in engines.problems({}) if p["key"] == "STATUS_DATA")
    assert "10001" in p["text"] and "chown" in p["fix"]


def test_remote_values_do_not_override_env(dirs):
    engines.save_remote("hc", {"url": "http://hc.lan:8000", "public_url": "", "api_key": "aus-assistent", "ping_key": "p"})
    env = {"HC_API_KEY": "aus-env"}
    taken = engines.apply_to_environ(env)
    assert env["HC_API_KEY"] == "aus-env" and env["HC_URL"] == "http://hc.lan:8000"
    assert "HC_API_KEY" not in taken and "HC_PUBLIC_URL" not in taken  # leere Werte werden nicht übernommen


# ---------------------------------------------------------------- Healthchecks einrichten
def test_hc_files_and_adopt_marker(dirs):
    engines.write_hc_files({})
    assert (dirs / "setup" / "start.sh").read_text().startswith("#!/bin/sh")
    assert "Project" in (dirs / "setup" / "setup.py").read_text()
    assert _mode(dirs / "setup" / "start.sh") == 0o644
    assert not (dirs / "setup" / "adopt").exists()
    engines.write_hc_files({"HC_API_KEY": "hcw_x", "HC_PING_KEY": "p"})
    assert (dirs / "setup" / "adopt").exists()
    engines.write_hc_files({})
    assert not (dirs / "setup" / "adopt").exists()


def test_prepare_keeps_keys_and_hands_over_only_hashes(dirs):
    k1 = engines.prepare_hc_setup("Admin@Example.org", PW, "Lab", "secret")
    data = json.loads((dirs / "setup" / "setup.json").read_text())
    assert data["api_key_hash"] == engines.api_key_hash(k1["api_key"], "secret")
    assert data["ping_key"] == k1["ping_key"] and data["project"] == k1["project"]
    assert PW not in json.dumps(data) and k1["api_key"] not in json.dumps(data)
    assert _mode(dirs / "setup" / "setup.json") == 0o644  # Healthchecks (UID 999) muss lesen
    assert _mode(dirs / "data" / "healthchecks.json") == 0o600
    # noch nicht bestätigt: die App nutzt die Keys noch nicht
    assert bootstrap.load({}).hc_api_key == ""
    # zweiter Anlauf (z. B. anderes Passwort): Keys bleiben – Hosts nutzen den Ping-Key
    k2 = engines.prepare_hc_setup("admin@example.org", "anderes-passwort", "Lab", "secret")
    assert (k2["api_key"], k2["ping_key"], k2["project"]) == (k1["api_key"], k1["ping_key"], k1["project"])
    engines.finish_hc_setup()
    assert not (dirs / "setup" / "setup.json").exists()
    creds = bootstrap.load({})
    assert (creds.hc_api_key, creds.hc_ping_key) == (k1["api_key"], k1["ping_key"])


def test_legacy_keys_from_bootstrap_volume(dirs):
    (dirs / "bootstrap").mkdir()
    (dirs / "bootstrap" / "healthchecks.json").write_text(json.dumps({"api_key": "hcw_alt", "ping_key": "pk-alt"}))
    assert bootstrap.load({}).hc_api_key == "hcw_alt"
    assert bootstrap.load({"BESZEL_APP_USER": "u", "BESZEL_APP_PASS": "p"}).beszel_ready


# ---------------------------------------------------------------- Assistent über die API
@pytest.fixture
def client(dirs, tmp_path, monkeypatch):
    store = auth.Store(tmp_path / "qb.db")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setattr(main, "ALLOW_NO_AUTH", False)
    for k in (
        "HC_SECRET_KEY",
        "HC_API_KEY",
        "HC_PING_KEY",
        "HC_URL",
        "HC_PUBLIC_URL",
        "ADMIN_EMAIL",
        "ADMIN_PASSWORD",
        "BESZEL_URL",
        "BESZEL_PUBLIC_URL",
        "BESZEL_ADMIN_EMAIL",
        "BESZEL_ADMIN_PASSWORD",
    ):
        monkeypatch.delenv(k, raising=False)
    for k in ("HC_URL", "HC_PUBLIC", "BESZEL_URL", "BESZEL_PUBLIC", "BESZEL_HOST", "_BESZEL_PEERS"):
        monkeypatch.setattr(main, k, getattr(main, k))
    for k in ("hc_api_key", "hc_ping_key", "beszel_user", "beszel_pass", "agent_token", "hub_key"):
        monkeypatch.setattr(main.CREDS, k, getattr(main.CREDS, k))
    monkeypatch.setattr(main, "SETUP_TASKS", {})
    monkeypatch.setattr(main, "refresh_soon", lambda delay: None)
    c = TestClient(main.app, base_url="http://qb.test")
    code = store.ensure_setup_code()
    assert c.post("/api/auth/setup", json={"code": code, "email": "admin@example.org", "password": PW}).status_code == 200
    return c


H = {"Origin": "http://qb.test"}


def _steps(client) -> dict:
    r = client.get("/api/setup")
    assert r.status_code == 200, r.text
    return {s["id"]: s for s in r.json()["steps"]}


def test_setup_state_lists_missing_values(client, monkeypatch):
    async def nowhere(host):
        return False

    monkeypatch.setattr(engines, "resolvable", nowhere)
    s = _steps(client)
    assert not s["basics"]["ok"] and {p["key"] for p in s["basics"]["problems"]} >= {"HC_SECRET_KEY", "BESZEL_ADMIN_PASSWORD"}
    assert s["healthchecks"]["found"] is False and s["notify"]["optional"]


def test_setup_offers_generated_lines_for_missing_secrets(client, monkeypatch):
    async def nowhere(host):
        return False

    monkeypatch.setattr(engines, "resolvable", nowhere)
    monkeypatch.setattr(engines, "_SUGGESTED", {})
    lines = {p["key"]: p.get("line") for p in _steps(client)["basics"]["problems"]}
    assert lines["HC_SECRET_KEY"].startswith("HC_SECRET_KEY=") and len(lines["HC_SECRET_KEY"]) == len("HC_SECRET_KEY=") + 64
    push_key = lines["VAPID_PRIVATE_KEY"].split("=", 1)[1]
    from app import push

    push.Vapid(push_key, "mailto:a@example.org")  # gültiger Schlüssel
    again = {p["key"]: p.get("line") for p in _steps(client)["basics"]["problems"]}
    assert again == lines  # bleibt gleich, solange die App läuft (Kopieren mitten im Neuladen)


def test_auth_state_shows_problems_only_before_first_account(dirs, tmp_path, monkeypatch):
    store = auth.Store(tmp_path / "leer.db")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.delenv("HC_SECRET_KEY", raising=False)
    c = TestClient(main.app, base_url="http://qb.test")
    st = c.get("/api/auth/state").json()
    assert st["setup_needed"] and any(p["key"] == "HC_SECRET_KEY" for p in st["problems"])
    assert all("fix" in p and "=" not in p["text"] and "line" not in p for p in st["problems"])  # nie erzeugte Werte (öffentlich)


def test_local_healthchecks_setup(client, monkeypatch, dirs):
    async def found(host):
        return True

    started = []

    async def no_wait(api_key, ping_key):
        started.append((api_key, ping_key))

    monkeypatch.setattr(engines, "resolvable", found)
    monkeypatch.setattr(main, "_await_hc_setup", no_wait)
    r = client.post("/api/setup/healthchecks", json={"mode": "local", "password": PW}, headers=H)
    assert r.status_code == 400 and "HC_SECRET_KEY" in r.json()["detail"]
    monkeypatch.setenv("HC_SECRET_KEY", "s3cret")
    r = client.post("/api/setup/healthchecks", json={"mode": "local", "password": "falsch-falsch-falsch"}, headers=H)
    assert r.status_code == 400 and "Passwort" in r.json()["detail"]
    r = client.post("/api/setup/healthchecks", json={"mode": "local", "password": PW}, headers=H)
    assert r.status_code == 200 and r.json()["pending"]
    data = json.loads((dirs / "setup" / "setup.json").read_text())
    keys = engines.hc_keys()
    assert data["email"] == "admin@example.org"
    assert data["api_key_hash"] == engines.api_key_hash(keys["api_key"], "s3cret")
    assert started == [(keys["api_key"], keys["ping_key"])]
    assert _steps(client)["healthchecks"]["pending"]


def test_local_setup_refused_when_keys_come_from_env(client, monkeypatch):
    monkeypatch.setenv("HC_API_KEY", "hcw_" + "a" * 28)
    monkeypatch.setenv("HC_PING_KEY", "pk")
    r = client.post("/api/setup/healthchecks", json={"mode": "local", "password": PW}, headers=H)
    assert r.status_code == 409


def _mock_async_client(monkeypatch, handler):
    orig = httpx.AsyncClient

    def factory(*a, **kw):
        kw.pop("limits", None)
        return orig(*a, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def test_remote_healthchecks(client, monkeypatch, dirs):
    good = "hcw_" + "b" * 28

    def handler(request):
        ok = request.headers.get("x-api-key") == good and request.url.host == "hc.lan"
        return httpx.Response(200 if ok else 401, json={"checks": []})

    _mock_async_client(monkeypatch, handler)
    body = {"mode": "remote", "url": "http://hc.lan:8000", "api_key": "hcw_" + "c" * 28, "ping_key": "pingkey123"}
    r = client.post("/api/setup/healthchecks", json=body, headers=H)
    assert r.status_code == 400 and "401" in r.json()["detail"]
    r = client.post("/api/setup/healthchecks", json={**body, "url": "ftp://x"}, headers=H)
    assert r.status_code == 400
    r = client.post("/api/setup/healthchecks", json={**body, "api_key": good}, headers=H)
    assert r.status_code == 200, r.text
    assert main.HC_URL == "http://hc.lan:8000" and main.CREDS.hc_api_key == good
    assert engines.remote()["hc"]["ping_key"] == "pingkey123"


def test_personal_beszel_login(client, monkeypatch):
    calls = []

    async def personal(base, admin_email, admin_pw, email, pw):
        calls.append((admin_email, admin_pw, email, pw))

    monkeypatch.setattr(bootstrap, "ensure_personal_user", personal)
    r = client.post("/api/setup/beszel", json={"mode": "local", "password": PW}, headers=H)
    assert r.status_code == 400 and "BESZEL_ADMIN_PASSWORD" in r.json()["detail"]
    monkeypatch.setenv("BESZEL_ADMIN_PASSWORD", "su-pass")
    r = client.post("/api/setup/beszel", json={"mode": "local", "password": PW}, headers=H)
    assert r.status_code == 200, r.text
    assert calls == [(engines.BESZEL_DEFAULT_ADMIN, "su-pass", "admin@example.org", PW)]
    assert main.STORE.get_setting("beszel_login") == "admin@example.org"


def test_setup_needs_admin(client):
    client.cookies.clear()
    assert client.get("/api/setup").status_code == 401


# ---------------------------------------------------------------- Datenordner nicht beschreibbar
def test_broken_app_explains_permissions():
    c = TestClient(entry._broken_app())
    assert c.get("/healthz").status_code == 503
    r = c.get("/")
    assert r.status_code == 503 and "chown -R 10001" in r.text
    assert "10001" in c.get("/api/state").json()["detail"]


def test_pending_setup_is_no_source_outage(monkeypatch):
    monkeypatch.setitem(main.state, "errors", {"healthchecks": "Einrichtung ausstehend (System → Einrichtung)", "beszel": "HTTP 500"})
    assert main.source_error("healthchecks") is None
    assert main.source_error("beszel") == "HTTP 500"
