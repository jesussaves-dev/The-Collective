"""draft() against a fake host on a tiny real git repository. No model is started."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from devmode import DevError
from devmode import draft as D
from devmode import contract as C
from devmode import models as M


def _env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", LC_ALL="C")
    return env


def git(repo, *args):
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "user.name=t", "-c", "user.email=a@b.c", *args],
        cwd=repo, env=_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise AssertionError(f"git {args} failed: {result.stderr.decode()}")
    return result


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("bad\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    return repo, base


def _model(model_id, family, tier="economy"):
    return {"id": model_id, "family": family, "tier": tier,
            "capabilities": ["code", "tools", "review"], "contextTokens": 200000,
            "price": {"input": 1.0, "cachedInput": None, "output": 2.0},
            "billing": "metered", "trainsOnData": False,
            "source": "operator", "observed": "2027-01-01"}


def make_registry():
    models = [_model("fake/eco-a", "fam-a"), _model("fake/eco-b", "fam-b"),
              _model("fake/std-a", "fam-a", tier="standard")]
    roles = {role: {"capabilities": ["code", "tools"], "prefer": []}
             for role in ("implementer", "corrector", "reviewer", "coordinator")}
    # Built as a plain dict, not via load_registry: the registry loader accepts
    # the coordinator role only once the peer change lands; draft() only needs
    # the normalized shape select() already returns.
    return {"version": 1,
            "policy": {"disabledFamilies": ["claude"], "roles": roles},
            "models": models}


USAGE = {"input": 1000, "cachedInput": 200, "output": 300}


def valid_contract(**overrides):
    contract = {
        "version": 99, "id": "make-a-good", "title": "Make a good",
        "goal": "make src/a.py good",
        "repository": "/wrong/repository", "base": "0" * 40,
        "tasks": [{"id": "fix-a", "kind": "implement",
                   "goal": "Change src/a.py so it contains the word good.",
                   "owns": ["src/a.py"], "reads": [], "dependsOn": [], "nonGoals": [],
                   "acceptance": ["src/a.py contains good"],
                   "checks": ["check-a"], "risk": "low", "sensitive": []}],
        "checks": [{"id": "check-a", "timeoutSeconds": 60,
                    "argv": ["python3", "-c",
                             "import sys; sys.exit(0 if 'good' in open('src/a.py').read() else 1)"]}],
        "review": {"independence": "model", "maxCorrections": 2},
        "budget": {"maxTokens": 1, "maxUsd": None, "maxAttempts": 1},
    }
    contract.update(overrides)
    return contract


class FakeHost:
    sandbox_path = "/fake/borg-sandbox"

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []
        self.models = []
        self.ended = []
        self.preflight_calls = []

    def launch(self, model, workspace, prompt_path, *, mark, max_tokens, timeout, record):
        record({"mark": mark, "boot": "test-boot"})
        self.prompts.append(Path(prompt_path).read_text(encoding="utf-8"))
        self.models.append(model)
        answer = self.answers.pop(0)
        if answer.get("edit"):
            (Path(workspace) / "src" / "a.py").write_text("good (edited by the model)\n")
        record({"mark": mark, "boot": "test-boot", "pid": 4242})
        return {"failure": answer.get("failure"), "reason": answer.get("reason"),
                "text": answer.get("text", ""), "inspected": 1,
                "usage": answer.get("usage", dict(USAGE))}

    def end_orphan(self, identity):
        self.ended.append(identity)

    def preflight(self, argvs):
        self.preflight_calls.append([list(a) for a in argvs])
        for argv in argvs:
            if any("refused-marker" in part for part in argv):
                raise DevError("authorization",
                               "check refused-marker is not allowed: the host refuses it")

    def run_command(self, argv, cwd, timeout):
        result = subprocess.run(list(argv), cwd=str(cwd), timeout=timeout, env=_env(),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return result.returncode, result.stdout


@pytest.fixture()
def patched_models(monkeypatch):
    def fake_select(registry, role, task_class, *, needed_tokens, **kw):
        assert role == "coordinator"
        assert task_class == "routine"
        excluded = set(kw.get("exclude_models") or ())
        for entry in registry["models"]:
            if entry["id"] not in excluded:
                return {"model": entry, "refusal": None, "estimateUsd": None,
                        "needsGrant": False, "considered": []}
        return {"model": None, "refusal": "no-model", "estimateUsd": None,
                "needsGrant": False, "considered": []}

    def fake_escalate(registry, role, task_class, failure, current, **same):
        current_id = current["id"] if isinstance(current, dict) else current
        current_entry = next(m for m in registry["models"] if m["id"] == current_id)
        for entry in registry["models"]:
            if entry["id"] != current_id and entry["tier"] == current_entry["tier"]:
                return {"model": entry, "refusal": None, "estimateUsd": None,
                        "needsGrant": False, "considered": [],
                        "escalation": {"from": current_id, "to": entry["id"], "why": failure}}
        return {"model": None, "refusal": "no-model", "estimateUsd": None,
                "needsGrant": False, "considered": [],
                "escalation": {"from": current_id, "to": None, "why": failure}}

    monkeypatch.setattr(M, "select", fake_select)
    monkeypatch.setattr(M, "escalate", fake_escalate)


def call_draft(host, repo, tmp_path, **kw):
    kw.setdefault("goal", "make src/a.py good")
    kw.setdefault("repository", str(repo))
    kw.setdefault("base", "HEAD")
    kw.setdefault("out", tmp_path / "contract.json")
    return D.draft(host, make_registry(), **kw)


def test_valid_first_answer_with_prose_and_overrides(tmp_path, patched_models):
    repo, base = make_repo(tmp_path)
    text = ("Here is the contract you asked for.\n```json\n"
            + json.dumps(valid_contract()) + "\n```\nThat should do it.")
    host = FakeHost([{"text": text}])
    result = call_draft(host, repo, tmp_path,
                        budget={"maxTokens": 222222, "maxUsd": None, "maxAttempts": 5})
    contract = result["contract"]
    assert contract["version"] == 1
    assert contract["repository"] == str(repo)
    assert contract["base"] == base
    assert contract["budget"] == {"maxTokens": 222222, "maxUsd": None, "maxAttempts": 5}
    assert contract["review"] == {"independence": "family", "maxCorrections": 2}
    assert result["coordination"]["version"] == 1
    assert [r["model"] for r in result["coordination"]["rounds"]] == ["fake/eco-a"]
    assert result["coordination"]["rounds"][0]["usage"]["input"] == USAGE["input"]
    assert len(host.prompts) == 1
    assert len(host.prompts[0].split()) < 1500
    assert "/fake/borg-sandbox -c" in host.prompts[0]
    assert "make src/a.py good" in host.prompts[0]
    out = json.loads((tmp_path / "contract.json").read_text())
    assert out == contract
    usage_file = json.loads((tmp_path / "contract.json.usage.json").read_text())
    assert usage_file == result["coordination"]


def test_invalid_then_fixed_second_prompt_has_error(tmp_path, patched_models):
    repo, _base = make_repo(tmp_path)
    bad = valid_contract()
    bad["tasks"][0]["kind"] = "bogus-kind"
    host = FakeHost([{"text": json.dumps(bad)}, {"text": json.dumps(valid_contract())}])
    result = call_draft(host, repo, tmp_path)
    assert result["contract"]["tasks"][0]["kind"] == "implement"
    assert host.models == ["fake/eco-a", "fake/eco-a"]
    assert "contract: tasks[0].kind" in host.prompts[1]
    assert "bogus-kind" in host.prompts[1]
    assert len(host.prompts[1].split()) < 1500


def test_three_invalid_answers_keep_all_rounds_usage(tmp_path, patched_models):
    repo, _base = make_repo(tmp_path)
    bad = valid_contract()
    bad["tasks"][0]["kind"] = "bogus-kind"
    usages = [{"input": 100 * i, "cachedInput": 0, "output": 10 * i} for i in (1, 2, 3)]
    host = FakeHost([{"text": json.dumps(bad), "usage": u} for u in usages])
    with pytest.raises(DevError) as caught:
        call_draft(host, repo, tmp_path)
    rounds = caught.value.coordination["rounds"]
    assert [r["model"] for r in rounds] == ["fake/eco-a"] * 3
    assert [r["usage"]["input"] for r in rounds] == [100, 200, 300]
    assert caught.value.extra["coordination"] == caught.value.coordination
    assert len(host.models) == 3


def test_refused_check_argv_goes_back_as_error(tmp_path, patched_models):
    repo, _base = make_repo(tmp_path)
    refused = valid_contract()
    refused["checks"] = [{"id": "check-a", "timeoutSeconds": 60,
                          "argv": ["refused-marker", "--check"]}]
    host = FakeHost([{"text": json.dumps(refused)}, {"text": json.dumps(valid_contract())}])
    result = call_draft(host, repo, tmp_path)
    assert result["contract"]["checks"][0]["argv"][0] == "python3"
    assert "check refused-marker is not allowed" in host.prompts[1]


def test_a_contract_too_long_for_its_reviewer_goes_back_as_error(tmp_path, patched_models):
    repo, base = make_repo(tmp_path)
    long = valid_contract(base=base, repository=str(repo), budget={"maxTokens": 400000, "maxUsd": None, "maxAttempts": 8})
    long["version"] = 1
    accept = long["tasks"][0]["acceptance"]
    accept += [f"{n} " + "x" * 1900 for n in range(3)]
    spare = 8000 - len(C.brief(long, "fix-a", "implementer"))
    accept.append("y" * (spare - 100))
    C.brief(long, "fix-a", "implementer")  # fits; what the corrector and the reviewer are told does not
    host = FakeHost([{"text": json.dumps(long)}, {"text": json.dumps(valid_contract())}])
    assert len(call_draft(host, repo, tmp_path)["contract"]["tasks"][0]["acceptance"]) == 1
    assert "brief exceeds 8000 characters" in host.prompts[1] and "split the task" in host.prompts[1]


def test_quota_moves_to_another_model(tmp_path, patched_models):
    repo, _base = make_repo(tmp_path)
    host = FakeHost([
        {"failure": "quota", "reason": "rate limited", "text": ""},
        {"text": json.dumps(valid_contract())},
    ])
    result = call_draft(host, repo, tmp_path)
    assert host.models == ["fake/eco-a", "fake/eco-b"]
    assert [r["model"] for r in result["coordination"]["rounds"]] == ["fake/eco-a", "fake/eco-b"]
    assert result["contract"]["id"] == "make-a-good"


def test_checkout_edits_never_reach_repository(tmp_path, patched_models):
    repo, _base = make_repo(tmp_path)
    host = FakeHost([{"text": json.dumps(valid_contract()), "edit": True}])
    call_draft(host, repo, tmp_path)
    assert (repo / "src" / "a.py").read_text() == "bad\n"


def test_baseline_rows_for_failing_check_without_failing_draft(tmp_path, patched_models):
    repo, _base = make_repo(tmp_path)
    host = FakeHost([{"text": json.dumps(valid_contract())}])
    result = call_draft(host, repo, tmp_path)
    # The check proves the task, so on the unpatched base it fails; that is shown, not judged.
    assert len(result["baseline"]) == 1
    row = result["baseline"][0]
    assert row["id"] == "check-a"
    assert row["ok"] is False
    assert row["exit"] == 1
    # The host checkout was the base too: the model's answer did not change the repo.
    assert (repo / "src" / "a.py").read_text() == "bad\n"


def test_keyboard_interrupt_ends_orphan_worker(tmp_path, patched_models):
    repo, _base = make_repo(tmp_path)

    class InterruptingHost(FakeHost):
        def launch(self, model, workspace, prompt_path, *, mark, max_tokens, timeout, record):
            record({"mark": mark, "boot": "test-boot", "pid": 777})
            raise KeyboardInterrupt

    host = InterruptingHost([])
    with pytest.raises(KeyboardInterrupt):
        call_draft(host, repo, tmp_path)
    assert len(host.ended) == 1
    assert host.ended[0]["pid"] == 777
    assert host.ended[0]["mark"].startswith("dev-draft-")


def test_no_model_is_a_dev_error_with_empty_rounds(tmp_path, patched_models, monkeypatch):
    repo, _base = make_repo(tmp_path)

    def no_model(registry, role, task_class, *, needed_tokens, **kw):
        return {"model": None, "refusal": "no-model", "estimateUsd": None,
                "needsGrant": False, "considered": []}

    monkeypatch.setattr(M, "select", no_model)
    host = FakeHost([])
    with pytest.raises(DevError) as caught:
        call_draft(host, repo, tmp_path)
    assert caught.value.code == "no-model"
    assert caught.value.coordination == {"version": 1, "rounds": []}
    assert host.models == []


def test_rounds_are_priced_and_a_link_is_replaced(tmp_path, patched_models):
    repo, _base = make_repo(tmp_path)
    kept = tmp_path / "kept"
    kept.write_text("mine")
    (tmp_path / "contract.json").symlink_to(kept)
    host = FakeHost([{"text": json.dumps(valid_contract()),
                      "usage": {"input": 1000, "cachedInput": 0, "output": 500}}])
    result = call_draft(host, repo, tmp_path)
    assert result["coordination"]["rounds"][0]["usage"]["usd"] == pytest.approx(0.002)
    assert kept.read_text() == "mine"
    assert json.loads((tmp_path / "contract.json").read_text()) == result["contract"]
