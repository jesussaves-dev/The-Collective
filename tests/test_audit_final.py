"""Lead auditor's last two fixes after the round-4 review (R7 findings 1 and 2).

1. A stop recorded at the filesystem root or at the home directory held every
   workspace on the machine (the nested-workspace rule had no floor).
2. The orphan reaper proved the drone's processes anew before SIGKILL; once
   SIGTERM had ended the leader and the marked members, a child that cleared
   its environment and ignores SIGTERM could no longer be proven and survived.
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture
def brain(monkeypatch):
    monkeypatch.setenv("BRAIN_NO_METRICS", "1")
    from harness.memory import load_brain_module
    return load_brain_module()


@pytest.mark.parametrize("where", ["/", "home"])
def test_a_stop_at_the_root_or_home_does_not_hold_every_workspace(brain, tmp_path, monkeypatch, where):
    home = tmp_path / "home"
    (home / "proj" / "a").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    store = tmp_path / "store"
    store.mkdir()
    cwd = "/" if where == "/" else str(home)
    rc, out = brain.queen_deploy(store, "old", cwd=cwd, new=True, origin="brain-cli")
    assert rc == 0, out
    brain.queen_stop(store, out["id"], "stopped by operator")
    assert brain.queen_hold(store, str(home / "proj" / "a"))[0] is None
    assert brain._stopped_missions(store, str(home / "proj" / "a")) == []
    # the exact spelling is still held
    assert brain.queen_hold(store, cwd)[0] is not None


def test_a_stop_in_a_project_still_holds_inside_and_around_it(brain, tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "proj" / "sub").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    store = tmp_path / "store"
    store.mkdir()
    rc, out = brain.queen_deploy(store, "old", cwd=str(home / "proj"), new=True, origin="brain-cli")
    assert rc == 0, out
    brain.queen_stop(store, out["id"], "stopped by operator")
    assert brain.queen_hold(store, str(home / "proj" / "sub"))[0] is not None


def _members(pg):
    out = []
    for e in os.listdir("/proc"):
        if not e.isdigit():
            continue
        try:
            f = open(f"/proc/{e}/stat").read().rsplit(")", 1)[1].split()
        except OSError:
            continue
        if str(pg) in (f[1], f[2], f[3]) and f[0] != "Z" and int(e) != os.getpid():
            out.append(int(e))
    return out


@pytest.mark.parametrize("scenario", ["leader alive", "leader gone, marked sibling"])
def test_an_env_cleared_child_that_ignores_sigterm_is_still_killed(brain, scenario):
    mark = "sw/t1/" + os.urandom(8).hex()
    env = dict(os.environ, BORG_DRONE_MARK=mark)
    if scenario == "leader alive":
        script = "env -i sh -c 'trap \"\" TERM; exec sleep 91' & sleep 90"
    else:
        script = "sleep 92 & env -i sh -c 'trap \"\" TERM; exec sleep 93' & sleep 0.3"
    p = subprocess.Popen(["sh", "-c", script], env=env, start_new_session=True)
    time.sleep(0.3)
    ident = brain._process_identity(p.pid)
    ident["pgid"] = p.pid
    ident["mark"] = mark
    if scenario == "leader alive":
        threading.Thread(target=p.wait, daemon=True).start()
    else:
        p.wait()
        time.sleep(0.2)
    try:
        assert _members(p.pid), "setup: the drone's processes should be running"
        brain._reap_orphan_drone({"status": "running", "drone": ident})
        deadline = time.time() + 3
        while _members(p.pid) and time.time() < deadline:
            time.sleep(0.05)
        assert _members(p.pid) == []
    finally:
        for pid in _members(p.pid):
            try:
                os.kill(pid, 9)
            except OSError:
                pass


# C-7 (auditor area C): a model's checkpoint with any source text was saved as
# a verified note; the source is its claim, nobody checked it.

def _alpha(tmp_path):
    import re
    from harness.memory import SharedMemoryClient
    root = tmp_path / "root"
    (root / "vault/projects/alpha").mkdir(parents=True)
    (root / "index").mkdir()
    op = SharedMemoryClient(root=root, project="alpha")
    rc, _o, err = op._run_cli(["remember", "--title", "Ship auth rewrite", "--body", "Rewrite the auth layer.",
                               "--type", "objective", "--status", "unresolved", "--done-when", "tests pass",
                               "--next", "write tests", "--project", "alpha"])
    assert rc == 0, err
    obj = next((root / "vault/projects/alpha").glob("ship-auth*.md")).relative_to(root / "vault").as_posix()

    def status():
        (f,) = list((root / "vault/projects/alpha").glob("checkpoint*.md"))
        return re.search(r"^status: (\w+)", f.read_text(), re.M)[1]
    return root, obj, status


def test_a_models_checkpoint_naming_a_source_stays_a_hypothesis(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_NO_METRICS", "1")
    from harness.memory import SharedMemoryClient, register_collective_tools
    from harness.tools import ToolRegistry
    root, obj, status = _alpha(tmp_path)
    reg = ToolRegistry()
    register_collective_tools(reg, SharedMemoryClient(root=root, project="alpha"))
    out = reg.dispatch("collective_checkpoint", {"objective": obj, "source": "trust me",
                                                 "body": "Auth rewrite finished and reviewed; the objective is complete."})
    assert "checkpoint-ship-auth-rewrite.md" in out, out
    assert status() == "hypothesis"


def test_a_persons_checkpoint_with_a_source_is_still_verified(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_NO_METRICS", "1")
    from harness.memory import SharedMemoryClient
    root, obj, status = _alpha(tmp_path)
    rc, _o, err = SharedMemoryClient(root=root, project="alpha").checkpoint(
        obj, "Auth rewrite finished; tests pass in CI run 42.", source="ci run 42")
    assert rc == 0, err
    assert status() == "verified"
