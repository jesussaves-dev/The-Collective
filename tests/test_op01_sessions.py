"""OP01 regressions: session persistence, recovery, concurrency, usage.

Isolated: every test uses a fresh tmp_path store; no network, no vault.
Covers harness/sessions.py + harness/agent.py slices only.
"""

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.agent import AgentError, build_messages, run_agent
from harness.recall import compact_session
from harness.sessions import SessionStore
from harness.tools import ToolRegistry

TELEMETRY_SENTINEL = "telemetry-sentinel-9f27b13c"


# ------------------------------------------------------------------ fakes
class Resp:
    """Object-shaped provider response (the ProviderResponse duck type)."""

    def __init__(self, content=None, tool_calls=None, usage=None, telemetry=None):
        self.content = content
        self.tool_calls = tool_calls or []
        self.usage = usage
        self.telemetry = telemetry


class ScriptedProvider:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.seen_messages = []

    def complete(self, messages, tools=None):
        self.calls += 1
        self.seen_messages.append(messages)
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def tool_call(call_id="call-1", name="echo", arguments=None):
    return {
        "id": call_id,
        "name": name,
        "arguments": arguments if arguments is not None else {"text": "hi"},
        "arguments_error": None,
    }


def make_registry(counter=None):
    reg = ToolRegistry()

    def echo(text):
        if counter is not None:
            counter["echo"] += 1
        return f"echo:{text}"

    reg.register("echo", "Echo", {"type": "object",
                                  "properties": {"text": {"type": "string"}},
                                  "required": ["text"]}, echo)
    return reg


def null_log(_line):
    pass


# ------------------------------------------------------- durability / fsync
def test_append_fsyncs_file_and_new_file_dir(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    fsyncs = []
    real_fsync = os.fsync

    def counting(fd):
        fsyncs.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", counting)
    store.append("s1", {"type": "user", "content": "first"})
    first = len(fsyncs)
    # New file: file fsync + sessions-dir fsync.
    assert first >= 2
    store.append("s1", {"type": "user", "content": "second"})
    assert len(fsyncs) > first  # every append fsyncs the file
    assert [e["content"] for e in store.load("s1")] == ["first", "second"]


# ------------------------------------------------------------- torn tails
def test_torn_tail_ignored_by_load_and_truncated_on_append(tmp_path):
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "content": "one"})
    store.append("s1", {"type": "assistant", "content": "two"})
    path = tmp_path / "sessions" / "s1.jsonl"
    # Simulate a crash mid-append: partial line, no newline.
    with open(path, "ab") as fh:
        fh.write(b'{"type": "user", "content": "cut-of')

    assert [e["content"] for e in store.load("s1")] == ["one", "two"]

    store.append("s1", {"type": "user", "content": "three"})
    events = store.load("s1")
    assert [e["content"] for e in events] == ["one", "two", "three"]
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 3
    for line in lines:  # torn bytes did not merge into the new event
        json.loads(line)


def test_complete_final_line_without_newline_survives_append(tmp_path):
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "content": "one"})
    path = tmp_path / "sessions" / "s1.jsonl"
    with open(path, "ab") as fh:  # complete JSON, newline lost in crash
        fh.write(json.dumps({"type": "assistant", "content": "kept"}).encode())

    assert [e["content"] for e in store.load("s1")] == ["one", "kept"]
    store.append("s1", {"type": "user", "content": "next"})
    assert [e["content"] for e in store.load("s1")] == ["one", "kept", "next"]


def test_corrupt_middle_line_raises_with_line_number(tmp_path):
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "content": "one"})
    path = tmp_path / "sessions" / "s1.jsonl"
    with open(path, "ab") as fh:
        fh.write(b"not-json\n")
        fh.write(b'{"type": "user", "content": "three"}\n')
    with pytest.raises(ValueError, match="line 2"):
        store.load("s1")
    with pytest.raises(ValueError, match="line 2"):
        store.latest_usage("s1")


def test_terminated_corruption_is_not_a_torn_tail(tmp_path):
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "content": "one"})
    with (tmp_path / "sessions/s1.jsonl").open("ab") as f:
        f.write(b"bad\n")
    with pytest.raises(ValueError, match="line 2"):
        store.load("s1")


def test_compaction_waits_for_whole_turn(tmp_path):
    store = SessionStore(tmp_path)
    summary = ScriptedProvider([Resp("summary")])
    started = threading.Event()

    def compact():
        started.set()
        return compact_session(store, "s1", summary)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.turn_lock("s1"):
            store.append("s1", {"type": "user", "content": "one"})
            pending = pool.submit(compact)
            assert started.wait(3)
            with pytest.raises(TimeoutError):
                pending.result(timeout=0.1)
            store.append("s1", {"type": "assistant", "content": "finished"})
        pending.result(timeout=3)
    assert "finished" in summary.seen_messages[0][-1]["content"]
    assert store.load("s1")[-1]["type"] == "compaction"


