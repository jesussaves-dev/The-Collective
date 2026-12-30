"""Agent loop: session events <-> provider <-> tool dispatch.

Logging: every log line is prefixed with ``[<internalId>]`` when a
designation dict ``{"internalId": ..., "display": ...}`` is supplied.
Only the ``internalId`` is ever emitted — display names are presentation
data and are never parsed or logged.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from .sessions import SessionStore

__all__ = ["AgentError", "run_agent", "build_messages", "messages_from_events"]


class AgentError(Exception):
    """The agent loop could not finish (e.g. max_steps exceeded)."""


def _event_content(event: dict) -> str:
    content = event.get("content")
    if content is None:
        content = event.get("text", "")
    return content if isinstance(content, str) else str(content)


def build_messages(events: list, serve_owned_recall: bool = True) -> list:
    """Build the prompt view of raw session events.

    A compaction marker (``type`` ``compaction``/``compaction_marker``
    with a ``summary`` field) resets the prompt view: all earlier
    messages are replaced by a single ``system`` message carrying the
    summary verbatim.  The raw JSONL history is never touched here.
    A ``tool_error`` already represented by a ``tool_result`` for the
    same tool_call_id is not duplicated in the prompt.

    ``serve_owned_recall=False`` (no validating recall resolver for
    this turn — e.g. ``--no-recall`` or a restored session without
    fresh vault/redaction validation) drops ALL owned recall blocks,
    matching the baseline session-start suppressed state: stored
    recall is never re-served unvalidated.
    """
    # context-hook policy (documented): within the post-compaction tail,
    # only the LATEST owned recall block survives, and none when the
    # latest recall event is suppressed/empty. Owned means
    # customType == "collective.recall" (baseline isRecall parity).
    tail_start = 0
    for i, ev in enumerate(events or []):
        if isinstance(ev, dict) and ev.get("type") in ("compaction", "compaction_marker"):
            tail_start = i + 1
    live_recall_idx = None
    if serve_owned_recall:
        for i in range(len(events or []) - 1, tail_start - 1, -1):
            ev = events[i]
            if (isinstance(ev, dict) and ev.get("type") == "recall"
                    and ev.get("customType") == "collective.recall"):
                if not ev.get("suppressed") and ev.get("content"):
                    live_recall_idx = i
                break
    messages: list = []
    seen_tool_results: set = set()
    pending_tool_calls: list = []

    def flush_pending() -> None:
        # Interrupted turn: synthesize missing results immediately after the
        # assistant tool_calls block, before any non-tool message (providers
        # reject tool messages that do not directly follow their call).
        while pending_tool_calls:
            tid = pending_tool_calls.pop(0)
            messages.append({
                "role": "tool",
                "content": json.dumps(
                    {"error": "tool result missing (interrupted turn)", "tool_call_id": tid}
                ),
                "tool_call_id": tid,
            })
    for idx, event in enumerate(events or []):
        if not isinstance(event, dict):
            continue
        etype = event.get("type")
        if etype in ("compaction", "compaction_marker"):
            summary = event.get("summary")
            if summary is None:
                summary = event.get("content", event.get("text", ""))
            messages = [
                {"role": "system", "content": str(summary)}
            ]
            seen_tool_results = set()
            pending_tool_calls = []
        elif etype == "recall":
            flush_pending()
            if idx == live_recall_idx:
                messages.append({"role": "system", "content": _event_content(event)})
        elif etype == "user":
            flush_pending()
            messages.append({"role": "user", "content": _event_content(event)})
        elif etype == "assistant":
            flush_pending()
            msg = {"role": "assistant", "content": _event_content(event)}
            raw_calls = event.get("tool_calls")
            if isinstance(raw_calls, list) and raw_calls:
                msg["tool_calls"] = [
                    {
                        "id": str(c.get("id") or ""),
                        "type": "function",
                        "function": {
                            "name": str(c.get("name") or ""),
                            "arguments": (
                                json.dumps(c.get("arguments"))
                                if isinstance(c.get("arguments"), dict)
                                else str(c.get("arguments") or "")
                            ),
                        },
                    }
                    for c in raw_calls if isinstance(c, dict)
                ]
                pending_tool_calls.extend(
                    str(c.get("id") or "") for c in raw_calls if isinstance(c, dict)
                )
            messages.append(msg)
        elif etype == "tool_result":
            tool_call_id = str(event.get("tool_call_id") or "")
            seen_tool_results.add(tool_call_id)
            if tool_call_id in pending_tool_calls:
                pending_tool_calls.remove(tool_call_id)
            msg: dict[str, Any] = {
                "role": "tool",
                "content": _event_content(event),
            }
            if tool_call_id:
                msg["tool_call_id"] = tool_call_id
            if event.get("name"):
                msg["name"] = event["name"]
            messages.append(msg)
        elif etype == "tool_error":
            tool_call_id = str(event.get("tool_call_id") or "")
            if tool_call_id in pending_tool_calls:
                pending_tool_calls.remove(tool_call_id)
            if tool_call_id and tool_call_id in seen_tool_results:
                continue
            content = event.get("error") or _event_content(event)
            msg = {
                "role": "tool",
                "content": content if isinstance(content, str) else str(content),
            }
            if tool_call_id:
                msg["tool_call_id"] = tool_call_id
            if event.get("name"):
                msg["name"] = event["name"]
            messages.append(msg)
        elif event.get("role"):
            # Generic role/content event.
            flush_pending()
            messages.append(
                {"role": event["role"], "content": _event_content(event)}
            )
    flush_pending()
    return messages


messages_from_events = build_messages


def _normalize_tool_calls(raw_calls: Any) -> list:
    """Return [{id, name, arguments(dict), arguments_error(str|None)}]."""
    calls = []
    for raw in raw_calls or []:
        if hasattr(raw, "name"):  # ProviderResponse ToolCall
            call_id = str(getattr(raw, "id", "") or "")
            name = str(getattr(raw, "name", "") or "")
            args = getattr(raw, "arguments", {})
            provider_error = getattr(raw, "arguments_error", None) or None
            if provider_error:
                calls.append(
                    {"id": call_id, "name": name,
                     "arguments": args if isinstance(args, dict) else {},
                     "arguments_error": str(provider_error)}
                )
            elif isinstance(args, dict):
                calls.append(
                    {"id": call_id, "name": name, "arguments": args,
                     "arguments_error": None}
                )
            else:
                parsed, err = _parse_arguments(args)
                calls.append(
                    {"id": call_id, "name": name, "arguments": parsed,
                     "arguments_error": err}
                )
            continue
        if not isinstance(raw, dict):
            continue
        fn = raw.get("function") or {}
        name = str(fn.get("name") or raw.get("name") or "")
        call_id = str(raw.get("id") or "")
        raw_args = fn.get("arguments", raw.get("arguments", {}))
        if isinstance(raw_args, dict):
            calls.append({"id": call_id, "name": name, "arguments": raw_args,
                          "arguments_error": None})
        else:
            parsed, err = _parse_arguments(raw_args)
            calls.append({"id": call_id, "name": name, "arguments": parsed,
                          "arguments_error": err})
    return calls


def _parse_arguments(raw_args: Any):
    if raw_args is None or raw_args == "":
        return {}, None
    if isinstance(raw_args, dict):
        return dict(raw_args), None
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            return {}, f"invalid JSON tool arguments: {exc}"
        if not isinstance(parsed, dict):
            return {}, "tool arguments must be a JSON object"
        return parsed, None
    return {}, f"tool arguments must be a dict, got {type(raw_args).__name__}"


def _normalize_response(response: Any):
    """Return (content:str|None, tool_calls:list) from any provider shape."""
    if response is None:
        return None, []
    if isinstance(response, dict) and isinstance(response.get("choices"), list):
        choice = response["choices"][0] if response["choices"] else {}
        message = (choice or {}).get("message") or {}
        return message.get("content"), _normalize_tool_calls(
            message.get("tool_calls")
        )
    content = getattr(response, "content", None)
    if content is None and isinstance(response, dict):
        content = response.get("content")
    raw_calls = getattr(response, "tool_calls", None)
    if raw_calls is None and isinstance(response, dict):
        raw_calls = response.get("tool_calls")
    return content, _normalize_tool_calls(raw_calls)


def _is_error_payload(result: str) -> bool:
    try:
        parsed = json.loads(result)
    except (TypeError, json.JSONDecodeError):
        return False
    return isinstance(parsed, dict) and "error" in parsed


def _apply_recall(store, session_id, recall_fn, budget, objective, emit) -> None:
    """before_agent_start equivalent: resolve recall, append owned block.

    Held-budget reuse: passes ``BUDGET:SHA256`` of the last recall's
    details so the resolver can replay unchanged text. Dedupe by wrapped
    content — an unchanged recall appends nothing. Unavailable/empty/
    no-notes recall appends a suppressed block (prompt view then drops
    ALL owned recall) and never replays stale content.
    """
    from .recall import NO_NOTES_PREFIX, last_recall, recall_sha, wrap_recall

    events = store.load(session_id)
    last = last_recall(events)
    held = None
    details = last.get("details") if isinstance(last, dict) else None
    if (isinstance(details, dict) and isinstance(details.get("sha"), str)
            and details.get("budget") == budget):
        # Held reuse only at the SAME budget it was rendered (baseline):
        # a budget change re-renders rather than replaying stale-budget
        # text under new-budget metadata.
        held = f"{budget}:{details['sha']}"
    try:
        raw = recall_fn(budget=budget, held=held, objective=objective)
    except Exception:
        raw = None  # never replay unvalidated content on resolver failure
    import re as _re
    raw_text = "" if raw is None else str(raw)
    empty_resume = bool(_re.match(r">>>[^\n]*\n\(no notes yet", raw_text))
    if not raw_text.strip() or raw_text.startswith(NO_NOTES_PREFIX) or empty_resume:
        store.append(session_id, {"type": "recall",
                                   "customType": "collective.recall",
                                   "content": None, "suppressed": True})
        emit("recall suppressed")
        return
    wrapped = wrap_recall(str(raw))
    if last is not None and last.get("content") == wrapped:
        emit("recall unchanged (held)")
        return
    store.append(session_id, {"type": "recall",
                              "customType": "collective.recall",
                              "content": wrapped,
                              "details": {"budget": budget,
                                          "sha": recall_sha(str(raw))}})
    emit("recall injected")


def run_agent(
    store: SessionStore,
    session_id: str,
    user_text: str,
    provider: Any,
    registry: Any,
    designation: Optional[dict] = None,
    max_steps: int = 8,
    log: Callable[[str], None] = print,
    recall_fn: Optional[Callable[..., Optional[str]]] = None,
    budget: int = 1500,
    objective: Optional[str] = None,
    revive: bool = False,
) -> str:
    """Run one user turn to completion; return the final assistant text.

    Appends a ``user`` event, then loops: build messages from session
    events, call ``provider.complete(messages, tools=registry.specs())``;
    on tool calls, dispatch each, append ``tool_result`` (plus a
    ``tool_error`` when dispatch/argument parsing failed) and continue;
    otherwise append ``assistant`` and return its content.  Exceeding
    ``max_steps`` provider calls raises :class:`AgentError`.
    """
    if revive:
        # before_agent_start "revive" batch: empty prompt, discarded
        # result — inject nothing, append nothing (documented contract).
        return ""
    if max_steps < 1:
        raise ValueError("max_steps must be >= 1")
    def _safe(text: Any) -> str:
        return "".join("?" if (ord(c) < 32 or ord(c) == 127) else c for c in str(text))[:160]

    internal_id = None
    if isinstance(designation, dict):
        value = designation.get("internalId")
        internal_id = _safe(value) if value else None

    def emit(message: str) -> None:
        if log is None:
            return
        log(f"[{internal_id}] {_safe(message)}" if internal_id else _safe(message))

    if recall_fn is not None:
        _apply_recall(store, session_id, recall_fn, budget, objective, emit)
    store.append(
        session_id,
        {"type": "user", "role": "user", "content": str(user_text)},
    )
    emit(f"session={session_id} turn started")

    for step in range(1, max_steps + 1):
        messages = build_messages(store.load(session_id),
                                  serve_owned_recall=recall_fn is not None)
        specs = registry.specs() if registry is not None else []
        emit(f"step={step} provider call messages={len(messages)}")
        response = provider.complete(messages, tools=specs)
        content, tool_calls = _normalize_response(response)

        if not tool_calls:
            text = content if isinstance(content, str) else (
                "" if content is None else str(content)
            )
            store.append(
                session_id,
                {"type": "assistant", "role": "assistant", "content": text},
            )
            emit(f"step={step} done")
            return text

        store.append(
            session_id,
            {"type": "assistant", "role": "assistant",
             "content": content if isinstance(content, str) else "",
             "tool_calls": [
                 {"id": c["id"], "name": c["name"], "arguments": c["arguments"]}
                 for c in tool_calls
             ]},
        )
        for call in tool_calls:
            call_id, name = call["id"], call["name"]
            emit(f"step={step} tool_call name={name} id={call_id}")
            if call["arguments_error"]:
                payload = json.dumps(
                    {"error": call["arguments_error"], "tool": name,
                     "tool_call_id": call_id}
                )
                store.append(
                    session_id,
                    {"type": "tool_result", "tool_call_id": call_id,
                     "name": name, "content": payload},
                )
                store.append(
                    session_id,
                    {"type": "tool_error", "tool_call_id": call_id,
                     "name": name, "error": call["arguments_error"],
                     "content": payload},
                )
                emit(f"step={step} tool_error name={name} bad arguments")
                continue
            if registry is None:
                result = json.dumps(
                    {"error": f"unknown tool: {name!r}", "tool": name}
                )
            else:
                result = registry.dispatch(name, call["arguments"])
            if not isinstance(result, str):
                result = str(result)
            store.append(
                session_id,
                {"type": "tool_result", "tool_call_id": call_id,
                 "name": name, "content": result},
            )
            if _is_error_payload(result):
                store.append(
                    session_id,
                    {"type": "tool_error", "tool_call_id": call_id,
                     "name": name,
                     "error": json.loads(result).get("error", result),
                     "content": result},
                )
                emit(f"step={step} tool_error name={name}")
            else:
                emit(f"step={step} tool_result name={name}")

    raise AgentError(
        f"agent exceeded max_steps={max_steps} without a final answer "
        f"(session={session_id})"
    )
