"""What of the vault is live in a session's prompt, and how it changes.

The prompt is append-only: a provider's cache covers the part of a request
that is byte-identical to the last one, so text is added at the end and what
is already there stays. One exception is deliberate: a passage whose note was
edited, deleted or marked stale leaves the prompt, whatever that costs.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterable, Optional

from .recall import (CONTEXT_TYPE, NO_NOTES_PREFIX, RECALL_TYPE, escape_recall, recall_sha, wrap_addition,
                     wrap_context, wrap_recall)

__all__ = ["marked", "live_reference", "passages", "apply_recall", "revalidate_contexts", "apply_context",
           "without_repeats"]

COMPACTION = ("compaction", "compaction_marker")
CONTEXT_BUDGET = 350
_REPEAT_CHARS = 200  # shorter passages are cheaper to repeat than to refer to
_HEAD = re.compile(r"^@ (\S+)\s+[-—–]")


def marked(name: str, text: Any, note: str = "") -> str:
    """Untrusted text between markers that it cannot close or imitate."""
    body = re.sub(r"<{3,}(?=[A-Z])|(?<=[A-Z])>{3,}", lambda m: m[0][:2], str(text))
    return f"<<<{name}{note}\n{body}\n{name}>>>"


def live_reference(events: Optional[list]) -> tuple:
    """(recall indices, context indices) still in the prompt, in order.

    A recall replaces everything before it unless it is marked as an
    addition; a suppressed one leaves nothing."""
    recalls: list = []
    contexts: list = []
    for i, ev in enumerate(events or []):
        if not isinstance(ev, dict):
            continue
        kind = ev.get("type")
        if kind in COMPACTION:
            recalls, contexts = [], []
        elif kind == "recall" and ev.get("customType") == RECALL_TYPE:
            if ev.get("suppressed") or not ev.get("content"):
                recalls, contexts = [], []
            elif recalls and (ev.get("details") or {}).get("appended") is True:
                recalls.append(i)
            else:
                recalls, contexts = [i], []
        elif kind == "context" and ev.get("customType") == CONTEXT_TYPE and recalls:
            gone = ev.get("invalidated_shas")
            if ev.get("suppressed"):
                contexts = []
            elif isinstance(gone, list):
                contexts = [c for c in contexts if (events[c].get("details") or {}).get("sha") not in gone]
            elif ev.get("content"):
                contexts.append(i)
    return recalls, contexts


def passages(text: str) -> list:
    """[(note path, passage)] of a resume, search or context text."""
    out: list = []
    for line in str(text or "").split("\n</untrusted-")[0].split("\n"):
        head = _HEAD.match(line)
        if head:
            out.append((head.group(1), [line]))
        elif out:
            out[-1][1].append(line)
    return [(path, "\n".join(lines).strip()) for path, lines in out]


def _verified(verify_fn: Optional[Callable], paths: Iterable[str]) -> Optional[dict]:
    paths = sorted(set(paths))
    if verify_fn is None:
        return None
    try:
        valid = verify_fn(paths) if paths else {}
    except Exception:
        return None
    return valid if isinstance(valid, dict) else None


def _additions(live: list, raw: str, valid: dict) -> Optional[list]:
    """Passages of `raw` that the live recalls lack; None when one of theirs
    no longer holds."""
    new = passages(escape_recall(raw))
    texts = {text for _path, text in new}
    held: dict = {}
    for ev in live:
        hashes = (ev.get("details") or {}).get("paths") or {}
        for path, text in passages(ev.get("content")):
            if text not in texts and not (hashes.get(path) and valid.get(path) == hashes[path]):
                return None
            held[path] = text
    head = lambda text: text.partition("\n")[0]  # noqa: E731
    # The same note cut a little shorter or longer is not news.
    return [(path, text) for path, text in new
            if path not in held or head(held[path]) != head(text) or len(text) > len(held[path]) + _REPEAT_CHARS]


def apply_recall(store, session_id, recall_fn, budget, objective, emit, verify_fn=None) -> bool:
    """Bring the recalled notes up to date at the start of a turn. False when
    recall is suppressed or unavailable."""
    events = store.load(session_id)
    live = [events[i] for i in live_reference(events)[0]]
    held = None
    details = (live[0].get("details") or {}) if len(live) == 1 else {}
    if isinstance(details.get("sha"), str) and details.get("budget") == budget:
        held = f"{budget}:{details['sha']}"
    try:
        raw = recall_fn(budget=budget, held=held, objective=objective)
    except Exception:
        raw = None  # never replay unvalidated content on resolver failure
    raw = "" if raw is None else str(raw)
    if not raw.strip() or raw.startswith(NO_NOTES_PREFIX) or re.match(r">>>[^\n]*\n\(no notes yet", raw):
        store.append(session_id, {"type": "recall", "customType": RECALL_TYPE, "content": None, "suppressed": True})
        emit("recall suppressed")
        return False
    wrapped = wrap_recall(raw)
    if len(live) == 1 and live[0].get("content") == wrapped:
        emit("recall unchanged (held)")
        return True
    found = passages(raw)
    valid = _verified(verify_fn, [p for p, _t in found] + [p for ev in live for p, _t in passages(ev.get("content"))])
    details = {"budget": budget, "sha": recall_sha(raw)}
    added = _additions(live, raw, valid) if live and valid is not None else None
    if added is not None:
        if not added:
            emit("recall unchanged (held)")
            return True
        details["appended"] = True
        found, wrapped = added, wrap_addition("\n\n".join(text for _path, text in added))
    if valid is not None:
        details["paths"] = {path: str(valid[path]) for path, _text in found if path in valid}
    store.append(session_id, {"type": "recall", "customType": RECALL_TYPE, "content": wrapped, "details": details})
    emit("recall extended" if added else "recall injected")
    return True


def revalidate_contexts(store, session_id, verify_fn, emit) -> None:
    """Purge context deltas whose notes were deleted, edited, stale, or secret."""
    if verify_fn is None:
        return
    events = store.load(session_id)
    live = []
    for i in live_reference(events)[1]:
        details = events[i].get("details") or {}
        hashes = details.get("paths") or {p: "" for p, _t in passages(events[i].get("content"))}
        live.append((details.get("sha"), {str(p): str(h or "") for p, h in hashes.items() if p}))
    if not any(hashes for _sha, hashes in live):
        return
    valid = _verified(verify_fn, [p for _sha, hashes in live for p in hashes])
    # A failed check counts as invalid: nothing unverified stays.
    bad = [sha for sha, hashes in live if valid is None or not hashes or any(
        p not in valid or (h and valid[p] != h) for p, h in hashes.items())]
    if not bad:
        return
    whole = len(bad) == len(live) or not all(bad)
    store.append(session_id, {"type": "context", "customType": CONTEXT_TYPE, "content": None, "suppressed": whole,
                              **({} if whole else {"invalidated_shas": sorted(set(bad))})})
    emit("context deltas purged" + (" (verify failed)" if valid is None else " (vault changed)")
         if whole else "stale context delta invalidated")


def apply_context(store, session_id, context_fn, query, objective, emit) -> None:
    """Append a compact query-targeted context delta when relevant."""
    from .memory import extract_note_paths, is_substantive_query

    if not is_substantive_query(query):
        return
    events = store.load(session_id)
    recalls, contexts = live_reference(events)
    exclude = extract_note_paths("\n".join(str(events[i].get("content") or "") for i in recalls + contexts))
    try:
        res = context_fn(query=query, budget=CONTEXT_BUDGET, objective=objective, exclude=exclude)
    except Exception:
        return
    if not isinstance(res, dict) or res.get("empty"):
        return
    text, sha = str(res.get("text") or "").strip(), str(res.get("sha") or "")
    if not text or not sha or any((events[i].get("details") or {}).get("sha") == sha for i in contexts):
        return
    found = [p for p in res.get("passages") or [] if isinstance(p, dict)]
    hashes = {str(p["path"]): str(p.get("hash") or "") for p in found if p.get("path")}
    for path in extract_note_paths(text):
        hashes.setdefault(path, "")
    store.append(session_id, {
        "type": "context", "customType": CONTEXT_TYPE, "content": wrap_context(text),
        "details": {"budget": CONTEXT_BUDGET, "sha": sha, "tokens": int(res.get("tokens") or 0),
                    "passages": len(found), "paths": hashes},
    })
    emit("context delta injected")


def without_repeats(text: str, live: Iterable[Any]) -> str:
    """`text` with each passage that is already in the prompt, word for word,
    cut to its first line."""
    seen = [s for s in map(str, live) if s]
    for _path, passage in passages(text):
        head, _, body = passage.partition("\n")
        if len(body) < _REPEAT_CHARS:
            continue
        quoted = json.dumps(passage, ensure_ascii=False)[1:-1]
        if any(passage in s or quoted in s for s in seen):
            text = text.replace(passage, head + "\n(shown above in this conversation, unchanged)", 1)
    return text
