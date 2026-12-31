"""Read-only view of the harness source for self-assessment missions.

Off unless the operator sets ``allowHarnessSource`` in borg-settings.json and
the mission asked for it (``sources: ["harness"]``). It serves this install's
code under the virtual prefix ``@harness/`` to the in-process file tools only.
The shell sandbox is unchanged: commands still cannot see the install.

An allowlist decides what exists: the source directories below and a few
top-level documents. The vault, index, sessions, mission store, backups, git
metadata and every dot-file are outside it, also through symlinks.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

PREFIX = "@harness"
DIRS = ("harness", "brain", "bin", "omp-extension", "tests", "docs")
FILES = ("README.md", "CLAUDE.md", "AGENTS.md")
SUFFIXES = {".py", ".ts", ".mjs", ".js", ".md", ".json", ".css", ".html", ".sh", ".toml", ""}
MAX_FILE = 2 * 1024 * 1024
WITHHELD = "[line withheld: credential-shaped]"
MAX_CHARS = 48 * 1024
_KEY_MARK = re.compile(r"-----(BEGIN|END) [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?")
_CREDENTIAL_FILE = re.compile(r"(\.pem|\.key|\.p12|\.pfx|^id_(rsa|ed25519|ecdsa).*|^credentials.*|^providers\.json|"
                              r"^auth\.json)$", re.I)


class HarnessSource:
    def __init__(self, brain, root: Optional[Path] = None):
        self.brain = brain
        self.root = Path(root or Path(__file__).resolve().parent.parent).resolve()
        self._cache: dict = {}

    @staticmethod
    def owns(raw) -> bool:
        return isinstance(raw, str) and (raw == PREFIX or raw.startswith(PREFIX + "/"))

    def _allowed(self, rel: Path) -> bool:
        parts = rel.parts
        if not parts or any(p.startswith(".") or p in ("node_modules", "__pycache__") for p in parts):
            return False
        if parts[0] in DIRS:
            return not _CREDENTIAL_FILE.search(parts[-1])
        return len(parts) == 1 and parts[0] in FILES

    def resolve(self, raw: str) -> Path:
        """The real path of a virtual one; its resolved target must itself be
        in the allowlist."""
        if not self.owns(raw) or "\x00" in raw:
            raise ValueError(f"harness source paths start with {PREFIX}/")
        rel = raw[len(PREFIX):].strip("/")
        if not rel:
            return self.root
        if ".." in Path(rel).parts:
            raise PermissionError(f"not part of the harness source view: {raw}")
        real = Path(os.path.realpath(self.root / rel))
        if self.root not in real.parents or not self._allowed(Path(rel)) or not self._allowed(real.relative_to(self.root)):
            raise PermissionError(f"not part of the harness source view: {raw}")
        if not real.exists():  # said here, without the real path
            raise ValueError(f"no such file: {raw}")
        return real

    def _virtual(self, path: Path) -> str:
        return f"{PREFIX}/{path.relative_to(self.root).as_posix()}"

    def _children(self, folder: Path) -> list:
        out = []
        for child in sorted(folder.iterdir(), key=lambda c: c.name):
            try:
                self.resolve(self._virtual(child))
            except (PermissionError, ValueError):
                continue
            if child.is_dir() or child.suffix in SUFFIXES:
                out.append(child)
        return out

    def list(self, raw: str = PREFIX) -> list:
        folder = self.resolve(raw)
        if not folder.is_dir():
            raise ValueError(f"not a directory: {raw}")
        return [c.name + ("/" if c.is_dir() else "") for c in self._children(folder)][:500]

    def lines(self, path: Path) -> list:
        """Lines with credential-shaped ones withheld. Source code trips the
        scanner on names (``api_key=...``), so withholding whole files, as
        for workspace files, would hide most of the harness."""
        st = path.stat()
        if not path.is_file() or st.st_size > MAX_FILE or path.suffix not in SUFFIXES:
            raise ValueError("not a readable source file")
        key = (str(path), st.st_mtime_ns, st.st_size)
        if key in self._cache:
            return self._cache[key]
        data = path.read_bytes()
        if b"\x00" in data[:4096]:
            raise ValueError("binary file not read")
        lines = data.decode("utf-8", errors="replace").splitlines()
        if self.brain.find_secrets("\n".join(lines)):
            in_key = False
            for i, line in enumerate(lines):
                touched = in_key
                for mark in _KEY_MARK.finditer(line):  # one line may end a key and begin the next
                    touched, in_key = True, mark[1] == "BEGIN"
                if touched or self.brain.find_secrets(line):
                    lines[i] = WITHHELD
            # An assignment may continue on the next line ("name:" + value).
            for i in range(len(lines) - 1):
                if self.brain.find_secrets("\n".join(lines[i:i + 2])):
                    lines[i] = lines[i + 1] = WITHHELD
            if self.brain.find_secrets("\n".join(lines)):  # a match across more lines
                raise PermissionError("file withheld: the secret scanner still flags it")
        self._cache[key] = lines
        return lines

    def read(self, raw: str, offset: int = 0, limit: int = 400, max_chars: int = MAX_CHARS) -> str:
        lines = self.lines(self.resolve(raw))
        offset, limit = max(0, int(offset)), max(1, min(2000, int(limit)))
        out, size = [], 0
        for i, line in enumerate(lines[offset:offset + limit], start=offset):
            row = f"{i + 1}: {line[:2000]}"
            size += len(row) + 1
            if out and size > max_chars:
                break
            out.append(row)
        rest = len(lines) - offset - len(out)
        return "\n".join(out) + (f"\n[{rest} more lines; continue with offset {offset + len(out)}]" if rest > 0 else "")

    def search(self, pattern: str, raw: str = PREFIX, max_results: int = 50,
               literal: bool = False) -> str:
        """``literal`` where a runaway regular expression would block more
        than one drone's own process."""
        rx = re.compile(re.escape(pattern) if literal else pattern)
        limit = max(1, min(200, int(max_results)))
        out: list = []
        stack = [self.resolve(raw)]
        while stack:
            path = stack.pop()
            if path.is_dir():
                stack.extend(reversed(self._children(path)))
                continue
            try:
                lines = self.lines(self.resolve(self._virtual(path)))
            except (OSError, ValueError):
                continue
            for n, line in enumerate(lines, 1):
                if rx.search(line):
                    out.append(f"{self._virtual(path)}:{n}: {line[:200]}")
                    if len(out) >= limit:
                        return "\n".join(out) + "\n[more matches not shown]"
        return "\n".join(out) or "(no matches)"
