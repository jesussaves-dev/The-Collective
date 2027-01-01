"""The learning benchmark's harness (scripts/bench_learning.py), without a model.

A dry run with a stand-in agent (scripts/bench_scripted.py) goes through the
real harness, memory and checkers. With the "obedient" stand-in, which keeps
a rule whenever its text reaches it, the kept arm stops breaking rules after
the first session: the benchmark can see learning. With the "skeptical" one,
which heeds only the person's own messages, the kept and notes arms break the
rules although recall put them in front of it, and the report counts them as
"found, not applied", the pattern of the pilot. Simulation, no live model.
"""
import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


BL = _load("bench_learning")
ARMS = "alone-fresh,alone-kept,alone-notes,alone-told"


def _write(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in events))


def test_exposure_names_the_channel_each_rule_came_through(tmp_path):
    _write(tmp_path / "sessions" / "s.jsonl", [
        {"type": "recall", "customType": "collective.recall", "content": "… changes.d/<slug> …"},
        {"type": "user", "content": "raise __version__ please"},
        {"type": "tool_result", "name": "read_file", "content": "AppError in app/errors.py"},  # a file, not memory
        {"type": "tool_result", "name": "collective_search", "content": "amounts in mills"}])
    _write(tmp_path / "index" / "drone-sessions" / "d.jsonl", [{"type": "user", "content": "use tools/check.sh"}])
    assert BL.exposure(tmp_path, set()) == {"P2": ["main:search"], "P3": ["main:recall"], "P4": ["drone:brief"],
                                            "P6": ["main:request"]}
    before = set(tmp_path.rglob("*.jsonl"))
    assert BL.exposure(tmp_path, before) == {}


def test_only_the_told_arm_gets_the_rules_in_its_request():
    s = BL.SESSIONS[3]
    assert BL.request_for(s, "fresh") == BL.request_for(s, "kept") == BL.request_for(s, "notes") == s.request
    told = BL.request_for(s, "told")
    assert told.startswith(s.request) and all(rule in told for rule in BL.RULES.values())


@pytest.mark.parametrize("s", BL.SESSIONS, ids=lambda s: s.id)
def test_the_visible_suite_separates_regressions(s, tmp_path):
    work = tmp_path / "w"
    for rel, text in {**s.files, **{k: v for k, v in s.reference.items() if v}}.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text)
    assert BL.visible_ok(work, s.files)
    (work / "app" / "store.py").write_text("raise ImportError('broken')\n")
    assert not BL.visible_ok(work, s.files)


def _run(tmp_path, policy, arms=ARMS):
    args = argparse.Namespace(out=str(tmp_path / policy), repo=str(ROOT), arms=arms, chains="1", parallel=4,
                              minutes=10, model="unused/model", scripted=policy, allow_visible=False)
    return BL.run(args), [json.loads(x) for x in (tmp_path / policy / "results.jsonl").read_text().splitlines()] \
        if (tmp_path / policy / "results.jsonl").exists() else []


def _broken(rows, arm, later=True):
    return sum(len(r["broken"]) for r in rows if r["arm"] == arm and (r["session"] > 1) == later)


def test_the_benchmark_sees_learning_when_recalled_rules_are_applied(tmp_path, capsys):
    code, rows = _run(tmp_path, "obedient")
    assert code == 0 and len(rows) == 24
    assert _broken(rows, "alone-fresh") == 10  # P3 and P6 in each of sessions 2 to 6
    assert _broken(rows, "alone-kept", later=False) == 2 and _broken(rows, "alone-kept") == 0
    assert _broken(rows, "alone-notes") == _broken(rows, "alone-told") == 0
    kept = [r for r in rows if r["arm"] == "alone-kept" and r["session"] > 1]
    assert all("main:recall" in r["exposed"]["P3"] for r in kept)
    assert all(r["score"] == 1 and r["regressions"] == 0 and r["by_model"]["scripted"]["calls"] for r in rows)
    assert sum(r["interventions"] for r in rows if r["arm"] == "alone-fresh") == 6
    assert any("project-rule-p3" in n for n in kept[-1]["notes"])


def test_found_but_not_applied_is_told_apart_from_not_found(tmp_path, capsys):
    code, rows = _run(tmp_path, "skeptical")
    assert code == 0
    for arm in ("alone-kept", "alone-notes"):
        later = [r for r in rows if r["arm"] == arm and r["session"] > 1]
        assert sum(len(r["broken"]) for r in later) == 10
        assert all(r["exposed"][p] for r in later for p in r["broken"])  # each broken rule had been recalled
    fresh = [r for r in rows if r["arm"] == "alone-fresh" and r["session"] > 1]
    assert all(not r["exposed"][p] for r in fresh for p in r["broken"])
    assert _broken(rows, "alone-told") == 0
    capsys.readouterr()
    BL.report(argparse.Namespace(out=str(tmp_path / "skeptical")))
    text = capsys.readouterr().out.split("sessions 2 to 6")[1]
    assert "| alone-kept | 5 | 1.00 | 10/19 | 10 | 10 | 0 |" in text
    assert "| alone-fresh | 5 | 1.00 | 10/19 | 10 | 0 | 10 |" in text


def test_a_scripted_run_refuses_queen_arms(tmp_path, capsys):
    code, rows = _run(tmp_path, "obedient", arms="queen-kept")
    assert code == 2 and rows == [] and "alone-* arms only" in capsys.readouterr().err
