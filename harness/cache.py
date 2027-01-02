"""What each provider call got from the prompt cache, and why it lost any.

Every call's ``step`` event carries a fingerprint of the prompt it sent, the
assistant event the provider's figures. From two calls in a row follows how
much of the first prompt the second should have found in the cache, how much
it did not, and which change of ours, if any, explains it.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from typing import Any, Optional

from .context import COMPACTION

__all__ = ["fingerprint", "cache_loss", "session_usage"]

_IDLE_SECONDS = 300
_SLACK_TOKENS = 1024  # caches work in blocks: a small rest is not a loss


def _sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def fingerprint(messages: list, tools: list) -> dict:
    return {"messages": len(messages), "sha": _sha(messages), "tools": _sha(tools)}


def cache_loss(events: list, messages: list, tools: list, telemetry: Optional[dict], now: float) -> dict:
    """``cache_lost`` tokens and ``cache_loss_cause`` for the call that just
    answered; {} when nothing was lost or the provider does not say.
    `events`: the session before that call."""
    cached = (telemetry or {}).get("cached_tokens")
    last = next((i for i in range(len(events) - 1, -1, -1) if events[i].get("type") == "assistant"
                 and (events[i].get("telemetry") or {}).get("prompt_tokens")), None)
    if not isinstance(cached, int) or last is None:
        return {}
    before = events[last]["telemetry"]
    step = next((ev for ev in reversed(events[:last]) if ev.get("type") == "step"), {})
    since = events[last + 1:]
    compacted = any(ev.get("type") in COMPACTION for ev in since)
    expected = before["prompt_tokens"]
    if compacted:  # what is gone from the prompt is not re-sent, only the rest is paid again
        expected = min(expected, (telemetry or {}).get("prompt_tokens") or expected)
    lost = expected - cached
    if lost <= max(_SLACK_TOKENS, expected // 10):
        return {}
    was = step.get("prompt") or {}
    if before.get("model") != telemetry.get("model"):
        cause = "model changed"
    elif compacted:
        cause = "compaction"
    elif was and was["tools"] != _sha(tools):
        cause = "tools changed"
    elif was and was["sha"] != _sha(messages[:was["messages"]]):
        cause = "vault text changed" if any(ev.get("type") in ("recall", "context") for ev in since) else "history changed"
    elif step.get("at") and now - step["at"] > _IDLE_SECONDS:
        cause = "idle"
    else:
        cause = "provider"
    return {"cache_lost": lost, "cache_loss_cause": cause}


def session_usage(events: list) -> dict:
    """One session's calls, added up. Figures a provider left out are not
    guessed: `unreported` counts the calls without cache figures."""
    out: dict = {"calls": 0, "prompt": 0, "cached": 0, "output": 0, "cost": 0.0, "unreported": 0, "lost": {},
                 "models": {}}
    waits, totals = [], []
    for ev in events or []:
        tel = ev.get("telemetry") if isinstance(ev, dict) and ev.get("type") == "assistant" else None
        if not isinstance(tel, dict) or "prompt_tokens" not in tel:
            continue
        out["calls"] += 1
        out["prompt"] += tel["prompt_tokens"]
        out["output"] += tel.get("completion_tokens") or 0
        out["cost"] += tel.get("cost") or 0
        out["models"][tel.get("model")] = out["models"].get(tel.get("model"), 0) + 1
        if "cached_tokens" in tel:
            out["cached"] += tel["cached_tokens"]
        else:
            out["unreported"] += 1
        if tel.get("cache_lost"):
            row = out["lost"].setdefault(tel.get("cache_loss_cause") or "unknown", {"calls": 0, "tokens": 0})
            row["calls"] += 1
            row["tokens"] += tel["cache_lost"]
        waits += [tel["ttfb_ms"]] if "ttfb_ms" in tel else []
        totals += [tel["total_ms"]] if "total_ms" in tel else []
    out["fresh"] = out["prompt"] - out["cached"]
    out["hit_rate"] = round(out["cached"] / out["prompt"], 4) if out["prompt"] else None
    out["ttfb_ms"] = int(statistics.median(waits)) if waits else None
    out["total_ms"] = int(sum(totals)) if totals else None
    return out
