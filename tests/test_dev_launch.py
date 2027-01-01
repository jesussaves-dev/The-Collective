"""`_DevHost.launch`/`end_orphan` against a scripted `omp`: limits, outcome, no process left."""
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE = """#!/usr/bin/env python3
import json, os, subprocess, sys, time
plan = json.load(open(os.environ["FAKE_OMP"]))
json.dump({"argv": sys.argv[1:], "env": {k: v for k, v in os.environ.items() if k.startswith("BORG_")}},
          open(os.environ["FAKE_OMP"] + ".seen", "w"))
for event in plan["events"]:
    print(json.dumps(event), flush=True)
time.sleep(plan.get("sleep", 0))
"""


def message(text="done", stop="stop", model="one", **extra):
    return {"type": "message_end", "message": {
        "role": "assistant", "provider": "x", "model": model, "stopReason": stop,
        "usage": {"input": 100, "cacheRead": 900, "output": 50},
        "content": [{"type": "text", "text": text}], **extra}}


def stream(*events):
    return [{"type": "session"}, {"type": "agent_start"}, *events, {"type": "agent_end"}]


class Bench:
    def __init__(self, tmp, monkeypatch):
        (tmp / "bin").mkdir()
        (tmp / "bin" / "omp").write_text(FAKE)
        (tmp / "bin" / "omp").chmod(0o755)
        self.tmp, self.plan, self.records = tmp, tmp / "plan.json", []
        for name in ("BORG_DRONE", "BORG_DEV_PROFILE"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("PATH", f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("FAKE_OMP", str(self.plan))
        monkeypatch.setenv("BORG_SWARM_DIR", str(tmp / "swarms"))
        monkeypatch.setenv("BORG_SWARM_ID", "operator-mission")
        monkeypatch.setenv("BORG_SANDBOX", "off")
        spec = importlib.util.spec_from_file_location("brain_dev_launch", ROOT / "brain" / "brain.py")
        self.brain = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.brain)
        sys.path.insert(0, str(ROOT))
        from devmode import DevError
        self.error, self.host = DevError, self.brain._DevHost(DevError)

    def launch(self, plan, **kw):
        self.plan.write_text(json.dumps(plan))
        self.mark = f"test/{os.getpid()}/{time.monotonic_ns()}"
        kw = {"max_tokens": 10_000, "timeout": 20, "record": self.records.append, **kw}
        return self.host.launch("x/one", self.tmp, self.tmp / "prompt", mark=self.mark, **kw)

    def alive(self):
        return [e for e in os.listdir("/proc") if e.isdigit() and self.brain._bears_drone_mark(e, self.mark)]


@pytest.fixture
def bench(tmp_path, monkeypatch):
    return Bench(tmp_path, monkeypatch)


def test_normal_end_reports_text_and_usage_and_runs_as_a_sandboxed_drone(bench):
    out = bench.launch({"events": stream(message("all good"))})
    assert (out["failure"], out["text"]) == (None, "all good")
    assert out["usage"] == {"input": 1000, "cachedInput": 900, "output": 50}
    seen = json.loads(Path(f"{bench.plan}.seen").read_text())
    assert seen["env"]["BORG_DRONE"] == "1" and seen["env"]["BORG_SANDBOX"] == "required"
    assert "BORG_SWARM_ID" not in seen["env"]
    assert "--no-extensions" in seen["argv"] and "--untrusted-project" in seen["argv"]
    assert "pid" not in bench.records[0] and bench.records[1]["pid"]


@pytest.mark.parametrize("events, failure", [
    (stream(message(stop="error", errorMessage="429 rate limit")), "quota"),
    (stream(message(stop="error", errorMessage="socket closed")), "transport"),
    (stream(message(model="other")), "transport"),
    ([{"type": "session"}, {"type": "agent_start"}, message()], "transport"),
    (stream(), "transport"),
])
def test_what_is_not_a_finished_answer_is_a_failure(bench, events, failure):
    assert bench.launch({"events": events})["failure"] == failure


def test_limits_and_stop_end_the_worker(bench):
    long = {"events": stream(message()), "sleep": 300}
    assert bench.launch(long, max_tokens=149)["failure"] == "budget"
    assert not bench.alive()
    assert bench.launch(long, timeout=1)["failure"] == "budget"
    assert not bench.alive()
    stop = threading.Event()
    threading.Timer(1, stop.set).start()
    assert bench.launch(long, stop=stop)["failure"] == "interrupted"
    assert not bench.alive()


def test_end_orphan_ends_what_bears_the_mark_and_nothing_else(bench):
    env = {**os.environ, bench.brain._DRONE_MARK: "run/a1/mine"}
    mine = subprocess.Popen(["sleep", "300"], env=env)
    other = subprocess.Popen(["sleep", "300"], env={**env, bench.brain._DRONE_MARK: "run/a2/other"})
    try:
        # Popen returns at exec; /proc shows the new environment only some ms later.
        end = time.monotonic() + 5
        while not (bench.brain._bears_drone_mark(mine.pid, "run/a1/mine")
                   and bench.brain._bears_drone_mark(other.pid, "run/a2/other")):
            assert time.monotonic() < end
            time.sleep(0.01)
        ident = {"mark": "run/a1/mine", "boot": bench.brain._boot_id()}
        bench.host.end_orphan({**ident, "boot": "another boot"})
        assert mine.poll() is None
        bench.host.end_orphan(ident)
        assert mine.wait(timeout=5) < 0
        assert other.poll() is None
    finally:
        for proc in (mine, other):
            proc.kill()
            proc.wait()


def test_a_drone_starts_no_workers(bench, monkeypatch):
    bench.host.is_drone = True
    with pytest.raises(bench.error):
        bench.launch({"events": []})


def test_no_worker_without_the_sandbox(bench):
    bench.host.store_dir.mkdir()
    (bench.tmp / "borg-settings.json").write_text('{"droneSandbox": "off"}')
    with pytest.raises(bench.error) as refused:
        bench.launch({"events": []})
    assert refused.value.code == "sandbox" and not bench.records


@pytest.mark.parametrize("command", ["drive", "draft"])
def test_the_driver_refuses_before_it_spends_an_attempt(bench, monkeypatch, capsys, command):
    (bench.tmp / "borg-settings.json").write_text('{"droneSandbox": "off"}')
    monkeypatch.setenv("BORG_SWARM_DIR", str(bench.host.store_dir))
    assert bench.brain._dev_command([command, "anything"]) == 2
    assert "droneSandbox" in capsys.readouterr().err
