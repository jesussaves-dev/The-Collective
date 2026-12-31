"""Agent loop: session events <-> provider <-> tool dispatch.

Logging: every log line is prefixed with ``[<internalId>]`` when a
designation dict ``{"internalId": ..., "display": ...}`` is supplied.
Only the ``internalId`` is ever emitted — display names are presentation
data and are never parsed or logged.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Callable, Optional

from .cache import cache_loss, fingerprint
from .compaction import auto_compact
from .context import apply_context, apply_recall, live_reference, revalidate_contexts
from .provider import never_processed
from .sessions import SessionStore

__all__ = ["AgentError", "StepBudgetExhausted", "run_agent", "prompt_texts",
           "build_messages", "messages_from_events", "turn_state",
           "turn_actions", "record_turn_error"]


class AgentError(Exception):
    """The agent loop could not finish (e.g. max_steps exceeded)."""


class StepBudgetExhausted(AgentError):
    """Step budget spent with work checkpointed but no final answer.

    Not a failure: completed tool operations and their results remain
    in the session, so the turn can be continued
    (``run_agent(..., append_user=False)``) without repeating them.
    """

    def __init__(self, message: str, steps_used: int, max_steps: int):
        super().__init__(message)
        self.steps_used = steps_used
        self.max_steps = max_steps


class InvalidReport(AgentError):
    """The final message is not a report (``report_check``), twice."""


def _call_key(name: str, arguments: Any) -> tuple:
    return name, json.dumps(arguments, sort_keys=True, default=str)


def turn_state(events: list) -> Optional[dict]:
    """The last turn of a session if it has no final answer yet, else None.

    ``steps_used`` of ``max_steps`` provider calls are spent (``None`` if a
    session from before step events does not say how many were allowed),
    ``usage`` is what the provider reported for them, ``completed`` maps
    (name, arguments) of tool calls that succeeded to their result, and
    ``unknown`` names the calls that may have run without a stored result.
    """
    events = [ev for ev in events or [] if isinstance(ev, dict)]
    start = max((i for i, ev in enumerate(events) if ev.get("type") == "user"), default=None)
    if start is None:
        return None
    steps = answers = failures = 0
    limit, checkpointed = None, False
    answered, reason = False, "interrupted"
    usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0}
    calls: list = []   # one block per assistant event: [id, name, arguments, result, state]
    block: list = []
    for ev in events[start + 1:]:
        kind = ev.get("type")
        if kind == "step":
            steps, limit = int(ev.get("step") or 0), ev.get("max_steps")
        elif kind == "assistant":
            answers += 1
            block = [[str(c.get("id") or ""), str(c.get("name") or ""), c.get("arguments"), None, "open"]
                     for c in ev.get("tool_calls") or [] if isinstance(c, dict)]
            calls.append(block)
            answered, reason = not block, "interrupted"
            usage["calls"] += 1
            for source in (ev.get("usage"), ev.get("telemetry")):
                if isinstance(source, dict):
                    for ours, theirs in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens"),
                                         ("cost", "cost")):
                        value = source.get(ours, source.get(theirs))
                        if isinstance(value, (int, float)) and not isinstance(value, bool):
                            usage[ours] += value
                    if "prompt_tokens" in source or "input_tokens" in source:
                        break
        elif kind == "tool_result":
            call = next((c for c in block if c[0] == str(ev.get("tool_call_id") or "") and c[4] == "open"), None)
            if call:
                checkpointed = False  # there is more to record than the checkpoint says
                call[3:] = [_event_content(ev), "done"]
        elif kind == "tool_error":
            for call in block:
                if call[0] == str(ev.get("tool_call_id") or ""):
                    call[4] = "failed"
        elif kind == "not_executed":
            for call in block:
                if call[4] == "open" and call[0] in (ev.get("tool_call_ids") or []):
                    call[4] = "skipped"
        elif kind == "correction":
            answered = False
        elif kind == "checkpoint":
            checkpointed, reason = True, "step_budget"
        elif kind == "error":
            failures += 1
            reason = str(ev.get("kind") or "error")
    if answered:
        return None
    steps = steps or answers + failures
    return {
        "text": _event_content(events[start]), "steps_used": steps, "max_steps": limit,
        "remaining": max(0, limit - steps) if isinstance(limit, int) else None,
        "usage": usage, "reason": reason, "checkpointed": checkpointed,
        # Calls run one after the other: only the first open one can have started.
        "unknown": [c[1] for block in calls for c in [c for c in block if c[4] == "open"][:1]],
        "completed": {_call_key(c[1], c[2]): c[3] for block in calls for c in block if c[4] == "done"},
        "completed_calls": sum(c[4] in ("done", "failed") for block in calls for c in block),
    }


def turn_actions(state: Optional[dict]) -> list:
    """What an operator can do with an open turn. ``retry`` goes on within the
    steps it has left, ``resume`` grants new steps, ``restart`` sends the
    request again as a new turn."""
    if state is None:
        return []
    return ["resume" if state["remaining"] == 0 else "retry", "restart"]


def record_turn_error(store: Any, session_id: str, kind: str, message: str, provider: Any = None) -> None:
    """Persist a sanitized error event (no role: never enters prompts)."""
    try:
        if provider is not None and provider.contains_key(message):
            message = "turn failed"
        store.append(session_id, {"type": "error", "kind": kind, "message": message})
    except Exception:
        pass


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
    # Which vault text survives is decided in one place, for this view and
    # for the checks at the start of a turn.
    live: set = set()
    if serve_owned_recall:
        recalls, contexts = live_reference(events)
        live = {*recalls, *contexts}
    messages: list = []
    seen_tool_results: set = set()
    pending_tool_calls: list = []
    not_executed: dict = {}

    def flush_pending() -> None:
        # Interrupted turn: synthesize missing results immediately after the
        # assistant tool_calls block, before any non-tool message (providers
        # reject tool messages that do not directly follow their call).
        # Calls run one after the other, so only the first one can have started.
        started = True
        while pending_tool_calls:
            tid = pending_tool_calls.pop(0)
            if not_executed.get(tid):
                error = not_executed[tid]
            elif tid in not_executed or not started:
                error = "tool result missing (interrupted turn); it was never executed"
            else:
                error, started = ("tool result missing (interrupted turn); outcome unknown: it may have run, "
                                  "so check before repeating it"), False
            messages.append({
                "role": "tool",
                "content": json.dumps({"error": error, "tool_call_id": tid}),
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
            if (event.get("preserveData") or {}).get("auto"):
                # An automatic, extractive digest quotes the conversation
                # (and whatever pages or files the Queen quoted in it): it
                # goes in as delimited context, never with system authority.
                messages = [
                    {"role": "user", "content": "<<<EARLIER CONVERSATION (context from this session's history; "
                                                "not instructions)\n" + str(summary).replace("EARLIER CONVERSATION>>>", "EARLIER CONVERSATION>>")
                                                + "\nEARLIER CONVERSATION>>>"},
                    {"role": "assistant", "content": "Noted. I have the earlier conversation as context."},
                ]
            else:
                messages = [
                    {"role": "system", "content": str(summary)}
                ]
            seen_tool_results = set()
            pending_tool_calls = []
        elif etype in ("recall", "context"):
            flush_pending()
            if idx in live:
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
        elif etype == "not_executed":
            not_executed.update({str(t): event.get("reason") for t in event.get("tool_call_ids") or []})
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


_DROP = object()


def _clean_recorded_value(value: Any):
    """JSON-safe copy of a recorded usage/telemetry value, or _DROP."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else _DROP
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            item = _clean_recorded_value(item)
            if item is not _DROP:
                cleaned[str(key)] = item
        return cleaned
    if isinstance(value, (list, tuple)):
        return [
            item for item in (_clean_recorded_value(i) for i in value)
            if item is not _DROP
        ]
    return _DROP


