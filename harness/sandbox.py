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
* a new PID namespace hides the Queen and other processes, and a private
  /dev (its own devpts instance) the operator's terminals and devices;
  /sys is read-only and the command holds no capabilities;
* the workspace's git directory is pinned in place (it cannot be renamed,
  removed or replaced) and its config, hooks, info, modules and worktree
  metadata are read-only, so a drone cannot plant config that runs code the
  next time the operator runs git there. Ordinary commits still work;
* the launcher and its helpers come from fixed system directories, never
  from PATH entries a drone could plant files in, and a workspace that
  contains this install is refused (a drone could rewrite the sandbox);
* the command gets an allowlisted environment: no credentials.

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
# The authorization daemon's socket directory (docs/security/AUTHORITY.md):
# a drone must not reach the daemon at all (it could spend an approval meant
# for another mission). The default one, and the one the root-owned
# configuration names, are always hidden.
AUTHORITY_CONFIG = "/etc/collective/authority.json"
AUTHORITY_SOCKET_DIR = "/run/collective-auth"


def authority_hidden_paths() -> list[Path]:
    out = [Path(AUTHORITY_SOCKET_DIR)]
    try:
        import json as _json
        with open(AUTHORITY_CONFIG, "rb") as f:
            sock = _json.loads(f.read(65536).decode("utf-8")).get("socket")
        if isinstance(sock, str) and sock.startswith("/") and "\0" not in sock:
            d = Path(os.path.normpath(os.path.dirname(sock)))
            if d != Path("/"):
                out.append(d)
    except (OSError, ValueError, AttributeError):
        pass
    return out


