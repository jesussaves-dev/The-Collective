"""G6.4 regression: production brain root isolation.

Root cause of the original G6.4 failure (see checkpoints/M6-gate.md):
the production brain CLI takes ROOT from its own __file__ location,
so a sandboxed HOME does NOT isolate it — any in-place invocation churns
the production derived index. Since the Final Ascension cutover it also
follows --root and the UNIMATRIX_* / COLLECTIVE_* variables, so a
temporary copy alone is not enough either: an inherited variable leads the
copy back to production. The safe method is a temporary copy, run without
those variables.

These tests pin that hazard on a copy of the live production source and
prove the method writes only under the tmp root. They never execute the
production brain in place. Opt-in only: they run only when COLLECTIVE_ROOT
is explicitly set to the tree to pin against; they never default to
~/collective, whose live vault/index evolve underfoot.
"""
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_COLLECTIVE_ROOT_ENV = os.environ.get("COLLECTIVE_ROOT")
PROD_ROOT = Path(_COLLECTIVE_ROOT_ENV) if _COLLECTIVE_ROOT_ENV else Path.home() / "collective"
PROD_BRAIN_DIR = PROD_ROOT / "brain"
PROD_BRAIN_PY = PROD_BRAIN_DIR / "brain.py"
PROD_DB = PROD_ROOT / "index" / "brain.db"

pytestmark = [
    pytest.mark.skipif(
        not _COLLECTIVE_ROOT_ENV,
        reason=("opt-in only: set COLLECTIVE_ROOT explicitly to the tree to "
                "pin against; refusing to default to ~/collective (live "
                "vault/index are not a hermetic fixture)"),
    ),
    pytest.mark.skipif(
        not PROD_BRAIN_PY.is_file(),
        reason="production baseline tree not present on this host",
    ),
]


def _fingerprint(path: Path):
    st = path.stat()
    return (st.st_mtime_ns, st.st_size,
            hashlib.sha256(path.read_bytes()).hexdigest())


def _clean_env(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("UNIMATRIX_", "COLLECTIVE_", "BRAIN_"))}
    (tmp_path / "home").mkdir(exist_ok=True)
    return {**env, "HOME": str(tmp_path / "home"), "BRAIN_NO_METRICS": "1",
            "PYTHONDONTWRITEBYTECODE": "1", **extra}


@pytest.mark.parametrize("name", ["UNIMATRIX_ROOT", "COLLECTIVE_ROOT"])
def test_production_brain_root_hazard_pinned(tmp_path, name):
    """A copy of the production brain follows an inherited root variable.

    If production ever stops doing so, this pin fails deliberately so the
    isolation method is updated instead of relying on a stale assumption.
    """
    copy, elsewhere = tmp_path / "copy", tmp_path / "elsewhere"
    shutil.copytree(PROD_BRAIN_DIR, copy / "brain")
    for root in (copy, elsewhere):
        (root / "vault" / "projects").mkdir(parents=True)
    proc = subprocess.run(
        [sys.executable, str(copy / "brain" / "brain.py"), "index"],
        cwd=str(copy), env=_clean_env(tmp_path, **{name: str(elsewhere)}),
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert (elsewhere / "index" / "brain.db").is_file()
    assert not (copy / "index").exists()


def test_tmp_copy_brain_writes_only_under_tmp_root(tmp_path):
    """Run a write-capable production-brain command from a tmp copy.

    Asserts the write lands under the tmp root and the production
    index + a production vault file are bit- and mtime-identical.
    """
    prod_db_before = _fingerprint(PROD_DB)
    stamp = PROD_ROOT / "index" / ".index-stamp.json"
    stamp_before = stamp.stat().st_mtime_ns if stamp.exists() else None
    sample = PROD_ROOT / "vault" / "projects" / "unimatrix" / "overview.md"
    sample_before = _fingerprint(sample) if sample.is_file() else None

    tmp_root = tmp_path / "prodcopy"
    shutil.copytree(PROD_BRAIN_DIR, tmp_root / "brain")
    vault = tmp_root / "vault" / "projects" / "demo"
    vault.mkdir(parents=True)
    (vault / "note.md").write_text(
        "# Demo\n\nIsolation regression fixture note.\n", encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, str(tmp_root / "brain" / "brain.py"), "index"],
        cwd=str(tmp_root), env=_clean_env(tmp_path), capture_output=True,
        text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]

    # Write landed under the tmp root only.
    assert (tmp_root / "index" / "brain.db").is_file()
    # Production untouched: db fingerprint, stamp mtime, vault sample.
    assert _fingerprint(PROD_DB) == prod_db_before
    stamp_after = stamp.stat().st_mtime_ns if stamp.exists() else None
    assert stamp_after == stamp_before
    if sample_before is not None:
        assert _fingerprint(sample) == sample_before
