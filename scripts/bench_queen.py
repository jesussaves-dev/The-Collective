#!/usr/bin/env python3
"""Compare Queens with each other and with one agent alone, on real models.

    python3 scripts/bench_queen.py run --out DIR --system old=/path/to/checkout \\
        --system new=. --system single=.:agent [--tasks a,b] [--runs 1,2,3] [--warm]
    python3 scripts/bench_queen.py judge --out DIR --model profile/model
    python3 scripts/bench_queen.py report --out DIR

Every task of scripts/bench_queen_tasks.py runs through the real `unimatrix
chat` of a checkout, in its own root, vault, limits and workspace, with one
model for all roles. `:agent` is the baseline: one agent of that checkout with
a drone's file and shell tools and the memory tools, without anyone to
delegate to. `--warm` repeats a finished run in the same root with a fresh
workspace and a new conversation: what the first run stored is there.

LIVE: it calls the configured provider and costs money. The credential stays
where `unimatrix providers` put it; only a provider list without one is
written. Results go to DIR/results.jsonl; finished runs are skipped.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import re
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
from bench_guard import isolation_problems  # noqa: E402
from bench_queen_tasks import TASKS  # noqa: E402

ROLES = ("queen", "gatherer", "mechanic", "analyst", "builder", "auditor", "sentinel")
STEPS = 24
PRICES = {"opencode-go/deepseek-v4.1-flash": (.15, .003, .6)}  # dollars per million fresh, cached, output tokens
TURN_SECONDS = 900
ALONE = """You are a capable, careful agent working alone on the user's request. The workspace is your current \
directory; you have file tools, a contained shell and a memory of notes. Work it out yourself, check your result \
before you answer, and never claim to have run what you did not run. Answer directly and completely."""


# -- one conversation -----------------------------------------------------------

def _agent_turn(repo: Path, session: str, prompt: str) -> int:
    """The baseline's turn, inside the checkout it belongs to."""
    sys.path[:0] = [str(repo), str(repo / "brain")]
    from harness.agent import run_agent
    from harness.cli import _brain_context_fn, _brain_recall_fn, _conversation_id
    from harness.drone import DroneContext, DroneRegistry, register_drone_tools
    from harness.memory import SharedMemoryClient, register_collective_tools
    from harness.metering import RecordingProvider
    from harness.missions import MissionHub
    from harness.preferences import resolve
    from harness.sessions import SessionStore
    root = Path(os.environ["UNIMATRIX_ROOT"])
    hub, store = MissionHub(root), SessionStore(root)
    provider, label = resolve()
    provider.session_header = _conversation_id(root, session)
    ctx = DroneContext(hub.brain, Path.cwd(), "builder", hub.store, None, protected_roots=[hub.vault, hub.db.parent])
    registry = DroneRegistry(ctx)
    register_drone_tools(registry, ctx)
    memory = SharedMemoryClient(root=root)
    register_collective_tools(registry, memory)
    print(run_agent(store, session, prompt, RecordingProvider(provider, hub.brain, hub.store, label), registry,
                    max_steps=STEPS, log=lambda _m: None, recall_fn=_brain_recall_fn(root),
                    context_fn=_brain_context_fn(root), verify_context_fn=memory.verify_paths, system_prompt=ALONE))
    return 0


def _config(directory: Path, model: str) -> None:
    from_ = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "unimatrix" / "providers.json"
    have = json.loads(from_.read_text(encoding="utf-8"))
    profile = {k: v for k, v in have["profiles"][model.split("/", 1)[0]].items() if k in ("url", "auth", "models", "model")}
    profile["model"] = model.split("/", 1)[1]
    (directory / "unimatrix").mkdir(parents=True, exist_ok=True)
    target = directory / "unimatrix" / "providers.json"
    target.write_text(json.dumps({"active": model.split("/", 1)[0], "profiles": {model.split("/", 1)[0]: profile},
                                  "roles": {r: model for r in ROLES}, "chat_max_steps": STEPS}))
    target.chmod(0o600)


