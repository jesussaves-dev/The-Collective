"""Driver tests: a fake host launches workers that edit real checkouts."""

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from devmode import DevError
from devmode.cli import call as cli_call
from devmode.drive import drive
from devmode.run import RunStore
from devmode import usage as U

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.test_devmode_cli import FakeHost, check_for, make_repo, task
from tests.test_devmode_cli import default_models as _default_models
from tests.test_devmode_cli import model as model_row


def verdict(findings, verdict_name="pass"):
    return json.dumps({"verdict": verdict_name, "findings": findings})


class DriveHost(FakeHost):
    """FakeHost plus a launch() that runs a Python behaviour in the workspace."""

    def __init__(self, tmp_path, models):
        super().__init__(tmp_path, models)
        self.sandbox_path = "/fake/borg-sandbox"
        self.behavior = None          # fn(info) -> result dict, or None for default
        self.calls = []
        self.end_orphan_calls = []
        self.counts = {}
        self._lock = threading.Lock()

    def launch(self, model, workspace, prompt_path, *, mark, max_tokens, timeout, record, stop=None):
        prompt = Path(prompt_path).read_text(encoding="utf-8")
        role_match = re.search(r"You are the (?:independent )?(\w+) for task (\S+)", prompt)
        role = role_match.group(1) if role_match else "?"
        task_id = role_match.group(2) if role_match else "?"
        with self._lock:
            key = (task_id, role)
            self.counts[key] = self.counts.get(key, 0) + 1
            call_no = self.counts[key]
        settled = 0
        try:
            store = RunStore(Path(self.store_dir) / "dev")
            for run_id in store.list():
                for attempt in store.load(run_id)["attempts"]:
                    if attempt.get("status") != "open" and attempt.get("usage"):
                        usage = attempt["usage"]
                        if usage.get("input") is not None and usage.get("output") is not None:
                            settled += usage["input"] - (usage.get("cachedInput") or 0) + usage["output"]
        except Exception:
            settled = 0
        record({"mark": mark, "boot": "fake-boot"})
        info = {"task": task_id, "role": role, "model": model,
                "workspace": Path(workspace), "prompt": prompt,
                "call": call_no, "max_tokens": max_tokens,
                "settled_tokens": settled}
        self.calls.append(info)
        if self.behavior is not None:
            result = self.behavior(info)
            if result is not None:
                return result
        return self._default(info)

    def _default(self, info):
        usage = {"input": 1000, "output": 500}
        if info["role"] == "reviewer":
            return {"failure": None, "reason": None, "text": verdict([]),
                    "inspected": 1, "usage": usage}
        owned = re.search(r"^- (src/\S+\.py)$", info["prompt"], re.M)
        if owned:
            target = info["workspace"] / owned.group(1)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("good\n", encoding="utf-8")
        return {"failure": None, "reason": None, "text": "done",
                "inspected": 0, "usage": usage}

    def end_orphan(self, ident):
        self.end_orphan_calls.append(dict(ident))


@pytest.fixture()
def drive_host(tmp_path):
    from tests.test_devmode_cli import default_models
    return DriveHost(tmp_path, default_models())


def make_contract(repo, base, tasks, checks, *, budget=None, max_corrections=2):
    return {"version": 1, "id": "demo", "title": "Demo", "goal": "demo goal",
            "repository": str(repo), "base": base, "tasks": tasks, "checks": checks,
            "review": {"independence": "family", "maxCorrections": max_corrections},
            "budget": budget or {"maxTokens": 1000000, "maxUsd": None, "maxAttempts": 30}}


def create_run(tmp_path, host, contract, coordination=None):
    path = tmp_path / "contract.json"
    path.write_text(json.dumps(contract), encoding="utf-8")
    argv = ["create", str(path)]
    if coordination is not None:
        coord_path = tmp_path / "coordination.json"
        coord_path.write_text(json.dumps(coordination), encoding="utf-8")
        argv += ["--coordination", str(coord_path)]
    payload = cli_call(host, argv)
    return payload["id"], payload


def _run_store(host):
    return RunStore(Path(host.store_dir) / "dev")


def run_drive(host, run_id, **kwargs):
    store = _run_store(host)
    registry = json.loads(Path(host.registry_path).read_text(encoding="utf-8"))
    notes = []
    report = drive(host, store, registry, run_id, tell=notes.append, **kwargs)
    return report, notes


