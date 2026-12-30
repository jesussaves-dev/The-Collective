# Contracts — extraction inventory, top risks, and atomic safety invariants

Operation Unimatrix M0. Baseline: `~/collective` @
`ce1404eb0b5b14ea52a96813909cde8b5e087984`, tag `borg-v1.0.0-qualified`
(preserved untouched; qualification and §5 reference-baseline summary at
`~/collective/docs/BORG_SYSTEM.md:88-110`). Companion docs:
[`DESIGNATIONS.md`](DESIGNATIONS.md), [`COMPACTION.md`](COMPACTION.md).

Assumptions: **OpenCode Go only** in all routing assumptions (baseline hybrid
premium routes exist in the pure policy but are out of M0 scope — §3 note),
isolated vault copies only, no production migration, no remote push.

## 1. Classification scheme

| Class | Meaning | M0 rule |
|---|---|---|
| **PUBLIC** | The harness's own contract, extracted from baseline code we own. The standalone repo commits to preserving behaviour (or explicitly versioning a break). | Port as-is; behaviour changes are deliberate, tested contract changes. |
| **DOC-INTERNAL** | An OMP-owned interface that is **documented** in `omp://` docs. We may depend on the documented surface only. | Depend on documented fields/returns only; re-verify on OMP upgrade. |
| **UNDOC-OMP** | Behaviour that works on the pinned baseline build but is **not documented**. | **Forbidden in M0** (or gated per [`COMPACTION.md`](COMPACTION.md) §6); never a load-bearing dependency. |

Unknowns are tagged `[INFERENCE]`. Line ranges are baseline file:line at the
tag above.

## 2. `brain/brain.py` — storage & CLI contract (PUBLIC)

Stdlib-only Python CLI over canonical Markdown vault + rebuildable SQLite
FTS5/graph projections (`docs/BORG_SYSTEM.md:106`). Extraction inventory:

| Baseline lines | What | Contract extracted |
|---|---|---|
| `brain/brain.py:13-16` | `ROOT = parent.parent`, `VAULT`, `DB = index/brain.db`, `LOCK = vault/.brain/write.lock` | **Layout-isolation contract**: a root containing `brain/`, `vault/`, `index/` is a complete, copyable instance. Baseline suites isolate by layout + `BRAIN_NO_METRICS=1`; there is **no `BRAIN_HOME`/`BRAIN_VAULT` env var at baseline** (`../BASELINE.md`). M0 relies on layout for isolated vault copies; parameterising root explicitly is an M1 change and must default to this layout. |
| `brain/brain.py:17-28` | `PROJECT_DIRS` repo→project map | Deployment data, not mechanism. Note: `unimatrix` (this repo) is **absent** from the map; there is no baseline config file to edit — standalone seeding sets `BRAIN_PROJECT=unimatrix` and/or registers the slug in `project-registry.json`, otherwise new-repo notes land in `inbox`/`shared` per the `infer_project` fallback below. Never edit production. |
| `brain/brain.py:116-122` | `infer_project()`: `BRAIN_PROJECT` env → cwd path parts → `unmapped="shared"` | PUBLIC resolution order. Preserve exactly; the env override is the supported per-repo pin. |
| `brain/brain.py:272-347` | `connect()`: FTS5 table (`porter unicode61`), graph-state tables, `notes/chunks/links/stamps/evidence/traits`, `visible` view (conflict/stale/external effective-status derivation), dirty triggers | **Derived-index contract**: SQLite is rebuildable from Markdown (`index --full`); conflict derivation (same-title / same-claim-value in one project, `basis` scoping) is behaviour, not storage detail. Drops/migrations of *derived* tables are safe; the Markdown + `history.git` are canonical. |
| `brain/brain.py:446-489` | `_stat_map/_write_stamp/_stamp_current` fast path + authoritative `index_current()` (ctime_ns comparison) | Freshness contract: equal-size preserved-mtime edits and renames/deletes must still miss the fast path via ctime; on any stamp mismatch, fall through to the authoritative check. Porting the stamp shortcut without the authoritative fallback breaks rename/delete detection. |
| `brain/brain.py:720-812` | `WriteLock` (per-thread reentrant `flock`), `atomic_write` (tmpfile + fsync file + fsync dir + `os.replace`), local history (`history_dir`, `_git` with scrubbed env, `history_changes`, `record_history`) | **Atomicity + provenance contract**: writes are atomic and lock-serialised; history commits exact scanned bytes to a private local `history.git`; a note with a suspected secret is skipped and keeps its last clean version; no remote. All three move together (§5). |
| `brain/brain.py:1614-1632` (+ schema continuation) | Graphify projection: `graph_notes/graph_names/graph_refs`, `graph_back` index, `graph_forget` trigger; unresolved keys kept, never guessed | Unimatrix relationship contract: links are not facts; unresolved destinations stay unresolved (a new file may resolve or ambiguate later). Single-project isolation and secret exclusion enforced at query layer (`docs/BORG_SYSTEM.md` §2). |
| `brain/brain.py:2317-2548` | `main()`: argparse CLI — `remember, search, index, graph-index, graph, unimatrix {status,map,neighbors,deps,impact,path,gaps,hubs}, list, show, update, checkpoint, capture, triage, resume, doctor, feedback, metrics` | **CLI contract**: subcommand set, flag shapes (`--budget`, `--project`, `--json`, `--stale`, `--refresh`, bounds `1<=depth<=3`, `1<=max-depth<=4`, `0<=limit<=100`), exit code `2` on validation/graph errors and not-found `show`, REFERENCE ONLY framing on `show`. Extension tools shell out to this CLI (`resume`, `capture`, `checkpoint`, `feedback`); changing flags breaks the extension. |

