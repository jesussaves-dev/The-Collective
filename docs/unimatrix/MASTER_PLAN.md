# Unimatrix Master Plan

Standalone Borg harness at `~/unimatrix`, modelled on the qualified
production baseline `ce1404eb0b5b14ea52a96813909cde8b5e087984`
(tag `borg-v1.0.0-qualified`, `~/collective`). Architecture:
[docs/ARCHITECTURE.md](ARCHITECTURE.md). Provenance: [BASELINE.md](BASELINE.md).
Identity: [README.md](README-standalone.md).

## Global rules — checkpoints, budgets, waves

**Waves.** Every milestone executes as three waves, in order, hub-and-spoke
through the Queen/lead (no peer-to-peer drone loops):

1. **Gather** — read-only reconnaissance: contracts, baselines, inventories.
   No writes except the wave checkpoint.
2. **Build** — implementation against the Gather inventory, one writer per
   disjoint write-path set.
3. **Verify** — independent auditor (vendor family independent of every
   writer) plus the Sentinel (security-reviewer, ZDR Go model) whenever the
   milestone touches gates, secrets, approvals, or lock/state handling.
   Verify runs the milestone's exit gates and records observed evidence.

**Budgets** (inherited from the baseline pure router policy, enforced by
counters in the portable swarm store from M3 on; manually tallied and
recorded in the wave checkpoint before M3):

- Max concurrency 3, clamped to 1..4 (host: 4 cores). One heavy job at a time.
- Per swarm (baseline `RouterState` caps, `router.ts:87-89`): max 12
  dispatches, max 4 failures (circuit breaker trips), max 6 waves,
  failing-model cooldown 15 minutes.
- **Protected dispatch-budget reservations (from M3, enforced in the
  portable swarm store):** the 12-dispatch budget is allocated by wave
  kind — Gather 3, Build 4, Verification 3 (protected), Corrections/
  contingency 2. The verification pool may be spent **only** by
  independent-verification dispatches (auditor, Sentinel, post-correction
  re-checks); Build/Gather dispatches can never draw it, even when their
  own pools are empty. Unused capacity rolls forward deterministically
  by draw order: Build draws its pool then Gather remainder; Corrections
  draws its pool then Build/Gather remainders; Verification re-checks
  draw the verification pool then Corrections/Build/Gather remainders.
  Allocation is configurable per mission in the store (defaults above;
  `verification >= 1` is mandatory — a mission may not configure away
  independent review). Admission is atomic (check + decrement +
  in-flight record under the store `flock`); cancellation refunds the
  origin pool **only if the dispatch has not consumed provider
  resources** (no provider call yet dispatched — once a provider call
  is in flight or completed, the reservation is spent and never
  refunded, keeping accounting accurate); reload after crash preserves
  pools/counters and reconciles stranded in-flight reservations
  deterministically (provider-unstarted → refunded to origin pool;
  started → marked spent; reconciliation itself recorded in the store
  decision log). Exhaustion
  returns a typed denial and requires a checkpoint + wait for budget
  recovery (cooldown/explicit recorded reset) — there is no force/bypass
  path around the verification pool. (Motivating incident: M2's deferred
  independent review, where manual tallying let earlier waves consume
  the whole budget before Verify could dispatch.)
- Per milestone: exactly the three waves above; a failed gate returns the
  milestone to Build (counts as a new dispatch against the wave budget,
  never a silent retry).
- OpenCode Go models only; zero premium selectors. Training-enabled models
  are blocklisted unconditionally.

**Checkpoint on every gate.** Passing *or* failing a gate writes, before any
further work:

1. a `checkpoint` note in the isolated dev vault (objective-linked), and
2. a committed record at `checkpoints/M<n>-gate.md` containing: gate id,
   command(s) run, observed output (counts/exit codes), model selectors
   used, dispatch/failure counters, and pass/fail/blocked verdict.

Evidence is labelled by what produced it (source read, host test, live OMP
session, real hardware). Only observed output counts; unrun checks are
reported as not run, with the reason.

