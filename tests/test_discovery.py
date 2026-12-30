"""Loopback tests for harness.discovery (real HTTP server, no external net)."""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from harness.discovery import MAX_MODEL_ID_LENGTH, discover, valid_model
from harness.provider import ProviderConfigError, ProviderError

SECRET = "sk-test-secret-never-leak-1234567890"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass

    def do_GET(self):
        state = self.server.state
        state["requests"].append(
            {
                "method": self.command,
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
            }
        )
        behavior = self.server.behavior
        try:
            if behavior.get("delay"):
                time.sleep(behavior["delay"])
            redirect = behavior.get("redirect")
            if redirect is not None:
                target = redirect(self.server) if callable(redirect) else redirect
                # Only redirect the canonical models path; final target serves body.
                if self.path.split("?")[0] not in behavior.get("redirect_skip_paths", ()):
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            body = behavior.get("body", b'{"data": []}')
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(behavior.get("status", 200))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for name, value in behavior.get("headers", {}).items():
                self.send_header(name, value)
            self.end_headers()
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


@pytest.fixture
def make_server():
    servers = []

    def factory(behavior=None):
        server = _Server(("127.0.0.1", 0), _Handler)
        server.behavior = dict(behavior or {})
        server.state = {"requests": []}
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.02), daemon=True
        )
        thread.start()
        servers.append(server)
        host, port = server.server_address[:2]
        return server, f"http://{host}:{port}"

    yield factory
    for server in servers:
        server.shutdown()
        server.server_close()


def models_body(ids):
    return json.dumps(
        {"object": "list", "data": [{"id": m, "object": "model"} for m in ids]}
    )


# ---------------------------------------------------------------- valid_model

VALID_MODELS = [
    "gpt-4o",
    "gpt-4o-mini-2024-07-18",
    "claude-3.5-sonnet",
    "anthropic/claude-sonnet-4-5",
    "meta-llama/Llama-3.1-8B-Instruct",
    "llama3.1:8b",
    "deepseek/deepseek-chat:free",
    "openai/gpt-5",
    "model_1",
    "a",
    "1model",
    "x" * MAX_MODEL_ID_LENGTH,
]

INVALID_MODELS = [
    "",
    " ",
    " gpt-4o",
    "gpt-4o ",
    "gpt 4o",
    "gpt\t4o",
    "gpt\n4o",
    None,
    123,
    True,
    ["gpt-4o"],
    {"id": "gpt-4o"},
    "x" * (MAX_MODEL_ID_LENGTH + 1),
    "../etc",
    "a//b",
    "/model",
    "model/",
    "-model",
    "model-",
    ".model",
    "model.",
    "a..b",
    "a/../b",
    "a/./b",
    "model\\path",
    "model;rm",
    "model$VAR",
    "model'quote",
    'model"quote',
    "model<tag>",
    "model|pipe",
    "model*glob",
    "model::tag",
    "a/:b",
    "@model",
    "model@",
    "model:",
    "gpt-4o\nAuthorization: Bearer leaked",
]


@pytest.mark.parametrize("value", VALID_MODELS)
def test_valid_model_accepts_safe_ids(value):
    assert valid_model(value) is True


@pytest.mark.parametrize("value", INVALID_MODELS)
def test_valid_model_rejects_unsafe_ids(value):
    assert valid_model(value) is False


# ------------------------------------------------------------------- success

def test_discover_sorts_dedupes_and_filters_unsafe_or_secret_ids(make_server):
    payload = {
        "object": "list",
        "data": [
            {"id": "zeta-model"},
            {"id": "alpha/model-1"},
            {"id": "zeta-model"},
            {"id": "gpt-4o"},
            {"id": "bad id with spaces"},
            {"id": "bad\nid"},
            {"id": ""},
            {"id": 123},
            {"id": None},
            {"name": "no-id-here"},
            "plain-string-model",
            {"id": SECRET},
            {"id": f"prefix-{SECRET}-suffix"},
            {"id": "../traversal"},
            {"id": "-flag-like"},
            {"id": "x" * (MAX_MODEL_ID_LENGTH + 1)},
            42,
            None,
            ["nested"],
        ],
    }
    server, base = make_server({"body": json.dumps(payload)})
    result = discover(f"{base}/v1/", SECRET)
    assert result == ["alpha/model-1", "gpt-4o", "plain-string-model", "zeta-model"]
    assert SECRET not in json.dumps(result)
    assert len(server.state["requests"]) == 1
    request = server.state["requests"][0]
    assert request["method"] == "GET"
    assert request["path"] == "/v1/models"
    assert request["authorization"] == f"Bearer {SECRET}"


def test_discover_empty_list_is_valid(make_server):
    server, base = make_server({"body": models_body([])})
    assert discover(base, SECRET) == []


def test_discover_base_without_path_and_trailing_slash(make_server):
    server, base = make_server({"body": models_body(["b-model", "a-model"])})
    assert discover(base + "/", SECRET) == ["a-model", "b-model"]
    assert server.state["requests"][0]["path"] == "/models"


def test_discover_same_origin_redirect_is_followed(make_server):
    server, base = make_server(
        {
            "redirect": "/v1/models-final",
            "redirect_skip_paths": ("/v1/models-final",),
            "body": models_body(["redirected-model"]),
        }
    )
    assert discover(f"{base}/v1", SECRET) == ["redirected-model"]
    paths = [r["path"] for r in server.state["requests"]]
    assert paths == ["/v1/models", "/v1/models-final"]


