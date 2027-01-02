"""Provider limits, Retry / Resume / Restart, and daily limits that fail closed.
SIMULATION: loopback servers and scripted providers, no real model."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_budget_enforcement import lab  # noqa: F401
from test_daily_budgets import cli, settings_file
from test_op03_web import ScriptedProvider, _budget_session, _final_resp, _request, web  # noqa: F401

from harness import preferences
from harness.agent import AgentError, StepBudgetExhausted, run_agent, turn_actions, turn_state
from harness.metering import BudgetRefused, MeteredProvider, RecordingProvider
from harness.provider import Provider, ProviderConfigError, ProviderError, ProviderResponse, ToolCall
from harness.sessions import SessionStore
from harness.tools import ToolRegistry

REPO = Path(__file__).resolve().parents[1]
MSG = [{"role": "user", "content": "x"}]


# -- provider: connection, silence, deadline ---------------------------------
def chunk(content=None, finish=None, **extra):
    return "data: " + json.dumps({"choices": [{"delta": {"content": content}, "finish_reason": finish}], **extra}) + "\n\n"


DONE = "data: [DONE]\n\n"


@pytest.fixture
def endpoint(monkeypatch):
    """A provider whose answer is a list of (pause before, text) parts."""
    for var in ("UNIMATRIX_PROVIDER_TIMEOUT", "UNIMATRIX_PROVIDER_STREAM"):
        monkeypatch.delenv(var, raising=False)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            srv = self.server
            srv.requests.append(request)
            if srv.refuse_stream and request.get("stream"):
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if request.get("stream") else "application/json")
            self.end_headers()
            try:
                for pause, text in srv.parts:
                    if srv.stop.wait(pause):
                        return
                    self.wfile.write(text.encode())
                    self.wfile.flush()
            except OSError:
                pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    srv.requests, srv.parts, srv.refuse_stream, srv.stop = [], [], False, threading.Event()
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def provider(timeout=1.0, deadline=30.0):
        p = Provider(api_key="k-lab", model="m", base_url=f"http://127.0.0.1:{srv.server_address[1]}/v1", deadline=deadline)
        p.timeout = timeout  # below the lowest limit an operator can set, to keep the test short
        return p
    srv.provider = provider
    yield srv
    srv.stop.set()
    srv.shutdown()
    srv.server_close()


def test_an_answer_that_keeps_arriving_outlives_the_silence_limit(endpoint):
    endpoint.parts = [(0.3, chunk(c)) for c in "active"] + [
        (0.3, ": keep-alive\n\n"), (0.3, chunk(None, "stop", usage={"prompt_tokens": 7, "completion_tokens": 6})), (0, DONE)]
    start = time.monotonic()
    out = endpoint.provider(timeout=1.0).complete(MSG)
    assert time.monotonic() - start > 2 and out.content == "active"
    assert (out.telemetry["prompt_tokens"], out.telemetry["completion_tokens"]) == (7, 6)
    assert len(endpoint.requests) == 1 and endpoint.requests[0]["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize("parts, words", [([(5, DONE)], "no complete response"),
                                          ([(0, chunk("half")), (5, DONE)], "silence in the middle")])
def test_silence_ends_a_request_and_it_is_not_sent_again(endpoint, parts, words):
    endpoint.parts = parts
    start = time.monotonic()
    with pytest.raises(ProviderError, match=words) as exc:
        endpoint.provider(timeout=0.5).complete(MSG)
    assert exc.value.kind == "timeout" and time.monotonic() - start < 3
    assert len(endpoint.requests) == 1


def test_the_deadline_ends_even_an_active_answer(endpoint):
    endpoint.parts = [(0.1, chunk("x"))] * 100
    with pytest.raises(ProviderError, match="longest one request may take") as exc:
        endpoint.provider(timeout=5, deadline=0.8).complete(MSG)
    assert exc.value.kind == "timeout" and len(endpoint.requests) == 1


@pytest.mark.parametrize("limits, cancel, kind", [({"deadline": 0.6}, None, "timeout"), ({}, 0.4, "cancelled"), ({}, None, "connect")])
def test_a_name_lookup_that_hangs_is_bounded(endpoint, monkeypatch, limits, cancel, kind):
    free, tried = threading.Event(), []

    def lookup(*args, **kwargs):
        tried.append(1)
        free.wait(20)
        raise OSError
    monkeypatch.setattr("socket.getaddrinfo", lookup)
    p = endpoint.provider(timeout=30, **limits)
    p.connect_timeout = 30 if limits or cancel else 0.3
    if cancel:
        p.cancel_event = threading.Event()
        threading.Timer(cancel, p.cancel_event.set).start()
    start = time.monotonic()
    try:
        with pytest.raises(ProviderError) as exc:
            p.complete(MSG)
    finally:
        free.set()
    assert exc.value.kind == kind and time.monotonic() - start < 4 and tried and not endpoint.requests


def test_every_address_of_a_name_gets_its_turn(endpoint, monkeypatch):
    port = endpoint.server_address[1]
    dead = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"192.0.2.{n}", port)) for n in (1, 2, 3)]
    live = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
    lookups = []

    def lookup(*args, **kwargs):  # slower than one connection may take
        lookups.append(1)
        time.sleep(0.25)
        return dead + live
    monkeypatch.setattr("socket.getaddrinfo", lookup)

    class Slow(socket.socket):
        def connect(self, address):
            if address[0].startswith("192.0.2."):
                time.sleep(self.gettimeout())
                raise TimeoutError
            return super().connect(address)
    monkeypatch.setattr("socket.socket", Slow)
    endpoint.parts = [(0, chunk("reached")), (0, DONE)]
    p = endpoint.provider(timeout=5)
    p.connect_timeout = 0.2
    assert p.complete(MSG).content == "reached" and len(endpoint.requests) == len(lookups) == 1


def test_time_used_up_while_waiting_for_room_makes_no_call_and_frees_the_room():
    asked, freed = [], []

    def reserve(*_a):
        time.sleep(0.3)  # another drone holds the lock
        return {"ok": True, "id": "r1", "limited": True, "completionTokens": 100, "left": None}
    brain = SimpleNamespace(queen_meter_reserve=reserve, queen_meter_commit=lambda *a, **k: freed.append((a[3], k)))
    drone = MeteredProvider(SimpleNamespace(complete=lambda *a, **k: asked.append(1)), brain, None, "s", "t", 1, "x", 0.2)
    with pytest.raises(BudgetRefused, match="time of this drone"):
        drone.complete(MSG)
    assert not asked and freed == [("r1", {"released": True})]


def test_a_drone_whose_time_is_up_makes_no_call():
    asked = []
    drone = MeteredProvider(SimpleNamespace(complete=lambda *a, **k: asked.append(1)), None, None, None, None, 1, "x", 0.01)
    time.sleep(0.05)
    with pytest.raises(BudgetRefused, match="time of this drone"):
        drone.complete(MSG)
    assert not asked


def test_a_cancellation_ends_a_silent_request(endpoint):
    endpoint.parts = [(20, DONE)]
    p = endpoint.provider(timeout=30)
    p.cancel_event = threading.Event()
    threading.Timer(0.4, p.cancel_event.set).start()
    start = time.monotonic()
    with pytest.raises(ProviderError) as exc:
        p.complete(MSG)
    assert exc.value.kind == "cancelled" and time.monotonic() - start < 3 and len(endpoint.requests) == 1


def test_a_cut_off_answer_is_an_error_not_a_result(endpoint):
    endpoint.parts = [(0, chunk("half an ans"))]
    with pytest.raises(ProviderError, match="before its answer was complete"):
        endpoint.provider().complete(MSG)
    assert len(endpoint.requests) == 1


def test_streamed_tool_calls_are_put_together(endpoint):
    def part(**call):
        return "data: " + json.dumps({"choices": [{"delta": {"tool_calls": [call]}}]}) + "\n\n"
    endpoint.parts = [(0, part(index=0, id="a", function={"name": "read_file", "arguments": '{"pa'})),
                      (0, part(index=1, id="b", function={"name": "list_dir", "arguments": "{}"})),
                      (0, part(index=0, function={"arguments": 'th": "x"}'})), (0, chunk(None, "tool_calls")), (0, DONE)]
    calls = endpoint.provider().complete(MSG).tool_calls
    assert [(c.id, c.name, c.arguments) for c in calls] == [("a", "read_file", {"path": "x"}), ("b", "list_dir", {})]


def test_a_provider_that_refuses_streaming_is_asked_without_it_once(endpoint):
    endpoint.refuse_stream = True
    endpoint.parts = [(0, json.dumps({"choices": [{"message": {"content": "plain"}, "finish_reason": "stop"}]}))]
    p = endpoint.provider()
    assert p.complete(MSG).content == p.complete(MSG).content == "plain"
    assert [bool(r.get("stream")) for r in endpoint.requests] == [True, False, False]


# -- settings ----------------------------------------------------------------
@pytest.fixture
def prefs(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    for var in ("UNIMATRIX_PROVIDER_TIMEOUT", "UNIMATRIX_MODEL", "UNIMATRIX_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("UNIMATRIX_API_KEY", "k-lab")
    return preferences


def test_timeouts_per_model_reach_the_provider(prefs, monkeypatch):
    monkeypatch.setenv("UNIMATRIX_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("UNIMATRIX_MODEL", "slow")
    p = prefs.resolve()[0]
    assert (p.timeout, p.connect_timeout, p.deadline) == (300, 15, 1800)
    prefs.set_timeouts({"default": 120, "connect": 5, "deadline": 900, "models": {"env/slow": 600}})
    p = prefs.resolve()[0]
    assert (p.timeout, p.connect_timeout, p.deadline) == (600, 5, 900)
    monkeypatch.setenv("UNIMATRIX_MODEL", "other")
    assert prefs.resolve()[0].timeout == 120
    monkeypatch.setenv("UNIMATRIX_PROVIDER_TIMEOUT", "45")
    assert prefs.resolve()[0].timeout == 45
    prefs.set_timeouts({"default": None, "connect": None, "deadline": None, "models": {"env/slow": None}})
    assert "timeouts" not in json.loads(prefs.path().read_text())


@pytest.mark.parametrize("bad", [{"default": 601}, {"default": 4}, {"default": True}, {"default": "300"}, {"connect": 61},
                                 {"deadline": 80}, {"models": {"env/m": 700}}, {"models": {"Bad Name/m": 60}},
                                 {"models": 5}, {"other": 5}, {"default": float("nan")}])
def test_a_wrong_timeout_changes_nothing(prefs, bad):
    prefs.set_timeouts({"default": 100})
    before = prefs.path().read_bytes()
    with pytest.raises(ProviderConfigError):
        prefs.set_timeouts(bad)
    assert prefs.path().read_bytes() == before


def test_a_second_attempt_to_connect_does_not_extend_the_deadline(monkeypatch):
    from harness import provider as module
    clock, ends = [1000.0], []

    def post(self, request, timeout):
        ends.append(self._ends)
        clock[0] += took
        raise ProviderError("no route", kind="connect")
    monkeypatch.setattr(Provider, "_post", post)
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module.time, "sleep", lambda s: None)
    for took, attempts in ((15, 2), (60, 1)):
        ends.clear()
        p = Provider(api_key="k", model="m", base_url="http://127.0.0.1:9/v1", deadline=60)
        start = clock[0]
        with pytest.raises(ProviderError):
            p.complete(MSG)
        assert ends == [start + 60] * attempts


def test_the_web_settings_keep_and_change_timeouts(web):
    def call(method="GET", body=None):
        status, out = _request(web["base"], "/api/settings", token=web["token"], method=method, body=body)
        return status, json.loads(out)
    preferences.set_timeouts({"models": {"env/slow": 600}})
    shown = call()[1]
    assert shown["timeouts"] == {"default": 300, "connect": 15, "deadline": 1800, "models": {"env/slow": 600}}
    assert shown["internet"] == {"internetAccess": False, "searxngUrl": None}
    same = {"active": None, "profiles": {}, "roles": {}}
    status, out = call("POST", {**same, "timeouts": {"default": 9999}, "internet": {"internetAccess": True}})
    assert status == 400 and "between 5 and 600" in out["error"]
    assert call()[1]["internet"]["internetAccess"] is False and preferences.timeouts()["models"] == {"env/slow": 600}
    # Two files, one answer: when either part is refused, neither is kept.
    refused = {**same, "roles": {"builder": "none/none"}, "internet": {"internetAccess": True}}
    assert call("POST", refused)[0] == 400 and call()[1]["internet"]["internetAccess"] is False
    assert call("POST", {**same, "timeouts": {"default": 77}, "internet": {"searxngUrl": "http://search.example"}})[0] == 400
    assert preferences.timeouts()["default"] == 300
    file = web["app"].mission_hub().store.parent / "borg-settings.json"
    before = file.read_text() if file.exists() else None
    file.write_text('{"a":' * 200_000)
    assert call("POST", {**same, "timeouts": {"default": 77}, "internet": {"internetAccess": True}})[0] == 400
    assert preferences.timeouts()["default"] == 300
    file.unlink() if before is None else file.write_text(before)
    status, out = call("POST", {**same, "timeouts": {"default": 90}, "internet": {"internetAccess": True}})
    assert status == 200 and out["internet"]["internetAccess"] is True
    assert out["timeouts"] == {"default": 90, "connect": 15, "deadline": 1800, "models": {"env/slow": 600}}


# -- Retry, Resume, Restart --------------------------------------------------
def calls(*items):
    return ProviderResponse(content="", finish_reason="tool_calls", telemetry={"prompt_tokens": 100, "completion_tokens": 10},
                            tool_calls=[ToolCall(id=i, name=n, arguments=a) for i, n, a in items])


class Turn:
    """One session with a tool that reads and one that changes something."""

    def __init__(self, tmp_path):
        self.store = SessionStore(tmp_path / "sessions")
        self.sid = self.store.new_id()
        self.ran = []
        self.registry = ToolRegistry()
        obj = {"type": "object", "properties": {"n": {"type": "integer"}}}
        self.registry.register("look", "reads", obj, lambda n=0: self.run("look", n))
        self.registry.register("deploy", "changes", obj, lambda n=0: self.run("deploy", n), changes=True)
        self.die = None

    def run(self, name, n):
        self.ran.append((name, n))
        if self.die == (name, n):
            raise KeyboardInterrupt
        return f"{name} {n} done"

    def go(self, script, again=None, steps=6, text="do it"):
        self.provider = ScriptedProvider(script)
        return run_agent(self.store, self.sid, text, self.provider, self.registry, max_steps=steps, log=lambda *_: None,
                         append_user=again not in ("retry", "resume"), keep_steps=again == "retry")

    @property
    def state(self):
        return turn_state(self.store.load(self.sid))


@pytest.fixture
def turn(tmp_path):
    return Turn(tmp_path)


TIMEOUT = ProviderError("timed out", kind="timeout")


def test_retry_goes_on_with_steps_tokens_and_results_kept(turn):
    with pytest.raises(ProviderError):
        turn.go([calls(("a", "look", {"n": 1})), calls(("b", "deploy", {"n": 1})), TIMEOUT])
    s = turn.state
    assert (s["steps_used"], s["max_steps"], s["remaining"]) == (3, 6, 3)
    assert (s["usage"]["calls"], s["usage"]["prompt_tokens"], s["usage"]["completion_tokens"]) == (2, 200, 20)
    assert turn_actions(s) == ["retry", "restart"]
    # The model asks for the same deployment again; steps 5 and 6 are the reserve.
    assert turn.go([calls(("c", "deploy", {"n": 1})), _final_resp("all done")], "retry", steps=99) == "all done"
    assert turn.ran == [("look", 1), ("deploy", 1)]
    events = turn.store.load(turn.sid)
    assert [e["type"] for e in events].count("user") == 1
    assert [(e["step"], e["max_steps"]) for e in events if e["type"] == "step"] == [(n, 6) for n in (1, 2, 3, 4, 5)]
    assert [e["content"] for e in events if e["type"] == "tool_result"] == ["look 1 done", "deploy 1 done", "deploy 1 done"]
    assert "look 1 done" in json.dumps(turn.provider.calls[0]["messages"]) and turn.state is None


def test_retry_after_retry_never_grants_more_than_the_turn_had(turn):
    for again in (None, "retry", "retry"):
        with pytest.raises(ProviderError):
            turn.go([TIMEOUT], again, steps=3)
    assert turn.state["remaining"] == 0 and turn_actions(turn.state) == ["resume", "restart"]
    with pytest.raises(StepBudgetExhausted):
        turn.go([_final_resp("never asked")], "retry", steps=3)
    assert turn.provider.calls == []
    assert turn.go([_final_resp("ok")], "resume", steps=4) == "ok"
    assert [e for e in turn.store.load(turn.sid) if e["type"] == "step"][-1]["max_steps"] == 7


def test_a_request_that_was_never_processed_uses_no_step(turn):
    for kind, status in (("connect", None), ("budget", None), ("http", 429)):
        with pytest.raises(ProviderError):
            turn.go([ProviderError("no", status=status, kind=kind)], "retry" if turn.state else None)
        assert turn.state["steps_used"] == 0 and turn.state["remaining"] == 6


def test_resume_after_the_step_budget_keeps_the_checkpoint_and_does_not_repeat(turn):
    with pytest.raises(StepBudgetExhausted):
        turn.go([calls((str(n), "deploy", {"n": n})) for n in range(1, 5)], steps=4)
    assert turn.ran == [("deploy", 1), ("deploy", 2)] and turn.state["checkpointed"]
    out = turn.go([calls(("x", "deploy", {"n": 2})), calls(("y", "deploy", {"n": 3})), _final_resp("done")], "resume", steps=5)
    assert out == "done" and turn.ran == [("deploy", 1), ("deploy", 2), ("deploy", 3)]


def test_an_action_with_an_unknown_outcome_is_not_run_again_until_a_restart(turn):
    turn.die = ("deploy", 1)
    with pytest.raises(KeyboardInterrupt):
        turn.go([calls(("a", "look", {"n": 1}), ("b", "deploy", {"n": 1}), ("c", "deploy", {"n": 2}))])
    turn.die = None
    assert turn.state["unknown"] == ["deploy"]
    turn.go([calls(("d", "deploy", {"n": 1}), ("e", "look", {"n": 2})), _final_resp("reported")], "retry")
    assert turn.ran == [("look", 1), ("deploy", 1), ("look", 2)]
    held = next(e for e in turn.store.load(turn.sid) if e.get("tool_call_id") == "d")
    assert "may have taken effect" in held["content"]
    # Restart is a new user turn: there the same action may run.
    turn.go([calls(("f", "deploy", {"n": 1})), _final_resp("again")], "restart")
    assert turn.ran[-1] == ("deploy", 1) and [e["type"] for e in turn.store.load(turn.sid)].count("user") == 2


def test_a_cancelled_turn_says_which_calls_did_not_run(turn):
    stop = threading.Event()
    turn.registry.register("halt", "stops", {"type": "object", "properties": {}}, lambda: stop.set() or "ok")
    turn.provider = ScriptedProvider([calls(("a", "halt", {}), ("b", "deploy", {"n": 1}))])
    with pytest.raises(AgentError, match="cancelled"):
        run_agent(turn.store, turn.sid, "go", turn.provider, turn.registry, max_steps=6, log=lambda *_: None, cancel_event=stop)
    assert turn.state["unknown"] == [] and turn.ran == []
    turn.go([calls(("c", "deploy", {"n": 1})), _final_resp("ok")], "retry")
    assert turn.ran == [("deploy", 1)]


def test_nothing_to_take_up_after_a_final_answer(turn):
    turn.go([_final_resp("ok")])
    with pytest.raises(AgentError, match="nothing to take up"):
        turn.go([_final_resp("no")], "retry")


def test_a_session_from_before_step_events_can_be_taken_up(turn):
    for ev in ({"type": "user", "role": "user", "content": "old"},
               {"type": "assistant", "role": "assistant", "content": "", "tool_calls": [{"id": "a", "name": "look", "arguments": {}}]},
               {"type": "tool_result", "tool_call_id": "a", "name": "look", "content": "seen"},
               {"type": "error", "kind": "timeout", "message": "timed out"}):
        turn.store.append(turn.sid, ev)
    assert turn.state["steps_used"] == 2 and turn.state["max_steps"] is None and turn_actions(turn.state) == ["retry", "restart"]
    assert turn.go([_final_resp("ok")], "retry") == "ok"


def test_web_retry_shows_and_keeps_the_count(web, monkeypatch):
    def chat(script, **body):
        provider = ScriptedProvider(script)
        provider.timeout = 300
        monkeypatch.setattr(type(web["app"]), "_provider_for", lambda self, binding=None: (provider, "lab/m"))
        status, out = _request(web["base"], "/api/chat", token=web["token"], method="POST", body={"session_id": sid, **body})
        return status, [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    sid = _budget_session(web)
    _, events = chat([TIMEOUT], text="hello there")
    assert "type" in events[0], events
    bad = next(e for e in events if e["type"] == "error")
    assert bad["turn"]["steps_used"] == 1 and bad["turn"]["remaining"] == 23 and bad["turn"]["actions"] == ["retry", "restart"]
    opened = json.loads(_request(web["base"], f"/api/sessions/{sid}", token=web["token"])[1])
    assert opened["turn"] == bad["turn"] and not {"step", "not_executed"} & {e["type"] for e in opened["events"]}
    assert chat([], retry=True, restart=True)[0] == 400
    _, events = chat([_final_resp("hello")], retry=True)
    assert [e["step"] for e in events if e["type"] == "progress"][-1] == 2 and events[-1]["type"] == "done"
    assert chat([], retry=True)[0] == 400
    assert json.loads(_request(web["base"], f"/api/sessions/{sid}", token=web["token"])[1])["turn"] is None


def test_the_terminal_takes_up_a_turn_after_a_failure(tmp_path, endpoint):
    env = {**os.environ, "UNIMATRIX_ROOT": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "UNIMATRIX_MODEL": "m",
           "UNIMATRIX_BASE_URL": f"http://127.0.0.1:{endpoint.server_address[1]}/v1", "UNIMATRIX_API_KEY": "k-lab"}

    def chat(*args):
        r = subprocess.run([sys.executable, str(REPO / "bin" / "unimatrix"), "chat", "--session", "t1", *args], env=env,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr
    endpoint.parts = [(0, chunk("cut"))]
    code, out = chat("--prompt", "hello", "--max-steps", "9")
    assert code and "steps used: 1 of 9" in out and "--retry" in out and "--restart" in out
    assert chat("--retry", "--prompt", "x")[0] == 2
    endpoint.parts = [(0, chunk("fine now", "stop")), (0, DONE)]
    code, out = chat("--retry")
    assert code == 0 and "fine now" in out
    code, out = chat("--resume")
    assert code == 1 and "last turn completed" in out
    steps = [json.loads(line) for f in tmp_path.rglob("t1*.jsonl") for line in f.read_text().splitlines() if '"step"' in line]
    assert [(e["step"], e["max_steps"]) for e in steps if e.get("type") == "step"] == [(1, 9), (2, 9)]


# -- daily limits that cannot be read ----------------------------------------
def test_limits_that_cannot_be_read_refuse_instead_of_lifting(lab):
    b, store, f = lab.brain, lab.hub.store, settings_file(lab)
    f.write_text("{broken")
    st = b.borg_settings(store)
    assert (st["globalMaxTokensPerDay"], st["globalMaxCostUsdPerDay"]) == (1, 0.0) and "global" in st["limitsProblem"]
    f.write_text(json.dumps({"globalMaxTokensPerDay": "lots", "queenMaxCostUsdPerDay": -1}))
    st = b.borg_settings(store)
    assert set(st["limitsProblem"]) == {"global", "queen"}
    assert "WARNING" in cli(lab.root, "limits")[1]

    class Never:
        model = "m"

        def complete(self, *a, **k):
            raise AssertionError("asked")
    with pytest.raises(Exception, match="not a valid limit") as exc:
        RecordingProvider(Never(), b, store).complete(MSG)
    assert exc.value.kind == "budget"
    f.write_text(json.dumps({"globalMaxTokensPerDay": 100}))
    assert b.borg_settings(store)["limitsProblem"] == {}


def test_no_drone_runs_while_the_limits_cannot_be_read(lab):
    lab.settings(taskRetries=0)
    p = lab.provider(lambda req, n: (200, "SUMMARY: ran", 10, 0.0))
    code, out = lab.deploy([("g1", "gatherer", "x")], origin="unimatrix")
    assert code == 0, out
    lab.settings(taskRetries=0, globalMaxTokensPerDay="lots")
    _code, view = lab.run(out["id"], timeout=10)
    assert not p.calls and view["state"] != "COMPLETE"
    assert "not a valid limit" in json.dumps(lab.record(out["id"]))
