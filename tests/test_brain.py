#!/usr/bin/env python3
import concurrent.futures, io, json, os, shutil, sqlite3, sys, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "brain"))
import brain as B

class BrainTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ); env.start(); self.addCleanup(env.stop)
        os.environ.pop("BRAIN_NO_METRICS", None)  # these tests read the metrics they cause
        self.tmp = Path(tempfile.mkdtemp(prefix="brain-test-"))
        B.VAULT = self.tmp / "vault"; B.DB = self.tmp / "index" / "brain.db"
        B.LOCK = B.VAULT / ".brain" / "write.lock"
        for d in ("00-inbox", "shared", "journal"): (B.VAULT / d).mkdir(parents=True, exist_ok=True)
        (B.VAULT / "projects").mkdir(exist_ok=True)
    def tearDown(self): shutil.rmtree(self.tmp, ignore_errors=True)
    def rem(self, *a, **k):
        with redirect_stdout(io.StringIO()):
            return B.remember(*a, **k)

    def test_remember_search_project_isolation(self):
        self.assertEqual(self.rem("RGDS idle drain", "Idle drain traced to nemu polling loop in rgds power.",
                                  project="bananaos", typ="discovery", status="verified"), 0)
        self.rem("Peelosophy onboarding", "Onboarding flow uses rgds naming for a screen. unrelated token zxqw.",
                 project="peelosophy", typ="fact", status="verified")
        r = B.search("rgds idle drain", project="bananaos", budget=500)
        self.assertTrue(r["passages"] and "idle drain" in r["passages"][0]["text"].lower())
        r2 = B.search("zxqw", project="bananaos", budget=500)
        self.assertEqual(r2["passages"], [])  # other project never leaks by default
        r3 = B.search("zxqw", project="all", budget=500)
        self.assertTrue(r3["passages"])       # explicit broadening works

    def test_secret_refused_nothing_written(self):
        with redirect_stdout(io.StringIO()):
            rc = B.remember("Bad", "password: hunter2secretvalue", project="shared")
        self.assertEqual(rc, 2)
        self.assertEqual(list(B.VAULT.rglob("bad*.md")), [])

    def test_dedup_and_conflict_versioning(self):
        self.rem("IRQ affinity", "Pin IRQ 42 to CPU2.", project="bananaos", status="verified")
        self.rem("IRQ affinity", "Pin IRQ 42 to CPU2.", project="bananaos", status="verified")
        files = list((B.VAULT / "projects/bananaos").glob("irq-affinity*.md"))
        self.assertEqual(len(files), 1)  # idempotent dedup
        self.rem("IRQ affinity", "Pin IRQ 42 to CPU3, CPU2 throttles.", project="bananaos", status="verified")
        files = list((B.VAULT / "projects/bananaos").glob("irq-affinity*.md"))
        self.assertEqual(len(files), 2)  # conflict preserved as new version
        txt = "".join(p.read_text() for p in files)
        self.assertIn("supersedes:", txt)

    def test_stale_excluded_then_included(self):
        self.rem("Old clocksource", "Use legacy plat clocksource acpi_pm always.", project="bananaos")
        p = next((B.VAULT / "projects/bananaos").glob("old-clocksource.md"))
        with redirect_stdout(io.StringIO()): B.update_note(str(p.relative_to(B.VAULT)), status="stale")
        self.assertEqual(B.search("acpi_pm clocksource", project="bananaos")["passages"], [])
        self.assertTrue(B.search("acpi_pm clocksource", project="bananaos", include_stale=True)["passages"])

    def test_token_budget_enforced(self):
        big = " ".join([f"word{i} flubber{i%7}" for i in range(3000)])
        self.rem("Huge note", big, project="shared", status="verified")
        r = B.search("flubber3", project="shared", budget=200)
        self.assertIn("flubber3", r["passages"][0]["text"])
        self.assertLessEqual(r["tokens"], 200)

    def test_concurrent_writes_no_loss(self):
        def one(i):
            return B.remember(f"Note {i}", f"unique body token{i} content.", project="shared", status="verified")
        with redirect_stdout(io.StringIO()), concurrent.futures.ThreadPoolExecutor(8) as ex:
            rcs = list(ex.map(one, range(24)))
        self.assertTrue(all(rc == 0 for rc in rcs))
        for i in range(24):
            hits = B.search(f"token{i}", project="shared", budget=400)["passages"]
            self.assertEqual([p["path"] for p in hits], [f"shared/note-{i}.md"])

    def test_interrupted_index_keeps_old_data(self):
        self.rem("Committed fact", "committed tokenalpha here.", project="shared", status="verified")
        # simulate crash mid-index: uncommitted transaction on a separate connection
        db = B.connect()
        db.execute("BEGIN"); db.execute("DELETE FROM chunks"); db.close()  # never commits
        r = B.search("tokenalpha", project="shared", budget=400)
        self.assertTrue(r["passages"])
        with redirect_stdout(io.StringIO()): B.do_index(full=True)  # recovery path
        self.assertTrue(B.search("tokenalpha", project="shared", budget=400)["passages"])

    def test_render_single_frontmatter_delimiter(self):
        out = B.render_note({"title": "T", "aliases": ["a"]}, "body")
        self.assertTrue(out.startswith("---\ntitle:"))
        self.assertEqual(out.count("\n---\n"), 1)
        self.assertIn("aliases:", out)  # unknown Obsidian keys preserved

    def test_unicode_search(self):
        self.rem("Café notes", "café naïve crème brûlée passage.", project="shared", status="verified")
        self.assertTrue(B.search("café", project="shared")["passages"])
        self.assertTrue(B.search("crème", project="shared")["passages"])

    def test_metadata_secret_refused(self):
        with redirect_stdout(io.StringIO()):
            rc = B.remember("Ok title", "clean body", project="shared", source="password: hunter2secretvalue")
        self.assertEqual(rc, 2)
        with redirect_stdout(io.StringIO()):
            rc = B.remember("Ok title", "clean body", project="shared", tags=["api_key=abcdefgh12345678"])
        self.assertEqual(rc, 2)

    def test_expand_does_not_leak_secret_or_other_project(self):
        self.rem("Fact Note", "zzqfactkeyword here.", project="bananaos", status="verified")
        d = B.VAULT / "projects/peelosophy"; d.mkdir(parents=True, exist_ok=True)
        (d / "secret.md").write_text("---\ntitle: Secret\nproject: peelosophy\ntype: fact\nstatus: verified\n"
            "tags: []\ncreated: 2026-12-29\nupdated: 2026-12-29\n---\n\nleakedpasswordvalue [[Fact Note]] hunter2secretvalue\n")
        # note: secret scanner only flags assignment patterns; use one:
        (d / "secret.md").write_text("---\ntitle: Secret\nproject: peelosophy\ntype: fact\nstatus: verified\n"
            "tags: []\ncreated: 2026-12-29\nupdated: 2026-12-29\n---\n\npassword: hunter2secretvalue [[Fact Note]]\n")
        B.do_index()
        r = B.search("zzqfactkeyword", project="bananaos", expand=True)
        texts = " ".join(p["text"] for p in r["passages"])
        self.assertNotIn("hunter2secretvalue", texts)
        self.assertTrue(all(p["project"] in ("bananaos", "shared") for p in r["passages"]))

    def test_outside_vault_update_rejected(self):
        outside = self.tmp / "outside.md"; outside.write_text("keep me\n")
        with redirect_stdout(io.StringIO()):
            rc = B.update_note(str(outside), status="verified")
        self.assertEqual(rc, 2)
        self.assertEqual(outside.read_text(), "keep me\n")

    def test_older_mtime_restore_gets_indexed(self):
        self.rem("Original", "originaltoken here.", project="shared", status="verified")
        d = B.VAULT / "shared"
        restored = d / "restored.md"
        restored.write_text("---\ntitle: Restored\nproject: shared\ntype: fact\nstatus: verified\n"
            "tags: []\ncreated: 2026-01-01\nupdated: 2026-01-01\n---\n\nrestoredtokenzz passage.\n")
        import os, time
        old = time.time() - 7200
        os.utime(restored, (old, old))  # older than DB file: must still index via manifest diff
        self.assertTrue(B.search("restoredtokenzz", project="shared")["passages"])

    def test_secret_formats_json_prefixed_and_families(self):
        for payload in ['{"password": "s3cr3tpass99"}', "db_password: s3cr3tpass99",
                        "client_secret=abcdefgh99", "github_pat_" + "11ABCDEFGKl9z8y7x6w5v4u3t2s1",
                        "glpat-" + "1234567890abcdefgh", "xoxb-" + "1234567890abcd"]:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(B.remember("Probe", payload, project="shared"), 2, payload)
        # placeholder words must NOT be treated as secrets
        with redirect_stdout(io.StringIO()):
            self.assertEqual(B.remember("Auth config",
                "The api_key: required for this endpoint; token: rotation is mandatory here.", project="shared"), 0)

    def test_mtime_only_change_converges(self):
        self.rem("Touch note", "touchconverge body here.", project="shared", status="verified")
        import os, time
        p = next((B.VAULT / "shared").glob("touch-note.md"))
        old = time.time() - 86400; os.utime(p, (old, old))
        with redirect_stdout(io.StringIO()): B.do_index()
        db = B.connect()
        stored = db.execute("SELECT mtime FROM notes WHERE path LIKE '%touch-note%'").fetchone()[0]
        db.close()
        self.assertAlmostEqual(stored, old, delta=2)  # manifest reconciled, no perpetual rescan

    def test_update_rejects_non_md_and_dirpart_fallback(self):
        cfg = B.VAULT / "shared" / "cfg.json"; cfg.write_text("{}\n")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(B.update_note("shared/cfg.json", status="stale"), 2)
        self.assertEqual(cfg.read_text(), "{}\n")
        d = B.VAULT / "projects/peelosophy"; d.mkdir(parents=True, exist_ok=True)
        n = d / "onlyname.md"; n.write_text("---\ntitle: Only\nproject: peelosophy\ntype: fact\nstatus: verified\n---\n\nbody text here.\n")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(B.update_note("shared/onlyname.md", status="stale"), 2)  # dir part present: no basename fallback

    def test_metrics_no_raw_query_and_bounded(self):
        with redirect_stdout(io.StringIO()):
            B.search("zqxwsecretprobe987", project="shared")
        raw = B.metrics_path().read_text()
        self.assertNotIn("zqxwsecretprobe987", raw)          # hashed only
        self.assertIn(B.qhash("zqxwsecretprobe987"), raw)
        # bounded: force tiny cap, append beyond it, file trims to keep-lines
        old_cap, old_keep = B.METRICS_MAX_BYTES, B.METRICS_KEEP_LINES
        try:
            B.METRICS_MAX_BYTES, B.METRICS_KEEP_LINES = 400, 5
            for i in range(30): B.log_event("search", proj="shared", results=1, tokens=1, ms=1, expand=False)
        finally:
            B.METRICS_MAX_BYTES, B.METRICS_KEEP_LINES = old_cap, old_keep
        lines = B.metrics_path().read_text().splitlines()
        self.assertLessEqual(B.metrics_path().stat().st_size, 400 + 200)
        self.assertLessEqual(len(lines), 8)

    def test_metrics_failsilent_and_feedback(self):
        # unwritable metrics location must not break search
        saved = B.DB
        try:
            B.DB = B.ROOT / "nonexistent-dir-xyz" / "brain.db"  # parent creation inside log_event is fine; make file a dir instead
            bad = B.metrics_path(); bad.mkdir(parents=True, exist_ok=True)
            with redirect_stdout(io.StringIO()):
                B.log_event("search", proj="shared")  # must not raise
        finally:
            B.DB = saved
            import shutil; shutil.rmtree(B.ROOT / "nonexistent-dir-xyz", ignore_errors=True)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(B.feedback("bogus"), 2)
            self.assertEqual(B.feedback("miss"), 0)

    def test_metrics_report_aggregation(self):
        self.rem("Metrx", "metrxbody token here.", project="shared", status="verified")
        with redirect_stdout(io.StringIO()):
            B.search("metrxbody", project="shared")
            B.search("zzqqxxnomatch", project="shared")
            B.resume(project="shared", budget=300)
            B.feedback("irrelevant")
        with redirect_stdout(io.StringIO()):
            rep = B.metrics_report(days=30)
        self.assertGreaterEqual(rep["searches"], 2)
        self.assertGreater(rep["miss_rate"], 0)
        self.assertGreaterEqual(rep["resumes"], 1)
        self.assertEqual(rep["feedback"].get("irrelevant", 0), 1)
        self.assertIsNotNone(rep["search_tokens_mean"])

    def test_human_fallback_when_no_agent_match(self):
        d = B.VAULT / "projects/bananaapps"; d.mkdir(parents=True, exist_ok=True)
        (d / "overview.md").write_text(
            "---\ntitle: Banana Apps Overview\nproject: bananaapps\ntype: fact\nstatus: verified\n---\n\n"
            "# Overview\nonlyhumanstepzz content lives here.\n")
        with redirect_stdout(io.StringIO()):
            B.do_index()
            r = B.search("onlyhumanstepzz", project="bananaapps")
        self.assertTrue(any(p["path"].endswith("overview.md") for p in r["passages"]), r["passages"])
        self.assertTrue(all(p.get("via") == "human-fallback" for p in r["passages"]), r["passages"])
        ev = json.loads(B.metrics_path().read_text().strip().splitlines()[-1])
        self.assertEqual(ev["results"], 0, ev)          # still counts as an agent miss
        self.assertGreaterEqual(ev.get("fallback", 0), 1, ev)

    def test_expand_ambiguous_stem_never_attaches_cross_project(self):
        for proj, tok in (("pa", "paoverviewzz"), ("pb", "pboverviewzz")):
            d = B.VAULT / f"projects/{proj}"; d.mkdir(parents=True, exist_ok=True)
            (d / "overview.md").write_text(
                f"---\ntitle: {proj.upper()} Overview\nproject: {proj}\ntype: fact\nstatus: verified\n---\n\n# Overview\n{tok} body.\n")
        self.rem("Pb Linker", "see [[overview]] for the page.", project="pb", status="verified")
        with redirect_stdout(io.StringIO()):
            B.do_index()
            r = B.search("pboverviewzz", project="all", expand=True)
        paths = [p["path"] for p in r["passages"]]
        self.assertTrue(any(p.endswith("projects/pb/overview.md") for p in paths), paths)
        self.assertFalse(any("pb-linker" in p or "projects/pa/" in p for p in paths), paths)

    def test_expand_pulls_path_and_title_link_backlinks(self):
        # B is the picked note (unique token). A links to B by vault path;
        # C links to B by title slug (the supersedes form). Expand must pull
        # both, once each, and never duplicate an already-picked passage.
        self.rem("Target Beta", "betatokenzz unique body here.", project="shared", status="verified")
        a = self.rem("Linker Alpha", "See [[shared/target-beta|Beta]] for details alphatoken.", project="shared", status="verified")
        c = self.rem("Linker Gamma", "Supersedes [[target-beta]] gammatoken text.", project="shared", status="verified")
        with redirect_stdout(io.StringIO()):
            B.do_index()
            r = B.search("betatokenzz", project="shared", expand=True)
        paths = [p["path"] for p in r["passages"]]
        self.assertEqual(len(paths), len(set(paths)), paths)
        self.assertTrue(any("linker-alpha" in p for p in paths), paths)
        self.assertTrue(any("linker-gamma" in p for p in paths), paths)
        with redirect_stdout(io.StringIO()):
            r2 = B.search("betatokenzz", project="shared", expand=False)
        self.assertFalse(any("linker" in p["path"] for p in r2["passages"]))

    def test_human_layer_report_flags_broken_and_stale(self):
        d = B.VAULT / "projects/bananaos"; d.mkdir(parents=True, exist_ok=True)
        (d / "overview.md").write_text(
            "---\ntitle: BananaOS Overview\nproject: bananaos\ntype: fact\nstatus: verified\nupdated: 2026-01-01\n---\n\n"
            "# Overview\nGood [[projects/bananaos/overview]] bad [[projects/bananaos/nope-missing]].\n")
        agent = self.rem("Fresh Agent Note", "freshtoken body.", project="bananaos", status="verified")
        with redirect_stdout(io.StringIO()):
            B.do_index()
        db = B.connect()  # default tuple factory, exactly like doctor's connection
        try: rep = B.human_layer_report(db)
        finally: db.close()
        self.assertEqual(rep["broken_links"], 1, rep)
        self.assertIn("bananaos", rep["stale_overviews"], rep)
        self.assertIn("bananaos", rep["dashboard_missing_projects"], rep)  # no Dashboard.md in fixture vault

    def test_human_pages_excluded_unless_asked(self):
        # agent record with a distinctive token
        self.rem("Etcher Warning", "etcherwarningzz token here.", project="shared", status="verified")
        d = B.VAULT / "shared"; d.mkdir(parents=True, exist_ok=True)
        (d / "overview.md").write_text(
            "---\ntitle: Shared Overview\nproject: shared\ntype: fact\nstatus: verified\n---\n\n"
            "# Overview\netcherwarningzz explained at length for humans here.\n")
        with redirect_stdout(io.StringIO()):
            B.do_index()
            r1 = B.search("etcherwarningzz", project="shared")
            r2 = B.search("shared overview", project="shared")
        paths1 = [p["path"] for p in r1["passages"]]
        self.assertTrue(any("etcher-warning" in p for p in paths1), paths1)
        self.assertFalse(any(p.endswith("overview.md") for p in paths1), paths1)
        self.assertTrue(any(p.endswith("overview.md") for p in [x["path"] for x in r2["passages"]]))

    def test_resume_and_triage_ignore_human_pages(self):
        d = B.VAULT / "shared"; d.mkdir(parents=True, exist_ok=True)
        (d / "overview.md").write_text(
            "---\ntitle: Shared Overview\nproject: shared\ntype: fact\nstatus: verified\n---\n\n"
            "# Overview\netcherwarningzz explained at length for humans here.\n")
        with redirect_stdout(io.StringIO()):
            B.do_index()
            buf = io.StringIO()
            with redirect_stdout(buf):
                B.resume(project="shared", reindex=False)
            out = buf.getvalue()
            v = B.triage("Shared Overview", "etcherwarningzz explained at length for humans here.", project="shared")
        self.assertNotIn("overview.md", out)
        self.assertIsNone(v["closest"], v)

    def test_handwritten_note_without_tooling_searchable(self):
        d = B.VAULT / "projects/bananaos"; d.mkdir(parents=True, exist_ok=True)
        (d / "manual.md").write_text("---\ntitle: Manual note\nproject: bananaos\ntype: fact\n"
            "status: verified\ntags: [inhand]\ncreated: 2026-12-29\nupdated: 2026-12-29\n---\n\n"
            "## Finding\n\nHand-written passage about quixoticlug handles sleep.\n")
        B.do_index()
        self.assertTrue(B.search("quixoticlug", project="bananaos")["passages"])

