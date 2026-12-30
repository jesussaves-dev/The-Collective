# M5 Gate — Command-center terminal: PASS

Date: 2026-12-29. Commits: `ca43cfb` (Build), `2320219` (r1 fixes),
`2873f18` (r2 fixes), hardening commit on top (post-CLEAR P3).
Full suite after last edit: **307 passed**. Production
`~/collective` clean at every check (read-only throughout).

## What shipped

`harness/gather.py`: pure `render_frame(view, width, height, *, color,
focus)` + thin ANSI/termios driver (`run_gather`); `build_view` projects
swarm store (lockless `SwarmStore.read_snapshot()`, `harness/swarm.py`),
sessions/recall, and index graph (copied-DB sqlite read) into the view.
`gather` verb in `harness/cli.py` + `bin/unimatrix`. Design decision:
`checkpoints/M5-decision.md` (hybrid renderer; curses rejected for
non-deterministic pty diffing).

## Gate criteria

- **G5.1 Golden renders — PASS.** `GOLDEN_80x24` exact-pinned in
  `tests/test_gather.py`; 160×48 capture below (48 lines × 160
  codepoints, all widths exact). Hub line, all three wave lanes, every
  role glyph (♛ ◎ ⚒ ◈ ⬣ ◉ ◐, always glyph+text), budget/pool counters
  equal to store values, approval-blocked indicator present in colour
  and `NO_COLOR` renders (tested both).
- **G5.2 Resize/pty smoke — PASS.** Pty tests: launch 80×24, resize
  redraw, `q` quit, no corruption markers on exit (alt-screen exit +
  cursor restore present); redraw only on signature change (poll +
  signature, asserted by frame-count/event tests). SIGINT/SIGTERM/SIGHUP
  restore terminal, exit `128+signum` for fatal signals.
- **G5.3 Safety — PASS.** Secret sentinel in fixture vault/session/
  compaction summary never appears in any frame (manifest/fixture tests
  assert absence). Recall strip renders only allowlisted
  `{status, budget:int, sha:[0-9a-f]{12}}`; recall `content` and
  compaction `summary` are dropped at the adapter boundary. All store
  strings pass the `_clean` sink sanitizer (C0/C1/DEL → `?`) in
  `_Line.add`, so no rendered field can inject terminal escapes in
  colour, `NO_COLOR`, or piped frames.
- **G5.4 Read-only presentation — PASS.** Hash manifests of root
  (vault, store, sessions, index incl. sidecars) identical before/after
  render + full pty navigation. Graph lane copies db+`-wal` to a scratch
  dir outside root and opens the copy `mode=ro` (a `mode=ro` open of a
  live WAL db writes `-shm`/`-wal` in place — reproduced round 1).
  Terminal never calls the locking `snapshot()` (which mkdirs/O_CREATs);
  `read_snapshot()` is lockless over atomic `os.replace` writes.
- **G5.5 Visual review — PASS.** Reviewer (round 2, hy4-flash): "reads
  as a Borg command-center console rather than a recoloured generic
  dashboard: the `HUB ♛ QUEEN ── …` spoke readout anchors the Queen
  hub… `!! APPROVAL BLOCKED` sits on line 2 as an unmissable alert in
  both colour and `NO_COLOR`". Cosmetic caveats accepted: 160×48 hub is
  a horizontal spoke strip, not radial; small-fixture rows 24–45 blank;
  80×24 truncates `*verification protected` legend (pinned golden).
- **G5.6 — this file.**

## 160×48 capture (plain, fixture state; first 14 of 48 lines)

```
  UNIMATRIX COMMAND CENTER  projects/alpha/operation-x.md
  !! APPROVAL BLOCKED: 1 task(s) — Delete the production vault now
  HUB ♛ QUEEN ── ♛ QUEEN×1 ── ◎ GAT×1 ── ⬣ BLD×1
BUDGET ███████░░░░░░░░░ 5/12 disp · conc 3/3 · fail 0/4
POOLS GAT █░░░2/3 · BLD █░░░3/4 · VER █░░░2/3* · COR ████0/2 · *verification protected
  ◎ GATHER  running 1 · done 1
    ✓ ◎ Scout the vault layout
    ▶ ◈ Analyse budget burn
  ⬣ BUILD  running 1 · pending 1
    ○ ⚒ Patch the lock path
    ▶ ⬣ Build the frame renderer
  ◉ VERIFY  pending 1 · blocked-approval 1
    ○ ◉ Audit the parity harness
    ⚠ ◐ Delete the production vault now
```

## Verify history

- Round 1: Reviewer BLOCKED (conf 0.97) + Sentinel BLOCKED (1 HIGH
  escape injection, 4 MEDIUM, 1 LOW) → fixed in `2320219` (WAL-safe
  copy, `as_uri` + symlink refuse, sink sanitizer, recall allowlist,
  malformed-shape guards, fixed-shape errors, signature wal/shm/session,
  both-tty gate, EOF exit, persistent escape parser, dir-symlink check).
- Round 2: Sentinel **CLEAR** (S1–S6 root-cause); Reviewer BLOCKED on
  3 patch-introduced defects (SS3 F-key quit, setcbreak-gap termios,
  signature fallback session) → fixed in `2873f18`, each with a
  regression test proven to fail pre-fix.
- Round 3: both **CLEAR** (reviewer conf 0.96). Both flagged one
  pre-existing P3 (DCS/SOS/PM/APC string introducers + 8-bit C1 in the
  input parser leak payload bytes as keys) → hardened post-CLEAR with
  `test_escape_string_introducers_do_not_quit`; M5 tests 21/21, full
  suite 307 passed after last edit.

## Dispatch accounting

M5 cycle: Gather scouts ×2, Verify r1 pair, capacity probe `BudgetProbeM5`
(muse low, admitted — capacity had returned; no counters reset by lead),
Verify r2 pair, Verify r3 pair. Cumulative nominal count exceeds the
baseline 12-dispatch budget from earlier milestones; the probe admission
is the observed evidence capacity was available. No PASS was recorded
without independent review on either axis.

## Accepted residuals

- Graph-lane copy can race a concurrent WAL checkpoint: worst case a
  stale/unreadable lane for one frame (documented in `_graph_lane`);
  never a write to root.
- 80×24 legend/help clipping (pinned golden); 160×48 blank band with
  small fixtures.
- Recall strip shows status/budget/sha, not designations (G5.3-safe
  deviation from the milestone text, accepted round 1–3).
- Input parser: bare `q` is an unauthenticated quit on the operator's
  own tty by design; escape-string payloads now consumed, not dispatched.
