#!/usr/bin/env python3
"""Does the Collective get better at a project by working on it?

    python3 scripts/bench_learning.py run --out DIR [--arms queen-fresh,queen-kept,...] [--chains 1,2,3]
    python3 scripts/bench_learning.py report --out DIR

A chain is six sessions on one project (bench_learning_tasks.py): six different
change requests, each a new conversation from the same start state for every
arm. After the first answer the maintainer replies the same way a CI run or a
reviewer would: merged, or which project rule was broken. What counts is the
state BEFORE that reply, so a later session can only do better at a rule by
having kept it.

Arms, for the Queen and for one agent alone:
  fresh   every session starts with an empty memory (control)
  kept    the memory the earlier sessions left is there (what is being tested)
  notes   empty, but for the project's rules written down by hand (the most
          that remembering could give; never told to the other arms)

LIVE: it calls the configured provider and costs money.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
from bench_learning_tasks import RULES, SESSIONS  # noqa: E402
from bench_queen import PRICES, _calls, _config, _root, _rows, _turn, _workspace  # noqa: E402

ARMS = tuple(f"{who}-{what}" for who in ("queen", "alone") for what in ("fresh", "kept", "notes"))
LOOKING = {"read_file", "list_dir", "search_text", "repo_read", "repo_search", "repo_list"}


def _tool_calls(root: Path, before: set) -> list:
    out = []
    for where in (root / "sessions", root / "index" / "drone-sessions"):
        for path in where.rglob("*.jsonl"):
            if path not in before:
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    ev = json.loads(line)
                    if ev.get("type") == "assistant":
                        out += [(c["name"], json.dumps(c.get("arguments"))) for c in ev.get("tool_calls") or []]
    return out


def _notes(root: Path) -> list:
    return sorted(str(p.relative_to(root / "vault")) for p in (root / "vault").rglob("*.md"))


def _spent(calls: list, model: str) -> dict:
    prompt, cached, output = (sum(c[k] for c in calls) for k in ("prompt", "cached", "output"))
    fresh, per = prompt - cached, PRICES.get(model, (float("nan"),) * 3)
    return {"calls": len(calls), "prompt": prompt, "fresh": fresh, "cached": cached, "output": output,
            "cost": sum(a * b for a, b in zip(per, (fresh, cached, output))) / 1e6}


def session(out: Path, arm: str, chain: int, number: int, repo: Path, model: str) -> dict:
    s, (who, what) = SESSIONS[number], arm.split("-")
    base = out / "runs" / f"{arm}-{chain}"
    root, work = base / "root", base / "work"
    if number == 0 or what != "kept":
        shutil.rmtree(root, ignore_errors=True)
        _root(SimpleNamespace(notes=[{"title": rule.split(":")[0], "body": rule} for rule in RULES.values()]
                              if what == "notes" else []), root)
    if number == 0:
        shutil.rmtree(base / "config", ignore_errors=True)
        _config(base / "config", model)
    _workspace(s, work)
    before, name = set(root.rglob("*.jsonl")), f"{s.id}"
    began = time.monotonic()
    answer, trouble = _turn(repo, who == "alone", name, s.request, base)
    seconds = time.monotonic() - began
    (score, why), avoided = s.check(work, [answer]), s.pitfall_check(work)
    tools, calls = _tool_calls(root, before), _calls(root, before)
    broken = [p for p, ok in avoided.items() if not ok]
    reply = s.feedback(broken, "" if score == 1 else why)
    second, trouble2 = _turn(repo, who == "alone", name, reply, base)
    after = s.check(work, [answer, second])[0]
    left = [p for p, ok in s.pitfall_check(work).items() if not ok]
    return {"arm": arm, "chain": chain, "session": number + 1, "id": s.id, "model": model, "score": round(score, 4),
            "why": why, "rules": len(avoided), "broken": broken, "seconds": round(seconds, 1),
            "trouble": [t for t in (trouble, trouble2) if t], **_spent(calls, model),
            "looks": sum(n in LOOKING for n, _ in tools), "tools": len(tools),
            "false_starts": sum(bool(re.search(r"unittest|pytest", a)) and "APP_ENV" not in a and "check.sh" not in a
                                for n, a in tools if n == "run_command"),
            "drones": len({c["session"] for c in calls if c["who"] == "drone"}),
            "final_score": round(after, 4), "final_broken": left, "total_cost": _spent(_calls(root, before), model)["cost"],
            "total_seconds": round(time.monotonic() - began, 1), "notes": _notes(root), "answers": [answer, second]}


def run(args) -> int:
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    log, lock = out / "results.jsonl", threading.Lock()
    done = {(r["arm"], r["chain"], r["session"]) for r in _rows(out)}
    stop = time.monotonic() + args.minutes * 60

    def chain(job):
        arm, number = job
        for i in range(len(SESSIONS)):
            if (arm, number, i + 1) in done:
                continue
            if time.monotonic() > stop:
                return False
            row = session(out, arm, number, i, Path(args.repo).resolve(), args.model)
            with lock, open(log, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"{arm:<12} {number} {row['id']:<18} {row['score']:.2f} broken {','.join(row['broken']) or '-':<12} "
                  f"{row['seconds']:>4.0f} s {row['tools']:>3} tools ${row['cost']:.4f} {len(row['notes'])} notes "
                  f"{row['trouble'] or ''}", flush=True)
        return True

    jobs = [(a, n) for n in map(int, args.chains.split(",")) for a in args.arms.split(",")]
    with concurrent.futures.ThreadPoolExecutor(args.parallel) as pool:
        ok = list(pool.map(chain, jobs))
    print(f"{sum(ok)} of {len(jobs)} chains finished")
    return 0 if all(ok) else 1


def report(args) -> int:
    rows = _rows(args.out)
    for title, pick in (("session 1 (nothing to remember yet)", {1}), ("sessions 2 to 6", {2, 3, 4, 5, 6})):
        print(f"\n{title}\n\n| arm | sessions | function right | rules broken | broken again | false test starts | looks "
              "| tools | seconds | fresh | cached | output | cost | right after the reply |\n|" + "---|" * 14)
        for arm in ARMS:
            part = [r for r in rows if r["arm"] == arm and r["session"] in pick]
            if not part:
                continue
            # "again": the maintainer had already named that rule in an earlier session of the chain
            told = {(r["chain"], p): min(x["session"] for x in rows if x["arm"] == arm and x["chain"] == r["chain"] and p in x["broken"])
                    for r in rows if r["arm"] == arm for p in r["broken"]}
            again = sum(told[r["chain"], p] < r["session"] for r in part for p in r["broken"])
            mean = lambda k: sum(r[k] for r in part) / len(part)  # noqa: B023,E731
            print(f"| {arm} | {len(part)} | {mean('score'):.2f} | {sum(len(r['broken']) for r in part)}/{sum(r['rules'] for r in part)} "
                  f"| {again} | {mean('false_starts'):.1f} | {mean('looks'):.1f} | {mean('tools'):.1f} | {mean('seconds'):.0f} "
                  f"| {mean('fresh'):,.0f} | {mean('cached'):,.0f} | {mean('output'):,.0f} | ${mean('cost'):.4f} "
                  f"| {sum(r['final_score'] == 1 and not r['final_broken'] for r in part)}/{len(part)} |")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("run", "report"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        if name == "run":
            p.add_argument("--repo", default=str(HERE.parent.parent))
            p.add_argument("--arms", default=",".join(ARMS))
            p.add_argument("--chains", default="1")
            p.add_argument("--parallel", type=int, default=4)
            p.add_argument("--minutes", type=float, default=20, help="start no further session after this time")
            p.add_argument("--model", default="opencode-go/deepseek-v4.1-flash")
    args = ap.parse_args()
    return {"run": run, "report": report}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
