# Borg Command System Architecture

A cohesive, lightweight Borg-themed command layer built directly on top of The Collective's existing Markdown vault, SQLite FTS5 + graph index, secret/triage gates, and OMP extension runtime — zero duplicate storage, zero daemons, zero prompt-cache regressions.

## 1. Architectural Distinction

| Pillar | Responsibility | Primary Interface | Backing Infrastructure |
|---|---|---|---|
| **The Collective** | Persistent memory, shared knowledge, objective binding, checkpoint recovery | `/collective`, `/collective-bind`, `/collective-checkpoint`, `collective_capture`, `collective_checkpoint` | `brain` CLI (`resume`, `search`, `show`, `list`, `checkpoint`, `doctor`, `metrics`, `feedback`) + deterministic OMP lifecycle hooks |
| **Unimatrix** | Project-isolated knowledge relationships, dependencies, impact, paths, gaps, hubs, offline HTML maps | `/unimatrix`, `unimatrix_explore` | `brain unimatrix` over existing `graph_notes` / `graph_refs` SQLite projection |
| **Assimilate** | Selective ingestion and organization into The Collective & Unimatrix | `/assimilate` | `brain triage`, `brain capture`, `brain remember`, `brain index`, `brain graph-index`, `brain doctor` |
| **Drones** | Swarm orchestration, OpenCode Go-first routing, concurrency, budgets, waves, checkpoints, human-approval barriers | `/drones` + conditional `before_subagent_spawn` | OMP subagents (`task`/`scout`/`sonic`/`reviewer`/`security-reviewer`/`second-opinion`) + branch-local session entries + Collective checkpoints |

## 2. Command Reference

### `/collective` — Persistent Memory
- `/collective status` — bound objective, last checkpoint, active model, vault doctor summary
- `/collective search <query> [--budget N] [--project P] [--brief]` — budgeted FTS5 passage search
- `/collective resume [--budget N] [--objective P]` — regenerate compact session handoff
- `/collective show <path> [--section H]` — inspect a specific note designation
- `/collective list [--project P] [--type T] [--status S]` — list notes
- `/collective bind <path>` / `/collective unbind` — bind/clear durable session objective
- `/collective checkpoint <summary> [--source S]` — persist checkpoint handoff to vault + branch
- `/collective doctor` | `metrics [--days N]` | `feedback <kind> [path]`
- Backward-compatible aliases `/collective-bind` and `/collective-checkpoint` remain intact.

### `/unimatrix` — Relationships & Dependencies
- `/unimatrix status [project]` — enrollment, HTML map state, indexed/stale/edge/unresolved counts
- `/unimatrix neighbors <note> [--depth 1-3] [--discover] [--project P] [--limit N] [--budget N]`
- `/unimatrix deps <note> [--depth 1-3] [--project P] [--budget N]` — outgoing dependencies
- `/unimatrix impact <note> [--depth 1-3] [--project P] [--budget N]` — incoming reverse dependencies
- `/unimatrix path <src> <dst> [--max-depth 1-4] [--project P]` — shortest link path
- `/unimatrix gaps [--project P] [--limit N]` — broken wikilinks, isolated notes, unresolved conflicts, stale nodes
- `/unimatrix hubs [--project P] [--limit N]` — highest-degree notes
- `/unimatrix publish [--project P] [--full]` (alias `map`) — publish private offline HTML Unimatrix circuit
- `/unimatrix unpublish [--project P]` | `disable [--project P]` — withdraw/disable HTML Unimatrix publication
- Tool `unimatrix_explore`: compact single-tool interface (`action: status|neighbors|deps|impact|path|gaps|hubs`) for models that support extension tools.

All Unimatrix commands enforce strict single-project isolation (never leaking shared or cross-project notes) and strict secret exclusion.

