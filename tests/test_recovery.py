"""Mission continuation after a crash, a graceful shutdown or a machine
restart. Synthetic drones (BORG_DRONE_CMD) and disposable stores only; the
"crash" is a real SIGKILL of a real runner process."""
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness.memory import load_brain_module  # noqa: E402

B = load_brain_module()

FAKE = textwrap.dedent('''
    import json, os, sys, time
    prompt, result, flag = sys.argv[1], sys.argv[2], sys.argv[3]
    open(os.path.join(os.path.dirname(flag), "drone-%d.pid" % os.getpid()), "w").write(str(os.getpid()))
    while os.path.exists(flag):
        time.sleep(0.1)
    json.dump({"summary": "ok", "executor": "fake", "usage": {"promptTokens": 1, "completionTokens": 1}}, open(result, "w"))
''')


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = tmp_path / "index" / "swarms"
    ws = tmp_path / "ws"
    ws.mkdir()
    fake = tmp_path / "drone.py"
    fake.write_text(FAKE)
    flag = tmp_path / "hold"
    monkeypatch.setenv("BORG_SWARM_DIR", str(store))
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {fake} {{prompt}} {{result}} {flag}")
    monkeypatch.setenv("BORG_HEARTBEAT_MS", "250")
    monkeypatch.setenv("BORG_TASK_TTL_MS", "60000")  # heartbeats look fresh: recovery must not rely on them
    return {"tmp": tmp_path, "store": store, "ws": ws, "flag": flag}


def deploy(env, n=2):
    plan = {"waves": [{"name": "W1", "tasks": [{"id": f"t{i}", "role": "gatherer", "title": f"task {i}"}
                                               for i in range(n)]}]}
    rc, out = B.queen_deploy(env["store"], "synthetic continuation", cwd=str(env["ws"]), plan=plan, new=True,
                             retries=0)
    assert rc == 0, out
    return out["id"]


def load(env, sid):
    return json.loads((env["store"] / f"{sid}.json").read_text())


def drone_pids(env):
    return [int(p.read_text()) for p in env["tmp"].glob("drone-*.pid")]


def alive(pid):
    try:
        st = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        return st != "Z"
    except OSError:
        return False


