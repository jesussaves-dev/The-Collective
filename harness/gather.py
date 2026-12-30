"""Command-center terminal (M5): read-only presentation layer.

Pure projection over the M1-M4 surfaces: swarm store (lockless
`read_snapshot`), sessions/recall provenance (designation-free metadata
only — recall `content` and compaction summaries never enter the view),
and the brain graph-enrollment tables via a read-only SQLite connection.
Rendering performs zero writes; mutations stay with the CLI verbs.
"""

from __future__ import annotations

import json
import os
import re
import select
import shutil
import signal
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Optional


def _clean(text):
    """Replace C0/C1 controls (ESC, BEL, CR, LF, DEL) with '?'.

    Applied at the render sink (`_Line.add`) so no view string — task
    title, objective, reasons, error text — can inject terminal escapes
    (ANSI/OSC) or forge chrome, in colour, NO_COLOR, or piped frames.
    """
    return "".join(
        ch if (ord(ch) >= 0x20 and not 0x7F <= ord(ch) <= 0x9F) else "?"
        for ch in str(text))

from .recall import last_recall
from .sessions import SessionStore
from .swarm import SwarmStore, SwarmStoreError

__all__ = ["build_view", "render_frame", "run_gather",
           "ROLE_GLYPH", "ROLE_TAG", "LANES"]

# Width-1 glyphs, always paired with a text tag (colour is decoration only).
ROLE_GLYPH = {"queen": "♛", "gatherer": "◎", "mechanic": "⚒",
              "analyst": "◈", "builder": "⬣", "auditor": "◉",
              "sentinel": "◐"}
ROLE_TAG = {"queen": "QUEEN", "gatherer": "GAT", "mechanic": "MEC",
            "analyst": "ANA", "builder": "BLD", "auditor": "AUD",
            "sentinel": "SEN"}
ROLE_ORDER = ("queen", "gatherer", "mechanic", "analyst", "builder",
              "auditor", "sentinel")
ROLE_COLOR = {"queen": "1;35", "gatherer": "36", "mechanic": "33",
              "analyst": "34", "builder": "32", "auditor": "37",
              "sentinel": "31"}
LANES = ("gather", "build", "verify")
LANE_OF_ROLE = {"gatherer": "gather", "analyst": "gather",
                "mechanic": "build", "builder": "build",
                "auditor": "verify", "sentinel": "verify"}
LANE_GLYPH = {"gather": "◎", "build": "⬣", "verify": "◉"}
STATUS_GLYPH = {"pending": "○", "running": "▶", "done": "✓",
                "failed": "✕", "blocked-approval": "⚠"}
GREEN, RED, DIM = "1;32", "1;31", "2"
_FOCUS_KEYS = {"1": "gather", "2": "build", "3": "verify",
               "g": "graph", "c": "collective", "a": "approvals",
               "d": "hub"}


# -- adapter: filesystem -> curated view (zero writes) ---------------------

def _graph_lane(root: Path, db_path: Optional[Path]) -> dict:
    path = db_path or (root / "index" / "brain.db")
    if not path.is_file():
        return {"projects": [], "note": "no index db"}
    wal = Path(f"{path}-wal")
    if path.is_symlink() or wal.is_symlink():
        return {"projects": [], "note": "index symlink refused"}
    try:
        # Copy db+wal into a scratch dir OUTSIDE root before opening:
        # a mode=ro open of a WAL-mode db creates -shm/-wal sidecars in
        # place (a write; and it fails outright on a read-only dir).
        # The copy can race a concurrent checkpoint — worst case a
        # stale or unreadable lane for one frame; never a write to root.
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


