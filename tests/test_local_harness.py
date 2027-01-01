"""Focused regressions for local harness dispatch/approval/cancellation:
MissionHub runner restart and external wait, drone approval spending,
agent cancellation while waiting, and gather live/approval projection.
All offline (fake brains/providers, loopback subprocesses only)."""
import json
import os
import select
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness.agent import AgentError, run_agent  # noqa: E402
from harness.gather import build_view  # noqa: E402
from harness.missions import MissionHub  # noqa: E402
from harness.sessions import SessionStore  # noqa: E402


# -- MissionHub: approve/start race ----------------------------------------

class _RaceBrain:
    def __init__(self):
        self.calls = []
        self.release = threading.Event()

    def _load_swarm(self, store, sid):
        return {"id": sid, "active": True, "halted": False}

    def queen_approve(self, store, sid, task_id, actor="op"):
        return 0, {"ok": True}

    def queen_park(self, store, sid, reason):
        return 0, {"ok": True}

    def queen_resume(self, store, sid, reset_failures):
        return 0, {"ok": True}

    def queen_stop(self, store, sid, reason="x", by="operator"):
        return 0, {"ok": True}

    def queen_run(self, store, sid, timeout=None, run_stop=None, on_event=None, layout=None):
        self.calls.append(1)
        if len(self.calls) == 1:
            self.release.wait(10)
        return 0, {"ok": True}


