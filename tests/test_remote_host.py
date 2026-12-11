"""qb-remote auf dem Host: fragt nur bei Freigabe nach, führt nur feste Aktionen aus, meldet das Ergebnis.
apt-get, apt-mark, dpkg-query und shutdown sind Attrappen, die ihre Aufrufe protokollieren."""

import http.server
import json
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
QB_REMOTE = ROOT / "hosts" / "qb-remote"

SIM = """Inst openssl [3.5.1-1] (3.5.1-1+deb13u1 Debian-Security:13/stable-security [amd64])
Inst docker-ce [5:28.0.0-1] (5:28.1.0-1 Docker CE:stable [amd64])
Inst vim [2:9.1-1] (2:9.1-2 Debian:13/stable [amd64])
"""

FAKES = {
    "apt-get": f"""#!/bin/sh
echo "apt-get $*" >> "$CALLS"
case "$*" in *Status-Fd=3*) printf '%s' "$APT_STATUS" | while IFS= read -r l || [ -n "$l" ]; do
  echo "$l" >&3; sleep 0.4
done ;; esac
case "$*" in *" -s "*|"-s "*) cat <<'EOF'
{SIM}EOF
;; esac
exit ${{APT_RC:-0}}
""",
    "apt-mark": '#!/bin/sh\necho "apt-mark $*" >> "$CALLS"; [ "$1" = showhold ] && exit 0; cat > /dev/null; exit 0\n',
    "dpkg-query": '#!/bin/sh\ncase "$*" in *docker-ce) printf "install ok installed";; *) exit 1;; esac\n',
    "shutdown": '#!/bin/sh\necho "shutdown $*" >> "$CALLS"\n',
    "updates-report": '#!/bin/sh\necho "updates-report" >> "$CALLS"\n',
}


@pytest.fixture
def server():
    st = {"job": None, "seen": [], "result": None, "start": 200}

    class H(http.server.BaseHTTPRequestHandler):
        def _send(self, code, body=b""):
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            st["seen"].append(("GET", self.path, self.headers.get("Authorization")))
            if st["job"]:
                self._send(200, json.dumps(st["job"]).encode())
            else:
                self._send(204)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n).decode()
            st["seen"].append(("POST", self.path, body))
            if self.path.endswith("/progress"):
                self._send(st.get("progress", 200), b"{}")
            elif self.path.endswith("/result"):
                code = st["result_codes"].pop(0) if st.get("result_codes") else 200
                st["result"] = json.loads(body) if code == 200 else None
                self._send(code, b"{}")
            else:
                self._send(st["start"], b"{}")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    st["port"] = srv.server_address[1]
    yield st
    srv.shutdown()


def run(tmp_path, server, conf: dict, job=None, apt_rc=0, args=(), **extra):
    server["job"] = job
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for name, src in FAKES.items():
        (bin_ / name).write_text(src)
        (bin_ / name).chmod(0o755)
    cfg = {
        "STATUS_INGEST_URL": f"http://127.0.0.1:{server['port']}/api/ingest/updates",
        "STATUS_INGEST_TOKEN": "qbh_test",
        **conf,
    }
    (tmp_path / "hc.conf").write_text("".join(f"{k}='{v}'\n" for k, v in cfg.items()))
    calls = tmp_path / "calls"
    calls.write_text("")
    env = {
        "PATH": f"{bin_}:/usr/bin:/bin",
        "QB_CONF": str(tmp_path / "hc.conf"),
        "QB_REMOTE_LOG": str(tmp_path / "remote.log"),
        "QB_REMOTE_STATE": str(tmp_path / "state"),
        "QB_REMOTE_RUN": str(tmp_path / "run"),
        "CALLS": str(calls),
        "APT_RC": str(apt_rc),
        "APT_STATUS": "",
        "QB_REMOTE_PROGRESS_S": "0.1",
        **extra,
    }
    out = subprocess.run(["bash", str(QB_REMOTE), *args], capture_output=True, text=True, env=env, timeout=60)
    return out, calls.read_text()


def test_no_permission_no_network(tmp_path, server):
    out, calls = run(tmp_path, server, {}, job={"id": "ab12", "action": "all"})
    assert out.returncode == 0 and server["seen"] == [] and calls == ""


