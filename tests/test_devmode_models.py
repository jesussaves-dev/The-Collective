import copy
import math
import random

import pytest

from devmode import DevError
from devmode.models import escalate, load_registry, select


def model(model_id, family="fam-a", tier="economy", price=(1.0, 4.0), caps=("code", "tools"),
          context=200_000, billing="metered", trains=False):
    entry = {"id": model_id, "family": family, "capabilities": list(caps), "contextTokens": context,
             "billing": billing, "trainsOnData": trains, "source": "operator", "observed": "2027-01-01"}
    if tier is not None:
        entry["tier"] = tier
    if price is None:
        entry["price"] = None
    else:
        entry["price"] = {"input": price[0], "cachedInput": None, "output": price[1]}
    return entry


def registry(models, *, prefer=(), caps=("code", "tools"), disabled=None, min_context=None):
    role = {"capabilities": list(caps), "prefer": list(prefer)}
    if min_context is not None:
        role["minContextTokens"] = min_context
    policy = {"roles": {"implementer": role}}
    if disabled is not None:
        policy["disabledFamilies"] = disabled
    return load_registry({"version": 1, "policy": policy, "models": models})


def considered(result, model_id):
    return next(entry for entry in result["considered"] if entry["id"] == model_id)


def assert_all_considered(result, models):
    assert {entry["id"] for entry in result["considered"]} == {m["id"] for m in models}
    assert len(result["considered"]) == len(models)
    assert all(entry["verdict"] and entry["reason"] for entry in result["considered"])


def test_selection_table():
    cheap = model("p/cheap", price=(0.5, 2.0))
    dear = model("p/dear", family="fam-b", price=(2.0, 8.0))
    standard = model("p/std", family="fam-c", tier="standard", price=(0.1, 0.4))
    cases = [
        # (kwargs, expected id)
        ({}, "p/cheap"),                                            # cheapest in starting tier
        ({"prefer_models": True}, "p/dear"),                        # prefer wins within tier
        ({"needed_tokens": 300_000}, "p/cheap"),                    # needed_tokens is spending, not context size
    ]
    for extra, expected in cases:
        prefer = ("p/dear",) if extra.pop("prefer_models", False) else ()
        reg = registry([dear, standard, cheap], prefer=prefer)
        result = select(reg, "implementer", "routine", needed_tokens=extra.pop("needed_tokens", 10_000),
                        **extra)
        assert (result["model"] or {}).get("id") == expected
        assert_all_considered(result, reg["models"])
    # prefer can never lift a higher tier over a suitable lower tier
    reg = registry([cheap, standard], prefer=("p/std",))
    result = select(reg, "implementer", "routine", needed_tokens=10_000)
    assert result["model"]["id"] == "p/cheap"
    assert considered(result, "p/std")["verdict"] == "eligible"
    # complex starts at standard even though economy is suitable and cheaper class-wise
    result = select(reg, "implementer", "complex", needed_tokens=10_000)
    assert result["model"]["id"] == "p/std"
    assert "below required tier 'standard'" in considered(result, "p/cheap")["reason"]


def test_hard_exclusions_beat_preference_and_cost():
    models = [
        model("p/trains", trains=True, price=(0.01, 0.01)),
        model("p/trains-missing", trains=None, price=(0.01, 0.01)),  # other than false excludes
        model("p/nocaps", caps=("code",), price=(0.01, 0.01)),
        model("p/small", context=500, price=(0.01, 0.01)),
        model("p/excluded", price=(0.01, 0.01)),
        model("p/good", family="fam-b"),
    ]
    reg = registry(models, prefer=tuple(m["id"] for m in models), min_context=10_000)
    result = select(reg, "implementer", "routine", needed_tokens=10_000, exclude_models=("p/excluded",))
    assert result["model"]["id"] == "p/good"
    assert_all_considered(result, models)
    reasons = {c["id"]: c["reason"] for c in result["considered"]}
    assert "trainsOnData" in reasons["p/trains"] and "trainsOnData" in reasons["p/trains-missing"]
    assert "missing capabilities" in reasons["p/nocaps"]
    assert "contextTokens 500 < minContextTokens 10000" in reasons["p/small"]
    assert "exclude_models" in reasons["p/excluded"]
    # excluded family is hard too
    result = select(reg, "implementer", "routine", needed_tokens=10_000, exclude_models=("p/excluded",),
                    exclude_families=("fam-b",))
    assert result["model"] is None and result["refusal"] == "no-model"


