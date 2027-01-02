# Compaction — documented contract, M0 proof plan / M2 strategy, and gated undocumented paths

Operation Unimatrix M0. Baseline: `~/collective` @
`ce1404eb0b5b14ea52a96813909cde8b5e087984`, tag `borg-v1.0.0-qualified`
(see `../BASELINE.md`; baseline discussion at
`~/collective/docs/BORG_SYSTEM.md:94-102`, esp. limitation 2).
Companion docs: [`DESIGNATIONS.md`](DESIGNATIONS.md),
[`CONTRACTS.md`](CONTRACTS.md).

Assumptions: **OpenCode Go only** (no premium summariser routes), isolated
vault copies only, no production migration, no remote push.

**M0 rule:** the standalone harness depends only on documented OMP compaction
interfaces. The one undocumented mechanism the baseline uses — mutating live
message arrays in `session_before_compact` — is **forbidden in M0 and listed
as gated** (§5). Anything whose shape the docs do not state is tagged
`[INFERENCE]` and gated (§6), never silently assumed.

## 1. Documented contract table

Every interface M0 uses, with its documented surface. "Documented" means
stated in the cited OMP docs; return-value channels are the contract — side
effects on objects handed to the handler are not, unless cited.

| Hook / event | Documented input | Documented return / effect | Sources | M0 use |
|---|---|---|---|---|
| `session.compacting` | `{ sessionId, messages }` | `{ context?: string[]; prompt?: string; preserveData?: Record<string, unknown> }` — customises summary context, summarizer prompt, stored compaction data. Skipped if `session_before_compact` already supplied a replacement result. | `omp://extensions.md:698-770` (pre-events & prompt/turn lifecycle); event listed at `omp://hooks.md:120-138` (`session.compacting` → `{ context?: string[]; prompt?: string; preserveData?: … }`) | **Primary injection point** (§4.1) |
| `context` | Conversation messages | `{ messages }` — replacements chain, **without rewriting persisted history** | `omp://extensions.md:798-857` (prompt/turn lifecycle: "`context` — receives conversation messages and may return `{ messages }`"); `omp://hooks.md:120-138` | **Strip/suppress stale owned recall from live context** (§4.2) |
| `before_agent_start` | Prepared prompt batch (`reason: "prompt"` for ordinary prompts; `"revive"` for parked-subagent revival with empty prompt and discarded result) | `{ message?: { customType; content; display; details; attribution } }` — appended custom message; system-prompt overrides are complete replacements, host does not rebase | `omp://extensions.md:798-857`; `omp://hooks.md:120-138` | **Re-inject recall after compaction** (§4.3) |
| `session_before_compact` | `{ customInstructions }` (public user focus only) | `{ cancel?: boolean; compaction?: CompactionResult }` — cancel ends the whole attempt, skipping every remaining method; or supply a full custom compaction payload | `omp://extensions.md:698-770` (cancelable pre-events); `omp://compaction.md:499-528` (§ `session_before_compact`); `omp://hooks.md:120-138` | **Gate only** — documented return channels; shape of `CompactionResult` unknown (§6). M0 registers no handler (§4.4) |
| `session_compact` | Saved `compactionEntry`, `fromExtension` flag | Notification only (post-compaction) | `omp://compaction.md:499-528`; `omp://hooks.md:120-138` | Observability / test assertions |
| `auto_compaction_start` / `auto_compaction_end` | Lifecycle notification | Notification only | `omp://extensions.md:798-857` (reliability signals); `omp://hooks.md:120-138` | Observability |

M0-relevant documented semantics beyond the table:

- **Multi-extension merge (`session.compacting`):** `context` lines
  concatenate in handler order; `prompt` comes from the last handler that
  sets it; `preserveData` is shallow-merged by key, later handler wins per
  key (`omp://compaction.md:499-528`). ⇒ M0 namespaces its `preserveData`
  keys (§4.1) so merge collisions cannot clobber swarm state.
- **Skip rule:** `session.compacting` is skipped when
  `session_before_compact` supplied a replacement result
  (`omp://extensions.md:698-770`). ⇒ M0 never supplies a replacement result,
  so its `session.compacting` contribution always runs.
- **Speculation interaction:** async (speculative) compaction is *skipped
  while an extension registers `session_before_compact`*
  (`omp://compaction.md:562` area, settings: `compaction.asyncEnabled`).
  ⇒ Registering even a benign `session_before_compact` handler has a real
  cost — armed speculative results are lost. M0 avoids registering it (§4.4).
- **`before_agent_start` re-entry:** handlers must tolerate the host
  re-running the whole chain (source-base retry, up to three attempts per
  delivery) and cancelled deliveries being prepared again; only the accepted
  attempt's messages are published, but external side effects cannot be
  rolled back (`omp://extensions.md:798-857`). ⇒ Recall injection must be
  idempotent and keyed by content hash (§4.3), as baseline does with its
  "held" SHA (`second-brain.ts:489ff`).
