"""Regression tests for the third independent review of the Queen lifecycle
(round 3: early auditor, approval prompt, stopped-mission replacement, reaper
pid reuse, Claude mode link allowlist). Synthetic drones and a temporary
store: a SIMULATION, no model, no network."""
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from test_queen_lifecycle_fixes import hub, _load, _tasks, LOOK  # noqa: E402,F401


# -- R3-1: an auditor that ran before the builder reviewed none of its work -----

def _mark(hub, sid, **by_task):
    with hub.brain._SwarmLock(hub.store):
        sw = hub.brain._load_swarm(hub.store, sid)
        for tid, fields in by_task.items():
            _w, t = hub.brain._find_task(sw, tid)
            t.update(fields)
        sw["currentWave"] = len(sw["waves"])
        hub.brain._save_swarm(hub.store, sw)


EARLY = [{"tasks": [{"id": "a0", "role": "auditor", "title": "review the current code"}]},
         {"tasks": [{"id": "b1", "role": "builder", "title": "edit code"}]}]


def test_an_auditor_of_an_earlier_wave_does_not_cover_a_later_builder(hub):
    code, out = hub.deploy("M1", EARLY, origin="queen")
    assert code == 0, out
    sid = out["id"]
    _mark(hub, sid, a0={"status": "done", "result": "ok", "finishedAt": "2027-01-01T00:00:00+00:00"},
          b1={"status": "done", "attempts": 1, "result": "edited src/a.py",
              "startedAt": "2027-01-01T00:00:01+00:00", "finishedAt": "2027-01-01T00:00:02+00:00"})
    assert hub.brain._queen_unaudited(_load(hub, sid)) == ["b1"]
    reason, _ = hub.brain.queen_hold(hub.store, str(hub.workspace))
    assert reason and "b1" in reason, reason
    code, out2 = hub.deploy("M2", LOOK, origin="queen")
    assert code == 2 and "b1" in out2["reason"], out2
    assert "Superseded" not in str(_load(hub, sid).get("lastCheckpoint"))


def test_an_early_auditor_does_not_cover_a_builder_the_queen_stopped(hub):
    code, out = hub.deploy("M1", EARLY, origin="queen")
    sid = out["id"]
    _mark(hub, sid, a0={"status": "done", "result": "ok"},
          b1={"status": "pending", "attempts": 1, "startedAt": "2027-01-01T00:00:00+00:00", "interrupted": True})
    hub.brain.queen_stop(hub.store, sid, "correcting the plan", by="queen")
    reason, replaces = hub.brain.queen_hold(hub.store, str(hub.workspace))
    assert reason and "b1" in reason and replaces is None, reason


def test_a_later_auditor_that_finished_before_the_builders_rerun_does_not_cover_it(hub):
    code, out = hub.deploy("M1", [{"tasks": [{"id": "b1", "role": "builder", "title": "edit"}]},
                                  {"tasks": [{"id": "a1", "role": "auditor", "title": "review"}]}], origin="queen")
    sid = out["id"]
    _mark(hub, sid, a1={"status": "done", "result": "ok", "finishedAt": "2027-01-01T00:00:05+00:00"},
          b1={"status": "done", "attempts": 2, "result": "edited again",
              "startedAt": "2027-01-01T00:00:06+00:00", "finishedAt": "2027-01-01T00:00:07+00:00"})
    assert hub.brain._queen_unaudited(_load(hub, sid)) == ["b1"]


def test_a_later_auditor_that_finished_after_the_builder_still_covers_it(hub):
    code, out = hub.deploy("M1", [{"tasks": [{"id": "b1", "role": "builder", "title": "edit"}]},
                                  {"tasks": [{"id": "a1", "role": "auditor", "title": "review"}]}], origin="queen")
    sid = out["id"]
    _mark(hub, sid, b1={"status": "done", "attempts": 1, "result": "edited",
                        "startedAt": "2027-01-01T00:00:01+00:00", "finishedAt": "2027-01-01T00:00:02+00:00"},
          a1={"status": "done", "result": "ok", "finishedAt": "2027-01-01T00:00:05+00:00"})
    assert hub.brain._queen_unaudited(_load(hub, sid)) == []
    # Old records without timestamps: wave order alone decides.
    _mark(hub, sid, b1={"startedAt": None, "finishedAt": None}, a1={"finishedAt": None})
    assert hub.brain._queen_unaudited(_load(hub, sid)) == []