def test_needed_tokens_never_excludes_on_context_size():
    small = model("p/small", context=500, price=(0.01, 0.01))
    result = select(registry([small]), "implementer", "routine", needed_tokens=300_000)
    assert result["model"]["id"] == "p/small"
    assert "contextTokens" not in considered(result, "p/small")["reason"]


def test_min_context_tokens_excludes_for_that_role_only():
    small = model("p/small", context=50_000, price=(0.01, 0.01))
    big = model("p/big", family="fam-b", context=200_000, price=(2.0, 8.0))
    raw = {"version": 1,
           "policy": {"roles": {
               "implementer": {"capabilities": ["code", "tools"], "minContextTokens": 100_000},
               "reviewer": {"capabilities": ["code", "tools"]}}},
           "models": [small, big]}
    reg = load_registry(raw)
    assert reg["policy"]["roles"]["implementer"]["minContextTokens"] == 100_000
    assert "minContextTokens" not in reg["policy"]["roles"]["reviewer"]
    assert load_registry(copy.deepcopy(reg)) == reg
    impl = select(reg, "implementer", "routine", needed_tokens=10_000)
    assert impl["model"]["id"] == "p/big"
    assert "contextTokens 50000 < minContextTokens 100000" in considered(impl, "p/small")["reason"]
    rev = select(reg, "reviewer", "routine", needed_tokens=10_000)
    assert rev["model"]["id"] == "p/small"


def test_escalation_recorded_in_considered_when_economy_unsuitable():
    economy = model("p/eco", caps=("code",))
    standard = model("p/std", family="fam-b", tier="standard")
    reg = registry([economy, standard])
    result = select(reg, "implementer", "routine", needed_tokens=10_000)
    assert result["model"]["id"] == "p/std"
    assert "escalated from 'economy' to 'standard'" in considered(result, "p/std")["reason"]
    assert "missing capabilities" in considered(result, "p/eco")["reason"]


def test_estimate_split_and_subscription_label():
    metered = model("p/m", price=(1.0, 10.0))
    result = select(registry([metered]), "implementer", "routine", needed_tokens=100_000)
    assert result["estimateUsd"] == pytest.approx(100_000 * (0.8 * 1.0 + 0.2 * 10.0) / 1_000_000)
    sub = model("p/sub", family="fam-b", billing="subscription", price=None)
    result = select(registry([metered, sub]), "implementer", "routine", needed_tokens=100_000, max_usd=0)
    assert result["model"]["id"] == "p/sub" and result["estimateUsd"] == 0.0
    assert "subscription marginal cost 0" in considered(result, "p/sub")["reason"]


def test_unknown_price_with_max_usd():
    unknown = model("p/unknown", price=(None, None))
    known = model("p/known", family="fam-b", price=(5.0, 5.0))
    reg = registry([unknown, known])
    result = select(reg, "implementer", "routine", needed_tokens=10_000)
    assert result["model"]["id"] == "p/known"  # known cost ranks before unknown
    result = select(reg, "implementer", "routine", needed_tokens=10_000, max_usd=10)
    assert result["model"]["id"] == "p/known"
    assert "unknown price with max_usd" in considered(result, "p/unknown")["reason"]
    result = select(registry([unknown]), "implementer", "routine", needed_tokens=10_000, max_usd=10)
    assert result["model"] is None and result["refusal"] == "no-model"
    result = select(registry([unknown]), "implementer", "routine", needed_tokens=10_000)
    assert result["model"]["id"] == "p/unknown" and result["estimateUsd"] is None


