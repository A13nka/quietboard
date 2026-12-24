"""Shell-Helfer auf den Hosts und bei der Installation (laufen mit bash, ohne Netz nach außen)."""

import hashlib
import http.server
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HC = ROOT / "hosts" / "hc"


def test_hc_run_without_config_still_runs_command():
    out = subprocess.run(
        ["bash", str(HC), "run", "x-job", "--", "sh", "-c", "echo lief; exit 3"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HC_CONF": "/nonexistent/hc.conf"},
        timeout=30,
    )
    assert out.returncode == 3
    assert "lief" in out.stdout
    assert "keine Ping-Daten" in out.stderr


def test_hc_ping_without_config_fails():
    out = subprocess.run(
        ["bash", str(HC), "ping", "x-job"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HC_CONF": "/nonexistent"},
        timeout=30,
    )
    assert out.returncode == 1


@pytest.fixture
def ping_server():
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            got.append((self.path, self.rfile.read(n).decode()))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/ping", got
    srv.shutdown()


def test_hc_run_reports_start_and_exit_code(ping_server, tmp_path):
    base, got = ping_server
    conf = tmp_path / "hc.conf"
    conf.write_text(f"HC_PING_BASE={base}\nHC_PING_KEY=k3y\n")
    out = subprocess.run(
        ["bash", str(HC), "run", "x-job", "--", "sh", "-c", "echo zeile1; exit 2"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HC_CONF": str(conf)},
        timeout=60,
    )
    assert out.returncode == 2, out.stderr
    paths = [p for p, _ in got]
    assert paths[0].startswith("/ping/k3y/x-job/start?rid=")
    assert paths[1].startswith("/ping/k3y/x-job/2?rid=")
    assert "zeile1" in got[1][1] and "[hc] exit 2, " in got[1][1]


UPGRADE = ROOT / "hosts" / "upgrade-host.sh"
LEGACY_CONF = "HC_PING_KEY=k3y\nSTATUS_INGEST_TOKEN=tok\nSTATUS_HOST=web01\nMAILCOW_DIR=/opt/x"  # ohne Adressen, ohne Umbruch


def _legacy_host(tmp_path):
    (tmp_path / "etc" / "cron.d").mkdir(parents=True)
    (tmp_path / "usr" / "local" / "bin").mkdir(parents=True)
    (tmp_path / "etc" / "hc.conf").write_text(LEGACY_CONF)
    (tmp_path / "usr" / "local" / "bin" / "hc").write_text("#!/bin/sh\necho alt\n")
    (tmp_path / "usr" / "local" / "bin" / "updates-report").write_text("#!/bin/sh\necho alt\n")
    (tmp_path / "etc" / "cron.d" / "backup").write_text(
        "0 3 * * * root /opt/backup.sh 2>&1 | hc ping pve-backup log\n5 3 * * * root hc ping plain\n"
    )


def _upgrade(tmp_path, *args, **env):
    e = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "QB_ROOT": str(tmp_path), **env}
    return subprocess.run(["bash", str(UPGRADE), *args], capture_output=True, text=True, env=e, timeout=60)


def test_upgrade_check_changes_nothing_and_names_missing_values(tmp_path):
    _legacy_host(tmp_path)
    out = _upgrade(tmp_path)
    assert out.returncode == 1, out.stdout + out.stderr
    assert "FEHLT: HC_PING_BASE" in out.stdout and "FEHLT: STATUS_INGEST_URL" in out.stdout
    assert "hc ping pve-backup log" in out.stdout  # Pipe-Stelle gefunden, „plain“ nicht
    assert "plain" not in out.stdout
    assert (tmp_path / "etc" / "hc.conf").read_text() == LEGACY_CONF
    assert not list(tmp_path.rglob("*.bak-qb"))


def test_upgrade_ignores_its_own_package(tmp_path):
    """Paket unter /root entpackt: dessen CHANGELOG zitiert „| hc ping … log“ – das ist keine Stelle zum Anpassen."""
    _legacy_host(tmp_path)
    pkg = tmp_path / "root" / "quietboard-v9.9.9"
    shutil.copytree(ROOT / "hosts", pkg / "hosts")
    (pkg / "install.sh").write_text("#!/bin/sh\n")
    (pkg / "CHANGELOG.md").write_text("- `hc ping` liest stdin nur mit `-` (`… | hc ping <slug> log`)\n")
    e = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "QB_ROOT": str(tmp_path)}
    out = subprocess.run(["bash", str(pkg / "hosts" / "upgrade-host.sh")], capture_output=True, text=True, env=e, timeout=60)
    assert "hc ping pve-backup log" in out.stdout
    assert "CHANGELOG" not in out.stdout


def test_upgrade_apply_and_rollback(tmp_path):
    _legacy_host(tmp_path)
    env = {"QB_PING_BASE": "http://srv:8000/ping", "QB_INGEST_URL": "http://srv:8088/api/ingest/updates"}
    out = _upgrade(tmp_path, "--apply", "--fix-stdin", **env)
    assert out.returncode == 0, out.stdout + out.stderr
    conf = (tmp_path / "etc" / "hc.conf").read_text().splitlines()
    assert conf[:4] == LEGACY_CONF.splitlines()  # alte Zeilen unverändert, MAILCOW_DIR bleibt
    assert "HC_PING_BASE=http://srv:8000/ping" in conf and "STATUS_INGEST_URL=http://srv:8088/api/ingest/updates" in conf
    assert oct((tmp_path / "etc" / "hc.conf").stat().st_mode & 0o777) == "0o600"
    hc = tmp_path / "usr" / "local" / "bin" / "hc"
    assert hc.read_text() == HC.read_text()
    cron = (tmp_path / "etc" / "cron.d" / "backup").read_text()
    assert "| hc ping pve-backup log -\n" in cron and "root hc ping plain\n" in cron
    # zweiter Lauf: Sicherungen bleiben die Originale
    assert _upgrade(tmp_path, "--apply", **env).returncode == 0
    assert (tmp_path / "usr" / "local" / "bin" / "hc.bak-qb").read_text() == "#!/bin/sh\necho alt\n"
    out = _upgrade(tmp_path, "--rollback")
    assert out.returncode == 0, out.stderr
    assert (tmp_path / "etc" / "hc.conf").read_text() == LEGACY_CONF
    assert hc.read_text() == "#!/bin/sh\necho alt\n"
    assert "| hc ping pve-backup log\n" in (tmp_path / "etc" / "cron.d" / "backup").read_text()
    assert not list(tmp_path.rglob("*.bak-qb"))


def test_upgrade_register_replaces_only_the_token(tmp_path):
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            got.append((self.path, self.headers.get("Authorization"), self.rfile.read(n).decode()))
            body = b'{"host": "web01", "token": "qbh_NEU123"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        _legacy_host(tmp_path)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        env = {"QB_PING_BASE": f"{base}/ping", "QB_INGEST_URL": f"{base}/api/ingest/updates"}
        out = _upgrade(tmp_path, "--apply", "--register", **env)
        assert out.returncode == 0, out.stdout + out.stderr
        assert got and got[0][0] == "/api/install/register" and got[0][1] == "Bearer tok" and '"host":"web01"' in got[0][2]
        conf = (tmp_path / "etc" / "hc.conf").read_text().splitlines()
        assert "STATUS_INGEST_TOKEN='qbh_NEU123'" in conf and "STATUS_INGEST_TOKEN=tok" not in conf
        assert "MAILCOW_DIR=/opt/x" in conf and "STATUS_HOST=web01" in conf
        assert _upgrade(tmp_path, "--rollback").returncode == 0
        assert (tmp_path / "etc" / "hc.conf").read_text() == LEGACY_CONF
    finally:
        srv.shutdown()


def test_upgrade_remote_options(tmp_path):
    """v0.10: qb-remote und Timer kommen dazu; die Freigabe ändert sich nur mit --remote…; Rückweg entfernt beides."""
    _legacy_host(tmp_path)
    env = {"QB_PING_BASE": "http://srv:8000/ping", "QB_INGEST_URL": "http://srv:8088/api/ingest/updates"}
    out = _upgrade(tmp_path, "--apply", **env)
    assert out.returncode == 0, out.stdout + out.stderr
    assert (tmp_path / "usr" / "local" / "bin" / "qb-remote").exists()
    assert (tmp_path / "etc" / "systemd" / "system" / "qb-remote.timer").exists()
    assert "QB_REMOTE_UPDATE" not in (tmp_path / "etc" / "hc.conf").read_text()  # ohne Option: keine Freigabe
    assert "Updates aus der App: no" in out.stdout
    out = _upgrade(tmp_path, "--apply", "--remote=security", "--remote-reboot", **env)
    assert out.returncode == 0, out.stdout + out.stderr
    conf = (tmp_path / "etc" / "hc.conf").read_text().splitlines()
    assert {"QB_REMOTE_UPDATE=security", "QB_REMOTE_REBOOT=yes", "QB_REMOTE_DOCKER=no"} <= set(conf)
    assert "--register mitgeben" in out.stdout  # gemeinsames Token: Fernupdates gingen damit nicht
    assert _upgrade(tmp_path, "--remote=alles").returncode == 2
    assert _upgrade(tmp_path, "--rollback").returncode == 0
    assert (tmp_path / "etc" / "hc.conf").read_text() == LEGACY_CONF
    assert not (tmp_path / "usr" / "local" / "bin" / "qb-remote").exists()
    assert not (tmp_path / "etc" / "systemd" / "system" / "qb-remote.timer").exists()


def test_upgrade_installs_version_and_key_only_if_they_match(tmp_path):
    """Version und Prüfschlüssel für „Host-Skripte aus der App“; ein Manifest, das nicht passt, zählt nicht."""
    _legacy_host(tmp_path)
    pkg = tmp_path / "root" / "quietboard-v9.9.9"
    shutil.copytree(ROOT / "hosts", pkg / "hosts")
    (pkg / "install.sh").write_text("#!/bin/sh\n")
    h = pkg / "hosts"
    (h / "release-signers").write_text("quietboard-hosts ssh-ed25519 AAAA\n")
    names = ("hc", "qb-remote", "release-signers", "updates-report")
    sums = "".join(f"{hashlib.sha256((h / n).read_bytes()).hexdigest()}  {n}\n" for n in names)
    (h / "scripts.manifest").write_text(f"# x\nversion 0.10.2\n{sums}")
    e = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "QB_ROOT": str(tmp_path), "QB_PING_BASE": "http://s/ping", "QB_INGEST_URL": "http://s/u"}

    def apply(*args):
        out = subprocess.run(["bash", str(h / "upgrade-host.sh"), "--apply", *args], capture_output=True, text=True, env=e, timeout=60)
        assert out.returncode == 0, out.stdout + out.stderr
        return out.stdout

    share = tmp_path / "usr" / "local" / "share" / "quietboard"
    assert "Skript-Version 0.10.2" in apply("--remote-scripts")
    assert (share / "release-signers").exists() and "version 0.10.2" in (share / "scripts.manifest").read_text()
    assert "QB_REMOTE_SCRIPTS=yes" in (tmp_path / "etc" / "hc.conf").read_text()
    (h / "hc").write_text("#!/bin/sh\n")
    apply()
    assert not (share / "scripts.manifest").exists()
    assert "QB_REMOTE_SCRIPTS=yes" in (tmp_path / "etc" / "hc.conf").read_text()  # Freigabe bleibt


