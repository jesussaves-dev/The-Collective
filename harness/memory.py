"""Shared versioned Collective memory & retrieval client (protocol 2.0, schema v2).

Used by standalone Unimatrix so it speaks the exact same memory, capture,
checkpoint, context-delta, and Unimatrix relationship interface as the OMP
Collective plugin against one authoritative Obsidian-compatible Markdown vault.

No second database or separate memory system is created: every operation runs
through the canonical ported ``brain/brain.py`` engine against the configured
vault and its rebuildable SQLite derived index.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sys
import threading
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Optional

__all__ = [
    "PROTOCOL_VERSION",
    "SCHEMA_VERSION",
    "SharedMemoryClient",
    "extract_note_paths",
    "is_substantive_query",
    "load_brain_module",
    "register_collective_tools",
    "resolve_memory_paths",
]

_std_json = json  # alias: the collective_search tool's `json` parameter shadows the module

PROTOCOL_VERSION = "2.0"
SCHEMA_VERSION = 3

_BRAIN_MODULES: dict[str, Any] = {}
_BRAIN_LOCK = threading.RLock()

_CHATTER_WORDS = frozenset({
    "ok", "okay", "yes", "yep", "yeah", "sure", "thanks", "thank", "sounds",
    "good", "great", "nice", "cool", "fine", "continue", "proceed", "ahead",
    "next", "please", "done", "looks", "alright", "perfect", "awesome", "got",
    "gotcha", "understood", "roger", "ack", "right", "agreed", "keep", "going",
    "hello", "hey", "hi", "bye", "cheers", "works", "worked", "ready", "go",
    "do", "it", "that", "this", "the", "a", "an", "and", "or", "for", "to", "in",
})


def load_brain_module():
    """Load the ported brain.py by explicit path under a private name.

    Never ``import brain``: a host process may already cache a module named
    ``brain`` whose globals ``configure()`` would mutate cross-root.
    """
    path = Path(__file__).resolve().parent.parent / "brain" / "brain.py"
    key = str(path)
    with _BRAIN_LOCK:
        mod = _BRAIN_MODULES.get(key)
        if mod is None:
            spec = importlib.util.spec_from_file_location("unimatrix_brain_port", path)
            if spec is None or spec.loader is None:
                raise RuntimeError(f"cannot load brain module from {path}")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            try:
                spec.loader.exec_module(mod)
            except BaseException:
                _ = sys.modules.pop(spec.name, None)
                raise
            _BRAIN_MODULES[key] = mod
        return mod


def resolve_memory_paths(
    root: Optional[Path] = None,
    vault: Optional[Path] = None,
    db: Optional[Path] = None,
) -> tuple[Path, Optional[Path], Optional[Path]]:
    """Resolve authoritative Collective root/vault/db for shared consciousness.

    Priority:
    1. Explicit arguments (`vault`, `db`)
    2. Environment variables (`UNIMATRIX_VAULT`/`COLLECTIVE_VAULT`,
       `UNIMATRIX_DB`/`COLLECTIVE_DB`)
    3. The selected root, even before its first vault write.
    """
    vault_env = os.environ.get("UNIMATRIX_VAULT") or os.environ.get("COLLECTIVE_VAULT")
    db_env = os.environ.get("UNIMATRIX_DB") or os.environ.get("COLLECTIVE_DB")
    eff_vault = Path(vault) if vault is not None else (Path(vault_env) if vault_env else None)
    eff_db = Path(db) if db is not None else (Path(db_env) if db_env else None)

    chosen = root if root is not None else os.environ.get("UNIMATRIX_ROOT") or os.environ.get("COLLECTIVE_ROOT")
    # A vault alone names its root, as in brain.py's configure().
    eff_root = Path(chosen) if chosen else (
        eff_vault.expanduser().resolve().parent if eff_vault else Path(__file__).resolve().parents[1])
    return eff_root, eff_vault, eff_db


def extract_note_paths(text: str) -> list[str]:
    seen: list[str] = []
    seen_set: set[str] = set()
    for match in re.finditer(r"^@ ([^\s]+)\s+[-—–]", text or "", re.M):
        path = match.group(1)
        if path and path not in seen_set:
            seen_set.add(path)
            seen.append(path)
    return seen


def is_substantive_query(query: str) -> bool:
    trimmed = (query or "").strip()
    if len(trimmed) < 12 or trimmed.startswith("/"):
        return False
    tokens = [
        t for t in re.findall(r"[a-z0-9_./:-]{3,}", trimmed.lower())
        if t not in _CHATTER_WORDS
    ]
    if not tokens:
        return False
    return len(tokens) >= 2 or any(
        re.search(r"[/.:_-]", t) and len(t) >= 5 for t in tokens
    )


_PROJECT_TOKEN_RE = re.compile(r"[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?")


def _slugify_project(value: str) -> str:
    """Mirror brain.slugify for project slugs (without its 'note' fallback)."""
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:70]


def _validate_project(raw: Any, *, allow_all: bool, tool: str) -> tuple[Optional[str], Optional[str]]:
    """Validate/normalize a project argument shared by search/context/explore.

    Returns ``(normalized, error)`` where normalized is ``None`` (absent),
    ``'current'``, ``'all'``, or a slug. Traversal, separators, reserved and
    otherwise malformed names are refused rather than silently slugified
    into a different project.
    """
    suffix = " or 'all'" if allow_all else ""
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, f"invalid project {raw!r} for {tool}: pass a project slug{suffix}"
    text = raw.strip()
    if not text:
        return None, None
    low = text.lower()
    if low == "current":
        return "current", None
    if low == "all":
        if allow_all:
            return "all", None
        return None, (
            f"project 'all' is not supported for {tool}, which is single-project; "
            "pass a project slug or omit project"
        )
    if (
        "/" in text or "\\" in text or "\x00" in text or ".." in text
        or not _PROJECT_TOKEN_RE.fullmatch(low)
    ):
        return None, (
            f"invalid project {text!r} for {tool}: pass a project slug "
            f"(letters, digits, '-', '_' or '.') without path separators or traversal{suffix}"
        )
    slug = _slugify_project(low)
    if not slug or slug == "index":
        return None, f"invalid project {text!r} for {tool}: 'index' is reserved; pass a project slug{suffix}"
    if slug == "all":
        if allow_all:
            return "all", None
        return None, (
            f"project 'all' is not supported for {tool}, which is single-project; "
            "pass a project slug or omit project"
        )
    return slug, None


def _project_from_vault_path(value: Any) -> tuple[Optional[str], Optional[str]]:
    """Derive the project slug from a ``projects/<name>/...`` vault path."""
    if not isinstance(value, str) or not value.strip():
        return None, None
    parts = [p for p in value.strip().replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts:
        return None, f"invalid path {value!r}: '..' traversal is not allowed"
    if len(parts) >= 2 and parts[0] == "projects":
        slug, err = _validate_project(parts[1], allow_all=False, tool="unimatrix_explore")
        if err:
            return None, f"invalid path {value!r}: {err}"
        if slug in (None, "current", "all"):
            return None, f"invalid path {value!r}: '{parts[1]}' is not a project slug"
        return slug, None
    return None, None


class SharedMemoryClient:
    """Thread-safe, versioned client over the authoritative Collective brain."""

    def __init__(
        self,
        root: Optional[Path] = None,
        vault: Optional[Path] = None,
        db: Optional[Path] = None,
        project: Optional[str] = None,
        brain_loader: Optional[Any] = None,
    ):
        self._explicit_vault = vault
        self._explicit_db = db
        self._brain_loader = brain_loader or load_brain_module
        self.root, self.vault, self.db = resolve_memory_paths(root, vault, db)
        self.project = project

    def _configure(self, brain_mod) -> None:
        default_vault = self.root / "vault"
        default_db = self.root / "index" / "brain.db"
        if (
            self._explicit_vault is None
            and self._explicit_db is None
            and (self.vault is None or self.vault == default_vault)
            and (self.db is None or self.db == default_db)
        ):
            brain_mod.configure(root=str(self.root))
        else:
            brain_mod.configure(
                root=str(self.root),
                vault=str(self.vault) if self.vault is not None else None,
                db=str(self.db) if self.db is not None else None,
            )

    def _infer_project(self) -> Optional[str]:
        """Brain cwd/env inference (the fallback when no project is given)."""
        try:
            brain_mod = self._brain_loader()
            with _BRAIN_LOCK:
                self._configure(brain_mod)
                inferred = brain_mod.infer_project()
        except Exception:
            return None
        slug, err = _validate_project(inferred, allow_all=True, tool="collective_search")
        if err or slug in (None, "current"):
            return None
        return slug

    def _resolve_project(
        self,
        project: Optional[str] = None,
        *,
        allow_all: bool = True,
        tool: str = "collective_search",
        path: str = "",
        target: str = "",
    ) -> tuple[Optional[str], Optional[str]]:
        """Resolve the effective project for search/context/explore.

        Order: explicit project > project derived from a ``projects/<name>/``
        path (explore only) > session project > brain cwd/env inference.
        An explicit project contradicting a path-derived project is an error.
        Returns ``(effective, error)``; effective is a slug, ``'all'``, or
        ``None`` only when inference is unavailable (brain then infers).
        """
        explicit, err = _validate_project(project, allow_all=allow_all, tool=tool)
        if err:
            return None, err
        derived: Optional[str] = None
        for candidate in (path, target):
            if not candidate:
                continue
            slug, derr = _project_from_vault_path(candidate)
            if derr:
                return None, derr
            if slug:
                if derived and slug != derived:
                    return None, (
                        f"path and target belong to different projects '{derived}' and "
                        f"'{slug}': graph views are single-project"
                    )
                derived = slug
        if derived:
            if explicit not in (None, "current", "all") and explicit != derived:
                return None, (
                    f"project '{explicit}' contradicts path project '{derived}' in "
                    f"{(path or target)!r}: pass project='{derived}' or omit project"
                )
            return derived, None
        if explicit not in (None, "current"):
            return explicit, None
        session, err = _validate_project(self.project, allow_all=allow_all, tool=tool)
        if err:
            return None, f"invalid session project: {err}"
        if session not in (None, "current"):
            return session, None
        return self._infer_project(), None

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        brain_mod = self._brain_loader()
        out = io.StringIO()
        err = io.StringIO()
        # Always pass explicit path flags so environment variables
        # (COLLECTIVE_ROOT/VAULT/DB, UNIMATRIX_ROOT/VAULT/DB) can never hijack
        # the client's chosen vault inside brain.main().
        full_argv = ["--root", str(self.root)]
        if self.vault is not None:
            full_argv.extend(["--vault", str(self.vault)])
        if self.db is not None:
            full_argv.extend(["--db", str(self.db)])
        full_argv.extend(argv)
        with _BRAIN_LOCK:
            self._configure(brain_mod)
            prev_stdin = sys.stdin
            sys.stdin = io.StringIO("")
            try:
                with redirect_stdout(out), redirect_stderr(err):
                    try:
                        rc = int(brain_mod.main(full_argv) or 0)
                    except SystemExit as exc:
                        rc = int(exc.code) if isinstance(exc.code, int) else 2
            finally:
                sys.stdin = prev_stdin
        return rc, out.getvalue(), err.getvalue()

    def version(self) -> dict[str, Any]:
        rc, out, _ = self._run_cli(["version", "--json"])
        if rc == 0 and out.strip():
            return json.loads(out)
        return {"protocol_version": PROTOCOL_VERSION, "schema_version": SCHEMA_VERSION}

    def resume(
        self,
        budget: int = 1500,
        held: Optional[str] = None,
        objective: Optional[str] = None,
        project: Optional[str] = None,
        source: str = "harness",
        record: bool = False,
    ) -> Optional[str]:
        try:
            brain_mod = self._brain_loader()
            proj = project if project is not None else self.project
            with _BRAIN_LOCK:
                self._configure(brain_mod)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = brain_mod.resume(
                        proj,
                        budget,
                        True,
                        source,
                        objective,
                        held=held,
                        record=record,
                    )
            return buf.getvalue() if rc == 0 else None
        except Exception:
            return None

    def context(
        self,
        query: str,
        budget: int = 350,
        objective: Optional[str] = None,
        exclude: Optional[list[str]] = None,
        project: Optional[str] = None,
        expand: bool = True,
    ) -> Optional[dict[str, Any]]:
        proj, err = self._resolve_project(project, allow_all=True, tool="collective_context")
        if err:
            raise ValueError(err)
        try:
            brain_mod = self._brain_loader()
            with _BRAIN_LOCK:
                self._configure(brain_mod)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    result = brain_mod.context_retrieve(
                        query,
                        project=proj,
                        budget=budget,
                        objective=objective,
                        exclude=exclude or [],
                        expand=expand,
                        as_json=True,
                        reindex=True,
                    )
            return result if isinstance(result, dict) else None
        except Exception:
            return None

    def verify_paths(self, paths: list[str], reindex: bool = True) -> dict[str, str]:
        """Verify which vault-relative note paths remain live, non-secret, and non-stale.

        Returns ``{path: hash}`` for valid notes. Raises on error so callers can fail closed.
        """
        if not paths:
            return {}
        brain_mod = self._brain_loader()
        with _BRAIN_LOCK:
            self._configure(brain_mod)
            res = brain_mod.verify_context_paths(paths, reindex=reindex, as_json=False)
        valid = res.get("valid") if isinstance(res, dict) else None
        return dict(valid) if isinstance(valid, dict) else {}

    def search(
        self,
        query: str,
        budget: int = 1200,
        brief: bool = False,
        expand: bool = True,
        as_json: bool = False,
        project: Optional[str] = None,
    ) -> tuple[int, str, str]:
        args = ["search", query, "--budget", str(budget)]
        if brief:
            args.append("--brief")
        if expand:
            args.append("--expand")
        if as_json:
            args.append("--json")
        proj, err = self._resolve_project(project, allow_all=True, tool="collective_search")
        if err:
            return 2, "", err
        if proj:
            args.extend(["--project", proj])
        return self._run_cli(args)

    def capture(
        self,
        title: str,
        body: str,
        source: str,
        *,
        typ: str = "discovery",
        note_type: Optional[str] = None,
        objective: str = "",
        outcome: str = "",
        claim: str = "",
        value: str = "",
        basis: str = "",
        revision: str = "",
        artifacts: Any = "",
        fixes: Any = "",
        resolves: Any = "",
        causes: Any = "",
        relates: Any = "",
        project: Optional[str] = None,
        evidence: str = "",
        repo: Any = "",
    ) -> tuple[int, str, str]:
        def _csv(val: Any) -> str:
            if isinstance(val, (list, tuple, set)):
                return ",".join(str(x).strip() for x in val if str(x).strip())
            return str(val or "").strip()

        eff_type = (note_type or typ or "discovery").strip()
        args = ["capture", "--title", title, "--body", body, "--source", source, "--type", eff_type]
        proj = project if project is not None else self.project
        if proj:
            args.extend(["--project", proj])
        for flag, val in (
            ("--objective", objective),
            ("--outcome", outcome),
            ("--claim", claim),
            ("--value", value),
            ("--basis", basis),
            ("--revision", revision),
            ("--artifacts", _csv(artifacts)),
            ("--fixes", _csv(fixes)),
            ("--resolves", _csv(resolves)),
            ("--causes", _csv(causes)),
            ("--relates", _csv(relates)),
            ("--evidence", evidence),
            ("--repo", str(repo) if evidence and repo else ""),
        ):
            if val:
                args.extend([flag, val])
        return self._run_cli(args)

    def checkpoint(
        self,
        objective: str,
        summary: str,
        source: str = "",
        project: Optional[str] = None,
        reported: bool = False,
    ) -> tuple[int, str, str]:
        args = ["checkpoint", objective, "--summary", summary]
        if source:
            args.extend(["--source", source])
        if reported:
            args.append("--reported")
        proj = project if project is not None else self.project
        if proj:
            args.extend(["--project", proj])
        return self._run_cli(args)

    def explore(
        self,
        action: str,
        *,
        path: str = "",
        target: str = "",
        kind: str = "auto",
        depth: Optional[int] = None,
        discover: bool = False,
        project: Optional[str] = None,
    ) -> tuple[int, str, str]:
        valid = {"status", "neighbors", "deps", "impact", "path", "trace", "gaps", "hubs"}
        act = (action or "").strip().lower()
        if act not in valid:
            return 2, "", "invalid action; use status, neighbors, deps, impact, path, trace, gaps, or hubs"
        args = ["unimatrix", act]
        proj, err = self._resolve_project(
            project, allow_all=False, tool="unimatrix_explore", path=path, target=target,
        )
        if err:
            return 2, "", err
        if act == "status":
            if proj:
                args.extend(["--project", proj])
            else:
                args.append("--current-project")
        elif act in ("neighbors", "deps", "impact"):
            if not path:
                return 2, "", f"{act} requires path"
            args.extend([path, "--refresh"])
            if depth is not None:
                args.extend(["--depth", str(max(1, min(3, int(depth))))])
            if discover and act == "neighbors":
                args.append("--discover")
            if proj:
                args.extend(["--project", proj])
        elif act == "path":
            if not path or not target:
                return 2, "", "path requires both path and target"
            args.extend([path, target, "--refresh"])
            if depth is not None:
                args.extend(["--max-depth", str(max(1, min(4, int(depth))))])
            if proj:
                args.extend(["--project", proj])
        elif act == "trace":
            trace_target = path or target
            if not trace_target:
                return 2, "", "trace requires path (note path, source code path, or claim key)"
            args.extend([trace_target, "--refresh"])
            if kind in ("auto", "note", "code", "claim"):
                args.extend(["--kind", kind])
            if proj:
                args.extend(["--project", proj])
        else:
            args.append("--refresh")
            if proj:
                args.extend(["--project", proj])
        return self._run_cli(args)

    def doctor(self) -> dict[str, Any]:
        rc, out, _ = self._run_cli(["doctor"])
        if rc == 0 and out.strip():
            return json.loads(out)
        return {}


def register_collective_tools(registry: Any, client: SharedMemoryClient, bound_objective: Optional[str] = None,
                              repo: Any = "", live: Optional[Any] = None) -> None:
    """Register the shared Collective & Unimatrix tools on a ToolRegistry.
    Evidence paths are relative to `repo`, or to the current directory.
    `live()`: the texts now in the prompt; a passage among them is not sent
    a second time."""
    if registry is None:
        return

    def fresh(text: str) -> str:
        from .context import without_repeats
        return without_repeats(text, live()) if live else text

    def _capture(
        title: str,
        body: str,
        source: str,
        type: str = "discovery",
        objective: str = "",
        outcome: str = "",
        claim: str = "",
        value: str = "",
        basis: str = "",
        revision: str = "",
        artifacts: str = "",
        fixes: str = "",
        resolves: str = "",
        causes: str = "",
        relates: str = "",
        evidence: str = "",
        project: str = "",
    ) -> str:
        slug, bad = _validate_project(project or None, allow_all=False, tool="collective_capture")
        if bad:
            return json.dumps({"error": bad, "code": 2})
        rc, out, err = client.capture(
            title,
            body,
            source,
            typ=type or "discovery",
            objective=objective or (bound_objective or ""),
            outcome=outcome,
            claim=claim,
            value=value,
            basis=basis,
            revision=revision,
            artifacts=artifacts,
            fixes=fixes,
            resolves=resolves,
            causes=causes,
            relates=relates,
            evidence=evidence,
            repo=repo,
            project=None if slug == "current" else slug,
        )
        msg = (out + err).strip()
        if rc != 0:
            return json.dumps({"error": msg or "capture refused", "code": rc})
        return msg or "captured"

    def _checkpoint(body: str, objective: str = "", source: str = "") -> str:
        obj = objective or (bound_objective or "")
        if not obj or not body:
            return json.dumps({"error": "checkpoint requires an objective and summary body", "code": 2})
        rc, out, err = client.checkpoint(obj, body, source=source, reported=True)  # a model's claim
        msg = (out + err).strip()
        if rc != 0:
            return json.dumps({"error": msg or "checkpoint failed", "code": rc})
        return msg or "checkpoint saved"

    def _search(query: str, budget: int = 1200, brief: bool = False, json: bool = False, project: str = "") -> str:
        eff, err = client._resolve_project(project or None, allow_all=True, tool="collective_search")
        if err:
            return _std_json.dumps({"error": err, "code": 2})
        rc, out, serr = client.search(
            query,
            budget=max(100, min(4000, int(budget))),
            brief=bool(brief),
            as_json=bool(json),
            project=eff,
        )
        if rc != 0:
            msg = (serr or out or "search failed").strip()
            if eff and eff not in msg:
                msg = f"{msg} (project={eff})"
            return msg
        text = out.strip() or "(no matches)"
        if bool(json):
            try:
                data = _std_json.loads(text)
            except ValueError:
                data = None
            if isinstance(data, dict):
                data["project"] = eff or "all"
                return _std_json.dumps(data, ensure_ascii=False)
        if text == "(no matches)":
            return f"(no matches; project={eff or 'all'})"
        scope = eff or "all"
        return fresh(text if scope in text[:120] else f"(project={scope})\n{text}")

    def _context(query: str, budget: int = 450, project: str = "") -> str:
        eff, err = client._resolve_project(project or None, allow_all=True, tool="collective_context")
        if err:
            return json.dumps({"error": err, "code": 2})
        try:
            res = client.context(
                query, budget=max(100, min(1500, int(budget))), objective=bound_objective, project=eff,
            )
        except ValueError as exc:
            return json.dumps({"error": str(exc), "code": 2})
        if not res or res.get("empty"):
            return f"(no matching Collective context; project={eff or 'all'})"
        text = str(res.get("text") or "")
        if eff and f"project={eff}" not in text:
            text = f"(project={eff})\n{text}"
        return fresh(text)

    def _explore(
        action: str,
        path: str = "",
        target: str = "",
        kind: str = "auto",
        depth: Optional[int] = None,
        discover: bool = False,
        project: str = "",
    ) -> str:
        eff, err = client._resolve_project(
            project or None, allow_all=False, tool="unimatrix_explore", path=path, target=target,
        )
        if err:
            return json.dumps({"error": err, "code": 2})
        rc, out, serr = client.explore(
            action, path=path, target=target, kind=kind, depth=depth, discover=discover, project=eff,
        )
        if rc != 0:
            msg = (serr or out or "unimatrix explore failed").strip()
            if eff and eff not in msg:
                msg = f"{msg} (project={eff})"
            return json.dumps({"error": msg, "code": rc})
        text = out.strip() or "(no output)"
        if eff and not text.startswith(f"(project={eff})"):
            text = f"(project={eff})\n{text}"
        return text

    registry.register(
        "collective_capture",
        "Structured milestone capture through the Collective triage & secret gate (supports claim/value and cross-artifact links).",
        {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Concise note title"},
                "body": {"type": "string", "description": "Milestone findings (>=80 chars, no secrets)"},
                "source": {"type": "string", "description": "Evidence pointer (file:line, commit, log, or URL)"},
                "type": {"type": "string", "description": "handoff|decision|failure|experiment|lesson|task|discovery"},
                "objective": {"type": "string", "description": "Optional vault-relative objective path"},
                "outcome": {"type": "string", "description": "Only for type experiment: supported|refuted|inconclusive"},
                "claim": {"type": "string", "description": "Rarely needed: lowercase key of one measured value. Needs value, basis, revision and source with it; otherwise leave all four out"},
                "value": {"type": "string", "description": "Optional literal claim value"},
                "basis": {"type": "string", "description": "Optional provenance basis (historical|current|checkout|remote-release)"},
                "revision": {"type": "string", "description": "Optional commit or release revision"},
                "artifacts": {"type": "string", "description": "Optional comma-separated source code paths"},
                "fixes": {"type": "string", "description": "Optional comma-separated defect note paths"},
                "resolves": {"type": "string", "description": "Optional comma-separated note paths"},
                "causes": {"type": "string", "description": "Optional comma-separated note paths"},
                "relates": {"type": "string", "description": "Optional comma-separated note paths"},
                "evidence": {"type": "string", "description": "Optional quotation that proves the note: path:line \"exact words of that line\"; refused when the words are not there"},
                "project": {"type": "string", "description": "Project slug the note belongs to, as shown in search results. Omit for the current project; a note without a known project waits in the inbox"},
            },
            "required": ["title", "body", "source"],
        },
        _capture,
        changes=True,
    )
    registry.register(
        "collective_checkpoint",
        "Persist a progress checkpoint handoff linked to the bound (or given) objective.",
        {
            "type": "object",
            "properties": {
                "body": {"type": "string", "description": "Progress summary for this checkpoint boundary"},
                "objective": {"type": "string", "description": "Optional vault-relative objective path"},
                "source": {"type": "string", "description": "Optional evidence pointer"},
            },
            "required": ["body"],
        },
        _checkpoint,
        changes=True,
    )
    registry.register(
        "collective_search",
        "Search the shared Collective vault with token budget, BM25 ranking, and optional JSON output.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "budget": {"type": "integer", "description": "Token budget (100-4000, default 1200)"},
                "brief": {"type": "boolean", "description": "Return compact titles and metadata"},
                "json": {"type": "boolean", "description": "Return structured JSON passages"},
                "project": {"type": "string", "description": "Project slug, or 'all' to search every project (each result names its project and path). Omit for the current project plus shared notes; widen only when that does not answer"},
            },
            "required": ["query"],
        },
        _search,
    )
    registry.register(
        "collective_context",
        "Retrieve query-targeted Collective context (BM25 + code artifacts + claims + relationships).",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Technical query, file path, or claim key"},
                "budget": {"type": "integer", "description": "Token budget (100-1500, default 450)"},
                "project": {"type": "string", "description": "Project slug, or 'all' to search every project (each result names its project and path). Omit for the current project plus shared notes; widen only when that does not answer"},
            },
            "required": ["query"],
        },
        _context,
    )
    registry.register(
        "unimatrix_explore",
        "Explore project-isolated Unimatrix knowledge relationships (action: status|neighbors|deps|impact|path|trace|gaps|hubs). Links are untrusted leads, never facts.",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "status|neighbors|deps|impact|path|trace|gaps|hubs"},
                "path": {"type": "string", "description": "Vault-relative note path (or code file / claim key for trace)"},
                "target": {"type": "string", "description": "Target vault-relative note path for path action"},
                "kind": {"type": "string", "description": "For trace action: auto|note|code|claim"},
                "depth": {"type": "integer", "description": "Traversal depth 1-3 (or max-depth 1-4 for path)"},
                "discover": {"type": "boolean", "description": "Include claim/artifact discovery links for neighbors"},
                "project": {"type": "string", "description": "Optional single project slug ('all' refused); omit for the session/default project, or the project derived from a projects/<name>/... path"},
            },
            "required": ["action"],
        },
        _explore,
    )
