"""v0.9.6: Cron-Prüfung, Pfad zum Skript, Benutzer (Name, Passwort zurücksetzen, letzte Anmeldung, Einladungen),
Mailserver aus der Oberfläche, Logins beim ersten Konto, zwei mögliche Beszel-Superuser."""

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from app import auth, bootstrap, engines, jobs, main

PW = "richtig-langes-passwort"
H = {"Origin": "http://qb.test"}


# ---------------------------------------------------------------- Cron
@pytest.mark.parametrize(
    "expr",
    [
        "0 3 * * *",
        "*/5 * * * *",
        "30 2 * * 0",
        "0 22 * * 1-5",
        "0 8 * * mon-fri",
        "0 0 1 jan *",
        "0,30 8-18/2 * * *",
        "0 3 L * *",
        "0 3 * * 5#2",
        "0 0 * * 7",
    ],
)
def test_cron_valid(expr):
    jobs.cron_check(expr)


@pytest.mark.parametrize(
    ("expr", "hint"),
    [
        ("60 3 * * *", "Minute"),
        ("0 24 * * *", "Stunde"),
        ("0 3 0 * *", "Tag"),
        ("0 3 * 13 *", "Monat"),
        ("0 3 * * 8", "Wochentag"),
        ("5-1 * * * *", "rückwärts"),
        ("*/0 * * * *", "Schritt"),
        ("1- * * * *", "kein gültiger"),
        ("0 3 * *", "5 Feldern"),
    ],
)
def test_cron_invalid(expr, hint):
    with pytest.raises(jobs.JobError, match=hint):
        jobs.cron_check(expr)


def _form(**kw):
    return {"host": "docker01", "job": "backup", "mode": "cron", "schedule": "0 3 * * *", "grace": "1h"} | kw


def test_build_checks_cron_but_keeps_oncalendar():
    with pytest.raises(jobs.JobError, match="Minute"):
        jobs.build(_form(schedule="61 3 * * *"), "UTC")
    body, _ = jobs.build(_form(schedule="Mon..Fri *-*-* 03:00:00"), "UTC")  # OnCalendar prüft Healthchecks
    assert body["schedule"] == "Mon..Fri *-*-* 03:00:00"


# ---------------------------------------------------------------- Pfad zum Skript
def test_script_path_rules():
    assert jobs.script_path("") == ""
    assert jobs.script_path(" /usr/local/bin/backup.sh --full ") == "/usr/local/bin/backup.sh --full"
    for bad in ("backup.sh", "/x'y", "/x%y", "/a\nb", "/" + "a" * 300):
        with pytest.raises(jobs.JobError):
            jobs.script_path(bad)


def test_job_scripts_stored_per_uuid(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "STORE", auth.Store(tmp_path / "qb.db"))
    main.set_job_script("u1", "/opt/a.sh")
    main.set_job_script("u2", "/opt/b.sh")
    main.set_job_script("u1", "")
    assert main.job_scripts() == {"u2": "/opt/b.sh"}


# ---------------------------------------------------------------- Benutzer und Einladungen (Store)
@pytest.fixture
def store(tmp_path):
    return auth.Store(tmp_path / "qb.db")


def test_last_login_and_name(store):
    u = store.create_user("a@example.org", PW, "admin")
    assert u["last_login"] is None
    store.login("a@example.org", PW)
    assert store.get_user(u["id"])["last_login"] > time.time() - 5
    assert store.set_name(u["id"], "  Anna ")["name"] == "Anna"
    with pytest.raises(auth.AuthError):
        store.set_name(u["id"], "x" * 81)


def test_last_login_column_added_to_old_db(tmp_path):
    import sqlite3

    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL DEFAULT '',"
        " role TEXT NOT NULL, pw_hash TEXT NOT NULL, created REAL NOT NULL)"
    )
    con.execute("INSERT INTO users(email, role, pw_hash, created) VALUES ('a@example.org', 'admin', 'x', 0)")
    con.commit()
    con.close()
    s = auth.Store(db)
    assert s.list_users()[0]["last_login"] is None


