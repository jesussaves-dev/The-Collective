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


# -- A-1: a Queen redeploy displaces no mission at work, unaudited or a person's --

HELD = ("import json, os, sys, time\n"
        "flag, cwd = sys.argv[2], sys.argv[3]\n"
        "while os.path.exists(flag): time.sleep(0.05)\n"
        "open(os.path.join(cwd, 'edits.log'), 'a').write('edit\\n')\n"
        "json.dump({'summary': 'done\\nOUTCOME: ANSWERED'}, open(sys.argv[1], 'w'))\n")


@pytest.fixture
def held(hub, monkeypatch, tmp_path):
    script, flag = tmp_path / "held.py", tmp_path / "hold"
    script.write_text(HELD)
    flag.write_text("1")
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {script} {{result}} {flag} {{cwd}}")
    yield flag
    if flag.exists():
        flag.unlink()


BUILD = [{"tasks": [{"id": "b1", "role": "builder", "title": "change foo.py"}]}]
LOOK = [{"tasks": [{"id": "g1", "role": "gatherer", "title": "read README"}]}]


def _running(hub, sid):
    return lambda: any(t.get("status") == "running" for t in _tasks(_load(hub, sid)))


def test_the_queen_does_not_displace_her_mission_while_its_drones_work(hub, held):
    code, out = hub.deploy("M1", BUILD, origin="queen")
    assert code == 0, out
    m1 = out["id"]
    hub.start(m1)
    assert _wait_for(_running(hub, m1))
    code, out2 = hub.deploy("M2", BUILD, origin="queen")
    assert code == 2 and "still at work" in out2["reason"]
    assert _load(hub, m1)["active"] is True
    held.unlink()
    hub.wait(m1, 30)


def test_the_queen_does_not_displace_a_change_no_auditor_has_reviewed(hub):
    code, out = hub.deploy("M1", BUILD, origin="queen")
    m1 = out["id"]
    hub.brain.queen_dispatch(hub.store, m1, agent="builder")  # wave 1 only: the builder is done
    sw = _load(hub, m1)
    assert [(t["role"], t["status"]) for t in _tasks(sw)] == [("builder", "done"), ("auditor", "pending")]
    code, out2 = hub.deploy("M2", LOOK, origin="queen")
    assert code == 2 and "b1" in out2["reason"] and "unreviewed" in out2["reason"]
    assert _load(hub, m1)["active"] is True
    # Nor after she stopped it herself, to "correct" it.
    hub.stop(m1, "correcting the plan", by="queen")
    code, out3 = hub.deploy("M3", LOOK, origin="queen")
    assert code == 2 and "unreviewed" in out3["reason"]
    # Once its auditor has run, the finished mission holds nothing.
    hub.resume(m1, start=False)
    hub.brain.queen_run(hub.store, m1)
    assert _tasks(_load(hub, m1))[-1]["status"] == "done"
    assert hub.deploy("M4", LOOK, origin="queen")[0] == 0


def test_the_queen_does_not_displace_a_mission_a_person_deployed(hub, held):
    code, out = hub.deploy("person's mission", BUILD, origin="unimatrix")
    m1 = out["id"]
    code, out2 = hub.deploy("queen's plan", LOOK, origin="queen")
    assert code == 2 and "deployed by a person" in out2["reason"]
    sw = _load(hub, m1)
    assert sw["active"] is True and "Superseded" not in str(sw.get("lastCheckpoint"))


def test_a_person_who_supersedes_a_mission_at_work_stops_its_drones(hub, held):
    code, out = hub.deploy("first", BUILD, origin="unimatrix")
    m1 = out["id"]
    hub.start(m1)
    assert _wait_for(_running(hub, m1))
    code, out2 = hub.deploy("second", LOOK, origin="unimatrix")  # a person: new=True supersedes
    assert code == 0
    sw = _load(hub, m1)
    assert sw["active"] is False and sw.get("stopRequested") is True
    assert _wait_for(lambda: not _running(hub, m1)(), 15)
    assert not (hub.workspace / "edits.log").exists()  # the superseded builder was ended, not left to edit


# -- A-2: one workspace, whatever its spelling ---------------------------------

