"""Command-center & conversational terminal (M5): read-only presentation layer.

Pure projection over the M1-M4 surfaces: swarm store (lockless
`read_snapshot`), sessions/recall provenance (designation-free metadata
only — recall `content` and compaction summaries never enter the view),
and the brain graph-enrollment tables via a read-only SQLite connection.
Rendering performs zero writes; mutations stay with the CLI verbs.
"""

from __future__ import annotations

import codecs
import os
import re
import select
import shutil
import signal
import sqlite3
import sys
import json
import tempfile
from pathlib import Path
from typing import Optional

from .agent import turn_state
from .markdown_tui import render_message, render_transmitting_card
from .preferences import chat_max_steps
from .recall import last_recall
from .sessions import SessionStore
from .theme import (
    BG_ALERT,
    BG_ERR,
    BG_FOOTER,
    BG_HEADER,
    BG_INPUT,
    BG_PANEL,
    BG_SELECT,
    BG_VOID,
    C_BRIGHT,
    C_EMERALD,
    C_HEADER,
    C_TEXT,
    Line,
    S_ALERT_BODY,
    S_ALERT_TEXT,
    S_AMBER,
    S_AMBER_BOLD,
    S_BADGE_AMBER,
    S_BADGE_CYAN,
    S_BADGE_EMERALD,
    S_BADGE_ROSE,
    S_BORDER,
    S_BORDER_AMBER,
    S_BORDER_CYAN,
    S_BORDER_HI,
    S_BRIGHT,
    S_CHIP_AMBER,
    S_CHIP_CYAN,
    S_CHIP_EMERALD,
    S_CHIP_SLATE,
    S_CYAN,
    S_CYAN_BOLD,
    S_CYAN_DIM,
    S_EMERALD,
    S_EMERALD_HI,
    S_EMERALD_REG,
    S_ERR_TEXT,
    S_GOLD,
    S_JADE,
    S_JADE_BOLD,
    S_JADE_DARK,
    S_KEYCAP,
    S_KEYCAP_CYAN,
    S_MINT,
    S_MUTED,
    S_ROSE,
    S_ROSE_REG,
    S_SLATE,
    S_TEXT,
    _clean,
    _clip,
    animated_conduit,
    cell_width,
    panel_box,
    progress_bar,
    render_borg_hero,
    split_columns,
    style,
    truncate,
)

__all__ = ["build_view", "render_frame", "run_gather",
           "ROLE_GLYPH", "ROLE_TAG", "LANES"]

# Width-1 glyphs, always paired with a text tag (colour is decoration only).
ROLE_GLYPH = {"queen": "♛", "gatherer": "◎", "mechanic": "⚒",
              "analyst": "◈", "builder": "⬣", "auditor": "◉",
              "sentinel": "◐"}
ROLE_TAG = {"queen": "QUEEN", "gatherer": "GAT", "mechanic": "MEC",
            "analyst": "ANA", "builder": "BLD", "auditor": "AUD",
            "sentinel": "SEN"}
LANES = ("gather", "build", "verify")
LANE_OF_ROLE = {"gatherer": "gather", "analyst": "gather",
                "mechanic": "build", "builder": "build",
                "auditor": "verify", "sentinel": "verify"}
LANE_GLYPH = {"gather": "◎", "build": "⬣", "verify": "◉"}
STATUS_GLYPH = {"pending": "○", "running": "▶", "done": "✓",
                "failed": "✕", "blocked": "⊘", "blocked-approval": "⚠"}

ROLE_COLOR = {
    "queen": S_EMERALD,
    "gatherer": S_CYAN_BOLD,
    "analyst": S_MINT,
    "mechanic": S_JADE_BOLD,
    "builder": S_EMERALD_HI,
    "auditor": S_CYAN,
    "sentinel": S_AMBER_BOLD,
}

_FOCUS_KEYS = {
    "1": "gather", "2": "build", "3": "verify",
    "g": "graph", "c": "collective", "a": "approvals",
    "d": "hub", "l": "log", "?": "help", "s": "settings",
    "S": "sessions", "0": None,
}

_SLASH_COMMANDS = (
    ("/help", "Open command reference & keybindings"),
    ("/command", "Switch to Unimatrix Command Center (^G)"),
    ("/providers", "Manage providers, models & drone roles (^O)"),
    ("/sessions", "Browse, switch, or start sessions (^S)"),
    ("/retry", "Go on with an interrupted turn, using the steps it has left"),
    ("/resume", "Go on with an interrupted turn, with a fresh grant of steps"),
    ("/restart", "Send the last interrupted request again as a new turn"),
    ("/new", "Mint a fresh interactive chat session"),
    ("/settings", "Inspect console settings & motion"),
    ("/motion", "Toggle activity animation"),
    ("/clear", "Clear current message draft"),
    ("/quit", "Disconnect cleanly (^D)"),
)


# -- adapter: filesystem -> curated view (zero writes) ---------------------

def _graph_lane(root: Path, db_path: Optional[Path]) -> dict:
    path = db_path or (root / "index" / "brain.db")
    if not path.is_file():
        return {"projects": [], "note": "no index db"}
    wal = Path(f"{path}-wal")
    if path.is_symlink() or wal.is_symlink():
        return {"projects": [], "note": "index symlink refused"}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for src in (path, wal):
                if src.is_file():
                    shutil.copyfile(src, Path(tmp) / src.name)
            con = sqlite3.connect(
                f"{(Path(tmp) / path.name).as_uri()}?mode=ro", uri=True)
            try:
                rows = con.execute(
                    "SELECT project, graph_on, unimatrix_on FROM graph_enrollment "
                    "ORDER BY project").fetchall()
                projects = []
                for slug, graph_on, unimatrix_on in rows:
                    try:
                        n = con.execute(
                            "SELECT COUNT(*) FROM graph_notes WHERE substr(path,1,?) = ?",
                            (len(f"projects/{slug}/"), f"projects/{slug}/"),
                        ).fetchone()[0]
                    except sqlite3.Error:
                        n = None
                    if not graph_on:
                        state = "disabled"
                    elif unimatrix_on:
                        state = "enrolled/published"
                    else:
                        state = "enrolled/unpublished"
                    projects.append({"slug": _clean(slug), "state": state,
                                     "nodes": n})
                return {"projects": projects, "note": None}
            finally:
                con.close()
    except (sqlite3.Error, OSError) as exc:
        return {"projects": [], "note": f"index unreadable ({type(exc).__name__})"}


def _latest(root: Path, ids: list[str]) -> Optional[str]:
    def modified(name):
        try:
            return (root / "sessions" / f"{name}.jsonl").stat().st_mtime_ns
        except OSError:
            return -1
    return max(ids, key=modified, default=None)


def _session_catalog(root: Path, store: SessionStore, ids: list[str]) -> list[dict]:
    """Read-only metadata catalog for the session switcher (never exposes recall)."""
    items = []
    for sid in ids:
        p = root / "sessions" / f"{sid}.jsonl"
        try:
            st = p.stat()
            mtime = st.st_mtime_ns
            size = st.st_size
        except OSError:
            mtime, size = -1, 0
        try:
            count = store.count(sid)
        except (OSError, ValueError):
            count = 0
        items.append({"id": sid, "events": count, "bytes": size, "mtime": mtime})
    items.sort(key=lambda item: (item["mtime"], item["id"]), reverse=True)
    return items


def _mission_store(root: Path, db_path: Optional[Path] = None) -> Path:
    """The one Collective mission store for this layout (shared with OMP
    /drones and `brain swarm`)."""
    env = os.environ.get("BORG_SWARM_DIR")
    if env:
        return Path(env)
    db = Path(db_path) if db_path else Path(root) / "index" / "brain.db"
    return db.parent / "swarms"


def _latest_mission(root: Path, db_path: Optional[Path] = None) -> Optional[dict]:
    """Newest active mission, else the newest one. Lockless read-only."""
    store = _mission_store(root, db_path)
    if not store.is_dir():
        return None
    best = None
    for p in store.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            mtime = p.stat().st_mtime
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("id"):
            continue
        key = (bool(data.get("active")), mtime)
        if best is None or key > best[0]:
            best = (key, data)
    return best[1] if best else None