def test_invite_lifecycle(store):
    store.create_user("admin@example.org", PW, "admin")
    with pytest.raises(auth.AuthError, match="vergeben"):
        store.create_invite("Admin@Example.org", "viewer")
    tok, exp = store.create_invite("Gast@Example.org", "viewer", "Gast", "admin@example.org")
    assert exp > time.time() + 6 * 86400
    assert store.invite_info(tok)["email"] == "gast@example.org"
    assert store.invite_info("x" * 43) is None
    tok2, _ = store.create_invite("gast@example.org", "admin")  # ersetzt die alte Einladung
    assert store.invite_info(tok) is None and len(store.list_invites()) == 1
    u = store.accept_invite(tok2, PW)
    assert (u["email"], u["role"], u["name"]) == ("gast@example.org", "admin", "")
    assert u["last_login"]
    with pytest.raises(auth.AuthError, match="ungültig"):
        store.accept_invite(tok2, PW)
    assert store.list_invites() == []


def test_invite_expires(store):
    tok, _ = store.create_invite("g@example.org", "viewer", days=-1)
    assert store.invite_info(tok) is None and store.list_invites() == []


def test_invite_needs_password_rules(store):
    tok, _ = store.create_invite("g@example.org", "viewer")
    with pytest.raises(auth.AuthError):
        store.accept_invite(tok, "kurz")
    assert store.invite_info(tok)  # bleibt gültig


# ---------------------------------------------------------------- Benutzer und Einladungen (API)
@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setattr(main, "ALLOW_NO_AUTH", False)
    monkeypatch.setattr(main, "_auto_logins", lambda email, pw: asyncio.sleep(0))
    c = TestClient(main.app, base_url="http://qb.test")
    code = store.ensure_setup_code()
    assert c.post("/api/auth/setup", json={"code": code, "email": "admin@example.org", "password": PW}, headers=H).status_code == 200
    return c


def test_invite_api_flow(client, store, monkeypatch):
    sent = []

    async def fake_send(subject, body, to=None):
        sent.append((subject, body, to))
        return True

    monkeypatch.setattr(main, "send_mail", fake_send)
    monkeypatch.setitem(main.SMTP, "host", "smtp.example.org")
    r = client.post("/api/invites", json={"email": "gast@example.org", "role": "viewer", "send": True}, headers=H)
    assert r.status_code == 200, r.text
    link = r.json()["link"]
    assert r.json()["sent"] is True and "/invite#" in link
    assert sent[0][2] == ["gast@example.org"] and link in sent[0][1]
    token = link.split("#", 1)[1]
    assert client.get("/api/invites").json()["invites"][0]["email"] == "gast@example.org"

    guest = TestClient(main.app, base_url="http://qb.test")
    assert guest.post("/api/auth/invite/info", json={"token": token}, headers=H).json()["email"] == "gast@example.org"
    r = guest.post("/api/auth/invite", json={"token": token, "password": PW, "name": "Gast"}, headers=H)
    assert r.status_code == 200, r.text
    assert guest.get("/api/auth/state").json()["user"]["email"] == "gast@example.org"
    assert guest.post("/api/auth/invite", json={"token": token, "password": PW}, headers=H).status_code == 400
    assert guest.get("/api/invites").status_code == 403  # Betrachter


def test_invite_without_mail_returns_link_only(client, monkeypatch):
    monkeypatch.setitem(main.SMTP, "host", "")
    r = client.post("/api/invites", json={"email": "g@example.org", "role": "viewer", "send": True}, headers=H)
    assert r.json()["sent"] is None and r.json()["link"]


def test_reset_password_and_rename(client, store):
    u = store.create_user("b@example.org", PW, "viewer")
    other = TestClient(main.app, base_url="http://qb.test")
    assert other.post("/api/auth/login", json={"email": "b@example.org", "password": PW}, headers=H).status_code == 200
    r = client.post(f"/api/users/{u['id']}/reset-password", headers=H)
    new = r.json()["password"]
    assert len(new) >= 10
    assert other.get("/api/state").status_code == 401  # Sitzungen beendet
    assert store.login("b@example.org", new)["id"] == u["id"]
    me = client.get("/api/auth/state").json()["user"]["id"]
    assert client.post(f"/api/users/{me}/reset-password", headers=H).status_code == 400
    assert client.patch(f"/api/users/{u['id']}", json={"name": "Bernd"}, headers=H).json()["user"]["name"] == "Bernd"
    assert any(x["last_login"] for x in client.get("/api/users").json()["users"])


