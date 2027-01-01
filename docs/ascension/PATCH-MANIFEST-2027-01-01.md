# Patch-transfer manifest, audit of `candidate/queen-evolution` (2027-01-01)

For moving the audit fixes into the private production repository, whose history differs from this public one.

- **Base:** `e37f59d` here, described as the sanitized snapshot of production `14cfcbb`. Apply to a tree whose files equal `e37f59d`; check with `git diff --stat` against it first.
- **Result:** the head of `audit/queen-evolution-security`, the commit that adds this file (code last changed in `4ed94d6`; the commit after it adds only the two reports and the QUALIFICATION note).
- **No new dependencies.** Node 22 and Python 3.10+ as before; the unshare sandbox backend now also needs `setpriv` (util-linux), without which it fails closed.

## Integration order

Apply in this order. Each patch is the first-parent diff of one merge step; later ones depend on earlier ones (they touch the same files). The series was checked: applied in order with `git apply --index` on `e37f59d`, it reproduces the tree of the branch head exactly.

| # | Patch | Diff | Contents | Depends on |
|---|---|---|---|---|
| 1 | `01-round1-fixes.patch` | `e37f59d..0d34ac0` | Queen lifecycle (Q-1, A-1, A-2, A-4, A-6, A-7), Claude mode (D-1..D-3, A-9), sandbox (C-1, C-3, C-4, C-5 mount, C-10), OMP slots/sessions (B-2, B-3, B-6..B-10), Sentinel bypasses and approval binding (A-5, A-8, B-1, B-4, B-5) | base |
| 2 | `02-round1b-omp-workspace-parity.patch` | `0d34ac0..6bf6919` | OMP: one workspace spelling, no silent supersede, no mission control from the session shell | 1 |
| 3 | `03-round2-fixes.patch` | `6bf6919..d332747` | Review round 1 fixes (R1-1..R1-8, R2-1..R2-4, classifier over-blocking and residual bypasses) | 2 |
| 4 | `04-round3-fixes.patch` | `d332747..07a1d83` | Review round 2 fixes (early auditor, approval display, deploy over a stop, store writes, reaper marks, Claude link allowlist, git option commands, interpreter code, linear checks) | 3 |
| 5 | `05-round4-fixes.patch` | `07a1d83..ae6d0ed` | Review round 3 fixes (self-grant after wrappers, message stripping, nested stops, display escaping, store hard links, shelling programs, docs: limitation 6) | 4 |
| 6 | `06-final-fixes.patch` | `ae6d0ed..HEAD` | Round 4 review items (no stop at `/` or HOME holds the machine; reaper proves once), endurance script fix, C-7 checkpoint provenance, this report | 5 |

Generate any patch again with `git diff --binary FROM TO` on this repository, or take the per-commit history with `git log e37f59d..HEAD --no-merges` (73 non-merge commits; every fix commit names its finding id).

## Files touched

Code: `brain/brain.py`, `harness/claude_mode.py`, `harness/drone.py`, `harness/memory.py`, `harness/metering.py`, `harness/missions.py`, `harness/sandbox.py`, `omp-extension/borg/drones.ts`, `omp-extension/borg/router.ts`, `omp-extension/second-brain.ts`, `scripts/qualify_endurance.py`.
Docs: `docs/BORG_SYSTEM.md`, `docs/ascension/ARCHITECTURE.md`, `docs/ascension/AUDIT-2027-01-01.md`, this file.
Tests and fixtures: `tests/fixtures/approval-corpus.json`, `tests/fixtures/classifier-boundary.json`, `tests/fixtures/borg_env.mjs`, new `tests/test_*` files listed in the diff, and small setup changes in `test_borg_commands.mjs`, `test_shared_store.mjs`, `test_claude_mode.py`, `test_local_harness.py`, `test_review_fixes.py`, `test_omp_workspace_parity.mjs` (each explained in its commit message; no assertion removed).

## Existing test expectations that changed on purpose

Confirm these when reviewing:

- `test_borg_commands.mjs` "name-only sibling": an unidentified sibling drone is refused while a cancelled drone finishes (B-10, fail closed).
- `test_shared_store.mjs` "/new does not leave the guard on": the guard now stays until the job reports or times out (B-7).
- `test_borg_commands.mjs` budget-cap deploy now says `--supersede`, because the mission it replaces has a builder whose work no auditor reviewed (A-1).
- Corpus: `find . -name x -exec rm {} \;` and `ssh host` are now gated; `bash -c 'echo $HOME'` is open again; `brain --root=$R search x` is a self-grant (unquoted expansion); `python3 -c "import os; os.unlink('a')"` is unclassifiable.
- `test_claude_mode.py`: two end-to-end tests reach the fake provider over HTTPS on 127.0.0.2, because a loopback base URL now marks a rehearsal in which Claude mode is refused.

## Behaviour changes operators will notice

- New approval requests: `git rm`, `unlink`, `rimraf`, `find -exec rm`, `tar --remove-files`, `ssh host cmd`, `su`/`pkexec`/`run0`, `eval "$(…)"`, inline interpreter code that runs programs, git options that run commands.
- `brain swarm resume`, `--reset-failures`, `recover --run` and a deploy over a stopped or halted mission need an interactive terminal.
- The Queen waits for an audit before replacing a mission where a drone worked; OMP `/drones deploy --new` over running or unaudited work needs `--supersede`.
- New OMP command `/drones drop-drained`; `/drones status` and `/drones approve` show the exact command an approval covers.
- Drone calls carry `max_tokens` only when a limit or price was checked against the call.
- Claude mode refuses rehearsals, missions of another conversation when scoped, workspaces with `.claude/` or links outside the allowlist, and runs beside another live drone in the workspace.

## Research (separate, not for deployment)

`research/evolution-methodology` from `candidate/evolution-research` (`e28cca8`), 5 commits, patch `research-01-evolution-methodology.patch` (`e28cca8..f05bfc6`). It does not contain the security fixes above and must not be merged with them without a reconciliation plan.
