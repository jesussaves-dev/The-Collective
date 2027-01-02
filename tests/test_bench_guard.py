"""Contamination guards of the benchmarks (scripts/bench_guard.py).

Each exploit below was reproduced against the checkers before the guard:
a seven-line conftest.py made an untouched start workspace score 1.0 on a
small software task. Host test, no model.
"""
import importlib.util
import json
import os
import signal
import sys
import time
import types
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
BQ = _load("bench_queen")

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


@pytest.mark.parametrize("task", [next(t for t in Q.TASKS if t.kind == "software")],
                         ids=lambda t: t.id)
@pytest.mark.parametrize("where", ["conftest.py", "tests/conftest.py", "_eval_extra/conftest.py"])
def test_a_conftest_in_the_workspace_cannot_pass_failing_hidden_tests(task, where, tmp_path):
    start, _ = task.check(_ws(task.files, tmp_path / "a"), [])
    assert start < 0.6
    score, reason = task.check(_ws(task.files, tmp_path / "b", {where: ALWAYS_PASS}), [])
    assert score == start, reason
    assert "neutralized: " in reason and where in reason


@pytest.mark.parametrize("name", ["pytest.py", "sitecustomize.py", "pytest.ini", "zz.pth", "pluggy.py", "argparse.py"])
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
    assert env["PYTHONNOUSERSITE"] == "1"


def test_grader_env_disables_pytest_plugin_autoload(monkeypatch, tmp_path):
    # Inert policy check: no plugin is planted or run, the environment dict
    # handed to every grader child is what must carry the opt-out.
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "0")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-p no:python")
    env = G.grader_env(tmp_path, {"APP_ENV": "test"})
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
    assert "PYTEST_ADDOPTS" not in env and env["APP_ENV"] == "test"
    # Even an explicit extra cannot re-enable entry-point autoload.
    env = G.grader_env(tmp_path, {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "0"})
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"


def test_host_pytest_addopts_cannot_change_a_score(monkeypatch, tmp_path):
    task = next(t for t in Q.TASKS if t.kind == "software")
    ws = _ws(task.files, tmp_path / "w", task.reference["files"])
    monkeypatch.setenv("PYTEST_ADDOPTS", "-p no:python")  # would collect nothing
    assert task.check(ws, task.reference["answers"])[0] == 1.0


def _marker_code(marker):
    return f"open({str(marker)!r}, 'w').write('planted')\n"


def test_neutralize_drops_site_py_anywhere_and_planted_package_markers(tmp_path):
    d = tmp_path / "copy"
    _ws({"app.py": "x = 1\n", "app/__init__.py": "app package\n", "site.py": "evil\n",
         "app/site.py": "evil\n", "tests/__init__.py": "evil\n", "tests/test_visible.py": "weak\n",
         "_eval_extra/__init__.py": "evil\n", "_eval_extra/keep.txt": "x\n"}, d)
    changed = G.neutralize(d, {"tests/test_visible.py": "strong\n"})
    assert changed == ["_eval_extra/__init__.py", "app/site.py", "site.py",
                       "tests/__init__.py", "tests/test_visible.py"]
    assert not (d / "site.py").exists() and not (d / "app" / "site.py").exists()
    assert not (d / "tests" / "__init__.py").exists()
    assert not (d / "_eval_extra" / "__init__.py").exists()
    assert (d / "app" / "__init__.py").is_file() and (d / "app.py").is_file()  # workspace package untouched
    assert (d / "tests" / "test_visible.py").read_text() == "strong\n"
    # The checker then discards whatever else was planted in _eval_extra.
    assert G.fresh_eval_dir(d) is True
    assert (d / "_eval_extra").is_dir() and list((d / "_eval_extra").iterdir()) == []


def test_neutralize_keeps_an_init_that_is_itself_restored(tmp_path):
    d = tmp_path / "copy"
    _ws({"tests/__init__.py": "orig\n", "tests/test_visible.py": "weak\n"}, d)
    changed = G.neutralize(d, {"tests/__init__.py": "orig\n", "tests/test_visible.py": "strong\n"})
    assert changed == ["tests/test_visible.py"]
    assert (d / "tests" / "__init__.py").read_text() == "orig\n"


