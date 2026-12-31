# Unimatrix — Standalone Borg Harness

A standalone, local-first Borg harness: persistent memory (The Collective),
project-isolated knowledge relationships (Unimatrix), selective ingestion
(Assimilate), and Go-first drone swarm orchestration (Drones), built as one
cohesive terminal command center. Identity is Borg-cohesive — a Queen hub,
named drone roles, collective memory, assimilation, and a cube/grid visual
language — not merely a green colour theme applied to a generic dashboard.

This repository is developed in complete isolation from the production
system it is modelled on. It starts with **no remote**, and nothing here may
touch production without a separate, explicit human approval (see
[Isolation rules](#isolation-rules) and milestone M6 in
[MASTER_PLAN.md](MASTER_PLAN.md)).

## Reference baseline

| Field | Value |
|---|---|
| Production repository | `~/collective` (preserved untouched; operational system) |
| Baseline commit | `ce1404eb0b5b14ea52a96813909cde8b5e087984` |
| Baseline tag | `borg-v1.0.0-qualified` |
| Qualification at baseline | 196/196 tests (166 pytest + 30 node) on OMP 19.8.15, per `docs/BORG_SYSTEM.md` at baseline |
| Baseline documentation | `~/collective/docs/BORG_SYSTEM.md` §4 limitations, §5 reference baseline (lines 104–110) |

Full provenance, borrowed evidence, and the committed synthetic fixture are
recorded in [BASELINE.md](BASELINE.md). Architecture and the
documented-vs-undocumented boundary are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md);
milestones M0–M6 with testable exit gates are in [MASTER_PLAN.md](MASTER_PLAN.md).

## Isolation rules (non-negotiable)

1. **Isolated vault copies only.** Development and tests run against
   `scripts/seed_dev_vault.sh` copies or the committed synthetic fixture
   under `fixtures/vault-synthetic/`. The production vault, its
   `index/brain.db`, and `vault/.brain/history.git` are never written by
   this repository's tooling. The seed script refuses any target inside the
   production repo or inside the source vault.
2. **No production migration and no remote push** from this repository
   without explicit approval. This repo starts with no remote.
3. **OpenCode Go only.** All model-routing assumptions are OpenCode Go
   models. No premium escalation, ever, under the standalone profiles.
4. **Documented interfaces only.** Compaction/recall behaviour may use only
   documented OMP hooks (`session.compacting`, `context`,
   `before_agent_start`). The baseline's undocumented
   `session_before_compact` mutable-array splice is forbidden/gated — see
   [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#documented-vs-undocumented-boundary).
5. **Checkpoint on every gate.** Every milestone gate writes a checkpoint
   (pass, fail, or blocked) before work proceeds — see
   [MASTER_PLAN.md](MASTER_PLAN.md#global-rules-checkpoints-budgets-waves).

## Status

M0–M6 are recorded under `checkpoints/`. Operation 01 is a development
branch of `unimatrix-v1.0.0-qualified`, not a production migration.

### Terminal

`bin/unimatrix gather --root DIR` opens the read-only command center.
Use `?` for keys, `0` for overview, `1`–`3` for lanes, `d` for live links,
`a` for blocked tasks, `l` for activity, `j`/`k` to scroll and `q` to quit.
Reviewing a gate does **not** approve it. `--once` prints a snapshot.

Run `bin/unimatrix` from your project. First connection offers a read-only
link to a compatible OMP API key or hidden API-key entry for a preset or
custom OpenAI-compatible endpoint. Linking reads the selected account
from `~/.omp/agent/agent.db` on demand; it never imports OAuth sessions
or encrypted entries. Manual keys require `secret-tool` and an unlocked
desktop Secret Service. There is no plaintext fallback. Only enter keys
at the hidden prompt, never in messages, profile names or URLs.

Setup requests `/models` after confirmation, not a paid chat completion.
A listed model does not guarantee chat or tool access. Your first message
may incur charges. Use **Ctrl-O** between turns or `bin/unimatrix providers`
to add, replace, remove, test or switch providers and assign drone models.
Drone assignments remain subject to strict OpenCode Go and review rules.
Preferences live in `$XDG_CONFIG_HOME/unimatrix/providers.json` (default
`~/.config/unimatrix/providers.json`); removing a link leaves OMP untouched.

An automatic chat resumes in the same project. Switching providers keeps
history and sends it with the next turn. Use `bin/unimatrix chat --new`
for a fresh conversation or `chat --root DIR --session NAME` for explicit
selection. For scripts, `UNIMATRIX_MODEL` and `UNIMATRIX_API_KEY` (or
`OPENCODE_API_KEY`), optionally `UNIMATRIX_BASE_URL`, override saved
settings as a unit. Incomplete overrides never borrow saved credentials.
A base URL on this machine, or `UNIMATRIX_OFFLINE=1`, also overrides the models
saved per drone role and refuses requests to any other host.

`Ctrl-G` toggles
the command center without losing your draft; `Ctrl-P/N` scroll, `Ctrl-U`
clears input, `Ctrl-X` stops an active turn, `Ctrl-D` exits. Check history
before resending after cancellation. Piped input remains one-shot.
`LAST` shows reported usage for the latest response, not a bill or a
running total. Missing values appear as `—`. `s` then `m` toggles motion;
set `UNIMATRIX_REDUCED_MOTION=1` or `NO_COLOR=1` for launch preferences.

## Layout

| Path | Purpose |
|---|---|
| `MASTER_PLAN.md` | Milestones M0–M6: scope, exit/qualification gates, dependencies, forbidden actions, waves and budgets |
| `docs/ARCHITECTURE.md` | Layered architecture, documented-vs-undocumented boundary, what is intentionally not carried forward |
| `BASELINE.md` | Immutable baseline provenance (`ce1404e`, `borg-v1.0.0-qualified`) and borrowed evidence |
| `fixtures/vault-synthetic/` | Committed synthetic vault fixture for isolated tests |
| `scripts/seed_dev_vault.sh` | Seeds an isolated dev vault (Markdown only, refuses production targets) |
| `checkpoints/` | One checkpoint record per milestone gate (`checkpoints/M<n>-gate.md`) |
| `tests/` | Standalone test suites (created per milestone) |
| `dev-vault/`, `index/`, `.brain/` | Isolated runtime state; gitignored, never committed |

## Pillars (carried forward as behaviour, not as host-bound code)

- **The Collective** — persistent memory, objective binding, checkpoint
  recovery over canonical Markdown + rebuildable SQLite FTS5 projection.
- **Unimatrix** — project-isolated relationships: neighbors, deps, impact,
  path, gaps, hubs, and private offline HTML maps.
- **Assimilate** — selective ingestion through the secret/triage gate;
  conflicts preserved as unresolved, secrets refused.
- **Drones** — Queen-directed waves (Gather → Build → Verify), OpenCode
  Go-first routing, concurrency/budget circuit breakers, and human-approval
  barriers for destructive, privileged, remote, merge, or publish actions.
