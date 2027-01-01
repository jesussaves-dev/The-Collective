import copy
import hashlib
import itertools
import multiprocessing as mp
import os
import sys

import pytest

import devmode.contract  # noqa: F401
from devmode import DevError
from devmode.run import RunStore, decision_digest, next_steps, reduce


def task(task_id, owns, depends=(), checks=("unit",), kind="implement"):
    return {"id": task_id, "kind": kind, "goal": f"do {task_id}", "owns": list(owns), "reads": [],
            "dependsOn": list(depends), "nonGoals": [], "acceptance": ["it works"],
            "checks": list(checks), "risk": "low", "sensitive": []}


def contract(tasks=None, *, max_corrections=1, independence="family", max_tokens=100000,
             max_usd=None, max_attempts=8, cid="demo"):
    return {"version": 1, "id": cid, "title": "Demo", "goal": "demo goal", "repository": "/repo",
            "base": "0" * 40,
            "tasks": tasks or [task("t1", ["src/a.py"]), task("t2", ["src/b.py"])],
            "checks": [{"id": "unit", "argv": ["python3", "-m", "pytest", "-q"], "timeoutSeconds": 60}],
            "review": {"independence": independence, "maxCorrections": max_corrections},
            "budget": {"maxTokens": max_tokens, "maxUsd": max_usd, "maxAttempts": max_attempts}}


def decision(model="p/eco", family="fam-a", tier="economy", estimate=0.01, needs_grant=False):
    return {"model": {"id": model, "family": family, "tier": tier}, "refusal": None,
            "estimateUsd": estimate, "needsGrant": needs_grant,
            "considered": [{"id": model, "verdict": "chosen"}]}


def usage(tokens_in=100, tokens_out=50, usd=0.01, cached=0):
    return {"input": tokens_in, "cachedInput": cached, "output": tokens_out, "usd": usd,
            "basis": "actual", "source": "ledger"}


def check_results(ok=True):
    return [{"id": "unit", "ok": ok, "exit": 0 if ok else 1, "seconds": 1.0,
             "outputSha256": "0" * 64, "tail": ""}]


def clock():
    counter = itertools.count(1000)
    return lambda: next(counter)


def make_store(tmp_path):
    return RunStore(tmp_path / "store", clock=clock())


def approve_task(store, run_id, task_id, patch=b"patch-bytes", reviewer_family="fam-r"):
    attempt = store.start_attempt(run_id, task_id, "implementer", decision(), 1000)
    digest = hashlib.sha256(patch).hexdigest()
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=patch)
    store.record_checks(run_id, task_id, digest, check_results(True))
    review = store.start_attempt(run_id, task_id, "reviewer",
                                 decision("p/rev", reviewer_family, "economy"), 500)
    state = store.record_review(run_id, review["id"], digest, "pass", ["looks fine"], usage())
    assert state["tasks"][task_id]["status"] == "approved"
    return digest


def race_worker(store_dir, run_id, queue, barrier):
    from devmode.run import RunStore as _Store
    store = _Store(store_dir)
    barrier.wait(timeout=30)
    dec = {"model": {"id": "p/eco", "family": "fam-a", "tier": "economy"},
           "refusal": None, "estimateUsd": 0.01}
    try:
        store.start_attempt(run_id, "t1", "implementer", dec, 1000)
        queue.put("ok")
    except Exception as exc:  # noqa: BLE001 - reported to the parent as a verdict
        queue.put(getattr(exc, "code", type(exc).__name__))


@pytest.mark.parametrize("independence", ["family", "model"])
def test_happy_path_to_accepted(tmp_path, independence):
    store = make_store(tmp_path)
    state = store.create(contract(independence=independence))
    run_id = state["id"]
    assert run_id.startswith("demo-") and "/" not in run_id
    approve_task(store, run_id, "t1")
    approve_task(store, run_id, "t2", patch=b"patch-two")
    state = store.load(run_id)
    assert [s["action"] for s in next_steps(state)] == ["integrate"]
    integration_digest = hashlib.sha256(b"combined").hexdigest()
    state = store.record_integration(run_id, integration_digest, check_results(True))
    assert state["status"] == "awaiting-human"
    calls = []

    def authorize(action, rid, digest):
        calls.append((action, rid, digest))
        return "alice"

    state = store.decide(run_id, "accept", integration_digest, authorize)
    assert state["status"] == "accepted"
    assert state["decision"] == {"decision": "accept", "digest": integration_digest, "identity": "alice"}
    assert calls == [("accept", run_id, integration_digest)]
    assert next_steps(state) == []


def test_parallel_next_steps_for_unordered_tasks(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"]),
                                         task("t2", ["src/b.py"]),
                                         task("t3", ["src/c.py"], depends=("t1",))]))
    steps = next_steps(state)
    assert [(s["action"], s["task"]) for s in steps] == [("implement", "t1"), ("implement", "t2")]


