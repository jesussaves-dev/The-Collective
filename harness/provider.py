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

import http.client
import json
import math
import os
import socket
import threading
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
    ``timeout`` (silence longer than the timeout, or the deadline; the
    provider may still have processed the request), ``connect`` (no
    connection was made: the request never reached the provider, so one
    bounded retry is safe), ``cancelled``, ``http``, ``transport``,
    ``invalid_response`` or ``credential_echo``.
    """

    def __init__(self, message: str, status: Optional[int] = None,
                 kind: str = "transport"):
        super().__init__(message)
        self.status = status
        self.kind = kind


def never_processed(exc: BaseException) -> bool:
    """The failed request cannot have been answered, so it cost nothing: no
    connection, a refusal by our own budget, or a refusal by the provider."""
    status = getattr(exc, "status", None)
    return getattr(exc, "kind", None) in ("connect", "budget") or (
        isinstance(status, int) and 400 <= status < 500)


# Three separate limits for one request:
#   connect   until the connection stands; nothing has been sent, so this
#             failure is free and the only one that is retried by itself
#   timeout   the longest silence, before the first byte or between two parts
#             of an answer; an answer that keeps arriving is not cut by it
#   deadline  the longest one request may take, however active it is
DEFAULT_TIMEOUT = 300.0
MIN_TIMEOUT = 5.0
MAX_TIMEOUT = 600.0
DEFAULT_CONNECT_TIMEOUT = 15.0
DEFAULT_DEADLINE = 1800.0
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_TIMEOUT_ENV = "UNIMATRIX_PROVIDER_TIMEOUT"
_STREAM_ENV = "UNIMATRIX_PROVIDER_STREAM"
_CONNECT_RETRY_DELAY = 0.5


def resolve_timeout(value: Optional[float] = None,
                    environ: Optional[dict] = None) -> float:
    """Effective silence limit in seconds: explicit arg > env > default.

    Valid range 5..600.  An invalid env/explicit value raises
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


class _ConnectFailed(OSError):
    """No connection was made, so no request was sent."""

    def __init__(self, cause: BaseException, seconds: float):
        super().__init__(type(cause).__name__)
        self.timed_out, self.seconds = isinstance(cause, TimeoutError), seconds


class _Ended(OSError):
    """The request was cancelled or passed its deadline while connecting."""


class _Link:
    """The connection of one request, and the watcher that ends it: a thread
    blocked in a read notices neither a cancellation nor a deadline."""

    def __init__(self, timeout: float, connect: float, deadline: float, cancel: Any = None,
                 ends: Optional[float] = None):
        self.timeout, self.connect, self.cancel = timeout, connect, cancel
        self.deadline = deadline
        self.ends = time.monotonic() + deadline if ends is None else ends  # of all attempts together
        self.sock: Any = None
        self.reason: Optional[str] = None
        self._done = threading.Event()

    def __enter__(self) -> "_Link":
        threading.Thread(target=self._watch, daemon=True, name="provider-watch").start()
        return self

    def __exit__(self, *exc) -> None:
        self._done.set()

    def _watch(self) -> None:
        while not self._done.wait(0.1):
            if self.cancel is not None and self.cancel.is_set():
                self.reason = "cancelled"
            elif time.monotonic() >= self.ends:
                self.reason = "deadline"
            else:
                continue
            if self.sock is not None:
                try:  # not SSLSocket.shutdown: it takes TLS away under the reader
                    socket.socket.shutdown(self.sock, socket.SHUT_RDWR)
                except OSError:
                    pass
            return

    def attach(self, sock: Any) -> None:
        self.sock = sock
        if self.reason:  # the watcher ended before it could see this socket
            sock.close()
            raise _Ended(self.reason)
        sock.settimeout(self.timeout)

    def connection(self, base: type) -> type:
        link = self

        class Connection(base):
            def connect(self):
                # In a thread: a name lookup has no time limit and cannot be
                # interrupted. Whoever is second closes a connection made too late.
                self.timeout = max(0.1, min(link.connect, link.ends - time.monotonic()))
                over, late, failed = threading.Event(), threading.Event(), []
                began, tries = time.monotonic(), [1]

                def dial(address, timeout, source):
                    """One lookup, then the full time for each address in turn."""
                    found, last = socket.getaddrinfo(address[0], address[1], 0, socket.SOCK_STREAM), None
                    tries[0] = len(found)
                    for family, kind, proto, _, target in found:
                        sock = None
                        try:
                            sock = socket.socket(family, kind, proto)
                            sock.settimeout(timeout)
                            if source:
                                sock.bind(source)
                            sock.connect(target)
                            return sock
                        except OSError as exc:
                            last = exc
                            if sock is not None:
                                sock.close()
                    raise last or OSError("the name has no address")

                self._create_connection = dial

                def work():
                    try:
                        base.connect(self)
                    except BaseException as exc:
                        failed.append(exc)
                    over.set()
                    if late.is_set():
                        self.close()

                threading.Thread(target=work, daemon=True, name="provider-connect").start()
                while not over.wait(0.05):  # the name, then every address
                    if link.reason or time.monotonic() >= began + self.timeout * (1 + tries[0]):
                        late.set()
                        if over.is_set():
                            self.close()
                        if link.reason:
                            raise _Ended(link.reason)
                        raise _ConnectFailed(TimeoutError(), self.timeout)
                if failed:
                    if isinstance(failed[0], OSError):
                        raise _ConnectFailed(failed[0], self.timeout) from None
                    raise failed[0]
                link.attach(self.sock)

        return Connection

    def handlers(self) -> list:
        link = self

        class HTTP(urllib.request.HTTPHandler):
            def http_open(self, req):
                return self.do_open(link.connection(http.client.HTTPConnection), req)

        class HTTPS(urllib.request.HTTPSHandler):
            def https_open(self, req):
                return self.do_open(link.connection(http.client.HTTPSConnection), req)

        return [HTTP(), HTTPS()]

    def error(self, exc: BaseException, received: int) -> ProviderError:
        if self.reason == "cancelled":
            return ProviderError("cancelled while the provider was answering (it may still have "
                                 "processed the request)", kind="cancelled")
        if self.reason == "deadline":
            return ProviderError(f"provider request stopped after {self.deadline:g}s, the longest one request "
                                 "may take (the provider may still have processed it)", kind="timeout")
        if received and isinstance(getattr(exc, "reason", exc), TimeoutError):
            return ProviderError(f"provider request timed out after {self.timeout:g}s of silence in the middle of "
                                 "an answer (the provider may still have processed the request)", kind="timeout")
        return _classify_transport_error(exc, self.timeout)