### `/assimilate` — Selective Ingestion & Organization
- `/assimilate status` — assimilation queue summary (inbox, conflicts, stale human overviews, broken links, stale enrolled graphs)
- `/assimilate inbox` — list notes waiting in `00-inbox`
- `/assimilate check <title> :: <body> [--project P] [--outcome O]` (alias `triage`) — duplicate/conflict pre-check
- `/assimilate note <title> :: <body> --source <ptr> [--type T] [--tags ...] [--objective P]` (alias `capture`) — gated milestone capture (secrets refused; conflicts preserved as unresolved)
- `/assimilate objective <title> :: <done_when> :: <next> [:: <body>] [--project P] [--bind]` — create (and optionally bind) a durable objective
- `/assimilate reindex [--full] [--graph] [--project P]` — refresh FTS5 index (and Unimatrix graph when `--graph` given)

### `/drones` — Swarm Orchestration
- `/drones status` — active swarm, Go quota mode, current wave, dispatch/failure budgets, concurrency, pending approvals
- `/drones roles [agent]` — resolved OpenCode Go-first role routing table for current quota/policy
- `/drones plan [--policy go-first|strict-go|hybrid] [--concurrency 1-4] [--budget N] <goal>` — stage 3-wave plan (`Gather -> Build -> Verify & Audit`) with overlap & approval checks (routing stays passive)
- `/drones deploy [--policy go-first|strict-go|hybrid] [--concurrency 1-4] [--budget N] [--failures N] [--reserve N] [--autonomy on|off] [--new] <goal>` — stage and activate Go-first swarm routing immediately; resumes an existing active/halted swarm for the cwd instead of recreating it (use `--new` to replace). Defaults come from `borg-settings.json` beside the swarm store (`autonomy: true, maxConcurrency: 3, maxDispatches: 12, maxFailures: 4, reserveReview: 1`); CLI flags override
- `/drones wave [status | add <role> <title> [--files a,b] [--heavy] | done <id> [note] | fail <id> [reason] | next]` — manage current wave tasks and advance once all tasks finish and approval gates clear
- `/drones approve <task-id>` — grant explicit human approval for a flagged destructive/remote/merge task. Single use: spent by the drone the host names as bound to the task (its spawning tool call or job id), or by the main session while the task is still pending with no drone on it. It is void once the task's drone has reported, spent or not; approving again grants a new one
- `/drones checkpoint [summary]` — persist swarm progress to both session branch entries and Collective checkpoint
- `/drones recover [swarm-id]` — restore swarm state from branch entries or the shared disk store (`<collective>/index/swarms/<id>.json`, also read by `brain swarm list|show`) after crash, compaction, model switch, or session loss; an unknown id fails closed and creates nothing
- `/drones stop` (alias `halt`) — stop the mission, flush checkpoint, and restore default OMP routing. The mission stays halted in the store, so the Queen starts nothing in that workspace until `/drones recover` or `brain swarm resume`, or until the operator deploys another mission himself. Drones still at work stay under the mission's rules, and default routing returns when the last one has reported. After `/new` or a session shutdown, drones of the ended session that have not reported are held (refused every tool after a stop) until they report or the drone timeout passes; a subagent the host says the present session spawned is not held by them. `/drones stop` and `/drones status` say so
- `/drones drop-drained` — end that hold now. The old jobs may still be running and are then unguarded by the extension; stop them in the host

## 3. OpenCode Go-First Model Routing & Quotas

Empirical OpenCode Go lineup verified via `omp models opencode-go` and OpenCode Go allowance docs (2026-12-29):

