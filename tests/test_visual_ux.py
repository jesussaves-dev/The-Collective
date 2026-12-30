"""Regression tests for Unimatrix visual language, Markdown TUI, and UX features.

Covers:
- Borg Obsidian-Emerald 24-bit theme engine, NO_COLOR fallback, and escape sanitization.
- Isometric Borg Cube hero rendering across wide, standard, and compact viewports.
- Markdown TUI rendering (headings, inline styles, lists, quotes, tables, fenced code, diffs).
- Animated drone conduits, reduced-motion determinism, and live transmitting card.
- Wide dual-column Command Center, Sessions switcher, Settings, Help, and Slash command drawer.
- Real PTY end-to-end tests for slash commands, ^S session switching (with IXON disabled),
  and Borg Provider Station rendering.
"""
from __future__ import annotations

import io
import os
import pty
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness.gather import build_view, render_frame
from harness.markdown_tui import render_message, render_transmitting_card
from harness.sessions import SessionStore
from harness.setup import Station
from harness.theme import (
    BG_PANEL,
    Line,
    _clean,
    animated_conduit,
    cell_width,
    panel_box,
    progress_bar,
    render_borg_hero,
    split_columns,
)
from tests.test_gather import build_fixture

REPO = Path(__file__).resolve().parents[1]
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _strip(s: str) -> str:
    return ANSI_RE.sub("", s)