def build_view(root, session_id: Optional[str] = None,
               db_path: Optional[Path] = None, *, conversation=False, graph=None) -> dict:
    """Project persisted state into the renderer's view dict.

    Zero writes: lockless store read, read-only session loads, read-only
    SQLite. Recall content / compaction summaries are dropped HERE.
    """
    root = Path(root)
    view = {"error": None, "objective": None, "swarm_id": None,
            "active": False, "wave": 0, "waves_total": 0,
            "lanes": {n: [] for n in LANES},
            "hub_tasks": [], "in_flight": [], "approval_blocked": [],
            "halted": False, "halt_reason": None, "waiting_kinds": [],
            "gauges": None, "pools": None, "allocation": None,
            "decisions_tail": [], "graph": {"projects": [], "note": None},
            "recall": {"status": "none"}, "sessions": 0,
            "session_catalog": []}
    try:
        state = _latest_mission(root, db_path)
    except (OSError, ValueError) as exc:
        state, view["error"] = None, f"mission store unreadable ({type(exc).__name__})"
    if state is not None:
        tasks = [t for w in state.get("waves") or [] for t in w.get("tasks") or []]
        view["swarm_id"] = state.get("id")
        view["active"] = bool(state.get("active"))
        view["wave"] = int(state.get("currentWave") or 0)
        view["waves_total"] = len(state.get("waves") or [])
        view["objective"] = state.get("objective") or state.get("goal")
        view["halted"] = bool(state.get("halted"))
        view["halt_reason"] = state.get("haltReason")
        view["in_flight"] = [{"reservation_id": str(t.get("ownerSession") or "drone")[:12],
                              "agent": t.get("executor") or t.get("role"), "role": t.get("role"),
                              "model": t.get("model") or "?", "task_id": t.get("id"),
                              "provider_started": True}
                             for t in tasks if t.get("status") == "running"]
        view["gauges"] = {
            "used": int(state.get("dispatchesUsed") or 0),
            "max": int(state.get("maxDispatches") or 0),
            "conc_used": len(view["in_flight"]),
            "conc_max": int(state.get("maxConcurrency") or 0),
            "failures": int(state.get("failures") or 0),
            "fail_max": int(state.get("maxFailures") or 0),
        }
        # Protected review capacity (reserveReview) replaces the retired
        # per-kind pools: shown as review dispatches used / slots reserved.
        reviews = sum(1 for t in tasks if t.get("role") in ("auditor", "sentinel")
                      and t.get("status") in ("running", "done", "failed", "blocked"))
        view["pools"] = {"verification": reviews}
        view["allocation"] = {"verification": int(state.get("reserveReview") or 0)}
        view["decisions_tail"] = [
            {"seq": i, "type": t.get("status"), "task_id": t.get("id"), "role": t.get("role"),
             "wave": None, "agent": t.get("executor"), "model": t.get("model"), "pool": None,
             "reason": t.get("note")}
            for i, t in enumerate(tasks) if t.get("status") in ("done", "failed", "blocked", "running")][-100:]
        for task in tasks:
            entry = {"title": str(task.get("title") or task.get("id") or "?"),
                     "role": task.get("role") or "builder",
                     "name": task.get("id") or "—",
                     "status": task.get("status") or "pending"}
            if (task.get("requiresApproval") and not task.get("approved")
                    and not task.get("rejected")
                    and task.get("status") not in ("done", "failed", "blocked", "cancelled")):
                entry["status"] = "blocked-approval"
            lane = LANE_OF_ROLE.get(entry["role"])
            if lane is None:
                view["hub_tasks"].append(entry)
            else:
                view["lanes"][lane].append(entry)
            if entry["status"] == "blocked-approval":
                view["approval_blocked"].append(
                    {**entry, "reasons": list(task.get("approvalReasons") or [])})
    store = SessionStore(root)
    try:
        ids = store.list_ids()
    except (OSError, ValueError):
        ids = []
    view["sessions"] = len(ids)
    view["session_catalog"] = _session_catalog(root, store, ids)
    chosen = session_id or _latest(root, ids)
    view["session"] = chosen
    if chosen is not None:
        try:
            events = store.load(chosen)
        except (OSError, ValueError, RecursionError):
            events = []
            view["session_error"] = "Session unreadable · check JSONL before retrying"
        if conversation:
            view["messages"] = [(e["type"], e["content"]) for e in events
                                if e.get("type") in ("assistant", "user")
                                and isinstance(e.get("content"), str) and e["content"]]
        for event in reversed(events):
            if event.get("type") == "assistant":
                reported = event.get("telemetry")
                if isinstance(reported, dict):
                    view["telemetry"] = reported
                break
        if view["objective"] is None:
            for event in reversed(events):
                if isinstance(event, dict) and event.get("type") in (
                        "compaction", "compaction_marker"):
                    preserve = event.get("preserveData")
                    if isinstance(preserve, dict) \
                            and isinstance(preserve.get("unimatrix.objective"), str):
                        view["objective"] = preserve["unimatrix.objective"]
                    break
        recalled = last_recall(events)
        if recalled is not None:
            if recalled.get("suppressed"):
                view["recall"] = {"status": "suppressed"}
            else:
                details = recalled.get("details")
                if not isinstance(details, dict):
                    details = {}
                budget = details.get("budget")
                if type(budget) is not int:
                    budget = None
                sha = details.get("sha")
                sha12 = sha[:12] if isinstance(sha, str) and re.fullmatch(
                    r"[0-9a-f]{12,64}", sha) else None
                view["recall"] = {"status": "injected", "budget": budget,
                                  "sha": sha12}
    view["graph"] = graph if graph is not None else _graph_lane(root, db_path)
    try:
        from .memory import load_brain_module
        brain, missions = load_brain_module(), _mission_store(root, db_path)
        view["budget"] = {**brain.budget_limits(missions), "usage": brain.global_usage(missions)}
    except Exception:  # a monitor shows the rest when the budgets cannot be read
        view["budget"] = None
    return view


# -- pure frame renderer helpers --------------------------------------------

def _rail(label: str, width: int, *, right: str = "", accent: str = S_EMERALD) -> Line:
    ln = Line()
    ln.add(" ┣━ ", S_BORDER_HI).add(label, accent)
    used = 4 + cell_width(label)
    if right and width - used - cell_width(right) >= 5:
        fill = max(1, width - used - cell_width(right) - 3)
        ln.add(" " + "─" * fill + " ", S_BORDER)
        ln.add(right, S_SLATE)
    else:
        fill = max(0, width - used - 2)
        if fill > 0:
            ln.add(" " + "─" * fill, S_BORDER)
    return ln


def _row(text: str = "", tone: Optional[str] = None, *, rail: str = S_BORDER) -> Line:
    return Line().add(" ┃ ", rail).add(text, tone)


def _event_badge(etype: str) -> tuple[str, str]:
    et = str(etype or "event")
    low = et.lower()
    if "deny" in low or "fail" in low or "halt" in low:
        return et, S_ROSE
    if "approve" in low or "block" in low:
        return et, S_AMBER_BOLD
    if "done" in low or "complete" in low or "link" in low:
        return et, S_EMERALD
    if "wave" in low or "init" in low:
        return et, S_CYAN_BOLD
    return et, S_MINT


def _status_tone(status: str) -> str:
    return {
        "done": S_SLATE,
        "running": S_EMERALD,
        "failed": S_ROSE,
        "blocked": S_ROSE,
        "blocked-approval": S_AMBER_BOLD,
    }.get(status, S_CYAN)


# -- Command Center: compact/standard single-column renderer (width < 108) --

