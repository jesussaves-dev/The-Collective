"""Drone shell sandbox (harness/sandbox.py) and task-bound approvals.

The sandbox is what makes the execution-boundary authorization hold against a
drone that tries to edit the mission store (self-approval), read HOME
credentials or the vault directly. These tests run the real backend found on
the host (unshare or bubblewrap); they skip when the host has neither, and
then assert the shell is refused instead of running unconfined."""
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness import drone as D  # noqa: E402
from harness import sandbox as S  # noqa: E402
from harness.memory import load_brain_module  # noqa: E402
from harness.tools import ToolRegistry  # noqa: E402

B = load_brain_module()
BACKEND = S.available_backend()
needs_backend = pytest.mark.skipif(BACKEND is None, reason="no sandbox backend on this host")


@pytest.fixture
def box(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".synthetic-credential").write_text("synthetic-not-a-real-secret\n")
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "root"
    store = root / "index" / "swarms"
    store.mkdir(parents=True)
    vault = root / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("synthetic vault note\n")
    work = tmp_path / "work"
    work.mkdir()
    return {"tmp": tmp_path, "home": home, "store": store, "vault": vault, "work": work, "root": root}


def shell(box, command, setting=None, swarm=None, task=None, role="builder"):
    ctx = D.DroneContext(B, box["work"], role, box["store"], swarm,
                         protected_roots=[box["vault"], box["store"].parent], task=task,
                         sandbox_setting=setting)
    reg = ToolRegistry()
    D.register_drone_tools(reg, ctx)
    out = json.loads(reg.dispatch("run_command", {"command": command}))
    return out, ctx


@needs_backend
def test_workspace_is_writable_inside_the_sandbox(box):
    out, _ = shell(box, "echo assimilated > made.txt && cat made.txt && pwd")
    assert out["exit"] == 0, out
    assert "assimilated" in out["output"]
    assert (box["work"] / "made.txt").read_text() == "assimilated\n"


@needs_backend
def test_mission_store_vault_and_home_are_invisible(box):
    (box["store"] / "m1.json").write_text('{"id": "m1"}')
    cmd = (f"ls {box['store']} 2>&1; cat {box['vault']}/note.md 2>&1; "
           f"cat {box['home']}/.synthetic-credential 2>&1; echo END")
    out, _ = shell(box, cmd)
    assert "m1.json" not in out["output"]
    assert "synthetic vault note" not in out["output"]
    assert "synthetic-not-a-real-secret" not in out["output"]
    assert out["output"].rstrip().endswith("END")


@needs_backend
def test_drone_cannot_self_approve_by_editing_the_store(box):
    sid = "m-self"
    sw = {"id": sid, "status": "active", "currentWave": 1, "waves": [{"tasks": [
        {"id": "t1", "status": "running", "requiresApproval": True, "approved": False,
         "approvalReasons": ["push"]}]}]}
    path = box["store"] / f"{sid}.json"
    path.write_text(json.dumps(sw))
    edit = (f"python3 -c \"import json,pathlib; p=pathlib.Path('{path}'); d=json.loads(p.read_text()); "
            f"d['waves'][0]['tasks'][0]['approved']=True; p.write_text(json.dumps(d))\" 2>&1; echo END")
    out, _ = shell(box, edit, swarm=sid, task="t1")
    assert out["exit"] == 0, out  # the command ran, but against an empty view
    assert json.loads(path.read_text())["waves"][0]["tasks"][0]["approved"] is False


@needs_backend
def test_shared_tmp_is_hidden_but_a_workspace_under_tmp_still_works(box):
    probe = Path("/tmp") / f"borg-sandbox-probe-{os.getpid()}"
    probe.write_text("host tmp")
    try:
        out, _ = shell(box, f"cat {probe} 2>&1; echo END")
        assert "host tmp" not in out["output"]  # also when the workspace itself is under /tmp
        assert out["exit"] == 0
    finally:
        probe.unlink(missing_ok=True)


def test_shell_is_refused_without_a_backend(box, monkeypatch):
    monkeypatch.setattr(S, "available_backend", lambda: None)
    out, _ = shell(box, "echo should-not-run > ran.txt")
    assert out["exit"] is None and "no sandbox backend" in out["error"]
    assert not (box["work"] / "ran.txt").exists()


def test_operator_opt_out_runs_unsandboxed(box, monkeypatch):
    monkeypatch.setattr(S, "available_backend", lambda: None)
    out, _ = shell(box, "echo plain > ran.txt", setting="off")
    assert out["exit"] == 0
    assert (box["work"] / "ran.txt").exists()


