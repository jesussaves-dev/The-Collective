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
import os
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

Transport = Callable[[dict, float], dict]


class ProviderConfigError(Exception):
    """Required provider configuration is missing/invalid (fail closed)."""


class ProviderError(Exception):
    """A provider request failed. ``status`` is the HTTP status if any."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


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
    """Parsed result of one chat completion."""

    content: Optional[str] = None
    tool_calls: list = field(default_factory=list)
    finish_reason: Optional[str] = None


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
    resolved_base = (
        (base_url.strip() if isinstance(base_url, str) else base_url)
        or _env_value(env, "UNIMATRIX_BASE_URL")
        or DEFAULT_BASE_URL
    )
    resolved_base = _validate_base_url(str(resolved_base))
    return resolved_base.rstrip("/"), resolved_key, resolved_model


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _validate_base_url(base: str) -> str:
    """HTTPS required (loopback HTTP allowed for local dev); no userinfo."""
    if any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in base):
        raise ProviderConfigError("invalid UNIMATRIX_BASE_URL: contains whitespace/control characters")
    parts = urllib.parse.urlparse(base)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ProviderConfigError("invalid UNIMATRIX_BASE_URL: must be an https URL with a host")
    if parts.username or parts.password:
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


class Provider:
    """OpenAI-compatible chat-completions client."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        transport: Optional[Transport] = None,
        timeout: float = 30.0,
        environ: Optional[dict] = None,
    ):
        self.base_url, self.api_key, self.model = load_config(
            api_key=api_key, model=model, base_url=base_url, environ=environ
        )
        self.transport = transport
        self.timeout = timeout

    @classmethod
    def from_env(
        cls, transport: Optional[Transport] = None, timeout: float = 30.0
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
            },
        )
        try:
            opener = urllib.request.build_opener(_NoCrossOriginRedirect())
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise ProviderError(
                f"provider HTTP error {exc.code}", status=exc.code,
            ) from None
        except Exception as exc:  # never interpolate: may embed the header value
            raise ProviderError(f"provider request failed ({type(exc).__name__})") from None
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
    ) -> ProviderResponse:
        if not isinstance(messages, list) or not messages:
            raise ProviderError("messages must be a non-empty list")
        request: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
        }
        if tools:
            request["tools"] = tools
            request["tool_choice"] = "auto"
        transport = self.transport or self._default_transport
        try:
            response = transport(request, self.timeout)
        except ProviderError:
            raise
        except urllib.error.HTTPError as exc:
            raise ProviderError(
                f"provider HTTP error {exc.code}", status=exc.code,
            ) from None
        except Exception as exc:  # transport failure; never leak the key
            raise ProviderError(
                f"provider transport failed ({type(exc).__name__})"
            ) from None
        return self._parse(response)

    @staticmethod
    def _parse(response: Any) -> ProviderResponse:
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
        )


# Alias with a descriptive name.
OpenAICompatibleProvider = Provider
