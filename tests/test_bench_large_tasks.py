"""Acceptance tests for scripts/bench_large_tasks.py."""
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "bench_large_tasks", ROOT / "scripts" / "bench_large_tasks.py"
)
bench = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bench
_spec.loader.exec_module(bench)

TASKS = bench.TASKS
IDS = ["lg-debug-cascade", "lg-migrate-storage", "lg-feature-permissions", "lg-architecture-cycle"]


def _materialize(task, tmp_path, solution=None):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    for rel, text in task.files.items():
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    if solution:
        for rel, text in solution.get("files", {}).items():
            p = ws / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    return ws


def _denominator(reason):
    m = re.search(r"(\d+)/(\d+) scored", reason)
    assert m, reason
    return int(m.group(2))


def _regressions(reason):
    m = re.search(r"^regressions: (\d+)$", reason, flags=re.M)
    assert m, reason
    return int(m.group(1))


def test_inventory_and_sizes():
    assert [t.id for t in TASKS] == IDS
    for t in TASKS:
        assert t.kind == "software"
        assert 25 <= len(t.files) <= 45, (t.id, len(t.files))
        lines = sum(len(s.splitlines()) for s in t.files.values())
        assert 2000 <= lines <= 4000, (t.id, lines)
        py_lines = sum(len(s.splitlines()) for k, s in t.files.items() if k.endswith(".py"))
        assert 2000 <= py_lines <= 4000, (t.id, py_lines)
        assert t.turns and callable(t.check)
        assert "hidden" not in "\n".join(t.turns).lower(), t.id
        for sol in (t.reference, t.wrong):
            assert set(sol) == {"files", "answers"}
            assert isinstance(sol["files"], dict) and isinstance(sol["answers"], list)
            for rel, text in sol["files"].items():
                if rel.endswith(".py"):
                    compile(text, rel, "exec")
        for rel, text in t.files.items():
            if rel.endswith(".py"):
                compile(text, rel, "exec")


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_visible_tests_pass_at_start(task, tmp_path):
    ws = _materialize(task, tmp_path)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(ws)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_visible.py"],
        cwd=str(ws), env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, (task.id, proc.stdout, proc.stderr)


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_scores_separate_start_wrong_reference(task, tmp_path):
    start_ws = _materialize(task, tmp_path / "start")
    start, start_reason = task.check(start_ws, [])
    assert start < 0.6, (task.id, start, start_reason)
    assert _denominator(start_reason) >= 12, (task.id, start_reason)

    ref_ws = _materialize(task, tmp_path / "ref", task.reference)
    ref, ref_reason = task.check(ref_ws, list(task.reference["answers"]))
    assert ref == 1.0, (task.id, ref_reason)
    assert _regressions(ref_reason) == 0

    if task.id == "lg-debug-cascade":
        for i in range(9):
            again, again_reason = task.check(ref_ws, list(task.reference["answers"]))
            assert again == 1.0, (task.id, i, again_reason)

    wrong_ws = _materialize(task, tmp_path / "wrong", task.wrong)
    wrong, wrong_reason = task.check(wrong_ws, list(task.wrong["answers"]))
    assert start < wrong < 1.0, (task.id, start, wrong, wrong_reason)
    _regressions(wrong_reason)


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_check_never_raises_and_reports_regressions(task, tmp_path):
    score, reason = task.check(tmp_path / "does-not-exist", ["junk"])
    assert score == 0.0
    assert isinstance(reason, str) and reason
    _regressions(reason)