**Global forbidden actions** (every milestone): writing the production
vault/`index/brain.db`/`history.git`; production migration; remote push or
any remote-repo mutation without explicit approval; premium model routing;
the undocumented `session_before_compact` mutable splice without a written
waiver (see ARCHITECTURE boundary table); subagent receipt of recall;
`sudo`/disk-destructive/flashing operations.

---

## M0 — Foundation + characterization

**Scope.** Freeze provenance and characterize every contract the standalone
harness must reproduce, using only the baseline repo read-only. No standalone
feature code in M0. Deliverables: (a) baseline provenance record (exists:
`BASELINE.md`); (b) contract inventory covering the brain CLI subcommands
(`brain/brain.py:2317-2548`), the pure router policy exports
(`omp-extension/borg/router.ts`, zero-I/O per its header), and hook coupling
(`second-brain.ts`, `drones.ts`); (c) documented-compaction proof plan —
test cases achieving recall-exclusion/recovery using only
`session.compacting {context}`, `context {messages}`, `before_agent_start`
(`omp://extensions.md:698-770`), with the `session_before_compact` splice
(`omp://extensions.md:708` documents only `{cancel, compaction}`;
baseline splice at `second-brain.ts:302-309`) listed as forbidden/gated;
(d) isolated vault fixture verification (`fixtures/vault-synthetic/` +
`scripts/seed_dev_vault.sh`); (e) two registries, kept separate: the
project-slug map (`project-registry.json` + gitignored
`project-registry.local.json` override) defining every project slug,
vault-relative path, objective binding form, and store entry type; and the
drone-instance designation registry (`designations.json`, gitignored
`designations.local.json` override) per `docs/DESIGNATIONS.md` §7;
(f) checkpoint discipline procedure used by all later milestones.

**Waves.** Gather: inventory + proof plan drafting. Build: fixture/registry/
checkpoint artifacts only. Verify: independent re-check of inventory
completeness against baseline source.

**Exit / qualification gate** (all observable; recorded in
`checkpoints/M0-gate.md`):

- G0.1 `git -C ~/collective rev-parse HEAD` prints
  `ce1404eb0b5b14ea52a96813909cde8b5e087984` and
  `git -C ~/collective describe --tags` prints `borg-v1.0.0-qualified`.
- G0.2 Contract inventory lists **all 16** top-level brain subcommands
  and **all 8** `unimatrix` sub-subcommands defined in `brain/brain.py`
  `main()`, plus every exported router.ts symbol. The authoritative
  machine-readable list is `docs/inventory.json` (generated by
  `scripts/gen_inventory.py --check`: zero missing, zero extra against
  baseline parsers/exports); `docs/CONTRACTS.md` §3 prose is a summary.
- G0.3 Seeding an isolated copy yields a layout-complete copy: run
  `scripts/seed_dev_vault.sh <tmp>` **and copy `brain/brain.py` to
  `<tmp>/brain/brain.py`** (baseline `ROOT` derives from `__file__`,
  `brain.py:13-15`; without the copy, `doctor` runs against production).
  With `BRAIN_NO_METRICS=1`, `<tmp>/brain/brain.py doctor` (JSON on stdout;
  there is no `--json` flag) reports
  `secret_notes == 0` and `conflicts == []` (exact baseline keys;
  `doctor` always exits 0 and has no broken-links field — link integrity,
  if gated, is a named `health` key). Note `doctor` is a writer
  (`ensure_index`, `brain.py:2531`): it must only ever run against the
  `<tmp>` layout copy. Production-untouched proof is a before/after
  manifest covering vault `*.md`, `index/brain.db`, and `vault/.brain`,
  not `*.md` alone.
- G0.4 Seed-script refusal tests exit non-zero for: target = production
  root, target inside production repo, target inside/ancestor of source vault.