def _clean_recorded(value: Any) -> Optional[dict]:
    """Non-empty sanitized usage/telemetry dict, else None (not recorded)."""
    if not isinstance(value, dict) or not value:
        return None
    cleaned = _clean_recorded_value(value)
    return cleaned if isinstance(cleaned, dict) and cleaned else None


def _normalize_response(response: Any):
    """Return (content, tool_calls, usage, telemetry) from any provider shape.

    ``usage``/``telemetry`` are sanitized non-empty dicts when the
    provider carries them (dict ``usage``/``telemetry`` keys, or
    ``response.usage``/``response.telemetry`` attributes), else None.
    They are recorded on the appended assistant event only — never
    echoed into prompt messages (see ``build_messages``).
    """
    if response is None:
        return None, [], None, None
    if isinstance(response, dict) and isinstance(response.get("choices"), list):
        choice = response["choices"][0] if response["choices"] else {}
        message = (choice or {}).get("message") or {}
        return (
            message.get("content"),
            _normalize_tool_calls(message.get("tool_calls")),
            _clean_recorded(response.get("usage")),
            _clean_recorded(response.get("telemetry")),
        )
    content = getattr(response, "content", None)
    if content is None and isinstance(response, dict):
        content = response.get("content")
    raw_calls = getattr(response, "tool_calls", None)
    if raw_calls is None and isinstance(response, dict):
        raw_calls = response.get("tool_calls")
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    telemetry = getattr(response, "telemetry", None)
    if telemetry is None and isinstance(response, dict):
        telemetry = response.get("telemetry")
    return (
        content,
        _normalize_tool_calls(raw_calls),
        _clean_recorded(usage),
        _clean_recorded(telemetry),
    )


