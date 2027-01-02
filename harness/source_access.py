"""Read-only views of code outside a drone's workspace.

``@repo/NAME``: another repository, for a mission that asked for it and whose
request a person granted (``allowRepositories``). Everything in it can be read
but dot-files, credential files, binaries and the Collective's own data.

Files that git ignores are visible too; git itself is never run there, because
a repository's own configuration can execute programs.

``@harness``: the harness source, for self-assessment missions. Off unless the
operator sets ``allowHarnessSource`` in borg-settings.json and the mission
asked for it (``sources: ["harness"]``). It serves this install's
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
import time
from typing import Optional

PREFIX = "@harness"
REPOSITORY_PREFIX = "@repo"
SEARCH_SECONDS = 20
CACHED_FILES = 200
DIRS = ("harness", "brain", "bin", "omp-extension", "tests", "docs")
FILES = ("README.md", "CLAUDE.md", "AGENTS.md")
SUFFIXES = {".py", ".ts", ".mjs", ".js", ".md", ".json", ".css", ".html", ".sh", ".toml", ""}
MAX_FILE = 2 * 1024 * 1024
WITHHELD = "[line withheld: credential-shaped]"
MAX_CHARS = 48 * 1024
_KEY_MARK = re.compile(r"-----(BEGIN|END) [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?")
_CREDENTIAL_FILE = re.compile(
    r"(\.pem|\.jks|\.keystore|\.kdbx|\.tfstate|\.tfstate\.backup|\.key|\.p12|\.pfx|\.env|"
    r"^id_(rsa|ed25519|ecdsa).*|^credentials.*|^secrets?\.(ya?ml|json|toml|ini|env)|"
    r"^providers\.json|^auth\.json)$", re.I)
# What the vault's scanner does not call a secret, but a repository may hold.
_CREDENTIAL_LINE = re.compile(
    r"://[^/\s@:]*:[^/\s@]+@|(?<![\w-])[\w-]*?secret[_-]?(?:access[_-]?)?key(?:[_-]?base)?[\"']?\s*[:=]\s*[\"']?[^\s\"',}]{8,}",
    re.I)


class ReadOnlyTree:
    suffixes: Optional[set] = None  # None: any text file

    def __init__(self, brain, root: Path, prefix: str, what: str):
        self.brain, self.root, self.prefix, self.what = brain, root, prefix, what
        self._cache: dict = {}

    def owns(self, raw) -> bool:
        return isinstance(raw, str) and (raw == self.prefix or raw.startswith(self.prefix + "/"))

    def _allowed(self, rel: Path) -> bool:
        parts = rel.parts
        return bool(parts) and not any(p.startswith(".") or p in ("node_modules", "__pycache__") for p in parts) \
            and not _CREDENTIAL_FILE.search(parts[-1])

    def resolve(self, raw: str) -> Path:
        """The real path of a virtual one; its resolved target must itself be
        in the allowlist."""
        if not self.owns(raw) or "\x00" in raw:
            raise ValueError(f"paths of {self.what} start with {self.prefix}/")
        rel = raw[len(self.prefix):].strip("/")
        if not rel:
            return self.root
        if ".." in Path(rel).parts:
            raise PermissionError(f"not part of the {self.what} view: {raw}")
        real = Path(os.path.realpath(self.root / rel))
        if self.root not in real.parents or not self._allowed(Path(rel)) or not self._allowed(real.relative_to(self.root)):
            raise PermissionError(f"not part of the {self.what} view: {raw}")
        if not real.exists():  # said here, without the real path
            raise ValueError(f"no such file: {raw}")
        return real

    def _virtual(self, path: Path) -> str:
        return f"{self.prefix}/{path.relative_to(self.root).as_posix()}"

    def _children(self, folder: Path) -> list:
        out = []
        for child in sorted(folder.iterdir(), key=lambda c: c.name):
            try:
                self.resolve(self._virtual(child))
            except (PermissionError, ValueError):
                continue
            if child.is_dir() or self.suffixes is None or child.suffix in self.suffixes:
                out.append(child)
        return out

    def list(self, raw: str = "") -> list:
        folder = self.resolve(raw or self.prefix)
        if not folder.is_dir():
            raise ValueError(f"not a directory: {raw}")
        return [c.name + ("/" if c.is_dir() else "") for c in self._children(folder)][:500]

    def _raw(self, path: Path) -> list:
        if not path.is_file() or path.stat().st_size > MAX_FILE or not (
                self.suffixes is None or path.suffix in self.suffixes):
            raise ValueError("not a readable source file")
        data = path.read_bytes()
        if b"\x00" in data[:4096]:
            raise ValueError("binary file not read")
        return data.decode("utf-8", errors="replace").splitlines()

    def lines(self, path: Path) -> list:
        """Lines with credential-shaped ones withheld. Source code trips the
        scanner on names (``api_key=...``), so withholding whole files, as
        for workspace files, would hide most of the harness."""
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        if key in self._cache:
            return self._cache[key]
        lines = [WITHHELD if _CREDENTIAL_LINE.search(line) else line for line in self._raw(path)]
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
        if len(self._cache) >= CACHED_FILES:
            self._cache.clear()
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

    def search(self, pattern: str, raw: str = "", max_results: int = 50,
               literal: bool = False) -> str:
        """``literal`` where a runaway regular expression would block more
        than one drone's own process."""
        rx = re.compile(re.escape(pattern) if literal else pattern)
        limit = max(1, min(200, int(max_results)))
        out: list = []
        stack = [self.resolve(raw or self.prefix)]
        until = time.monotonic() + SEARCH_SECONDS
        while stack:
            if time.monotonic() > until:
                out.append(f"[stopped after {SEARCH_SECONDS} s; not everything was searched: name a narrower path]")
                break
            path = stack.pop()
            if path.is_dir():
                # A link to a directory of this tree is met at its own place;
                # following it could go in circles.
                stack.extend(c for c in reversed(self._children(path)) if not (c.is_symlink() and c.is_dir()))
                continue
            try:
                path = self.resolve(self._virtual(path))
                if not any(rx.search(line) for line in self._raw(path)):
                    continue  # most files; no need to scan them for secrets
                lines = self.lines(path)
            except (OSError, ValueError):
                continue
            for n, line in enumerate(lines, 1):
                if rx.search(line):
                    out.append(f"{self._virtual(path)}:{n}: {line[:200]}")
                    if len(out) >= limit:
                        return "\n".join(out) + "\n[more matches not shown]"
        return "\n".join(out) or "(no matches)"


