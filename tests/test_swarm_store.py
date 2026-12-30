"""Swarm store + protected budget-reservation tests (G3.2-G3.7)."""

import multiprocessing
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness import router as R
from harness.swarm import (
    DEFAULT_ALLOCATION,
    AllocationError,
    Denial,
    Reservation,
    SwarmStore,
    SwarmStoreError,
    validate_allocation,
)


def make_store(tmp_path, **kw):
    store = SwarmStore(tmp_path)
    kw.setdefault("max_concurrency", 4)
    store.init_swarm(goal="test mission", **kw)
    return store


def admit_done(store, kind, agent="task", model=None):
    res = store.admit(kind, agent, model=model)
    assert isinstance(res, Reservation), res
    store.complete(res.reservation_id)
    return res


# ------------------------------------------------------------ allocation

def test_default_allocation_3_4_3_2():
    assert validate_allocation(dict(DEFAULT_ALLOCATION), total=12) == {
        "gather": 3, "build": 4, "verification": 3, "corrections": 2}


def test_allocation_validation_rejects_bad_configs():
    with pytest.raises(AllocationError):
        validate_allocation({"gather": 3, "build": 4, "verification": 0, "corrections": 5})
    with pytest.raises(AllocationError):
        validate_allocation({"gather": 3, "build": 4, "verification": 3, "corrections": 2},
                            total=10)
    with pytest.raises(AllocationError):
        validate_allocation({"gather": -1, "build": 4, "verification": 3, "corrections": 2})
    with pytest.raises(AllocationError):
        validate_allocation({"gather": True, "build": 4, "verification": 3, "corrections": 2})
    with pytest.raises(AllocationError):
        validate_allocation({"gather": 3, "build": 4, "verification": 3})


def test_per_mission_reallocation_and_lock_after_dispatch(tmp_path):
    store = make_store(tmp_path)
    store.configure_allocation(
        {"gather": 2, "build": 5, "verification": 2, "corrections": 3})
    snap = store.snapshot()
    assert snap["pools"] == {"gather": 2, "build": 5, "verification": 2, "corrections": 3}
    assert snap["max_dispatches"] == 12
    admit_done(store, "build")
    with pytest.raises(AllocationError):
        store.configure_allocation(
            {"gather": 3, "build": 4, "verification": 3, "corrections": 2})


# ------------------------------------------------------------ G3.6 pools

def test_build_rollover_draws_gather_remainder_only(tmp_path):
    store = make_store(tmp_path)
    drawn = [admit_done(store, "build").pool for _ in range(7)]
    assert drawn == ["build"] * 4 + ["gather"] * 3
    denial = store.admit("build", "task")
    assert isinstance(denial, Denial) and denial.reason == "pool_exhausted"
    assert denial.checkpoint_required is True
    snap = store.snapshot()
    assert snap["pools"] == {"gather": 0, "build": 0, "verification": 3, "corrections": 2}
    assert "build" in snap["waiting_kinds"]


def test_development_never_consumes_verification_capacity(tmp_path):
    store = make_store(tmp_path)
    for _ in range(7):  # build pool + gather rollover
        admit_done(store, "build")
    for _ in range(2):  # corrections own pool
        admit_done(store, "corrections", agent="task")
    snap = store.snapshot()
    assert snap["pools"]["verification"] == 3  # untouched, protected
    for kind, agent in [("build", "task"), ("gather", "scout")]:
        denial = store.admit(kind, agent)
        assert isinstance(denial, Denial) and denial.reason == "pool_exhausted", (kind, denial)
    assert store.snapshot()["pools"]["verification"] == 3
    # Verification itself can still spend its protected pool.
    for _ in range(3):
        admit_done(store, "verification", agent="reviewer")


def test_corrections_and_verification_rollover(tmp_path):
    store = make_store(tmp_path)
    assert admit_done(store, "corrections").pool == "corrections"
    assert admit_done(store, "corrections").pool == "corrections"
    # Corrections remainder exhausted -> draws build pool next.
    assert admit_done(store, "corrections").pool == "build"
    # Verification re-check draws corrections remainder before build/gather.
    store2 = make_store(tmp_path / "second")
    for _ in range(3):
        admit_done(store2, "verification", agent="reviewer")
    assert admit_done(store2, "verification", agent="reviewer").pool == "corrections"


