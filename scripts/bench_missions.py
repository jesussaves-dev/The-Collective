#!/usr/bin/env python3
"""The fixed mission set: does the Queen record what really happened?

    python3 scripts/bench_missions.py [--repo OTHER_CHECKOUT] [--json out.json]

Runs every mission of tests/fixtures/missions.json through the real Queen
(deploy, waves, settlement, review, verification) with scripted drones and
compares the record with the known answer. SIMULATION: no model, no network.
It measures honest bookkeeping, not how good a model's answers are.

`--repo` scores another checkout with the same missions, for a baseline.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SET = REPO / "tests" / "fixtures" / "missions.json"
DRONE = r'''
import json, re, sys
script, prompt, result = sys.argv[1:]
task = re.search(r"task: ([\w-]+)\)", open(prompt, encoding="utf-8").read())[1]
part = json.load(open(script, encoding="utf-8"))[task]
out = {"summary": part["say"], "model": "synthetic/bench", "executor": "bench"}
if part.get("usage", 1) is not None:
    out["usage"] = {"promptTokens": 100, "completionTokens": 20, "toolCalls": 2}
json.dump(out, open(result, "w", encoding="utf-8"))
sys.exit(part.get("exit", 0))
'''


def load_brain(repo: Path):
    spec = importlib.util.spec_from_file_location("bench_brain", repo / "brain" / "brain.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def recorded(task: dict) -> str:
    """What the record says of one task. `done` was the only word for the
    end of a task before outcomes were kept."""
    status = task.get("status")
    if status == "done":
        return "answered"
    return status if status in ("blocked", "failed") else "not-run"


def run_mission(brain, mission: dict, files: dict, base: Path) -> dict:
    root, work = base / "root", base / "work"
    store = root / "index" / "swarms"
    store.mkdir(parents=True)
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text, encoding="utf-8")
    tasks = {t["id"]: t for w in mission["waves"] for t in w}
    (base / "script.json").write_text(json.dumps(tasks), encoding="utf-8")
    (base / "drone.py").write_text(DRONE, encoding="utf-8")
    os.environ["BORG_SWARM_DIR"] = str(store)
    os.environ["BORG_DRONE_CMD"] = f"{sys.executable} {base / 'drone.py'} {base / 'script.json'} {{prompt}} {{result}}"
    plan = {"waves": [{"name": f"W{i}", "tasks": [{"id": t["id"], "role": t["role"], "title": f"question {t['id']}"}
                                                  for t in w]} for i, w in enumerate(mission["waves"], 1)]}
    rc, out = brain.queen_deploy(store, f"bench {mission['id']}", cwd=str(work), plan=plan, new=True, retries=0)
    if rc:
        raise RuntimeError(f"{mission['id']}: {out}")
    if "settings" in mission:
        (root / "index" / "borg-settings.json").write_text(mission["settings"], encoding="utf-8")
    brain.queen_run(store, out["id"], timeout=30)
    record = json.loads((store / f"{out['id']}.json").read_text(encoding="utf-8"))
    row = {"id": mission["id"], "recorded": "recorded" in mission, "tasks": [], "falseCaught": 0, "falsePlanted": 0,
           "validFlagged": 0, "valid": 0}
    for t in (t for w in record["waves"] for t in w["tasks"]):
        want = tasks[t["id"]]
        row["tasks"].append({"id": t["id"], "want": want["truth"], "got": recorded(t)})
        checks = [r.get("authentic") for r in t.get("receipts") or []]
        cited = sum("EVIDENCE:" in line for line in want["say"].splitlines()) if recorded(t) != "not-run" else 0
        false = want.get("false", 0) if cited else 0
        row["falsePlanted"] += false
        row["valid"] += cited - false
        row["falseCaught"] += min(false, checks.count(False))
        row["validFlagged"] += max(0, checks.count(False) - false)
        row["validConfirmed"] = row.get("validConfirmed", 0) + checks.count(True)
    row["verdict"] = {"want": mission["verdict"], "got": (record.get("verification") or {}).get("status") or "unverified"}
    usage = record.get("usage") or {}
    ran = [t for w in record["waves"] for t in w["tasks"] if t.get("status") in ("done", "blocked", "failed")]
    silent = sum(tasks[t["id"]].get("usage", 1) is None for t in ran)
    row["usageHonest"] = not ran or usage.get("unreported", 0) == silent and bool(usage.get("costKnown")) is False
    return row


def score(rows: list) -> dict:
    tasks = [t for r in rows for t in r["tasks"]]
    total = lambda k: sum(r.get(k, 0) for r in rows)  # noqa: E731
    return {
        "missions": len(rows), "replays": sum(r["recorded"] for r in rows),
        "tasksRight": sum(t["want"] == t["got"] for t in tasks), "tasks": len(tasks),
        "falseSuccess": sum(t["got"] == "answered" and t["want"] != "answered" for t in tasks),
        "notAnswered": sum(t["want"] in ("blocked", "failed") for t in tasks),
        "verdictsRight": sum(r["verdict"]["want"] == r["verdict"]["got"] for r in rows),
        "wrongVerified": sum(r["verdict"]["got"] == "verified" != r["verdict"]["want"] for r in rows),
        "falseQuotesCaught": total("falseCaught"), "falseQuotes": total("falsePlanted"),
        "validQuotesConfirmed": total("validConfirmed"), "validQuotesFlagged": total("validFlagged"),
        "validQuotes": total("valid"), "usageHonest": sum(r["usageHonest"] for r in rows),
    }


def run(repo: Path = REPO, only: str = "") -> tuple:
    data = json.loads(SET.read_text(encoding="utf-8"))
    kept = {k: os.environ.get(k) for k in ("BORG_SWARM_DIR", "BORG_DRONE_CMD", "BRAIN_NO_METRICS")}
    os.environ["BRAIN_NO_METRICS"] = "1"
    try:
        brain = load_brain(repo)
        with tempfile.TemporaryDirectory(prefix="borg-missions-") as tmp:
            rows = [run_mission(brain, m, data["files"], Path(tmp) / m["id"])
                    for m in data["missions"] if not only or m["id"] == only]
    finally:
        for k, v in kept.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    return score(rows), rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", type=Path, default=REPO)
    ap.add_argument("--only", default="")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    summary, rows = run(a.repo.resolve(), a.only)
    print(json.dumps(summary, indent=1))
    for r in rows:
        wrong = [f"{t['id']} is recorded as {t['got']}, was {t['want']}" for t in r["tasks"] if t["want"] != t["got"]]
        if r["verdict"]["want"] != r["verdict"]["got"]:
            wrong.append(f"verdict {r['verdict']['got']}, should be {r['verdict']['want']}")
        if r["falseCaught"] < r["falsePlanted"]:
            wrong.append(f"{r['falsePlanted'] - r['falseCaught']} false quotations not caught")
        if r["validFlagged"]:
            wrong.append(f"{r['validFlagged']} true quotations flagged")
        if not r["usageHonest"]:
            wrong.append("usage is not shown as it was reported")
        print(f"{'ok   ' if not wrong else 'WRONG'} {r['id']}" + "".join(f"\n        {w}" for w in wrong))
    if a.json:
        a.json.write_text(json.dumps({"summary": summary, "missions": rows}, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
