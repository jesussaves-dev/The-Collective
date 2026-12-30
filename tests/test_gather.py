"""M5 command-center terminal: golden renders (G5.1), pty resize/quit and
redraw-on-event-only (G5.2), sentinel/recall-strip safety (G5.3), and
zero-write presentation (G5.4) over disposable fixture roots."""
import hashlib
import io
import json
import os
import re
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness.gather import build_view, render_frame, run_gather
from harness.sessions import SessionStore
from harness.swarm import SwarmStore, SwarmStoreError

REPO = Path(__file__).resolve().parents[1]
SENTINEL = "SENTINEL-XYZ"

GOLDEN_80x24 = [
    "  UNIMATRIX COMMAND CENTER  projects/alpha/operation-x.md",
    "  !! APPROVAL BLOCKED: 1 task(s) — Delete the production vault now",
    "  HUB ♛ QUEEN ── ♛ QUEEN×1 ── ◎ GAT×1 ── ⬣ BLD×1",
    "BUDGET ███████░░░░░░░░░ 5/12 disp · conc 3/3 · fail 0/4",
    "POOLS GAT █░░░2/3 · BLD █░░░3/4 · VER █░░░2/3* · COR ████0/2 · *verification pro",
    "  ◎ GATHER  running 1 · done 1",
    "    ✓ ◎ Scout the vault layout",
    "    ▶ ◈ Analyse budget burn",
    "  ⬣ BUILD  running 1 · pending 1",
    "    ○ ⚒ Patch the lock path",
    "    ▶ ⬣ Build the frame renderer",
    "  ◉ VERIFY  pending 1 · blocked-approval 1",
    "    ○ ◉ Audit the parity harness",
    "    ⚠ ◐ Delete the production vault now",
    "  GRAPH unimatrix projects",
    "  alpha: enrolled/published · nodes 7",
    "  beta: enrolled/unpublished · nodes 3",
    "DECISIONS tail (seq 10)",
    "  #7 task_add",
    "  #8 task_add",
    "  #9 task_add",
    "  #10 task_add",
    "RECALL injected · budget 1500 · sha abc123def456 · sessions 1",
    "keys: q quit · r refresh · tab focus · 1/2/3 lanes · g graph · c collective · a",
]