def test_verification_exhaustion_checkpoints_and_waits(tmp_path):
    store = make_store(tmp_path)
    for _ in range(3):
        admit_done(store, "verification", agent="security-reviewer")
    assert admit_done(store, "verification", agent="security-reviewer").pool == "corrections"
    assert admit_done(store, "verification", agent="security-reviewer").pool == "corrections"
    for _ in range(4):
        admit_done(store, "verification", agent="reviewer")
    # gather untouched (3) still serves verification rollover
    denial = None
    for _ in range(3):
        res = store.admit("verification", "reviewer")
        assert isinstance(res, Reservation)
        store.complete(res.reservation_id)
    denial = store.admit("verification", "reviewer")
    # Verification draws every pool, so its exhaustion is total-budget
    # exhaustion (breaker precedence, baseline parity) — still typed,
    # still checkpoint-and-wait, never force-admitted.
    assert isinstance(denial, Denial) and denial.reason == "budget_exhausted"
    assert denial.checkpoint_required is True
    snap = store.snapshot()
    assert "verification" in snap["waiting_kinds"]
    assert any(d["type"] == "deny" and d.get("kind") == "verification"
               for d in snap["decisions"])
    assert snap["dispatches_used"] == 12 == snap["max_dispatches"]
    # Checkpoint-and-wait after a fresh mission on a new root works again.
    store2 = make_store(tmp_path / "fresh")
    assert isinstance(store2.admit("verification", "security-reviewer"), Reservation)


# ------------------------------------------------------------ G3.7 cancel/concurrency/recovery

def test_cancel_refunds_only_before_provider_consumption(tmp_path):
    store = make_store(tmp_path)
    res = store.admit("build", "task")
    assert isinstance(res, Reservation)
    assert store.cancel(res.reservation_id) == "refunded"
    snap = store.snapshot()
    assert snap["pools"]["build"] == 4 and snap["dispatches_used"] == 0

    res2 = store.admit("build", "task")
    store.mark_provider_started(res2.reservation_id)
    assert store.cancel(res2.reservation_id) == "spent"
    snap = store.snapshot()
    assert snap["pools"]["build"] == 3 and snap["dispatches_used"] == 1
    # The spent reservation is not silently reusable beyond the pool.
    with pytest.raises(KeyError):
        store.cancel(res2.reservation_id)


def test_concurrency_cap_blocks_over_admission(tmp_path):
    store = make_store(tmp_path, max_concurrency=2)
    r1 = store.admit("gather", "scout")
    r2 = store.admit("gather", "scout")
    assert isinstance(r1, Reservation) and isinstance(r2, Reservation)
    denial = store.admit("gather", "scout")
    assert isinstance(denial, Denial) and denial.reason == "concurrency_full"
    store.complete(r1.reservation_id)
    assert isinstance(store.admit("gather", "scout"), Reservation)


def _admit_worker(args):
    root, kind, agent = args
    res = SwarmStore(root).admit(kind, agent)
    return res.reservation_id if isinstance(res, Reservation) else f"denied:{res.reason}"


def test_concurrent_admissions_exactly_k_never_overdraw(tmp_path):
    store = make_store(
        tmp_path,
        allocation={"gather": 0, "build": 3, "verification": 1, "corrections": 8},
    )
    ctx = multiprocessing.get_context("fork")
    with ctx.Pool(8) as pool:
        results = pool.map(_admit_worker,
                           [(str(tmp_path), "build", "task")] * 10)
    admitted = [r for r in results if not r.startswith("denied:")]
    denied = [r for r in results if r.startswith("denied:")]
    assert len(admitted) == 3, results
    assert len(set(admitted)) == 3
    assert len(denied) == 7
    snap = SwarmStore(tmp_path).snapshot()
    assert snap["pools"]["build"] == 0
    assert snap["dispatches_used"] == 3
    admitted_log = [d for d in snap["decisions"] if d["type"] == "admit"]
    assert len(admitted_log) == 3
    assert {d["seq"] for d in admitted_log} == {int(r.split("-")[1]) for r in admitted}
    denials = [d for d in snap["decisions"] if d["type"] == "deny"]
    assert denials and all(d["reason"] == "pool_exhausted" for d in denials)