@pytest.mark.parametrize("via_prefer,min_tier", [(False, None), (True, None), (False, "premium")])
def test_premium_never_without_grant(via_prefer, min_tier):
    premium = model("p/prem", family="fam-p", tier="premium", price=(0.01, 0.01))
    reg = registry([premium], prefer=("p/prem",) if via_prefer else ())
    result = select(reg, "implementer", "routine", needed_tokens=10_000, min_tier=min_tier)
    assert result["model"] is None and result["refusal"] == "needs-premium-approval"
    assert "premium" in considered(result, "p/prem")["reason"]
    # a premium model that could not qualify anyway is a plain no-model
    nocaps = model("p/prem", family="fam-p", tier="premium", caps=("code",))
    result = select(registry([nocaps]), "implementer", "routine", needed_tokens=10_000)
    assert result["refusal"] == "no-model"


def test_missing_tier_is_premium():
    entry = model("p/notier", tier=None)
    reg = registry([entry])
    assert reg["models"][0]["tier"] == "premium"
    result = select(reg, "implementer", "routine", needed_tokens=10_000)
    assert result["model"] is None and result["refusal"] == "needs-premium-approval"


def test_disabled_family_default_and_grant_naming():
    claude = model("p/cl", family="claude", price=(0.01, 0.01))
    reg = registry([claude])  # default disabledFamilies applies
    assert reg["policy"]["disabledFamilies"] == ["claude"]
    for grant in (None, {"families": ["fam-a"], "maxTokens": 100_000, "maxUsd": None}):
        result = select(reg, "implementer", "routine", needed_tokens=10_000, grant=grant)
        assert result["model"] is None and result["refusal"] == "needs-premium-approval"
    grant = {"families": ["Claude"], "maxTokens": 100_000, "maxUsd": None}
    result = select(reg, "implementer", "routine", needed_tokens=10_000, grant=grant)
    assert result["model"]["id"] == "p/cl"


@pytest.mark.parametrize("grant,needed,reason_fragment", [
    ({"families": ["fam-p"], "maxTokens": 5_000, "maxUsd": None}, 10_000, "grant maxTokens"),
    ({"families": ["fam-p"], "maxTokens": 100_000, "maxUsd": 0.001}, 10_000, "grant maxUsd"),
    ({"families": ["fam-p"], "maxTokens": 100_000, "maxUsd": 1.0}, 10_000, "unknown estimated cost"),
])
def test_grant_limits_exclude_grant_reliant_models(grant, needed, reason_fragment):
    price = (None, None) if "unknown" in reason_fragment else (10.0, 10.0)
    premium = model("p/prem", family="fam-p", tier="premium", price=price)
    result = select(registry([premium]), "implementer", "routine", needed_tokens=needed, grant=grant)
    assert result["model"] is None
    assert reason_fragment in considered(result, "p/prem")["reason"]


def test_grant_does_not_block_plain_economy_model():
    premium = model("p/prem", family="fam-p", tier="premium")
    economy = model("p/eco", family="fam-a")
    grant = {"families": ["fam-p"], "maxTokens": 1, "maxUsd": 0}
    result = select(registry([premium, economy]), "implementer", "routine", needed_tokens=10_000, grant=grant)
    assert result["model"]["id"] == "p/eco"


