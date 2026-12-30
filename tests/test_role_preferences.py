"""Persisted drone role-preference consumption in ``route_and_reserve``.

Preferences arrive via ``harness.preferences.role_models()`` (loaded
lazily, only for ``configured=None``) or via the injected ``role_models``
mapping. An eligible preference is promoted to the front of the router's
list; policy, family, cooling, and approval constraints still apply, and
any explicit caller config (including ``[]``) takes precedence.
"""

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import harness
from harness import router as R
from harness.swarm import Denial, Reservation, SwarmStore

GLM = "opencode-go/glm-5.4"  # safe Go, ZDR, in no default route table
KIMI = "opencode-go/kimi-k3.2-flash"
DEEPSEEK = "opencode-go/deepseek-v4.1-flash"


def make_store(tmp_path, **kw):
    store = SwarmStore(tmp_path)
    kw.setdefault("max_concurrency", 4)
    store.init_swarm(goal="test mission", **kw)
    return store


def seed_writer(store, model):
    """Dispatch+complete a writer model so its family lands in ``wrote``."""
    res = store.admit("build", "task", model=f"{model}:high")
    assert isinstance(res, Reservation), res
    store.complete(res.reservation_id)


# ------------------------------------------------------------ application

def test_injected_preference_applied_when_configured_none(tmp_path):
    store = make_store(tmp_path)
    decision, result = store.route_and_reserve(
        "task", None, "build", role_models={"builder": GLM})
    assert decision.model[0] == GLM
    assert "role preference" in decision.note
    assert isinstance(result, Reservation) and result.model == GLM


def test_preference_with_effort_suffix_kept_verbatim(tmp_path):
    store = make_store(tmp_path)
    pref = f"{GLM}:high"
    decision, result = store.route_and_reserve(
        "task", None, "build", role_models={"builder": pref})
    assert decision.model[0] == pref
    assert isinstance(result, Reservation) and result.model == pref


def test_preference_dedupes_router_entries_by_bare_model(tmp_path):
    store = make_store(tmp_path)
    pref = R.MODELS["MUSE_EMBER"]  # builder table carries it as ``:high``
    decision, _ = store.route_and_reserve(
        "task", None, "build", role_models={"builder": pref})
    assert decision.model[0] == pref
    assert [m for m in decision.model if R.bare(m) == pref] == [pref]


def test_preference_keyed_by_router_role_not_agent_name(tmp_path):
    store = make_store(tmp_path)
    decision, result = store.route_and_reserve(
        "scout", None, "gather", role_models={"gatherer": GLM})
    assert decision.role == "gatherer" and decision.model[0] == GLM
    assert isinstance(result, Reservation)


def test_agent_name_key_is_not_a_role_preference(tmp_path):
    store = make_store(tmp_path)
    decision, _ = store.route_and_reserve(
        "scout", None, "gather", role_models={"scout": GLM})
    assert GLM not in decision.model


def test_unknown_agent_resolves_to_builder_preference(tmp_path):
    store = make_store(tmp_path)
    decision, _ = store.route_and_reserve(
        "whatever", None, "build", role_models={"builder": GLM})
    assert decision.role == "builder" and decision.model[0] == GLM


def test_no_preference_falls_back_to_router_defaults(tmp_path):
    store = make_store(tmp_path)
    decision, result = store.route_and_reserve(
        "task", None, "build", role_models={})
    assert decision.model[0] == R.NORMAL_GO_ROUTES["builder"][0]
    assert isinstance(result, Reservation)


# ------------------------------------------------------------ precedence

def test_explicit_configured_takes_precedence_over_preference(tmp_path):
    store = make_store(tmp_path, policy="go-first", preset=None)
    decision, result = store.route_and_reserve(
        "task", ["opencode-go/hy4-flash:high"], "build",
        role_models={"builder": GLM})
    assert GLM not in decision.model
    assert isinstance(result, Reservation) and result.model == decision.model[0]


def test_explicit_empty_configured_also_takes_precedence(tmp_path):
    store = make_store(tmp_path)
    decision, _ = store.route_and_reserve(
        "task", [], "build", role_models={"builder": GLM})
    assert GLM not in decision.model
    assert decision.model[0] == R.NORMAL_GO_ROUTES["builder"][0]


# ------------------------------------------------------------ lazy loading

def test_preferences_module_loaded_lazily_and_only_for_none(tmp_path, monkeypatch):
    calls = []
    fake = types.ModuleType("harness.preferences")
    fake.role_models = lambda: calls.append(1) or {"builder": GLM}
    monkeypatch.setitem(sys.modules, "harness.preferences", fake)
    monkeypatch.setattr(harness, "preferences", fake, raising=False)

    store = make_store(tmp_path)
    decision, _ = store.route_and_reserve("task", [], "build")
    assert GLM not in decision.model and calls == []  # explicit: never loaded

    decision, result = store.route_and_reserve("task", None, "build")
    assert decision.model[0] == GLM and calls == [1]
    assert isinstance(result, Reservation) and result.model == GLM


def test_missing_preferences_file_falls_back_to_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    store = make_store(tmp_path)
    decision, result = store.route_and_reserve("task", None, "build")
    assert decision.model[0] == R.NORMAL_GO_ROUTES["builder"][0]
    assert isinstance(result, Reservation)


# ------------------------------------------------------------ eligibility

