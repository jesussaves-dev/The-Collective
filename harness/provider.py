"""OpenAI-compatible chat-completions provider (stdlib only).

Configuration (environment, resolved at construction; fail closed):

* base URL: ``UNIMATRIX_BASE_URL`` or :data:`DEFAULT_BASE_URL`
  (``https://opencode.ai/inference/go/v1``)
* api key: ``UNIMATRIX_API_KEY`` or ``OPENCODE_API_KEY`` (required, non-empty)
* model: ``UNIMATRIX_MODEL`` (required, non-empty)

A missing key/model raises :class:`ProviderConfigError` naming the
environment variable (never its value) before any request is made.
There is no fallback key/model.

The network transport is injectable: ``transport(request_dict, timeout)``
must return the decoded JSON response dict.  Tests inject a fake
transport so no network is touched.  The default transport POSTs to
``{base_url}/chat/completions`` with an ``Authorization: Bearer`` header
via :mod:`urllib.request`.  The api key is never included in error
messages or logs.
"""

from __future__ import annotations

import json
import math
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

__all__ = [
    "DEFAULT_BASE_URL",
    "ProviderConfigError",
    "ProviderError",
    "ToolCall",
    "ProviderResponse",
    "Provider",
    "OpenAICompatibleProvider",
    "load_config",
]

DEFAULT_BASE_URL = "https://opencode.ai/inference/go/v1"
USER_AGENT = "Unimatrix/1.0"

Transport = Callable[[dict, float], dict]


class ProviderConfigError(Exception):
    """Required provider configuration is missing/invalid (fail closed)."""


class ProviderError(Exception):
    """A provider request failed. ``status`` is the HTTP status if any.

    ``kind`` classifies the failure without leaking transport details:
    ``timeout`` (no complete response within the socket timeout; the
    provider may still have processed the request), ``connect`` (DNS or
    connection refused — the request never reached the provider, so one
    bounded retry is safe), ``http``, ``transport``, ``invalid_response``
    or ``credential_echo``.
    """

    def __init__(self, message: str, status: Optional[int] = None,
                 kind: str = "transport"):
        super().__init__(message)
        self.status = status
        self.kind = kind


DEFAULT_TIMEOUT = 30.0
MIN_TIMEOUT = 5.0
MAX_TIMEOUT = 600.0
_TIMEOUT_ENV = "UNIMATRIX_PROVIDER_TIMEOUT"
_CONNECT_RETRY_DELAY = 0.5


def resolve_timeout(value: Optional[float] = None,
                    environ: Optional[dict] = None) -> float:
    """Effective socket timeout: explicit arg > env > default.

    The value is a per-operation socket timeout (connect and each read),
    in seconds, valid range 5..600.  An invalid env/explicit value raises
    :class:`ProviderConfigError` (fail closed, never silently clamped).
    """
    raw: Any = value
    if raw is None:
        sources = []
        if environ is not None:
            sources.append(environ)
        sources.append(os.environ)
        for source in sources:
            raw = source.get(_TIMEOUT_ENV)
            if raw is not None:
                break
    if raw is None:
        return DEFAULT_TIMEOUT
    try:
        timeout = float(raw)
    except (TypeError, ValueError):
        raise ProviderConfigError(
            f"{_TIMEOUT_ENV} must be a number of seconds "
            f"between {MIN_TIMEOUT:g} and {MAX_TIMEOUT:g}"
        ) from None
    if not (MIN_TIMEOUT <= timeout <= MAX_TIMEOUT) or not math.isfinite(timeout):
        raise ProviderConfigError(
            f"{_TIMEOUT_ENV} must be between {MIN_TIMEOUT:g} and "
            f"{MAX_TIMEOUT:g} seconds"
        )
    return timeout


def _classify_transport_error(exc: BaseException, timeout: float) -> ProviderError:
    """Map a transport exception to a sanitized ProviderError by type only.

    Exception text is never interpolated: it may embed the Authorization
    header.  ``connect`` failures (refused/DNS) mean the request never
    reached the provider — the only kind safe to retry automatically.
    """
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return ProviderError(
            f"provider request timed out after {timeout:g}s with no "
            "complete response (the provider may still have processed "
            "the request)",
            kind="timeout",
        )
    if isinstance(reason, (ConnectionRefusedError, socket.gaierror)):
        return ProviderError(
            "provider could not be reached (connection refused or DNS failure)",
            kind="connect",
        )
    return ProviderError(
        f"provider transport failed ({type(exc).__name__})", kind="transport"
    )


@dataclass
class ToolCall:
    """One normalized tool call from a completion."""

    id: str
    name: str
    arguments: dict = field(default_factory=dict)
    arguments_raw: str = ""
    arguments_error: Optional[str] = None