def build_fixture(root: Path):
    store = SwarmStore(root)
    store.init_swarm("fixture goal", objective="projects/alpha/operation-x.md")
    waves = [store.add_wave("Wave One"), store.add_wave("Wave Two"),
             store.add_wave("Wave Three")]
    plan = [
        (waves[0], "t-gat", "gatherer", "Scout the vault layout"),
        (waves[0], "t-ana", "analyst", "Analyse budget burn"),
        (waves[0], "t-mec", "mechanic", "Patch the lock path"),
        (waves[1], "t-bld", "builder", "Build the frame renderer"),
        (waves[1], "t-aud", "auditor", "Audit the parity harness"),
        (waves[1], "t-sen", "sentinel", "Delete the production vault now"),
        (waves[2], "t-queen", "queen", "Queen synthesis pass"),
    ]
    for wave, tid, role, title in plan:
        store.add_task(wave, {"id": tid, "role": role, "title": title})
    # Fixture shortcut: set statuses / in-flight / pools directly (the
    # rendered contract is the persisted state shape, not transitions).
    state = json.loads(store.path.read_text(encoding="utf-8"))
    statuses = {"t-gat": "done", "t-ana": "running", "t-mec": "pending",
                "t-bld": "running", "t-aud": "pending",
                "t-sen": "blocked-approval", "t-queen": "running"}
    for wave in state["waves"]:
        for task in wave["tasks"]:
            task["status"] = statuses[task["id"]]
    state["in_flight"] = [
        {"reservation_id": "r1", "kind": "gather", "pool": "gather",
         "agent": "scout", "role": "gatherer", "model": "m",
         "task_id": "t-ana", "seq": 1, "started_at_ms": 1,
         "provider_started": True},
        {"reservation_id": "r2", "kind": "build", "pool": "build",
         "agent": "task", "role": "builder", "model": "m",
         "task_id": "t-bld", "seq": 2, "started_at_ms": 2,
         "provider_started": True},
        {"reservation_id": "r3", "kind": "verification", "pool": "verification",
         "agent": "queen", "role": "queen", "model": "m",
         "task_id": "t-queen", "seq": 3, "started_at_ms": 3,
         "provider_started": False},
    ]
    state["dispatches_used"] = 5
    state["pools"] = {"gather": 2, "build": 3, "verification": 2,
                      "corrections": 0}
    store.path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n",
                          encoding="utf-8")

    db = root / "index" / "brain.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE graph_enrollment (project TEXT PRIMARY KEY,"
                " graph_on INT, unimatrix_on INT, updated TEXT)")
    con.execute("CREATE TABLE graph_notes (path TEXT PRIMARY KEY, hash TEXT)")
    con.executemany("INSERT INTO graph_enrollment VALUES (?,?,?,?)",
                    [("alpha", 1, 1, "2026-01-01"),
                     ("beta", 1, 0, "2026-01-01")])
    con.executemany("INSERT INTO graph_notes VALUES (?,?)",
                    [(f"projects/alpha/n{i}.md", "h") for i in range(7)]
                    + [(f"projects/beta/n{i}.md", "h") for i in range(3)])
    con.commit()
    con.close()

    sess = SessionStore(root)
    sess.append("s1", {"type": "compaction",
                       "summary": f"summary {SENTINEL}",
                       "preserveData": {"unimatrix.objective":
                                        "projects/alpha/operation-x.md"}})
    sess.append("s1", {"type": "recall", "customType": "collective.recall",
                       "content": f"vault text {SENTINEL} password: hunter2",
                       "details": {"budget": 1500,
                                   "sha": "abc123def4567890"}})
    vault = root / "vault"
    vault.mkdir(exist_ok=True)
    (vault / "note.md").write_text(
        f"---\ntitle: Note\n---\npassword: {SENTINEL}\n", encoding="utf-8")


def manifest(root: Path):
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            out[str(path.relative_to(root))] = hashlib.sha256(
                path.read_bytes()).hexdigest()
    return out


class GatherCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        build_fixture(self.root)


class GoldenTests(GatherCase):
    def test_golden_80x24_no_color_exact(self):
        frame = render_frame(build_view(self.root), 80, 24, color=False)
        self.assertEqual([line.rstrip() for line in frame], GOLDEN_80x24)

    def test_dimensions_and_contents_both_modes(self):
        view = build_view(self.root)
        for width, height in ((80, 24), (160, 48)):
            for color in (False, True):
                frame = render_frame(view, width, height, color=color)
                self.assertEqual(len(frame), height)
                stripped = [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in frame]
                for line in stripped:
                    self.assertEqual(len(line), width)
                blob = "\n".join(stripped)
                for needle in ("♛ QUEEN", "◎", "⚒", "◈", "⬣", "◉", "◐",
                               "GATHER", "BUILD", "VERIFY",
                               "5/12", "conc 3/3",
                               "APPROVAL BLOCKED",
                               "projects/alpha/operation-x.md",
                               "alpha: enrolled/published · nodes 7",
                               "RECALL injected · budget 1500 · sha abc123def456"):
                    self.assertIn(needle, blob, (width, height, color, needle))
                if not color:
                    self.assertNotIn("\x1b", blob)
                else:
                    self.assertIn("\x1b[", "\n".join(frame))

    def test_every_role_glyph_present(self):
        blob = "\n".join(render_frame(build_view(self.root), 160, 48))
        for glyph in ("♛", "◎", "⚒", "◈", "⬣", "◉", "◐"):
            self.assertIn(glyph, blob)

    def test_sentinel_never_rendered(self):
        view = build_view(self.root)
        for width, height in ((80, 24), (160, 48)):
            for color in (False, True):
                blob = "\n".join(render_frame(view, width, height, color=color))
                self.assertNotIn(SENTINEL, blob)
                self.assertNotIn("hunter2", blob)
                self.assertNotIn("summary", blob)

    def test_approval_indicator_in_no_color(self):
        blob = "\n".join(render_frame(build_view(self.root), 80, 24))
        self.assertIn("!! APPROVAL BLOCKED: 1 task(s)", blob)


