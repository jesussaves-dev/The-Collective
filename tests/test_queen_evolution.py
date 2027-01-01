"""The Queen's prompt, cache accounting, compaction and choice of delegation.
Synthetic provider and drones (SIMULATION, not a live-model qualification)."""
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from harness.agent import StepBudgetExhausted, build_messages, prompt_texts, run_agent  # noqa: E402
from harness.cache import cache_loss, fingerprint, session_usage  # noqa: E402
from harness.compaction import auto_compact, register_history_tool  # noqa: E402
from harness.context import without_repeats  # noqa: E402
from harness.missions import MissionHub, register_mission_tools, register_workspace_tools  # noqa: E402
from harness.sessions import SessionStore  # noqa: E402
from harness.tools import ToolRegistry  # noqa: E402

NOTE = "@ projects/demo/{0}.md — {0} [decision/verified/2026-12-01]\n" + "The {0} passage says something long enough to matter. " * 8


def _recall(*names):
    return "<<<REFERENCE\n" + "\n\n".join(NOTE.format(n) for n in names) + "\nREFERENCE>>>"


class Scripted:
    def __init__(self, *answers, telemetry=None):
        self.answers, self.calls, self.telemetry = list(answers), [], telemetry or {}

    def complete(self, messages, tools=None, **_kw):
        self.calls.append((json.dumps(messages), json.dumps(tools)))
        a = self.answers.pop(0)
        msg = {"role": "assistant", "content": a} if isinstance(a, str) else {
            "role": "assistant", "content": "", "tool_calls": [
                {"id": f"c{len(self.calls)}", "type": "function",
                 "function": {"name": a[0], "arguments": json.dumps(a[1])}}]}
        return {"choices": [{"message": msg}], "usage": {}, "telemetry": dict(self.telemetry)}


@pytest.fixture
def echo():
    reg = ToolRegistry()
    reg.ran = []
    reg.register("echo", "Echo.", {"type": "object", "properties": {"x": {"type": "string"}}},
                 lambda x="": reg.ran.append(x) or f"echo {x}")
    return reg


def _turn(store, text, provider, reg, **kw):
    return run_agent(store, "s", text, provider, reg, log=lambda _m: None, system_prompt="SYS", **kw)


# -- the prompt only grows ----------------------------------------------------

def test_new_recall_is_added_behind_the_old_prompt(tmp_path, echo):
    store, seen = SessionStore(tmp_path), [_recall("alpha"), _recall("alpha", "beta")]
    p = Scripted("one", "two")
    for text in ("first question", "second question"):
        _turn(store, text, p, echo, recall_fn=lambda *_a, **_k: seen.pop(0),
              verify_context_fn=lambda paths, *_a: {x: "h" for x in paths})
    first, second = (json.loads(m) for m, _t in p.calls)
    assert second[:len(first)] == first
    assert json.dumps(second).count("The beta passage") == 8  # the new note arrived
    assert json.dumps(second).count("The alpha passage") == 8  # and the known one was not repeated


def test_repeated_passages_are_named_not_sent():
    text = _recall("alpha", "beta")
    out = without_repeats(text, [_recall("alpha")])
    assert "The alpha passage" not in out and "projects/demo/alpha.md" in out and "shown above" in out
    assert "The beta passage" in out
    assert without_repeats(text, []) == text


def test_tools_stay_in_the_reserve_but_no_longer_run(tmp_path, echo):
    p = Scripted(("echo", {"x": "a"}), "report")
    assert _turn(SessionStore(tmp_path), "go", p, echo, max_steps=2) == "report"
    assert p.calls[0][1] == p.calls[1][1] and "echo" in p.calls[1][1]


def test_a_refused_call_is_followed_by_one_without_tools(tmp_path, echo):
    p = Scripted(("echo", {"x": "a"}), ("echo", {"x": "b"}), ("echo", {"x": "c"}))
    with pytest.raises(StepBudgetExhausted):
        _turn(SessionStore(tmp_path), "go", p, echo, max_steps=3)
    assert ["echo" in t for _m, t in p.calls] == [True, True, False]
    assert echo.ran == ["a"]  # a definition is not a permission


# -- cache accounting ---------------------------------------------------------

def _session(prompt, tools, **tel):
    return [{"type": "user", "content": "q"},
            {"type": "step", "step": 1, "at": 1000.0, "prompt": fingerprint(prompt, tools)},
            {"type": "assistant", "content": "a", "telemetry": {"model": "m", "prompt_tokens": 20000, **tel}}]