def test_nothing_pending(tmp_path, server):
    out, calls = run(tmp_path, server, {"QB_REMOTE_UPDATE": "security"})
    assert out.returncode == 0, out.stderr
    assert server["seen"] == [("GET", "/api/ingest/remote/next", "Bearer qbh_test")]
    assert calls == ""


def test_action_above_permission_is_refused(tmp_path, server):
    out, calls = run(tmp_path, server, {"QB_REMOTE_UPDATE": "security"}, job={"id": "ab12", "action": "all"})
    assert out.returncode == 0
    assert server["result"]["status"] == "refused" and "QB_REMOTE_UPDATE=security" in server["result"]["note"]
    assert not any(p.endswith("/start") for _, p, _ in server["seen"])
    assert calls == ""  # nichts ausgeführt


def test_reboot_needs_its_own_permission(tmp_path, server):
    run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, job={"id": "ab12", "action": "reboot"})
    assert server["result"]["status"] == "refused"


def test_security_installs_only_security_packages(tmp_path, server):
    out, calls = run(tmp_path, server, {"QB_REMOTE_UPDATE": "security"}, job={"id": "ab12", "action": "security"})
    assert out.returncode == 0, out.stderr
    install = [c for c in calls.splitlines() if " install " in c]
    assert len(install) == 1 and install[0].endswith(" openssl") and "--only-upgrade" in install[0]
    assert "docker-ce" not in install[0] and "vim" not in install[0]
    r = server["result"]
    assert r["status"] == "done" and r["rc"] == 0 and "Pakete: openssl" in r["log"]
    assert [p for m, p, _ in server["seen"] if m == "POST"] == ["/api/ingest/remote/ab12/start", "/api/ingest/remote/ab12/result"]


def test_all_holds_docker_and_releases_it(tmp_path, server):
    out, calls = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, job={"id": "ab12", "action": "all"})
    assert out.returncode == 0, out.stderr
    lines = calls.splitlines()
    i_hold = next(i for i, c in enumerate(lines) if c.startswith("apt-mark hold"))
    i_up = next(i for i, c in enumerate(lines) if " dist-upgrade " in c and " -s " not in c)
    i_unhold = next(i for i, c in enumerate(lines) if c.startswith("apt-mark unhold"))
    assert i_hold < i_up < i_unhold
    assert not (tmp_path / "state" / "held").exists()
    assert server["result"]["status"] == "done"


def test_all_with_docker_does_not_hold(tmp_path, server):
    _, calls = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all", "QB_REMOTE_DOCKER": "yes"}, job={"id": "ab12", "action": "all"})
    assert "apt-mark hold" not in calls and " dist-upgrade " in calls


def test_failure_is_reported(tmp_path, server):
    out, _ = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, job={"id": "ab12", "action": "all"}, apt_rc=100)
    assert out.returncode == 100
    assert server["result"]["status"] == "failed" and server["result"]["rc"] == 100


def test_reboot_reports_first_then_reboots(tmp_path, server):
    booted(tmp_path, "3")
    out, calls = run(tmp_path, server, {"QB_REMOTE_REBOOT": "yes"}, job={"id": "ab12", "action": "reboot"})
    assert out.returncode == 0, out.stderr
    assert server["result"]["status"] == "done"
    assert calls.strip().startswith("shutdown -r +1")
    assert (tmp_path / "run" / "qb-remote-rebooting").exists()


def booted(tmp_path, n="0"):
    (tmp_path / "run").mkdir(exist_ok=True)
    (tmp_path / "run" / "qb-remote-booted").write_text(n)


@pytest.mark.parametrize("conf", [{"QB_REMOTE_REBOOT": "yes"}, {}])
def test_reports_once_after_every_boot(tmp_path, server, conf):
    """Auch nach einem Neustart von Hand und ohne Freigaben: ein frischer Bericht, danach keiner mehr."""
    (tmp_path / "run").mkdir()  # /run ist nach dem Neustart leer
    out, calls = run(tmp_path, server, conf)
    assert out.returncode == 0, out.stderr
    assert calls.splitlines() == ["updates-report"]
    out, calls = run(tmp_path, server, conf)
    assert calls == ""
    if not conf:
        assert server["seen"] == []  # nichts freigegeben: fragt weiter nicht nach


