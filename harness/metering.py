"""Admission control for a drone's provider calls.

``MeteredProvider`` wraps a provider for one bound mission task. Before each
call it reserves the call's worst case in the shared usage ledger
(``brain.queen_meter_reserve``), so concurrent drones cannot jointly pass a
limit that each of them alone would respect; afterwards it commits what the
provider reported. A call that may have been processed but whose usage is
unknown (timeout, 5xx, a killed drone) keeps its reservation.

The prompt size is an estimate until the provider reports it: one token per
three bytes for the first call, then the last reported size plus the bytes
added since. What a limit can still be passed by is the error of that
estimate for the calls in flight.
"""

from __future__ import annotations

import json
import time
from typing import Any, Optional

from .agent import _normalize_response
from .provider import DEFAULT_BASE_URL, DEFAULT_DEADLINE, ProviderError, never_processed

MAX_COMPLETION = 8192
REPORT_TOKENS = 1536        # kept free for the final report
STEP_TOKENS = 512           # what a model writes to call its next tools
PLANNED_CALLS = 4           # calls one round of tool results must leave affordable
MIN_OUTPUT = 1500           # characters of results one round always gets
WAIT_FOR_ROOM = 30.0        # seconds to wait for calls of other drones to settle


class BudgetRefused(Exception):
    """A provider call was refused before it was made."""

    def __init__(self, kind: str, scope: str, reason: str, wait: bool = False):
        super().__init__(reason)
        self.kind, self.scope, self.wait = kind, scope, wait


def billing_name(provider: Any, label: Optional[str]) -> Optional[str]:
    """The provider name a cost basis is looked up by."""
    if getattr(provider, "base_url", None) == DEFAULT_BASE_URL:
        return "opencode-go"
    return (label or "").split("/")[0] or None


