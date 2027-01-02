"""JSONL session store: one append-only file per session id.

Layout: ``<root>/sessions/<session-id>.jsonl``, one JSON event per line.

Event types: ``user``, ``assistant``, ``tool_result``, ``tool_error``,
``usage`` and ``compaction`` (alias ``compaction_marker``).  A compaction
marker is ``{"type": "compaction", "summary": "..."}`` — a
documented-interface notion only: appending one never rewrites earlier
history; the agent applies it in its prompt view only.

Session ids must match ``[a-z0-9-]{1,64}``.

Durability, concurrency and crash recovery
-------------------------------------------
* Every :meth:`SessionStore.append` holds an exclusive ``flock`` on the
  session file for the duration of one write, writes the whole line with
  ``os.write`` and ``fsync``\\ s the file before returning, so concurrent
  processes/threads cannot interleave partial lines and a returned event
  survives a power loss.  Creating a new session file also ``fsync``\\ s
  the sessions directory so the directory entry is durable.
* Readers (:meth:`SessionStore.load`, :meth:`SessionStore.count`,
  :meth:`SessionStore.list_ids`, :meth:`SessionStore.latest_usage`) are
  deliberately lock-free: a UI read never blocks behind a writer or an
  in-flight agent turn.  The only visible effect of a concurrent append
  is a possibly torn final line, which readers tolerate (see below).
* Crash recovery: if a crash interrupts an append, the file ends in a
  torn final line (no newline, partial JSON).  :meth:`load` ignores a
  corrupt unterminated final line, and the next :meth:`append`
  truncates that torn tail before writing (preserving a final line that
  is complete JSON but merely missing its newline).  Corruption of any
  newline-terminated line raises ``ValueError`` naming the line — silently
  skipping it could hide a broken transcript.
* :meth:`SessionStore.turn_lock` optionally serializes whole agent
  turns per session (cooperative; used by ``agent.run_agent``).  It is
  reentrant for the owning thread, blocks other threads/processes, and
  never blocks lock-free readers.

Reading the latest recorded usage
---------------------------------
Providers may report per-call usage/telemetry.  The agent records a
sanitized copy on the assistant event it appends — key ``"usage"`` for
usage dicts and/or key ``"telemetry"`` for provider telemetry — and
never echoes either into prompt messages.  Standalone
``{"type": "usage", "usage": {...}}`` events (optionally carrying
``"telemetry"``) are likewise recognized.  Read them back with::

    store.latest_usage(session_id)     # -> dict | None
    store.latest_telemetry(session_id) # -> dict | None

``latest_usage`` scans newest-to-oldest and returns a copy of the most
recent recorded usage dict: an event's ``"usage"`` dict when present,
otherwise its ``"telemetry"`` dict (provider telemetry commonly carries
the token counts).  ``latest_telemetry`` returns only ``"telemetry"``.
Both return ``None`` when the session is missing or records neither,
and raise the same errors as :meth:`load` for invalid ids, symlinks or
mid-file corruption.  ``last_usage`` is an alias for ``latest_usage``.

Automatic session resolution
-----------------------------
Interactive chat sessions created automatically use a reserved naming
convention, ``chat-<yyyymmdd>-<hhmmss>-<12 hex>`` (UTC timestamp plus
the first 12 hex chars of a UUID4; see ``AUTO_SESSION_ID_RE``).
:meth:`SessionStore.new_id` mints a fresh id in that namespace and
:meth:`SessionStore.auto_id` returns the most recently modified
session in that namespace (by file mtime, name as tie-break), or a
fresh :meth:`SessionStore.new_id` when none exists yet.  Only
reserved-namespace sessions are ever resumed automatically:
explicitly named sessions (including drone/role/task ids) are
ignored however recent they are, so an unattended or
drone run can never hijack the user's interactive chat.  Neither
method writes anything -- no sessions directory, session file or lock
file is created; the first file appears only when a normal turn
appends its first event.  Until that append, repeated ``auto_id``
calls on an empty store return distinct fresh ids.
"""

