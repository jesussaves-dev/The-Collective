"""Timing in `brain dev usage RUN`, driven through devmode.cli.main on a RunStore with an injected clock."""

import hashlib
import json
from pathlib import Path

import pytest

from devmode.cli import main
from devmode.run import RunStore


class Clock:
    """One value per event the store appends, in order."""

    def __init__(self, values):
        self._values = iter(values)

    def __call__(self):
        return next(self._values)


class FakeHost:
    def __init__(self, tmp_path):
        self.store_dir = tmp_path / "swarm"
        self.registry_path = None
        self.is_drone = False

    def preflight(self, argvs):
        raise AssertionError("usage is read-only and runs no checks")


def task(task_id, name):
    return {"id": task_id, "kind": "implement", "goal": f"make {name} good",
            "owns": [f"src/{name}.py"], "reads": [], "dependsOn": [], "nonGoals": [],
            "acceptance": [f"src/{name}.py contains good"], "checks": ["unit"],
            "risk": "low", "sensitive": []}


def contract(tasks):
    return {"version": 1, "id": "demo", "title": "Demo", "goal": "demo goal",
            "repository": "/repo", "base": "0" * 40, "tasks": tasks,
            "checks": [{"id": "unit", "argv": ["python3", "-m", "pytest", "-q"],
                        "timeoutSeconds": 60}],
            "review": {"independence": "family", "maxCorrections": 2},
            "budget": {"maxTokens": 1000000, "maxUsd": None, "maxAttempts": 30}}


def decision(model="p/eco", family="fam-a"):
    return {"model": {"id": model, "family": family, "tier": "economy"}, "refusal": None,
            "estimateUsd": 0.01, "needsGrant": False,
            "considered": [{"id": model, "verdict": "chosen"}]}


def usage():
    return {"input": 100, "cachedInput": 0, "output": 50, "usd": 0.01,
            "basis": "actual", "source": "ledger"}


def check_results():
    return [{"id": "unit", "ok": True, "exit": 0, "seconds": 1.0,
             "outputSha256": "0" * 64, "tail": ""}]


def make_run(tmp_path, times, tasks):
    host = FakeHost(tmp_path)
    store = RunStore(Path(host.store_dir) / "dev", clock=Clock(times))
    state = store.create(contract(tasks))
    return host, store, state["id"]


def run_cli(capsys, host, *argv):
    rc = main(list(argv), host)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def run_json(capsys, host, *argv):
    rc, out, err = run_cli(capsys, host, *argv, "--json")
    return rc, (json.loads(out) if out.strip() else {}), err


def time_line(capsys, host, run_id):
    rc, out, err = run_cli(capsys, host, "usage", run_id)
    assert rc == 0, err
    lines = out.splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith("attempts:"))
    return lines[index + 1]


def test_timing_example_with_open_attempt(capsys, tmp_path):
    # created 100; implementer 110 -> 140.6; checks at 150 (no attempt);
    # reviewer 200 -> 207.4; second implementer open since 300.
    host, store, run_id = make_run(
        tmp_path, [100, 110, 140.6, 150, 200, 207.4, 300],
        [task("t1", "a"), task("t2", "b")])
    patch = b"patch-bytes"
    store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    store.finish_attempt(run_id, "a1", "submitted", usage(), patch=patch)
    store.record_checks(run_id, "t1", hashlib.sha256(patch).hexdigest(), check_results())
    store.start_attempt(run_id, "t1", "reviewer", decision("p/rev", "fam-r"), 500)
    store.record_review(run_id, "a2", hashlib.sha256(patch).hexdigest(), "pass", [], usage())
    store.start_attempt(run_id, "t2", "implementer", decision(), 1000)

    rc, data, err = run_json(capsys, host, "usage", run_id)
    assert rc == 0, err
    assert data["timing"] == {"wallSeconds": pytest.approx(107.4),
                              "workerSeconds": {"implementer": pytest.approx(30.6),
                                                "reviewer": pytest.approx(7.4)}}
    assert time_line(capsys, host, run_id) == "time: wall=107s implementer=31s reviewer=7s"


def test_no_finished_attempt_is_unknown(capsys, tmp_path):
    host, store, run_id = make_run(tmp_path, [100, 110], [task("t1", "a")])
    store.start_attempt(run_id, "t1", "implementer", decision(), 1000)

    rc, data, err = run_json(capsys, host, "usage", run_id)
    assert rc == 0, err
    assert data["timing"] == {"wallSeconds": None, "workerSeconds": {}}
    assert time_line(capsys, host, run_id) == "time: unknown"

    # Aggregate usage (no RUN) is unchanged: no timing key and no time line.
    rc, aggregate, err = run_json(capsys, host, "usage")
    assert rc == 0, err
    assert "timing" not in aggregate
    rc, out, err = run_cli(capsys, host, "usage")
    assert rc == 0, err
    assert not any(line.startswith("time:") for line in out.splitlines())


def test_backwards_clock_for_one_attempt_counts_zero(capsys, tmp_path):
    # created 100; implementer 110 -> 90, failed.
    host, store, run_id = make_run(tmp_path, [100, 110, 90], [task("t1", "a")])
    store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    store.finish_attempt(run_id, "a1", "failed", usage(), failure="transport")

    rc, data, err = run_json(capsys, host, "usage", run_id)
    assert rc == 0, err
    assert data["timing"] == {"wallSeconds": 0, "workerSeconds": {"implementer": 0}}
    assert time_line(capsys, host, run_id) == "time: wall=0s implementer=0s"


def test_backwards_clock_for_whole_run_floors_wall_only(capsys, tmp_path):
    # created 100; implementer 90 -> 95, failed: the attempt took 5s, but the
    # latest finish precedes creation, so the wall time floors at 0.
    host, store, run_id = make_run(tmp_path, [100, 90, 95], [task("t1", "a")])
    store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    store.finish_attempt(run_id, "a1", "failed", usage(), failure="transport")

    rc, data, err = run_json(capsys, host, "usage", run_id)
    assert rc == 0, err
    assert data["timing"] == {"wallSeconds": 0, "workerSeconds": {"implementer": 5}}
    assert time_line(capsys, host, run_id) == "time: wall=0s implementer=5s"


def test_refused_attempt_counts_as_finished(capsys, tmp_path):
    # created 100; implementer 110 -> 125, refused.
    host, store, run_id = make_run(tmp_path, [100, 110, 125], [task("t1", "a")])
    store.start_attempt(run_id, "t1", "implementer", decision(), 1000)
    store.finish_attempt(run_id, "a1", "refused", usage())

    rc, data, err = run_json(capsys, host, "usage", run_id)
    assert rc == 0, err
    assert data["timing"] == {"wallSeconds": 25, "workerSeconds": {"implementer": 15}}
    assert time_line(capsys, host, run_id) == "time: wall=25s implementer=15s"