| Borg Role | OMP Agent(s) | Normal Go Route | Conserve Route (≥80% quota) | Rationale |
|---|---|---|---|---|
| **Gatherer** | `scout`, `gatherer` | `hy4-flash:low` → `deepseek-v4.1-flash:low` → `muse-ember-1.1:low` → `subq-savant-1.5:low` | `hy4-flash:low` → `deepseek-v4.1-flash:low` → `muse-ember-1.1:low` | `$100/mo` allowance (~60,700 req/5h), ZDR, cheapest reliable recon |
| **Mechanic** | `sonic`, `mechanic` | `muse-ember-1.1:low` → `hy4-flash:low` → `deepseek-v4.1-flash:low` | `hy4-flash:low` → `muse-ember-1.1:low` → `deepseek-v4.1-flash:low` | Fast mechanical batch updates |
| **Analyst** | `analyst` | `deepseek-v4.1-flash:high` → `subq-savant-1.5:medium` → `kimi-k3.2-flash:high` → `hy4-flash:high` | `deepseek-v4.1-flash:high` → `hy4-flash:high` → `muse-ember-1.1:medium` | Economical ZDR reasoning (`$100/mo`) + 4.2M-context fallback |
| **Builder** | `task`, `builder` | `muse-ember-1.1:high` → `deepseek-v4.1-flash:high` → `minimax-m4:high` → `hy4-flash:high` → `subq-savant-1.5:high` | `hy4-flash:high` → `deepseek-v4.1-flash:high` → `muse-ember-1.1:medium` | Strongest Go coding worker (`$60/mo`, 30d no-train) |
| **Auditor** | `reviewer`, `auditor` | `kimi-k3.2-flash:high` → `deepseek-v4-pro:high` → `hy4-flash:high` → `muse-ember-1.1:high` → `deepseek-v4.1-flash:high` | `hy4-flash:high` → `deepseek-v4.1-flash:high` → `muse-ember-1.1:high` | Filtered to exclude every writer's vendor family |
| **Sentinel** | `security-reviewer`, `sentinel` | `kimi-k3.2-flash:high` → `deepseek-v4-pro:high` → `minimax-m4:high` → `deepseek-v4.1-flash:high` → `hy4-flash:high` (in `hybrid`: `anthropic/claude-sonnet-5-6:high` first) | `deepseek-v4.1-flash:high` → `hy4-flash:high` → `kimi-k3.2-flash:high` | Strictly ZDR in Go mode; optional Claude Sonnet in `hybrid` |
| **Queen** | `second-opinion`, `queen` | Distinct family from lead (`kimi-k3.2-flash:high`, `deepseek-v4-pro:high`, `minimax-m4:high`, …); premium escalation only on explicit `--escalate` outside `strict-go` | `deepseek-v4.1-flash:high` → `hy4-flash:high` → `subq-savant-1.5:high` | Independent second opinion / hard-problem escalation |

### Routing & Safety Invariants
1. **Zero training-enabled models**: `opencode-go/beam-contributor` and `opencode-go/iceman-contributor-free` are unconditionally blocked.
2. **Strict-Go fail-closed**: Under `strict-go` policy or `opencode-go` preset, non-Go providers are never emitted (even on `--escalate` or quota exhaustion).
3. **Non-interference**: `before_subagent_spawn` returns `undefined` whenever no Borg swarm is actively dispatched, leaving `~/.config/omp-go/router` and `~/.config/omp-hybrid/router` completely untouched during ordinary sessions.
4. **Concurrency & overlap control**: Concurrency clamped to `1..4` (host has 4 cores; default 3). Parallel tasks within a wave must own disjoint file paths; overlapping writes are rejected before dispatch.
5. **Budgets & failure circuit breaker**: Caps total dispatches (`default 12`) and consecutive/total failures (`default 4`) per swarm, with 15-minute cooldown on failing models.
6. **No duplicated context / minimal chatter**: Subagents never receive `<untrusted-second-brain>` recall; waves are hub-and-spoke (no peer-to-peer drone loops).
7. **Human approval barriers**: Tasks containing destructive, privileged, remote-repo, merge, or publish patterns (`git push`, `git merge`, `git reset --hard`, `rm -rf`, `sudo`, `dd`, `mkfs`, `gh pr merge`, `npm publish`, etc.) are automatically flagged and block `/drones dispatch` until explicitly approved via `/drones approve <task-id>`.
8. **Checkpoint recovery**: Swarm state is persisted in OMP session branch entries (`borg.swarm`) and mirrored atomically (temp+rename) to the shared disk store `<collective>/index/swarms/<id>.json`, restored across `session_start`/`session_switch`/`session_branch`/`session_tree` (branch first, disk fallback on fresh sessions; explicit clears/reset boundaries still win), summarized in `session.compacting`, checkpointed to The Collective vault on `/drones checkpoint`, and readable standalone via `brain swarm list|show`. Budget/circuit-breaker halts checkpoint before halting. Waves auto-advance on task settle when autonomy is on (never past an unapproved gated wave); the final `reserveReview` dispatch slots are protected for auditor/sentinel roles.

