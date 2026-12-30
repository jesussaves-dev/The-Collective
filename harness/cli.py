"""CLI: ``python -m harness.cli chat|session|sessions ...``.

Root defaults to ``UNIMATRIX_ROOT`` or the current directory.
Provider-config errors fail closed: clear stderr message (naming the
missing variable, never any value) and exit code 2, before any session
event is written.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from pathlib import Path
from typing import Optional

from .agent import AgentError, run_agent
from .provider import Provider, ProviderConfigError, ProviderError
from .sessions import SessionStore
from .tools import ToolRegistry

__all__ = ["main", "resolve_root", "resolve_designation"]


def resolve_root(root: Optional[str] = None) -> Path:
    if root:
        return Path(root)
    env_root = os.environ.get("UNIMATRIX_ROOT")
    return Path(env_root) if env_root else Path.cwd()


def resolve_designation(root: Path, display: Optional[str]) -> Optional[dict]:
    """Resolve a display name via ``<root>/designations.json`` if present.

    Returns ``{"internalId": ..., "display": ...}`` or ``None`` when no
    designation was requested.  Raises ValueError when a designation was
    requested but cannot be resolved (fail closed).
    """
    if display is None:
        return None
    path = root / "designations.json"
    if not path.is_file():
        raise ValueError(
            f"designation {display!r} requested but no designations.json "
            f"under root {root}"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read designations.json: {exc}") from None
    records = []
    if isinstance(data, dict):
        records = data.get("drones") or data.get("records") or []
    elif isinstance(data, list):
        records = data
    for record in records:
        if isinstance(record, dict) and record.get("display") == display:
            return {
                "internalId": record.get("internalId"),
                "display": record.get("display"),
            }
    raise ValueError(f"designation not found: {display!r}")


_BRAIN_MODULES: dict = {}
_BRAIN_LOCK = threading.RLock()


def _load_brain_module():
    """Load the ported brain.py by explicit path under a private name.

    Never ``import brain``: a host process may already cache a module
    named ``brain`` (e.g. the production harness) whose globals
    ``configure()`` would mutate cross-root. One cached module object
    per brain.py path; no ``sys.path`` mutation.
    """
    import importlib.util

    path = Path(__file__).resolve().parent.parent / "brain" / "brain.py"
    key = str(path)
    with _BRAIN_LOCK:
        mod = _BRAIN_MODULES.get(key)
        if mod is None:
            spec = importlib.util.spec_from_file_location("unimatrix_brain_port", path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            try:
                spec.loader.exec_module(mod)
            except BaseException:
                sys.modules.pop(spec.name, None)
                raise
            _BRAIN_MODULES[key] = mod
        return mod


def _brain_recall_fn(root: Path, objective: Optional[str] = None):
    """Production recall resolver: ported brain.resume, stdout captured.

    Returns raw resume text (or None on failure — never partial output).
    The bound ``objective`` is used when the per-turn call passes none.
    ``configure`` + ``resume`` run under a lock: the loaded module's
    globals are per-root state and must not race across roots.
    """
    import io
    from contextlib import redirect_stdout

    bound_objective = objective

    def recall_fn(budget: int = 1500, held: Optional[str] = None,
                  objective: Optional[str] = None):
        try:
            brain_mod = _load_brain_module()
            with _BRAIN_LOCK:
                brain_mod.configure(root=str(root))
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = brain_mod.resume(
                        None, budget, True, "harness",
                        objective if objective is not None else bound_objective,
                        held=held, record=False)
            return buf.getvalue() if rc == 0 else None
        except Exception:
            return None

    return recall_fn


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harness", description="Unimatrix harness")
    sub = parser.add_subparsers(dest="command", required=True)

    chat = sub.add_parser("chat", help="run one chat turn")
    chat.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT or cwd)")
    chat.add_argument("--session", required=True, help="session id [a-z0-9-]{1,64}")
    chat.add_argument("--prompt", required=True, help="user prompt text")
    chat.add_argument("--max-steps", type=int, default=8)
    chat.add_argument("--designation", default=None, help="display name, resolved via designations.json")
    chat.add_argument("--budget", type=int, default=1500, help="recall token budget (default 1500)")
    chat.add_argument("--objective", default=None, help="bound objective note path for recall")
    chat.add_argument("--no-recall", action="store_true", help="skip vault recall injection")

    compact = sub.add_parser("compact", help="append a documented-only compaction marker")
    compact.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT or cwd)")
    compact.add_argument("--session", required=True, help="session id [a-z0-9-]{1,64}")
    compact.add_argument("--objective", default=None, help="bound objective (preserveData + context)")
    compact.add_argument("--checkpoint", default=None, help="last checkpoint summary (truncated to 200 chars)")
    compact.add_argument("--swarm-line", default=None, help="active swarm line (preserveData + context)")

    sessions = sub.add_parser("sessions", help="list session ids and event counts")
    sessions.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT or cwd)")

    gather = sub.add_parser("gather", help="read-only command-center terminal (one frame with --once)")
    gather.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT or cwd)")
    gather.add_argument("--session", default=None, help="session id for recall provenance (default: latest)")
    gather.add_argument("--once", action="store_true", help="print a single frame and exit")
    return parser


def main(argv: Optional[list] = None, transport=None) -> int:
    """Entry point. ``transport`` is a test seam: an injectable
    ``(request_dict, timeout) -> response_dict`` callable."""
    args = _build_parser().parse_args(argv)
    root = resolve_root(getattr(args, "root", None))
    store = SessionStore(root)

    if args.command == "compact":
        from .recall import compact_session
        try:
            provider = Provider(transport=transport)
        except ProviderConfigError as exc:
            print(f"error: provider configuration: {exc}", file=sys.stderr)
            return 2
        try:
            marker = compact_session(
                store, args.session, provider,
                objective=args.objective, checkpoint=args.checkpoint,
                swarm_line=args.swarm_line,
            )
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(marker, ensure_ascii=False))
        return 0

    if args.command == "gather":
        from .gather import run_gather
        db_env = os.environ.get("UNIMATRIX_DB")
        return run_gather(root, session_id=args.session, once=args.once,
                          db_path=Path(db_env) if db_env else None)

    if args.command == "sessions":
        for session_id in store.list_ids():
            try:
                n = store.count(session_id)
            except (OSError, ValueError):
                continue
            print(f"{session_id}: {n}")
        return 0

    # chat
    try:
        designation = resolve_designation(root, args.designation)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        provider = Provider(transport=transport)
    except ProviderConfigError as exc:
        print(f"error: provider configuration: {exc}", file=sys.stderr)
        return 2
    recall_fn = None
    if not args.no_recall:
        recall_fn = _brain_recall_fn(root, args.objective)
    try:
        final = run_agent(
            store,
            args.session,
            args.prompt,
            provider,
            ToolRegistry(),
            designation=designation,
            max_steps=args.max_steps,
            log=lambda line: print(line, file=sys.stderr),
            recall_fn=recall_fn,
            budget=args.budget,
            objective=args.objective,
        )
    except ProviderConfigError as exc:  # defensive; config already checked
        print(f"error: provider configuration: {exc}", file=sys.stderr)
        return 2
    except (ProviderError, AgentError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(final)
    return 0


if __name__ == "__main__":
    sys.exit(main())