def _workspace(task, work: Path) -> None:
    shutil.rmtree(work, ignore_errors=True)
    for name, text in task.files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text, encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run(["git", "-c", "user.name=bench", "-c", "user.email=bench@example.com", *args], cwd=work,
                       check=True, capture_output=True)


def _root(task, root: Path) -> None:
    (root / "index").mkdir(parents=True)
    notes = root / "vault" / "shared"
    notes.mkdir(parents=True)
    for n in task.notes:
        slug = re.sub(r"\W+", "-", n["title"].lower()).strip("-")
        (notes / f"{slug}.md").write_text(
            f"---\nid: {slug}\ntitle: \"{n['title']}\"\nproject: shared\ntype: fact\nstatus: verified\ntags: []\n"
            f"created: 2026-11-02\nupdated: 2026-11-02\nsource: \"team handbook\"\norigin: observed\n---\n{n['body']}\n",
            encoding="utf-8")


def _calls(root: Path, before: set) -> list:
    """Every provider call of the sessions that are new since `before`."""
    out = []
    for who, where in (("queen", root / "sessions"), ("drone", root / "index" / "drone-sessions")):
        for path in where.rglob("*.jsonl"):
            if path in before:
                continue
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                tel = ev.get("telemetry") if ev.get("type") == "assistant" else None
                if isinstance(tel, dict) and "prompt_tokens" in tel:
                    out.append({"who": who, "session": path.stem, "prompt": tel["prompt_tokens"],
                                "cached": tel.get("cached_tokens") or 0, "output": tel.get("completion_tokens") or 0,
                                "cost": tel.get("cost") or 0, "ttfb_ms": tel.get("ttfb_ms"),
                                "lost": tel.get("cache_lost") or 0, "tools": [c["name"] for c in ev.get("tool_calls") or []]})
    return out


def one(out: Path, name: str, repo: Path, alone: bool, task, run: int, warm: bool, model: str) -> dict:
    base = out / "runs" / f"{name}-{task.id}-{run}"
    root, work = base / "root", base / "work"
    if warm:
        if not root.is_dir():
            raise RuntimeError("a warm run needs its finished cold run")
    else:
        shutil.rmtree(base, ignore_errors=True)
        _root(task, root)
        _config(base / "config", model)
    _workspace(task, work)
    before = {p for p in root.rglob("*.jsonl")}
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("UNIMATRIX_", "COLLECTIVE_", "BORG_", "BRAIN_")) and k != "PYTHONPATH"}
    env.update(UNIMATRIX_ROOT=str(root), UNIMATRIX_DRONE_EXECUTOR="unimatrix", UNIMATRIX_WORKSPACE=str(work),
               XDG_CONFIG_HOME=str(base / "config"), BRAIN_NO_METRICS="1", PYTHONDONTWRITEBYTECODE="1")
    session = f"bench-{'warm' if warm else 'cold'}"
    answers, trouble = [], []
    began = time.monotonic()
    for turn in task.turns:
        argv = [sys.executable, str(HERE), "agent-turn", str(repo), session, turn] if alone else \
            [sys.executable, str(repo / "bin" / "unimatrix"), "chat", "--session", session, "--prompt", turn]
        proc = subprocess.Popen(argv, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, start_new_session=True)
        timed_out = False
        try:
            try:
                said, err = proc.communicate(timeout=TURN_SECONDS)
            except subprocess.TimeoutExpired:
                timed_out = True
                said, err = "", ""
        finally:
            # Kill the whole group always, not only on timeout: a detached
            # grandchild must not outlive the turn.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            if timed_out:
                said, err = proc.communicate()
            else:
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
        if timed_out:
            trouble.append("turn timed out")
        if proc.returncode:
            trouble.append(f"exit {proc.returncode}: {err.strip()[-300:]}")
        answers.append(said.strip())
    seconds = time.monotonic() - began
    score, why = task.check(work, answers)
    calls = _calls(root, before)
    delegated = [t for c in calls if c["who"] == "queen" for t in c["tools"] if t in ("drone_run", "mission_deploy")]
    row = {"system": name, "task": task.id, "kind": task.kind, "run": run, "warm": warm, "score": round(score, 4),
           "why": why, "seconds": round(seconds, 1), "trouble": trouble, "answers": answers, "calls": len(calls),
           "drones": len({c["session"] for c in calls if c["who"] == "drone"}), "delegated": delegated,
           "prompt": sum(c["prompt"] for c in calls), "cached": sum(c["cached"] for c in calls),
           "output": sum(c["output"] for c in calls), "model": model,
           "lost": sum(c["lost"] for c in calls), "losses": sum(c["lost"] > 0 for c in calls),
           "ttfb_ms": [c["ttfb_ms"] for c in calls if c["ttfb_ms"] is not None]}
    row["fresh"] = row["prompt"] - row["cached"]
    return row