def test_recovery_reconciles_stranded_reservations(tmp_path):
    store = make_store(tmp_path)
    a = store.admit("build", "task")
    b = store.admit("build", "task")
    store.mark_provider_started(b.reservation_id)
    # Simulate crash: abandon store, reopen, recover at startup.
    reopened = SwarmStore(tmp_path)
    report = reopened.recover()
    assert report == {"refunded": 1, "spent": 1}
    snap = reopened.snapshot()
    assert snap["in_flight"] == []
    assert snap["pools"]["build"] == 3  # one refunded of the two admitted
    assert snap["dispatches_used"] == 1  # started one stays spent; no double-spend
    types = [d["type"] for d in snap["decisions"]]
    assert "recover_refund" in types and "recover_spent" in types
    # Recovered capacity is usable exactly once.
    assert isinstance(reopened.admit("build", "task"), Reservation)


def test_corrupt_store_fails_closed(tmp_path):
    store = make_store(tmp_path)
    admit_done(store, "build")
    path = tmp_path / ".unimatrix" / "swarm-state.json"
    path.write_text("{ truncated json")
    with pytest.raises(SwarmStoreError):
        SwarmStore(tmp_path).snapshot()
    assert path.read_text() == "{ truncated json"  # never silently reset


def test_circuit_breaker_and_recover_swarm(tmp_path):
    store = make_store(tmp_path)
    for _ in range(4):
        res = store.admit("build", "task", model=f"{R.MODELS['MUSE_EMBER']}:high")
        store.complete(res.reservation_id, outcome="failed")
    denial = store.admit("build", "task")
    assert isinstance(denial, Denial) and denial.reason == "circuit_breaker"
    store.recover_swarm()
    # Pools are NOT refilled by recover: correction remains needed, budget spent stays.
    snap = store.snapshot()
    assert snap["failures"] == 0 and snap["halted"] is False
    assert snap["dispatches_used"] == 4
    assert sum(snap["pools"].values()) == 8
    assert isinstance(store.admit("build", "task"), Reservation)


def test_cooling_expires_after_15_minutes(tmp_path):
    clock = [1_000_000]
    store = SwarmStore(tmp_path, clock=lambda: clock[0])
    store.init_swarm(max_concurrency=4)
    res = store.admit("build", "task", model=f"{R.MODELS['MUSE_EMBER']}:high")
    store.complete(res.reservation_id, outcome="failed")
    assert R.bare(f"{R.MODELS['MUSE_EMBER']}:high") in store.router_state().cooling
    clock[0] += 16 * 60 * 1000
    assert store.router_state().cooling == set()


# ------------------------------------------------------------ G3.3 live mission