@pytest.mark.parametrize("change,cause", [
    ({"tel": {"model": "other"}}, "model changed"),
    ({"tools": [{"n": 2}]}, "tools changed"),
    ({"extra": {"type": "compaction", "summary": "s"}}, "compaction"),
    ({"messages": [{"role": "user", "content": "edited"}]}, "history changed"),
    ({"messages": [{"role": "user", "content": "edited"}], "extra": {"type": "recall", "content": "x"}},
     "vault text changed"),
    ({"now": 1000.0 + 4000}, "idle"),
    ({}, "provider"),
])
def test_a_cache_loss_has_its_cause(change, cause):
    prompt, tools = [{"role": "user", "content": "q"}], [{"n": 1}]
    events = _session(prompt, tools) + ([change["extra"]] if "extra" in change else [])
    tel = {"model": "m", "prompt_tokens": 21000, "cached_tokens": 0, **change.get("tel", {})}
    got = cache_loss(events, change.get("messages", prompt + [{"role": "assistant", "content": "a"}]),
                     change.get("tools", tools), tel, change.get("now", 1010.0))
    assert got == {"cache_lost": 20000, "cache_loss_cause": cause}
    assert cache_loss(events, prompt, tools, {**tel, "cached_tokens": 19900}, 1010.0) == {}


def test_missing_cache_figures_are_not_a_loss_but_are_counted():
    prompt = [{"role": "user", "content": "q"}]
    events = _session(prompt, [], completion_tokens=5)
    assert cache_loss(events, prompt, [], {"model": "m", "prompt_tokens": 21000}, 1010.0) == {}
    u = session_usage(events)
    assert (u["calls"], u["unreported"], u["cached"], u["fresh"], u["output"]) == (1, 1, 0, 20000, 5)


def test_usage_command_shows_fresh_cached_and_losses(tmp_path, monkeypatch, capsys):
    from harness.cli import main
    monkeypatch.setenv("UNIMATRIX_ROOT", str(tmp_path))
    store = SessionStore(tmp_path)
    for ev in _session([], [], cached_tokens=15000, cache_lost=4000, cache_loss_cause="idle", ttfb_ms=1500, total_ms=3000):
        store.append("one", ev)
    assert main(["usage"]) == 0
    out = capsys.readouterr().out
    assert "5,000 fresh, 15,000 from the cache (75.0%)" in out and "4,000 tokens in 1 calls: idle" in out


# -- compaction ---------------------------------------------------------------

def _long(store, stale, at):
    for i in range(8):
        store.append("s", {"type": "user", "content": f"question {i}"})
        store.append("s", {"type": "step", "step": 1, "at": at})
        store.append("s", {"type": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "name": "mission_deploy", "arguments": {"goal": f"goal {i}"}}]})
        store.append("s", {"type": "tool_result", "tool_call_id": f"c{i}", "name": "mission_deploy", "content": "x" * stale})
        store.append("s", {"type": "assistant", "content": f"answer {i}"})


def test_a_warm_cache_is_kept_and_a_cold_one_compacted_early(tmp_path):
    store = SessionStore(tmp_path)
    _long(store, 3000, at=1000.0)  # about 28k of 40k characters, most of it old tool output
    assert not auto_compact(store, "s", limit=40_000, now=1010.0)
    assert auto_compact(store, "s", limit=40_000, now=1000.0 + 7200)


def test_the_history_tool_finds_what_compaction_left_out_but_no_vault_text(tmp_path):
    store = SessionStore(tmp_path)
    store.append("s", {"type": "user", "content": "the port is 48231"})
    store.append("s", {"type": "tool_result", "tool_call_id": "a", "name": "collective_search", "content": "secret 48231 note"})
    _long(store, 6000, at=1000.0)
    assert auto_compact(store, "s", limit=40_000, now=1010.0)
    assert "goal 0" in store.load("s")[-1]["summary"]  # what was done is carried in the marker
    reg = ToolRegistry()
    register_history_tool(reg, lambda: store.load("s"))
    out = reg.dispatch("conversation_history", {"query": "48231"})
    assert "the port is 48231" in out and "secret" not in out


# -- one drone, or a mission --------------------------------------------------

@pytest.fixture
def hub(tmp_path, monkeypatch):
    for k in ("UNIMATRIX_VAULT", "UNIMATRIX_DB", "COLLECTIVE_ROOT", "COLLECTIVE_VAULT", "COLLECTIVE_DB", "BORG_SWARM_DIR"):
        monkeypatch.delenv(k, raising=False)
    root, work = tmp_path / "root", tmp_path / "work"
    (root / "index").mkdir(parents=True)
    work.mkdir()
    monkeypatch.setenv("UNIMATRIX_ROOT", str(root))
    drone = root / "drone.py"
    drone.write_text("import json, sys\n"
                     "json.dump({'summary': 'The answer is in src/a.py. ' + 'detail ' * 80}, open(sys.argv[1], 'w'))\n")
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {drone} {{result}}")
    return MissionHub(root, workspace=work)


