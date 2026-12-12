"""Updates aus der App (v0.10): Anforderung nur als Admin mit zweitem Faktor, Abruf nur mit dem eigenen Host-Token,
Freigabe kommt vom Host, Fristen."""

import logging

import pytest
from fastapi.testclient import TestClient

from app import auth, main, mfa, remote
from tests.webauthn_fake import FakeAuthenticator

LEGACY = {"Authorization": "Bearer test-token"}
BASE = "https://qb.test"


def bearer(t):
    return {"Authorization": f"Bearer {t}"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = auth.Store(tmp_path / "qb.db")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setattr(main, "MFA", mfa.Mfa(store))
    monkeypatch.setattr(main, "REMOTE", remote.Remote(store))
    monkeypatch.setattr(main, "ALLOW_NO_AUTH", True)
    sent = []

    async def fake_signal(text, **kw):
        sent.append(text)
        return True

    monkeypatch.setattr(main, "send_signal", fake_signal)
    main.updates.clear()
    main.flags.clear()
    store.set_setting("legacy_ingest_token", True)
    client = TestClient(main.app, base_url=BASE)
    yield client, store, sent
    main.flags.clear()


def passkey(client, caplog) -> FakeAuthenticator:
    """Passkey über die API einrichten (Einrichtungscode aus dem Log) – wie in der Oberfläche."""
    fa = FakeAuthenticator("qb.test", BASE)
    with caplog.at_level(logging.WARNING, logger="status.mfa"):
        assert client.post("/api/mfa/enroll-code").status_code == 200
    line = [r.getMessage() for r in caplog.records if "Einrichtungscode für den zweiten Faktor" in r.getMessage()][-1]
    code = line.split(": ", 1)[1].split(" ")[0]
    grant = client.post("/api/mfa/confirm", json={"code": code}).json()["grant"]
    opts = client.post("/api/mfa/passkey/options").json()
    r = client.post("/api/mfa/passkey", json={"credential": fa.create(opts), "name": "iPhone", "grant": grant})
    assert r.status_code == 200, r.text
    return fa


def grant(client, fa) -> str:
    ch = client.post("/api/mfa/challenge").json()
    r = client.post("/api/mfa/confirm", json={"passkey": fa.get(ch["passkey"])})
    assert r.status_code == 200, r.text
    return r.json()["grant"]


def host_with_token(client, store, host="web01", perm=None) -> dict:
    tok = store.create_host_token(host)
    body = {"host": host, "items": []}
    if perm is not None:
        body["remote"] = perm
    assert client.post("/api/ingest/updates", json=body, headers=bearer(tok)).status_code == 200
    return bearer(tok)


def test_permission_comes_only_from_the_host_itself(env):
    client, store, _ = env
    # Gemeinsames Token: Freigabe wird ignoriert (könnte jeder Host für jeden melden)
    client.post("/api/ingest/updates", json={"host": "web01", "items": [], "remote": {"update": "all"}}, headers=LEGACY)
    assert "remote" not in main.flags["web01"]
    host_with_token(client, store, perm={"update": "all", "reboot": True})
    assert main.flags["web01"]["remote"] == {"update": "all", "reboot": True, "docker": False, "scripts": False}
    host_with_token(client, store, "web02", perm={"update": "kaputt", "reboot": "ja"})
    assert main.flags["web02"]["remote"] == {"update": "no", "reboot": False, "docker": False, "scripts": False}


def test_request_needs_second_factor(env, caplog):
    client, store, sent = env
    h = host_with_token(client, store, perm={"update": "security"})
    r = client.post("/api/hosts/web01/remote", json={"action": "security"})
    assert r.status_code == 400 and "Bestätigung" in r.json()["detail"]
    fa = passkey(client, caplog)
    r = client.post("/api/hosts/web01/remote", json={"action": "security", "grant": grant(client, fa)})
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["status"] == "pending" and job["requested_by"] == "ohne-anmeldung"
    assert any("angefordert" in s for s in sent)  # jede Anforderung wird gemeldet
    # Host holt ab, startet, meldet Ergebnis
    nxt = client.get("/api/ingest/remote/next", headers=h)
    assert nxt.status_code == 200 and nxt.json() == {"id": job["id"], "action": "security"}
    assert client.post(f"/api/ingest/remote/{job['id']}/start", headers=h).json()["action"] == "security"
    assert client.get("/api/ingest/remote/next", headers=h).status_code == 204  # läuft: nicht noch einmal
    r = client.post(f"/api/ingest/remote/{job['id']}/result", json={"status": "done", "rc": 0, "log": "x" * 20000}, headers=h)
    assert r.status_code == 200
    j = client.get(f"/api/remote/{job['id']}").json()
    assert j["status"] == "done" and j["rc"] == 0 and len(j["log"]) == remote.LOG_MAX
    assert any("eingespielt" in s for s in sent)
    st = client.get("/api/state").json()["remote"]["web01"]
    assert st["perm"]["update"] == "security" and st["last"]["status"] == "done" and "log" not in st["last"]


def test_action_must_be_allowed_by_host(env, caplog):
    client, store, _ = env
    host_with_token(client, store, perm={"update": "security"})
    fa = passkey(client, caplog)
    for action in ("all", "reboot"):
        r = client.post("/api/hosts/web01/remote", json={"action": action, "grant": grant(client, fa)})
        assert r.status_code == 400 and "erlaubt das nicht" in r.json()["detail"]
    host_with_token(client, store, "web02")  # Host ohne Angabe (alte Skripte): nichts erlaubt
    r = client.post("/api/hosts/web02/remote", json={"action": "security", "grant": grant(client, fa)})
    assert r.status_code == 400


def test_one_open_request_per_host_and_cancel(env, caplog):
    client, store, _ = env
    h = host_with_token(client, store, perm={"update": "all", "reboot": True})
    fa = passkey(client, caplog)
    job = client.post("/api/hosts/web01/remote", json={"action": "all", "grant": grant(client, fa)}).json()
    r = client.post("/api/hosts/web01/remote", json={"action": "reboot", "grant": grant(client, fa)})
    assert r.status_code == 409
    assert client.post(f"/api/remote/{job['id']}/cancel").json()["status"] == "cancelled"
    assert client.get("/api/ingest/remote/next", headers=h).status_code == 204
    assert client.post(f"/api/ingest/remote/{job['id']}/start", headers=h).status_code == 409


def test_only_own_host_token(env, caplog):
    client, store, _ = env
    host_with_token(client, store, perm={"update": "security"})
    other = host_with_token(client, store, "web02", perm={"update": "security"})
    fa = passkey(client, caplog)
    job = client.post("/api/hosts/web01/remote", json={"action": "security", "grant": grant(client, fa)}).json()
    assert client.get("/api/ingest/remote/next", headers=LEGACY).status_code == 403  # gemeinsames Token: nie
    assert client.get("/api/ingest/remote/next", headers=other).status_code == 204  # fremder Host sieht nichts
    assert client.post(f"/api/ingest/remote/{job['id']}/start", headers=other).status_code == 404
    assert client.get("/api/ingest/remote/next").status_code == 401


def test_progress(env, caplog):
    client, store, _ = env
    h = host_with_token(client, store, perm={"update": "all"})
    other = host_with_token(client, store, "web02", perm={"update": "all"})
    fa = passkey(client, caplog)
    job = client.post("/api/hosts/web01/remote", json={"action": "all", "grant": grant(client, fa)}).json()
    url = f"/api/ingest/remote/{job['id']}/progress"
    body = {"phase": "install", "pct": 57, "item": "openssl"}

    def seen():
        return client.get("/api/remote?limit=1").json()["hosts"]["web01"]

    assert client.post(url, json=body, headers=h).status_code == 409  # noch nicht gestartet
    assert seen()["polled"] is None
    client.get("/api/ingest/remote/next", headers=h)
    assert seen()["polled"] > 0
    client.post(f"/api/ingest/remote/{job['id']}/start", headers=h)
    assert client.post(url, json=body, headers=other).status_code == 404
    assert client.post(url, json=body, headers=LEGACY).status_code == 403
    for bad in ({"phase": "x"}, {"pct": 101}, {"pct": -1}, {"pct": "50"}, {"pct": True}, {"pct": None}):
        assert client.post(url, json={**body, **bad}, headers=h).status_code == 400, bad
    assert client.post(url, json=body, headers=h).status_code == 200
    p = seen()["last"]["progress"]
    assert (p["phase"], p["pct"], p["item"]) == ("install", 57, "openssl")
    client.post(f"/api/ingest/remote/{job['id']}/result", json={"status": "done", "rc": 0}, headers=h)
    assert "progress" not in seen()["last"] and main.REMOTE._progress == {}
    assert client.post(url, json=body, headers=h).status_code == 409


def test_refused_by_host(env, caplog):
    client, store, sent = env
    h = host_with_token(client, store, perm={"update": "all"})
    fa = passkey(client, caplog)
    job = client.post("/api/hosts/web01/remote", json={"action": "all", "grant": grant(client, fa)}).json()
    r = client.post(f"/api/ingest/remote/{job['id']}/result", json={"status": "refused", "note": "QB_REMOTE_UPDATE=security"}, headers=h)
    assert r.status_code == 200
    assert main.REMOTE.get(job["id"])["status"] == "refused"
    assert any("abgelehnt" in s for s in sent)


def test_expiry(env, caplog):
    client, store, sent = env
    h = host_with_token(client, store, perm={"update": "all"})
    fa = passkey(client, caplog)
    j1 = client.post("/api/hosts/web01/remote", json={"action": "all", "grant": grant(client, fa)}).json()
    import time

    changed = main.REMOTE.expire(at=time.time() + remote.PENDING_TTL + 1)
    assert [c["status"] for c in changed] == ["expired"]
    assert client.get("/api/ingest/remote/next", headers=h).status_code == 204
    j2 = client.post("/api/hosts/web01/remote", json={"action": "all", "grant": grant(client, fa)}).json()
    client.post(f"/api/ingest/remote/{j2['id']}/start", headers=h)
    changed = main.REMOTE.expire(at=time.time() + remote.RUNNING_TTL + 1)
    assert [(c["id"], c["status"]) for c in changed] == [(j2["id"], "failed")]
    assert j1["id"] != j2["id"]


def test_api_token_cannot_request(env, caplog, monkeypatch):
    client, store, _ = env
    monkeypatch.setattr(main, "ALLOW_NO_AUTH", False)
    u = store.complete_setup(store.ensure_setup_code(), "admin@example.org", "richtig-langes-passwort")
    tok, _ = store.create_api_token(u["id"], "skript")
    host_with_token(client, store, perm={"update": "all"})
    r = client.post("/api/hosts/web01/remote", json={"action": "all", "grant": "x"}, headers=bearer(tok))
    assert r.status_code == 403
    assert client.post("/api/mfa/enroll-code", headers=bearer(tok)).status_code == 403


def test_viewer_cannot_request_and_sees_no_log(env, caplog, monkeypatch):
    client, store, _ = env
    monkeypatch.setattr(main, "ALLOW_NO_AUTH", False)
    admin = store.complete_setup(store.ensure_setup_code(), "admin@example.org", "richtig-langes-passwort")
    store.create_user("leser@example.org", "richtig-langes-passwort", "viewer")
    r = client.post("/api/auth/login", json={"email": "leser@example.org", "password": "richtig-langes-passwort"})
    assert r.status_code == 200, r.text
    main.REMOTE.create("web01", "all", "admin@example.org")
    assert "log" not in client.get("/api/remote").json()["jobs"][0]
    assert client.post("/api/hosts/web01/remote", json={"action": "all"}).status_code == 403
    assert admin


def test_passkey_origin_from_browser_behind_rewriting_proxy(env, caplog):
    """Ein Proxy schreibt Host/Protokoll um (App sieht http://qb.test): maßgeblich ist der Origin des Browsers."""
    client, store, _ = env
    browser = "https://status.example.org"
    fa = FakeAuthenticator("status.example.org", browser)
    with caplog.at_level(logging.WARNING, logger="status.mfa"):
        client.post("/api/mfa/enroll-code")
    code = (
        [r.getMessage() for r in caplog.records if "Einrichtungscode für den zweiten Faktor" in r.getMessage()][-1]
        .split(": ", 1)[1]
        .split(" ")[0]
    )
    plain = TestClient(main.app, base_url="http://qb.test")
    hdr = {"Origin": browser, "Sec-Fetch-Site": "same-origin"}
    g = plain.post("/api/mfa/confirm", json={"code": code}, headers=hdr).json()["grant"]
    opts = plain.post("/api/mfa/passkey/options", headers=hdr).json()
    assert opts["rp"]["id"] == "status.example.org"
    r = plain.post("/api/mfa/passkey", json={"credential": fa.create(opts), "name": "x", "grant": g}, headers=hdr)
    assert r.status_code == 200, r.text


def test_second_passkey_over_the_api(env, caplog):
    """Der Weg der Oberfläche: Freigabe schon bei options, mit der Antwort weiter."""
    client, _, _ = env
    fa = passkey(client, caplog)
    ch = client.post("/api/mfa/challenge").json()
    g = client.post("/api/mfa/confirm", json={"passkey": fa.get(ch["passkey"])}).json()["grant"]
    opts = client.post("/api/mfa/passkey/options", json={"grant": g}).json()
    second = FakeAuthenticator(opts["rp"]["id"], fa.origin)
    r = client.post("/api/mfa/passkey", json={"credential": second.create(opts), "name": "USB-Stick", "grant": opts["grant"]})
    assert r.status_code == 200, r.text
    assert [f["name"] for f in client.get("/api/mfa").json()["factors"]] == ["iPhone", "USB-Stick"]
    assert client.post("/api/mfa/passkey/options", json={"grant": "falsch"}).status_code == 400