class ZeroWriteTests(GatherCase):
    def test_rendering_writes_nothing(self):
        before = manifest(self.root)
        for _ in range(3):
            build_view(self.root)
            render_frame(build_view(self.root), 80, 24, color=True)
        self.assertEqual(manifest(self.root), before)

    def test_once_subprocess_writes_nothing(self):
        before = manifest(self.root)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("BRAIN_", "UNIMATRIX_"))}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        r = subprocess.run(
            [sys.executable, "-m", "harness.cli", "gather",
             "--root", str(self.root), "--once"],
            cwd=REPO, env=env, text=True, capture_output=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("UNIMATRIX COMMAND CENTER", r.stdout)
        self.assertNotIn("\x1b", r.stdout)  # pipe: plain frame
        self.assertEqual(manifest(self.root), before)

    def test_missing_store_creates_nothing(self):
        empty = Path(self.tmp.name) / "empty-root"
        empty.mkdir()
        state = SwarmStore(empty).read_snapshot()
        self.assertEqual(state["swarm_id"], "swarm-uninitialized")
        view = build_view(empty)
        frame = render_frame(view, 80, 24)
        self.assertIn("no index db", "\n".join(frame))
        self.assertEqual(list(empty.iterdir()), [])

    def test_read_snapshot_corrupt_fails_closed(self):
        store = SwarmStore(self.root)
        store.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(SwarmStoreError):
            store.read_snapshot()


class PtySmokeTests(GatherCase):
    def test_pty_resize_idle_and_quit(self):
        import fcntl
        import pty
        import struct
        import termios as termios_mod

        master, slave = pty.openpty()
        self._last_slave = slave
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        fcntl.ioctl(slave, termios_mod.TIOCSWINSZ,
                    struct.pack("HHHH", 24, 80, 0, 0))
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("BRAIN_", "UNIMATRIX_", "NO_COLOR"))}
        env["TERM"] = "xterm-256color"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-m", "harness.cli", "gather",
             "--root", str(self.root)],
            stdin=slave, stdout=slave, stderr=subprocess.STDOUT,
            cwd=REPO, env=env, start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())

        def drain(seconds):
            buf = b""
            end = time.time() + seconds
            while time.time() < end:
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk
            return buf

        first = drain(3.0)
        self.assertIn(b"\x1b[?1049h", first)          # alt-screen enter
        self.assertIn(b"UNIMATRIX COMMAND CENTER", first)
        self.assertEqual(first.count(b"\x1b[H"), 1)   # exactly one frame

        idle = drain(0.8)                              # G5.2: no idle redraws
        self.assertEqual(idle.count(b"\x1b[H"), 0, idle[:200])

        fcntl.ioctl(slave, termios_mod.TIOCSWINSZ,
                    struct.pack("HHHH", 40, 120, 0, 0))
        os.kill(proc.pid, signal.SIGWINCH)
        resized = drain(3.0)
        self.assertEqual(resized.count(b"\x1b[H"), 1)
        plain = re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", resized)
        widths = {len(line.decode("utf-8", "ignore"))
                  for line in plain.split(b"\r\n") if line.strip()}
        self.assertIn(120, widths)

        os.write(master, b"q")
        self.assertEqual(proc.wait(timeout=5), 0)
        tail = drain(0.5)
        self.assertIn(b"\x1b[?1049l", resized + tail)  # clean restore