class HarnessSource(ReadOnlyTree):
    suffixes = SUFFIXES

    def __init__(self, brain, root: Optional[Path] = None):
        super().__init__(brain, Path(root or Path(__file__).resolve().parent.parent).resolve(), PREFIX, "harness source")

    def _allowed(self, rel: Path) -> bool:
        return super()._allowed(rel) and (rel.parts[0] in DIRS or (len(rel.parts) == 1 and rel.parts[0] in FILES))


class RepositorySource(ReadOnlyTree):
    """``private``: directories nothing is read from, wherever they lie."""

    def __init__(self, brain, name: str, path: str, private=()):
        root = Path(os.path.realpath(path))
        if str(root) != path or not root.is_dir():
            raise ValueError(f"{path} is no longer the directory that was granted")
        super().__init__(brain, root, f"{REPOSITORY_PREFIX}/{name}", f"repository {name}")
        self._private = [Path(p).resolve() for p in private]
        if (root / "brain" / "brain.py").is_file():  # another install of the Collective
            self._private += [root / d for d in ("vault", "index", "backups", "sessions")]

    def resolve(self, raw: str) -> Path:
        real = super().resolve(raw)
        if any(p == real or p in real.parents for p in self._private):
            raise PermissionError(f"the Collective's own data is not readable: {raw}")
        return real