def test_live_strict_go_mission_counters_match_log(tmp_path):
    store = make_store(tmp_path, max_concurrency=2)
    store.add_wave("build")
    gate = R.check_approval_gate("git push origin main")
    store.add_task(1, {"id": "b1", "role": "builder", "title": "ship it",
                       "files": ["src/x.py"], "requires_approval": True,
                       "approval_reasons": gate.reasons,
                       "status": "blocked-approval"})

    # Approval-gated dispatch blocks until approved (single-use).
    decision_msgs = []
    decision, result = store.route_and_reserve(
        "task", [R.MODELS["CLAUDE_SONNET"], R.TRAINING_MODELS.__iter__().__next__()],
        "build", approval_text="git push origin main")
    assert isinstance(result, Denial) and result.reason == "approval_required"
    store.approve_task("b1")
    decision, result = store.route_and_reserve(
        "task", [R.MODELS["CLAUDE_SONNET"]], "build", task_id="b1",
        approval_text="git push origin main")
    assert result is not None and decision.model
    assert all(R.is_safe_go_model(m) for m in decision.model)
    assert not any(m.startswith("anthropic/") for m in decision.model)
    assert isinstance(result, Reservation)
    decision_msgs.append(decision)

    # Over-concurrency spawn is blocked deterministically.
    g1 = store.admit("gather", "scout")
    assert isinstance(g1, Reservation)
    denial = store.admit("gather", "scout")
    assert isinstance(denial, Denial) and denial.reason == "concurrency_full"

    store.mark_provider_started(result.reservation_id)
    store.complete(result.reservation_id)
    store.complete(g1.reservation_id)
    assert store.add_wave("verify") == 2
    # Exercise refund + spent-cancel accounting in the log parity below.
    r_refund = store.admit("gather", "scout")
    assert isinstance(r_refund, Reservation)
    assert store.cancel(r_refund.reservation_id) == "refunded"
    r_spent = store.admit("gather", "scout")
    store.mark_provider_started(r_spent.reservation_id)
    assert store.cancel(r_spent.reservation_id) == "spent"
    store.snapshot()

    snap = store.snapshot()
    admits = [d for d in snap["decisions"] if d["type"] == "admit"]
    refunds = [d for d in snap["decisions"] if d["type"] == "cancel_refunded"]
    spent_cancels = [d for d in snap["decisions"] if d["type"] == "cancel_spent"]
    assert len(refunds) == 1 and len(spent_cancels) == 1
    assert snap["dispatches_used"] == len(admits) - len(refunds)
    assert sum(snap["pools"].values()) + snap["dispatches_used"] == snap["max_dispatches"]
    task = snap["waves"][0]["tasks"][0]
    assert task["status"] == "done" and task["approved_consumed"] is True
    # Strict-go decision log carries zero premium/non-Go selectors.
    assert all(R.is_safe_go_model(d["model"]) for d in admits if d.get("model"))


# ------------------------------------------------------------ review round-1 regressions

def test_approval_wildcard_and_nongated_bypass_closed(tmp_path):
    store = make_store(tmp_path)
    store.add_wave("build")
    # Benign task: derived requires_approval=False, reasons=[].
    store.add_task(1, {"id": "benign", "role": "builder", "title": "tidy docs"})
    with pytest.raises(SwarmStoreError):
        store.approve_task("benign")
    # Even a hand-approved benign task cannot satisfy a destructive gate.
    ok, _ = store.consume_approval("git push origin main")
    assert ok is False
    decision, result = store.route_and_reserve(
        "task", [], "build", approval_text="git push origin main")
    assert isinstance(result, Denial) and result.reason == "approval_required"
    # Approval granted for b1 cannot be spent on b2 (task binding).
    store.add_task(1, {"id": "b1", "role": "builder", "title": "ship",
                       "requires_approval": True,
                       "approval_reasons": ["remote git push"]})
    store.add_task(1, {"id": "b2", "role": "builder", "title": "ship too",
                       "requires_approval": True,
                       "approval_reasons": ["remote git push"]})
    store.approve_task("b1")
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="b2", approval_text="git push origin main")
    assert isinstance(result, Denial) and result.reason == "approval_required"
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="b1", approval_text="git push origin main")
    assert isinstance(result, Reservation) and result.task_id == "b1"


def test_approval_not_burned_on_concurrency_denial(tmp_path):
    store = make_store(tmp_path, max_concurrency=1)
    store.add_wave("build")
    store.add_task(1, {"id": "b1", "role": "builder", "title": "ship",
                       "requires_approval": True,
                       "approval_reasons": ["remote git push"]})
    store.approve_task("b1")
    blocker = store.admit("gather", "scout")
    assert isinstance(blocker, Reservation)
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="b1", approval_text="git push origin main")
    assert isinstance(result, Denial) and result.reason == "concurrency_full"
    task = store.snapshot()["waves"][0]["tasks"][0]
    assert task["approved_consumed"] is False  # not burned
    store.complete(blocker.reservation_id)
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="b1", approval_text="git push origin main")
    assert isinstance(result, Reservation)
    assert store.snapshot()["waves"][0]["tasks"][0]["approved_consumed"] is True


