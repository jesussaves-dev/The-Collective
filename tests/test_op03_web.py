"""Operation Unimatrix 03 tests: loopback web UI over real backend state.

Spins the real ThreadingHTTPServer on 127.0.0.1:0 against a throwaway
root/vault (never the production vault) and exercises token auth, status,
streamed chat, the approval-gated mission flow, objectives, memory, graph
status, and settings redaction/round-trip.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.memory import PROTOCOL_VERSION
from harness.provider import ProviderResponse
from harness.web import WebApp, serve

FAKE_AUTH = "a" * 32


class FakeProvider:
    def __init__(self, reply="ash rises — the queen console is online"):
        self.reply = reply
        self.calls = []
        self.session_header = None

    def contains_key(self, text):
        return False

    def complete(self, messages, tools=None):
        self.calls.append({"messages": list(messages), "tools": tools})
        return ProviderResponse(content=self.reply, tool_calls=[], finish_reason="stop")


def _request(base, path, token=None, method="GET", body=None):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-Unimatrix-Token"] = token
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


@pytest.fixture
def web(tmp_path, monkeypatch):
    for var in ("UNIMATRIX_MODEL", "UNIMATRIX_BASE_URL", "UNIMATRIX_API_KEY",
                "OPENCODE_API_KEY", "UNIMATRIX_VAULT", "UNIMATRIX_DB",
                "UNIMATRIX_PROVIDER_TIMEOUT",
                "COLLECTIVE_ROOT", "COLLECTIVE_VAULT", "COLLECTIVE_DB"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    (tmp_path / "vault" / "projects" / "webtest").mkdir(parents=True)
    (tmp_path / "index").mkdir()
    app = WebApp(root=tmp_path, vault=tmp_path / "vault",
                 db=tmp_path / "index" / "brain.db")
    server, token, url = serve(app, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield {"app": app, "server": server, "token": token, "base": base,
           "root": tmp_path, "url": url}
    server.shutdown()
    server.server_close()


def test_assets_open_but_api_requires_token(web):
    status, body = _request(web["base"], "/")
    assert status == 200
    assert "Unimatrix" in body and "Queen" in body

    status, _ = _request(web["base"], "/api/status")
    assert status == 401
    status, _ = _request(web["base"], "/api/status", token="wrong-token")
    assert status == 401
    status, body = _request(web["base"], "/api/status", token=web["token"])
    assert status == 200
    info = json.loads(body)
    assert info["is_production_vault"] is False
    assert info["version"]["protocol_version"] == PROTOCOL_VERSION
    assert "vault_path" not in info  # absolute layout is never served


def test_chat_roundtrip_streams_ndjson(web, monkeypatch):
    monkeypatch.setattr(
        WebApp, "_provider_for",
        lambda self, binding=None: (FakeProvider(), "fake/model"))
    status, body = _request(web["base"], "/api/sessions", token=web["token"],
                            method="POST", body={})
    assert status == 201
    session_id = json.loads(body)["id"]

    status, body = _request(
        web["base"], "/api/chat", token=web["token"], method="POST",
        body={"session_id": session_id,
              "text": "report status of the web ui project"})
    assert status == 200
    events = [json.loads(line) for line in body.splitlines() if line.strip()]
    assert events[0]["type"] == "started"
    assert events[-1]["type"] == "done"
    assert "queen console is online" in events[-1]["final"]

    status, body = _request(web["base"], f"/api/sessions/{session_id}",
                            token=web["token"])
    assert status == 200
    stored = json.loads(body)["events"]
    assert any(e["type"] == "assistant" and "queen console" in e["text"]
               for e in stored)
    assert any(e["type"] == "user" for e in stored)

    status, body = _request(web["base"], "/api/sessions", token=web["token"])
    assert session_id in [s["id"] for s in json.loads(body)["sessions"]]


def test_chat_rejects_bad_session_and_empty_text(web, monkeypatch):
    monkeypatch.setattr(
        WebApp, "_provider_for",
        lambda self, binding=None: (FakeProvider(), "fake/model"))
    status, body = _request(
        web["base"], "/api/chat", token=web["token"], method="POST",
        body={"session_id": "../escape", "text": "hello there friend"})
    assert status == 400
    status, body = _request(
        web["base"], "/api/chat", token=web["token"], method="POST",
        body={"session_id": "plain-session", "text": "   "})
    assert status == 400


def _deploy(web, goal, waves, start=False):
    status, body = _request(web["base"], "/api/missions", token=web["token"], method="POST",
                            body={"goal": goal, "waves": waves, "start": start})
    assert status == 201, body
    return json.loads(body)["id"]


def test_mission_gated_task_then_human_approval(web):
    t = web["token"]
    sid = _deploy(web, "web ui test mission", [
        {"name": "gather", "tasks": [{"id": "b1", "role": "builder", "title": "npm publish the release"}]}])
    status, body = _request(web["base"], f"/api/missions/{sid}", token=t)
    view = json.loads(body)
    task = view["waves"][0]["tasks"][0]
    assert task["requiresApproval"] is True and task["approved"] is False
    assert view["cwd"] and "/" not in view["cwd"]  # leaf name only, never the layout

    status, body = _request(web["base"], "/api/approvals", token=t)
    assert [a["taskId"] for a in json.loads(body)["approvals"]] == ["b1"]

    status, body = _request(web["base"], "/api/missions", token=t)
    fleet = json.loads(body)
    assert fleet["settings"]["maxDispatches"] == 12 and fleet["missions"][0]["id"] == sid

    status, body = _request(web["base"], f"/api/missions/{sid}/tasks/b1/approve", token=t, method="POST", body={})
    assert status == 200, body
    status, body = _request(web["base"], f"/api/missions/{sid}", token=t)
    stored = json.loads(body)["waves"][0]["tasks"][0]
    assert stored["approved"] is True and stored["approvedBy"] == "web-ui"
    status, body = _request(web["base"], "/api/approvals", token=t)
    assert json.loads(body)["approvals"] == []
    _request(web["base"], f"/api/missions/{sid}/stop", token=t, method="POST", body={})


def test_broker_required_web_token_is_not_an_approval(web, monkeypatch):
    monkeypatch.setenv("BORG_REQUIRE_APPROVAL_BROKER", "1")
    sid = _deploy(web, "approval policy", [
        {"name": "build", "tasks": [{"id": "b1", "role": "builder", "title": "npm publish the release"}]}])
    path = f"/api/missions/{sid}"
    for action in ("tasks/b1/approve", "resume"):
        status, body = _request(web["base"], f"{path}/{action}", token=web["token"],
                                method="POST", body={})
        assert status == 409 and "broker ticket" in body, body
    status, body = _request(web["base"], path, token=web["token"])
    task = json.loads(body)["waves"][0]["tasks"][0]
    assert status == 200 and task["requiresApproval"] and not task["approved"]


def test_mission_watch_long_poll_sees_other_interfaces(web):
    t = web["token"]
    status, body = _request(web["base"], "/api/missions/watch?seq=0&stamp=0", token=t)
    assert status == 200, body
    first = json.loads(body)
    from harness.memory import load_brain_module
    brain = load_brain_module()
    store = web["root"] / "index" / "swarms"
    brain.queen_deploy(store, "written by another interface", cwd=str(web["root"]), new=True)
    status, body = _request(web["base"], f"/api/missions/watch?seq={first['seq']}&stamp={first['stamp']}", token=t)
    assert json.loads(body)["stamp"] > first["stamp"]


def test_telemetry_is_measured(web):
    status, body = _request(web["base"], "/api/telemetry", token=web["token"])
    info = json.loads(body)
    assert status == 200
    assert info["process"]["rss_mb"] is None or info["process"]["rss_mb"] > 0
    assert info["process"]["threads"] >= 1 and info["drones_live"] == 0


def test_telemetry_aggregates_new_usage_fields(web, monkeypatch):
    hub = web["app"].mission_hub()
    monkeypatch.setattr(hub, "settings", lambda: {})
    monkeypatch.setattr(hub, "global_usage", lambda: {"reservedTokens": 5, "queenPromptTokens": 7,
                                                      "queenCompletionTokens": 3})
    monkeypatch.setattr(hub, "list", lambda limit=50: [
        {"usage": {"promptTokens": 100, "completionTokens": 50, "costUsd": 1.25,
                   "estimatedCostUsd": 0.25, "subscriptionTokens": 100, "unknownCostTokens": 0,
                   "unreported": 0, "costKnown": True, "reported": 1}},
        {"usage": {"promptTokens": 10, "completionTokens": 5, "costUsd": 0.0,
                   "estimatedCostUsd": 0.0, "subscriptionTokens": 0, "unknownCostTokens": 15,
                   "unreported": 1, "costKnown": False, "reported": 0}},
        # Legacy record: none of the new fields present.
        {"usage": {"promptTokens": 20, "completionTokens": 10, "costUsd": 0.5,
                   "costKnown": True, "reported": 1}},
    ])
    status, body = _request(web["base"], "/api/telemetry", token=web["token"])
    assert status == 200, body
    totals = json.loads(body)["mission_usage"]
    assert totals["promptTokens"] == 130
    assert totals["completionTokens"] == 65
    assert totals["costUsd"] == pytest.approx(1.75)
    assert totals["estimatedCostUsd"] == pytest.approx(0.25)
    assert totals["subscriptionTokens"] == 100
    assert totals["unknownCostTokens"] == 15
    assert totals["unreported"] == 1
    assert totals["reported"] == 2
    assert totals["costKnown"] is False  # AND-ed; unknown/unreported also force it false

    # All-known records keep costKnown true, with the new fields summed (0 here).
    monkeypatch.setattr(hub, "list", lambda limit=50: [
        {"usage": {"promptTokens": 20, "completionTokens": 10, "costUsd": 0.5,
                   "costKnown": True, "reported": 1}},
    ])
    status, body = _request(web["base"], "/api/telemetry", token=web["token"])
    assert status == 200, body
    totals = json.loads(body)["mission_usage"]
    assert totals["costKnown"] is True
    assert totals["estimatedCostUsd"] == 0.0
    assert totals["subscriptionTokens"] == 0
    assert totals["unknownCostTokens"] == 0
    assert totals["unreported"] == 0


def _find_note_paths(value, found=None):
    if found is None:
        found = []
    if isinstance(value, str):
        if value.endswith(".md") and "/" in value:
            found.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _find_note_paths(item, found)
    elif isinstance(value, list):
        for item in value:
            _find_note_paths(item, found)
    return found


def test_mission_create_list_checkpoint(web):
    t = web["token"]
    status, body = _request(
        web["base"], "/api/objectives", token=t, method="POST",
        body={"title": "Web UI mission", "body": "Ship the loopback console.",
              "done_when": "tests green in browser", "next": "run the suite",
              "project": "webtest"})
    assert status == 201, body

    status, body = _request(web["base"], "/api/objectives", token=t)
    assert status == 200, body
    assert "Web UI mission" in body
    paths = _find_note_paths(json.loads(body))
    assert paths, f"no objective path in missions payload: {body[:600]}"

    status, body = _request(
        web["base"], "/api/objectives/checkpoint", token=t, method="POST",
        body={"objective": paths[0], "summary": "console skeleton live"})
    assert status == 200, body
    assert json.loads(body)["rc"] == 0, body


def test_memory_capture_search_note(web):
    t = web["token"]
    status, body = _request(
        web["base"], "/api/memory/capture", token=t, method="POST",
        body={"title": "WebUI swarm telemetry ndjson streaming",
              "body": "The Unimatrix web UI streams swarm telemetry and "
                      "Queen turn lifecycle events over loopback ndjson "
                      "from harness/web.py, using one authoritative "
                      "SharedMemoryClient against the seeded dev vault "
                      "instead of opening a second brain database.",
              "type": "discovery", "project": "webtest"})
    assert status == 201, body
    assert json.loads(body)["rc"] == 0, body

    status, body = _request(
        web["base"], "/api/memory/search?q=swarm%20telemetry%20loopback&project=webtest",
        token=t)
    assert status == 200, body
    data = json.loads(body)
    paths = _find_note_paths(data)
    assert paths, f"search returned no note paths: {body[:600]}"

    status, body = _request(
        web["base"], "/api/memory/note?path=" + urllib.request.quote(paths[0]),
        token=t)
    assert status == 200, body
    assert "swarm telemetry" in json.loads(body)["text"]


def test_graph_status_json(web):
    status, body = _request(
        web["base"], "/api/graph/explore?action=status&project=webtest",
        token=web["token"])
    assert status == 200, body
    assert isinstance(json.loads(body), dict)


def test_settings_redact_and_roundtrip(web):
    t = web["token"]
    config_dir = web["root"] / "config" / "unimatrix"
    config_dir.mkdir(parents=True)
    (config_dir / "providers.json").write_text(json.dumps({
        "active": "groq",
        "profiles": {"groq": {
            "url": "https://api.groq.com/openai/v1", "auth": FAKE_AUTH,
            "model": "llama-3.3-70b",
            "models": ["llama-3.3-70b", "llama-3.1-8b"]}},
        "roles": {},
    }), encoding="utf-8")

    status, body = _request(web["base"], "/api/settings", token=t)
    assert status == 200, body
    assert FAKE_AUTH not in body  # credential never served to the browser
    settings = json.loads(body)
    assert settings["active"] == "groq"
    assert settings["profiles"]["groq"]["auth"] == {"kind": "saved", "set": True}

    # A brand-new profile carries no stored credential: refuse to invent one.
    status, body = _request(
        web["base"], "/api/settings", token=t, method="POST",
        body={"active": "groq",
              "profiles": {
                  "groq": {"url": "https://api.groq.com/openai/v1",
                           "model": "llama-3.3-70b",
                           "models": ["llama-3.3-70b"]},
                  "mistral": {"url": "https://api.mistral.ai/v1",
                              "model": "mistral-large",
                              "models": ["mistral-large"]}},
              "roles": {}})
    assert status == 400, body

    status, body = _request(
        web["base"], "/api/settings", token=t, method="POST",
        body={"active": "groq",
              "profiles": {"groq": {
                  "url": "https://api.groq.com/openai/v1",
                  "model": "llama-3.1-8b",
                  "models": ["llama-3.3-70b", "llama-3.1-8b"]}},
              "roles": {}})
    assert status == 200, body
    saved = json.loads((config_dir / "providers.json").read_text(encoding="utf-8"))
    assert saved["profiles"]["groq"]["model"] == "llama-3.1-8b"
    assert saved["profiles"]["groq"]["auth"] == FAKE_AUTH  # merged server-side


def test_mission_blank_body_does_not_hang_stdin(web):
    """H1: blank mission body must never block on terminal stdin."""
    t = web["token"]
    status, body = _request(
        web["base"], "/api/objectives", token=t, method="POST",
        body={"title": "Blank body mission check", "body": "",
              "done_when": "verified", "next": "run checks",
              "project": "webtest"})
    assert status == 201, body
    assert json.loads(body)["ok"] is True


def test_invalid_mission_writes_cannot_brick_store_and_status_forced(web):
    """M1: invalid params or deep nested task keys fail without bricking the store."""
    t = web["token"]
    for bad in ({"goal": "bad", "budget": "not-an-int"}, {"goal": "bad", "waves": "nope"},
                {"goal": ""}, {"goal": "bad", "waves": [{"tasks": [{"id": "x"}, {"id": "x"}]}]}):
        status, body = _request(web["base"], "/api/missions", token=t, method="POST", body=bad)
        assert status == 400, (bad, body)
    deep = "leaf"
    for _ in range(80):
        deep = {"n": deep}
    sid = _deploy(web, "healthy", [{"tasks": [{"id": "t-clean", "title": "Inspect layout", "role": "gatherer",
                                               "status": "done", "approved": True, "extra": deep}]}])
    status, body = _request(web["base"], f"/api/missions/{sid}", token=t)
    assert status == 200, body
    created = json.loads(body)["waves"][0]["tasks"][0]
    assert created["status"] == "pending"
    assert "extra" not in created and not created.get("approved")
    status, body = _request(web["base"], "/api/missions", token=t)
    assert status == 200, body


def test_approve_rejected_task_refused(web):
    """L1: approving an already-rejected task must fail."""
    t = web["token"]
    sid = _deploy(web, "reject check", [{"tasks": [{"id": "pub-1", "title": "git push origin main", "role": "builder"}]}])
    status, body = _request(web["base"], f"/api/missions/{sid}/tasks/pub-1/reject", token=t, method="POST",
                            body={"reason": "not ready"})
    assert status == 200, body
    status, body = _request(web["base"], f"/api/missions/{sid}/tasks/pub-1/approve", token=t, method="POST", body={})
    assert status == 409, body


def test_settings_partial_post_refused(web):
    """L3: partial settings payload must return 400 and never wipe saved config."""
    t = web["token"]
    config_dir = web["root"] / "config" / "unimatrix"
    config_dir.mkdir(parents=True)
    initial = {
        "active": "groq",
        "profiles": {"groq": {
            "url": "https://api.groq.com/openai/v1", "auth": FAKE_AUTH,
            "model": "llama-3.3-70b", "models": ["llama-3.3-70b"]}},
        "roles": {"builder": "groq/llama-3.3-70b"},
    }
    (config_dir / "providers.json").write_text(json.dumps(initial), encoding="utf-8")

    status, body = _request(web["base"], "/api/settings", token=t, method="POST", body={})
    assert status == 400, body

    saved = json.loads((config_dir / "providers.json").read_text(encoding="utf-8"))
    assert saved["active"] == "groq"
    assert saved["roles"] == {"builder": "groq/llama-3.3-70b"}


def test_security_headers_host_validation_and_malformed_inputs(web):
    """Host allowlist, CSP frame-ancestors, non-ASCII token/budget, status path redaction."""
    import http.client
    from urllib.parse import urlparse

    parsed = urlparse(web["base"])
    host, port = parsed.hostname, parsed.port
    t = web["token"]

    # 1. Static index includes strict CSP with frame-ancestors 'none'
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.request("GET", "/")
    resp = conn.getresponse()
    csp = resp.getheader("Content-Security-Policy") or ""
    resp.read()
    conn.close()
    assert resp.status == 200
    assert "frame-ancestors 'none'" in csp
    assert "style-src 'self'" in csp
    assert "script-src 'self'" in csp

    # 2. Foreign Host header rejected (DNS rebinding guard)
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.request("GET", "/api/status", headers={"Host": "evil.example", "X-Unimatrix-Token": t})
    resp = conn.getresponse()
    resp.read()
    conn.close()
    assert resp.status == 403

    # 3. Non-ASCII token returns 401 cleanly (not 500)
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.putrequest("GET", "/api/status")
    conn.putheader("Host", f"{host}:{port}")
    conn.putheader("X-Unimatrix-Token", "bad-\xe9")
    conn.endheaders()
    resp = conn.getresponse()
    resp.read()
    conn.close()
    assert resp.status == 401

    # 4. Non-ASCII digit budget returns 400 cleanly (not 500)
    status, body = _request(web["base"], "/api/memory/resume?budget=%C2%B2", token=t)
    assert status == 400, body

    # 5. /api/status redacts absolute paths
    status, body = _request(web["base"], "/api/status", token=t)
    assert status == 200, body
    assert str(web["root"]) not in body
    if web["app"].vault is not None:
        assert str(web["app"].vault) not in body


# -- provider timeout: error detail, session recovery, manual retry ----------

class FlakyTransport:
    """Raise each queued failure, then return the success body."""

    def __init__(self, failures, body):
        self.failures = list(failures)
        self.body = body
        self.calls = 0

    def __call__(self, request, timeout):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return self.body


def _timeout_provider(transport):
    from harness.provider import Provider
    return Provider(api_key="test-key-1234567890", model="fake/model",
                    base_url="https://example.invalid/v1",
                    transport=transport, timeout=7)


def test_chat_timeout_error_then_manual_retry_recovers(web, monkeypatch):
    monkeypatch.setattr("harness.provider._CONNECT_RETRY_DELAY", 0)
    transport = FlakyTransport(
        [TimeoutError("slow upstream")],
        {"choices": [{"message": {"content": "recovered reply"}}]})
    provider = _timeout_provider(transport)
    monkeypatch.setattr(
        WebApp, "_provider_for",
        lambda self, binding=None: (provider, "fake/model"))
    status, body = _request(web["base"], "/api/sessions", token=web["token"],
                            method="POST", body={})
    assert status == 201
    session_id = json.loads(body)["id"]
    store = web["app"].session_store()

    status, body = _request(
        web["base"], "/api/chat", token=web["token"], method="POST",
        body={"session_id": session_id, "text": "ping the queen"})
    assert status == 200
    events = [json.loads(line) for line in body.splitlines() if line.strip()]
    err = events[-1]
    assert err["type"] == "error"
    assert err["kind"] == "timeout"
    assert err["timeout_seconds"] == 7
    assert err["retryable_manual"] is True
    assert "timed out" in err["message"]
    assert "test-key" not in body  # credential never reaches the browser
    assert transport.calls == 1  # read timeout: never auto-retried

    raw = store.load(session_id)
    assert [e["content"] for e in raw if e["type"] == "user"] == ["ping the queen"]
    errors = [e for e in raw if e["type"] == "error"]
    assert len(errors) == 1 and errors[0]["kind"] == "timeout"
    assert "test-key" not in json.dumps(raw)
    assert "role" not in errors[0]  # never enters provider prompts

    # The sanitized projection served on reload keeps the failure visible.
    status, body = _request(web["base"], f"/api/sessions/{session_id}",
                            token=web["token"])
    assert status == 200
    projected = [e for e in json.loads(body)["events"] if e["type"] == "error"]
    assert len(projected) == 1 and "timed out" in projected[0]["text"]
    assert "test-key" not in body

    # Manual retry resumes the same stored user event: no duplicate
    # history entry, exactly one more provider call.
    status, body = _request(
        web["base"], "/api/chat", token=web["token"], method="POST",
        body={"session_id": session_id, "text": "ping the queen", "retry": True})
    assert status == 200
    events = [json.loads(line) for line in body.splitlines() if line.strip()]
    assert events[-1]["type"] == "done"
    assert "recovered reply" in events[-1]["final"]
    assert transport.calls == 2
    raw = store.load(session_id)
    assert [e["content"] for e in raw if e["type"] == "user"] == ["ping the queen"]
    assert len([e for e in raw if e["type"] == "assistant"]) == 1

    # Retry after a completed turn is refused before any provider call.
    status, _ = _request(
        web["base"], "/api/chat", token=web["token"], method="POST",
        body={"session_id": session_id, "text": "ping the queen", "retry": True})
    assert status == 400
    assert transport.calls == 2


def test_error_events_never_enter_prompt():
    from harness.agent import build_messages
    messages = build_messages([
        {"type": "user", "role": "user", "content": "hi"},
        {"type": "error", "kind": "timeout", "message": "boom-detail"},
        {"type": "assistant", "role": "assistant", "content": "ok"},
    ])
    assert "boom-detail" not in json.dumps(messages)


def test_cancel_paths_and_resumed_turn(web):
    """Preset/mid-turn cancel makes no further provider/tool work; the
    interrupted turn then resumes without a duplicated user event."""
    from harness.agent import AgentError, run_agent
    from harness.provider import ProviderError, ToolCall
    from harness.agent import turn_state

    store = web["app"].session_store()

    def new_session():
        status, body = _request(web["base"], "/api/sessions",
                                token=web["token"], method="POST", body={})
        assert status == 201
        return json.loads(body)["id"]

    # Preset cancel: zero provider calls, nothing appended.
    fake = FakeProvider()
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(AgentError):
        run_agent(store, new_session(), "hello queen", fake, None,
                  cancel_event=cancelled, log=lambda line: None)
    assert fake.calls == []

    # Mid-turn cancel (during a tool-call response): dispatch never
    # starts, the turn is dangling, and resume completes it once.
    sid = new_session()
    mid_cancel = threading.Event()
    seen = {"n": 0}

    class CancellingProvider(FakeProvider):
        def complete(self, messages, tools=None):
            seen["n"] += 1
            self.calls.append(messages)
            if seen["n"] == 1:
                mid_cancel.set()
                return ProviderResponse(
                    content="", finish_reason="tool_calls",
                    tool_calls=[ToolCall(id="c1", name="noop", arguments={})])
            return ProviderResponse(content="resumed reply", tool_calls=[],
                                    finish_reason="stop")

    provider = CancellingProvider()
    with pytest.raises(AgentError):
        run_agent(store, sid, "do the thing", provider, None,
                  cancel_event=mid_cancel, log=lambda line: None)
    raw = store.load(sid)
    assert not any(e["type"] == "tool_result" for e in raw)
    assert turn_state(raw)["text"] == "do the thing"

    final = run_agent(store, sid, "do the thing", provider, None,
                      cancel_event=threading.Event(),
                      append_user=False, log=lambda line: None)
    assert final == "resumed reply"
    raw = store.load(sid)
    assert [e["content"] for e in raw if e["type"] == "user"] == ["do the thing"]

    # Provider timeout at agent level leaves the same recoverable tail.
    sid2 = new_session()
    timeouts = {"n": 0}

    class TimeoutOnceProvider(FakeProvider):
        def complete(self, messages, tools=None):
            timeouts["n"] += 1
            if timeouts["n"] == 1:
                raise ProviderError("provider request timed out after 7s",
                                    kind="timeout")
            return super().complete(messages, tools)

    provider2 = TimeoutOnceProvider()
    with pytest.raises(ProviderError):
        run_agent(store, sid2, "are you there", provider2, None,
                  log=lambda line: None)
    assert turn_state(store.load(sid2))["text"] == "are you there"
    final = run_agent(store, sid2, "are you there", provider2, None,
                      append_user=False, log=lambda line: None)
    assert "queen console" in final
    assert timeouts["n"] == 2
    raw = store.load(sid2)
    assert [e["content"] for e in raw if e["type"] == "user"] == ["are you there"]


# -- Step budgets: reserve, checkpoint, continuation -----------------------

class ScriptedProvider:
    """Plays back a fixed script of ProviderResponses/exceptions."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.session_header = None

    def contains_key(self, text):
        return False

    def complete(self, messages, tools=None):
        self.calls.append({"messages": [dict(m) for m in messages],
                           "tools": tools})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeRegistry:
    def __init__(self):
        self.dispatched = []

    def specs(self):
        return [{"type": "function",
                 "function": {"name": "noop", "parameters": {}}}]

    def dispatch(self, name, arguments):
        self.dispatched.append((name, arguments))
        return "ok-result"


