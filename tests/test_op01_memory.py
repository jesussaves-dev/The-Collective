#!/usr/bin/env python3
"""OP01 memory slice: retrieval, assimilation, graph and index-lifecycle
regressions found by functional review of brain/brain.py. Isolated tmp
vaults only (same layout pattern as test_brain.py); never the real vault.
"""
import argparse, io, json, os, shutil, sys, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "brain"))
import brain as B


class Op01MemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="op01-memory-"))
        self.original = B.ROOT, B.VAULT, B.DB, B.LOCK
        B.ROOT = self.tmp
        B.VAULT = self.tmp / "vault"; B.DB = self.tmp / "index" / "brain.db"
        B.LOCK = B.VAULT / ".brain" / "write.lock"
        for d in ("00-inbox", "shared", "projects"): (B.VAULT / d).mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        B.ROOT, B.VAULT, B.DB, B.LOCK = self.original
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, rel, text):
        p = B.VAULT / rel; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8"); return p

    def note(self, title, body, proj="alpha", extra=""):
        return (f"---\ntitle: {title}\nproject: {proj}\ntype: fact\nstatus: hypothesis\n"
                f"updated: 2026-01-01\n{extra}---\n\n{body}\n")

    def quiet_index(self):
        with redirect_stdout(io.StringIO()): B.do_index()

    # ---------- frontmatter (Obsidian compatibility) ----------

    def test_parse_frontmatter_variants(self):
        meta, body = B.parse_note(
            "---\ntitle: T\ntype: fact # a note\nproject: alpha # scope\nstatus: hypothesis # y\n---\n\nBody\n")
        self.assertEqual((meta["type"], meta["project"], meta["status"]), ("fact", "alpha", "hypothesis"))
        self.assertEqual(body, "Body")
        meta, _ = B.parse_note('---\ntitle: "Foo # Bar"\nstatus: hypothesis\n---\n\nB\n')
        self.assertEqual(meta["title"], "Foo # Bar")  # quoted values keep their '#'
        meta, body = B.parse_note("---\ntitle: Only\nstatus: hypothesis\n---")
        self.assertEqual((meta["title"], body), ("Only", ""))  # closing delimiter at EOF
        meta, body = B.parse_note("---\r\ntitle: CRLF\r\nstatus: hypothesis\r\n---\r\n\r\nBody\r\n")
        self.assertEqual((meta["title"], body), ("CRLF", "Body"))
        meta, body = B.parse_note("---\ntitle: T\nstatus: hypothesis\n--- \n\nBody\n")
        self.assertEqual((meta["title"], body), ("T", "Body"))
        meta, _ = B.parse_note("---\ntitle: T\nstatus: hypothesis\n...\n\nBody\n")
        self.assertEqual(meta["title"], "T")

    def test_block_list_tags_are_indexed(self):
        self.put("projects/alpha/tagged.md",
                 "---\ntitle: Tagged\nproject: alpha\ntype: fact\nstatus: hypothesis\n"
                 "tags:\n  - blocktagzz\n  - secondtag\n---\n\nblocktags body.\n")
        self.quiet_index()
        db = B.connect()
        try:
            tags = db.execute("SELECT tags FROM notes WHERE path='projects/alpha/tagged.md'").fetchone()[0]
        finally:
            db.close()
        self.assertEqual(tags, "blocktagzz,secondtag")
        with redirect_stdout(io.StringIO()):
            r = B.search("blocktagzz", project="alpha")
        self.assertTrue(any(p["path"].endswith("tagged.md") for p in r["passages"]), r["passages"])

    # ---------- index lifecycle ----------

    def test_upgrade_reparses_unchanged_notes(self):
        self.put("projects/alpha/tag.md", self.note("Tagged", "body", extra="tags:\n  - nested\n"))
        self.quiet_index()
        db = B.connect()
        try:
            db.execute("UPDATE notes SET tags=''")
            db.execute("PRAGMA user_version=1")
            db.commit()
        finally:
            db.close()
        B.ensure_index()
        db = B.connect()
        try:
            self.assertEqual(db.execute("SELECT tags FROM notes").fetchone()[0], "nested")
        finally:
            db.close()

    def test_index_stamp_heals_when_lost(self):
        self.put("projects/alpha/one.md", self.note("One", "stamphealzz body."))
        self.quiet_index()
        self.assertTrue(B._stamp_current())
        B._stamp_path().unlink()  # stamp lost, index itself still authoritative
        B.ensure_index()
        self.assertTrue(B._stamp_path().exists())
        self.assertTrue(B._stamp_current())  # healed: next read takes the fast path again

    # ---------- graph correctness ----------

    def graph_json(self, rel, project):
        db = B.connect()
        try:
            B._graph_index(db, project, True)
            a = argparse.Namespace(project=project, path=rel, stale=True, limit=100,
                                   discover=False, json=True, budget=1500, validate=False)
            buf = io.StringIO()
            with redirect_stdout(buf): B._graph_query(db, a)
            return json.loads(buf.getvalue())
        finally:
            db.close()

    def test_graph_block_and_relative_links_resolve(self):
        self.put("projects/alpha/goal.md", self.note("Goal", "goalzz body."))
        self.put("projects/alpha/src.md", self.note(
            "Src", "See [[goal^blk1]] and [[./goal]] and [[alpha/goal]] here."))
        self.quiet_index()
        data = self.graph_json("projects/alpha/src.md", "alpha")
        edges = {(l["source"], l["target"]) for l in data["links"]}
        self.assertEqual(edges, {("projects/alpha/src.md", "projects/alpha/goal.md")})
        db = B.connect()
        try:
            page = B._unimatrix(db, "alpha")
        finally:
            db.close()
        html = Path(page).read_text(encoding="utf-8")
        blob = html.split('<script id="data" type="application/json">')[1].split("</script>")[0]
        src_node = next(n for n in json.loads(blob)["nodes"] if n["id"] == "projects/alpha/src.md")
        self.assertEqual(src_node["unresolved"], 0)

    def test_capital_project_folder_search_and_graph(self):
        self.put("projects/BananaOS/cap-a.md", self.note("Cap A", "capatokenzz links [[cap-b]].", proj="BananaOS"))
        self.put("projects/BananaOS/cap-b.md", self.note("Cap B", "capbtokenzz body.", proj="BananaOS"))
        self.quiet_index()
        for proj in ("bananaos", "BananaOS"):
            with redirect_stdout(io.StringIO()):
                r = B.search("capatokenzz", project=proj)
            self.assertTrue(r["passages"], (proj, r["passages"]))
        data = self.graph_json("projects/BananaOS/cap-a.md", "bananaos")
        self.assertIn(("projects/BananaOS/cap-a.md", "projects/BananaOS/cap-b.md"),
                      {(l["source"], l["target"]) for l in data["links"]})

    # ---------- retrieval: expand backlinks ----------

    def test_expand_suffix_link_and_code_example_excluded(self):
        self.put("projects/alpha/lonely.md", self.note("Lonely Page", "lonelyzz unique token here."))
        self.put("projects/alpha/linker.md", self.note("Linker", "Link via [[alpha/lonely]] suffix form."))
        self.put("projects/alpha/code-linker.md", self.note(
            "Code Linker", "Example only:\n```\n[[lonely]]\n```\n"))
        self.quiet_index()
        buf = io.StringIO()
        with redirect_stdout(buf):
            r = B.search("lonelyzz", project="alpha", expand=True)
        paths = [p["path"] for p in r["passages"]]
        self.assertIn("projects/alpha/linker.md", paths)          # [[alpha/lonely]] suffix form
        self.assertNotIn("projects/alpha/code-linker.md", paths)  # fenced example is not a link

    def test_expand_ambiguous_stem_still_never_attaches(self):
        for proj, tok in (("pa", "paoverviewzz"), ("pb", "pboverviewzz")):
            self.put(f"projects/{proj}/overview.md",
                     f"---\ntitle: {proj.upper()} Overview\nproject: {proj}\ntype: fact\n"
                     f"status: verified\n---\n\n# Overview\n{tok} body.\n")
        self.put("projects/pb/linker.md", self.note("Pb Linker", "see [[overview]] for the page.", proj="pb"))
        self.quiet_index()
        buf = io.StringIO()
        with redirect_stdout(buf):
            r = B.search("pboverviewzz", project="all", expand=True)
        paths = [p["path"] for p in r["passages"]]
        self.assertTrue(any(p.endswith("projects/pb/overview.md") for p in paths), paths)
        self.assertFalse(any("linker" in p or "projects/pa/" in p for p in paths), paths)

    # ---------- assimilation: objective link forms ----------

    def test_checkpoint_updates_note_with_unquoted_objective_link(self):
        self.put("projects/alpha/goal.md",
                 "---\ntitle: Goal\nproject: alpha\ntype: objective\nstatus: unresolved\n"
                 "done_when: \"done\"\nnext: \"step\"\nupdated: 2026-01-01\n---\n\nGoal.\n")
        self.put("projects/alpha/cp.md",
                 "---\ntitle: Checkpoint goal\nproject: alpha\ntype: handoff\ncheckpoint: \"true\"\n"
                 "status: hypothesis\nobjective: [[projects/alpha/goal]]\nupdated: 2026-01-01\n"
                 "source: file:1\ntags: []\n---\n\nOld summary.\n")
        with redirect_stdout(io.StringIO()):
            rc = B.checkpoint("projects/alpha/goal.md", "New summary text.",
                              title="Checkpoint goal", project="alpha")
        self.assertEqual(rc, 0)
        names = sorted(p.name for p in (B.VAULT / "projects/alpha").glob("*.md"))
        self.assertEqual(names, ["cp.md", "goal.md"])  # updated in place, no duplicate checkpoint
        self.assertIn("New summary text.", (B.VAULT / "projects/alpha/cp.md").read_text(encoding="utf-8"))

    def test_ambiguous_title_cannot_claim_a_checkpoint(self):
        targets = B._objective_lookup([("projects/alpha/a.md", "Goal Two"),
                                       ("projects/beta/b.md", "Goal Two")])
        self.assertIsNone(targets["goal-two"])
        self.assertIsNone(targets["goal two"])
        self.assertEqual(targets["alpha/a"], "projects/alpha/a.md")

    def test_health_recognises_title_linked_handoff(self):
        self.put("projects/alpha/mission.md",
                 "---\ntitle: Goal Two\nproject: alpha\ntype: objective\nstatus: unresolved\n"
                 "done_when: \"done\"\nnext: \"step\"\nupdated: 2026-01-02\n---\n\nGoal.\n")
        self.put("projects/alpha/handoff-two.md",
                 "---\ntitle: Handoff Two\nproject: alpha\ntype: handoff\nstatus: hypothesis\n"
                 "objective: [[goal-two]]\nupdated: 2026-01-03\n---\n\nHandoff.\n")
        db = B.connect()
        try:
            hr = B.health_report(db)
        finally:
            db.close()
        self.assertEqual(hr["checkpoints"]["missing"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
