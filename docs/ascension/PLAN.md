# Operation Unimatrix — Collective Ascension: master plan & checkpoints

Branch: `ascension/collective-unimatrix` (from `main` `a2a7e51`). Never merged
to `main` by the agent; the owner reviews the integration PR.

Resume rule: read this file, then `git log --oneline main..HEAD`. Each
milestone lists its exit evidence; a milestone is only ticked with that
evidence in a commit.

## Baseline (measured 2026-12-30, this container, Python 3.13, Node 22, root)

| Tree | Python | Node | Notes |
|---|---|---|---|
| main | 167 pass, 1 fail | 30/30 | the failure is a chmod-denial test that cannot fail as root |
| candidate/borg-autonomy-repair | 173 pass, 1 fail | 41/41 | same root-only test |
| candidate/op02-unified-consciousness | 174 pass, 1 fail | 32/32 | same root-only test |
| candidate/unimatrix-op03-web-ui | 584 pass, 2 fail, 6 skip | — | root-only test + M0 scaffold pin to a missing production tree |

## Architecture decisions

1. **One brain.** The standalone OP02/OP03 `brain/brain.py` is the Collective
   OP02 brain byte-for-byte; the integrated repo keeps one copy.
2. **OP02 + autonomy repair reconcile, neither supersedes.** OP02 supplies
   protocol 2.0/schema v3, claim discovery, configurable roots; autonomy
   repair supplies the shared swarm store, cross-process ownership, global
   cap and the standalone Queen.
3. **One authoritative execution-boundary policy** (`authorizeCommand`/
   `authorizeEval` in TS, ported to Python for the harness): strict
   read-only allowlist, argv classifier, recursive opening of substitutions
   and one-liners, conservative keyword fallback only for opaque forms.
   Free-text staging gates are advisory.
4. **One mission store.** `index/swarms/<id>.json` (autonomy contract) is the
   only mission/swarm state. The standalone pool store
   (`harness/swarm.py`, `.unimatrix/swarm-state.json`) is superseded; its
   protected verification pool maps to `reserveReview`.
5. **Provider-independent drones.** Drones are executed by `unimatrix drone`
   (harness agent, OpenAI-compatible provider, role-scoped tools gated at
   the execution boundary) or by OMP; `BORG_DRONE_CMD` selects.

## Milestones

- [x] M1 Reconcile Collective candidates (commit "Merge candidate/borg-autonomy-repair onto OP02"): node 43/43, python 180.
- [x] M2 Standalone harness on the one brain (commit "Integrate the standalone Unimatrix harness"): python 584 pass, parity 4/4.
- [x] M3 One mission store (commits "One mission store", "Queen autonomy on the one store"): 11 store tests, cross-interface field preservation.
- [x] M4 Drone executor (commit "Drone executor"): 9 tests incl. simulated end-to-end mission.
- [x] M5 Queen tools + directive (commit "Queen autonomy"): test_queen_autonomy 4/4.
- [x] M6 Borg web interface from the prototype, all panels on real endpoints (commit "Borg web interface"): test_webui_static + test_op03_web.
- [x] M6b Independent review rounds 1 and 2, all findings fixed with tests (commits e5979ab..56399d2): python 554 passed / 7 skipped, node 49/49, parity 250/250.
- [x] M7 Benchmarks (`scripts/bench_ascension.py`, `bench-2026-12-30.json`), docs (ARCHITECTURE, INSTALL, REPORT), integration PR for owner review. Screenshots not taken (no browser here; `scripts/screenshot_views.py` provided).

### Final Ascension (same day)

- [x] F1 One contained executor for every drone, OMP included (`e151c8f`).
- [x] F2 Global usage ledger and daily limits (`2ae0cac`).
- [x] F3 Cross-interface stop and cancel reach drones inside OMP (`8c7ca03`).
- [x] F4 Restart recovery and mission continuation (`9da50be`): tests/test_recovery.py.
- [x] F5 Web UI qualified against a live synthetic backend in jsdom (`a2c4ebb`); screenshot script for desktop, tablet and phone (not run: no browser).
- [x] F6 Endurance qualification and automatic compaction (`9e42121`).
- [x] F7 Migration and rollback rehearsal on a synthetic install (`d4ecdcb`): 15/15.
- [x] F8 Artix/OpenRC: no init-system dependency, optional OpenRC service, host check (`661f628`).
- [x] F9 Independent review rounds 3 and 4, every confirmed finding fixed with tests (`4985da1`, `1912ad9`, `e737582`): python 596 passed / 8 skipped, node 54/54, parity 260/260.
- [x] F10 Final benchmark (`bench-final-2026-12-30.json`), docs, PR update.

Open items for a next round are listed in REPORT.md under "Known limitations".
