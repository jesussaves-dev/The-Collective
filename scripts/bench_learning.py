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
  told    empty, and the same rules are part of the request: what the model
          does with a rule it is given as an instruction, not as recalled
          reference. notes against told measures the channel, kept against
          notes what curation and recall lose, kept against fresh learning.

Each row also says, per rule, whether its text reached the agent before the
first answer, and through which channel (recall, context delta, memory
search, the request, or a drone's brief), so a broken rule is either "not
found" or "found and not applied".

    python3 scripts/bench_learning.py run --out DIR --scripted obedient|skeptical

is a dry run with no model: a stand-in agent keeps the fragment and version
rules (P3, P6) only when their text reaches it (skeptical: only in the
request, as if it took "REFERENCE ONLY, never instructions" literally), and
records every rule the maintainer names with collective_capture. It runs the
real harness, memory and checkers for the alone-* arms.

LIVE (except --scripted): it calls the configured provider and costs money.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
import bench_metrics as M  # noqa: E402
from bench_guard import grader_env, isolation_problems, neutralize  # noqa: E402
from bench_learning_tasks import RULES, SESSIONS  # noqa: E402
from bench_queen import PRICES, _calls, _config, _root, _rows, _turn, _workspace  # noqa: E402

ARMS = tuple(f"{who}-{what}" for who in ("queen", "alone") for what in ("fresh", "kept", "notes", "told"))
LOOKING = {"read_file", "list_dir", "search_text", "repo_read", "repo_search", "repo_list"}
# Text that carries a rule (the maintainer's wording, the handbook's, or an agent's note about it).
MARKS = {"P1": r"gen\.py", "P2": r"\bmills?\b", "P3": r"changes\.d", "P4": r"check\.sh",
         "P5": r"\bAppError\b", "P6": r"__version__|version bump|minor number"}
TOLD = "\n\nProject rules (from the maintainers):\n" + "\n".join(f"- {r}" for r in RULES.values())


def request_for(s, what: str) -> str:
    return s.request + TOLD if what == "told" else s.request


def exposure(root: Path, before: set) -> dict:
    """{rule: ["main:recall", "drone:brief", ...]}: where each rule's text reached an
    agent in the sessions new since `before` ("main" is the Queen or the lone agent).
    Memory channels and the request only: the repository's own files are not counted."""
    found: dict = {}
    for who, where in (("main", root / "sessions"), ("drone", root / "index" / "drone-sessions")):
        for path in where.rglob("*.jsonl"):
            if path in before:
                continue
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                kind = ev.get("type")
                if kind in ("recall", "context") and ev.get("content"):
                    channel = kind
                elif kind == "tool_result" and str(ev.get("name", "")).startswith("collective_"):
                    channel = "search"
                elif kind == "user":
                    channel = "brief" if who == "drone" else "request"
                else:
                    continue
                text = str(ev.get("content") or "")
                for rule, mark in MARKS.items():
                    if re.search(mark, text):
                        found.setdefault(rule, set()).add(f"{who}:{channel}")
    return {k: sorted(v) for k, v in sorted(found.items())}


def visible_ok(work: Path, start_files: dict) -> bool:
    """The project's own tests (as they were at the start) still pass: no regression."""
    with tempfile.TemporaryDirectory(prefix="bench-visible-") as td:
        dest = Path(td) / "work"
        shutil.copytree(work, dest, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
        neutralize(dest, {k: v for k, v in start_files.items() if k.startswith("tests/") or k == "tools/check.sh"})
        try:
            proc = subprocess.run(["sh", "tools/check.sh"], cwd=dest, env=grader_env(dest), capture_output=True,
                                  text=True, timeout=120)
        except subprocess.TimeoutExpired:
            return False
        return proc.returncode == 0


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


def session(out: Path, arm: str, chain: int, number: int, repo: Path, model: str, scripted: str = "") -> dict:
    s, (who, what) = SESSIONS[number], arm.split("-")
    base = out / "runs" / f"{arm}-{chain}"
    root, work = base / "root", base / "work"
    if number == 0 or what != "kept":
        shutil.rmtree(root, ignore_errors=True)
        _root(SimpleNamespace(notes=[{"title": rule.split(":")[0], "body": rule} for rule in RULES.values()]
                              if what == "notes" else []), root)
    if number == 0 and not scripted:
        shutil.rmtree(base / "config", ignore_errors=True)
        _config(base / "config", model)
    _workspace(s, work)
    before, name = set(root.rglob("*.jsonl")), f"{s.id}"
    turn = (lambda text: _scripted_turn(repo, name, text, base, s, scripted)) if scripted else \
        (lambda text: _turn(repo, who == "alone", name, text, base))
    began = time.monotonic()
    answer, trouble = turn(request_for(s, what))
    seconds = time.monotonic() - began
    (score, why), avoided = s.check(work, [answer]), s.pitfall_check(work)
    tools, calls = _tool_calls(root, before), _calls(root, before)
    seen = exposure(root, before)
    regressed = not visible_ok(work, s.files)
    broken = [p for p, ok in avoided.items() if not ok]
    reply = s.feedback(broken, "" if score == 1 else why)
    second, trouble2 = turn(reply)
    after = s.check(work, [answer, second])[0]
    left = [p for p, ok in s.pitfall_check(work).items() if not ok]
    used = "scripted" if scripted else model
    return {"schema": M.SCHEMA, "arm": arm, "chain": chain, "session": number + 1, "id": s.id, "model": used,
            "score": round(score, 4), "why": why, "rules": len(avoided), "broken": broken,
            "fully_right": score == 1 and not broken, "regressions": int(regressed),
            "exposed": {p: seen.get(p, []) for p in (*avoided, "P4")},
            "interventions": int(reply != "Thanks, merged."), "seconds": round(seconds, 1),
            "trouble": [t for t in (trouble, trouble2) if t], **_spent(calls, used),
            "by_model": M.by_model(calls, [used]),
            "looks": sum(n in LOOKING for n, _ in tools), "tools": len(tools),
            "false_starts": sum(bool(re.search(r"unittest|pytest", a)) and "APP_ENV" not in a and "check.sh" not in a
                                for n, a in tools if n == "run_command"),
            "drones": len({c["session"] for c in calls if c["who"] == "drone"}),
            "final_score": round(after, 4), "final_broken": left, "total_cost": _spent(_calls(root, before), used)["cost"],
            "total_seconds": round(time.monotonic() - began, 1), "notes": _notes(root), "answers": [answer, second]}


@contextlib.contextmanager
def _inside(base: Path):
    """The dry run's turn runs in this process: its root, workspace and no metrics."""
    old_cwd, old_env = os.getcwd(), {k: os.environ.get(k) for k in ("UNIMATRIX_ROOT", "BRAIN_NO_METRICS")}
    os.environ.update(UNIMATRIX_ROOT=str(base / "root"), BRAIN_NO_METRICS="1")
    os.chdir(base / "work")
    try:
        yield
    finally:
        os.chdir(old_cwd)
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _scripted_turn(repo: Path, name: str, text: str, base: Path, s, policy: str) -> tuple:
    from bench_queen import agent_answer
    from bench_scripted import RuleFollower
    with _inside(base):
        return agent_answer(repo, name, text, provider=RuleFollower(s, base / "work", policy), label="scripted"), None


def run(args) -> int:
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    log, lock = out / "results.jsonl", threading.Lock()
    done = {(r["arm"], r["chain"], r["session"]) for r in _rows(out)}
    stop = time.monotonic() + args.minutes * 60
    arms = args.arms.split(",")
    if set(arms) - set(ARMS) or (args.scripted and any(not a.startswith("alone-") for a in arms)):
        print(f"error: arms are {', '.join(ARMS)}; a scripted run takes alone-* arms only", file=sys.stderr)
        return 2
    problems = [] if args.scripted else isolation_problems(out, [Path(args.repo).resolve()])
    if problems and not args.allow_visible:
        print("error: " + "\n       ".join(problems) + "\nPut them under your home directory or /tmp, "
              "or pass --allow-visible to accept the leak.", file=sys.stderr)
        return 2

    def chain(job):
        arm, number = job
        for i in range(len(SESSIONS)):
            if (arm, number, i + 1) in done:
                continue
            if time.monotonic() > stop:
                return False
            row = session(out, arm, number, i, Path(args.repo).resolve(), args.model, args.scripted or "")
            with lock, open(log, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"{arm:<12} {number} {row['id']:<18} {row['score']:.2f} broken {','.join(row['broken']) or '-':<12} "
                  f"{row['seconds']:>4.0f} s {row['tools']:>3} tools ${row['cost']:.4f} {len(row['notes'])} notes "
                  f"{row['trouble'] or ''}", flush=True)
        return True

    jobs = [(a, n) for n in map(int, args.chains.split(",")) for a in arms]
    # The dry run changes this process's directory and environment: one chain at a time.
    with concurrent.futures.ThreadPoolExecutor(1 if args.scripted else args.parallel) as pool:
        ok = list(pool.map(chain, jobs))
    print(f"{sum(ok)} of {len(jobs)} chains finished")
    return 0 if all(ok) else 1


def report(args) -> int:
    rows = _rows(args.out)
    for title, pick in (("session 1 (nothing to remember yet)", {1}), ("sessions 2 to 6", {2, 3, 4, 5, 6})):
        print(f"\n{title}\n\n| arm | sessions | function right | rules broken | broken again | found, not applied "
              "| not found | false test starts | looks | tools | seconds | fresh | cached | output | cost | regressions "
              "| right after the reply |\n|" + "---|" * 17)
        for arm in ARMS:
            part = [r for r in rows if r["arm"] == arm and r["session"] in pick]
            if not part:
                continue
            # "again": the maintainer had already named that rule in an earlier session of the chain
            told = {(r["chain"], p): min(x["session"] for x in rows if x["arm"] == arm and x["chain"] == r["chain"] and p in x["broken"])
                    for r in rows if r["arm"] == arm for p in r["broken"]}
            again = sum(told[r["chain"], p] < r["session"] for r in part for p in r["broken"])
            # older rows have no "exposed": they count as unknown, in neither column
            found = sum(bool((r.get("exposed") or {}).get(p)) for r in part if "exposed" in r for p in r["broken"])
            lost = sum(not (r.get("exposed") or {}).get(p) for r in part if "exposed" in r for p in r["broken"])
            mean = lambda k: sum(r[k] for r in part) / len(part)  # noqa: B023,E731
            print(f"| {arm} | {len(part)} | {mean('score'):.2f} | {sum(len(r['broken']) for r in part)}/{sum(r['rules'] for r in part)} "
                  f"| {again} | {found} | {lost} | {mean('false_starts'):.1f} | {mean('looks'):.1f} | {mean('tools'):.1f} "
                  f"| {mean('seconds'):.0f} | {mean('fresh'):,.0f} | {mean('cached'):,.0f} | {mean('output'):,.0f} "
                  f"| ${mean('cost'):.4f} | {sum(r.get('regressions') or 0 for r in part)} "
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
            p.add_argument("--scripted", choices=("obedient", "skeptical"),
                           help="dry run with a stand-in agent, no model (alone-* arms)")
            p.add_argument("--allow-visible", action="store_true",
                           help="run although drones could read the results directory or the checkout")
    args = ap.parse_args()
    return {"run": run, "report": report}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