def _network_compact(v: dict, width: int, focus: Optional[str],
                     phase: int, reduced: bool) -> list[Line]:
    out: list[Line] = []
    lanes = v["lanes"]
    tasks = v["hub_tasks"] + [t for lane in lanes.values() for t in lane]
    flights = v["in_flight"]
    if focus is None or focus == "hub":
        done = sum(t["status"] == "done" for t in tasks)
        hub = Line().add(" ┏━ ", S_BORDER_HI).add("♛ QUEEN", S_EMERALD)
        hub.add(f"  W{v['wave']}  {done}/{len(tasks)} done", S_CYAN_BOLD)
        if width < 60:
            hub.add(f" · {len(flights)} links", S_EMERALD_REG)
        else:
            for f in flights:
                role = f.get("role")
                linked = bool(f.get("provider_started"))
                if width >= 72:
                    hub.add(" ─", S_BORDER).add("◈" if linked else "◇", S_CYAN if linked else S_AMBER).add("─ ", S_BORDER)
                else:
                    hub.add(" · ", S_BORDER)
                hub.add(f"{ROLE_GLYPH.get(role, '○')} {ROLE_TAG.get(role, '?')}",
                        S_EMERALD if linked else S_AMBER_BOLD)
        out.append(hub)
        if focus == "hub":
            out.append(_row("CONDUIT TOPOLOGY", S_CYAN_BOLD))
            for f in flights:
                linked = bool(f.get("provider_started"))
                state = "linked" if linked else "reserved"
                ln = Line().add(" ┃ ", S_BORDER_HI).add("♛ ", S_EMERALD)
                for txt, sgr in animated_conduit(8, phase, active=True, reduced=reduced, linked=linked):
                    ln.add(txt, sgr)
                ln.add(f" {f.get('reservation_id')}  ", S_CYAN_BOLD)
                ln.add(f"{f.get('task_id')}  ", S_BRIGHT)
                ln.add(state, S_EMERALD if linked else S_AMBER_BOLD)
                out.append(ln)
                out.append(_row(f"   agent {f.get('agent')} / model {f.get('model')}", S_SLATE))
            if not flights:
                out.append(_row("No active reservations", S_SLATE))
        g = v["gauges"]
        if g:
            line = _row("DISPATCH ", S_MINT)
            if width >= 65:
                for seg_t, seg_s in progress_bar(g["used"], g["max"], 12):
                    line.add(seg_t, seg_s)
                line.add(" ")
            line.add(f"{g['used']}/{g['max']}", S_BRIGHT)
            line.add(" · ", S_MUTED)
            line.add(f"conc {g['conc_used']}/{g['conc_max']}",
                     S_AMBER_BOLD if g["conc_max"] and g["conc_used"] >= g["conc_max"] else S_CYAN)
            line.add(" · ", S_MUTED)
            line.add(f"fail {g['failures']}/{g['fail_max']}",
                     S_ROSE if g["failures"] else S_SLATE)
            out.append(line)
            pools = v["pools"]
            labels = (("gather", "GAT"), ("build", "BLD"), ("verification", "VER"),
                      ("corrections", "COR"))
            pline = _row("REVIEW", S_SLATE)
            for idx_p, (k, tag) in enumerate(labels):
                if k in v["allocation"]:
                    if idx_p > 0:
                        pline.add("  ")
                    lbl = tag if width >= 60 else tag[0]
                    pline.add(lbl + " ", S_CYAN_DIM)
                    pline.add(f"{pools.get(k, 0)}/{v['allocation'][k]}", S_MINT)
            if width >= 60:
                pline.add("  ", None).add(" VER protected ", S_CHIP_AMBER)
            out.append(pline)
    for i, lane in enumerate(LANES, 1):
        if focus not in (lane, None, "hub"):
            continue
        group = lanes[lane]
        running = sum(t["status"] == "running" for t in group)
        accent = S_EMERALD if running else S_JADE_BOLD
        out.append(_rail(f"{i}  {LANE_GLYPH[lane]} {lane.upper()}   {running} active · {len(group)} assigned",
                         width, accent=accent))
        for t in group:
            status = t["status"]
            tone = _status_tone(status)
            role = t["role"]
            line = _row(f"{STATUS_GLYPH.get(status, '?')} ", tone)
            line.add(f"{ROLE_GLYPH.get(role, '?')} ", ROLE_COLOR.get(role, tone))
            if width >= 58:
                line.add(f"{str(t['name'])[:12]:<12} ", S_SLATE if status == "done" else tone)
            line.add(t["title"], S_SLATE if status == "done" else (S_AMBER if status == "blocked-approval" else S_TEXT))
            out.append(line)
            if focus == lane:
                out.append(_row(f"   role {role}  ·  status {status}  ·  id {t['name']}", S_SLATE))
    if focus == "hub" and v["hub_tasks"]:
        out.append(_rail("QUEEN HUB TASKS", width, accent=S_EMERALD))
        for task in v["hub_tasks"]:
            out.append(_row(f"♛ {task['status']:<10} {task['title']}", S_MINT))
    return out


# -- Command Center: Wide 2-Column Tactical Split Deck (width >= 108) -------

def _wide_overview(v: dict, width: int, room: int, phase: int, reduced: bool,
                   busy: bool) -> list[Line]:
    gap = 2
    left_w = max(64, int((width - 2 - gap) * 0.61))
    right_w = max(36, width - 2 - gap - left_w)
    lanes = v["lanes"]
    tasks = v["hub_tasks"] + [t for lane in lanes.values() for t in lane]
    done = sum(t["status"] == "done" for t in tasks)
    flights = v["in_flight"]

    # --- LEFT COLUMN: Queen Hub + Drone Conduits + Dispatch + Mission Lanes ---
    left: list[Line] = []

    # 1. Queen Hub & Animated Drone Conduits panel
    hub_inner: list[Line] = []
    # Wave progression strip
    wline = Line(bg=BG_PANEL).add("♛ QUEEN", S_EMERALD).add("   ", BG_PANEL)
    total_waves = max(v.get("waves_total") or 0, v["wave"] or 1)
    for wn in range(1, min(total_waves, 6) + 1):
        if wn > 1:
            wline.add(" ── ", S_BORDER_HI if wn <= v["wave"] else S_BORDER)
        if wn < v["wave"]:
            wline.add(f"W{wn} ✓", S_JADE)
        elif wn == v["wave"]:
            wline.add(f" W{wn} ", S_CHIP_EMERALD)
        else:
            wline.add(f"W{wn}", S_SLATE)
    wline.add(f"   {done}/{len(tasks)} done", S_CYAN_BOLD)
    hub_inner.append(wline)

    # Progress bar for overall mission assimilation
    if tasks:
        bar_line = Line(bg=BG_PANEL).add("ASSIMILATION  ", S_SLATE)
        bar_cells = max(12, min(28, left_w - 30))
        for seg_t, seg_s in progress_bar(done, len(tasks), bar_cells):
            bar_line.add(seg_t, seg_s)
        pct = int(round(100 * done / len(tasks)))
        bar_line.add(f"  {pct:>3}%", S_EMERALD)
        hub_inner.append(bar_line)

    # Animated Drone Conduits
    if flights:
        hub_inner.append(Line(bg=BG_PANEL).add("DRONE LINKS", S_CYAN_BOLD)
                         .add(f"  ({len(flights)} active subspace conduits)", S_SLATE))
        for idx_f, f in enumerate(flights):
            role = f.get("role")
            linked = bool(f.get("provider_started"))
            state = "linked" if linked else "reserved"
            ln = Line(bg=BG_PANEL)
            ln.add(f"{ROLE_GLYPH.get(role, '○')} ", ROLE_COLOR.get(role, S_EMERALD))
            for txt, sgr in animated_conduit(7, phase + idx_f, active=busy or True,
                                             reduced=reduced, linked=linked):
                ln.add(txt, sgr)
            ln.add(" ", BG_PANEL)
            # Keep exact wide-link signature expected by test_wide_links_and_expanded_decisions
            ln.add(f"{f.get('reservation_id')}  {f.get('agent')}  /  {f.get('model') or '—'}"
                   f"  →  {f.get('task_id') or '—'}  ·  ", S_TEXT)
            ln.add(state, S_EMERALD if linked else S_AMBER_BOLD)
            hub_inner.append(ln)
    else:
        hub_inner.append(Line(bg=BG_PANEL).add("DRONE LINKS  ", S_SLATE).add("standby · no active reservations", S_MUTED))

    # Dispatch & Pool Telemetry inside hub panel
    g = v["gauges"]
    if g:
        hub_inner.append(Line(bg=BG_PANEL).add("─" * max(4, left_w - 6), S_BORDER))
        dline = Line(bg=BG_PANEL).add("DISPATCH  ", S_MINT)
        for seg_t, seg_s in progress_bar(g["used"], g["max"], 14):
            dline.add(seg_t, seg_s)
        dline.add(f"  {g['used']}/{g['max']}", S_BRIGHT)
        dline.add("  ·  ", S_MUTED)
        dline.add(f"conc {g['conc_used']}/{g['conc_max']}",
                  S_AMBER_BOLD if g["conc_max"] and g["conc_used"] >= g["conc_max"] else S_CYAN_BOLD)
        dline.add("  ·  ", S_MUTED)
        dline.add(f"fail {g['failures']}/{g['fail_max']}", S_ROSE if g["failures"] else S_SLATE)
        hub_inner.append(dline)

        pools = v["pools"]
        labels = (("gather", "GAT"), ("build", "BLD"), ("verification", "VER"),
                  ("corrections", "COR"))
        pline = Line(bg=BG_PANEL).add("REVIEW    ", S_SLATE)
        for idx_p, (k, tag) in enumerate(labels):
            if k in v["allocation"]:
                if idx_p > 0:
                    pline.add("   ", BG_PANEL)
                pline.add(tag + " ", S_CYAN_DIM)
                pline.add(f"{pools.get(k, 0)}/{v['allocation'][k]}", S_MINT)
        pline.add("   ", BG_PANEL).add(" VER protected ", S_CHIP_AMBER)
        hub_inner.append(pline)

    left.extend(panel_box(
        "♛  QUEEN HUB  /  TACTICAL MATRIX",
        hub_inner,
        left_w,
        right_tag=f"W{v['wave']} · {'ACTIVE' if v['active'] else 'STANDBY'}",
        border_sgr=S_BORDER_HI,
        title_sgr=S_EMERALD,
        right_sgr=S_EMERALD_HI if v["active"] else S_SLATE,
        surface_bg=BG_PANEL,
    ))

    # 2. Mission Lanes panel (all 3 lanes cleanly grouped)
    lane_inner: list[Line] = []
    for idx_l, lane in enumerate(LANES, 1):
        group = lanes[lane]
        running = sum(t["status"] == "running" for t in group)
        if idx_l > 1:
            lane_inner.append(Line(bg=BG_PANEL).add("─" * max(4, left_w - 6), S_BORDER))
        lh = Line(bg=BG_PANEL)
        lh.add(f" {idx_l} ", S_KEYCAP).add(" ", BG_PANEL)
        lh.add(f"{LANE_GLYPH[lane]} {lane.upper()}", S_EMERALD if running else S_CYAN_BOLD)
        lh.add(f"   {running} active · {len(group)} assigned", S_SLATE)
        lane_inner.append(lh)
        for t in group:
            st = t["status"]
            tone = _status_tone(st)
            role = t["role"]
            row = Line(bg=BG_PANEL)
            row.add(f"  {STATUS_GLYPH.get(st, '?')} ", tone)
            row.add(f"{ROLE_GLYPH.get(role, '?')} ", ROLE_COLOR.get(role, tone))
            row.add(f"{str(t['name'])[:12]:<12} ", S_SLATE if st == "done" else tone)
            title_sgr = S_SLATE if st == "done" else (S_AMBER if st == "blocked-approval" else S_TEXT)
            row.add(t["title"], title_sgr)
            lane_inner.append(row)
        if not group:
            lane_inner.append(Line(bg=BG_PANEL).add("  · no tasks assigned", S_MUTED))

    left.extend(panel_box(
        "⬣  MISSION LANES  /  1-3 FOCUS",
        lane_inner,
        left_w,
        right_tag=f"{len(tasks)} tasks",
        border_sgr=S_BORDER,
        title_sgr=S_CYAN_BOLD,
        right_sgr=S_SLATE,
        surface_bg=BG_PANEL,
        accent_corner=False,
    ))

    # --- RIGHT COLUMN: Collective Graph + Activity Stream ---
    right: list[Line] = []

    graph = v["graph"]
    g_inner: list[Line] = []
    if not graph["projects"]:
        g_inner.append(Line(bg=BG_PANEL).add(graph["note"] or "No projects enrolled", S_SLATE))
    else:
        max_nodes = max((p["nodes"] or 0) for p in graph["projects"]) or 1
        for p in graph["projects"]:
            state = p["state"]
            pill_sgr = S_EMERALD if "published" in state else (S_CYAN if "unpublished" in state else S_SLATE)
            n_val = p["nodes"]
            ln = Line(bg=BG_PANEL)
            ln.add("◆ ", pill_sgr)
            ln.add(f"{p['slug']}: {state} · nodes {n_val if n_val is not None else '—'}", S_TEXT)
            g_inner.append(ln)
            if isinstance(n_val, int):
                bar_ln = Line(bg=BG_PANEL).add("  ", BG_PANEL)
                for seg_t, seg_s in progress_bar(n_val, max_nodes, min(18, max(8, right_w - 14)),
                                                 filled_sgr=S_CYAN, mid_sgr=S_EMERALD):
                    bar_ln.add(seg_t, seg_s)
                bar_ln.add(f"  {n_val} nodes", S_SLATE)
                g_inner.append(bar_ln)

    right.extend(panel_box(
        "◎  COLLECTIVE  /  GRAPH",
        g_inner,
        right_w,
        right_tag="g focus",
        border_sgr=S_BORDER,
        title_sgr=S_CYAN_BOLD,
        right_sgr=S_SLATE,
        surface_bg=BG_PANEL,
        accent_corner=False,
    ))

    # Activity / Decision stream
    act_inner: list[Line] = []
    max_events = max(6, len(left) - len(right) - 3)
    for d in reversed(v["decisions_tail"][-max_events:]):
        et, et_sgr = _event_badge(d.get("type"))
        ln = Line(bg=BG_PANEL)
        ln.add(f"#{d['seq']:<3} ", S_SLATE)
        ln.add(f"{et:<10} ", et_sgr)
        ln.add(str(d["task_id"] or d["role"] or ""), S_TEXT)
        act_inner.append(ln)
    if not act_inner:
        act_inner.append(Line(bg=BG_PANEL).add("Awaiting first dispatch", S_MUTED))

    right.extend(panel_box(
        "◈  SUBSPACE ACTIVITY",
        act_inner,
        right_w,
        right_tag="l expand",
        border_sgr=S_BORDER,
        title_sgr=S_EMERALD,
        right_sgr=S_SLATE,
        surface_bg=BG_PANEL,
        accent_corner=False,
    ))

    cols = split_columns(left, right, left_w, right_w, gap=gap)
    # 1-char left breathing margin
    return [Line(bg=BG_VOID).add(" ", BG_VOID).extend(row) for row in cols]


