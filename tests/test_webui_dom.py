"""Runs scripts/qualify_webui.py (jsdom against a live, synthetic backend)
when jsdom is available: set UNIMATRIX_JSDOM to a node_modules directory
that contains it. Skipped otherwise; jsdom is not a Collective dependency."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
DOM = os.environ.get("UNIMATRIX_JSDOM")


@pytest.mark.skipif(not DOM or not (Path(DOM) / "jsdom").is_dir(), reason="UNIMATRIX_JSDOM not set")
def test_every_view_loads_live_data_without_script_errors():
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "qualify_webui.py"), "--dom", DOM],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