def test_approve_while_runner_winding_down_restarts_it(tmp_path):
    """Regression: approve landing while the old runner exits (already past
    its approval check) left the mission active with no runner and no
    parked marker, so it never dispatched again."""
    brain = _RaceBrain()
    hub = MissionHub(tmp_path, brain=brain)
    hub.start("m1")
    deadline = time.monotonic() + 5
    while not brain.calls and time.monotonic() < deadline:
        time.sleep(0.02)
    assert brain.calls == [1]
    code, _ = hub.approve("m1", "t0", "op")
    assert code == 0 and brain.calls == [1]
    brain.release.set()
    deadline = time.monotonic() + 5
    while len(brain.calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert brain.calls == [1, 1], "approved mission must be re-driven after the old runner exits"


def test_stop_suppresses_pending_restart(tmp_path):
    """A pending approval must not resurrect a mission the operator stopped."""
    brain = _RaceBrain()
    hub = MissionHub(tmp_path, brain=brain)
    hub.start("m1")
    deadline = time.monotonic() + 5
    while not brain.calls and time.monotonic() < deadline:
        time.sleep(0.02)
    hub.approve("m1", "t0", "op")  # schedules a restart
    hub.stop("m1", "operator stop")  # sets the runner stop event
    brain.release.set()
    deadline = time.monotonic() + 5
    while hub.is_running("m1") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not hub.is_running("m1") and brain.calls == [1]
    hub.shutdown()
    assert not hub.start("m1")["ok"]


def test_resume_before_stopped_runner_exits(tmp_path):
    brain = _RaceBrain()
    hub = MissionHub(tmp_path, brain=brain)
    hub.start("m1")
    hub.stop("m1")
    hub.resume("m1")
    brain.release.set()
    deadline = time.monotonic() + 5
    while hub.is_running("m1") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert brain.calls == [1, 1]


# -- MissionHub: wait on an externally driven mission -----------------------

class _ExternalBrain:
    def __init__(self):
        self.sw = {"id": "m1", "active": True, "halted": False,
                   "waves": [{"index": 1, "name": "w", "tasks": [
                       {"id": "t0", "role": "builder", "title": "x",
                        "status": "running", "ownerSession": "elsewhere"}]}]}

    def _load_swarm(self, store, sid):
        return self.sw

    def _swarm_summary(self, sw):
        return {"id": sw.get("id"), "state": "ACTIVE" if sw.get("active") else "HALTED"}

    def _usage_totals(self, sw):
        return {}

    def ungranted(self, sw):
        return []

    def _is_live_owner(self, t):
        return t.get("status") == "running"


def test_wait_polls_externally_driven_mission_until_settled(tmp_path):
    """Regression: with no local runner, wait() returned a still-running
    snapshot immediately instead of waiting for the driving interface."""
    brain = _ExternalBrain()
    hub = MissionHub(tmp_path, brain=brain)

    def settle_soon():
        time.sleep(0.6)
        brain.sw["waves"][0]["tasks"][0]["status"] = "done"

    threading.Thread(target=settle_soon, daemon=True).start()
    started = time.monotonic()
    view = hub.wait("m1", 10)
    assert time.monotonic() - started >= 0.5
    assert view["waves"][0]["tasks"][0]["status"] == "done"


# -- MissionHub: feed must not claim refused actions ------------------------

class _RefusingBrain:
    def queen_cancel(self, store, sid, task_id):
        return 3, {"ok": False, "refused": True, "reason": "already terminal"}

    def queen_reject(self, store, sid, task_id, reason="", actor="op"):
        return 3, {"ok": False, "refused": True, "reason": "not awaiting approval"}


def test_refused_cancel_and_reject_emit_no_feed_events(tmp_path):
    """Regression: cancel/reject emitted cancel/rejected feed events even
    when the store refused them (approve already stayed silent)."""
    hub = MissionHub(tmp_path, brain=_RefusingBrain())
    hub.cancel("m1", "t0")
    hub.reject("m1", "t0", "no", "op")
    assert list(hub._feed) == []


# -- Agent: cancellation while waiting for the turn lock --------------------

def test_cancel_while_waiting_for_turn_lock_appends_nothing(tmp_path):
    """Regression: a turn cancelled while queued on turn_lock still ran
    auto-compaction (mutating the session) before noticing the cancel."""
    store = SessionStore(tmp_path)
    for i in range(30):
        store.append("s1", {"type": "user", "content": f"q{i} " + "x" * 6000})
        store.append("s1", {"type": "assistant", "content": f"a{i} " + "y" * 6000})
    before = store.load("s1")
    cancel = threading.Event()
    outcome = {}

    class Provider:
        calls = 0

        def complete(self, messages, tools=None):
            Provider.calls += 1
            return {"content": "never"}

    lock_ctx = store.turn_lock("s1")
    lock_ctx.__enter__()
    try:
        def go():
            try:
                run_agent(store, "s1", "hi", Provider(), None,
                          log=lambda m: None, cancel_event=cancel)
            except Exception as exc:  # noqa: BLE001 - asserted below
                outcome["exc"] = exc

        th = threading.Thread(target=go)
        th.start()
        time.sleep(0.3)
        cancel.set()
    finally:
        lock_ctx.__exit__(None, None, None)
    th.join(timeout=10)
    assert not th.is_alive()
    assert isinstance(outcome.get("exc"), AgentError)
    assert Provider.calls == 0
    assert store.load("s1") == before


def test_cancel_during_recall_appends_no_user_event(tmp_path):
    """Regression: cancelling during recall still appended the user event,
    leaving a dangling turn the user never confirmed sending."""
    store = SessionStore(tmp_path)
    cancel = threading.Event()

    def recall_fn(budget=1500, held=None, objective=None):
        cancel.set()
        return "some recalled note"

    class Provider:
        calls = 0

        def complete(self, messages, tools=None):
            Provider.calls += 1
            return {"content": "never"}

    with pytest.raises(AgentError):
        run_agent(store, "s1", "hello", Provider(), None, log=lambda m: None,
                  cancel_event=cancel, recall_fn=recall_fn)
    assert Provider.calls == 0
    assert not any(e.get("type") == "user" for e in store.load("s1"))


# -- Drone: approval is spent only when the command actually runs ----------

class _DroneBrain:
    def __init__(self):
        self.consumed = []

    def sentinel_authorize_command(self, command):
        return ["remote git push"]

    def queen_consume_approval(self, store, swarm, reasons, task, command=None):
        self.consumed.append(task)
        return task

    def find_secrets(self, text):
        return []


def test_sandbox_refusal_does_not_spend_approval(tmp_path, monkeypatch):
    """Regression: authorize ran before sandbox.build, so a refused shell
    spent the human's single-use approval on a command that never ran."""
    from harness import drone, sandbox
    from harness.tools import ToolRegistry

    brain = _DroneBrain()
    ctx = drone.DroneContext(brain, tmp_path, "builder", tmp_path / "store",
                             "sw1", task="t0", sandbox_setting="auto")
    registry = ToolRegistry()
    drone.register_drone_tools(registry, ctx)
    monkeypatch.setattr(sandbox, "mode_for", lambda setting: ("sandbox", "bwrap"))

    def refuse(*args, **kwargs):
        raise sandbox.SandboxRefused("no backend for this workspace")

    monkeypatch.setattr(sandbox, "build", refuse)
    out = json.loads(registry.dispatch("run_command", {"command": "git push origin main"}))
    assert "shell is unavailable" in out["error"]
    assert brain.consumed == []
    assert ctx.approvals_spent == [] and ctx.blocked == []


def test_approval_is_spent_when_command_runs(tmp_path, monkeypatch):
    from harness import drone, sandbox
    from harness.tools import ToolRegistry

    brain = _DroneBrain()
    ctx = drone.DroneContext(brain, tmp_path, "builder", tmp_path / "store",
                             "sw1", task="t0", sandbox_setting="off")
    registry = ToolRegistry()
    drone.register_drone_tools(registry, ctx)
    monkeypatch.setattr(sandbox, "mode_for", lambda setting: ("off", None))
    monkeypatch.setattr(sandbox, "run_argv",
                        lambda *a, **k: (0, b"pushed", b""))
    out = json.loads(registry.dispatch("run_command", {"command": "git push origin main"}))
    assert out["exit"] == 0
    assert brain.consumed == ["t0"]


def test_a_command_the_gate_cannot_read_may_be_rewritten_twice_and_never_runs(tmp_path, monkeypatch):
    from harness import drone, sandbox
    from harness.memory import load_brain_module
    from harness.tools import ToolRegistry

    brain = load_brain_module()
    ctx = drone.DroneContext(brain, tmp_path, "auditor", None, None, sandbox_setting="off")
    registry = ToolRegistry()
    drone.register_drone_tools(registry, ctx)
    ran = []
    monkeypatch.setattr(sandbox, "mode_for", lambda setting: ("off", None))
    monkeypatch.setattr(sandbox, "run_argv", lambda argv, *a, **k: ran.append(argv[-1]) or (0, b"", b""))

    def run(command):
        return json.loads(registry.dispatch("run_command", {"command": command}))

    unread = "python3 -c 'print(\"`\" + open(\"a\").read())'"
    assert "not run: the gate cannot judge" in run(unread)["error"]
    assert "not run: the gate cannot judge" in run(unread)["error"]
    assert ctx.blocked == [] and not ctx.cancel.is_set()
    assert run("cat a")["exit"] == 0
    assert "BLOCKED pending human approval" in run(unread)["error"]  # running something else gives no new tries
    assert ctx.blocked == [brain.SENTINEL_LABEL_UNCLASSIFIABLE] and ctx.cancel.is_set()
    assert ran == ["cat a"]

    # a consequential command waits for a person at once, also when part of it is unreadable
    for command in ("git push origin main", "git push origin main; " + unread):
        other = drone.DroneContext(brain, tmp_path, "builder", None, None, sandbox_setting="off")
        fresh = ToolRegistry()
        drone.register_drone_tools(fresh, other)
        assert "BLOCKED pending human approval" in json.loads(fresh.dispatch("run_command", {"command": command}))["error"]
    assert ran == ["cat a"]


# -- Gather: rejected/terminal tasks are not shown as approval-blocked -----

def test_rejected_task_is_not_an_approval_blocker(tmp_path):
    """Regression: a rejected (failed, requiresApproval) task rendered as
    blocked-approval, so the Sentinel panel counted a gate that approving
    could never clear."""
    store = tmp_path / "index" / "swarms"
    store.mkdir(parents=True)
    state = {"id": "m1", "active": True, "currentWave": 1,
             "waves": [{"index": 1, "name": "w", "tasks": [
                 {"id": "rej", "role": "builder", "title": "Rejected",
                  "status": "failed", "requiresApproval": True,
                  "approved": False, "rejected": True,
                  "approvalReasons": ["remote git push"]},
                 {"id": "blk", "role": "builder", "title": "Blocked",
                  "status": "pending", "requiresApproval": True,
                  "approved": False,
                  "approvalReasons": ["remote git push"]},
                 {"id": "done", "role": "builder", "title": "Done",
                  "status": "done", "requiresApproval": True, "approved": True},
             ]}]}
    (store / "m1.json").write_text(json.dumps(state), encoding="utf-8")
    view = build_view(tmp_path)
    statuses = {t["name"]: t["status"] for t in view["lanes"]["build"]}
    assert statuses == {"rej": "failed", "blk": "blocked-approval", "done": "done"}
    assert [t["name"] for t in view["approval_blocked"]] == ["blk"]


# -- Gather pty: live mission updates and session-switch guard -------------

def _spawn_gather(root, env_extra=None):
    import fcntl
    import pty
    import struct

    master, slave = pty.openpty()
    winsize = struct.pack("HHHH", 24, 80, 0, 0)
    fcntl.ioctl(slave, termios.TIOCSWINSZ, winsize)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("BRAIN_", "UNIMATRIX_", "NO_COLOR"))}
    env["TERM"] = "xterm-256color"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_extra:
        env.update(env_extra)
    proc = subprocess.Popen(
        [sys.executable, "-m", "harness.cli", "gather", "--root", str(root)],
        stdin=slave, stdout=slave, stderr=subprocess.STDOUT,
        cwd=REPO, env=env, start_new_session=True)
    return proc, master, slave