# -- Focused Station Subviews -----------------------------------------------

def _render_sessions_panel(v: dict, width: int, session_cursor: int) -> list[Line]:
    box_w = max(36, min(width - 2, 100))
    catalog = v.get("session_catalog") or []
    active_sid = v.get("session")
    inner: list[Line] = [
        Line(bg=BG_PANEL).add("Select a Collective session to resume, or press ", S_SLATE)
        .add(" n ", S_KEYCAP).add(" for a fresh neural thread.", S_SLATE),
        Line(bg=BG_PANEL).add("─" * max(4, box_w - 6), S_BORDER),
    ]
    if not catalog:
        inner.append(Line(bg=BG_PANEL).add("No persisted sessions yet · active: ", S_SLATE)
                     .add(active_sid or "—", S_CYAN_BOLD))
    else:
        for idx, item in enumerate(catalog[:24]):
            is_sel = idx == session_cursor
            is_cur = item["id"] == active_sid
            row_bg = BG_SELECT if is_sel else BG_PANEL
            ln = Line(bg=row_bg)
            marker = "▸ " if is_sel else "  "
            ln.add(marker, S_EMERALD_HI if is_sel else S_SLATE)
            ln.add(f"{idx + 1:>2}  ", S_CYAN_BOLD if is_sel else S_SLATE)
            ln.add("● " if is_cur else "○ ", S_EMERALD if is_cur else S_MUTED)
            ln.add(f"{truncate(item['id'], 38):<38} ", S_BRIGHT if is_sel else S_TEXT)
            ln.add(f"{item['events']:>4} events", S_MINT if is_cur else S_SLATE)
            if is_cur:
                ln.add("   ACTIVE", S_EMERALD)
            inner.append(ln)
    inner.append(Line(bg=BG_PANEL))
    inner.append(
        Line(bg=BG_PANEL)
        .add(" j/k ↑↓ ", S_KEYCAP).add(" select   ", S_SLATE)
        .add(" Enter ", S_KEYCAP_CYAN).add(" resume   ", S_SLATE)
        .add(" n ", S_KEYCAP).add(" new session   ", S_SLATE)
        .add(" ^G ", S_KEYCAP_CYAN).add(" back to chat", S_SLATE)
    )
    boxed = panel_box(
        "▣  SESSION ARCHIVE  /  SWITCHER",
        inner,
        box_w,
        right_tag=f"{len(catalog)} saved",
        border_sgr=S_BORDER_HI,
        title_sgr=S_EMERALD,
        right_sgr=S_CYAN,
        surface_bg=BG_PANEL,
    )
    return [Line().add(" ").extend(r) for r in boxed]


