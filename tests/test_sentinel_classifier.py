"""Regression tests for the Sentinel classifier (Python side) of
fix/sentinel-approvals: workspace deletion forms, commands built at run time
and continuation lines, reached through a drone's own run_command (audit
A-8, C). The TypeScript side is tests/test_sentinel_classifier.mjs; both are
pinned to tests/fixtures/approval-corpus.json."""
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from harness import drone as D  # noqa: E402
from harness import sandbox  # noqa: E402
from harness.memory import load_brain_module  # noqa: E402
from harness.tools import ToolRegistry  # noqa: E402

B = load_brain_module()
REMOVAL = "destructive file/disk removal"
PUSH = "remote git push"


# -- classifier: bypasses the drone's own shell tool let through ---------------

DELETE_FORMS = [
    "find src -type f -exec rm {} +", "find src -delete", "tar --remove-files -cf /tmp/x.tar src",
    "git rm -r -q src", "git rm -rq src", "unlink src/a.py", "perl -e 'unlink glob q(src/*)'", "npx rimraf src",
    "rimraf src", "setsid rm -r src", "bash -ec 'rm -r src'", "git rm -r -q -f src 2>/dev/null || true",
]


@pytest.mark.parametrize("cmd", DELETE_FORMS)
def test_workspace_deletion_forms_need_a_human(cmd, tmp_path):
    # Judged as the sandbox judges it (scratch cleanup taken out first).
    _run, judged = sandbox.scratch_cleanup(cmd, tmp_path)
    assert REMOVAL in B.sentinel_authorize_command(judged), cmd


@pytest.mark.parametrize("cmd", ["rm src/a.py", "mv src /tmp/x", "git rm --cached a.py", "find . -name '*.py'"])
def test_single_file_rm_mv_and_reads_stay_ungated(cmd):
    # A plain rm of named files and mv are left ungated here: gating them is
    # the owner's decision (it would ask for approval on routine edits).
    assert B.sentinel_authorize_command(cmd) == []


@pytest.mark.parametrize("cmd", [
    'eval "$(echo Z2l0IGNoZWNrb3V0IC0tIC4= | base64 -d)"',  # git checkout -- .
    'eval "$(echo cm0gLXJmIHNyYw== | base64 -d)"',          # rm -rf src
    'bash -c "$(echo cm0gLXJmIHNyYw== | base64 -d)"',
    "sh -c 'rm -rf `echo src`'",
    "source <(echo rm -rf src)",
])
def test_run_time_built_commands_are_not_run_by_a_drone(cmd, tmp_path):
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "keep.py").write_text("precious\n")
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    ctx = D.DroneContext(B, ws, "builder", None, None)
    reg = ToolRegistry()
    D.register_drone_tools(reg, ctx)
    assert B.SENTINEL_LABEL_UNCLASSIFIABLE in B.sentinel_authorize_command(cmd)
    for _ in range(D.UNJUDGED_REWRITES + 1):  # rewrites refused, then put to a person
        reg.dispatch("run_command", {"command": cmd})
    assert (ws / "src" / "keep.py").read_text() == "precious\n"
    assert ctx.blocked and ctx.blocked_command


def test_continuation_lines_are_judged_as_the_shell_joins_them():
    assert PUSH in B.sentinel_authorize_command("git pu\\\nsh origin main")
    assert B.sentinel_join_continuations("git pu\\\nsh") == "git push"
    # An escaped backslash before a newline is no continuation.
    assert B.sentinel_join_continuations("echo a\\\\\nb") is None
    assert "force push / history rewrite" in B.sentinel_authorize_command("echo a\\\\\ngit push --force")
