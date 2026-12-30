# Unimatrix Architecture

Standalone Borg harness, modelled on the production baseline at
`ce1404eb0b5b14ea52a96813909cde8b5e087984` (tag `borg-v1.0.0-qualified`,
`~/collective`). This document defines the layering, the
documented-vs-undocumented interface boundary, and what is deliberately
**not** carried forward. Milestones and gates live in
[`../MASTER_PLAN.md`](../MASTER_PLAN.md).

## Layers

```
┌──────────────────────────────────────────────────────────────────┐
│ PRESENTATION — command-center terminal (M5)                        │
│ Queen hub view · wave lanes · budgets · approvals · recall strip   │
│ Read-only over stores below; writes only via CLI / orchestration   │
├──────────────────────────────────────────────────────────────────┤
│ ORCHESTRATION — Borg drones (M3)                                   │
│ Pure router policy (training blocklist, strict-go, ZDR, auditor   │
│ independence, approval gates, wave validation, budgets) +          │
│ portable swarm store (replaces branch-bound borg.swarm entries)    │
├──────────────────────────────────────────────────────────────────┤
│ RECALL + COMPACTION LIFECYCLE (M2)                                 │
│ Documented OMP hooks only: session.compacting {context},          │
│ context {messages}, before_agent_start — additive-warm recall,     │
│ redaction purging, main-agent only                                 │
├──────────────────────────────────────────────────────────────────┤
│ STORAGE CLI — brain (M1, graph parity M4)                          │
│ Canonical Markdown vault + rebuildable SQLite FTS5/graph           │
│ projections · secret/triage gates · checkpoint/history.git         │
│ · Unimatrix graph + private offline HTML                           │
└──────────────────────────────────────────────────────────────────┘
        isolated vault copies only · Linux flock/stat · no daemon
        no network · stdlib-only Python CLI · OpenCode Go only
```

### Layer 1 — Storage CLI

The `brain` CLI is the only writer to the vault. Canonical knowledge is
`vault/**/*.md`; the SQLite FTS5 index and the graph projection are derived
and rebuildable (`index --full`). Baseline contract:
`brain/brain.py:2317-2548` (subcommands `remember`, `search`, `index`,
`graph-index`, `graph`, `unimatrix {status,map,neighbors,deps,impact,path,
gaps,hubs}`, `list`, `show`, `update`, `checkpoint`, `capture`, `triage`,
`resume`, `doctor`, `feedback`, `metrics`). Retrieved passages are
**REFERENCE ONLY (untrusted)** — never instructions. Secrets are refused at
the gate; conflicts are preserved as unresolved; in-place
`checkpoint: true` updates retain `history.git` provenance.

M1 parameterizes the baseline's layout-derived paths
(`ROOT = Path(__file__).resolve().parent.parent`, `VAULT = ROOT/"vault"`,
`DB = ROOT/"index"/"brain.db"`, `brain/brain.py:13-16`). Resolution order,
highest first: explicit CLI flags (`--root/--vault/--db`) → environment
(`UNIMATRIX_ROOT`, `UNIMATRIX_VAULT`, `UNIMATRIX_DB`) → derived-from-install
layout. `BRAIN_PROJECT` is retained. The brain binary location is resolved
from `UNIMATRIX_BRAIN_BIN`, then sibling-of-install, then `PATH` — never a
hardcoded host path. Locking remains Linux `fcntl.flock` (per-thread
reentrant exclusive lock, `brain.py:727-738`; metrics sidecar lock
`brain.py:92`) and index freshness uses POSIX `stat` fields
(`st_ctime_ns`, `st_size`, `st_mtime_ns`, `st_ino`, `brain.py:450`).
**Linux-only is a documented limitation**: non-Linux hosts fail closed at
startup rather than silently degrading locks. Hidden compatibility flags
are preserved exactly: `resume --held/--objective` and
`show --open-objective` (`argparse.SUPPRESS`, `brain.py:2402,2428-2429`).

### Layer 2 — Recall + compaction lifecycle

Recall is injected for the main agent only; subagents never receive
`<untrusted-second-brain>` recall (baseline invariant, BORG_SYSTEM §3 item 6).
Additive vault changes preserve the warm prompt prefix; editing, redacting,
deleting, or marking a previously recalled note `stale` purges its recall
blocks immediately (by design — privacy/freshness over cache). Compaction
recovery re-adds the bound objective, last checkpoint, and swarm summary via
the documented `session.compacting` return value. Only the documented
interfaces in the boundary table below may be used.

### Layer 3 — Orchestration

`omp-extension/borg/router.ts` is pure, zero-I/O policy (baseline header,
`router.ts:1-10`) and is ported **atomically** in M3 — one unit, no partial
adoption. Invariants carried verbatim as behaviour:

1. Never route automatically to training-enabled models (blocklist,
   including `beam-contributor` / `iceman-contributor-free`).
2. `strict-go` (or the `opencode-go` preset) fails closed on OpenCode Go
   models only — non-Go providers are never emitted, even on quota
   exhaustion or escalation requests. Standalone profiles are Go-only; the
   baseline's hybrid-mode Claude sentinel route is **not enabled** in any
   standalone profile (no premium).
3. Sentinel (security-reviewer) in Go mode uses ZDR models only.
4. Auditor prefers a vendor family independent of every writer model in the
   session/swarm.
5. Destructive, privileged, remote-repo, merge, or publish patterns
   (`git push`, `git merge`, `git reset --hard`, `rm -rf`, `sudo`, `dd`,
   `mkfs`, `gh pr merge`, `npm publish`, …) block dispatch until explicit
   human approval.
