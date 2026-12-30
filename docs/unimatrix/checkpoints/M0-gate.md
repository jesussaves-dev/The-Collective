# M0 gate record — Operation Unimatrix 01

Date: 2026-12-29. Verdict: **PASS** (independent reviewer: CLEAR-WITH-P3,
no P1/P2 remaining; P3 polish applied). Evidence is host-observed unless
labelled source-read.

| Gate | Command / evidence | Observed |
|---|---|---|
| G0.1 | `git -C ~/collective rev-parse HEAD` + `describe --tags` | `ce1404eb0b5b14ea52a96813909cde8b5e087984`, `borg-v1.0.0-qualified` |
| G0.2 | `python3 scripts/gen_inventory.py --check` | exit 0: 16 top-level, 8 unimatrix, 33 router exports (`docs/inventory.json`) |
| G0.3 | `seed_dev_vault.sh /tmp/...` (156 notes) + copy `brain/brain.py` into `<tmp>/brain/`, `BRAIN_NO_METRICS=1 brain.py doctor` | `secret_notes=0`, `conflicts=[]`, vault under `/tmp`; reviewer independently re-ran and confirmed production `index/brain.db` + `vault/.brain/write.lock` mtime/size unchanged |
| G0.4 | `pytest tests/test_m0_scaffold.py -q` (sandboxed HOME) | 16 passed; refusals assert zero filesystem creation: prod root, inside prod repo, inside source vault, ancestor of source, symlink target; missing/empty source refused before mkdir |
| G0.5 | `TestProjectRegistry` + `TestDroneRegistry` | fixture notes resolve (projects/<slug>/ prefix, vault-root frontmatter); unmapped → `shared` read / `inbox` slug (`00-inbox/` dir) write; `BRAIN_PROJECT` wins; objectiveBinding exists in fixture; drone IDs match `^drone:\d{2}:\d{6}-[0-9a-f]{8}$`, one `borg-queen` + one `seven-of-nine` reserved seat |
| G0.6 | `docs/COMPACTION.md` §7 | ≥1 sentinel case per documented hook (`UNIMATRIX-SENTINEL-7F3A`); splice forbidden/gated with G2.5 waiver terms; summary-residue acceptance §4.5 |
| G0.7 | this file | — |

## Wave counters (manual tally, pre-M3 store)

- Gather: 3 scouts (hy4-flash:low), 3 dispatches, 0 failures.
- Build: 2 builders (muse-ember-1.1:high) + lead scaffold/seeder/tests.
- Verify: 1 reviewer (kimi-k3.2-flash:high, non-author): round 1 BLOCKED
  (2×P1, 4×P2 — all fixed), round 2 still BLOCKED narrowly (3×P2 — fixed),
  round 3 CLEAR-WITH-P3 (3 polish items applied).
- Production: `git status` clean at every check after residue removal;
  one incident: early test created empty `vault/dev-copy/{vault,index}`
  dirs in production (my seeder bug); removed with `rmdir` (verified empty),
  seeder rewritten validate-before-write + sandboxed tests since.

## Known residue / honest limits

- Local `dev-vault/` seed copy may exist in the working tree (gitignored).
- `CompactionResult` shape remains unknown [INFERENCE-gated, M2 G2.5].
- Provider-native compaction lanes untested (unchanged from baseline).