def test_needs_grant_flag():
    economy = model("p/eco")
    premium = model("p/prem", family="fam-p", tier="premium")
    disabled = model("p/cl", family="claude")
    grant_p = {"families": ["fam-p"], "maxTokens": 100_000, "maxUsd": None}
    grant_cl = {"families": ["claude"], "maxTokens": 100_000, "maxUsd": None}
    result = select(registry([economy]), "implementer", "routine", needed_tokens=10_000)
    assert result["needsGrant"] is False
    result = select(registry([premium]), "implementer", "routine", needed_tokens=10_000, grant=grant_p)
    assert result["needsGrant"] is True
    result = select(registry([disabled]), "implementer", "routine", needed_tokens=10_000, grant=grant_cl)
    assert result["needsGrant"] is True  # economy tier, but only eligible via the grant
    result = select(registry([premium]), "implementer", "routine", needed_tokens=10_000)
    assert result["model"] is None and result["needsGrant"] is False
    # escalate carries the same flag on its own result paths
    reg = _escalation_registry()
    result = escalate(reg, "implementer", "routine", "quality", "p/std1",
                      needed_tokens=10_000, grant=grant_p)
    assert result["model"]["id"] == "p/prem1" and result["needsGrant"] is True
    result = escalate(reg, "implementer", "routine", "transport", "p/eco1", needed_tokens=10_000)
    assert result["needsGrant"] is False
    result = escalate(reg, "implementer", "routine", "budget", "p/eco1", needed_tokens=10_000)
    assert result["model"] is None and result["needsGrant"] is False


def test_min_tier_raises_but_never_lowers_class_tier():
    economy = model("p/eco")
    standard = model("p/std", family="fam-b", tier="standard")
    reg = registry([economy, standard])
    result = select(reg, "implementer", "routine", needed_tokens=10_000, min_tier="standard")
    assert result["model"]["id"] == "p/std"
    result = select(reg, "implementer", "sensitive", needed_tokens=10_000, min_tier="economy")
    assert result["model"]["id"] == "p/std"  # sensitive starts at standard regardless


def test_outcomes_below_and_above_five_attempts():
    cheap = model("p/cheap", price=(1.0, 1.0))        # ~0.01 at 10k tokens
    dearer = model("p/dearer", family="fam-b", price=(1.5, 1.5))
    reg = registry([cheap, dearer])
    below = {"p/cheap": {"attempts": 4, "accepted": 4}, "p/dearer": {"attempts": 4, "accepted": 0}}
    result = select(reg, "implementer", "routine", needed_tokens=10_000, outcomes=below)
    assert result["model"]["id"] == "p/cheap"  # <5 attempts: raw cost, no claimed rate
    above = {"p/cheap": {"attempts": 10, "accepted": 2}, "p/dearer": {"attempts": 10, "accepted": 10}}
    result = select(reg, "implementer", "routine", needed_tokens=10_000, outcomes=above)
    assert result["model"]["id"] == "p/dearer"  # cost per accepted result flips the order
    zero = {"p/cheap": {"attempts": 5, "accepted": 0}, "p/dearer": {"attempts": 5, "accepted": 5}}
    result = select(reg, "implementer", "routine", needed_tokens=10_000, outcomes=zero)
    assert result["model"]["id"] == "p/dearer"
    # exactly {modelId: {"attempts", "accepted"}} or None; every other shape is refused
    for bad in (
            [{"model": "p/cheap", "accepted": True}] * 10,
            {"p/cheap": {"attempts": 10}},
            {"p/cheap": {"attempts": 10, "accepted": 2, "role": "implementer"}},
            {"p/cheap": {"attempts": True, "accepted": 2}},
            {"p/cheap": {"attempts": -1, "accepted": 0}},
            {"p/cheap": {"attempts": 10, "accepted": "2"}},
            {"p/cheap": [True] * 10},
            {"implementer": {"p/cheap": {"attempts": 10, "accepted": 2}}},
            "p/cheap",
            42,
    ):
        with pytest.raises(DevError):
            select(reg, "implementer", "routine", needed_tokens=10_000, outcomes=bad)


def _escalation_registry():
    return registry([
        model("p/eco1"), model("p/eco2", family="fam-b"),
        model("p/std1", family="fam-c", tier="standard"),
        model("p/prem1", family="fam-p", tier="premium"),
    ], prefer=("p/prem1", "p/std1"))