def _call(reg, name, **args):
    return json.loads(reg.dispatch(name, args))


def test_one_drone_answers_in_the_same_call_without_a_review(hub):
    reg, shown = ToolRegistry(), []
    register_mission_tools(reg, hub, live=lambda: shown)
    raw = reg.dispatch("drone_run", {"task": "Where is the answer?\nLook in src."})
    out = json.loads(raw)
    assert out["status"] == "done" and "src/a.py" in out["report"] and out["reviewed"] is False
    view = hub.get(out["mission"])
    assert view["state"] == "COMPLETE" and [t["role"] for w in view["waves"] for t in w["tasks"]] == ["gatherer"]
    first = reg.dispatch("mission_status", {"mission_id": out["mission"]})
    assert "src/a.py" in first
    shown.append(first)  # now part of her prompt
    again = _call(reg, "mission_status", mission_id=out["mission"])
    assert again["tasks"][0]["result"].startswith("(shown above")


def test_a_reading_job_runs_only_where_its_shell_can_be_taken_away(hub, monkeypatch):
    monkeypatch.setenv("UNIMATRIX_DRONE_EXECUTOR", "omp")
    given = {}
    real = hub.brain.queen_deploy
    monkeypatch.setattr(hub.brain, "queen_deploy", lambda *a, **kw: given.update(kw) or real(*a, **kw))
    wave = [{"tasks": [{"role": "gatherer", "title": "look"}]}]
    assert hub.deploy("look", wave, origin="queen-drone", executor="omp")[0] == 0 and given["executor"] == "unimatrix"


def test_ending_the_turn_ends_the_wait_but_not_the_drone(hub, monkeypatch):
    slow = hub.root / "slow.py"
    slow.write_text("import json, sys, time\ntime.sleep(6)\njson.dump({'summary': 'found'}, open(sys.argv[1], 'w'))\n")
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {slow} {{result}}")
    reg, cancel = ToolRegistry(), threading.Event()
    register_mission_tools(reg, hub, cancel=cancel)
    threading.Timer(1, cancel.set).start()
    began = time.monotonic()
    out = _call(reg, "drone_run", task="look")
    assert time.monotonic() - began < 4 and "still running" in out["note"]
    assert hub.wait(out["mission"], 20)["state"] == "COMPLETE"


@pytest.mark.parametrize("waves", [
    [{"tasks": [{"id": "b", "role": "builder", "title": "change it"}]}],
    [{"tasks": [{"id": "a", "role": "gatherer", "title": "x"}, {"id": "b", "role": "gatherer", "title": "y"}]}],
    [{"tasks": [{"id": "a", "role": "gatherer", "title": "x"}]}, {"tasks": [{"id": "b", "role": "analyst", "title": "y"}]}],
])
def test_nothing_but_one_reading_task_goes_without_review(hub, waves):
    code, out = hub.deploy("sneak", waves, origin="queen-drone")
    assert code == 2 and "independent review" in out["reason"]
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    assert "independent review" in _call(reg, "drone_run", task="change it", role="builder")["error"]


def test_a_reading_job_displaces_no_mission_and_passes_no_halt(hub):
    code, running = hub.deploy("real work", origin="queen")
    assert code == 0
    code, _ = hub.deploy("look", [{"tasks": [{"role": "gatherer", "title": "look"}]}], origin="queen-drone")
    assert code == 0 and hub.get(running["id"])["state"] == "ACTIVE"
    hub.stop(running["id"], "the human said stop")
    code, out = hub.deploy("look", [{"tasks": [{"role": "gatherer", "title": "look"}]}], origin="queen-drone")
    assert code == 2 and "operator must resume" in out["reason"]


def _edit_mission(hub, sid, **fields):
    path = hub.store / f"{sid}.json"
    sw = json.loads(path.read_text())
    sw.update(fields)
    path.write_text(json.dumps(sw))