# -------------------------------------------------------------- concurrency
def test_concurrent_large_appends_never_interleave(tmp_path):
    # Lines >> io buffer size: without the per-append flock these tear.
    stores = [SessionStore(tmp_path) for _ in range(4)]
    threads, per_thread = 8, 25

    def append_batch(n):
        store = stores[n % len(stores)]
        for i in range(per_thread):
            store.append("shared", {
                "type": "user",
                "content": "x" * 20000,
                "seq": f"{n}-{i}",
            })

    with ThreadPoolExecutor(max_workers=threads) as pool:
        list(pool.map(append_batch, range(threads)))

    events = SessionStore(tmp_path).load("shared")
    assert len(events) == threads * per_thread
    assert {e["seq"] for e in events} == {
        f"{n}-{i}" for n in range(threads) for i in range(per_thread)
    }
    assert all(e["content"] == "x" * 20000 for e in events)


def test_turns_serialize_but_reads_do_not_block(tmp_path):
    store = SessionStore(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    active = {"now": 0, "max": 0}
    lock = threading.Lock()

    class SlowProvider:
        def complete(self, messages, tools=None):
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            entered.set()
            release.wait(timeout=10)
            with lock:
                active["now"] -= 1
            return Resp(content="done")

    results = {}

    def turn(name, text):
        results[name] = run_agent(store, "s1", text, SlowProvider(),
                                  make_registry(), log=null_log)

    first = threading.Thread(target=turn, args=("a", "first"))
    second = threading.Thread(target=turn, args=("b", "second"))
    first.start()
    assert entered.wait(timeout=5)
    second.start()
    try:
        # UI-style read completes while a turn is still in flight.
        read_done = []
        reader = threading.Thread(
            target=lambda: read_done.append(store.load("s1")))
        reader.start()
        reader.join(timeout=5)
        assert not reader.is_alive(), "load() blocked behind an in-flight turn"
        assert [e.get("content") for e in read_done[0] if e["type"] == "user"] == ["first"]
        time.sleep(0.3)
        with lock:
            assert active["max"] == 1  # second turn has not started its call
    finally:
        release.set()
    first.join(timeout=10)
    second.join(timeout=10)
    assert not first.is_alive() and not second.is_alive()
    assert results == {"a": "done", "b": "done"}
    types = [(e["type"], e.get("content")) for e in store.load("s1") if e["type"] != "step"]
    assert types == [
        ("user", "first"), ("assistant", "done"),
        ("user", "second"), ("assistant", "done"),
    ]


def test_turn_lock_reentrant_same_thread(tmp_path):
    store = SessionStore(tmp_path)
    nested_provider = ScriptedProvider([Resp(content="inner")])
    reg = ToolRegistry()

    def reenter():
        return run_agent(store, "s1", "nested", nested_provider, reg,
                         log=null_log)

    reg.register("reenter", "Re-enter", {"type": "object",
                                         "properties": {}}, reenter)
    outer = ScriptedProvider([
        Resp(content=None, tool_calls=[tool_call(name="reenter", arguments={})]),
        Resp(content="outer"),
    ])
    assert run_agent(store, "s1", "go", outer, reg, log=null_log) == "outer"
    assert nested_provider.calls == 1


# ------------------------------------------- telemetry / usage recording
def test_object_response_telemetry_and_usage_recorded_never_echoed(tmp_path):
    store = SessionStore(tmp_path)
    provider = ScriptedProvider([
        Resp(content=None, tool_calls=[tool_call()],
             usage={"prompt_tokens": 11, "completion_tokens": 3,
                    "total_tokens": 14},
             telemetry={"marker": TELEMETRY_SENTINEL, "total_tokens": 14}),
        Resp(content="final",
             usage={"prompt_tokens": 21, "completion_tokens": 5,
                    "total_tokens": 26},
             telemetry={"marker": "final-telemetry", "total_tokens": 26}),
    ])
    out = run_agent(store, "s1", "hi", provider, make_registry(), log=null_log)
    assert out == "final"

    events = store.load("s1")
    assistant = [e for e in events if e["type"] == "assistant"]
    assert len(assistant) == 2
    # Both the tool-call turn and the final turn record them.
    assert assistant[0]["telemetry"]["marker"] == TELEMETRY_SENTINEL
    assert assistant[0]["usage"]["total_tokens"] == 14
    assert assistant[1]["telemetry"] == {"marker": "final-telemetry",
                                         "total_tokens": 26}

    # Documented reader interface (fresh store: survives restart).
    fresh = SessionStore(tmp_path)
    assert fresh.latest_usage("s1") == {
        "prompt_tokens": 21, "completion_tokens": 5, "total_tokens": 26}
    assert fresh.last_usage("s1") == fresh.latest_usage("s1")
    assert fresh.latest_telemetry("s1") == {"marker": "final-telemetry",
                                            "total_tokens": 26}

    # Never echoed into prompt messages, on either provider call.
    for messages in provider.seen_messages:
        blob = json.dumps(messages)
        assert TELEMETRY_SENTINEL not in blob
        assert "final-telemetry" not in blob
        assert "prompt_tokens" not in blob
    assert TELEMETRY_SENTINEL not in json.dumps(
        build_messages(events, serve_owned_recall=False))


def test_dict_response_telemetry_recorded_and_latest_usage_fallback(tmp_path):
    store = SessionStore(tmp_path)
    provider = ScriptedProvider([
        {"choices": [{"message": {"content": "dict final",
                                  "tool_calls": []},
                      "finish_reason": "stop"}],
         "telemetry": {"marker": TELEMETRY_SENTINEL, "total_tokens": 7}},
    ])
    assert run_agent(store, "s1", "hi", provider, make_registry(),
                     log=null_log) == "dict final"
    event = store.load("s1")[-1]
    assert event["telemetry"] == {"marker": TELEMETRY_SENTINEL,
                                  "total_tokens": 7}
    assert "usage" not in event
    # No "usage" recorded: latest_usage falls back to telemetry (documented).
    assert store.latest_usage("s1") == {"marker": TELEMETRY_SENTINEL,
                                        "total_tokens": 7}
    assert store.latest_telemetry("s1")["total_tokens"] == 7


def test_empty_telemetry_and_usage_not_recorded(tmp_path):
    store = SessionStore(tmp_path)
    provider = ScriptedProvider([
        Resp(content="plain", usage={}, telemetry={}),
        Resp(content="plain2", usage=None, telemetry=None),
    ])
    run_agent(store, "s1", "a", provider, make_registry(), log=null_log)
    run_agent(store, "s1", "b", provider, make_registry(), log=null_log)
    for event in store.load("s1"):
        if event["type"] == "assistant":
            assert "telemetry" not in event and "usage" not in event
    assert store.latest_usage("s1") is None
    assert store.latest_telemetry("s1") is None


def test_latest_usage_scans_past_unrecorded_and_standalone_events(tmp_path):
    store = SessionStore(tmp_path)
    assert store.latest_usage("missing") is None
    store.append("s1", {"type": "assistant", "content": "a",
                        "usage": {"total_tokens": 1}})
    store.append("s1", {"type": "assistant", "content": "b"})  # no shadow
    assert store.latest_usage("s1") == {"total_tokens": 1}
    store.append("s1", {"type": "usage", "usage": {"total_tokens": 2}})
    got = store.latest_usage("s1")
    assert got == {"total_tokens": 2}
    got["total_tokens"] = 999  # copy: stored record unaffected
    assert SessionStore(tmp_path).latest_usage("s1") == {"total_tokens": 2}
    assert store.latest_telemetry("s1") is None


# ------------------------------------------------------------- cancellation
def test_pre_cancelled_turn_appends_nothing_and_skips_provider(tmp_path):
    store = SessionStore(tmp_path)
    cancel = threading.Event()
    cancel.set()
    provider = ScriptedProvider([Resp(content="never")])
    with pytest.raises(AgentError, match="cancelled"):
        run_agent(store, "s1", "hi", provider, make_registry(),
                  log=null_log, cancel_event=cancel)
    assert provider.calls == 0
    assert store.load("s1") == []


def test_cancel_between_steps_stops_dispatch_and_recovers(tmp_path):
    store = SessionStore(tmp_path)
    cancel = threading.Event()
    counter = {"echo": 0}

    class CancellingProvider:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools=None):
            self.calls += 1
            cancel.set()  # user hits cancel while provider responds
            return Resp(content=None, tool_calls=[tool_call()],
                        telemetry={"marker": TELEMETRY_SENTINEL})

    provider = CancellingProvider()
    with pytest.raises(AgentError, match="cancelled"):
        run_agent(store, "s1", "hi", provider, make_registry(counter),
                  log=null_log, cancel_event=cancel)
    assert provider.calls == 1
    assert counter["echo"] == 0  # dispatch never started

    events = store.load("s1")  # session still readable/recoverable
    assert events[0]["type"] == "user"
    answer = next(e for e in events if e["type"] == "assistant")
    assert answer["telemetry"]["marker"] == TELEMETRY_SENTINEL
    # Recovery: missing tool result synthesized in the prompt view.
    messages = build_messages(events)
    tool_msgs = [m for m in messages if m["role"] == "tool"]
    assert len(tool_msgs) == 1
    assert tool_msgs[0]["tool_call_id"] == "call-1"
    assert "missing" in tool_msgs[0]["content"]
    # The next turn proceeds from the recovered view.
    provider2 = ScriptedProvider([Resp(content="resumed")])
    assert run_agent(store, "s1", "again", provider2, make_registry(),
                     log=null_log) == "resumed"
    seen = json.dumps(provider2.seen_messages[0])
    assert TELEMETRY_SENTINEL not in seen


def test_provider_failure_mid_turn_recovers_on_next_build(tmp_path):
    store = SessionStore(tmp_path)
    provider = ScriptedProvider([
        Resp(content=None, tool_calls=[tool_call()]),
        RuntimeError("provider blew up"),
    ])
    with pytest.raises(RuntimeError, match="provider blew up"):
        run_agent(store, "s1", "hi", provider, make_registry(), log=null_log)
    messages = build_messages(store.load("s1"))
    tool_msgs = [m for m in messages if m["role"] == "tool"]
    # The dispatched call kept its real result exactly once.
    assert [m["tool_call_id"] for m in tool_msgs] == ["call-1"]
    assert "echo:hi" in tool_msgs[0]["content"]
