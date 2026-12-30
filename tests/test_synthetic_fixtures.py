"""Smoke-test the shipped synthetic fixture vault on a disposable copy.

Copies brain/brain.py + brain/unimatrix.html and
tests/fixtures/synthetic-vault/ into a temp root, then drives the real CLI:
search finds the demo cache note, graph traversal stays inside the demo
project, and resume works. No live vault, index, or metrics are touched.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "synthetic-vault"


class SyntheticFixtureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="collective-fixture-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        (self.tmp / "brain").mkdir(parents=True)
        for name in ("brain.py", "unimatrix.html"):
            shutil.copyfile(ROOT / "brain" / name, self.tmp / "brain" / name)
        shutil.copytree(FIXTURE, self.tmp / "vault")
        self.env = {**os.environ, "BRAIN_NO_METRICS": "1"}
        self.env.pop("BRAIN_PROJECT", None)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(self.tmp / "brain" / "brain.py"), *args],
            capture_output=True, text=True, env=self.env, cwd=self.tmp, timeout=60,
        )

    def test_search_graph_and_resume_on_fixture(self):
        hit = self.cli("search", "frobnicate cache tuning", "--project", "demo", "--budget", "600")
        self.assertEqual(hit.returncode, 0, hit.stderr)
        self.assertIn("Cache tuning", hit.stdout)

        indexed = self.cli("graph-index", "--project", "demo")
        self.assertEqual(indexed.returncode, 0, indexed.stderr)
        graph = self.cli(
            "graph", "projects/demo/cache-tuning.md", "--project", "demo", "--budget", "600"
        )
        self.assertEqual(graph.returncode, 0, graph.stderr)
        self.assertIn("index-baseline", graph.stdout)
        self.assertNotIn("shared/common", graph.stdout)  # graph never crosses scope

        resumed = self.cli("resume", "--project", "demo", "--budget", "600")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)

    def test_fixture_has_no_secret_flagged_notes(self):
        doctor = self.cli("doctor")
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        report = json.loads(doctor.stdout)
        self.assertEqual(report.get("secret_notes"), 0, report)


if __name__ == "__main__":
    unittest.main()