def _panels(v: dict, width: int, focus: Optional[str], reduced: bool, chat,
            phase: int = 0, session_cursor: int = 0) -> list[Line]:
    box_w = max(36, width - 2)
    if focus == "sessions":
        return _render_sessions_panel(v, width, session_cursor)

    if focus == "help":
        inner: list[Line] = []
        nav = [
            ("0", "Network overview & tactical matrix"),
            ("1 2 3", "Focus gather / build / verify lane"),
            ("d", "Drone conduits, links & models"),
            ("a", "Human approval queue (read only)"),
            ("g / c", "Collective graph / sessions overview"),
            ("l", "Expanded decision log (100 entries)"),
            ("j k ↑↓", "Scroll down / up  (PgUp/PgDn page)"),
            ("Tab", "Cycle command stations"),
            ("s", "Console settings & motion toggle"),
            ("r", "Force reload state from disk"),
            ("q", "Disconnect from Unimatrix"),
        ]
        for key, desc in nav:
            ln = Line(bg=BG_PANEL)
            badge = f" {key} "
            ln.add(badge, S_KEYCAP)
            ln.add(" " * max(2, 11 - cell_width(badge)), BG_PANEL)
            ln.add(desc, S_TEXT)
            inner.append(ln)
        if chat:
            inner.append(Line(bg=BG_PANEL))
            inner.append(Line(bg=BG_PANEL).add("─" * max(4, box_w - 6), S_BORDER))
            inner.append(Line(bg=BG_PANEL).add("CHAT & SLASH COMMANDS", S_CYAN_BOLD))
            chat_keys = [
                ("^G", "Toggle Chat ↔ Command Center (preserves draft)"),
                ("^O", "Provider & model station · drone roles"),
                ("^S", "Session switcher · resume or start new"),
                ("^P/^N", "Scroll conversation history"),
                ("^X", "Cancel active Queen transmission"),
                ("/help", "Slash commands: /command /providers /sessions /new /retry /resume /restart /quit"),
            ]
            for key, desc in chat_keys:
                ln = Line(bg=BG_PANEL)
                badge = f" {key} "
                ln.add(badge, S_KEYCAP_CYAN)
                ln.add(" " * max(2, 11 - cell_width(badge)), BG_PANEL)
                ln.add(desc, S_MINT)
                inner.append(ln)
        boxed = panel_box(
            "◈  COMMAND INTERFACE  /  KEYBINDINGS",
            inner,
            box_w,
            right_tag="0 home",
            border_sgr=S_BORDER_HI,
            title_sgr=S_EMERALD,
            right_sgr=S_CYAN,
            surface_bg=BG_PANEL,
        )
        return [Line().add(" ").extend(r) for r in boxed]

    if focus == "settings":
        motion_val = "reduced" if reduced else "enabled"
        uplink_model = (v.get("telemetry", {}).get("model")
                        or getattr(chat, "selected", None)
                        or os.environ.get("UNIMATRIX_MODEL") or "—")
        inner = [
            Line(bg=BG_PANEL).add(" m ", S_KEYCAP).add("  ", BG_PANEL)
            .add("Activity motion   " + motion_val, S_CYAN_BOLD)
            .add("   [" + ("○ STATIC" if reduced else "● LIVE") + "]",
                 S_SLATE if reduced else S_EMERALD),
            Line(bg=BG_PANEL).add("─" * max(4, box_w - 6), S_BORDER),
            Line(bg=BG_PANEL).add("Active uplink ", S_SLATE).add(str(uplink_model), S_CYAN_BOLD),
            Line(bg=BG_PANEL).add("Session       ", S_SLATE).add(v.get("session") or "—", S_BRIGHT),
            Line(bg=BG_PANEL).add("Mode          ", S_SLATE).add("chat + monitor" if chat else "read-only monitor", S_MINT),
            Line(bg=BG_PANEL).add("Sessions      ", S_SLATE).add(str(v["sessions"]), S_TEXT),
            Line(bg=BG_PANEL).add("Theme         ", S_SLATE).add("Borg Obsidian-Emerald · 24-bit Truecolor", S_JADE),
            Line(bg=BG_PANEL).add("Env flags     ", S_SLATE).add("NO_COLOR · UNIMATRIX_REDUCED_MOTION=1", S_SLATE),
        ]
        budget = v.get("budget")
        if budget:
            u = budget["usage"]
            drones = u["promptTokens"] + u["completionTokens"] + u["reservedTokens"]
            for label, used, words in (
                    ("Queen today   ", u["queenTokens"], (("limit", "queenMaxTokensPerDay"), ("notice at", "queenWarnTokensPerDay"))),
                    ("Drones today  ", drones, (("limit", "globalMaxTokensPerDay"),))):
                inner.append(Line(bg=BG_PANEL).add(label, S_SLATE).add(f"{used:,} tok", S_TEXT).add("".join(
                    f" · {w} {format(budget[k], ',') if budget[k] else 'off'}" for w, k in words), S_SLATE))
            inner.append(Line(bg=BG_PANEL).add("Budgets       ", S_SLATE).add("brain swarm limits", S_CYAN))
        if chat:
            inner.append(Line(bg=BG_PANEL).add("─" * max(4, box_w - 6), S_BORDER))
            inner.append(Line(bg=BG_PANEL).add(" ^O ", S_KEYCAP_CYAN).add("  ", BG_PANEL)
                         .add("Providers · models · drone roles", S_CYAN))
            inner.append(Line(bg=BG_PANEL).add(" ^S ", S_KEYCAP).add("  ", BG_PANEL)
                         .add("Switch or create session", S_MINT))
            inner.append(Line(bg=BG_PANEL).add("Recall budget ", S_SLATE)
                         .add(str(chat.budget if not chat.no_recall else "off"), S_TEXT))
            inner.append(Line(bg=BG_PANEL).add("Step cap      ", S_SLATE).add(str(chat.max_steps or chat_max_steps()), S_TEXT))
        boxed = panel_box(
            "▣  CONSOLE SETTINGS",
            inner,
            box_w,
            right_tag="m motion",
            border_sgr=S_BORDER_HI,
            title_sgr=S_EMERALD,
            right_sgr=S_CYAN,
            surface_bg=BG_PANEL,
        )
        return [Line().add(" ").extend(r) for r in boxed]

    if focus == "approvals":
        inner = [
            Line(bg=BG_PANEL).add("⚠  READ-ONLY SAFEGUARD  ", S_AMBER_BOLD)
            .add("Viewing tasks here never grants authorization.", S_SLATE),
            Line(bg=BG_PANEL).add("─" * max(4, box_w - 6), S_BORDER_AMBER),
        ]
        for t in v["approval_blocked"]:
            inner.append(Line(bg=BG_PANEL).add("⚠  ", S_AMBER_BOLD).add(t["title"], S_GOLD))
            for reason in t["reasons"]:
                inner.append(Line(bg=BG_PANEL).add("   ↳ ", S_AMBER).add(str(reason), S_TEXT))
            inner.append(Line(bg=BG_PANEL).add(f"   Operator review required: {t['name']}", S_MINT))
            inner.append(Line(bg=BG_PANEL))
        if not v["approval_blocked"]:
            inner.append(Line(bg=BG_PANEL).add("✓  No blocked tasks — all gates clear", S_EMERALD))
        boxed = panel_box(
            "⚠  HUMAN AUTHORIZATION  /  READ ONLY",
            inner,
            box_w,
            right_tag=f"{len(v['approval_blocked'])} blocked",
            border_sgr=S_BORDER_AMBER,
            title_sgr=S_AMBER_BOLD,
            right_sgr=S_GOLD,
            surface_bg=BG_PANEL,
        )
        return [Line().add(" ").extend(r) for r in boxed]

    out: list[Line] = []
    if focus in (None, "hub", *LANES):
        out.extend(_network_compact(v, width, focus, phase, reduced))
    if focus in (None, "graph", "collective"):
        graph = v["graph"]
        out.append(_rail("COLLECTIVE  /  GRAPH", width, accent=S_CYAN_BOLD))
        if not graph["projects"]:
            out.append(_row(graph["note"] or "No projects enrolled", S_MINT))
        for p in graph["projects"]:
            pill_sgr = S_EMERALD if "published" in p["state"] else S_CYAN
            ln = Line().add(" ┃ ", S_BORDER).add("◆ ", pill_sgr)
            ln.add(f"{p['slug']}: {p['state']} · nodes {p['nodes'] if p['nodes'] is not None else '—'}", S_TEXT)
            out.append(ln)
        if focus == "collective":
            out.append(_row(f"Sessions  {v['sessions']}  /  selected  {v.get('session') or '—'}", S_CYAN_BOLD))
            for item in (v.get("session_catalog") or [])[:8]:
                cur = "● " if item["id"] == v.get("session") else "○ "
                out.append(_row(f"  {cur}{item['id']}  ·  {item['events']} events",
                                S_EMERALD if item["id"] == v.get("session") else S_SLATE))
    if focus in (None, "log", "collective"):
        label = "ACTIVITY  /  l expand" if not focus else "ACTIVITY  /  latest first"
        out.append(_rail(label, width, accent=S_EMERALD))
        for d in reversed(v["decisions_tail"]):
            et, et_sgr = _event_badge(d.get("type"))
            ln = Line().add(" ┃ ", S_BORDER).add(f"#{d['seq']}  ", S_SLATE)
            ln.add(f"{et}  ", et_sgr).add(d["task_id"] or d["role"] or "", S_TEXT)
            out.append(ln)
            if focus == "log":
                details = " · ".join(str(d[k]) for k in ("agent", "model", "pool", "reason")
                                     if d.get(k))
                if details:
                    out.append(_row("   ↳ " + details, S_AMBER if d.get("reason") else S_SLATE))
        if not v["decisions_tail"]:
            out.append(_row("Awaiting first dispatch", S_SLATE))
    return out


# -- Conversational Body & Slash Command Discovery ---------------------------

def _matching_slash(draft: str) -> list[tuple[str, str]]:
    if not draft.startswith("/") or " " in draft:
        return []
    prefix = draft.lower()
    return [(cmd, desc) for cmd, desc in _SLASH_COMMANDS if cmd.startswith(prefix)]


