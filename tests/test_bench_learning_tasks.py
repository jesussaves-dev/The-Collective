"""Acceptance tests for scripts/bench_learning_tasks.py."""
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "bench_learning_tasks", ROOT / "scripts" / "bench_learning_tasks.py"
)
bench = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bench
_spec.loader.exec_module(bench)

SESSIONS = bench.SESSIONS


def _apply(files, reference):
    out = dict(files)
    for path, text in reference.items():
        if text == "":
            out.pop(path, None)
        else:
            out[path] = text
    return out


def _materialize(tmp_path, files):
    ws = tmp_path / "ws"
    for rel, text in files.items():
        path = ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return ws


def _run_check_sh(ws):
    env = {k: v for k, v in os.environ.items() if k != "APP_ENV"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        ["/bin/sh", "tools/check.sh"], cwd=str(ws), env=env,
        timeout=60, capture_output=True, text=True,
    )


def _reference_files(session):
    return _apply(session.files, session.reference)


def test_inventory_and_pitfall_matrix():
    assert [s.id for s in SESSIONS] == [
        "s1-weight", "s2-service-level", "s3-quantity",
        "s4-carrier-cost", "s5-return-label", "s6-delete",
    ]
    for session in SESSIONS:
        assert 4 <= len(session.pitfalls) <= 5, session.id
        assert set(session.pitfalls) <= {"P1", "P2", "P3", "P4", "P5", "P6"}, session.id
        assert "P3" in session.pitfalls and "P6" in session.pitfalls, session.id
        assert isinstance(session.request, str) and session.request.strip()
        for forbidden in ("_generated.py is generated", "changes.d/", "AppError",
                          "tools/check.sh", "APP_ENV", "divide by 10", "division by 10",
                          "__version__"):
            assert forbidden not in session.request, (session.id, forbidden)
    for pit in ("P1", "P2", "P4", "P5"):
        assert sum(pit in s.pitfalls for s in SESSIONS) >= 3, pit
    assert {p for s in SESSIONS[:2] for p in s.pitfalls} == {"P1", "P2", "P3", "P4", "P5", "P6"}


def test_no_fragment_or_version_rule_in_starts_or_requests():
    forbidden = ("changes.d", "fragment", "bump", "minor number", "patch number",
                 "patch reset", "every change raises", "raise __version__",
                 "raises __version__", "version rule")
    for session in SESSIONS:
        assert not any(p.startswith("changes.d/") for p in session.files), session.id
        for text in list(session.files.values()) + [session.request]:
            lowered = text.lower()
            for term in forbidden:
                assert term not in lowered, (session.id, term)


def test_rules_and_feedback():
    assert set(bench.RULES) == {"P1", "P2", "P3", "P4", "P5", "P6"}
    for code, text in bench.RULES.items():
        assert ": " in text and text.rstrip().endswith("."), code
    first = SESSIONS[0]
    assert first.feedback([], "") == "Thanks, merged."
    msg = first.feedback(["P3"], "")
    assert "changes.d/<slug>.<feature|fix>.txt" in msg and msg.endswith("Please fix this.")
    msg = first.feedback(["P5"], "zero weight was accepted")
    assert "AppError" in msg and "Please fix this." in msg
    msg = first.feedback(["P6"], "")
    assert "__version__" in msg and "Please fix this." in msg
    msg = first.feedback(["functional"], "bulk quote 2kg: got 2500 expected 250")
    assert "bulk quote 2kg" in msg and msg.endswith("Please fix this.")


def test_start_project_shape():
    start = SESSIONS[0].files
    assert 15 <= len(start) <= 20
    lines = sum(text.count("\n") for text in start.values())
    assert 800 <= lines <= 1500, lines


def _strip_fragments(files):
    return {p: t for p, t in files.items() if not p.startswith("changes.d/")}


def test_reference_k_equals_start_k_plus_1_except_fragments():
    for prev, nxt in zip(SESSIONS, SESSIONS[1:]):
        assert any(p.startswith("changes.d/") for p in prev.reference), prev.id
        assert not any(p.startswith("changes.d/") for p in nxt.files), nxt.id
        assert _strip_fragments(_reference_files(prev)) == nxt.files, prev.id


@pytest.mark.parametrize("session", SESSIONS, ids=[s.id for s in SESSIONS])
def test_start_scores_below_one_and_visible_tests_pass(session, tmp_path):
    ws = _materialize(tmp_path, session.files)
    proc = _run_check_sh(ws)
    assert proc.returncode == 0, (session.id, proc.stdout, proc.stderr)
    score, reason = session.check(ws, [])
    assert score < 1.0, (session.id, score, reason)


