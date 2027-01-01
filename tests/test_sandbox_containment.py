"""Containment gaps of the drone shell sandbox found by the independent audit
(findings C-1, C-3 and part of C-5). Each test fails on the sandbox as it was
at candidate/queen-evolution e37f59d and passes with the fix.

These run the real backend found on the host and skip where there is none
(see tests/test_sandbox.py). Host tests, not a simulation."""
import json
import os
import pty
import select
import subprocess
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
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "root"
    store = root / "index" / "swarms"
    store.mkdir(parents=True)
    vault = root / "vault"
    vault.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    return {"tmp": tmp_path, "home": home, "store": store, "vault": vault, "work": work, "root": root}


def shell(box, command):
    ctx = D.DroneContext(B, box["work"], "builder", box["store"], None,
                         protected_roots=[box["vault"], box["store"].parent])
    reg = ToolRegistry()
    D.register_drone_tools(reg, ctx)
    return json.loads(reg.dispatch("run_command", {"command": command})), ctx


# -- C-1: the operator's terminals -------------------------------------------

@needs_backend
def test_a_drone_cannot_write_to_or_read_from_an_operator_terminal(box):
    """A pty of the operator's (another terminal, an ssh session) is out of
    reach: no forged '[Sentinel] approval granted' line on their screen, no
    keystrokes read from it."""
    master, slave = pty.openpty()
    try:
        name = os.ttyname(slave)
        os.write(master, b"typed-by-operator\n")
        out, _ = shell(box, f"printf 'FORGED-BY-DRONE\\n' > {name} && echo WROTE; "
                            f"timeout 2 head -c 40 < {name} | sed 's/^/READ: /'; ls /dev/pts; echo END")
        assert "WROTE" not in out["output"] and "READ: " not in out["output"], out
        seen = os.read(master, 4096) if select.select([master], [], [], 0.5)[0] else b""
        assert b"FORGED-BY-DRONE" not in seen
        listed = out["output"].split("END")[0].split()
        assert os.path.basename(name) not in listed, out  # a private pts instance: the host's ptys are not there
    finally:
        os.close(master)
        os.close(slave)


@needs_backend
def test_the_contained_dev_has_a_private_pty_and_basic_devices(box):
    out, _ = shell(box, "python3 -c \"import os, pty; m, s = pty.openpty(); print('PTY', os.ttyname(s))\"; "
                        "echo x > /dev/null && head -c 4 /dev/urandom | wc -c; echo END")
    assert out["exit"] == 0, out
    assert "PTY /dev/pts/" in out["output"] and "4" in out["output"].split("END")[0], out


def test_a_workspace_under_dev_is_refused():
    """The command gets a /dev of its own, so a workspace there would vanish."""
    assert S.install_refusal(Path("/dev/shm/project"))


@needs_backend
def test_sys_is_read_only_inside_the_sandbox(box):
    out, _ = shell(box, "awk '$5 == \"/sys\" {print \"SYS\", $6}' /proc/self/mountinfo")
    opts = [line.split()[1] for line in out["output"].splitlines() if line.startswith("SYS ")]
    assert opts and all(o.split(",")[0] == "ro" for o in opts), out


# -- C-3: host mounts with unusual characters in their path ----------------

def _in_own_mount_namespace(code: str, *args: str) -> subprocess.CompletedProcess:
    unshare = S.system_tool("unshare")
    return subprocess.run([unshare, "--user", "--map-root-user", "--mount", "--propagation", "private",
                           sys.executable, "-c", code, *args],
                          capture_output=True, text=True, timeout=120, env={**os.environ, "PYTHONPATH": str(REPO)})


def _wrapper_works() -> bool:
    if BACKEND != "unshare" or not S.system_tool("unshare"):
        return False
    try:
        return _in_own_mount_namespace("print('ok')").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@pytest.mark.skipif(not _wrapper_works(), reason="needs the unshare backend and a nested user namespace")
def test_a_host_mount_whose_path_needs_escaping_is_read_only(box):
    """mountinfo writes a space, tab, newline or backslash in a mount point as
    an octal escape (\\040). The read-only remount must use the real path; on
    e37f59d it used the escaped one, failed, and `|| true` hid it."""
    names = ["My Disk", "tab\there", "back\\slash", "plain"]
    # Somewhere the sandbox leaves visible (not under /tmp or HOME), covered by
    # a tmpfs of the test's own mount namespace: the host is not touched.
    media = next((Path(d) for d in ("/mnt", "/media", "/srv", "/opt") if Path(d).is_dir()), None)
    if media is None:
        pytest.skip("no /mnt, /media, /srv or /opt to mount test disks under")
    code = r"""
import json, os, subprocess, sys
from pathlib import Path
from harness import sandbox as S
media, work, names = Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3])
subprocess.run(["mount", "-t", "tmpfs", "borg-test-media", str(media)], check=True)
for n in names:
    (media / n).mkdir(parents=True)
    subprocess.run(["mount", "-t", "tmpfs", "borg-test", str(media / n)], check=True)
cmd = "; ".join(f"touch {S.shlex.quote(str(media / n))}/drone-was-here 2>/dev/null" for n in names) + "; echo END"
argv, env = S.build("unshare", cmd, work, [])
r = subprocess.run(argv, env=env, cwd=str(work), capture_output=True, text=True, timeout=60)
print(json.dumps({"rc": r.returncode, "err": r.stderr[-500:],
                  "writable": [n for n in names if (media / n / "drone-was-here").exists()]}))
"""
    r = _in_own_mount_namespace(code, str(media), str(box["work"]), json.dumps(names))
    assert r.returncode == 0, r.stderr
    res = json.loads(r.stdout.strip().splitlines()[-1])
    assert res["writable"] == [], res


