"""Authenticated OpenAI-compatible ``GET /models`` discovery (stdlib only).

``discover(base_url, api_key)`` validates its inputs with the same rules
as :mod:`harness.provider` (HTTPS required, loopback HTTP allowed, no
userinfo; non-empty key without whitespace/control characters), reuses
the provider's no-cross-origin redirect handler so the ``Authorization``
header can never be forwarded to another origin, and performs a single
bounded ``GET {base_url}/models`` request.

The result is the sorted, de-duplicated list of *safe* model IDs from the
``data`` array of the OpenAI models envelope.  An empty ``data`` array is
a valid result (the connection works; the provider simply listed no
models).  Entries that are not safe model IDs (see :func:`valid_model`),
or that contain the API key, are dropped silently.

Failures raise :class:`~harness.provider.ProviderConfigError` for invalid
configuration and :class:`~harness.provider.ProviderError` for request or
response problems.  Every error message is a fixed, actionable string:
response bodies, response headers, returned IDs and exception text (which
may embed request data) are never interpolated, so the API key and any
provider-supplied data cannot leak through an error.
"""

from __future__ import annotations

import json
import math
import socket
import urllib.error
import urllib.parse
import urllib.request

from .provider import (
    ProviderConfigError,
    ProviderError,
    USER_AGENT,
    _NoCrossOriginRedirect,
    _validate_base_url,
)

__all__ = [
    "discover",
    "valid_model",
    "DEFAULT_TIMEOUT",
    "MAX_RESPONSE_BYTES",
    "MAX_MODEL_ID_LENGTH",
]

#: Default per-request timeout (seconds) for a discovery probe.
DEFAULT_TIMEOUT = 10.0
#: Hard ceiling applied to a caller-supplied timeout.
MAX_TIMEOUT = 60.0
#: Upper bound on the response body read from the provider (1 MiB).
MAX_RESPONSE_BYTES = 1 << 20
#: Upper bound on a model ID accepted by :func:`valid_model`.
MAX_MODEL_ID_LENGTH = 256

_MODEL_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_./:@"
)


def valid_model(value) -> bool:
    """Return True iff ``value`` is a safe, UI-enterable model ID.

    A safe ID is a string of 1..256 characters drawn from ASCII letters,
    digits and ``- _ . / : @``, with no whitespace or control characters,
    no leading/trailing padding, and no empty, ``.`` or ``..`` path
    segment (so ``provider/model`` and ``llama3.1:8b`` are fine, while
    ``../etc``, ``a//b``, ``-flag`` and ``a b`` are not).  Non-strings are
    never valid.  The value is *not* stripped: surrounding whitespace is
    rejected so callers apply their own trimming explicitly.
    """
    if not isinstance(value, str):
        return False
    if not 1 <= len(value) <= MAX_MODEL_ID_LENGTH:
        return False
    if value.strip() != value:
        return False
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        return False
    if any(c not in _MODEL_CHARS for c in value):
        return False
    for segment in value.split("/"):
        if segment in ("", ".", ".."):
            return False
        if segment[0] in "-.:@" or segment[-1] in "-.:@":
            return False
        if ".." in segment or "::" in segment or "@@" in segment:
            return False
        if ":@" in segment or "@:" in segment:
            return False
    return True


def _validate_api_key(api_key) -> str:
    if not isinstance(api_key, str) or not api_key.strip():
        raise ProviderConfigError(
            "missing required API key (UNIMATRIX_API_KEY or OPENCODE_API_KEY)"
        )
    key = api_key.strip()
    if any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in key):
        raise ProviderConfigError(
            "invalid API key (UNIMATRIX_API_KEY or OPENCODE_API_KEY): "
            "contains whitespace/control characters"
        )
    return key


def _validate_discovery_base_url(base_url) -> str:
    if not isinstance(base_url, str) or not base_url.strip():
        raise ProviderConfigError(
            "invalid base URL: must be an https URL with a host "
            "(http is only allowed for loopback hosts)"
        )
    validated = _validate_base_url(base_url.strip())
    parts = urllib.parse.urlparse(validated)
    if parts.query or parts.fragment:
        raise ProviderConfigError(
            "invalid base URL: query and fragment are not allowed"
        )
    return validated.rstrip("/")


