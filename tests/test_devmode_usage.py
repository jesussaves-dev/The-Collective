import math

import pytest

from devmode import DevError
from devmode.usage import effectiveness, forecast, normalize, price, remaining, totals

MODEL = {"id": "m1", "tier": "premium", "billing": "metered",
         "price": {"input": 1.0, "cachedInput": 0.1, "output": 2.0}}


def attempt(role="implementer", model="m1", tier="economy", status="submitted",
            reserved=1000, usage=None, task="t1"):
    return {"role": role, "model": model, "tier": tier, "task": task, "status": status,
            "reservedTokens": reserved, "usage": usage}


def known(tokens_in=1000, tokens_out=500, cached=0, usd=0.01, basis="actual"):
    return normalize({"input": tokens_in, "cachedInput": cached, "output": tokens_out,
                      "usd": usd, "basis": basis, "source": "ledger"})


def test_cached_input_priced_once_at_cached_price():
    raw = {"input": 10000, "cachedInput": 4000, "output": 2000, "usd": None,
           "basis": "unknown", "source": "reported"}
    priced = price(raw, MODEL)
    # 6000 uncached @1.0 + 4000 cached @0.1 + 2000 output @2.0, per million tokens.
    assert priced["usd"] == pytest.approx(0.0104)
    assert priced["basis"] == "estimated"
    assert raw["usd"] is None  # pricing never mutates the caller's record


def test_actual_cost_never_overwritten():
    usage = known(usd=0.123)
    assert price(usage, MODEL)["usd"] == 0.123
    assert price(usage, MODEL)["basis"] == "actual"
    subscription = price({"input": 100, "cachedInput": 0, "output": 50, "usd": 0.0,
                          "basis": "subscription", "source": "reported"},
                         {"billing": "subscription", "price": {"input": 9, "cachedInput": 9, "output": 9}})
    assert subscription["usd"] == 0.0 and subscription["basis"] == "subscription"


@pytest.mark.parametrize("raw", [
    {"input": -1, "cachedInput": 0, "output": 0, "usd": None},
    {"input": True, "cachedInput": 0, "output": 0, "usd": None},
    {"input": 10, "cachedInput": 11, "output": 0, "usd": None},
    {"input": 10, "cachedInput": 0, "output": 0, "usd": float("nan")},
    {"input": 10, "cachedInput": 0, "output": float("inf"), "usd": None},
    {"input": 10, "cachedInput": 0, "output": 0, "usd": -0.5},
    {"input": 10, "cachedInput": 0, "output": 0, "usd": True},
    {"input": 1.5, "cachedInput": 0, "output": 0, "usd": None},
    {"input": 10, "cachedInput": 0, "output": 0, "usd": None, "extra": 1},
    {"input": 10, "cachedInput": 0, "output": 0, "usd": None, "basis": "guessed"},
])
def test_malformed_usage_refused(raw):
    with pytest.raises(DevError) as exc:
        normalize(raw)
    assert exc.value.code == "usage"


def test_unknowns_stay_none_and_are_counted():
    unknown_price = price({"input": 1000, "cachedInput": 0, "output": 500, "usd": None,
                           "basis": "unknown", "source": "reported"},
                          {"billing": "metered", "price": {"input": None, "cachedInput": 0.1, "output": 2.0}})
    assert unknown_price["usd"] is None and unknown_price["basis"] == "unknown"
    unknown_tokens = price({"input": None, "cachedInput": None, "output": 500, "usd": None,
                            "basis": "unknown", "source": "reported"}, MODEL)
    assert unknown_tokens["usd"] is None

    result = totals([
        attempt(usage=known(tokens_in=1000, tokens_out=500, usd=0.1)),
        attempt(model="m2", usage=None),
        attempt(model="m2", usage=normalize({"input": 2000, "cachedInput": 0, "output": None,
                                             "usd": None, "basis": "unknown", "source": "reported"})),
    ])
    assert result["tokens"] == 3500  # known components only; unknowns counted below, not zero-filled
    assert result["usd"] == pytest.approx(0.1)
    assert result["unknownTokens"] == 2
    assert result["unknownUsd"] == 2
    assert result["byModel"]["m2"]["unknownTokens"] == 2


def test_usd_sums_do_not_drift():
    result = totals([attempt(usage=known(usd=0.1)) for _ in range(10)])
    assert result["usd"] == 1.0


def test_reserved_tokens_reduce_remaining_for_open_attempts():
    budget = {"maxTokens": 10000, "maxUsd": None, "maxAttempts": 10}
    result = remaining(budget, [
        attempt(usage=known(tokens_in=2000, tokens_out=1000)),
        attempt(status="open", reserved=4000, usage=None),
        attempt(status="open", reserved=500, usage=known(tokens_in=100, tokens_out=100)),
    ])
    # 3000 settled + 4000 reservation + max(500 reservation, 200 reported).
    assert result["tokens"] == 2500
    assert result["attempts"] == 7
    assert result["exhausted"] == []


def test_unknown_attempt_status_is_refused():
    with pytest.raises(DevError) as exc:
        remaining({"maxTokens": 1000, "maxUsd": None, "maxAttempts": 10},
                  [attempt(status="unknown", reserved=100, usage=None)])
    assert exc.value.code == "usage"