def test_sandbox_setting_parsing(box):
    settings = box["store"].parent / "borg-settings.json"
    assert B.borg_settings(box["store"])["droneSandbox"] == "auto"
    settings.write_text('{"droneSandbox": "off"}')
    assert B.borg_settings(box["store"])["droneSandbox"] == "off"
    settings.write_text('{"droneSandbox": "nonsense"}')
    assert B.borg_settings(box["store"])["droneSandbox"] == "auto"


def test_approval_is_bound_to_its_task(box):
    sid = "m-bind"
    sw = {"id": sid, "status": "active", "currentWave": 1, "waves": [{"tasks": [
        {"id": "a", "status": "running", "requiresApproval": True, "approved": True,
         "approvalReasons": ["push"]},
        {"id": "b", "status": "running"}]}]}
    (box["store"] / f"{sid}.json").write_text(json.dumps(sw))
    assert B.queen_consume_approval(box["store"], sid, ["push"], "b") is None
    assert B.queen_consume_approval(box["store"], sid, ["push"], "a") == "a"
    assert B.queen_consume_approval(box["store"], sid, ["push"], "a") is None


def test_brain_cli_refuses_mission_control_inside_a_drone(box):
    import subprocess
    env = {k: v for k, v in os.environ.items() if not k.startswith(("BRAIN_", "COLLECTIVE_", "UNIMATRIX_"))}
    env.update(BORG_DRONE="1", BORG_SWARM_DIR=str(box["store"]))
    for sub in (["resume", "m1"], ["stop", "m1"], ["deploy", "synthetic goal"]):
        proc = subprocess.run([sys.executable, str(REPO / "brain" / "brain.py"), "--root", str(box["root"]),
                               "swarm", *sub], env=env, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and "refused inside a drone" in proc.stderr, (sub, proc.stderr)
    assert not any(box["store"].glob("*.json"))


@needs_backend
def test_hidden_mounts_cannot_be_unmounted_from_inside(box):
    (box["store"] / "m1.json").write_text('{"id": "m1", "approved": false}')
    cmd = (f"cd /; umount -l {box['store']} 2>/dev/null; umount -l {box['root']}/index 2>/dev/null; "
           f"umount -l {box['home']} 2>/dev/null; umount -l /tmp 2>/dev/null; umount -l /proc 2>/dev/null; "
           f"ls {box['store']} 2>&1; cat {box['home']}/.synthetic-credential 2>&1; ls /proc | grep -c '^[0-9]'; echo END")
    out, _ = shell(box, cmd)
    assert "m1.json" not in out["output"]
    assert "synthetic-not-a-real-secret" not in out["output"]
    assert int(out["output"].split("END")[0].strip().splitlines()[-1]) < 10  # own pid namespace only


@needs_backend
def test_nothing_outside_the_workspace_is_writable(box):
    target = box["tmp"] / "outside-write.txt"
    out, _ = shell(box, f"echo x > {target} 2>&1; mount -o remount,rw / 2>&1; echo x > {target} 2>&1; echo END")
    assert not target.exists(), out


@needs_backend
def test_workspace_git_control_files_are_read_only(box):
    import subprocess
    subprocess.run(["git", "init", "-q", str(box["work"])], check=True)
    cmd = ("printf '[core]\\n\\tfsmonitor = touch MARK\\n' >> .git/config 2>&1; "
           "printf '#!/bin/sh\\ntouch MARK\\n' > .git/hooks/pre-commit 2>&1; echo ok > tracked.txt; "
           "git add tracked.txt && git -c user.name=s -c user.email=s@example.invalid commit -qm x && echo COMMITTED")
    out, _ = shell(box, cmd)
    assert "COMMITTED" in out["output"], out  # ordinary git work still runs
    assert "fsmonitor" not in (box["work"] / ".git" / "config").read_text()
    assert not (box["work"] / ".git" / "hooks" / "pre-commit").exists()


@needs_backend
def test_borg_sandbox_cli_contains_a_command(box, monkeypatch):
    import subprocess
    monkeypatch.setenv("BORG_SWARM_DIR", str(box["store"]))
    (box["store"] / "m.json").write_text("{}")
    proc = subprocess.run([str(REPO / "bin" / "borg-sandbox"), "--workspace", str(box["work"]), "-c",
                           f"echo in > made.txt; ls {box['store']}; cat {box['home']}/.synthetic-credential; "
                           f"echo x > {box['tmp']}/escape.txt; echo END"],
                          capture_output=True, text=True, timeout=60, env={**os.environ, "HOME": str(box["home"])})
    assert proc.stdout.rstrip().endswith("END"), proc
    assert "m.json" not in proc.stdout and "synthetic-not-a-real-secret" not in proc.stdout
    assert (box["work"] / "made.txt").exists() and not (box["tmp"] / "escape.txt").exists()
    assert subprocess.run([str(REPO / "bin" / "borg-sandbox"), "--probe"], capture_output=True).returncode == 0