@pytest.mark.parametrize("reviewer,code", [
    (decision("p/eco", "fam-a", "economy"), "independence"),          # same model
    (decision("p/other", "fam-a", "economy"), "independence"),       # same family, different model
])
def test_self_and_same_family_review_refused(tmp_path, reviewer, code):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    digest = hashlib.sha256(b"p").hexdigest()
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"p")
    store.record_checks(run_id, "t1", digest, check_results(True))
    before = (tmp_path / "store" / run_id / "events.jsonl").read_bytes()
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "reviewer", reviewer, 500)
    assert caught.value.code == code
    assert (tmp_path / "store" / run_id / "events.jsonl").read_bytes() == before


def test_same_family_allowed_under_model_independence(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])], independence="model"))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    digest = hashlib.sha256(b"p").hexdigest()
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"p")
    store.record_checks(run_id, "t1", digest, check_results(True))
    review = store.start_attempt(run_id, "t1", "reviewer", decision("p/other", "fam-a"), 500)
    state = store.record_review(run_id, review["id"], digest, "pass", [], usage())
    assert state["tasks"]["t1"]["status"] == "approved"


def test_stale_digest_refused_for_checks_and_review(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    digest = hashlib.sha256(b"p").hexdigest()
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"p")
    with pytest.raises(DevError) as caught:
        store.record_checks(run_id, "t1", "f" * 64, check_results(True))
    assert caught.value.code == "stale"
    store.record_checks(run_id, "t1", digest, check_results(True))
    review = store.start_attempt(run_id, "t1", "reviewer", decision("p/rev", "fam-r"), 500)
    with pytest.raises(DevError) as caught:
        store.record_review(run_id, review["id"], "f" * 64, "pass", [], usage())
    assert caught.value.code == "stale"
    # the reviewer attempt is still open and can be settled against the right digest
    state = store.record_review(run_id, review["id"], digest, "pass", [], usage())
    assert state["tasks"]["t1"]["status"] == "approved"


def test_new_patch_voids_earlier_results(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    old = hashlib.sha256(b"old").hexdigest()
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"old")
    state = store.record_checks(run_id, "t1", old, check_results(False))
    assert state["tasks"]["t1"]["status"] == "correcting"
    assert state["tasks"]["t1"]["checks"] is not None
    corrector = store.start_attempt(run_id, "t1", "corrector", decision("p/fix", "fam-c"), 1000)
    new = hashlib.sha256(b"new").hexdigest()
    state = store.finish_attempt(run_id, corrector["id"], "submitted", usage(), patch=b"new")
    entry = state["tasks"]["t1"]
    assert entry["status"] == "submitted" and entry["digest"] == new
    assert entry["checks"] is None and entry["checksDigest"] is None and entry["review"] is None
    with pytest.raises(DevError):
        store.record_checks(run_id, "t1", old, check_results(True))


def test_correction_cap_pauses_and_resume_adds_one(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(max_corrections=1))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"v1")
    d1 = hashlib.sha256(b"v1").hexdigest()
    state = store.record_checks(run_id, "t1", d1, check_results(False))
    assert state["tasks"]["t1"]["status"] == "correcting" and state["tasks"]["t1"]["corrections"] == 1
    corrector = store.start_attempt(run_id, "t1", "corrector", decision("p/fix", "fam-c"), 1000)
    store.finish_attempt(run_id, corrector["id"], "submitted", usage(), patch=b"v2")
    d2 = hashlib.sha256(b"v2").hexdigest()
    state = store.record_checks(run_id, "t1", d2, check_results(False))
    assert state["status"] == "paused" and state["tasks"]["t1"]["status"] == "blocked"
    assert next_steps(state) == [{"action": "human", "task": "t1"}]
    with pytest.raises(DevError):
        store.start_attempt(run_id, "t1", "corrector", decision("p/fix", "fam-c"), 1000)
    state = store.decide(run_id, "resume", None, lambda a, r, d: "alice")
    assert state["status"] == "active" and "extraCorrections" not in state
    assert state["tasks"]["t1"]["status"] == "correcting" and state["tasks"]["t1"]["corrections"] == 2
    assert state["tasks"]["t1"]["extraCorrections"] == 1
    assert state["tasks"]["t2"]["extraCorrections"] == 0 and state["tasks"]["t2"]["corrections"] == 0
    # t2 still has only the contract cap: one failure -> correcting, not blocked
    other = store.start_attempt(run_id, "t2", "implementer", decision(), 1000)
    store.finish_attempt(run_id, other["id"], "submitted", usage(), patch=b"w1")
    state = store.record_checks(run_id, "t2", hashlib.sha256(b"w1").hexdigest(), check_results(False))
    assert state["tasks"]["t2"]["status"] == "correcting" and state["tasks"]["t2"]["corrections"] == 1
    corrector = store.start_attempt(run_id, "t1", "corrector", decision("p/fix", "fam-c"), 1000)
    store.finish_attempt(run_id, corrector["id"], "submitted", usage(), patch=b"v3")
    d3 = hashlib.sha256(b"v3").hexdigest()
    state = store.record_checks(run_id, "t1", d3, check_results(False))
    assert state["status"] == "paused"  # the one extra correction is spent
    assert state["tasks"]["t1"]["corrections"] == 2


