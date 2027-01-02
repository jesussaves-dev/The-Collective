#!/usr/bin/env python3
"""Operation Unimatrix 02 regression tests: versioned shared memory contract,
enhanced native claim-based relationship discovery, cache-preserving context
delta retrieval, concurrency, atomic writes, index invalidation, and crash recovery.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRAIN_PY = ROOT / "brain" / "brain.py"


def run_brain(root: Path, *args: str, vault: Path | None = None, db: Path | None = None,
              env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(BRAIN_PY), "--root", str(root)]
    if vault is not None:
        cmd += ["--vault", str(vault)]
    if db is not None:
        cmd += ["--db", str(db)]
    cmd += list(args)
    env = dict(os.environ)
    env["BRAIN_NO_METRICS"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, env=env, timeout=30)


class Op02UnifiedMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="op02_mem_"))
        self.root = self.tmp / "collective"
        (self.root / "vault").mkdir(parents=True)
        (self.root / "index").mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_version_contract_and_schema_v2(self):
        r = run_brain(self.root, "version", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["protocol_version"], "2.0")
        self.assertEqual(data["schema_version"], 3)
        self.assertIn("context", data["capabilities"])
        self.assertIn("claims", data["capabilities"])
        self.assertIn("trace", data["capabilities"])
        self.assertIn("crash_recovery", data["capabilities"])

        # Doctor validates schema v3 tables and relationship metrics
        doc = run_brain(self.root, "doctor")
        self.assertEqual(doc.returncode, 0, doc.stderr)
        djson = json.loads(doc.stdout)
        self.assertEqual(djson["protocol_version"], "2.0")
        self.assertEqual(djson["schema_version"], 3)
        self.assertIn("relationships", djson)

    def test_claim_based_relationship_discovery_and_trace(self):
        # 1. Research note citing a source file and symbol
        r1 = run_brain(
            self.root, "remember",
            "--project", "alpha",
            "--type", "discovery",
            "--title", "Router Approval Analysis",
            "--body", "Analyzed omp-extension/borg/router.ts and checkApprovalGate false positives on read-only commands.",
            "--basis", "current", "--revision", "rev-1", "--observed", "2026-12-29",
            "--claim", "approval.classifier.mode",
            "--value", "context-aware",
            "--artifacts", "omp-extension/borg/router.ts,checkApprovalGate",
            "--source", "review-01",
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        research_path = r1.stdout.strip().splitlines()[-1].split()[-1]

        # 2. Defect note referencing the same file & claim with conflicting value
        r2 = run_brain(
            self.root, "remember",
            "--project", "alpha",
            "--type", "failure",
            "--title", "False Positive On Cat Release",
            "--body", "checkApprovalGate in omp-extension/borg/router.ts blocked read-only cat RELEASE.md.",
            "--basis", "current", "--revision", "rev-1", "--observed", "2026-12-29",
            "--claim", "approval.classifier.mode",
            "--value", "naive-regex",
            "--artifacts", "omp-extension/borg/router.ts,checkApprovalGate",
            "--source", "bug-01",
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        defect_path = r2.stdout.strip().splitlines()[-1].split()[-1]

        # 3. Solution note fixing the defect and citing the same file
        r3 = run_brain(
            self.root, "remember",
            "--project", "alpha",
            "--type", "decision",
            "--title", "Parse Simple Shell Commands In Router",
            "--body", "Added parseSimpleShellCommand to omp-extension/borg/router.ts so read-only commands pass while destructive commands stay gated.",
            "--basis", "current", "--revision", "rev-2", "--observed", "2026-12-29",
            "--claim", "approval.classifier.mode",
            "--value", "context-aware",
            "--artifacts", "omp-extension/borg/router.ts,parseSimpleShellCommand",
            "--fixes", defect_path,
            "--relates", research_path,
            "--source", "fix-01",
        )
        self.assertEqual(r3.returncode, 0, r3.stderr)
        fix_path = r3.stdout.strip().splitlines()[-1].split()[-1]

        # Check unimatrix trace from defect discovers fix, research, and code artifacts
        tr = run_brain(self.root, "unimatrix", "trace", defect_path, "--project", "alpha", "--json")
        self.assertEqual(tr.returncode, 0, tr.stderr)
        tdata = json.loads(tr.stdout)
        self.assertEqual(tdata["protocol_version"], "2.0")
        self.assertIn("omp-extension/borg/router.ts", tdata["artifacts"])

        edges = tdata["edges"]
        # Explicit fix or inferred defect_solution must link defect <-> fix
        linked_nodes = {e["source"] for e in edges} | {e["target"] for e in edges}
        self.assertIn(fix_path, linked_nodes, f"expected fix_path in trace edges: {edges}")
        self.assertIn(research_path, linked_nodes, f"expected research_path in trace edges: {edges}")

        # Claim conflict or explicit fix should be detected between defect and fix/research
        rel_types = {e["relation"] for e in edges}
        self.assertTrue(
            "claim_conflict" in rel_types or "fixes" in rel_types or "defect_solution" in rel_types,
            f"expected claim_conflict/fixes/defect_solution in {rel_types}",
        )

        # Ensure no bogus slash-chained artifacts like 'foo/bar.ts/baz'
        db = sqlite3.connect(self.root / "index" / "brain.db")
        bad = db.execute("SELECT artifact FROM note_artifacts WHERE artifact LIKE '%/%/%/%/%'").fetchall()
        db.close()
        self.assertEqual(bad, [])

    def test_context_delta_retrieval_dedupe_and_budget(self):
        # Seed several notes across topics
        r1 = run_brain(
            self.root, "remember", "--project", "alpha", "--type", "decision",
            "--title", "SQLite WAL Locking Strategy",
            "--body", "Use busy_timeout=5000 and an exclusive sidecar flock file for atomic index rebuilds and concurrent access.",
            "--artifacts", "brain/brain.py",
            "--source", "design",
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        p1 = r1.stdout.strip().splitlines()[-1].split()[-1]

        r2 = run_brain(
            self.root, "remember", "--project", "alpha", "--type", "failure",
            "--title", "Corrupt Index Recovery Failure",
            "--body", "Truncated brain.db caused SQLite DatabaseError until crash recovery quarantined the corrupt file and rebuilt from Markdown.",
            "--artifacts", "brain/brain.py",
            "--fixes", p1,
            "--source", "incident",
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        p2 = r2.stdout.strip().splitlines()[-1].split()[-1]

        # Query matching SQLite WAL locking returns deterministic JSON + SHA
        c1 = run_brain(self.root, "context", "SQLite WAL locking atomic index rebuild", "--project", "alpha", "--budget", "350", "--json")
        self.assertEqual(c1.returncode, 0, c1.stderr)
        j1 = json.loads(c1.stdout)
        self.assertFalse(j1["empty"])
        self.assertEqual(j1["protocol_version"], "2.0")
        self.assertTrue(j1["sha"])
        self.assertLessEqual(j1["tokens"], 380)
        paths1 = [p["path"] for p in j1["passages"]]
        self.assertIn(p1, paths1)

        # Deterministic SHA on identical query
        c1b = run_brain(self.root, "context", "SQLite WAL locking atomic index rebuild", "--project", "alpha", "--budget", "350", "--json")
        j1b = json.loads(c1b.stdout)
        self.assertEqual(j1["sha"], j1b["sha"])

        # Excluding p1 returns p2 (linked via shared artifact/relation) and omits p1
        c2 = run_brain(
            self.root, "context", "SQLite WAL locking atomic index rebuild",
            "--project", "alpha", "--budget", "350", "--exclude", p1, "--json",
        )
        j2 = json.loads(c2.stdout)
        paths2 = [p["path"] for p in j2["passages"]]
        self.assertNotIn(p1, paths2)
        self.assertIn(p2, paths2)

        # Excluding both yields empty=True
        c3 = run_brain(
            self.root, "context", "SQLite WAL locking atomic index rebuild",
            "--project", "alpha", "--budget", "350", "--exclude", f"{p1},{p2}", "--json",
        )
        j3 = json.loads(c3.stdout)
        self.assertTrue(j3["empty"])

        # Chatter query yields empty=True
        c4 = run_brain(self.root, "context", "ok thanks sounds good", "--project", "alpha", "--budget", "350", "--json")
        j4 = json.loads(c4.stdout)
        self.assertTrue(j4["empty"])

    def test_concurrent_writes_atomic_and_zero_corruption(self):
        # 8 parallel writers hammering the same vault and SQLite index
        def writer(i: int):
            r = run_brain(
                self.root, "remember", "--project", "swarm", "--type", "discovery",
                "--title", f"Concurrent Drone Discovery {i}",
                "--body", f"Verified concurrent locking item {i} in brain/brain.py with unique token ZQ{i:03d}W.",
                "--source", f"worker-{i}",
            )
            return r.returncode, r.stdout, r.stderr

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(writer, range(8)))

        for idx, (rc, out, err) in enumerate(results):
            self.assertEqual(rc, 0, f"writer {idx} failed: {err}")

        # No leftover atomic temp files
        leftovers = list((self.root / "vault").rglob("*.tmp*"))
        self.assertEqual(leftovers, [])

        # All 8 notes are indexed and searchable
        doc = json.loads(run_brain(self.root, "doctor").stdout)
        self.assertEqual(doc["notes"], 8)
        db = sqlite3.connect(self.root / "index" / "brain.db")
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        db.close()

        for i in range(8):
            s = run_brain(self.root, "search", f"ZQ{i:03d}W", "--project", "all", "--json")
            self.assertEqual(s.returncode, 0, s.stderr)
            passages = json.loads(s.stdout)["passages"]
            self.assertTrue(len(passages) >= 1, f"missing concurrent note {i}")

    def test_obsidian_edit_and_delete_invalidation(self):
        r = run_brain(
            self.root, "remember", "--project", "obs", "--type", "discovery",
            "--title", "Obsidian Sync Target",
            "--body", "Initial version with marker OBS_INIT_111.",
            "--source", "test",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        rel_path = r.stdout.strip().splitlines()[-1].split()[-1]
        abs_path = self.root / "vault" / rel_path

        # Simulate external Obsidian edit (no brain CLI write involved)
        time.sleep(0.02)
        orig = abs_path.read_text(encoding="utf-8")
        edited = orig.replace("OBS_INIT_111", "OBS_EDITED_999") + "\nAdded in Obsidian referencing harness/memory.py.\n"
        abs_path.write_text(edited, encoding="utf-8")

        # Search/context should detect mtime/size/sha change automatically and reindex
        s = run_brain(self.root, "search", "OBS_EDITED_999", "--project", "all", "--json")
        self.assertEqual(s.returncode, 0, s.stderr)
        passages = json.loads(s.stdout)["passages"]
        self.assertTrue(any(h["path"] == rel_path for h in passages), f"Obsidian edit not indexed: {passages}")

        # Old token must no longer match
        s_old = run_brain(self.root, "search", "OBS_INIT_111", "--project", "all", "--json")
        self.assertEqual(json.loads(s_old.stdout)["passages"], [])

        # Delete the Markdown note externally and verify index prunes it
        abs_path.unlink()
        s_del = run_brain(self.root, "search", "OBS_EDITED_999", "--project", "all", "--json")
        self.assertEqual(json.loads(s_del.stdout)["passages"], [])

    def test_crash_recovery_from_corrupt_sqlite_db(self):
        r = run_brain(
            self.root, "remember", "--project", "rec", "--type", "decision",
            "--title", "Markdown Is Authoritative",
            "--body", "Recovery sentinel RECOVERY_TOKEN_777 must survive DB corruption.",
            "--source", "test",
        )
        self.assertEqual(r.returncode, 0, r.stderr)

        db_path = self.root / "index" / "brain.db"
        self.assertTrue(db_path.exists())
        # Corrupt the SQLite file completely
        db_path.write_bytes(b"NOT A VALID SQLITE DATABASE" * 100)

        # Next search/context/doctor must transparently quarantine & rebuild from Markdown!
        s = run_brain(self.root, "search", "RECOVERY_TOKEN_777", "--project", "all", "--json")
        self.assertEqual(s.returncode, 0, s.stderr)
        passages = json.loads(s.stdout)["passages"]
        self.assertEqual(len(passages), 1)
        self.assertIn("Markdown Is Authoritative", passages[0]["title"])

        doc = json.loads(run_brain(self.root, "doctor").stdout)
        self.assertEqual(doc["notes"], 1)
        db = sqlite3.connect(db_path)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        db.close()

    def test_verify_paths_and_trace_project_scoping(self):
        r1 = run_brain(
            self.root, "remember", "--project", "alpha", "--type", "discovery",
            "--title", "Alpha Shared Driver Finding",
            "--body", "Alpha observed issue in drivers/shared_bus.c under token ALPHA_TRACE_1.",
            "--artifacts", "drivers/shared_bus.c",
            "--source", "test",
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        alpha_path = r1.stdout.strip().splitlines()[-1].split()[-1]

        r2 = run_brain(
            self.root, "remember", "--project", "beta", "--type", "discovery",
            "--title", "Beta Private Driver Finding",
            "--body", "Beta observed issue in drivers/shared_bus.c under token BETA_TRACE_2.",
            "--artifacts", "drivers/shared_bus.c",
            "--source", "test",
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        beta_path = r2.stdout.strip().splitlines()[-1].split()[-1]

        # Trace scoped to project alpha MUST NOT leak beta's note
        tr = run_brain(
            self.root, "unimatrix", "trace", "drivers/shared_bus.c",
            "--project", "alpha", "--kind", "code", "--json",
        )
        self.assertEqual(tr.returncode, 0, tr.stderr)
        tr_data = json.loads(tr.stdout)
        tr_nodes = set(tr_data["seeds"]) | {e["source"] for e in tr_data["edges"]} | {e["target"] for e in tr_data["edges"]}
        self.assertIn(alpha_path, tr_nodes)
        self.assertNotIn(beta_path, tr_nodes)

        # context --verify returns valid hash while live, invalidates after delete
        vp1 = run_brain(self.root, "context", "--verify", f"{alpha_path},{beta_path}", "--json")
        self.assertEqual(vp1.returncode, 0, vp1.stderr)
        vp1_data = json.loads(vp1.stdout)
        self.assertIn(alpha_path, vp1_data["valid"])
        self.assertIn(beta_path, vp1_data["valid"])
        self.assertEqual(vp1_data["invalid"], [])

        (self.root / "vault" / beta_path).unlink()
        vp2 = run_brain(self.root, "context", "--verify", f"{alpha_path},{beta_path}", "--json")
        self.assertEqual(vp2.returncode, 0, vp2.stderr)
        vp2_data = json.loads(vp2.stdout)
        self.assertIn(alpha_path, vp2_data["valid"])
        self.assertIn(beta_path, vp2_data["invalid"])


if __name__ == "__main__":
    unittest.main()