- G0.5 Project registry (`project-registry.json`) validates. Resolution
  rule (tested): a note under `projects/<slug>/` resolves to that slug;
  a vault-root note resolves via its frontmatter `project:` field;
  `BRAIN_PROJECT` overrides cwd inference (baseline `brain.py:116-122`).
  Unmapped cwd resolves to slug `shared` (read) / slug `inbox` (write;
  directory `00-inbox/`, baseline `brain.py:130-133`) with the hint
  surfaced. Every fixture note resolves, and the `unimatrix`
  `objectiveBinding` path exists in the fixture. (Drone-instance
  designations are a separate registry, G0.5b: hex-grammar `internalId`s
  unique, exactly one `borg-queen` and one `seven-of-nine` reserved seat.)
- G0.6 Compaction proof plan enumerates ≥1 test case per documented hook
  (`session.compacting`, `context`, `before_agent_start`), each with a
  sentinel-string assertion, and names the splice as forbidden/gated with
  its waiver conditions. Auditor sign-off recorded in the gate checkpoint.
- G0.7 `checkpoints/M0-gate.md` exists with G0.1–G0.6 observed outputs and
  wave budget counters.

**Dependencies.** None (entry milestone). Baseline repo read access.

**Forbidden.** Any porting/implementation code; any write outside
`~/unimatrix` except isolated temp dirs created by the seed script/tests
(never production paths, HOME-sandboxed in tests); any production-vault
write, including reindex side effects (`doctor` is a writer — layout
copies only, per G0.3).

## M1 — Standalone brain CLI

**Scope.** Port `brain/brain.py` as the standalone, stdlib-only CLI with
parameterized paths: `ROOT/VAULT/DB` resolved flag (`--root/--vault/--db`)
→ env (`UNIMATRIX_ROOT`, `UNIMATRIX_VAULT`, `UNIMATRIX_DB`) → derived layout
(`<root>/vault`, `<root>/index/brain.db`, lock `<vault>/.brain/write.lock`).
`BRAIN_PROJECT` retained; `PROJECT_DIRS` replaced by the M0 project
registry (`project-registry.json` committed defaults + gitignored
`project-registry.local.json`; drone-instance display designations in
`designations.local.json` are a separate concern); brain binary
resolved via `UNIMATRIX_BRAIN_BIN` → sibling → `PATH`. Hidden compatibility
flags preserved byte-for-byte in behaviour: `resume --held/--objective`,
`show --open-objective` (both `argparse.SUPPRESS`). Linux `flock`/`stat`
discipline documented in-repo: per-thread reentrant `LOCK_EX`
(`brain.py:727-738`), metrics sidecar lock, freshness keyed on
`st_ctime_ns/st_size/st_mtime_ns/st_ino`; non-Linux fails closed at startup.

**Waves.** Gather: M0 inventory as the port checklist. Build: single-writer
CLI port (disjoint from any other write set). Verify: parity harness +
concurrency test; Sentinel reviews lock/secret-gate handling.

**Exit / qualification gate:**

- G1.1 Adapted baseline pytest suite (isolated temp roots,
  `BRAIN_NO_METRICS=1`) passes; failures counted and recorded, zero silent
  skips.
- G1.2 Every M0-inventoried subcommand responds to `--help` with exit 0;
  `resume --held <fixture-objective>` and `show --open-objective <path>`
  return the same exit codes/results as the baseline binary run on the same
  fixture.
- G1.3 Parameterization proof: same vault addressed via explicit flags, via
  env vars, and via derived layout all yield identical `doctor` JSON
  (except path fields); no run writes outside the addressed root.
- G1.4 Concurrency: two simultaneous writer processes serialize on the
  vault lock; both notes persist, no partial/corrupt note, lock released on
  exit (including simulated crash holding the lock file).
- G1.5 Rebuild equivalence: delete `brain.db`, `index --full` reproduces
  identical visible-note counts and `doctor` health on the fixture.
- G1.6 `grep -rn '~/collective' ` over standalone sources returns no
  matches (excluding docs/provenance references).
- G1.7 `checkpoints/M1-gate.md` recorded; Sentinel sign-off on lock + secret
  gate.

**Dependencies.** M0 (inventory, registry, fixture).

**Forbidden.** New storage formats or dependencies (stdlib only, no daemon,
no network); silent flag/behaviour changes to hidden compat flags; default
test targets ever resolving to the production vault.

## M2 — Documented compaction + recall lifecycle