def build_view(root, session_id: Optional[str] = None,
               db_path: Optional[Path] = None) -> dict:
    """Project persisted state into the renderer's view dict.

    Zero writes: lockless store read, read-only session loads, read-only
    SQLite. Recall content / compaction summaries are dropped HERE.
    """
    root = Path(root)
    view = {"error": None, "objective": None, "swarm_id": None,
            "active": False, "wave": 0, "lanes": {n: [] for n in LANES},
            "hub_tasks": [], "in_flight": [], "approval_blocked": [],
            "halted": False, "halt_reason": None, "waiting_kinds": [],
            "gauges": None, "pools": None, "allocation": None,
            "decisions_tail": [], "graph": {"projects": [], "note": None},
            "recall": {"status": "none"}, "sessions": 0}
    state = None
    try:
        state = SwarmStore(root).read_snapshot()
    except SwarmStoreError as exc:
        # Fixed-shape error: store messages embed repr() of invalid
        # field values; the display layer shows class only.
        view["error"] = f"swarm store unreadable ({type(exc).__name__})"
    if state is not None:
        view["swarm_id"] = state.get("swarm_id")
        view["active"] = bool(state.get("active"))
        view["wave"] = state.get("current_wave", 0)
        view["objective"] = state.get("objective")
        view["halted"] = bool(state.get("halted"))
        view["halt_reason"] = state.get("halt_reason")
        view["waiting_kinds"] = list(state.get("waiting_kinds") or [])
        view["in_flight"] = list(state.get("in_flight") or [])
        view["pools"] = dict(state.get("pools") or {})
        view["allocation"] = dict(state.get("allocation") or {})
        view["gauges"] = {
            "used": state.get("dispatches_used", 0),
            "max": state.get("max_dispatches", 0),
            "conc_used": len(view["in_flight"]),
            "conc_max": state.get("max_concurrency", 0),
            "failures": state.get("failures", 0),
            "fail_max": state.get("max_failures", 0),
        }
        view["decisions_tail"] = [
            {"seq": d.get("seq"), "type": d.get("type")}
            for d in (state.get("decisions") or [])[-6:]]
        for wave in state.get("waves") or []:
            for task in wave.get("tasks") or []:
                entry = {"title": str(task.get("title") or task.get("id") or "?"),
                         "role": task.get("role") or "builder",
                         "status": task.get("status") or "pending"}
                lane = LANE_OF_ROLE.get(entry["role"])
                if lane is None:  # queen tasks live on the hub
                    view["hub_tasks"].append(entry)
                else:
                    view["lanes"][lane].append(entry)
                if entry["status"] == "blocked-approval":
                    view["approval_blocked"].append(
                        {**entry,
                         "reasons": list(task.get("approval_reasons") or [])})
    # Sessions: objective fallback + recall provenance projection.
    store = SessionStore(root)
    try:
        ids = store.list_ids()
    except (OSError, ValueError):
        ids = []
    view["sessions"] = len(ids)
    chosen = session_id if session_id in ids else (ids[-1] if ids else None)
    if chosen is not None:
        try:
            events = store.load(chosen)
        except (OSError, ValueError, RecursionError):
            events = []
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
                if type(budget) is not int:  # allowlist: int only
                    budget = None
                sha = details.get("sha")
                sha12 = sha[:12] if isinstance(sha, str) and re.fullmatch(
                    r"[0-9a-f]{12,64}", sha) else None
                view["recall"] = {"status": "injected", "budget": budget,
                                  "sha": sha12}
    view["graph"] = _graph_lane(root, db_path)
    return view


# -- pure frame renderer -----------------------------------------------------

class _Line:
    __slots__ = ("segs",)

    def __init__(self):
        self.segs = []

    def add(self, text, sgr=None):
        if text:
            self.segs.append((_clean(text), sgr))
        return self

    def render(self, width, color):
        out, n = [], 0
        for text, sgr in self.segs:
            if n >= width:
                break
            piece = text[:width - n]
            n += len(piece)
            out.append(f"\x1b[{sgr}m{piece}\x1b[0m" if color and sgr else piece)
        out.append(" " * (width - n))
        return "".join(out)


def _bar(used, total, cells):
    if total <= 0:
        return "░" * cells
    filled = min(cells, max(0, round(cells * used / total)))
    return "█" * filled + "░" * (cells - filled)


def _marker(focus, name):
    return "▶ " if focus == name else "  "