def _drain(master, seconds):
    buf = b""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        ready, _, _ = select.select([master], [], [], 0.1)
        if ready:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
    return buf


def _expect(master, needle, timeout=8.0):
    buf = b""
    end = time.monotonic() + timeout
    while needle.encode() not in buf:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"{needle!r} not seen; tail={buf[-1500:]!r}")
        if select.select([master], [], [], remaining)[0]:
            buf += os.read(master, 65536)
    return buf


@pytest.mark.skipif(os.name != "posix", reason="pty tests are POSIX-only")
def test_gather_live_updates_mission_store_changes_without_keypress(tmp_path):
    """Regression: with a complete inotify watch the driver blocked in
    select forever, and the mission store (index/swarms) is not a watched
    directory, so autonomous dispatch changes stayed invisible."""
    store_dir = tmp_path / "index" / "swarms"
    store_dir.mkdir(parents=True)
    (tmp_path / "sessions").mkdir()
    mission = {"id": "m1", "active": True, "currentWave": 1, "goal": "ZZLIVEA1",
               "waves": [{"index": 1, "name": "w", "tasks": [
                   {"id": "t0", "role": "builder", "title": "work", "status": "running"}]}]}
    path = store_dir / "m1.json"
    path.write_text(json.dumps(mission), encoding="utf-8")
    proc, master, slave = _spawn_gather(tmp_path)
    try:
        _expect(master, "ZZLIVEA1")
        mission["goal"] = "ZZLIVEB2"
        tmp = store_dir / "m1.json.tmp"
        tmp.write_text(json.dumps(mission), encoding="utf-8")
        os.replace(tmp, path)
        _expect(master, "ZZLIVEB2", timeout=6)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        os.close(master)
        os.close(slave)