Supporting invariants elsewhere in the same file, extracted as PUBLIC
because §5's atomic move depends on them: secret patterns + credential
assignment detection (`find_secrets`, `brain.py:90ff` region), triage
gate outcomes (save-new / update-existing / review-conflict /
skip-duplicate), conflict preservation, in-place `checkpoint: true`
updates with `history.git` provenance (`docs/BORG_SYSTEM.md:106`).

## 3. `omp-extension/borg/router.ts` — pure routing & safety policy (PUBLIC)

Zero-I/O, zero-side-effect policy engine (`router.ts:1-10`); the standalone
harness port is a copy-plus-tests, never a rewrite-with-drifting-semantics.

| Baseline lines | What | Contract extracted |
|---|---|---|
| `router.ts:1-10` | Header invariants 1–5: no training models; `strict-go`/preset `opencode-go` fail-closed; Sentinel ZDR in Go mode; Auditor vendor-family independence; approval gate for destructive actions | The five invariants are the module's public promise; any port that relaxes one is a contract break (§5). |
| `router.ts:16-27` (MODELS table, region) | Verified Go lineup constants with allowance/retention annotations | Data contract, time-sensitive: [INFERENCE] re-verify lineup/retention on the pinned date before M0 reliance; annotation dates in-file (2026-12-29) are the freshness marker. Hybrid premium constants (`CLAUDE_SONNET/OPUS`, same table) are **out of M0 scope** under the Go-only assumption — porting the table does not licence premium routing in `strict-go`/Go modes (§5, invariant 2). |
| `router.ts:27-30` | `TRAINING_MODELS` blocklist (`beam-contributor`, `iceman-contributor-free`) | Unconditional block, including bare model-id forms (`TRAINING_MODEL_IDS` check, `router.ts:200ff` region). Zero training-enabled models, ever. |
| `router.ts:45-85` (region) | `DroneRole`, `SwarmPolicy`, `AGENT_TO_ROLE`, `WRITER_ROLES`, quota/concurrency/budget defaults (`CONSERVE_AT=0.80`, `FULL_AT=0.98`, concurrency default 3 / host max 4, dispatches 12, failures 4, waves 6) | Role taxonomy + defaults. `AGENT_TO_ROLE` is the kind→seat map used by [`DESIGNATIONS.md`](DESIGNATIONS.md) §4.1. |
| `router.ts:179-256` | `bare/familyOf/modelIdPart`, `isTrainingModel`, `isUnsafePattern`, `isSafeGoModel`, `isZdrGoModel`, `quotaMode`, `resolveRole`, `effectivePolicy`, `dedupeModels` (start of `routeDrone`) | Selector hygiene: `:level` stripping, vendor-family derivation, wildcard/unqualified-pattern rejection, Go-prefix + no-training safety, ZDR membership. `effectivePolicy`: preset `opencode-go` **always** forces `strict-go`. |
| `router.ts:274-413` | `routeDrone` body: dispatch-budget and failure circuit-breaker blocks, cooling-model skip, quota conserve/limit behaviour, Sentinel ZDR filter, Queen distinct-family-from-lead, Auditor independent-family-from-writers | Routing decision contract, including **blocked-with-reason** results (`{ blocked, model: [] }`) rather than silent fallbacks. Auditor independence is from *every writer in the session/swarm* (`noteWriterModel`); Sentinel never receives non-ZDR Go models in Go mode. |
| `router.ts:422-524` | `ApprovalGate` + `APPROVAL_RULES` + `checkApprovalGate`; `WaveTask/WaveValidation`; `pathsOverlap`; `validateWave`; `clampConcurrency` | Approval-barrier contract: git push/merge, destructive git, force-push, remote publish/deploy, `rm -rf`-class removal, `sudo`/`dd`/block-device, destructive delete/drop patterns each yield named reasons. Wave contract: concurrency clamped `1..4`, ≤1 heavy job, disjoint writer path ownership. `WaveTask.agentName` (line 474) records OMP **kind** — maps to `agentKind` in [`DESIGNATIONS.md`](DESIGNATIONS.md) §7, never to display designation. |

