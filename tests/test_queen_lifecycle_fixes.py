"""Regression tests for the Queen mission lifecycle findings of the independent
audit (Q-1, A-1, A-2, A-4, A-6, A-7, A-9; Claude mode D-1 to D-3).
Synthetic drones, stand-in programs and a temporary store: a SIMULATION, no
model, no network."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from harness.missions import MissionHub, register_mission_tools  # noqa: E402
from harness.tools import ToolRegistry  # noqa: E402


def _alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def _wait_for(cond, seconds=15.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    for k in ("UNIMATRIX_VAULT", "UNIMATRIX_DB", "COLLECTIVE_ROOT", "COLLECTIVE_VAULT", "COLLECTIVE_DB", "BORG_SWARM_DIR",
              "BORG_DRONE", "UNIMATRIX_OFFLINE"):
        monkeypatch.delenv(k, raising=False)
    root, work = tmp_path / "root", tmp_path / "work"
    (root / "index").mkdir(parents=True)
    work.mkdir()
    monkeypatch.setenv("UNIMATRIX_ROOT", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("BORG_HEARTBEAT_MS", "200")
    drone = root / "drone.py"
    drone.write_text("import json, sys\n"
                     "json.dump({'summary': 'done\\nOUTCOME: ANSWERED'}, open(sys.argv[1], 'w'))\n")
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {drone} {{result}}")
    return MissionHub(root, workspace=work)


def _load(hub, sid):
    return json.loads((hub.store / f"{sid}.json").read_text())


def _tasks(sw):
    return [t for w in sw["waves"] for t in w["tasks"]]


# -- Q-1: the whole process group is the drone ---------------------------------

def test_no_drone_survives_a_stop_when_a_shell_stays_between(hub, monkeypatch, tmp_path):
    """`cmd || exit $?` keeps a shell between the Queen and the drone under
    any sh, as dash does for every template. The drone ignores SIGTERM: the
    stop must end it all the same (SIGKILL to the group after the grace)."""
    script = tmp_path / "stubborn.py"
    pidfile = tmp_path / "drone.pid"
    script.write_text("import os, signal, sys, time\n"
                      "signal.signal(signal.SIGTERM, lambda *_: None)\n"
                      "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
                      "while True: time.sleep(0.1)\n")
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {script} {pidfile} || exit $?")
    code, out = hub.deploy("g", [{"tasks": [{"id": "b1", "role": "builder", "title": "change"}]}])
    assert code == 0, out
    sid = out["id"]
    hub.start(sid)
    assert _wait_for(lambda: pidfile.exists() and pidfile.read_text().strip())
    pid = int(pidfile.read_text())
    try:
        hub.stop(sid, "the human said stop")
        assert _wait_for(lambda: not _alive(pid), 12), "the drone outlived the stop"
        hub.wait(sid, 10)
        task = _tasks(_load(hub, sid))[0]
        assert task["status"] == "pending"  # checkpointed by the stop, not failed
    finally:
        if _alive(pid):
            os.kill(pid, signal.SIGKILL)


def test_the_drone_exit_status_is_reported_through_a_shell(hub, monkeypatch, tmp_path):
    """A limit the drone reports (exit 76 with haltKind) after a stop is seen
    as such whichever shell runs the template, not as the shell's signal."""
    script = tmp_path / "limit.py"
    started = tmp_path / "started"
    script.write_text("import json, os, signal, sys, time\n"
                      "signal.signal(signal.SIGTERM, lambda *_: None)\n"
                      "open(sys.argv[2], 'w').close(); time.sleep(1.5)\n"
                      "json.dump({'haltKind': 'tokens', 'summary': 'token limit'}, open(sys.argv[1], 'w'))\n"
                      "sys.exit(76)\n")
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {script} {{result}} {started} || exit $?")
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    plan = [{"tasks": [{"id": "b1", "role": "builder", "title": "fix it"}]}]
    sid = json.loads(reg.dispatch("mission_deploy", {"goal": "fix", "waves": plan}))["mission"]
    assert _wait_for(started.exists)
    json.loads(reg.dispatch("mission_stop", {"mission_id": sid}))
    sw = _load(hub, sid)
    assert "stoppedBy" not in sw  # a limit was reached as well: not hers to clear
    assert "operator must resume" in json.loads(reg.dispatch("mission_deploy", {"goal": "again", "waves": plan}))["error"]
