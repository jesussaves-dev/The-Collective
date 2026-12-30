# M4 gate — Unimatrix graph + HTML parity

**Verdict: PASS.** Standalone `brain` graph/HTML surface is at parity with
the qualified baseline (`~/collective` @ `ce1404e`, tag
`borg-v1.0.0-qualified`). No production code or vault was written (parity
runs execute copies of each `brain/` tree under tmp roots; production tree
verified clean after every run).

## Evidence

Harness: `tests/test_m4_parity.py` — one deterministic rich fixture
(two projects + shared, cycle, unresolved link, stale note, secret-bearing
note, conflicting facts, ambiguous homonym) built identically under two
tmp roots, one with the baseline `brain/` tree, one with the standalone
tree. Identical CLI sequences on both; exit codes compared; JSON compared
exactly (list order preserved — hub ranking and path steps are
contractual) after replacing the tmp-root path and normalizing the single
wall-clock field (`enrolled_updated`). HTML compared via embedded data
JSON plus mode/network checks.

- **G4.1 Parity — PASS, zero diff.** `index`, `graph-index`
  (plain/`--full`/`--enroll`/`--unimatrix`/`--unpublish`/`--disable`,
  disabled-project no-op), `graph --json` (incl. `--discover`, `--stale`),
  `unimatrix status` (per-project and all), `neighbors/deps/impact`
  (depths, `--discover`, `--stale`), `path`, `gaps` (incl. `--refresh`),
  `hubs` (incl. `--stale`), `map --publish/--disable`: all outputs
  structurally identical between baseline and standalone binaries,
  including stale and disabled cases.
- **G4.2 Incremental correctness — PASS.** One-note edit (link target
  change) → incremental `graph-index` reflects exactly that change;
  `--full` graph JSON equals incremental JSON; `index --full` (unenrolled
  project drops to fail-closed, identically on both) followed by fresh
  `graph-index` reconverges `hubs` exactly.
- **G4.3 Fail-closed publication — PASS.** HTML absent by default and
  after incremental-only updates; created only by explicit publish
  (`graph-index --unimatrix` or `map --publish`), dir mode 0700,
  self-contained (no network refs); `--unpublish` withdraws HTML, keeps
  enrollment, and later incremental indexing does not resurrect it;
  `--disable` (direct and via `map`) removes live HTML; queries on a
  disabled project exit 2 with a diagnostic on both binaries; plain
  `graph-index` on a disabled project is the fail-closed no-op
  `{"disabled":true,"changed":0}`.
- **G4.4 Isolation/secret exclusion — PASS.** Sentinel (credential-shaped
  fake secret) and secret-note path appear in no graph JSON, text output,
  `deps`/`path` output, published HTML, or landing `index.html`;
  cross-project designations never leak (alpha queries carry no
  beta/shared markers and vice versa); INFERRED (`--discover`) edges never
  enter published HTML.
- **G4.5 This record.**

## Production delta

Standalone graph code is a near-verbatim port of the baseline; the only
delta is root parameterization (`configure()`, `UNIMATRIX_ROOT/VAULT/DB`,
`--root/--vault/--db`). No parity divergences were found, so no
`brain/brain.py` changes were needed in M4 Build.

## Known residual (baseline-inherited, non-blocking)

`find_secrets` blind spots for secret shapes without a keyword assignment
(e.g. bare provider tokens, JWTs, `password:` values <4 chars) are
byte-identical in both trees (verified by Sentinel round 2). Hardening
standalone-only would break G4.1 parity; recommended as a coordinated
baseline+standalone task, out of M4 scope.

## Inherited baseline quirks (pinned as-is, not "fixed")

Flag precedence disable > unpublish > publish/enroll (`--full` ignored on
disable/unpublish early returns); `map` publishes via `--publish` while
`graph-index` uses `--unimatrix`; unenrolled `status` fallback lacks
`enrolled_updated`; `--refresh` on an unenrolled project indexes without
enrolling; previously published projects re-publish on plain
`graph-index` (`prev_u`).

## Verification history

- Round 1: reviewer BLOCKED (evidence completeness only — canonical
  list-sorting masking, missing `map --publish`/stale/discover coverage);
  Sentinel CLEAR with P2 residual + P3 scan gaps. All fixed in `69d1c7e`.
- Round 2: reviewer **CLEAR** (conf 0.92), Sentinel **CLEAR**. Remaining
  P3s are coverage breadth (text-mode deps/impact, `--discover` sentinel
  scan, `map --unpublish` dispatch) — proportionate, non-blocking.
- Full suite: **286 passed** (~105s), production tree clean.

## Consumption

Dispatches this cycle: 2 Gather scouts (muse low) + Verify round 1 pair
(hy4-flash:high reviewer, kimi-k3.2-flash:high sentinel) + round 2 pair
(same models) = 6 of 12; no budget exhaustion. Commits: `d9b8984` (Build),
`69d1c7e` (r1 fixes), gate record commit follows.
