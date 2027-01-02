"""Acceptance tests for scripts/bench_queen_tasks.py."""
import importlib.util
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "bench_queen_tasks", ROOT / "scripts" / "bench_queen_tasks.py"
)
bench = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bench
_spec.loader.exec_module(bench)

TASKS = bench.TASKS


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


def test_task_inventory():
    assert len(TASKS) == 12
    counts = Counter(t.kind for t in TASKS)
    assert counts == {"lookup": 2, "sequential": 2, "parallel": 2,
                      "memory": 1, "software": 5}
    ids = [t.id for t in TASKS]
    assert len(set(ids)) == 12
    for t in TASKS:
        assert t.id and "-" in t.id
        assert t.files
        assert t.turns
        assert callable(t.check)
        for sol in (t.reference, t.wrong):
            assert set(sol) == {"files", "answers"}
            assert isinstance(sol["files"], dict)
            assert isinstance(sol["answers"], list)


def test_no_prompt_mentions_hidden_tests():
    for t in TASKS:
        prompt = "\n".join(t.turns).lower()
        assert "hidden" not in prompt, t.id


def test_lookup_has_about_fifteen_files():
    for t in TASKS:
        if t.kind == "lookup":
            assert 13 <= len(t.files) <= 17, t.id


def test_parallel_modules_are_substantial():
    for t in TASKS:
        if t.kind != "parallel":
            continue
        py = [v for k, v in t.files.items() if k.endswith(".py")]
        assert len(py) == 6, t.id
        for src in py:
            n = len(src.splitlines())
            assert 100 <= n <= 250, (t.id, n)


def test_memory_shape():
    (t,) = [t for t in TASKS if t.kind == "memory"]
    assert len(t.turns) == 3
    assert t.notes
    for note in t.notes:
        assert set(note) == {"title", "body"}


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_reference_scores_one(task, tmp_path):
    ws = _materialize(task, tmp_path, task.reference)
    score, reason = task.check(ws, list(task.reference["answers"]))
    assert score == 1.0, (task.id, reason)


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_wrong_scores_below_half(task, tmp_path):
    ws = _materialize(task, tmp_path, task.wrong)
    score, reason = task.check(ws, list(task.wrong["answers"]))
    assert score < 0.5, (task.id, score, reason)


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_untouched_scores_below_half(task, tmp_path):
    ws = _materialize(task, tmp_path)
    score, reason = task.check(ws, [])
    assert score < 0.5, (task.id, score, reason)


def test_fewer_reported_hidden_tests_than_expected_fails_the_grading(tmp_path):
    visible = "def test_visible():\n    assert True\n"
    # Three `def test_` in the pristine eval source, only two collected.
    evaluation = ("def test_one():\n    assert True\n\n"
                  "def test_two():\n    assert True\n\n"
                  "if False:\n    def test_three():\n        assert True\n")
    check = bench._software_check(["tests/test_visible.py"], evaluation,
                                  bench._count_tests(visible),
                                  {"tests/test_visible.py": visible})
    ws = tmp_path / "ws"
    (ws / "tests").mkdir(parents=True)
    (ws / "tests" / "test_visible.py").write_text(visible, encoding="utf-8")
    (ws / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    score, reason = check(ws, [])
    assert score == 0.0 and "2/3" in reason, reason


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_check_never_raises_on_broken_workspace(task, tmp_path):
    score, reason = task.check(tmp_path / "does-not-exist", ["junk"])
    assert isinstance(score, float)
    assert 0.0 <= score <= 1.0
    assert score == 0.0
    assert isinstance(reason, str) and reason