class ThemePrimitiveTests(unittest.TestCase):
    def test_clean_text_neutralizes_control_and_ansi_injections(self):
        dirty = "safe\x1b[31mred\x1b]0;title\x07\x9b2J\r\nok"
        cleaned = _clean(dirty)
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("\x07", cleaned)
        self.assertNotIn("\x9b", cleaned)
        self.assertNotIn("\r", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertIn("safe", cleaned)
        self.assertIn("ok", cleaned)

    def test_line_exact_width_and_no_color_purity(self):
        ln = Line(bg=BG_PANEL).add("▣ UNIMATRIX ", "1;38;2;46;242;150").add("subspace link", "38;2;56;217;232")
        plain = ln.render(40, color=False)
        self.assertNotIn("\x1b", plain)
        self.assertEqual(cell_width(plain), 40)

        colored = ln.render(40, color=True)
        self.assertIn("\x1b[", colored)
        self.assertIn("38;2;46;242;150", colored)
        self.assertEqual(cell_width(_strip(colored)), 40)

    def test_panel_box_and_split_columns_exact_geometry(self):
        body = [Line(bg=BG_PANEL).add("Drone status nominal")]
        for w in (24, 48, 80):
            boxed = panel_box("◈ STATUS", body, w, right_tag="LIVE")
            for ln in boxed:
                self.assertEqual(cell_width(_strip(ln.render(w, color=True))), w)
                self.assertEqual(cell_width(ln.render(w, color=False)), w)

        left = panel_box("LEFT", body, 36)
        right = panel_box("RIGHT", body, 36)
        merged = split_columns(left, right, 36, 36, gap=2)
        for ln in merged:
            self.assertEqual(cell_width(ln.render(74, color=False)), 74)

    def test_progress_bar_and_conduit_bounds_and_motion(self):
        for used, total in ((0, 10), (5, 10), (10, 10), (15, 10), (0, 0)):
            segs = progress_bar(used, total, 12)
            text = "".join(t for t, _ in segs)
            self.assertEqual(cell_width(text), 12)

        # Reduced motion produces deterministic conduits across phases
        r0 = "".join(t for t, _ in animated_conduit(10, phase=0, linked=True, reduced=True))
        r3 = "".join(t for t, _ in animated_conduit(10, phase=3, linked=True, reduced=True))
        self.assertEqual(r0, r3)

        # Live motion advances the pulse along the conduit
        l0 = "".join(t for t, _ in animated_conduit(10, phase=0, linked=True, reduced=False))
        l2 = "".join(t for t, _ in animated_conduit(10, phase=2, linked=True, reduced=False))
        self.assertNotEqual(l0, l2)

    def test_borg_hero_responsive_and_reduced_motion(self):
        for w, h in ((128, 36), (80, 24), (48, 16)):
            lines_p0 = render_borg_hero(w, h, model="opencode-go/glm-5.4", session="demo",
                                        drones_active=2, recall_status="injected",
                                        blocked_count=0, phase=0, reduced=False)
            self.assertLessEqual(len(lines_p0), h)
            for ln in lines_p0:
                self.assertEqual(cell_width(ln.render(w, color=False)), w)
                self.assertEqual(cell_width(_strip(ln.render(w, color=True))), w)

            # Reduced motion must be identical across phases
            rm0 = [ln.render(w, color=False) for ln in render_borg_hero(w, h, phase=0, reduced=True)]
            rm5 = [ln.render(w, color=False) for ln in render_borg_hero(w, h, phase=5, reduced=True)]
            self.assertEqual(rm0, rm5)


class MarkdownTuiTests(unittest.TestCase):
    SAMPLE_MD = """\
# Tactical Summary

Status is **nominal** with *subspace* sync and `turn_lock()` active. See [docs](https://example.org) and ~~old~~.

- Gather lane indexed 42 notes
- Build lane verified worktree isolation

1. Run targeted pytest
2. Verify visual alignment

> Readers remain lock-free so the command center never stalls.

| Lane | Active | Pool |
| --- | --- | --- |
| Gather | 1 | 2/3 |
| Build | 1 | 3/4 |

```python
@contextmanager
def turn_lock(self, session_id: str):
    # Reentrant session guard
    return session_id
```

```diff
- old_border = "+-+"
+ new_border = "┏━┓"
```
"""

    def test_markdown_blocks_render_cleanly_at_multiple_widths(self):
        for width in (54, 80, 128):
            lines = render_message("assistant", self.SAMPLE_MD, width)
            plain = [ln.render(width, color=False) for ln in lines]
            colored = [ln.render(width, color=True) for ln in lines]
            for p, c in zip(plain, colored):
                self.assertNotIn("\x1b", p)
                self.assertEqual(cell_width(p), width)
                self.assertEqual(cell_width(_strip(c)), width)
            blob = "\n".join(plain)
            self.assertIn("Tactical Summary", blob)
            self.assertIn("PYTHON", blob)
            self.assertIn("DIFF", blob)
            self.assertIn("def turn_lock", blob)
            self.assertIn("Gather", blob)
            self.assertIn("Readers remain lock-free", blob)

    def test_markdown_sanitizes_embedded_terminal_escapes(self):
        evil = "Hello \x1b[31mFAKE\x1b[0m\n```sh\necho \x1b]0;pwn\x07ok\n```"
        lines = render_message("assistant", evil, 80)
        for ln in lines:
            plain = ln.render(80, color=False)
            self.assertNotIn("\x1b", plain)
            self.assertNotIn("\x07", plain)

    def test_unclosed_code_fence_and_transmitting_card(self):
        partial = "Streaming code:\n```python\ndef partial(x):\n    return x + 1"
        lines = render_message("assistant", partial, 80, designation="Queen")
        blob = "\n".join(ln.render(80, color=False) for ln in lines)
        self.assertIn("QUEEN", blob)
        self.assertIn("PYTHON", blob)
        self.assertIn("return x + 1", blob)

        tx_live_0 = [ln.render(80, color=False) for ln in render_transmitting_card(80, "glm-5.4", phase=0, reduced=False)]
        tx_live_1 = [ln.render(80, color=False) for ln in render_transmitting_card(80, "glm-5.4", phase=1, reduced=False)]
        self.assertNotEqual(tx_live_0, tx_live_1)

        tx_red_0 = [ln.render(80, color=False) for ln in render_transmitting_card(80, "glm-5.4", phase=0, reduced=True)]
        tx_red_2 = [ln.render(80, color=False) for ln in render_transmitting_card(80, "glm-5.4", phase=2, reduced=True)]
        self.assertEqual(tx_red_0, tx_red_2)


class ConsoleViewsAndSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        build_fixture(self.root)

    def test_all_focus_views_exact_dimensions_wide_and_compact(self):
        view = build_view(self.root, session_id="s1")
        for width, height in ((80, 24), (128, 36)):
            for focus in (None, "1", "2", "3", "drones", "approvals", "graph",
                          "collective", "log", "sessions", "settings", "help", "chat"):
                for color in (False, True):
                    frame = render_frame(view, width, height, color=color, focus=focus,
                                         phase=1, reduced=False)
                    self.assertEqual(len(frame), height, (width, height, focus, color))
                    for line in frame:
                        if not color:
                            self.assertNotIn("\x1b", line)
                        self.assertEqual(cell_width(_strip(line)), width,
                                         (width, height, focus, color, _strip(line)))

    def test_wide_overview_displays_dual_column_topology_and_drones(self):
        view = build_view(self.root, session_id="s1")
        frame = render_frame(view, 128, 36, color=False, focus=None)
        blob = "\n".join(frame)
        self.assertIn("QUEEN HUB", blob)
        self.assertIn("TACTICAL MATRIX", blob)
        self.assertIn("COLLECTIVE", blob)
        self.assertIn("GRAPH", blob)
        self.assertIn("ACTIVITY", blob)

    def test_slash_command_discovery_drawer_filters_matches(self):
        view = build_view(self.root, session_id="s1")
        full = "\n".join(render_frame(view, 100, 30, color=False, focus="chat", draft="/"))
        self.assertIn("COMMANDS", full)
        self.assertIn("/help", full)
        self.assertIn("/providers", full)
        self.assertIn("/sessions", full)

        narrow = "\n".join(render_frame(view, 100, 30, color=False, focus="chat", draft="/pro"))
        self.assertIn("/providers", narrow)
        self.assertNotIn("/sessions", narrow)

    def test_provider_station_color_and_plain_modes(self):
        for color in (False, True):
            buf = io.StringIO()
            st = Station.__new__(Station)
            st.color = color
            st._term_width = lambda: 100
            st.write = buf.write
            st.screen(
                "Providers",
                "Active  opencode-go/glm-5.4",
                "",
                "a   Add provider / replace key",
                "m   Switch provider or model",
                "    Saved: opencode-go",
                "",
                "Connected to opencode-go · 4 models returned",
            )
            out = buf.getvalue()
            if color:
                self.assertIn("\x1b[", out)
                self.assertIn("SUBSPACE UPLINK STATION", _strip(out))
                self.assertIn("ACTIVE LINK", _strip(out))
                self.assertIn("LINK OK", _strip(out))
            else:
                self.assertNotIn("\x1b[38;2;", out)
                self.assertIn("UNIMATRIX", out)
                self.assertIn("Providers", out)
            self.assertIn("opencode-go/glm-5.4", _strip(out))


class PtyInteractionTests(unittest.TestCase):
    def _spawn(self, root: Path, cols: int = 100, rows: int = 28):
        master, slave = pty.openpty()
        fcntl_res = struct.pack("HHHH", rows, cols, 0, 0)
        import fcntl
        fcntl.ioctl(slave, termios.TIOCSWINSZ, fcntl_res)
        env = {
            **os.environ,
            "TERM": "xterm-256color",
            "UNIMATRIX_ROOT": str(root),
            "UNIMATRIX_MODEL": "opencode-go/glm-5.4",
            "UNIMATRIX_API_KEY": "sk-test-dummy-key",
            "UNIMATRIX_REDUCED_MOTION": "1",
            "PYTHONUNBUFFERED": "1",
        }
        proc = subprocess.Popen(
            [sys.executable, "-m", "harness.cli", "chat", "--session", "s1"],
            cwd=str(REPO),
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            close_fds=True,
        )
        os.close(slave)
        return proc, master

    def _drain(self, master: int, wait_s: float = 0.6) -> str:
        out = bytearray()
        end = time.monotonic() + wait_s
        while time.monotonic() < end:
            r, _, _ = select.select([master], [], [], 0.05)
            if not r:
                continue
            try:
                chunk = os.read(master, 8192)
            except OSError:
                break
            if not chunk:
                break
            out.extend(chunk)
        return out.decode("utf-8", errors="replace")

    def test_pty_slash_commands_and_ctrl_s_session_switcher(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = SessionStore(root)
            store.append("s1", {"type": "user", "content": "alpha hello"})
            store.append("s2", {"type": "user", "content": "beta hello"})

            proc, master = self._spawn(root)
            try:
                boot = _strip(self._drain(master, 0.8))
                self.assertIn("alpha hello", boot)

                # ^S must reach Unimatrix cleanly (IXON disabled) and open Session Switcher
                os.write(master, b"\x13")
                sess_out = _strip(self._drain(master, 0.5))
                self.assertIn("SESSION", sess_out.upper())
                self.assertIn("s1", sess_out)
                self.assertIn("s2", sess_out)

                # Return to chat with Esc, then run /help slash command
                os.write(master, b"\x1b")
                self._drain(master, 0.3)
                os.write(master, b"/help\r")
                help_out = _strip(self._drain(master, 0.5))
                self.assertIn("KEYBINDINGS", help_out)

                # Return to chat with ^G and exit cleanly via /quit
                os.write(master, b"\x07")
                self._drain(master, 0.3)
                os.write(master, b"/quit\r")
                rc = proc.wait(timeout=5)
                self.assertEqual(rc, 0)
            finally:
                os.close(master)
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