def test_route_and_reserve_budget_denial_is_recorded(tmp_path):
    store = make_store(tmp_path)
    for _ in range(7):
        admit_done(store, "build")
    for _ in range(2):
        admit_done(store, "corrections", agent="task")
    for _ in range(3):
        admit_done(store, "verification", agent="reviewer")
    assert store.snapshot()["dispatches_used"] == 12
    decision, result = store.route_and_reserve("reviewer", [], "verification")
    assert isinstance(result, Denial) and result.reason == "budget_exhausted"
    assert result.checkpoint_required is True
    snap = store.snapshot()
    assert snap["halted"] is True
    assert "verification" in snap["waiting_kinds"]
    assert any(d["type"] == "deny" and d["reason"] == "budget_exhausted"
               for d in snap["decisions"])


def test_admit_policy_and_role_kind_binding(tmp_path):
    store = make_store(tmp_path)
    denial = store.admit("build", "task", model="opencode-go/beam-contributor")
    assert isinstance(denial, Denial) and denial.reason == "policy_violation"
    denial = store.admit("build", "task", model="anthropic/claude-sonnet-4-6")
    assert isinstance(denial, Denial) and denial.reason == "policy_violation"
    denial = store.admit("verification", "task")
    assert isinstance(denial, Denial) and denial.reason == "role_kind_mismatch"
    snap = store.snapshot()
    assert snap["dispatches_used"] == 0  # nothing spent by caller errors
    # Direct admit still records writer family for auditor independence.
    res = store.admit("build", "task", model=f"{R.MODELS['MUSE_EMBER']}:high")
    assert isinstance(res, Reservation)
    assert R.bare(f"{R.MODELS['MUSE_EMBER']}:high") in store.snapshot()["wrote"]


def test_refund_after_budget_halt_restores_admissibility(tmp_path):
    store = make_store(
        tmp_path,
        allocation={"gather": 0, "build": 10, "verification": 1, "corrections": 1},
    )
    in_flight = [store.admit("build", "task") for _ in range(2)]
    for _ in range(8):
        admit_done(store, "build")
    admit_done(store, "corrections", agent="task")
    admit_done(store, "verification", agent="reviewer")
    assert store.snapshot()["dispatches_used"] == 12
    denial = store.admit("build", "task")
    assert isinstance(denial, Denial) and denial.reason == "budget_exhausted"
    assert store.snapshot()["halted"] is True
    assert store.cancel(in_flight[0].reservation_id) == "refunded"
    snap = store.snapshot()
    assert snap["halted"] is False and snap["dispatches_used"] == 11
    assert isinstance(store.admit("build", "task"), Reservation)


def test_corrupt_counters_fail_closed(tmp_path):
    import json as _json
    store = make_store(tmp_path)
    admit_done(store, "build")
    path = tmp_path / ".unimatrix" / "swarm-state.json"
    good = _json.loads(path.read_text())
    variants = []
    v = dict(good); v["dispatches_used"] = -100; v["pools"] = {
        "gather": 100, "build": 100, "verification": 50, "corrections": 50}
    variants.append(v)
    v = dict(good); del v["dispatches_used"]; variants.append(v)
    v = dict(good); v["seq"] = "x"; variants.append(v)
    v = dict(good); v["schema"] = True; variants.append(v)
    v = dict(good); v["waiting_kinds"] = {}; variants.append(v)
    v = dict(good); v["in_flight"] = [
        {"reservation_id": "rsv-x", "kind": "build", "pool": "build",
         "agent": "task", "role": "builder"}]
    variants.append(v)
    for bad in variants:
        path.write_text(_json.dumps(bad))
        with pytest.raises(SwarmStoreError):
            SwarmStore(tmp_path).snapshot()
    path.write_text(_json.dumps(good))
    assert SwarmStore(tmp_path).snapshot()["dispatches_used"] == 1


def test_wave2_approvals_and_completed_tasks_do_not_block(tmp_path):
    store = make_store(tmp_path, max_concurrency=2)
    assert store.add_wave("w1") == 1
    assert store.add_wave("w2") == 2
    store.add_task(2, {"id": "w2t", "role": "builder", "title": "ship wave2",
                       "requires_approval": True,
                       "approval_reasons": ["remote git push"]})
    store.approve_task("w2t")
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="w2t", approval_text="git push origin main")
    assert isinstance(result, Reservation)
    store.complete(result.reservation_id)
    # Completed tasks no longer count against wave validation.
    store = make_store(tmp_path / "second", max_concurrency=1)
    store.add_wave("w")
    store.add_task(1, {"id": "t1", "role": "builder", "title": "one",
                       "files": ["src/a.py"]})
    res = store.admit("build", "task", task_id="t1")
    store.complete(res.reservation_id)
    store.add_task(1, {"id": "t2", "role": "builder", "title": "two",
                       "files": ["src/b.py"]})  # must not raise