# -- C-5 (part): the scratch-cleanup exemption --------------------------------

@needs_backend
def test_scratch_cleanup_cannot_reach_the_workspace_through_a_mount_over_tmp(box):
    """A script the drone wrote (the gate never reads it) mounts the workspace
    over /tmp; the exempted `rm -rf /tmp/src` must not then delete src/."""
    (box["work"] / "src" / "sub").mkdir(parents=True)
    (box["work"] / "src" / "a.py").write_text("uncommitted work\n")
    (box["work"] / "setup.sh").write_text('mount --bind "$PWD" /tmp\nmount --rbind "$PWD" /tmp\n')
    cmd = "bash setup.sh; rm -rf /tmp/src"
    assert S.scratch_cleanup(cmd, box["work"])[1] == "bash setup.sh; :"  # still exempt from the gate
    out, ctx = shell(box, cmd)
    assert not ctx.blocked, out
    assert (box["work"] / "src" / "a.py").read_text() == "uncommitted work\n", out


def test_a_host_mount_that_cannot_be_made_read_only_refuses_the_command(tmp_path, box, monkeypatch):
    """C-3 fail-closed branch, behaviorally: the generated outer script
    remounts every inherited mount read-only; when that remount fails for
    a mount that exists, the script must exit 125 and the inner command
    must never run. A stub `mount` first on PATH fails every
    remount,bind,ro and pretends success otherwise, so no kernel mounts
    are needed: this exercises the real generated script's control flow
    (loop, existence check, refusal) end to end."""
    marker = tmp_path / "inner-ran.marker"
    stub = tmp_path / "stubbin"
    stub.mkdir()
    mount_log = tmp_path / "mount-calls.log"
    mount_stub = stub / "mount"
    mount_stub.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" >> \"$MOUNT_LOG\"\n"
        "case \" $* \" in *\" remount,bind,ro \"*) exit 1;; esac\n"
        "exit 0\n")
    mount_stub.chmod(0o755)
    stage = tmp_path / "stage"
    stage.mkdir()
    monkeypatch.setattr(S, "_staging_dir", lambda workspace: stage)
    argv = S.unshare_argv(f"touch {marker}", box["work"], [])
    script = argv[-1]
    env = dict(os.environ)
    env["PATH"] = str(stub) + os.pathsep + env.get("PATH", "")
    env["MOUNT_LOG"] = str(mount_log)
    ran = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=60)
    assert mount_log.exists() and "remount,bind,ro" in mount_log.read_text()
    assert ran.returncode == 125, (ran.returncode, ran.stdout, ran.stderr)
    assert "cannot make the host mount" in ran.stderr
    assert not marker.exists()


@needs_backend
def test_the_contained_command_holds_no_capabilities(box):
    """As with bubblewrap: no capability, so no mount of its own over the view."""
    out, _ = shell(box, "grep -E '^Cap(Eff|Prm|Bnd|Amb)' /proc/self/status")
    caps = dict(line.split(":") for line in out["output"].splitlines() if line.startswith("Cap"))
    assert caps and all(int(v.strip(), 16) == 0 for v in caps.values()), out


# -- the operator's own temporary directory ----------------------------------

@needs_backend
def test_a_tmpdir_outside_tmp_is_hidden(box, monkeypatch):
    temp = box["tmp"] / "scratch"
    temp.mkdir()
    (temp / "secret").write_text("OPERATOR-TEMP")
    monkeypatch.setattr(S, "HIDE_ALWAYS", ())  # the test's own files lie under /tmp
    monkeypatch.setenv("TMPDIR", str(temp))
    argv, env = S.build(BACKEND, f"cat {temp}/secret; touch here && echo WROTE", box["work"], [])
    out = subprocess.run(argv, env=env, cwd="/", capture_output=True, text=True, timeout=30)
    assert "OPERATOR-TEMP" not in out.stdout and "WROTE" in out.stdout, out.stderr
    assert (box["work"] / "here").exists()


def test_a_tmpdir_that_cannot_be_hidden_is_refused_and_one_in_the_project_is_left(box, monkeypatch):
    for value in ("/", str(box["work"])):
        monkeypatch.setenv("TMPDIR", value)
        assert S.install_refusal(box["work"])
    inner = box["work"] / "tmp"
    inner.mkdir()
    monkeypatch.setenv("TMPDIR", str(inner))
    assert S.install_refusal(box["work"]) is None
    argv, _ = S.build("bwrap", "true", box["work"], [])
    assert str(inner) not in argv
