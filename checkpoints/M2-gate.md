# M2 gate record — Operation Unimatrix 01

Date: 2026-12-29. Verdict: **PASS (lead-verified); independent review
DEFERRED** — swarm dispatch budget exhausted (12/12), reviewer dispatch
refused twice. Independent review is a hard precondition for M3 Build.

## Delivered (documented interfaces only, no splice)

| Documented hook | Standalone equivalent |
|---|---|
| `session.compacting {context, preserveData}` | `harness/recall.py::compact_session` — `<`-escaped JSON context line (objective, checkpoint ≤200 chars, swarm line); namespaced `unimatrix.objective/checkpoint/swarm` preserveData (checkpoint stored truncated); provider failure degrades to marker, never blocks |
| `context {messages}` | `agent.build_messages` — post-compaction tail: latest owned recall survives only; all owned recall dropped when suppressed/empty |
| `before_agent_start` | `agent._apply_recall` at turn start — REFERENCE ONLY wrapper, SHA dedupe, held `BUDGET:SHA256` reuse (brain.resume semantics preserved by port), failure/no-notes → suppressed (never replays stale), `revive=True` appends nothing and returns `""` |

Forbidden `session_before_compact` splice: not used anywhere; compaction
is append-only (raw JSONL bytes prefix proven unchanged in test).
Accepted §4.5 residue: sentinel may remain in raw log / summary prose;
next fresh injection supersedes and prompt-view sentinel count is
exactly 1 post-compaction (tested).

## Evidence (observed)

- Full suite: **224 passed** (166 adapted baseline + 42 runtime + 16 M0),
  0 skips. 7 new M2 sentinel tests: preserveData+escape+immutability,
  degrade-on-failure, post-compaction exactly-once + revive,
  dedupe/held, redaction latest-wins zero-sentinel, suppression,
  CLI compact subcommand.
- Lead self-check probe caught + fixed: preserveData checkpoint was
  stored untruncated (context line was truncated). Re-probe PASS.
- Production `~/collective`: `git status` clean at commit time.

## Resource consumption (actual)

- M2 Gather: 3 scouts dispatched → **all failed: swarm budget 12/12**
  (no results consumed). Gather done inline by lead (docs + source reads).
- M2 Build: lead only (no builder dispatch — budget exhausted).
- M2 Verify: independent reviewer dispatch attempted twice → refused
  (budget). Lead self-checks substituted; **review deferred, required
  before M3 Build** (recorded in Collective objective next step).
- No premium models; zero network calls (fake transports throughout).

## Honest limits

- Summarizer is provider.complete over prompt view (local lane only);
  provider-native compaction lanes remain untested/gated (§6.3).
- Warm-recall set simplified to latest-only (stricter than baseline
  §4.5 bound 1).
- `CompactionResult`/splice gates (G2.5) unchanged: still forbidden.

## Follow-up 2026-12-29 (budget-reservation requirement + review retry)

- User requirement adopted into M3 (commit `0899ae2`): protected
  dispatch-budget reservations — Gather 3 / Build 4 / Verification 3
  (protected) / Corrections 2, forward rollover by draw order,
  per-mission configurable (`verification >= 1` mandatory), atomic
  admission in the portable swarm store, cancel-refund, typed
  exhaustion denial → checkpoint + wait. Gates G3.6/G3.7 added.
  Production harness untouched; M2 qualification uninterrupted.
- Deferred M2 independent review re-dispatched (reviewer + Sentinel,
  axes: redaction across compaction summaries / raw session logs /
  session restoration): **both refused at execution — swarm dispatch
  budget still exhausted (12/12)**. State remains checkpoint-and-wait;
  review stays a hard precondition for M3 Build. No bypass attempted.
- Resume attempt 2026-12-29 (user-directed probe, no manual counter
  reset): single scout capacity probe → refused at execution (12/12).
  Cooldown has not restored capacity. Checkpoint-and-wait continues;
  M3 plan refined meanwhile (refund only before provider consumption;
  stranded-reservation reconciliation on reload — G3.7).
- Resume attempt 2 (user re-issued): scout probe again refused
  (12/12; harness now suggests `/drones stop` or a new swarm — a manual
  reset, not performed per instruction). Wait state unchanged.
- Resume attempt 3: capacity recovered (scout probe completed). Budget
  recovered externally; no manual reset by lead.

## Round 2 — independent review completed (2026-12-29)

Round-1 verdicts: reviewer **BLOCKED** (1 P1 + 2 P3), Sentinel
**BLOCKED** (3 P2 + 5 P3). All fixed at root cause in commit `957aef0`
plus two follow-up P3 hardening fixes (cold-load lock + partial-module
eviction in `_load_brain_module`; `customType` ownership filter in
`last_recall`):

| Finding | Fix |
|---|---|
| P1/P2-1 post-compaction unchanged recall dropped | `last_recall` stops at compaction boundary; fresh exactly-once injection |
| P2-2 no-resolver re-serves stored recall | `serve_owned_recall=False` drops all owned recall; `run_agent` wires resolver presence |
| P2-3 brain module state leak | explicit-path private module load, no `sys.path`/`sys.modules['brain']`, lock-serialized configure+resume |
| P3 objective shadow / held-budget / metrics-on-held / customType / symlink TOCTOU | bound objective honored; held only at matching budget; `if record:` guard; ownership filter; `O_NOFOLLOW` + symlinked-dir refusal |

Round-2 verdicts: reviewer **CLEAR** (2 new non-blocking P3s, both
fixed after review), Sentinel **CLEAR** (security axis; 2 non-blocking
hardening notes recorded). Axes A/B/C verified in both rounds.

Evidence: full suite **230 passed** after round-1 fixes (166 baseline
adapted + 48 runtime incl. 6 round-2 regression tests + 16 M0);
runtime suite 48 passed after the two P3 follow-up fixes. Production
`~/collective` clean throughout (read-only reference).

Resource consumption this recovery cycle (actual): 1 scout probe +
2×2 review dispatches = 5 dispatches; lead-inline Build fixes (0
builder dispatches); models: muse-ember-1.1 (scout), hy4-flash:high
(reviewer), kimi-k3.2-flash:high (Sentinel) — strict-go, no premium.

**M2 verdict: PASS (fully qualified, independently reviewed).**
M3 entry precondition satisfied.