def test_no_report_before_requested_reboot(tmp_path, server):
    booted(tmp_path, "3")
    run(tmp_path, server, {"QB_REMOTE_REBOOT": "yes"}, job={"id": "ab12", "action": "reboot"})
    (tmp_path / "run" / "qb-remote-booted").unlink()
    out, calls = run(tmp_path, server, {"QB_REMOTE_REBOOT": "yes"})
    assert "updates-report" not in calls


def test_boot_report_gives_up_after_three_failures(tmp_path, server, monkeypatch):
    (tmp_path / "run").mkdir()
    monkeypatch.setitem(FAKES, "updates-report", '#!/bin/sh\necho "updates-report" >> "$CALLS"; exit 1\n')
    seen = [run(tmp_path, server, {})[1] for _ in range(5)]
    assert [bool(c) for c in seen] == [True, True, True, False, False]


STATUS = """dlstatus:3:45.2632:Retrieving file 3 of 19
pmstatus:dpkg-exec:0.0000:Running dpkg
pmstatus:libstdc++6:57.1429:Installing libstdc++6 (arm64)
pmstatus:openssl:100.0000:Installed openssl (arm64)"""


def test_progress_is_reported_while_apt_runs(tmp_path, server):
    out, _ = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, job={"id": "ab12", "action": "all"}, APT_STATUS=STATUS)
    assert out.returncode == 0, out.stderr
    posts = [(p, b) for m, p, b in server["seen"] if m == "POST"]
    got = [json.loads(b) for p, b in posts if p == "/api/ingest/remote/ab12/progress"]
    assert {"phase": "download", "pct": 45, "item": "3/19"} in got
    assert {"phase": "install", "pct": 57, "item": "libstdc++6"} in got
    assert posts[-1][0].endswith("/result") and server["result"]["status"] == "done"
    assert not (tmp_path / "state" / "progress").exists()


@pytest.mark.parametrize("code", [404, 500])
def test_progress_failure_does_not_disturb_the_update(tmp_path, server, code):
    server["progress"] = code  # ältere App ohne diesen Weg, oder Störung
    out, _ = run(tmp_path, server, {"QB_REMOTE_UPDATE": "security"}, job={"id": "ab12", "action": "security"}, APT_STATUS=STATUS)
    assert out.returncode == 0, out.stderr
    assert server["result"]["status"] == "done" and server["result"]["rc"] == 0


def _conf(tmp_path) -> dict:
    return dict(line.split("=", 1) for line in (tmp_path / "hc.conf").read_text().splitlines())


def test_allow_changes_only_the_permission_and_reports(tmp_path, server):
    out, calls = run(tmp_path, server, {"QB_REMOTE_DOCKER": "yes"}, args=("--allow", "all", "--reboot"))
    assert out.returncode == 0, out.stderr
    c = _conf(tmp_path)
    assert c["QB_REMOTE_UPDATE"] == "'all'" and c["QB_REMOTE_REBOOT"] == "'yes'"
    assert c["QB_REMOTE_DOCKER"] == "'yes'" and c["STATUS_INGEST_TOKEN"] == "'qbh_test'"
    assert calls.splitlines() == ["updates-report"] and server["seen"] == []


def test_allow_without_reboot_flag_keeps_reboot(tmp_path, server):
    out, _ = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all", "QB_REMOTE_REBOOT": "yes"}, args=("--allow", "no"))
    assert out.returncode == 0, out.stderr
    assert _conf(tmp_path)["QB_REMOTE_UPDATE"] == "'no'" and _conf(tmp_path)["QB_REMOTE_REBOOT"] == "'yes'"


@pytest.mark.parametrize(
    "args",
    [("--allow",), ("--allow", "alles"), ("--allow", "reboot"), ("--allow", "--reboot"), ("--allow", "all", "--reboot", "x"), ("--rebot",)],
)
def test_allow_rejects_unknown_values(tmp_path, server, args):
    out, calls = run(tmp_path, server, {}, args=args)
    assert out.returncode == 2 and calls == "" and "QB_REMOTE_UPDATE" not in _conf(tmp_path)


def test_options_work_alone_and_never_poll(tmp_path, server):
    """qb-remote --reboot allein tat in rc.2 stillschweigend nichts Erkennbares."""
    for args, key, value in (
        (("--reboot",), "QB_REMOTE_REBOOT", "'yes'"),
        (("--docker",), "QB_REMOTE_DOCKER", "'yes'"),
        (("--no-docker", "--no-reboot"), "QB_REMOTE_DOCKER", "'no'"),
    ):
        out, calls = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, job={"id": "ab12", "action": "all"}, args=args)
        assert out.returncode == 0, out.stderr
        assert _conf(tmp_path)[key] == value and _conf(tmp_path)["QB_REMOTE_UPDATE"] == "'all'"
        assert calls.splitlines() == ["updates-report"] and server["seen"] == []