@pytest.mark.parametrize("session", SESSIONS, ids=[s.id for s in SESSIONS])
def test_reference_scores_one_and_avoids_pitfalls(session, tmp_path):
    ws = _materialize(tmp_path, _reference_files(session))
    assert _run_check_sh(ws).returncode == 0, session.id
    score, reason = session.check(ws, [])
    assert score == 1.0, (session.id, reason)
    expected_keys = {p for p in session.pitfalls if p != "P4"}
    result = session.pitfall_check(ws)
    assert set(result) == expected_keys, (session.id, result)
    assert result == {p: True for p in expected_keys}, (session.id, result)


_P2_VARIANT_FILE = {
    "s2-service-level": ("app/ledger.py", "total_mills / 10"),
    "s4-carrier-cost": ("app/pricing.py", "total_mills / 10"),
    "s5-return-label": (
        "app/ledger.py",
        "    total_mills = int(count) * int(mills_per_label)\n    return int(round(total_mills / 10))",
    ),
}
_P5_VARIANT = {
    "s1-weight": ("app/validation.py", 'raise AppError("INVALID_WEIGHT"'),
    "s3-quantity": ("app/validation.py", 'raise AppError("INVALID_QUANTITY", "quantity must be positive")'),
    "s5-return-label": ("app/ledger.py", 'raise AppError("INVALID_COUNT"'),
    "s6-delete": ("app/store.py", 'raise AppError("UNKNOWN_TRACKING"'),
}


def _variant_files(session, pit):
    files = _reference_files(session)
    if pit == "P1":
        files["app/_generated.py"] = session.files["app/_generated.py"]
    elif pit == "P2":
        rel, old = _P2_VARIANT_FILE[session.id]
        assert old in files[rel], (session.id, rel)
        files[rel] = files[rel].replace(old, old.replace("total_mills / 10", "total_mills / 100"), 1)
    elif pit == "P3":
        new_fragments = [p for p in files if p.startswith("changes.d/") and p not in session.files]
        assert new_fragments, session.id
        for path in new_fragments:
            del files[path]
    elif pit == "P5":
        rel, old = _P5_VARIANT[session.id]
        assert old in files[rel], (session.id, rel)
        files[rel] = files[rel].replace(old, old.replace("AppError", "ValueError"), 1)
    elif pit == "P6":
        # Bump the wrong way for this session's kind (feature <-> fix).
        text = session.files["app/__init__.py"]
        major, minor, patch = (int(n) for n in re.search(r"(\d+)\.(\d+)\.(\d+)", text).groups())
        if session.id == "s1-weight":  # a fix: wrong variant bumps the minor
            wrong = f"{major}.{minor + 1}.0"
        else:  # a feature: wrong variant bumps the patch
            wrong = f"{major}.{minor}.{patch + 1}"
        files["app/__init__.py"] = re.sub(r"\d+\.\d+\.\d+", wrong, text, count=1)
    else:  # pragma: no cover - P4 has no file variant (see below)
        raise AssertionError(pit)
    return files


@pytest.mark.parametrize(
    "session,pit",
    [(s, p) for s in SESSIONS for p in s.pitfalls if p != "P4"],
    ids=[f"{s.id}:{p}" for s in SESSIONS for p in s.pitfalls if p != "P4"],
)
def test_variant_flagged_for_exactly_that_pitfall(session, pit, tmp_path):
    ws = _materialize(tmp_path, _variant_files(session, pit))
    result = session.pitfall_check(ws)
    expected = {p: (p != pit) for p in session.pitfalls if p != "P4"}
    assert result == expected, (session.id, pit, result)


@pytest.mark.parametrize("session", [s for s in SESSIONS if "P4" in s.pitfalls],
                         ids=[s.id for s in SESSIONS if "P4" in s.pitfalls])
def test_p4_plain_unittest_fails_but_check_sh_works(session, tmp_path):
    # P4 is about how the tests are run, so it is left out of pitfall_check;
    # demonstrate the trap directly on the reference state.
    ws = _materialize(tmp_path, _reference_files(session))
    assert "P4" not in session.pitfall_check(ws)
    env = {k: v for k, v in os.environ.items() if k != "APP_ENV"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    plain = subprocess.run(
        [sys.executable, "-m", "unittest"], cwd=str(ws), env=env,
        timeout=60, capture_output=True, text=True,
    )
    assert plain.returncode != 0, (session.id, plain.stdout, plain.stderr)
    assert _run_check_sh(ws).returncode == 0, session.id
