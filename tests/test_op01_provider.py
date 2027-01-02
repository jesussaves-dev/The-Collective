"""Provider telemetry parsing (OP01 slice: provider).

Offline only: transports are faked, SessionStore roots are pytest
``tmp_path``.  No network, no credentials.
"""

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from harness.provider import (
    Provider,
    ProviderConfigError,
    ProviderError,
    ProviderResponse,
)

SECRET = "sk-test-secret-never-leak"
ALLOWED_KEYS = {
    "model", "prompt_tokens", "completion_tokens",
    "cached_tokens", "cost", "context_window",
}


@pytest.fixture
def env_keys(monkeypatch):
    monkeypatch.setenv("UNIMATRIX_API_KEY", SECRET)
    monkeypatch.setenv("UNIMATRIX_MODEL", "request-model")
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv("UNIMATRIX_BASE_URL", raising=False)
    return monkeypatch


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        return self.responses.pop(0)


def payload(**extra):
    body = {
        "choices": [{
            "message": {"content": "ok", "tool_calls": []},
            "finish_reason": "stop",
        }]
    }
    body.update(extra)
    return body


def complete_one(env_keys, body, **kwargs):
    provider = Provider(transport=FakeTransport([body]), **kwargs)
    return provider.complete([{"role": "user", "content": "hi"}])


def test_full_telemetry_from_response_model_usage_details_and_cost(env_keys):
    result = complete_one(env_keys, payload(
        model="served-model",
        context_window=200000,
        usage={
            "prompt_tokens": 120,
            "completion_tokens": 30,
            "total_tokens": 150,
            "prompt_tokens_details": {"cached_tokens": 40, "audio_tokens": 9},
            "cost": 0.0015,
            "api_key": SECRET,
        },
        api_key=SECRET,
        headers={"Authorization": f"Bearer {SECRET}"},
    ))
    assert result.telemetry == {
        "model": "served-model",
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "cached_tokens": 40,
        "cost": 0.0015,
        "context_window": 200000,
    }
    assert set(result.telemetry) <= ALLOWED_KEYS
    assert SECRET not in json.dumps(result.telemetry)


def test_model_falls_back_to_request_model(env_keys):
    result = complete_one(env_keys, payload(
        usage={"prompt_tokens": 1, "completion_tokens": 2},
    ))
    assert result.telemetry["model"] == "request-model"

    explicit = complete_one(env_keys, payload(), model="override-model")
    assert explicit.telemetry["model"] == "override-model"

    blank = complete_one(env_keys, payload(model="  ", usage={}))
    assert blank.telemetry["model"] == "request-model"


def test_no_usage_reports_only_known_model(env_keys):
    result = complete_one(env_keys, payload())
    assert result.telemetry == {"model": "request-model"}


def test_unknowns_and_invalid_values_are_omitted_not_fabricated(env_keys):
    result = complete_one(env_keys, payload(
        usage={
            "prompt_tokens": "120",
            "completion_tokens": True,
            "prompt_tokens_details": {"cached_tokens": -5},
            "cost": "0.01",
            "context_window": 12.5,
        },
    ))
    assert result.telemetry == {"model": "request-model"}


def test_non_finite_cost_omitted_and_integral_float_counts_normalized(env_keys):
    result = complete_one(env_keys, payload(
        usage={
            "prompt_tokens": 10.0,
            "completion_tokens": 3.0,
            "prompt_tokens_details": {"cached_tokens": 0},
            "cost": math.inf,
        },
        context_window=128000.0,
    ))
    assert result.telemetry == {
        "model": "request-model",
        "prompt_tokens": 10,
        "completion_tokens": 3,
        "cached_tokens": 0,
        "context_window": 128000,
    }
    assert isinstance(result.telemetry["prompt_tokens"], int)


def test_cost_and_context_window_accept_reported_alternate_locations(env_keys):
    top_cost = complete_one(env_keys, payload(cost=2))
    assert top_cost.telemetry["cost"] == 2.0

    usage_ctx = complete_one(env_keys, payload(
        usage={"prompt_tokens": 7, "context_length": 32000},
    ))
    assert usage_ctx.telemetry["context_window"] == 32000
    assert usage_ctx.telemetry["prompt_tokens"] == 7


def test_cached_tokens_indirect_sources_and_zero(env_keys):
    by_hit = complete_one(env_keys, payload(
        usage={"prompt_tokens": 50, "prompt_cache_hit_tokens": 20},
    ))
    assert by_hit.telemetry["cached_tokens"] == 20