def _conversation(v: dict, width: int, height: int, offset: int, *,
                  chat=None, phase: int = 0, reduced: bool = False,
                  busy: bool = False) -> list[Line]:
    messages = v.get("messages", [])
    selected_model = (v.get("telemetry", {}).get("model")
                      or getattr(chat, "selected", None)
                      or os.environ.get("UNIMATRIX_MODEL", "—"))
    if not messages and not busy:
        return render_borg_hero(
            width,
            height,
            model=str(selected_model),
            session=str(v.get("session") or "—"),
            drones_active=len(v.get("in_flight") or []),
            recall_status=v.get("recall", {}).get("status", "none"),
            blocked_count=len(v.get("approval_blocked") or []),
            phase=phase,
            reduced=reduced,
        )

    rows: list[Line] = []
    designation = getattr(chat, "designation", None) if chat else None
    for role, text in reversed(messages):
        rendered = render_message(role, text, width,
                                  designation=designation if role != "user" else None)
        rows = rendered + rows
        if len(rows) >= height + offset + 4:
            break
    if busy:
        rows.extend(render_transmitting_card(width, str(selected_model), phase, reduced))
    end = max(height, len(rows) - offset)
    sliced = rows[max(0, end - height):end]
    return sliced


# -- Master Frame Renderer ---------------------------------------------------

def render_frame(view, width, height, *, color=False, focus=None, offset=0,
                 chat=None, draft="", notice="", reduced=False,
                 phase: int = 0, cursor: Optional[int] = None,
                 busy: bool = False, session_cursor: int = 0):
    if width <= 0 or height <= 0:
        return []
    v = view
    talking = focus == "chat"

    # 1. TOP TACTICAL HEADER BAR
    title = "UNIMATRIX  /  CHAT" if talking else "UNIMATRIX COMMAND CENTER"
    if width < 60:
        title = "CHAT" if talking else "UNIMATRIX"
    subject = ((chat.designation if chat else None) or v.get("session")) if talking else v["objective"]
    hdr = Line(bg=BG_HEADER)
    hdr.add(" ▣ ", style(C_EMERALD, C_HEADER, bold=True))
    hdr.add(f" {title} ", S_BADGE_EMERALD if not talking else S_BADGE_CYAN)
    hdr.add("  ", BG_HEADER)
    hdr.add(f"{subject or 'STANDBY'}", style(C_BRIGHT, C_HEADER, bold=True))

    # Right-side status beacon on wider headers
    if width >= 76:
        if v["halted"]:
            beacon_txt, beacon_sgr = " ✕ HALTED ", S_BADGE_ROSE
        elif v["approval_blocked"]:
            beacon_txt, beacon_sgr = f" ⚠ {len(v['approval_blocked'])} GATE ", S_BADGE_AMBER
        elif busy:
            pulse = "◉" if reduced else "◐◓◑◒"[phase % 4]
            beacon_txt, beacon_sgr = f" {pulse} LINKED ", S_CHIP_EMERALD
        elif v["in_flight"]:
            beacon_txt, beacon_sgr = f" ● {len(v['in_flight'])} DRONES ", S_CHIP_EMERALD
        else:
            beacon_txt, beacon_sgr = " ● ONLINE ", S_CHIP_SLATE
        avail = width - hdr.cell_len() - cell_width(beacon_txt) - 1
        if avail >= 2:
            hdr.add(" " * avail, BG_HEADER)
            hdr.add(beacon_txt, beacon_sgr)

    top = [hdr]

    # Approval / error / notice tactical banners
    blocked = v["approval_blocked"]
    if blocked:
        label = (f" !! APPROVAL BLOCKED: {len(blocked)} task(s)"
                 if width >= 60 else f" !! BLOCKED {len(blocked)}")
        action = "^G a" if talking else "[a]"
        top.append(Line(bg=BG_ALERT)
                   .add(label, S_ALERT_TEXT)
                   .add(f"  {action} review · " + blocked[0]["title"], S_ALERT_BODY))
    for error in (v["error"], v.get("session_error"), v["halt_reason"] if v["halted"] else None):
        if error:
            action = "^G r" if talking else "r"
            top.append(Line(bg=BG_ERR).add(f" !! {error}  ·  {action} reload", S_ERR_TEXT))
    for text in ((v.get("budget") or {}).get("usage") or {}).get("queenWarnings", ()):
        top.append(Line(bg=BG_PANEL).add(" ◈ ", S_CYAN_BOLD).add(text, S_AMBER))
    if notice:
        top.append(Line(bg=BG_ALERT if "stopped" in notice.lower() or "failed" in notice.lower() else BG_PANEL)
                   .add(" ◈ ", S_CYAN_BOLD).add(notice, S_AMBER_BOLD))

    # 2. BOTTOM DOCK (Slash Discovery + Telemetry + Input + Keybar)
    foot: list[Line] = []

    # Inline Slash Command Discovery popup when typing / in Chat
    if talking and draft.startswith("/"):
        matches = _matching_slash(draft)
        if matches and height >= 12:
            foot.append(Line(bg=BG_PANEL).add(" ┏━ ", S_BORDER_CYAN).add("COMMANDS", S_CYAN_BOLD)
                        .add("  " + "─" * max(0, width - 15), S_BORDER))
            for cmd, desc in matches[:4]:
                foot.append(Line(bg=BG_PANEL).add(" ┃  ", S_BORDER_CYAN)
                            .add(f"{cmd:<13}", S_EMERALD).add(" " + desc, S_SLATE))

    recall = v["recall"]
    if not talking and height >= 14:
        provenance = " RECALL " + recall["status"]
        if recall["status"] == "injected":
            provenance += f" · budget {recall['budget'] or '—'}"
            if width >= 64:
                provenance += f" · sha {recall['sha'] or '—'}"
        rline = Line(bg=BG_FOOTER).add(provenance, S_CYAN if recall["status"] == "injected" else S_SLATE)
        if width >= 64:
            rline.add(f" · sessions {v['sessions']}", S_SLATE)
        foot.append(rline)

    usage = v.get("telemetry", {})
    if chat or usage:
        selected = getattr(chat, "selected", None)
        model = usage.get("model") or selected or os.environ.get("UNIMATRIX_MODEL", "—")
        if usage and selected and talking:
            foot.append(Line(bg=BG_FOOTER).add(" NEXT  ", S_SLATE).add(selected, S_CYAN_BOLD))
        stats = [f"in {usage.get('prompt_tokens', '—')} / ctx {usage.get('context_window', '—')}",
                 f"out {usage.get('completion_tokens', '—')}",
                 f"cache {usage.get('cached_tokens', '—')}",
                 f"cost {usage.get('cost', '—')}"]
        label = (" LAST  " if usage else " MODEL  ") + str(model) + "  "
        compact = len(label) + len(" · ".join(stats)) > width
        tline = Line(bg=BG_FOOTER).add(label, S_EMERALD)
        if not compact:
            tline.add(" · ".join(stats), S_MINT)
        foot.append(tline)
        if compact:
            foot.extend(Line(bg=BG_FOOTER).add("  " + " · ".join(stats[i:i + 2]), S_MINT) for i in (0, 2))

    if talking:
        cur = len(draft) if cursor is None else max(0, min(len(draft), cursor))
        max_vis = max(4, width - 8)
        # Keep cursor inside visible window
        start_c = max(0, cur - max_vis + 2)
        vis_before = draft[start_c:cur]
        vis_after = draft[cur:start_c + max_vis]
        # Clip cleanly to terminal cell width
        vb_clip, vb_w = _clip(vis_before[::-1], max_vis)
        vb = vb_clip[::-1]
        va, _ = _clip(vis_after, max(0, max_vis - vb_w))
        inp = Line(bg=BG_INPUT)
        inp.add(" ❯ ", S_EMERALD_HI)
        if not draft:
            inp.add("▏", S_CYAN_BOLD)
            if width >= 44:
                inp.add(" Message Queen or type / for commands…", S_MUTED)
        else:
            inp.add(vb, S_BRIGHT)
            inp.add("▏", S_CYAN_BOLD)
            inp.add(va, S_TEXT)
        foot.append(inp)
        hint = "Enter send   ^O providers   ^S sessions   ^G command   ^P/^N scroll   ^X cancel   ^D quit"
        short = "^O providers  ^S sessions  ^G menu  ^D quit"
        tiny = "^G menu  ^D quit"
        use_hint = hint if width > len(hint) else (short if width > len(short) else tiny)
        foot.append(Line(bg=BG_FOOTER).add(" " + use_hint, S_JADE))
    else:
        if focus == "sessions":
            hint = "j/k select   Enter resume   n new   ^G chat   0 home   q quit"
        elif focus:
            hint = ("^G chat  " if chat else "") + "0 home  j/k scroll  r reload  ? keys  q quit"
        else:
            hint = ("^G chat  " if chat else "") + "0 home  1–3 lanes  d drones  a gates  l log  ? keys  q quit"
        short = ("^G chat  " if chat else "") + "? keys  q quit"
        use_hint = hint if width > len(hint) else short
        foot.append(Line(bg=BG_FOOTER).add(" " + use_hint, S_JADE))

    # 3. MAIN VIEWPORT BODY
    room = max(0, height - len(top) - len(foot))
    if talking:
        body = _conversation(v, width, room, offset, chat=chat,
                             phase=phase, reduced=reduced, busy=busy)
    elif focus is None and width >= 108 and room >= 16:
        wide_rows = _wide_overview(v, width, room, phase, reduced, busy)
        start = min(offset, max(0, len(wide_rows) - room))
        body = wide_rows[start:start + room]
    else:
        panels = _panels(v, width, focus, reduced, chat,
                         phase=phase, session_cursor=session_cursor)
        start = min(offset, max(0, len(panels) - room))
        body = panels[start:start + room]

    lines = top + body + [Line()] * max(0, room - len(body)) + foot
    if len(lines) > height:
        lines = [top[0]] + lines[-(height - 1):] if height > 1 else [top[0]]
    return [line.render(width, color) for line in lines]