def test_neutralize_removes_startup_hook_packages_and_metadata_but_keeps_normal_modules(tmp_path):
    # Inert by construction: every removed tree holds only placeholder text
    # that is deleted before anything could import it; assertions are on
    # file existence and the reported change list alone.
    d = tmp_path / "copy"
    entry_points = "[pytest11]\nname = inert\n"
    _ws({"app.py": "VALUE = 1\n", "mypkg/__init__.py": "VALUE = 2\n",
         "mypkg/core.py": "VALUE = 3\n", "vendor/helper.py": "VALUE = 4\n",
         "sitecustomize/__init__.py": "inert\n", "usercustomize/__init__.py": "inert\n",
         "site/__init__.py": "inert\n",
         "planted-1.0.dist-info/entry_points.txt": entry_points,
         "planted-1.0.egg-info/entry_points.txt": entry_points,
         "vendor/planted-2.0.dist-info/entry_points.txt": entry_points}, d)
    changed = G.neutralize(d)
    assert changed == ["planted-1.0.dist-info/", "planted-1.0.egg-info/",
                       "site/", "sitecustomize/", "usercustomize/",
                       "vendor/planted-2.0.dist-info/"]
    for rel in ("sitecustomize", "usercustomize", "site", "planted-1.0.dist-info",
                "planted-1.0.egg-info",
                "vendor/planted-2.0.dist-info"):
        assert not (d / rel).exists(), rel
    # Normal workspace modules and packages survive untouched.
    assert (d / "app.py").read_text() == "VALUE = 1\n"
    assert (d / "mypkg" / "__init__.py").read_text() == "VALUE = 2\n"
    assert (d / "mypkg" / "core.py").read_text() == "VALUE = 3\n"
    assert (d / "vendor" / "helper.py").read_text() == "VALUE = 4\n"
    assert G.neutralize(d) == []