def _tool_resp(call_id, name="noop"):
    from harness.provider import ToolCall
    return ProviderResponse(
        content="", finish_reason="tool_calls",
        tool_calls=[ToolCall(id=call_id, name=name, arguments={})])


def _final_resp(text="final report"):
    return ProviderResponse(content=text, tool_calls=[], finish_reason="stop")


def _budget_session(web):
    status, body = _request(web["base"], "/api/sessions",
                            token=web["token"], method="POST", body={})
    assert status == 201
    return json.loads(body)["id"]


def test_run_agent_default_max_steps_is_24(monkeypatch, tmp_path):
    import inspect

    from harness.agent import run_agent
    from harness.cli import _build_parser

    assert inspect.signature(run_agent).parameters["max_steps"].default == 24
    args = _build_parser().parse_args(["chat", "--prompt", "hi"])
    assert args.max_steps is None
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from harness.preferences import chat_max_steps
    assert chat_max_steps() == 24


def test_step_budget_reserve_forces_final_report(web):
    """With max_steps=4 the last 2 calls dispatch nothing, so the provider
    must produce its final report; progress tracks every step."""
    from harness.agent import run_agent

    store = web["app"].session_store()
    sid = _budget_session(web)
    provider = ScriptedProvider(
        [_tool_resp("c1"), _tool_resp("c2"), _final_resp()])
    registry = FakeRegistry()
    seen = []
    final = run_agent(store, sid, "gather evidence", provider, registry,
                      max_steps=4, log=None, on_progress=seen.append)
    assert final == "final report"
    assert len(provider.calls) == 3
    # The definitions stay (the provider's cache starts with them); nothing runs.
    assert provider.calls[2]["tools"] == provider.calls[0]["tools"]
    assert "no tool call will be executed" in provider.calls[2]["messages"][-1]["content"]
    assert [name for name, _ in registry.dispatched] == ["noop", "noop"]

    raw = store.load(sid)
    checkpoints = [e for e in raw if e["type"] == "checkpoint"]
    assert len(checkpoints) == 1
    assert checkpoints[0]["completed_tool_calls"] == ["c1", "c2"]
    assert checkpoints[0]["completed_tools"] == ["noop", "noop"]
    assert checkpoints[0]["step"] == 2 and checkpoints[0]["max_steps"] == 4

    steps = [p["step"] for p in seen]
    assert steps == sorted(steps) and steps[0] == 0 and steps[-1] == 3
    assert [p["phase"] for p in seen][0] == "start"
    assert seen[-1]["phase"] == "done"
    assert any(p["phase"] == "reserve" for p in seen)
    assert all(p["max_steps"] == 4 for p in seen)