@dataclass
class ProviderResponse:
    """Parsed result of one chat completion.

    ``telemetry`` is an allowlisted dict of provider-reported usage
    facts (see :func:`_extract_telemetry`): ``model``,
    ``prompt_tokens``, ``completion_tokens``, ``cached_tokens``,
    ``cost`` and ``context_window`` — present only when the provider
    actually reported them.  It never carries credentials or arbitrary
    provider metadata, and the agent records it on the assistant event
    (``event["telemetry"]``) for UI display without echoing it into
    prompt messages.
    """

    content: Optional[str] = None
    tool_calls: list = field(default_factory=list)
    finish_reason: Optional[str] = None
    telemetry: dict = field(default_factory=dict)


def _env_value(environ: dict, *names: str) -> Optional[str]:
    for name in names:
        value = environ.get(name)
        if value is not None and str(value).strip() != "":
            return str(value)
    return None


def load_config(
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    environ: Optional[dict] = None,
) -> tuple:
    """Resolve ``(base_url, api_key, model)`` or raise ProviderConfigError."""
    env = os.environ if environ is None else environ
    resolved_key = (api_key.strip() if isinstance(api_key, str) else api_key) or _env_value(
        env, "UNIMATRIX_API_KEY", "OPENCODE_API_KEY"
    )
    if not resolved_key or not str(resolved_key).strip():
        raise ProviderConfigError(
            "missing required environment variable: "
            "UNIMATRIX_API_KEY (or OPENCODE_API_KEY)"
        )
    resolved_key = str(resolved_key).strip()
    if any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in resolved_key):
        raise ProviderConfigError(
            "invalid UNIMATRIX_API_KEY (or OPENCODE_API_KEY): "
            "contains whitespace/control characters"
        )
    resolved_model = (model.strip() if isinstance(model, str) else model) or _env_value(env, "UNIMATRIX_MODEL")
    if not resolved_model or not str(resolved_model).strip():
        raise ProviderConfigError(
            "missing required environment variable: UNIMATRIX_MODEL"
        )
    resolved_model = str(resolved_model).strip()
    if _matches_key(resolved_model, resolved_key):
        raise ProviderConfigError("invalid model: remove the credential")
    resolved_base = (
        (base_url.strip() if isinstance(base_url, str) else base_url)
        or _env_value(env, "UNIMATRIX_BASE_URL")
        or DEFAULT_BASE_URL
    )
    resolved_base = _validate_base_url(str(resolved_base))
    return resolved_base.rstrip("/"), resolved_key, resolved_model


def _matches_key(value, key):
    return value == key or (len(key) >= 4 and key in value)


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def is_loopback(url: str) -> bool:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower() in _LOOPBACK_HOSTS
    except ValueError:
        return False


def offline(environ=None) -> bool:
    """Rehearsal: no request may leave this machine. Asked for by
    UNIMATRIX_OFFLINE, or by an UNIMATRIX_BASE_URL that is loopback."""
    env = os.environ if environ is None else environ
    return bool(str(env.get("UNIMATRIX_OFFLINE") or "").strip()) or is_loopback(
        str(env.get("UNIMATRIX_BASE_URL") or "").strip())


def open_url(req: urllib.request.Request, timeout: float):
    """The one way out to a provider. Offline, anything but loopback is
    refused here, before a connection is made, and no proxy is used."""
    handlers: list = [_NoCrossOriginRedirect()]
    if offline():
        if not is_loopback(req.full_url):
            raise ProviderError("offline: refused to contact a provider that is not on this machine "
                                "(UNIMATRIX_OFFLINE or a loopback UNIMATRIX_BASE_URL is set)", kind="connect")
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(req, timeout=timeout)


def _validate_base_url(base: str) -> str:
    """HTTPS required (loopback HTTP allowed for local dev); no userinfo."""
    if any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in base):
        raise ProviderConfigError("invalid UNIMATRIX_BASE_URL: contains whitespace/control characters")
    try:
        parts = urllib.parse.urlparse(base)
        if parts.port == 0:
            raise ValueError
    except ValueError:
        raise ProviderConfigError("invalid UNIMATRIX_BASE_URL: check host and port") from None
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ProviderConfigError("invalid UNIMATRIX_BASE_URL: must be an https URL with a host")
    if parts.username is not None:
        raise ProviderConfigError("invalid UNIMATRIX_BASE_URL: userinfo is not allowed")
    if parts.scheme == "http" and parts.hostname.lower() not in _LOOPBACK_HOSTS:
        raise ProviderConfigError("invalid UNIMATRIX_BASE_URL: http is only allowed for loopback hosts")
    return base