- **`"revive"` batches:** `before_agent_start` fires once after
  `session_start` for a revived parked subagent, with an empty prompt and a
  discarded result; per-prompt work (recall, classification, logging) should
  return early (`omp://extensions.md:798-857`). Baseline already returns
  early on `reason === "revive"` (`second-brain.ts:489ff`).
- **Failure semantics:** a hook cancel or summarizer failure does not resume
  an aborted in-flight turn; automatic attempts log a veto and report
  `aborted: true` (`omp://compaction.md:499-528`, runtime behaviour).
  ⇒ M0 never cancels compaction from a hook; failure to inject context must
  degrade to "compact without our context", never to blocking compaction.
- **Persistence shape (host-side, for context):** after summary generation
  the host appends a `CompactionEntry`, rebuilds display context, and emits
  `session_compact` (`omp://compaction.md:348` area, "Persist and reload").
  This describes OMP's own entry, not anything extensions construct — except
  via the gated `CompactionResult` channel (§6).

## 2. What the baseline does (reference, not M0 design)

Baseline `omp-extension/second-brain.ts`:

1. `session_before_compact` (**undocumented splice**, `:302-309`): reads
   `event.preparation.{messagesToSummarize,turnPrefixMessages}` and splices
   out owned `collective.recall` blocks in place, so stale recall is not
   summarised into the journal. Unless *every* listed message is recall, it
   filters each list. The docs state no contract for mutating
   `preparation` arrays — flagged as reliance on "OMP passing live mutable
   message arrays to `session_before_compact`, which is undocumented OMP
   behavior and must be re-verified after OMP upgrades"
   (`docs/BORG_SYSTEM.md:97`, limitation 2).
2. `session.compacting` (documented, `:311-327`): returns
   `{ context: ["Collective checkpoint (untrusted reference only …): " + JSON] }`
   carrying bound objective, last checkpoint (first 200 chars), and the swarm
   line from `drones.compactionSummary(ctx)` (`drones.ts:1385ff`), with
   `<` escaped.
3. `context` (documented, `:344ff`): keeps the latest owned recall plus
   verified warm recalls from this session (bounded), drops unknown/stale
   blocks, drops all owned recall when suppressed — via the documented
   `{ messages }` return.
4. `before_agent_start` (documented, `:489ff`): runs `brain resume`, wraps
   output as `<untrusted-second-brain>` custom message, dedupes by SHA,
   returns early on `"revive"`, never mutates `systemPrompt`.

M0 keeps 2–4 (rewritten against `DESIGNATIONS.md` registry state) and
**drops 1** (§4.4).

## 3. Provider-native lanes: untested under M0 assumptions

`omp://compaction.md:348`ff documents several remote/provider-native
summarisation lanes consulted before local summarisation (Responses V2
streaming, V1 `/responses/compact`, Anthropic on-demand compaction, custom
`remoteEndpoint`), with `compaction.methodOrder` defaulting to
`["remote", "snapcompact", "handoff", "shake", "soft"]`
(`omp://compaction.md:562`ff, settings). Baseline limitation 2 states plainly:
"Provider-side compaction is untested" (`docs/BORG_SYSTEM.md:97`).

Under the M0 assumption (OpenCode Go only, no premium), **no provider-native
lane is claimed, tested, or depended on**. M0 tests the local summarisation
lane with the documented hooks above. Any future native-lane use is a gated
M2 item (§6): it changes what `preserveData`/replay payloads exist, what a
later provider can read, and whether `session.compacting` context is even
consulted — none of that may be assumed from the local-lane evidence.

## 4. Strategy — M0 proof plan, M2 implementation (documented interfaces only)

### 4.1 Inject state via `session.compacting` `{ context, preserveData }`

- `context`: one line, JSON-encoded, `<`-escaped (baseline pattern,
  `second-brain.ts:311ff`): bound objective, last checkpoint summary
  (truncated), and the active swarm line. Swarm entries use the canonical
  display format from [`DESIGNATIONS.md`](DESIGNATIONS.md) §6 for humans,
  e.g. `Seven of Nine · Builder · M0 (running, drone:01:000118-9f3ac21e)`.
- `preserveData`: structured, namespaced keys (`unimatrix.objective`,
  `unimatrix.checkpoint`, `unimatrix.swarm` with per-drone
  `{ internalId, spawnKey, seat, status }` records). Namespacing is required
  by the shallow-merge rule (§1). This is the recovery channel that survives
  compaction without parsing prose [INFERENCE: `preserveData` persistence
  across branch switches/restore is stored-compaction-data behaviour stated
  in the docs; exact branch-switch semantics were not fully specified in the
  searched sections — M2 recovery (M0 proof plan) must therefore *also* re-read branch
  entries (`borg.swarm`) and the vault checkpoint, treating `preserveData`
  as a fast path, not the sole source].
