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
