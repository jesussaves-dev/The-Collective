#!/usr/bin/env python3
"""Screenshot every view of the Unimatrix web UI at three widths (Playwright).

    python3 -m pip install playwright && python3 -m playwright install chromium
    python3 scripts/qualify_webui.py --screenshots docs/ascension/screenshots

Usually started by scripts/qualify_webui.py, which brings up a seeded
synthetic backend and passes --url. On its own it starts `unimatrix web` on
a disposable root from fixtures/vault-synthetic (HOME/XDG in temp dirs; no
real vault, provider or credential). Saves <view>-<width>.png for desktop
(1440x900), tablet (834x1112) and phone (390x844), and fails on any page
error or console error. Playwright is not a dependency of the Collective;
this runs on the owner's machine (no browser where it was written).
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
VIEWPORTS = [("desktop", 1440, 900), ("tablet", 834, 1112), ("phone", 390, 844)]


def _start_server(tmp: Path):
    root = tmp / "root"
    shutil.copytree(REPO / "fixtures" / "vault-synthetic", root / "vault")
    (root / "index").mkdir()
    (tmp / "home").mkdir()
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL")}
    env.update(HOME=str(tmp / "home"), XDG_CONFIG_HOME=str(tmp / "cfg"), PYTHONUNBUFFERED="1",
               BRAIN_NO_METRICS="1")
    subprocess.run(["sh", str(REPO / "bin" / "brain"), "--root", str(root), "index", "--full"],
                   env=env, capture_output=True, timeout=120)
    proc = subprocess.Popen([sys.executable, str(REPO / "bin" / "unimatrix"), "web", "--root", str(root),
                             "--port", "0"], env=env, cwd=str(root), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    start = time.monotonic()
    while time.monotonic() - start < 30:
        if select.select([proc.stdout], [], [], 1.0)[0]:
            line = proc.stdout.readline()
            if "Unimatrix web: " in line:
                return proc, line.split("Unimatrix web: ", 1)[1].strip()
    proc.terminate()
    return proc, None


def shoot(url: str, out: Path) -> int:
    from playwright.sync_api import sync_playwright
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for label, w, h in VIEWPORTS:
            page = browser.new_page(viewport={"width": w, "height": h})
            page.on("pageerror", lambda e, label=label: errors.append(f"{label}: {e}"))
            page.on("console", lambda m, label=label: m.type == "error" and errors.append(f"{label}: console {m.text}"))
            page.goto(url)
            page.wait_for_timeout(1500)
            for view in VIEWS:
                if w <= 760:  # phone: open the drawer, then pick the view
                    page.click("#nav-toggle")
                    page.wait_for_timeout(250)
                page.click(f'.rail-link[data-view="{view}"]')
                page.wait_for_timeout(1200)
                path = out / f"{view}-{label}.png"
                page.screenshot(path=str(path))
                print("saved", path)
            page.close()
        browser.close()
    for e in errors:
        print("ERROR", e, file=sys.stderr)
    return 1 if errors else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO / "docs" / "ascension" / "screenshots"))
    ap.add_argument("--url", help="a running unimatrix web URL including its #t= token")
    a = ap.parse_args()
    try:
        import playwright  # noqa: F401
    except ImportError:
        print("playwright is not installed; see the docstring", file=sys.stderr)
        return 2
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if a.url:
        return shoot(a.url, out)
    with tempfile.TemporaryDirectory(prefix="borg-shots-") as d:
        proc, url = _start_server(Path(d))
        try:
            if not url:
                print("web UI did not start", file=sys.stderr)
                return 1
            return shoot(url, out)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
