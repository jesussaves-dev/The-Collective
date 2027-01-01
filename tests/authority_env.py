"""A real authorization daemon for tests: its own system user, a root-owned
configuration, a state directory only that user can open, and an "agent"
that runs as another uid (user ubuntu, uid 1000, or a test user).

Needs root (user creation, setpriv); tests skip without it. Users made here
are removed at the end of the session (see tests/test_authority.py)."""
import base64
import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "authority"))
import authority as A  # noqa: E402

# Unique per run (parallel runs on one host must not share or remove each
# other's users): AUTHORITY_TEST_SUFFIX names the run (the Node tests set it
# once for all their helper calls), else this process picks one.
SUFFIX = os.environ.get("AUTHORITY_TEST_SUFFIX") or f"{os.getpid() % 100000:05d}"
if not SUFFIX.isalnum() or len(SUFFIX) > 12:
    raise SystemExit("AUTHORITY_TEST_SUFFIX must be at most 12 letters or digits")
DAEMON_USER = f"cauth-t{SUFFIX}"
AGENT_USER = f"cagent-t{SUFFIX}"
HUMAN_USER = f"chuman-t{SUFFIX}"


def can_run():
    return os.geteuid() == 0 and shutil.which("setpriv") and shutil.which("useradd")


def ensure_user(name):
    try:
        return pwd.getpwnam(name)
    except KeyError:
        subprocess.run(["useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", name],
                       check=True, capture_output=True)
        return pwd.getpwnam(name)


def remove_user(name):
    try:
        pwd.getpwnam(name)
    except KeyError:
        return
    subprocess.run(["userdel", name], capture_output=True)


def as_user(name):
    u = pwd.getpwnam(name)
    return ["setpriv", f"--reuid={u.pw_uid}", f"--regid={u.pw_gid}", "--clear-groups"]


class Env:
    """One daemon with its configuration under a fresh root-owned directory."""

    def __init__(self, level=1, agent=None, human=None, queue=False):
        self.daemon = ensure_user(DAEMON_USER)
        self.agent = ensure_user(agent or AGENT_USER)
        self.human = ensure_user(human or HUMAN_USER)
        self.root = Path(tempfile.mkdtemp(prefix="authority-"))
        os.chmod(self.root, 0o755)
        self.run_dir = self.root / "run"
        self.state = self.root / "state"
        self.run_dir.mkdir()
        self.state.mkdir()
        os.chown(self.run_dir, self.daemon.pw_uid, self.daemon.pw_gid)
        os.chmod(self.run_dir, 0o755)
        os.chown(self.state, self.daemon.pw_uid, self.daemon.pw_gid)
        os.chmod(self.state, 0o700)
        self.socket = str(self.run_dir / "authority.sock")
        self.config = str(self.root / "authority.json")
        cfg = {"socket": self.socket, "daemonUser": DAEMON_USER, "stateDir": str(self.state)}
        self.queue = None
        if queue:
            # The stop queue (as setup.sh makes it): root-owned, sticky, anyone may add a file of their own.
            self.queue = self.root / "stops"
            self.queue.mkdir()
            os.chmod(self.queue, 0o1777)
            cfg["stopQueue"] = str(self.queue)
        if level == 2:
            cfg.update(humanUids=[self.human.pw_uid, 0], agentUids=[self.agent.pw_uid])
        self.write_config(cfg)
        self.proc = None
        self.secret = None

    def write_config(self, cfg, mode=0o644, owner=0):
        tmp = self.config + ".new"
        Path(tmp).write_text(json.dumps(cfg))
        os.chown(tmp, owner, 0)
        os.chmod(tmp, mode)
        os.replace(tmp, self.config)

    def enroll(self):
        r = subprocess.run(as_user(DAEMON_USER) + [sys.executable, "-I", str(REPO / "authority" / "authority.py"),
                                                    "enroll", "--config", self.config],
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        self.secret = r.stdout.split("secret=", 1)[1].split("&", 1)[0]
        return self

    def key(self):
        return base64.b32decode(self.secret + "=" * (-len(self.secret) % 8))

    def code(self, offset=0):
        return A.totp(self.key(), int(time.time() // A.STEP) + offset)

    def fresh_code(self):
        """A code for a time step no earlier test used: waits for the next
        step when this one's code was spent."""
        step = int(time.time() // A.STEP)
        if getattr(self, "_last_step", None) == step:
            time.sleep(A.STEP - time.time() % A.STEP + 0.2)
            step = int(time.time() // A.STEP)
        self._last_step = step
        return A.totp(self.key(), step)

    def start(self, detached=False):
        out = subprocess.DEVNULL if detached else subprocess.PIPE
        self.proc = subprocess.Popen(as_user(DAEMON_USER) + [sys.executable, "-I", str(REPO / "authority" / "authority.py"),
                                                             "serve", "--config", self.config],
                                     stdout=out, stderr=out, start_new_session=detached)
        deadline = time.time() + 15
        while time.time() < deadline:
            if os.path.exists(self.socket):
                try:
                    s = socket.socket(socket.AF_UNIX)
                    s.connect(self.socket)
                    s.close()
                    return self
                except OSError:
                    pass
            if self.proc.poll() is not None:
                raise RuntimeError(self.proc.stderr.read().decode() if self.proc.stderr else "daemon exited")
            time.sleep(0.05)
        raise RuntimeError("daemon did not start")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def close(self):
        self.stop()
        for p in getattr(self, "extra_procs", []):
            p.kill()
            p.wait(10)
        shutil.rmtree(self.root, ignore_errors=True)

    def cfg(self):
        cfg, why = A.load_config(self.config)
        assert cfg, why
        return cfg

    def call(self, msg):
        return A.call(self.cfg(), msg)

    def as_agent(self, code, timeout=60, env=None):
        """Run python `code` as the agent uid; returns CompletedProcess."""
        return subprocess.run(as_user(self.agent.pw_name) + [sys.executable, "-I", "-c", code],
                              capture_output=True, text=True, timeout=timeout, env=env or {"PATH": "/usr/bin:/bin"})


def _cli(argv):
    """For the Node tests (tests/test_authority_omp.mjs):
    up [--level N] [--no-daemon]  -> JSON {root, config, socket, secret, pid}
    down ROOT PID [--users]       -> stops the daemon, removes the directory (and the test users)."""
    import signal
    if argv[0] == "up":
        level = int(argv[argv.index("--level") + 1]) if "--level" in argv else 1
        e = Env(level=level, queue="--queue" in argv).enroll()
        if "--no-daemon" not in argv:
            e.start(detached=True)
        print(json.dumps({"root": str(e.root), "config": e.config, "socket": e.socket, "secret": e.secret,
                          "pid": e.proc.pid if e.proc else None}))
        return 0
    if argv[0] == "down":
        root, pid = argv[1], int(argv[2])
        if pid:
            try:
                os.killpg(pid, signal.SIGTERM)
            except OSError:
                pass
        if Path(root).name.startswith("authority-") and Path(root).parent == Path(tempfile.gettempdir()):
            shutil.rmtree(root, ignore_errors=True)
        if "--users" in argv:
            for name in (DAEMON_USER, AGENT_USER, HUMAN_USER):
                remove_user(name)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
