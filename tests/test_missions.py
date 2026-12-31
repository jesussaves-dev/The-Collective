"""What a mission records of its tasks, the limits it runs under and the other
repositories it may read. SIMULATION: scripted drones or a loopback provider."""
import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]

from harness import preferences, router  # noqa: E402
from harness.source_access import RepositorySource  # noqa: E402
from test_budget_enforcement import lab, role_of, used_tool  # noqa: E402,F401

spec = importlib.util.spec_from_file_location("bench_missions", REPO / "scripts" / "bench_missions.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)

CASES = json.loads((REPO / "tests" / "fixtures" / "outcomes.json").read_text())
AUDIT = [("audit", "auditor", "check")]
SECRET = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_stated_outcome(case):
    brain = bench.load_brain(REPO)
    outcome, why = brain._task_outcome({"role": case.get("role", "builder")}, {
        "summary": case["report"], "outcome": brain.report_outcome(case["report"])})
    assert outcome == case["outcome"]
    if "why" in case:
        assert why == case["why"]


def test_the_fixed_missions_are_recorded_as_they_ended():
    summary, rows = bench.run(REPO)
    assert rows and [(r["id"], t) for r in rows for t in r["tasks"] if t["want"] != t["got"]] == []
    assert summary["falseSuccess"] == 0 and summary["usageHonest"] == summary["missions"]


def test_a_blocked_task_stops_the_mission_and_resume_runs_it_again(lab):  # noqa: F811
    answers = iter(["No access.\nOUTCOME: BLOCKED the key is missing", "Found it.\nOUTCOME: ANSWERED"])

    def script(req, _n):
        if role_of(req) != "auditor":
            return 200, next(answers), 10, 0
        return 200, ("VERDICT: PASS" if used_tool(req) else ("read_file", {"path": "a.txt"})), 10, 0
    lab.provider(script)
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    _, view = lab.run(out["id"])
    task = lab.task(out["id"], "g1")
    assert task["status"] == task["outcome"] == "blocked" and "the key is missing" in task["note"]
    assert view["haltKind"] == "blocked" and view["state"] == "HALTED"
    assert (view.get("verification") or {}).get("status") != "verified"
    assert not view["approvals"]
    code, _ = lab.brain.queen_resume(lab.hub.store, out["id"])
    assert code == 0
    _, view = lab.run(out["id"])
    assert lab.task(out["id"], "g1")["outcome"] == "answered"
    assert view["verification"]["status"] == "verified", view["verification"]


@pytest.mark.parametrize("line,outcome", [("OUTCOME: ANSWERED", "answered"), ("OUTCOME: BLOCKED no key", "blocked"),
                                          ("Sure! OUTCOME: ANSWERED", "unstated"), ("OUTCOME: ANSWERED\nmore", "unstated")])
def test_a_missing_outcome_is_asked_for_once(lab, line, outcome):  # noqa: F811
    def script(req, _n):
        if role_of(req) == "below":
            assert len(req["messages"]) == 1 and not req.get("tools")
            return 200, line, 5, 0
        return 200, "VERDICT: PASS" if role_of(req) == "auditor" else "The file has 1500 lines.", 10, 0
    provider = lab.provider(script)
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    lab.run(out["id"])
    task = lab.task(out["id"], "g1")
    assert task["outcome"] == outcome and "1500 lines" in task["result"]
    asked = [c for c in provider.calls if role_of(c["request"]) == "below"]
    assert len(asked) == 1  # and it is accounted for
    first = next(c for c in provider.calls if role_of(c["request"]) != "below")
    assert task["usage"]["promptTokens"] == first["prompt"] + asked[0]["prompt"]


def test_an_unstated_outcome_is_not_verified(lab):  # noqa: F811
    def script(req, _n):
        if role_of(req) != "auditor":
            return 200, "I looked around.", 10, 0
        return 200, ("VERDICT: PASS" if used_tool(req) else ("read_file", {"path": "a.txt"})), 10, 0
    lab.provider(script)
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    _, view = lab.run(out["id"])
    assert view["verification"]["status"] == "unverified" and "g1" in view["verification"]["reason"]


# ---- limits

def test_limits_are_separate_and_off_unless_set(lab):  # noqa: F811
    brain, store = lab.brain, lab.hub.store
    lab.settings()
    now = brain.budget_limits(store)
    assert all(now[k] is None for k in ("maxTokens", "maxCostUsd", "globalMaxTokensPerDay", "globalMaxCostUsdPerDay",
                                        "queenMaxTokensPerDay", "queenMaxCostUsdPerDay"))
    assert all(now[k] == brain._BORG_DEFAULTS[k] for k in brain._RUN_KEYS)
    code, out = brain.budget_limits_set(store, {"maxTokens": 5000, "taskRetries": 0, "maxDispatches": 200})
    assert code == 0 and out["limits"] == {**now, "maxTokens": 5000, "taskRetries": 0, "maxDispatches": 200}
    code, out = brain.budget_limits_set(store, {"maxTokens": None, "maxDispatches": None})
    assert code == 0 and out["limits"] == {**now, "taskRetries": 0}
    assert json.loads((store.parent / "borg-settings.json").read_text())["droneExecutor"] == "unimatrix"


@pytest.mark.parametrize("change", [{"maxTokens": 0}, {"maxDispatches": 0}, {"maxDispatches": 10 ** 6},
                                    {"taskRetries": True}, {"maxWaves": 4.5}, {"allowRepositories": True}, {}])
def test_limits_refuse_nonsense(lab, change):  # noqa: F811
    lab.settings(maxTokens=70)
    code, _ = lab.brain.budget_limits_set(lab.hub.store, change)
    assert code == 2 and lab.brain.budget_limits(lab.hub.store)["maxTokens"] == 70


@pytest.mark.parametrize("text", ["{not json", '{"maxTokens": "many"}', '{"maxCostUsd": -1}'])
def test_unreadable_limits_start_no_drone(lab, text):  # noqa: F811
    provider = lab.provider(lambda req, n: (200, "x\nOUTCOME: ANSWERED", 10, 0))
    lab.settings()
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    (lab.root / "index" / "borg-settings.json").write_text(text)
    lab.run(out["id"], timeout=5)
    assert provider.calls == []


def test_use_is_counted_without_any_limit(lab):  # noqa: F811
    provider = lab.provider(lambda req, n: (200, "VERDICT: PASS" if role_of(req) == "auditor"
                                            else "x\nOUTCOME: ANSWERED", 10, 0))
    lab.settings()
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    _, view = lab.run(out["id"])
    rows = [json.loads(x) for x in (lab.hub.store / "usage-ledger.jsonl").read_text().splitlines()]
    assert sum(1 for r in rows if r.get("kind") == "call") == len(provider.calls) == 2
    assert view["usage"]["promptTokens"] + view["usage"]["completionTokens"] == provider.spent()


# ---- reading other repositories

@pytest.fixture
def other(tmp_path):
    repo = tmp_path / "other"
    for d in (".git", "src", "private", "node_modules/m"):
        (repo / d).mkdir(parents=True)
    (repo / "src" / "a.py").write_text(f"def f():\n    token = '{SECRET}'\n    return 42\n")
    (repo / "src" / "b.bin").write_bytes(b"\0\1return 42")
    (repo / "private" / "note.md").write_text("return 42 private")
    (repo / "node_modules" / "m" / "i.js").write_text("return 42")
    for name in (".env", "server.key", "id_rsa"):
        (repo / name).write_text("return 42")
    (tmp_path / "outside.txt").write_text("return 42 outside")
    (repo / "src" / "out.txt").symlink_to(tmp_path / "outside.txt")
    (repo / "src" / "dir").symlink_to(tmp_path)
    (repo / "src" / "key.txt").symlink_to(repo / "server.key")
    (repo / "src" / "note.txt").symlink_to(repo / "private" / "note.md")
    return repo


def test_a_repository_is_read_only_as_far_as_it_goes(lab, other):  # noqa: F811
    view = RepositorySource(lab.brain, "other", str(other), [other / "private"])
    assert view.list() == ["node_modules/", "src/"][1:] and view.list("@repo/other/src") == ["a.py", "b.bin"]
    text = view.read("@repo/other/src/a.py")
    assert "return 42" in text and SECRET not in text
    assert [x.split(":")[0] for x in view.search("return 42").splitlines()] == ["@repo/other/src/a.py"]
    assert SECRET not in view.search("token")
    for bad in ("src/b.bin", ".env", "server.key", "id_rsa", ".git", "node_modules/m/i.js", "private", "private/note.md",
                "src/out.txt", "src/dir/outside.txt", "src/key.txt", "src/note.txt", "../outside.txt", "src/../../outside.txt",
                "src/a.py\0"):
        with pytest.raises((PermissionError, ValueError)):
            view.read(f"@repo/other/{bad}")
    assert not view.owns("@repo/otherwise/a") and not view.owns("@harness/a")


def test_credentials_and_other_installs_stay_unread(lab, tmp_path):  # noqa: F811
    repo = tmp_path / "install"
    for d in ("brain", "vault", "sessions", "src"):
        (repo / d).mkdir(parents=True)
        (repo / d / "note.md").write_text("needle")
    (repo / "brain" / "brain.py").write_text("needle")
    (repo / "src" / "loop").symlink_to(repo / "src")
    names = ("prod.env", "terraform.tfstate.backup", "secrets.yml", "secret.json")
    for name in names:
        (repo / "src" / name).write_text("needle")
    (repo / "src" / "conf.py").write_text(
        "url = 'https://me:hunter2pass@host/x'\nSECRET_KEY_BASE = 'abcdefabcdef'\n"
        "aws_secret_access_key: abcdefabcdef\nneedle = 1\n")
    view = RepositorySource(lab.brain, "i", str(repo))
    found = view.search("needle").splitlines()
    assert sorted(x.split(":")[0] for x in found) == [
        "@repo/i/brain/brain.py", "@repo/i/brain/note.md", "@repo/i/src/conf.py", "@repo/i/src/note.md"]
    text = view.read("@repo/i/src/conf.py")
    assert "hunter2" not in text and "abcdef" not in text and "needle = 1" in text
    for bad in ("vault/note.md", "sessions/note.md", *(f"src/{n}" for n in names)):
        with pytest.raises(PermissionError):
            view.read(f"@repo/i/{bad}")


def test_a_long_word_is_scanned_quickly(lab):  # noqa: F811
    t0 = time.monotonic()
    assert lab.brain.find_secrets("a" * (1 << 20)) == []
    assert time.monotonic() - t0 < 2
    assert lab.brain.find_secrets('{"db_password": "' + "x1y2z3w4" + '"}')


def test_declining_the_last_repository_lets_the_mission_run(lab, other):  # noqa: F811
    lab.provider(lambda req, _n: (200, "x\nOUTCOME: ANSWERED", 10, 0))
    lab.settings(allowRepositories=True)
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT, repositories=[str(other)])
    sid, started = out["id"], []
    lab.hub.start = started.append
    assert lab.hub.reject(sid, "repo:other", "no", "op")[0] == 0
    assert started == [sid]


