"""Operation Unimatrix 03: local-first web UI server (`unimatrix web`).

Stdlib-only, loopback-only HTTP server. It is a thin presentation layer over
the exact backends the terminal harness already uses — no second memory
system, no second orchestration engine:

- memory/graph/missions via :class:`harness.memory.SharedMemoryClient`
  (the OP02 protocol-2.0 client over the shared ``brain`` engine);
- chat via ``run_agent`` + the collective tool registry (same wiring as
  ``harness.cli`` chat), streamed as NDJSON turn-lifecycle events;
- missions & drones via ``harness.missions.MissionHub`` over the one
  Collective mission store (index/swarms), approvals human-only;
- settings via ``harness.preferences`` (credentials are write-protected:
  they stay with the terminal ``unimatrix providers`` setup flow).

Security boundary: binds 127.0.0.1 only, requires a per-launch random token
header on every ``/api/*`` call, caps request bodies, serves no vault files
directly (JSON API only), and sends strict CSP headers. The static shell
(index/app.js/app.css) carries no state and holds no secrets.
"""

from __future__ import annotations

import hmac
import json
import os
import math
import queue
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator, Optional
from urllib.parse import parse_qs, unquote, urlparse

__all__ = ["ALIASES", "ApiError", "WebApp", "serve", "run_web"]

MAX_BODY = 1_048_576

ALIASES = {
    "/new": "start a fresh Queen chat channel",
    "/drones": "open Command Center (swarm & drones)",
    "/swarm": "open Command Center (swarm & drones)",
    "/command": "open Command Center (swarm & drones)",
    "/missions": "open Missions (shared objectives)",
    "/objectives": "open Missions (shared objectives)",
    "/memory <query>": "search Collective memory across the shared vault",
    "/assimilate": "open Collective memory note assimilation drawer",
    "/graph [path|project]": "open Unimatrix relationship circuit explorer",
    "/unimatrix": "open Unimatrix relationship circuit explorer",
    "/approvals": "open Approval gate queue",
    "/retry": "go on with an interrupted turn, using the steps it has left",
    "/resume": "continue an interrupted turn with new steps; without one, open the memory resume brief",
    "/restart": "send the last interrupted request again as a new turn",
    "/settings": "open Settings (models, roles & allocation)",
    "/providers": "open Settings (models, roles & allocation)",
    "/models": "open Settings (models, roles & allocation)",
    "/motion": "toggle reduced motion",
    "/help": "show command reference",
}

_ASSETS = Path(__file__).resolve().parent / "webui"
_CONTENT_TYPES = {".html": "text/html; charset=utf-8",
                  ".css": "text/css; charset=utf-8",
                  ".js": "text/javascript; charset=utf-8",
                  ".svg": "image/svg+xml"}
HEARTBEAT_SECONDS = 10.0   # a sign of life while a provider is silent
_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})
_SAFE_DOCTOR_KEYS = (
    "health", "notes", "chunks", "relationships", "conflicts",
    "incomplete_provenance", "unsourced_verified", "secret_notes",
    "by_project", "by_status", "protocol_version", "schema_version",
    "index_bytes",
)
_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48">'
    '<rect width="48" height="48" rx="8" fill="#070b0a"/>'
    '<path d="M24 6 40 15v18L24 42 8 33V15Z" fill="#0e2a1f" stroke="#4af2a1" stroke-width="2.5"/>'
    '<path d="M24 6v18m0 0L8 15m16 9 16-9M24 24v18" stroke="#4af2a1" stroke-width="2"/>'
    '<circle cx="24" cy="24" r="3" fill="#76ffbe"/>'
    '</svg>'
).encode("utf-8")