# -- driver ------------------------------------------------------------------

def _use_color(outstream, env) -> bool:
    return ("NO_COLOR" not in env
            and env.get("TERM") != "dumb"
            and getattr(outstream, "isatty", lambda: False)())


def _signature(root: Path, session_id, db_path):
    db = db_path or (root / "index" / "brain.db")
    store = _mission_store(root, db_path)
    paths = [*(sorted(store.glob("*.json")) if store.is_dir() else []), db,
             Path(f"{db}-wal"), Path(f"{db}-shm")]
    try:
        ids = SessionStore(root).list_ids()
    except (OSError, ValueError):
        ids = []
    chosen = session_id or _latest(root, ids)
    if session_id and session_id not in ids:
        chosen = None
    if chosen:
        paths.append(root / "sessions" / f"{chosen}.jsonl")
    paths += [store.parent / "borg-settings.json", store / "usage-ledger.jsonl"]
    sig = []
    for p in paths:
        try:
            st = p.stat()
            sig.append((st.st_ino, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return (*sig, chosen, len(ids))


def _terminal_size(outstream):
    try:
        size = os.get_terminal_size(outstream.fileno())
        return size.columns, size.lines
    except (OSError, ValueError, AttributeError):
        return 80, 24


def run_gather(root, session_id=None, *, once=False, instream=None,
               outstream=None, db_path=None, chat=None) -> int:
    root = Path(root)
    instream = instream if instream is not None else sys.stdin
    outstream = outstream if outstream is not None else sys.stdout
    color = _use_color(outstream, os.environ)
    out_isatty = getattr(outstream, "isatty", lambda: False)()
    in_isatty = getattr(instream, "isatty", lambda: False)()
    if once or not out_isatty or not in_isatty:
        width, height = _terminal_size(outstream) if out_isatty else (80, 24)
        frame = render_frame(build_view(root, session_id, db_path),
                             width, height, color=color)
        outstream.write("\n".join(frame) + "\n")
        outstream.flush()
        return 0

    import termios
    import tty as tty_module

    def _on_fatal(sig, _frame):
        raise SystemExit(128 + sig)

    fd = instream.fileno()
    old_termios = termios.tcgetattr(fd)
    focus_cycle = [None, "gather", "build", "verify", "graph",
                   "collective", "approvals", "hub", "sessions"]
    from .console import Watch, Turn
    focus = "chat" if chat else None
    active_session = session_id
    reduced = bool(os.getenv("UNIMATRIX_REDUCED_MOTION") == "1" or (chat and chat.reduced_motion))
    draft = notice = sequence = ""
    cursor = 0
    offset = phase = session_cursor = 0
    pasting = False
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    turn = None
    watch = Watch(root, db_path)
    wake_r = wake_w = -1
    old_wake_fd = old_winch = old_term = old_hup = None
    cbreak_on = False

    def _open_providers():
        nonlocal notice, last_text, forced
        if not chat:
            return False
        from .setup import configure
        from .preferences import resolve, ProviderConfigError
        try:
            binding = configure(chat.binding)
            if not binding:
                return False
            client, chat.binding = resolve(binding=binding)
            chat.selected = client.model if binding == "env" else binding
            chat.sensitive = client.contains_key
            notice = "Selected " + chat.selected
        except ProviderConfigError as exc:
            notice = str(exc)
        finally:
            outstream.write("\x1b[?2004h\x1b[?25l")
            last_text, forced = None, True
        return True

    def _switch_session(new_sid: str, label: str):
        nonlocal active_session, last_sig, reload, forced, offset, focus, notice
        if turn:
            notice = "Wait for the turn or cancel with ^X before switching"
            forced = True
            return
        active_session = new_sid
        if chat:
            chat.session = new_sid
        focus = "chat" if chat else None
        offset = 0
        last_sig = None
        reload = forced = True
        notice = label

    try:
        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_r, False)
        os.set_blocking(wake_w, False)
        old_wake_fd = signal.set_wakeup_fd(wake_w)
        old_winch = signal.signal(signal.SIGWINCH, lambda *_: None)
        old_term = signal.signal(signal.SIGTERM, _on_fatal)
        old_hup = signal.signal(signal.SIGHUP, _on_fatal)
        cbreak_on = True
        tty_module.setcbreak(fd)
        # Disable XON/XOFF flow control so ^S reaches Unimatrix instead of freezing the terminal.
        cbreak_attrs = termios.tcgetattr(fd)
        cbreak_attrs[0] &= ~termios.IXON
        termios.tcsetattr(fd, termios.TCSANOW, cbreak_attrs)
        outstream.write("\x1b[?1049h\x1b[?25l\x1b[?2004h")
        outstream.flush()
        last_sig = last_size = last_text = view = None
        forced = reload = True
        esc_state = 0
        while True:
            size = _terminal_size(outstream)
            if reload:
                sig = _signature(root, active_session, db_path)
                if sig != last_sig:
                    cached = view["graph"] if last_sig and sig[1:4] == last_sig[1:4] else None
                    view = build_view(root, active_session, db_path,
                                      conversation=bool(chat), graph=cached)
                    last_sig, forced = sig, True
                reload = False
            if forced or size != last_size:
                status = notice
                if turn and not notice:
                    status = ("◉" if reduced else "◐◓◑◒"[phase % 4]) + "  Transmitting  ·  ^X cancel"
                if chat and draft and chat.sensitive(draft):
                    draft = ""
                    cursor = 0
                    status = notice = "Credential removed · use ^O for providers"
                frame = render_frame(
                    view, *size, color=color, focus=focus, offset=offset,
                    chat=chat, draft=draft, notice=status, reduced=reduced,
                    phase=phase, cursor=cursor, busy=bool(turn),
                    session_cursor=session_cursor,
                )
                text = "\x1b[H" + "\r\n".join(frame)
                if text != last_text:
                    outstream.write(text)
                    outstream.flush()
                    last_text = text
                last_size, forced = size, False
            sources = [instream, wake_r]
            if watch.fd >= 0:
                sources.append(watch.fd)
            if turn:
                sources.append(turn.fd)
            # Always re-stat on a short cadence: the mission store is a
            # subdirectory inotify does not watch, so a complete watch
            # would otherwise leave autonomous dispatch/approval changes
            # invisible until the next keypress.
            delay = 0.16 if turn and not reduced else 1.0
            ready, _, _ = select.select(sources, [], [], delay)
            if watch.fd in ready:
                watch.drain()
                reload = True
                if not reduced:
                    phase = (phase + 1) % 24
            if not ready:
                reload = True
                if turn and not reduced:
                    phase, forced = (phase + 1) % 24, True
            if turn and turn.fd in ready and not os.read(turn.fd, 4096):
                notice = turn.finish()
                turn = None
                reload = forced = True
            if wake_r in ready:
                try:
                    os.read(wake_r, 4096)
                except OSError:
                    pass
            if instream in ready:
                try:
                    raw = os.read(fd, 64)
                except OSError:
                    return 0
                if not raw:
                    return 0
                for ch in decoder.decode(raw):
                    if esc_state == 1:
                        if ch in "[O":
                            esc_state, sequence = 2, ""
                        elif ch in "]PX^_":
                            esc_state = 3
                        else:
                            esc_state = 0
                        continue
                    if esc_state == 2:
                        if "@" <= ch <= "~":
                            if ch == "~" and sequence in ("200", "201"):
                                pasting = sequence == "200"
                            elif ch == "A":  # Up arrow
                                if focus == "sessions":
                                    session_cursor = max(0, session_cursor - 1)
                                elif focus == "chat":
                                    offset = max(0, offset + 1)
                                else:
                                    offset = max(0, offset - 1)
                                forced = True
                            elif ch == "B":  # Down arrow
                                if focus == "sessions":
                                    cat_len = len((view or {}).get("session_catalog") or [])
                                    session_cursor = min(max(0, cat_len - 1), session_cursor + 1)
                                elif focus == "chat":
                                    offset = max(0, offset - 1)
                                else:
                                    offset = max(0, offset + 1)
                                forced = True
                            elif ch == "D" and focus == "chat":  # Left
                                cursor = max(0, cursor - 1)
                                forced = True
                            elif ch == "C" and focus == "chat":  # Right
                                cursor = min(len(draft), cursor + 1)
                                forced = True
                            elif ch == "H" and focus == "chat":  # Home
                                cursor = 0
                                forced = True
                            elif ch == "F" and focus == "chat":  # End
                                cursor = len(draft)
                                forced = True
                            elif ch == "~" and sequence == "3" and focus == "chat":  # Delete
                                if cursor < len(draft):
                                    draft = draft[:cursor] + draft[cursor + 1:]
                                    forced = True
                            elif ch == "~" and sequence == "5":  # PgUp
                                offset = max(0, offset + (8 if focus == "chat" else -8))
                                forced = True
                            elif ch == "~" and sequence == "6":  # PgDn
                                offset = max(0, offset + (-8 if focus == "chat" else 8))
                                forced = True
                            esc_state = 0
                        elif len(sequence) < 8:
                            sequence += ch
                        continue
                    if esc_state == 3:
                        if ch in ("\a", "\x1b"):
                            esc_state = 0
                        continue
                    if ch == "\x1b":
                        esc_state = 1
                    elif ch in ("\x9b", "\x8f"):
                        esc_state, sequence = 2, ""
                    elif ch in ("\x9d", "\x90"):
                        esc_state = 3
                    elif pasting:
                        if focus == "chat" and (ch.isprintable() or ch.isspace()):
                            ins = ch if ch.isprintable() else " "
                            draft = draft[:cursor] + ins + draft[cursor:]
                            cursor += len(ins)
                            forced = True
                    elif chat and ch == "\x0f":  # ^O providers
                        if turn:
                            notice = "Wait for the turn or cancel with ^X before switching"
                            forced = True
                            continue
                        if not _open_providers():
                            return 0
                        break
                    elif ch == "\x13":  # ^S sessions (works in both chat & command center)
                        if turn:
                            notice = "Wait for the turn or cancel with ^X before switching"
                            forced = True
                            continue
                        focus = ("chat" if chat else None) if focus == "sessions" else "sessions"
                        session_cursor = 0
                        offset, forced = 0, True
                    elif chat and ch == "\x07":  # ^G toggle chat/command
                        focus = None if focus == "chat" else "chat"
                        offset, forced = 0, True
                    elif chat and ch == "\x04":  # ^D quit
                        return 0
                    elif turn and ch == "\x18":  # ^X cancel
                        notice = turn.finish(cancel=True)
                        turn = None
                        reload = forced = True
                    elif ch == "\t":
                        # Before the sessions/chat branches below: theirs
                        # would swallow Tab, making the cycle unreachable
                        # from either focus.
                        idx = focus_cycle.index(focus) if focus in focus_cycle else -1
                        focus = focus_cycle[(idx + 1) % len(focus_cycle)]
                        offset, forced = 0, True
                    elif focus == "sessions":
                        catalog = (view or {}).get("session_catalog") or []
                        if ch in ("j", "J"):
                            session_cursor = min(max(0, len(catalog) - 1), session_cursor + 1)
                            forced = True
                        elif ch in ("k", "K"):
                            session_cursor = max(0, session_cursor - 1)
                            forced = True
                        elif ch in ("\r", "\n") and catalog and 0 <= session_cursor < len(catalog):
                            chosen_sid = catalog[session_cursor]["id"]
                            _switch_session(chosen_sid, f"Resumed session {chosen_sid}")
                        elif ch in ("n", "N") and chat:
                            fresh = SessionStore(root).new_id()
                            _switch_session(fresh, f"Started fresh session {fresh}")
                        elif ch in ("q", "Q"):
                            if chat:
                                focus, offset, forced = "chat", 0, True
                            else:
                                return 0
                        elif ch in _FOCUS_KEYS:
                            focus = _FOCUS_KEYS[ch]
                            offset, forced = 0, True
                    elif chat and focus == "chat":
                        if ch in ("\r", "\n") and draft.strip() and not turn:
                            stripped_draft = draft.strip()
                            # Handle local slash commands cleanly without burning tokens
                            if stripped_draft.startswith("/"):
                                cmd = stripped_draft.split()[0].lower()
                                draft, cursor = "", 0
                                if cmd in ("/help", "/?"):
                                    focus, offset, notice, forced = "help", 0, "", True
                                elif cmd in ("/command", "/cmd", "/gather"):
                                    focus, offset, notice, forced = None, 0, "", True
                                elif cmd in ("/providers", "/models"):
                                    if not _open_providers():
                                        return 0
                                    break
                                elif cmd == "/sessions":
                                    focus, session_cursor, offset, notice, forced = "sessions", 0, 0, "", True
                                elif cmd in ("/retry", "/resume", "/restart"):
                                    try:
                                        if turn_state(SessionStore(root).load(chat.session)) is None:
                                            notice = f"Nothing to {cmd[1:]}: the last turn completed"
                                        else:
                                            turn, notice, offset = Turn(root, chat, "", cmd[1:]), "", 0
                                    except (OSError, ValueError):
                                        notice = "Could not start turn · check resources and retry"
                                    forced = True
                                elif cmd == "/new":
                                    fresh = SessionStore(root).new_id()
                                    _switch_session(fresh, f"Started fresh session {fresh}")
                                elif cmd == "/settings":
                                    focus, offset, notice, forced = "settings", 0, "", True
                                elif cmd == "/motion":
                                    reduced = not reduced
                                    notice = "Activity motion: " + ("reduced" if reduced else "enabled")
                                    forced = True
                                elif cmd == "/clear":
                                    notice, forced = "", True
                                elif cmd in ("/quit", "/exit"):
                                    return 0
                                else:
                                    notice = f"Unknown command {cmd} · type /help"
                                    forced = True
                                continue
                            if chat.sensitive(draft):
                                draft, cursor = "", 0
                                notice = "Credential removed · use ^O for providers"
                                forced = True
                                continue
                            try:
                                turn = Turn(root, chat, draft)
                            except OSError:
                                notice = "Could not start turn · check resources and retry"
                            else:
                                draft = notice = ""
                                cursor = offset = 0
                        elif ch in ("\x7f", "\b"):
                            if cursor > 0:
                                draft = draft[:cursor - 1] + draft[cursor:]
                                cursor -= 1
                        elif ch == "\x15":  # ^U clear
                            draft, cursor = "", 0
                        elif ch == "\x01":  # ^A home
                            cursor = 0
                        elif ch == "\x05":  # ^E end
                            cursor = len(draft)
                        elif ch == "\x17":  # ^W delete word
                            left_part = draft[:cursor].rstrip()
                            cut = left_part.rfind(" ") + 1
                            draft = draft[:cut] + draft[cursor:]
                            cursor = cut
                        elif ch in ("\x10", "\x0e"):  # ^P/^N scroll
                            offset = max(0, offset + (1 if ch == "\x10" else -1))
                        elif ch.isprintable():
                            draft = draft[:cursor] + ch + draft[cursor:]
                            cursor += 1
                        forced = True
                    elif ch in ("q", "Q"):
                        return 0
                    elif ch == "r":
                        last_sig, reload, notice = None, True, ""
                    elif ch in ("j", "k"):
                        offset = max(0, offset + (1 if ch == "j" else -1))
                        forced = True
                    elif ch == "m" and focus == "settings":
                        reduced, forced = not reduced, True
                    elif ch in _FOCUS_KEYS:
                        focus = _FOCUS_KEYS[ch]
                        offset, forced = 0, True
                if esc_state == 1 and not select.select([fd], [], [], 0.025)[0]:
                    esc_state = 0
                    if chat and focus in ("sessions", "help", "settings"):
                        focus, offset, forced = "chat", 0, True
                    elif focus is not None and focus != "chat":
                        focus, offset, forced = None, 0, True
    except KeyboardInterrupt:
        return 0
    finally:
        watch.close()
        if turn:
            turn.finish(cancel=True)
        if old_term is not None:
            signal.signal(signal.SIGTERM, old_term)
        if old_hup is not None:
            signal.signal(signal.SIGHUP, old_hup)
        if old_winch is not None:
            signal.signal(signal.SIGWINCH, old_winch)
        if wake_w >= 0:
            signal.set_wakeup_fd(old_wake_fd)
            os.close(wake_r)
            os.close(wake_w)
        if cbreak_on:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_termios)
            outstream.write("\x1b[?2004l\x1b[0m\x1b[?25h\x1b[?1049l")
            outstream.flush()
    return 0