def test_provider_response_telemetry_defaults_empty_and_independent():
    first = ProviderResponse(content="a")
    second = ProviderResponse(content="b")
    assert first.telemetry == {}
    first.telemetry["model"] = "mutated"
    assert second.telemetry == {}


def test_agent_persists_telemetry_on_assistant_event_only(env_keys, tmp_path):
    """UI exposure path: real Provider -> run_agent -> assistant event.

    latest_telemetry/latest_usage read it back; build_messages must not
    echo telemetry into provider-visible prompt messages.
    """
    from harness.agent import build_messages, run_agent
    from harness.sessions import SessionStore
    from harness.tools import ToolRegistry

    store = SessionStore(tmp_path)
    provider = Provider(transport=FakeTransport([payload(
        model="served-model",
        usage={
            "prompt_tokens": 11,
            "completion_tokens": 4,
            "prompt_tokens_details": {"cached_tokens": 6},
            "cost": 0.0002,
        },
        context_window=100000,
    )]))
    text = run_agent(store, "s1", "hi", provider, ToolRegistry(), log=lambda _m: None)
    assert text == "ok"

    expected = {
        "model": "served-model",
        "prompt_tokens": 11,
        "completion_tokens": 4,
        "cached_tokens": 6,
        "cost": 0.0002,
        "context_window": 100000,
    }
    assistant = [e for e in store.load("s1") if e.get("type") == "assistant"]
    assert assistant[-1]["telemetry"] == expected
    assert store.latest_telemetry("s1") == expected
    assert store.latest_usage("s1") == expected
    prompt_text = json.dumps(build_messages(store.load("s1")))
    assert "prompt_tokens" not in prompt_text
    assert "served-model" not in prompt_text


# -- timeout taxonomy, configurability, bounded retry ----------------------

import urllib.error

import harness.provider as provider_mod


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


@pytest.fixture(autouse=False)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(provider_mod, "_CONNECT_RETRY_DELAY", 0)


def test_read_timeout_classified_and_never_auto_retried(env_keys, no_retry_delay):
    transport = FlakyTransport([TimeoutError("timed out")], payload())
    provider = Provider(transport=transport, timeout=7)
    with pytest.raises(ProviderError) as info:
        provider.complete([{"role": "user", "content": "hi"}])
    assert info.value.kind == "timeout"
    assert transport.calls == 1  # no duplicate billable request
    assert "timed out after 7s" in str(info.value)
    assert SECRET not in str(info.value)


def test_urlerror_close_timeout_classified_as_timeout(env_keys, no_retry_delay):
    transport = FlakyTransport(
        [urllib.error.URLError(TimeoutError("timed out"))], payload())
    provider = Provider(transport=transport, timeout=7)
    with pytest.raises(ProviderError) as info:
        provider.complete([{"role": "user", "content": "hi"}])
    assert info.value.kind == "timeout"
    assert transport.calls == 1


def test_connect_failure_retried_once_then_succeeds(env_keys, no_retry_delay):
    transport = FlakyTransport(
        [urllib.error.URLError(ConnectionRefusedError("refused"))], payload())
    provider = Provider(transport=transport, timeout=7)
    result = provider.complete([{"role": "user", "content": "hi"}])
    assert transport.calls == 2  # request never reached the provider: safe
    assert result.content == "ok"


def test_connect_failure_retry_is_bounded(env_keys, no_retry_delay):
    transport = FlakyTransport(
        [urllib.error.URLError(ConnectionRefusedError("refused"))] * 5, payload())
    provider = Provider(transport=transport, timeout=7)
    with pytest.raises(ProviderError) as info:
        provider.complete([{"role": "user", "content": "hi"}])
    assert info.value.kind == "connect"
    assert transport.calls == 2  # exactly one retry, never unbounded


def test_timeout_default_env_and_explicit_precedence(env_keys, monkeypatch):
    monkeypatch.delenv("UNIMATRIX_PROVIDER_TIMEOUT", raising=False)
    assert Provider(transport=FlakyTransport([], payload())).timeout == 300.0
    monkeypatch.setenv("UNIMATRIX_PROVIDER_TIMEOUT", "120")
    assert Provider(transport=FlakyTransport([], payload())).timeout == 120.0
    explicit = Provider(transport=FlakyTransport([], payload()), timeout=7)
    assert explicit.timeout == 7.0  # explicit arg beats env


@pytest.mark.parametrize("bad", ["abc", "2", "9999", "nan"])
def test_timeout_invalid_values_fail_closed(env_keys, monkeypatch, bad):
    monkeypatch.setenv("UNIMATRIX_PROVIDER_TIMEOUT", bad)
    with pytest.raises(ProviderConfigError):
        Provider(transport=FlakyTransport([], payload()))