def test_step_budget_exhaustion_continues_without_repeating(web):
    """Provider asking for tools inside reserve raises the continuable
    StepBudgetExhausted: the recorded call is NOT dispatched, and the
    resumed turn is told which operations already completed."""
    from harness.agent import StepBudgetExhausted, run_agent

    store = web["app"].session_store()
    sid = _budget_session(web)
    provider = ScriptedProvider(
        [_tool_resp("c1"), _tool_resp("c2"), _tool_resp("c3"), _tool_resp("c4"),
         _final_resp("continued report")])
    registry = FakeRegistry()
    with pytest.raises(StepBudgetExhausted) as excinfo:
        run_agent(store, sid, "assimilate evidence", provider, registry,
                  max_steps=4, log=None)
    assert excinfo.value.steps_used == 4
    assert excinfo.value.max_steps == 4
    # c3 was refused with the reason, once; c4 ended the turn.
    assert "tools are closed" in json.dumps(provider.calls[3]["messages"])
    assert [name for name, _ in registry.dispatched] == ["noop", "noop"]

    raw = store.load(sid)
    checkpoints = [e for e in raw if e["type"] == "checkpoint"]
    assert len(checkpoints) == 1
    assert checkpoints[0]["completed_tool_calls"] == ["c1", "c2"]

    final = run_agent(store, sid, "assimilate evidence", provider, registry,
                      max_steps=4, append_user=False, log=None)
    assert final == "continued report"
    # Nothing dispatched twice; the refused c3 and c4 were never run either.
    assert [name for name, _ in registry.dispatched] == ["noop", "noop"]
    resume_messages = provider.calls[4]["messages"]
    joined = "\n".join(str(m.get("content") or "") for m in resume_messages)
    assert "do not repeat" in joined
    assert "noop" in joined
    raw = store.load(sid)
    assert [e["content"] for e in raw if e["type"] == "user"] == [
        "assimilate evidence"]