## 4. Hook coupling — `drones.ts` / `second-brain.ts` (DOC-INTERNAL, one UNDOC-OMP)

The extension mixes documented OMP lifecycle hooks with harness policy.
Classification is per-mechanism, not per-file:

| Baseline site | Mechanism | Class | Notes |
|---|---|---|---|
| `second-brain.ts:266-269` | `session_start/switch/branch/tree` → restore binding + swarm | DOC-INTERNAL | Session events documented (`omp://hooks.md:120-138`). Recovery path for crash/compaction/model-switch. |
| `second-brain.ts:302-309` | `session_before_compact` in-place splice of `preparation` message lists | **UNDOC-OMP — forbidden in M0** | See [`COMPACTION.md`](COMPACTION.md) §4.4–§5. Baseline limitation 2 (`docs/BORG_SYSTEM.md:97`). |
| `second-brain.ts:311-327` | `session.compacting` → `{ context: [JSON line] }` | DOC-INTERNAL | `omp://extensions.md:698-770`; merge/skip rules in [`COMPACTION.md`](COMPACTION.md) §1. |
| `second-brain.ts:344ff` | `context` → `{ messages }` recall filtering | DOC-INTERNAL | `omp://extensions.md:798-857`: replacements chain without rewriting persisted history. |
| `second-brain.ts:489ff` | `before_agent_start` → recall custom message; early return on `"revive"`; never mutates `systemPrompt` | DOC-INTERNAL | Re-entry/`"revive"` semantics: [`COMPACTION.md`](COMPACTION.md) §1, §4.3. |
| `drones.ts:788ff` | `tool_call` capture of `task` payloads keyed `${callId}:${itemIndex}`; concurrency pre-check | DOC-INTERNAL | `tool_call` documented (`omp://extensions.md:798-857`); `parentToolCallId` semantics ibid. Baseline binding key for spawns. |
| `drones.ts:887ff` | `before_subagent_spawn` → `{ model, note }` or `{ block, reason }`; synchronous check-and-reserve critical section; fail-closed on unrecorded spawns | DOC-INTERNAL | Documented at `omp://extensions.md:847` (fires once per child, carries `agent`, patterns, optional `spawnKey`, `parentToolCallId`+`itemIndex`). **Presence of `spawnKey` is optional** — [INFERENCE] until probed; baseline code correctly binds without it. Returns `undefined` when no swarm is active (non-interference). |
| `drones.ts:641` | `pi.appendEntry("borg.swarm", …)` branch-local persistence | DOC-INTERNAL | Branch entry store is the documented persistence-style mechanism used by baseline; restore via the session/branch hooks above. [INFERENCE: exact `appendEntry` contract surface per OMP version — re-verify on upgrade.] |
| `drones.ts:1385ff` | `compactionSummary(ctx)` → one-line swarm string fed to `session.compacting` | DOC-INTERNAL (internal function over DOC-INTERNAL inputs) | In M0 the line carries internal IDs per [`DESIGNATIONS.md`](DESIGNATIONS.md) §6 and [`COMPACTION.md`](COMPACTION.md) §4.1. |

