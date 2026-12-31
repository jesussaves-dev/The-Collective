"""Deterministic, read-only diagnosis of a mission for the Queen.

Everything here is computed from the mission record, the usage ledger and the
drone transcripts, never by a model. Text that drones wrote is scrubbed,
bounded and marked as untrusted; local paths are replaced.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .sessions import SessionStore

MAX_ATTEMPTS = 12
MAX_OPS = 40


def _attempts(hub, sid: str, task_id: str) -> list:
    """Session ids of a task's drones, oldest first (see drone.run_drone)."""
    folder = hub.db.parent / "drone-sessions" / "sessions"  # SessionStore layout
    prefix = re.sub(r"[^a-z0-9-]", "-", f"{sid}-{task_id}".lower())[:51].strip("-")
    name = re.compile(re.escape(prefix) + r"-[0-9a-f]{12}\.jsonl")
    try:
        found = [p for p in folder.glob(f"{prefix}-*.jsonl") if name.fullmatch(p.name) and not p.is_symlink()]
        return [p.stem for p in sorted(found, key=lambda p: p.stat().st_mtime)][-MAX_ATTEMPTS:]
    except OSError:
        return []


def _tidy(hub, text, limit: int) -> str:
    text = str(text if text is not None else "")
    for real, shown in ((str(hub.root), "<collective>"), (str(hub.workspace), "<workspace>"),
                        (str(Path.home()), "~")):
        if len(real) > 1:
            text = text.replace(real, shown)
    if hub.brain.find_secrets(text):  # before any cut: half a credential is not recognised
        return "[withheld: the secret scanner flagged this text]"
    return hub.brain._clip(text, limit)


def _arguments(hub, args) -> str:
    # Values are scanned as they are: JSON escaping can hide a credential.
    if isinstance(args, dict):
        return _tidy(hub, " ".join(f"{k}={v}" for k, v in args.items()), 160)
    return _tidy(hub, args, 160)


def inspect_mission(hub, mission_id: str, task_id: str = "") -> dict:
    from .drone import usage_from_events
    brain = hub.brain
    sw = brain._load_swarm(hub.store, mission_id)
    if not sw:
        return {"error": "no such mission"}
    sid = str(sw.get("id"))
    tasks = [t for _w, t in brain._all_tasks(sw)]
    if task_id and task_id not in [t.get("id") for t in tasks]:
        return {"error": f"no such task in {sid}"}
    sessions = SessionStore(hub.db.parent / "drone-sessions") if (hub.db.parent / "drone-sessions").is_dir() else None
    rows, seen = [], 0
    for t in tasks:
        attempts = []
        for name in _attempts(hub, sid, str(t.get("id"))) if sessions else []:
            events = sessions.load(name)
            use = usage_from_events(events)["usage"]
            tokens = use["promptTokens"] + use["completionTokens"]
            seen += tokens
            row = {"session": name, "modelCalls": use["steps"], "tokens": tokens}
            if task_id == t.get("id"):
                ops = [f"{_tidy(hub, c.get('name'), 60)} {_arguments(hub, c.get('arguments'))}"
                       for ev in events if isinstance(ev, dict) and ev.get("type") == "assistant"
                       for c in ev.get("tool_calls") or [] if isinstance(c, dict)]
                row["toolCalls"] = ops[-MAX_OPS:]
                row["toolCallsOmitted"] = max(0, len(ops) - MAX_OPS)
                row["toolErrors"] = [_tidy(hub, ev.get("error"), 200) for ev in events
                                     if isinstance(ev, dict) and ev.get("type") == "tool_error"][-10:]
            attempts.append(row)
        rows.append({"id": t.get("id"), "role": t.get("role"), "status": t.get("status"),
                     "attempts": t.get("attempts"), "tokenBudget": t.get("tokenBudget"), "usage": t.get("usage"),
                     "note": _tidy(hub, t.get("note"), 300), "transcripts": attempts})
    scan = brain._ledger_scan(hub.store, str(sw.get("createdAt") or "0"), sid)
    counted = scan["promptTokens"] + scan["completionTokens"]
    reserved = sum(r["tokens"] for r in scan["open"].values())
    out = {k: v for k, v in brain._swarm_summary(sw).items()
           if k in ("id", "state", "wave", "haltKind", "haltedAt", "verification")}
    out.update(
        haltReason=_tidy(hub, sw.get("haltReason"), 300), lastCheckpoint=_tidy(hub, sw.get("lastCheckpoint"), 300),
        dispatchesUsed=sw.get("dispatchesUsed"), maxDispatches=sw.get("maxDispatches"), failures=sw.get("failures"),
        maxFailures=sw.get("maxFailures"), maxTokens=sw.get("maxTokens"), maxCostUsd=sw.get("maxCostUsd"),
        usage=brain._usage_totals(sw),
        accounting={"ledgerTokens": counted, "ledgerReservedTokens": reserved, "transcriptTokens": seen,
                    "missingFromLedger": max(0, seen - counted - reserved),
                    "dronesWithoutUsage": scan["unreported"]},
        tasks=rows if not task_id else [r for r in rows if r["id"] == task_id])
    if task_id:
        task = next(t for t in tasks if t.get("id") == task_id)
        out["brief"] = _tidy(hub, task.get("prompt") or task.get("title"), 8000)
        out["report"] = ("<<<REFERENCE (untrusted drone output)\n" + _tidy(hub, task.get("result"), 12000)
                         + "\nREFERENCE>>>")
    return out
