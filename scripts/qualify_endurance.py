#!/usr/bin/env python3
"""Endurance qualification: many missions and a long Queen session.

    python3 scripts/qualify_endurance.py [--missions 20] [--turns 200] [--json out.json]

Runs in a disposable root with HOME/XDG in temp dirs and a synthetic
loopback model provider (tests/fake_provider.py), so it costs nothing and
touches nothing real. What it exercises is real: the MissionHub runs
missions through real `unimatrix drone` subprocesses (sandboxed shell,
store lock, ledger, wave advance), two missions at a time under the global
concurrency cap, and the Queen session is the real agent loop and session
store. It reports, and fails on: unfinished missions, tasks left running,
ledger rows that do not match dispatches, a stale lock file, leftover
child processes, file-descriptor growth, and memory growth beyond a
bound. The model is scripted: this measures the harness, not a provider.
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def rss_mb() -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return round(int(line.split()[1]) / 1024, 1)
    return float("nan")


def fds() -> int:
    return len(os.listdir("/proc/self/fd"))


def children() -> list[int]:
    me = str(os.getpid())
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if Path(f"/proc/{d}/stat").read_text().rsplit(")", 1)[1].split()[1] == me:
                    out.append(int(d))
            except OSError:
                pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--missions", type=int, default=20)
    ap.add_argument("--turns", type=int, default=200)
    ap.add_argument("--json")
    a = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="borg-endure-"))
    try:
        root = tmp / "root"
        shutil.copytree(REPO / "fixtures" / "vault-synthetic", root / "vault")
        (root / "index").mkdir()
        (tmp / "home").mkdir()
        os.environ.update(HOME=str(tmp / "home"), XDG_CONFIG_HOME=str(tmp / "cfg"), BRAIN_NO_METRICS="1",
                          UNIMATRIX_ROOT=str(root), BORG_SWARM_DIR=str(root / "index" / "swarms"),
                          UNIMATRIX_MODEL="synthetic/model-a", UNIMATRIX_API_KEY="sk-" + "synthetic-endurance-0000",
                          BORG_HEARTBEAT_MS="500")
        # Nothing from the operator's own install may leak in: every variable
        # that can point the Collective at a vault, index, store or provider.
        for k in list(os.environ):
            if k.startswith(("COLLECTIVE_", "UNIMATRIX_", "BORG_", "BRAIN_")) and k not in (
                    "UNIMATRIX_ROOT", "BORG_SWARM_DIR", "UNIMATRIX_MODEL", "UNIMATRIX_API_KEY",
                    "BORG_HEARTBEAT_MS", "BRAIN_NO_METRICS", "UNIMATRIX_AUTO_COMPACT_CHARS"):
                os.environ.pop(k, None)
        sys.path.insert(0, str(REPO))
        sys.path.insert(0, str(REPO / "tests"))
        from fake_provider import FakeProvider
        from harness.missions import MissionHub

        report: dict = {"missions": {}, "session": {}, "checks": []}

        def check(name, ok, detail=""):
            report["checks"].append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})

        with FakeProvider() as fake:
            os.environ["UNIMATRIX_BASE_URL"] = fake.base_url
            (root / "index" / "borg-settings.json").write_text(json.dumps({"droneExecutor": "unimatrix"}))
            hub = MissionHub(root)
            # warm-up so the baseline includes imported modules and threads
            base_rss, base_fds, t0 = rss_mb(), fds(), time.monotonic()
            ids = []
            wsroot = tmp / "work"
            for i in range(a.missions):
                ws = wsroot / f"m{i:03d}"
                ws.mkdir(parents=True)
                waves = [
                    {"name": "Recon", "tasks": [{"id": "g1", "role": "gatherer", "title": "list files"},
                                                {"id": "g2", "role": "gatherer", "title": "list files again"}]},
                    {"name": "Build", "tasks": [{"id": "b1", "role": "builder", "title": "WRITE hello.txt"}]},
                    {"name": "Audit", "tasks": [{"id": "a1", "role": "auditor", "title": "audit hello.txt"}]},
                ]
                code, out = hub.deploy(f"endurance mission {i}", waves, cwd=str(ws), origin="endurance")
                if code != 0:
                    check(f"deploy mission {i}", False, out)
                    continue
                ids.append(out["id"])
            # Two missions in flight at a time; the global cap (3) bounds drones.
            pending = list(ids)
            running: list[str] = []
            peak_rss = base_rss
            while pending or running:
                while pending and len(running) < 2:
                    sid = pending.pop(0)
                    hub.start(sid)
                    running.append(sid)
                for sid in list(running):
                    if not hub.is_running(sid):
                        running.remove(sid)
                peak_rss = max(peak_rss, rss_mb())
                time.sleep(0.2)
            elapsed = time.monotonic() - t0
            store = hub.store
            swarms = [json.loads((store / f"{sid}.json").read_text()) for sid in ids]
            # Since stage 2 the checkpoint also names the verification verdict.
            done = [sw for sw in swarms if str(sw.get("lastCheckpoint") or "").startswith("All waves complete")]
            running_left = sum(1 for sw in swarms for w in sw["waves"] for t in w["tasks"] if t.get("status") == "running")
            dispatches = sum(int(sw.get("dispatchesUsed") or 0) for sw in swarms)
            ledger_all = (store / "usage-ledger.jsonl").read_text().splitlines() if (store / "usage-ledger.jsonl").exists() else []
            # Since stage 1 every metered call adds reserve/call/release rows; one settle row stands for a dispatch.
            ledger = [r for r in ledger_all if json.loads(r).get("kind") == "settle"]
            files_written = sum(1 for i in range(a.missions) if (wsroot / f"m{i:03d}" / "hello.txt").exists())
            time.sleep(1.0)
            report["missions"] = {
                "missions": len(ids), "completed": len(done), "dispatches": dispatches, "ledgerRows": len(ledger),
                "filesWritten": files_written, "seconds": round(elapsed, 1),
                "rssStartMb": base_rss, "rssPeakMb": peak_rss, "rssEndMb": rss_mb(),
                "fdsStart": base_fds, "fdsEnd": fds(), "threads": threading.active_count(),
                "leftoverChildren": len(children()),
            }
            m = report["missions"]
            check("every mission completed all waves", m["completed"] == m["missions"], m)
            check("no task left running", running_left == 0, running_left)
            check("one ledger row per dispatch", m["ledgerRows"] == m["dispatches"], (m["ledgerRows"], m["dispatches"]))
            check("every builder drone wrote its file (sandboxed workspace)", m["filesWritten"] == m["missions"])
            check("store lock released", not (store / ".lock").exists())
            check("no leftover child processes", m["leftoverChildren"] == 0, m["leftoverChildren"])
            check("no file-descriptor leak (<= 8 growth)", m["fdsEnd"] - m["fdsStart"] <= 8, (m["fdsStart"], m["fdsEnd"]))
            check("hub memory stays under 150 MB", m["rssPeakMb"] < 150, m["rssPeakMb"])

            # --- long Queen session ------------------------------------------
            from harness.agent import run_agent
            from harness.provider import Provider
            from harness.sessions import SessionStore
            from harness.tools import ToolRegistry
            from harness.missions import QUEEN_DIRECTIVE, register_mission_tools
            sess = SessionStore(tmp / "sessions")
            reg = ToolRegistry()
            register_mission_tools(reg, hub)
            prov = Provider(base_url=fake.base_url, api_key="sk-" + "synthetic-endurance-0000", model="synthetic/model-a")
            sid = "endurance-session"
            lat = []
            last_req: dict = {}
            fake.requests.clear()
            s_rss0 = rss_mb()
            s_rss_warm = s_rss0
            for n in range(a.turns):
                t = time.perf_counter()
                run_agent(sess, sid, f"turn {n}: status report please", prov, reg, max_steps=4,
                          log=lambda _m: None, system_prompt=QUEEN_DIRECTIVE)
                lat.append((time.perf_counter() - t) * 1000)
                if n == max(1, a.turns // 10) - 1:
                    s_rss_warm = rss_mb()  # after warm-up: imports, caches, first compaction
                last_req = fake.requests[-1] if fake.requests else {}
                fake.requests.clear()  # the synthetic provider's own log is not the harness's memory
            first = sorted(lat[: max(1, len(lat) // 10)])
            last = sorted(lat[-max(1, len(lat) // 10):])
            session_file = next(sess.sessions_dir.glob(f"{sid}*"), None)
            report["session"] = {
                "turns": a.turns, "p50FirstTenthMs": round(first[len(first) // 2], 1),
                "p50LastTenthMs": round(last[len(last) // 2], 1), "rssStartMb": s_rss0,
                "rssAfterWarmupMb": s_rss_warm, "rssEndMb": rss_mb(),
                "sessionBytes": session_file.stat().st_size if session_file and session_file.is_file() else None,
                "lastRequestMessages": len((last_req or {}).get("messages") or []),
                "lastRequestChars": len(json.dumps((last_req or {}).get("messages") or [])),
                "autoCompactChars": __import__("harness.compaction", fromlist=["x"])._auto_compact_limit(),
            }
            s = report["session"]
            check("turn latency does not degrade (last tenth p50 <= 3x first tenth p50 + 20 ms)",
                  s["p50LastTenthMs"] <= 3 * s["p50FirstTenthMs"] + 20, (s["p50FirstTenthMs"], s["p50LastTenthMs"]))
            check("session memory stable after warm-up (< 25 MB growth)", s["rssEndMb"] - s["rssAfterWarmupMb"] < 25,
                  (s["rssAfterWarmupMb"], s["rssEndMb"]))
            check("prompt stays bounded by automatic compaction",
                  s["autoCompactChars"] <= 0 or s["lastRequestChars"] < 1.5 * s["autoCompactChars"] + 20_000,
                  (s["lastRequestChars"], s["autoCompactChars"]))
            hub.shutdown()
        report["maxRssMb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
        report["ok"] = all(c["ok"] for c in report["checks"])
        print(json.dumps(report, indent=2))
        if a.json:
            Path(a.json).write_text(json.dumps(report, indent=2) + "\n")
        return 0 if report["ok"] else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
