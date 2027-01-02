"""`brain dev` through the real host: authorized, sandboxed checks and the human gate."""
import json
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BRAIN = ROOT / "brain" / "brain.py"


def sandbox_works():
    return subprocess.run([str(ROOT / "bin" / "borg-sandbox"), "--probe"], capture_output=True,
                          stdin=subprocess.DEVNULL).returncode == 0


needs_sandbox = pytest.mark.skipif(not sandbox_works(), reason="no sandbox on this host")


def test_brain_runs_nothing_planted_in_the_directory_it_is_called_from(tmp_path):
    """A drone may write there; `brain` runs as the operator, uncontained."""
    bait = "import sys\nprint('PLANTED')\nsys.exit(3)\n"
    (tmp_path / "devmode").mkdir()
    for name in ("argparse.py", "json.py", "brain.py", "devmode/__init__.py"):
        (tmp_path / name).write_text(bait)
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("python3", "readlink", "dirname"):
        (fake / name).write_text("#!/bin/sh\necho PLANTED\nexit 3\n")
        (fake / name).chmod(0o755)
    env = {"PATH": f"{fake}:/usr/bin:/bin", "HOME": str(tmp_path), "BRAIN_NO_METRICS": "1",
           "BORG_SWARM_DIR": str(tmp_path / "index" / "swarms")}
    for args in (["--help"], ["dev", "workflows"]):
        for path in ({}, {"PYTHONPATH": ":"}):
            ran = subprocess.run([str(ROOT / "bin" / "brain"), *args], cwd=tmp_path, env={**env, **path},
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            assert ran.returncode == 0 and "PLANTED" not in ran.stdout + ran.stderr, ran.stderr


class World:
    def __init__(self, tmp):
        self.tmp, self.store = tmp, tmp / "index" / "swarms"
        self.store.mkdir(parents=True)
        self.repo = tmp / "repo"
        self.repo.mkdir()
        (self.repo / "a.py").write_text("bad\n")
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        entry = {"tier": "economy", "capabilities": ["code", "tools", "review"], "contextTokens": 200000,
                 "price": {"input": 1.0, "cachedInput": None, "output": 2.0}, "billing": "metered",
                 "trainsOnData": False, "source": "operator", "observed": "2027-01-01"}
        (tmp / "index" / "dev-models.json").write_text(json.dumps({
            "version": 1, "policy": {"disabledFamilies": ["claude"], "roles": {}},
            "models": [{**entry, "id": "x/one", "family": "one"}, {**entry, "id": "x/two", "family": "two"}]}))

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BORG_", "GIT_", "UNIMATRIX_", "COLLECTIVE_"))}
        return {**env, "BORG_SWARM_DIR": str(self.store), "BRAIN_NO_METRICS": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null", **extra}

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=self.repo,
                              env=self.env(), check=True, capture_output=True, text=True).stdout.strip()

    def contract(self, argv):
        path = self.tmp / "contract.json"
        path.write_text(json.dumps({
            "version": 1, "id": "fix-a", "title": "Fix a", "goal": "a.py says good",
            "repository": str(self.repo), "base": self.base,
            "tasks": [{"id": "fix", "kind": "implement", "goal": "Write good in a.py", "owns": ["a.py"], "reads": [],
                       "dependsOn": [], "nonGoals": [], "acceptance": ["a.py contains good"], "checks": ["good"],
                       "risk": "low", "sensitive": []}],
            "checks": [{"id": "good", "argv": argv, "timeoutSeconds": 20}],
            "review": {"independence": "family", "maxCorrections": 1},
            "budget": {"maxTokens": 1000000, "maxUsd": None, "maxAttempts": 10}}))
        return path

    def dev(self, *args, **extra):
        ran = subprocess.run([sys.executable, str(BRAIN), "dev", "--json", *map(str, args)], env=self.env(**extra),
                             cwd=self.tmp, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        assert ran.stdout, ran.stderr
        return ran.returncode, json.loads(ran.stdout.splitlines()[-1])

    def ok(self, *args):
        code, out = self.dev(*args)
        assert code == 0, out
        return out

    def decide(self, run, decision, typed, **extra):
        """`brain dev decide` on a terminal, with somebody typing."""
        master, slave = pty.openpty()
        proc = subprocess.Popen([sys.executable, str(BRAIN), "dev", "decide", run, decision], env=self.env(**extra),
                                cwd=self.tmp, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        os.close(slave)
        seen, sent, end = b"", False, time.monotonic() + 30
        while time.monotonic() < end:
            if not select.select([master], [], [], 0.2)[0]:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            seen += chunk
            if not sent and b"Type the run id" in seen:
                os.write(master, typed.encode() + b"\n")
                sent = True
        code = proc.wait(timeout=10)
        os.close(master)
        return code, seen.decode()

    def to_human(self):
        run = self.ok("create", self.contract(["grep", "-qx", "good", "a.py"]))["id"]
        attempt = self.ok("start", run, "fix")["attempt"]
        work = self.tmp / "work"
        self.ok("checkout", run, "fix", work)
        (work / "a.py").write_text("good\n")
        submitted = self.ok("submit", run, attempt["id"], "--workspace", work, "--usage", '{"input": 100, "output": 10}')
        self.ok("check", run, "fix")
        reviewer = self.ok("start", run, "fix")["attempt"]
        assert reviewer["family"] != attempt["family"]
        self.ok("review", run, reviewer["id"], "--digest", submitted["patchDigest"], "--verdict", "pass")
        self.ok("integrate", run)
        return run


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@needs_sandbox
def test_a_run_ends_with_a_person_and_changes_nothing_in_the_repository(world):
    run = world.to_human()
    code, out = world.dev("decide", run, "accept")
    assert (code, out["code"]) == (1, "authorization")
    code, text = world.decide(run, "accept", "yes")
    assert code == 1 and "did not match" in text
    assert world.ok("status", run)["status"] == "awaiting-human"
    code, text = world.decide(run, "accept", run)
    assert code == 0, text
    state = world.ok("status", run)
    assert state["status"] == "accepted"
    assert state["state"]["decisions"][-1]["identity"] == {"uid": os.getuid(), "via": "terminal"}
    assert (world.repo / "a.py").read_text() == "bad\n" and world.git("rev-parse", "HEAD") == world.base


@needs_sandbox
@pytest.mark.parametrize("ticket", [None, "null", "{}"])
def test_a_required_broker_is_not_replaced_by_the_terminal(world, ticket):
    run = world.to_human()
    (world.store.parent / "borg-settings.json").write_text('{"requireApprovalBroker": true}')
    code, text = world.decide(run, "accept", run, **({"BORG_APPROVAL_TICKET": ticket} if ticket else {}))
    assert code == 1 and "authorization" in text
    assert world.ok("status", run)["status"] == "awaiting-human"


@needs_sandbox
def test_checks_cannot_write_outside_their_workspace(world):
    outside = world.tmp / "outside"
    script = f"import pathlib; pathlib.Path({str(outside)!r}).write_text('x')"
    (world.repo / "t.py").write_text(script)
    world.git("add", "-A")
    world.git("commit", "-qm", "script")
    world.base = world.git("rev-parse", "HEAD")
    run = world.ok("create", world.contract([sys.executable, "t.py"]))["id"]
    attempt = world.ok("start", run, "fix")["attempt"]
    world.ok("checkout", run, "fix", world.tmp / "work")
    (world.tmp / "work" / "a.py").write_text("good\n")
    world.ok("submit", run, attempt["id"], "--workspace", world.tmp / "work")
    world.dev("check", run, "fix", BORG_SANDBOX="off")
    assert not outside.exists()


@pytest.mark.parametrize("argv", [["git", "push", "origin", "main"], ["sudo", "true"], ["rm", "-rf", "/"]])
def test_a_contract_with_an_unauthorized_check_is_refused(world, argv):
    code, out = world.dev("create", world.contract(argv))
    assert (code, out["code"]) == (1, "authorization")
    assert world.ok("status")["runs"] == []


def test_drones_cannot_write_runs(world):
    code, out = world.dev("create", world.contract(["true"]), BORG_DRONE="1")
    assert (code, out["code"]) == (1, "drone")


@pytest.mark.parametrize("program", [[sys.executable, str(BRAIN)], [sys.executable, str(ROOT / "bin" / "unimatrix")]])
def test_both_programs_reach_the_same_runs(world, program):
    ran = subprocess.run([*program, "dev", "--help"], env=world.env(), capture_output=True, text=True)
    assert ran.returncode == 0 and "brain dev" in ran.stdout
    run = world.ok("create", world.contract(["true"]))["id"] if sandbox_works() else None
    ran = subprocess.run([*program, "dev", "status", "--json"], env=world.env(), capture_output=True, text=True)
    assert [r["id"] for r in json.loads(ran.stdout)["runs"]] == ([run] if run else [])


@needs_sandbox
@pytest.mark.parametrize("where", [{"UNIMATRIX_ROOT": ""}, {"COLLECTIVE_ROOT": ""}, {"UNIMATRIX_VAULT": "vault"}, None])
def test_every_way_to_name_the_data_reaches_the_same_runs(world, where):
    run = world.ok("create", world.contract(["true"]))["id"]
    env = {k: v for k, v in world.env().items() if k != "BORG_SWARM_DIR"}
    env.update({k: str(world.tmp / v) for k, v in (where or {}).items()})
    flags = [] if where else ["--root", str(world.tmp)]
    programs = [[sys.executable, str(BRAIN), *flags]] + ([[sys.executable, str(ROOT / "bin" / "unimatrix")]] if where else [])
    for program in programs:
        ran = subprocess.run([*program, "dev", "status", "--json"], env=env, capture_output=True, text=True)
        assert ran.returncode == 0, ran.stderr
        assert [r["id"] for r in json.loads(ran.stdout)["runs"]] == [run]