def test_token_and_attempt_budgets_refused_at_start(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(max_tokens=250, max_attempts=8))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 200)
    store.finish_attempt(run_id, attempt["id"], "failed", usage(100, 50), failure="transport")
    # 150 known tokens spent, 100 remain; reserving 200 exceeds the budget
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "implementer", decision(), 200)
    assert caught.value.code == "budget"

    store2 = RunStore(tmp_path / "store2", clock=clock())
    state = store2.create(contract(max_attempts=1))
    run_id = state["id"]
    store2.start_attempt(run_id, "t1", "implementer", decision(), 10)
    with pytest.raises(DevError) as caught:
        store2.start_attempt(run_id, "t2", "implementer", decision(), 10)
    assert caught.value.code == "budget"


def test_premium_requires_grant_and_respects_its_tokens(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract())
    run_id = state["id"]
    premium = decision("p/prem", "fam-p", "premium")
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "implementer", premium, 100)
    assert caught.value.code == "premium"
    grant = {"families": ["fam-p"], "maxTokens": 1000, "maxUsd": None}
    returned = {"id": "alice", "grant": {"families": ["fam-evil"], "maxTokens": 1, "maxUsd": None}}
    state = store.decide(run_id, "premium", None, lambda a, r, d: returned, grant=grant)
    # the grant comes only from the argument, never from authorize's return value
    assert state["grant"]["families"] == ["fam-p"] and state["grant"]["identity"] == returned
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t2", "implementer", decision("p/prem", "fam-x", "premium"), 100)
    assert caught.value.code == "premium"
    attempt = store.start_attempt(run_id, "t1", "implementer", premium, 800)
    assert attempt["tier"] == "premium"
    store.finish_attempt(run_id, attempt["id"], "failed", usage(500, 400, 0.0), failure="transport")
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "implementer", premium, 200)  # 900 + 200 > 1000
    assert caught.value.code == "budget"


def test_partial_usage_settled_attempt_blocks_start_reserving_the_rest(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])], max_tokens=1000))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 100)
    partial = {"input": 900, "cachedInput": None, "output": None, "usd": None,
               "basis": "unknown", "source": "reported"}
    store.finish_attempt(run_id, attempt["id"], "failed", partial, failure="transport")
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "implementer", decision(), 900)
    assert caught.value.code == "budget"


def test_grant_charges_reserved_and_estimate_not_zero_report(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    store.decide(run_id, "premium", None, lambda a, r, d: "alice",
                 grant={"families": ["fam-p"], "maxTokens": 1000, "maxUsd": None})
    premium = decision("p/prem", "fam-p", "premium", estimate=0.01)
    attempt = store.start_attempt(run_id, "t1", "implementer", premium, 800)
    store.finish_attempt(run_id, attempt["id"], "failed", usage(0, 0, 0.0), failure="transport")
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "implementer", premium, 201)  # charged 800 reserved, not 0
    assert caught.value.code == "budget"

    store2 = RunStore(tmp_path / "usd-store", clock=clock())
    state = store2.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    store2.decide(run_id, "premium", None, lambda a, r, d: "alice",
                 grant={"families": ["fam-p"], "maxTokens": 100000, "maxUsd": 1.0})
    attempt = store2.start_attempt(run_id, "t1", "implementer",
                                   decision("p/prem", "fam-p", "premium", estimate=0.9), 10)
    store2.finish_attempt(run_id, attempt["id"], "failed", usage(0, 0, 0.0), failure="transport")
    with pytest.raises(DevError) as caught:
        store2.start_attempt(run_id, "t1", "implementer",
                             decision("p/prem", "fam-p", "premium", estimate=0.2), 10)
    assert caught.value.code == "budget"  # charged max(0.0 reported, 0.9 estimate)


