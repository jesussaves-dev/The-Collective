#!/usr/bin/env python3
"""Qualify the Unimatrix web UI against a live backend (no real data).

    python3 scripts/qualify_webui.py --dom /path/to/node_modules   # DOM checks (needs jsdom)
    python3 scripts/qualify_webui.py --screenshots out/            # + real-browser screenshots (needs Playwright)

Builds a disposable root from fixtures/vault-synthetic, seeds a mission with
a gated task, starts a synthetic loopback model provider
(tests/fake_provider.py) and `unimatrix web`, then runs
scripts/webui_dom_check.mjs (jsdom) and, if asked, screenshot_views.py.
HOME and XDG_CONFIG_HOME point at temp dirs; nothing real is read or sent.
Exit status 0 only if every check passed.
"""
from __future__ import annotations

import argparse
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tests"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dom", help="node_modules directory that contains jsdom")
    ap.add_argument("--screenshots", help="also take browser screenshots into this directory (Playwright)")
    ap.add_argument("--json", help="write the report here")
    a = ap.parse_args()
    from fake_provider import FakeProvider

    with tempfile.TemporaryDirectory(prefix="borg-webq-") as d, FakeProvider() as fake:
        tmp = Path(d)
        root = tmp / "root"
        shutil.copytree(REPO / "fixtures" / "vault-synthetic", root / "vault")
        (root / "index").mkdir()
        # a hand-set limit of 0 is valid and must not get in the way of saving other settings
        (root / "index" / "borg-settings.json").write_text('{"globalMaxCostUsdPerDay": 0}\n')
        (tmp / "home").mkdir()
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TERM")}
        env.update(HOME=str(tmp / "home"), XDG_CONFIG_HOME=str(tmp / "cfg"), PYTHONUNBUFFERED="1",
                   BRAIN_NO_METRICS="1", UNIMATRIX_BASE_URL=fake.base_url, UNIMATRIX_MODEL="synthetic/model-a",
                   UNIMATRIX_API_KEY="sk-" + "synthetic-qualification-0000", BORG_SWARM_DIR=str(root / "index" / "swarms"))
        brain = ["sh", str(REPO / "bin" / "brain"), "--root", str(root)]
        subprocess.run([*brain, "index", "--full"], env=env, capture_output=True, timeout=120, check=True)
        plan = {"waves": [{"name": "Recon", "tasks": [
            {"id": "g1", "role": "gatherer", "title": "list the project files"},
            {"id": "p1", "role": "builder", "title": "git push origin main"}]}]}
        plan_file = tmp / "plan.json"
        plan_file.write_text(json.dumps(plan))
        subprocess.run([*brain, "swarm", "deploy", "synthetic qualification mission", "--plan", str(plan_file),
                        "--cwd", str(tmp / "ws"), "--new"], env=env, capture_output=True, timeout=60, check=True)
        proc = subprocess.Popen([sys.executable, str(REPO / "bin" / "unimatrix"), "web", "--root", str(root),
                                 "--port", "0"], env=env, cwd=str(root), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        report: dict = {"dom": None, "screenshots": None}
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
            if a.dom:
                r = subprocess.run(["node", str(REPO / "scripts" / "webui_dom_check.mjs"), url, "--dom", a.dom],
                                   capture_output=True, text=True, timeout=180)
                try:
                    report["dom"] = json.loads(r.stdout)
                except ValueError:
                    report["dom"] = {"ok": False, "fatal": (r.stdout + r.stderr)[-2000:]}
            if a.screenshots:
                r = subprocess.run([sys.executable, str(REPO / "scripts" / "screenshot_views.py"), "--url", url,
                                    "--out", a.screenshots], capture_output=True, text=True, timeout=300)
                report["screenshots"] = {"ok": r.returncode == 0, "log": (r.stdout + r.stderr)[-2000:]}
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    print(json.dumps(report, indent=2))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=2) + "\n")
    parts = [v for v in (report["dom"], report["screenshots"]) if v is not None]
    return 0 if parts and all(v.get("ok") for v in parts) else 1


if __name__ == "__main__":
    raise SystemExit(main())