def _validate_timeout(timeout) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ProviderConfigError("invalid timeout: must be a positive number of seconds")
    value = float(timeout)
    if not math.isfinite(value) or value <= 0:
        raise ProviderConfigError("invalid timeout: must be a positive number of seconds")
    return min(value, MAX_TIMEOUT)


def _http_error(code: int) -> ProviderError:
    """Map an HTTP status to a fixed, actionable error (no body echo)."""
    if code == 401:
        message = "HTTP 401 authentication failed: check the API key"
    elif code == 403:
        message = "HTTP 403 access denied: check API key permissions, plan and endpoint access"
    elif code == 404:
        message = "models endpoint not found: check the base URL"
    elif code == 429:
        message = "provider rate limited the request: retry later"
    elif 300 <= code < 400:
        message = "provider redirected the request to a different origin: check the base URL"
    elif 500 <= code < 600:
        message = "provider unavailable: retry later"
    else:
        message = f"provider HTTP error {code}"
    return ProviderError(message, status=code)


def _contains_secret(model_id: str, api_key: str) -> bool:
    """True if returning ``model_id`` would echo the API key."""
    if model_id == api_key:
        return True
    if len(api_key) >= 4 and api_key in model_id:
        return True
    if len(api_key) >= 8 and api_key.lower() in model_id.lower():
        return True
    return False


def _extract_model_ids(parsed, api_key: str) -> list:
    if not isinstance(parsed, dict):
        raise ProviderError("provider returned a malformed models response")
    data = parsed.get("data")
    if not isinstance(data, list):
        raise ProviderError("provider returned a malformed models response")
    seen = set()
    for entry in data:
        if isinstance(entry, dict):
            model_id = entry.get("id")
        elif isinstance(entry, str):
            model_id = entry
        else:
            continue
        if not valid_model(model_id):
            continue
        if _contains_secret(model_id, api_key):
            continue
        seen.add(model_id)
    return sorted(seen)


def discover(
    base_url: str,
    api_key: str,
    timeout: float = DEFAULT_TIMEOUT,
) -> list:
    """Discover model IDs from ``GET {base_url}/models``.

    Returns a sorted, de-duplicated list of safe model IDs; an empty list
    is a valid result.  Raises :class:`ProviderConfigError` for invalid
    ``base_url``/``api_key``/``timeout`` and :class:`ProviderError`
    (with a fixed, secret-free message) for transport, HTTP, size or
    response-shape failures.
    """
    resolved_base = _validate_discovery_base_url(base_url)
    resolved_key = _validate_api_key(api_key)
    resolved_timeout = _validate_timeout(timeout)

    url = f"{resolved_base}/models"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {resolved_key}",
        },
    )
    try:
        opener = urllib.request.build_opener(_NoCrossOriginRedirect())
        with opener.open(req, timeout=resolved_timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status is not None and not 200 <= int(status) < 300:
                raise _http_error(int(status))
            length = None
            headers = getattr(resp, "headers", None)
            if headers is not None:
                try:
                    length = int(headers.get("Content-Length"))
                except (TypeError, ValueError):
                    length = None
            if length is not None and length > MAX_RESPONSE_BYTES:
                raise ProviderError("provider returned an oversized models response")
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except ProviderError:
        raise
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        raise _http_error(code) from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise ProviderError(
                "provider request timed out: check the base URL and network"
            ) from None
        raise ProviderError(
            "provider request failed: check the base URL and network"
        ) from None
    except (TimeoutError, socket.timeout):
        raise ProviderError(
            "provider request timed out: check the base URL and network"
        ) from None
    except Exception as exc:  # never interpolate: may embed the header value
        raise ProviderError(f"provider request failed ({type(exc).__name__})") from None

    if len(raw) > MAX_RESPONSE_BYTES:
        raise ProviderError("provider returned an oversized models response")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ProviderError("provider returned invalid JSON") from None
    try:
        parsed = json.loads(text) if text else None
    except json.JSONDecodeError:
        raise ProviderError("provider returned invalid JSON") from None
    if parsed is None:
        raise ProviderError("provider returned invalid JSON")
    return _extract_model_ids(parsed, resolved_key)
