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
import sys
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


GIT_CONTROL = (".git/config", ".git/hooks", ".git/info")
STAGING_CANDIDATES = ("/dev/shm", "/run/user", "/var/tmp", "/tmp")


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def bwrap_argv(command: str, workspace: Path, hide: list[Path]) -> list[str]:
    ws = str(workspace)
    argv = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    for h in [*map(Path, HIDE_ALWAYS), *hide]:
        if h.is_dir() and not _under(workspace, h) and not _under(h, workspace):
            argv += ["--tmpfs", str(h)]
    # Ancestors of the workspace that must be hidden (e.g. $HOME): a tmpfs
    # over them, then the workspace bound back on top.
    for h in [*map(Path, HIDE_ALWAYS), *hide]:
        if h.is_dir() and h != workspace and workspace in h.parents:
            argv += ["--tmpfs", str(h)]
    argv += ["--bind", ws, ws]
    for h in hide:  # hidden paths inside the workspace (e.g. the Collective's index/)
        if h.is_dir() and workspace in h.parents:
            argv += ["--tmpfs", str(h)]
    for rel in GIT_CONTROL:  # git config/hooks run code on the host later
        g = workspace / rel
        if g.exists() and not g.is_symlink():
            argv += ["--ro-bind", str(g), str(g)]
    argv += ["--chdir", ws, "--", "bash", "-c", command]
    return argv


def _staging_dir(workspace: Path) -> Optional[Path]:
    for c in STAGING_CANDIDATES:
        p = Path(c)
        if p.is_dir() and not p.is_symlink() and not _under(workspace, p) and not _under(p, workspace):
            return p
    return None


def unshare_argv(command: str, workspace: Path, hide: list[Path]) -> list[str]:
    """Two nested user namespaces. The outer one (root-mapped) builds the
    view: stage the workspace, remount every inherited mount read-only, hide
    paths under empty tmpfs, bind the workspace back read-write, and make the
    workspace's git control files read-only. The command then runs in an
    inner user + mount namespace, where every mount above is *locked*: it
    cannot be unmounted or remounted to reveal what it hides."""
    q = shlex.quote
    stage = _staging_dir(workspace)
    if stage is None:
        raise RuntimeError("no staging directory for the sandbox")
    ws = q(str(workspace))
    st = q(str(stage))
    to_hide = [h for h in _dedupe([*map(Path, HIDE_ALWAYS), *hide])
               if h.is_dir() and h != stage and not _under(h, workspace)]
    to_hide = [h for h in to_hide if not any(a != h and _under(h, a) for a in to_hide)]
    inside = [h for h in hide if h.is_dir() and h != workspace and workspace in h.parents]
    lines = [
        "set -e",
        f"mount -t tmpfs -o mode=0700 borg-stage {st}",
        f"mkdir {st}/ws",
        f"mount --bind {ws} {st}/ws",
        # Read-only view of everything inherited (best effort per mount;
        # pseudo filesystems and the staging tmpfs are left alone).
        "awk '{print $5}' /proc/self/mountinfo | sort -u | while read -r mp; do",
        f"  case \"$mp\" in {st}|{st}/*|/proc|/proc/*|/dev|/dev/*|/sys|/sys/*) continue;; esac",
        "  mount -o remount,bind,ro \"$mp\" 2>/dev/null || true",
        "done",
    ]
    for h in sorted(to_hide, key=lambda x: len(x.parts)):
        lines.append(f"mount -t tmpfs -o mode=0755 borg-hide {q(str(h))}")
    lines.append(f"mkdir -p {ws}")
    lines.append(f"mount --bind {st}/ws {ws}")
    for h in inside:
        lines.append(f"mount -t tmpfs -o mode=0755 borg-hide {q(str(h))}")
    for rel in GIT_CONTROL:
        g = q(str(workspace / rel))
        lines.append(f"if [ -e {g} ] && [ ! -L {g} ]; then mount --bind {g} {g} && "
                     f"mount -o remount,bind,ro {g}; fi")
    lines.append(f"umount {st}/ws && rmdir {st}/ws")
    lines.append(f"cd {ws}")
    lines.append('exec unshare --user --map-root-user --mount bash -c "$BORG_SANDBOX_CMD"')
    script = "\n".join(lines)
    return ["unshare", "--user", "--map-root-user", "--mount", "--pid", "--fork", "--mount-proc",
            "--propagation", "private", "bash", "-c", script]