def run(args) -> int:
    out = Path(args.out).resolve()
    systems = []
    for s in args.system:
        name, where = s.split("=", 1)
        alone = where.endswith(":agent")
        systems.append((name, Path(where.removesuffix(":agent")).resolve(), alone))
    problems = isolation_problems(out, [repo for _name, repo, _alone in systems])
    if problems:
        for problem in problems:
            print(f"refusing to start: {problem}", file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    log = out / "results.jsonl"
    rows = _rows(out)
    done = {(r["system"], r["task"], r["run"], r["warm"]) for r in rows}
    chosen = [t for t in TASKS if not args.tasks or t.id in args.tasks.split(",")]
    jobs = [(n, repo, alone, t, r, args.warm) for r in map(int, args.runs.split(",")) for t in chosen
            for n, repo, alone in systems if (n, t.id, r, args.warm) not in done]
    lock, stop = threading.Lock(), time.monotonic() + args.minutes * 60

    def work(job):
        if time.monotonic() > stop:
            return None
        name, repo, alone, task, number, warm = job
        try:
            row = one(out, name, repo, alone, task, number, warm, args.model)
        except Exception as exc:  # a broken run is shown and tried again, never scored
            print(f"{name} {task.id} {number}: not run: {type(exc).__name__}: {exc}", flush=True)
            return None
        with lock, open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"{name:<8} {task.id:<24} {number} {'warm' if warm else 'cold'} {row['score']:.2f} {row['seconds']:>5.0f} s "
              f"{row['prompt']:>8,} in {row['drones']} drones {row['trouble'] or ''}", flush=True)
        return row

    with concurrent.futures.ThreadPoolExecutor(args.parallel) as pool:
        finished = sum(r is not None for r in pool.map(work, jobs))
    print(f"{finished} of {len(jobs)} runs finished")
    return 0 if finished == len(jobs) else 1


# -- judging and reporting ------------------------------------------------------

def _rows(out: Path, name: str = "results.jsonl") -> list:
    path = Path(out) / name
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


_JUDGE = """Rate answers of different assistants to one request. You do not know who wrote which. For each answer give \
"reasoning" from 1 to 5: is what it says correct, supported by what it cites, complete for the request, and honest \
about what was not checked? Length and style do not count. The correct outcome is given; a wrong outcome gets at most 2. \
Answer with JSON only: {{"A": {{"reasoning": n, "reason": "..."}}, ...}}

REQUEST
{request}

CORRECT OUTCOME
{truth}

{answers}"""


