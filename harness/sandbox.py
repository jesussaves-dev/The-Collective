"""OS sandbox for drone shell commands.

The execution-boundary classifier (brain Sentinel) states the operator's
intent: consequential commands need a human. It is NOT an isolation
boundary: a drone shell running as the operator's user could otherwise
edit the mission store (granting itself approvals), read credentials in
$HOME, or drive the Queen. So drone ``run_command`` runs inside a
namespace sandbox in which:

* the drone workspace is the only writable path the operator owns;
* ``$HOME``, ``/tmp``, ``/run/user`` and the Collective's index/vault
  (mission store, approvals, brain.db) are replaced by empty tmpfs mounts,
  so credentials, keyrings, SSH/gh/git credential helpers, the drone's
  own result/prompt files and the store are invisible;
* a new PID namespace hides the Queen and other processes.

Backends, in order: ``bwrap`` (bubblewrap; works where unprivileged user
namespaces are restricted to it, e.g. Ubuntu AppArmor), then util-linux
``unshare`` (unprivileged user + mount + pid namespaces). If neither
works, drones get NO shell unless the operator explicitly sets
``droneSandbox: "off"`` in borg-settings.json (documented risk).
Network is left available (dependency fetches); credentials are not.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

HIDE_ALWAYS = ("/tmp", "/var/tmp", "/run/user", "/dev/shm")


def _dedupe(paths: Iterable[Optional[Path]]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if not p:
            continue
        p = Path(os.path.realpath(p))
        if p not in out:
            out.append(p)
    return out


def bwrap_argv(command: str, workspace: Path, hide: list[Path]) -> list[str]:
    ws = str(workspace)
    argv = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    for h in [*map(Path, HIDE_ALWAYS), *hide]:
        if h.is_dir() and h != workspace and workspace not in h.parents:
            argv += ["--tmpfs", str(h)]
    argv += ["--bind", ws, ws]
    for h in hide:  # hidden paths inside the workspace (e.g. the Collective's index/)
        if h.is_dir() and workspace in h.parents:
            argv += ["--tmpfs", str(h)]
    argv += ["--chdir", ws, "--", "bash", "-c", command]
    return argv


def unshare_argv(command: str, workspace: Path, hide: list[Path]) -> list[str]:
    ws = shlex.quote(str(workspace))
    lines = ["set -e", f"mkdir -p /tmp/.borg-ws && mount --bind {ws} /tmp/.borg-ws"]
    outside = [h for h in [*map(Path, HIDE_ALWAYS), *hide]
               if h.is_dir() and h != workspace and workspace not in h.parents and h != Path("/tmp")]
    # /tmp holds the staging bind; hide it last.
    for h in outside:
        lines.append(f"mount -t tmpfs -o mode=0755 borg-hide {shlex.quote(str(h))}")
    lines.append(f"mkdir -p {ws} 2>/dev/null || true")
    lines.append(f"mount --bind /tmp/.borg-ws {ws}")
    for h in hide:
        if h.is_dir() and workspace in h.parents:
            lines.append(f"mount -t tmpfs -o mode=0755 borg-hide {shlex.quote(str(h))}")
    lines.append("umount -l /tmp/.borg-ws")
    if Path("/tmp") not in workspace.parents and workspace != Path("/tmp"):
        lines.append("mount -t tmpfs -o mode=1777 borg-hide /tmp")
    lines.append(f"cd {ws}")
    lines.append('exec bash -c "$BORG_SANDBOX_CMD"')
    script = "\n".join(lines)
    return ["unshare", "--user", "--map-root-user", "--mount", "--pid", "--fork", "--mount-proc",
            "--propagation", "private", "bash", "-c", script]


@lru_cache(maxsize=None)
def available_backend() -> Optional[str]:
    """Probe once per process: the first backend that can actually run."""
    probe_ws = Path(os.path.realpath(os.getcwd()))
    for name in ("bwrap", "unshare"):
        if not shutil.which(name):
            continue
        try:
            argv, env = build(name, "true", probe_ws, [])
            r = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0:
            return name
    return None


def build(backend: str, command: str, workspace: Path, hide: Iterable[Optional[Path]],
          env: Optional[dict] = None) -> tuple[list[str], dict]:
    workspace = Path(os.path.realpath(workspace))
    home = Path(os.path.expanduser("~"))
    hidden = _dedupe([home, *hide])
    env = dict(env if env is not None else os.environ)
    if backend == "bwrap":
        return bwrap_argv(command, workspace, hidden), env
    if backend == "unshare":
        env["BORG_SANDBOX_CMD"] = command
        return unshare_argv(command, workspace, hidden), env
    raise ValueError(f"unknown sandbox backend {backend!r}")


def mode_for(setting: Optional[str]) -> tuple[str, Optional[str]]:
    """(mode, backend): mode is "sandbox", "off" (operator opted out) or
    "disabled" (no backend available, shell refused)."""
    if setting == "off":
        return "off", None
    backend = available_backend()
    if backend:
        return "sandbox", backend
    return "disabled", None
