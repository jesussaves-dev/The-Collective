"""Round 3 of the Sentinel execution-boundary classifier (Python side of
fix/round3-classifier; the TypeScript side is tests/test_sentinel_round3.mjs).
Both are pinned to tests/fixtures/approval-corpus.json and to the round3
section of tests/fixtures/classifier-boundary.json."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness.memory import load_brain_module  # noqa: E402

B = load_brain_module()
ROUND3 = json.loads((REPO / "tests" / "fixtures" / "classifier-boundary.json").read_text()).get("round3", {})
UNCLASSIFIABLE = "opaque code execution (unclassifiable command)"


def _timed(unit, n, fn="sentinel_authorize_command"):
    """fn(unit repeated to n characters) in a child process with a deadline:
    a superlinear classifier fails this test instead of hanging the suite."""
    code = ("import json, sys, time; sys.path.insert(0, sys.argv[1]); from harness.memory import load_brain_module; "
            "B = load_brain_module(); u = sys.argv[2]; n = int(sys.argv[3]); s = (u * (n // len(u) + 1))[:n]; "
            "t = time.monotonic(); r = getattr(B, sys.argv[4])(s); print(json.dumps([time.monotonic() - t, r]))")
    try:
        out = subprocess.run([sys.executable, "-c", code, str(REPO), unit, str(n), fn], capture_output=True, text=True,
                             timeout=60, check=True).stdout
    except subprocess.TimeoutExpired:
        pytest.fail(f"{unit!r} x{n}: no verdict within 60 s")
    return json.loads(out)


@pytest.mark.parametrize("n", [1_000_000, 260_000, 65_000])
def test_round3_self_grant_check_is_linear(n):
    secs, _ = _timed("brain swarm ;", n)
    assert secs < 3.0, (n, secs)


@pytest.mark.parametrize("n", [2_000, 65_000])
def test_round3_find_exec_chains_are_linear(n):
    secs, reasons = _timed("find . -exec ", n)
    assert secs < 3.0, (n, secs)
    assert reasons


@pytest.mark.parametrize("unit", ["eval ", "watch ", "x\n", "$(", "echo $(echo ", "python3 <<X\n", "python3 -c '",
                                  "git grep -O", "git clone -u ", "gh -R a ", "git commit -m ", "node -e "])
def test_round3_no_input_under_the_cap_takes_long(unit):
    secs, _ = _timed(unit, getattr(B, "SENTINEL_MAX_CLASSIFIED_BYTES", 65536) - 1)
    assert secs < 3.0, (unit, secs)


def test_round3_past_64_kib_a_command_is_unclassifiable_without_analysis():
    cap = B.SENTINEL_MAX_CLASSIFIED_BYTES
    assert cap == 65536
    assert B.sentinel_authorize_command("a" * cap) == []
    assert B.sentinel_authorize_command("a" * (cap + 1)) == [UNCLASSIFIABLE]
    # Measured in UTF-8 bytes, as router.ts measures it.
    assert B.sentinel_authorize_command("\u00e9" * 32769) == [UNCLASSIFIABLE]
    assert B.sentinel_authorize_command("\u00e9" * 32768) == []
    assert B.sentinel_authorize_command("\U0001F600" * 16385) == [UNCLASSIFIABLE]
    assert B.sentinel_authorize_eval("x" * 70000) == [UNCLASSIFIABLE]
    pad = " " * cap
    assert B.sentinel_authorize_command(f"brain swarm deploy --new x{pad}") == [UNCLASSIFIABLE, B.SENTINEL_SELF_GRANT]
    assert B.sentinel_authorize_eval(f'sh("brain swarm approve"){pad}') == [UNCLASSIFIABLE, B.SENTINEL_SELF_GRANT]
    big = "cat > notes.md <<'EOF'\n" + "text\n" * 14000 + "EOF"
    assert B.sentinel_authorize_command(big) == [UNCLASSIFIABLE]


# -- the round3 cases of classifier-boundary.json, category by category -------

_CASES = [(cat, c) for cat, v in sorted(ROUND3.items()) for c in v["gated"]]
_OPEN = [(cat, c) for cat, v in sorted(ROUND3.items()) for c in v["open"]]


def _flagged(cat, cmd):
    # self_grant_mentions pins the self-grant label itself (human only, never
    # approvable): its open cases may still need an ordinary approval.
    r = B.sentinel_authorize_command(cmd)
    return B.SENTINEL_SELF_GRANT in r if cat == "self_grant_mentions" else bool(r)


@pytest.mark.parametrize("cat,cmd", _CASES)
def test_round3_gated_cases_need_a_human(cat, cmd):
    assert _flagged(cat, cmd), (cat, cmd)


@pytest.mark.parametrize("cat,cmd", _OPEN)
def test_round3_near_misses_stay_ungated(cat, cmd):
    assert not _flagged(cat, cmd), (cat, cmd, B.sentinel_authorize_command(cmd))


def test_round3_a_command_git_runs_from_an_option_is_judged_as_a_command():
    a = B.sentinel_authorize_command
    assert "destructive file/disk removal" in a("git grep -O'rm -rf victim' needle")
    assert B.SENTINEL_LABEL_FORCE in a('git clone -u "git push --force origin main" . y')
    assert "remote git push" in a("git rebase -x 'git push' main")
    assert UNCLASSIFIABLE in a("git grep -Opython3 needle")
    assert B.SENTINEL_SELF_GRANT in a("git rebase -x 'brain swarm approve' main")


def test_round3_interpreter_code_that_can_run_a_program_is_unclassifiable():
    a = B.sentinel_authorize_command
    for c in ["python3 -c 'import os; os.execvp(\"git\", [\"git\",\"push\"])'",
              "python3 <<< 'import os; os.system(\"git push\")'",
              "python3 - <<'X'\nimport os\nos.system(\"git push\")\nX",
              "node -e 'require(\"fs\")[\"rm\"+\"Sync\"](\"src\",{recursive:true})'",
              "python3 -c 'from shutil import rmtree as r; r(\"src\")'", "php -r 'system(\"git push\");'"]:
        assert UNCLASSIFIABLE in a(c), c
    assert sorted(a("python3 <<< 'import os; os.system(\"git push\")'")) == [UNCLASSIFIABLE, "remote git push"]
    for c in ["python3 -c 'print(1)'", "node -e 'console.log(1)'", "python3 <<< 'print(2)'", "perl -ne 'print if /x/' f"]:
        assert a(c) == [], c
    assert B.sentinel_code_runs_programs('getattr(os, "sy" + "stem")("x")', "python3")
    assert not B.sentinel_code_runs_programs("print(sys.executable)", "python3")


def test_round3_documented_limits():
    # A program in a file, or code obfuscated past names, is not visible to a
    # text classifier; the sandbox and the human remain the boundary there.
    assert B.sentinel_authorize_command("python3 /tmp/s.py") == []
    assert not B.sentinel_code_runs_programs('x = "\\x73ystem"', "python3")
