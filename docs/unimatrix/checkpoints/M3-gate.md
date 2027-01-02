# M3 Gate Record — Router Policy + Swarm Store with Protected Budget Reservations

**Status: PASS (round 4, both axes CLEAR).** Budget recovered via user-side reset; probe scout confirmed capacity, then Reviewer + Sentinel round-4 pair on `8fe24c4` both returned CLEAR (3 non-blocking P3s, fixed in `2675fd5`). Final full suite: **282 passed**. M4 may proceed.

## Commits

- `b16a91e` M3 Build: `harness/router.py` (33-export faithful port of baseline `router.ts`), `harness/swarm.py` (schema-v1 store, protected pools), `tests/test_router.py`, `tests/test_swarm_store.py`
- `1540331` Round-1 fixes (both axes BLOCKED)
- `651d1a3` Round-2 fixes (Reviewer CLEAR; Sentinel BLOCKED P2-1/P2-2)
- `8fe24c4` Round-3 fixes (Sentinel BLOCKED residual P2 exception-parity + 2 P3)
- `2675fd5` Round-4 P3 fixes (benign-text denial reasons, in_flight pool/kind cross-check, nesting depth bound)

## Gate verdicts

| Gate | Verdict | Evidence |
|---|---|---|
| G3.1 Router equivalence | **CLEAR** | Reviewer round 1: 33/33 exports, 1,440-vector differential vs baseline `routeDrone`, helpers/approval/`--dry-run` quirk/clamp/half-up rounding all match; unchanged since |
| G3.2 Invariants | **CLEAR** | Approval blocks dispatch both directions; training/non-Go/ZDR/auditor invariants; `git push --dry-run` flagged (baseline quirk, pinned); role always derived from agent |
| G3.3 Strict-go mission | **CLEAR** | Live mission test + reviewer 150-op randomized parity check: counters == decision log, zero non-Go/training selectors, auditor independence |
| G3.4 Fail-closed recovery | **CLEAR** | Corrupt/truncated/FS-shape/deep-nesting stores all raise `SwarmStoreError`, never reset; depth bound ≤64 in `_validate_state` |
| G3.5 Gate record | This file (incomplete status recorded) | — |
| G3.6 Protected reservations | **CLEAR** | Pools 3/4/3(protected)/2, forward-only rollover, dev kinds can never draw verification, `policy_violation`/`role_kind_mismatch` denials, exhaustion = typed denial + `waiting_kinds` + decision log, no force path (both axes r2/r3) |
| G3.7 Atomicity/refund/recovery | **CLEAR** | `flock` load-modify-save (mkstemp 0600 + atomic replace, O_NOFOLLOW, post-flock inode recheck); cancel refunds only pre-provider; stranded reconciliation deterministic; 8-process × 10-attempt test admits exactly pool capacity |

## Review history

- **Round 1** (`b16a91e`): Reviewer BLOCKED (approval wildcard `or` bug, approval burned on denial, sticky halt, unrecorded router-block denials, completed-task validation, corrupt-counter KeyError, 2 false-green tests). Sentinel BLOCKED (same approval findings + under-validated state, symlink/tmp clobber, `admit()` policy bypass, wave-index bug, dup deny logs). Router port itself CLEAR both axes.
- **Round 2** (`1540331`): Reviewer **CLEAR** all gates (2 P3s). Sentinel BLOCKED: P2-1 `add_task` minted `approved=True` / allowed `requires_approval=False` un-gating; P2-2 exception-type parity gaps; P3-3/4/5/6.
- **Round 3** (`651d1a3`): Sentinel BLOCKED on residual P2-2 (`.unimatrix` regular file, pre-flock lstat race) + P3 role-override spoof + JSON ValueError/RecursionError. P2-1, P3-4, P3-5, P3-6 confirmed CLOSED.
- **Round 3 fixes** (`8fe24c4`): all r3 findings addressed + regression tests (`test_filesystem_shapes_fail_closed_as_swarmstoreerror`, `test_admit_role_param_cannot_spoof_agent_role`).
- **Round 4** (`8fe24c4`, after budget recovery): Reviewer **CLEAR** (confidence 0.93; host checks incl. 150-op parity + 8-process single-approval race) and Sentinel **CLEAR** (all r3 bypasses re-verified closed). Three non-blocking P3s total, all fixed in `2675fd5` with regression tests.

## Tests

Full suite after `2675fd5`: **282 passed** (lead-run, ~92s; 52 M3 tests: 20 router vectors + 32 store/reservation incl. multiprocessing exact-capacity and round-1..4 regressions). Production `~/collective` clean at every check (read-only reference only).

## Resource consumption

Prior cycle 12/12 (probe, M2 reviews ×4, M3 Gather ×2, Verify r1 ×2, r2 ×2, Sentinel r3 ×1) — checkpoint-and-wait recorded, no bypass. Recovery cycle: 1 probe scout + Verify round-4 pair = 3 dispatches. Models: reviewer `opencode-go/hy4-flash:high`, security-reviewer `opencode-go/kimi-k3.2-flash:high`, scouts Muse low.

## Next step

M4 per `MASTER_PLAN.md` (Unimatrix graph/HTML parity). Production read-only throughout.