# --------------------------------------------------------------------- errors

@pytest.mark.parametrize("status, fragment", [
    (401, "API key"),
    (403, "API key"),
    (404, "base URL"),
    (429, "rate limited"),
    (500, "unavailable"),
    (503, "unavailable"),
])
def test_discover_http_errors_are_fixed_and_secret_free(make_server, status, fragment):
    body = json.dumps({"error": f"echo {SECRET} and attacker details"})
    server, base = make_server({"status": status, "body": body})
    with pytest.raises(ProviderError) as excinfo:
        discover(f"{base}/v1", SECRET)
    assert excinfo.value.status == status
    assert fragment in str(excinfo.value)
    assert SECRET not in str(excinfo.value)
    assert "attacker" not in str(excinfo.value)


def test_discover_cross_origin_redirect_is_refused_without_leaking(make_server):
    victim, victim_base = make_server({"body": models_body(["victim-model"])})
    attacker, attacker_base = make_server(
        {
            "redirect": f"{victim_base}/steal?key={SECRET}",
            "body": models_body(["should-not-be-fetched"]),
        }
    )
    with pytest.raises(ProviderError) as excinfo:
        discover(f"{attacker_base}/v1", SECRET)
    assert SECRET not in str(excinfo.value)
    assert victim.state["requests"] == []


def test_discover_invalid_json_is_fixed_and_secret_free(make_server):
    server, base = make_server({"body": f"not json {{{SECRET} broken"})
    with pytest.raises(ProviderError) as excinfo:
        discover(base, SECRET)
    assert "invalid JSON" in str(excinfo.value)
    assert SECRET not in str(excinfo.value)


@pytest.mark.parametrize("body", [
    "",
    " ",
    "null",
    "123",
    '"just-a-string"',
    json.dumps(["a-model"]),
    json.dumps({"object": "list"}),
    json.dumps({"data": {"id": "a-model"}}),
    json.dumps({"data": "a-model"}),
    json.dumps({"models": [{"id": "a-model"}]}),
])
def test_discover_malformed_envelopes_raise_fixed_error(make_server, body):
    server, base = make_server({"body": body})
    with pytest.raises(ProviderError) as excinfo:
        discover(base, SECRET)
    assert SECRET not in str(excinfo.value)


def test_discover_oversized_response_is_rejected(make_server):
    big = json.dumps({"data": [{"id": "a-model"}, {"id": "pad-" + "x" * (2 * 1024 * 1024)}]})
    server, base = make_server({"body": big})
    with pytest.raises(ProviderError) as excinfo:
        discover(base, SECRET)
    assert "oversized" in str(excinfo.value)
    assert SECRET not in str(excinfo.value)


def test_discover_connection_refused_is_secret_free(make_server):
    server, base = make_server({"body": models_body(["a-model"])})
    server.shutdown()
    server.server_close()
    with pytest.raises(ProviderError) as excinfo:
        discover(base, SECRET, timeout=2.0)
    assert SECRET not in str(excinfo.value)
    assert "base URL" in str(excinfo.value)


def test_discover_timeout_is_bounded_and_actionable(make_server):
    server, base = make_server({"delay": 2.0, "body": models_body(["a-model"])})
    started = time.monotonic()
    with pytest.raises(ProviderError) as excinfo:
        discover(base, SECRET, timeout=0.2)
    assert time.monotonic() - started < 1.5
    assert "timed out" in str(excinfo.value)
    assert SECRET not in str(excinfo.value)


# --------------------------------------------------------------------- config

@pytest.mark.parametrize("bad_key", ["", "   ", None, 123, "white space key", "tab\tkey-secret", f"prefix {SECRET}"])
def test_discover_rejects_bad_api_key_without_echo(make_server, bad_key):
    server, base = make_server({"body": models_body(["a-model"])})
    with pytest.raises(ProviderConfigError) as excinfo:
        discover(base, bad_key)
    assert server.state["requests"] == []
    if isinstance(bad_key, str) and bad_key.strip():
        assert bad_key.strip() not in str(excinfo.value)


@pytest.mark.parametrize("bad_base", [
    "",
    "   ",
    None,
    123,
    "not-a-url",
    "http://example.com/v1",
    "ftp://127.0.0.1/v1",
    f"http://user:pass@127.0.0.1:9/v1",
    "https://exa mple.com/v1",
    "http://127.0.0.1:9/v1?token=secret",
    "http://127.0.0.1:9/v1#fragment",
])
def test_discover_rejects_bad_base_url_without_request(make_server, bad_base):
    server, base = make_server({"body": models_body(["a-model"])})
    with pytest.raises(ProviderConfigError) as excinfo:
        discover(bad_base, SECRET)
    assert server.state["requests"] == []
    assert SECRET not in str(excinfo.value)
    assert "pass" not in str(excinfo.value)


@pytest.mark.parametrize("bad_timeout", [0, -1, float("inf"), float("nan"), "5", True, None])
def test_discover_rejects_bad_timeout(make_server, bad_timeout):
    server, base = make_server({"body": models_body(["a-model"])})
    with pytest.raises(ProviderConfigError):
        discover(base, SECRET, timeout=bad_timeout)
    assert server.state["requests"] == []