class _NoCrossOriginRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects that would forward Authorization to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        def origin(url):
            p = urllib.parse.urlparse(url)
            return (p.scheme, p.hostname, p.port)
        if origin(newurl) != origin(req.full_url):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _telemetry_int(value: Any) -> Optional[int]:
    """Valid non-negative token count as int, else None (omit).

    Bools are rejected (``True`` is not a count of 1); integral floats
    reported by some providers are normalized; strings and other
    non-numeric values are never coerced into a fabricated count.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and math.isfinite(value) and value >= 0:
        return int(value) if value.is_integer() else None
    return None


def _telemetry_cost(value: Any) -> Optional[float]:
    """Provider-reported numeric cost, else None (omit)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def _telemetry_model(value: Any) -> Optional[str]:
    """Non-empty whitespace-stripped model name without controls, else None."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        return None
    return cleaned


def _first_valid(sources: list, keys: tuple, convert) -> Any:
    """First convertible value for ``keys`` across source dicts, else None."""
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key in keys:
            if key in source:
                converted = convert(source[key])
                if converted is not None:
                    return converted
    return None


def _extract_telemetry(response: dict, request_model: Optional[str] = None) -> dict:
    """Allowlisted provider-reported telemetry from a completion payload.

    Keys (omitted when unreported/invalid — never fabricated):

    * ``model``: response ``model``, falling back to the request model.
    * ``prompt_tokens`` / ``completion_tokens``: ``usage`` counts
      (``input_tokens``/``output_tokens`` aliases accepted).
    * ``cached_tokens``: ``usage.prompt_tokens_details.cached_tokens``
      (direct ``cached_tokens`` / ``prompt_cache_hit_tokens`` /
      ``cache_read_input_tokens`` accepted as fallbacks).
    * ``cost``: numeric provider-reported cost (``usage.cost`` /
      ``usage.total_cost`` / top-level ``cost``).
    * ``context_window``: reported context size (top-level or ``usage``
      ``context_window``/``context_length``/``max_context_length``).

    A pre-shaped top-level ``telemetry`` dict is read through the same
    allowlist.  Nothing else from the payload is copied, so credentials
    or arbitrary metadata can never leak into the recorded dict.
    """
    usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    reported = response.get("telemetry") if isinstance(response.get("telemetry"), dict) else {}

    telemetry: dict[str, Any] = {}
    model = (
        _telemetry_model(response.get("model"))
        or _telemetry_model(reported.get("model"))
        or _telemetry_model(request_model)
    )
    if model is not None:
        telemetry["model"] = model
    prompt_tokens = _first_valid(
        [usage, reported], ("prompt_tokens", "input_tokens"), _telemetry_int
    )
    if prompt_tokens is not None:
        telemetry["prompt_tokens"] = prompt_tokens
    completion_tokens = _first_valid(
        [usage, reported], ("completion_tokens", "output_tokens"), _telemetry_int
    )
    if completion_tokens is not None:
        telemetry["completion_tokens"] = completion_tokens
    cached_tokens = _first_valid(
        [details, usage, reported],
        ("cached_tokens", "prompt_cache_hit_tokens", "cache_read_input_tokens"),
        _telemetry_int,
    )
    if cached_tokens is not None:
        telemetry["cached_tokens"] = cached_tokens
    cost = _first_valid(
        [usage, response, reported], ("cost", "total_cost"), _telemetry_cost
    )
    if cost is not None:
        telemetry["cost"] = cost
    context_window = _first_valid(
        [response, usage, reported],
        ("context_window", "context_length", "max_context_length"),
        _telemetry_int,
    )
    if context_window is not None:
        telemetry["context_window"] = context_window
    return telemetry


class Provider:
    """OpenAI-compatible chat-completions client."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        transport: Optional[Transport] = None,
        timeout: Optional[float] = None,
        environ: Optional[dict] = None,
    ):
        self.base_url, self.api_key, self.model = load_config(
            api_key=api_key, model=model, base_url=base_url, environ=environ
        )
        self.transport = transport
        self.timeout = resolve_timeout(timeout, environ)
        self.session_header = None

    @classmethod
    def from_env(
        cls, transport: Optional[Transport] = None,
        timeout: Optional[float] = None,
    ) -> "Provider":
        return cls(transport=transport, timeout=timeout)

    # -- transport ------------------------------------------------------
    def _default_transport(self, request: dict, timeout: float) -> dict:
        url = f"{self.base_url}/chat/completions"
        body = json.dumps(request).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": USER_AGENT,
            },
        )
        if self.base_url == DEFAULT_BASE_URL and self.session_header:
            req.add_header("x-opencode-session", self.session_header)
        try:
            with open_url(req, timeout) as resp:
                raw = resp.read().decode("utf-8")
        except ProviderError:
            raise
        except urllib.error.HTTPError as exc:
            raise ProviderError(
                f"provider HTTP error {exc.code}", status=exc.code, kind="http",
            ) from None
        except Exception as exc:  # never interpolate: may embed the header value
            raise _classify_transport_error(exc, timeout) from None
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            raise ProviderError("provider returned invalid JSON") from None
        if not isinstance(parsed, dict):
            raise ProviderError("provider returned a non-object JSON response")
        return parsed

    # -- completion -----------------------------------------------------
    def complete(
        self,
        messages: list,
        tools: Optional[list] = None,
        model: Optional[str] = None,
        max_tokens: Optional[int] = None,
    ) -> ProviderResponse:
        if not isinstance(messages, list) or not messages:
            raise ProviderError("messages must be a non-empty list")
        request: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
        }
        if max_tokens:
            request["max_tokens"] = int(max_tokens)
        if tools:
            request["tools"] = tools
            request["tool_choice"] = "auto"
        transport = self.transport or self._default_transport
        # One bounded retry, connect-phase failures only: the request
        # never reached the provider, so retrying cannot duplicate a
        # billable call.  Read timeouts and HTTP errors are never
        # auto-retried (the provider may have processed the request).
        response: Optional[dict] = None
        for attempt in range(2):
            try:
                response = transport(request, self.timeout)
                break
            except ProviderError as exc:
                if exc.kind == "connect" and attempt == 0:
                    time.sleep(_CONNECT_RETRY_DELAY)
                    continue
                raise
            except urllib.error.HTTPError as exc:
                raise ProviderError(
                    f"provider HTTP error {exc.code}", status=exc.code, kind="http",
                ) from None
            except Exception as exc:  # transport failure; never leak the key
                classified = _classify_transport_error(exc, self.timeout)
                if classified.kind == "connect" and attempt == 0:
                    time.sleep(_CONNECT_RETRY_DELAY)
                    continue
                raise classified from None
        assert response is not None
        parsed = self._parse(response, request_model=request["model"])
        # Only normalized fields can reach history, tool execution or the UI.
        if self.contains_key(parsed):
            raise ProviderError("provider echoed a credential; response discarded")
        return parsed

    def contains_key(self, value):
        if isinstance(value, str):
            return _matches_key(value, self.api_key)
        if isinstance(value, (ProviderResponse, ToolCall)):
            return any(self.contains_key(v) for v in vars(value).values())
        if isinstance(value, dict):
            return any(self.contains_key(k) or self.contains_key(v) for k, v in value.items())
        if isinstance(value, list):
            return any(self.contains_key(v) for v in value)
        return False

    @staticmethod
    def _parse(
        response: Any, request_model: Optional[str] = None
    ) -> ProviderResponse:
        if not isinstance(response, dict):
            raise ProviderError("provider returned a non-object response")
        choices = response.get("choices")
        if not choices or not isinstance(choices, list):
            raise ProviderError("provider response has no choices")
        choice = choices[0] or {}
        message = choice.get("message") or {}
        tool_calls = []
        for raw_call in message.get("tool_calls") or []:
            fn = (raw_call or {}).get("function") or {}
            name = fn.get("name") or (raw_call or {}).get("name") or ""
            raw_args = fn.get("arguments", (raw_call or {}).get("arguments", ""))
            arguments_error = None
            if isinstance(raw_args, dict):
                arguments = dict(raw_args)
                arguments_raw = json.dumps(raw_args)
            elif isinstance(raw_args, str):
                arguments_raw = raw_args
                if raw_args.strip():
                    try:
                        parsed = json.loads(raw_args)
                    except json.JSONDecodeError:
                        parsed, arguments_error = None, "tool arguments are not valid JSON"
                    if arguments_error is None and not isinstance(parsed, dict):
                        arguments_error = "tool arguments must be a JSON object"
                    arguments = parsed if isinstance(parsed, dict) else {}
                else:
                    arguments = {}
            elif raw_args is None:
                arguments, arguments_raw = {}, ""
            else:
                arguments, arguments_raw = {}, ""
                arguments_error = "tool arguments must be a JSON object"
            tool_calls.append(
                ToolCall(
                    id=str((raw_call or {}).get("id") or ""),
                    name=str(name),
                    arguments=arguments,
                    arguments_raw=arguments_raw,
                    arguments_error=arguments_error,
                )
            )
        content = message.get("content")
        return ProviderResponse(
            content=content if isinstance(content, str) else (
                None if content is None else str(content)
            ),
            tool_calls=tool_calls,
            finish_reason=choice.get("finish_reason"),
            telemetry=_extract_telemetry(response, request_model=request_model),
        )


# Alias with a descriptive name.
OpenAICompatibleProvider = Provider