from __future__ import annotations

import copy
import errno
import json
import os
import re
import threading
import uuid
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Union

try:  # POSIX flock; sessions target Linux. Degrade to no-op elsewhere.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

__all__ = [
    "SessionStore",
    "SESSION_ID_RE",
    "EVENT_TYPES",
    "AUTO_SESSION_PREFIX",
    "AUTO_SESSION_ID_RE",
]

SESSION_ID_RE = re.compile(r"[a-z0-9-]{1,64}")

# Reserved namespace for automatically created interactive chat
# sessions: ``chat-<yyyymmdd>-<hhmmss>-<12 hex>`` (33 chars, UTC).
# Only ids matching this in full are eligible for ``auto_id`` resume;
# every other (explicitly named / drone) id is left alone.
AUTO_SESSION_PREFIX = "chat-"
AUTO_SESSION_ID_RE = re.compile(r"chat-\d{8}-\d{6}-[0-9a-f]{12}")

EVENT_TYPES = frozenset(
    {"user", "assistant", "tool_result", "compaction", "compaction_marker",
     "tool_error", "correction", "recall", "context", "usage", "error", "checkpoint", "step", "not_executed"}
)

PathLike = Union[str, Path]


def _flock(fd: int, operation: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, operation)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


# -- per-session turn locks (registry: one RLock per lockfile path) -----
class _TurnState:
    __slots__ = ("rlock", "fd", "depth", "__weakref__")

    def __init__(self) -> None:
        self.rlock = threading.RLock()
        self.fd: Optional[int] = None
        self.depth = 0


_TURN_STATES = weakref.WeakValueDictionary()
_TURN_STATES_GUARD = threading.Lock()


def _turn_state(key: str) -> _TurnState:
    with _TURN_STATES_GUARD:
        state = _TURN_STATES.get(key)
        if state is None:
            state = _TURN_STATES[key] = _TurnState()
        return state


class _TurnLock:
    """Context manager from :meth:`SessionStore.turn_lock`.

    Same-thread re-entry is counted (depth) instead of re-flocking, so a
    tool that re-enters ``run_agent`` for the same session in the same
    thread does not deadlock against itself; other threads and other
    processes block on the flock until release.
    """

    def __init__(self, store: "SessionStore", session_id: str) -> None:
        self._store = store
        self._session_id = session_id
        self._state: Optional[_TurnState] = None

    def __enter__(self) -> "_TurnLock":
        store, session_id = self._store, self._session_id
        store._ensure_sessions_dir()
        lock_path = store.sessions_dir / f"{session_id}.lock"
        state = _turn_state(os.path.realpath(lock_path))
        state.rlock.acquire()
        try:
            if state.depth == 0:
                try:
                    fd = os.open(
                        lock_path,
                        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                        0o644,
                    )
                except OSError as exc:
                    if exc.errno == errno.ELOOP:
                        raise ValueError(
                            f"session lock path is a symlink: {session_id!r}"
                        ) from exc
                    raise
                try:
                    _flock(fd, fcntl.LOCK_EX if fcntl else 0)
                except BaseException:
                    os.close(fd)
                    raise
                state.fd = fd
            state.depth += 1
        except BaseException:
            state.rlock.release()
            raise
        self._state = state
        return self

    def __exit__(self, *exc_info: object) -> bool:
        state = self._state
        if state is None:  # pragma: no cover - unbalanced exit
            return False
        self._state = None
        state.depth -= 1
        try:
            if state.depth == 0 and state.fd is not None:
                fd, state.fd = state.fd, None
                os.close(fd)  # releases this open file description's flock
        finally:
            state.rlock.release()
        return False