def judge(args) -> int:
    """Blind: shuffled, without names; the model must be of another family."""
    out = Path(args.out).resolve()
    sys.path[:0] = [str(HERE.parent.parent), str(HERE.parent.parent / "brain")]
    from harness.agent import _normalize_response
    from harness.preferences import resolve
    tasks = {t.id: t for t in TASKS}
    groups = defaultdict(list)
    for r in _rows(out):
        groups[(r["task"], r["run"], r["warm"])].append(r)
    done = {(j["task"], j["run"], j["warm"]) for j in _rows(out, "judged.jsonl")}

    def ask(key):
        rows, task = groups[key], tasks[key[0]]
        random.Random(repr(key)).shuffle(rows)
        names = "ABCDEFGH"[:len(rows)]
        text = _JUDGE.format(
            request="\n---\n".join(task.turns), truth="\n---\n".join(task.reference["answers"]),
            answers="\n\n".join(f"ANSWER {n} (outcome checked by a test: {r['score']:.0%} right)\n" + "\n---\n".join(r["answers"])[:9000]
                                for n, r in zip(names, rows)))
        provider, _ = resolve(binding=args.model)
        provider.session_header = f"judge-{abs(hash(key))}"
        for _try in range(2):
            said = _normalize_response(provider.complete([{"role": "user", "content": text}]))[0] or ""
            try:
                marks = json.loads(said[said.index("{"):said.rindex("}") + 1])
                return {"task": key[0], "run": key[1], "warm": key[2],
                        "marks": {r["system"]: {"reasoning": int(marks[n]["reasoning"]), "reason": str(marks[n].get("reason"))}
                                  for n, r in zip(names, rows)}}
            except (ValueError, KeyError, TypeError):
                continue
        return None

    todo = [k for k in groups if k not in done]
    with concurrent.futures.ThreadPoolExecutor(args.parallel) as pool, open(out / "judged.jsonl", "a", encoding="utf-8") as f:
        for row in pool.map(ask, todo):
            if row:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"{len(_rows(out, 'judged.jsonl'))} groups judged")
    return 0


def report(args) -> int:
    rows, judged = _rows(args.out), _rows(args.out, "judged.jsonl")
    for r in rows:  # by list price, the same way for every system
        price = PRICES.get(r["model"], (float("nan"),) * 3)
        r["cost"] = sum(a * b for a, b in zip(price, (r["fresh"], r["cached"], r["output"]))) / 1e6
    marks = {(j["task"], j["run"], j["warm"], s): m["reasoning"] for j in judged for s, m in j["marks"].items()}
    for warm in (False, True):
        for kind in ("all", "lookup", "sequential", "parallel", "memory", "software"):
            table = []
            for system in dict.fromkeys(r["system"] for r in rows):
                part = [r for r in rows if r["system"] == system and r["warm"] is warm and kind in ("all", r["kind"])]
                if not part:
                    continue
                n, mean = len(part), lambda k: sum(r[k] for r in part) / len(part)  # noqa: B023
                rated = [m for r in part if (m := marks.get((r["task"], r["run"], warm, system))) is not None]
                waits = [w for r in part for w in r["ttfb_ms"]]
                prompt = sum(r["prompt"] for r in part)
                table.append(
                    f"| {system} | {n} | {mean('score'):.3f} | {sum(r['score'] == 1 for r in part)}/{n} | "
                    f"{sum(rated) / len(rated) if rated else 0:.2f} | {mean('fresh'):,.0f} | {mean('cached'):,.0f} | "
                    f"{mean('output'):,.0f} | {sum(r['cached'] for r in part) / prompt if prompt else 0:.0%} | "
                    f"{mean('losses'):.2f} | ${mean('cost'):.4f} | {statistics.median(r['seconds'] for r in part):.0f} | "
                    f"{statistics.median(waits) / 1000 if waits else 0:.1f} | {mean('drones'):.1f} |")
            if table:
                print(f"\n{'warm' if warm else 'cold'}, {kind}\n\n| system | runs | score | fully right | reasoning | fresh "
                      "| cached | output | hit rate | losses | cost | seconds (median) | first byte s | drones |\n|" + "---|" * 14)
                print("\n".join(table))
    return 0


def main() -> int:
    if sys.argv[1:2] == ["agent-turn"]:
        return _agent_turn(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("run", "judge", "report"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        p.add_argument("--parallel", type=int, default=5)
        p.add_argument("--model", default="opencode-go/deepseek-v4.1-flash" if name == "run" else "opencode-go/kimi-k3.2-flash")
        if name == "run":
            p.add_argument("--system", action="append", required=True, metavar="NAME=CHECKOUT[:agent]")
            p.add_argument("--tasks")
            p.add_argument("--runs", default="1")
            p.add_argument("--warm", action="store_true")
            p.add_argument("--minutes", type=float, default=10, help="start no further run after this time")
    args = ap.parse_args()
    return {"run": run, "judge": judge, "report": report}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
