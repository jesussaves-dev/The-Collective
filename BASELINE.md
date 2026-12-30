# Reference baseline (immutable)

| Field | Value |
|---|---|
| Production repository | `~/collective` (preserved untouched; operational system) |
| Commit | `ce1404eb0b5b14ea52a96813909cde8b5e087984` |
| Tag | `borg-v1.0.0-qualified` (annotated tag object `7756408c1d95b18101c309d8234d19f8a22821ef`, peels to commit above) |
| Qualification | 196/196 regression tests: 166 `pytest` (8 Python files) + 30 `node --test` (3 `.mjs` files), per `docs/BORG_SYSTEM.md:88-90` at baseline |
| Documentation | `~/collective/docs/BORG_SYSTEM.md` (§5, lines 104-110: standalone reference baseline) |

## Isolation rules

- Development and testing use **isolated vault copies only** (`scripts/seed_dev_vault.sh`
  or the committed synthetic fixture under `fixtures/vault-synthetic/`).
- The production vault, its `index/brain.db`, and `vault/.brain/history.git` are
  never written by this repository's tooling. `seed_dev_vault.sh` refuses any
  target inside the source vault or equal to the production root.
- Baseline suites already isolate by filesystem layout: `<root>/brain/brain.py`
  + `<root>/vault/` + `<root>/index/` (`brain.py:13-16`), with `BRAIN_NO_METRICS=1`;
  there is no `BRAIN_HOME`/`BRAIN_VAULT` env var at baseline. Standalone M1 must
  parameterize this explicitly — see `docs/CONTRACTS.md`.
- No production migration and no remote push from this repository without
  explicit approval. This repo starts with no remote.

## Borrowed evidence (Gather wave, M0)

- Contract inventory: `brain/brain.py:2317-2548` (CLI), `omp-extension/borg/router.ts:1-10,179-524`
  (pure policy, zero I/O), hook coupling in `second-brain.ts` / `drones.ts`.
- Compaction: documented `session.compacting`/`context`/`before_agent_start`
  contracts (`omp://extensions.md:698-770`, `omp://compaction.md:348`) vs the
  undocumented `session_before_compact` mutable-array splice
  (`second-brain.ts:302-309`, flagged at `docs/BORG_SYSTEM.md:97`).
- Test isolation: per-suite mechanisms in `tests/test_gate.py:12-42`,
  `tests/test_unimatrix.py:42-56`, `tests/test_borg_commands.mjs:10-55`.