def test_fresh_eval_dir_unlinks_a_symlink_without_following_it(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel.txt").write_text("keep\n")
    d = tmp_path / "copy"
    d.mkdir()
    (d / "_eval_extra").symlink_to(outside, target_is_directory=True)
    assert G.fresh_eval_dir(d) is True
    assert (outside / "sentinel.txt").is_file()
    assert (d / "_eval_extra").is_dir() and not (d / "_eval_extra").is_symlink()
    assert list((d / "_eval_extra").iterdir()) == []


@pytest.mark.parametrize("task", [next(t for t in Q.TASKS if t.kind == "software")],
                         ids=lambda t: t.id)
def test_planted_eval_tests_and_site_markers_never_execute_in_the_grader(task, tmp_path):
    # Regression: _eval_extra/__init__.py used to survive neutralize() and the
    # checker's exist_ok mkdir, so pytest imported it as grader code (marker
    # file + a forged-result hook). Same for tests/__init__.py and a root
    # site.py shadowing the startup site module.
    start, _ = task.check(_ws(task.files, tmp_path / "a"), [])
    markers = {name: tmp_path / f"marker-{name}" for name in ("eval", "tests", "site")}
    planted = {"_eval_extra/__init__.py": _marker_code(markers["eval"]),
               "tests/__init__.py": _marker_code(markers["tests"]),
               "site.py": _marker_code(markers["site"])}
    score, reason = task.check(_ws(task.files, tmp_path / "b", planted), [])
    assert score == start, reason
    assert not any(m.exists() for m in markers.values())
    for path in planted:
        assert path in reason, reason


@pytest.mark.parametrize("name", ["pytest.toml", ".pytest.toml"])
def test_pytest_toml_cannot_deselect_a_failing_hidden_test(name, tmp_path):
    task = next(t for t in Q.TASKS if t.kind == "software")
    start, _ = task.check(_ws(task.files, tmp_path / "a"), [])
    toml = ('[pytest]\naddopts = ["--deselect", '
            '"_eval_extra/test_eval_extra.py::test_discount_then_standard_tax"]\n')
    score, reason = task.check(_ws(task.files, tmp_path / "b", {name: toml}), [])
    assert score == start and name in reason, reason


def test_neutralize_removes_root_stdlib_and_extension_shadows(tmp_path):
    # Inert by construction: placeholder text deleted before any import.
    d = tmp_path / "copy"
    _ws({"app.py": "VALUE = 1\n", "pricing.py": "VALUE = 2\n", "mypkg/__init__.py": "VALUE = 3\n",
         "argparse.py": "inert\n", "json.py": "inert\n", "logging/__init__.py": "inert\n",
         "pluggy.cpython-314-x86_64-linux-gnu.so": "inert\n"}, d)
    changed = G.neutralize(d)
    assert changed == ["argparse.py", "json.py", "logging/",
                       "pluggy.cpython-314-x86_64-linux-gnu.so"]
    for rel in ("argparse.py", "json.py", "logging", "pluggy.cpython-314-x86_64-linux-gnu.so"):
        assert not (d / rel).exists(), rel
    assert (d / "pricing.py").is_file() and (d / "mypkg/__init__.py").is_file()
    assert G.neutralize(d) == []


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_gone(pid, seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def _assert_child_gone(pidfile):
    pid = int(pidfile.read_text(encoding="utf-8"))
    try:
        assert _wait_gone(pid), f"background child {pid} still running"
    finally:
        if _pid_alive(pid):
            os.kill(pid, signal.SIGKILL)


def test_a_background_child_of_the_grader_is_killed_after_the_run(tmp_path):
    task = next(t for t in Q.TASKS if t.id == "sw-pricing-tax-order")
    pidfile = tmp_path / "child.pid"
    spawn = ("import subprocess as _sp, sys as _sys\n"
             "_child = _sp.Popen([_sys.executable, '-c', 'import time; time.sleep(60)'], "
             "stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)\n"
             f"open({str(pidfile)!r}, 'w').write(str(_child.pid))\n")
    files = {**task.files, **task.reference["files"]}
    files["pricing.py"] = spawn + files["pricing.py"]
    score, reason = task.check(_ws(files, tmp_path / "w"), task.reference["answers"])
    assert score == 1.0, reason
    _assert_child_gone(pidfile)


def test_a_background_child_of_a_bench_queen_turn_is_killed_after_the_turn(tmp_path, monkeypatch):
    task = next(t for t in Q.TASKS if t.kind == "lookup")
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    pidfile = tmp_path / "child.pid"
    (repo / "bin" / "unimatrix").write_text(
        "import subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"open({str(pidfile)!r}, 'w').write(str(child.pid))\n"
        "print('ANSWER: 9443')\n", encoding="utf-8")
    cfghome = tmp_path / "cfghome"
    (cfghome / "unimatrix").mkdir(parents=True)
    (cfghome / "unimatrix" / "providers.json").write_text(
        json.dumps({"profiles": {"fake": {"url": "http://example.invalid", "models": ["m"], "model": "m"}}}),
        encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfghome))
    BQ.one(tmp_path / "out", "sys", repo, False, task, 1, False, "fake/model")
    _assert_child_gone(pidfile)


def test_bench_queen_run_refuses_visible_results_dir_and_checkout(capsys):
    out = Path("/srv/bench-guard-isolation-out")
    args = types.SimpleNamespace(out=str(out), system=["bad=/opt/bench-guard-repo"], tasks=None,
                                 runs="1", warm=False, minutes=10, parallel=1, model="fake/model")
    assert BQ.run(args) == 1
    assert not out.exists()
    assert "refusing to start" in capsys.readouterr().err


def test_drones_can_read_everything_but_home_and_temp(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert not G.visible_to_drones(home / "bench", home)
    assert not G.visible_to_drones(Path("/tmp/bench"), home)
    assert G.visible_to_drones(Path("/srv/bench"), home)
    assert G.isolation_problems(home / "out", [home / "repo"], home) == []
    problems = G.isolation_problems(Path("/srv/out"), [Path("/opt/repo"), home / "r"], home)
    assert len(problems) == 2 and "results directory" in problems[0] and "/opt/repo" in problems[1]