class SessionStore:
    def __init__(self, root: PathLike):
        self.root = Path(root)
        self.sessions_dir = self.root / "sessions"

    # -- ids / paths ----------------------------------------------------
    @staticmethod
    def validate_id(session_id: str) -> str:
        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
            raise ValueError(
                f"invalid session id {session_id!r}: must match [a-z0-9-]{{1,64}}"
            )
        return session_id

    def path_for(self, session_id: str) -> Path:
        self.validate_id(session_id)
        return self.sessions_dir / f"{session_id}.jsonl"

    # -- automatic session resolution -------------------------------------
    # Reserved namespace: ``chat-<yyyymmdd>-<hhmmss>-<12 hex>`` (UTC).
    # ``new_id``/``auto_id`` are pure resolution: they stat at most and
    # never create the sessions dir, a session file, or a lock file.
    # The first write happens only when a normal turn appends.
    def new_id(self) -> str:
        """Return a fresh reserved-namespace session id.

        The id is not in use in this store and no file is created for
        it; a later ``append`` (a normal turn) materializes it.
        """
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        for _ in range(100):
            candidate = f"{AUTO_SESSION_PREFIX}{stamp}-{uuid.uuid4().hex[:12]}"
            self.validate_id(candidate)
            if not os.path.lexists(self.path_for(candidate)):
                return candidate
        raise RuntimeError("could not generate a fresh session id")  # pragma: no cover

    def auto_id(self) -> str:
        """Resolve the interactive chat session for this root.

        Returns the most recently modified existing session in the
        reserved ``chat-...`` namespace (file mtime, session id as
        tie-break), or a fresh :meth:`new_id` when none exists.
        Explicitly named and drone sessions are never resumed, however
        recent.  Selection is by ``stat`` only -- session contents are
        not read -- and nothing is written.
        """
        best_id: Optional[str] = None
        best_key: Optional[tuple] = None
        for session_id in self.list_ids():
            if not AUTO_SESSION_ID_RE.fullmatch(session_id):
                continue
            try:
                mtime_ns = (
                    self.sessions_dir / f"{session_id}.jsonl"
                ).stat().st_mtime_ns
            except OSError:
                continue
            key = (mtime_ns, session_id)
            if best_key is None or key > best_key:
                best_id, best_key = session_id, key
        return best_id if best_id is not None else self.new_id()

    def _ensure_sessions_dir(self) -> None:
        if self.sessions_dir.is_symlink():
            raise ValueError("sessions dir is a symlink")
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        if self.sessions_dir.is_symlink():
            raise ValueError("sessions dir is a symlink")

    def _fsync_dir(self) -> None:
        """Best-effort fsync of the sessions dir (new-file durability)."""
        try:
            fd = os.open(self.sessions_dir, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    # -- torn-tail repair (caller holds the flock) ------------------------
    @staticmethod
    def _repair_torn_tail(fd: int) -> bytes:
        """Return a prefix to write before the new line.

        If the file does not end with ``\\n`` the final segment is either
        a complete JSON object (crash lost only the newline: terminate
        it) or a torn partial append (truncate it away so the new event
        is not merged into corrupt bytes).
        """
        size = os.fstat(fd).st_size
        if size == 0 or os.pread(fd, 1, size - 1) == b"\n":
            return b""
        tail_start = 0
        end = size
        while end > 0:
            start = max(0, end - 8192)
            chunk = os.pread(fd, end - start, start)
            idx = chunk.rfind(b"\n")
            if idx != -1:
                tail_start = start + idx + 1
                break
            end = start
        tail = os.pread(fd, size - tail_start, tail_start)
        try:
            parsed = json.loads(tail.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            parsed = None
        if isinstance(parsed, dict):
            return b"\n"
        os.ftruncate(fd, tail_start)
        return b""

    # -- append / load ----------------------------------------------------
    def append(self, session_id: str, event: dict) -> dict:
        self.validate_id(session_id)
        if not isinstance(event, dict):
            raise ValueError("event must be a dict")
        event_type = event.get("type")
        if event_type not in EVENT_TYPES:
            raise ValueError(
                f"invalid event type {event_type!r}: "
                f"expected one of {sorted(EVENT_TYPES)}"
            )
        data = (json.dumps(event) + "\n").encode("utf-8")
        self._ensure_sessions_dir()
        path = self.path_for(session_id)
        if path.is_symlink():
            raise ValueError(f"session path is a symlink: {session_id!r}")
        existed = os.path.lexists(path)
        try:
            fd = os.open(
                path,
                os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW,
                0o644,
            )
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(f"session path is a symlink: {session_id!r}") from exc
            raise
        try:
            if fcntl is not None:
                _flock(fd, fcntl.LOCK_EX)
            prefix = self._repair_torn_tail(fd)
            _write_all(fd, prefix + data)
            os.fsync(fd)
        finally:
            os.close(fd)
        if not existed:
            self._fsync_dir()
        return dict(event)

    def append_compaction(
        self, session_id: str, summary: str, preserve_data: Optional[dict] = None
    ) -> dict:
        """Append a compaction marker; raw history is left untouched."""
        event: dict = {"type": "compaction", "summary": str(summary)}
        if preserve_data:
            event["preserveData"] = dict(preserve_data)
        return self.append(session_id, event)

    def load(self, session_id: str) -> list:
        """Return all events for ``session_id`` ([] if the file is absent).

        Lock-free. Ignore only an incomplete, unterminated last record.
        Malformed committed records raise ValueError with a line number.
        """
        if self.sessions_dir.is_symlink():
            raise ValueError("sessions dir is a symlink")
        path = self.path_for(session_id)
        if path.is_symlink():
            raise ValueError(f"session path is a symlink: {session_id!r}")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return []
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(f"session path is a symlink: {session_id!r}") from exc
            raise
        with os.fdopen(fd, "rb") as fh:
            events = []
            for lineno, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    if not line.endswith(b"\n"):
                        break
                    raise ValueError(
                        f"corrupt event at line {lineno} in session {session_id!r}"
                    ) from exc
                if not isinstance(event, dict):
                    raise ValueError(f"invalid event at line {lineno} in session {session_id!r}")
                events.append(event)
        return events

    def turn_lock(self, session_id: str) -> _TurnLock:
        """Context manager serializing whole turns for one session.

        Cooperative cross-process/thread lock (``<id>.lock`` flock):
        ``agent.run_agent`` holds it for a turn so two turns on the same
        session cannot interleave events.  Reentrant for the owning
        thread.  Readers never take it, so UI reads do not block behind
        a turn.  Direct ``append`` calls take only the short per-append
        flock and may still interleave with a turn.
        """
        self.validate_id(session_id)
        return _TurnLock(self, session_id)

    # -- latest recorded usage / telemetry --------------------------------
    def _latest_recorded(self, session_id: str, keys: tuple) -> Optional[dict]:
        for event in reversed(self.load(session_id)):
            if not isinstance(event, dict):
                continue
            for key in keys:
                value = event.get(key)
                if isinstance(value, dict) and value:
                    return copy.deepcopy(value)
        return None

    def latest_usage(self, session_id: str) -> Optional[dict]:
        """Copy of the latest recorded usage dict, or ``None``.

        Scans newest-to-oldest for an assistant event (or standalone
        ``usage`` event) carrying a non-empty ``"usage"`` dict, falling
        back per-event to a non-empty ``"telemetry"`` dict.  See the
        module docstring ("Reading the latest recorded usage").
        """
        return self._latest_recorded(session_id, ("usage", "telemetry"))

    # Alias: both names read naturally at call sites.
    last_usage = latest_usage

    def latest_telemetry(self, session_id: str) -> Optional[dict]:
        """Copy of the latest recorded provider telemetry dict, or None."""
        return self._latest_recorded(session_id, ("telemetry",))

    def list_ids(self) -> list:
        if self.sessions_dir.is_symlink() or not self.sessions_dir.is_dir():
            return []
        return sorted(
            p.stem
            for p in self.sessions_dir.glob("*.jsonl")
            if p.is_file()
            and not p.is_symlink()
            and SESSION_ID_RE.fullmatch(p.stem)
        )

    def count(self, session_id: str) -> int:
        return len(self.load(session_id))