def wait_for(cond, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_crashed_runner_is_detected_orphans_are_ended_and_the_mission_finishes(env):
    sid = deploy(env)
    env["flag"].write_text("hold")
    runner = subprocess.Popen([sys.executable, "-c", (
        "import sys; sys.path.insert(0, %r); from harness.memory import load_brain_module as l; "
        "B = l(); B.queen_run(%r, %r)") % (str(REPO), str(env["store"]), sid)], env=os.environ.copy())
    assert wait_for(lambda: len(drone_pids(env)) == 2 and all(
        t.get("drone") for t in load(env, sid)["waves"][0]["tasks"]))
    orphans = drone_pids(env)
    runner.send_signal(signal.SIGKILL)  # the crash
    runner.wait()
    assert all(alive(p) for p in orphans)  # drones outlive their dead runner
    assert B.queen_recover(env["store"]) == [sid]
    assert not any(alive(p) for p in orphans), "recovery must end orphaned drones"
    sw = load(env, sid)
    assert [t["status"] for t in sw["waves"][0]["tasks"]] == ["pending", "pending"]
    assert "runner" not in sw and sw["parked"]
    env["flag"].unlink()
    for act in (B.queen_run, B.queen_dispatch):  # neither is a person's restart
        rc, out = act(env["store"], sid)
        assert rc == 3 and out["refused"] and "human act" in out["reason"]
    assert [t["status"] for t in load(env, sid)["waves"][0]["tasks"]] == ["pending", "pending"]
    rc, out = B.queen_run(env["store"], sid, restart=True)
    assert rc == 0, out
    sw = load(env, sid)
    assert [t["status"] for t in sw["waves"][0]["tasks"]] == ["done", "done"]
    assert sw["lastCheckpoint"].startswith("All waves complete; unverified: no independent review")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_signalled_command_line_runner_leaves_the_mission_for_a_person(env, sig):
    sid = deploy(env, n=1)
    env["flag"].write_text("hold")
    cli = [sys.executable, str(REPO / "brain" / "brain.py"), "swarm", "run", sid]
    runner = subprocess.Popen(cli, env=os.environ.copy(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert wait_for(lambda: len(drone_pids(env)) == 1)
    runner.send_signal(sig)
    runner.wait(timeout=20)
    assert load(env, sid)["parked"] and B.queen_recover(env["store"]) == [sid]
    env["flag"].unlink()
    assert subprocess.run(cli, env=os.environ.copy(), capture_output=True, timeout=20).returncode == 3
    assert load(env, sid)["waves"][0]["tasks"][0]["status"] == "pending"


def test_a_failed_run_is_an_interruption_and_a_finished_or_web_stopped_one_is_not(env, monkeypatch):
    sid = deploy(env, n=1)
    real = B._queen_run_loop
    monkeypatch.setattr(B, "_queen_run_loop", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        B.queen_run(env["store"], sid)
    assert load(env, sid)["parked"]
    monkeypatch.setattr(B, "_queen_run_loop", real)
    stopped = threading.Event()
    stopped.set()
    B.queen_run(env["store"], sid, run_stop=stopped, restart=True)
    assert "parked" not in load(env, sid)
    assert B.queen_run(env["store"], sid)[0] == 0
    assert "parked" not in load(env, sid)


def test_a_run_ended_by_shutdown_is_marked_even_when_the_store_was_locked(env, monkeypatch):
    sid = deploy(env, n=1)
    stop = threading.Event()
    stop.interrupted = True  # as MissionHub.shutdown
    stop.set()
    B.queen_run(env["store"], sid, run_stop=stop)
    assert load(env, sid)["parked"]

    real = B._queen_mark_runner
    monkeypatch.setattr(B, "_queen_mark_runner", lambda store, sid, running, *a, **k:
                        real(store, sid, running, *a, **k) if running else "the store is locked")
    B.queen_run(env["store"], sid, run_stop=stop, restart=True)
    monkeypatch.setattr(B, "_queen_mark_runner", real)
    assert "parked" not in load(env, sid)
    code, out = B.queen_run(env["store"], sid)
    assert code == 3 and "interrupted" in out["reason"]
    assert B.queen_run(env["store"], sid, restart=True)[0] == 0


def test_shutdown_marks_every_mission_before_it_stops_one(tmp_path):
    from harness.missions import MissionHub
    hub, log = MissionHub(tmp_path), []
    for sid in ("a", "b"):
        thread = types.SimpleNamespace(is_alive=lambda: True, join=lambda timeout: None)
        hub._runners[sid] = (thread, types.SimpleNamespace(set=lambda sid=sid: log.append(f"stop {sid}")))

    class Kernel:
        _QueenLockUnavailable = B._QueenLockUnavailable

        def queen_park(self, store, sid, reason):
            log.append(f"park {sid}")
            raise B._QueenLockUnavailable("held")
    hub.brain = Kernel()
    hub.shutdown()
    assert log == ["park a", "park b", "stop a", "stop b"]


@pytest.mark.parametrize("settings, starts", [
    (None, False), ({"autoResumeMissions": False}, False), ({"autoResumeMissions": "yes"}, False),
    ({"autoResumeMissions": True}, True), ({"autoResumeMissions": True, "requireApprovalBroker": True}, False)])
def test_graceful_shutdown_parks_and_the_next_interface_waits_for_a_person(env, tmp_path, settings, starts):
    from harness.missions import MissionHub
    root = tmp_path / "root"
    (root / "index").mkdir(parents=True)
    sid = deploy(env, n=1)
    env["flag"].write_text("hold")
    hub = MissionHub(root)
    hub.store = env["store"]
    hub.start(sid)
    assert wait_for(lambda: load(env, sid)["waves"][0]["tasks"][0]["status"] == "running")
    hub.shutdown()
    sw = load(env, sid)
    assert sw.get("parked") and not sw.get("stopRequested")
    assert sw["waves"][0]["tasks"][0]["status"] == "pending"
    env["flag"].unlink()
    hub2 = MissionHub(root)
    hub2.store = env["store"]
    if settings is not None:
        (env["store"].parent / "borg-settings.json").write_text(json.dumps(settings))
    done = lambda: load(env, sid)["waves"][0]["tasks"][0]["status"] == "done"  # noqa: E731
    assert hub2.recover() == [sid]
    if not starts:
        assert not hub2._runners and load(env, sid)["parked"]
        assert not hub2.start(sid)["ok"]  # the Queen's tools start missions like this
        clicked = hub2.start(sid, restart=True)
        if (settings or {}).get("requireApprovalBroker"):
            assert not clicked["ok"] and not hub2._runners  # a click carries no ticket
            return
        assert clicked["ok"]
    assert wait_for(done, 20)


@pytest.mark.parametrize("recovered", [False, True])
def test_a_dead_runner_holds_the_mission_until_a_person_resumes_it(env, recovered):
    """With or without `brain swarm recover` in between: recover alone used
    to clear the record, and a plain run then started drones."""
    sid = deploy(env, n=1)
    sw = load(env, sid)
    sw["runner"] = {"pid": 999999, "boot": "an-earlier-boot", "start": "1"}
    sw["waves"][0]["tasks"][0].update(status="running", ownerPid=999999, heartbeatAt=B._iso_now())
    (env["store"] / f"{sid}.json").write_text(json.dumps(sw))
    if recovered:
        assert B.queen_recover(env["store"]) == [sid] == B.queen_recover(env["store"])[:1]
    assert B._swarm_summary(load(env, sid))["interrupted"] is True
    assert B.queen_run(env["store"], sid)[0] == 3
    assert not drone_pids(env)
    assert B.queen_resume(env["store"], sid)[0] == 0
    assert B._swarm_summary(load(env, sid))["interrupted"] is False
    assert B.queen_run(env["store"], sid)[0] == 0
    assert load(env, sid)["waves"][0]["tasks"][0]["status"] == "done"


def test_a_mission_a_human_stopped_is_not_resumed(env):
    sid = deploy(env, n=1)
    sw = load(env, sid)
    sw["runner"] = {"pid": 999999, "boot": B._boot_id(), "start": "1"}
    (env["store"] / f"{sid}.json").write_text(json.dumps(sw))
    B.queen_stop(env["store"], sid, "human stop")
    assert B.queen_recover(env["store"]) == []


def test_a_runner_from_before_a_machine_restart_counts_as_dead(env):
    sid = deploy(env, n=1)
    sw = load(env, sid)
    # Our own pid, but recorded under another boot: the machine restarted.
    sw["runner"] = {"pid": os.getpid(), "boot": "an-earlier-boot", "start": B._proc_start(os.getpid())}
    (env["store"] / f"{sid}.json").write_text(json.dumps(sw))
    assert B.queen_recover(env["store"]) == [sid]


def test_a_live_runner_elsewhere_is_left_alone(env):
    sid = deploy(env, n=1)
    sw = load(env, sid)
    sw["runner"] = B._process_identity(os.getpid())  # alive, same boot
    (env["store"] / f"{sid}.json").write_text(json.dumps(sw))
    assert B.queen_recover(env["store"]) == []
