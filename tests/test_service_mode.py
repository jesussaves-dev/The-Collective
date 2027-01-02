"""Running the web UI as a service (OpenRC or any init): the token goes to a
private file, never to stdout/logs, and SIGTERM parks running missions so
the next start continues them. Synthetic root, scripted drone."""
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

FAKE = (
    "import json, os, sys, time\n"
    "prompt, result, flag = sys.argv[1], sys.argv[2], sys.argv[3]\n"
    "while os.path.exists(flag):\n    time.sleep(0.1)\n"
    "json.dump({'summary': 'ok', 'executor': 'fake', 'usage': {'promptTokens': 1, 'completionTokens': 1}}, open(result, 'w'))\n"
)


def test_service_mode_keeps_the_token_out_of_logs_and_sigterm_parks(tmp_path):
    root = tmp_path / "root"
    (root / "vault").mkdir(parents=True)
    (root / "index").mkdir()
    store = root / "index" / "swarms"
    flag = tmp_path / "hold"
    flag.write_text("hold")
    fake = tmp_path / "drone.py"
    fake.write_text(FAKE)
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG")}
    env.update(HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "cfg"), BRAIN_NO_METRICS="1",
               BORG_SWARM_DIR=str(store), BORG_HEARTBEAT_MS="250", PYTHONUNBUFFERED="1",
               BORG_DRONE_CMD=f"{sys.executable} {fake} {{prompt}} {{result}} {flag}")
    sys.path.insert(0, str(REPO))
    from harness.memory import load_brain_module
    B = load_brain_module()
    plan = {"waves": [{"name": "W", "tasks": [{"id": "t1", "role": "gatherer", "title": "hold"}]}]}
    old_env = dict(os.environ)
    os.environ.update(BORG_SWARM_DIR=str(store))
    try:
        rc, out = B.queen_deploy(store, "service mission", cwd=str(tmp_path / "ws"), plan=plan, new=True, retries=0)
    finally:
        os.environ.clear()
        os.environ.update(old_env)
    sid = out["id"]
    # Mark it as run by a runner that died, so the service picks it up at start.
    sw = json.loads((store / f"{sid}.json").read_text())
    sw["runner"] = {"pid": 999999, "boot": "an-earlier-boot", "start": "1"}
    (store / f"{sid}.json").write_text(json.dumps(sw))
    (root / "index" / "borg-settings.json").write_text('{"autoResumeMissions": true}')  # the operator's opt-in
    url_file = tmp_path / "cfg" / "unimatrix" / "web-url"
    proc = subprocess.Popen([sys.executable, str(REPO / "bin" / "unimatrix"), "web", "--root", str(root), "--port", "0",
                             "--url-file", str(url_file)], env=env, cwd=str(tmp_path),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        end = time.time() + 20
        while time.time() < end and not url_file.exists():
            time.sleep(0.05)
        assert url_file.exists()
        assert stat.S_IMODE(url_file.stat().st_mode) == 0o600
        token = url_file.read_text().split("#t=")[1].strip()
        end = time.time() + 20
        while time.time() < end:
            t = json.loads((store / f"{sid}.json").read_text())["waves"][0]["tasks"][0]
            if t["status"] == "running":
                break
            time.sleep(0.1)
        assert t["status"] == "running", "the service did not continue the recovered mission"
        proc.send_signal(signal.SIGTERM)
        output, _ = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert token not in output, "the access token reached stdout"
    sw = json.loads((store / f"{sid}.json").read_text())
    assert sw.get("parked") and not sw.get("stopRequested")
    assert sw["waves"][0]["tasks"][0]["status"] == "pending"


def test_openrc_script_builds_a_loopback_command_for_one_user(tmp_path):
    r = subprocess.run(["sh", "-c", 'RC_SVCNAME=unimatrix-web UNIMATRIX_USER=drone; '
                        f'. {REPO}/contrib/openrc/unimatrix-web; '
                        'printf "%s|%s|%s|%s" "$command" "$command_args" "$command_user" "$retry"'],
                       capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr
    command, args, user, retry = r.stdout.split("|")
    assert command == "/home/drone/collective/bin/unimatrix"
    assert '--url-file "/home/drone/.config/unimatrix/web-url"' in args and '--port "8765"' in args
    # openrc-run evaluates command_args: a path with a space stays one argument.
    r2 = subprocess.run(["sh", "-c", 'RC_SVCNAME=unimatrix-web UNIMATRIX_USER=drone UNIMATRIX_HOME="/srv/my collective"; '
                         f'. {REPO}/contrib/openrc/unimatrix-web; eval "set -- $command_args"; printf "%s\n" "$@"'],
                        capture_output=True, text=True, timeout=10)
    assert "/srv/my collective" in r2.stdout.splitlines(), r2.stdout
    assert user == "drone" and retry.startswith("TERM/")
    r = subprocess.run(["sh", "-c", 'unset UNIMATRIX_USER; RC_SVCNAME=x; '
                        'need() { :; }; after() { :; }; eerror() { echo "$*" >&2; }; '
                        f'. {REPO}/contrib/openrc/unimatrix-web; depend && echo sourced && start_pre'],
                       capture_output=True, text=True, timeout=10)
    assert r.stdout.strip() == "sourced"
    assert r.returncode != 0 and "UNIMATRIX_USER" in r.stderr


def test_url_file_never_follows_a_planted_symlink_or_keeps_an_open_file(tmp_path):
    sys.path.insert(0, str(REPO))
    from harness.web import _write_private
    target = tmp_path / "victim.txt"
    target.write_text("keep me\n")
    link = tmp_path / "web-url"
    link.symlink_to(target)
    _write_private(link, "http://127.0.0.1:1/#t=synthetic\n")
    assert target.read_text() == "keep me\n"  # the link was replaced, its target untouched
    assert not link.is_symlink() and stat.S_IMODE(link.stat().st_mode) == 0o600
    old = tmp_path / "old-url"
    old.write_text("x")
    old.chmod(0o644)
    _write_private(old, "y")
    assert stat.S_IMODE(old.stat().st_mode) == 0o600 and old.read_text() == "y"
