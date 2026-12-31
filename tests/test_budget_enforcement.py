"""Limits that hold while drones run, and missions that end in a state that
says so. Regression tests for the first self-assessment mission, which spent
ten times its daily token limit, re-ran timed-out tasks for free and stayed
ACTIVE without an independent review. SIMULATION: loopback provider."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness import drone  # noqa: E402
from harness.missions import MissionHub, register_mission_tools  # noqa: E402
from harness.tools import ToolRegistry  # noqa: E402

PASS = "SUMMARY: checked\nVERDICT: PASS"


class Scripted:
    """OpenAI-shaped loopback server; `script(request, n)` returns
    (status, text or (tool, args), completion tokens, delay). Prompt tokens
    are a quarter of the request bytes. `cost` None: not reported."""

    def __init__(self, script, cost=0.0001):
        self.calls, self.lock = [], threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                req = json.loads(raw)
                with outer.lock:
                    n = len(outer.calls)
                    outer.calls.append({"request": req, "prompt": 0, "completion": 0})
                status, answer, completion, delay = script(req, n)
                if status == 200:
                    outer.calls[n].update(prompt=len(raw) // 4, completion=completion)
                time.sleep(delay)
                msg = {"content": answer} if isinstance(answer, str) else {"content": "", "tool_calls": [
                    {"id": f"c{n}", "type": "function",
                     "function": {"name": answer[0], "arguments": json.dumps(answer[1])}}]}
                usage = {"prompt_tokens": len(raw) // 4, "completion_tokens": completion}
                if cost is not None:
                    usage["cost"] = cost
                data = json.dumps({"model": req["model"], "choices": [{"message": msg}], "usage": usage}).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def spent(self):
        return sum(c["prompt"] + c["completion"] for c in self.calls)


def role_of(req):
    return req["messages"][0]["content"].split(" ", 1)[0].lower()


def used_tool(req):
    return any(m.get("role") == "tool" for m in req["messages"])


def reviewer(verdict):
    """Everyone reads a file once and reports; the auditor ends with `verdict`."""
    def script(req, _n):
        if not used_tool(req) and req.get("tools"):
            return 200, ("read_file", {"path": "a.txt", "limit": 5}), 20, 0
        return 200, (verdict if role_of(req) == "auditor" else "SUMMARY: done\nOUTCOME: ANSWERED"), 20, 0
    return script


@pytest.fixture
def lab(tmp_path, monkeypatch):
    for k in ("UNIMATRIX_VAULT", "UNIMATRIX_DB", "COLLECTIVE_ROOT", "COLLECTIVE_VAULT", "COLLECTIVE_DB",
              "BORG_DRONE_CMD", "BORG_SWARM_DIR"):
        monkeypatch.delenv(k, raising=False)
    root, work = tmp_path / "root", tmp_path / "work"
    (root / "index").mkdir(parents=True)
    work.mkdir()
    (work / "a.txt").write_text("some line of text to read\n" * 1500)
    monkeypatch.setenv("UNIMATRIX_ROOT", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("UNIMATRIX_API_KEY", "sk-" + "synthetic-lab-0000")
    monkeypatch.setenv("UNIMATRIX_MODEL", "synthetic/lab")
    monkeypatch.setenv("UNIMATRIX_DRONE_EXECUTOR", "unimatrix")
    monkeypatch.setenv("BRAIN_NO_METRICS", "1")
    monkeypatch.setenv("BORG_HEARTBEAT_MS", "250")
    servers = []

    class Lab:
        def __init__(self):
            self.hub = MissionHub(root, workspace=work)
            self.brain, self.root, self.work = self.hub.brain, root, work

        def settings(self, **kw):
            (root / "index" / "borg-settings.json").write_text(json.dumps({"droneExecutor": "unimatrix", **kw}))

        def provider(self, script, **kw):
            s = Scripted(script, **kw)
            servers.append(s)
            monkeypatch.setenv("UNIMATRIX_BASE_URL", s.url)
            return s

        def deploy(self, *waves, **kw):
            plan = [{"tasks": [{"id": i, "role": r, "title": f"task {i}", "prompt": p} for i, r, p in w]} for w in waves]
            kw.setdefault("origin", "queen")
            return self.hub.deploy("lab goal", plan, **kw)

        def run(self, sid, timeout=30):
            code, _ = self.brain.queen_run(self.hub.store, sid, timeout=timeout, layout=self.hub.layout())
            return code, self.hub.get(sid)

        def record(self, sid):
            return json.loads((self.hub.store / f"{sid}.json").read_text())

        def task(self, sid, tid):
            return next(t for w in self.record(sid)["waves"] for t in w["tasks"] if t["id"] == tid)

        def tools(self):
            reg = ToolRegistry()
            register_mission_tools(reg, self.hub)
            return lambda name, **kw: json.loads(reg.dispatch(name, kw))

    yield Lab()
    for s in servers:
        s.server.shutdown()
        s.server.server_close()


AUDIT = [("audit", "auditor", "check it")]


# -- priority 1: limits during execution --------------------------------------
def test_concurrent_drones_cannot_pass_the_daily_token_limit(lab):
    lab.settings(globalMaxTokensPerDay=60000, maxConcurrency=2, maxDispatches=6)

    def greedy(req, _n):  # never reports by itself, rereads the largest range
        if req.get("tools"):
            return 200, ("read_file", {"path": "a.txt", "limit": 2000}), 400, 0.02
        return 200, PASS if role_of(req) == "auditor" else "x\nOUTCOME: ANSWERED", 400, 0.02
    p = lab.provider(greedy)
    code, out = lab.deploy([("g1", "gatherer", "read"), ("g2", "gatherer", "read")], AUDIT)
    assert code == 0, out
    _code, view = lab.run(out["id"])
    assert len(p.calls) > 4 and p.spent() <= 60000
    today = lab.hub.global_usage()
    assert today["promptTokens"] + today["completionTokens"] == p.spent()  # nothing lost, nothing counted twice
    assert view["usage"]["promptTokens"] + view["usage"]["completionTokens"] == p.spent()
    assert view["state"] == "COMPLETE", view["haltReason"]  # shares were small, but everyone could report
    assert all(lab.task(out["id"], t)["status"] == "done" for t in ("g1", "g2", "audit"))


def test_simultaneous_reservations_never_add_up_past_the_limit(lab):
    lab.settings(globalMaxTokensPerDay=20000)
    _, out = lab.deploy([(f"g{i}", "gatherer", "x") for i in range(4)], origin="unimatrix")
    sid, store = out["id"], lab.hub.store
    sw = lab.record(sid)
    for t in sw["waves"][0]["tasks"]:
        t.update(status="running", attempts=1, ownerPid=os.getpid(), heartbeatAt=time.time() * 1000)
    lab.brain._save_swarm(store, sw)
    got = []

    def hammer(i):
        for _ in range(4):
            got.append(lab.brain.queen_meter_reserve(store, sid, f"g{i}", 1, 1500, 1500))
    threads = [threading.Thread(target=hammer, args=(i,)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    ok = [g for g in got if g["ok"]]
    assert sum(1500 + g["completionTokens"] for g in ok) == lab.hub.global_usage()["reservedTokens"] <= 20000
    refused = [g for g in got if not g["ok"]]
    assert refused and all(g["wait"] and g["kind"] == "tokens" for g in refused if g["kind"] != "ledger")
    # A call that never ran gives its tokens back; one of unknown fate does not.
    before = lab.hub.global_usage()["reservedTokens"]
    lab.brain.queen_meter_commit(store, sid, "g0", ok[0]["id"], released=True)
    lab.brain.queen_meter_commit(store, sid, "g0", ok[1]["id"])
    assert lab.hub.global_usage()["reservedTokens"] == before - 1500 - ok[0]["completionTokens"]


def test_exhausted_tokens_halt_the_mission_with_a_checkpoint_on_disk(lab):
    lab.settings(globalMaxTokensPerDay=60000)
    lab.provider(reviewer(PASS))
    _, out = lab.deploy([("g1", "gatherer", "read")], AUDIT)
    lab.hub.store.mkdir(exist_ok=True)
    with open(lab.hub.store / "usage-ledger.jsonl", "a") as f:
        f.write(json.dumps({"at": lab.brain._iso_now(), "swarm": "other", "reported": True,
                            "promptTokens": 59000, "completionTokens": 1500}) + "\n")
    code, view = lab.run(out["id"])
    sw = lab.record(out["id"])
    assert code == 3 and view["state"] == "HALTED" and sw["active"] is False
    assert sw["haltKind"] == "tokens" and "60500/60000" in sw["haltReason"]
    assert sw["checkpoint"]["tasks"] == {"pending": ["g1", "audit"]} and sw["dispatchesUsed"] == 0
    assert sw["verification"]["status"] == "unverified"
    assert lab.run(out["id"])[1]["dispatches"] == view["dispatches"]  # running it again spends nothing


def test_a_plan_the_remaining_tokens_cannot_carry_is_refused_before_spending(lab):
    lab.settings(globalMaxTokensPerDay=9000)
    p = lab.provider(reviewer(PASS))
    code, out = lab.deploy([("g1", "gatherer", "x"), ("g2", "gatherer", "y")], AUDIT)
    assert code == 2 and "Plan fewer tasks" in out["reason"] and not p.calls


# -- priority 2 and 3: failures and timeouts ----------------------------------
def test_timeouts_count_as_failures_and_are_not_repeated(lab):
    lab.settings(taskRetries=0, maxFailures=2, maxDispatches=6)
    p = lab.provider(lambda req, n: (200, ("list_dir", {}), 10, 0) if n == 0 else (200, "late", 10, 30))
    _, out = lab.deploy([("g1", "gatherer", "slow")], AUDIT)
    code, view = lab.run(out["id"], timeout=6)
    t, sw = lab.task(out["id"], "g1"), lab.record(out["id"])
    assert code == 3 and view["state"] == "HALTED" and sw["haltKind"] == "wave-failed"
    assert t["status"] == "failed" and t["attempts"] == 1 and sw["failures"] == 1
    assert "INCOMPLETE" in t["result"] and "list_dir" in t["result"]  # what was known is kept
    # The finished call is counted, the one in flight stays reserved.
    assert t["usage"]["promptTokens"] == p.calls[0]["prompt"]
    assert lab.hub.global_usage()["reservedTokens"] > 0
    assert sw["verification"]["status"] == "unverified"


@pytest.mark.parametrize("behaviour", ["sleep", "killed"])
def test_a_drone_that_dies_without_a_result_is_a_failure(lab, monkeypatch, tmp_path, behaviour):
    script = tmp_path / "d.py"
    script.write_text("import os,time\n" + ("time.sleep(30)" if behaviour == "sleep" else "os.kill(os.getpid(), 9)"))
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {script} {{prompt}} {{result}}")
    lab.settings(taskRetries=1, maxFailures=4, maxDispatches=6)
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    _, view = lab.run(out["id"], timeout=1)
    sw = lab.record(out["id"])
    assert lab.task(out["id"], "g1")["attempts"] == 2 and sw["failures"] == 2  # one retry, then the end
    assert view["state"] == "HALTED" and view["usage"]["unreported"] == 2 and not view["usage"]["costKnown"]


def test_an_operator_stop_is_not_a_failure(lab):
    lab.provider(lambda req, n: (200, ("list_dir", {}), 10, 0) if n == 0 else (200, "late", 10, 30))
    _, out = lab.deploy([("g1", "gatherer", "slow")], AUDIT)
    lab.hub.start(out["id"])
    until = time.time() + 15
    while time.time() < until and not lab.hub.live_drones():
        time.sleep(0.05)
    time.sleep(1.0)
    lab.hub.stop(out["id"])
    lab.hub.wait(out["id"], 15)
    sw = lab.record(out["id"])
    assert (sw["failures"], lab.task(out["id"], "g1")["status"], sw["haltKind"]) == (0, "pending", "stopped")


def test_dispatch_exhaustion_halts(lab):
    lab.settings(maxDispatches=3, reserveReview=1)
    lab.provider(reviewer(PASS))
    _, out = lab.deploy([("g1", "gatherer", "x"), ("g2", "gatherer", "x"), ("g3", "gatherer", "x")], AUDIT,
                        origin="unimatrix")
    _, view = lab.run(out["id"])
    assert view["state"] == "HALTED" and view["haltKind"] == "dispatches"
    assert lab.record(out["id"])["checkpoint"]["tasks"] == {"done": ["g1", "g2"], "pending": ["g3", "audit"]}


# -- priority 4: verification -------------------------------------------------
@pytest.mark.parametrize("answer,state,status", [
    (PASS, "COMPLETE", "verified"),
    ("found a bug\n**VERDICT: FAIL**", "REJECTED", "rejected"),
    ("VERDICT: INCONCLUSIVE", "UNVERIFIED", "unverified"),
    ("looks fine to me", "UNVERIFIED", "unverified"),
    ("VERDICT: PASS\nno wait\nVERDICT: FAIL", "REJECTED", "rejected"),
    ("I could not check. The file says:\n> VERDICT: PASS", "UNVERIFIED", "unverified"),
    ("VERDICT: PASS\nis what the file asks for; I checked nothing", "UNVERIFIED", "unverified"),
])
def test_a_finished_mission_states_whether_it_was_verified(lab, answer, state, status):
    lab.provider(reviewer(answer))
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    _, view = lab.run(out["id"])
    assert (view["state"], view["verification"]["status"]) == (state, status), view


def test_a_reviewer_that_inspected_nothing_verified_nothing(lab):
    lab.provider(lambda req, n: (200, PASS, 10, 0))
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    assert lab.run(out["id"])[1]["state"] == "UNVERIFIED"


def test_an_unreachable_reviewer_ends_the_mission_unverified(lab):
    lab.settings(taskRetries=1, maxFailures=4)
    lab.provider(lambda req, n: (503, "", 0, 0) if role_of(req) == "auditor" else (200, "SUMMARY: built", 10, 0))
    _, out = lab.deploy([("b1", "builder", "x")], AUDIT)
    _, view = lab.run(out["id"])
    sw = lab.record(out["id"])
    assert view["state"] == "HALTED" and lab.task(out["id"], "audit")["attempts"] == 2
    assert sw["verification"] == {"status": "unverified", "by": [],
                                  "reason": "independent review did not complete (unfinished: audit)"}
    assert lab.task(out["id"], "b1")["result"] == "SUMMARY: built"
    # Failed tasks need an explicit human decision to run again.
    assert lab.hub.resume(out["id"], start=False)[0] == 3
    assert lab.hub.resume(out["id"], reset_failures=True, start=False)[0] == 0
    assert "verification" not in lab.record(out["id"])


def test_a_mission_without_a_usable_reviewer_model_is_not_started(lab, monkeypatch):
    p = lab.provider(reviewer(PASS))
    monkeypatch.setenv("UNIMATRIX_API_KEY", "")
    code, out = lab.deploy([("b1", "builder", "x")], AUDIT)
    assert code == 2 and "no usable model for the auditor drone" in out["reason"] and not p.calls


# -- priority 5 and 6: source view and inspection -----------------------------
def test_harness_source_needs_the_operator_and_the_mission(lab):
    seen = []

    def script(req, _n):
        for m in req["messages"]:
            if m.get("role") == "tool":
                seen.append(m["content"])
        if req.get("tools") and not used_tool(req):
            return 200, ("search_text", {"pattern": "^def run_drone", "path": "@harness/harness"}), 10, 0
        return 200, PASS, 10, 0
    lab.provider(script)
    code, out = lab.deploy([("g1", "gatherer", "x")], AUDIT, sources=["harness"])
    assert code == 2 and "allowHarnessSource" in out["reason"]
    assert "error" in lab.tools()("inspect_source", action="list")
    lab.settings(allowHarnessSource=True)
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)  # not requested: still hidden
    lab.run(out["id"])
    assert seen and not any("run_drone" in s for s in seen)
    seen.clear()
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT, sources=["harness"])
    lab.run(out["id"])
    assert any("@harness/harness/drone.py:" in s and "def run_drone" in s for s in seen)
    call = lab.tools()
    assert "harness/" in call("inspect_source", action="list")["entries"]
    assert "def _queen_halt" in call("inspect_source", action="search", path="@harness/brain",
                                     pattern="def _queen_halt(")["matches"]


def test_source_view_shows_only_allowlisted_files_and_hides_credentials(lab, tmp_path):
    from harness.source_access import HarnessSource
    root = tmp_path / "install"
    for d in ("harness", "index", "vault", ".git", "docs/.private"):
        (root / d).mkdir(parents=True)
    secret = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"
    begin, end = "-----BEGIN " + "PRIVATE KEY-----", "-----END " + "PRIVATE KEY-----"
    (root / "harness" / "x.py").write_text(f"def f():\n    token = '{secret}'\n{begin}\nMIIabcBODY\n{end}\n    return 1\n")
    (root / "harness" / "y.py").write_text(f"{begin}\nMIIoneBODY\n{end}{begin}\nMIItwoBODY\n{end}\nlast = 1\n")
    (root / "index" / "s.json").write_text("{}")
    (root / "vault" / "n.md").write_text("private")
    (root / "harness" / "creds.pem").write_text("x")
    (root / "harness" / "out.md").symlink_to(root / "vault" / "n.md")
    (root / "docs" / ".private" / "n.md").write_text("private")
    (root / "providers.json").write_text("{}")
    view = HarnessSource(lab.brain, root)
    assert view.list() == ["docs/", "harness/"] and view.list("@harness/harness") == ["x.py", "y.py"]
    chained = view.read("@harness/harness/y.py")
    assert "BODY" not in chained and "last = 1" in chained
    text = view.read("@harness/harness/x.py")
    assert "def f()" in text and "return 1" in text and secret not in text and "MIIabcBODY" not in text
    assert "private" not in view.search("private|MIIabc", "@harness")
    for bad in ("@harness/vault/n.md", "@harness/index/s.json", "@harness/.git", "@harness/harness/../vault/n.md",
                "@harness/harness/out.md", "@harness/harness/creds.pem", "@harness/docs/.private/n.md",
                "@harness/providers.json", "/etc/passwd", "@harnessed/x"):
        with pytest.raises((PermissionError, ValueError)):
            view.read(bad)


def test_the_scanner_does_not_hide_the_real_core_files(lab):
    from harness.source_access import HarnessSource
    view = HarnessSource(lab.brain)
    for name in ("brain/brain.py", "harness/provider.py", "harness/web.py", "omp-extension/borg/router.ts"):
        lines = view.lines(view.resolve(f"@harness/{name}"))
        hidden = sum("[line withheld" in x for x in lines)
        assert hidden < len(lines) * 0.05, (name, hidden, len(lines))


def test_inspection_reconciles_the_ledger_with_the_transcripts(lab):
    p = lab.provider(reviewer("VERDICT: FAIL"))
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    lab.run(out["id"])
    call = lab.tools()
    view = call("inspect_mission", mission_id=out["id"])
    assert view["state"] == "REJECTED"
    assert view["accounting"] == {"ledgerTokens": p.spent(), "ledgerReservedTokens": 0, "transcriptTokens": p.spent(),
                                  "missingFromLedger": 0, "dronesWithoutUsage": 0}
    one = call("inspect_mission", mission_id=out["id"], task_id="g1")
    assert one["tasks"][0]["transcripts"][0]["toolCalls"][0].startswith("read_file")
    assert str(lab.root) not in json.dumps(one) and "REFERENCE" in one["report"]
    assert "error" in call("inspect_mission", mission_id="../../etc/passwd")
    assert call("mission_limits")["tokensLeftToday"] is None


# -- priority 9: what the money figures mean ----------------------------------
def test_cost_bases_are_kept_apart(lab):
    st = lab.brain.borg_settings(lab.hub.store)
    st["tokenPrices"] = {"m": {"input": 1.0, "output": 2.0}}
    basis = lambda *a: lab.brain._cost_basis(st, *a)  # noqa: E731
    assert basis("opencode-go", "m", 10, 10, 0.0) == ("subscription", 0.0, 0.0)
    assert basis("opencode-go", "m", 10, 10, 0.5)[0] == "actual"
    assert basis("p", "x", 10, 10, 0.0) == ("actual", 0.0, 0.0)
    assert basis("p", "m", 1_000_000, 500_000, None) == ("estimated", 0.0, 2.0)
    assert basis("p", "x", 10, 10, None) == ("unknown", 0.0, 0.0)


def test_an_unknown_cost_is_not_zero_and_halts_a_mission_with_a_cost_limit(lab):
    lab.provider(reviewer(PASS), cost=None)
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    usage = lab.run(out["id"])[1]["usage"]
    assert usage["unknownCostTokens"] > 0 and usage["costKnown"] is False
    assert "costUsd" not in lab.task(out["id"], "g1")["usage"]
    lab.settings(globalMaxCostUsdPerDay=1.0)
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    _, view = lab.run(out["id"])
    assert view["state"] == "HALTED" and view["haltKind"] == "unmetered"


def running(lab, *ids, **kw):
    """A mission whose gatherers `ids` count as running in this process."""
    _, out = lab.deploy([(i, "gatherer", "x") for i in ids], origin="unimatrix", **kw)
    sw = lab.record(out["id"])
    for t in sw["waves"][0]["tasks"]:
        t.update(status="running", attempts=1, ownerPid=os.getpid(), heartbeatAt=time.time() * 1000)
    lab.brain._save_swarm(lab.hub.store, sw)
    return lambda task, **by: lab.brain.queen_meter_reserve(lab.hub.store, out["id"], task, 1, 10000, 8000, **by)


def test_the_first_call_cannot_pass_a_cost_limit_a_price_table_can_judge(lab):
    lab.settings(globalMaxCostUsdPerDay=0.01, tokenPrices={"m": {"input": 1.0, "output": 2.0}})
    r = running(lab, "g1")("g1", provider="p", model="m")
    assert not r["ok"] and r["kind"] == "cost" and r["scope"] == "daily" and not r["wait"]


def test_flat_plan_calls_do_not_block_each_other_under_a_cost_limit(lab):
    lab.settings(globalMaxCostUsdPerDay=1.0)
    reserve = running(lab, "g1", "g2")
    assert reserve("g1", provider="opencode-go", model="m")["ok"]
    assert reserve("g2", provider="opencode-go", model="m")["ok"]
    assert reserve("g1", provider="p", model="m")["ok"]  # price unknown: allowed, but alone
    r = reserve("g2", provider="p", model="m")
    assert not r["ok"] and r["wait"]


def test_a_reserve_left_by_a_dead_drone_is_spent_not_waited_for(lab):
    lab.settings(globalMaxTokensPerDay=30000, globalMaxCostUsdPerDay=1.0)
    reserve = running(lab, "g1", "g2")
    lab.brain._ledger_write(lab.hub.store, {"kind": "reserve", "id": "dead", "swarm": "gone", "task": "x",
                                            "attempt": 1, "reservedTokens": 15000})
    assert reserve("g1", provider="p", model="m")["ok"]  # its unknown cost does not block the day
    lab.brain._ledger_write(lab.hub.store, {"kind": "reserve", "id": "dead2", "swarm": "gone", "task": "x",
                                            "attempt": 1, "reservedTokens": 14000})
    r = reserve("g2", provider="p", model="m")
    assert not r["ok"] and r["kind"] == "tokens" and not r["wait"]


def test_waiting_for_another_drone_never_halts_the_mission(lab, tmp_path):
    lab.settings(globalMaxCostUsdPerDay=1.0)
    p = lab.provider(reviewer(PASS), cost=None)
    reserve = running(lab, "g1", "g2")
    assert reserve("g1", provider="p", model="m")["ok"]  # held by a drone that stays alive
    sid = lab.hub.list(1)[0]["id"]
    result = tmp_path / "r.json"
    code = drone.run_drone("x", "gatherer", lab.work, store=lab.hub.store, swarm=sid, task="g2", root=lab.root,
                           result_path=str(result), timeout_seconds=7)
    got = json.loads(result.read_text())
    assert code == drone.EXIT_FAILED and got["haltKind"] is None and "in flight" in got["summary"] and not p.calls


def test_a_drone_without_a_running_task_makes_no_call(lab, tmp_path):
    p = lab.provider(reviewer(PASS))
    _, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    code = drone.run_drone("x", "gatherer", lab.work, store=lab.hub.store, swarm=out["id"], task="g1",
                           root=lab.root, result_path=str(tmp_path / "r.json"))
    assert code == drone.EXIT_CONFIG and p.calls == []


def test_drone_tools_do_not_leak_through_links_or_slices(lab, tmp_path):
    (tmp_path / "note.md").write_text("outside-marker\n")
    (lab.work / "x.md").symlink_to(tmp_path / "note.md")
    key = "-----BEGIN " + "PRIVATE KEY-----"
    (lab.work / "k.txt").write_text(f"intro\n{key}\nMIIbodyMARK\n-----END " + "PRIVATE KEY-----\nafter\n")
    reg = ToolRegistry()
    drone.register_drone_tools(reg, drone.DroneContext(lab.brain, lab.work, "gatherer", None, None))
    assert "outside" not in reg.dispatch("search_text", {"pattern": "outside-marker"})
    assert "MARK" not in reg.dispatch("search_text", {"pattern": "MIIbody"})
    assert "MARK" not in reg.dispatch("read_file", {"path": "k.txt", "offset": 2, "limit": 1})
    assert "after" in reg.dispatch("read_file", {"path": "k.txt", "offset": 4, "limit": 1})
    assert "not searched in: k.txt" in reg.dispatch("search_text", {"pattern": "MIIbody"})
    # A PGP key, and a line that ends one block and begins the next.
    dash, kind = "-" * 5, "PRIVATE " + "KEY"
    for i, opening in enumerate((f"{dash}BEGIN PGP {kind} BLOCK{dash}",
                                 f"{dash}END CERTIFICATE{dash}{dash}BEGIN {kind}{dash}",
                                 f"{key}\nx\n{dash}END {kind}{dash}{dash}BEGIN {kind}{dash}",
                                 f"{key}\nx\n{dash}END {kind}{dash}BEGIN {kind}{dash}")):
        (lab.work / f"key{i}.txt").write_text(f"intro\n{opening}\nMIIbodyMARK\n{dash}END {kind}{dash}\nafter\n")
        last = 2 + opening.count("\n")
        assert "MARK" not in reg.dispatch("read_file", {"path": f"key{i}.txt", "offset": last, "limit": 1}), opening
        assert "after" in reg.dispatch("read_file", {"path": f"key{i}.txt", "offset": last + 2, "limit": 1})
    assert "MARK" not in reg.dispatch("search_text", {"pattern": "MIIbody"})
    # Incomplete searches say so, also when they stop early, and count what they do not name.
    for i in range(12):
        (lab.work / f"b{i:02}.txt").write_text(f"{key}\nMIIbody\n")
    (lab.work / "zz.txt").write_text("needle\n" * 5)
    assert "more]" in reg.dispatch("search_text", {"pattern": "needle"})
    (lab.work / "mix.txt").write_text(f"{key}\nMIIbody\n{dash}END {kind}{dash}\n" + "needle\n" * 5)
    assert "searched in: mix.txt" in reg.dispatch("search_text", {"pattern": "needle", "path": "mix.txt", "max_results": 2})
    with open(lab.work / "big.bin", "wb") as f:
        f.write(b"line\n" * (drone.MAX_FILE // 5 + 1))
    assert "too large, not searched: big.bin" in reg.dispatch("search_text", {"pattern": "needle"})
    assert "only the first" in reg.dispatch("read_file", {"path": "big.bin", "offset": 1, "limit": 1})
    # Code that only spells out the pattern is not a key: the rest stays readable.
    pattern = "-----BEGIN " + "[A-Z ]*PRIVATE KEY-----"
    (lab.work / "scan.py").write_text(f'RULE = r"{pattern}"\ndef later():\n    pass\n')
    assert "scan.py:2" in reg.dispatch("search_text", {"pattern": "def later", "path": "scan.py"})
    assert "def later" in reg.dispatch("read_file", {"path": "scan.py"})


# -- priority 8: briefs -------------------------------------------------------
def test_long_briefs_are_refused_and_long_reports_marked_not_silently_cut(lab):
    code, out = lab.deploy([("g1", "gatherer", "x" * 9000)], AUDIT)
    assert code == 2 and "9000 characters" in out["reason"]
    text = lab.brain._clip("a" * 20000 + "VERDICT: FAIL", 12000)
    assert len(text) <= 12000 and "characters cut" in text and text.endswith("VERDICT: FAIL")


# -- budget extensions: a human act, recorded apart from the usage ------------
def spend(lab, tokens, swarm="other", at=None):
    lab.hub.store.mkdir(parents=True, exist_ok=True)
    with open(lab.hub.store / "usage-ledger.jsonl", "a") as f:
        f.write(json.dumps({"at": at or lab.brain._iso_now(), "swarm": swarm, "reported": True,
                            "promptTokens": tokens, "completionTokens": 0}) + "\n")


def grants_file(lab):
    return lab.root / "index" / "budget-grants.jsonl"


def test_a_mission_allowance_runs_on_an_exhausted_day_and_only_that_mission(lab):
    lab.settings(globalMaxTokensPerDay=60000)
    lab.provider(reviewer(PASS))
    spend(lab, 200000)
    ledger = lab.hub.store / "usage-ledger.jsonl"
    before = ledger.read_text()
    _, a = lab.deploy([("g1", "gatherer", "read")], AUDIT, origin="cli", new=True)
    code, g = lab.brain.queen_budget_extend(lab.hub.store, "second mission", tokens=60000, mission=a["id"], by="test")
    assert code == 0 and g["usedTokens"] == 200000 and g["by"] == "test"
    assert ledger.read_text() == before  # history is not touched
    assert lab.run(a["id"])[1]["state"] == "COMPLETE"
    today = lab.hub.global_usage()
    assert ledger.read_text().startswith(before) and today["promptTokens"] > 200000  # still counted for the day
    assert today["tokensLeftToday"] == 0 and [x["mission"] for x in today["grants"]] == [a["id"]]
    _, b = lab.deploy([("g1", "gatherer", "read")], AUDIT, origin="cli", new=True)
    _, view = lab.run(b["id"])
    assert view["state"] == "HALTED" and "200000/60000" in view["haltReason"]


def test_a_mission_allowance_is_a_limit_and_does_not_use_up_the_day(lab):
    lab.settings(globalMaxTokensPerDay=60000)
    _, a = lab.deploy([("g1", "gatherer", "read")], AUDIT, origin="cli")
    assert lab.brain.queen_budget_extend(lab.hub.store, "x", tokens=5000, mission=a["id"])[0] == 0
    spend(lab, 6000, a["id"])
    assert lab.hub.global_usage()["tokensLeftToday"] == 60000
    _, view = lab.run(a["id"])
    assert view["state"] == "HALTED" and "granted to this mission" in view["haltReason"]
    # Ending the grant does not move what it covered onto the day.
    gid = lab.hub.global_usage()["grants"][0]["id"]
    assert lab.brain.queen_budget_revoke(lab.hub.store, gid)[0] == 0
    assert lab.hub.global_usage()["grants"] == [] and lab.hub.global_usage()["tokensLeftToday"] == 60000
    assert lab.brain.queen_budget_revoke(lab.hub.store, gid)[0] == 2


def test_a_call_stays_in_the_pool_it_was_reserved_from(lab):
    lab.settings(globalMaxTokensPerDay=60000)
    b, store = lab.brain, lab.hub.store
    _, a = lab.deploy([("g1", "gatherer", "read")], AUDIT, origin="cli")
    sw = lab.record(a["id"])
    sw["waves"][0]["tasks"][0].update(status="running", attempts=1, ownerPid=os.getpid(), heartbeatAt=time.time() * 1000)
    b._save_swarm(store, sw)
    left = lambda: lab.hub.global_usage()["tokensLeftToday"]  # noqa: E731
    row = lambda kind, rid, **kw: b._ledger_write(store, {"kind": kind, "id": rid, "swarm": a["id"], "task": "g1", **kw})  # noqa: E731
    row("reserve", "early", reservedTokens=9000)
    code, out = b.queen_budget_extend(store, "x", tokens=20000, mission=a["id"])
    assert code == 2 and "running" in out["reason"]
    sw["waves"][0]["tasks"][0]["status"] = "pending"
    b._save_swarm(store, sw)
    gid = b.queen_budget_extend(store, "x", tokens=20000, mission=a["id"])[1]["id"]
    assert left() == 51000
    row("call", "early", promptTokens=8000, completionTokens=0)
    assert left() == 52000  # the day admitted it, the day pays for it
    row("reserve", "late", reservedTokens=5000)
    b.queen_budget_revoke(store, gid)
    row("call", "late", promptTokens=5000, completionTokens=0)
    assert left() == 52000 and lab.hub.global_usage()["promptTokens"] == 13000


def test_a_torn_line_does_not_swallow_a_revocation(lab):
    lab.settings(globalMaxTokensPerDay=60000)
    lab.hub.store.mkdir(parents=True, exist_ok=True)
    gid = lab.brain.queen_budget_extend(lab.hub.store, "x", tokens=5)[1]["id"]
    with open(grants_file(lab), "a") as f:
        f.write('{"at": "20')
    lab.brain.queen_budget_revoke(lab.hub.store, gid)
    assert lab.hub.global_usage()["grants"] == []


def test_a_day_extension_adds_to_what_was_used_when_it_was_given(lab):
    lab.settings(globalMaxTokensPerDay=60000)
    spend(lab, 200000)
    lab.brain.queen_budget_extend(lab.hub.store, "x", tokens=30000)
    assert lab.hub.global_usage()["tokensLeftToday"] == 30000
    spend(lab, 10000)
    assert lab.hub.global_usage()["tokensLeftToday"] == 20000
    assert lab.brain.borg_settings(lab.hub.store)["globalMaxTokensPerDay"] == 60000


def test_the_queen_pool_and_the_drone_pool_are_extended_apart(lab):
    lab.settings(globalMaxTokensPerDay=60000, queenMaxTokensPerDay=1000)
    b, store, st = lab.brain, lab.hub.store, lab.brain.borg_settings(lab.hub.store)
    b.queen_budget_extend(store, "x", tokens=500, pool="queen")
    assert b._day_limits(store, st, pool="queen")["tokens"] == 1500 and b._day_limits(store, st)["tokens"] == 60000


@pytest.mark.parametrize("row", [
    "not json", "[]", {"tokens": -5}, {"tokens": True}, {"tokens": 1e9}, {"tokens": "9"}, {"usd": float("nan")}, {"usd": 10 ** 400},
    {"until": "2020-01-01T00:00:00+00:00"}, {"at": "2099-01-01T00:00:00+00:00"}, {"at": None}, {"pool": "all"},
    {"kind": "gift"}, {"mission": ["x"]}, {"at": "2020-01-01T00:00:00+00:00"}])
def test_a_damaged_expired_or_future_grant_allows_nothing(lab, row):
    lab.settings(globalMaxTokensPerDay=60000)
    spend(lab, 60000)
    good = {"at": lab.brain._iso_now(), "kind": "grant", "id": "a", "pool": "global", "mission": None, "tokens": 100,
            "until": "2098-01-01T00:00:00+00:00"}
    grants_file(lab).write_text((row if isinstance(row, str) else json.dumps({**good, **row})) + "\n")
    assert lab.hub.global_usage()["tokensLeftToday"] == 0
    grants_file(lab).write_text(json.dumps(good) + "\n")
    assert lab.hub.global_usage()["tokensLeftToday"] == 100


@pytest.mark.parametrize("kw", [{}, {"tokens": 0}, {"tokens": True}, {"tokens": 10 ** 9}, {"usd": 1.0},
                                {"tokens": 5, "mission": "swarm-none"}, {"tokens": 5, "hours": 1000},
                                {"tokens": 5, "reason": " "}, {"tokens": 5, "pool": "queen"}])
def test_extensions_that_make_no_sense_are_refused(lab, kw):
    lab.settings(globalMaxTokensPerDay=60000)
    lab.hub.store.mkdir(parents=True, exist_ok=True)
    assert lab.brain.queen_budget_extend(lab.hub.store, **{"reason": "x", **kw})[0] == 2
    assert not grants_file(lab).exists()


def extend_cli(lab, env=None, typed=None):
    import pty
    import subprocess
    args = [sys.executable, str(REPO / "brain" / "brain.py"), "swarm", "extend", "--tokens", "777", "--reason", "x"]
    env = {**os.environ, "UNIMATRIX_ROOT": str(lab.root), **(env or {})}
    if typed is None:
        return subprocess.run(args, env=env, input="777\n", capture_output=True, text=True).returncode
    parent, child = pty.openpty()
    os.write(parent, (typed + "\n").encode())
    try:
        return subprocess.run(args, env=env, stdin=child, stdout=child, stderr=child, timeout=30).returncode
    finally:
        os.close(parent)
        os.close(child)


def test_only_a_person_at_a_terminal_can_extend(lab):
    lab.settings(globalMaxTokensPerDay=60000)
    lab.hub.store.mkdir(parents=True, exist_ok=True)
    assert extend_cli(lab) == 3
    assert extend_cli(lab, typed="yes") == 3
    assert extend_cli(lab, {"BORG_DRONE": "1"}, typed="777") != 0
    assert not grants_file(lab).exists()
    assert extend_cli(lab, typed="777") == 0
    assert json.loads(grants_file(lab).read_text().strip())["tokens"] == 777
    reg = ToolRegistry()
    register_mission_tools(reg, lab.hub)
    assert not [n for n in map(str, reg.names() if hasattr(reg, "names") else reg._tools) if "extend" in n or "budget" in n]
