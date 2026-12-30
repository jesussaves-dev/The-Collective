#!/usr/bin/env python3
"""Screenshot every view of the Unimatrix web UI (optional; needs Playwright).

    python3 -m pip install playwright && python3 -m playwright install chromium
    python3 scripts/screenshot_views.py --out docs/ascension/screenshots

Starts `unimatrix web` on a disposable root seeded from
fixtures/vault-synthetic, with HOME/XDG_CONFIG_HOME in a temp dir (no real
vault, provider or credential), opens it in headless Chromium and saves one
PNG per view at 1440x900 plus a 390x844 phone frame of the Queen view.
Playwright is not a dependency of the Collective; this script is a tool for
the owner's machine. Status: written, not yet run (no browser where it was
written).
"""
from __future__ import annotations

import argparse
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VIEWS = ["queen", "command", "unimatrix", "memory", "assimilation", "sentinel", "settings"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO / "docs" / "ascension" / "screenshots"))
    args = ap.parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("playwright is not installed; see the docstring", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="borg-shots-") as d:
        tmp = Path(d)
        root = tmp / "root"
        shutil.copytree(REPO / "fixtures" / "vault-synthetic", root / "vault")
        (root / "index").mkdir()
        (tmp / "home").mkdir()
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL")}
        env.update(HOME=str(tmp / "home"), XDG_CONFIG_HOME=str(tmp / "cfg"), PYTHONUNBUFFERED="1",
                   BRAIN_NO_METRICS="1")
        subprocess.run([sys.executable, str(REPO / "bin" / "brain"), "--root", str(root), "index", "--full"],
                       env=env, capture_output=True, timeout=120)
        proc = subprocess.Popen([sys.executable, str(REPO / "bin" / "unimatrix"), "web", "--root", str(root),
                                 "--port", "0"], env=env, cwd=str(root), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        try:
            url, start = None, time.monotonic()
            while url is None and time.monotonic() - start < 30:
                if select.select([proc.stdout], [], [], 1.0)[0]:
                    line = proc.stdout.readline()
                    if "Unimatrix web: " in line:
                        url = line.split("Unimatrix web: ", 1)[1].strip()
            if not url:
                print("web UI did not start", file=sys.stderr)
                return 1
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.goto(url)
                page.wait_for_timeout(1500)
                for view in VIEWS:
                    page.click(f'.nav-item[data-view="{view}"], .mode-btn[data-view="{view}"]')
                    page.wait_for_timeout(1200)
                    page.screenshot(path=str(out / f"{view}.png"))
                    print("saved", out / f"{view}.png")
                phone = browser.new_page(viewport={"width": 390, "height": 844})
                phone.goto(url)
                phone.wait_for_timeout(1500)
                phone.screenshot(path=str(out / "queen-phone.png"))
                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