def _dedupe(paths: Iterable[Optional[Path]]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if not p:
            continue
        p = Path(os.path.realpath(p))
        if p not in out:
            out.append(p)
    return out


GIT_CONTROL = (".git/config", ".git/hooks", ".git/info", ".git/modules", ".git/worktrees", ".git/commondir")
STAGING_CANDIDATES = ("/dev/shm", "/run/user", "/var/tmp", "/tmp")
# Where the launcher's own helpers come from. Never the caller's PATH: an
# activated virtualenv or node_modules/.bin inside the workspace would let a
# drone plant a fake `unshare`, `mount` or `python3` that runs uncontained.
SAFE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
INSTALL_ROOT = Path(__file__).resolve().parent.parent


def system_tool(name: str) -> Optional[str]:
    return shutil.which(name, path=SAFE_PATH)


class SandboxRefused(RuntimeError):
    """The sandbox will not run this command (a reason the operator can fix)."""


def _under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _pins(workspace: Path, hide: list[Path]) -> list[Path]:
    """Directories between the workspace and a hidden path, outermost first.
    Made mount points, they cannot be renamed away with the hidden path to
    plant another one at its old name."""
    pins = {p for h in hide if h.is_dir() and workspace in h.parents
            for p in h.parents if workspace in p.parents}
    return sorted(pins, key=lambda p: len(p.parts))


def bwrap_argv(command: str, workspace: Path, hide: list[Path]) -> list[str]:
    ws = str(workspace)
    argv = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    # Hide ancestors (including /tmp or HOME) before binding back just the
    # workspace. Paths inside it must instead be masked after the bind.
    outer = [h for h in [*map(Path, HIDE_ALWAYS), *hide]
             if h.is_dir() and not _under(h, workspace)]
    for h in sorted(outer, key=lambda p: len(p.parts)):
        argv += ["--tmpfs", str(h)]
    argv += ["--bind", ws, ws]
    for p in _pins(workspace, hide):
        argv += ["--bind", str(p), str(p)]
    for h in hide:  # hidden paths inside the workspace (e.g. the Collective's index/)
        if h.is_dir() and workspace in h.parents:
            argv += ["--tmpfs", str(h)]
    git = workspace / ".git"
    if git.is_dir() and not git.is_symlink():  # a mount point cannot be renamed or removed
        argv += ["--bind", str(git), str(git)]
    elif git.is_file() and not git.is_symlink():  # a gitfile: where git looks for the repo
        argv += ["--ro-bind", str(git), str(git)]
    for rel in GIT_CONTROL:  # git config/hooks run code on the host later
        g = workspace / rel
        if g.exists() and not g.is_symlink():
            argv += ["--ro-bind", str(g), str(g)]
    argv += ["--chdir", ws, "--", system_tool("bash") or "/bin/bash", "-c", command]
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
    workspace's git control files read-only, and give it a private /dev. The
    command then runs in an inner user + mount namespace, where every mount
    above is *locked*: it cannot be unmounted or remounted to reveal what it
    hides; and it holds no capability, so it cannot mount over the view."""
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
    inside = [h for h in inside if not any(a != h and _under(h, a) for a in inside)]
    # Covered below anyway: a mount there that cannot be made read-only is never seen.
    covered = "".join(f"|{q(str(h))}|{q(str(h))}/*" for h in to_hide)
    lines = [
        "set -e",
        f"mount -t tmpfs -o mode=0700 borg-stage {st}",
        f"mkdir {st}/ws",
        f"mount --bind {ws} {st}/ws",
        # Read-only view of everything inherited, /sys included. mountinfo
        # writes a space, tab, newline or backslash in a path as \ooo; the
        # remount needs the real path. A mount the command could reach that
        # cannot be made read-only stops the sandbox: it never runs with a
        # writable host mount. /proc is new (own PID namespace) and /dev is
        # replaced below; the staging tmpfs is emptied before the command.
        "set -f",
        "mapfile -t borg_mi < /proc/self/mountinfo",
        'for borg_line in "${borg_mi[@]}"; do',
        "  borg_f=($borg_line)",
        "  printf -v mp '%b' \"${borg_f[4]//\\\\/\\\\0}\"",
        f"  case \"$mp\" in {st}|{st}/*|/proc|/proc/*|/dev|/dev/*{covered}) continue;; esac",
        "  mount -o remount,bind,ro \"$mp\" 2>/dev/null && continue",
        "  if [ -e \"$mp\" ] || [ -L \"$mp\" ]; then",
        "    printf 'borg-sandbox: cannot make the host mount %q read-only; refusing to run\\n' \"$mp\" >&2; exit 125",
        "  fi",
        "done",
        "set +f",
    ]
    for h in sorted(to_hide, key=lambda x: len(x.parts)):
        lines.append(f"mount -t tmpfs -o mode=0755 borg-hide {q(str(h))}")
    lines.append(f"mkdir -p {ws}")
    lines.append(f"mount --bind {st}/ws {ws}")
    for p in _pins(workspace, inside):
        lines.append(f"mount --bind {q(str(p))} {q(str(p))}")
    for h in inside:
        lines.append(f"mount -t tmpfs -o mode=0755 borg-hide {q(str(h))}")
    gd = q(str(workspace / ".git"))
    # Pin the git directory: as a mount point it cannot be renamed, removed or
    # swapped for a planted one. A gitfile is made read-only instead.
    lines.append(f"if [ -d {gd} ] && [ ! -L {gd} ]; then mount --bind {gd} {gd}; "
                 f"elif [ -f {gd} ] && [ ! -L {gd} ]; then mount --bind {gd} {gd} && mount -o remount,bind,ro {gd}; fi")
    for rel in GIT_CONTROL:
        g = q(str(workspace / rel))
        lines.append(f"if [ -e {g} ] && [ ! -L {g} ]; then mount --bind {g} {g} && "
                     f"mount -o remount,bind,ro {g}; fi")
    lines.append(f"umount {st}/ws && rmdir {st}/ws")
    # A private /dev, as bubblewrap's --dev gives: a few harmless devices and
    # a new devpts instance. The host's /dev holds the operator's terminals
    # (/dev/pts/N: a drone could forge text on their screen or read their
    # keystrokes) and devices their login grants them.
    lines += [
        f"mkdir {st}/dev",
        f"mount -t tmpfs -o mode=0755,nosuid borg-dev {st}/dev",
        "for n in null zero full random urandom tty; do",
        f"  touch {st}/dev/$n && mount --bind /dev/$n {st}/dev/$n",
        "done",
        f"mkdir {st}/dev/pts {st}/dev/shm && chmod 1777 {st}/dev/shm",
        f"mount -t devpts -o newinstance,ptmxmode=0666,mode=0620 borg-devpts {st}/dev/pts",
        f"ln -s pts/ptmx {st}/dev/ptmx && ln -s /proc/self/fd {st}/dev/fd",
        f"ln -s /proc/self/fd/0 {st}/dev/stdin && ln -s /proc/self/fd/1 {st}/dev/stdout && "
        f"ln -s /proc/self/fd/2 {st}/dev/stderr",
        f"mount -n --move {st}/dev /dev",
    ]
    lines.append(f"cd {ws}")
    unshare = system_tool("unshare") or "/usr/bin/unshare"
    envbin = system_tool("env") or "/usr/bin/env"
    bash = system_tool("bash") or "/bin/bash"
    # The command keeps no capability (as under bubblewrap): otherwise, root of
    # its own namespace, it could mount over the view it was given, e.g. the
    # workspace over /tmp, where the scratch-cleanup exemption would then
    # delete workspace files.
    setpriv = system_tool("setpriv")
    if not setpriv:
        raise RuntimeError("no setpriv (util-linux) to drop the contained command's capabilities")
    lines.append(f'exec {q(unshare)} --user --map-root-user --mount {q(setpriv)} --inh-caps=-all '
                 f'--bounding-set=-all {q(envbin)} -u BORG_SANDBOX_CMD '
                 f'-u BORG_INNER_PATH PATH="$BORG_INNER_PATH" {q(bash)} -c "$BORG_SANDBOX_CMD"')
    script = "\n".join(lines)
    return [unshare, "--user", "--map-root-user", "--mount", "--pid", "--fork", "--kill-child",
            "--mount-proc", "--propagation", "private", bash, "-c", script]


@lru_cache(maxsize=None)
def available_backend() -> Optional[str]:
    """Probe once per process: the first backend that can actually run,
    exercised on a throwaway workspace (never the caller's cwd)."""
    import tempfile
    for name in ("bwrap", "unshare"):
        if not system_tool(name):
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


def store_refusal(workspace: Path, store: Optional[Path]) -> Optional[str]:
    """The mission settings and budget grants lie beside the store. A store
    directly inside the workspace puts them in the workspace root, where a
    drone's shell could write or create them; they cannot be hidden there."""
    if not store:
        return None
    ws = os.path.realpath(workspace)
    if os.path.realpath(store) == ws or os.path.dirname(os.path.realpath(store)) == ws \
            or os.path.realpath(Path(store).parent) == ws:
        return (f"the mission store {store} lies directly in the drone workspace {workspace}, so drones could write "
                "the budget files beside it; use another BORG_SWARM_DIR or another workspace")
    path = Path(os.path.abspath(store))
    if any(p.is_symlink() and Path(ws) in Path(os.path.realpath(p.parent), p.name).parents
           for p in (path, *path.parents)):
        return (f"the path of the mission store {store} goes through a symbolic link inside the drone workspace "
                f"{workspace}, which a drone could point elsewhere; use the real path")
    return None


def install_refusal(workspace: Path) -> Optional[str]:
    """Workspaces the sandbox will not give a drone: one that overlaps this
    install (a drone could rewrite the sandbox, and the next contained
    command would run uncontained), and the operator's home, the filesystem
    root or a shared temp root (everything they hold would be writable)."""
    workspace = Path(os.path.realpath(workspace))
    install = Path(os.path.realpath(INSTALL_ROOT))
    if _under(install, workspace) or _under(workspace, install):
        return (f"the drone workspace {workspace} overlaps the Collective install running the sandbox "
                f"({install}); a drone could rewrite the sandbox. Run drones on a separate checkout "
                "(for example `git worktree add ../the-collective-dev`) or run the Collective from another install.")
    home = Path(os.path.realpath(os.path.expanduser("~")))
    if workspace == Path("/") or _under(home, workspace):
        return f"the drone workspace {workspace} is or contains your home directory; give drones a project directory"
    for h in HIDE_ALWAYS:
        hp = Path(os.path.realpath(h))
        if workspace == hp or (h == "/run/user" and _under(workspace, hp)):
            return f"the drone workspace {workspace} is a shared system directory; give drones a project directory"
    if _under(workspace, Path("/dev")):  # the sandbox gives the command a /dev of its own
        return f"the drone workspace {workspace} is a shared system directory; give drones a project directory"
    return None


def build(backend: str, command: str, workspace: Path, hide: Iterable[Optional[Path]],
          env: Optional[dict] = None) -> tuple[list[str], dict]:
    workspace = Path(os.path.realpath(workspace))
    why = install_refusal(workspace)
    if why:
        raise SandboxRefused(why)
    home = Path(os.path.expanduser("~"))
    hidden = _dedupe([home, *hide])
    env = dict(env if env is not None else os.environ)
    if backend == "bwrap":
        argv = bwrap_argv(command, workspace, hidden)
        argv[0] = system_tool("bwrap") or argv[0]
        return argv, env
    if backend == "unshare":
        env["BORG_SANDBOX_CMD"] = command
        env["BORG_INNER_PATH"] = env.get("PATH", SAFE_PATH)
        env["PATH"] = SAFE_PATH  # the launcher script's own helpers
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

# One literal name directly under /tmp: no slash, variable, glob or "..".
_SCRATCH_RM = _re.compile(
    r"rm(?=((?:[ \t]+(?:-[rRfv]+|--recursive|--force))+(?:[ \t]+--)?)"
    r"((?:[ \t]+/tmp/\.?[A-Za-z0-9_][A-Za-z0-9._-]*)+)"
    r"(?:[ \t]+2>[ \t]?/dev/null)?[ \t]*(?:;|&&|\|\||\n|\Z))")
# With a mount on /tmp the names there would be someone else's files.
_REMOUNTS = _re.compile(r"\b(?:u?mount|unshare|nsenter|chroot|pivot_root|bwrap|fusermount\w*)\b")


@lru_cache(maxsize=None)
def _scratch_rm() -> Optional[str]:
    """This host's rm, if it refuses an argument that is a mount point."""
    rm = system_tool("rm")
    opts = ["--preserve-root=all", "--one-file-system"]
    try:
        ok = rm and subprocess.run([rm, *opts, "--version"], env={"PATH": SAFE_PATH}, stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    return " ".join([shlex.quote(rm), *opts]) if ok else None


def _command_starts(command: str) -> Iterable[int]:
    """Where a command plainly begins: at the start, or after an unquoted
    `;`, `&`, `|` or newline. Ends at the first thing it cannot read simply
    (round and curly brackets, where such text can be data that is run
    later, here-documents, comments, such expansions inside quotes)."""
    i, start = 0, True
    while i < len(command):
        c = command[i]
        if c in " \t":
            i += 1
            continue
        if start:
            yield i
        start = False
        if c == "\\":
            i += 2
        elif c == "'":
            i = command.find("'", i + 1) + 1
            if not i:
                return
        elif c == '"':
            m = _re.compile(r'"(?:[^"\\`$]|\\.|\$(?![({\[]))*"', _re.S).match(command, i)
            if not m:
                return
            i = m.end()
        elif c in "`(){}" or command.startswith(("<<", "$'", "$["), i) or (c == "#" and (not i or command[i - 1] in " \t\n;&|()")):
            return
        else:
            start = c in ";\n" or (c in "&|" and command[i - 1:i] not in ("<", ">"))  # `>&rm` names a file
            i += 1


def scratch_cleanup(command: str, workspace: Path) -> tuple[str, str]:
    """(the command to run, the command to judge). In the sandbox /tmp is a
    private tmpfs, new for every command, so `rm -rf /tmp/NAME` can delete
    nothing but the drone's own scratch files. Exactly that form is taken out
    of what the gate judges; everything else, the rest of the same command
    included, is judged as before. Only for sandboxed commands."""
    tmp = os.path.realpath("/tmp")
    if "/tmp/" not in command or "\\\n" in command or tmp != "/tmp" or _REMOUNTS.search(command):
        return command, command
    ws = Path(os.path.realpath(workspace))
    inside = f"/tmp/{ws.parts[2]}" if _under(ws, Path(tmp)) and len(ws.parts) > 2 else None
    run, judged, last = [], [], 0
    for at in _command_starts(command):
        m = _SCRATCH_RM.match(command, at)
        if not m or (inside and inside in m[2].split()):
            continue
        rm = _scratch_rm()
        if rm is None:
            return command, command
        run += [command[last:at], rm]  # by its path: not a function or a planted `rm`
        judged += [command[last:at], ":"]
        run.append(m[1] + m[2])
        last = m.end(2)
    return "".join(run) + command[last:], "".join(judged) + command[last:]


SECRET_ENV = _re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|PWD$|_PAT$|PASS$|CREDENTIAL|AUTH|COOKIE|SESSION|WEBHOOK"
                         r"|DSN|DATABASE_URL|KUBECONFIG|ASKPASS|JWT|PRIVATE|CERT|SIGNING)", _re.I)
# Any userinfo in a URL: user:pass@, :pass@ and token@ alike.
URL_WITH_USERINFO = _re.compile(r"://[^/\s@]+@")

# What a contained command may inherit. An allowlist, because credentials
# hide under names no denylist can predict (MYSQL_PWD, GITHUB_PAT, REDIS_URL).
ENV_ALLOW = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "COLORTERM", "TZ", "LANG", "LANGUAGE",
    "NO_COLOR", "FORCE_COLOR", "CI", "TMPDIR", "EDITOR", "PAGER",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    "CC", "CXX", "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "PKG_CONFIG_PATH", "MAKEFLAGS",
    "JAVA_HOME", "GOFLAGS", "GOOS", "GOARCH", "CARGO_TARGET_DIR", "RUSTFLAGS",
    "VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED",
    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
    "BORG_SWARM_ID", "BORG_TASK_ID",
})
ENV_ALLOW_PREFIX = ("LC_",)