def test_grant_charges_committed_not_cached_tokens(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(max_tokens=10000000))
    run_id = state["id"]
    store.decide(run_id, "premium", None, lambda a, r, d: "alice",
                 grant={"families": ["fam-p"], "maxTokens": 100000, "maxUsd": None})
    premium = decision("p/prem", "fam-p", "premium")
    attempt = store.start_attempt(run_id, "t1", "implementer", premium, 1000)
    store.finish_attempt(run_id, attempt["id"], "failed",
                         usage(700000, 8000, 0.0, cached=640000), failure="transport")
    # Committed 68000 of the 100000 grant: 32001 more is refused, 32000 fits exactly.
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "implementer", premium, 32001)
    assert caught.value.code == "budget"
    assert store.start_attempt(run_id, "t1", "implementer", premium, 32000)["status"] == "open"

    store2 = RunStore(tmp_path / "null-cache-store", clock=clock())
    state = store2.create(contract(max_tokens=10000000))
    run_id = state["id"]
    store2.decide(run_id, "premium", None, lambda a, r, d: "alice",
                  grant={"families": ["fam-p"], "maxTokens": 800000, "maxUsd": None})
    attempt = store2.start_attempt(run_id, "t1", "implementer", premium, 1000)
    store2.finish_attempt(run_id, attempt["id"], "failed",
                          usage(700000, 8000, 0.0, cached=None), failure="transport")
    # Unreported caching commits all 708000 of the 800000 grant.
    with pytest.raises(DevError) as caught:
        store2.start_attempt(run_id, "t1", "implementer", premium, 92001)
    assert caught.value.code == "budget"
    assert store2.start_attempt(run_id, "t1", "implementer", premium, 92000)["status"] == "open"


def test_reviewer_quality_failure_refused_but_transport_allowed(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    digest = hashlib.sha256(b"patch-bytes").hexdigest()
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"patch-bytes")
    store.record_checks(run_id, "t1", digest, check_results(True))
    review = store.start_attempt(run_id, "t1", "reviewer",
                                 decision("p/rev", "fam-r", "economy"), 500)
    with pytest.raises(DevError) as caught:
        store.finish_attempt(run_id, review["id"], "failed", usage(), failure="quality")
    assert caught.value.code == "state"
    current = store.load(run_id)
    assert current["attempts"][-1]["status"] == "open"
    assert current["tasks"]["t1"]["status"] == "verified"
    assert current["tasks"]["t1"]["corrections"] == 0
    state = store.finish_attempt(run_id, review["id"], "failed", usage(), failure="transport")
    assert state["attempts"][-1]["status"] == "failed"
    assert state["tasks"]["t1"]["status"] == "verified"
    assert state["tasks"]["t1"]["corrections"] == 0


@pytest.mark.parametrize("grant", [
    None,
    {"families": [], "maxTokens": 10, "maxUsd": None},
    {"families": ["fam-p"], "maxTokens": None, "maxUsd": None},
    {"families": ["fam-p"], "maxTokens": 0, "maxUsd": None},
    {"families": ["fam-p"], "maxTokens": True, "maxUsd": None},
    {"families": ["fam-p"], "maxTokens": 10},
])
def test_grant_shape_refused_before_authorize(tmp_path, grant):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    calls = []
    with pytest.raises(DevError) as caught:
        store.decide(state["id"], "premium", None, lambda *a: calls.append(a), grant=grant)
    assert caught.value.code == "run" and calls == []
    assert store.load(state["id"])["grant"] is None


def test_needs_grant_economy_decision(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    economy = decision("p/eco", "fam-p", "economy", needs_grant=True)
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "implementer", economy, 100)
    assert caught.value.code == "premium"
    store.decide(run_id, "premium", None, lambda a, r, d: "alice",
                 grant={"families": ["fam-p"], "maxTokens": 1000, "maxUsd": None})
    attempt = store.start_attempt(run_id, "t1", "implementer", economy, 100)
    assert attempt["needsGrant"] is True and attempt["tier"] == "economy"


@pytest.mark.parametrize("bad", ["p/eco", {"id": "p/eco", "family": "fam-a", "tier": "economy"},
                                 {"model": "p/eco"}, {"model": None, "refusal": "no-model"}])
def test_decision_must_be_a_select_result(tmp_path, bad):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    with pytest.raises(DevError):
        store.start_attempt(state["id"], "t1", "implementer", bad, 100)
    assert store.load(state["id"])["attempts"] == []


@pytest.mark.parametrize("reserved", [None, 0, -1, True, 1.5, "10"])
def test_reserved_tokens_must_be_positive(tmp_path, reserved):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    with pytest.raises(DevError) as caught:
        store.start_attempt(state["id"], "t1", "implementer", decision(), reserved)
    assert caught.value.code == "run"
    assert store.load(state["id"])["attempts"] == []