# ---------------------------------------------------------------- dsm-report (Synology)
def _dsm_report(tmp_path, upgrade_out: str, pkgs: str = "[]") -> str:
    """dsm-report mit nachgestellten synopkg/synoupgrade/curl; gibt den gesendeten Bericht zurück."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for name, body in (
        ("synopkg", f"printf '%s' '{pkgs}'"),
        ("synoupgrade", f"printf '%s\\n' '{upgrade_out}'"),
        ("curl", f'while [ $# -gt 0 ]; do [ "$1" = --data-binary ] && printf "%s" "$2" > {tmp_path}/sent; shift; done'),
    ):
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_ / name).chmod(0o755)
    conf = tmp_path / "quietboard.conf"
    conf.write_text("STATUS_INGEST_URL=http://qb.invalid/api/ingest/updates\nSTATUS_INGEST_TOKEN=t\nSTATUS_HOST=nas\n")
    env = {
        "PATH": f"{bin_}:/usr/bin:/bin",
        "QB_CONF": str(conf),
        "QB_SYNOPKG": str(bin_ / "synopkg"),
        "QB_SYNOUPGRADE": str(bin_ / "synoupgrade"),
    }
    r = subprocess.run(["sh", str(ROOT / "hosts" / "dsm-report")], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    return (tmp_path / "sent").read_text()


@pytest.mark.parametrize(
    "out",
    ["No update available", "There is no new version available.", "Update is not available", "Your DSM is up-to-date", ""],
)
def test_dsm_report_no_update_is_not_reported_as_update(tmp_path, out):
    assert '"pkg":"DSM"' not in _dsm_report(tmp_path, out)


def test_dsm_report_available_update_and_packages(tmp_path):
    sent = _dsm_report(tmp_path, "DSM 7.3-81180 is available", '[{"id":"HyperBackup","version":"4.1"}]')
    assert '"pkg":"DSM"' in sent and '"pkg":"HyperBackup"' in sent