def render_frame(view, width, height, *, color=False, focus=None):
    """Render `view` to exactly `height` lines of `width` codepoints
    (ANSI escapes excluded from the count when color is on)."""
    width = max(1, width)
    height = max(1, height)
    lines = []

    header = _Line().add(_marker(focus, "collective"))
    header.add("UNIMATRIX COMMAND CENTER", GREEN)
    objective = view.get("objective") or "(no bound objective)"
    header.add(f"  {objective}")
    lines.append(header)

    alert = _Line()
    blocked = view.get("approval_blocked") or []
    if blocked:
        first = blocked[0]
        alert.add(_marker(focus, "approvals"))
        alert.add(f"!! APPROVAL BLOCKED: {len(blocked)} task(s)", RED)
        alert.add(f" — {first['title']}")
        if first.get("reasons"):
            alert.add(f" [{', '.join(str(r) for r in first['reasons'])}]")
        if len(blocked) > 1:
            alert.add(f" (+{len(blocked) - 1} more)")
    elif view.get("error"):
        alert.add("!! STORE ERROR: ").add(view["error"], RED)
    elif view.get("halted"):
        alert.add(_marker(focus, "approvals"))
        alert.add("!! SWARM HALTED", RED)
        if view.get("halt_reason"):
            alert.add(f": {view['halt_reason']}")
        if view.get("waiting_kinds"):
            alert.add(f" (waiting: {', '.join(view['waiting_kinds'])})")
    else:
        alert.add(_marker(focus, "approvals"))
        alert.add("approval: clear")
        alert.add(f" · swarm {view.get('swarm_id') or '?'}"
                  f" · wave {view.get('wave', 0)}"
                  f" · {'active' if view.get('active') else 'idle'}")
    lines.append(alert)

    hub = _Line().add(_marker(focus, "hub")).add("HUB ", DIM)
    hub.add(f"{ROLE_GLYPH['queen']} QUEEN", ROLE_COLOR["queen"])
    counts = {}
    for entry in view.get("in_flight") or []:
        role = entry.get("role")
        if role in ROLE_GLYPH:
            counts[role] = counts.get(role, 0) + 1
    for task in view.get("hub_tasks") or []:
        # A hub task already in flight is the same drone; count it once.
        if not counts.get(task["role"]):
            counts[task["role"]] = 1
    for role in ROLE_ORDER:
        if counts.get(role):
            hub.add(" ── ").add(f"{ROLE_GLYPH[role]} {ROLE_TAG[role]}×{counts[role]}",
                                ROLE_COLOR[role])
    if not counts:
        hub.add(" ── no drones in flight", DIM)
    lines.append(hub)

    gauges = view.get("gauges") or {"used": 0, "max": 0, "conc_used": 0,
                                    "conc_max": 0, "failures": 0, "fail_max": 0}
    budget = _Line().add("BUDGET ")
    budget.add(_bar(gauges["used"], gauges["max"], 16), GREEN)
    budget.add(f" {gauges['used']}/{gauges['max']} disp"
               f" · conc {gauges['conc_used']}/{gauges['conc_max']}"
               f" · fail {gauges['failures']}/{gauges['fail_max']}")
    lines.append(budget)

    pools = view.get("pools") or {}
    allocation = view.get("allocation") or {}
    pool_line = _Line().add("POOLS ")
    for key in ("gather", "build", "verification", "corrections"):
        tag = {"gather": "GAT", "build": "BLD",
               "verification": "VER", "corrections": "COR"}[key]
        remaining, total = pools.get(key, 0), allocation.get(key, 0)
        star = "*" if key == "verification" else ""
        pool_line.add(f"{tag} {_bar(total - remaining, total, 4)}"
                      f"{remaining}/{total}{star} · ")
    pool_line.add("*verification protected", DIM)
    lines.append(pool_line)

    # Lane + graph + decision budgets from the fixed skeleton (7 rows).
    # Unused lane task slots (short lanes) are redistributed to the graph
    # rows, then the decision tail, so small fixtures don't strand blanks.
    projects = (view.get("graph") or {}).get("projects") or []
    tail = view.get("decisions_tail") or []
    graph_cap = 3 if height >= 36 else 2
    decision_cap = 5 if height >= 36 else 3
    graph_rows = 1 + min(len(projects), graph_cap)
    if (view.get("graph") or {}).get("note"):
        graph_rows = 2
    decision_rows = (1 + min(len(tail), decision_cap)) if tail else 0
    lane_area = height - 7 - graph_rows - decision_rows
    per_lane = max(1, lane_area // 3)
    unused = (lane_area - 3 * per_lane) + sum(
        max(0, (per_lane - 1) - len(view["lanes"][lane])) for lane in LANES)
    extra_graph = min(unused, max(0, len(projects) - (graph_rows - 1)))
    graph_rows += extra_graph
    unused -= extra_graph
    if decision_rows:
        extra_dec = min(unused, max(0, len(tail) - (decision_rows - 1)))
        decision_rows += extra_dec
    elif unused >= 2 and tail:
        decision_rows = 1 + min(len(tail), decision_cap, unused - 1)
    for lane in LANES:
        tasks = view["lanes"][lane]
        counts_by_status = {}
        for t in tasks:
            counts_by_status[t["status"]] = counts_by_status.get(t["status"], 0) + 1
        head = _Line().add(_marker(focus, lane))
        head.add(f"{LANE_GLYPH[lane]} {lane.upper()}", GREEN)
        head.add("  " + " · ".join(
            f"{s} {counts_by_status[s]}"
            for s in ("running", "pending", "done", "failed", "blocked-approval")
            if counts_by_status.get(s)))
        lines.append(head)
        budget_rows = per_lane - 1 + (2 if focus == lane else 0)
        for task in tasks[:max(0, budget_rows)]:
            row = _Line().add("    ")
            row.add(f"{STATUS_GLYPH.get(task['status'], '?')} "
                    f"{ROLE_GLYPH.get(task['role'], '?')}", ROLE_COLOR.get(task["role"]))
            row.add(f" {task['title']}")
            lines.append(row)

    graph = _Line().add(_marker(focus, "graph")).add("GRAPH ", DIM)
    graph.add("unimatrix projects")
    lines.append(graph)
    shown = projects[:graph_rows - 1]
    for proj in shown:
        row = _Line().add(f"  {proj['slug']}: {proj['state']}")
        if proj.get("nodes") is not None:
            row.add(f" · nodes {proj['nodes']}")
        lines.append(row)
    if len(projects) > len(shown):
        lines.append(_Line().add(f"  (+{len(projects) - len(shown)} more)"))
    note = (view.get("graph") or {}).get("note")
    if note:
        lines.append(_Line().add(f"  {note}", DIM))

    if decision_rows:
        lines.append(_Line().add("DECISIONS ", DIM)
                     .add(f"tail (seq {tail[-1].get('seq')})" if tail else ""))
        for entry in tail[-(decision_rows - 1):] if decision_rows > 1 else []:
            lines.append(_Line().add(f"  #{entry.get('seq')} {entry.get('type')}"))

    recall = view.get("recall") or {"status": "none"}
    recall_line = _Line().add("RECALL ").add(recall.get("status", "none"), GREEN)
    if recall.get("status") == "injected":
        if recall.get("budget") is not None:
            recall_line.add(f" · budget {recall['budget']}")
        if recall.get("sha"):
            recall_line.add(f" · sha {recall['sha']}")
    recall_line.add(f" · sessions {view.get('sessions', 0)}", DIM)

    help_line = _Line().add(
        "keys: q quit · r refresh · tab focus · 1/2/3 lanes · "
        "g graph · c collective · a approvals · d drones", DIM)

    body = lines[:max(0, height - 2)]
    out = body + [recall_line, help_line]
    while len(out) < height:  # pad above the pinned strip
        out.insert(-2, _Line())
    return [line.render(width, color) for line in out[:height]]


# -- driver ------------------------------------------------------------------

def _use_color(outstream, env) -> bool:
    return ("NO_COLOR" not in env
            and env.get("TERM") != "dumb"
            and getattr(outstream, "isatty", lambda: False)())


def _signature(root: Path, session_id, db_path):
    db = db_path or (root / "index" / "brain.db")
    paths = [root / ".unimatrix" / "swarm-state.json", db,
             Path(f"{db}-wal"), Path(f"{db}-shm")]
    # Mirror build_view's choice exactly: explicit id only if it exists,
    # else the latest session actually being displayed.
    try:
        ids = SessionStore(root).list_ids()
    except (OSError, ValueError):
        ids = []
    chosen = session_id if session_id in ids else (ids[-1] if ids else None)
    if chosen:
        paths.append(root / "sessions" / f"{chosen}.jsonl")
    sig = []
    for p in paths:
        try:
            st = p.stat()
            sig.append((st.st_ino, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return tuple(sig)


def _terminal_size(outstream):
    try:
        size = os.get_terminal_size(outstream.fileno())
        return size.columns, size.lines
    except (OSError, ValueError, AttributeError):
        return 80, 24


def run_gather(root, session_id=None, *, once=False, instream=None,
               outstream=None, db_path=None) -> int:
    root = Path(root)
    instream = instream if instream is not None else sys.stdin
    outstream = outstream if outstream is not None else sys.stdout
    color = _use_color(outstream, os.environ)
    out_isatty = getattr(outstream, "isatty", lambda: False)()
    in_isatty = getattr(instream, "isatty", lambda: False)()
    if once or not out_isatty or not in_isatty:
        # Interactive mode needs termios on stdin; stdout-only tty (or
        # stdin redirected) degrades to a single frame, never a crash.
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
                   "collective", "approvals", "hub"]
    focus = None
    wake_r = wake_w = -1
    old_wake_fd = old_winch = old_term = old_hup = None
    cbreak_on = False
    try:
        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_r, False)
        os.set_blocking(wake_w, False)
        old_wake_fd = signal.set_wakeup_fd(wake_w)
        old_winch = signal.signal(signal.SIGWINCH, lambda *_: None)
        old_term = signal.signal(signal.SIGTERM, _on_fatal)
        old_hup = signal.signal(signal.SIGHUP, _on_fatal)
        cbreak_on = True  # before setcbreak: a fatal signal landing in
        # the call must still restore termios in finally
        tty_module.setcbreak(fd)
        outstream.write("\x1b[?1049h\x1b[?25l")
        outstream.flush()
        last_sig, last_size, last_text = None, None, None
        forced = True
        esc_state = 0  # 0 ground, 1 after ESC, 2 CSI, 3 OSC
        while True:
            size = _terminal_size(outstream)
            sig = _signature(root, session_id, db_path)
            if forced or sig != last_sig or size != last_size:
                frame = render_frame(build_view(root, session_id, db_path),
                                     size[0], size[1], color=color,
                                     focus=focus)
                text = "\x1b[H" + "\r\n".join(frame)
                if text != last_text:
                    outstream.write(text)
                    outstream.flush()
                    last_text = text
                last_sig, last_size, forced = sig, size, False
            ready, _, _ = select.select([instream, wake_r], [], [], 0.25)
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
                if not raw:  # EOF: exit, never spin on a readable-at-EOF fd
                    return 0
                for ch in raw.decode("utf-8", "ignore"):
                    if esc_state == 1:
                        # CSI ([) and SS3 (O, e.g. F1-F4) both end on a
                        # final byte 0x40-0x7E; escape strings (OSC ],
                        # DCS P, SOS X, PM ^, APC _) end on BEL or ST.
                        if ch in "[O":
                            esc_state = 2
                        elif ch in "]PX^_":
                            esc_state = 3
                        else:
                            esc_state = 0
                        continue
                    if esc_state == 2:  # CSI: ends on final byte 0x40-0x7E
                        if "@" <= ch <= "~":
                            esc_state = 0
                        continue
                    if esc_state == 3:  # OSC: ends on BEL or ESC
                        if ch in ("\a", "\x1b"):
                            esc_state = 0
                        continue
                    if ch == "\x1b":
                        esc_state = 1
                    elif ch in ("\x9b", "\x8f"):  # 8-bit CSI / SS3
                        esc_state = 2
                    elif ch in ("\x9d", "\x90"):  # 8-bit OSC / DCS
                        esc_state = 3
                    elif ch in ("q", "Q"):
                        return 0
                    elif ch == "r":
                        forced = True
                    elif ch == "\t":
                        idx = focus_cycle.index(focus)
                        focus = focus_cycle[(idx + 1) % len(focus_cycle)]
                        forced = True
                    elif ch in _FOCUS_KEYS:
                        focus = _FOCUS_KEYS[ch]
                        forced = True
    except KeyboardInterrupt:
        return 0
    finally:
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
            outstream.write("\x1b[0m\x1b[?25h\x1b[?1049l")
            outstream.flush()
    return 0