**Scope.** Implement recall/compaction recovery for the standalone harness
using **only** documented hooks: `session.compacting` returning
`{context}` (bound objective, last checkpoint, swarm summary as untrusted
reference lines), `context` returning `{messages}` (drop stale/suppressed
owned recall copies provider-side each turn — documented, chains without
rewriting persisted history), and `before_agent_start` (inject fresh recall
for the main agent only; tolerate documented re-entry/retries). Additive-warm
recall with immediate redaction purging (edit/delete/`stale` ⇒ next-turn
removal). Subagents never receive recall.

**Waves.** Gather: execute the M0 proof plan against the installed OMP
version. Build: hook implementation over the M1 CLI. Verify: live-session
sentinel tests; auditor confirms no splice exists in code.

**Exit / qualification gate:**

- G2.1 Code audit: no handler mutates `preparation` arrays or any
  `session_before_compact` payload beyond the documented
  `{cancel, compaction}` return (grep + reviewer attestation in checkpoint).
- G2.2 Live OMP session on an isolated vault with a planted sentinel recall
  string: after a real compaction, the compaction entry contains the
  objective + checkpoint context lines (via documented `session.compacting`).
  Sentinel recall text **may** survive as bounded stale prose in the native
  summary (COMPACTION.md §4.5 acceptance: bounded size/authority/lifetime,
  no secrets); that residue is explicitly allowed, not a gate failure.
  The gate fails only if objective/checkpoint context is missing, or the
  next turn carries a duplicate/unsanctioned owned recall block beyond the
  single fresh `before_agent_start` injection (G2.3). Summary prose itself
  is not strippable by `context` (COMPACTION.md §4.5.3) and is not gated.
- G2.3 Post-compaction recovery: the next main-agent turn shows fresh recall
  for the bound objective (sentinel re-injected via documented hooks);
  a spawned subagent in the same session receives no recall block.
- G2.4 Redaction: marking the recalled fixture note `stale` (or editing out
  the sentinel) removes it from the very next turn's provider-visible
  messages (summary-prose residue excepted per COMPACTION.md §4.5.4 — the
  guaranteed bound is no new injection after redaction); verified by turn
  transcript capture.
- G2.5 Fallback discipline: if any of G2.2–G2.4 cannot be met via documented
  hooks on the installed OMP version, the gate **fails closed** — recorded
  as blocked with the documented-only mitigations attempted (e.g.
  `context`-stage stripping of owned recall *message objects*; summary
  prose residue is handled per §4.5, not by stripping). The splice
  may not be substituted without a written waiver naming the OMP version,
  re-verification steps, and an M6 re-qualification commitment.
- G2.6 `checkpoints/M2-gate.md` with live-session evidence (transcript
  excerpts, sentinel assertions, OMP version).

**Dependencies.** M1 (CLI `resume/search/show` surfaces recall reads from).
M0 proof plan (G0.6).

**Forbidden.** The undocumented mutable splice (gated — see G2.5); persisted-
history rewriting to erase recall; recall injection into subagents; provider-
side compaction assumptions (untested at baseline — must be measured or
reported untested).

## M3 — Borg orchestration

**Scope.** Port `omp-extension/borg/router.ts` pure policy **atomically**
as one unit (no partial adoption), preserving: training-model blocklist;
`strict-go` fail-closed + preset/policy resolution; ZDR-only Sentinel in Go
mode; vendor-independent auditor selection; human-approval gate patterns;
wave validation (disjoint write paths, single heavy job, concurrency clamp
1..4 default 3); budgets (12 dispatches / 4 failures / 6 waves, 15-min
cooldown, quota conserve ≥80% / full ≥98%) including **protected
dispatch-budget reservations** (Global rules): per-kind pools
Gather 3 / Build 4 / Verification 3 (protected, verification-kind
dispatches only) / Corrections 2, forward rollover by draw order,
per-mission configurable allocation (`verification >= 1` mandatory),
atomic admission under the store lock, cancel-refund to origin pool,
typed exhaustion denial requiring checkpoint + budget-recovery wait
(no bypass). Standalone profiles are
OpenCode-Go-only: the baseline hybrid premium sentinel route stays disabled.
Replace branch-entry swarm state (`borg.swarm`) with the portable store
(`<root>/.unimatrix/swarm-state.json`, schema v1, atomic replace under
`flock`): wave counters, in-flight tasks, approvals, writer families.
One-time import from legacy branch entries if present; the store is then
the sole authority.