@pytest.mark.parametrize("failure,current,grant,expected,refusal", [
    ("quality", "p/eco1", None, "p/std1", None),
    ("quality", "p/std1", None, None, "needs-premium-approval"),
    ("quality", "p/std1", {"families": ["fam-p"], "maxTokens": 100_000, "maxUsd": None}, "p/prem1", None),
    ("quality", "p/prem1", {"families": ["fam-p"], "maxTokens": 100_000, "maxUsd": None}, None, "no-model"),
    ("transport", "p/eco1", None, "p/eco2", None),
    ("quota", "p/eco1", {"families": ["fam-p"], "maxTokens": 100_000, "maxUsd": None}, "p/eco2", None),
    ("transport", "p/std1", {"families": ["fam-p"], "maxTokens": 100_000, "maxUsd": None}, None, "no-model"),
    ("quota", "p/prem1", {"families": ["fam-p"], "maxTokens": 100_000, "maxUsd": None}, None, "no-model"),
    ("budget", "p/eco1", None, None, "budget"),
    ("refused", "p/eco1", None, None, "refused"),
])
def test_escalate_every_path(failure, current, grant, expected, refusal):
    reg = _escalation_registry()
    current_entry = next(m for m in reg["models"] if m["id"] == current)
    result = escalate(reg, "implementer", "routine", failure, current_entry,
                      needed_tokens=10_000, grant=grant)
    assert (result["model"] or {}).get("id") == expected
    assert result["refusal"] == refusal
    assert result["escalation"]["from"] == current
    assert result["escalation"]["to"] == expected
    assert failure in result["escalation"]["why"]
    assert_all_considered(result, reg["models"])


def test_escalate_transport_never_leaves_tier_even_with_prefer_and_grant():
    reg = _escalation_registry()
    grant = {"families": ["fam-p"], "maxTokens": 100_000, "maxUsd": None}
    result = escalate(reg, "implementer", "routine", "transport", "p/eco1",
                      needed_tokens=10_000, grant=grant)
    assert result["model"]["tier"] == "economy" and result["model"]["id"] != "p/eco1"


def test_determinism_under_shuffled_model_order():
    models = [model("p/a"), model("p/b", family="fam-b", price=(0.5, 2.0)),
              model("p/c", family="fam-c", tier="standard"), model("p/d", family="fam-d", caps=("code",))]
    reg = registry(models, prefer=("p/a",))
    expected = select(reg, "implementer", "routine", needed_tokens=10_000)
    for seed in range(5):
        shuffled = models[:]
        random.Random(seed).shuffle(shuffled)
        result = select(registry(shuffled, prefer=("p/a",)), "implementer", "routine", needed_tokens=10_000)
        assert result == expected


def _bad_registry(mutator):
    raw = {"version": 1, "policy": {"disabledFamilies": ["claude"],
                                    "roles": {"implementer": {"capabilities": ["code"], "prefer": []}}},
           "models": [model("p/a")]}
    mutator(raw)
    return raw


@pytest.mark.parametrize("mutator", [
    lambda r: r.update(version=2),
    lambda r: r.update(version=True),
    lambda r: r.update(extra=1),
    lambda r: r.update(models={}),
    lambda r: r["models"][0].update(extra=1),
    lambda r: r["models"][0].pop("id"),
    lambda r: r["models"][0].update(contextTokens=True),
    lambda r: r["models"][0].update(contextTokens=0),
    lambda r: r["models"][0].update(contextTokens=-5),
    lambda r: r["models"][0].update(tier="deluxe"),
    lambda r: r["models"][0].update(billing="free"),
    lambda r: r["models"][0].update(trainsOnData="false"),
    lambda r: r["models"][0].update(price={"input": -1.0, "output": 1.0}),
    lambda r: r["models"][0].update(price={"input": math.nan, "output": 1.0}),
    lambda r: r["models"][0].update(price={"input": math.inf, "output": 1.0}),
    lambda r: r["models"][0].update(price={"input": True, "output": 1.0}),
    lambda r: r["models"][0].update(price={"input": 1.0, "output": 1.0, "cached": 1.0}),
    lambda r: r["models"][0].update(price={"input": 1.0}),
    lambda r: r["models"][0].update(price={"output": 1.0}),
    lambda r: r["models"][0].update(price={"cachedInput": 1.0}),
    lambda r: r["models"][0].update(id="p /a"),
    lambda r: r["models"][0].update(id="p/a b"),
    lambda r: r["models"][0].update(id=" p/a"),
    lambda r: r["models"].append(dict(r["models"][0])),
    lambda r: r["policy"].update(roles={"director": {}}),
    lambda r: r["policy"]["roles"]["implementer"].update(capabilities="code"),
    lambda r: r["policy"]["roles"]["implementer"].update(minContextTokens=0),
    lambda r: r["policy"]["roles"]["implementer"].update(minContextTokens=-5),
    lambda r: r["policy"]["roles"]["implementer"].update(minContextTokens=True),
    lambda r: r["policy"]["roles"]["implementer"].update(minContextTokens="100000"),
    lambda r: r["policy"]["roles"]["implementer"].update(minContextTokens=1.5),
    lambda r: r["policy"]["roles"]["implementer"].update(minContextTokens=None),
])
def test_malformed_registries_refused(mutator):
    with pytest.raises(DevError) as caught:
        load_registry(_bad_registry(mutator))
    assert caught.value.code == "registry"