def _seed_groq_profile(web, chat_max_steps_marker=None):
    config_dir = web["root"] / "config" / "unimatrix"
    config_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "active": "groq",
        "profiles": {"groq": {
            "url": "https://api.groq.com/openai/v1", "auth": FAKE_AUTH,
            "model": "llama-3.3-70b",
            "models": ["llama-3.3-70b", "llama-3.1-8b"]}},
        "roles": {},
    }
    if chat_max_steps_marker is not None:
        data["chat_max_steps"] = chat_max_steps_marker
    (config_dir / "providers.json").write_text(
        json.dumps(data), encoding="utf-8")
    return config_dir / "providers.json"


def _settings_body(chat_max_steps=None):
    body = {"active": "groq",
            "profiles": {"groq": {
                "url": "https://api.groq.com/openai/v1",
                "model": "llama-3.3-70b",
                "models": ["llama-3.3-70b", "llama-3.1-8b"]}},
            "roles": {}}
    if chat_max_steps is not None:
        body["chat_max_steps"] = chat_max_steps
    return body


def test_settings_chat_max_steps(web):
    t = web["token"]
    path = _seed_groq_profile(web)  # old-format file: no chat_max_steps

    status, body = _request(web["base"], "/api/settings", token=t)
    assert status == 200, body
    assert json.loads(body)["chat_max_steps"] == 24  # default applies

    status, body = _request(web["base"], "/api/settings", token=t,
                            method="POST", body=_settings_body(48))
    assert status == 200, body
    assert json.loads(body)["chat_max_steps"] == 48
    assert json.loads(path.read_text(encoding="utf-8"))["chat_max_steps"] == 48

    for bad in (7, 201, "48", True, 48.5):
        status, body = _request(web["base"], "/api/settings", token=t,
                                method="POST", body=_settings_body(bad))
        assert status == 400, (bad, body)
    assert json.loads(path.read_text(encoding="utf-8"))["chat_max_steps"] == 48