def test_usd_caps_fail_closed(tmp_path):
    store = RunStore(tmp_path / "runstore", clock=clock())
    state = store.create(contract(max_usd=1.0))
    run_id = state["id"]
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "implementer", decision(estimate=None), 10)
    assert caught.value.code == "budget"
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(estimate=0.6), 10)
    with pytest.raises(DevError) as caught:  # the open attempt's estimate already commits 0.6
        store.start_attempt(run_id, "t2", "implementer", decision(estimate=0.5), 10)
    assert caught.value.code == "budget"
    # cost unknown at finish: the 0.6 estimate is the committed USD, not zero
    store.finish_attempt(run_id, attempt["id"], "failed", None, failure="transport")
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t2", "implementer", decision(estimate=0.5), 10)
    assert caught.value.code == "budget"
    store.start_attempt(run_id, "t2", "implementer", decision(estimate=0.4), 10)

    store2 = RunStore(tmp_path / "grantstore", clock=clock())
    state = store2.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    store2.decide(run_id, "premium", None, lambda a, r, d: "alice",
                  grant={"families": ["fam-p"], "maxTokens": 100000, "maxUsd": 1.0})
    premium = decision("p/prem", "fam-p", "premium", estimate=None)
    with pytest.raises(DevError) as caught:
        store2.start_attempt(run_id, "t1", "implementer", premium, 10)
    assert caught.value.code == "budget"
    attempt = store2.start_attempt(run_id, "t1", "implementer",
                                   decision("p/prem", "fam-p", "premium", estimate=0.6), 10)
    store2.finish_attempt(run_id, attempt["id"], "failed", None, failure="transport")
    with pytest.raises(DevError) as caught:
        store2.start_attempt(run_id, "t1", "implementer",
                             decision("p/prem", "fam-p", "premium", estimate=0.5), 10)
    assert caught.value.code == "budget"


def test_crash_after_intent_is_reconciled_not_repeated(tmp_path):
    store_dir = tmp_path / "store"
    store = RunStore(store_dir, clock=clock())
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 700)
    reloaded = RunStore(store_dir, clock=clock()).load(run_id)
    assert reloaded["attempts"][0]["status"] == "open"
    assert reloaded["tasks"]["t1"]["status"] == "implementing"
    assert next_steps(reloaded) == []  # running, not offered again
    assert next_steps(reloaded, recovering=True) == [
        {"action": "reconcile", "task": "t1", "attempt": attempt["id"]}]
    with pytest.raises(DevError):
        store.start_attempt(run_id, "t1", "implementer", decision(), 700)
    state = store.reconcile(run_id, attempt, "failed", None, failure="transport")
    assert state["attempts"][0]["status"] == "failed"
    assert state["tasks"]["t1"]["status"] == "pending"
    assert next_steps(state) == [{"action": "implement", "task": "t1", "role": "implementer"}]


def test_crash_after_patch_file_before_event(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    patch = b"orphaned patch"
    digest = hashlib.sha256(patch).hexdigest()
    patches = tmp_path / "store" / run_id / "patches"
    patches.mkdir(exist_ok=True)
    (patches / f"{digest}.patch").write_bytes(patch)  # file landed, the event did not
    state = store.load(run_id)
    assert state["tasks"]["t1"]["status"] == "implementing" and state["tasks"]["t1"]["digest"] is None
    state = store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=patch)
    assert state["tasks"]["t1"]["digest"] == digest
    assert (patches / f"{digest}.patch").read_bytes() == patch
    assert store.load(run_id)["tasks"]["t1"]["digest"] == digest  # re-hashed on read


def test_torn_last_line_at_every_byte(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"p")
    before_last = store.load(run_id)
    digest = hashlib.sha256(b"p").hexdigest()
    store.record_checks(run_id, "t1", digest, check_results(True))
    events = tmp_path / "store" / run_id / "events.jsonl"
    raw = events.read_bytes()
    lines = raw.split(b"\n")
    assert lines[-1] == b""
    last = lines[-2] + b"\n"
    prefix = raw[:len(raw) - len(last)]
    for cut in range(len(last)):
        events.write_bytes(prefix + last[:cut])
        assert store.load(run_id) == before_last
    events.write_bytes(raw)
    assert store.load(run_id)["tasks"]["t1"]["status"] == "verified"


