# Borg Autonomy Repair — Production Migration & Rollback Procedure

Prepared 2026-12-30 on branch `feat/borg-autonomy-repair` (dev worktree only).
**Status: NOT executed.** Production `~/collective` is untouched. Installation,
merge, and publish each require explicit owner approval.

## What changes in production

| Piece | Production today (`ce1404e`) | After migration |
|---|---|---|
| `omp-extension/borg/drones.ts`, `router.ts` | 0.9.0-era swarm logic (branch-only events, prose-gating approval rules) | Autonomy repair: shared atomic disk store + advisory store lock, segment-anchored approval gate, auto wave advance, review reserve, fail-closed recover |
| `omp-extension/second-brain.ts` | Registers drones without store dir | Passes `BORG_SWARM_DIR` or sibling `index/swarms` to the store |
| `brain/brain.py` (+ `bin/brain` entry) | No `swarm` subcommand | `brain swarm list|show` plus the standalone Queen (`deploy|dispatch|run|cancel`) driving the same store |
| `~/collective/index/swarms/` | Absent | Created on first persist (atomic `<id>.json` files, `.lock` transient) |
| `~/collective/index/borg-settings.json` | Absent (built-in defaults apply) | Optional; create only to override defaults |

Defaults (no settings file needed): autonomy on, concurrency 3, dispatches 12,
failures 4, review reserve 1, waves 6.

## Pre-flight checks (all must pass before touching production)

Run in the dev worktree, one suite at a time:

```sh
cd /tmp/collective-borg-dev
node tests/test_borg_router.mjs      # 22/22
node tests/test_borg_commands.mjs    # 15/15
node tests/test_extension.mjs        # 4/4
python3 -m pytest tests/test_brain.py -q   # 32 passed
python3 brain/brain.py doctor        # or production bin/brain doctor equivalent
```

Record provenance before installing: HEAD, merge-base with the production base
(`ce1404e`), ahead/behind counts. Confirm production `~/collective` is clean
(`git -C ~/collective status --porcelain` shows nothing you did not expect).

## Install (owner-approved step)

1. Land the branch in production by the owner's chosen route (merge of
   `feat/borg-autonomy-repair` into production, or cherry-pick). Do not
   force-push or rewrite shared history.
2. Ensure the OMP extension registration points at the updated
   `omp-extension/second-brain.ts` (profile `config.yml` extension path).
   No new dependencies were introduced.
3. Ensure `bin/brain` (or the installed `brain` command) runs the updated
   `brain/brain.py`. Verify `brain swarm list` runs (empty store is fine).
4. Optional: create `~/collective/index/borg-settings.json` from the defaults
   above. Omit it to use built-in defaults.
5. Restart OMP so the new extension loads. Start a scratch session.

## Smoke checks (read-only first, then one tiny real mission)

- `brain swarm list` returns valid JSON with `store` and `settings` fields.
- In a scratch OMP session: `/drones status` shows idle with no swarm forced.
- `/drones deploy <trivial goal>` creates `index/swarms/swarm-*.json`;
  `/drones status` shows dispatches 0/12, reserve 1.
- Dispatch one scout; confirm the swarm file's `dispatchesUsed` increments and
  survives restart via `/drones recover <id>` in a fresh session.
- `/drones stop` at the end of smoke tests.

## Rollback

1. Restore the pre-migration extension and brain files from production base
   `ce1404e` (checkout those paths from that commit in `~/collective`).
2. Remove `~/collective/index/swarms/` and `~/collective/index/borg-settings.json`
   if created (the old code ignores them, but remove to avoid confusion).
3. Restart OMP. Verify `/drones status` idle and `brain doctor` healthy.
4. Any swarm created under the new code is abandoned (its JSON may remain as
   evidence under a backup name if desired; production code never reads it).

Rollback is file-level and needs no data migration: the old code persists only
branch entries, and the new store files are additive.

## Known limitations carried into production