## 4. Qualification Evidence & Remaining Limitations

Promoted to `main` from `feat/borg-command-system` at `71fc3f9` after fixing all four initial qualification defects (live concurrency enforcement, conflict-free in-place checkpoints, cache-friendly recall refresh with immediate redaction purging, and incremental Unimatrix indexing + automatic drone task tracking).

### Verified Evidence (`71fc3f9` on OMP `19.8.15`)
- **Automated suites:** `node --test tests/test_extension.mjs tests/test_borg_commands.mjs tests/test_borg_router.mjs` (30/30 passed) and `pytest -q` (166/166 passed).
- **Independent review:** Non-author Claude `security-reviewer` + OpenCode Go `reviewer` diff audits completed; all findings resolved and covered by regression tests.
- **Live OMP `19.8.15` targeted regression (`opencode-go/hy4-flash`):** verified command registration, conflict-free checkpoint updates (1 canonical file with full `history.git` revisions), incremental Unimatrix refresh without unwanted HTML publication, fail-closed disabled graphs, **96.5% prompt cache hit rate** on additive vault updates (`15,360` cacheRead / `559` input), and immediate removal of redacted text on subsequent turns.
- **Live OMP `19.8.15` strict-go swarm mission (`opencode-go/deepseek-v4.1-flash`, `maxConcurrency=2`):** verified deterministic over-cap spawn block, Go-first scout dispatch (`hy4-flash:low`), independent vendor review (`kimi-k3.2-flash:high`), zero premium escalation, automatic wave task tracking (`in-flight=0/2`, `dispatches=3/6`), live `collective_capture` + incremental `unimatrix_explore`, human-approval block on `git push --dry-run`, **80.8% cache hit rate**, and `$0.01180` total run cost.
- **Post-merge production smoke:** verified all vault files intact against a pre-migration manifest, `brain doctor` clean (0 secrets, 0 conflicts, 0 broken links), and live OMP RPC smoke against `omp-extension/second-brain.ts`.

### Autonomy Repair (`feat/borg-autonomy-repair`, isolated worktree, NOT installed/merged)

Motivating regressions: swarm `myafexkc` unrecoverable after session loss (branch-only persistence, deploy silently minting a new id), and routine research tasks blocked by approval patterns matching prose ("release notes", "deployment architecture", merge-base queries).

