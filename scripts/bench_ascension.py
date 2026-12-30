#!/usr/bin/env python3
"""Measure startup, idle CPU, memory and API latency of a Collective tree.

    python3 scripts/bench_ascension.py <tree> [<tree> ...] [--json out.json]

Each <tree> is a checkout (this branch, a `git worktree` of main, a
candidate). Everything runs against a disposable synthetic root built from
fixtures/vault-synthetic (or an empty vault when a tree has none) with HOME
and XDG_CONFIG_HOME pointed at temporary directories, so no real vault,
provider or credential is touched and no network is used. Numbers are from
the machine this runs on; compare trees measured in the same run.
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

RUNS = 9
IDLE_SECONDS = 10
REQUESTS = 120
HERE = Path(__file__).resolve().parent.parent


def _env(tmp: Path) -> dict:
    keep = ("PATH", "LANG", "LC_ALL", "TERM", "SYSTEMROOT")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(HOME=str(tmp / "home"), XDG_CONFIG_HOME=str(tmp / "cfg"), BRAIN_NO_METRICS="1",
               PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
    (tmp / "home").mkdir(exist_ok=True)
    return env


def _synthetic_root(tree: Path, tmp: Path) -> Path:
    root = tmp / "root"
    src = tree / "fixtures" / "vault-synthetic"
    if not src.is_dir():
        src = HERE / "fixtures" / "vault-synthetic"
    if src.is_dir():
        shutil.copytree(src, root / "vault")
    else:
        (root / "vault").mkdir(parents=True)
    (root / "index").mkdir(parents=True, exist_ok=True)
    return root


def _median_ms(argv, env, cwd) -> dict:
    times, rc = [], None
    for _ in range(RUNS):
        t0 = time.perf_counter()
        proc = subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        times.append((time.perf_counter() - t0) * 1000)
        rc = proc.returncode
    return {"median_ms": round(statistics.median(times), 1), "min_ms": round(min(times), 1), "rc": rc}


def _proc_stat(pid: int) -> tuple[int, int]:
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[11]), int(fields[12])  # utime, stime (ticks)


def _rss_mb(pid: int) -> float:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return round(int(line.split()[1]) / 1024, 1)
    return float("nan")


def _web(tree: Path, root: Path, env: dict) -> dict | None:
    launcher = tree / "bin" / "unimatrix"
    if not (tree / "harness" / "web.py").is_file() or not launcher.is_file():
        return None
    t0 = time.perf_counter()
    proc = subprocess.Popen([sys.executable, str(launcher), "web", "--root", str(root), "--port", "0"],
                            env=env, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        line = ""
        import select
        start = time.monotonic()
        while "http://" not in line:
            if time.monotonic() - start > 30:
                return {"error": "no URL printed within 30 s"}
            ready, _, _ = select.select([proc.stdout], [], [], 1.0)
            if not ready:
                continue
            line = proc.stdout.readline()
            if not line and proc.poll() is not None:
                return {"error": "server exited"}
        url = line.split("Unimatrix web: ", 1)[1].strip()
        base, token = url.split("/#t=")

        def get(path):
            req = urllib.request.Request(base + path, headers={"X-Unimatrix-Token": token})
            with urllib.request.urlopen(req, timeout=30) as r:
                r.read()
                return r.status

        deadline = time.monotonic() + 30
        last = None
        while True:
            try:
                if get("/api/status") == 200:
                    break
            except OSError as exc:
                last = exc
                if time.monotonic() > deadline:
                    return {"error": f"/api/status never answered 200: {last}"}
                time.sleep(0.02)
        ready_ms = (time.perf_counter() - t0) * 1000
        get("/")  # load the page once, as a browser would
        rss_ready = _rss_mb(proc.pid)
        hz = os.sysconf("SC_CLK_TCK")
        u0, s0 = _proc_stat(proc.pid)
        time.sleep(IDLE_SECONDS)
        u1, s1 = _proc_stat(proc.pid)
        idle_cpu = ((u1 - u0) + (s1 - s0)) / hz / IDLE_SECONDS * 100
        paths = ["/api/status", "/api/missions", "/api/telemetry", "/api/approvals", "/api/sessions",
                 "/api/memory/list"]
        lat, errors = [], 0
        for n in range(REQUESTS):
            p = paths[n % len(paths)]
            t = time.perf_counter()
            try:
                get(p)
            except Exception:  # endpoint absent on an older tree
                errors += 1
                continue
            lat.append((time.perf_counter() - t) * 1000)
        lat.sort()
        return {"ready_ms": round(ready_ms, 1), "rss_ready_mb": rss_ready,
                "idle_cpu_pct": round(idle_cpu, 2), "rss_after_requests_mb": _rss_mb(proc.pid),
                "api_p50_ms": round(lat[len(lat) // 2], 1) if lat else None,
                "api_p95_ms": round(lat[int(len(lat) * 0.95) - 1], 1) if lat else None,
                "api_errors": errors}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def measure(tree: Path) -> dict:
    tree = tree.resolve()
    with tempfile.TemporaryDirectory(prefix="borg-bench-") as d:
        tmp = Path(d)
        env = _env(tmp)
        root = _synthetic_root(tree, tmp)
        out = {"tree": tree.name, "commit": subprocess.run(["git", "-C", str(tree), "rev-parse", "--short", "HEAD"],
                                                            capture_output=True, text=True).stdout.strip()}
        out["brain_help"] = _median_ms([sys.executable, str(tree / "brain" / "brain.py"), "--help"], env, str(root))
        if (tree / "bin" / "brain").is_file():  # the entry point OMP and users run
            out["bin_brain_help"] = _median_ms(["sh", str(tree / "bin" / "brain"), "--help"], env, str(root))
        if (tree / "bin" / "unimatrix").is_file():
            out["unimatrix_help"] = _median_ms([sys.executable, str(tree / "bin" / "unimatrix"), "--help"],
                                               env, str(root))
        out["web"] = _web(tree, root, env)
    return out


def main(argv) -> int:
    args = list(argv)
    out_json = None
    if "--json" in args:
        i = args.index("--json")
        out_json = args[i + 1]
        del args[i:i + 2]
    if not args:
        print(__doc__)
        return 2
    results = [measure(Path(a)) for a in args]
    print(json.dumps(results, indent=2))
    if out_json:
        Path(out_json).write_text(json.dumps(results, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