# ---------------------------------------------------------------- Mailserver aus der Oberfläche
@pytest.fixture
def smtp_ui(client, monkeypatch):
    monkeypatch.setattr(main, "SMTP_FROM_ENV", False)
    monkeypatch.setattr(main, "SMTP", dict(main.SMTP))
    checked = []
    monkeypatch.setattr(main, "_smtp_check_sync", lambda c: checked.append(dict(c)))
    main.apply_smtp_settings()
    return checked


def test_smtp_save_keeps_password_and_never_returns_it(client, store, smtp_ui):
    body = {"host": "smtp.example.org", "port": 465, "security": "ssl", "user": "qb@example.org", "password": "geheim-123"}
    r = client.put("/api/smtp", json=body, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "ui" and r.json()["password_set"] and "geheim" not in r.text
    assert main.SMTP["ssl"] and main.SMTP["password"] == "geheim-123"
    r = client.put("/api/smtp", json=body | {"password": ""}, headers=H)  # leer = behalten
    assert smtp_ui[-1]["password"] == "geheim-123"
    assert "geheim" not in client.get("/api/smtp").text
    assert client.delete("/api/smtp", headers=H).json()["source"] == ""
    assert main.SMTP["host"] == ""


def test_smtp_validation_and_failed_login(client, smtp_ui, monkeypatch):
    assert client.put("/api/smtp", json={"host": "smtp example"}, headers=H).status_code == 400
    assert client.put("/api/smtp", json={"host": "smtp.example.org", "port": 0}, headers=H).status_code == 400
    assert client.put("/api/smtp", json={"host": "smtp.example.org", "user": "nomail"}, headers=H).status_code == 400

    def refuse(c):
        import smtplib

        raise smtplib.SMTPAuthenticationError(535, b"Authentication failed")

    monkeypatch.setattr(main, "_smtp_check_sync", refuse)
    r = client.put("/api/smtp", json={"host": "smtp.example.org", "from": "a@example.org", "user": "u", "password": "p"}, headers=H)
    assert r.status_code == 400 and "535" in r.json()["detail"]
    assert main.SMTP["host"] == ""  # nichts gespeichert


def test_smtp_env_wins(client, monkeypatch):
    monkeypatch.setattr(main, "SMTP_FROM_ENV", True)
    assert client.put("/api/smtp", json={"host": "smtp.example.org"}, headers=H).status_code == 409
    assert client.get("/api/smtp").json()["source"] == "env"


# ---------------------------------------------------------------- Logins beim ersten Konto
@pytest.fixture
def auto(monkeypatch, tmp_path):
    calls = {"hc": [], "bz": []}
    for k in ("ADMIN_EMAIL", "ADMIN_PASSWORD", "HC_API_KEY", "HC_PING_KEY", "BESZEL_ADMIN_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HC_SECRET_KEY", "s" * 64)
    monkeypatch.setenv("BESZEL_ADMIN_PASSWORD", "bz-pw")
    monkeypatch.setattr(main, "STORE", auth.Store(tmp_path / "qb.db"))
    monkeypatch.setattr(main, "SETUP_TASKS", {})
    monkeypatch.setattr(main.CREDS, "hc_api_key", "")
    monkeypatch.setattr(engines, "remote", lambda: {})
    monkeypatch.setattr(engines, "writable", lambda p: True)

    async def resolvable(host):
        return True

    async def start(email, pw):
        calls["hc"].append((email, pw))

    async def personal(base, ae, ap, email, pw):
        calls["bz"].append((ae, ap, email, pw))

    monkeypatch.setattr(engines, "resolvable", resolvable)
    monkeypatch.setattr(main, "_start_hc_setup", start)
    monkeypatch.setattr(bootstrap, "ensure_personal_user", personal)
    return calls


def test_auto_logins_with_account_password(auto):
    asyncio.run(main._auto_logins("admin@example.org", PW))
    assert auto["hc"] == [("admin@example.org", PW)]
    assert auto["bz"] == [(engines.BESZEL_DEFAULT_ADMIN, "bz-pw", "admin@example.org", PW)]
    assert main.STORE.get_setting("beszel_login") == "admin@example.org"


def test_auto_logins_skipped_when_env_has_own_login(auto, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", "alt@example.org")
    monkeypatch.setenv("ADMIN_PASSWORD", "alt-passwort")
    asyncio.run(main._auto_logins("admin@example.org", PW))
    assert auto == {"hc": [], "bz": []}


def test_auto_logins_without_secrets(auto, monkeypatch):
    monkeypatch.delenv("HC_SECRET_KEY")
    monkeypatch.delenv("BESZEL_ADMIN_PASSWORD")
    asyncio.run(main._auto_logins("admin@example.org", PW))
    assert auto == {"hc": [], "bz": []}


# ---------------------------------------------------------------- Beszel: zwei mögliche Superuser
def test_beszel_admin_candidates():
    env = {"ADMIN_EMAIL": "alt@example.org", "ADMIN_PASSWORD": "alt", "BESZEL_ADMIN_PASSWORD": "neu"}
    assert engines.beszel_admins(env) == [("alt@example.org", "alt"), (engines.BESZEL_DEFAULT_ADMIN, "neu")]
    assert engines.beszel_admin(env) == ("alt@example.org", "alt")
    engines.beszel_admin_ok((engines.BESZEL_DEFAULT_ADMIN, "neu"), env)
    assert engines.beszel_admin(env) == (engines.BESZEL_DEFAULT_ADMIN, "neu")
    assert engines.beszel_admins({}) == []
    engines._BESZEL_WORKING.clear()


def test_ensure_falls_back_to_second_superuser(monkeypatch, tmp_path):
    monkeypatch.setattr(bootstrap, "DATA", tmp_path)
    monkeypatch.setattr(bootstrap, "BOOTSTRAP_DIR", tmp_path / "b")
    tried = []

    async def setup(base, email, pw):
        tried.append(email)
        if email == "alt@example.org":
            raise bootstrap.BeszelTaken("anderer Superuser")
        return {"user": "app", "password": "x", "agent_token": "t", "hub_key": "k"}

    monkeypatch.setattr(bootstrap, "setup_beszel", setup)
    env = {"ADMIN_EMAIL": "alt@example.org", "ADMIN_PASSWORD": "alt", "BESZEL_ADMIN_PASSWORD": "neu"}
    creds = asyncio.run(bootstrap.ensure(bootstrap.Credentials(), env))
    assert tried == ["alt@example.org", engines.BESZEL_DEFAULT_ADMIN]
    assert creds.beszel_ready and "beszel" not in creds.errors
    assert engines.beszel_admin(env) == (engines.BESZEL_DEFAULT_ADMIN, "neu")
    engines._BESZEL_WORKING.clear()


def test_removing_a_duplicate_keeps_reports_of_the_other_entry(monkeypatch):
    monkeypatch.setattr(main, "ALLOW_NO_AUTH", True)
    monkeypatch.setattr(main.engines, "beszel_admin", lambda: ("a@example.org", "pw"))
    main.flags["web01"] = {"reboot": False, "remote": {"update": "all", "reboot": True, "docker": False}}

    async def no_refresh(**kw):
        pass

    monkeypatch.setattr(main, "refresh", no_refresh)
    result = {"v": (True, 1)}

    async def fake(url, mail, pw, name, sid):
        if not sid:
            raise main.bootstrap.AmbiguousSystem
        return result["v"]

    monkeypatch.setattr(main.bootstrap, "delete_beszel_system", fake)
    c = TestClient(main.app)
    assert c.delete("/api/hosts/web01").status_code == 409
    assert c.delete("/api/hosts/web01?id=a%27b").status_code == 400
    assert c.delete("/api/hosts/web01?id=abc").json()["left"] == 1 and "web01" in main.flags
    result["v"] = (True, 0)
    assert c.delete("/api/hosts/web01?id=abc").json()["left"] == 0 and "web01" not in main.flags
