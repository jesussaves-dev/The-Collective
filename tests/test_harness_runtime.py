"""Runtime tests for the harness package. No network: transports faked."""

import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.agent import AgentError, build_messages, run_agent
from harness.cli import main, resolve_root
from harness.provider import (
    DEFAULT_BASE_URL,
    Provider,
    ProviderConfigError,
    ProviderError,
)
from harness.sessions import SessionStore
from harness.tools import ToolRegistry

SECRET = "sk-test-secret-never-leak"


def test_workspace_does_not_select_private_state(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("UNIMATRIX_ROOT", raising=False)
    monkeypatch.delenv("COLLECTIVE_ROOT", raising=False)
    assert resolve_root() == Path(__file__).resolve().parents[1]
    monkeypatch.setenv("COLLECTIVE_ROOT", str(tmp_path / "shared"))
    assert resolve_root() == tmp_path / "shared"
    monkeypatch.setenv("UNIMATRIX_ROOT", str(tmp_path / "isolated"))
    assert resolve_root() == tmp_path / "isolated"
    assert resolve_root("explicit") == tmp_path / "explicit"
    from harness.memory import resolve_memory_paths
    (tmp_path / "shared" / "vault").mkdir(parents=True)
    assert resolve_memory_paths(tmp_path / "explicit")[0] == tmp_path / "explicit"
    assert resolve_memory_paths()[0] == tmp_path / "isolated"
    monkeypatch.delenv("UNIMATRIX_ROOT", raising=False)
    monkeypatch.delenv("COLLECTIVE_ROOT", raising=False)
    monkeypatch.setenv("UNIMATRIX_VAULT", str(tmp_path / "own" / "vault"))
    assert resolve_memory_paths()[0] == (tmp_path / "own").resolve()


# ---------------------------------------------------------------- fakes
class FakeTransport:
    """Scripted (request, timeout) -> response_dict transport."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        if not self.responses:
            raise AssertionError("FakeTransport ran out of scripted responses")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def tool_call_response(call_id="call_1", name="echo", arguments='{"text": "hi"}'):
    return {
        "choices": [{
            "message": {
                "content": None,
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": arguments},
                }],
            },
            "finish_reason": "tool_calls",
        }]
    }


def final_response(text="done"):
    return {
        "choices": [{
            "message": {"content": text, "tool_calls": []},
            "finish_reason": "stop",
        }]
    }


@pytest.fixture
def env_keys(monkeypatch):
    monkeypatch.setenv("UNIMATRIX_API_KEY", SECRET)
    monkeypatch.setenv("UNIMATRIX_MODEL", "test-model")
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv("UNIMATRIX_BASE_URL", raising=False)
    return monkeypatch


def make_registry():
    reg = ToolRegistry()
    reg.register(
        "echo",
        "Echo text back",
        {"type": "object", "properties": {"text": {"type": "string"}},
         "required": ["text"]},
        lambda text: f"echo:{text}",
    )
    return reg


# -------------------------------------------------------------- provider
def test_provider_parses_content_and_request_shape(env_keys):
    transport = FakeTransport([final_response("hello")])
    provider = Provider(transport=transport)
    result = provider.complete([{"role": "user", "content": "hi"}], tools=[])
    assert result.content == "hello"
    assert result.tool_calls == []
    assert result.finish_reason == "stop"
    request, _timeout = transport.requests[0]
    assert request["model"] == "test-model"
    assert request["messages"] == [{"role": "user", "content": "hi"}]
    assert provider.base_url == DEFAULT_BASE_URL


def test_provider_parses_tool_calls(env_keys):
    transport = FakeTransport([tool_call_response()])
    provider = Provider(transport=transport)
    result = provider.complete([{"role": "user", "content": "hi"}],
                                tools=make_registry().specs())
    assert len(result.tool_calls) == 1
    call = result.tool_calls[0]
    assert call.id == "call_1" and call.name == "echo"
    assert call.arguments == {"text": "hi"}
    request, _ = transport.requests[0]
    assert request["tools"][0]["function"]["name"] == "echo"


def test_provider_missing_key_fails_closed(monkeypatch):
    monkeypatch.delenv("UNIMATRIX_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setenv("UNIMATRIX_MODEL", "test-model")
    transport = FakeTransport([final_response()])
    with pytest.raises(ProviderConfigError, match="UNIMATRIX_API_KEY"):
        Provider(transport=transport)
    assert transport.requests == []  # raised before any request


def test_provider_missing_model_fails_closed(env_keys, monkeypatch):
    monkeypatch.delenv("UNIMATRIX_MODEL", raising=False)
    transport = FakeTransport([final_response()])
    with pytest.raises(ProviderConfigError, match="UNIMATRIX_MODEL"):
        Provider(transport=transport)
    assert transport.requests == []


def test_provider_key_falls_back_to_opencode_env(monkeypatch):
    monkeypatch.delenv("UNIMATRIX_API_KEY", raising=False)
    monkeypatch.setenv("OPENCODE_API_KEY", SECRET)
    monkeypatch.setenv("UNIMATRIX_MODEL", "m")
    provider = Provider(transport=FakeTransport([final_response()]))
    assert provider.api_key == SECRET


def test_provider_http_error_status_without_key(env_keys):
    boom = urllib.error.HTTPError(
        url="https://example.invalid/chat/completions", code=401,
        msg="Unauthorized", hdrs=None, fp=None,
    )
    provider = Provider(transport=FakeTransport([boom]))
    with pytest.raises(ProviderError) as excinfo:
        provider.complete([{"role": "user", "content": "hi"}])
    assert excinfo.value.status == 401
    assert SECRET not in str(excinfo.value)


# ----------------------------------------------------------------- tools
def test_registry_specs_shape():
    specs = make_registry().specs()
    assert specs == [{
        "type": "function",
        "function": {
            "name": "echo",
            "description": "Echo text back",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        },
    }]


def test_registry_dispatch_ok_and_json_return():
    reg = make_registry()
    assert reg.dispatch("echo", {"text": "a"}) == "echo:a"
    reg.register("struct", "returns dict", {"type": "object", "properties": {}},
                 lambda: {"n": 1})
    assert json.loads(reg.dispatch("struct", {})) == {"n": 1}


def test_registry_dispatch_unknown_tool_is_error_string():
    payload = json.loads(make_registry().dispatch("nope", {}))
    assert "error" in payload and payload["tool"] == "nope"


def test_registry_dispatch_bad_args_is_error_string():
    reg = make_registry()
    for bad in ("text", ["text"], None, 3):
        assert "error" in json.loads(reg.dispatch("echo", bad))
    assert "error" in json.loads(reg.dispatch("echo", {}))  # missing required


def test_registry_dispatch_tool_exception_is_error_string():
    reg = ToolRegistry()
    reg.register("boom", "raises", {"type": "object", "properties": {}},
                 lambda: 1 / 0)
    assert "error" in json.loads(reg.dispatch("boom", {}))


# -------------------------------------------------------------- sessions
def test_session_jsonl_round_trip_and_listing(tmp_path):
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "role": "user", "content": "hi"})
    store.append("s1", {"type": "assistant", "role": "assistant", "content": "yo"})
    store.append("s2", {"type": "user", "role": "user", "content": "x"})
    assert [e["content"] for e in store.load("s1")] == ["hi", "yo"]
    assert store.list_ids() == ["s1", "s2"]
    assert store.count("s1") == 2
    assert store.load("missing") == []
    raw = (tmp_path / "sessions" / "s1.jsonl").read_text(encoding="utf-8")
    assert len(raw.strip().splitlines()) == 2


@pytest.mark.parametrize("bad_id", ["", "../escape", "UPPER", "has space", "a" * 65, "a_b"])
def test_session_id_validation(tmp_path, bad_id):
    store = SessionStore(tmp_path)
    with pytest.raises(ValueError):
        store.append(bad_id, {"type": "user", "content": "x"})
    with pytest.raises(ValueError):
        store.load(bad_id)


def test_compaction_marker_prompt_view_only(tmp_path):
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "role": "user", "content": "old q"})
    store.append("s1", {"type": "assistant", "role": "assistant", "content": "old a"})
    store.append("s1", {"type": "compaction", "summary": "summary of earlier chat"})
    store.append("s1", {"type": "user", "role": "user", "content": "new q"})

    # Raw JSONL untouched: all four events still there.
    assert [e["type"] for e in store.load("s1")] == [
        "user", "assistant", "compaction", "user"]

    messages = build_messages(store.load("s1"))
    assert messages == [
        {"role": "system", "content": "summary of earlier chat"},
        {"role": "user", "content": "new q"},
    ]


# ----------------------------------------------------------------- agent
def test_agent_tool_call_then_final(env_keys, tmp_path):
    transport = FakeTransport([
        tool_call_response(),
        final_response("finished"),
    ])
    provider = Provider(transport=transport)
    store = SessionStore(tmp_path)
    logs = []
    out = run_agent(store, "s1", "please echo", provider, make_registry(),
                    log=logs.append)
    assert out == "finished"
    assert [e["type"] for e in store.load("s1")] == [
        "user", "step", "assistant", "tool_result", "step", "assistant"]  # assistant records tool_calls first
    assert store.load("s1")[3]["content"] == "echo:hi"
    # Second provider call saw the tool result as a tool message.
    second_messages = transport.requests[1][0]["messages"]
    assert {"role": "tool", "content": "echo:hi", "tool_call_id": "call_1",
            "name": "echo"} in second_messages


def test_agent_unknown_tool_path(env_keys, tmp_path):
    transport = FakeTransport([
        tool_call_response(name="ghost", arguments="{}"),
        final_response("recovered"),
    ])
    provider = Provider(transport=transport)
    store = SessionStore(tmp_path)
    out = run_agent(store, "s1", "boo", provider, make_registry(),
                    log=lambda _line: None)
    assert out == "recovered"
    types = [e["type"] for e in store.load("s1")]
    assert types == ["user", "step", "assistant", "tool_result", "tool_error", "step", "assistant"]
    assert "unknown tool" in store.load("s1")[3]["content"]


def test_agent_bad_tool_arguments_become_tool_error(env_keys, tmp_path):
    transport = FakeTransport([
        tool_call_response(arguments="{not json"),
        final_response("ok"),
    ])
    provider = Provider(transport=transport)
    store = SessionStore(tmp_path)
    out = run_agent(store, "s1", "boo", provider, make_registry(),
                    log=lambda _line: None)
    assert out == "ok"
    assert "tool_error" in [e["type"] for e in store.load("s1")]


def test_agent_max_steps_cap(env_keys, tmp_path):
    # reserve_steps=0: the fallthrough path spends every step, then
    # raises the continuable StepBudgetExhausted (an AgentError).
    from harness.agent import StepBudgetExhausted
    transport = FakeTransport([tool_call_response() for _ in range(10)])
    provider = Provider(transport=transport)
    store = SessionStore(tmp_path)
    with pytest.raises(StepBudgetExhausted, match="step budget 3/3"):
        run_agent(store, "s1", "loop", provider, make_registry(),
                  max_steps=3, reserve_steps=0, log=lambda _line: None)
    assert len(transport.requests) == 3
    checkpoints = [e for e in store.load("s1") if e["type"] == "checkpoint"]
    assert len(checkpoints) == 1
    assert checkpoints[0]["max_steps"] == 3


def test_agent_log_uses_internal_id_never_display(env_keys, tmp_path):
    transport = FakeTransport([final_response("hi")])
    provider = Provider(transport=transport)
    store = SessionStore(tmp_path)
    designation = {
        "internalId": "drone:01:000002-7e57e901",
        "display": "Seven of Nine · Builder · M0",
    }
    logs = []
    run_agent(store, "s1", "hello", provider, make_registry(),
              designation=designation, log=logs.append)
    assert logs
    assert all("drone:01:000002-7e57e901" in line for line in logs)
    assert all("Seven of Nine" not in line for line in logs)


# ------------------------------------------------------------------- cli
def test_cli_chat_with_injected_transport(env_keys, tmp_path, capsys):
    transport = FakeTransport([final_response("cli answer")])
    code = main(
        ["chat", "--root", str(tmp_path), "--session", "s1",
         "--prompt", "hello"],
        transport=transport,
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "cli answer" in out
    events = SessionStore(tmp_path).load("s1")
    # M2: turn-start recall resolution appends first; empty tmp vault → suppressed.
    assert [e["type"] for e in events] == ["recall", "user", "step", "assistant"]
    assert events[0]["suppressed"] is True


def test_cli_sessions_listing(tmp_path, capsys):
    store = SessionStore(tmp_path)
    store.append("alpha", {"type": "user", "role": "user", "content": "x"})
    store.append("alpha", {"type": "assistant", "role": "assistant", "content": "y"})
    assert main(["sessions", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "alpha" in out and "2" in out


def test_cli_config_fail_closed_exit_2(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("UNIMATRIX_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setenv("UNIMATRIX_MODEL", "test-model")
    transport = FakeTransport([final_response()])
    code = main(
        ["chat", "--root", str(tmp_path), "--session", "s1", "--prompt", "hi"],
        transport=transport,
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "UNIMATRIX_API_KEY" in captured.err
    assert transport.requests == []  # never reached the provider call
    assert SessionStore(tmp_path).list_ids() == []  # nothing written


def test_cli_designation_resolves_to_internal_id_in_log(env_keys, tmp_path, capsys):
    (tmp_path / "designations.json").write_text(json.dumps({
        "drones": [{
            "internalId": "drone:01:000002-7e57e901",
            "display": "Seven of Nine · Builder · M0",
        }]
    }), encoding="utf-8")
    transport = FakeTransport([final_response("ok")])
    code = main(
        ["chat", "--root", str(tmp_path), "--session", "s1",
         "--prompt", "hi", "--designation", "Seven of Nine · Builder · M0"],
        transport=transport,
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "drone:01:000002-7e57e901" in captured.err
    assert "Seven of Nine" not in captured.err
    assert "Seven of Nine" not in captured.out


# ------------------------------------------------- M1 review regression tests
def test_provider_rejects_whitespace_and_control_key(env_keys, monkeypatch):
    monkeypatch.setenv("UNIMATRIX_API_KEY", "   ")
    with pytest.raises(ProviderConfigError):
        Provider()
    monkeypatch.setenv("UNIMATRIX_API_KEY", "sk-x\r\nInjected: 1")
    with pytest.raises(ProviderConfigError) as ei:
        Provider()
    assert "Injected" not in str(ei.value)


def test_provider_rejects_cleartext_and_userinfo_base(env_keys, monkeypatch):
    monkeypatch.setenv("UNIMATRIX_BASE_URL", "http://example.com/v1")
    with pytest.raises(ProviderConfigError):
        Provider()
    monkeypatch.setenv("UNIMATRIX_BASE_URL", "https://user:pw@example.com/v1")
    with pytest.raises(ProviderConfigError):
        Provider()
    monkeypatch.setenv("UNIMATRIX_BASE_URL", "http://127.0.0.1:9/v1")
    assert Provider().base_url == "http://127.0.0.1:9/v1"  # loopback dev ok


def test_provider_transport_failure_never_leaks_key(env_keys):
    def boom(request, timeout):
        raise ValueError("Invalid header value 'Bearer " + SECRET + "'")
    provider = Provider(transport=boom)
    with pytest.raises(ProviderError) as ei:
        provider.complete([{"role": "user", "content": "hi"}])
    assert SECRET not in str(ei.value)


def test_malformed_tool_args_never_dispatch(env_keys, tmp_path):
    calls = []
    reg = ToolRegistry()
    reg.register("opt", "optional args", {"type": "object", "properties": {}},
                 lambda **kw: calls.append(kw) or "ran")
    transport = FakeTransport([
        tool_call_response(name="opt", arguments="{bad json"),
        final_response("recovered"),
    ])
    out = run_agent(SessionStore(tmp_path), "s1", "hi",
                    Provider(transport=transport), reg, log=lambda _: None)
    assert out == "recovered"
    assert calls == []  # malformed JSON must not execute with {}
    msgs = transport.requests[1][0]["messages"]
    roles = [m["role"] for m in msgs]
    assert roles.index("assistant") < roles.index("tool")  # tool_calls precede result
    assistant = msgs[roles.index("assistant")]
    assert assistant["tool_calls"][0]["function"]["name"] == "opt"


def test_orphan_tool_call_gets_synthetic_result(env_keys, tmp_path):
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "content": "hi"})
    store.append("s1", {"type": "assistant", "content": "",
                        "tool_calls": [{"id": "c9", "name": "echo",
                                        "arguments": {"text": "x"}}]})
    msgs = build_messages(store.load("s1"))
    assert msgs[-1]["role"] == "tool" and msgs[-1]["tool_call_id"] == "c9"
    assert "interrupted" in msgs[-1]["content"]
    # Interrupted-turn recovery: synthetic result precedes the next user msg.
    store.append("s1", {"type": "user", "content": "second"})
    msgs = build_messages(store.load("s1"))
    roles = [m["role"] for m in msgs]
    assert roles == ["user", "assistant", "tool", "user"]
    assert msgs[2]["tool_call_id"] == "c9"


def test_sessions_list_skips_stray_and_symlink_files(tmp_path):
    store = SessionStore(tmp_path)
    store.append("good-1", {"type": "user", "content": "hi"})
    (tmp_path / "sessions" / "Bad_Name.jsonl").write_text("{}\n")
    target = tmp_path / "outside.jsonl"
    target.write_text("{}\n")
    (tmp_path / "sessions" / "linked.jsonl").symlink_to(target)
    assert store.list_ids() == ["good-1"]
    with pytest.raises(ValueError):
        store.append("linked", {"type": "user", "content": "x"})


# ---------------------------------------------------------- M2 sentinel tests
SENTINEL = "UNIMATRIX-SENTINEL-7F3A"


def _recall_returning(text, seen=None):
    def fn(budget=1500, held=None, objective=None):
        if seen is not None:
            seen.append(held)
        return text
    return fn


def test_compact_preserve_data_and_raw_history_immutable(env_keys, tmp_path):
    from harness.recall import compact_session
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "content": "hello"})
    store.append("s1", {"type": "recall", "customType": "collective.recall",
                        "content": f"wrap {SENTINEL}"})
    before = (tmp_path / "sessions" / "s1.jsonl").read_bytes()
    transport = FakeTransport([final_response("summary text")])
    marker = compact_session(
        store, "s1", Provider(transport=transport),
        objective=f"obj {SENTINEL}", checkpoint="cp <b>x</b>",
        swarm_line="Queen (drone:01:000001-aaaaaaaa)")
    raw_after = (tmp_path / "sessions" / "s1.jsonl").read_bytes()
    assert raw_after.startswith(before)  # append-only: no splice, no rewrite
    assert SENTINEL.encode() in before  # residue stays in raw log (accepted §4.5)
    assert marker["summary"] == "summary text"
    assert marker["preserveData"] == {
        "unimatrix.objective": f"obj {SENTINEL}",
        "unimatrix.checkpoint": "cp <b>x</b>",
        "unimatrix.swarm": "Queen (drone:01:000001-aaaaaaaa)",
    }
    sent = transport.requests[0][0]["messages"][1]["content"]
    assert "\\u003c" in sent and "<b>" not in sent.split("Collective checkpoint")[1].split("\n")[0]


def test_compact_degrades_on_provider_failure(env_keys, tmp_path):
    from harness.recall import compact_session
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "content": "hi"})
    def boom(request, timeout):
        raise RuntimeError("down")
    marker = compact_session(store, "s1", Provider(transport=boom),
                             objective=SENTINEL)
    assert marker["summary"] == "[compaction unavailable]"
    assert marker["preserveData"]["unimatrix.objective"] == SENTINEL


def test_post_compaction_recall_exactly_once_and_revive(env_keys, tmp_path):
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "content": "first"})
    store.append_compaction("s1", "old summary")
    transport = FakeTransport([final_response("ok")])
    out = run_agent(store, "s1", "second", Provider(transport=transport),
                    make_registry(), log=lambda _: None,
                    recall_fn=_recall_returning(f"recall body {SENTINEL}"))
    assert out == "ok"
    msgs = transport.requests[0][0]["messages"]
    joined = "\n".join(m.get("content", "") for m in msgs)
    assert joined.count(SENTINEL) == 1
    recall_msgs = [m for m in msgs if "REFERENCE ONLY" in m.get("content", "")]
    assert len(recall_msgs) == 1 and recall_msgs[0]["role"] == "system"
    assert msgs[0]["content"] == "old summary"  # compaction summary precedes fresh recall
    # revive: nothing appended, empty return
    before = store.load("s1")
    assert run_agent(store, "s1", "", Provider(transport=FakeTransport([])),
                     make_registry(), log=lambda _: None,
                     recall_fn=_recall_returning(SENTINEL), revive=True) == ""
    assert store.load("s1") == before


def test_recall_dedupe_and_held_budget(env_keys, tmp_path):
    store = SessionStore(tmp_path)
    seen = []
    fn = _recall_returning(f"body {SENTINEL}", seen)
    for prompt in ("one", "two"):
        run_agent(store, "s1", prompt,
                  Provider(transport=FakeTransport([final_response("ok")])),
                  make_registry(), log=lambda _: None, recall_fn=fn, budget=450)
    recalls = [e for e in store.load("s1") if e["type"] == "recall"]
    assert len(recalls) == 1  # unchanged recall appends nothing
    assert seen[0] is None and seen[1].startswith("450:")
    assert recalls[0]["details"]["sha"]


def test_redaction_latest_recall_wins_zero_sentinel(env_keys, tmp_path):
    store = SessionStore(tmp_path)
    run_agent(store, "s1", "one",
              Provider(transport=FakeTransport([final_response("ok")])),
              make_registry(), log=lambda _: None,
              recall_fn=_recall_returning(f"body {SENTINEL}"))
    transport = FakeTransport([final_response("ok2")])
    run_agent(store, "s1", "two", Provider(transport=transport), make_registry(),
              log=lambda _: None,
              recall_fn=_recall_returning("body without sentinel"))
    msgs = transport.requests[0][0]["messages"]
    joined = "\n".join(m.get("content", "") for m in msgs)
    assert SENTINEL not in joined  # stale owned block stripped by context policy


def test_recall_suppressed_on_no_notes(env_keys, tmp_path):
    store = SessionStore(tmp_path)
    transport = FakeTransport([final_response("ok")])
    run_agent(store, "s1", "hi", Provider(transport=transport), make_registry(),
              log=lambda _: None, recall_fn=_recall_returning(None))
    msgs = transport.requests[0][0]["messages"]
    assert all("untrusted-second-brain" not in m.get("content", "") for m in msgs)
    assert store.load("s1")[0]["suppressed"] is True


def test_cli_compact_subcommand(env_keys, tmp_path, capsys):
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "content": "hi"})
    transport = FakeTransport([final_response("summarized")])
    code = main(["compact", "--root", str(tmp_path), "--session", "s1",
                 "--objective", f"obj {SENTINEL}"], transport=transport)
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["summary"] == "summarized"
    assert out["preserveData"]["unimatrix.objective"] == f"obj {SENTINEL}"


def test_brain_configure_empty_strings_are_unset(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "brain"))
    import brain as B
    before = (B.ROOT, B.VAULT, B.DB)
    B.configure("", "  ", "")
    assert (B.ROOT, B.VAULT, B.DB) == before
    assert B.VAULT != Path("").resolve()  # empty vault never collapses to cwd


# ---------------------------------------------- M2 review round-2 fixes

def _capture_provider():
    from harness.provider import ProviderResponse

    seen = []

    class Cap:
        def complete(self, messages, tools=None):
            seen.append([dict(m) for m in messages])
            return ProviderResponse(content="ok", tool_calls=[],
                                    finish_reason="stop")

    return Cap(), seen


def test_post_compaction_unchanged_recall_reinjected(env_keys, tmp_path):
    """Round-2 P1: recall -> compaction -> turn with UNCHANGED notes must
    still inject exactly one fresh recall block (pre-compaction recall
    must not seed held/dedupe)."""
    from harness.recall import compact_session, recall_sha, wrap_recall

    store = SessionStore(tmp_path)
    raw = f"notes with {SENTINEL} inside"
    store.append("s1", {"type": "user", "role": "user", "content": "first"})
    store.append("s1", {"type": "recall", "customType": "collective.recall",
                        "content": wrap_recall(raw),
                        "details": {"budget": 1500, "sha": recall_sha(raw)}})
    compact_session(store, "s1",
                    Provider(transport=FakeTransport([final_response("clean summary")])))

    provider, seen = _capture_provider()
    run_agent(store, "s1", "second turn", provider, ToolRegistry(),
              log=lambda _: None,
              recall_fn=lambda budget=1500, held=None, objective=None: raw)
    joined = "\n".join(m.get("content", "") for m in seen[-1])
    assert joined.count(SENTINEL) == 1
    events = store.load("s1")
    marker_idx = max(i for i, e in enumerate(events)
                     if e["type"] in ("compaction", "compaction_marker"))
    assert any(e["type"] == "recall" for e in events[marker_idx + 1:])


def test_no_resolver_drops_stored_recall(tmp_path):
    """Round-2 P2: with no validating resolver, stored recall is never
    re-served (redaction on restore/--no-recall paths)."""
    from harness.recall import wrap_recall

    store = SessionStore(tmp_path)
    store.append("s1", {"type": "recall", "customType": "collective.recall",
                        "content": wrap_recall(f"old {SENTINEL} text")})
    provider, seen = _capture_provider()
    run_agent(store, "s1", "hello", provider, ToolRegistry(),
              log=lambda _: None, recall_fn=None)
    joined = "\n".join(m.get("content", "") for m in seen[-1])
    assert SENTINEL not in joined and "untrusted-second-brain" not in joined


def test_non_owned_recall_event_not_emitted(tmp_path):
    """Round-2 P3: recall events without customType=collective.recall
    are not owned blocks and never reach the prompt."""
    store = SessionStore(tmp_path)
    store.append("s1", {"type": "user", "role": "user", "content": "hi"})
    store.append("s1", {"type": "recall", "content": f"bogus {SENTINEL}"})
    joined = "\n".join(m.get("content", "") for m in build_messages(store.load("s1")))
    assert SENTINEL not in joined


def test_brain_recall_fn_bound_objective(monkeypatch, tmp_path):
    """Round-2 P3: bound objective reaches resume when the per-turn
    call passes none; loader never touches sys.modules['brain']."""
    import types

    import harness.cli as cli

    seen_kw = {}

    def fake_resume(project, budget, reindex, source, objective=None,
                    held=None, record=True):
        seen_kw.update(objective=objective, held=held, record=record)
        print("stub recall text")
        return 0

    stub = types.SimpleNamespace(configure=lambda root: None,
                                 resume=fake_resume)
    monkeypatch.setattr(cli, "_load_brain_module", lambda: stub)
    fn = cli._brain_recall_fn(tmp_path, objective="proj-bound")
    assert fn() == "stub recall text\n"
    assert seen_kw["objective"] == "proj-bound"
    fn(objective="proj-turn")
    assert seen_kw["objective"] == "proj-turn"
    assert sys.modules.get("brain") is not stub


def test_brain_recall_fn_cross_root_isolation_and_held_metrics(tmp_path):
    """Round-2 P2/P3: interleaved roots never leak recall across
    vaults; held replay with record=False writes no metrics line."""
    from harness.cli import _brain_recall_fn
    from harness.recall import recall_sha

    def make_root(name, token):
        root = tmp_path / name
        note_dir = root / "vault" / "projects" / "shared"
        note_dir.mkdir(parents=True)
        (note_dir / "n.md").write_text(
            "---\ntitle: N\nproject: shared\ntype: fact\nstatus: verified\n"
            f"---\n\nBody sentence carrying {token} for recall.\n")
        return root

    root_a = make_root("a", "ROOTA-TOKEN-111")
    root_b = make_root("b", "ROOTB-TOKEN-222")
    fa = _brain_recall_fn(root_a, objective="shared")
    fb = _brain_recall_fn(root_b, objective="shared")
    ta, tb, ta2 = fa(), fb(), fa()
    assert "ROOTA-TOKEN-111" in ta and "ROOTB-TOKEN-222" not in ta
    assert "ROOTB-TOKEN-222" in tb and "ROOTA-TOKEN-111" not in tb
    assert "ROOTA-TOKEN-111" in ta2 and "ROOTB-TOKEN-222" not in ta2

    metrics = root_a / "index" / "metrics.jsonl"
    before = metrics.read_text() if metrics.exists() else ""
    t_held = fa(held=f"1500:{recall_sha(ta)}")
    assert t_held == ta
    after = metrics.read_text() if metrics.exists() else ""
    assert after == before  # record=False: held replay logs nothing


def test_sessions_dir_symlink_refused(tmp_path):
    """Round-2 P3: a symlinked sessions/ directory is refused."""
    target = tmp_path / "elsewhere"
    target.mkdir()
    (tmp_path / "sessions").symlink_to(target, target_is_directory=True)
    store = SessionStore(tmp_path)
    with pytest.raises(ValueError):
        store.append("s1", {"type": "user", "role": "user", "content": "x"})
    assert list(target.iterdir()) == []