def test_a_replaced_repository_is_not_the_granted_one(lab, other, tmp_path):  # noqa: F811
    other.rename(tmp_path / "moved")
    other.symlink_to(tmp_path / "moved")
    with pytest.raises(ValueError):
        RepositorySource(lab.brain, "other", str(other))


def test_only_a_person_opens_a_repository(lab, other, monkeypatch):  # noqa: F811
    seen = []

    def script(req, _n):
        seen.append(json.dumps(req))
        if role_of(req) == "auditor":
            return 200, "VERDICT: PASS", 10, 0
        if not any(m.get("role") == "tool" for m in req["messages"]):
            return 200, ("read_file", {"path": "@repo/other/src/a.py"}), 10, 0
        return 200, "x\nOUTCOME: ANSWERED", 10, 0
    provider = lab.provider(script)
    waves = [("g1", "gatherer", "x")], AUDIT
    code, out = lab.deploy(*waves, repositories=[str(other)])
    assert code == 2 and "allowRepositories" in out["reason"]
    lab.settings(allowRepositories=True)
    for bad in ("other", str(other / "src"), str(other / "missing"), "/"):
        assert lab.deploy(*waves, repositories=[bad])[0] == 2
    monkeypatch.setenv("HOME", str(other))
    assert lab.deploy(*waves, repositories=[str(other)])[0] == 2
    monkeypatch.setenv("HOME", str(lab.root))

    code, out = lab.deploy(*waves, repositories=[str(other)])
    assert code == 0, out
    sid = out["id"]
    _, view = lab.run(sid, timeout=5)
    assert provider.calls == [] and [a["taskId"] for a in view["approvals"]] == ["repo:other"]
    assert lab.brain.queen_approve(lab.hub.store, sid, "repo:other")[0] == 0
    _, view = lab.run(sid)
    assert not view["approvals"] and view["repositories"] == [{"name": "other", "path": str(other), "granted": True}]
    assert any("return 42" in s for s in seen) and not any(SECRET in s for s in seen)

    # Withdrawn by the operator: the grant alone opens nothing.
    _, out = lab.deploy(*waves, repositories=[str(other)])
    lab.brain.queen_approve(lab.hub.store, out["id"], "repo:other")
    lab.settings()
    seen.clear()
    lab.run(out["id"])
    assert seen and not any("return 42" in s for s in seen)


# ---- which model does routine work

def test_routine_work_goes_to_an_inexpensive_model(monkeypatch):
    for k in preferences._ENV_PROVIDER:
        monkeypatch.delenv(k, raising=False)
    cheap = [r.rsplit(":", 1)[0] for r in router.NORMAL_GO_ROUTES["gatherer"]]
    profile = {"models": [cheap[1].split("/")[1], "large"]}
    monkeypatch.setattr(preferences, "offline", lambda: False)
    monkeypatch.setattr(preferences, "load", lambda: {"active": "opencode-go", "profiles": {"opencode-go": profile}})
    assert preferences.first_available(cheap) == cheap[1]
    profile["models"] = ["large"]
    assert preferences.first_available(cheap) is None
    monkeypatch.setenv("UNIMATRIX_MODEL", "x")
    profile["models"] = [cheap[0].split("/")[1]]
    assert preferences.first_available(cheap) is None