- Authorization is enforced at the tool-execution boundary, not by mission
  text: `classifyCommand`/`classifyEval` (router.ts) parse the actual
  bash/eval argv — wrapper-aware (`env`, `sudo`, `timeout`, `nice`, `nohup`,
  `xargs`, `sh -c` recursion, eval shell-string extraction) — and the
  `tool_call` gate consumes a matching single-use human approval fail-closed
  under the store lock. The spawn-time check is a non-authoritative preflight
  using the same classifier on the task text; the plan/deploy/wave-add
  `checkApprovalGate` staging heuristics remain only to mark waves
  `requiresApproval` (auto-advance already refuses to enter unapproved gated
  waves). Residual evasion surface: commands hidden inside files/scripts the
  classifier cannot see, argv split across variables, and pipelines into
  decoders/interpreters (`… | base64 -d | bash`) whose inner command is
  data, not argv — the boundary gate sees what the shell actually receives
  in the common cases, not a proof.
- Cross-process ownership is persisted, not per-session: a running task
  records `ownerPid`/`ownerSession`/`heartbeatAt` at bind time in both the
  OMP extension and the standalone Queen; the owner refreshes the heartbeat
  in-process (unref'd interval / per-dispatch thread) while it lives.
  Recovery and the concurrency cap treat a task as genuinely active only
  while ownership is live (heartbeat fresher than `BORG_TASK_TTL_MS`,
  default 15s, or alive owner pid with heartbeat <60s); only dead/stale
  owners are reset to pending. The concurrency cap is therefore global
  across processes (verified by race probe: 6 parallel spawns, exactly 3
  bound at cap 3, budget exact). The store lock is still advisory
  (lockfile + disk reload, 1s heartbeat utimes while held, dead-pid and
  >10s steal, inode-checked release): spawn reservation fails closed when
  the lock is unavailable, settle/operator paths are best-effort fail-open
  after ~3s. Read-then-unlink TOCTOU on lock steal remains (window needs a
  >10s stall). Avoid multiple concurrent processes issuing operator
  commands against one swarm; automated spawn/settle paths are the locked
  ones.
- Standalone Queen (`brain swarm deploy|dispatch|run|cancel`) shares the
  identical lock/JSON/ownership contract and never holds the lock during
  drone execution. Drone command defaults to an isolated omp subprocess
  (`borgqual` profile); `BORG_DRONE_CMD` overrides it for tests. It proves
  dispatch/coordination from outside OMP, not just shared-store reads.
- `brain swarm` summary labels a completed swarm `STAGED`; treat
  `active:false, halted:false` plus `lastCheckpoint` as the completion signal.
- Passive session-start disk recovery adopts only ACTIVE swarms, once per
  session; halted swarms need explicit `/drones recover <id>`.

## Evidence basis

Live qualification in an isolated store (`/tmp/borg-live`, 2026-12-30): mission
swarm `swarm-myah6usc` completed 6/6 dispatches with 0 failures through
concurrent drones, cancellation-retry, kill/restart recovery by id, auto wave
advance, review-reserve soft-block, and an independent reviewer drone.
Cross-process race probe and failure-breaker probe results are summarized in
`docs/BORG_SYSTEM.md` ("Autonomy Repair" → "Live qualification").

Cross-interface round (2026-12-30, same isolated store, commits `742ecd9` +
`8d9b7df`): swarm `swarm-myai5i0n` completed exactly 5/5 dispatches with
0 failures — standalone Queen deployed and self-drove wave 1 (2 concurrent
real drones) plus wave 2; OMP-side recovery left the Queen's live
foreign-owned wave-2 task `running`; after the Queen was SIGKILLed and the
heartbeat TTL expired, OMP recovery reset it to `pending`; an OMP-harness
dispatch retried and completed wave 2; a writer dispatch at 4/5 was refused
by the review reserve; a fresh Queen process dispatched the wave-3 auditor
(#5, audit marker verified). Race probe re-run: cap exact across 6 parallel
processes (artifact: `/tmp/borg-live/race-probe.log`). Suites: router 22/22,
commands 14/14, extension 4/4, brain 32/32.