def _classify_transport_error(exc: BaseException, timeout: float) -> ProviderError:
    """Map a transport exception to a sanitized ProviderError by type only.

    Exception text is never interpolated: it may embed the Authorization
    header.  ``connect`` failures mean the request never reached the
    provider — the only kind safe to retry automatically.
    """
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, _ConnectFailed) and reason.timed_out:
        return ProviderError(f"no connection to the provider within {reason.seconds:g}s; nothing was sent",
                             kind="connect")
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return ProviderError(
            f"provider request timed out after {timeout:g}s with no "
            "complete response (the provider may still have processed "
            "the request)",
            kind="timeout",
        )
    if isinstance(reason, (_ConnectFailed, ConnectionRefusedError, socket.gaierror)):
        what = "" if type(reason) is not _ConnectFailed or str(reason) in ("ConnectionRefusedError", "gaierror") \
            else f": {reason}"
        return ProviderError(
            "provider could not be reached (connection refused or DNS failure)" if not what else
            f"provider could not be reached{what}; nothing was sent",
            kind="connect",
        )
    return ProviderError(
        f"provider transport failed ({type(exc).__name__})", kind="transport"
    )


class _Stream:
    """Puts the chunks of a streamed completion together into the response a
    non-streaming request would have returned."""

    def __init__(self) -> None:
        self.out: dict[str, Any] = {}
        self.text: list = []
        self.calls: dict[Any, dict] = {}
        self.finish: Optional[str] = None
        self.done = False

    def feed(self, data: str) -> None:
        if data.strip() == "[DONE]":
            self.done = True
            return
        try:
            chunk = json.loads(data)
        except ValueError:
            raise ProviderError("provider returned an invalid stream", kind="invalid_response") from None
        if not isinstance(chunk, dict):
            return
        if chunk.get("error"):
            raise ProviderError("provider reported an error while answering")
        for key in ("model", "usage", "cost", "context_window", "context_length", "max_context_length"):
            if chunk.get(key) is not None:
                self.out[key] = chunk[key]
        choices = chunk.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(choice, dict):
            return
        if choice.get("finish_reason"):
            self.finish = str(choice["finish_reason"])
        delta = choice.get("delta") or choice.get("message")
        if not isinstance(delta, dict):
            return
        if isinstance(delta.get("content"), str):
            self.text.append(delta["content"])
        for part in delta.get("tool_calls") or []:
            if isinstance(part, dict):
                self._call(part)

    def _call(self, part: dict) -> None:
        key = part.get("index")
        if key is None:  # not every provider numbers them: a new id is a new call
            key = part.get("id") or (next(reversed(self.calls)) if self.calls else 0)
        call = self.calls.setdefault(key, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        fn = part.get("function") if isinstance(part.get("function"), dict) else {}
        call["id"] = call["id"] or str(part.get("id") or "")
        call["function"]["name"] = call["function"]["name"] or str(fn.get("name") or "")
        args = fn.get("arguments")
        if args is not None:
            call["function"]["arguments"] += args if isinstance(args, str) else json.dumps(args)

    def response(self) -> dict:
        if not self.done and self.finish is None:
            raise ProviderError("the provider closed the connection before its answer was complete "
                                "(it may still have processed the request)")
        message: dict[str, Any] = {"role": "assistant", "content": "".join(self.text) if self.text else None}
        if self.calls:
            message["tool_calls"] = list(self.calls.values())
        return {**self.out, "choices": [{"message": message, "finish_reason": self.finish}]}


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


def open_url(req: urllib.request.Request, timeout: float, link: Optional[_Link] = None):
    """The one way out to a provider. Offline, anything but loopback is
    refused here, before a connection is made, and no proxy is used."""
    handlers: list = [_NoCrossOriginRedirect(), *(link.handlers() if link else ())]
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
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        deadline: float = DEFAULT_DEADLINE,
    ):
        self.base_url, self.api_key, self.model = load_config(
            api_key=api_key, model=model, base_url=base_url, environ=environ
        )
        self.transport = transport
        self.timeout = resolve_timeout(timeout, environ)
        self.connect_timeout, self.deadline = connect_timeout, deadline
        self.cancel_event: Any = None   # ends a request that is under way
        self.received = 0               # bytes of the answer so far, for display
        self._ends: Optional[float] = None  # when the request under way must be over
        self.timing: dict = {}          # ttfb_ms and total_ms of the last answered request
        self.stream = str(os.environ.get(_STREAM_ENV) or "").lower() not in ("0", "off", "no", "false")
        self.session_header = None

    @classmethod
    def from_env(
        cls, transport: Optional[Transport] = None,
        timeout: Optional[float] = None,
    ) -> "Provider":
        return cls(transport=transport, timeout=timeout)

    # -- transport ------------------------------------------------------
    def _default_transport(self, request: dict, timeout: float) -> dict:
        """Streams, so that an answer that is being written can be told from
        silence. A provider that refuses a streaming request (an unprocessed,
        unbilled 4xx) is asked again without."""
        if self.stream:
            try:
                return self._post({**request, "stream": True, "stream_options": {"include_usage": True}}, timeout)
            except ProviderError as exc:
                if exc.status not in (400, 415, 422):
                    raise
            answer = self._post(request, timeout)
            self.stream = False
            return answer
        return self._post(request, timeout)

    def _post(self, request: dict, timeout: float) -> dict:
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(request).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": USER_AGENT,
            },
        )
        if self.base_url == DEFAULT_BASE_URL and self.session_header:
            req.add_header("x-opencode-session", self.session_header)
        self.received = 0
        self.timing, began = {}, time.monotonic()
        with _Link(timeout, self.connect_timeout, self.deadline, self.cancel_event, self._ends) as link:
            try:
                with open_url(req, timeout, link) as resp:
                    if resp.headers.get_content_type() == "text/event-stream":
                        parsed: Any = self._read_stream(resp)
                    else:
                        parsed = self._read_json(resp)
            except urllib.error.HTTPError as exc:
                raise ProviderError(
                    f"provider HTTP error {exc.code}", status=exc.code, kind="http",
                ) from None
            except ProviderError as exc:
                raise (link.error(exc, self.received) if link.reason else exc) from None
            except Exception as exc:  # never interpolate: may embed the header value
                raise link.error(exc, self.received) from None
        if not isinstance(parsed, dict):
            raise ProviderError("provider returned a non-object JSON response")
        if "first" in self.timing:
            self.timing["ttfb_ms"] = int((self.timing.pop("first") - began) * 1000)
        self.timing["total_ms"] = int((time.monotonic() - began) * 1000)
        return parsed

    def _count(self, data: bytes) -> bytes:
        self.received += len(data)
        if self.received > MAX_RESPONSE_BYTES:
            raise ProviderError("provider response is too large")
        return data

    def _read_json(self, resp) -> Any:
        parts = []
        while chunk := self._count(resp.read1(65536)):
            parts.append(chunk)
        if resp.length:  # http.client does not report a short body to read1()
            raise ProviderError("the provider closed the connection before its answer was complete "
                                "(it may still have processed the request)")
        try:
            return json.loads(b"".join(parts).decode("utf-8"))
        except ValueError:
            raise ProviderError("provider returned invalid JSON") from None

    def _read_stream(self, resp) -> dict:
        stream, data = _Stream(), []
        while not stream.done:
            line = self._count(resp.readline(MAX_RESPONSE_BYTES))
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if text.startswith("data:"):
                self.timing.setdefault("first", time.monotonic())
                data.append(text[5:].removeprefix(" "))
            elif not text and data:  # a blank line or the end of the stream
                stream.feed("\n".join(data))
                data = []
            if not line:
                break
        return stream.response()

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
        self._ends = time.monotonic() + self.deadline
        again = lambda kind: (kind == "connect" and attempt == 0  # noqa: E731
                              and time.monotonic() + _CONNECT_RETRY_DELAY < self._ends)
        for attempt in range(2):
            try:
                response = transport(request, self.timeout)
                break
            except ProviderError as exc:
                if again(exc.kind):
                    time.sleep(_CONNECT_RETRY_DELAY)
                    continue
                raise
            except urllib.error.HTTPError as exc:
                raise ProviderError(
                    f"provider HTTP error {exc.code}", status=exc.code, kind="http",
                ) from None
            except Exception as exc:  # transport failure; never leak the key
                classified = _classify_transport_error(exc, self.timeout)
                if again(classified.kind):
                    time.sleep(_CONNECT_RETRY_DELAY)
                    continue
                raise classified from None
        assert response is not None
        parsed = self._parse(response, request_model=request["model"])
        if self.timing and parsed.telemetry is not None:
            parsed.telemetry.update(self.timing)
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
