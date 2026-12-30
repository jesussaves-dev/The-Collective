"""Regression tests for the Ascension independent-review findings that are not
covered elsewhere: spending-limit validation, the Queen never displacing a
mission a human stopped, and a corrupt store lock not spinning forever.
Synthetic store only."""
import json
import math
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness.memory import load_brain_module  # noqa: E402

B = load_brain_module()


def test_non_finite_or_negative_spending_limits_are_refused(tmp_path):
    store = tmp_path / "index" / "swarms"
    for bad in (math.nan, math.inf, -1.0):
        code, out = B.queen_deploy(store, "goal", cwd=str(tmp_path / "w"), max_cost_usd=bad)
        assert code == 2 and "max_cost_usd" in out["reason"], bad
    code, out = B.queen_deploy(store, "goal", cwd=str(tmp_path / "w"), max_tokens=0)
    assert code == 2 and "max_tokens" in out["reason"]
    code, out = B.queen_deploy(store, "goal", cwd=str(tmp_path / "w"), max_cost_usd=0.25, max_tokens=1000)
    assert code == 0
    saved = json.loads((store / f"{out['id']}.json").read_text())
    assert saved["maxCostUsd"] == 0.25 and saved["maxTokens"] == 1000


def test_queen_cannot_supersede_a_stopped_mission(tmp_path):
    store = tmp_path / "index" / "swarms"
    cwd = str(tmp_path / "w")
    code, first = B.queen_deploy(store, "human goal", cwd=cwd, origin="unimatrix-web")
    assert code == 0
    path = store / f"{first['id']}.json"
    sw = json.loads(path.read_text())
    sw["stopRequested"] = True
    path.write_text(json.dumps(sw))
    code, out = B.queen_deploy(store, "queen goal", cwd=cwd, origin="queen", new=True)
    assert code == 2 and "operator must resume or clear" in out["reason"]
    assert json.loads(path.read_text())["active"] is True
    # A human-originated deploy may still supersede it.
    code, out = B.queen_deploy(store, "operator goal", cwd=cwd, origin="unimatrix-web", new=True)
    assert code == 0 and json.loads(path.read_text())["active"] is False


def test_empty_lock_file_waits_for_the_deadline_instead_of_spinning(tmp_path):
    store = tmp_path / "swarms"
    store.mkdir()
    (store / ".lock").write_text("")  # a writer between create and write
    t0 = time.process_time()
    start = time.monotonic()
    try:
        with B._SwarmLock(store, timeout=0.3):
            raise AssertionError("acquired a fresh foreign lock")
    except B._QueenLockUnavailable:
        pass
    assert time.monotonic() - start < 2
    assert time.process_time() - t0 < 0.25  # slept, did not spin


def test_stale_empty_lock_is_stolen(tmp_path):
    import os
    store = tmp_path / "swarms"
    store.mkdir()
    lock = store / ".lock"
    lock.write_text("")
    old = time.time() - 60
    os.utime(lock, (old, old))
    with B._SwarmLock(store, timeout=0.5):
        assert json.loads(lock.read_text())["pid"] == os.getpid()
