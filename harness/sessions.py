"""JSONL session store: one append-only file per session id.

Layout: ``<root>/sessions/<session-id>.jsonl``, one JSON event per line.

Event types: ``user``, ``assistant``, ``tool_result``, ``tool_error`` and
``compaction`` (alias ``compaction_marker``).  A compaction marker is
``{"type": "compaction", "summary": "..."}`` — a documented-interface
notion only: appending one never rewrites earlier history; the agent
applies it in its prompt view only.

Session ids must match ``[a-z0-9-]{1,64}``.
"""

from __future__ import annotations

import errno
import json
import os
import re
from pathlib import Path
from typing import Optional, Union

__all__ = ["SessionStore", "SESSION_ID_RE", "EVENT_TYPES"]

SESSION_ID_RE = re.compile(r"[a-z0-9-]{1,64}")

EVENT_TYPES = frozenset(
    {"user", "assistant", "tool_result", "compaction", "compaction_marker",
     "tool_error", "recall"}
)

PathLike = Union[str, Path]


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
        line = json.dumps(event)
        if self.sessions_dir.is_symlink():
            raise ValueError("sessions dir is a symlink")
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        if self.sessions_dir.is_symlink():
            raise ValueError("sessions dir is a symlink")
        path = self.path_for(session_id)
        if path.is_symlink():
            raise ValueError(f"session path is a symlink: {session_id!r}")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(f"session path is a symlink: {session_id!r}") from exc
            raise
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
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
        events = []
        with os.fdopen(fd, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    events.append(json.loads(line))
        return events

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