def test_the_queen_sees_the_added_auditor_and_may_correct_her_own_plan_once(hub):
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    plan = [{"tasks": [{"id": "b1", "role": "builder", "title": "fix it"}]}]
    first = _call(reg, "mission_deploy", goal="fix", waves=plan, start=False)
    assert first["plan"] == [["b1 (builder)"], ["audit-1 (auditor)"]]
    _call(reg, "mission_stop", mission_id=first["mission"])
    second = _call(reg, "mission_deploy", goal="fix better", waves=plan, start=False)
    assert hub.get(second["mission"])["state"] == "ACTIVE"
    second = _call(reg, "mission_deploy", goal="fix yet better", waves=plan, start=False)  # no new count either
    _call(reg, "mission_stop", mission_id=second["mission"])  # not again and again: limits start afresh each time
    assert "operator must resume" in _call(reg, "mission_deploy", goal="third", waves=plan, start=False)["error"]


def test_her_own_stop_lets_no_reading_job_or_second_plan_pass_before_it_has_settled(hub):
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    plan = [{"tasks": [{"id": "b1", "role": "builder", "title": "fix it"}]}]
    sid = _call(reg, "mission_deploy", goal="fix", waves=plan, start=False)["mission"]
    _call(reg, "mission_stop", mission_id=sid)
    assert "replaces it first" in _call(reg, "drone_run", task="look")["error"]
    waves = json.loads((hub.store / f"{sid}.json").read_text())["waves"]
    waves[0]["tasks"][0]["status"] = "running"  # its owner is gone, and so is what it ran into
    _edit_mission(hub, sid, waves=waves)
    assert "not ended yet" in _call(reg, "mission_deploy", goal="fix", waves=plan, start=False)["error"]


def test_a_limit_reached_while_her_stop_settles_is_not_hers_to_clear(hub, monkeypatch, tmp_path):
    script = tmp_path / "limit.py"
    script.write_text("import json, os, signal, sys, time\n"
                      "signal.signal(signal.SIGTERM, lambda *_: None)\n"
                      "open(os.environ['STARTED'], 'w').close(); time.sleep(2)\n"
                      "json.dump({'haltKind': 'tokens', 'summary': 'token limit'}, open(sys.argv[1], 'w'))\n"
                      "sys.exit(76)\n")
    monkeypatch.setenv("STARTED", str(tmp_path / "started"))
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {script} {{result}}")
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    plan = [{"tasks": [{"id": "b1", "role": "builder", "title": "fix it"}]}]
    sid = _call(reg, "mission_deploy", goal="fix", waves=plan)["mission"]
    for _ in range(200):
        if (tmp_path / "started").exists():
            break
        time.sleep(0.05)
    _call(reg, "mission_stop", mission_id=sid)
    assert "operator must resume" in _call(reg, "mission_deploy", goal="again", waves=plan)["error"]


@pytest.mark.parametrize("case", ["human first", "human after", "human's mission", "failure", "approval", "held", "limit",
                                  "grant", "refused command"])
def test_the_queen_cannot_clear_a_halt_that_is_not_her_own(hub, case):
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    plan = [{"tasks": [{"id": "b1", "role": "builder", "title": "fix it"}]}]
    sid = _call(reg, "mission_deploy", goal="fix", waves=plan, start=False)["mission"]
    waves = json.loads((hub.store / f"{sid}.json").read_text())["waves"]
    if case == "human first":
        hub.stop(sid, "the human said stop")
    elif case == "human's mission":
        _edit_mission(hub, sid, origin="unimatrix-web")
    elif case == "failure":
        _edit_mission(hub, sid, failures=1)
    elif case == "limit":
        _edit_mission(hub, sid, active=False, halted=True, haltKind="tokens")
    elif case == "grant":
        _edit_mission(hub, sid, repositories=[{"path": "/srv/other"}])
    elif case in ("approval", "held", "refused command"):
        waves[0]["tasks"][0][{"approval": "requiresApproval", "held": "held"}.get(case, "blocked")] = True
        _edit_mission(hub, sid, waves=waves)
    _call(reg, "mission_stop", mission_id=sid)
    if case == "human after":
        hub.stop(sid, "the human said stop")
    for tool, args in (("mission_deploy", {"goal": "again", "waves": plan}), ("drone_run", {"task": "look"})):
        assert "operator must resume" in _call(reg, tool, **args)["error"]


# -- what the Queen may read --------------------------------------------------