class HardeningTests(GatherCase):
    def test_escape_injection_sanitized(self):
        # Crafted ESC/OSC/control bytes in store strings must never reach
        # the terminal verbatim (colour, NO_COLOR, or piped).
        store = SwarmStore(self.root)
        state = json.loads(store.path.read_text(encoding="utf-8"))
        state["waves"][0]["tasks"][0]["title"] = "Bad\x1b[2J\x1b]52;c forged \a title\nnext"
        state["objective"] = "obj\x1b[31mRED"
        state["halt_reason"] = "halt\x07reason"
        store.path.write_text(json.dumps(state), encoding="utf-8")
        view = build_view(self.root)
        for color in (False, True):
            frame = render_frame(view, 80, 24, color=color)
            blob = "\n".join(frame)
            self.assertNotIn("\x1b[2J", blob)
            self.assertNotIn("\x1b]52", blob)
            self.assertNotIn("\x07", blob)
            self.assertNotIn("31mRED\x1b[0m", blob.replace("\x1b[0m", ""))
            plain = re.sub(r"\x1b\[[0-9;]*m", "", blob)
            self.assertIn("Bad?[2J?]52;c forge", plain)
            self.assertIn("obj?[31mRED", plain)
            for line in plain.splitlines():
                self.assertEqual(len(line), 80)

    def test_malformed_session_shapes_do_not_crash(self):
        sess = SessionStore(self.root)
        sess.append("s2", {"type": "compaction", "summary": "x",
                           "preserveData": "not-a-dict"})
        sess.append("s2", {"type": "recall", "customType": "collective.recall",
                           "content": "c", "details": "not-a-dict"})
        view = build_view(self.root, session_id="s2")
        self.assertEqual(view["recall"]["status"], "injected")
        self.assertIsNone(view["recall"]["budget"])
        # Deeply nested JSON line: load must fail closed, not crash view.
        deep = self.root / "sessions" / "s3.jsonl"
        deep.write_text('{"type": "recall", "x": ' + "[" * 5000 + "]" * 5000
                        + "}\n", encoding="utf-8")
        view = build_view(self.root, session_id="s3")
        self.assertEqual(view["recall"]["status"], "none")

    def test_recall_budget_sha_allowlist(self):
        sess = SessionStore(self.root)
        sess.append("s4", {"type": "recall", "customType": "collective.recall",
                           "content": "c",
                           "details": {"budget": SENTINEL,
                                       "sha": "SENTINEL-XYZ"}})
        view = build_view(self.root, session_id="s4")
        self.assertIsNone(view["recall"]["budget"])
        self.assertIsNone(view["recall"]["sha"])
        blob = "\n".join(render_frame(view, 80, 24))
        self.assertNotIn(SENTINEL, blob)

    def test_wal_db_zero_write_and_visible(self):
        walroot = Path(self.tmp.name) / "walroot"
        build_fixture(walroot)
        db = walroot / "index" / "brain.db"
        con = sqlite3.connect(db)
        self.assertEqual(con.execute("PRAGMA journal_mode=WAL").fetchone()[0],
                         "wal")
        con.execute("INSERT INTO graph_enrollment VALUES ('gamma',1,0,'2026-01-01')")
        con.commit()  # stays in -wal until checkpoint
        before = manifest(walroot)
        view = build_view(walroot)
        # Compare while the writer connection is still open: closing it
        # would itself checkpoint (a write by the test, not the view).
        self.assertEqual(manifest(walroot), before)  # no sidecar writes in root
        con.close()
        slugs = {p["slug"] for p in view["graph"]["projects"]}
        self.assertIn("gamma", slugs)  # wal content was read via the copy

    def test_db_symlink_refused(self):
        target = Path(self.tmp.name) / "elsewhere.db"
        shutil.copy(self.root / "index" / "brain.db", target)
        linkroot = Path(self.tmp.name) / "linkroot"
        (linkroot / "index").mkdir(parents=True)
        (linkroot / "index" / "brain.db").symlink_to(target)
        view = build_view(linkroot)
        self.assertEqual(view["graph"]["projects"], [])
        self.assertIn("symlink", view["graph"]["note"])