class QueenTest(unittest.TestCase):
    """Standalone brain Queen (swarm deploy/dispatch/run/cancel) against a
    fake drone command; mirrors the TS ownership/liveness/reserve semantics
    on the shared on-disk store."""

    PLAN = {"waves": [
        {"name": "Recon", "tasks": [
            {"id": "w1-gather", "role": "gatherer", "title": "gather things"},
            {"id": "w1-analyze", "role": "analyst", "title": "analyze things"}]},
        {"name": "Build", "tasks": [
            {"id": "w2-build", "role": "builder", "title": "build it"}]},
        {"name": "Audit", "tasks": [
            {"id": "w3-audit", "role": "auditor", "title": "audit it"}]},
    ]}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="queen-test-"))
        self.store = self.tmp / "swarms"
        self.cwd = self.tmp / "ws"; self.cwd.mkdir()
        fake = self.tmp / "fake_drone.py"
        fake.write_text("import sys, time\nt = open(sys.argv[1]).read()\n"
                        "time.sleep(10) if 'SLEEPME' in t else None\n"
                        "sys.exit(7) if 'FAILME' in t else None\n")
        self._saved = {k: os.environ.get(k) for k in
                       ("BORG_SWARM_DIR", "BORG_DRONE_CMD", "BORG_TASK_TTL_MS", "BORG_HEARTBEAT_MS")}
        os.environ["BORG_SWARM_DIR"] = str(self.store)
        os.environ["BORG_DRONE_CMD"] = "python3 " + str(fake) + " {prompt}"
        os.environ["BORG_TASK_TTL_MS"] = "3000"
        os.environ["BORG_HEARTBEAT_MS"] = "250"
        self.plan = self.tmp / "plan.json"
        self.plan.write_text(json.dumps(self.PLAN))

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = B.main(["swarm", *args])
        out = buf.getvalue().strip()
        return rc, (json.loads(out) if out.startswith("{") else out)

    def deploy(self, sid_cwd=None, budget=5, cap=2, reserve=1, failures=2, retries=0):
        rc, r = self.cli("deploy", "--new", "--budget", str(budget), "--concurrency", str(cap),
                         "--failures", str(failures), "--reserve", str(reserve), "--retries", str(retries),
                         "--cwd", str(sid_cwd or self.cwd), "--plan", str(self.plan), "queen test goal")
        self.assertEqual(rc, 0, r)
        return r["id"]

    def load(self, sid):
        return json.loads((self.store / f"{sid}.json").read_text())

    def save(self, sw):
        (self.store / f"{sw['id']}.json").write_text(json.dumps(sw))

    def task(self, sw, tid):
        return next(t for w in sw["waves"] for t in w["tasks"] if t["id"] == tid)

    def test_deploy_dispatch_run_advances_waves(self):
        sid = self.deploy()
        sw = self.load(sid)
        self.assertTrue(sw["active"])
        self.assertEqual(len(sw["waves"]), 3)
        rc, r = self.cli("dispatch", sid, "--agent", "scout", "--task", "gather things")
        self.assertEqual(rc, 0, r)
        self.assertEqual(r["taskId"], "w1-gather")
        self.assertEqual(r["outcome"], "done")
        rc, r = self.cli("run", sid)
        self.assertEqual(rc, 0, r)
        sw = self.load(sid)
        self.assertFalse(sw["active"])
        self.assertEqual(sw["dispatchesUsed"], 4)
        self.assertTrue(all(t["status"] == "done" for w in sw["waves"] for t in w["tasks"]))

    def test_reserve_protects_final_slot_and_budget_exhausts(self):
        sid = self.deploy(budget=2, cap=1, reserve=1)
        rc, r = self.cli("dispatch", sid, "--agent", "task", "--task", "build early")
        self.assertEqual(rc, 0, r)
        rc, r = self.cli("dispatch", sid, "--agent", "task", "--task", "build again")
        self.assertEqual(rc, 3, r)
        self.assertIn("reserved for independent review", r["reason"])
        rc, r = self.cli("dispatch", sid, "--agent", "reviewer", "--task", "audit early")
        self.assertEqual(rc, 0, r)
        rc, r = self.cli("dispatch", sid, "--agent", "reviewer", "--task", "audit again")
        self.assertEqual(rc, 3, r)
        self.assertIn("exhausted", r["reason"])
        self.assertEqual(self.load(sid)["dispatchesUsed"], 2)

    def test_cancel_refuses_live_owner_resets_stale(self):
        sid = self.deploy()
        sw = self.load(sid)
        t = self.task(sw, "w1-gather")
        t["status"] = "running"; t["ownerPid"] = os.getpid(); t["ownerSession"] = "foreign"
        t["heartbeatAt"] = t["startedAt"] = B._iso_now()
        self.save(sw)
        rc, r = self.cli("cancel", sid, "w1-gather")
        self.assertEqual(rc, 3, r)
        self.assertIn("live process", r["reason"])
        # Dead owner pid (spawn + reap a short child) + expired heartbeat.
        import subprocess as sp
        dead = sp.Popen(["true"]); dead.wait()
        sw = self.load(sid)
        t = self.task(sw, "w1-gather")
        t["ownerPid"] = dead.pid; t["heartbeatAt"] = "2000-01-01T00:00:00+00:00"
        self.save(sw)
        rc, r = self.cli("cancel", sid, "w1-gather")
        self.assertEqual(rc, 0, r)
        t = self.task(self.load(sid), "w1-gather")
        self.assertEqual(t["status"], "pending")
        self.assertNotIn("ownerPid", t)

    def test_concurrency_cap_counts_live_foreign_task(self):
        sid = self.deploy(cap=1)
        sw = self.load(sid)
        t = self.task(sw, "w1-gather")
        t["status"] = "running"; t["ownerPid"] = os.getpid(); t["ownerSession"] = "foreign"
        t["heartbeatAt"] = t["startedAt"] = B._iso_now()
        self.save(sw)
        rc, r = self.cli("dispatch", sid, "--agent", "analyst", "--task", "analyze things")
        self.assertEqual(rc, 3, r)
        self.assertIn("Concurrency cap", r["reason"])

    def test_timeout_is_a_failure(self):
        sid = self.deploy()
        rc, r = self.cli("dispatch", sid, "--agent", "scout", "--task", "SLEEPME", "--timeout", "1")
        self.assertEqual(rc, 4, r)
        self.assertEqual(r["outcome"], "failed")
        t = self.task(self.load(sid), "w1-gather")
        self.assertEqual(t["status"], "failed")
        self.assertEqual(self.load(sid)["failures"], 1)

    def test_failed_drone_counts_failure_and_blocks_advance(self):
        sid = self.deploy()
        rc, r = self.cli("dispatch", sid, "--agent", "scout", "--task", "FAILME")
        self.assertEqual(rc, 4, r)
        sw = self.load(sid)
        self.assertEqual(sw["failures"], 1)
        self.assertEqual(sw["currentWave"], 1)
        self.assertEqual(self.task(sw, "w1-gather")["status"], "failed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