@pytest.mark.parametrize("spelling", ["slash", "link", "dotdot"])
def test_a_human_stop_holds_the_queen_under_any_spelling_of_the_workspace(hub, tmp_path, spelling):
    ws = hub.workspace
    os.symlink(ws, tmp_path / "link")
    cwd = {"slash": f"{ws}/", "link": str(tmp_path / "link"), "dotdot": str(ws / ".." / ws.name)}[spelling]
    code, out = hub.brain.queen_deploy(hub.store, "human mission", cwd=cwd, new=True, plan={"waves": LOOK})
    assert code == 0, out
    hub.brain.queen_stop(hub.store, out["id"], "stopped by operator")
    assert "operator must resume" in (hub.brain.queen_hold(hub.store, str(ws))[0] or "")
    code, out2 = hub.deploy("queen work", BUILD, origin="queen")
    assert code == 2 and "operator must resume" in out2["reason"]


def test_an_older_record_in_another_spelling_holds_too(hub, tmp_path):
    code, out = hub.brain.queen_deploy(hub.store, "human mission", cwd=str(hub.workspace), new=True, plan={"waves": LOOK})
    hub.brain.queen_stop(hub.store, out["id"], "stopped by operator")
    path = hub.store / f"{out['id']}.json"
    sw = json.loads(path.read_text())
    sw["cwd"] = f"{hub.workspace}/"  # as a record written before cwd was normalised
    path.write_text(json.dumps(sw))
    assert hub.deploy("queen work", BUILD, origin="queen")[0] == 2


# -- A-4: resuming is a human act, as approving is -----------------------------

def _brain_cli(hub, args, tty=False):
    env = {k: v for k, v in os.environ.items() if k != "BORG_DRONE"}
    env["BORG_SWARM_DIR"] = str(hub.store)
    argv = [sys.executable, str(REPO / "brain" / "brain.py"), "swarm", *args]
    if not tty:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env).returncode
    import pty
    master, slave = pty.openpty()
    try:
        return subprocess.run(argv, stdin=slave, stdout=slave, stderr=slave, env=env, timeout=60).returncode
    finally:
        os.close(slave)
        os.close(master)


@pytest.mark.parametrize("extra", [[], ["--reset-failures"]])
def test_a_program_without_a_terminal_cannot_lift_a_human_stop(hub, extra):
    code, out = hub.brain.queen_deploy(hub.store, "g", cwd=str(hub.workspace), new=True, plan={"waves": LOOK})
    sid = out["id"]
    hub.brain.queen_stop(hub.store, sid, "stopped by operator")
    assert _brain_cli(hub, ["resume", sid, *extra]) == 3
    sw = _load(hub, sid)
    assert sw.get("stopRequested") is True and sw["active"] is False
    assert "operator must resume" in hub.brain.queen_hold(hub.store, str(hub.workspace))[0]


def test_a_program_without_a_terminal_cannot_run_recovered_missions(hub):
    code, out = hub.brain.queen_deploy(hub.store, "g", cwd=str(hub.workspace), new=True, plan={"waves": LOOK})
    sid = out["id"]
    hub.brain.queen_park(hub.store, sid, "interface shut down")
    assert _brain_cli(hub, ["recover", "--run"]) == 3
    assert [t["status"] for t in _tasks(_load(hub, sid))] == ["pending"]  # no drone was started
    assert _brain_cli(hub, ["recover"]) == 0  # listing them needs no terminal


def test_a_person_at_a_terminal_still_resumes(hub):
    code, out = hub.brain.queen_deploy(hub.store, "g", cwd=str(hub.workspace), new=True, plan={"waves": LOOK})
    sid = out["id"]
    hub.brain.queen_stop(hub.store, sid, "stopped by operator")
    assert _brain_cli(hub, ["resume", sid], tty=True) == 0
    assert _load(hub, sid)["active"] is True


# -- A-6: what the reservation assumed is what the provider is told ----------

class _Provider:
    model, timeout, deadline, base_url = "synthetic/dear", 30.0, 60.0, "http://127.0.0.1:9/v1"

    def __init__(self, usage):
        self.usage, self.kwargs = usage, []

    def complete(self, messages, tools=None, **kw):
        self.kwargs.append(kw)
        return {"choices": [{"message": {"content": "x"}}], "usage": dict(self.usage)}