**Waves.** Gather: router symbol-by-symbol equivalence table (from M0
inventory). Build: atomic policy port + store. Verify: adapted baseline
router/command tests, invariant-by-invariant checklist, live strict-go
mission on an isolated vault; Sentinel approves gate handling.

**Exit / qualification gate:**

- G3.1 Adapted baseline node suites (router + borg commands) pass against
  the standalone port; equivalence table shows every baseline export present
  with identical semantics on the shared test vectors.
- G3.2 Invariant tests, one named test each, all passing: training model
  never emitted; strict-go never emits non-Go even under `--escalate`/quota
  exhaustion; Sentinel Go routes ⊆ ZDR set; auditor family ∉ writer
  families; approval patterns block dispatch (`git push --dry-run` fixture
  included); overlapping wave paths rejected; heavy-job singularity;
  budget counters trip at 12 dispatches / 4 failures.
- G3.3 Live strict-go mission (isolated vault): over-concurrency spawn is
  blocked deterministically; approval-gated task blocks until approved;
  decision log contains zero non-Go and zero premium selectors; counters in
  the portable store match the decision log exactly.
- G3.4 Recovery: kill the session, delete/ignore any branch entries —
  swarm state (wave, counters, pending approvals) restores from
  `swarm-state.json` alone; corrupt/truncated store fails closed with a
  diagnostic, never silently resets counters.
- G3.5 `checkpoints/M3-gate.md` recorded with decision-log excerpt and
  invariant-test list.
- G3.6 Budget-reservation tests, all passing: per-pool exhaustion denies
  deterministically with a typed result; a Build/Gather dispatch is
  denied when only verification capacity remains (dev never consumes
  protected verification capacity, no force flag exists); rollover draw
  order verified (unused Gather serves Build, unused Build serves
  Corrections, unused Corrections serves verification re-checks);
  per-mission reallocation respected and `verification: 0` config
  rejected; verification exhaustion sets the checkpoint-and-wait state
  (denial recorded in store) rather than admitting or dropping silently.
- G3.7 Reservation concurrency/cancellation/recovery tests, all passing:
  N concurrent dispatch attempts against a pool of k admit exactly k
  (atomic check-and-decrement under `flock`, no overdraw, no lost
  update); cancelling a dispatch **before any provider call** refunds
  its origin pool and a subsequent dispatch succeeds, while cancelling
  after provider dispatch does **not** refund (reservation spent —
  accurate accounting, no free retries); kill + reload from
  `swarm-state.json` mid-flight preserves pools and counters with no
  double-spend, and stranded in-flight reservations reconcile
  deterministically on load (unstarted → refunded to origin pool,
  started → spent), with the reconciliation recorded in the store
  decision log.

**Dependencies.** M1 (CLI), M2 (compaction summary carries swarm line from
the store). M0 inventory. M2's deferred independent review must return
CLEAR before M3 Build begins (budget reservations exist precisely so
verification capacity cannot be consumed before that review runs).

**Forbidden.** Partial/cherry-picked policy port; premium or non-Go routes
in standalone profiles; branch entries as state authority; peer-to-peer
drone loops (hub-and-spoke only).

## M4 — Unimatrix graph + HTML parity

**Scope.** Port the graph surfaces of the M1 CLI to standalone parity:
`graph-index` (incremental, `--full`, `--enroll`, `--unimatrix`,
`--unpublish`, `--disable`), `graph`, and `unimatrix {status, map,
neighbors, deps, impact, path, gaps, hubs}` over the SQLite graph
projection, on the standalone parameterized root. Single-project isolation
and secret exclusion are invariants, not options.

