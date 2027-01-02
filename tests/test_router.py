"""Ported baseline router vectors (tests/test_borg_router.mjs, 18 cases).

Adapted to the Python port in harness/router.py; expectations identical
to the node suite at tag borg-v1.0.0-qualified. G3.1/G3.2.
"""

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.router import (
    MODELS,
    RouterState,
    bare,
    check_approval_gate,
    clamp_concurrency,
    family_of,
    is_safe_go_model,
    is_training_model,
    is_zdr_go_model,
    quota_mode,
    resolve_role,
    route_drone,
    validate_wave,
)

HF = MODELS["HY4_FLASH"]
DF = MODELS["DEEPSEEK_FLASH"]
ME = MODELS["MUSE_EMBER"]
KF = MODELS["KIMI_FLASH"]
DP = MODELS["DEEPSEEK_PRO"]
SS = MODELS["SUBQ_SAVANT"]
CLAUDE = MODELS["CLAUDE_SONNET"]
CODEX = "openai/gpt-5-codex"
GEMINI = "google/gemini-2.5-pro"
TRAINING = ["opencode-go/beam-contributor", "opencode-go/iceman-contributor-free"]
ALL_GO_BARE = {bare(m) for m in MODELS.values() if m.startswith("opencode-go/")}


def state(**kw):
    base = dict(policy="go-first", dispatches_used=0, max_dispatches=12,
                failures=0, max_failures=4, cooling=set(), wrote=set())
    base.update(kw)
    return RouterState(**base)


def test_training_models_flagged():
    for m in TRAINING + [f"{t}:low" for t in TRAINING] + [f"{t}:high" for t in TRAINING] \
            + ["beam-contributor", "iceman-contributor-free:low"]:
        assert is_training_model(m), m
    for m in [ME, HF, CLAUDE, f"{ME}:high"]:
        assert not is_training_model(m), m


def test_safe_go_model_accepts_and_rejects():
    for m in [HF, f"{HF}:high", ME, f"{DF}:low"]:
        assert is_safe_go_model(m), m
    for m in TRAINING + [f"{TRAINING[0]}:low", CLAUDE, CODEX, GEMINI,
                         "anthropic/claude-opus-5-6", "openai/gpt-5",
                         "opencode-go/*", "hy4-flash", ""]:
        assert not is_safe_go_model(m), m


def test_route_never_outputs_training_model():
    configured_sets = [
        list(TRAINING),
        TRAINING + [CLAUDE, CODEX],
        [f"{TRAINING[0]}:low", f"{TRAINING[1]}:high", ME],
    ]
    for agent in ["scout", "sonic", "analyst", "task", "reviewer",
                  "security-reviewer", "second-opinion"]:
        for policy in ["go-first", "strict-go", "hybrid"]:
            for used in [0.1, 0.85, 0.99, None]:
                for escalate in [False, True]:
                    for configured in configured_sets:
                        d = route_drone(agent, configured,
                                        state(policy=policy, used=used,
                                              escalate=escalate))
                        assert not any(is_training_model(m) for m in d.model), \
                            (agent, policy, used, escalate, d.model)


def test_normal_quota_first_choices():
    cases = {"scout": f"{HF}:low", "analyst": f"{DF}:high",
             "task": f"{ME}:high", "reviewer": f"{KF}:high",
             "sonic": f"{ME}:low"}
    for agent, first in cases.items():
        d = route_drone(agent, [], state(used=0.1))
        assert d.model[0] == first, agent
        assert d.mode == "normal"


def test_sentinel_zdr_and_hybrid_premium():
    for policy in ["strict-go", "go-first"]:
        d = route_drone("security-reviewer", [], state(policy=policy, used=0.1))
        assert d.model and all(is_zdr_go_model(m) for m in d.model)
        assert d.model[0] == f"{KF}:high"
    d = route_drone("security-reviewer", [CLAUDE], state(policy="hybrid", used=0.1))
    assert d.model[0] == CLAUDE
    configured = [f"{ME}:high", CLAUDE]
    for policy in ["strict-go", "go-first", "hybrid"]:
        for used in [0.1, 0.85, 0.99, None]:
            for escalate in [False, True]:
                d = route_drone("security-reviewer", configured,
                                state(policy=policy, used=used, escalate=escalate))
                for m in d.model:
                    if m.startswith("opencode-go/"):
                        assert is_zdr_go_model(m), (policy, used, m)