@pytest.mark.parametrize("candidate", [
    "opencode-go/beam-contributor",        # training-contributor models
    "opencode-go/iceman-contributor-free",
    "anthropic/claude-sonnet-5-6",         # non-Go under strict-go
    "opencode-go/*",                       # unsafe patterns
    "opencode-go/foo?",
    "no-slash",
    "",
    123,
    None,
])
def test_ineligible_preferences_fall_back(tmp_path, candidate):
    store = make_store(tmp_path)
    decision, result = store.route_and_reserve(
        "task", None, "build", role_models={"builder": candidate})
    assert decision.model[0] != candidate
    assert all(R.is_safe_go_model(m) for m in decision.model)
    assert isinstance(result, Reservation) and result.model == decision.model[0]


def test_non_go_preference_allowed_only_under_non_strict_policy(tmp_path):
    store = make_store(tmp_path, policy="go-first", preset=None)
    pref = "anthropic/claude-sonnet-5-6"
    decision, result = store.route_and_reserve(
        "task", None, "build", role_models={"builder": pref})
    assert decision.model[0] == pref
    assert isinstance(result, Reservation) and result.model == pref


def test_non_dict_role_models_ignored(tmp_path):
    store = make_store(tmp_path)
    decision, _ = store.route_and_reserve(
        "task", None, "build", role_models=[("builder", GLM)])
    assert GLM not in decision.model


def test_cooling_preference_is_skipped(tmp_path):
    store = make_store(tmp_path)
    res = store.admit("build", "task", model=GLM)
    assert isinstance(res, Reservation)
    store.complete(res.reservation_id, outcome="failed")  # GLM now cooling
    decision, result = store.route_and_reserve(
        "task", None, "build", role_models={"builder": GLM})
    assert decision.model[0] != GLM
    assert isinstance(result, Reservation) and result.model == decision.model[0]


# ------------------------------------------------------------ family rules

def test_auditor_preference_in_writer_family_rejected(tmp_path):
    store = make_store(tmp_path)
    seed_writer(store, DEEPSEEK)
    decision, result = store.route_and_reserve(
        "reviewer", None, "verification", role_models={"auditor": DEEPSEEK})
    assert R.bare(decision.model[0]) != DEEPSEEK
    assert R.family_of(decision.model[0]) != R.family_of(DEEPSEEK)
    assert isinstance(result, Reservation)


def test_auditor_preference_in_independent_family_applied(tmp_path):
    store = make_store(tmp_path)
    seed_writer(store, DEEPSEEK)
    decision, result = store.route_and_reserve(
        "reviewer", None, "verification", role_models={"auditor": KIMI})
    assert decision.model[0] == KIMI
    assert isinstance(result, Reservation) and result.model == KIMI


def test_sentinel_preference_must_be_zdr(tmp_path):
    store = make_store(tmp_path)
    decision, result = store.route_and_reserve(
        "security-reviewer", None, "verification",
        role_models={"sentinel": R.MODELS["MUSE_EMBER"]})  # Go but not ZDR
    assert decision.model[0] != R.MODELS["MUSE_EMBER"]
    assert all(R.is_zdr_go_model(m) for m in decision.model)
    assert isinstance(result, Reservation)


def test_sentinel_zdr_preference_applied(tmp_path):
    store = make_store(tmp_path)
    decision, result = store.route_and_reserve(
        "security-reviewer", None, "verification",
        role_models={"sentinel": GLM})  # ZDR, in no default table
    assert decision.model[0] == GLM
    assert isinstance(result, Reservation) and result.model == GLM


def test_sentinel_preference_in_writer_family_rejected(tmp_path):
    store = make_store(tmp_path)
    seed_writer(store, KIMI)
    decision, _ = store.route_and_reserve(
        "security-reviewer", None, "verification",
        role_models={"sentinel": KIMI})
    assert R.family_of(decision.model[0]) != R.family_of(KIMI)


def test_queen_preference_in_lead_family_rejected(tmp_path):
    store = make_store(tmp_path)
    decision, _ = store.route_and_reserve(
        "second-opinion", None, "build", lead=f"{DEEPSEEK}:high",
        role_models={"queen": DEEPSEEK})
    assert R.family_of(decision.model[0]) != R.family_of(DEEPSEEK)


def test_queen_preference_distinct_from_lead_applied(tmp_path):
    store = make_store(tmp_path)
    decision, result = store.route_and_reserve(
        "second-opinion", None, "build", lead=f"{DEEPSEEK}:high",
        role_models={"queen": KIMI})
    assert decision.model[0] == KIMI
    assert isinstance(result, Reservation) and result.model == KIMI


# ------------------------------------------------------------ approval gate

def _gated_store(tmp_path):
    store = make_store(tmp_path)
    store.add_wave("build")
    store.add_task(1, {"id": "b1", "role": "builder", "title": "ship",
                       "requires_approval": True,
                       "approval_reasons": ["remote git push"]})
    return store


def test_preference_does_not_bypass_approval_gate(tmp_path):
    store = _gated_store(tmp_path)
    decision, result = store.route_and_reserve(
        "task", None, "build", task_id="b1",
        approval_text="git push origin main",
        role_models={"builder": GLM})
    assert isinstance(result, Denial) and result.reason == "approval_required"
    assert store.snapshot()["dispatches_used"] == 0  # nothing spent


def test_preference_applied_once_approval_granted(tmp_path):
    store = _gated_store(tmp_path)
    store.approve_task("b1")
    decision, result = store.route_and_reserve(
        "task", None, "build", task_id="b1",
        approval_text="git push origin main",
        role_models={"builder": GLM})
    assert isinstance(result, Reservation) and result.model == GLM
    assert decision.model[0] == GLM