@pytest.mark.skipif(os.name != "posix", reason="pty tests are POSIX-only")
def test_gather_session_switch_blocked_while_turn_runs(tmp_path):
    """Regression: Tab-cycling into the sessions panel bypassed the ^S
    guard, switching the session mid-turn (and the guard notice was
    hidden behind the Transmitting status line)."""
    sitecustomize = tmp_path / "sitecustomize.py"
    sitecustomize.write_text(
        "import signal\n"
        "from harness.provider import Provider\n"
        "def offline(self, request, timeout):\n"
        "    if request['messages'][-1].get('content') == 'hold':\n"
        "        signal.pause()\n"
        "    return {'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}],\n"
        "            'model': 'served', 'context_window': 4096}\n"
        "Provider._default_transport = offline\n", encoding="utf-8")
    store = SessionStore(tmp_path)
    store.append("other", {"type": "user", "content": "earlier session"})
    env = {"PATH": os.environ["PATH"], "TERM": "xterm-256color", "NO_COLOR": "1",
           "PYTHONPATH": os.pathsep.join([str(tmp_path), str(REPO)]),
           "PYTHONDONTWRITEBYTECODE": "1", "UNIMATRIX_API_KEY": "offline-only",
           "UNIMATRIX_MODEL": "offline",
           "UNIMATRIX_BASE_URL": "https://127.0.0.1:1"}
    import fcntl
    import pty
    import struct

    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    proc = subprocess.Popen(
        [sys.executable, "bin/unimatrix", "chat", "--root", str(tmp_path),
         "--session", "demo", "--no-recall", "--reduced-motion"],
        cwd=REPO, env=env, stdin=slave, stdout=slave, stderr=slave,
        start_new_session=True)
    try:
        _expect(master, "Collective link ready")
        os.write(master, b"hold\r")
        _expect(master, "Transmitting")
        # Tab from chat cycles: None, gather, build, verify, graph,
        # collective, approvals, hub, sessions (9 presses to sessions).
        os.write(master, b"\t" * 9)
        _drain(master, 0.6)
        os.write(master, b"\r")  # attempt to switch to the catalogued session
        _expect(master, "Wait for the turn or cancel with ^X before switching")
        os.write(master, b"\x18")  # ^X cancel the held turn
        _expect(master, "Turn stopped")
        os.write(master, b"\x04")  # ^D quit
        assert proc.wait(timeout=5) == 0
        events = SessionStore(tmp_path).load("demo")
        assert [e["content"] for e in events if e.get("type") == "user"] == ["hold"]
        assert SessionStore(tmp_path).load("other") == [
            {"type": "user", "content": "earlier session"}]
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
        os.close(master)
        os.close(slave)