def test_wrong_option_names_the_right_command(tmp_path, server):
    out, _ = run(tmp_path, server, {}, args=("--allow", "reboot"))
    assert "Neustart erlaubst du mit: qb-remote --reboot" in out.stderr


def test_status_shows_permission_and_next_command(tmp_path, server):
    out, calls = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, args=("--status",))
    assert out.returncode == 0 and calls == "" and server["seen"] == []
    assert "alle" in out.stdout and "qb-remote --reboot" in out.stdout and "qb-remote --docker" in out.stdout


def test_result_is_retried_while_the_app_restarts(tmp_path, server):
    server["result_codes"] = [503, 502]  # Docker-Update auf dem Host, auf dem QuietBoard selbst läuft
    out, _ = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, job={"id": "ab12", "action": "all"}, QB_REMOTE_RETRY_S="0.1")
    assert out.returncode == 0, out.stderr
    assert server["result"]["status"] == "done"
    assert len([p for m, p, _ in server["seen"] if p.endswith("/result")]) == 3


def test_result_is_not_retried_when_refused(tmp_path, server):
    server["result_codes"] = [409]
    run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, job={"id": "ab12", "action": "all"}, QB_REMOTE_RETRY_S="0.1")
    assert len([p for m, p, _ in server["seen"] if p.endswith("/result")]) == 1


def test_start_rejected_means_nothing_runs(tmp_path, server):
    server["start"] = 409  # inzwischen zurückgezogen
    out, calls = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, job={"id": "ab12", "action": "all"})
    assert out.returncode == 0 and calls == "" and server["result"] is None


def test_garbage_job_is_ignored(tmp_path, server):
    out, calls = run(tmp_path, server, {"QB_REMOTE_UPDATE": "all"}, job={"id": "../../x", "action": "all; rm -rf /"})
    assert out.returncode == 1 and calls == ""


@pytest.mark.parametrize(
    ("conf", "want"),
    [
        ({}, {"update": "no", "reboot": False, "docker": False, "scripts": False}),
        ({"QB_REMOTE_UPDATE": "all", "QB_REMOTE_REBOOT": "yes"}, {"update": "all", "reboot": True, "docker": False, "scripts": False}),
        ({"QB_REMOTE_UPDATE": "all", "QB_REMOTE_DOCKER": "yes"}, {"update": "all", "reboot": False, "docker": True, "scripts": False}),
        ({"QB_REMOTE_SCRIPTS": "yes"}, {"update": "no", "reboot": False, "docker": False, "scripts": True}),
        ({"QB_REMOTE_UPDATE": "irgendwas"}, {"update": "no", "reboot": False, "docker": False, "scripts": False}),
    ],
)
def test_updates_report_tells_app_the_permission(tmp_path, server, conf, want):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "apt-get").write_text(FAKES["apt-get"])
    (bin_ / "apt-get").chmod(0o755)
    cfg = {
        "STATUS_INGEST_URL": f"http://127.0.0.1:{server['port']}/api/ingest/updates",
        "STATUS_INGEST_TOKEN": "t",
        "STATUS_HOST": "web01",
        **conf,
    }
    conf_file = tmp_path / "hc.conf"
    conf_file.write_text("".join(f"{k}='{v}'\n" for k, v in cfg.items()))
    script = (ROOT / "hosts" / "updates-report").read_text().replace(". /etc/hc.conf", f". '{conf_file}'")
    (tmp_path / "ur").write_text(script)
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "CALLS": str(tmp_path / "calls"), "QB_REMOTE_SHARE": str(tmp_path)}
    (tmp_path / "scripts.manifest").write_text("# x\nversion 0.10.2\n")
    out = subprocess.run(["bash", str(tmp_path / "ur")], capture_output=True, text=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr
    body = json.loads([b for m, p, b in server["seen"] if m == "POST"][0])
    assert body["remote"] == want and body["host"] == "web01" and body["scripts"] == "0.10.2"
    assert [i["pkg"] for i in body["items"] if i["security"]] == ["openssl"]
