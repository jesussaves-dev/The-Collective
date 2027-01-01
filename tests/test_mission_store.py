"""One mission store (index/swarms/<id>.json): limits, retries, stop/resume,
human-only approval, result + usage accounting, execution-boundary approval
handshake. Synthetic drones only (BORG_DRONE_CMD), disposable stores."""
import importlib.util
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def load_brain():
    spec = importlib.util.spec_from_file_location("brain_mission_store", REPO / "brain" / "brain.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


B = load_brain()

FAKE = r'''
import json, sys, time
prompt, result = sys.argv[1], sys.argv[2]
t = open(prompt).read()
out = {"summary": "did: " + t.splitlines()[0][:60], "model": "fake/model-1", "executor": "fake",
       "usage": {"promptTokens": 100, "completionTokens": 50, "costUsd": 0.01, "steps": 2}}
if "SPAWNCHILD" in t:
    import subprocess
    child = subprocess.Popen(["sleep", "60"])
    open("child.pid", "w").write(str(child.pid))
    time.sleep(30)
if "SLEEPME" in t:
    time.sleep(30)
if "BLOCKME" in t:
    out["blocked"] = ["remote git push"]
    json.dump(out, open(result, "w")); sys.exit(75)
if "PRIOR" in t:
    out["summary"] = "saw-prior" if "REFERENCE ONLY" in t else "no-prior"
json.dump(out, open(result, "w"))
sys.exit(7 if "FAILME" in t else 0)
'''


class MissionStore(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mission-"))
        self.store = self.tmp / "index" / "swarms"
        self.cwd = self.tmp / "ws"
        self.cwd.mkdir()
        fake = self.tmp / "drone.py"
        fake.write_text(FAKE)
        self._env = {k: os.environ.get(k) for k in ("BORG_SWARM_DIR", "BORG_DRONE_CMD", "BORG_HEARTBEAT_MS", "BORG_TASK_TTL_MS")}
        os.environ["BORG_SWARM_DIR"] = str(self.store)
        os.environ["BORG_DRONE_CMD"] = f"python3 {fake} {{prompt}} {{result}}"
        os.environ["BORG_HEARTBEAT_MS"] = "250"
        os.environ["BORG_TASK_TTL_MS"] = "3000"

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, *waves):
        return {"waves": [{"name": f"W{i}", "tasks": tasks} for i, tasks in enumerate(waves, 1)]}

    def deploy(self, plan, **kw):
        kw.setdefault("retries", 0)
        rc, out = B.queen_deploy(self.store, "synthetic goal", cwd=str(self.cwd), plan=plan, new=True, **kw)
        self.assertEqual(rc, 0, out)
        return out["id"]

    def load(self, sid):
        return json.loads((self.store / f"{sid}.json").read_text())

    def task(self, sw, tid):
        return next(t for w in sw["waves"] for t in w["tasks"] if t["id"] == tid)

    def test_settings_file_sets_defaults_and_malformed_values_never_unlimit(self):
        self.store.mkdir(parents=True)
        (self.store.parent / "borg-settings.json").write_text(json.dumps(
            {"maxDispatches": 7, "maxConcurrency": 99, "maxCostUsd": -5, "maxTokens": "lots", "taskRetries": 2}))
        st = B.borg_settings(self.store)
        self.assertEqual((st["maxDispatches"], st["maxConcurrency"], st["taskRetries"]), (7, 16, 2))
        self.assertIsNone(st["maxCostUsd"])
        self.assertIsNone(st["maxTokens"])
        rc, out = B.queen_deploy(self.store, "g", cwd=str(self.cwd), new=True)
        sw = self.load(out["id"])
        self.assertEqual((sw["maxDispatches"], sw["maxConcurrency"], sw["maxFailures"], sw["reserveReview"]), (7, 16, 4, 1))

    def test_plan_cannot_self_approve_and_staging_gate_marks_tasks(self):
        sid = self.deploy(self.plan(
            [{"id": "a", "role": "gatherer", "title": "read the docs", "approved": True}],
            [{"id": "b", "role": "builder", "title": "git push origin main", "approved": True,
              "approvalReasons": [B.SENTINEL_SELF_GRANT]}]))
        sw = self.load(sid)
        self.assertNotIn("requiresApproval", self.task(sw, "a"))
        b = self.task(sw, "b")
        self.assertTrue(b["requiresApproval"])
        self.assertFalse(b["approved"])
        self.assertEqual(b["approvalReasons"], ["remote git push"])

    def test_run_records_results_usage_and_shares_prior_results_as_reference(self):
        sid = self.deploy(self.plan(
            [{"id": "g", "role": "gatherer", "title": "gather"}],
            [{"id": "b", "role": "builder", "title": "PRIOR build"}],
            [{"id": "r", "role": "auditor", "title": "audit"}]))
        rc, out = B.queen_run(self.store, sid)
        self.assertEqual(rc, 0, out)
        sw = self.load(sid)
        self.assertFalse(sw["active"])
        self.assertEqual(self.task(sw, "b")["result"], "saw-prior")
        self.assertEqual(self.task(sw, "g")["model"], "fake/model-1")
        self.assertEqual(sw["usage"]["promptTokens"], 300)
        self.assertEqual(sw["usage"]["completionTokens"], 150)
        self.assertAlmostEqual(sw["usage"]["costUsd"], 0.03)

    def test_spending_limit_refuses_further_dispatch(self):
        sid = self.deploy(self.plan(
            [{"id": "g1", "role": "gatherer", "title": "one"}, {"id": "g2", "role": "gatherer", "title": "two"}],
            [{"id": "b", "role": "builder", "title": "three"}]), max_cost_usd=0.015, concurrency=1)
        rc, out = B.queen_run(self.store, sid)
        sw = self.load(sid)
        self.assertEqual(sw["dispatchesUsed"], 2)
        self.assertIn("spending limit", sw["lastCheckpoint"])
        rc, out = B.queen_dispatch(self.store, sid, "scout", "more")
        self.assertEqual(rc, 3)
        self.assertIn("spending limit", out["reason"])

    def test_bounded_retry_then_failure(self):
        sid = self.deploy(self.plan([{"id": "f", "role": "gatherer", "title": "FAILME"}]), retries=1, failures=4)
        B.queen_run(self.store, sid)
        sw = self.load(sid)
        t = self.task(sw, "f")
        self.assertEqual((t["status"], t["attempts"], sw["failures"], sw["dispatchesUsed"]), ("failed", 2, 2, 2))

    def test_stop_from_another_interface_terminates_in_flight_drone(self):
        sid = self.deploy(self.plan([{"id": "s", "role": "gatherer", "title": "SLEEPME"}]))
        done = {}
        th = threading.Thread(target=lambda: done.update(r=B.queen_run(self.store, sid)))
        th.start()
        for _ in range(100):
            if self.task(self.load(sid), "s")["status"] == "running":
                break
            time.sleep(0.05)
        rc, out = B.queen_stop(self.store, sid, "operator test stop")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["terminating"], ["s"])
        th.join(timeout=15)
        self.assertFalse(th.is_alive(), "stop did not terminate the drone")
        sw = self.load(sid)
        self.assertTrue(sw["halted"])
        self.assertEqual(self.task(sw, "s")["status"], "pending")  # checkpointed, resumable
        self.assertEqual(B.queen_dispatch(self.store, sid, "scout", "x")[0], 3)
        rc, out = B.queen_resume(self.store, sid)
        self.assertEqual(rc, 0, out)
        self.assertTrue(self.load(sid)["active"])

    def test_breaker_resume_requires_explicit_reset(self):
        sid = self.deploy(self.plan([{"id": "f", "role": "gatherer", "title": "FAILME"}]), failures=1)
        B.queen_run(self.store, sid)
        self.assertTrue(self.load(sid)["halted"])
        self.assertEqual(B.queen_resume(self.store, sid)[0], 3)
        rc, _ = B.queen_resume(self.store, sid, reset_failures=True)
        self.assertEqual(rc, 0)
        self.assertEqual(self.task(self.load(sid), "f")["status"], "pending")

    def test_boundary_block_becomes_human_approval_then_single_use(self):
        sid = self.deploy(self.plan([{"id": "p", "role": "builder", "title": "BLOCKME release step"}]))
        B.queen_run(self.store, sid)
        sw = self.load(sid)
        t = self.task(sw, "p")
        self.assertEqual(t["status"], "pending")
        self.assertTrue(t["requiresApproval"])
        self.assertEqual(t["approvalReasons"], ["remote git push"])
        self.assertIn("awaits human approval", sw["lastCheckpoint"])
        # Drone cannot spend an approval that does not exist yet.
        self.assertIsNone(B.queen_consume_approval(self.store, sid, ["remote git push"]))
        rc, out = B.queen_approve(self.store, sid, "p", actor="test-human", pre_run=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(B.queen_consume_approval(self.store, sid, ["remote git push"]), "p")
        self.assertIsNone(B.queen_consume_approval(self.store, sid, ["remote git push"]))
        self.assertIsNone(B.queen_consume_approval(self.store, sid, [B.SENTINEL_SELF_GRANT]))

    def test_cli_approve_refuses_without_an_interactive_terminal(self):
        import io
        from contextlib import redirect_stdout
        sid = self.deploy(self.plan([{"id": "p", "role": "builder", "title": "git push origin main"}]))
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = B.main(["swarm", "approve", sid, "p"])
        self.assertEqual(rc, 3)
        self.assertIn("human act", buf.getvalue())
        self.assertFalse(self.task(self.load(sid), "p")["approved"])

    def test_cancel_of_live_task_requests_owner_termination(self):
        sid = self.deploy(self.plan([{"id": "s", "role": "gatherer", "title": "SLEEPME"}]))
        th = threading.Thread(target=lambda: B.queen_run(self.store, sid))
        th.start()
        for _ in range(100):
            if self.task(self.load(sid), "s")["status"] == "running":
                break
            time.sleep(0.05)
        rc, out = B.queen_cancel(self.store, sid, "s")
        self.assertEqual(rc, 3)
        self.assertTrue(out["cancelRequested"])
        th.join(timeout=15)
        self.assertFalse(th.is_alive())
        sw = self.load(sid)
        t = self.task(sw, "s")
        self.assertEqual((t["status"], t.get("held"), sw["dispatchesUsed"]), ("pending", True, 1))
        self.assertIn("held", sw["lastCheckpoint"])
        B.queen_resume(self.store, sid)
        self.assertNotIn("held", self.task(self.load(sid), "s"))

    def test_every_settled_drone_lands_in_the_shared_ledger(self):
        sid = self.deploy(self.plan([{"id": "a", "role": "gatherer", "title": "one"},
                                     {"id": "b", "role": "gatherer", "title": "two"}]))
        rc, _ = B.queen_run(self.store, sid)
        self.assertEqual(rc, 0)
        g = B.global_usage(self.store)
        self.assertEqual((g["dispatches"], g["reported"], g["promptTokens"], g["completionTokens"]), (2, 2, 200, 100))
        self.assertAlmostEqual(g["costUsd"], 0.02)

    def test_daily_limit_holds_across_missions(self):
        self.store.mkdir(parents=True, exist_ok=True)
        (self.store.parent / "borg-settings.json").write_text(json.dumps({"globalMaxCostUsdPerDay": 0.015}))
        first = self.deploy(self.plan([{"id": "a", "role": "gatherer", "title": "one"},
                                       {"id": "b", "role": "gatherer", "title": "two"}]))
        B.queen_run(self.store, first)
        sw = self.load(first)
        # 0.01 spent after the first drone, still under; 0.02 after the second, over.
        self.assertEqual(sw["dispatchesUsed"], 2)
        second = self.deploy(self.plan([{"id": "c", "role": "gatherer", "title": "three"}]))
        rc, out = B.queen_dispatch(self.store, second)
        self.assertNotEqual(rc, 0)
        self.assertIn("Daily spending limit", json.dumps(out))
        self.assertEqual(self.load(second)["dispatchesUsed"], 0)

    def test_limits_refuse_executors_that_cannot_report_usage(self):
        os.environ["BORG_DRONE_CMD"] = "true {prompt}"  # writes no result file
        sid = self.deploy(self.plan([{"id": "a", "role": "gatherer", "title": "one"}]), max_cost_usd=1.0)
        rc, out = B.queen_dispatch(self.store, sid)
        self.assertNotEqual(rc, 0)
        self.assertIn("does not account for each provider call", json.dumps(out))
        (self.store.parent / "borg-settings.json").write_text(json.dumps({"allowUnmeteredDrones": True}))
        rc, out = B.queen_dispatch(self.store, sid)
        self.assertEqual(rc, 0, out)

    def test_stop_terminates_everything_the_drone_started(self):
        sid = self.deploy(self.plan([{"id": "s", "role": "gatherer", "title": "SPAWNCHILD"}]))
        th = threading.Thread(target=lambda: B.queen_run(self.store, sid))
        th.start()
        marker = None
        deadline = time.time() + 10
        while time.time() < deadline and marker is None:
            try:
                marker = int((self.cwd / "child.pid").read_text())
            except (OSError, ValueError):
                time.sleep(0.05)
        self.assertIsNotNone(marker, "fake drone never started its child")
        B.queen_stop(self.store, sid, "operator test stop")
        th.join(timeout=20)
        self.assertFalse(th.is_alive())
        for _ in range(50):
            try:
                os.kill(marker, 0)
            except ProcessLookupError:
                break
            try:
                if Path(f"/proc/{marker}/stat").read_text().split()[2] == "Z":
                    break
            except OSError:
                break
            time.sleep(0.1)
        else:
            self.fail("the drone's child survived the stop")

    def test_invalid_plans_fail_closed(self):
        for plan in ({"waves": []}, {"waves": [{"tasks": [{"id": "x"}, {"id": "x"}]}]},
                     {"waves": [{"tasks": [{"id": str(i)} for i in range(17)]}]}, [1, 2]):
            rc, out = B.queen_deploy(self.store, "g", cwd=str(self.cwd), plan=plan, new=True)
            self.assertEqual(rc, 2, (plan, out))


if __name__ == "__main__":
    unittest.main(verbosity=2)
