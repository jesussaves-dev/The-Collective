"""CLI tests driving devmode.cli.main on real temporary git repositories."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from devmode import DevError
from devmode.cli import main
from devmode.workspace import digest as patch_digest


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
    for name in ("a", "b", "c"):
        (repo / "src" / f"{name}.py").write_text("bad\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    return repo, base


def model(model_id, family, tier="economy", price=(1.0, 2.0)):
    return {"id": model_id, "family": family, "tier": tier,
            "capabilities": ["code", "tools", "review"], "contextTokens": 200000,
            "price": {"input": price[0], "cachedInput": None, "output": price[1]},
            "billing": "metered", "trainsOnData": False,
            "source": "operator", "observed": "2027-01-01"}


def default_models():
    return [
        model("fake/eco-a", "fam-a", price=(1.0, 2.0)),
        model("fake/eco-b", "fam-b", price=(1.5, 3.0)),
        model("fake/std-a", "fam-a", tier="standard", price=(2.0, 4.0)),
        model("fake/std-b", "fam-b", tier="standard", price=(2.5, 5.0)),
        model("fake/prem-c", "fam-c", tier="premium", price=(5.0, 10.0)),
        model("fake/eco-x", "fam-x", price=(0.1, 0.2)),
    ]


class FakeHost:
    def __init__(self, tmp_path, models=None, disabled=("fam-x",)):
        self.store_dir = tmp_path / "swarm"
        self.registry_path = tmp_path / "dev-models.json"
        self.is_drone = False
        self.preflight_ok = True
        self.preflight_calls = []
        self.authorize_calls = []
        self.authorize_refuse = False
        if models is not None:
            self.write_registry(models, disabled)

    def write_registry(self, models, disabled=("fam-x",)):
        roles = {role: {"capabilities": caps, "prefer": []} for role, caps in (
            ("implementer", ["code", "tools"]), ("corrector", ["code", "tools"]),
            ("reviewer", ["review"]))}
        payload = {"version": 1,
                   "policy": {"disabledFamilies": list(disabled), "roles": roles},
                   "models": models}
        self.registry_path.write_text(json.dumps(payload), encoding="utf-8")

    def preflight(self, argvs):
        self.preflight_calls.append([list(a) for a in argvs])
        if not self.preflight_ok:
            raise DevError("sandbox", "no sandbox available for checks")

    def run_command(self, argv, cwd, timeout):
        result = subprocess.run(list(argv), cwd=str(cwd), timeout=timeout, env=_env(),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return result.returncode, result.stdout

    def authorize(self, decision, run_id, digest):
        self.authorize_calls.append((decision, run_id, digest))
        if self.authorize_refuse:
            raise RuntimeError("operator said no")
        return "operator-1"


@pytest.fixture()
def host(tmp_path):
    return FakeHost(tmp_path, default_models())


def check_for(name):
    code = f"import sys; sys.exit(0 if 'good' in open('src/{name}.py').read() else 1)"
    return {"id": f"check-{name}", "argv": ["python3", "-c", code], "timeoutSeconds": 60}


def task(task_id, name, depends=(), max_corrections=2):
    return {"id": task_id, "kind": "implement", "goal": f"make {name} good",
            "owns": [f"src/{name}.py"], "reads": [], "dependsOn": list(depends),
            "nonGoals": [], "acceptance": [f"src/{name}.py contains good"],
            "checks": [f"check-{name}"], "risk": "low", "sensitive": []}


def make_contract(repo, base, tasks, checks, *, cid="demo", title="Demo", max_corrections=2):
    return {"version": 1, "id": cid, "title": title, "goal": "demo goal",
            "repository": str(repo), "base": base, "tasks": tasks, "checks": checks,
            "review": {"independence": "family", "maxCorrections": max_corrections},
            "budget": {"maxTokens": 1000000, "maxUsd": None, "maxAttempts": 30}}


def three_contract(repo, base, **kw):
    tasks = [task("t1", "a"), task("t2", "b"), task("t3", "c", depends=("t1", "t2"))]
    return make_contract(repo, base, tasks, [check_for(n) for n in "abc"], **kw)


def single_contract(repo, base, **kw):
    return make_contract(repo, base, [task("t1", "a")], [check_for("a")], **kw)


def run_cli(capsys, host, *argv):
    rc = main(list(argv), host)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def run_json(capsys, host, *argv):
    rc, out, err = run_cli(capsys, host, *argv, "--json")
    return rc, (json.loads(out) if out.strip() else {}), err


def write_contract(tmp_path, contract, name="contract.json"):
    path = tmp_path / name
    path.write_text(json.dumps(contract), encoding="utf-8")
    return path


def create_run(capsys, tmp_path, host, contract):
    path = write_contract(tmp_path, contract)
    rc, data, err = run_json(capsys, host, "create", str(path))
    assert rc == 0, err
    return data["id"]


def status(capsys, host, run_id):
    rc, data, err = run_json(capsys, host, "status", run_id)
    assert rc == 0, err
    return data


def task_row(data, task_id):
    return next(row for row in data["tasks"] if row["task"] == task_id)


def start(capsys, host, run_id, task_id, *extra):
    rc, data, err = run_json(capsys, host, "start", run_id, task_id, *extra)
    assert rc == 0, err
    return data


def checkout(capsys, host, run_id, task_id, dest):
    rc, data, err = run_json(capsys, host, "checkout", run_id, task_id, str(dest))
    assert rc == 0, err
    return data


def submit(capsys, host, run_id, attempt_id, workspace, usage=None):
    argv = ["submit", run_id, attempt_id, "--workspace", str(workspace)]
    if usage is not None:
        argv += ["--usage", usage]
    rc, data, err = run_json(capsys, host, *argv)
    assert rc == 0, err
    return data


def check(capsys, host, run_id, task_id, expect=0):
    rc, data, err = run_json(capsys, host, "check", run_id, task_id)
    assert rc == expect, err or data
    return rc, data


def review_pass(capsys, host, tmp_path, run_id, task_id):
    data = start(capsys, host, run_id, task_id)
    assert data["role"] == "reviewer"
    current = status(capsys, host, run_id)["state"]
    digest = current["tasks"][task_id]["digest"]
    verdict = tmp_path / f"verdict-{task_id}.json"
    verdict.write_text(json.dumps({"verdict": "pass", "findings": []}), encoding="utf-8")
    rc, payload, err = run_json(
        capsys, host, "review", run_id, data["attempt"]["id"],
        "--digest", digest, "--verdict", str(verdict),
        "--usage", '{"input": 1000, "output": 500}')
    assert rc == 0, err
    return data, payload


def approve(capsys, host, tmp_path, run_id, task_id, name):
    data = start(capsys, host, run_id, task_id)
    ws = tmp_path / f"ws-{task_id}"
    checkout(capsys, host, run_id, task_id, ws)
    (ws / "src" / f"{name}.py").write_text("good\n")
    submit(capsys, host, run_id, data["attempt"]["id"], ws)
    check(capsys, host, run_id, task_id)
    review_pass(capsys, host, tmp_path, run_id, task_id)


def test_complete_run_through_accept_with_correction(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    contract = three_contract(repo, base)
    path = write_contract(tmp_path, contract)
    rc, plan, err = run_json(capsys, host, "plan", str(path))
    assert rc == 0, err
    assert [t["model"] for t in plan["tasks"]] == ["fake/eco-a"] * 3
    run_id = create_run(capsys, tmp_path, host, contract)

    # t1: a change that fails its check, then a correction, then review by fam-b.
    data = start(capsys, host, run_id, "t1")
    attempt1 = data["attempt"]["id"]
    assert data["attempt"]["model"] == "fake/eco-a"
    ws = tmp_path / "ws-t1"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("still bad\n")
    submitted = submit(capsys, host, run_id, attempt1, ws,
                       usage='{"input": 1000, "output": 500}')
    assert submitted["attempt"]["usage"]["usd"] == pytest.approx(0.002)  # priced from registry
    rc, _failed, _err = run_json(capsys, host, "check", run_id, "t1")
    assert rc == 1  # recorded, and the check failed
    current = status(capsys, host, run_id)
    assert task_row(current, "t1")["state"] == "correcting"
    assert task_row(current, "t1")["corrections"] == 1

    correction = start(capsys, host, run_id, "t1")
    assert correction["role"] == "corrector"
    ws2 = tmp_path / "ws-t1-fix"
    checkout(capsys, host, run_id, "t1", ws2)
    assert (ws2 / "src" / "a.py").read_text() == "still bad\n"  # own patch is present
    (ws2 / "src" / "a.py").write_text("good\n")
    submit(capsys, host, run_id, correction["attempt"]["id"], ws2)
    check(capsys, host, run_id, "t1")
    review, payload = review_pass(capsys, host, tmp_path, run_id, "t1")
    assert review["attempt"]["model"] == "fake/eco-b"  # different family from fam-a
    assert payload["attempt"]["usage"]["usd"] == pytest.approx(0.003)
    assert task_row(status(capsys, host, run_id), "t1")["state"] == "approved"

    approve(capsys, host, tmp_path, run_id, "t2", "b")

    # t3 depends on both: its checkout sees their patches.
    data3 = start(capsys, host, run_id, "t3")
    ws3 = tmp_path / "ws-t3"
    checkout(capsys, host, run_id, "t3", ws3)
    assert (ws3 / "src" / "a.py").read_text() == "good\n"
    assert (ws3 / "src" / "b.py").read_text() == "good\n"
    (ws3 / "src" / "c.py").write_text("good\n")
    submit(capsys, host, run_id, data3["attempt"]["id"], ws3)
    check(capsys, host, run_id, "t3")
    review_pass(capsys, host, tmp_path, run_id, "t3")

    rc, integrated, err = run_json(capsys, host, "integrate", run_id)
    assert rc == 0, err
    current = status(capsys, host, run_id)
    assert current["status"] == "awaiting-human"
    assert current["state"]["integration"]["digest"] == integrated["digest"]

    patch_path = tmp_path / "integrated.patch"
    rc, data, err = run_json(capsys, host, "patch", run_id, "--out", str(patch_path))
    assert rc == 0, err
    patch_bytes = patch_path.read_bytes()
    assert patch_digest(patch_bytes) == integrated["digest"]
    applied = tmp_path / "applied"
    shutil.copytree(repo, applied)
    result = subprocess.run(["git", "apply", str(patch_path)], cwd=applied, env=_env(),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert result.returncode == 0, result.stderr.decode()
    for name in "abc":
        assert (applied / "src" / f"{name}.py").read_text() == "good\n"
    rc, task_patch, err = run_json(
        capsys, host, "patch", run_id, "--task", "t1", "--out", str(tmp_path / "t1.patch"))
    assert rc == 0, err
    assert task_patch["digest"] == current["state"]["tasks"]["t1"]["patchDigest"]

    host.authorize_refuse = True
    rc, denied, _err = run_json(capsys, host, "decide", run_id, "accept")
    assert rc == 1 and denied["code"] == "authorize"
    assert status(capsys, host, run_id)["status"] == "awaiting-human"

    host.authorize_refuse = False
    rc, accepted, err = run_json(capsys, host, "decide", run_id, "accept")
    assert rc == 0, err
    assert "files changed" in err and integrated["digest"] in err and "check-a=pass" in err
    assert host.authorize_calls[-1] == ("accept", run_id, integrated["digest"])
    assert status(capsys, host, run_id)["status"] == "accepted"


def test_parallel_unordered_tasks_and_dependent(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, three_contract(repo, base))
    rc, nxt, err = run_json(capsys, host, "next", run_id)
    assert rc == 0, err
    assert {(s["action"], s["task"]) for s in nxt["steps"]} == {
        ("implement", "t1"), ("implement", "t2")}

    first = start(capsys, host, run_id, "t1")
    second = start(capsys, host, run_id, "t2")
    rc, denied3, _err = run_json(capsys, host, "start", run_id, "t3")
    assert rc == 1 and "cannot start" in denied3["reason"]

    ws1, ws2 = tmp_path / "ws1", tmp_path / "ws2"
    checkout(capsys, host, run_id, "t1", ws1)
    checkout(capsys, host, run_id, "t2", ws2)
    rc, denied_co, _err = run_json(capsys, host, "checkout", run_id, "t1", str(ws1))
    assert rc == 1 and "already exists" in denied_co["reason"]
    (ws1 / "src" / "a.py").write_text("good\n")
    (ws2 / "src" / "b.py").write_text("good\n")
    submit(capsys, host, run_id, second["attempt"]["id"], ws2)  # t2 finishes first
    submit(capsys, host, run_id, first["attempt"]["id"], ws1)
    for task_id in ("t2", "t1"):
        check(capsys, host, run_id, task_id)
        review_pass(capsys, host, tmp_path, run_id, task_id)

    rc, nxt, err = run_json(capsys, host, "next", run_id)
    assert rc == 0, err
    assert [(s["action"], s["task"]) for s in nxt["steps"]] == [("implement", "t3")]
    ws3 = tmp_path / "ws3"
    data3 = start(capsys, host, run_id, "t3")
    checkout(capsys, host, run_id, "t3", ws3)
    assert (ws3 / "src" / "a.py").read_text() == "good\n"
    assert (ws3 / "src" / "b.py").read_text() == "good\n"
    (ws3 / "src" / "c.py").write_text("good\n")
    submit(capsys, host, run_id, data3["attempt"]["id"], ws3)


def test_transport_failure_picks_another_same_tier_then_no_model(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))
    first = start(capsys, host, run_id, "t1")
    assert first["attempt"]["model"] == "fake/eco-a"
    rc, _d, err = run_json(capsys, host, "submit", run_id, first["attempt"]["id"],
                           "--failed", "transport", "--usage", '{"input": 10, "output": 5}')
    assert rc == 0, err
    second = start(capsys, host, run_id, "t1")
    assert second["attempt"]["model"] == "fake/eco-b"
    assert second["attempt"]["tier"] == "economy"
    assert "transport" in second["decision"]["escalation"]["why"]
    rc, _d, err = run_json(capsys, host, "submit", run_id, second["attempt"]["id"],
                           "--failed", "quota")
    assert rc == 0, err
    rc, denied, _err = run_json(capsys, host, "start", run_id, "t1")
    assert rc == 1 and denied["code"] == "no-model"
    assert {c["id"] for c in denied["considered"]} == {m["id"] for m in default_models()}


def test_second_correction_escalates_a_tier(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))
    first = start(capsys, host, run_id, "t1")
    ws = tmp_path / "ws"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("bad1\n")
    submit(capsys, host, run_id, first["attempt"]["id"], ws)
    check(capsys, host, run_id, "t1", expect=1)

    corr1 = start(capsys, host, run_id, "t1")
    assert corr1["attempt"]["tier"] == "economy"
    ws = tmp_path / "ws-fix1"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("bad2\n")
    submit(capsys, host, run_id, corr1["attempt"]["id"], ws)
    check(capsys, host, run_id, "t1", expect=1)

    corr2 = start(capsys, host, run_id, "t1")
    assert corr2["role"] == "corrector"
    assert corr2["attempt"]["tier"] == "standard"
    assert corr2["attempt"]["model"] == "fake/std-a"


def test_disabled_family_refused_then_premium_grant_allows(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/eco-x", "fam-x")], disabled=("fam-x",))
    run_id = create_run(capsys, tmp_path, gated, single_contract(repo, base))
    rc, denied, _err = run_json(capsys, gated, "start", run_id, "t1")
    assert rc == 1 and denied["code"] == "needs-premium-approval"
    assert denied["considered"][0]["id"] == "fake/eco-x"

    rc, denied_p, _err = run_json(capsys, gated, "decide", run_id, "premium")
    assert rc == 1 and "premium needs" in denied_p["reason"]
    rc, granted, err = run_json(capsys, gated, "decide", run_id, "premium",
                                "--families", "fam-x", "--max-tokens", "100000")
    assert rc == 0, err
    assert "fam-x" in err and "maxTokens=100000" in err
    assert gated.authorize_calls[-1][0] == "premium"
    data = start(capsys, gated, run_id, "t1")
    assert data["attempt"]["model"] == "fake/eco-x"


def test_a_grant_cannot_be_stretched_by_reserving_less(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/prem", "fam-c", tier="premium")])
    run_id = create_run(capsys, tmp_path, gated, single_contract(repo, base))
    rc, _out, err = run_json(capsys, gated, "decide", run_id, "premium", "--families", "fam-c",
                             "--max-tokens", "100000")
    assert rc == 0, err
    rc, denied, _err = run_json(capsys, gated, "start", run_id, "t1", "--reserve", "1")
    assert rc == 1 and denied["code"] == "budget" and "at least 60000" in denied["reason"]
    assert start(capsys, gated, run_id, "t1")["attempt"]["reservedTokens"] == 60_000


def test_the_person_sees_what_a_grant_buys_before_confirming(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/eco", "fam-e"), model("fake/prem-a", "fam-c", tier="premium"),
                                model("fake/prem-b", "fam-d", tier="premium")])
    run_id = create_run(capsys, tmp_path, gated, single_contract(repo, base))

    def shown(families, tokens):
        rc, _out, err = run_json(capsys, gated, "decide", run_id, "premium", "--families", families,
                                 "--max-tokens", tokens)
        assert rc == 0, err
        return err
    out = shown("fam-c", "60000")  # the cheap model still works; the grant is for the review
    assert "t1: work=fake/eco review=fake/prem-a" in out and "WARNING" not in out
    gated.write_registry([model("fake/prem-a", "fam-c", tier="premium"),
                          model("fake/prem-b", "fam-d", tier="premium")])
    assert "pays for no configured model" in shown("fam-e", "60000")
    assert "could review independently" in shown("fam-c", "200000")
    assert "reserve 120000 tokens, more than the 100000" in shown("fam-c,fam-d", "100000")
    assert "WARNING" not in shown("fam-c,fam-d", "120000")
    attempt = start(capsys, gated, run_id, "t1")["attempt"]
    assert "WARNING" not in shown("fam-c,fam-d", "120000")  # only the review is still to pay
    rc, _out, err = run_json(capsys, gated, "submit", run_id, attempt["id"], "--failed", "quality")
    assert rc == 0, err
    # a new grant is charged what the first attempt took
    assert "reserve 120000 tokens, more than the 60000" in shown("fam-c,fam-d", "120000")


def test_the_grant_preview_names_no_reviewer_who_already_worked_on_the_task(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/eco", "fam-e"), model("fake/prem", "fam-c", tier="premium")])
    run_id = create_run(capsys, tmp_path, gated, single_contract(repo, base))
    attempt = start(capsys, gated, run_id, "t1")["attempt"]
    assert attempt["model"] == "fake/eco"
    rc, _out, err = run_json(capsys, gated, "submit", run_id, attempt["id"], "--failed", "quality")
    assert rc == 0, err
    gated.write_registry([{**model("fake/eco", "fam-e"), "capabilities": ["review"]},
                          model("fake/prem", "fam-c", tier="premium")])  # it may still review elsewhere
    rc, _out, err = run_json(capsys, gated, "decide", run_id, "premium", "--families", "fam-c",
                             "--max-tokens", "200000")
    assert rc == 0, err
    assert "work=fake/prem review=none" in err and "could review independently" in err


def test_the_grant_preview_of_a_blocked_task_shows_who_starts_after_resume(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/eco", "fam-e"), model("fake/prem", "fam-c", tier="premium")])
    run_id = create_run(capsys, tmp_path, gated, single_contract(repo, base, max_corrections=1))
    for n in range(2):
        attempt = start(capsys, gated, run_id, "t1")["attempt"]
        ws = tmp_path / f"ws{n}"
        checkout(capsys, gated, run_id, "t1", ws)
        (ws / "src" / "a.py").write_text(f"bad{n}\n")
        submit(capsys, gated, run_id, attempt["id"], ws)
        check(capsys, gated, run_id, "t1", expect=1)
    assert status(capsys, gated, run_id)["state"]["tasks"]["t1"]["status"] == "blocked"
    rc, _out, err = run_json(capsys, gated, "decide", run_id, "premium", "--families", "fam-c",
                             "--max-tokens", "200000")
    assert rc == 0, err
    rc, _out, resumed = run_json(capsys, gated, "decide", run_id, "resume")
    assert rc == 0, resumed
    assert start(capsys, gated, run_id, "t1")["attempt"]["model"] == "fake/prem"
    assert "work=fake/prem" in err


def test_the_grant_preview_counts_the_cost_of_the_work_before_the_review(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/prem-a", "fam-c", tier="premium"),
                                model("fake/prem-b", "fam-d", tier="premium")])
    contract = single_contract(repo, base)
    contract["budget"]["maxUsd"] = 0.12  # pays for one attempt of 60,000 tokens, not for two
    run_id = create_run(capsys, tmp_path, gated, contract)
    rc, _out, err = run_json(capsys, gated, "decide", run_id, "premium", "--families", "fam-c,fam-d",
                             "--max-tokens", "200000")
    assert rc == 0, err
    assert "work=fake/prem-a review=none" in err and "WARNING" in err


def test_open_tasks_share_one_grant_in_the_preview(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/prem-a", "fam-c", tier="premium"),
                                model("fake/prem-b", "fam-d", tier="premium")])
    run_id = create_run(capsys, tmp_path, gated, three_contract(repo, base))
    rc, _out, err = run_json(capsys, gated, "decide", run_id, "premium", "--families", "fam-c,fam-d",
                             "--max-tokens", "120000")
    assert rc == 0, err
    assert "t1: WARNING" not in err
    assert "t2: WARNING" in err and "t3: WARNING" in err


def test_a_running_review_is_not_charged_twice_in_the_preview(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/eco", "fam-e"), model("fake/prem", "fam-c", tier="premium")])
    run_id = create_run(capsys, tmp_path, gated, three_contract(repo, base))
    attempt = start(capsys, gated, run_id, "t1")["attempt"]
    ws = tmp_path / "ws"
    checkout(capsys, gated, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("good\n")
    submit(capsys, gated, run_id, attempt["id"], ws)
    check(capsys, gated, run_id, "t1")

    def grant():
        rc, _out, err = run_json(capsys, gated, "decide", run_id, "premium", "--families", "fam-c",
                                 "--max-tokens", "120000")
        assert rc == 0, err
        return err
    grant()
    assert start(capsys, gated, run_id, "t1")["attempt"]["model"] == "fake/prem"
    err = grant()
    assert "t1: review=fake/prem is running" in err
    assert "t2: WARNING" not in err and "t3: WARNING" in err


def test_a_grant_is_still_possible_after_the_last_model_left_the_registry(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/eco", "fam-e"), model("fake/prem", "fam-c", tier="premium")])
    run_id = create_run(capsys, tmp_path, gated, single_contract(repo, base))
    attempt = start(capsys, gated, run_id, "t1")["attempt"]
    rc, _out, err = run_json(capsys, gated, "submit", run_id, attempt["id"], "--failed", "transport")
    assert rc == 0, err
    gated.write_registry([model("fake/prem", "fam-c", tier="premium"), model("fake/std", "fam-f", tier="standard")])
    rc, _out, err = run_json(capsys, gated, "decide", run_id, "premium", "--families", "fam-c",
                             "--max-tokens", "200000")
    assert rc == 0, err


def test_a_low_forecast_does_not_refuse_a_start_under_a_grant(capsys, tmp_path, monkeypatch):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/prem", "fam-c", tier="premium")])
    run_id = create_run(capsys, tmp_path, gated, single_contract(repo, base))
    rc, _out, err = run_json(capsys, gated, "decide", run_id, "premium", "--families", "fam-c",
                             "--max-tokens", "100000")
    assert rc == 0, err
    monkeypatch.setattr("devmode.usage.forecast", lambda attempts, roles: {"tokens": 20_000})
    assert start(capsys, gated, run_id, "t1")["attempt"]["reservedTokens"] == 60_000


def test_drone_refuses_writing_commands(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    contract = single_contract(repo, base)
    run_id = create_run(capsys, tmp_path, host, contract)
    started = start(capsys, host, run_id, "t1")

    drone = FakeHost(tmp_path, default_models())
    drone.is_drone = True
    path = write_contract(tmp_path, contract, "again.json")
    verdict = tmp_path / "v.json"
    verdict.write_text('{"verdict": "pass", "findings": []}')
    commands = [
        ["create", str(path)],
        ["start", run_id, "t1"],
        ["checkout", run_id, "t1", str(tmp_path / "drone-ws")],
        ["submit", run_id, started["attempt"]["id"], "--failed", "quality"],
        ["check", run_id, "t1"],
        ["review", run_id, started["attempt"]["id"], "--verdict", str(verdict)],
        ["integrate", run_id],
        ["decide", run_id, "reject"],
    ]
    for argv in commands:
        rc, _out, err = run_cli(capsys, drone, *argv)
        assert rc == 1, argv
        assert "drone" in err, argv
    assert drone.authorize_calls == []
    assert not (tmp_path / "drone-ws").exists()
    current = status(capsys, host, run_id)
    assert len(current["state"]["attempts"]) == 1
    assert current["state"]["attempts"][0]["status"] == "open"


def test_edit_outside_owned_and_empty_change_leave_attempt_open(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))
    started = start(capsys, host, run_id, "t1")
    attempt_id = started["attempt"]["id"]
    ws = tmp_path / "ws"
    checkout(capsys, host, run_id, "t1", ws)

    rc, empty_denied, _err = run_json(capsys, host, "submit", run_id, attempt_id,
                                      "--workspace", str(ws))
    assert rc == 1 and "no files" in empty_denied["reason"]

    (ws / "src" / "a.py").write_text("good\n")
    (ws / "src" / "b.py").write_text("evil\n")
    rc, denied, _err = run_json(capsys, host, "submit", run_id, attempt_id,
                                "--workspace", str(ws))
    assert rc == 1 and denied["code"] == "ownership"
    assert status(capsys, host, run_id)["state"]["attempts"][0]["status"] == "open"

    (ws / "src" / "b.py").write_text("bad\n")
    submit(capsys, host, run_id, attempt_id, ws)
    assert status(capsys, host, run_id)["state"]["attempts"][0]["status"] == "submitted"


def test_stale_review_digest_refused(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))
    approve_data = start(capsys, host, run_id, "t1")
    ws = tmp_path / "ws"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("good\n")
    submit(capsys, host, run_id, approve_data["attempt"]["id"], ws)
    check(capsys, host, run_id, "t1")
    review = start(capsys, host, run_id, "t1")
    verdict = tmp_path / "v.json"
    verdict.write_text(json.dumps({"verdict": "pass", "findings": []}))
    rc, denied, _err = run_json(capsys, host, "review", run_id, review["attempt"]["id"],
                                "--digest", "0" * 64, "--verdict", str(verdict))
    assert rc == 1 and denied["code"] == "stale"
    current = status(capsys, host, run_id)["state"]
    assert current["attempts"][-1]["status"] == "open"
    digest = current["tasks"]["t1"]["digest"]
    rc, _d, err = run_json(capsys, host, "review", run_id, review["attempt"]["id"],
                           "--digest", digest, "--verdict", str(verdict))
    assert rc == 0, err
    assert status(capsys, host, run_id)["state"]["tasks"]["t1"]["status"] == "approved"


def test_control_characters_not_printed(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    evil_title = "Demo‮Title‏"
    contract = single_contract(repo, base, title=evil_title)
    run_id = create_run(capsys, tmp_path, host, contract)
    started = start(capsys, host, run_id, "t1")
    ws = tmp_path / "ws"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("good\n")
    submit(capsys, host, run_id, started["attempt"]["id"], ws)
    check(capsys, host, run_id, "t1")
    review = start(capsys, host, run_id, "t1")
    current = status(capsys, host, run_id)["state"]
    verdict = tmp_path / "v.json"
    verdict.write_text(json.dumps(
        {"verdict": "fail", "findings": ["bad\x1b[31m‮RED"]}), encoding="utf-8")
    rc, _d, err = run_json(capsys, host, "review", run_id, review["attempt"]["id"],
                           "--digest", current["tasks"]["t1"]["digest"],
                           "--verdict", str(verdict))
    assert rc == 0, err
    start(capsys, host, run_id, "t1")  # corrector, so the brief carries the finding

    rc, out, err = run_cli(capsys, host, "brief", run_id, "t1")
    assert rc == 0, err
    assert "\x1b" not in out and "‮" not in out
    rc, out, err = run_cli(capsys, host, "status", run_id)
    assert rc == 0, err
    for ch in ("\x1b", "‮", "‏"):
        assert ch not in out


def test_missing_registry_bad_json_and_no_traceback(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    bare = FakeHost(tmp_path, models=None)
    contract = single_contract(repo, base)
    path = write_contract(tmp_path, contract)
    rc, out, err = run_cli(capsys, bare, "plan", str(path))
    assert rc == 0, err
    assert "no model configured" in out

    rc, out, err = run_cli(capsys, bare, "models")
    assert rc == 1 and "create it as JSON" in err and "dev-models.json" in err

    run_id = create_run(capsys, tmp_path, bare, contract)
    rc, out, err = run_cli(capsys, bare, "start", run_id, "t1")
    assert rc == 1 and "create it as JSON" in err

    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    rc, denied, err = run_json(capsys, bare, "plan", str(bad))
    assert rc == 1 and denied["ok"] is False
    rc, out, err = run_cli(capsys, bare, "plan", str(bad))
    assert rc == 1 and "Traceback" not in err and "Traceback" not in out


def test_preflight_blocks_create_check_and_integrate(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    contract = single_contract(repo, base)
    path = write_contract(tmp_path, contract)
    host.preflight_ok = False
    rc, _d, err = run_json(capsys, host, "create", str(path))
    assert rc == 1 and "sandbox" in _d["reason"]
    rc, data, err = run_json(capsys, host, "status")
    assert rc == 0, err and data["runs"] == []

    host.preflight_ok = True
    run_id = create_run(capsys, tmp_path, host, contract)
    assert host.preflight_calls[-1] == [check_for("a")["argv"]]
    started = start(capsys, host, run_id, "t1")
    ws = tmp_path / "ws"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("good\n")
    submit(capsys, host, run_id, started["attempt"]["id"], ws)

    host.preflight_ok = False
    rc, _d, err = run_json(capsys, host, "check", run_id, "t1")
    assert rc == 1 and "sandbox" in _d["reason"]
    current = status(capsys, host, run_id)["state"]
    assert current["tasks"]["t1"]["status"] == "submitted"
    assert current["tasks"]["t1"]["corrections"] == 0
    assert current["tasks"]["t1"]["checks"] is None

    host.preflight_ok = True
    check(capsys, host, run_id, "t1")
    review_pass(capsys, host, tmp_path, run_id, "t1")

    host.preflight_ok = False
    rc, _d, err = run_json(capsys, host, "integrate", run_id)
    assert rc == 1 and "sandbox" in _d["reason"]
    current = status(capsys, host, run_id)["state"]
    assert current["status"] == "active" and current["integration"] is None

    host.preflight_ok = True
    rc, _d, err = run_json(capsys, host, "integrate", run_id)
    assert rc == 0, err


def test_unknown_model_bad_usage_and_workflow(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))
    rc, denied, _err = run_json(capsys, host, "start", run_id, "t1", "--model", "fake/nope")
    assert rc == 1 and denied["code"] == "model"

    started = start(capsys, host, run_id, "t1", "--model", "fake/eco-b")
    assert started["attempt"]["model"] == "fake/eco-b"
    ws = tmp_path / "ws"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("good\n")
    rc, _d, err = run_json(capsys, host, "submit", run_id, started["attempt"]["id"],
                           "--workspace", str(ws), "--usage", "{bad")
    assert rc == 1 and "Traceback" not in err
    assert status(capsys, host, run_id)["state"]["attempts"][0]["status"] == "open"

    rc, plan, err = run_json(
        capsys, host, "plan", "--workflow", "docs",
        "--param", "title=Guide", "--param", "goal=explain a",
        "--param", f"repository={repo}", "--param", f"base={base}",
        "--param", "owns=docs/guide.md", "--param", "reads=src/a.py",
        "--param", "checkArgv=python3 -c pass")
    assert rc == 0, err
    assert plan["tasks"][0]["model"] == "fake/eco-a"


def test_usage_and_models_outputs(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))
    approve(capsys, host, tmp_path, run_id, "t1", "a")

    rc, usage, err = run_json(capsys, host, "usage")
    assert rc == 0, err
    assert usage["effectiveness"]["savings"] is None
    assert usage["effectiveness"]["runs"] == 1
    rc, out, err = run_cli(capsys, host, "usage")
    assert rc == 0, err
    assert "none claimed" in out and "savedUsd" not in out

    rc, one, err = run_json(capsys, host, "usage", run_id)
    assert rc == 0, err
    assert one["totals"]["byModel"]["fake/eco-a"]["attempts"] >= 1
    assert one["totals"]["byRole"]["reviewer"]["attempts"] == 1

    rc, models, err = run_json(capsys, host, "models")
    assert rc == 0, err
    assert {m["id"] for m in models["models"]} == {m["id"] for m in default_models()}
    rc, workflows, err = run_json(capsys, host, "workflows")
    assert rc == 0, err
    assert workflows["workflows"] == ["bugfix", "docs", "feature"]


def test_aggregate_usage_includes_coordination_spend(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    coord_path = tmp_path / "coordination.json"
    coord_path.write_text(json.dumps({"version": 1, "rounds": [{
        "model": "fake/coord-only",
        "usage": {"input": 1000, "cachedInput": 200, "output": 500, "usd": 0.5}}]}),
        encoding="utf-8")
    contract_path = write_contract(tmp_path, single_contract(repo, base))
    rc, data, err = run_json(capsys, host, "create", str(contract_path),
                             "--coordination", str(coord_path))
    assert rc == 0, err
    run_id = data["id"]

    rc, one, err = run_json(capsys, host, "usage", run_id)
    assert rc == 0, err
    assert one["totals"]["tokens"] == 1300
    assert one["totals"]["cachedTokens"] == 200
    assert one["totals"]["usd"] == 0.5

    rc, usage, err = run_json(capsys, host, "usage")
    assert rc == 0, err
    assert usage["effectiveness"]["tokens"] == 1300
    assert usage["effectiveness"]["cachedTokens"] == 200
    assert usage["effectiveness"]["usd"] == 0.5
    assert usage["totals"]["tokens"] == one["totals"]["tokens"] == 1300
    assert usage["totals"]["cachedTokens"] == one["totals"]["cachedTokens"] == 200
    assert usage["totals"]["usd"] == one["totals"]["usd"] == 0.5
    assert usage["totals"]["byRole"]["coordinator"]["attempts"] == 0
    assert usage["totals"]["byModel"]["fake/coord-only"]["attempts"] == 0
    assert usage["effectiveness"]["tasks"] == 1
    assert usage["effectiveness"]["corrections"] == 0


def test_default_reserve_status_label_and_cached_usage(capsys, tmp_path, host):
    from devmode.cli import DEFAULT_RESERVE_TOKENS
    assert DEFAULT_RESERVE_TOKENS == 60_000
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))
    data = start(capsys, host, run_id, "t1", "--reserve", "300000")
    assert data["attempt"]["model"] == "fake/eco-a"  # contextTokens 200000 < reserve
    assert data["neededTokens"] == 300_000
    ws = tmp_path / "ws"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("good\n")
    submit(capsys, host, run_id, data["attempt"]["id"], ws,
           usage='{"input": 1000, "cachedInput": 400, "output": 500}')
    rc, out, err = run_cli(capsys, host, "status", run_id)
    assert rc == 0, err
    assert "tokens committed:" in out and "tokens used" not in out
    rc, out, err = run_cli(capsys, host, "usage", run_id)
    assert rc == 0, err
    assert "cached tokens: 400" in out
    rc, one, err = run_json(capsys, host, "usage", run_id)
    assert rc == 0, err
    assert one["totals"]["cachedTokens"] == 400


def test_refused_start_human_output_prints_excluded_once(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/eco-x", "fam-x")], disabled=("fam-x",))
    run_id = create_run(capsys, tmp_path, gated, single_contract(repo, base))
    rc, _out, err = run_cli(capsys, gated, "start", run_id, "t1")
    assert rc == 1
    assert "excluded: excluded" not in err
    assert err.count("excluded: disabled family") == 1


def test_investigate_submits_without_patch(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    investigate = {"id": "look", "kind": "investigate", "goal": "look at a",
                   "owns": [], "reads": ["src/a.py"], "dependsOn": [], "nonGoals": [],
                   "acceptance": ["report is accurate"], "checks": [], "risk": "low",
                   "sensitive": []}
    contract = make_contract(repo, base, [investigate], [check_for("a")])
    run_id = create_run(capsys, tmp_path, host, contract)
    started = start(capsys, host, run_id, "look")
    ws = tmp_path / "ws-look"
    checkout(capsys, host, run_id, "look", ws)
    submitted = submit(capsys, host, run_id, started["attempt"]["id"], ws)
    assert submitted["patchDigest"] is None
    review = start(capsys, host, run_id, "look")
    assert review["role"] == "reviewer"
    verdict = tmp_path / "v.json"
    verdict.write_text(json.dumps({"verdict": "pass", "findings": []}))
    rc, _d, err = run_json(capsys, host, "review", run_id, review["attempt"]["id"],
                           "--verdict", str(verdict))
    assert rc == 0, err
    assert status(capsys, host, run_id)["state"]["tasks"]["look"]["status"] == "approved"
    rc, denied, _err = run_json(capsys, host, "patch", run_id, "--task", "look")
    assert rc == 1 and "no patch" in denied["reason"]


def test_json_flag_before_command_and_usage_exit_codes(capsys, host):
    rc, out, _err = run_cli(capsys, host, "--json", "workflows")
    assert rc == 0 and json.loads(out)["workflows"]
    assert main([], host) == 2
    capsys.readouterr()
    assert main(["nope"], host) == 2
    capsys.readouterr()
    assert main(["status", "--bogus"], host) == 2
    capsys.readouterr()


def test_remaining_usd_uses_estimate_when_report_unknown(capsys, host):
    from devmode.cli import _remaining_usd

    def state(cap, attempts):
        return {"contract": {"budget": {"maxUsd": cap}}, "attempts": attempts}

    attempt = {"usage": {"usd": None}, "estimateUsd": 0.25}
    assert _remaining_usd(state(1.0, [attempt])) == pytest.approx(0.75)
    assert _remaining_usd(state(1.0, [{"usage": {"usd": None}, "estimateUsd": None}])) is None
    assert _remaining_usd(state(None, [attempt])) is None
    assert _remaining_usd(state(0.1, [attempt])) == 0.0


def test_unpriced_model_not_picked_under_usd_cap_after_unknown_report(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    contract = single_contract(repo, base)
    contract["budget"]["maxUsd"] = 1.0
    run_id = create_run(capsys, tmp_path, host, contract)
    first = start(capsys, host, run_id, "t1")
    rc, _d, err = run_json(capsys, host, "submit", run_id, first["attempt"]["id"],
                           "--failed", "quality")
    assert rc == 0, err  # unknown usd reported; the estimate is the committed cost
    host.write_registry([model("fake/eco-u", "fam-u", price=(None, None))], disabled=())
    rc, denied, _err = run_json(capsys, host, "start", run_id, "t1")
    assert rc == 1 and denied["code"] == "no-model"
    assert any("unknown price" in c["reason"] for c in denied["considered"])


def test_premium_families_are_lowercased(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    gated = FakeHost(tmp_path, [model("fake/eco-x", "fam-x")], disabled=("fam-x",))
    run_id = create_run(capsys, tmp_path, gated, single_contract(repo, base))
    rc, granted, err = run_json(capsys, gated, "decide", run_id, "premium",
                                "--families", "FAM-X", "--max-tokens", "100000")
    assert rc == 0, err
    assert "families=fam-x" in err
    assert status(capsys, gated, run_id)["state"]["grant"]["families"] == ["fam-x"]
    data = start(capsys, gated, run_id, "t1")
    assert data["attempt"]["model"] == "fake/eco-x"


def test_subscription_usage_with_no_tokens_is_priced_zero():
    from devmode.cli import _parse_usage
    from devmode.models import load_registry

    sub = model("fake/sub", "fam-s")
    sub["billing"] = "subscription"
    sub["price"] = {"input": None, "cachedInput": None, "output": None}
    registry = load_registry({"version": 1, "policy": {"disabledFamilies": [], "roles": {}},
                               "models": [sub]})
    priced = _parse_usage("{}", registry, "fake/sub")
    assert priced["usd"] == 0.0 and priced["basis"] == "subscription"
    unpriced = model("fake/met", "fam-m")
    unpriced["price"] = {"input": None, "cachedInput": None, "output": None}
    registry2 = load_registry({"version": 1, "policy": {"disabledFamilies": [], "roles": {}},
                                "models": [unpriced]})
    metered = _parse_usage("{}", registry2, "fake/met")
    assert metered["usd"] is None and metered["basis"] == "unknown"


def test_review_without_digest_refused_when_task_has_patch(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))
    data = start(capsys, host, run_id, "t1")
    ws = tmp_path / "ws"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("good\n")
    submit(capsys, host, run_id, data["attempt"]["id"], ws)
    check(capsys, host, run_id, "t1")
    review = start(capsys, host, run_id, "t1")
    verdict = tmp_path / "v.json"
    verdict.write_text(json.dumps({"verdict": "pass", "findings": []}))
    rc, denied, _err = run_json(capsys, host, "review", run_id, review["attempt"]["id"],
                                "--verdict", str(verdict))
    assert rc == 1 and "--digest" in denied["reason"]
    assert status(capsys, host, run_id)["state"]["attempts"][-1]["status"] == "open"


def test_reviewer_outcomes_credited_pass_or_fail_not_as_patch_acceptance(capsys, tmp_path, host):
    from devmode.cli import _outcomes, _store

    repo, base = make_repo(tmp_path)
    run1 = create_run(capsys, tmp_path, host, single_contract(repo, base))
    approve(capsys, host, tmp_path, run1, "t1", "a")  # reviewer pass
    run2 = create_run(capsys, tmp_path, host, single_contract(repo, base))
    data = start(capsys, host, run2, "t1")
    ws = tmp_path / "ws2"
    checkout(capsys, host, run2, "t1", ws)
    (ws / "src" / "a.py").write_text("good\n")
    submit(capsys, host, run2, data["attempt"]["id"], ws)
    check(capsys, host, run2, "t1")
    review = start(capsys, host, run2, "t1")
    digest = status(capsys, host, run2)["state"]["tasks"]["t1"]["digest"]
    verdict = tmp_path / "vfail.json"
    verdict.write_text(json.dumps({"verdict": "fail", "findings": ["nope"]}))
    rc, _d, err = run_json(capsys, host, "review", run2, review["attempt"]["id"],
                           "--digest", digest, "--verdict", str(verdict))
    assert rc == 0, err
    reviewer = _outcomes(_store(host), "reviewer")
    assert reviewer["fake/eco-b"] == {"attempts": 2, "accepted": 2}
    implementer = _outcomes(_store(host), "implementer")
    # run2's implementer patch was never accepted (review failed), run1's was
    assert implementer["fake/eco-a"]["attempts"] == 2
    assert implementer["fake/eco-a"]["accepted"] == 1
    # The correction replaces the task's review; the fault-finding verdict still counts.
    data = start(capsys, host, run2, "t1")
    assert data["attempt"]["role"] == "corrector"
    ws = tmp_path / "ws2b"
    checkout(capsys, host, run2, "t1", ws)
    (ws / "src" / "a.py").write_text("good\nbetter\n")
    submit(capsys, host, run2, data["attempt"]["id"], ws)
    assert status(capsys, host, run2)["state"]["tasks"]["t1"]["review"] is None
    assert _outcomes(_store(host), "reviewer")["fake/eco-b"] == {"attempts": 2, "accepted": 2}


def test_accept_summary_marks_binary_files(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    contract = single_contract(repo, base)
    contract["checks"] = [{"id": "check-a", "argv": ["python3", "-c", "pass"],
                           "timeoutSeconds": 60}]
    run_id = create_run(capsys, tmp_path, host, contract)
    data = start(capsys, host, run_id, "t1")
    ws = tmp_path / "ws-bin"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_bytes(b"good\x00\xff\n")
    submit(capsys, host, run_id, data["attempt"]["id"], ws)
    check(capsys, host, run_id, "t1")
    review_pass(capsys, host, tmp_path, run_id, "t1")
    rc, integrated, err = run_json(capsys, host, "integrate", run_id)
    assert rc == 0, err
    assert integrated["files"] == ["src/a.py"]
    assert integrated["binary"] == ["src/a.py"]
    rc, accepted, err = run_json(capsys, host, "decide", run_id, "accept")
    assert rc == 0, err
    assert "src/a.py" in err and "binary" in err


def test_patch_out_refused_in_drone(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))
    approve(capsys, host, tmp_path, run_id, "t1", "a")
    rc, _d, err = run_json(capsys, host, "integrate", run_id)
    assert rc == 0, err
    drone = FakeHost(tmp_path, default_models())
    drone.is_drone = True
    out = tmp_path / "drone.patch"
    rc, denied, _err = run_json(capsys, drone, "patch", run_id, "--out", str(out))
    assert rc == 1 and denied["code"] == "drone"
    assert not out.exists()


def test_every_subcommand_is_described(capsys, host):
    import argparse

    from devmode.cli import _HANDLERS, _parser

    parser = _parser()
    subparsers = next(action for action in parser._actions
                      if isinstance(action, argparse._SubParsersAction))
    registered = {choice.dest: choice.help for choice in subparsers._choices_actions}
    assert set(registered) == set(_HANDLERS)

    def squashed(text):
        return " ".join(text.split())

    _rc, top_help, _err = run_cli(capsys, host, "--help")
    top_help = squashed(top_help)
    for name, help_text in registered.items():
        assert help_text and help_text.strip(), f"{name} has no help"
        assert subparsers.choices[name].description == help_text, name
        assert squashed(help_text) in top_help, name
        _rc, own_help, _err = run_cli(capsys, host, name, "--help")
        assert squashed(help_text) in squashed(own_help), name
    assert "only a person at a terminal can run it" in squashed(registered["decide"])


def test_status_shows_every_review(capsys, tmp_path, host):
    repo, base = make_repo(tmp_path)
    run_id = create_run(capsys, tmp_path, host, single_contract(repo, base))

    rc, out, err = run_cli(capsys, host, "status", run_id)
    assert rc == 0, err
    assert not any(line.startswith("review ") for line in out.splitlines())
    assert task_row(status(capsys, host, run_id), "t1")["reviews"] == []

    data = start(capsys, host, run_id, "t1")
    ws = tmp_path / "ws-t1"
    checkout(capsys, host, run_id, "t1", ws)
    (ws / "src" / "a.py").write_text("good\n")
    submit(capsys, host, run_id, data["attempt"]["id"], ws)
    check(capsys, host, run_id, "t1")
    rc, out, err = run_cli(capsys, host, "status", run_id)
    assert rc == 0, err
    assert not any(line.startswith("review ") for line in out.splitlines())
    assert task_row(status(capsys, host, run_id), "t1")["reviews"] == []

    digest1 = status(capsys, host, run_id)["state"]["tasks"]["t1"]["digest"]
    fail_findings = [
        {"severity": "high", "file": None, "line": 3,
         "problem": "bad\nline" + chr(0x202E) + chr(1) + "end"},
        {"severity": "medium", "file": "src/a.py", "line": None, "problem": "x" * 300},
        "plain\nstring" + chr(0x202E) + "v" + chr(1) + "w",
    ]
    rev1 = start(capsys, host, run_id, "t1")
    assert rev1["role"] == "reviewer"
    verdict1 = tmp_path / "verdict-fail.json"
    verdict1.write_text(json.dumps({"verdict": "fail", "findings": fail_findings}),
                        encoding="utf-8")
    rc, _payload, err = run_json(
        capsys, host, "review", run_id, rev1["attempt"]["id"], "--digest", digest1,
        "--verdict", str(verdict1), "--usage", '{"input": 1000, "output": 500}')
    assert rc == 0, err

    corr = start(capsys, host, run_id, "t1")
    assert corr["role"] == "corrector"
    ws2 = tmp_path / "ws-t1-fix"
    checkout(capsys, host, run_id, "t1", ws2)
    (ws2 / "src" / "a.py").write_text("good again\n")
    submit(capsys, host, run_id, corr["attempt"]["id"], ws2)
    check(capsys, host, run_id, "t1")
    digest2 = status(capsys, host, run_id)["state"]["tasks"]["t1"]["digest"]
    pass_findings = [{"severity": "low", "file": "src/a.py", "line": None,
                      "problem": "minor"}, "looks fine"]
    rev2 = start(capsys, host, run_id, "t1")
    assert rev2["role"] == "reviewer"
    verdict2 = tmp_path / "verdict-pass.json"
    verdict2.write_text(json.dumps({"verdict": "pass", "findings": pass_findings}),
                        encoding="utf-8")
    rc, _payload, err = run_json(
        capsys, host, "review", run_id, rev2["attempt"]["id"], "--digest", digest2,
        "--verdict", str(verdict2), "--usage", '{"input": 1000, "output": 500}')
    assert rc == 0, err

    data = status(capsys, host, run_id)
    row = task_row(data, "t1")
    # CLI JSON deep-cleans untrusted text (multiline): newline kept, other
    # control/bidi characters become U+FFFD.
    expected_fail = {"attempt": rev1["attempt"]["id"], "digest": digest1, "verdict": "fail",
                     "findings": [
                         {"severity": "high", "file": None, "line": 3,
                          "problem": "bad\nline��end"},
                         {"severity": "medium", "file": "src/a.py", "line": None,
                          "problem": "x" * 300},
                         "plain\nstring�v�w"]}
    expected_pass = {"attempt": rev2["attempt"]["id"], "digest": digest2, "verdict": "pass",
                     "findings": pass_findings}
    assert row["reviews"] == [expected_fail, expected_pass]
    assert row["reviews"] == data["state"]["tasks"]["t1"]["reviews"]
    for entry in row["reviews"]:
        assert set(entry) == {"attempt", "digest", "verdict", "findings"}

    rc, out, err = run_cli(capsys, host, "status", run_id)
    assert rc == 0, err
    lines = out.splitlines()
    assert chr(0x202E) not in out and chr(1) not in out
    long_line = ("  medium src/a.py:- " + "x" * 300)[:200]
    expected_lines = [
        f"review t1 {rev1['attempt']['id']} fail findings=3",
        "  high -:3 bad line  end",
        long_line,
        "  plain string v w",
        f"review t1 {rev2['attempt']['id']} pass findings=2",
        "  low src/a.py:- minor",
        "  looks fine",
    ]
    budget_idx = next(i for i, line in enumerate(lines)
                      if line.startswith("tokens committed:"))
    task_idx = next(i for i, line in enumerate(lines) if line.startswith("t1 "))
    assert lines[budget_idx - len(expected_lines):budget_idx] == expected_lines
    assert budget_idx - len(expected_lines) == task_idx + 1
    assert len(long_line) == 200
    finding_lines = [line for line in expected_lines if line.startswith("  ")]
    assert all(len(line) <= 200 for line in finding_lines)
    for line in finding_lines:
        assert all(ord(ch) >= 32 and not (127 <= ord(ch) < 160) for ch in line)


def test_plan_reviewer_family_independence_excludes_implementer_family(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    # eco-a2 (fam-a) is cheaper than eco-b (fam-b): with model-only
    # exclusion it would be the reviewer, so only family exclusion
    # of fam-a explains picking eco-b.
    models = [model("fake/eco-a", "fam-a", price=(1.0, 2.0)),
              model("fake/eco-a2", "fam-a", price=(1.2, 2.4)),
              model("fake/eco-b", "fam-b", price=(1.5, 3.0))]
    host = FakeHost(tmp_path, models)
    path = write_contract(tmp_path, single_contract(repo, base))
    rc, plan, err = run_json(capsys, host, "plan", str(path))
    assert rc == 0, err
    row = plan["tasks"][0]
    assert row["model"] == "fake/eco-a"
    assert row["reviewer"] == "fake/eco-b"
    assert row["reviewerRefusal"] is None
    rc, out, err = run_cli(capsys, host, "plan", str(path))
    assert rc == 0, err
    line = next(text for text in out.splitlines() if text.startswith("t1:"))
    assert line.endswith(" reviewer=fake/eco-b")


def test_plan_reviewer_model_independence_allows_same_family_different_model(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    models = [model("fake/eco-a", "fam-a", price=(1.0, 2.0)),
              model("fake/eco-a2", "fam-a", price=(1.2, 2.4)),
              model("fake/eco-b", "fam-b", price=(1.5, 3.0))]
    host = FakeHost(tmp_path, models)
    contract = single_contract(repo, base)
    contract["review"]["independence"] = "model"
    path = write_contract(tmp_path, contract)
    rc, plan, err = run_json(capsys, host, "plan", str(path))
    assert rc == 0, err
    row = plan["tasks"][0]
    assert row["model"] == "fake/eco-a"
    assert row["reviewer"] == "fake/eco-a2"
    assert row["reviewerRefusal"] is None
    rc, out, err = run_cli(capsys, host, "plan", str(path))
    assert rc == 0, err
    line = next(text for text in out.splitlines() if text.startswith("t1:"))
    assert line.endswith(" reviewer=fake/eco-a2")


def test_plan_reviewer_no_eligible_reviewer(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    host = FakeHost(tmp_path, [model("fake/eco-a", "fam-a", price=(1.0, 2.0))])
    path = write_contract(tmp_path, single_contract(repo, base))
    rc, plan, err = run_json(capsys, host, "plan", str(path))
    assert rc == 0, err
    row = plan["tasks"][0]
    assert row["model"] == "fake/eco-a"
    assert row["reviewer"] is None
    assert row["reviewerRefusal"] == "no-model"
    rc, out, err = run_cli(capsys, host, "plan", str(path))
    assert rc == 0, err
    line = next(text for text in out.splitlines() if text.startswith("t1:"))
    assert line.endswith(" reviewer=none (no-model)")


def test_plan_reviewer_no_implementer_missing_registry(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    bare = FakeHost(tmp_path, models=None)
    path = write_contract(tmp_path, single_contract(repo, base))
    before = {str(p) for p in tmp_path.rglob("*")}
    rc, plan, err = run_json(capsys, bare, "plan", str(path))
    assert rc == 0, err
    row = plan["tasks"][0]
    assert row["model"] is None
    assert row["reviewer"] is None
    assert row["reviewerRefusal"] is None
    rc, out, err = run_cli(capsys, bare, "plan", str(path))
    assert rc == 0, err
    assert "reviewer=" not in out
    assert {str(p) for p in tmp_path.rglob("*")} == before


def test_plan_reviewer_no_implementer_no_model(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    review_only = model("fake/review-only", "fam-a", price=(1.0, 2.0))
    review_only["capabilities"] = ["review"]
    host = FakeHost(tmp_path, [review_only])
    path = write_contract(tmp_path, single_contract(repo, base))
    rc, plan, err = run_json(capsys, host, "plan", str(path))
    assert rc == 0, err
    row = plan["tasks"][0]
    assert row["model"] is None
    assert row["refusal"] == "no-model"
    assert row["reviewer"] is None
    assert row["reviewerRefusal"] is None
    rc, out, err = run_cli(capsys, host, "plan", str(path))
    assert rc == 0, err
    assert "reviewer=" not in out
    assert "t1: class=routine no model (no-model)" in out.splitlines()


def test_plan_reviewer_no_implementer_needs_premium_approval(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    host = FakeHost(tmp_path, [model("fake/prem-c", "fam-c", tier="premium", price=(5.0, 10.0))])
    path = write_contract(tmp_path, single_contract(repo, base))
    rc, plan, err = run_json(capsys, host, "plan", str(path))
    assert rc == 0, err
    row = plan["tasks"][0]
    assert row["model"] is None
    assert row["refusal"] == "needs-premium-approval"
    assert row["reviewer"] is None
    assert row["reviewerRefusal"] is None
    rc, out, err = run_cli(capsys, host, "plan", str(path))
    assert rc == 0, err
    assert "reviewer=" not in out
    assert "t1: class=routine no model (needs-premium-approval)" in out.splitlines()


def test_plan_counts_disabled_families_and_no_token_limit(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    host = FakeHost(tmp_path, [model("fake/eco-x", "fam-x")], disabled=("fam-x",))
    contract = single_contract(repo, base)
    contract["budget"] = {"maxTokens": None, "maxUsd": 5.0, "maxAttempts": 5}
    rc, out, err = run_cli(capsys, host, "plan", str(write_contract(tmp_path, contract)))
    assert rc == 0, err
    assert "could review independently" in out


def test_plan_reviewer_docs_row():
    docs = Path(__file__).resolve().parent.parent / "docs" / "DEVMODE.md"
    row = next(line for line in docs.read_text(encoding="utf-8").splitlines()
               if line.startswith("| `plan FILE`"))
    assert "shows the reviewer that would be chosen" in row


def test_plan_says_when_a_premium_grant_leaves_no_reviewer(capsys, tmp_path):
    repo, base = make_repo(tmp_path)
    models = [model("fake/prem-a", "fam-c", tier="premium", price=(5.0, 10.0)),
              model("fake/prem-b", "fam-c", tier="premium", price=(6.0, 12.0))]
    host = FakeHost(tmp_path, models)
    contract = single_contract(repo, base)
    for independence, warned in (("family", True), ("model", False)):
        contract["review"]["independence"] = independence
        rc, out, err = run_cli(capsys, host, "plan", str(write_contract(tmp_path, contract)))
        assert rc == 0, err
        assert ("could review independently" in out) is warned
