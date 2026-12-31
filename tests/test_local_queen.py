"""Local regression tests for Queen state transitions and accounting:
cancel (pending / stale-running), stale resets on dispatch/resume,
recovery persistence, the review-reserve slot in the run loop, drone
start failures, and global daily-limit accounting. Synthetic drones
(BORG_DRONE_CMD) and disposable stores only."""
import json
import subprocess
import sys
import textwrap
import time

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
from harness.memory import load_brain_module  # noqa: E402

B = load_brain_module()

PLAN1 = {"waves": [{"name": "W1", "tasks": [{"id": "t0", "role": "gatherer", "title": "x"}]}]}

FAKE_OK = textwrap.dedent('''
    import json, sys
    json.dump({"summary": "ok", "executor": "fake",
               "usage": {"promptTokens": 10, "completionTokens": 5, "costUsd": 0.001}},
              open(sys.argv[2], "w"))
''')


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = tmp_path / "index" / "swarms"
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    store.mkdir(parents=True)
    monkeypatch.setenv("BORG_SWARM_DIR", str(store))
    fake = tmp_path / "drone.py"
    fake.write_text(FAKE_OK)
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {fake} {{prompt}} {{result}}")
    return {"tmp": tmp_path, "store": store, "ws": ws, "fake": fake}


def deploy(env, plan=PLAN1, **kw):
    kw.setdefault("retries", 0)
    rc, out = B.queen_deploy(env["store"], "synthetic", cwd=str(env["ws"]), plan=plan, new=True, **kw)
    assert rc == 0, out
    return out["id"]


def load(env, sid):
    return json.loads((env["store"] / f"{sid}.json").read_text())


def task_of(sw, tid="t0"):
    return next(t for w in sw["waves"] for t in w["tasks"] if t["id"] == tid)


def edit(env, sid, fn):
    p = env["store"] / f"{sid}.json"
    sw = json.loads(p.read_text())
    fn(sw)
    p.write_text(json.dumps(sw))


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def stale_running(sw, tid="t0", pid=None):
    t = task_of(sw, tid)
    t.update(status="running", ownerPid=pid if pid is not None else dead_pid(),
             ownerSession="brain-queen", heartbeatAt="2000-01-01T00:00:00+00:00",
             startedAt="2000-01-01T00:00:00+00:00", attempts=1)
    sw["dispatchesUsed"] = int(sw.get("dispatchesUsed") or 0) + 1


# --- cancel ------------------------------------------------------------------

def test_cancel_pending_task_holds_it_until_resume(env):
    sid = deploy(env)
    rc, out = B.queen_cancel(env["store"], sid, "t0")
    assert rc == 0, out
    t = task_of(load(env, sid))
    assert t["status"] == "pending" and t.get("held") is True and t["outcome"] == "cancelled"
    rc, _ = B.queen_run(env["store"], sid)
    sw = load(env, sid)
    assert task_of(sw)["status"] == "pending" and sw["dispatchesUsed"] == 0
    B.queen_resume(env["store"], sid)
    assert "held" not in task_of(load(env, sid))
    B.queen_run(env["store"], sid)
    assert task_of(load(env, sid))["status"] == "done"


def test_cancel_stale_running_task_reaps_ledgers_and_holds(env):
    sid = deploy(env)
    victim = subprocess.Popen(["sleep", "30"])
    try:
        def crash(sw):
            stale_running(sw)
            task_of(sw)["drone"] = B._process_identity(victim.pid)
        edit(env, sid, crash)
        rc, out = B.queen_cancel(env["store"], sid, "t0")
        assert rc == 0, out
        t = task_of(load(env, sid))
        assert t["status"] == "pending" and t.get("held") is True and "drone" not in t
        # The orphaned drone must not keep running unsupervised.
        for _ in range(50):
            if victim.poll() is not None:
                break
            time.sleep(0.05)
        assert victim.poll() is not None
        g = B.global_usage(env["store"])
        assert g["dispatches"] == 1 and g["unreported"] == 1
        # Held: a run does not re-dispatch it despite the freed slot.
        B.queen_run(env["store"], sid)
        assert task_of(load(env, sid))["status"] == "pending"
    finally:
        if victim.poll() is None:
            victim.kill()
            victim.wait()


# --- stale resets outside recovery still ledger the lost dispatch ------------

def test_stale_task_reset_by_resume_is_ledgered(env):
    sid = deploy(env)
    edit(env, sid, lambda sw: stale_running(sw))
    rc, _ = B.queen_resume(env["store"], sid)
    assert rc == 0
    t = task_of(load(env, sid))
    assert t["status"] == "pending" and "ownerPid" not in t
    g = B.global_usage(env["store"])
    assert g["dispatches"] == 1 and g["unreported"] == 1