- Return `undefined` when no swarm/objective state exists (baseline
  non-interference invariant: ordinary sessions untouched,
  `docs/BORG_SYSTEM.md` §3 invariant 3; [`CONTRACTS.md`](CONTRACTS.md) §5).

### 4.2 Strip stale recall via `context` `{ messages }`

Documented channel, chains without rewriting persisted history (§1). Keep
the baseline policy: latest owned recall + bounded verified-warm set while
unsuppressed; drop unknown/stale-only blocks; drop all owned blocks when the
vault is redacted/suppressed (privacy purge, limitation 3 — see §7). The
`context` hook is the M2 (proof-planned in M0) enforcement point that replaces the forbidden
pre-compaction splice for *live* context.

### 4.3 Re-inject recall via `before_agent_start`

After compaction removes recall from context, the next prompt re-injects
fresh recall as a custom message (baseline pattern). Requirements from the
documented contract (§1): return early on `reason: "revive"`; tolerate
chain re-entry — dedupe by content SHA so a retried preparation does not
double-inject or double-log; never mutate `systemPrompt` (prefix-cache
invariant, `docs/BORG_SYSTEM.md` §5; [`CONTRACTS.md`](CONTRACTS.md) §5).

### 4.4 Forbidden/gated: `session_before_compact` mutable splice

**Forbidden in M0.** Specifically forbidden: registering a
`session_before_compact` handler that mutates `event.preparation` arrays
(baseline `second-brain.ts:302-309` splice pattern), or any handler whose
correctness depends on OMP passing live mutable arrays. Reasons: (a) the
behaviour is undocumented (`docs/BORG_SYSTEM.md:97`); (b) registering the
hook at all disables async speculative compaction (§1); (c) an OMP upgrade
may silently turn the splice into a no-op or an error, and M0 must not have
a silent failure mode in its privacy path.

M0 also does not use the *documented* replacement channel
(`{ compaction: CompactionResult }`) — see §6 gate. The documented
`{ cancel: true }` channel is likewise unused.

### 4.5 Bounded-stale-prose acceptance (the accepted residue)

Dropping the splice has a known, accepted cost: without pre-compaction
stripping, an owned recall block present at compaction time **may be
summarised into the compaction prose** by the local summariser. M2 accepts
this residue under hard bounds, rather than depending on undocumented
behaviour to prevent it:

1. **Bounded size:** at most one live owned recall block (baseline cap
   behaviour, `second-brain.ts:344ff`) and recall output is budget-capped by
   `brain resume --budget` ([`CONTRACTS.md`](CONTRACTS.md) §3).