def test_store_file_mode_0600_and_lock_symlink_fails_closed(tmp_path):
    import os as _os
    make_store(tmp_path)
    state_path = tmp_path / ".unimatrix" / "swarm-state.json"
    mode = _os.stat(state_path).st_mode & 0o777
    assert mode == 0o600, oct(mode)
    link = tmp_path / ".unimatrix" / "swarm-state.lock"
    link.unlink()
    link.symlink_to(tmp_path / "elsewhere.lock")
    with pytest.raises(SwarmStoreError):
        SwarmStore(tmp_path).snapshot()


def test_add_task_cannot_mint_approval_or_ungate_title(tmp_path):
    store = make_store(tmp_path)
    store.add_wave("build")
    # Payload-approved task arrives unapproved; destructive title gates it.
    task = store.add_task(1, {"id": "t1", "role": "builder",
                              "title": "git push origin main",
                              "approved": True, "approved_consumed": True})
    assert task["approved"] is False and task["approved_consumed"] is False
    assert task["requires_approval"] is True and task["status"] == "blocked-approval"
    # Caller cannot un-gate a destructive title.
    task2 = store.add_task(1, {"id": "t2", "role": "builder",
                               "title": "git push origin main",
                               "requires_approval": False})
    assert task2["requires_approval"] is True
    # And the minted payload approval cannot dispatch without approve_task.
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="t1", approval_text="git push origin main")
    assert isinstance(result, Denial) and result.reason == "approval_required"


def test_consumed_task_requires_fresh_approval_to_redispatch(tmp_path):
    store = make_store(tmp_path)
    store.add_wave("build")
    store.add_task(1, {"id": "b1", "role": "builder", "title": "ship",
                       "requires_approval": True,
                       "approval_reasons": ["remote git push"]})
    store.approve_task("b1")
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="b1", approval_text="git push origin main")
    assert isinstance(result, Reservation)
    store.complete(result.reservation_id)
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="b1", approval_text="git push origin main")
    assert isinstance(result, Denial) and result.reason == "approval_required"
    # Re-approval (operator) resets single-use and allows one more dispatch.
    store.approve_task("b1")
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="b1", approval_text="git push origin main")
    assert isinstance(result, Reservation)


def test_corrupt_shapes_raise_swarmstoreerror(tmp_path):
    import json as _json
    store = make_store(tmp_path)
    store.add_wave("w")
    store.add_task(1, {"id": "t1", "role": "builder", "title": "one"})
    path = tmp_path / ".unimatrix" / "swarm-state.json"
    good = _json.loads(path.read_text())

    def mutated(**changes):
        import copy as _copy
        bad = _copy.deepcopy(good)
        for key, value in changes.items():
            bad[key] = value
        return bad

    bad_task = _json.loads(_json.dumps(good))
    bad_task["waves"][0]["tasks"][0]["status"] = []
    bad_files = _json.loads(_json.dumps(good))
    bad_files["waves"][0]["tasks"][0]["files"] = [1]
    bad_model = mutated(in_flight=[{
        "reservation_id": "rsv-x", "kind": "build", "pool": "build",
        "agent": "task", "role": "builder", "model": 123,
        "provider_started": False}], dispatches_used=1,
        pools={"gather": 3, "build": 3, "verification": 3, "corrections": 2})
    dup = _json.loads(_json.dumps(good))
    dup["waves"].append({"index": 2, "name": "w2", "tasks": [
        {"id": "t1", "role": "builder", "title": "dup"}]})
    dup["current_wave"] = 2
    variants = [
        bad_task, bad_files, bad_model, dup,
        mutated(seq=999),
        mutated(in_flight=[{
            "reservation_id": "rsv-x", "kind": "build", "pool": "build",
            "agent": "task", "role": "builder", "model": None,
            "provider_started": False}]),  # in_flight > dispatches_used(0)
    ]
    for bad in variants:
        path.write_text(_json.dumps(bad))
        with pytest.raises(SwarmStoreError):
            SwarmStore(tmp_path).snapshot()
    path.write_text(_json.dumps(good))
    assert SwarmStore(tmp_path).snapshot()["seq"] == good["seq"]