def test_preferences_chat_max_steps_unit(web):
    from harness import preferences
    from harness.provider import ProviderConfigError

    # Old-format file (no key) still loads; default applies on read.
    _seed_groq_profile(web)
    loaded = preferences.load()
    assert loaded.get("chat_max_steps", preferences.CHAT_MAX_STEPS_DEFAULT) == 24

    data = dict(loaded, chat_max_steps=48)
    preferences.save(data, loaded)
    assert preferences.load()["chat_max_steps"] == 48

    for bad in (7, True, "x"):
        with pytest.raises(ProviderConfigError):
            preferences.save(dict(data, chat_max_steps=bad),
                             preferences.load())
    assert preferences.load()["chat_max_steps"] == 48


def test_chat_step_budget_continue_flow(web, monkeypatch):
    """End-to-end: progress events stream, budget exhaustion is a
    continuable terminal event (not an error), and Continue resumes
    the same user turn exactly once."""
    provider = ScriptedProvider(
        [_tool_resp(f"c{i}") for i in range(1, 9)]
        + [_final_resp("continued report")])
    monkeypatch.setattr(
        WebApp, "_provider_for",
        lambda self, binding=None: (provider, "fake/model"))
    store = web["app"].session_store()
    sid = _budget_session(web)

    status, body = _request(web["base"], "/api/chat", token=web["token"],
                            method="POST",
                            body={"session_id": sid,
                                  "text": "assimilate the balatro evidence",
                                  "max_steps": 8})
    assert status == 200, body
    events = [json.loads(line) for line in body.splitlines() if line.strip()]
    progress = [e for e in events if e["type"] == "progress"]
    assert progress and progress[-1]["step"] == 8
    assert progress[-1]["max_steps"] == 8
    assert progress[-1]["remaining"] == 0
    assert events[-1]["type"] == "budget"
    assert events[-1]["continuable"] is True
    assert events[-1]["steps_used"] == 8 and events[-1]["max_steps"] == 8
    assert not any(e["type"] == "error" for e in events)
    assert len(provider.calls) == 8

    status, body = _request(web["base"], "/api/chat", token=web["token"],
                            method="POST",
                            body={"session_id": sid, "text": "",
                                  "continue": True})
    assert status == 200, body
    events = [json.loads(line) for line in body.splitlines() if line.strip()]
    assert events[-1]["type"] == "done"
    assert events[-1]["final"] == "continued report"
    assert len(provider.calls) == 9

    raw = store.load(sid)
    assert [e["content"] for e in raw if e["type"] == "user"] == [
        "assimilate the balatro evidence"]
    assert len([e for e in raw if e["type"] == "checkpoint"]) == 1

    # Nothing dangling anymore: continuation is refused, no billable call.
    status, body = _request(web["base"], "/api/chat", token=web["token"],
                            method="POST",
                            body={"session_id": sid, "text": "",
                                  "continue": True})
    assert status == 400, body
    assert len(provider.calls) == 9

    # Invalid per-request overrides are refused before any provider call.
    for bad in (7, "8"):
        status, body = _request(web["base"], "/api/chat", token=web["token"],
                                method="POST",
                                body={"session_id": sid, "text": "again",
                                      "max_steps": bad})
        assert status == 400, (bad, body)
    assert len(provider.calls) == 9