class ApiError(Exception):
    def __init__(self, status: int, message: str, extra: Optional[dict] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra or {}


def _turn_view(events) -> Optional[dict]:
    """What the browser needs to offer Retry, Resume and Restart."""
    from .agent import turn_actions, turn_state
    state = turn_state(events)
    return state and {**{k: state[k] for k in ("steps_used", "max_steps", "remaining", "usage", "reason",
                                               "completed_calls", "unknown")}, "actions": turn_actions(state)}


def _project_event(event: dict) -> dict:
    """Sanitized projection of one stored session event for the browser."""
    try:
        from .agent import _event_content
        text = _event_content(event)
    except Exception:
        text = str(event.get("content") or event.get("text") or "")
    if event.get("type") == "error" and not text:
        text = str(event.get("message") or "")
    out: dict[str, Any] = {"type": str(event.get("type") or "event"), "text": text}
    for key in ("name", "tool", "id", "tool_call_id", "summary"):
        if isinstance(event.get(key), str) and event[key]:
            out[key] = event[key]
    if isinstance(event.get("telemetry"), dict):
        out["telemetry"] = event["telemetry"]
    if isinstance(event.get("usage"), dict):
        out["usage"] = event["usage"]
    return out


class WebApp:
    """Backend facade: every method maps 1:1 to an existing harness API."""

    def __init__(self, root: Path, vault: Optional[Path] = None,
                 db: Optional[Path] = None, transport: Any = None):
        self.root = Path(root)
        self.vault = Path(vault) if vault else None
        self.db = Path(db) if db else None
        self.transport = transport
        self._cancel: dict[str, threading.Event] = {}
        self._cancel_lock = threading.Lock()
        self._hub = None
        self._hub_lock = threading.Lock()
        self._started = time.monotonic()

    # -- lazily-built backends (identical wiring to harness/cli.py) -------
    def memory_client(self):
        from .memory import SharedMemoryClient
        return SharedMemoryClient(root=self.root, vault=self.vault, db=self.db)

    def session_store(self):
        from .sessions import SessionStore
        return SessionStore(self.root)

    # -- status ------------------------------------------------------------
    def status(self) -> dict:
        client = self.memory_client()
        from .memory import resolve_memory_paths
        _, vault, db = resolve_memory_paths(self.root, vault=self.vault, db=self.db)
        if vault is None and (self.root / "vault").is_dir():
            vault = self.root / "vault"  # resolver leaves default unset
        if db is None:
            db = self.root / "index" / "brain.db"
        raw_version = client.version()
        safe_version = {
            "protocol_version": raw_version.get("protocol_version"),
            "schema_version": raw_version.get("schema_version"),
            "capabilities": raw_version.get("capabilities") or [],
        }
        info: dict[str, Any] = {
            "root_name": self.root.name,
            "vault_name": (vault.name if vault else None),
            "db_name": (db.name if db else None),
            "is_production_vault": bool(vault) and vault.resolve() ==
                                     (Path.home() / "collective" / "vault").resolve(),
            "version": safe_version,
        }
        try:
            hub = self.mission_hub()
            info["authority"] = hub.brain.authority_label()
        except Exception as exc:  # never fail status on it; say it cannot be verified
            info["authority"] = f"authorization state unknown ({type(exc).__name__})"
        try:
            doctor = client.doctor()
            if isinstance(doctor, dict):
                safe_doctor = {k: doctor[k] for k in _SAFE_DOCTOR_KEYS if k in doctor}
                for path_key in ("vault", "index"):
                    if isinstance(doctor.get(path_key), str):
                        safe_doctor[path_key] = Path(doctor[path_key]).name
                info["doctor"] = safe_doctor
            else:
                info["doctor"] = {}
            by_project = doctor.get("by_project") if isinstance(doctor, dict) else None
            if isinstance(by_project, dict):
                info["projects"] = sorted(
                    ({"name": k, "notes": int(v)} for k, v in by_project.items()),
                    key=lambda item: (-item["notes"], item["name"]),
                )
            else:
                info["projects"] = []
        except Exception as exc:  # doctor is diagnostic; never fail status on it
            info["doctor"] = {"error": type(exc).__name__}
            info["projects"] = []
        return info

    # -- sessions ----------------------------------------------------------
    def list_sessions(self) -> list:
        store = self.session_store()
        out = []
        for session_id in store.list_ids():
            try:
                events = store.load(session_id)
                preview = ""
                for ev in reversed(events):
                    if ev.get("type") == "user":
                        raw = str(ev.get("content") or ev.get("text") or "").strip()
                        if raw:
                            preview = raw.replace("\n", " ")[:72]
                            break
                session_file = store.path_for(session_id) if hasattr(store, "path_for") else None
                updated_ms = (
                    int(session_file.stat().st_mtime * 1000)
                    if session_file and session_file.exists() else 0
                )
                out.append({
                    "id": session_id,
                    "events": len(events),
                    "preview": preview,
                    "updated_at_ms": updated_ms,
                })
            except Exception:
                continue
        out.sort(key=lambda s: (-s["updated_at_ms"], s["id"]))
        return out

    def create_session(self, requested: Optional[str]) -> dict:
        store = self.session_store()
        if requested:
            try:
                session_id = store.validate_id(str(requested))
            except ValueError as exc:
                raise ApiError(400, f"invalid session id: {exc}") from None
        else:
            session_id = store.new_id()
        return {"id": session_id}

    def load_session(self, session_id: str) -> dict:
        store = self.session_store()
        try:
            valid_id = store.validate_id(session_id)
        except ValueError as exc:
            raise ApiError(400, f"invalid session id: {exc}") from None
        stored = store.load(valid_id)
        busy = valid_id in self._cancel
        return {"id": valid_id, "turn": None if busy else _turn_view(stored),
                "events": [_project_event(e) for e in stored if e.get("type") not in ("step", "not_executed")]}

    # -- chat --------------------------------------------------------------
    def _provider_for(self, binding: Optional[str]):
        from .preferences import resolve
        from .provider import ProviderConfigError
        try:
            return resolve(self.transport, binding or None)
        except ProviderConfigError as exc:
            raise ApiError(400, f"provider configuration: {exc} · "
                                 "run `unimatrix providers` in a terminal") from None

    def cancel_chat(self, session_id: str) -> dict:
        with self._cancel_lock:
            event = self._cancel.get(session_id)
        if event is not None:
            event.set()
            return {"cancelled": True, "id": session_id}
        return {"cancelled": False, "id": session_id}

    def _reserve_chat_slot(self, session_id: str) -> threading.Event:
        cancel = threading.Event()
        with self._cancel_lock:
            if session_id in self._cancel:
                raise ApiError(409, f"session {session_id!r} already has a turn in flight")
            self._cancel[session_id] = cancel
        return cancel

    def chat_turn(self, session_id: str, text: str,
                  binding: Optional[str],
                  *,
                  resolved: Optional[tuple[Any, str]] = None,
                  cancel: Optional[threading.Event] = None,
                  again: Optional[str] = None,
                  max_steps: Optional[int] = None) -> Iterator[dict]:
        """Yield NDJSON-able lifecycle events for one Queen turn.

        ``again`` takes up the session's open turn: ``retry`` (the steps it
        has left), ``resume`` (a fresh grant) or ``restart`` (the same
        request as a new turn)."""
        from .agent import (AgentError, StepBudgetExhausted, prompt_texts, record_turn_error, run_agent,
                            turn_state)
        from .preferences import chat_max_steps
        from .provider import ProviderError
        from .tools import ToolRegistry
        from .memory import register_collective_tools
        from .cli import _brain_context_fn, _brain_recall_fn, _conversation_id

        store = self.session_store()

        def refused(message: str, **extra) -> dict:
            if cancel is not None:
                with self._cancel_lock:
                    if self._cancel.get(session_id) is cancel:
                        self._cancel.pop(session_id, None)
            return {"type": "error", "message": message, **extra}

        try:
            session_id = store.validate_id(session_id)
        except ValueError as exc:
            yield refused(f"invalid session id: {exc}")
            return
        if again:
            try:
                state = turn_state(store.load(session_id))
            except Exception:
                state = None
            if state is None or (again == "retry" and text.strip() and text != state["text"]):
                yield refused(f"nothing to {again}: the last turn completed or the message differs",
                              kind="no_retry" if again == "retry" else "nothing_to_continue", retryable_manual=False)
                return
            text = state["text"]
        if not text.strip():
            yield refused("empty message")
            return
        try:
            provider, selected = resolved if resolved is not None else self._provider_for(binding)
        except ApiError as exc:
            yield refused(exc.message)
            return
        if provider.contains_key(text):
            yield refused("remove the provider credential from the message")
            return
        if cancel is None:
            try:
                cancel = self._reserve_chat_slot(session_id)
            except ApiError as exc:
                yield {"type": "error", "message": exc.message}
                return
        provider.cancel_event = cancel
        provider.received = 0
        effective_steps = max_steps if max_steps is not None else chat_max_steps()

        provider.session_header = _conversation_id(self.root, session_id)
        registry = ToolRegistry()
        live = lambda: prompt_texts(store.load(session_id))  # noqa: E731
        register_collective_tools(registry, self.memory_client(), live=live)
        from .compaction import register_history_tool
        from .missions import QUEEN_DIRECTIVE, register_mission_tools
        from .internet import register_internet_tools
        from .metering import RecordingProvider
        hub = self.mission_hub()
        register_mission_tools(registry, hub, live=live, session_id=session_id, cancel=cancel)
        register_history_tool(registry, lambda: store.load(session_id))
        register_internet_tools(registry, hub.brain, hub.store, lambda: store.load(session_id))
        recall_fn = _brain_recall_fn(self.root, None, vault=self.vault, db=self.db)
        context_fn = _brain_context_fn(self.root, None, vault=self.vault, db=self.db)
        lines: "queue.Queue[Optional[str]]" = queue.Queue()
        recorded = RecordingProvider(provider, hub.brain, hub.store, selected,
                                     notify=lambda text: lines.put(json.dumps({"type": "notice-marker", "text": text})))

        def worker() -> None:
            try:
                final = run_agent(
                    store, session_id, text, recorded, registry,
                    log=lambda line: lines.put(str(line)),
                    recall_fn=recall_fn, context_fn=context_fn,
                    verify_context_fn=self.memory_client().verify_paths,
                    cancel_event=cancel,
                    append_user=again not in ("retry", "resume"),
                    keep_steps=again == "retry",
                    max_steps=effective_steps,
                    on_progress=lambda p: lines.put(json.dumps(
                        {"type": "progress-marker", **p})),
                    system_prompt=QUEEN_DIRECTIVE,
                )
                lines.put(json.dumps({"type": "done-marker", "final": final}))
            except ProviderError as exc:
                kind = getattr(exc, "kind", "transport") or "transport"
                record_turn_error(store, session_id, kind, str(exc), provider)
                lines.put(json.dumps({"type": "error-marker",
                                      "message": str(exc), "kind": kind}))
            except StepBudgetExhausted as exc:
                # Continuable, not an error: completed work is durable
                # in the session; no error event is recorded.
                lines.put(json.dumps({"type": "budget-marker",
                                      "steps_used": exc.steps_used,
                                      "max_steps": exc.max_steps,
                                      "message": str(exc)}))
            except AgentError as exc:
                kind = "cancelled" if "cancel" in str(exc).lower() else "agent"
                record_turn_error(store, session_id, kind, str(exc), provider)
                lines.put(json.dumps({"type": "error-marker",
                                      "message": str(exc), "kind": kind}))
            except ValueError as exc:
                lines.put(json.dumps({"type": "error-marker", "message": str(exc)}))
            except Exception as exc:  # never leak a traceback-shaped secret
                lines.put(json.dumps({"type": "error-marker",
                                      "message": f"{type(exc).__name__}: {exc}"}))
            finally:
                with self._cancel_lock:
                    if self._cancel.get(session_id) is cancel:
                        self._cancel.pop(session_id, None)
                lines.put(None)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        try:
            seen = store.count(session_id)
        except Exception:
            seen = 0

        def _drain_stored_events():
            nonlocal seen
            try:
                stored = store.load(session_id)
            except Exception:
                return []
            fresh = stored[seen:]
            seen = len(stored)
            out = []
            for raw in fresh:
                event = _project_event(raw)
                if event["type"] in ("tool_result", "tool_error"):
                    out.append({"type": "event", "event": event})
            return out

        def _turn() -> dict:
            try:
                return {"turn": _turn_view(store.load(session_id))}
            except Exception:
                return {"turn": None}

        last_step, step_max = 0, effective_steps
        quiet = beat = time.monotonic()
        try:
            yield {"type": "started", "session_id": session_id, "model": selected}
            while True:
                try:
                    item = lines.get(timeout=0.25)
                except queue.Empty:
                    if not thread.is_alive():
                        break
                    for ev in _drain_stored_events():
                        yield ev
                    now = time.monotonic()
                    if now - beat >= HEARTBEAT_SECONDS:
                        beat = now
                        got = getattr(provider, "received", 0)
                        yield {"type": "waiting", "seconds": int(now - quiet), "received": got}
                    continue
                quiet = beat = time.monotonic()
                if item is None:
                    break
                try:
                    parsed = json.loads(item)
                except (TypeError, ValueError):
                    yield {"type": "status", "text": str(item)}
                    continue
                if parsed.get("type") == "progress-marker":
                    last_step = int(parsed.get("step") or 0)
                    step_max = int(parsed.get("max_steps") or effective_steps)
                    yield {"type": "progress", "step": last_step,
                           "max_steps": step_max,
                           "phase": parsed.get("phase"),
                           "remaining": max(0, step_max - last_step)}
                elif parsed.get("type") == "notice-marker":
                    yield {"type": "notice", "text": parsed["text"]}
                elif parsed.get("type") == "budget-marker":
                    for ev in _drain_stored_events():
                        yield ev
                    yield {"type": "budget", **_turn(),
                           "steps_used": int(parsed.get("steps_used") or 0),
                           "max_steps": int(parsed.get("max_steps")
                                            or effective_steps),
                           "continuable": True,
                           "message": parsed.get("message")
                           or "step budget exhausted; turn continuable"}
                elif parsed.get("type") == "done-marker":
                    for ev in _drain_stored_events():
                        yield ev
                    yield {"type": "done", "session_id": session_id,
                           "final": parsed.get("final") or "",
                           "steps_used": last_step,
                           "max_steps": step_max,
                           "usage": store.latest_usage(session_id),
                           "telemetry": store.latest_telemetry(session_id)}
                elif parsed.get("type") == "error-marker":
                    for ev in _drain_stored_events():
                        yield ev
                    err_kind = parsed.get("kind") or "transport"
                    yield {"type": "error", **_turn(),
                           "message": parsed.get("message") or "turn failed",
                           "kind": err_kind,
                           "timeout_seconds": (
                               provider.timeout if err_kind == "timeout" else None),
                           "retryable_manual": err_kind in (
                               "timeout", "connect", "cancelled")}
                else:
                    yield {"type": "status", "text": str(item)}
        finally:
            if thread.is_alive():
                cancel.set()
            thread.join(timeout=5)
            if not thread.is_alive():
                with self._cancel_lock:
                    if self._cancel.get(session_id) is cancel:
                        self._cancel.pop(session_id, None)

    # -- missions & drones (the ONE Collective mission store) ---------------
    def mission_hub(self):
        with self._hub_lock:
            if self._hub is None:
                from .missions import MissionHub
                self._hub = MissionHub(self.root, vault=self.vault, db=self.db)
            return self._hub

    def fleet(self) -> dict:
        hub = self.mission_hub()
        st = hub.settings()
        return {"missions": hub.list(), "live_drones": hub.live_drones(),
                "settings": {k: st.get(k) for k in ("autonomy", "maxConcurrency", "maxDispatches",
                                                    "maxFailures", "maxWaves", "reserveReview",
                                                    "taskRetries", "maxCostUsd", "maxTokens",
                                                    "droneExecutor", "droneTimeoutSeconds")},
                "store": hub.store.name, "stamp": hub.store_stamp()}

    def mission(self, sid: str) -> dict:
        view = self.mission_hub().get(sid)
        if view is None:
            raise ApiError(404, f"unknown mission {sid!r}")
        return view

    # -- human-only acts under enforced authorization ----------------------
    def _authorize(self, fields: dict, body: Any) -> Optional[dict]:
        """Level 0: None, the act goes ahead as before (this UI's token is the
        human check). Enforced: the daemon decides `fields` with the one-time
        code in body["code"]; without one, 428 with the daemon's own
        description of what would be approved, so the page can ask for it.
        The code decides only the request the page showed (body["request"],
        its id): if filing `fields` again now gives another request (the
        store changed in between), nothing is decided and the new one comes
        back with 428 to be read. A code without the id shown is refused."""
        brain = self.mission_hub().brain
        if not brain.authority_enforced():
            return None
        code = body.get("code") if isinstance(body, dict) else None
        shown = body.get("request") if isinstance(body, dict) else None
        if code and not (isinstance(shown, str) and shown):
            code = None   # a code without the request it was typed for decides nothing: show the request
        rc, out = brain.authority_human_act(fields, code=str(code) if code else None, shown=shown if code else None)
        for req in (out.get("request"),):   # what the page shows: escaped, whatever the daemon sent
            if isinstance(req, dict) and isinstance(req.get("description"), str):
                req["description"] = brain.terminal_safe(req["description"])[0]
        if isinstance(out.get("reason"), str):
            out["reason"] = brain.terminal_safe(out["reason"])[0]
        if rc == 4:
            raise ApiError(428, out["reason"], {"needsCode": True, "request": out["request"],
                                                "changed": bool(out.get("changed"))})
        if rc:
            raise ApiError(403, out.get("reason") or "refused", {"request": out.get("request")})
        return out

    @staticmethod
    def _approved(result: Any, auth: Optional[dict]) -> Any:
        """The answer to an act a person approved carries what the daemon
        says was approved (its words), for the page to show."""
        if auth and isinstance(result, dict):
            result = {**result, "authorized": auth.get("approved")}
        return result

    def mission_deploy(self, body: dict) -> dict:
        goal = str(body.get("goal") or "").strip()
        if not goal:
            raise ApiError(400, "mission goal required")
        hub = self.mission_hub()
        auth = None
        if hub.brain.authority_enforced():
            ws = hub.brain._workspace(str(hub.workspace))
            stopped = hub.brain._stopped_missions(hub.store, ws)
            if stopped or hub.brain.authority_held(ws):
                auth = self._authorize({"kind": "deploy-over-stop", "workspace": ws,
                                        "summary": f"deploy {goal[:200]!r} over {', '.join(stopped) or 'a stop'}"}, body)
                ok, why = hub.brain.authority_consume("deploy-over-stop", workspace=ws)
                if not ok:
                    raise ApiError(403, why or "refused")
        waves = body.get("waves")
        if waves is not None and not isinstance(waves, list):
            raise ApiError(400, "waves must be a list")
        def _num(key, kind):
            v = body.get(key)
            if v is None or v == "":
                return None
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
                raise ApiError(400, f"{key} must be a finite, non-negative number")
            return kind(v)
        code, out = self.mission_hub().deploy(
            goal, waves, budget=_num("budget", int), concurrency=_num("concurrency", int),
            max_cost_usd=_num("max_cost_usd", float), origin="unimatrix-web")
        if code != 0:
            raise ApiError(400, out.get("reason") or "deploy refused")
        start = body.get("start", True)
        if isinstance(start, str):
            start = start.strip().lower() not in ("", "0", "false", "no", "off")
        if start is True or (not isinstance(start, bool) and bool(start)):
            self.mission_hub().start(out["id"])
        return self._approved(out, auth)

    def _mission_action(self, code_out) -> dict:
        code, out = code_out
        if code == 2:
            raise ApiError(404, out.get("reason") or "not found")
        if code != 0:
            raise ApiError(409, out.get("reason") or "refused")
        return out

    def mission_start(self, sid: str) -> dict:
        self.mission(sid)
        return self.mission_hub().start(sid)

    def mission_stop(self, sid: str, body: dict) -> dict:
        return self._mission_action(self.mission_hub().stop(sid, str(body.get("reason") or "stopped from the web UI")[:200]))

    def mission_resume(self, sid: str, body: dict) -> dict:
        hub = self.mission_hub()
        sw = hub.brain._load_swarm(hub.store, sid)
        auth = None
        if sw is not None:
            auth = self._authorize({"kind": "resume", "mission": sid,
                                    "workspace": hub.brain._workspace(sw.get("cwd") or "/"),
                                    "summary": "resume" + (" and reset the failure count (circuit breaker), so failed "
                                                           "tasks run again" if body.get("reset_failures") else "")},
                                   body)
        return self._approved(self._mission_action(hub.resume(sid, bool(body.get("reset_failures")))), auth)

    def mission_approve(self, sid: str, task_id: str, body: Optional[dict] = None) -> dict:
        # Human act: reachable only through this token-protected loopback UI;
        # under enforced authorization, decided by the daemon with the code.
        hub = self.mission_hub()
        sw = hub.brain._load_swarm(hub.store, sid)
        fields = hub.brain.authority_task_fields(sw, task_id) if sw else None
        auth = None
        if fields:
            auth = self._authorize(fields, body or {})
        return self._approved(self._mission_action(hub.approve(sid, task_id, actor="web-ui")), auth)

    def mission_reject(self, sid: str, task_id: str, body: dict) -> dict:
        return self._mission_action(self.mission_hub().reject(
            sid, task_id, str(body.get("reason") or "")[:200], actor="web-ui"))

    def mission_cancel(self, sid: str, task_id: str) -> dict:
        code, out = self.mission_hub().cancel(sid, task_id)
        if code == 2:
            raise ApiError(404, out.get("reason") or "not found")
        return out

    def mission_watch(self, seq: int, stamp: float) -> dict:
        return self.mission_hub().wait_changes(seq, stamp, timeout=20.0)

    def approvals(self) -> list:
        out = []
        for m in self.mission_hub().list():
            for a in m.get("approvals") or []:
                out.append({"mission": m.get("id"), "goal": m.get("goal"), **a})
        return out

    def telemetry(self) -> dict:
        """Measured, never simulated: this process's resources plus the
        provider-reported usage recorded in sessions and missions."""
        import resource
        usage = resource.getrusage(resource.RUSAGE_SELF)
        rss_kb = None
        try:
            for line in Path("/proc/self/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    rss_kb = int(line.split()[1])
        except (OSError, ValueError, IndexError):
            rss_kb = None
        missions = self.mission_hub().list()
        # "reported" counts drone results whose provider reported usage; a
        # zero total with reported == 0 means "unknown", never "free".
        totals = {"promptTokens": 0, "completionTokens": 0, "costUsd": 0.0, "estimatedCostUsd": 0.0,
                  "subscriptionTokens": 0, "unknownCostTokens": 0, "unreported": 0,
                  "costKnown": True, "reported": 0}
        for m in missions:
            u = m.get("usage") or {}
            totals["promptTokens"] += int(u.get("promptTokens") or 0)
            totals["completionTokens"] += int(u.get("completionTokens") or 0)
            totals["costUsd"] += float(u.get("costUsd") or 0.0)
            totals["estimatedCostUsd"] += float(u.get("estimatedCostUsd") or 0.0)
            totals["subscriptionTokens"] += int(u.get("subscriptionTokens") or 0)
            totals["unknownCostTokens"] += int(u.get("unknownCostTokens") or 0)
            totals["unreported"] += int(u.get("unreported") or 0)
            totals["costKnown"] = (totals["costKnown"] and u.get("costKnown", True)
                                  and not int(u.get("unknownCostTokens") or 0)
                                  and not int(u.get("unreported") or 0))
            totals["reported"] += int(u.get("reported") or 0)
        return {"process": {"rss_mb": round(rss_kb / 1024, 1) if rss_kb else None,
                            "max_rss_mb": round(usage.ru_maxrss / 1024, 1),
                            "cpu_user_s": round(usage.ru_utime, 3), "cpu_sys_s": round(usage.ru_stime, 3),
                            "threads": threading.active_count(),
                            "uptime_s": round(time.monotonic() - self._started, 1)},
                "drones_live": len(self.mission_hub().live_drones()),
                "missions": len(missions), "mission_usage": totals,
                # Every interface's settled drones, today (UTC), from the shared ledger.
                "global_usage": self.mission_hub().global_usage(),
                "global_limits": {**self.budget_limits(),
                                  "allowUnmeteredDrones": self.mission_hub().settings().get("allowUnmeteredDrones")}}

    def budget_limits(self) -> dict:
        hub = self.mission_hub()
        return hub.brain.budget_limits(hub.store)

    def set_budget_limits(self, body: dict) -> dict:
        """The operator's daily budgets, in the file OMP and the terminal read too."""
        hub = self.mission_hub()
        body = dict(body) if isinstance(body, dict) else body
        code = body.pop("code", None) if isinstance(body, dict) else None
        shown = body.pop("request", None) if isinstance(body, dict) else None
        if isinstance(body, dict) and hub.brain.authority_enforced():
            known = {k: v for k, v in body.items() if k in hub.brain.budget_limits(hub.store)}
            lower, raise_ = hub.brain._authority_limit_changes(hub.store, known)
            if raise_:
                self._authorize({"kind": "limits-raise", "params": {"limits": raise_}}, {"code": code, "request": shown})
            if lower:
                try:
                    r = hub.brain.authority_call("limits-lower", limits=lower)
                except hub.brain.AuthorityUnavailable as exc:
                    raise ApiError(403, str(exc)) from None
                if not r.get("ok"):
                    raise ApiError(403, r.get("reason") or "refused")
        rc, out = hub.brain.budget_limits_set(hub.store, body)
        if rc:
            raise ApiError(400, out["reason"])
        return out["limits"]

    # -- missions (objectives) ---------------------------------------------
    def _run_cli_json(self, argv: list) -> Any:
        rc, out, err = self.memory_client()._run_cli(argv)
        if rc != 0:
            raise ApiError(400, (err or out or "engine error").strip()[:500])
        try:
            return json.loads(out)
        except (TypeError, ValueError):
            return out

    def objectives(self) -> Any:
        data = self._run_cli_json(["list", "--type", "objective", "--json"])
        if isinstance(data, dict):
            for key in ("notes", "items", "results", "data", "objectives"):
                if isinstance(data.get(key), list):
                    return data[key]
            return data
        return data

    def create_objective(self, body: dict) -> Any:
        title = str(body.get("title") or "").strip()
        if not title:
            raise ApiError(400, "mission title required")
        body_text = str(body.get("body") or "").strip() or title
        argv = [
            "remember",
            f"--title={title}",
            "--type=objective",
            f"--body={body_text}",
            f"--done-when={str(body.get('done_when') or '')}",
            f"--next={str(body.get('next') or '')}",
            "--source=web-ui",
        ]
        project = body.get("project")
        if project:
            argv.append(f"--project={str(project)}")
        rc, out, err = self.memory_client()._run_cli(argv)
        if rc != 0:
            raise ApiError(400, (err or out or "engine refused the note").strip()[:800])
        return {"ok": True, "output": out.strip()[:2000]}

    def objective_checkpoint(self, body: dict) -> dict:
        objective = str(body.get("objective") or "")
        summary = str(body.get("summary") or "")
        if not objective or not summary:
            raise ApiError(400, "objective and summary required")
        project = body.get("project") or self._project_for_path(objective)
        rc, out, err = self.memory_client().checkpoint(
            objective, summary, source="web-ui", project=project)
        return {"rc": rc, "output": (out or err or "").strip()[:2000]}

    def _project_for_path(self, objective: str) -> Optional[str]:
        """Project slug owning a vault-relative objective path, if any.

        The engine scopes checkpoints to one project (or shared); without
        this the checkpoint would be scoped to an inferred project and an
        objective filed under projects/<slug>/ would always be refused.
        """
        from .memory import resolve_memory_paths
        _, eff_vault, _ = resolve_memory_paths(
            self.root, vault=self.vault, db=self.db)
        path = Path(objective)
        if path.is_absolute() and eff_vault is not None:
            try:
                path = path.relative_to(Path(eff_vault))
            except ValueError:
                return None
        parts = path.parts
        if len(parts) >= 3 and parts[0] == "projects":
            return parts[1]
        return None

    # -- memory --------------------------------------------------------------
    def memory_search(self, query: str, project: Optional[str]) -> Any:
        eff_project = (project or "").strip() or "all"
        rc, out, err = self.memory_client().search(
            query, budget=1800, brief=False, expand=True, as_json=True,
            project=eff_project)
        if rc != 0:
            raise ApiError(400, (err or "search failed").strip()[:500])
        try:
            return json.loads(out)
        except (TypeError, ValueError):
            return {"text": out}

    def memory_list(self, project: Optional[str] = None,
                    typ: Optional[str] = None,
                    status: Optional[str] = None) -> Any:
        argv = ["list", "--json"]
        if project:
            argv.append(f"--project={project}")
        if typ:
            argv.append(f"--type={typ}")
        if status:
            argv.append(f"--status={status}")
        data = self._run_cli_json(argv)
        if isinstance(data, dict) and isinstance(data.get("notes"), list):
            return {"notes": data["notes"]}
        return {"notes": data if isinstance(data, list) else []}

    def memory_resume(self, project: Optional[str] = None,
                      budget: int = 1200) -> dict:
        try:
            clamped = max(200, min(3000, int(budget)))
        except (TypeError, ValueError):
            raise ApiError(400, "invalid budget; expected integer") from None
        text = self.memory_client().resume(
            budget=clamped,
            project=(project or None),
            source="harness",
            record=False,
        )
        return {"project": project or "all", "text": (text or "").strip()}

    def memory_note(self, path: str) -> dict:
        if not path:
            raise ApiError(400, "path required")
        rc, out, err = self.memory_client()._run_cli(["show", "--", path])
        if rc != 0:
            raise ApiError(404, (err or out or "note not found").strip()[:500])
        return {"path": path, "text": out}

    def memory_capture(self, body: dict) -> dict:
        title = str(body.get("title") or "").strip()
        text = str(body.get("body") or "")
        if not title or not text:
            raise ApiError(400, "title and body required")
        rc, out, err = self.memory_client().capture(
            title, text, source=str(body.get("source") or "web-ui"),
            typ=str(body.get("type") or "discovery"),
            project=body.get("project") or None)
        return {"rc": rc, "output": (out or err or "").strip()[:2000]}

    def memory_triage(self, body: dict) -> dict:
        """Assimilation preview: the engine's selective-capture verdict
        (save-new / update-existing / review-conflict / skip-duplicate)
        before anything is written."""
        title = str(body.get("title") or "").strip()
        text = str(body.get("body") or "")
        if not title or not text:
            raise ApiError(400, "title and body required")
        argv = ["triage", f"--title={title}", f"--body={text}"]
        if body.get("project"):
            argv.append(f"--project={str(body['project'])}")
        rc, out, err = self.memory_client()._run_cli(argv)
        if rc != 0:
            raise ApiError(400, (err or out or "engine refused").strip()[:800])
        try:
            return {"verdict": json.loads(out)}
        except (TypeError, ValueError):
            return {"verdict": None, "output": (out or "").strip()[:2000]}

    # -- graph ---------------------------------------------------------------
    def graph_explore(self, params: dict) -> Any:
        action = str(params.get("action") or "status")
        client = self.memory_client()
        # Mirror SharedMemoryClient.explore's argument building, adding --json.
        valid = {"status", "neighbors", "deps", "impact", "path", "trace", "gaps", "hubs"}
        if action not in valid:
            raise ApiError(400, f"invalid action; use {', '.join(sorted(valid))}")
        path = str(params.get("path") or "")
        target = str(params.get("target") or "")
        project = params.get("project") or None
        args = ["unimatrix", action]
        if action == "status":
            args.extend(["--project", project] if project else ["--current-project"])
        elif action in ("neighbors", "deps", "impact"):
            if not path:
                raise ApiError(400, f"{action} requires path")
            args.extend([path, "--refresh"])
            if params.get("depth"):
                try:
                    depth_val = max(1, min(3, int(params["depth"])))
                except (TypeError, ValueError):
                    raise ApiError(400, "invalid depth; expected 1..3") from None
                args.extend(["--depth", str(depth_val)])
            if params.get("discover") and action == "neighbors":
                args.append("--discover")
            if project:
                args.extend(["--project", project])
        elif action == "path":
            if not path or not target:
                raise ApiError(400, "path requires both path and target")
            args.extend([path, target, "--refresh"])
            if project:
                args.extend(["--project", project])
        elif action == "trace":
            trace_target = path or target
            if not trace_target:
                raise ApiError(400, "trace requires path")
            args.extend([trace_target, "--refresh"])
            if project:
                args.extend(["--project", project])
        else:
            args.append("--refresh")
            if project:
                args.extend(["--project", project])
        args.append("--json")
        rc, out, err = client._run_cli(args)
        if rc != 0:
            raise ApiError(400, (err or out or "explore failed").strip()[:800])
        try:
            return json.loads(out)
        except (TypeError, ValueError):
            return {"text": out}

    # -- settings --------------------------------------------------------------
    def settings(self) -> dict:
        from . import preferences
        from .provider import ProviderConfigError, resolve_timeout
        try:
            limits = preferences.timeouts()
        except ProviderConfigError:
            limits = None
        try:
            timeout_seconds = (limits["default"] if limits and os.environ.get("UNIMATRIX_PROVIDER_TIMEOUT") is None
                               else resolve_timeout(None))
        except ProviderConfigError:
            timeout_seconds = None
        try:
            data = preferences.load()
            error = None
        except ProviderConfigError as exc:
            data, error = {"active": None, "profiles": {}, "roles": {}}, str(exc)
        profiles = {}
        for name, item in (data.get("profiles") or {}).items():
            auth = item.get("auth")
            profiles[name] = {
                "url": item.get("url"), "model": item.get("model"),
                "models": item.get("models") or [],
                "auth": ({"kind": "keyring", "ref": auth} if type(auth) is int
                         else {"kind": "saved", "set": isinstance(auth, str)}),
            }
        env_present = any(os.getenv(k) for k in
                          ("UNIMATRIX_MODEL", "UNIMATRIX_BASE_URL",
                           "UNIMATRIX_API_KEY", "OPENCODE_API_KEY"))
        model = None
        if env_present:
            try:
                provider, _ = self._provider_for("env")
                model = provider.model
            except ApiError:
                model = None
        return {"active": data.get("active"), "profiles": profiles,
                "roles": data.get("roles") or {}, "error": error,
                "env_configured": env_present, "env_model": model,
                "provider_timeout_seconds": timeout_seconds, "timeouts": limits, "internet": self._internet(),
                "claude": self._claude(),
                "timeouts_env": os.environ.get("UNIMATRIX_PROVIDER_TIMEOUT") is not None,
                "chat_max_steps": data.get(
                    "chat_max_steps", preferences.CHAT_MAX_STEPS_DEFAULT)}

    def _internet(self) -> dict:
        st = self.mission_hub().settings()
        return {k: st[k] for k in ("internetAccess", "searxngUrl")}

    def _claude(self) -> dict:
        st = self.mission_hub().settings()
        return {k: st[k] for k in ("claudeMode", "claudeSession")}

    def _authorize_features(self, body: dict) -> None:
        """Enforced: switching Claude mode or internet access on (or Claude
        to another conversation) needs the code; switching off is recorded
        at the daemon without one."""
        brain = self.mission_hub().brain
        if not brain.authority_enforced():
            return
        try:
            feats = (brain.authority_status() or {}).get("features") or {}
        except brain.AuthorityUnavailable as exc:
            raise ApiError(403, str(exc)) from None
        claude, net = body.get("claude") or {}, body.get("internet") or {}
        if "claudeMode" in claude:
            want, sess = claude.get("claudeMode") is True, claude.get("claudeSession")
            have = feats.get("claude") or {}
            if want and not (have.get("on") and have.get("session") in (None, sess)):
                self._authorize({"kind": "claude-on", "params": {"session": sess}}, body)
            elif not want and have.get("on"):
                self._feature_off(brain, "claude")
        if "internetAccess" in net:
            if net.get("internetAccess") is True and not (feats.get("internet") or {}).get("on"):
                self._authorize({"kind": "internet-on"}, body)
            elif net.get("internetAccess") is False and (feats.get("internet") or {}).get("on"):
                self._feature_off(brain, "internet")

    @staticmethod
    def _feature_off(brain, feature: str) -> None:
        try:
            brain.authority_call("feature-off", feature=feature)
        except brain.AuthorityUnavailable:
            pass  # off in the file anyway; while unverifiable both are treated as off

    def save_settings(self, body: dict) -> dict:
        from . import preferences
        from .provider import ProviderConfigError
        if ("active" not in body or "profiles" not in body or "roles" not in body
                or not isinstance(body.get("profiles"), dict)
                or not isinstance(body.get("roles"), dict)
                or (body.get("active") is not None and not isinstance(body.get("active"), str))):
            raise ApiError(400, "expected {active: str|null, profiles: {...}, roles: {...}}")
        try:
            previous = preferences.load()
        except ProviderConfigError:
            previous = {"active": None, "profiles": {}, "roles": {}}
        profiles = {}
        for name, item in body["profiles"].items():
            if not isinstance(item, dict):
                raise ApiError(400, f"profile {name!r} must be an object")
            old_auth = (previous.get("profiles") or {}).get(name, {}).get("auth")
            if old_auth is None or (isinstance(old_auth, str) and not old_auth.strip()):
                raise ApiError(400, f"profile {name!r} has no stored credential; "
                                    "add it with `unimatrix providers` (terminal)")
            raw_models = item.get("models")
            if raw_models is not None and not isinstance(raw_models, list):
                raise ApiError(400, f"profile {name!r} models must be a list")
            profiles[str(name)] = {"url": str(item.get("url") or ""),
                                   "auth": old_auth,
                                   "model": str(item.get("model") or ""),
                                   "models": [str(m) for m in (raw_models or [])]}
        if "chat_max_steps" in body:
            steps_value = body["chat_max_steps"]
            if (type(steps_value) is not int
                    or not preferences.CHAT_MAX_STEPS_MIN <= steps_value
                    <= preferences.CHAT_MAX_STEPS_MAX):
                raise ApiError(400, "chat_max_steps must be an integer "
                                    f"in {preferences.CHAT_MAX_STEPS_MIN}"
                                    f"..{preferences.CHAT_MAX_STEPS_MAX}")
        else:
            steps_value = previous.get(
                "chat_max_steps", preferences.CHAT_MAX_STEPS_DEFAULT)
        data = {"active": body.get("active"), "profiles": profiles,
                "roles": {str(k): str(v) for k, v in body["roles"].items()},
                "chat_max_steps": steps_value}
        if "timeouts" in previous:
            data["timeouts"] = previous["timeouts"]
        if not all(isinstance(body.get(k, {}), dict) for k in ("timeouts", "internet", "claude")):
            raise ApiError(400, "timeouts, internet and claude must be objects")
        self._authorize_features(body)
        try:
            data = preferences.with_timeouts(data, body.get("timeouts", {}))
            preferences.save(data, previous)
            if body.get("internet") or body.get("claude"):  # the other file: all change, or nothing
                hub = self.mission_hub()
                before = self._internet()
                try:
                    code, out = hub.brain.internet_set(hub.store, body["internet"]) if body.get("internet") else (0, {})
                    if not code and body.get("claude"):
                        code, out = hub.brain.claude_set(hub.store, body["claude"].get("claudeMode"),
                                                         body["claude"].get("claudeSession"))
                        if code and body.get("internet"):
                            hub.brain.internet_set(hub.store, before)
                    if code:
                        raise ApiError(400, out["reason"])
                except Exception:
                    preferences.save(previous, data)
                    raise
        except ProviderConfigError as exc:
            raise ApiError(400, str(exc)) from None
        return self.settings()


def _make_handler(app: WebApp, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "UnimatrixWeb/03"
        timeout = 30

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        def _send(self, status: int, body: bytes, content_type: str,
                  extra: Optional[dict] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, obj: Any) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")

        def _valid_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if not host:
                return False
            if host.startswith("[::1]"):
                rest = host[5:]
                return "[::1]" in _ALLOWED_HOSTS and (
                    rest == "" or (rest.startswith(":") and rest[1:].isdigit())
                )
            name, _, port = host.partition(":")
            if name not in _ALLOWED_HOSTS:
                return False
            return not port or port.isdigit()

        def _authorized(self) -> bool:
            given = self.headers.get("X-Unimatrix-Token") or ""
            return hmac.compare_digest(given.encode("utf-8"), token.encode("utf-8"))

        def _body(self) -> dict:
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len) if raw_len is not None else 0
            except ValueError:
                raise ApiError(400, "invalid Content-Length header") from None
            if length < 0:
                raise ApiError(400, "invalid Content-Length header")
            if length > MAX_BODY:
                raise ApiError(413, "request body too large")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode())
            except (TypeError, ValueError):
                raise ApiError(400, "invalid JSON body") from None
            if not isinstance(data, dict):
                raise ApiError(400, "JSON object body required")
            return data

        def _asset(self, name: str) -> None:
            path = (_ASSETS / name).resolve()
            if path.parent != _ASSETS.resolve() or not path.is_file():
                self._json(404, {"error": "not found"})
                return
            ctype = _CONTENT_TYPES.get(path.suffix, "application/octet-stream")
            self._send(200, path.read_bytes(), ctype, {
                "Content-Security-Policy":
                    "default-src 'self'; script-src 'self'; style-src 'self'; "
                    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
                    "form-action 'none'; frame-ancestors 'none'"})

        def do_GET(self) -> None:
            if not self._valid_host():
                return self._json(403, {"error": "invalid Host header"})
            parsed = urlparse(self.path)
            route = parsed.path
            try:
                if route in ("/", "/index.html"):
                    return self._asset("index.html")
                if route in ("/app.js", "/app.css"):
                    return self._asset(route[1:])
                if route == "/favicon.svg":
                    return self._send(200, _FAVICON_SVG, "image/svg+xml")
                if route == "/favicon.ico":
                    return self._send(204, b"", "image/x-icon")
                if route.startswith("/api/"):
                    if not self._authorized():
                        return self._json(401, {"error": "missing or bad token"})
                    return self._api_get(route, parse_qs(parsed.query))
                return self._json(404, {"error": "not found"})
            except ApiError as exc:
                return self._json(exc.status, {"error": exc.message})
            except BrokenPipeError:
                pass
            except Exception as exc:
                return self._json(500, {"error": f"internal: {type(exc).__name__}"})

        def _api_get(self, route: str, query: dict) -> None:
            def one(name: str) -> str:
                return (query.get(name) or [""])[0]
            if route == "/api/status":
                return self._json(200, app.status())
            if route == "/api/sessions":
                return self._json(200, {"sessions": app.list_sessions()})
            if route.startswith("/api/sessions/"):
                return self._json(200, app.load_session(unquote(route.rsplit("/", 1)[1])))
            if route == "/api/missions":
                return self._json(200, app.fleet())
            if route == "/api/missions/watch":
                try:
                    seq = int(one("seq") or 0)
                    stamp = float(one("stamp") or 0)
                except ValueError:
                    raise ApiError(400, "seq/stamp must be numbers") from None
                return self._json(200, app.mission_watch(seq, stamp))
            if route.startswith("/api/missions/"):
                return self._json(200, app.mission(unquote(route[len("/api/missions/"):])))
            if route == "/api/approvals":
                return self._json(200, {"approvals": app.approvals()})
            if route == "/api/telemetry":
                return self._json(200, app.telemetry())
            if route == "/api/objectives":
                return self._json(200, {"objectives": app.objectives()})
            if route == "/api/memory/search":
                return self._json(200, app.memory_search(
                    one("q"), one("project") or None))
            if route == "/api/memory/list":
                return self._json(200, app.memory_list(
                    one("project") or None, one("type") or None, one("status") or None))
            if route == "/api/memory/resume":
                raw_budget = one("budget")
                if raw_budget:
                    try:
                        budget = int(raw_budget)
                    except ValueError:
                        raise ApiError(400, "invalid budget; expected integer") from None
                else:
                    budget = 1200
                return self._json(200, app.memory_resume(one("project") or None, budget=budget))
            if route == "/api/memory/note":
                return self._json(200, app.memory_note(one("path")))
            if route == "/api/graph/explore":
                return self._json(200, app.graph_explore({
                    "action": one("action") or "status", "path": one("path"),
                    "target": one("target"), "project": one("project") or None,
                    "depth": one("depth") or None,
                    "discover": one("discover") in ("1", "true")}))
            if route == "/api/settings":
                return self._json(200, app.settings())
            if route == "/api/limits":
                return self._json(200, app.budget_limits())
            if route == "/api/aliases":
                return self._json(200, {"aliases": ALIASES})
            return self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not self._valid_host():
                return self._json(403, {"error": "invalid Host header"})
            parsed = urlparse(self.path)
            route = parsed.path
            try:
                if not route.startswith("/api/"):
                    return self._json(404, {"error": "not found"})
                if not self._authorized():
                    return self._json(401, {"error": "missing or bad token"})
                if route == "/api/chat":
                    return self._chat()
                body = self._body()
                if route == "/api/sessions":
                    return self._json(201, app.create_session(body.get("id")))
                if route == "/api/chat/cancel":
                    return self._json(200, app.cancel_chat(str(body.get("id") or "")))
                if route == "/api/missions":
                    return self._json(201, app.mission_deploy(body))
                if route.startswith("/api/missions/"):
                    parts = [unquote(x) for x in route[len("/api/missions/"):].split("/")]
                    if len(parts) == 2 and parts[1] == "start":
                        return self._json(200, app.mission_start(parts[0]))
                    if len(parts) == 2 and parts[1] == "stop":
                        return self._json(200, app.mission_stop(parts[0], body))
                    if len(parts) == 2 and parts[1] == "resume":
                        return self._json(200, app.mission_resume(parts[0], body))
                    if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "approve":
                        return self._json(200, app.mission_approve(parts[0], parts[2], body))
                    if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "reject":
                        return self._json(200, app.mission_reject(parts[0], parts[2], body))
                    if len(parts) == 4 and parts[1] == "tasks" and parts[3] == "cancel":
                        return self._json(200, app.mission_cancel(parts[0], parts[2]))
                    return self._json(404, {"error": "not found"})
                if route == "/api/objectives":
                    return self._json(201, app.create_objective(body))
                if route == "/api/objectives/checkpoint":
                    return self._json(200, app.objective_checkpoint(body))
                if route == "/api/memory/triage":
                    return self._json(200, app.memory_triage(body))
                if route == "/api/memory/capture":
                    return self._json(201, app.memory_capture(body))
                if route == "/api/settings":
                    return self._json(200, app.save_settings(body))
                if route == "/api/limits":
                    return self._json(200, app.set_budget_limits(body))
                return self._json(404, {"error": "not found"})
            except ApiError as exc:
                return self._json(exc.status, {**exc.extra, "error": exc.message})
            except BrokenPipeError:
                pass
            except Exception as exc:
                return self._json(500, {"error": f"internal: {type(exc).__name__}"})

        def _chat(self) -> None:
            from .agent import turn_state
            body = self._body()
            session_id = str(body.get("session_id") or "")
            text = str(body.get("text") or "")
            binding = body.get("model") or None
            # Validate before committing to a 200 NDJSON stream: provider,
            # concurrency, and input errors must be plain HTTP errors.
            try:
                session_id = app.session_store().validate_id(session_id)
            except ValueError as exc:
                raise ApiError(400, f"invalid session id: {exc}") from None
            modes = [m for m in ("retry", "continue", "restart") if body.get(m) is True]
            if len(modes) > 1:
                raise ApiError(400, "retry, continue and restart are mutually exclusive")
            again = {"continue": "resume"}.get(modes[0], modes[0]) if modes else None
            if again:
                try:
                    state = turn_state(app.session_store().load(session_id))
                except Exception:
                    state = None
                if state is None or (again == "retry" and text.strip() and text != state["text"]):
                    raise ApiError(400, f"nothing to {modes[0]}: the last turn completed or the message differs")
                text = state["text"]
            elif not text.strip():
                raise ApiError(400, "empty message")
            max_steps_override = body.get("max_steps")
            if max_steps_override is not None:
                from .preferences import (CHAT_MAX_STEPS_MAX,
                                          CHAT_MAX_STEPS_MIN)
                if (type(max_steps_override) is not int
                        or not CHAT_MAX_STEPS_MIN <= max_steps_override
                        <= CHAT_MAX_STEPS_MAX):
                    raise ApiError(400, "max_steps must be an integer "
                                        f"in {CHAT_MAX_STEPS_MIN}..{CHAT_MAX_STEPS_MAX}")
            resolved = app._provider_for(str(binding) if binding else None)
            if resolved[0].contains_key(text):
                raise ApiError(400, "remove the provider credential from the message")
            cancel = app._reserve_chat_slot(session_id)
            handed_off = False
            try:
                self.connection.settimeout(300)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                gen = app.chat_turn(session_id, text,
                                    str(binding) if binding else None,
                                    resolved=resolved, cancel=cancel, again=again,
                                    max_steps=max_steps_override)
                handed_off = True
                try:
                    for event in gen:
                        line = (json.dumps(event, ensure_ascii=False) + "\n").encode()
                        self.wfile.write(line)
                        self.wfile.flush()
                finally:
                    close = getattr(gen, "close", None)
                    if callable(close):
                        close()
            finally:
                if not handed_off:
                    with app._cancel_lock:
                        if app._cancel.get(session_id) is cancel:
                            app._cancel.pop(session_id, None)

    return Handler


def serve(app: WebApp, port: int = 8765):
    """Start the loopback server; returns (server, token, url)."""
    token = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(("127.0.0.1", port), _make_handler(app, token))
    server.daemon_threads = True
    url = f"http://127.0.0.1:{server.server_address[1]}/#t={token}"
    return server, token, url


def _write_private(path: Path, text: str) -> None:
    """Write `text` to `path` readable by the owner only: a fresh 0600 file
    renamed into place, so neither a symlink planted at `path` nor an older,
    more open file ever holds the token."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def run_web(app: WebApp, port: int = 8765, url_file: Optional[str] = None) -> int:
    def _graceful(_signum, _frame):  # an init system's stop: park missions like Ctrl-C does
        raise KeyboardInterrupt

    try:  # first, so a stop that arrives during start-up still parks missions
        import signal as _signal
        _signal.signal(_signal.SIGTERM, _graceful)
    except (ValueError, OSError):  # not the main thread (tests)
        pass
    server, _token, url = serve(app, port=port)
    try:
        if url_file:
            # Service mode: the token is a credential, so it goes to a private
            # file and never to stdout (which an init system may log).
            path = Path(url_file).expanduser()
            _write_private(path, url + "\n")
            print(f"Unimatrix web listening on 127.0.0.1:{server.server_address[1]}; open the URL in {path}")
        else:
            print(f"Unimatrix web: {url}")
        try:  # continue missions whose runner ended (crash, shutdown, machine restart)
            recovered = app.mission_hub().recover()
            if recovered:
                print(f"Continuing {len(recovered)} mission(s): {', '.join(recovered)}")
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # recovery must never keep the UI from starting
            print(f"Mission recovery skipped: {type(exc).__name__}")
        print("Loopback only. Ctrl-C to stop; the server exists only while this runs.")
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if app._hub is not None:
            app._hub.shutdown()  # graceful checkpoint of missions run by this UI
        # serve_forever ran (and returned) in this thread, so there is no
        # loop to shut down; only the socket is left to close.
        server.server_close()
    return 0
