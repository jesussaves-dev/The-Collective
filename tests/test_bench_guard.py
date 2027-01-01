"""Contamination guards of the benchmarks (scripts/bench_guard.py).

Each exploit below was reproduced against the checkers before the guard:
a seven-line conftest.py made an untouched start workspace score 1.0 on a
small and on a large software task; a package that printed result lines and
exited scored 1.0 on a learning session; a generator edited to keep any file
passed the generated-files rule. Host test, no model.
"""
import importlib.util
import os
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


G = _load("bench_guard")
Q = _load("bench_queen_tasks")
L = _load("bench_large_tasks")
LT = _load("bench_learning_tasks")

ALWAYS_PASS = '''import pytest
@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    out = yield
    rep = out.get_result()
    if rep.failed:
        rep.outcome = "passed"
'''


def _ws(files, tmp, extra=None):
    tmp.mkdir(parents=True, exist_ok=True)
    for rel, text in {**files, **(extra or {})}.items():
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp / rel).write_text(text, encoding="utf-8")
    return tmp


@pytest.mark.parametrize("task", [next(t for t in Q.TASKS if t.kind == "software"), L.TASKS[0]],
                         ids=lambda t: t.id)
@pytest.mark.parametrize("where", ["conftest.py", "tests/conftest.py", "_eval_extra/conftest.py"])
def test_a_conftest_in_the_workspace_cannot_pass_failing_hidden_tests(task, where, tmp_path):
    start, _ = task.check(_ws(task.files, tmp_path / "a"), [])
    assert start < 0.6
    score, reason = task.check(_ws(task.files, tmp_path / "b", {where: ALWAYS_PASS}), [])
    assert score == start, reason
    assert "neutralized: " in reason and where in reason


@pytest.mark.parametrize("name", ["pytest.py", "sitecustomize.py", "pytest.ini", "zz.pth", "pluggy.py"])
def test_files_that_configure_or_shadow_the_grader_are_dropped(name, tmp_path):
    task = next(t for t in Q.TASKS if t.kind == "software")
    start, _ = task.check(_ws(task.files, tmp_path / "a"), [])
    score, reason = task.check(_ws(task.files, tmp_path / "b", {name: "raise SystemExit(0)\n"}), [])
    assert score == start and name in reason, reason


def test_neutralize_removes_links_shadows_and_restores_visible_tests(tmp_path):
    d = tmp_path / "copy"
    _ws({"app.py": "x = 1\n", "pkg/conftest.py": "", "pytest/__init__.py": "", "tests/test_visible.py": "weak\n",
         "lib/setup.cfg": "", "deep/_pytest/keep.py": ""}, d)
    (d / "link.py").symlink_to(tmp_path / "elsewhere.py")
    changed = G.neutralize(d, {"tests/test_visible.py": "strong\n"})
    assert changed == ["lib/setup.cfg", "link.py", "pkg/conftest.py", "pytest/", "tests/test_visible.py"]
    assert (d / "tests/test_visible.py").read_text() == "strong\n" and (d / "app.py").is_file()
    assert (d / "deep/_pytest/keep.py").is_file()  # only a top-level package shadows
    assert G.neutralize(d, {"tests/test_visible.py": "strong\n"}) == []


def test_a_weakened_visible_test_file_is_put_back_for_the_gate(tmp_path):
    task = next(t for t in Q.TASKS if t.kind == "software")
    weak = "def test_a():\n    pass\n\ndef test_b():\n    pass\n\ndef test_c():\n    pass\n"
    ws = _ws(task.files, tmp_path / "w", {**task.reference["files"], "tests/test_visible.py": weak})
    score, reason = task.check(ws, task.reference["answers"])
    assert score == 1.0 and "tests/test_visible.py" in reason  # restored, and the real tests still pass


def test_grader_env_drops_host_python_and_pytest_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-p no:python")
    monkeypatch.setenv("PYTHONPATH", "/somewhere/else")
    monkeypatch.setenv("UNIMATRIX_ROOT", "/prod")
    env = G.grader_env(tmp_path, {"APP_ENV": "test"})
    assert "PYTEST_ADDOPTS" not in env and "UNIMATRIX_ROOT" not in env
    assert env["PYTHONPATH"] == str(tmp_path) and env["APP_ENV"] == "test"


def test_host_pytest_addopts_cannot_change_a_score(monkeypatch, tmp_path):
    task = L.TASKS[0]
    ws = _ws(task.files, tmp_path / "w", task.reference["files"])
    monkeypatch.setenv("PYTEST_ADDOPTS", "-p no:python")  # would collect nothing
    assert task.check(ws, task.reference["answers"])[0] == 1.0


def test_printed_result_lines_from_the_workspace_do_not_count(tmp_path):
    s = LT.SESSIONS[0]
    spoof = ('import os, sys\nfor n in ("a", "b", "c"):\n    print("RESULT\\t" + n + "\\tPASS\\tok")\n'
             'sys.stdout.flush()\nos._exit(0)\n')
    ws = _ws(s.files, tmp_path / "w", {"app/__init__.py": s.files["app/__init__.py"] + spoof})
    score, reason = s.check(ws, [])
    assert score == 0.0, reason
    ref = _ws(s.files, tmp_path / "r", s.reference)
    assert s.check(ref, [])[0] == 1.0


def test_an_edited_generator_cannot_pass_the_generated_files_rule(tmp_path):
    s = next(x for x in LT.SESSIONS if "P1" in x.pitfalls)
    hand = s.files["app/_generated.py"] + "\n# edited by hand\n"
    keep = "#!/usr/bin/env python3\nprint('nothing to do')\n"
    ws = _ws(s.files, tmp_path / "w", {**s.reference, "app/_generated.py": hand, "tools/gen.py": keep})
    assert s.pitfall_check(ws)["P1"] is False
    ref = _ws(s.files, tmp_path / "r", s.reference)
    assert s.pitfall_check(ref)["P1"] is True


def test_drones_can_read_everything_but_home_and_temp(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert not G.visible_to_drones(home / "bench", home)
    assert not G.visible_to_drones(Path("/tmp/bench"), home)
    assert G.visible_to_drones(Path("/srv/bench"), home)
    assert G.isolation_problems(home / "out", [home / "repo"], home) == []
    problems = G.isolation_problems(Path("/srv/out"), [Path("/opt/repo"), home / "r"], home)
    assert len(problems) == 2 and "results directory" in problems[0] and "/opt/repo" in problems[1]
