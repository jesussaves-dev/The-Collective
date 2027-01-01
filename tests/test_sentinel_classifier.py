"""Regression tests for the Sentinel classifier (Python side) of
fix/sentinel-approvals: workspace deletion forms, commands built at run time
and continuation lines, reached through a drone's own run_command (audit
A-8, C). The TypeScript side is tests/test_sentinel_classifier.mjs; both are
pinned to tests/fixtures/approval-corpus.json."""
import json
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
BOUNDARY = json.loads((REPO / "tests" / "fixtures" / "classifier-boundary.json").read_text())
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


# -- round 2 (fix/review-classifier) -------------------------------------------

def test_round2_dynamic_construction_and_residual_bypasses_need_a_human():
    open_ = [c for c in BOUNDARY["gated"] if not B.sentinel_authorize_command(c)]
    assert open_ == []


def test_round2_variables_as_ordinary_arguments_stay_ungated():
    gated = [(c, B.sentinel_authorize_command(c)) for c in BOUNDARY["open"] if B.sentinel_authorize_command(c)]
    assert gated == []


def test_round2_shell_c_code_is_classified_not_refused_for_a_dollar():
    assert B.sentinel_authorize_command("sh -c 'echo $HOME'") == []
    assert sorted(B.sentinel_authorize_command("sh -c 'rm -rf \"$D\"'")) == [REMOVAL, B.SENTINEL_LABEL_UNCLASSIFIABLE]
    assert B.SENTINEL_LABEL_FORCE in B.sentinel_authorize_command("bash -lc 'cd $DIR && git push --force'")
    assert B.SENTINEL_LABEL_UNCLASSIFIABLE in B.sentinel_authorize_command("sh -c '$CMD --force'")


@pytest.mark.parametrize("word,n", [("git", 20000), ("bash", 5000), ("python", 5000), ("xargs", 5000),
                                    ("unimatrix internet", 3000)])
def test_round2_classification_stays_linear(word, n):
    # In a child process with a deadline: a superlinear classifier must fail
    # this test, not hang the suite (6bf6919 takes >100 s on `parallel bash x200`).
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); from harness.memory import load_brain_module; "
            "B = load_brain_module(); c = 'parallel ' + ' '.join([sys.argv[2]] * int(sys.argv[3])); "
            "t = time.monotonic(); r = B.sentinel_authorize_command(c); print(time.monotonic() - t, len(r))")
    try:
        out = subprocess.run([sys.executable, "-c", code, str(REPO), word, str(n)], capture_output=True, text=True,
                             timeout=30, check=True).stdout.split()
    except subprocess.TimeoutExpired:
        pytest.fail(f"{word} x{n}: no verdict within 30 s")
    assert float(out[0]) < 2.0, (word, n, out)
    if word not in ("unimatrix internet", "xargs"):
        assert int(out[1]) > 0, word  # fails closed


def test_self_grant_linear_form_matches_the_reference_regex():
    import random
    import re
    ref = re.compile(B._S_SELF_GRANT_RE.pattern, re.I | re.A)
    words = ["unimatrix", "internet", "claude", "on", "--s", "brain", "swarm", "approve", "$x", "*", "{", "xargs",
             "|", ";", "&", "\n", " ", "\t", "x", "drones", "/drones", "stop", "budget-grants", "borg-settings", "onx"]
    rnd = random.Random(7)
    for _ in range(20000):
        t = "".join(rnd.choice(words) + rnd.choice(["", " "]) for _ in range(rnd.randint(1, 9)))
        assert bool(ref.search(t)) == B._s_self_grant_once(t), t


@pytest.mark.parametrize("cmd", ["sudo -u", "sudo -i -C", "sudo -i --user", "env -u", "timeout -s", "flock -w",
                                 "nice -n", "strace -o", "runuser -u", "sudo -u root -p"])
def test_a_trailing_value_option_never_raises(cmd):
    # 6bf6919: IndexError in _s_segment_opacity (the wrapper's value read past the end).
    assert isinstance(B.sentinel_authorize_command(cmd), list)