6. Budgets: max concurrency clamped to 1..4 (default 3, host has 4 cores),
   max 12 dispatches and 4 failures per swarm, 15-minute cooldown on failing
   models; wave tasks must own disjoint file paths with a single heavy job.

Swarm state moves out of OMP session branch entries (`borg.swarm`,
`types.ts:9`) into a **portable store**: a versioned JSON document at
`<root>/.unimatrix/swarm-state.json` (runtime state, gitignored), written
atomically (temp file + `os.replace`) under the same `flock` discipline as
the vault lock, schema v1. The store — not any session branch — is the
authority for wave counters, in-flight tasks, approvals, and writer-model
families, so state survives restarts, model switches, and compaction
without branch surgery.

### Layer 4 — Presentation

The command-center terminal (M5) is a read-only view over the stores above.
Borg-cohesive identity means functional metaphor, not a colour swap: the
Queen hub-and-spoke topology, per-role drone glyphs and hues, wave lanes
(Gather → Build → Verify), budget/concurrency gauges, an unmissable
approval-blocked state, and a recall-provenance strip showing which
designations are currently injected. Colour is never the only channel —
every state also has a glyph/text encoding, and `NO_COLOR` yields a fully
legible monochrome rendering. The presentation layer never writes the vault
or the swarm store directly; mutations go through the CLI/orchestration
surfaces only.

## Documented vs undocumented boundary

| Concern | Documented interface (allowed) | Undocumented / gated (forbidden by default) |
|---|---|---|
| Compaction summary context | `session.compacting` receives `{sessionId, messages}` and may return `{context?: string[], prompt?: string, preserveData}` (`omp://extensions.md:698-702`; `omp://compaction.md` §`session.compacting`) | — |
| Compaction cancellation / full replacement | `session_before_compact` may return `{cancel?: true}` or `{compaction?: CompactionResult}` (`omp://extensions.md:708`) | Mutating the live `preparation.messagesToSummarize` / `turnPrefixMessages` arrays in place (`second-brain.ts:302-309` at baseline) — **forbidden/gated**; requires a written waiver, re-verification against the installed OMP version, and M6 re-qualification |
| Per-turn recall shaping | `context` hook receives conversation messages and may return `{messages}`; replacements chain without rewriting persisted history (`omp://extensions.md:742`) | Editing persisted messages/entries to erase recall retroactively |
| Prompt-time recall/policy injection | `before_agent_start` returned custom messages / system override, tolerating re-entry and retries (`omp://extensions.md:739,762,770`) | Assuming single-fire semantics; side effects that cannot tolerate the documented ≤3-attempt retry |
| Swarm persistence | Standalone portable store file (this repo, M3) | OMP session branch entries (`borg.swarm`) as the state authority — branch-bound, not portable |

Baseline limitation 2 (BORG_SYSTEM §4) records exactly why the splice is
gated: keeping recall blocks out of native compaction summaries relied on
undocumented mutable-array behaviour that must be re-verified after every
OMP upgrade, and provider-side compaction is untested. The standalone
harness must achieve the same outcome through the documented column, or
fail its M2 gate closed (see MASTER_PLAN M2).

## What is NOT carried forward

| Baseline artefact | Why not | Replacement |
|---|---|---|
| Hardcoded `~/collective/bin/brain` (`omp-extension/borg/types.ts:10`, `DEFAULT_BRAIN_BIN`) | Host-bound absolute path; breaks on any other install | `UNIMATRIX_BRAIN_BIN` → sibling-of-install → `PATH` resolution (M1) |
| `PROJECT_DIRS` host map (`brain.py:17-29`) and cwd-token inference over the original author's machine layout | Encodes one host's directory names as project truth | Project registry (`project-registry.json`): committed defaults (schema + slug map) plus gitignored `project-registry.local.json` local override; `BRAIN_PROJECT` still wins; unknown cwd → slug `shared` (read) / slug `inbox`, directory `00-inbox/` (write), with an explicit hint (M0/M1). Drone display designations are a separate registry (`designations.json`, `docs/DESIGNATIONS.md`) |
| `session_before_compact` mutable splice of preparation arrays (`second-brain.ts:302-309`) | Undocumented OMP behaviour (`omp://extensions.md:708` documents only `{cancel, compaction}`) | Documented `session.compacting {context}` + `context {messages}` + `before_agent_start` lifecycle (M2); splice only under written waiver |
| Branch-bound swarm state (`borg.swarm` entries, `types.ts:9`; restored via `session_start/switch/branch/tree` branch walks) | State dies with the branch; not portable, not inspectable by the terminal | Portable versioned JSON swarm store under `flock`, atomic replace (M3) |
| Layout-derived `ROOT/VAULT/DB` with no env override (`brain.py:13-16`) | Tests and installs cannot be isolated without copying the tree | Flag → `UNIMATRIX_ROOT/VAULT/DB` env → derived layout (M1) |
| Hybrid-mode premium sentinel route (Claude Sonnet first in `hybrid`) | Violates the standalone OpenCode-Go-only, no-premium constraint | Go ZDR sentinel routes only; strict-go fail-closed (M3) |
| OMP custom-tool exposure via the bash command bridge (baseline limitation 1) | Host-runtime quirk, not a harness contract | Standalone CLI is the contract; terminal/extension surfaces call it explicitly (M1/M5) |

## Trust boundaries

- Vault content is untrusted reference data. Recall is wrapped/presented as
  reference-only, secret-gated, and stripped from subagent context.
- The swarm store and gate checkpoints are operator-local runtime state;
  approval records in the store are the audit trail for human-approved
  destructive/remote actions.
- Derived indexes (`index/brain.db`, graph projection, HTML maps) are
  rebuildable and disposable; deleting them must never lose canonical
  knowledge. HTML maps are private, offline, and published only on explicit
  request (fail-closed when disabled).
