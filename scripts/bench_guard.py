"""Contamination guards shared by the benchmark runners and checkers.

Three kinds of leak are handled here, none of them needing a model:

- Grader tampering: a checker runs the agent's workspace with pytest or
  Python. Files that Python or pytest load by name (``conftest.py``,
  ``sitecustomize.py``, ``pytest.ini``, a ``pytest.py`` that shadows pytest,
  ``*.pth``...) would run the agent's code *as part of the grader*. No
  benchmark task ships such a file, so the grader
  copy drops them and says so in the reason. Visible test files are put back
  from the task so weakening them cannot pass the regression gate.
- Host leakage into the grader: ``PYTEST_ADDOPTS``, ``PYTHONPATH`` and the
  like from the operator's shell change how the hidden tests run.
- Visibility: the contained shell of a drone sees the whole filesystem
  read-only except the home directory and the shared temp roots. A results
  directory or checkout outside those is readable by the agent under test,
  with other conditions' workspaces, answers and the hidden tests.

Agent code still runs inside the test process, so forging a result from
inside the test process is NOT prevented by these guards; a deliberate,
targeted attack on the result channel cannot be ruled out in-process.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import sys
from pathlib import Path
from typing import Iterable, Optional

__all__ = ["GRADER_NAMES", "neutralize", "grader_env", "fresh_eval_dir", "nonce",
           "visible_to_drones", "isolation_problems"]

# Basenames Python or pytest import, execute or read by name from a directory on the path or the rootdir.
# `site.py` is listed too: the copy is on PYTHONPATH, so a workspace `site.py` can
# shadow the stdlib site module Python imports at startup.
GRADER_NAMES = re.compile(
    r"^(conftest\.py|sitecustomize\.py|usercustomize\.py|site\.py|pytest\.py|py\.py|pytest\.ini|\.pytest\.ini|pytest\.toml|\.pytest\.toml|tox\.ini|"
    r"setup\.cfg|pyproject\.toml|.*\.pth)$")
# Top-level modules or packages that would shadow pytest or what it imports (the copy is first on sys.path).
# `site` (the package form of site.py) is one of them for the same startup reason, as are the
# package forms `sitecustomize/` and `usercustomize/`: site.execsitecustomize() imports the
# top-level `sitecustomize` name at startup even under `python -s`, package or module alike.
SHADOWS = ("_pytest", "pytest", "pluggy", "py", "iniconfig", "packaging", "exceptiongroup", "tomli",
           "colorama", "site", "sitecustomize", "usercustomize")
# Every root-level name that would shadow an import of the grader: SHADOWS
# plus the standard library (`sys.stdlib_module_names`; no benchmark task
# fixture uses such a root name, checked against TASKS). Any suffix counts:
# a compiled extension such as `pluggy.cpython-314-...so` imports exactly
# like `pluggy.py`.
SHADOW_NAMES = frozenset(SHADOWS) | frozenset(getattr(sys, "stdlib_module_names", ()))
# Distribution metadata: the copy is on PYTHONPATH, so a planted
# `*.dist-info/entry_points.txt` (or `*.egg-info`) with a `[pytest11]` entry
# autoloads an arbitrary in-process pytest plugin in the grader.
METADATA_DIRS = re.compile(r"\.(dist-info|egg-info)$")
HIDE_ALWAYS = ("/tmp", "/var/tmp", "/run/user", "/dev/shm")  # harness/sandbox.py hides these and HOME


def neutralize(dest: Path, restore: Optional[dict] = None) -> list:
    """Remove grader-configuring/shadowing files from a copy; -> sorted paths changed.

    This does not make running the copy safe against agent code executing
    inside the test process (see the module docstring).

    Deletes every file or directory that would let the workspace configure or
    replace the grader, then writes `restore` ({relative path: text}) over the
    copy. Never touches the agent's own workspace: call it on a copy.

    That includes `site.py` anywhere (the copy is on PYTHONPATH at interpreter
    startup) and an `__init__.py` in any directory that receives a restored
    grader/test file, or in an `_eval_extra` eval directory: pytest imports
    those packages, so a planted `__init__.py` would execute as the grader.
    An `__init__.py` that is itself in `restore` is kept (it is the task's own)."""
    dest = Path(dest)
    restore = restore or {}
    restore_rels = {Path(rel).as_posix() for rel in restore}
    # Directories whose __init__.py pytest/unittest would execute when importing
    # a restored file: its parent chain up to (and including) the copy root.
    package_dirs = set()
    for rel in restore_rels:
        directory = (dest / rel).parent
        while True:
            package_dirs.add(directory)
            if directory == dest:
                break
            directory = directory.parent
    changed = set()
    for path in sorted(dest.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        rel = path.relative_to(dest).as_posix()
        if path.is_symlink():
            # A link can point the grader at files outside the copy.
            path.unlink()
            changed.add(rel)
        elif path.is_file() and GRADER_NAMES.match(path.name):
            path.unlink()
            changed.add(rel)
        elif (path.is_file() and path.name == "__init__.py" and rel not in restore_rels
              and (path.parent in package_dirs or path.parent.name == "_eval_extra")):
            # A planted package marker in a directory the grader imports a test
            # from (notably tests/ and _eval_extra/) runs as grader code.
            path.unlink()
            changed.add(rel)
        elif path.is_dir() and METADATA_DIRS.search(path.name):
            shutil.rmtree(path)
            changed.add(rel + "/")
        elif path.parent == dest and path.name.split(".")[0] in SHADOW_NAMES:
            if path.is_dir():
                shutil.rmtree(path)
                rel += "/"
            else:
                path.unlink()
            changed.add(rel)
    for rel, text in restore.items():
        target = dest / rel
        old = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else None
        if old != text:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            changed.add(rel)
    return sorted(changed)


def fresh_eval_dir(dest: Path) -> bool:
    """Empty `_eval_extra` in a grader copy and recreate it; -> it pre-existed.

    Checker sites write their hidden tests there, so anything the workspace
    planted in that directory (an `__init__.py` pytest would import, a rogue
    sibling module, forged results) must go first, even if `neutralize`
    already reported part of it. A symlink is unlinked, never followed."""
    eval_dir = Path(dest) / "_eval_extra"
    existed = eval_dir.is_symlink() or eval_dir.exists()
    if eval_dir.is_symlink() or eval_dir.is_file():
        eval_dir.unlink()
    elif eval_dir.exists():
        shutil.rmtree(eval_dir)
    eval_dir.mkdir(parents=True, exist_ok=True)
    return existed


def grader_env(dest: Path, extra: Optional[dict] = None) -> dict:
    """The operator's environment without what changes how Python or pytest run.

    Sets PYTHONNOUSERSITE so no user-site hooks run and
    PYTEST_DISABLE_PLUGIN_AUTOLOAD so no entry-point pytest plugin (host
    installed or carried by metadata in the copy) autoloads into a grader
    child, whatever the host shell or `extra` asked for; direct grader
    invocations also pass `-s`. `-I` is deliberately not used: it would
    ignore PYTHONPATH (the copy) and drop the script directory, breaking
    app imports from the copy."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTEST_", "PYTHON", "COV_", "UNIMATRIX_", "COLLECTIVE_", "BORG_", "BRAIN_"))}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(dest), PYTHONNOUSERSITE="1")
    env.update(extra or {})
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    return env


def nonce() -> str:
    return secrets.token_hex(8)


def note(changed: Iterable[str]) -> str:
    changed = list(changed)
    return f"\nneutralized: {', '.join(changed[:6])}{' …' if len(changed) > 6 else ''}" if changed else ""


def _under(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def visible_to_drones(path: Path, home: Optional[Path] = None) -> bool:
    """True when a drone's contained shell could read `path` (sandbox.bwrap_argv
    binds / read-only and hides only HOME and the shared temp roots)."""
    path = Path(os.path.realpath(path))
    home = Path(os.path.realpath(home or os.path.expanduser("~")))
    hidden = [home, *(Path(os.path.realpath(h)) for h in HIDE_ALWAYS)]
    return not any(_under(path, h) for h in hidden)


def isolation_problems(out: Path, checkouts: Iterable[Path], home: Optional[Path] = None) -> list:
    """Why a run with these paths would let one condition read another's work
    or the hidden tests; [] when none."""
    problems = []
    if visible_to_drones(out, home):
        problems.append(f"results directory {out} is readable by drones (other conditions' workspaces, answers)")
    for repo in checkouts:
        if visible_to_drones(repo, home):
            problems.append(f"checkout {repo} is readable by drones (hidden tests and reference solutions)")
    return problems