@lru_cache(maxsize=None)
def available_backend() -> Optional[str]:
    """Probe once per process: the first backend that can actually run,
    exercised on a throwaway workspace (never the caller's cwd)."""
    import tempfile
    for name in ("bwrap", "unshare"):
        if not shutil.which(name):
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="borg-sandbox-probe-") as d:
                argv, env = build(name, "touch ok && test -f ok", Path(d), [])
                r = subprocess.run(argv, env=env, cwd=d, stdin=subprocess.DEVNULL, capture_output=True,
                                   timeout=15)
        except (OSError, subprocess.SubprocessError, RuntimeError):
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


# --- shared helpers ------------------------------------------------------
import re as _re

SECRET_ENV = _re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|SESSION|WEBHOOK|DSN|DATABASE_URL"
                         r"|KUBECONFIG|ASKPASS|JWT|PRIVATE|CERT|SIGNING)", _re.I)
URL_WITH_USERINFO = _re.compile(r"://[^/\s:@]+:[^/\s@]+@")


def scrubbed_env(base: Optional[dict] = None) -> dict:
    """The environment a contained command gets: no credential-looking
    variables, no git config injection, no URLs with embedded credentials."""
    src = dict(os.environ if base is None else base)
    env = {k: v for k, v in src.items() if not SECRET_ENV.search(k)
           and not k.startswith("GIT_CONFIG_") and k != "GIT_CONFIG_PARAMETERS"
           and not URL_WITH_USERINFO.search(v)}
    env["BORG_DRONE"] = "1"
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return env


def collective_hidden_paths(root: Optional[Path] = None) -> list[Path]:
    """What every contained command must not see beyond HOME and the shared
    temp dirs: the mission store and the Collective's index and vault, from
    the environment the interfaces already use, plus this install's own."""
    out: list[Path] = []
    for var in ("BORG_SWARM_DIR", "UNIMATRIX_DB", "COLLECTIVE_DB"):
        v = os.environ.get(var)
        if v:
            p = Path(v)
            out.append(p.parent if p.suffix == ".db" else p)
    for var in ("UNIMATRIX_VAULT", "COLLECTIVE_VAULT"):
        if os.environ.get(var):
            out.append(Path(os.environ[var]))
    for var in ("UNIMATRIX_ROOT", "COLLECTIVE_ROOT"):
        if os.environ.get(var):
            out += [Path(os.environ[var]) / "index", Path(os.environ[var]) / "vault"]
    install = Path(root) if root else Path(__file__).resolve().parent.parent
    out += [install / "index", install / "vault"]
    return [p for p in _dedupe(out) if p.is_dir()]


def run_contained(command: str, workspace: Path, extra_hide: Iterable[Path] = (), setting: Optional[str] = None,
                  timeout: Optional[float] = None) -> int:
    """Run one command in the sandbox, inheriting stdio (the CLI path)."""
    mode, backend = mode_for(setting)
    if mode == "disabled":
        print("borg-sandbox: no sandbox backend (bubblewrap or unprivileged user namespaces) on this host; "
              "refusing to run unconfined (operator opt-out: BORG_SANDBOX=off)", file=sys.stderr)
        return 126
    env = scrubbed_env()
    if mode == "off":
        argv = ["bash", "-c", command]
    else:
        argv, env = build(backend, command, workspace, [*collective_hidden_paths(), *extra_hide], env)
    try:
        return subprocess.run(argv, cwd=str(workspace), env=env, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        return 124


def main(argv: Optional[list] = None) -> int:
    """borg-sandbox [--workspace DIR] [--hide PATH]... (-c COMMAND | --probe)

    The one contained executor for drone shell commands, used by
    `unimatrix drone` (in-process) and required by the OMP extension for
    drone bash calls."""
    import argparse
    ap = argparse.ArgumentParser(prog="borg-sandbox", description=main.__doc__.splitlines()[0])
    ap.add_argument("--workspace", default=os.getcwd())
    ap.add_argument("--hide", action="append", default=[])
    ap.add_argument("--timeout", type=float, default=None)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("-c", dest="command")
    g.add_argument("--probe", action="store_true")
    a = ap.parse_args(argv)
    setting = "off" if os.environ.get("BORG_SANDBOX") == "off" else None
    if a.probe:
        mode, backend = mode_for(setting)
        print(f"{mode} {backend or '-'}")
        return 0 if mode == "sandbox" else 1
    ws = Path(os.path.realpath(a.workspace))
    if not ws.is_dir():
        print(f"borg-sandbox: workspace {ws} is not a directory", file=sys.stderr)
        return 2
    return run_contained(a.command, ws, [Path(h) for h in a.hide], setting, a.timeout)


if __name__ == "__main__":
    import sys
    raise SystemExit(main())
