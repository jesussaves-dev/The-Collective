"""CLI: ``python -m harness.cli chat|session|sessions ...``.

Root defaults to the Collective installation, not the drone workspace.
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

from .sessions import SessionStore

__all__ = ["main", "resolve_root", "resolve_designation"]


def resolve_root(root: Optional[str] = None) -> Path:
    selected = root or os.environ.get("UNIMATRIX_ROOT") or os.environ.get("COLLECTIVE_ROOT")
    return Path(selected).expanduser().resolve() if selected else Path(__file__).resolve().parents[1]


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


def _authority_feature(brain, feature: str, on: bool, session: Optional[str] = None) -> Optional[str]:
    """Enforced authorization: switching a feature on is decided by the
    daemon with the one-time code (shown the daemon's own description first);
    switching it off is recorded there without one. Why not, or None."""
    if not on:
        try:
            brain.authority_call("feature-off", feature=feature)
        except brain.AuthorityUnavailable:
            pass  # while unverifiable it counts as off anyway
        return None
    fields = {"kind": f"{feature}-on"}
    if feature == "claude":
        fields["params"] = {"session": session}
    rc, out = brain.authority_human_act(fields, ask=brain._authority_ask)
    if rc == 0:   # what was approved, in the daemon's own words
        print(f"Approved by the authorization service: {out.get('approved')}", file=sys.stderr)
    return None if rc == 0 else (out.get("reason") or "not approved")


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


def _brain_recall_fn(
    root: Path,
    objective: Optional[str] = None,
    vault: Optional[Path] = None,
    db: Optional[Path] = None,
):
    """Production recall resolver backed by the shared versioned memory client."""
    from .memory import SharedMemoryClient

    client = SharedMemoryClient(
        root=root, vault=vault, db=db, brain_loader=lambda: _load_brain_module()
    )
    bound_objective = objective

    def recall_fn(budget: int = 1500, held: Optional[str] = None,
                  objective: Optional[str] = None):
        return client.resume(
            budget=budget,
            held=held,
            objective=objective if objective is not None else bound_objective,
            source="harness",
            record=False,
        )

    return recall_fn


def _brain_context_fn(
    root: Path,
    objective: Optional[str] = None,
    vault: Optional[Path] = None,
    db: Optional[Path] = None,
):
    """Cache-preserving query-targeted context delta resolver."""
    from .memory import SharedMemoryClient

    client = SharedMemoryClient(
        root=root, vault=vault, db=db, brain_loader=lambda: _load_brain_module()
    )
    bound_objective = objective

    def context_fn(query: str, budget: int = 350,
                   objective: Optional[str] = None,
                   exclude: Optional[list] = None):
        return client.context(
            query=query,
            budget=budget,
            objective=objective if objective is not None else bound_objective,
            exclude=exclude,
        )

    setattr(context_fn, "verify", client.verify_paths)
    return context_fn


def _print_usage(root: Path, store: SessionStore, session_id: Optional[str]) -> int:
    from .cache import session_usage
    from .missions import MissionHub
    if session_id is None:
        session_id = max(store.list_ids(), key=lambda i: store.path_for(i).stat().st_mtime, default=None)
    if session_id:
        u = session_usage(store.load(session_id))
        print(f"conversation {session_id}: {u['calls']} calls ({', '.join(f'{m} {n}' for m, n in u['models'].items())})")
        if u["calls"]:
            print(f"  input          {u['prompt']:,} tokens: {u['fresh']:,} fresh, {u['cached']:,} from the cache ({u['hit_rate']:.1%})")
            print(f"  output         {u['output']:,} tokens")
            print(f"  reported cost  ${u['cost']:.4f}")
            if u["ttfb_ms"] is not None:
                print(f"  waiting        {u['ttfb_ms'] / 1000:.1f} s to the first byte (median), {u['total_ms'] / 1000:.0f} s in all calls")
            for cause, row in sorted(u["lost"].items(), key=lambda kv: -kv[1]["tokens"]):
                print(f"  cache lost     {row['tokens']:,} tokens in {row['calls']} calls: {cause}")
            if u["unreported"]:
                print(f"  {u['unreported']} calls without cache figures count as fresh")
    hub = MissionHub(root)
    day = hub.brain.global_usage(hub.store)
    print("today (UTC)")
    for name, sent, cached, out in (
            ("Queen", day["queenPromptTokens"], day["queenCachedTokens"], day["queenCompletionTokens"]),
            ("drones", day["promptTokens"], day["cachedTokens"], day["completionTokens"])):
        print(f"  {name:<8} {sent:,} in ({cached / sent if sent else 0:.0%} from the cache), {out:,} out")
    _print_claude(day)
    return 0


def _print_claude(day: dict) -> None:
    if day["claudeRuns"]:
        sent = day["claudePromptTokens"]
        print(f"  Claude   {sent:,} in ({day['claudeCachedTokens'] / sent if sent else 0:.0%} from the cache), "
              f"{day['claudeCompletionTokens']:,} out in {day['claudeRuns']} runs today, from your Claude plan "
              f"(worth about ${day['claudeEstimateUsd']:.2f} by the program's estimate, not billed)")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="unimatrix", description="Unimatrix harness")
    sub = parser.add_subparsers(dest="command", required=True)

    chat = sub.add_parser("chat", help="open the console or run one chat turn")
    chat.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT, COLLECTIVE_ROOT or installation)")
    chat.add_argument("--vault", default=None, help="shared Obsidian vault path (default: UNIMATRIX_VAULT/COLLECTIVE_VAULT or <root>/vault)")
    chat.add_argument("--db", default=None, help="shared derived SQLite index path (default: UNIMATRIX_DB/COLLECTIVE_DB)")
    sub.add_parser("providers", help="manage providers, models and drone roles")
    session = chat.add_mutually_exclusive_group()
    session.add_argument("--session", help="session id (default: resume latest automatic chat)")
    session.add_argument("--new", action="store_true", help="start a fresh chat")
    chat.add_argument("--binding", help=argparse.SUPPRESS)
    chat.add_argument("--prompt", help="one turn (default: interactive console or stdin)")
    chat.add_argument("--reduced-motion", action="store_true", help="disable activity animation")
    chat.add_argument("--max-steps", type=int, default=None, help="steps of a turn (default: the saved setting, 24)")
    again = chat.add_mutually_exclusive_group()
    again.add_argument("--retry", action="store_const", dest="again", const="retry",
                       help="take up the interrupted turn with the steps it has left")
    again.add_argument("--resume", action="store_const", dest="again", const="resume",
                       help="take up the interrupted turn with a fresh grant of steps")
    again.add_argument("--restart", action="store_const", dest="again", const="restart",
                       help="send the interrupted request again as a new turn (completed actions may run again)")
    chat.add_argument("--designation", default=None, help="display name, resolved via designations.json")
    chat.add_argument("--budget", type=int, default=1500, help="recall token budget (default 1500)")
    chat.add_argument("--objective", default=None, help="bound objective note path for recall")
    chat.add_argument("--no-recall", action="store_true", help="skip vault recall injection")

    compact = sub.add_parser("compact", help="append a documented-only compaction marker")
    compact.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT, COLLECTIVE_ROOT or installation)")
    compact.add_argument("--session", required=True, help="session id [a-z0-9-]{1,64}")
    compact.add_argument("--objective", default=None, help="bound objective (preserveData + context)")
    compact.add_argument("--checkpoint", default=None, help="last checkpoint summary (truncated to 200 chars)")
    compact.add_argument("--swarm-line", default=None, help="active swarm line (preserveData + context)")

    limits = sub.add_parser("timeouts", help="show or change how long to wait for a provider (seconds)")
    limits.add_argument("--default", help="longest silence, before or during an answer (5-600, or off)")
    limits.add_argument("--connect", help="time to reach the provider (1-60, or off)")
    limits.add_argument("--deadline", help="longest a request may take while it is still answering (60-3600, or off)")
    limits.add_argument("--model", action="append", default=[], metavar="PROFILE/MODEL=SECONDS",
                        help="longest silence for one model (=off removes it); repeatable")

    internet = sub.add_parser("internet", help="show, switch or test read-only internet access of the Queen and drones")
    internet.add_argument("action", nargs="?", choices=("on", "off", "check"))
    internet.add_argument("--search-url", help="SearXNG address for general web search, or off")
    internet.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT, COLLECTIVE_ROOT or installation)")

    claude = sub.add_parser("claude", help="show or switch Claude mode: Claude plans, writes and reviews with your Claude plan")
    claude.add_argument("action", nargs="?", choices=("on", "off", "status"), default="status")
    claude.add_argument("--session", default=None, help="with on: only this conversation (default: all)")
    claude.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT, COLLECTIVE_ROOT or installation)")

    usage = sub.add_parser("usage", help="what a conversation used: fresh, cached and output tokens, cache losses, waiting time")
    usage.add_argument("--session", default=None, help="session id (default: the latest)")
    usage.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT, COLLECTIVE_ROOT or installation)")

    sessions = sub.add_parser("sessions", help="list session ids and event counts")
    sessions.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT, COLLECTIVE_ROOT or installation)")

    web = sub.add_parser("web", help="local web UI (loopback only, runs until stopped)")
    web.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT, COLLECTIVE_ROOT or installation)")
    web.add_argument("--vault", default=None, help="shared Obsidian vault path (default: UNIMATRIX_VAULT/COLLECTIVE_VAULT or <root>/vault)")
    web.add_argument("--db", default=None, help="shared derived SQLite index path (default: UNIMATRIX_DB/COLLECTIVE_DB)")
    web.add_argument("--port", type=int, default=8765, help="loopback port (default 8765; 0 = ephemeral)")
    web.add_argument("--url-file", default=None,
                     help="write the URL with its access token to this file (mode 0600) instead of stdout; "
                          "for running as a service, so the token never lands in a log")

    gather = sub.add_parser("gather", help="read-only command-center terminal (one frame with --once)")
    gather.add_argument("--root", default=None, help="root dir (default: UNIMATRIX_ROOT, COLLECTIVE_ROOT or installation)")
    gather.add_argument("--vault", default=None, help="shared Obsidian vault path (default: UNIMATRIX_VAULT/COLLECTIVE_VAULT)")
    gather.add_argument("--db", default=None, help="shared derived SQLite index path (default: UNIMATRIX_DB/COLLECTIVE_DB)")
    gather.add_argument("--session", default=None, help="session id for recall provenance (default: latest)")
    gather.add_argument("--once", action="store_true", help="print a single frame and exit")
    return parser


def _conversation_id(root, session):
    # Stable across worker launches without disclosing the path or session name.
    from uuid import NAMESPACE_URL, uuid5
    return str(uuid5(NAMESPACE_URL, f"{root.resolve().as_uri()}/sessions/{session}"))


def main(argv: Optional[list] = None, transport=None) -> int:
    """Entry point. ``transport`` is a test seam: an injectable
    ``(request_dict, timeout) -> response_dict`` callable."""
    args = _build_parser().parse_args((sys.argv[1:] if argv is None else argv) or ["chat"])
    selected = getattr(args, "root", None) or os.environ.get("UNIMATRIX_ROOT") or os.environ.get("COLLECTIVE_ROOT")
    vault = getattr(args, "vault", None) or os.environ.get("UNIMATRIX_VAULT") or os.environ.get("COLLECTIVE_VAULT")
    root = Path(vault).expanduser().resolve().parent if vault and not selected else resolve_root(selected)
    store = SessionStore(root)

    if args.command == "gather":
        from .gather import run_gather
        from .memory import resolve_memory_paths
        _, _, resolved_db = resolve_memory_paths(
            root,
            vault=Path(args.vault) if getattr(args, "vault", None) else None,
            db=Path(args.db) if getattr(args, "db", None) else None,
        )
        return run_gather(root, session_id=args.session, once=args.once,
                          db_path=resolved_db)

    if args.command == "web":
        from .web import WebApp, run_web
        app = WebApp(
            root,
            vault=Path(args.vault) if getattr(args, "vault", None) else None,
            db=Path(args.db) if getattr(args, "db", None) else None,
            transport=transport,
        )
        return run_web(app, port=args.port, url_file=args.url_file)

    if args.command == "sessions":
        for session_id in store.list_ids():
            try:
                n = store.count(session_id)
            except (OSError, ValueError):
                continue
            print(f"{session_id}: {n}")
        return 0

    if args.command == "usage":
        return _print_usage(root, store, args.session)

    from .provider import ProviderConfigError, ProviderError
    from .preferences import chat_max_steps, resolve

    if args.command == "providers":
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print("error: open providers in an interactive terminal", file=sys.stderr)
            return 2
        from .setup import configure
        try:
            configure()
        except ProviderConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.command == "timeouts":
        from .preferences import set_timeouts, timeouts

        def seconds(text):
            if text == "off":
                return None
            value = float(text)
            return int(value) if value.is_integer() else value
        try:
            changes = {k: seconds(getattr(args, k)) for k in ("default", "connect", "deadline") if getattr(args, k)}
            pairs = [m.rpartition("=") for m in args.model]
            if pairs:
                changes["models"] = {label: seconds(value) for label, _, value in pairs}
            now = set_timeouts(changes) if changes else timeouts()
        except ValueError:
            print("error: give seconds as a number, or off", file=sys.stderr)
            return 2
        except ProviderConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"silence   {now['default']:g} s\nconnect   {now['connect']:g} s\ndeadline  {now['deadline']:g} s")
        for label, value in sorted(now["models"].items()):
            print(f"silence   {value:g} s  {label}")
        if os.environ.get("UNIMATRIX_PROVIDER_TIMEOUT") is not None:
            print("note: UNIMATRIX_PROVIDER_TIMEOUT is set and wins over the silence limits")
        return 0

    if args.command == "internet":
        from .internet import InternetError, check
        from .missions import MissionHub
        hub = MissionHub(root)
        changes = {} if args.action not in ("on", "off") else {"internetAccess": args.action == "on"}
        if args.search_url:
            changes["searxngUrl"] = None if args.search_url == "off" else args.search_url
        if changes:
            if os.environ.get("BORG_DRONE") == "1":
                print("error: changing internet access is a human act", file=sys.stderr)
                return 3
            if hub.brain.authority_enforced():
                why = _authority_feature(hub.brain, "internet", changes.get("internetAccess") is True)
                if why:
                    print(f"error: {why}", file=sys.stderr)
                    return 3
            elif not (sys.stdin.isatty() and sys.stdout.isatty()):
                print("error: changing internet access is a human act: use an interactive terminal or the web settings",
                      file=sys.stderr)
                return 3
            code, out = hub.brain.internet_set(hub.store, changes)
            if code:
                print(f"error: {out['reason']}", file=sys.stderr)
                return code
        now = hub.settings()
        print(f"internet access  {'on' if now['internetAccess'] else 'off'} (Queen in terminal and web, read-only drones)")
        print(f"web search       {now['searxngUrl'] or 'no search service; GitHub, arXiv and Wikipedia only'}")
        if args.action != "check":
            return 0
        try:
            rows = check(now["searxngUrl"])
        except InternetError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        for what, worked, detail in rows:
            print(f"{'ok  ' if worked else 'FAIL'} {what:<18}{detail}")
        return 0 if all(worked for what, worked, _ in rows if what != "web search" or now["searxngUrl"]) else 1

    if args.command == "claude":
        from .claude_mode import ClaudeUnavailable, sign_in
        from .missions import MissionHub
        hub = MissionHub(root)
        if args.action != "status":
            if os.environ.get("BORG_DRONE") == "1":
                print("error: switching Claude mode is a human act", file=sys.stderr)
                return 3
            if hub.brain.authority_enforced():
                why = _authority_feature(hub.brain, "claude", args.action == "on", args.session)
                if why:
                    print(f"error: {why}", file=sys.stderr)
                    return 3
            elif not (sys.stdin.isatty() and sys.stdout.isatty()):
                print("error: switching Claude mode is a human act: use an interactive terminal or the web settings",
                      file=sys.stderr)
                return 3
            code, out = hub.brain.claude_set(hub.store, args.action == "on", args.session)
            if code:
                print(f"error: {out['reason']}", file=sys.stderr)
                return code
        now = hub.settings()
        scope = f"conversation {now['claudeSession']}" if now["claudeSession"] else "all conversations"
        print(f"Claude mode  {'on, ' + scope if now['claudeMode'] else 'off'}")
        _print_claude(hub.brain.global_usage(hub.store))
        if not now["claudeMode"]:
            return 0
        try:
            account = sign_in(hub.workspace)
            problem = account["problem"]
            print(f"sign-in      {problem or 'Claude subscription' + (' (' + str(account['plan']) + ')' if account['plan'] else '')}")
        except ClaudeUnavailable as exc:
            problem = str(exc)
            print(f"sign-in      {problem}")
        print("billing      your Claude plan only; a run stops when the program reports use beyond it. To rule out any\n"
              "             extra charge, keep \"extra usage\" switched off in your Claude account.")
        return 1 if problem else 0

    if args.command == "compact":
        from .metering import RecordingProvider
        from .missions import MissionHub
        from .recall import compact_session
        hub = MissionHub(root)
        try:
            provider, label = resolve(transport)
            provider.session_header = _conversation_id(root, args.session)
        except ProviderConfigError as exc:
            print(f"error: provider configuration: {exc}", file=sys.stderr)
            return 2
        try:
            marker = compact_session(
                store, args.session, RecordingProvider(provider, hub.brain, hub.store, label),
                objective=args.objective, checkpoint=args.checkpoint,
                swarm_line=args.swarm_line,
            )
        except (ProviderError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        finally:
            hub.shutdown()
        print(json.dumps(marker, ensure_ascii=False))
        return 0

    # chat
    from .agent import (AgentError, StepBudgetExhausted, prompt_texts, record_turn_error, run_agent, turn_actions,
                        turn_state)
    from .tools import ToolRegistry
    try:
        if args.session is None:
            args.session = store.new_id() if args.new else store.auto_id()
        store.validate_id(args.session)
        designation = resolve_designation(root, args.designation)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    again = args.again
    if again:
        if args.prompt is not None or args.new:
            print(f"error: --{again} takes up the last turn; do not combine it with --prompt or --new", file=sys.stderr)
            return 2
        try:
            state = turn_state(store.load(args.session))
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if state is None:
            print(f"error: nothing to {again}: the last turn completed", file=sys.stderr)
            return 1
        args.prompt = state["text"]
    interactive = args.prompt is None and sys.stdin.isatty() and sys.stdout.isatty()
    try:
        try:
            provider, args.binding = resolve(transport, args.binding)
        except ProviderConfigError as exc:
            if not interactive:
                raise
            from .setup import configure
            reason = "" if str(exc).startswith("missing required environment") else str(exc)
            args.binding = configure(error=reason)
            if not args.binding:
                return 0
            provider, args.binding = resolve(transport, args.binding)
    except ProviderConfigError as exc:
        print(f"error: provider configuration: {exc} · run unimatrix providers", file=sys.stderr)
        return 2
    args.selected = provider.model if args.binding == "env" else args.binding
    if args.prompt is None:
        if sys.stdin.isatty():
            if not sys.stdout.isatty():
                print("error: use --prompt when redirecting output", file=sys.stderr)
                return 2
            from .gather import run_gather
            from .memory import resolve_memory_paths
            _, _, resolved_db = resolve_memory_paths(
                root,
                vault=Path(args.vault) if getattr(args, "vault", None) else None,
                db=Path(args.db) if getattr(args, "db", None) else None,
            )
            args.sensitive = provider.contains_key
            return run_gather(root, session_id=args.session, chat=args,
                              db_path=resolved_db)
        args.prompt = sys.stdin.read()
        if not args.prompt.strip():
            print("error: empty input; use --prompt or an interactive terminal", file=sys.stderr)
            return 2
    if provider.contains_key(args.prompt):
        print("error: remove the provider credential from the message", file=sys.stderr)
        return 2
    provider.session_header = _conversation_id(root, args.session)
    vault_path = Path(args.vault) if getattr(args, "vault", None) else None
    db_path = Path(args.db) if getattr(args, "db", None) else None
    recall_fn = None
    context_fn = None
    verify_context_fn = None
    registry = ToolRegistry()
    live = lambda: prompt_texts(store.load(args.session))  # noqa: E731
    if not args.no_recall:
        from .memory import SharedMemoryClient, register_collective_tools

        memory_client = SharedMemoryClient(root=root, vault=vault_path, db=db_path)
        register_collective_tools(registry, memory_client, bound_objective=args.objective, live=live)
        recall_fn = _brain_recall_fn(root, args.objective, vault=vault_path, db=db_path)
        context_fn = _brain_context_fn(root, args.objective, vault=vault_path, db=db_path)
        verify_context_fn = memory_client.verify_paths
    from .missions import QUEEN_DIRECTIVE, MissionHub, register_mission_tools
    hub = MissionHub(root, vault=vault_path, db=db_path)
    from .metering import RecordingProvider
    register_mission_tools(registry, hub, live=live, session_id=args.session)
    from .compaction import register_history_tool
    register_history_tool(registry, lambda: store.load(args.session))
    from .internet import register_internet_tools
    register_internet_tools(registry, hub.brain, hub.store, lambda: store.load(args.session))
    try:
        final = run_agent(
            store,
            args.session,
            args.prompt,
            RecordingProvider(provider, hub.brain, hub.store, args.binding,
                              notify=lambda text: print(f"notice: {text}", file=sys.stderr)),
            registry,
            designation=designation,
            max_steps=args.max_steps or chat_max_steps(),
            append_user=again not in ("retry", "resume"),
            keep_steps=again == "retry",
            log=lambda line: print(line, file=sys.stderr),
            recall_fn=recall_fn,
            context_fn=context_fn,
            verify_context_fn=verify_context_fn,
            budget=args.budget,
            objective=args.objective,
            system_prompt=QUEEN_DIRECTIVE,
        )
    except ProviderConfigError as exc:  # defensive; config already checked
        print(f"error: provider configuration: {exc}", file=sys.stderr)
        return 2
    except (ProviderError, AgentError, ValueError) as exc:
        if not isinstance(exc, (StepBudgetExhausted, ValueError)):
            record_turn_error(store, args.session, getattr(exc, "kind", "agent"), str(exc), provider)
        print(f"error: {exc}", file=sys.stderr)
        state = turn_state(store.load(args.session))
        if state:
            print(f"steps used: {state['steps_used']} of {state['max_steps'] or '?'} · take it up with: " + " or ".join(
                f"unimatrix chat --session {args.session} --{a}" for a in turn_actions(state)), file=sys.stderr)
        return 1
    finally:
        hub.shutdown()  # one-shot turn: checkpoint any mission still running here
    print(final)
    return 0


if __name__ == "__main__":
    sys.exit(main())