def test_stale_task_reset_by_dispatch_is_ledgered(env):
    sid = deploy(env)
    edit(env, sid, lambda sw: stale_running(sw))
    rc, out = B.queen_dispatch(env["store"], sid, "scout", "redo the work")
    assert rc == 0, out
    sw = load(env, sid)
    t = task_of(sw)
    assert t["status"] == "done" and t["attempts"] == 2 and sw["dispatchesUsed"] == 2
    # One lost dispatch (unreported) plus the dispatch that just ran.
    g = B.global_usage(env["store"])
    assert g["dispatches"] == 2 and g["unreported"] == 1 and g["reported"] == 1


@pytest.mark.parametrize("drive", ["dispatch", "run"])
def test_repeat_approval_gate_counts_lost_drone_once(env, drive):
    sid = deploy(env)

    def crash(sw):
        stale_running(sw)
        task_of(sw).update(requiresApproval=True, approved=False)

    edit(env, sid, crash)
    for _ in range(2):
        if drive == "dispatch":
            rc, out = B.queen_dispatch(env["store"], sid, "scout", "retry")
            assert rc == 3 and "approval" in out["reason"]
        else:
            B.queen_run(env["store"], sid)
        task = task_of(load(env, sid))
        assert task["status"] == "pending" and "ownerPid" not in task
        usage = B.global_usage(env["store"])
        assert usage["dispatches"] == usage["unreported"] == 1


# --- restart / recovery --------------------------------------------------------

def test_recover_with_a_live_task_persists_the_stale_reset(env):
    plan = {"waves": [{"name": "W1", "tasks": [
        {"id": "t0", "role": "gatherer", "title": "lost"},
        {"id": "t1", "role": "gatherer", "title": "live"}]}]}
    sid = deploy(env, plan)
    dead = dead_pid()
    live = subprocess.Popen(["sleep", "30"])
    try:
        def crash(sw):
            sw["runner"] = {"pid": dead, "boot": B._boot_id(), "start": "1"}
            t0 = task_of(sw, "t0")
            t0.update(status="running", ownerPid=dead, heartbeatAt=B._iso_now(), attempts=1)
            t1 = task_of(sw, "t1")
            t1.update(status="running", ownerPid=live.pid, heartbeatAt=B._iso_now(), attempts=1)
            sw["dispatchesUsed"] = 2
        edit(env, sid, crash)
        assert B.queen_recover(env["store"]) == []  # t1 still live elsewhere
        t0 = task_of(load(env, sid), "t0")
        assert t0["status"] == "pending"
        assert B.global_usage(env["store"])["dispatches"] == 1
        # A second recovery pass must not ledger the same lost drone again.
        assert B.queen_recover(env["store"]) == []
        assert B.global_usage(env["store"])["dispatches"] == 1
    finally:
        live.kill()
        live.wait()


# --- run loop: the reserved review slot is reachable ---------------------------

def test_run_loop_reserve_slot_goes_to_the_reviewer(env):
    plan = {"waves": [{"name": "W1", "tasks": [
        {"id": "b1", "role": "builder", "title": "build one"},
        {"id": "b2", "role": "builder", "title": "build two"},
        {"id": "a1", "role": "auditor", "title": "audit the build"}]}]}
    sid = deploy(env, plan, budget=2, reserve=1, concurrency=1)
    rc, out = B.queen_run(env["store"], sid)
    sw = load(env, sid)
    assert task_of(sw, "b1")["status"] == "done", out
    # Budget 2, reserve 1: after b1 only the reviewer may spend the last slot,
    # even though b2 precedes it in the wave.
    assert task_of(sw, "a1")["status"] == "done"
    assert task_of(sw, "b2")["status"] == "pending"
    assert sw["dispatchesUsed"] == 2


# --- accounting: start failures and global limits --------------------------------

def test_drone_start_failure_is_ledgered(env):
    sid = deploy(env)
    import shutil
    shutil.rmtree(env["ws"])  # the drone subprocess cannot start in a gone cwd
    rc, out = B.queen_dispatch(env["store"], sid, "scout", "work")
    assert rc == 4, out
    sw = load(env, sid)
    assert task_of(sw)["status"] == "failed" and sw["dispatchesUsed"] == 1
    g = B.global_usage(env["store"])
    assert g["dispatches"] == 1 and g["unreported"] == 1


def test_global_limit_already_reached_reports_the_limit(env, monkeypatch):
    ledger = env["store"] / "usage-ledger.jsonl"
    ledger.write_text(json.dumps(
        {"at": B._iso_now(), "reported": True, "promptTokens": 70,
         "completionTokens": 30, "costUsd": 2.5}) + "\n")
    (env["store"].parent / "borg-settings.json").write_text(
        json.dumps({"globalMaxCostUsdPerDay": 2.0}))
    monkeypatch.setattr(B, "_executor_is_metered", lambda sw, store: False)
    sw = load(env, deploy(env))
    why = B._global_refusal(sw, env["store"]) or ""
    assert "Daily spending limit reached" in why
