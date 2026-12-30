# M5 rendering decision (Gather wave, pre-Build)

**Decision: hybrid — pure frame renderer + thin hand-rolled ANSI/termios
driver. Curses rejected.**

Rationale (decisive tradeoff): G5.1 requires deterministic golden frames
and G5.2 requires countable redraws. A pure
`render_frame(view, width, height, color) -> list[str]` gives both
trivially and serves non-tty/NO_COLOR output for free. Curses would force
building that pure function anyway, then add a second divergent path whose
pty byte stream (terminfo cursor diffing) is non-deterministic and
uncountable. Curses' wins (input decoding, resize) are cheap with
`termios` cbreak + `SIGWINCH` wakeup-fd under `select`; verbs are
single-letter, so manual escape parsing is bounded.

## Architecture

- `harness/gather.py`
  - `build_view(root, session_id=None) -> dict` — curated, write-free
    projection. Swarm state via new lockless `SwarmStore.read_snapshot()`
    (`snapshot()` mkdirs + creates the lock file — a G5.4 write).
    Sessions via `SessionStore.load/list_ids` (genuinely read-only).
    Graph lane via `sqlite3.connect("file:…?mode=ro")` on `brain.db`
    `graph_enrollment` (never the `brain unimatrix status` CLI: it takes
    `WriteLock` + `ensure_index` + `connect()` — a writer in disguise).
    Recall projected to `{status, budget, sha[:12]}` at the adapter
    boundary — `content` and compaction `summary` never enter the view.
  - `render_frame(view, width, height, *, color) -> list[str]` — pure,
    no I/O; exactly `height` lines of exactly `width` codepoints (pad/
    truncate); zero escapes when `color=False`. State encoded in
    glyph+text first, colour as decoration only.
  - `run(root, instream, outstream)` — driver. tty: alt-screen, cbreak,
    `select` on stdin + SIGWINCH wakeup-fd; stat-poll the store file
    (mtime_ns/size/ino), redraw only on change/key/resize. Non-tty:
    print one plain frame, exit 0.
- Colour gate: colour iff `"NO_COLOR" not in env and stdout.isatty()
  and TERM != "dumb"`.
- Lane assignment: task role families (gatherer/analyst→Gather,
  mechanic/builder→Build, auditor/sentinel→Verify, queen→hub) merged
  with `in_flight[].kind`; waves have no kind field (free-text name).
- CLI hook: `gather` verb via `bin/unimatrix` tuple + `harness/cli.py`
  subparser (`--root`, `--session`, `--once`); no provider construction.
  Navigation verbs only — mutations stay with existing CLI verbs (G5.4).

## Glyphs (width-1 codepoints, always paired with text labels)

Queen `♛`, Gatherer `◎`, Mechanic `⚒`, Analyst `◈`, Builder `⬣`,
Auditor `◉`, Sentinel `◐`. Pad/truncate by codepoint count.

Host evidence (Scout B): `_curses` module present, terminfo entries for
xterm-256color/xterm-ghostty/linux/dumb present; runtime TERM not
verified by scout (no shell) — irrelevant, curses rejected on
testability grounds. Frame counting in pty smoke relies on frames being
whole writes (`ESC[H` home per frame).