def test_go_first_opencode_preset_admit_is_strict(tmp_path):
    store = make_store(tmp_path, policy="go-first", preset="opencode-go")
    denial = store.admit("build", "task", model="anthropic/claude-sonnet-4-6")
    assert isinstance(denial, Denial) and denial.reason == "policy_violation"


def test_filesystem_shapes_fail_closed_as_swarmstoreerror(tmp_path):
    # .unimatrix as a regular file.
    root1 = tmp_path / "r1"
    root1.mkdir()
    (root1 / ".unimatrix").write_text("not a dir")
    with pytest.raises(SwarmStoreError):
        SwarmStore(root1).snapshot()
    # swarm-state.json as a directory.
    store = make_store(tmp_path / "r2")
    state_path = tmp_path / "r2" / ".unimatrix" / "swarm-state.json"
    state_path.unlink()
    state_path.mkdir()
    with pytest.raises(SwarmStoreError):
        SwarmStore(tmp_path / "r2").snapshot()


def test_admit_role_param_cannot_spoof_agent_role(tmp_path):
    store = make_store(tmp_path)
    denial = store.admit("verification", "task", role="auditor")
    assert isinstance(denial, Denial) and denial.reason == "role_kind_mismatch"
    res = store.admit("build", "task", model=f"{R.MODELS['MUSE_EMBER']}:high",
                      role="auditor")
    assert isinstance(res, Reservation) and res.role == "builder"
    assert R.bare(f"{R.MODELS['MUSE_EMBER']}:high") in store.snapshot()["wrote"]


def test_benign_text_denial_names_task_reasons(tmp_path):
    store = make_store(tmp_path)
    store.add_wave("build")
    store.add_task(1, {"id": "b1", "role": "builder", "title": "ship",
                       "requires_approval": True,
                       "approval_reasons": ["remote git push"]})
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="b1", approval_text="ship it")
    assert isinstance(result, Denial) and result.reason == "approval_required"
    assert "remote git push" in result.message


def test_inflight_pool_kind_mismatch_and_deep_nesting_fail_closed(tmp_path):
    import json as _json
    store = make_store(tmp_path)
    path = tmp_path / ".unimatrix" / "swarm-state.json"
    good = _json.loads(path.read_text())
    bad = dict(good)
    bad["dispatches_used"] = 1
    bad["pools"] = {"gather": 3, "build": 4, "verification": 2, "corrections": 2}
    bad["in_flight"] = [{
        "reservation_id": "rsv-x", "kind": "build", "pool": "verification",
        "agent": "task", "role": "builder", "model": None,
        "provider_started": False}]
    path.write_text(_json.dumps(bad))
    with pytest.raises(SwarmStoreError):
        SwarmStore(tmp_path).snapshot()
    deep = dict(good)
    nested = current = []
    for _ in range(200):
        child = []
        current.append(child)
        current = child
    deep["extra"] = nested
    path.write_text(_json.dumps(deep))
    with pytest.raises(SwarmStoreError):
        SwarmStore(tmp_path).snapshot()
    path.write_text(_json.dumps(good))
    assert SwarmStore(tmp_path).snapshot()["dispatches_used"] == 0


def test_route_and_reserve_notes_writer_and_auditor_independence(tmp_path):
    store = make_store(tmp_path)
    decision, res = store.route_and_reserve("task", [], "build")
    assert isinstance(res, Reservation)
    snap = store.snapshot()
    assert snap["wrote"] == [R.bare(f"{R.MODELS['MUSE_EMBER']}:high")]
    # Auditor must not be routed to the writer's vendor family first.
    decision2, res2 = store.route_and_reserve("reviewer", [], "verification")
    assert isinstance(res2, Reservation)
    assert R.family_of(decision2.model[0]) != "meta-muse"
    assert res2.pool == "verification"