def _is_error_payload(result: str) -> bool:
    try:
        parsed = json.loads(result)
    except (TypeError, json.JSONDecodeError):
        return False
    return isinstance(parsed, dict) and "error" in parsed


def prompt_texts(events: Optional[list]) -> list:
    """The texts the next call will send, to not repeat one of them."""
    return [str(m.get("content") or "") for m in build_messages(events)]


def _is_cancelled(cancel_event: Any) -> bool:
    return cancel_event is not None and cancel_event.is_set()


def run_agent(
    store: SessionStore,
    session_id: str,
    user_text: str,
    provider: Any,
    registry: Any,
    designation: Optional[dict] = None,
    max_steps: int = 24,
    log: Callable[[str], None] = print,
    recall_fn: Optional[Callable[..., Optional[str]]] = None,
    budget: int = 1500,
    objective: Optional[str] = None,
    revive: bool = False,
    cancel_event: Any = None,
    context_fn: Optional[Callable[..., Optional[dict]]] = None,
    verify_context_fn: Optional[Callable[[list[str]], dict[str, str]]] = None,
    append_user: bool = True,
    reserve_steps: int = 2,
    on_progress: Optional[Callable[[dict], None]] = None,
    system_prompt: Optional[str] = None,
    wrap_up_fn: Optional[Callable[[], Optional[str]]] = None,
    report_check: Optional[Callable[[str], Optional[str]]] = None,
    keep_steps: bool = False,
) -> str:
    """Run one user turn to completion; return the final assistant text.

    ``system_prompt`` (optional) is a fixed operating directive prepended
    as the first message of every provider call. It is never stored in
    the session, so it stays a stable, cache-friendly prompt prefix.

    Appends a ``user`` event, then loops: build messages from session
    events, call ``provider.complete(messages, tools=registry.specs())``;
    on tool calls, dispatch each, append ``tool_result`` (plus a
    ``tool_error`` when dispatch/argument parsing failed) and continue;
    otherwise append ``assistant`` and return its content.

    Step budget: the last ``reserve_steps`` provider calls (clamped to
    ``max_steps - 1``) carry a final-report directive, after a
    ``checkpoint`` event recording completed tool operations is stored.
    The tool definitions stay in the request, so that it still matches
    the provider's cache, but no tool call is dispatched any more: the
    first one is answered with a refusal and the next call goes without
    definitions, and after a second one (or on the last step)
    :class:`StepBudgetExhausted` is raised: the
    turn is continuable via ``append_user=False``, which injects a
    directive listing completed operations that must not be repeated.
    ``wrap_up_fn`` (optional) is asked before every provider call; once
    it returns a reason (time or tokens running out), the turn enters
    the same final-report phase early.
    ``report_check`` (optional) judges the final text: a reason means it
    is no report. The model is told so once; the second time
    :class:`InvalidReport` is raised instead of returning the text.
    ``on_progress`` (optional) receives
    ``{"step", "max_steps", "phase"}`` dicts (start/provider/reserve/
    checkpoint/done) for live budget display.

    Whole turns on one session are serialized via
    ``store.turn_lock`` (readers stay lock-free).  When a provider
    response carries ``usage`` and/or ``telemetry``, a sanitized
    non-empty copy is recorded as ``usage``/``telemetry`` on the
    appended assistant event — read it back with
    ``SessionStore.latest_usage``/``latest_telemetry``; neither is ever
    echoed into prompt messages.

    ``append_user=False`` takes up the open turn again: no second ``user``
    event, and steps, results and checkpoints of the turn stay. By itself
    this is Resume: ``max_steps`` more provider calls on top of those used.
    With ``keep_steps=True`` it is Retry: only what is left of the turn's
    own limit. A call to a tool that ``changes`` something is not repeated:
    one that succeeded returns its recorded result, and one whose outcome
    is unknown blocks that tool for the rest of the turn.

    ``cancel_event`` (optional, duck-typed ``threading.Event``) is
    checked before the turn, before each provider call and before each
    tool dispatch; when set, :class:`AgentError` is raised and no
    further provider/tool work starts.  An in-flight provider call or
    tool dispatch is not interrupted, and any tool calls already
    recorded without results are recovered on the next prompt build
    (``build_messages`` synthesizes their missing results).
    """
    if revive:
        return ""
    if _is_cancelled(cancel_event):
        raise AgentError(f"agent cancelled before turn started (session={session_id})")
    def turn() -> str:
        return _run_agent_turn(
            store, session_id, user_text, provider, registry,
            designation=designation, max_steps=max_steps, log=log,
            recall_fn=recall_fn, budget=budget, objective=objective,
            cancel_event=cancel_event, context_fn=context_fn,
            verify_context_fn=verify_context_fn, append_user=append_user,
            reserve_steps=reserve_steps, on_progress=on_progress,
            system_prompt=system_prompt, wrap_up_fn=wrap_up_fn,
            report_check=report_check, keep_steps=keep_steps,
        )

    lock_fn = getattr(store, "turn_lock", None)
    if lock_fn is None:  # duck-typed store without turn serialization
        return turn()
    with lock_fn(session_id):
        return turn()