def _bound(hub, settings):
    (hub.store.parent / "borg-settings.json").write_text(json.dumps(settings))
    code, out = hub.brain.queen_deploy(hub.store, "g", cwd=str(hub.workspace), new=True, plan={"waves": LOOK})
    sid = out["id"]
    with hub.brain._SwarmLock(hub.store):
        sw = hub.brain._load_swarm(hub.store, sid)
        task = sw["waves"][0]["tasks"][0]
        hub.brain._queen_bind_task(sw, task, "x", hub.store)
        hub.brain._save_swarm(hub.store, sw)
    return sid


def _ledger(hub):
    return [json.loads(x) for x in (hub.store / "usage-ledger.jsonl").read_text().splitlines()]


def test_a_spending_limit_alone_caps_the_answer_at_the_reserved_size(hub):
    from harness.metering import MeteredProvider
    sid = _bound(hub, {"globalMaxCostUsdPerDay": 0.10, "allowUnmeteredDrones": False,
                       "tokenPrices": {"synthetic/dear": {"input": 1.0, "output": 10.0}}})
    fake = _Provider({"prompt_tokens": 100, "completion_tokens": 50})
    MeteredProvider(fake, hub.brain, hub.store, sid, "g1", attempt=1, label="synthetic/dear").complete(
        [{"role": "user", "content": "hello"}])
    reserve = next(r for r in _ledger(hub) if r.get("kind") == "reserve")
    assert fake.kwargs[0].get("max_tokens"), "the provider was not told the output size the cost check assumed"
    assert fake.kwargs[0]["max_tokens"] <= reserve["reservedTokens"]


def test_negative_usage_keeps_the_reservation_at_its_worst_case(hub):
    from harness.metering import MeteredProvider
    sid = _bound(hub, {"globalMaxTokensPerDay": 40000})
    mp = MeteredProvider(_Provider({"prompt_tokens": -1, "completion_tokens": -1}), hub.brain, hub.store, sid, "g1",
                         attempt=1, label="m")
    refused = None
    for n in range(1, 30):
        try:
            mp.complete([{"role": "user", "content": "y" * 30000}])  # about 10k prompt tokens each
        except Exception as exc:  # BudgetRefused
            refused = n
            break
    assert refused is not None and refused <= 4, "negative usage let the daily token limit be passed"
    assert not [r for r in _ledger(hub) if r.get("kind") == "call"]  # no call was closed as 0 tokens


def test_a_negative_figure_does_not_close_a_reserve(hub):
    sid = _bound(hub, {"globalMaxTokensPerDay": 40000})
    grant = hub.brain.queen_meter_reserve(hub.store, sid, "g1", 1, 1000, 1000)
    assert grant["ok"]
    hub.brain.queen_meter_commit(hub.store, sid, "g1", grant["id"], -5, float("nan"))
    assert not [r for r in _ledger(hub) if r.get("kind") == "call"]
    assert grant["id"] in hub.brain._ledger_scan(hub.store)["open"]


# -- A-7: the Queen's mission tools see her own workspace only ------------------

def test_the_queen_neither_reads_nor_stops_another_projects_mission(hub, tmp_path):
    other = tmp_path / "projectB"
    other.mkdir()
    code, out = hub.brain.queen_deploy(hub.store, "project B secret roadmap", cwd=str(other), new=True,
                                       plan={"waves": LOOK})
    sid = out["id"]
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    for name, args in (("mission_status", {"mission_id": sid}), ("mission_wait", {"mission_id": sid, "seconds": 1}),
                       ("inspect_mission", {"mission_id": sid}), ("mission_stop", {"mission_id": sid})):
        said = reg.dispatch(name, args)
        assert "roadmap" not in said and "no such mission" in said, name
    assert "roadmap" not in reg.dispatch("mission_status", {})
    sw = _load(hub, sid)
    assert sw["active"] is True and not sw.get("stopRequested")
    # Her own missions, under any spelling of her workspace, stay hers.
    code, mine = hub.brain.queen_deploy(hub.store, "here", cwd=f"{hub.workspace}/", new=True, plan={"waves": LOOK})
    assert mine["id"] in reg.dispatch("mission_status", {})
    assert "here" in reg.dispatch("mission_status", {"mission_id": mine["id"]})


