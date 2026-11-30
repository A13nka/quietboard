import pytest

from app import config


def test_slug():
    assert config.slug("docker01/Backup Pull") == "docker01-backup-pull"


@pytest.mark.parametrize(("value", "expected"), [("90", 90), ("5m", 300), ("2h", 7200), ("1d", 86400), (42, 42)])
def test_seconds(value, expected):
    assert config.seconds(value) == expected


def test_seconds_invalid():
    with pytest.raises(ValueError):
        config.seconds("zwei Stunden")


def test_example_config_loads():
    cfg = config.load()
    assert cfg["checks"], "Beispielkonfiguration enthält keine Checks"
    assert all("slug" in c and "prio" in c for c in cfg["checks"])


def test_match_event_vzdump():
    cfg = config.load()
    hits = config.match_event(cfg, "pve", "proxmox", {"type": "vzdump"})
    assert [c["name"] for c in hits] == ["proxmox/vzdump"]
    assert config.match_event(cfg, "pve", "proxmox", {"type": "replication"}) == []


def test_missing_checks_file_is_empty_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CHECKS_FILE", tmp_path / "fehlt.yaml")
    cfg = config.load()
    assert cfg["checks"] == [] and cfg["_problems"] == []