def load_state(host, run_id):
    return _run_store(host).load(run_id)


def add_extra_families(host):
    host.write_registry(
        _default_models() + [model_row("fake/eco-d", "fam-d"),
                             model_row("fake/eco-e", "fam-e")],
        disabled=("fam-x",))


def attempts_for(host, run_id, role=None):
    attempts = load_state(host, run_id)["attempts"]
    if role:
        attempts = [a for a in attempts if a["role"] == role]
    return attempts


USAGE = {"input": 1000, "output": 500}


def failed(kind, reason="nope"):
    return {"failure": kind, "reason": reason, "text": "", "inspected": 0,
            "usage": dict(USAGE)}


def test_two_tasks_driven_to_decision(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a"), task("t2", "b")],
                             [check_for("a"), check_for("b")])
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["needs"] == "decision"
    assert report["command"] == f"brain dev decide {run_id} accept"
    assert report["status"] == "awaiting-human"
    assert all(t["status"] == "approved" for t in report["tasks"])
    assert report["integration"]["ok"] is True
    for call in drive_host.calls:
        assert "/fake/borg-sandbox -c '" in call["prompt"]
    reviewer_prompts = [c["prompt"] for c in drive_host.calls if c["role"] == "reviewer"]
    assert reviewer_prompts and all("DEV-CHANGE.patch" in p for p in reviewer_prompts)
    assert all("Change only the owned files" not in p for p in reviewer_prompts)
    worker_prompts = [c["prompt"] for c in drive_host.calls if c["role"] != "reviewer"]
    assert worker_prompts and all("DEV-CHANGE.patch" not in p for p in worker_prompts)
    assert {t["id"]: t["files"] for t in report["tasks"]} == {"t1": ["src/a.py"], "t2": ["src/b.py"]}