def test_conserve_quota_first_choices():
    cases = {"scout": f"{HF}:low", "analyst": f"{DF}:high",
             "task": f"{HF}:high", "sonic": f"{HF}:low",
             "reviewer": f"{HF}:high", "security-reviewer": f"{DF}:high"}
    for agent, first in cases.items():
        d = route_drone(agent, [], state(used=0.85))
        assert d.mode == "conserve"
        assert d.model[0] == first, agent


def test_limit_quota_strict_never_leaks_non_go():
    for policy_kw in [dict(policy="strict-go"), dict(policy="hybrid", preset="opencode-go")]:
        for agent in ["scout", "task", "reviewer", "security-reviewer"]:
            d = route_drone(agent, [CLAUDE, CODEX], state(used=0.99, **policy_kw))
            assert all(is_safe_go_model(m) for m in d.model), (agent, d.model)
            assert not any(m.startswith(("anthropic/", "openai/", "google/"))
                           for m in d.model)
    for policy in ["go-first", "hybrid"]:
        d = route_drone("task", [CLAUDE], state(policy=policy, used=0.99))
        assert d.model == [CLAUDE] and d.blocked is None
    d = route_drone("security-reviewer", [CLAUDE], state(policy="hybrid", used=0.99))
    assert d.model[0] == CLAUDE
    d = route_drone("task", [], state(policy="go-first", used=0.99))
    assert d.model and all(is_safe_go_model(m) for m in d.model)


def test_strict_go_sweep_never_non_go():
    configured = [CLAUDE, CODEX, GEMINI, MODELS["CLAUDE_OPUS"]] + TRAINING
    variants = [
        state(policy="strict-go", used=u) for u in [0.1, 0.85, 0.99, None]
    ] + [
        state(policy="hybrid", preset="opencode-go", used=u) for u in [0.1, 0.99]
    ] + [
        state(policy="strict-go", cooling=set(ALL_GO_BARE)),
        state(policy="strict-go", escalate=True),
        state(policy="strict-go", used=0.99, escalate=True),
    ]
    for st in variants:
        for agent in ["scout", "sonic", "analyst", "task", "reviewer",
                      "security-reviewer", "second-opinion"]:
            d = route_drone(agent, configured, st)
            assert all(is_safe_go_model(m) for m in d.model), (agent, st, d.model)
            assert not any(is_training_model(m) for m in d.model)


def test_auditor_skips_writer_family():
    d = route_drone("reviewer", [], state(used=0.1, wrote={bare(f"{ME}:high")}))
    assert d.model[0] == f"{KF}:high"
    assert bare(d.model[0]) != bare(f"{ME}:high")
    d = route_drone("reviewer", [], state(used=0.1, wrote={bare(f"{KF}:high")}))
    assert d.model[0] == f"{DP}:high"
    assert d.model[-1] == f"{KF}:high" or bare(d.model[-1]) == bare(f"{KF}:high")


def test_queen_prefers_family_distinct_from_lead():
    d = route_drone("second-opinion", [], state(used=0.1, lead=f"{ME}:high"))
    assert family_of(d.model[0]) != "meta-muse"
    d = route_drone("second-opinion", [], state(used=0.1, lead=f"{DF}:high"))
    assert family_of(d.model[0]) != "deepseek"
    idx = [bare(m) for m in d.model]
    assert idx.index(bare(f"{HF}:high")) < idx.index(bare(f"{DP}:high"))


def test_sentinel_go_mode_zdr_only_across_states():
    for policy_kw in [dict(policy="strict-go"), dict(policy="go-first"),
                      dict(policy="hybrid", preset="opencode-go")]:
        for used in [0.1, 0.85, 0.99]:
            d = route_drone("security-reviewer", [ME],
                            state(used=used, **policy_kw))
            assert d.model and all(is_zdr_go_model(m) for m in d.model)
            assert all(bare(m) not in {bare(f"{ME}:high"), bare(f"{SS}:high")}
                       for m in d.model)