**Waves.** Gather: baseline vs standalone output contract per subcommand.
Build: graph port on top of M1 storage. Verify: parity harness against the
baseline binary on identical fixture copies; isolation/leak tests.

**Exit / qualification gate:**

- G4.1 Parity: for the synthetic fixture, `neighbors/deps/impact/path/
  gaps/hubs/status` JSON output matches the baseline binary's output
  (order-insensitive structural equality), including stale/disabled cases.
- G4.2 Incremental correctness: edit one fixture note → incremental refresh
  reflects exactly that change; `index --full` and incremental paths converge
  to identical graph JSON.
- G4.3 Fail-closed publication: HTML map absent by default and after
  incremental-only updates; exists only after explicit `--publish`;
  `--unpublish` withdraws HTML but keeps enrollment; `--disable` makes
  queries fail closed (non-zero exit, diagnostic) and removes HTML.
- G4.4 Isolation: cross-project and shared-note leakage tests return zero
  leaked designations; secret-bearing fixture notes never appear in graph
  JSON or HTML (sentinel scan).
- G4.5 `checkpoints/M4-gate.md` with parity diff summary (zero-diff or
  itemized waivers) and publication-state evidence.

**Dependencies.** M1 (storage/CLI). Independent of M2/M3.

**Forbidden.** HTML publication as a side effect of indexing; network
fetches in generated HTML (private, offline, self-contained); cross-project
queries "for convenience".

## M5 — Command-center terminal experience

**Scope.** Presentation layer only, over M1–M4 surfaces. A visually
impressive, Borg-cohesive terminal: Queen hub-and-spoke topology at the
centre; per-role drone glyphs/hues (Gatherer/Mechanic/Analyst/Builder/
Auditor/Sentinel/Queen distinguishable by glyph **and** colour); wave lanes
Gather → Build → Verify with in-flight/blocked/done states; budget and
concurrency gauges fed from the portable swarm store; an unmissable
approval-blocked indicator; bound-objective header and a recall-provenance
strip naming currently injected designations; keyboard-first verbs mirroring
`/collective`, `/unimatrix`, `/assimilate`, `/drones`. Minimum usable size
80×24; `NO_COLOR` and non-colour encodings fully legible. The rendering
library/mechanism is chosen in the Gather wave and recorded as a checkpoint
decision before Build begins.

**Waves.** Gather: identity/rendering decision + fixture state design. Build:
terminal views over read-only store/CLI snapshots. Verify: snapshot/golden
render tests + pty smoke + visual review by an auditor who did not build it.

**Exit / qualification gate:**

- G5.1 Golden renders: fixed fixture state renders (80×24 and 160×48)
  contain the hub, all three wave lanes, budget counters equal to the store
  values, and every role glyph; with a seeded pending approval, the
  approval-blocked indicator is present in both colour and `NO_COLOR`
  renders.
- G5.2 Resize/pty smoke: launching under a pty at 80×24, resizing, and
  quitting via keyboard exits cleanly with no terminal corruption markers
  in the captured output; frame redraws occur only on state-change events
  (asserted from the pty/test harness event count).
- G5.3 Safety: secret sentinel present in the fixture vault never appears
  in any rendered frame; recall strip shows designation + status only
  (no instruction-shaped vault text rendered as chrome).
- G5.4 Read-only presentation: rendering performs zero writes to vault and
  swarm store (store/vault hash manifests identical before/after a full
  navigation session); mutations occur only through CLI/orchestration verbs.
- G5.5 Visual review checkpoint: terminal capture (text snapshot + reviewer
  notes) filed in `checkpoints/M5-gate.md`; reviewer attests the identity
  reads Borg-cohesive (role glyphs, hub topology, wave lanes) rather than a
  recoloured generic dashboard.
- G5.6 `checkpoints/M5-gate.md` recorded.

**Dependencies.** M3 (swarm store + budgets), M4 (graph status), M1/M2
(objective/recall surfaces). M5 is the last feature milestone.

**Forbidden.** Presentation-layer writes to vault/store; colour-only state
encoding; mouse-only interactions; any network fetch; hiding approval or
budget state behind navigation.

## M6 — Qualification / cutover-readiness