@pytest.mark.parametrize("kwargs", [
    {"role": "director"},
    {"needed_tokens": -1},
    {"needed_tokens": True},
    {"needed_tokens": 10_000, "max_usd": math.nan},
    {"needed_tokens": 10_000, "min_tier": "deluxe"},
    {"needed_tokens": 10_000, "grant": {"families": [], "bogus": 1}},
    {"needed_tokens": 10_000, "grant": {"maxTokens": -1}},
    {"needed_tokens": 10_000, "grant": {"families": [], "maxTokens": 10, "maxUsd": None}},
    {"needed_tokens": 10_000, "grant": {"families": ["fam-a"], "maxTokens": None, "maxUsd": None}},
    {"needed_tokens": 10_000, "grant": {"families": ["fam-a"], "maxUsd": None}},
    {"needed_tokens": 10_000, "grant": {"families": ["fam-a"], "maxTokens": 0, "maxUsd": None}},
    {"needed_tokens": 10_000, "grant": {"families": ["fam-a"], "maxTokens": True, "maxUsd": None}},
    {"needed_tokens": 10_000, "grant": {"families": ["fam-a"], "maxTokens": 10}},
    {"needed_tokens": 10_000, "grant": {"maxTokens": 10, "maxUsd": None}},
    {"needed_tokens": 10_000, "outcomes": {"p/a": {"attempts": 2, "accepted": 3}}},
    {"needed_tokens": 10_000, "exclude_models": "p/a"},
    {"needed_tokens": 10_000, "min_context_tokens": 0},
    {"needed_tokens": 10_000, "min_context_tokens": -1},
    {"needed_tokens": 10_000, "min_context_tokens": True},
    {"needed_tokens": 10_000, "min_context_tokens": "100000"},
])
def test_malformed_select_arguments_refused(kwargs):
    reg = registry([model("p/a")])
    kwargs.setdefault("needed_tokens", 10_000)
    role = kwargs.pop("role", "implementer")
    with pytest.raises(DevError):
        select(reg, role, "routine", **kwargs)


def test_select_refuses_malformed_registry_directly():
    raw = _bad_registry(lambda r: r.update(version=3))
    with pytest.raises(DevError):
        select(raw, "implementer", "routine", needed_tokens=10_000)


def test_load_registry_returns_independent_copy():
    raw = {"version": 1, "models": [model("p/a")]}
    loaded = load_registry(raw)
    raw["models"][0]["price"]["input"] = 999.0
    assert loaded["models"][0]["price"]["input"] == 1.0
    assert load_registry(copy.deepcopy(loaded)) == loaded  # idempotent


def test_invalid_failure_and_current_refused():
    reg = registry([model("p/a")])
    with pytest.raises(DevError):
        escalate(reg, "implementer", "routine", "explode", "p/a", needed_tokens=1_000)
    with pytest.raises(DevError):
        escalate(reg, "implementer", "routine", "quality", "p/ghost", needed_tokens=1_000)