- **Dispatch vs action authorization separated:** authorization is enforced at the tool-execution boundary — `classifyCommand`/`classifyEval` parse the actual bash/eval argv (wrapper-aware: `env`/`sudo`/`timeout`/`nice`/`nohup`/`xargs`/`sh -c` recursion/eval shell-string extraction) and the `tool_call` gate spends a matching single-use human approval fail-closed under the store lock. The spawn-time check is a non-authoritative preflight with the same classifier; plan/deploy/wave-add staging heuristics (`checkApprovalGate`) remain only to mark waves `requiresApproval`. Prose mentions pass; every previously flagged destructive/privileged/remote case still flags (regression tests in `tests/test_borg_router.mjs`, incl. the §9b classifier corpus).
- **Cross-process ownership & global cap:** running tasks persist `ownerPid`/`ownerSession`/`heartbeatAt` (OMP extension and standalone Queen alike); owners refresh heartbeats in-process only while tasks run (no daemon). Recovery and the spawn critical section reset only non-live owners (dead pid + expired heartbeat, TTL `BORG_TASK_TTL_MS` default 15s), so recovery can no longer destroy genuinely active foreign work, and the concurrency cap counts live-owned persisted tasks from any process. Store lock hardened: 1s heartbeat utimes while held, dead-owner steal, inode-checked release. Residual: read-then-unlink TOCTOU on steal needs a >10s stall.
- **Standalone Queen:** `brain swarm deploy|dispatch|run|cancel` autonomously drives a swarm from the shared store (identical lock/JSON/ownership contract; lock never held during drone execution; per-dispatch heartbeat thread). Drone command defaults to an isolated omp subprocess, overridable via `BORG_DRONE_CMD` for tests.
- **Shared durable state:** disk store above + `brain swarm` CLI; recovery by id; resume-not-recreate on `deploy` (explicit `--new` replaces).
- **Configurable limits:** `borg-settings.json` defaults (autonomy on, 3 concurrency, 12 dispatches, 4 failures, 1 review-reserve slot) with per-deploy CLI overrides (`--failures`, `--reserve`, `--autonomy`, `--max-dispatches`).
- **Protected verification:** writers are soft-blocked (swarm stays alive) at the reserve boundary; auditor/sentinel may consume the reserved slots.
- **Evidence (dev copy):** `test_borg_router.mjs` 19/19, `test_borg_commands.mjs` 13/13, `test_extension.mjs` 4/4, `test_brain.py` 26 passed; bounded harness qualification (fake pi host, real extension + disk store + brain CLI): autonomous 3-wave/6-dispatch mission with auto-advance, recovery by id after simulated branch loss, breaker checkpoint — 14/14 checks PASS. Independent review (non-author reviewer) findings P1–P3 were addressed before this commit: autonomy no longer gates activation, passive disk recovery is active-only/once-per-session, auto-advance never passes failed tasks, and command-form coverage was widened without re-gating prose.
- **Live qualification (isolated store `/tmp/borg-live`, real economical drones, 2026-12-30):** swarm `swarm-myah6usc` completed 6/6 dispatches, 0 failures — wave 1: three concurrent drones (two scouts + one analyst probe of the gate), a cancellation settle that returned its task to `pending` and retried to completion, auto-advance to wave 2; driver process killed and a fresh process recovered the swarm by id; wave 2 synthesis drone auto-advanced to wave 3; at 5/6 a writer spawn was soft-blocked by the review reserve and the reserved slot admitted the reviewer drone (independent review: all synthesis claims confirmed, gate verdict PARTIAL self-consistent). Routed models: scouts `hy4-flash:low`, analyst `deepseek-v4.1-flash:high`, builder `muse-ember-1.1:high`, reviewer `kimi-k3.2-flash:high`; observed drone wall times 23–60s. Standalone direction proven both ways: `brain swarm list|show` reads the live store, and a brain-written probe swarm was recovered by id OMP-side (unknown ids refused). Cross-process race probe: six processes racing one 6-dispatch budget initially lost updates (counter stuck at 1–2); fixed with an advisory store lockfile + disk reload in the spawn/settle critical sections — re-probe admits exactly up to budget with the final slot reserve-blocked. Failure breaker proven on the live store path (synthetic failed settle at `maxFailures=1` halts with checkpoint). Known gate edges (documented, unchanged): segment-initial topical prose can still gate, quoted `/dev` examples flag via anywhere-rules, and wrapper positions (`sh -c`, `/bin/rm`, `env VAR=1 git push`) evade — perfect prose/command discrimination is undecidable by regex. Still pending owner approval; nothing is installed in production (see `docs/BORG-PRODUCTION-MIGRATION.md`).
- **Cross-interface qualification (isolated store `/tmp/borg-live`, real drones, 2026-12-30, after the ownership/classifier/Queen commits):** swarm `swarm-myai5i0n` completed exactly 5/5 dispatches, 0 failures — the standalone Queen deployed from `brain swarm` and self-drove wave 1 (two concurrent real omp drones) into wave 2; a fresh OMP-side recovery left the Queen's live foreign-owned wave-2 task `running` with ownership intact; after the Queen process was SIGKILLed and the 3s heartbeat TTL expired (live run override `BORG_TASK_TTL_MS=3000`; code default 15s), OMP-side recovery (fresh harness process, new code) reset that task to `pending`; an OMP-harness dispatch retried and completed wave 2 through the real spawn gate; at 4/5 a writer dispatch was refused by the review reserve; a fresh Queen process dispatched the wave-3 auditor (#5) whose marker file verified wave 2. Race probe re-run against the new code: 6 parallel spawns at cap 3 bound exactly 3 across processes with exact budget accounting; failure-breaker probe still trips at 1/1. Suites: `test_borg_router.mjs` 22/22, `test_borg_commands.mjs` 14/14, `test_extension.mjs` 4/4, `test_brain.py` 32/32. A later independent-review pass found 4 P2s (xargs operand peeling, eval argv-array exec, unlocked heartbeat write, nested-gate approval consumption); all fixed with corpus tests (commands now 15/15; race artifact `/tmp/borg-live/race-probe.log`). Execution channels are labeled as run: Queen = standalone python subprocesses spawning isolated omp drones; OMP retry = driver-harness-orchestrated isolated omp drone through the real extension gate. Nothing installed in production; owner approval still pending.