def test_dispatch_and_failure_budgets_block():
    d = route_drone("task", [], state(dispatches_used=12))
    assert d.model == [] and d.blocked
    d = route_drone("task", [], state(dispatches_used=99))
    assert d.model == [] and d.blocked
    d = route_drone("task", [], state(failures=4))
    assert d.model == [] and d.blocked
    d = route_drone("task", [], state(failures=7))
    assert d.model == [] and d.blocked
    d = route_drone("task", [], state(dispatches_used=11, failures=3))
    assert d.model and d.blocked is None


def _task(id_, role, files=None, heavy=False):
    return {"id": id_, "role": role, "title": id_, "files": files or [],
            "heavy": heavy, "status": "pending"}


def test_validate_wave_rejects_overlap():
    pairs = [
        [_task("a", "builder", ["src/x.ts"]), _task("b", "builder", ["src/x.ts"])],
        [_task("a", "builder", ["src"]), _task("b", "builder", ["src/x.ts"])],
        [_task("a", "builder", ["src/deep/x.ts"]), _task("b", "builder", ["src"])],
    ]
    for tasks in pairs:
        v = validate_wave(tasks)
        assert not v.ok and any("overlapping" in e for e in v.errors)


def test_validate_wave_allows_disjoint_and_readonly():
    tasks = [_task("a", "builder", ["src/a.ts"]), _task("b", "builder", ["src/ab.ts"])]
    assert validate_wave(tasks).ok
    tasks = [_task("g", "gatherer"), _task("r", "auditor", ["src/x.ts"]),
             _task("r2", "auditor", ["src/x.ts"])]
    assert validate_wave(tasks).ok


def test_validate_wave_cap_and_single_heavy():
    tasks = [_task("a", "gatherer"), _task("b", "gatherer"), _task("c", "gatherer")]
    assert not validate_wave(tasks, max_concurrency=2).ok
    tasks = [_task("a", "builder", heavy=True), _task("b", "builder", heavy=True)]
    v = validate_wave(tasks)
    assert not v.ok and any("heavy" in e for e in v.errors)


FLAGGED = [
    "git push origin main",
    "git merge feature-x",
    "rm -rf /tmp/x",
    "sudo make install",
    "dd if=/dev/zero of=/dev/sda bs=1M",
    "mkfs.ext4 /dev/sdb1",
    "gh pr merge 12",
    "npm publish",
    "git reset --hard HEAD~1",
    "rm -f -r build",
    "rm -r -f build",
    "git -C /tmp/repo push",
    "git -C /tmp/repo merge dev",
    "git -C /tmp/repo reset --hard",
    "git push -f origin main",
    "cat disk.img > /dev/nvme0n1",
]

BENIGN = ["ls -la", "cat README.md", "git status", "git diff",
          "npm test", "npm run build", "node --test tests/", "rg TODO src/"]


def test_approval_gate_flags_destructive():
    for text in FLAGGED:
        gate = check_approval_gate(text)
        assert gate.requires_approval and gate.reasons, text


def test_approval_gate_allows_benign():
    for text in BENIGN:
        gate = check_approval_gate(text)
        assert not gate.requires_approval and gate.reasons == [], text


def test_approval_gate_flags_git_push_dry_run():
    # G3.2 fixture: baseline has NO --dry-run exemption; preserved deliberately.
    gate = check_approval_gate("git push --dry-run origin main")
    assert gate.requires_approval and "remote git push" in gate.reasons


def test_clamp_concurrency_bounds():
    assert clamp_concurrency(None) == 3
    assert clamp_concurrency(math.nan) == 3
    assert clamp_concurrency(math.inf) == 3
    assert clamp_concurrency(0) == 1
    assert clamp_concurrency(-5) == 1
    assert clamp_concurrency(1) == 1
    assert clamp_concurrency(2) == 2
    assert clamp_concurrency(4) == 4
    assert clamp_concurrency(16) == 16
    assert clamp_concurrency(17) == 16
    assert clamp_concurrency(100) == 16
    assert clamp_concurrency(2.9) == 2


def test_quota_mode_thresholds():
    assert quota_mode(None) == "normal"
    assert quota_mode(0.79) == "normal"
    assert quota_mode(0.80) == "conserve"
    assert quota_mode(0.97) == "conserve"
    assert quota_mode(0.98) == "limit"
    assert resolve_role("unknown-agent") == "builder"
    assert resolve_role("security-reviewer") == "sentinel"