def test_failing_check_reaches_corrector(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])

    def behavior(info):
        if info["role"] == "implementer":
            (info["workspace"] / "src/a.py").write_text("bad2\n", encoding="utf-8")
            return {"failure": None, "reason": None, "text": "", "inspected": 0,
                    "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "awaiting-human"
    correctors = [c for c in drive_host.calls if c["role"] == "corrector"]
    assert correctors
    assert "check-a" in correctors[0]["prompt"] or "failed" in correctors[0]["prompt"]


def test_review_failure_reaches_corrector(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])

    def behavior(info):
        if info["role"] == "reviewer" and info["call"] == 1:
            bad = [{"severity": "high", "file": "src/a.py", "line": 1,
                    "problem": "needs more thought"}]
            return {"failure": None, "reason": None, "text": verdict(bad, "fail"),
                    "inspected": 1, "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "awaiting-human"
    correctors = [c for c in drive_host.calls if c["role"] == "corrector"]
    assert correctors and "needs more thought" in correctors[0]["prompt"]


def test_second_correction_escalates_a_tier(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")],
                             max_corrections=3)

    def behavior(info):
        if info["role"] == "reviewer" and info["call"] <= 2:
            bad = [{"severity": "high", "file": "src/a.py", "line": 1,
                    "problem": "still wrong"}]
            return {"failure": None, "reason": None, "text": verdict(bad, "fail"),
                    "inspected": 1, "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "awaiting-human"
    correctors = attempts_for(drive_host, run_id, "corrector")
    assert any(a["tier"] == "standard" for a in correctors), correctors


def test_premium_escalation_stops_only_that_task(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a"), task("t2", "b")],
                             [check_for("a"), check_for("b")], max_corrections=3)

    def behavior(info):
        if info["task"] == "t1" and info["role"] == "reviewer":
            bad = [{"severity": "high", "file": "src/a.py", "line": 1,
                    "problem": "unacceptable"}]
            return {"failure": None, "reason": None, "text": verdict(bad, "fail"),
                    "inspected": 1, "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["needs"] == "premium-approval"
    assert report["command"].startswith(
        f"brain dev decide {run_id} premium --families ")
    assert "--max-tokens " in report["command"]
    match = re.search(r"--max-tokens (\d+)", report["command"])
    assert match and int(match.group(1)) > 0
    by_id = {t["id"]: t for t in report["tasks"]}
    assert by_id["t2"]["status"] == "approved"
    assert by_id["t1"]["status"] != "approved"


def test_transport_failure_picks_another_model_same_tier(tmp_path, drive_host):
    add_extra_families(drive_host)
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])

    def behavior(info):
        if info["role"] == "implementer" and info["call"] == 1:
            return failed("transport", "connection lost")
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "awaiting-human"
    impls = attempts_for(drive_host, run_id, "implementer")
    assert len(impls) >= 2
    assert impls[0]["failure"] == "transport"
    assert impls[1]["model"] != impls[0]["model"]
    assert impls[1]["tier"] == impls[0]["tier"] == "economy"


def test_out_of_contract_edit_refused_then_reason_in_next_prompt(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])

    def behavior(info):
        if info["role"] == "implementer" and info["call"] == 1:
            (info["workspace"] / "src/b.py").write_text("good\n", encoding="utf-8")
            return {"failure": None, "reason": None, "text": "", "inspected": 0,
                    "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "awaiting-human"
    impls = attempts_for(drive_host, run_id, "implementer")
    assert impls[0]["status"] == "failed" and impls[0]["failure"] == "quality"
    impl_calls = [c for c in drive_host.calls if c["role"] == "implementer"]
    assert len(impl_calls) >= 2
    assert "previous change was refused" in impl_calls[1]["prompt"]
    assert "src/b.py" in impl_calls[1]["prompt"]


def test_reviewer_without_verdict_settled_transport(tmp_path, drive_host):
    add_extra_families(drive_host)
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])

    def behavior(info):
        if info["role"] == "reviewer" and info["call"] == 1:
            return {"failure": None, "reason": None, "text": "looks fine to me",
                    "inspected": 1, "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "awaiting-human"
    reviewers = attempts_for(drive_host, run_id, "reviewer")
    assert reviewers[0]["failure"] == "transport"


def test_reviewer_pass_without_inspecting_settled_transport(tmp_path, drive_host):
    add_extra_families(drive_host)
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])

    def behavior(info):
        if info["role"] == "reviewer" and info["call"] == 1:
            return {"failure": None, "reason": None, "text": verdict([]),
                    "inspected": 0, "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "awaiting-human"
    reviewers = attempts_for(drive_host, run_id, "reviewer")
    assert reviewers[0]["failure"] == "transport"


def test_launch_never_exceeds_remaining_tokens(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    budget = {"maxTokens": 10000, "maxUsd": None, "maxAttempts": 30}
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")],
                             budget=budget)
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "awaiting-human"
    assert drive_host.calls
    for call in drive_host.calls:
        assert call["max_tokens"] <= budget["maxTokens"] - call["settled_tokens"], call


def test_crash_recovery_with_launch_record(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    started = cli_call(drive_host, ["start", run_id, "t1"])
    attempt = started["attempt"]
    store = _run_store(drive_host)
    record = {"mark": f"{run_id}/{attempt['id']}/deadbeef", "boot": "fake-boot"}
    store.write_launch(run_id, attempt["id"], record)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "awaiting-human", report
    assert record in drive_host.end_orphan_calls
    attempts = attempts_for(drive_host, run_id, "implementer")
    assert attempts[0]["id"] == attempt["id"]
    assert attempts[0]["failure"] == "interrupted"
    assert attempts[1]["model"] == attempts[0]["model"]


def test_open_attempt_without_record_needs_reconcile(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    started = cli_call(drive_host, ["start", run_id, "t1"])
    attempt_id = started["attempt"]["id"]
    report, _notes = run_drive(drive_host, run_id)
    assert report["needs"] == "reconcile"
    assert attempt_id in report["command"]
    assert "--reconcile --failed interrupted" in report["command"]
    state = load_state(drive_host, run_id)
    assert state["attempts"][0]["status"] == "open"


def test_second_driver_refused_busy(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    store = _run_store(drive_host)
    registry = json.loads(Path(drive_host.registry_path).read_text(encoding="utf-8"))
    with store.lock_driver(run_id):
        with pytest.raises(DevError) as caught:
            drive(drive_host, store, registry, run_id)
    assert caught.value.code == "busy"


def test_sigterm_during_launch_settles_interrupted(tmp_path):
    script = tmp_path / "sigterm_driver.py"
    script.write_text(_SIGTERM_SCRIPT.replace("__ROOT__", repr(str(ROOT))),
                      encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(script), str(tmp_path)],
                            cwd=str(ROOT), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    started = tmp_path / "started"
    deadline = time.time() + 60
    while time.time() < deadline and proc.poll() is None:
        if started.exists():
            break
        time.sleep(0.05)
    assert started.exists(), "driver subprocess never launched a worker"
    proc.send_signal(15)
    out, err = proc.communicate(timeout=60)
    assert proc.returncode == 130, (out, err)
    report = json.loads(out.strip().splitlines()[-1])
    assert report["interrupted"] is True
    assert report["needs"] == "attention"
    store_dir = tmp_path / "swarm" / "dev"
    state = RunStore(store_dir).load(report["run"])
    assert state["attempts"], "no attempts recorded"
    assert state["attempts"][0]["status"] == "failed"
    assert state["attempts"][0]["failure"] == "interrupted"
    # The fake returns only when stop is set, before it ever calls record();
    # reaching this line at all (exit 130, promptly) proves the join did not hang.


def test_parallel_caps_never_exceed_budget(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    budget = {"maxTokens": 300000, "maxUsd": None, "maxAttempts": 30}
    contract = make_contract(repo, base, [task("t1", "a"), task("t2", "b")],
                             [check_for("a"), check_for("b")], budget=budget)
    barrier = threading.Barrier(2)

    def behavior(info):
        if info["role"] == "implementer":
            try:
                barrier.wait(timeout=10)
            except threading.BrokenBarrierError:
                return failed("transport", "partner never started")
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id, parallel=2)
    assert report["status"] == "awaiting-human", report
    impl_caps = [c["max_tokens"] for c in drive_host.calls if c["role"] == "implementer"][:2]
    assert len(impl_caps) == 2
    assert sum(impl_caps) <= budget["maxTokens"]


def test_worker_exception_is_raised_on_main_thread(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])

    def behavior(info):
        if info["role"] == "implementer":
            raise ValueError("worker exploded")
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    with pytest.raises(ValueError, match="worker exploded"):
        run_drive(drive_host, run_id)


def test_report_is_at_most_6kib_with_many_long_findings(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")],
                             max_corrections=1)
    long_findings = [{"severity": "high", "file": "src/a.py", "line": 1,
                      "problem": "x" * 2000} for _ in range(10)]

    def behavior(info):
        if info["role"] == "reviewer":
            return {"failure": None, "reason": None,
                    "text": verdict(long_findings, "fail"),
                    "inspected": 1, "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert len(json.dumps(report).encode("utf-8")) <= 6 * 1024


def test_old_run_without_coordination_loads_and_counts(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])
    run_id, payload = create_run(tmp_path, drive_host, contract)
    assert "coordination" not in payload
    state = load_state(drive_host, run_id)
    assert state["coordination"] == []
    rem = U.remaining(state["contract"]["budget"], state["attempts"],
                      coordination=state["coordination"])
    assert rem["tokens"] == 1000000


def test_create_with_coordination_file_records_and_counts(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])
    coordination = {"version": 1, "rounds": [
        {"model": "fake/eco-a", "usage": {"input": 100, "output": 50}}]}
    run_id, payload = create_run(tmp_path, drive_host, contract,
                                 coordination=coordination)
    assert payload["coordination"][0]["model"] == "fake/eco-a"
    state = load_state(drive_host, run_id)
    assert state["coordination"][0]["model"] == "fake/eco-a"
    usage = state["coordination"][0]["usage"]
    assert usage["input"] + usage["output"] == 150
    rem = U.remaining(state["contract"]["budget"], state["attempts"],
                      coordination=state["coordination"])
    assert rem["tokens"] == 1000000 - 150


_SIGTERM_SCRIPT = '''
import json
import sys
import time
import threading
from pathlib import Path

sys.path.insert(0, __ROOT__)
from tests.test_devmode_cli import FakeHost, check_for, default_models, make_contract, make_repo, task

from devmode.cli import call
from devmode.drive import drive
from devmode.run import RunStore

root = Path(sys.argv[1])


class BlockingHost(FakeHost):
    def __init__(self, path, models):
        super().__init__(path, models)
        self.sandbox_path = "/fake/borg-sandbox"
        self.ended = threading.Event()

    def launch(self, model, workspace, prompt_path, *, mark, max_tokens, timeout, record, stop=None):
        (root / "started").write_text("yes", encoding="utf-8")
        while not stop.is_set():
            time.sleep(0.02)
        return {"failure": "interrupted", "reason": "stopped", "text": "",
                "inspected": 0, "usage": {"input": 10, "output": 5}}

    def end_orphan(self, ident):
        self.ended.set()


repo, base = make_repo(root)
host = BlockingHost(root, default_models())
contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])
path = root / "contract.json"
path.write_text(json.dumps(contract), encoding="utf-8")
run_id = call(host, ["create", str(path)])["id"]
registry = json.loads(Path(host.registry_path).read_text(encoding="utf-8"))
report = drive(host, RunStore(Path(host.store_dir) / "dev"), registry, run_id)
print(json.dumps(report, sort_keys=True))
sys.exit(130 if report.get("interrupted") else 0)
'''


def test_reviewer_that_never_gives_a_verdict_stops_the_task(tmp_path, drive_host):
    add_extra_families(drive_host)
    repo, base = make_repo(tmp_path)
    contract = make_contract(repo, base, [task("t1", "a")], [check_for("a")])

    def behavior(info):
        if info["role"] == "reviewer":
            return {"failure": "transport", "reason": "down", "text": "", "inspected": 0, "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert report["status"] == "active" and report["needs"] in ("attention", "no-model")
    assert 1 <= len(attempts_for(drive_host, run_id, "reviewer")) <= 4


def test_report_names_the_files_of_a_change_built_on_another_task(tmp_path, drive_host):
    """Both tasks write the same region: the second patch does not apply to the base alone."""
    repo, base = make_repo(tmp_path)
    second = {**task("t2", "a"), "dependsOn": ["t1"]}
    contract = make_contract(repo, base, [task("t1", "a"), second], [check_for("a")])

    def behavior(info):
        if info["role"] == "implementer":
            path = info["workspace"] / "src/a.py"
            path.write_text("good\n" if info["task"] == "t1" else "good\ngood\n", encoding="utf-8")
            return {"failure": None, "reason": None, "text": "", "inspected": 0, "usage": dict(USAGE)}
        return None

    drive_host.behavior = behavior
    run_id, _payload = create_run(tmp_path, drive_host, contract)
    report, _notes = run_drive(drive_host, run_id)
    assert [t["files"] for t in report["tasks"]] == [["src/a.py"], ["src/a.py"]]


def test_coordination_without_usage_keeps_the_budget_bounded():
    from devmode import usage
    rest = usage.remaining({"maxTokens": 100_000}, [], coordination=[{"model": "m", "usage": None}])
    assert rest["tokens"] == 40_000


def test_a_premium_worker_gets_no_more_than_the_grant(tmp_path, drive_host):
    from tests.test_devmode_cli import model
    drive_host.write_registry([model("fake/prem-a", "fam-p", tier="premium"),
                               model("fake/prem-b", "fam-q", tier="premium")], disabled=())
    repo, base = make_repo(tmp_path)
    run_id, _payload = create_run(tmp_path, drive_host, make_contract(
        repo, base, [task("t1", "a"), task("t2", "b")], [check_for("a"), check_for("b")]))
    cli_call(drive_host, ["decide", run_id, "premium", "--families", "fam-p,fam-q", "--max-tokens", "150000"])
    run_drive(drive_host, run_id)
    # The run itself has 1,000,000. Each finished attempt is charged its 60,000 reservation,
    # so nothing may run beside the first worker and the grant ends after two.
    assert [c["max_tokens"] for c in drive_host.calls] == [150_000, 90_000]


def test_an_investigation_is_refused(tmp_path, drive_host):
    repo, base = make_repo(tmp_path)
    look = {**task("t1", "a"), "kind": "investigate", "owns": [], "checks": []}
    run_id, _payload = create_run(tmp_path, drive_host,
                                  make_contract(repo, base, [look], [check_for("a")]))
    with pytest.raises(DevError, match="investigate"):
        run_drive(drive_host, run_id)