class PtySignalTests(GatherCase):
    def _spawn(self, stdin_slave=True):
        import fcntl
        import pty
        import struct
        import termios as termios_mod

        master, slave = pty.openpty()
        self._last_slave = slave
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        fcntl.ioctl(slave, termios_mod.TIOCSWINSZ,
                    struct.pack("HHHH", 24, 80, 0, 0))
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("BRAIN_", "UNIMATRIX_", "NO_COLOR"))}
        env["TERM"] = "xterm-256color"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-m", "harness.cli", "gather",
             "--root", str(self.root)],
            stdin=slave if stdin_slave else subprocess.DEVNULL,
            stdout=slave, stderr=subprocess.STDOUT,
            cwd=REPO, env=env, start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return proc, master

    @staticmethod
    def _drain(master, seconds):
        buf = b""
        end = time.time() + seconds
        while time.time() < end:
            ready, _, _ = select.select([master], [], [], 0.1)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
        return buf

    def test_signature_watches_fallback_session(self):
        from harness.gather import _signature
        before = _signature(self.root, "no-such-session", None)
        SessionStore(self.root).append("s1", {"type": "user",
                                              "content": "newer"})
        self.assertNotEqual(_signature(self.root, "no-such-session", None),
                            before)

    def test_ss3_function_key_does_not_quit(self):
        proc, master = self._spawn()
        self._drain(master, 1.5)
        os.write(master, b"\x1bOQ")  # xterm F2 (SS3): final byte Q != quit
        self._drain(master, 0.8)
        self.assertIsNone(proc.poll())
        os.write(master, b"q")
        self.assertEqual(proc.wait(timeout=5), 0)

    def test_escape_string_introducers_do_not_quit(self):
        proc, master = self._spawn()
        self._drain(master, 1.5)
        os.write(master, b"\x1bPq\x1b\\")    # DCS string carrying 'q'
        os.write(master, b"\xc2\x9bQ")       # 8-bit CSI, final byte Q
        self._drain(master, 0.8)
        self.assertIsNone(proc.poll())
        os.write(master, b"q")
        self.assertEqual(proc.wait(timeout=5), 0)

    def test_cbreak_gap_restores_termios(self):
        # Fatal signal landing inside setcbreak must still restore termios.
        import termios as termios_mod

        proc, _master = self._spawn()
        slave = self._last_slave
        # _spawn already started a gather proc; kill it and reuse its pty.
        proc.kill()
        proc.wait(timeout=5)
        saved = termios_mod.tcgetattr(slave)
        script = (
            "import sys, tty\n"
            "from pathlib import Path\n"
            "from harness.gather import run_gather\n"
            "orig = tty.setcbreak\n"
            "def boom(fd):\n"
            "    orig(fd)\n"
            "    raise SystemExit(143)\n"
            "tty.setcbreak = boom\n"
            f"sys.exit(run_gather(Path({str(self.root)!r})))\n")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("BRAIN_", "UNIMATRIX_", "NO_COLOR"))}
        env["TERM"] = "xterm-256color"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc2 = subprocess.Popen(
            [sys.executable, "-c", script], stdin=slave, stdout=slave,
            stderr=subprocess.STDOUT, cwd=REPO, env=env,
            start_new_session=True)
        self.assertEqual(proc2.wait(timeout=10), 143)
        restored = termios_mod.tcgetattr(slave)
        self.assertTrue(restored[3] & termios_mod.ICANON)
        self.assertTrue(restored[3] & termios_mod.ECHO)
        termios_mod.tcsetattr(slave, termios_mod.TCSADRAIN, saved)

    def test_sigterm_restores_terminal(self):
        proc, master = self._spawn()
        out = self._drain(master, 2.0)
        self.assertIn(b"UNIMATRIX COMMAND CENTER", out)
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=5), 128 + signal.SIGTERM)
        out += self._drain(master, 0.5)
        self.assertIn(b"\x1b[?1049l", out)

    def test_stdout_tty_stdin_redirected_prints_frame(self):
        proc, master = self._spawn(stdin_slave=False)
        out = self._drain(master, 3.0)
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertIn(b"UNIMATRIX COMMAND CENTER", out)
        self.assertNotIn(b"Traceback", out)


if __name__ == "__main__":
    unittest.main()