Non-interference invariant (PUBLIC, harness-level): `before_subagent_spawn`
returns `undefined` whenever no swarm is dispatched, leaving user preset
router files untouched in ordinary sessions (`docs/BORG_SYSTEM.md` §3
invariant 3). Any port that routes unconditionally is a contract break.

## 5. Safety invariants that move atomically

These invariants are enforced by *pairs* of the pieces above. Porting one
half without the other silently disables the invariant. They move in **one**
change set, with their tests (§6):

1. **No training models** — `TRAINING_MODELS`/bare-ID checks (`router.ts`
   §3) move with every call site that filters model lists (`routeDrone`,
   `safeConfigured`/`dedupeModels`). A port of routes without the filter is
   a hole.
2. **Strict-Go fail-closed** — `effectivePolicy` + `isSafeGoModel` +
   `strictGo` branches in `routeDrone` (incl. empty fallback tail). Under
   `strict-go` or preset `opencode-go`, non-Go providers are never emitted,
   even on escalation or quota exhaustion. Go-only is the M0 assumption; this
   invariant is what makes it enforceable rather than aspirational.
3. **Non-interference** — `before_subagent_spawn` inactive ⇒ `undefined`
   (`drones.ts:887ff`) moves with the swarm-active state machine and its
   `borg.swarm` persistence/restore (`drones.ts:641`, `second-brain.ts:266ff`).
4. **Concurrency + disjoint ownership** — `clampConcurrency`/`validateWave`
   (`router.ts:422-524`) move with the *live* in-flight enforcement in
   `drones.ts` (tool_call batch pre-check + spawn-time cap). Validating wave
   shape at plan time without spawn-time enforcement (or vice versa) was a
   real baseline defect class (live concurrency enforcement fix,
   `docs/BORG_SYSTEM.md` §4) — both halves, together.
5. **Budgets & circuit breaker** — dispatch/failure caps and cooldowns in
   `routeDrone` state move with the counters incremented in
   `before_subagent_spawn`. The check-and-reserve must remain synchronous
   (no `await` between quota refresh and slot reservation,
   `drones.ts:887ff`).
6. **Human-approval barrier** — `checkApprovalGate` (`router.ts:422ff`)
   moves with *all three* enforcement sites: spawn-time gate, subagent
   `bash`/`eval` gate, and main-session `bash`/`eval` gate in `tool_call`
   (`drones.ts:788ff`), plus single-use approval consumption. Porting the
   detector without every site, or a site without the detector, breaks it.
7. **No duplicated context / hub-and-spoke** — subagents never receive
   `<untrusted-second-brain>` recall; nested spawns blocked while a swarm is
   enforced (`drones.ts:788ff` `isMain` guard). Moves with the `isMain`
   guard discipline in `second-brain.ts` (invariant 4, header `:18` region).
8. **Checkpoint recovery** — `borg.swarm` branch entries + vault checkpoints
   (`brain checkpoint`, in-place `checkpoint: true`, `history.git`
   provenance) + `session.compacting` summary line move together; recovery
   joins on internal ID + spawn key ([`DESIGNATIONS.md`](DESIGNATIONS.md) §2),
   never on display text.
9. **Secret/triage gates on every write path** — `find_secrets`, triage,
   `atomic_write`+`WriteLock`, history secret-skip (`brain.py` §2) move with
   `capture`/`checkpoint`/`remember`. The extension's
   "secrets refused; conflicts preserved as unresolved" behaviour
   (`docs/BORG_SYSTEM.md` §2) is only real if the CLI gate is in the port.
10. **Additive-warm / redaction-purging recall** — warm-prefix preservation
    moves with immediate purge on edit/redact/delete/stale
    (`second-brain.ts:344ff` + `context` hook). Shipping the warm cache
    without the purge would leak redacted text — a privacy break, not a
    performance regression.

**Atomic-move rule:** a standalone change may not land unless every
invariant above is either (a) ported whole with its enforcing call sites and
tests in the same change, or (b) explicitly recorded as a versioned contract
break with the invariant's absence stated. Partial moves of `router.ts`
without `drones.ts` enforcement (or the reverse) are prohibited.