def scrubbed_env(base: Optional[dict] = None) -> dict:
    """The environment a contained command gets: an allowlist (plus names
    the operator lists in BORG_SANDBOX_ENV), never anything that looks like
    a credential, and no URL carrying userinfo."""
    src = dict(os.environ if base is None else base)
    extra = set((src.get("BORG_SANDBOX_ENV") or "").split())
    env = {}
    for k, v in src.items():
        if not (k in ENV_ALLOW or k in extra or k.startswith(ENV_ALLOW_PREFIX)):
            continue
        # Names on the allowlist are known not to be credentials (SSL_CERT_FILE,
        # GIT_AUTHOR_NAME); only prefix matches are screened by the denylist.
        if k not in ENV_ALLOW and k not in extra and SECRET_ENV.search(k):
            continue
        if URL_WITH_USERINFO.search(v):
            continue
        env[k] = v
    env["BORG_DRONE"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _die_with_parent() -> None:
    """In the launcher child: if whoever started it dies (an abort that kills
    only the caller), the kernel kills the launcher, and with it the whole
    contained tree (unshare --kill-child; bwrap --die-with-parent)."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(1, 9, 0, 0, 0)  # PR_SET_PDEATHSIG, SIGKILL
    except Exception:  # not Linux: the process group is still killed on timeout and on signals
        pass


def run_argv(argv: list, cwd: str, env: dict, timeout: Optional[float] = None, capture: bool = False,
             stdin=None):
    """Run a launcher in its own process group, so a timeout kills the whole
    contained tree, not just the launcher. Returns (returncode or None on
    timeout, stdout, stderr)."""
    import signal
    proc = subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=True, stdin=stdin,
                            preexec_fn=_die_with_parent,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err
    except BaseException as exc:
        if not isinstance(exc, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            raise
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            try:
                proc.wait(timeout=3)
                break
            except subprocess.TimeoutExpired:
                continue
        try:
            out, err = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            out, err = b"", b""
        return None, out, err


def _index_gitlinks(git_dir: Path) -> set:
    """Paths of gitlink (submodule) entries in a git index, read directly:
    running git on a drone-touched repo is exactly what must not happen."""
    import struct
    try:
        data = (git_dir / "index").read_bytes()
    except OSError:
        return set()
    if len(data) < 12 or data[:4] != b"DIRC":
        return set()
    version, count = struct.unpack(">II", data[4:12])
    try:
        cfg = (git_dir / "config").read_text(errors="replace").lower()
    except OSError:
        cfg = ""
    hlen = 32 if "objectformat = sha256" in cfg or "objectformat=sha256" in cfg else 20
    out: set = set()
    pos, prev = 12, b""
    try:
        for _ in range(count):
            start = pos
            mode = struct.unpack(">I", data[pos + 24:pos + 28])[0]
            pos += 40 + hlen
            flags = struct.unpack(">H", data[pos:pos + 2])[0]
            pos += 2
            if version >= 3 and flags & 0x4000:
                pos += 2
            if version == 4:
                b = data[pos]  # git's offset varint (varint.c)
                pos += 1
                strip = b & 0x7F
                while b & 0x80:
                    b = data[pos]
                    pos += 1
                    strip = ((strip + 1) << 7) + (b & 0x7F)
                end = data.index(b"\0", pos)
                name = prev[:len(prev) - strip] + data[pos:end]
                pos = end + 1
            else:
                end = data.index(b"\0", pos)
                name = data[pos:end]
                pos = start + ((end - start) // 8 + 1) * 8
            prev = name
            if mode >> 12 == 0o16:  # 0160000: gitlink
                out.add(name.decode("utf-8", "replace"))
    except (IndexError, ValueError, struct.error):
        return out
    return out


def _sub_git_fingerprint(path: Path) -> str:
    """What host git would read from a nested repository's own git dir."""
    import hashlib
    h = hashlib.sha256()
    g = path / ".git"
    if g.is_file():
        try:
            h.update(b"file:" + g.read_bytes()[:4096])
        except OSError:
            pass
    elif g.is_dir():
        for rel in ("config", "config.worktree", "commondir"):
            try:
                h.update(rel.encode() + b":" + (g / rel).read_bytes()[:65536])
            except OSError:
                h.update(rel.encode() + b":-")
        try:
            h.update(b"hooks:" + "|".join(sorted(os.listdir(g / "hooks"))).encode())
        except OSError:
            pass
    else:
        return ""
    return h.hexdigest()


def git_snapshot(workspace: Path) -> dict:
    """The git metadata a contained command must leave as it found it.
    Missing control directories are created first (empty) so the sandbox can
    make them read-only: a drone cannot add hooks to a repo that had none."""
    ws = Path(workspace)
    git = ws / ".git"
    snap = {"git": git.is_dir() and not git.is_symlink(), "gitfile": git.is_file(), "commondir": False,
            "gitlinks": {}}
    if snap["git"]:
        for d in ("hooks", "info", "modules", "worktrees"):
            try:
                (git / d).mkdir(exist_ok=True)
            except OSError:
                pass
        snap["commondir"] = (git / "commondir").exists()
        for p in _index_gitlinks(git):
            snap["gitlinks"][p] = _sub_git_fingerprint(ws / p)
    return snap


def _quarantine(path: Path) -> str:
    import time as _time
    dest = path.with_name(f"{path.name}.quarantined-by-borg-{int(_time.time())}")
    os.rename(path, dest)
    return str(dest)


def git_guard(workspace: Path, before: dict) -> list:
    """After a contained command: find git metadata the drone planted that
    host git would run code from, move it aside, and say what was done.
    Covers a new or replaced repository at the workspace root, a commondir
    redirect, and nested repositories registered as gitlinks (host
    `git status` and `git diff` descend into those)."""
    ws = Path(workspace)
    git = ws / ".git"
    notes = []
    try:
        if not before["git"] and not before["gitfile"] and (git.exists() or git.is_symlink()):
            notes.append(f"a new repository appeared at the workspace root; moved to {_quarantine(git)}")
            return notes
        if before["git"]:
            cd = git / "commondir"
            if not before["commondir"] and (cd.exists() or cd.is_symlink()):
                notes.append(f"a commondir redirect appeared in .git; moved to {_quarantine(cd)}")
            for p in _index_gitlinks(git):
                sub_ = ws / p
                fp = _sub_git_fingerprint(sub_)
                if fp and before["gitlinks"].get(p) != fp:
                    notes.append(f"nested repository {p} (a gitlink) is new or changed; its git dir moved to "
                                 f"{_quarantine(sub_ / '.git')}")
    except OSError as exc:
        notes.append(f"git metadata check failed ({exc}); inspect the workspace before running git there")
    return notes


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
    out += [install / "index", install / "vault", *authority_hidden_paths()]
    return [p for p in _dedupe(out) if p.is_dir()]


def run_contained(command: str, workspace: Path, extra_hide: Iterable[Path] = (), setting: Optional[str] = None,
                  timeout: Optional[float] = None) -> int:
    """Run one command in the sandbox, inheriting stdio (the CLI path)."""
    store = os.environ.get("BORG_SWARM_DIR")
    why = store_refusal(workspace, Path(store) if store else None)
    if why:
        print(f"borg-sandbox: refused: {why}", file=sys.stderr)
        return 126
    # The budget files beside the store: outside the workspace they are read-only.
    if store and Path(os.path.realpath(workspace)) in Path(os.path.realpath(store)).parent.parents:
        extra_hide = [*extra_hide, Path(os.path.realpath(store)).parent]
    mode, backend = mode_for(setting)
    if mode == "disabled":
        print("borg-sandbox: no sandbox backend (bubblewrap or unprivileged user namespaces) on this host; "
              "refusing to run unconfined (operator opt-out: BORG_SANDBOX=off)", file=sys.stderr)
        return 126
    base = dict(os.environ)
    if base.get("BORG_CALLER_PATH"):  # the launcher ran with a fixed PATH; the command gets the caller's
        base["PATH"] = base.pop("BORG_CALLER_PATH")
    env = scrubbed_env(base)
    before = git_snapshot(workspace)  # first: it creates missing control dirs the sandbox then protects
    if mode == "off":
        argv = ["bash", "-c", command]
    else:
        try:
            argv, env = build(backend, command, workspace, [*collective_hidden_paths(), *extra_hide], env)
        except SandboxRefused as exc:
            print(f"borg-sandbox: refused: {exc}", file=sys.stderr)
            return 126
    rc, _out, _err = run_argv(argv, str(workspace), env, timeout)
    notes = git_guard(workspace, before)
    for n in notes:
        print(f"borg-sandbox: git safety: {n}", file=sys.stderr)
    if notes:
        return 125
    return 124 if rc is None else rc


def _authority_allows_sandbox_off() -> bool:
    """Ask the daemon, through this install's brain (which checks the
    socket's owner); anything but a clear yes is no."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("_borg_brain", str(INSTALL_ROOT / "brain" / "brain.py"))
        brain = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(brain)
        return brain.authority_switch_on("sandboxOff") is True
    except Exception:
        return False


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
    if setting == "off" and os.path.lexists(AUTHORITY_CONFIG) and not _authority_allows_sandbox_off():
        # Enforced authorization: the opt-out counts only while a person
        # switched it on at the daemon (`brain authority switch sandboxOff on`).
        print("borg-sandbox: BORG_SANDBOX=off is not honoured: authorization is enforced and no person switched "
              "sandboxOff on at the authorization service; running contained", file=sys.stderr)
        setting = None
    if a.probe:
        mode, backend = mode_for(setting)
        print(f"{mode} {backend or '-'}")
        return 0 if mode == "sandbox" else 1
    ws = Path(os.path.realpath(a.workspace))
    if not ws.is_dir():
        print(f"borg-sandbox: workspace {ws} is not a directory", file=sys.stderr)
        return 2
    import signal

    def _stop(signum, _frame):  # an abort of the launcher ends the contained tree too
        raise SystemExit(128 + signum)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _stop)
    return run_contained(a.command, ws, [Path(h) for h in a.hide], setting, a.timeout)


if __name__ == "__main__":
    import sys
    raise SystemExit(main())