# -- Claude mode (stand-in `claude` program of tests/test_claude_mode.py) ------

import test_claude_mode as tcm  # noqa: E402  (as a module: its tests are not collected here)
from harness import claude_mode  # noqa: E402


@pytest.fixture
def cenv(tmp_path, monkeypatch):
    for k in ("UNIMATRIX_VAULT", "UNIMATRIX_DB", "COLLECTIVE_ROOT", "COLLECTIVE_VAULT", "COLLECTIVE_DB",
              "BORG_DRONE_CMD", "BORG_SWARM_DIR", "BORG_DRONE", "UNIMATRIX_OFFLINE", "UNIMATRIX_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    e = tcm.Env(tmp_path)
    monkeypatch.setenv("PATH", f"{e.bin}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("UNIMATRIX_ROOT", str(e.root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("UNIMATRIX_API_KEY", tcm.SECRET)
    monkeypatch.setenv("UNIMATRIX_MODEL", "synthetic/queen")
    monkeypatch.setenv("UNIMATRIX_DRONE_EXECUTOR", "unimatrix")
    return e


def _work(cenv, sid, task="b1"):
    from harness.drone import DroneContext
    ctx = DroneContext(cenv.hub.brain, cenv.work, "builder", cenv.hub.store, sid, task=task)
    return claude_mode.work(cenv.hub.brain, ctx, "WRITE the greeting", seconds=60, label="drone")


def _edit(cenv, sid, **fields):
    path = cenv.hub.store / f"{sid}.json"
    sw = json.loads(path.read_text())
    sw.update(fields)
    path.write_text(json.dumps(sw))


# D-1: a rehearsal sends nothing off the machine, Claude included.

@pytest.mark.parametrize("how", ["UNIMATRIX_OFFLINE", "loopback base URL"])
def test_a_rehearsal_never_starts_claude(cenv, monkeypatch, how):
    cenv.on()
    cenv.act(output=tcm.PLAN, write={"by-claude.txt": "x"})
    if how == "UNIMATRIX_OFFLINE":
        monkeypatch.setenv("UNIMATRIX_OFFLINE", "1")
    else:
        monkeypatch.setenv("UNIMATRIX_BASE_URL", "http://127.0.0.1:9/v1")
    said = json.loads(tcm._call(cenv.tools(), "claude_plan", task="greeting"))
    assert "rehearsal" in said.get("error", "")
    assert "rehearsal" in cenv.run()[0]
    code, out = cenv.hub.brain.queen_deploy(cenv.hub.store, "g", cwd=str(cenv.work), plan={"waves": tcm.PLAN["waves"]},
                                            origin="queen", executor="unimatrix", session="s1")
    assert code == 2 and "rehearsal" in out["reason"]
    assert cenv.calls() == [] and cenv.hub.list() == []


def test_a_rehearsal_mission_does_not_start_claude_in_its_drone(cenv):
    cenv.on()
    code, out = cenv.hub.deploy("g", tcm.PLAN["waves"], origin="queen")
    assert code == 0, out
    _edit(cenv, out["id"], rehearsal=True)  # as a mission of a rehearsal resumed elsewhere
    prompt, line = _work(cenv, out["id"])
    assert "rehearsal" in line and cenv.calls() == []


# D-2: Claude mode for one conversation is for that conversation's missions only.

def test_claude_for_one_conversation_is_not_for_missions_from_elsewhere(cenv):
    cenv.on("s1")
    for origin, session in (("brain-cli", None), ("unimatrix", None), ("queen", "s2")):
        code, out = cenv.hub.deploy("g", tcm.PLAN["waves"], origin=origin, session=session)
        assert code == 2 and "one conversation" in out["reason"], (origin, session)
    code, out = cenv.hub.deploy("g", tcm.PLAN["waves"], origin="queen", session="s1")
    assert code == 0 and _load(cenv.hub, out["id"])["claudeSession"] == "s1"
    # The person moves Claude mode to another conversation: this mission's drone no longer gets it.
    cenv.hub.brain.claude_set(cenv.hub.store, True, "s2")
    _prompt, line = _work(cenv, out["id"])
    assert "another conversation" in line and cenv.calls() == []
    # Nor does a mission recorded without a conversation.
    _edit(cenv, out["id"], claudeSession=None)
    assert "another conversation" in _work(cenv, out["id"])[1] and cenv.calls() == []


def test_claude_mode_for_all_conversations_still_works_in_a_drone(cenv):
    cenv.on()
    code, out = cenv.hub.deploy("g", tcm.PLAN["waves"], origin="brain-cli")
    assert code == 0, out
    cenv.act(write={"by-claude.txt": "x"})
    _prompt, line = _work(cenv, out["id"])
    assert line.startswith("First written by Claude") and len(cenv.calls()) == 1


# D-3: what Claude could reach beyond its deny rules.

def test_closed_paths_outside_the_workspace_get_deny_rules(cenv, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    rules = claude_mode._deny([outside, cenv.hub.store], cenv.work)
    for p in (outside, cenv.hub.store, tmp_path / "cfg" / "unimatrix", Path.home() / ".omp"):
        real = p.resolve()
        assert f"Read(/{real}/**)" in rules and f"Edit(/{real}/**)" in rules, p
    assert {"Read(**/.claude/**)", "Edit(**/.claude/**)", "Read(**/.mcp.json)", "Edit(**/.mcp.json)"} <= set(rules)
    assert not any(str(cenv.work.resolve()) + ")" in r for r in rules)  # the workspace itself stays open
    # A closed directory that holds the workspace would close everything: it is left to the sandbox.
    assert not any(f"/{tmp_path.resolve()})" in r for r in claude_mode._deny([tmp_path], cenv.work))


@pytest.mark.parametrize("plant", ["link out", "nested link out", ".claude", "nested .claude"])
def test_claude_is_not_started_in_a_workspace_a_drone_could_have_rigged(cenv, tmp_path, plant):
    secret = tmp_path / "cfg" / "unimatrix" / "web-url"
    secret.parent.mkdir(parents=True)
    secret.write_text("token")
    (cenv.work / "pkg").mkdir()
    os.symlink(cenv.work / "pkg", cenv.work / "inside-link")  # a link that stays inside is fine
    if plant == "link out":
        os.symlink(secret, cenv.work / "NOTES.md")
    elif plant == "nested link out":
        os.symlink(secret.parent, cenv.work / "pkg" / "docs")
    else:
        where = cenv.work / ("pkg" if plant.startswith("nested") else "") / ".claude"
        where.mkdir(parents=True)
        (where / "settings.json").write_text('{"hooks": {}}')
    said = cenv.run(write=True)[0]
    assert isinstance(said, str) and ("link" in said or ".claude" in said), said
    assert cenv.calls() == []


def test_a_clean_workspace_with_an_inner_link_still_runs_claude(cenv):
    (cenv.work / "pkg").mkdir()
    os.symlink(cenv.work / "pkg", cenv.work / "inside-link")
    done, _used = cenv.run()
    assert isinstance(done, dict) and len(cenv.calls()) == 1


# A-9: nothing is started in a workspace a person stopped, a Claude plan or review included.

def test_claude_plan_and_review_do_not_run_in_a_stopped_workspace(cenv):
    cenv.on()
    code, out = cenv.hub.brain.queen_deploy(cenv.hub.store, "g", cwd=str(cenv.work), new=True, plan={"waves": LOOK})
    cenv.hub.brain.queen_stop(cenv.hub.store, out["id"], "stopped by operator")
    cenv.act(output={"verdict": "accept", "summary": "fine", "findings": [], "not_checked": []})
    reg = cenv.tools()
    for name, args in (("claude_plan", {"task": "x", "deploy": False}), ("claude_plan", {"task": "x"}),
                       ("claude_review", {"focus": "x", "paths": ["a.py"]})):
        said = tcm._call(reg, name, **args)
        assert "operator must resume" in said, (name, args)
    assert cenv.calls() == []


def test_claude_review_of_another_projects_mission_is_refused(cenv, tmp_path):
    cenv.on()
    other = tmp_path / "projectB"
    other.mkdir()
    code, out = cenv.hub.brain.queen_deploy(cenv.hub.store, "project B roadmap", cwd=str(other), new=True,
                                            plan={"waves": LOOK})
    said = tcm._call(cenv.tools(), "claude_review", focus="x", paths=["a.py"], mission_id=out["id"])
    assert "no such mission" in said and cenv.calls() == []
