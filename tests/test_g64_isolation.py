"""G6.4 regression: production brain root isolation.

Root cause of the original G6.4 failure (see checkpoints/M6-gate.md):
the production brain CLI fixes ROOT from its own __file__ location
(~/collective/brain/brain.py:13), so a sandboxed HOME does
NOT isolate it — any in-place invocation churns the production
derived index. The only safe verification method is a temporary copy
of the production brain tree (the M4 parity method).

This test pins that hazard against the live production source and
proves the tmp-copy method writes only under the tmp root. It never
executes the production brain in place.
"""
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROD_ROOT = Path(os.environ.get("COLLECTIVE_ROOT", str(Path.home() / "collective")))
PROD_BRAIN_DIR = PROD_ROOT / "brain"
PROD_BRAIN_PY = PROD_BRAIN_DIR / "brain.py"
PROD_DB = PROD_ROOT / "index" / "brain.db"

pytestmark = pytest.mark.skipif(
    not PROD_BRAIN_PY.is_file(),
    reason="production baseline tree not present on this host",
)


def _fingerprint(path: Path):
    st = path.stat()
    return (st.st_mtime_ns, st.st_size,
            hashlib.sha256(path.read_bytes()).hexdigest())


def test_production_brain_root_hazard_pinned():
    """Production brain has no root override: ROOT derives from __file__.

    If production ever gains UNIMATRIX_ROOT/--root handling, this pin
    fails deliberately so the isolation method and dossier are updated
    instead of silently relying on a stale assumption.
    """
    src = PROD_BRAIN_PY.read_text(encoding="utf-8")
    assert "ROOT = Path(__file__).resolve().parent.parent" in src
    assert "UNIMATRIX_ROOT" not in src
    assert '"--root"' not in src and "'--root'" not in src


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

    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("UNIMATRIX_", "BRAIN_"))}
    env["HOME"] = str(tmp_path / "home")
    env["BRAIN_NO_METRICS"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    (tmp_path / "home").mkdir(exist_ok=True)

    proc = subprocess.run(
        [sys.executable, str(tmp_root / "brain" / "brain.py"), "index"],
        cwd=str(tmp_root), env=env, capture_output=True, text=True,
        timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]

    # Write landed under the tmp root only.
    assert (tmp_root / "index" / "brain.db").is_file()
    # Production untouched: db fingerprint, stamp mtime, vault sample.
    assert _fingerprint(PROD_DB) == prod_db_before
    stamp_after = stamp.stat().st_mtime_ns if stamp.exists() else None
    assert stamp_after == stamp_before
    if sample_before is not None:
        assert _fingerprint(sample) == sample_before