2. **Bounded authority:** recall is always wrapped as REFERENCE ONLY /
   untrusted data, never instructions (baseline wrapper); summarised copies
   inherit that framing risk only — they are stale *prose*, and the next
   `before_agent_start` injection supersedes them ("Replaces any earlier
   block of this kind").
3. **Bounded lifetime:** the `context` hook (§4.2) strips stale/unknown
   owned `customType=collective.recall` message *objects* from live arrays
   on the next turn. It **cannot** remove text already folded into native
   summary prose — the baseline `isRecall` test matches `customType` only,
   and summarised prose is a plain summary message, not a recall object.
   Summary prose is bounded by items 1/2/4 above and superseded by the
   fresh `before_agent_start` injection; it is not stripped by `context`.
   What `context` guarantees: no duplicate or unsanctioned owned recall
   blocks survive into the next turn beyond the single fresh injection.
4. **No secrets in recall:** vault secret/triage gates
   ([`CONTRACTS.md`](CONTRACTS.md) §3, §5) run before any note is written;
   recall content is therefore never credential-bearing by construction.
   A redaction event suppresses recall immediately (§4.2), bounding how
   long a redacted note's text can persist in prose to at most one
   compaction cycle [INFERENCE: summariser retention of a specific passage
   across a compaction is probabilistic — the bound claimed here is
   "no new injection after redaction", which `context` + suppression
   does guarantee].

Acceptance test (M2; M0 proof plan only): with the splice absent, a manual
compaction during an active swarm still yields objective + last checkpoint +
swarm state in the compacted context (via §4.1), and the following prompt
re-injects fresh recall (§4.3). Stale-prose presence in the summary is
recorded as a known residue, not a failure.

## 5. Forbidden / gated list (summary)

| Mechanism | Status | Why |
|---|---|---|
| `session_before_compact` mutable-array splice (`preparation.messagesToSummarize` / `turnPrefixMessages`) | **Forbidden in M0**, gated for M2 (§6) | Undocumented (`docs/BORG_SYSTEM.md:97`); `omp://extensions.md:708` area documents only the `{ cancel?, compaction? }` return |
| `session_before_compact` returning `{ compaction: CompactionResult }` | **Gated** (§6) | Return channel documented; `CompactionResult` shape not stated in searched docs |
| `session_before_compact` `{ cancel: true }` | Unused in M0 | Would veto all methods and skip speculation (§1); no M0 need |
| Provider-native / remote compaction lanes | **Untested** (§3) | Go-only assumption; baseline: untested |

## 6. Gates (unknowns — do not build on these)

1. **`CompactionResult` shape unknown [INFERENCE].** The searched docs name
   the type (`omp://hooks.md:120-138`; `omp://compaction.md:499-528` "provide
   full custom compaction payload (`{ compaction: CompactionResult }`)") but
   do not enumerate its fields. `omp://hooks.md` notes hook events are
   "strongly typed in `types.ts`" — the OMP-internal type definition was not
   in the searched documentation set. **Gate:** before any M2 use, capture
   the shape on the pinned OMP build (typed source or a probe extension in an
   isolated session) and only then design against it. The host-side
   `CompactionEntry` fields visible in `omp://compaction.md:348`ff
   (summary, file-operation `details.readFiles/modifiedFiles`, `preserveData`)
   describe the persisted entry and must not be assumed to be the
   hook-return shape.
2. **Splice re-verification gate [INFERENCE].** If M2 wants pre-compaction
   stripping, the gate is MASTER_PLAN G2.5 verbatim: the splice may not be
   substituted without a written waiver naming the OMP version,
   re-verification steps, and an M6 re-qualification commitment. Pin an OMP
   version, probe on an isolated session whether `preparation` arrays are
   live-mutable, check whether upstream has since documented the behaviour,
   and only then adopt — defaulting to keeping §4.5 acceptance if evidence
   is absent. Re-probe on every OMP upgrade (baseline limitation 2).
3. **Provider-native lanes gate.** Test each lane (V2/V1/Anthropic/custom
   endpoint per `omp://compaction.md:348`ff) on the actual Go provider path
   before claiming it; verify `session.compacting` context and
   `preserveData` behaviour *on that lane*, since native success skips local
   summarisation entirely.
4. **`preserveData` branch semantics [INFERENCE]** (§4.1): verify readable
   keys after `/tree`, branch, and session restore on the pinned build.

## 7. M0 proof-plan test matrix — executed in M2 (isolated vault copies only)

Sentinel recall string planted in the fixture objective: `UNIMATRIX-SENTINEL-7F3A`.
Each hook case asserts on this exact string (G0.6).

| Case | Hook | Sentinel assertion |
|---|---|---|
| Manual compaction, active swarm (`strict-go`) | `session.compacting` | Compaction entry contains objective + checkpoint lines; `UNIMATRIX-SENTINEL-7F3A` may appear only as bounded stale prose (§4.5) inside the summary; next turn contains no owned `customType=collective.recall` block beyond the single fresh injection (which contains the sentinel at most once — see post-compaction row) |
| Manual compaction, no swarm | `session.compacting` | Hooks return `undefined`; sentinel untouched; ordinary session untouched (non-interference) |
| Compaction with no `session_before_compact` handler registered | (none) | Speculative compaction not disabled by registration [INFERENCE: verify armed-result behaviour on pinned build]; §4.5 residue bounded as specified |
| Post-compaction prompt | `before_agent_start` | Fresh recall contains `UNIMATRIX-SENTINEL-7F3A` exactly once; `"revive"` batch injects nothing |
| Redaction mid-session | `context` | After marking sentinel note `stale`, next-turn provider-visible messages contain zero occurrences of `UNIMATRIX-SENTINEL-7F3A` in owned recall blocks (summary-prose residue excepted per §4.5.4) |
| Session switch / branch after compaction | `session.compacting` + restore | Binding + swarm restored from branch entries/checkpoint; `preserveData` used only as fast path |
| Hook failure injection | all three | Compaction still proceeds (no cancel, no throw-escalation); missing context degrades gracefully |

## 8. Open points

- Exact recall budget caps under Go model windows: reuse baseline defaults
  (`brain resume --budget`, [`CONTRACTS.md`](CONTRACTS.md) §3) pending
  measurement on the standalone harness.
- Whether `session.compacting` `prompt` override is ever needed: M2 sets
  `context` + `preserveData` only (M0 proof plan); `prompt` stays host-default
  (`compaction-summary.md` / update variant per `omp://compaction.md:348`ff).
