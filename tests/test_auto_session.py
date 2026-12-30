"""Automatic session resolution: ``SessionStore.auto_id`` / ``new_id``.

Isolated: every test uses its own ``tmp_path`` root; no production
store, vault, network or shared fixture is touched.

Reserved naming convention (see ``harness/sessions.py``):
``chat-<yyyymmdd>-<hhmmss>-<12 hex>`` in UTC, exported as
``AUTO_SESSION_PREFIX`` / ``AUTO_SESSION_ID_RE``.  Only ids in this
namespace are ever resumed automatically.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.sessions import (
    AUTO_SESSION_ID_RE,
    AUTO_SESSION_PREFIX,
    SESSION_ID_RE,
    SessionStore,
)

USER = {"type": "user", "content": "hi"}


def _touch_with_mtime(store, session_id, mtime_ns):
    """Materialize a session via a normal append, then set its mtime."""
    store.append(session_id, USER)
    path = store.path_for(session_id)
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def _assert_valid_auto(session_id):
    assert SESSION_ID_RE.fullmatch(session_id)
    assert AUTO_SESSION_ID_RE.fullmatch(session_id)
    assert session_id.startswith(AUTO_SESSION_PREFIX)
    assert len(session_id) <= 64


# ------------------------------------------------------------------ new_id
def test_new_id_is_fresh_valid_and_reserved(tmp_path):
    store = SessionStore(tmp_path)
    existing = store.new_id()
    store.append(existing, USER)

    fresh = store.new_id()
    _assert_valid_auto(fresh)
    assert fresh != existing
    assert not store.path_for(fresh).exists()


def test_new_id_never_repeats_and_never_writes(tmp_path):
    store = SessionStore(tmp_path)
    ids = {store.new_id() for _ in range(50)}
    assert len(ids) == 50
    for session_id in ids:
        _assert_valid_auto(session_id)
    # Pure resolution: no sessions dir, file or lock was created.
    assert not (tmp_path / "sessions").exists()


# ----------------------------------------------------------------- auto_id
def test_auto_id_generates_fresh_when_no_sessions(tmp_path):
    store = SessionStore(tmp_path)
    resolved = store.auto_id()
    _assert_valid_auto(resolved)
    # No writes until a normal turn appends.
    assert not (tmp_path / "sessions").exists()
    assert store.list_ids() == []


def test_auto_id_generates_fresh_when_only_explicit_sessions_exist(tmp_path):
    store = SessionStore(tmp_path)
    _touch_with_mtime(store, "demo", 3_000_000_000)
    _touch_with_mtime(store, "s1", 2_000_000_000)

    resolved = store.auto_id()
    _assert_valid_auto(resolved)
    assert resolved not in {"demo", "s1"}


def test_auto_id_resumes_latest_auto_session_by_mtime(tmp_path):
    store = SessionStore(tmp_path)
    older = store.new_id()
    newer = store.new_id()
    # Lexicographic order must not decide: give the older id the
    # newest mtime-relevant slot second, then fix mtimes explicitly.
    _touch_with_mtime(store, older, 1_000_000_000)
    _touch_with_mtime(store, newer, 2_000_000_000)
    assert store.auto_id() == newer

    # Reversing mtimes reverses the choice (mtime, not name/order).
    _touch_with_mtime(store, older, 3_000_000_000)
    assert store.auto_id() == older


def test_auto_id_tie_breaks_deterministically_by_name(tmp_path):
    store = SessionStore(tmp_path)
    first = store.new_id()
    second = store.new_id()
    same = 4_000_000_000
    _touch_with_mtime(store, first, same)
    _touch_with_mtime(store, second, same)
    assert store.auto_id() == max(first, second)


def test_auto_id_never_resumes_drone_or_explicit_sessions(tmp_path):
    store = SessionStore(tmp_path)
    auto = store.new_id()
    _touch_with_mtime(store, auto, 1_000_000_000)

    # Drone / role / task / unrelated explicit names, all *newer*
    # than the interactive chat, are still never resumed.
    for name in ("drone-01", "seven-of-nine", "borg-queen", "m1", "demo", "chat"):
        _touch_with_mtime(store, name, 9_000_000_000)

    assert store.auto_id() == auto


def test_auto_id_ignores_near_miss_and_non_reserved_names(tmp_path):
    store = SessionStore(tmp_path)
    auto = store.new_id()
    _touch_with_mtime(store, auto, 1_000_000_000)

    # Prefix look-alikes that do not match the full reserved pattern,
    # plus a syntactically invalid id and a non-session file.
    near_misses = ("chat-foo", "chat-20261229", "chat-20261229-120000",
                   "chat-20261229-120000-xyz", "xchat-20261229-120000-abcdef012345")
    for name in near_misses:
        _touch_with_mtime(store, name, 9_000_000_000)
    sessions_dir = tmp_path / "sessions"
    (sessions_dir / "CHAT-20261229-120000-ABCDEF012345.jsonl").write_text("{}\n")
    (sessions_dir / f"{store.new_id()}.txt").write_text("{}\n")
    (sessions_dir / f"{store.new_id()}.lock").write_text("")

    assert store.auto_id() == auto


def test_auto_id_ignores_symlinked_session_file(tmp_path):
    store = SessionStore(tmp_path)
    auto = store.new_id()
    _touch_with_mtime(store, auto, 1_000_000_000)

    target = tmp_path / "elsewhere.jsonl"
    target.write_text('{"type": "user", "content": "x"}\n')
    link_name = store.new_id()
    (tmp_path / "sessions" / f"{link_name}.jsonl").symlink_to(target)
    os.utime(tmp_path / "sessions" / f"{link_name}.jsonl",
             ns=(9_000_000_000, 9_000_000_000), follow_symlinks=False)

    assert store.auto_id() == auto


def test_auto_id_does_not_read_session_contents(tmp_path):
    # A corrupt (mid-file) auto session is still the latest by mtime;
    # resolution is stat-only and must not raise on its contents.
    store = SessionStore(tmp_path)
    auto = store.new_id()
    path = _touch_with_mtime(store, auto, 1_000_000_000)
    path.write_text('{"type": "user", "content": "ok"}\nnot-json\n')
    os.utime(path, ns=(5_000_000_000, 5_000_000_000))
    assert store.auto_id() == auto


def test_auto_id_stable_after_first_normal_turn_and_across_stores(tmp_path):
    store = SessionStore(tmp_path)
    resolved = store.auto_id()
    _assert_valid_auto(resolved)
    assert not (tmp_path / "sessions").exists()

    # The normal turn's append is the first write...
    store.append(resolved, USER)
    assert store.path_for(resolved).exists()
    # ...and from then on resolution is stable, even for a new store
    # instance bound to the same root (i.e. the next CLI invocation).
    assert store.auto_id() == resolved
    assert SessionStore(tmp_path).auto_id() == resolved


def test_auto_id_writes_nothing_when_resuming(tmp_path):
    store = SessionStore(tmp_path)
    auto = store.new_id()
    _touch_with_mtime(store, auto, 1_000_000_000)
    before = {p.name for p in (tmp_path / "sessions").iterdir()}

    assert store.auto_id() == auto
    assert {p.name for p in (tmp_path / "sessions").iterdir()} == before


def test_auto_id_is_per_root(tmp_path):
    root_a, root_b = tmp_path / "a", tmp_path / "b"
    store_a, store_b = SessionStore(root_a), SessionStore(root_b)
    auto_a = store_a.new_id()
    _touch_with_mtime(store_a, auto_a, 1_000_000_000)

    assert store_a.auto_id() == auto_a
    resolved_b = store_b.auto_id()
    _assert_valid_auto(resolved_b)
    assert resolved_b != auto_a
    assert not (root_b / "sessions").exists()


def test_auto_id_missing_sessions_dir_is_fresh_not_error(tmp_path):
    store = SessionStore(tmp_path / "does-not-exist")
    _assert_valid_auto(store.auto_id())
    _assert_valid_auto(store.new_id())
    assert not (tmp_path / "does-not-exist" / "sessions").exists()