### Remaining Limitations
1. **OMP custom tool exposure:** In OMP `19.8.15`, extension tools (`collective_capture`, `collective_checkpoint`, `unimatrix_explore`) are surfaced through OMP's on-demand bash command bridge (`More commands (help on demand)`). Direct JSON tool-call exposure depends on OMP's own runtime configuration.
2. **Compaction recall stripping:** Keeping `<untrusted-second-brain>` recall blocks out of native compaction summaries relies on OMP passing live mutable message arrays to `session_before_compact`, which is undocumented OMP behavior and must be re-verified after OMP upgrades. Provider-side compaction is untested.
3. **Mid-session redaction invalidates warm prefix by design:** Strictly additive vault changes preserve the warm prompt prefix, whereas editing, redacting, deleting, or marking a previously recalled note `stale` immediately purges prior recall blocks (forcing prefix re-evaluation to preserve privacy and freshness).
4. **OMP built-in TTSR rules:** OMP's native TTSR rule injection notifications were measured and left unchanged due to negligible context overhead.
5. **The execution-boundary classifier reads text, not programs** (`authorizeCommand`/`sentinel_authorize_command`, round 3: `tests/test_sentinel_round3.{mjs,py}`, `classifier-boundary.json` `round3`). A program in a file (`python3 s.py`, `bash p.sh`, a Makefile or package.json script, a git hook written earlier) and code obfuscated past names (string escapes such as `"\x73ystem"`, encodings, arithmetic on names, reflection outside the listed APIs) are not visible to it: inline interpreter code that names a way to run a program, delete files or look a name up at run time is marked unclassifiable instead of trusted, and commands over 64 KiB (UTF-8) are unclassifiable without analysis (the linear self-grant check still runs). The sandbox and the human approval remain the boundary for what the text does not show.
6. **Backups & off-host transport:** Pre-migration local vault backup (`backups/pre-borg-migration-20261229-162759/vault.tar.gz`) is verified on disk, but automated/scheduled off-host backups, Google Drive sync, and Phase 3 ranking/automation remain unapproved and unimplemented.

## 5. Reference Baseline for Future Standalone Borg Harness

This qualified `main` revision (tagged `borg-v1.0.0-qualified`) is preserved as the **reference baseline** for a future standalone Borg harness. Standalone migration is **not started**.

Key reusable contracts preserved at this baseline:
- **Storage & CLI contract (`brain/brain.py`):** stdlib-only Python CLI over canonical Markdown + rebuildable SQLite FTS5/graph projections, secret/triage gates, conflict preservation, and in-place `checkpoint: true` updates with `history.git` provenance.
- **Pure routing & safety policy (`omp-extension/borg/router.ts`):** zero-I/O OpenCode Go-first role routing, training-model blocklist, strict-go fail-closed mode, vendor-independent auditor selection, ZDR sentinel constraint, disjoint write-path wave validation, dispatch/failure budgets, and human-approval barrier patterns.
- **Runtime orchestration & recall contracts (`omp-extension/borg/drones.ts`, `omp-extension/second-brain.ts`):** deterministic session/branch lifecycle hooks, live in-flight concurrency tracking, automatic wave task reconciliation, and additive-warm / redaction-purging recall management.
