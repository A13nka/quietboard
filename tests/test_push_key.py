"""v0.9.7: Den Push-Schlüssel erzeugt die App selbst (/data/vapid.key), VAPID_PRIVATE_KEY aus .env geht vor."""

import logging

from app import main, push


def test_stored_key_created_once_with_mode_600(tmp_path):
    path = tmp_path / push.KEY_FILE
    key = push.stored_key(path)
    assert (path.stat().st_mode & 0o777) == 0o600
    push.Vapid(key, "mailto:a@example.org")  # gültiger P-256-Schlüssel
    assert push.stored_key(path) == key  # zweiter Start: derselbe Schlüssel
    assert [p.name for p in tmp_path.iterdir()] == [push.KEY_FILE]  # keine Temp-Datei bleibt liegen


def test_stored_key_never_replaces_existing(tmp_path, monkeypatch):
    path = tmp_path / push.KEY_FILE
    first = push.stored_key(path)
    # Zwei Starts gleichzeitig: Der zweite findet beim Verlinken schon einen Schlüssel und nimmt diesen
    reads = iter([FileNotFoundError, None])
    real_read = type(path).read_text

    def racy_read(self, *a, **kw):
        if next(reads, None) is FileNotFoundError:
            raise FileNotFoundError
        return real_read(self, *a, **kw)

    monkeypatch.setattr(type(path), "read_text", racy_read)
    assert push.stored_key(path) == first


def test_load_vapid_generates_key_without_env(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA", tmp_path)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    v = main.load_vapid()
    assert v and (tmp_path / push.KEY_FILE).exists()
    assert main.load_vapid().public_b64 == v.public_b64


def test_load_vapid_env_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA", tmp_path)
    own = push.new_private_key()
    monkeypatch.setenv("VAPID_PRIVATE_KEY", own)
    assert main.load_vapid().public_b64 == push.Vapid(own, "x").public_b64
    assert not (tmp_path / push.KEY_FILE).exists()  # mit .env-Wert wird keine Datei angelegt


def test_load_vapid_invalid_or_unwritable_turns_push_off(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(main, "DATA", tmp_path)
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "AAAA-null")  # d = 0: kein gültiger Schlüssel
    with caplog.at_level(logging.ERROR, logger="status"):
        assert main.load_vapid() is None
    assert "Schlüssel ungültig (VAPID_PRIVATE_KEY in .env)" in caplog.text
    assert "AAAA-null" not in caplog.text  # der Wert selbst nie im Log

    monkeypatch.delenv("VAPID_PRIVATE_KEY")
    monkeypatch.setattr(main, "DATA", tmp_path / "fehlt")
    assert main.load_vapid() is None