def test_settled_partial_usage_commits_max_of_reservation_and_known_part():
    budget = {"maxTokens": 1000, "maxUsd": None, "maxAttempts": 10}
    partial = normalize({"input": 900, "cachedInput": None, "output": None,
                         "usd": None, "basis": "unknown", "source": "reported"})
    result = remaining(budget, [attempt(status="submitted", reserved=100, usage=partial)])
    # max(reserved 100, known part 900), and proven because a reservation exists
    assert result["tokens"] == 100
    assert result["exhausted"] == []


@pytest.mark.parametrize("budget,attempts,flag", [
    ({"maxTokens": 1500, "maxUsd": None, "maxAttempts": None},
     [attempt(usage=known(tokens_in=1000, tokens_out=500))], "tokens"),
    ({"maxTokens": None, "maxUsd": 0.01, "maxAttempts": None},
     [attempt(usage=known(usd=0.01))], "usd"),
    ({"maxTokens": None, "maxUsd": None, "maxAttempts": 1},
     [attempt(usage=known())], "attempts"),
])
def test_exhausted_at_exactly_the_limit(budget, attempts, flag):
    result = remaining(budget, attempts)
    assert flag in result["exhausted"]
    assert result[flag if flag != "usd" else "usd"] == 0 or result["attempts"] == 0


def test_not_exhausted_below_the_limit():
    result = remaining({"maxTokens": 1501, "maxUsd": 0.02, "maxAttempts": 2},
                       [attempt(usage=known(usd=0.01))])
    assert result["exhausted"] == []


def test_forecast_needs_three_samples():
    samples = [attempt(usage=known(tokens_in=1000, tokens_out=1000, usd=0.02)) for _ in range(3)]
    assert forecast(samples[:2], 4) is None
    assert forecast(samples, [{"role": "reviewer"}] * 2) is None  # no samples of that role
    result = forecast(samples, 4)
    assert result["samples"] == 3
    assert result["tokens"] == 8000
    assert result["usd"] == pytest.approx(0.08)


_OMIT = object()


def run_summary(run="r1", premium_tokens=1000, architect=_OMIT, usd=0.02, tasks=None):
    attempts = [
        attempt(tier="economy", model="cheap", usage=known(tokens_in=600, tokens_out=400, usd=0.0)),
        attempt(tier="premium", model="m1", usage=known(tokens_in=600, tokens_out=400, usd=usd)),
    ]
    if architect is not _OMIT:
        attempts.append(attempt(role="architect", tier="premium", model="m1", usage=architect))
    return {"run": run, "attempts": attempts, "tasks": tasks or [
        {"id": "t1", "state": "approved", "corrections": 1, "firstReviewPassed": True},
        {"id": "t2", "state": "approved", "corrections": 2, "firstReviewPassed": False},
    ]}


def test_effectiveness_counts_premium_architect_and_first_review():
    architect = known(tokens_in=1200, tokens_out=800, usd=0.03)
    result = effectiveness([run_summary(architect=architect)])
    # Premium: 1000 implementer + 2000 architect of 4000 known tokens.
    assert result["premiumShare"] == pytest.approx(0.75)
    assert result["acceptedAtFirstReviewRate"] == pytest.approx(0.5)
    assert result["corrections"] == 3
    assert result["acceptedTasks"] == 2
    assert result["tokensPerAcceptedTask"] == pytest.approx(2000)
    assert not any("architect" in note for note in result["notes"])


@pytest.mark.parametrize("with_architect,needle", [(False, "absent"), (True, "unknown")])
def test_missing_architect_usage_is_noted_not_zero(with_architect, needle):
    run = run_summary(architect=None) if with_architect else run_summary()
    result = effectiveness([run])
    assert result["premiumShare"] == pytest.approx(0.5)  # from known attempts only
    assert any("architect" in note and needle in note for note in result["notes"])


def test_no_savings_claim_without_baseline():
    result = effectiveness([run_summary()])
    assert result["savings"] is None
    assert any("no baseline" in note for note in result["notes"])


def test_savings_only_against_same_work_baseline():
    current = run_summary(usd=0.02)
    baseline = run_summary(run="r0", usd=0.06)
    result = effectiveness([current], baseline=[baseline])
    assert result["savings"] is not None
    assert result["savings"]["savedUsd"] == pytest.approx(0.04)

    other_work = run_summary(run="r9", usd=0.06, tasks=[
        {"id": "other", "state": "approved", "corrections": 0, "firstReviewPassed": True}])
    refused = effectiveness([current], baseline=[other_work])
    assert refused["savings"] is None
    assert any("same work" in note for note in refused["notes"])


def test_malformed_numbers_refused_in_budgets_and_attempts():
    with pytest.raises(DevError):
        remaining({"maxTokens": True, "maxUsd": None, "maxAttempts": None}, [])
    with pytest.raises(DevError):
        remaining({"maxTokens": 10, "maxUsd": math.nan, "maxAttempts": None}, [])
    with pytest.raises(DevError):
        totals([attempt(reserved=-1, usage=known())])
    with pytest.raises(DevError):
        totals([attempt(usage={"input": -1, "cachedInput": 0, "output": 0, "usd": None})])