**Scope.** Full qualification of the assembled harness and a
cutover-readiness dossier. **Cutover itself is out of scope**: no production
migration and no remote push occur in M6. Deliverables: complete regression
evidence, independent security + routing audits, one live end-to-end
Go-only mission, production-untouched proof, a written cutover plan
(steps, approvals required, rollback = remain on the production baseline),
and an explicit approval request packet.

**Waves.** Gather: assemble baseline-vs-standalone evidence map. Build:
run/repair only against gate failures (new dispatches counted). Verify:
independent auditor + Sentinel; Queen reviews the dossier.

**Exit / qualification gate:**

- G6.1 Full adapted suites green: Python CLI suite + node router/borg suites
  + M2/M4/M5 gate harnesses re-run end-to-end; test counts recorded and ≥
  the 196-test baseline coverage for ported behaviour, zero silent skips.
- G6.2 Live end-to-end mission on an isolated vault (strict-go): Gather →
  Build → Verify waves complete; a compaction occurs mid-mission and recall
  + swarm state recover via documented hooks/store; an approval-gated task
  blocks and clears only on approval; total decision log shows zero
  training-model, zero non-Go, zero premium selectors; dispatch/failure
  budgets respected.
- G6.3 Independent audits closed: Sentinel (security) and vendor-independent
  Auditor findings from M1–M5 all resolved or explicitly waived with
  rationale in the dossier; no open high findings.
- G6.4 Production untouched: `sha256` manifest of production vault `*.md`
  files and `history.git` HEAD identical before/after the entire M6 run;
  no writes to production `index/brain.db` (mtime/hash recorded).
- G6.5 Dossier at `checkpoints/M6-gate.md` plus cutover plan: migration
  preconditions, exact approval needed, verification queries on the target,
  and rollback steps. Exit state is **cutover-ready, not cut over** — the
  approval request is the final artifact.
- G6.6 Undocumented-splice audit: final codebase contains no
  `session_before_compact` array mutation, or a waiver (per G2.5) is filed
  and its conditions verified as part of this gate.

**Dependencies.** M1–M5 all gated. Explicit human approval is a dependency
of any post-M6 cutover, not of M6 itself.

**Forbidden.** Production migration; remote push/creation; modifying the
production repo in any way; marking M6 passed with unrun gates (blocked is
an acceptable, checkpointed verdict — silent pass is not).

---

## Sequencing

```
M0 ──► M1 ──► M2 ──┐
      │      └────► M3 ──┐
      └────► M4 ────────┼──► M5 ──► M6
```

M2 and M4 may proceed in parallel after M1 (disjoint write paths: hooks vs
graph surfaces). M3 depends on M1+M2; M5 depends on M3+M4; M6 depends on all.
Each arrow is a hard gate: the downstream milestone's Gather wave does not
start until the upstream `checkpoints/M<n>-gate.md` records a pass.

## Assumptions recorded by this plan

- Path-parameterization names (`UNIMATRIX_ROOT/VAULT/DB`,
  `UNIMATRIX_BRAIN_BIN`, flags `--root/--vault/--db`) are this plan's design
  decision (baseline has no such env vars); M1 may rename only before its
  gate, with the checkpoint recording the final names.
- Portable swarm store location/format (`<root>/.unimatrix/swarm-state.json`,
  schema v1, atomic replace under `flock`) is a plan decision, revisable in
  M3 Gather by checkpointed amendment before Build.
- Two registries, kept separate: the project registry
  (`project-registry.json` + gitignored `project-registry.local.json`,
  replacing `PROJECT_DIRS`) and the drone-instance designation registry
  (`designations.json` + gitignored `designations.local.json`, display
  designations only). Both overrides are in the scaffold `.gitignore`.
- Standalone profiles disable the baseline hybrid premium sentinel route;
  "Go only, no premium" is treated as a hard constraint, so ZDR Go routes
  are the Sentinel ceiling.
- The M5 rendering mechanism is deliberately not named here; Gather must
  decide and checkpoint it. The M5 gates constrain observable behaviour
  (renders, redraws, read-only property), not the library choice.