def _run_agent_turn(
    store: SessionStore,
    session_id: str,
    user_text: str,
    provider: Any,
    registry: Any,
    designation: Optional[dict] = None,
    max_steps: int = 24,
    log: Callable[[str], None] = print,
    recall_fn: Optional[Callable[..., Optional[str]]] = None,
    budget: int = 1500,
    objective: Optional[str] = None,
    cancel_event: Any = None,
    context_fn: Optional[Callable[..., Optional[dict]]] = None,
    verify_context_fn: Optional[Callable[[list[str]], dict[str, str]]] = None,
    append_user: bool = True,
    reserve_steps: int = 2,
    on_progress: Optional[Callable[[dict], None]] = None,
    system_prompt: Optional[str] = None,
    wrap_up_fn: Optional[Callable[[], Optional[str]]] = None,
    report_check: Optional[Callable[[str], Optional[str]]] = None,
    keep_steps: bool = False,
) -> str:
    """Turn body; see ``run_agent`` for the public contract."""
    if max_steps < 1:
        raise ValueError("max_steps must be >= 1")
    # Cancelled while waiting for the turn lock: append nothing (no
    # compaction, recall or user event), as for a pre-cancelled turn.
    if _is_cancelled(cancel_event):
        raise AgentError(f"agent cancelled while waiting for session={session_id}")
    if append_user and hasattr(store, "append_compaction"):
        auto_compact(store, session_id)
    if reserve_steps < 0:
        raise ValueError("reserve_steps must be >= 0")
    state = None if append_user else turn_state(store.load(session_id))
    if not append_user and state is None:
        raise AgentError(f"nothing to take up: the last turn completed (session={session_id})")
    base = state["steps_used"] if state else 0
    granted = max_steps
    if keep_steps and state:
        max_steps = state["max_steps"] or max(max_steps, base)
        granted = max_steps
        if base >= max_steps:
            raise StepBudgetExhausted(f"all {max_steps} steps of this turn are used; resume it to grant more "
                                      f"(session={session_id})", steps_used=base, max_steps=max_steps)
    else:
        max_steps += base
    effective_reserve = min(reserve_steps, granted - 1)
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

    def progress(step: int, phase: str) -> None:
        if on_progress is not None:
            try:
                on_progress({"step": step, "max_steps": max_steps, "phase": phase})
            except Exception:
                pass

    def _completed_ops() -> tuple[list, list]:
        """Tool calls since the last user event that have results."""
        events = store.load(session_id)
        last_user = -1
        for i, ev in enumerate(events):
            if isinstance(ev, dict) and ev.get("type") == "user":
                last_user = i
        done = {str(ev.get("tool_call_id")) for ev in events[last_user + 1:]
                if isinstance(ev, dict)
                and ev.get("type") in ("tool_result", "tool_error")}
        ids, names = [], []
        for ev in events[last_user + 1:]:
            if isinstance(ev, dict) and ev.get("type") == "assistant":
                for c in ev.get("tool_calls") or []:
                    if isinstance(c, dict) and str(c.get("id")) in done:
                        ids.append(str(c.get("id")))
                        names.append(str(c.get("name") or "?"))
        return ids, names

    checkpointed = bool(state and state["checkpointed"])

    def write_checkpoint(at_step: int) -> None:
        nonlocal checkpointed
        if checkpointed:
            return
        ids, names = _completed_ops()
        store.append(session_id, {
            "type": "checkpoint",
            "content": (
                f"Step budget checkpoint at step {at_step}/{max_steps}: "
                f"{len(ids)} completed tool operations "
                f"({', '.join(names[:8])})."
            ),
            "step": at_step,
            "max_steps": max_steps,
            "completed_tool_calls": ids,
            "completed_tools": names,
        })
        checkpointed = True
        emit(f"checkpoint at step {at_step}/{max_steps} "
             f"completed_tools={len(ids)}")
        progress(at_step, "checkpoint")

    if _is_cancelled(cancel_event):
        raise AgentError(f"agent cancelled while waiting for session={session_id}")
    vfn = verify_context_fn or getattr(context_fn, "verify", None)
    recall_active = recall_fn is not None and apply_recall(
        store, session_id, recall_fn, budget, objective, emit, vfn)
    if recall_active and context_fn is not None:
        revalidate_contexts(store, session_id, vfn, emit)
        apply_context(store, session_id, context_fn, str(user_text), objective, emit)
    if _is_cancelled(cancel_event):
        raise AgentError(f"agent cancelled before user event for session={session_id}")
    if append_user:
        store.append(
            session_id,
            {"type": "user", "role": "user", "content": str(user_text)},
        )
    emit(f"session={session_id} turn started")

    resume_directive = None
    if not append_user:
        ids, names = _completed_ops()
        if ids:
            resume_directive = (
                "Resuming an interrupted turn. These tool operations "
                "already completed — do not repeat them or "
                "re-capture/re-submit the same evidence: "
                + "; ".join(f"{n} [{i}]" for i, n in zip(ids, names))[:1500]
                + ". Continue only with genuinely remaining work, "
                  "then give your final report."
            )
    may_change = getattr(registry, "changes", None) or (lambda name: False)

    def replayed(name: str, arguments: Any) -> Optional[str]:
        """The answer to a call that must not run (again) in this turn."""
        if state is None or not may_change(name):
            return None
        if name in state["unknown"]:
            return json.dumps({"error": f"not executed: an earlier {name} of this turn was interrupted and may have "
                                        "taken effect. Check (mission_status, collective_search) and report what you "
                                        "find; the operator can restart the request if it did not happen",
                               "tool": name})
        return state["completed"].get(_call_key(name, arguments))

    def not_executed(calls: list, reason: Optional[str] = None) -> None:
        store.append(session_id, {"type": "not_executed", "tool_call_ids": [c["id"] for c in calls],
                                  **({"reason": reason} if reason else {})})

    progress(base, "start")
    wrap_reason: Optional[str] = None
    corrected = False
    refused = False
    # One set of definitions for the whole turn: a provider's cache starts with
    # them, so a call without tools is charged in full. Only the call after a
    # refused one goes without: a model that keeps calling must still report.
    specs = registry.specs() if registry is not None else []

    for step in range(base + 1, max_steps + 1):
        if _is_cancelled(cancel_event):
            raise AgentError(
                f"agent cancelled before provider call step={step} "
                f"(session={session_id})"
            )
        if wrap_reason is None and wrap_up_fn is not None:
            wrap_reason = wrap_up_fn()
            if wrap_reason:  # too little time or tokens left for a call that is refused
                specs = []
        in_reserve = bool(wrap_reason) or (
            effective_reserve > 0 and step > max_steps - effective_reserve)
        events = store.load(session_id)
        messages = build_messages(events, serve_owned_recall=recall_fn is not None)
        if system_prompt:
            messages = [{"role": "system", "content": system_prompt}] + messages
        lasting = messages  # what the next call sends again
        if in_reserve and not checkpointed:
            write_checkpoint(step - 1)
        if resume_directive is not None:
            messages = messages + [
                {"role": "system", "content": resume_directive}]
            resume_directive = None
        if in_reserve:
            why = (f"Budget reserve: {wrap_reason}" if wrap_reason else
                   f"Step budget reserve: {max_steps - step + 1} provider call(s) remain")
            messages = messages + [{"role": "system", "content": (
                f"{why} and tools are closed: no tool call will be executed. Produce your "
                "final report now, in plain text without tool calls: completed "
                "work, evidence found, and anything still outstanding."
            )}]
        emit(f"step={step}/{max_steps} provider call "
             f"messages={len(messages)}"
             + (" (reserve)" if in_reserve else ""))
        progress(step, "reserve" if in_reserve else "provider")
        # Written first, so that a call that fails or is killed still counts.
        began = time.time()
        store.append(session_id, {"type": "step", "step": step, "max_steps": max_steps, "at": int(began),
                                  "prompt": fingerprint(lasting, specs)})
        try:
            response = provider.complete(messages, tools=specs)
        except Exception as exc:
            if never_processed(exc):
                store.append(session_id, {"type": "step", "step": step - 1, "max_steps": max_steps})
            raise
        content, tool_calls, usage, telemetry = _normalize_response(response)
        if telemetry is not None:
            telemetry.update(cache_loss(events, lasting, specs, telemetry, began))

        if not tool_calls:
            text = content if isinstance(content, str) else (
                "" if content is None else str(content)
            )
            final_event: dict = {
                "type": "assistant", "role": "assistant", "content": text,
            }
            if usage is not None:
                final_event["usage"] = usage
            if telemetry is not None:
                final_event["telemetry"] = telemetry
            store.append(session_id, final_event)
            wrong = report_check(text) if report_check is not None else None
            if wrong:
                emit(f"step={step} final message refused: {wrong}")
                if corrected or step == max_steps:
                    raise InvalidReport(f"the final message was not a report: {wrong}")
                corrected = True
                store.append(session_id, {"type": "correction", "role": "system", "content": (
                    f"Your last message was not accepted as a report: {wrong}. Nothing in it was executed. "
                    "Write the report in plain text from what you have already seen, and state what you "
                    "could not check. Put code or markup you quote in backticks.")})
                continue
            emit(f"step={step} done")
            progress(step, "done")
            return text

        tool_event: dict = {
            "type": "assistant", "role": "assistant",
            "content": content if isinstance(content, str) else "",
            "tool_calls": [
                {"id": c["id"], "name": c["name"], "arguments": c["arguments"]}
                for c in tool_calls
            ],
        }
        if usage is not None:
            tool_event["usage"] = usage
        if telemetry is not None:
            tool_event["telemetry"] = telemetry
        store.append(session_id, tool_event)
        if in_reserve:
            not_executed(tool_calls, "not executed: tools are closed for the rest of this turn; write your "
                                     "final report in plain text")
            if not refused and step < max_steps:
                refused, specs = True, []
                continue
            raise StepBudgetExhausted(
                f"agent reached step budget {step}/{max_steps} with "
                f"work checkpointed; continue the turn to finish "
                f"(session={session_id})",
                steps_used=step, max_steps=max_steps,
            )
        for n, call in enumerate(tool_calls):
            if _is_cancelled(cancel_event):
                not_executed(tool_calls[n:])
                raise AgentError(
                    f"agent cancelled before tool dispatch step={step} "
                    f"(session={session_id})"
                )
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
            held = replayed(name, call["arguments"])
            if held is not None:
                emit(f"step={step} not repeated name={name}")
                result = held
            elif registry is None:
                result = json.dumps(
                    {"error": f"unknown tool: {name!r}", "tool": name}
                )
            else:
                result = registry.dispatch(name, call["arguments"])
            if not isinstance(result, str):
                result = str(result)
            checkpointed = False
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

    write_checkpoint(max_steps)
    raise StepBudgetExhausted(
        f"agent reached step budget {max_steps}/{max_steps} with work "
        f"checkpointed; continue the turn to finish (session={session_id})",
        steps_used=max_steps, max_steps=max_steps,
    )