class _PromptEstimate:
    _last_prompt = _last_bytes = 0

    def _estimate(self, size: int) -> int:
        if not self._last_prompt:
            return size // 3 + 1
        delta = size - self._last_bytes
        return max(1, self._last_prompt + (delta // 3 if delta > 0 else delta // 5))


def _figures(response) -> tuple:
    """(prompt tokens, completion tokens, cost, model, cached prompt tokens)
    the provider reported."""
    _content, _calls, usage, telemetry = _normalize_response(response)
    tel, use = telemetry or {}, usage or {}
    p = tel.get("prompt_tokens", use.get("prompt_tokens", use.get("input_tokens")))
    c = tel.get("completion_tokens", use.get("completion_tokens", use.get("output_tokens")))
    # A negative count is no count: it would close a reservation as nothing spent.
    count = lambda v: v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None  # noqa: E731
    return count(p), count(c), tel.get("cost"), tel.get("model"), tel.get("cached_tokens")


class MeteredProvider(_PromptEstimate):
    """``brain`` may be None for an ad-hoc drone without a mission: then only
    the deadline is enforced."""

    def __init__(self, provider: Any, brain=None, store=None, swarm: Optional[str] = None,
                 task: Optional[str] = None, attempt: int = 0, label: Optional[str] = None,
                 timeout_seconds: Optional[float] = None):
        self.provider = provider
        self.brain, self.store, self.swarm, self.task, self.attempt = brain, store, swarm, task, attempt
        self.label = label
        self.started = time.monotonic()
        self.timeout_seconds = timeout_seconds
        self.left: Optional[int] = None      # tokens this drone may still use
        self.budget: Optional[int] = None
        self._limits0: Optional[tuple] = None  # the provider's own (timeout, deadline)
        self._slowest = 0.0
        self._written = 0                    # tokens of the last answer, resent from now on
        self._results = 0                    # bytes of tool results since the last call
        self._open_calls = 1                 # tool calls of the last answer still to run

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def seconds_left(self) -> Optional[float]:
        if self.timeout_seconds is None:
            return None
        return self.timeout_seconds - (time.monotonic() - self.started)

    def wrap_up(self) -> Optional[str]:
        """Why the drone must report now instead of using more tools."""
        left = self.seconds_left()
        if left is not None and left < max(self.timeout_seconds * 0.25, self._slowest * 1.5 + 5):
            return f"about {max(0, int(left))} s remain before this drone is stopped"
        # One more round of tools costs this call and, with its results, the
        # report call after it: both resend the whole conversation.
        if self.left is not None and self._last_prompt and self.left < (
                2 * self._next_prompt() + 2 * STEP_TOKENS + MIN_OUTPUT // 3 + REPORT_TOKENS):
            return f"about {self.left} tokens of this drone's budget remain"
        return None

    def _next_prompt(self) -> int:
        return self._last_prompt + self._written + self._results // 3

    def tool_output_chars(self, default: int) -> int:
        """Largest output for the next tool call. A result is paid for again
        by every later call, so what one round of calls may return is sized
        for PLANNED_CALLS more of them that each return as much, and is shared
        by the calls of the round."""
        if self.left is None:
            return default
        k = PLANNED_CALLS
        base = self._last_prompt + self._written + STEP_TOKENS
        round_tokens = (self.left - REPORT_TOKENS - k * base) / (k * (k + 1) / 2)
        room = max(MIN_OUTPUT, int(3 * round_tokens)) - self._results
        return min(default, max(MIN_OUTPUT // 5, room // max(1, self._open_calls)))

    def note_output(self, text: str) -> None:
        """A tool result went into the conversation."""
        self._results += len(text.encode("utf-8", "replace"))
        self._open_calls = max(1, self._open_calls - 1)

    def _reserve(self, prompt: int) -> dict:
        """Room held by other drones' calls is worth waiting for, and never a
        reason to halt the mission: the calls end."""
        until = time.monotonic() + WAIT_FOR_ROOM if self.timeout_seconds is None else None
        while True:
            r = self.brain.queen_meter_reserve(self.store, self.swarm, self.task, self.attempt, prompt, MAX_COMPLETION,
                                               billing_name(self.provider, self.label),
                                               getattr(self.provider, "model", None))
            if r["ok"]:
                return r
            left = self.seconds_left()
            if not r["wait"] or (until is not None and time.monotonic() >= until) or (left is not None and left < 5):
                raise BudgetRefused(r["kind"], r["scope"], r["reason"], r["wait"])
            time.sleep(0.25)

    def complete(self, messages: list, tools: Optional[list] = None):
        left = self.seconds_left()
        if left is not None and left <= 0:
            raise BudgetRefused("time", "drone", "the time of this drone is used up", False)
        size = len(json.dumps([messages, tools or []]).encode("utf-8"))
        prompt = self._estimate(size)
        grant = self._reserve(prompt) if self.brain is not None else None
        # Where a token or spending limit was checked against this call, it
        # assumed this many output tokens: the provider is told so. With no
        # limit at all the answer is not shortened.
        kwargs = {"max_tokens": grant["completionTokens"]} if grant and (grant["limited"] or grant.get("priced")) else {}
        left = self.seconds_left()
        if left is not None and left <= 0:  # used up while waiting for the reservation
            if grant:
                self.brain.queen_meter_commit(self.store, self.swarm, self.task, grant["id"], released=True)
            raise BudgetRefused("time", "drone", "the time of this drone is used up", False)
        if left is not None and hasattr(self.provider, "timeout"):
            # The drone's own time ends the call, whether it is silent or active.
            silence, longest = self._base_limits()
            self.provider.timeout = max(0.1, min(silence, left - 2))
            self.provider.deadline = max(0.1, min(longest, left - 2))
        began = time.monotonic()
        try:
            response = self.provider.complete(messages, tools=tools, **kwargs)
        except ProviderError as exc:
            # Certain not to have been processed: give the tokens back.
            if grant and never_processed(exc):
                self.brain.queen_meter_commit(self.store, self.swarm, self.task, grant["id"], released=True)
            raise
        self._slowest = max(self._slowest, time.monotonic() - began)
        p, c, cost, model, cached = _figures(response)
        if p is not None:
            self._last_prompt, self._last_bytes = p, size
        self._written, self._results = c or 0, 0
        self._open_calls = max(1, len(_normalize_response(response)[1]))
        if grant:
            if p is not None or c is not None:
                # A figure the provider left out counts at its reserved size.
                p = prompt if p is None else p
                c = grant["completionTokens"] if c is None else c
                self.brain.queen_meter_commit(
                    self.store, self.swarm, self.task, grant["id"], p, c, cost,
                    billing_name(self.provider, self.label), model or getattr(self.provider, "model", None),
                    cached=cached)
                spent = p + c
            else:  # usage not reported: the reservation stands
                spent = prompt + grant["completionTokens"]
            if grant["left"] is not None:
                self.left = grant["left"] - spent
        return response

    def _base_limits(self) -> tuple:
        if self._limits0 is None:
            self._limits0 = (float(self.provider.timeout), float(getattr(self.provider, "deadline", DEFAULT_DEADLINE)))
        return self._limits0


class RecordingProvider(_PromptEstimate):
    """The conversational Queen's provider: every call is recorded in the
    shared ledger. She has no daily limit unless the operator sets one;
    `notify` gets a text when her use passes a notice level. The drones'
    limits are a separate pool."""

    def __init__(self, provider: Any, brain, store, label: Optional[str] = None, notify=None):
        self.provider, self.brain, self.store, self.label, self.notify = provider, brain, store, label, notify

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def complete(self, messages: list, tools: Optional[list] = None):
        size = len(json.dumps([messages, tools or []]).encode("utf-8"))
        prompt = self._estimate(size)
        billed, model = billing_name(self.provider, self.label), getattr(self.provider, "model", None)
        grant = self.brain.queen_chat_reserve(self.store, prompt, MAX_COMPLETION, billed, model)
        if not grant["ok"]:
            raise ProviderError(f"No provider call was made: {grant['reason']}", kind="budget")
        rid = grant["id"]
        kwargs = {"max_tokens": grant["completionTokens"]} if grant["completionTokens"] else {}
        try:
            response = self.provider.complete(messages, tools=tools, **kwargs)
        except ProviderError as exc:
            if never_processed(exc):
                self.brain.queen_chat_commit(self.store, rid, released=True)
            raise
        p, c, cost, used_model, cached = _figures(response)
        if p is not None:
            self._last_prompt, self._last_bytes = p, size
        if rid and (p is None) != (c is None):  # a figure left out counts at its reserved size
            p, c = prompt if p is None else p, (grant["completionTokens"] or MAX_COMPLETION) if c is None else c
        for text in self.brain.queen_chat_commit(self.store, rid, p, c, cost, billed, used_model or model,
                                                       cached=cached):
            if self.notify:
                self.notify(text)
        return response