def test_corruption_in_the_middle_is_read_only(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    events = tmp_path / "store" / run_id / "events.jsonl"
    raw = bytearray(events.read_bytes())
    first_newline = raw.index(b"\n")
    raw[first_newline // 2] ^= 0x01
    events.write_bytes(bytes(raw))
    with pytest.raises(DevError) as caught:
        store.load(run_id)
    assert caught.value.code == "corrupt"
    with pytest.raises(DevError) as caught:
        store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    assert caught.value.code == "corrupt"
    assert events.read_bytes() == bytes(raw)  # untouched


def test_patch_tamper_detected_on_load(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"good")
    digest = hashlib.sha256(b"good").hexdigest()
    path = tmp_path / "store" / run_id / "patches" / f"{digest}.patch"
    path.write_bytes(b"evil")
    with pytest.raises(DevError) as caught:
        store.load(run_id)
    assert caught.value.code == "corrupt"


def test_symlinked_events_file_refused(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    events = tmp_path / "store" / run_id / "events.jsonl"
    target = tmp_path / "elsewhere.jsonl"
    target.write_bytes(events.read_bytes())
    events.unlink()
    events.symlink_to(target)
    with pytest.raises(DevError) as caught:
        store.load(run_id)
    assert caught.value.code == "corrupt"


def test_eight_processes_race_one_task_exactly_one_wins(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    ctx = mp.get_context("fork")
    queue = ctx.Queue()
    barrier = ctx.Barrier(8)
    procs = [ctx.Process(target=race_worker, args=(str(tmp_path / "store"), run_id, queue, barrier))
             for _ in range(8)]
    for proc in procs:
        proc.start()
    results = [queue.get(timeout=30) for _ in range(8)]
    for proc in procs:
        proc.join(timeout=30)
        assert proc.exitcode == 0
    assert results.count("ok") == 1
    assert results.count("state") == 7
    state = store.load(run_id)
    assert len(state["attempts"]) == 1 and state["attempts"][0]["status"] == "open"


def test_authorize_raising_leaves_no_event(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    approve_task(store, run_id, "t1")
    integration_digest = hashlib.sha256(b"int").hexdigest()
    store.record_integration(run_id, integration_digest, check_results(True))
    events = tmp_path / "store" / run_id / "events.jsonl"
    before = events.read_bytes()

    def refuse(action, rid, digest):
        raise DevError("denied", "human said no")

    with pytest.raises(DevError):
        store.decide(run_id, "accept", integration_digest, refuse)
    assert events.read_bytes() == before
    assert store.load(run_id)["status"] == "awaiting-human"


def test_accept_before_integration_refused(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    calls = []
    with pytest.raises(DevError):
        store.decide(run_id, "accept", "0" * 64, lambda a, r, d: calls.append(a) or "alice")
    assert calls == []  # the gate is not consulted for an impossible decision
    approve_task(store, run_id, "t1")
    with pytest.raises(DevError):
        store.decide(run_id, "accept", "0" * 64, lambda a, r, d: "alice")
    assert store.load(run_id)["status"] == "active"


def test_failed_attempt_returns_task_to_pending_and_counts_budget(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])], max_attempts=8))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    state = store.finish_attempt(run_id, attempt["id"], "failed", usage(), failure="quota")
    assert state["tasks"]["t1"]["status"] == "pending"
    again = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    assert again["id"] == "a2"
    assert reduce(store.load(run_id) and _events(tmp_path, run_id))["attempts"][0]["status"] == "failed"


HIGH = {"severity": "high", "file": "src/a.py", "line": 3, "problem": "breaks auth"}


@pytest.mark.parametrize("verdict,findings", [
    ("approve", []),
    ("approved", []),
    ("pass", "a bare string"),
    ("pass", [{"severity": "high", "file": None, "line": None, "problem": "x", "extra": 1}]),
    ("pass", [{"severity": "critical", "file": None, "line": None, "problem": "x"}]),
    ("pass", [{"severity": "low", "file": None, "line": 0, "problem": "x"}]),
    ("pass", [{"severity": "low", "file": None, "line": None}]),
    ("pass", [HIGH] * 51),
    ("pass", [123]),
    ("pass", None),
])
def test_review_shape_refused_and_attempt_stays_open(tmp_path, verdict, findings):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    digest = hashlib.sha256(b"p").hexdigest()
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"p")
    store.record_checks(run_id, "t1", digest, check_results(True))
    review = store.start_attempt(run_id, "t1", "reviewer", decision("p/rev", "fam-r"), 500)
    with pytest.raises(DevError):
        store.record_review(run_id, review["id"], digest, verdict, findings, usage())
    assert store.load(run_id)["attempts"][-1]["status"] == "open"


def test_pass_with_high_finding_refused_but_fail_allowed(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    digest = hashlib.sha256(b"p").hexdigest()
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"p")
    store.record_checks(run_id, "t1", digest, check_results(True))
    review = store.start_attempt(run_id, "t1", "reviewer", decision("p/rev", "fam-r"), 500)
    with pytest.raises(DevError):
        store.record_review(run_id, review["id"], digest, "pass", [HIGH], usage())
    state = store.record_review(run_id, review["id"], digest, "fail", [HIGH, "and this"],
                                usage())
    assert state["tasks"]["t1"]["status"] == "correcting"
    assert state["tasks"]["t1"]["review"]["findings"] == [HIGH, "and this"]


def test_failed_integration_pauses_and_resume_reintegrates(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract())
    run_id = state["id"]
    approve_task(store, run_id, "t1")
    approve_task(store, run_id, "t2", patch=b"patch-two")
    bad = hashlib.sha256(b"bad-int").hexdigest()
    state = store.record_integration(run_id, bad, check_results(False))
    assert state["status"] == "paused" and "integration" in state["pausedReason"]
    assert state["integration"] == {"digest": bad, "results": check_results(False), "ok": False}
    assert next_steps(state) == [{"action": "human", "task": None}]
    with pytest.raises(DevError):
        store.record_integration(run_id, bad, check_results(True))
    state = store.decide(run_id, "resume", None, lambda a, r, d: "alice")
    assert state["status"] == "active"
    assert all(t["extraCorrections"] == 0 for t in state["tasks"].values())
    good = hashlib.sha256(b"good-int").hexdigest()
    state = store.record_integration(run_id, good, check_results(True))
    assert state["status"] == "awaiting-human"


def test_reject_allowed_from_active_paused_and_awaiting(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    snapshot = store.load(run_id)
    seen = []
    state = store.decide(run_id, "reject", None,
                         lambda a, r, d: seen.append(d) or "alice")
    assert state["status"] == "rejected"
    assert seen == [decision_digest(snapshot, "reject")]
    assert state["decision"]["digest"] == seen[0]

    store2 = RunStore(tmp_path / "s2", clock=clock())
    state = store2.create(contract(tasks=[task("t1", ["src/a.py"])]))
    approve_task(store2, state["id"], "t1")
    store2.record_integration(state["id"], hashlib.sha256(b"i").hexdigest(), check_results(False))
    assert store2.load(state["id"])["status"] == "paused"
    state = store2.decide(state["id"], "reject", None, lambda a, r, d: "bob")
    assert state["status"] == "rejected"

    store3 = RunStore(tmp_path / "s3", clock=clock())
    state = store3.create(contract(tasks=[task("t1", ["src/a.py"])]))
    approve_task(store3, state["id"], "t1")
    digest = hashlib.sha256(b"i3").hexdigest()
    store3.record_integration(state["id"], digest, check_results(True))
    state = store3.decide(state["id"], "reject", digest, lambda a, r, d: "carol")
    assert state["status"] == "rejected" and state["decision"]["digest"] == digest


def test_authorize_runs_unlocked_and_digest_binds(tmp_path):
    import json as _json
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    approve_task(store, run_id, "t1")
    store.record_integration(run_id, hashlib.sha256(b"i").hexdigest(), check_results(False))
    snapshot = store.load(run_id)
    expected = hashlib.sha256(_json.dumps(
        {"contractDigest": snapshot["contractDigest"], "decision": "resume", "decisions": 0},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert decision_digest(snapshot, "resume") == expected
    calls = []

    def authorize(action, rid, digest):
        calls.append((action, rid, digest))
        assert store.load(run_id)["status"] == "paused"  # readers do not block on the gate
        return "alice"

    with pytest.raises(DevError) as caught:
        store.decide(run_id, "resume", "0" * 64, authorize)
    assert caught.value.code == "stale" and calls == []
    state = store.decide(run_id, "resume", None, authorize)
    assert calls == [("resume", run_id, expected)]
    assert state["decisions"][-1]["digest"] == expected and state["status"] == "active"
    grant = {"families": ["fam-p"], "maxTokens": 10, "maxUsd": None}
    snapshot = store.load(run_id)
    premium_expected = hashlib.sha256(_json.dumps(
        {"contractDigest": snapshot["contractDigest"], "grant": grant},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert decision_digest(snapshot, "premium", grant) == premium_expected
    seen = []
    store.decide(run_id, "premium", None, lambda a, r, d: seen.append(d) or "alice", grant=grant)
    assert seen == [premium_expected]


def test_list_reports_corrupt_without_hiding_good_runs(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    good_id = state["id"]
    (tmp_path / "store" / "demo-deadbeef").mkdir()  # never got a created record
    (tmp_path / "store" / "notes").mkdir()
    (tmp_path / "store" / "README").write_text("ignore me")
    other = RunStore(tmp_path / "store", clock=clock()).create(
        contract(tasks=[task("t1", ["src/a.py"])]))
    events = tmp_path / "store" / other["id"] / "events.jsonl"
    raw = bytearray(events.read_bytes())
    raw[10] ^= 0x01
    events.write_bytes(bytes(raw))
    by_id = {entry["id"]: entry for entry in store.list()}
    assert by_id[good_id]["contract"]["id"] == "demo"
    assert by_id["demo-deadbeef"]["status"] == "corrupt" and by_id["demo-deadbeef"]["error"]
    assert by_id[other["id"]]["status"] == "corrupt"
    assert "notes" not in by_id and "README" not in by_id


def _events(tmp_path, run_id):
    import json
    raw = (tmp_path / "store" / run_id / "events.jsonl").read_bytes()
    return [json.loads(line) for line in raw.decode().splitlines()]


def test_modes_are_private(tmp_path):
    store = make_store(tmp_path)
    state = store.create(contract(tasks=[task("t1", ["src/a.py"])]))
    run_id = state["id"]
    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 100)
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"p")
    root = tmp_path / "store" / run_id
    assert oct(root.stat().st_mode)[-3:] == "700"
    assert oct((root / "events.jsonl").stat().st_mode)[-3:] == "600"
    assert oct((root / "patches").stat().st_mode)[-3:] == "700"
    digest = hashlib.sha256(b"p").hexdigest()
    assert oct((root / "patches" / f"{digest}.patch").stat().st_mode)[-3:] == "600"
    assert os.access(root, os.W_OK)


def test_a_review_under_way_still_counts_when_the_run_pauses(tmp_path):
    store = make_store(tmp_path)
    run_id = store.create(contract(max_corrections=0))["id"]
    digests = {}
    for tid, ok in (("t1", True), ("t2", False)):
        attempt = store.start_attempt(run_id, tid, "implementer", decision(), 1000)
        store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=tid.encode())
        digests[tid] = hashlib.sha256(tid.encode()).hexdigest()
        if ok:
            store.record_checks(run_id, tid, digests[tid], check_results(True))
            review = store.start_attempt(run_id, tid, "reviewer", decision("p/rev", "fam-r"), 500)
    state = store.record_checks(run_id, "t2", digests["t2"], check_results(False))
    assert state["status"] == "paused"

    def late(_action, _run, _digest):
        store.record_review(run_id, review["id"], digests["t1"], "fail", ["broken"], usage())
        return "alice"
    with pytest.raises(DevError, match="blocked meanwhile"):  # the person saw only t2
        store.decide(run_id, "resume", None, late)
    state = store.load(run_id)
    assert state["status"] == "paused" and state["tasks"]["t1"]["status"] == "blocked"
    assert state["tasks"]["t1"]["review"]["verdict"] == "fail"


def test_reviews_keep_every_round(tmp_path):
    store = make_store(tmp_path)
    run_id = store.create(contract(tasks=[task("t1", ["src/a.py"])], max_corrections=2))["id"]
    state = store.load(run_id)
    assert state["tasks"]["t1"]["reviews"] == [] and state["tasks"]["t1"]["review"] is None

    attempt = store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    digest1 = hashlib.sha256(b"patch-one").hexdigest()
    store.finish_attempt(run_id, attempt["id"], "submitted", usage(), patch=b"patch-one")
    store.record_checks(run_id, "t1", digest1, check_results(True))
    fail_findings = [{"severity": "high", "file": "src/a.py", "line": 3,
                      "problem": "breaks auth"}, "and this"]
    rev1 = store.start_attempt(run_id, "t1", "reviewer", decision("p/rev", "fam-r"), 500)
    state = store.record_review(run_id, rev1["id"], digest1, "fail", fail_findings, usage())
    fail_entry = {"attempt": rev1["id"], "digest": digest1, "verdict": "fail",
                  "findings": fail_findings}
    assert state["tasks"]["t1"]["reviews"] == [fail_entry]
    assert set(state["tasks"]["t1"]["reviews"][0]) == {"attempt", "digest", "verdict", "findings"}
    assert state["tasks"]["t1"]["review"] == {**fail_entry, "model": "p/rev", "family": "fam-r"}

    corrector = store.start_attempt(run_id, "t1", "corrector", decision(), 1000)
    digest2 = hashlib.sha256(b"patch-two").hexdigest()
    state = store.finish_attempt(run_id, corrector["id"], "submitted", usage(), patch=b"patch-two")
    assert state["tasks"]["t1"]["review"] is None
    assert state["tasks"]["t1"]["reviews"] == [fail_entry]

    store.record_checks(run_id, "t1", digest2, check_results(True))
    pass_findings = [{"severity": "low", "file": None, "line": None, "problem": "minor"},
                     "looks fine"]
    rev2 = store.start_attempt(run_id, "t1", "reviewer", decision("p/rev", "fam-r"), 500)
    state = store.record_review(run_id, rev2["id"], digest2, "pass", pass_findings, usage())
    pass_entry = {"attempt": rev2["id"], "digest": digest2, "verdict": "pass",
                  "findings": pass_findings}
    assert state["tasks"]["t1"]["reviews"] == [fail_entry, pass_entry]
    for entry in state["tasks"]["t1"]["reviews"]:
        assert set(entry) == {"attempt", "digest", "verdict", "findings"}
    assert state["tasks"]["t1"]["review"] == {**pass_entry, "model": "p/rev", "family": "fam-r"}

    loaded = store.load(run_id)
    assert loaded["tasks"]["t1"]["reviews"] == [fail_entry, pass_entry]
    assert loaded["tasks"]["t1"]["review"] == {**pass_entry, "model": "p/rev", "family": "fam-r"}
    reduced = reduce(_events(tmp_path, run_id))
    assert reduced["tasks"]["t1"]["reviews"] == [fail_entry, pass_entry]