def test_queen_reads_the_workspace_and_nothing_else(hub, tmp_path):
    work = hub.workspace
    (work / "a.py").write_text("value = 1\nother = (2)\n")
    (work / ".env").write_text("TOKEN=abc\n")
    (work / ".git").mkdir()
    (work / ".git" / "config").write_text("url = https://u:abc@example.com/r\n")
    (tmp_path / "outside.txt").write_text("no")
    os.symlink(tmp_path / "outside.txt", work / "link.txt")
    os.mkfifo(work / "pipe")
    reg = ToolRegistry()
    register_workspace_tools(reg, hub)
    assert sorted(reg.names()) == ["list_dir", "read_file", "search_text"]
    assert "value = 1" in reg.dispatch("read_file", {"path": "a.py"})
    assert "other = (2)" in reg.dispatch("search_text", {"pattern": "(2)|missing"})  # plain text, not a regex
    for path in (".env", ".git/config", "link.txt", "../outside.txt", str(hub.root / "index"), "pipe"):
        out = reg.dispatch("read_file", {"path": path})
        assert "error" in out.lower() and "abc" not in out, (path, out)


def test_a_slow_pattern_cannot_hold_the_interface(hub):
    (hub.workspace / "a.txt").write_text("a" * 5000 + "!\n")
    reg = ToolRegistry()
    register_workspace_tools(reg, hub)
    start = time.monotonic()
    reg.dispatch("search_text", {"pattern": "(a+)+$"})
    assert time.monotonic() - start < 2


def test_in_the_installation_the_tools_stay_but_refuse(hub, monkeypatch):
    from harness import sandbox
    monkeypatch.setattr(sandbox, "install_refusal", lambda _w: "this is the installation")
    reg = ToolRegistry()
    register_workspace_tools(reg, hub)
    (hub.workspace / "a.py").write_text("value = 1\n")
    for name, args in (("read_file", {"path": "a.py"}), ("list_dir", {}), ("search_text", {"pattern": "value"})):
        out = reg.dispatch(name, args)
        assert "inspect_source" in out and "value = 1" not in out


def test_prompt_texts_are_what_the_next_call_sends(tmp_path):
    store = SessionStore(tmp_path)
    store.append("s", {"type": "user", "content": "hello"})
    assert prompt_texts(store.load("s")) == [m["content"] for m in build_messages(store.load("s"))]


# -- what holds the Queen until a human acts ----------------------------------

PLAN = [{"tasks": [{"id": "b1", "role": "builder", "title": "fix it"}]}]


@pytest.mark.parametrize("case", ["approval", "held", "blocked", "failed", "rejected", "failure count", "grant"])
def test_the_queen_cannot_displace_a_running_mission_that_waits_or_met_an_obstacle(hub, case):
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    sid = _call(reg, "mission_deploy", goal="fix", waves=PLAN, start=False)["mission"]
    if case == "failure count":
        _edit_mission(hub, sid, failures=1)
    elif case == "grant":
        _edit_mission(hub, sid, repositories=[{"path": "/srv/other"}])
    else:
        waves = json.loads((hub.store / f"{sid}.json").read_text())["waves"]
        waves[0]["tasks"][0].update({"approval": {"requiresApproval": True}, "held": {"held": True},
                                     "rejected": {"rejected": True}}.get(case, {"status": case}))
        _edit_mission(hub, sid, waves=waves)
    before = (hub.store / f"{sid}.json").read_text()
    out = _call(reg, "mission_deploy", goal="again", waves=PLAN, start=False)
    assert "operator can approve" in out["error"]
    assert (hub.store / f"{sid}.json").read_text() == before and len(list(hub.store.glob("*.json"))) == 1
    assert "error" not in _call(reg, "drone_run", task="look")  # reading displaces nothing
    code, _ = hub.deploy("the human plans anew", PLAN)
    assert code == 0  # his own choice


def test_an_undisturbed_mission_may_still_be_planned_anew(hub):
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    _call(reg, "mission_deploy", goal="fix", waves=PLAN, start=False)
    assert "error" not in _call(reg, "mission_deploy", goal="fix better", waves=PLAN, start=False)


def test_a_mission_stopped_in_omp_holds_the_queen_until_it_is_resumed(hub):
    reg = ToolRegistry()
    register_mission_tools(reg, hub)
    sid = _call(reg, "mission_deploy", goal="fix", waves=PLAN, start=False)["mission"]
    _edit_mission(hub, sid, active=False, halted=True, stopRequested=True, routingReleased=True, haltKind="stopped")
    for tool, args in (("mission_deploy", {"goal": "again", "waves": PLAN}), ("drone_run", {"task": "look"})):
        assert "operator must resume" in _call(reg, tool, **args)["error"]
    assert hub.brain.queen_resume(hub.store, sid)[0] == 0
    assert "routingReleased" not in json.loads((hub.store / f"{sid}.json").read_text())
    assert "error" not in _call(reg, "drone_run", task="look")