## 6. Top-5 risks (from baseline limitations, `docs/BORG_SYSTEM.md:94-102`)

Ranked by M0 impact; each cites its source limitation verbatim in substance.

| # | Risk | Source | M0 mitigation / gate |
|---|---|---|---|
| 1 | **Undocumented compaction stripping breaks silently on OMP upgrade.** Baseline relies on live mutable arrays in `session_before_compact`; provider-side compaction is untested. An upgrade can turn the splice into a no-op (stale recall summarised, possibly re-injected as if fresh) or an error. | Limitation 2 (`:97`) | **Removed as a dependency in M0** — splice forbidden ([`COMPACTION.md`](COMPACTION.md) §4.4); documented hooks only; bounded-stale-prose acceptance (§4.5 there) with `context`-hook purge. Residual risk tracked as gated item (§6 there). Provider-native lanes remain explicitly untested — no claims. |
| 2 | **Extension tools may not surface as native tool calls.** On OMP 19.8.15, `collective_capture`/`collective_checkpoint`/`unimatrix_explore` arrive via the on-demand bash command bridge; direct JSON exposure depends on OMP runtime configuration. A standalone build that assumes native exposure fails at first model call on some configs. | Limitation 1 (`:95`) | M0 must probe tool exposure on the pinned build/config and keep the bash-bridge path working; [INFERENCE] exposure is per-config, so the check belongs in `doctor`-style startup verification, not assumption. Extraction (§2–§4) keeps `brain` CLI callable by shell regardless. |
| 3 | **Redaction/Edit invalidates the warm prompt prefix by design.** Correct for privacy/freshness, but every redaction forces prefix re-evaluation (cache cost); a workflow with frequent note edits could thrash cache and budget. | Limitation 3 (`:98-99`) | Preserve behaviour (invariant 10, §5) — never trade purge for cache. Mitigation is upstream: batch edits, prefer additive updates where freshness allows. Measure hit-rate regression in M0 tests rather than weakening purge. |
| 4 | **No automated off-host backup.** Local `history.git` + pre-migration backup are verified on disk, but scheduled off-host backup / Drive sync / Phase-3 automation are unapproved and unimplemented. Standalone repo copies increase the number of things that can be lost with one disk. | Limitation 5 (`:102`) | M0 scope: isolated copies only, production untouched — the risk is contained but not solved. Any off-host transport needs explicit approval (per `../BASELINE.md` isolation rules); until then, verify local history integrity (`brain doctor`) after seeding and after bulk operations. |
| 5 | **OMP built-in TTSR rule notifications add unmeasured context.** Measured negligible at baseline and deliberately left unchanged; on the standalone harness (different rule sets, Go models) the overhead could differ. | Limitation 4 (`:100`) | Monitor-only in M0: keep baseline settings, note notification volume in qualification runs; revisit only if measured overhead becomes material. Lowest severity of the five. |

## 7. Test carry-over (extraction completeness check)

Baseline qualification: 196/196 tests (166 Python + 30 node) at
`borg-v1.0.0-qualified` (`docs/BORG_SYSTEM.md:88-90`; `../BASELINE.md`).
The suites isolate by `<root>/brain/brain.py` + `<root>/vault/` +
`<root>/index/` layout with `BRAIN_NO_METRICS=1` (per-suite mechanisms:
`tests/test_gate.py`, `tests/test_unimatrix.py`, `tests/test_borg_commands.mjs`
at baseline). An extraction is complete only when the ported suites pass
against the standalone copies *and* the invariants in §5 each have a named
test. New M0 tests target the seams baseline could not test: documented-hook
compaction without the splice ([`COMPACTION.md`](COMPACTION.md) §7) and
identity-keyed recovery under display renumbering
([`DESIGNATIONS.md`](DESIGNATIONS.md) §5.3).

## 8. Open points

- `spawnKey` presence and `appendEntry` contract surface on the pinned OMP
  build: [INFERENCE] probe items (§4); both are recorded-when-present in M0
  design, so absence degrades gracefully to baseline keys.
- `PROJECT_DIRS` seeding for `unimatrix` in isolated copies (§2):
  implementation detail of the seed script; contract is only that
  `infer_project` resolution order is preserved.
- Go lineup freshness (`router.ts` MODELS annotations): re-verify before
  M1 reliance [INFERENCE] (§3).
