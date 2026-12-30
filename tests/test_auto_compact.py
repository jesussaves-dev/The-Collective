"""Long standalone Queen sessions keep a bounded prompt (no model call)."""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness.agent import auto_compact, build_messages  # noqa: E402
from harness.sessions import SessionStore  # noqa: E402


def test_history_beyond_the_limit_is_compacted_extractively(tmp_path):
    store = SessionStore(tmp_path)
    sid = "long-one"
    for n in range(60):
        store.append(sid, {"type": "user", "content": f"question {n} " + "x" * 300})
        store.append(sid, {"type": "assistant", "content": f"answer {n} " + "y" * 300})
    raw_before = store.load(sid)
    assert auto_compact(store, sid, limit=10_000) is True
    events = store.load(sid)
    assert events[:len(raw_before)] == raw_before  # raw history untouched
    marker = events[-1]
    assert marker["type"] == "compaction" and marker["preserveData"]["auto"] is True
    view = build_messages(events)
    assert len(view) == 1 and view[0]["role"] == "system"
    text = view[0]["content"]
    assert "question 59" in text and "answer 59" in text  # recent exchanges verbatim
    assert "asked: question 56" in text and "…" in text  # older ones digested, oldest dropped first
    assert len(text) < 10_000
    # Under the limit after compaction: no second marker.
    store.append(sid, {"type": "user", "content": "next"})
    assert auto_compact(store, sid, limit=10_000) is False


def test_short_sessions_and_disabled_limit_are_left_alone(tmp_path):
    store = SessionStore(tmp_path)
    store.append("s", {"type": "user", "content": "hi"})
    assert auto_compact(store, "s", limit=10_000) is False
    for n in range(50):
        store.append("s", {"type": "user", "content": "z" * 1000})
    assert auto_compact(store, "s", limit=0) is False
