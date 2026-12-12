"""Zweiter Faktor (v0.10): TOTP, Passkeys, Einrichtungscode nur für den ersten Faktor, Freigaben genau einmal."""

import logging
import time

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from app import auth, mfa
from tests.webauthn_fake import FakeAuthenticator

ORIGIN = "https://status.example.org"
OWNER = "a:admin@example.org"


@pytest.fixture
def m(tmp_path):
    return mfa.Mfa(auth.Store(tmp_path / "qb.db"), "Test")


def logged_code(caplog) -> str:
    line = [r.getMessage() for r in caplog.records if "Einrichtungscode für den zweiten Faktor" in r.getMessage()][-1]
    return line.split(": ", 1)[1].split(" ")[0]


def first_grant(m, caplog, owner=OWNER) -> str:
    with caplog.at_level(logging.WARNING, logger="status.mfa"):
        assert m.enroll_code(owner, "admin@example.org")
    return m.confirm(owner, code=logged_code(caplog))["grant"]


def add_totp(m, caplog, owner=OWNER) -> str:
    grant = first_grant(m, caplog, owner)
    secret = m.totp_begin(owner, "admin@example.org")["secret"]
    m.totp_finish(owner, mfa.totp(secret, int(time.time() // 30)), "Handy", grant)
    return secret


# ------------------------------------------------------------ TOTP
def test_totp_rfc6238_vector():
    # RFC 6238, Anhang B: Schlüssel "12345678901234567890" (SHA-1), T = 59 s → 94287082 (8 Stellen) → 287082
    secret = __import__("base64").b32encode(b"12345678901234567890").decode()
    assert mfa.totp(secret, 59 // 30) == "287082"


def test_totp_code_only_once():
    s = mfa.new_totp_secret()
    t = time.time()
    code = mfa.totp(s, int(t // 30))
    step = mfa.totp_match(s, code, 0, at=t)
    assert step is not None
    assert mfa.totp_match(s, code, step, at=t) is None  # zweites Mal: abgelehnt
    assert mfa.totp_match(s, "000000" if code != "000000" else "111111", 0, at=t) is None
    assert mfa.totp_match(s, "12ab56", 0, at=t) is None


def test_qr_is_svg():
    assert mfa.qr_svg("otpauth://totp/x?secret=ABC").lstrip().startswith("<svg")


# ------------------------------------------------------------ Erster Faktor nur mit Code aus dem Log
def test_first_factor_needs_logged_code(m, caplog):
    secret = m.totp_begin(OWNER, "a")["secret"]
    with pytest.raises(mfa.MfaError, match="Bestätigung fehlt"):
        m.totp_finish(OWNER, mfa.totp(secret, int(time.time() // 30)), "x", "")
    with pytest.raises(mfa.MfaError, match="Kein gültiger Einrichtungscode"):
        m.confirm(OWNER, code="ABCD-EFGH")
    add_totp(m, caplog)
    assert [f["kind"] for f in m.factors(OWNER)] == ["totp"]
    # Danach gibt es keinen Einrichtungscode mehr
    assert m.enroll_code(OWNER, "a") is False
    with pytest.raises(mfa.MfaError, match="schon einen Faktor"):
        m.confirm(OWNER, code="ABCD-EFGH")


def test_code_grant_is_not_enough_for_actions(m, caplog):
    """Der Einrichtungscode richtet nur den ersten Faktor ein – ein Fernupdate lässt sich damit nicht bestätigen."""
    grant = first_grant(m, caplog)
    with pytest.raises(mfa.MfaError, match="nur der erste Faktor"):
        m.use_grant(grant, OWNER)


def test_second_factor_needs_existing_factor(m, caplog):
    secret = add_totp(m, caplog)
    # Ein neuer Einrichtungscode ist nicht zu bekommen, also braucht der zweite Faktor den ersten
    grant = m.confirm(OWNER, totp_code=mfa.totp(secret, int(time.time() // 30) + 1))["grant"]
    s2 = m.totp_begin(OWNER, "a")["secret"]
    m.totp_finish(OWNER, mfa.totp(s2, int(time.time() // 30)), "Tablet", grant)
    assert len(m.factors(OWNER)) == 2


def test_grant_single_use_and_bound_to_owner(m, caplog):
    fa = register_passkey(m, caplog)

    def grant():
        return m.confirm(OWNER, passkey=fa.get(m.challenge(OWNER, ORIGIN)["passkey"]))["grant"]

    g = grant()
    with pytest.raises(mfa.MfaError):
        m.use_grant(g, "a:other@example.org")
    with pytest.raises(mfa.MfaError):  # eine Freigabe, ein Versuch – auch ein falscher verbraucht sie
        m.use_grant(g, OWNER)
    g = grant()
    assert m.use_grant(g, OWNER) == "passkey"
    with pytest.raises(mfa.MfaError):
        m.use_grant(g, OWNER)


def test_grant_expires(m, caplog, monkeypatch):
    secret = add_totp(m, caplog)
    g = m.confirm(OWNER, totp_code=mfa.totp(secret, int(time.time() // 30) + 1))["grant"]
    real = time.time
    monkeypatch.setattr(mfa.time, "time", lambda: real() + mfa.GRANT_TTL + 1)
    with pytest.raises(mfa.MfaError, match="abgelaufen"):
        m.use_grant(g, OWNER)


def test_lockout_after_failures(m, caplog):
    add_totp(m, caplog)
    for _ in range(mfa.FAIL_MAX):
        with pytest.raises(mfa.MfaError, match="falsch"):
            m.confirm(OWNER, totp_code="000000")
    with pytest.raises(mfa.MfaError, match="Zu viele Fehlversuche"):
        m.confirm(OWNER, totp_code="000000")


# ------------------------------------------------------------ Passkeys
def register_passkey(m, caplog, owner=OWNER, origin=ORIGIN) -> FakeAuthenticator:
    fa = FakeAuthenticator(mfa.rp_from(origin), origin)
    opts = m.register_options(owner, origin, "admin@example.org")
    assert opts["rp"]["id"] == "status.example.org"
    assert opts["authenticatorSelection"]["userVerification"] == "required"
    grant = first_grant(m, caplog, owner)
    m.register_finish(owner, fa.create(opts), "iPhone", grant)
    return fa


def test_passkey_register_and_confirm(m, caplog):
    fa = register_passkey(m, caplog)
    ch = m.challenge(OWNER, ORIGIN)
    assert ch["factors"] and not ch["totp"] and ch["passkey"]["rpId"] == "status.example.org"
    out = m.confirm(OWNER, passkey=fa.get(ch["passkey"]))
    assert out["how"] == "passkey"
    assert m.use_grant(out["grant"], OWNER) == "passkey"
    assert m.factors(OWNER)[0]["last_used"]


def test_passkey_challenge_single_use(m, caplog):
    fa = register_passkey(m, caplog)
    ch = m.challenge(OWNER, ORIGIN)
    answer = fa.get(ch["passkey"])
    m.confirm(OWNER, passkey=answer)
    with pytest.raises(mfa.MfaError, match="abgelaufen"):  # gleiche Antwort noch einmal (Replay)
        m.confirm(OWNER, passkey=answer)


@pytest.mark.parametrize("bad", ["origin", "key", "uv"])
def test_passkey_rejects_wrong_answer(m, caplog, bad):
    fa = register_passkey(m, caplog)
    ch = m.challenge(OWNER, ORIGIN)
    if bad == "origin":
        answer = fa.get(ch["passkey"], origin="https://evil.example.net")
    elif bad == "key":
        answer = fa.get(ch["passkey"], key=ec.generate_private_key(ec.SECP256R1()))
    else:
        answer = fa.get(ch["passkey"], uv=False)  # ohne Face ID / PIN
    with pytest.raises(mfa.MfaError, match="nicht bestätigt"):
        m.confirm(OWNER, passkey=answer)


def test_passkey_registration_requires_user_verification(m, caplog):
    fa = FakeAuthenticator("status.example.org", ORIGIN)
    opts = m.register_options(OWNER, ORIGIN, "a")
    grant = first_grant(m, caplog)
    with pytest.raises(mfa.MfaError, match="nicht angenommen"):
        m.register_finish(OWNER, fa.create(opts, uv=False), "x", grant)


def test_second_passkey_confirmed_before_and_retryable(m, caplog, monkeypatch):
    """Zweiter Passkey: erst mit dem vorhandenen bestätigen, dann anlegen. Bricht man am Gerät ab, gilt die Bestätigung
    weiter – aber nur fürs Anlegen, nur für ein Konto, höchstens REGISTER_TTL und nur für einen Passkey."""
    old = register_passkey(m, caplog)
    ch = m.challenge(OWNER, ORIGIN)
    assert ch["passkey_names"] == ["iPhone"]  # der Dialog nennt den vorhandenen
    g = m.confirm(OWNER, passkey=old.get(ch["passkey"]))["grant"]
    opts = m.register_options(OWNER, ORIGIN, "a", grant=g)
    ticket = opts["grant"]
    assert ticket != g and len(opts["excludeCredentials"]) == 1
    with pytest.raises(mfa.MfaError, match="fehlt"):  # die Freigabe selbst ist damit verbraucht
        m.use_grant(g, OWNER)

    new = FakeAuthenticator("status.example.org", ORIGIN)
    with pytest.raises(mfa.MfaError, match="nicht angenommen"):  # Gerät ohne PIN
        m.register_finish(OWNER, new.create(opts, uv=False), "USB-Stick", ticket)
    real = time.time
    monkeypatch.setattr(mfa.time, "time", lambda: real() + mfa.GRANT_TTL + 60)  # PIN festlegen dauert
    opts = m.register_options(OWNER, ORIGIN, "a", grant=ticket)
    assert opts["grant"] == ticket
    with pytest.raises(mfa.MfaError):
        m.register_options("a:other@example.org", ORIGIN, "b", grant=ticket)
    m.register_finish(OWNER, new.create(opts), "USB-Stick", ticket)
    assert [f["name"] for f in m.factors(OWNER)] == ["iPhone", "USB-Stick"]
    with pytest.raises(mfa.MfaError, match="fehlt"):  # ein Passkey je Bestätigung
        m.register_options(OWNER, ORIGIN, "a", grant=ticket)
    assert m.confirm(OWNER, passkey=new.get(m.challenge(OWNER, ORIGIN)["passkey"]))["how"] == "passkey"


def test_register_ticket_is_no_grant_for_actions(m, caplog, monkeypatch):
    fa = register_passkey(m, caplog)

    def ticket():
        g = m.confirm(OWNER, passkey=fa.get(m.challenge(OWNER, ORIGIN)["passkey"]))["grant"]
        return m.register_options(OWNER, ORIGIN, "a", grant=g)["grant"]

    with pytest.raises(mfa.MfaError, match="fehlt"):  # z. B. Updates auslösen oder einen Faktor entfernen
        m.use_grant(ticket(), OWNER)
    t = ticket()
    real = time.time
    monkeypatch.setattr(mfa.time, "time", lambda: real() + mfa.REGISTER_TTL + 1)
    with pytest.raises(mfa.MfaError, match="abgelaufen"):
        m.register_options(OWNER, ORIGIN, "a", grant=t)


def test_setup_code_ticket_only_for_the_first_factor(m, caplog):
    g = first_grant(m, caplog)
    opts = m.register_options(OWNER, ORIGIN, "a", grant=g)
    add_totp_directly = m._add(OWNER, "totp", "inzwischen", secret=mfa.new_totp_secret())
    assert add_totp_directly["id"]
    fa = FakeAuthenticator("status.example.org", ORIGIN)
    with pytest.raises(mfa.MfaError, match="nur der erste Faktor"):
        m.register_finish(OWNER, fa.create(opts), "x", opts["grant"])


def test_passkeys_only_in_secure_context(m):
    assert mfa.passkeys_possible("https://status.example.org")
    assert mfa.passkeys_possible("http://localhost:8088")
    assert not mfa.passkeys_possible("http://192.168.1.5:8088")
    with pytest.raises(mfa.MfaError, match="HTTPS"):
        m.register_options(OWNER, "http://192.168.1.5:8088", "a")


def test_reset_cli(tmp_path, caplog, monkeypatch, capsys):
    store = auth.Store(tmp_path / "quietboard.db")
    m = mfa.Mfa(store)
    add_totp(m, caplog)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert mfa._main(["reset", "Admin@Example.org"]) == 0
    assert "1 Faktor" in capsys.readouterr().out
    assert not m.has_factor(OWNER)


def test_totp_setup_confirmed_before_qr_code(tmp_path):
    """Einrichtungscode zuerst: danach zählt nur noch der 6-stellige Code, auch nach einem Tippfehler."""
    m = mfa.Mfa(auth.Store(tmp_path / "qb.db"))
    m.enroll_code(OWNER, "a")
    grant = m.confirm(OWNER, code=m._codes[OWNER][0])["grant"]
    secret = m.totp_begin(OWNER, "a", grant)["secret"]
    with pytest.raises(mfa.MfaError, match="Code passt nicht"):
        m.totp_finish(OWNER, "000000" if mfa.totp(secret, int(time.time() // 30)) != "000000" else "111111", "x", "")
    m.totp_finish(OWNER, mfa.totp(secret, int(time.time() // 30)), "Handy", "")
    assert m.has_factor(OWNER)
    with pytest.raises(mfa.MfaError):  # Freigabe galt einmal
        m.totp_begin(OWNER, "a", grant)


def test_totp_setup_code_approval_ends_with_first_factor(tmp_path):
    m = mfa.Mfa(auth.Store(tmp_path / "qb.db"))
    m.enroll_code(OWNER, "a")
    secret = m.totp_begin(OWNER, "a", m.confirm(OWNER, code=m._codes[OWNER][0])["grant"])["secret"]
    m._add(OWNER, "totp", "inzwischen", secret=mfa.new_totp_secret(), last_step=0)
    with pytest.raises(mfa.MfaError, match="nur der erste Faktor"):
        m.totp_finish(OWNER, mfa.totp(secret, int(time.time() // 30)), "x", "")


def test_unapproved_totp_begin_discards_approval(tmp_path):
    m = mfa.Mfa(auth.Store(tmp_path / "qb.db"))
    m.enroll_code(OWNER, "a")
    m.totp_begin(OWNER, "a", m.confirm(OWNER, code=m._codes[OWNER][0])["grant"])
    secret = m.totp_begin(OWNER, "a")["secret"]
    with pytest.raises(mfa.MfaError, match="Bestätigung fehlt"):
        m.totp_finish(OWNER, mfa.totp(secret, int(time.time() // 30)), "x", "")
