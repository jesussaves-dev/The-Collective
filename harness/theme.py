"""Borg Unimatrix 01 visual design system: palette, cell primitives, panels & cube art.

Pure stdlib, zero runtime dependencies, zero filesystem writes.
Every renderable string is sanitized via `_clean` at `_Line.add`, guaranteeing
no untrusted data can inject ANSI/OSC escape sequences or break column alignment.
"""

from __future__ import annotations

import os
import unicodedata
from typing import Optional, Sequence


# -- sanitization & Unicode cell-width helpers -------------------------------

def _clean(text) -> str:
    """Replace C0/C1 controls (ESC, BEL, CR, LF, DEL) with '?'."""
    return "".join(ch if ch.isprintable() else "?" for ch in str(text))


def cell_width(text: str) -> int:
    """Return terminal cell width of a sanitized string."""
    if text.isascii():
        return len(text)
    total = 0
    for ch in text:
        if not unicodedata.combining(ch):
            total += 2 if unicodedata.east_asian_width(ch) in "WF" else 1
    return total


def _clip(text: str, limit: int) -> tuple[str, int]:
    """Clip text to at most `limit` terminal cells; return (clipped, cells)."""
    if limit <= 0 or not text:
        return "", 0
    if text.isascii():
        n = min(limit, len(text))
        return text[:n], n
    cells = 0
    for i, ch in enumerate(text):
        size = 0 if unicodedata.combining(ch) else (
            2 if unicodedata.east_asian_width(ch) in "WF" else 1
        )
        if cells + size > limit:
            return text[:i], cells
        cells += size
    return text, cells


def truncate(text: str, limit: int, ellipsis: str = "…") -> str:
    """Sanitize and truncate text cleanly to fit within `limit` cells."""
    s = _clean(text)
    if cell_width(s) <= limit:
        return s
    if limit <= 1:
        return _clip(s, limit)[0]
    head, _ = _clip(s, limit - 1)
    return head + ellipsis


# -- Borg Unimatrix 01 Palette (24-bit Truecolor SGR) ------------------------

def _fg(r: int, g: int, b: int) -> str:
    return f"38;2;{r};{g};{b}"


def _bg(r: int, g: int, b: int) -> str:
    return f"48;2;{r};{g};{b}"


def style(fg=None, bg=None, *, bold=False, dim=False, italic=False,
          underline=False) -> str:
    """Compose an SGR parameter sequence from RGB tuples and flags."""
    parts = []
    if bold:
        parts.append("1")
    if dim:
        parts.append("2")
    if italic:
        parts.append("3")
    if underline:
        parts.append("4")
    if fg is not None:
        parts.append(_fg(*fg))
    if bg is not None:
        parts.append(_bg(*bg))
    return ";".join(parts)


# Layered obsidian-emerald hull surfaces
C_VOID = (7, 11, 10)          # Main terminal canvas
C_PANEL = (12, 20, 18)        # Elevated alcove panel surface
C_HEADER = (14, 28, 23)       # Top command deck bar
C_FOOTER = (11, 19, 17)       # Bottom telemetry / keybar dock
C_CODE = (10, 16, 15)         # Code block body surface
C_CODE_HDR = (17, 32, 28)     # Code block header strip
C_CHIP = (19, 41, 34)         # Active badge / pill surface
C_CHIP_CYAN = (15, 36, 42)    # Subspace cyan pill surface
C_CHIP_AMBER = (46, 33, 14)   # Warning / protected pill surface
C_ALERT = (42, 28, 12)        # Amber approval banner
C_ERR = (44, 15, 20)          # Crimson error banner
C_USER = (11, 22, 26)         # Subtle operator message header tint
C_INPUT = (13, 25, 22)        # Prompt dock surface
C_SELECT = (20, 48, 39)       # Active row / selection highlight

# Multi-chromatic Borg signal foregrounds
C_TEXT = (216, 232, 224)      # Crisp bio-steel silver-white prose
C_BRIGHT = (242, 252, 247)    # Luminous white-mint headings & emphasis
C_EMERALD = (74, 242, 161)    # Signature Borg bio-phosphor emerald
C_EMERALD_HI = (118, 255, 190)  # Peak phosphor glow
C_JADE = (46, 176, 124)       # Mid structural jade
C_JADE_DARK = (32, 118, 86)   # Deep hull circuit jade
C_CYAN = (92, 225, 230)       # Transwarp subspace cyan
C_CYAN_DIM = (58, 156, 166)   # Muted subspace cyan
C_MINT = (156, 236, 208)      # Soft telemetry mint
C_AMBER = (245, 185, 91)      # Cortical amber (approvals, warnings, strings)
C_GOLD = (255, 212, 122)      # Bright gold highlight
C_ROSE = (242, 109, 125)      # Nanite crimson-rose (errors, failures)
C_VIOLET = (182, 152, 246)    # Neural indigo-violet (syntax keywords)
C_SLATE = (106, 136, 124)     # Muted alloy slate (hints, line numbers)
C_MUTED = (74, 98, 89)        # Subtle structural metadata
C_BORDER = (36, 72, 59)       # Passive bulkhead frame hairline
C_BORDER_HI = (60, 146, 110)  # Active illuminated bulkhead border
C_BORDER_CYAN = (46, 124, 136)   # Cyan structural accent
C_BORDER_AMBER = (176, 124, 48)  # Amber warning bulkhead border
C_INK = (7, 15, 12)           # High-contrast dark ink on bright pills

# Pre-built SGR tokens for speed
BG_VOID = _bg(*C_VOID)
BG_PANEL = _bg(*C_PANEL)
BG_HEADER = _bg(*C_HEADER)
BG_FOOTER = _bg(*C_FOOTER)
BG_CODE = _bg(*C_CODE)
BG_CODE_HDR = _bg(*C_CODE_HDR)
BG_ALERT = _bg(*C_ALERT)
BG_ERR = _bg(*C_ERR)
BG_INPUT = _bg(*C_INPUT)
BG_SELECT = _bg(*C_SELECT)

S_TEXT = style(C_TEXT)
S_BRIGHT = style(C_BRIGHT, bold=True)
S_EMERALD = style(C_EMERALD, bold=True)
S_EMERALD_REG = style(C_EMERALD)
S_EMERALD_HI = style(C_EMERALD_HI, bold=True)
S_JADE = style(C_JADE)
S_JADE_BOLD = style(C_JADE, bold=True)
S_JADE_DARK = style(C_JADE_DARK)
S_CYAN = style(C_CYAN)
S_CYAN_BOLD = style(C_CYAN, bold=True)
S_CYAN_DIM = style(C_CYAN_DIM)
S_MINT = style(C_MINT)
S_AMBER = style(C_AMBER)
S_AMBER_BOLD = style(C_AMBER, bold=True)
S_GOLD = style(C_GOLD, bold=True)
S_ROSE = style(C_ROSE, bold=True)
S_ROSE_REG = style(C_ROSE)
S_VIOLET = style(C_VIOLET)
S_VIOLET_BOLD = style(C_VIOLET, bold=True)
S_SLATE = style(C_SLATE)
S_SLATE_ITALIC = style(C_SLATE, italic=True)
S_MUTED = style(C_MUTED)
S_BORDER = style(C_BORDER)
S_BORDER_HI = style(C_BORDER_HI)
S_BORDER_CYAN = style(C_BORDER_CYAN)
S_BORDER_AMBER = style(C_BORDER_AMBER)

# Badges / pills
S_BADGE_EMERALD = style(C_INK, C_EMERALD, bold=True)
S_BADGE_CYAN = style(C_INK, C_CYAN, bold=True)
S_BADGE_AMBER = style(C_INK, C_AMBER, bold=True)
S_BADGE_ROSE = style(C_BRIGHT, (165, 38, 56), bold=True)
S_CHIP_EMERALD = style(C_EMERALD, C_CHIP, bold=True)
S_CHIP_CYAN = style(C_CYAN, C_CHIP_CYAN, bold=True)
S_CHIP_AMBER = style(C_AMBER, C_CHIP_AMBER, bold=True)
S_CHIP_SLATE = style(C_MINT, C_CHIP)
S_KEYCAP = style(C_EMERALD, C_CHIP, bold=True)
S_KEYCAP_CYAN = style(C_CYAN, C_CHIP_CYAN, bold=True)
S_INLINE_CODE = style(C_CYAN, (17, 34, 31))
S_ITALIC = style(C_MINT, italic=True)
S_LINK = style(C_CYAN, underline=True)
S_ALERT_TEXT = style(C_GOLD, C_ALERT, bold=True)
S_ALERT_BODY = style(C_TEXT, C_ALERT)
S_ERR_TEXT = style(C_ROSE, C_ERR, bold=True)


def supports_color(env=None, isatty: bool = True) -> bool:
    env = os.environ if env is None else env
    return "NO_COLOR" not in env and env.get("TERM") != "dumb" and isatty


# -- Line cell buffer --------------------------------------------------------

class Line:
    """Styled terminal line with guaranteed sanitization & exact cell width."""

    __slots__ = ("segs", "bg")

    def __init__(self, bg: str = BG_VOID):
        self.segs: list[tuple[str, Optional[str]]] = []
        self.bg: str = bg

    def add(self, text, sgr: Optional[str] = None) -> "Line":
        if text:
            self.segs.append((_clean(text), sgr))
        return self

    def cell_len(self) -> int:
        return sum(cell_width(t) for t, _ in self.segs)

    def extend(self, other: "Line") -> "Line":
        self.segs.extend(other.segs)
        return self

    def pad_to(self, target_width: int, fill: str = " ",
               sgr: Optional[str] = None) -> "Line":
        cur = self.cell_len()
        if cur < target_width:
            self.segs.append((fill * (target_width - cur), sgr))
        return self

    def clipped_copy(self, width: int, fill_bg: Optional[str] = None) -> "Line":
        """Return a new Line clipped and padded to exact `width` cells."""
        out = Line(bg=fill_bg if fill_bg is not None else self.bg)
        n = 0
        for text, sgr in self.segs:
            if n >= width:
                break
            piece, cells = _clip(text, width - n)
            if piece:
                out.segs.append((piece, sgr))
                n += cells
            if len(piece) < len(text):
                break
        if n < width:
            bg_sgr = fill_bg if fill_bg is not None else self.bg
            out.segs.append((" " * (width - n), bg_sgr if bg_sgr != BG_VOID else None))
        return out

    def render(self, width: int, color: bool) -> str:
        out = []
        n = 0
        base_bg = self.bg or BG_VOID
        reset = f"\x1b[0;{base_bg}m"
        for text, sgr in self.segs:
            if n >= width:
                break
            piece, cells = _clip(text, width - n)
            n += cells
            if color and sgr:
                out.append(f"\x1b[{sgr}m{piece}{reset}")
            else:
                out.append(piece)
            if len(piece) < len(text):
                break
        if n < width:
            out.append(" " * (width - n))
        body = "".join(out)
        return f"\x1b[{base_bg}m{body}\x1b[0m" if color else body


# -- Borg UI Layout Primitives -----------------------------------------------

def progress_bar(used: int, total: int, cells: int, *,
                 filled_sgr: str = S_EMERALD,
                 mid_sgr: str = S_CYAN,
                 empty_sgr: str = S_BORDER) -> list[tuple[str, str]]:
    """Segmented Borg power gauge with smooth head accent."""
    if cells <= 0:
        return []
    if total <= 0:
        return [("░" * cells, empty_sgr)]
    ratio = max(0.0, min(1.0, used / total))
    filled = min(cells, max(0, round(cells * ratio)))
    segs = []
    if filled > 0:
        if filled >= 2 and filled < cells:
            segs.append(("█" * (filled - 1), filled_sgr))
            segs.append(("▌", mid_sgr))
        else:
            segs.append(("█" * filled, filled_sgr))
    if filled < cells:
        segs.append(("─" * (cells - filled), empty_sgr))
    return segs


def panel_box(title: str, inner_lines: Sequence[Line], width: int, *,
              right_tag: str = "",
              border_sgr: str = S_BORDER,
              title_sgr: str = S_EMERALD,
              right_sgr: str = S_SLATE,
              surface_bg: str = BG_PANEL,
              accent_corner: bool = True) -> list[Line]:
    """Render a framed Borg alcove panel of exact cell width `width`."""
    if width < 6:
        return [ln.clipped_copy(width, fill_bg=surface_bg) for ln in inner_lines]
    inner_w = width - 4  # "│ " + content + " │"
    tl, tr, bl, br = ("┏", "┓", "┗", "┛") if accent_corner else ("┌", "┐", "└", "┘")
    h_ch = "━" if accent_corner else "─"

    # Top bulkhead border with embedded title & optional right tag
    top = Line(bg=BG_VOID)
    top.add(tl + h_ch + " ", border_sgr)
    title_clean = truncate(title, max(1, width - 8))
    top.add(title_clean, title_sgr)
    used = 3 + cell_width(title_clean)
    tag_clean = truncate(right_tag, max(0, width - used - 6)) if right_tag else ""
    if tag_clean:
        fill_n = max(1, width - used - cell_width(tag_clean) - 4)
        top.add(" " + "─" * fill_n + " ", border_sgr)
        top.add(tag_clean, right_sgr)
        top.add(" " + tr, border_sgr)
    else:
        fill_n = max(0, width - used - 2)
        if fill_n > 0:
            top.add(" " + "─" * (fill_n - 1), border_sgr)
        top.add(tr, border_sgr)

    rows = [top]
    for ln in inner_lines:
        row = Line(bg=surface_bg)
        row.add("│", border_sgr)
        row.add(" ", surface_bg)
        clipped = ln.clipped_copy(inner_w, fill_bg=surface_bg)
        # Re-apply surface_bg on segments that don't specify a bg
        for t, sgr in clipped.segs:
            if sgr and "48;" not in sgr:
                row.segs.append((t, f"{sgr};{surface_bg}"))
            elif sgr:
                row.segs.append((t, sgr))
            else:
                row.segs.append((t, f"{S_TEXT};{surface_bg}"))
        row.add(" ", surface_bg)
        row.add("│", border_sgr)
        rows.append(row)

    bot = Line(bg=BG_VOID)
    bot.add(bl + "─" * max(0, width - 2) + br, border_sgr)
    rows.append(bot)
    return rows


def split_columns(left_lines: Sequence[Line], right_lines: Sequence[Line],
                  left_w: int, right_w: int, gap: int = 2) -> list[Line]:
    """Compose two vertical panel columns side-by-side cleanly."""
    total = max(len(left_lines), len(right_lines))
    out: list[Line] = []
    for i in range(total):
        ln = Line(bg=BG_VOID)
        l_src = left_lines[i] if i < len(left_lines) else Line(bg=BG_VOID)
        r_src = right_lines[i] if i < len(right_lines) else Line(bg=BG_VOID)
        l_clip = l_src.clipped_copy(left_w)
        r_clip = r_src.clipped_copy(right_w)
        for t, sgr in l_clip.segs:
            if l_src.bg != BG_VOID:
                if sgr and "48;" not in sgr:
                    ln.segs.append((t, f"{sgr};{l_src.bg}"))
                elif sgr:
                    ln.segs.append((t, sgr))
                else:
                    ln.segs.append((t, f"{S_TEXT};{l_src.bg}"))
            else:
                ln.segs.append((t, sgr))
        if gap > 0:
            ln.add(" " * gap, BG_VOID)
        for t, sgr in r_clip.segs:
            if r_src.bg != BG_VOID:
                if sgr and "48;" not in sgr:
                    ln.segs.append((t, f"{sgr};{r_src.bg}"))
                elif sgr:
                    ln.segs.append((t, sgr))
                else:
                    ln.segs.append((t, f"{S_TEXT};{r_src.bg}"))
            else:
                ln.segs.append((t, sgr))
        out.append(ln)
    return out


def animated_conduit(length: int, phase: int = 0, *,
                     active: bool = True, reduced: bool = False,
                     linked: bool = True) -> list[tuple[str, str]]:
    """Build a Borg subspace data conduit connecting Queen -> Drone."""
    if length <= 2:
        return [("─" * max(0, length), S_JADE if linked else S_AMBER)]
    track_len = length - 1
    base_sgr = S_JADE_DARK if linked else S_BORDER_AMBER
    pulse_sgr = S_EMERALD_HI if linked else S_GOLD
    trail_sgr = S_CYAN if linked else S_AMBER
    if not active or reduced:
        mid = track_len // 2
        segs = [("─" * mid, base_sgr), ("◆", trail_sgr),
                ("─" * max(0, track_len - mid - 1), base_sgr),
                ("▶" if linked else "▹", pulse_sgr)]
        return segs
    pos = phase % track_len
    segs = []
    for i in range(track_len):
        if i == pos:
            segs.append(("━", pulse_sgr))
        elif i == (pos - 1) % track_len:
            segs.append(("═", trail_sgr))
        else:
            segs.append(("─", base_sgr))
    segs.append(("▶" if linked else "▹", pulse_sgr))
    return segs


# -- Iconic Borg Cube & Startup Hero -----------------------------------------

# Core pulse frames for active animation (still crisp & iconic at phase=0)
_CORE_FRAMES = ("▣", "◈", "⬣", "◉")
_SIGNAL_FRAMES = ("▁▃▅▇▅▃", "▃▅▇▅▃▁", "▅▇▅▃▁▃", "▇▅▃▁▃▅")


def _borg_cube_full(phase: int = 0, reduced: bool = False) -> list[list[tuple[str, Optional[str]]]]:
    """11-row architectural 3D isometric Borg Cube with layered metallic plating."""
    core = "▣" if reduced else _CORE_FRAMES[phase % len(_CORE_FRAMES)]
    node_a = "◈" if (reduced or phase % 2 == 0) else "◆"
    node_b = "◆" if (reduced or phase % 2 == 0) else "◈"
    glow = S_EMERALD_HI if (reduced or phase % 2 == 0) else S_CYAN_BOLD
    return [
        [("      ", None), ("╱", S_CYAN), ("▀▀▀▀▀▀▀▀▀▀▀▀▀", S_EMERALD), ("╱", S_CYAN), ("▌", S_JADE_DARK)],
        [("    ", None), ("╱", S_CYAN), (" ░▒▓", S_JADE_DARK), ("═╬═", S_CYAN), ("▓▒░ ", S_JADE_DARK), ("╱", S_CYAN), ("▒▌", S_JADE_DARK)],
        [("  ", None), ("╱", S_CYAN), (" ▒▓", S_JADE_DARK), ("─┬─", S_EMERALD), (node_a, glow), ("─┬─", S_EMERALD), ("▓▒ ", S_JADE_DARK), ("╱", S_CYAN), ("▓▒▌", S_JADE_DARK)],
        [("┏", S_EMERALD), ("━━━━━━━━━━━━━━━", S_EMERALD), ("┓", S_EMERALD), ("░▓▒▌", S_JADE_DARK)],
        [("┃", S_EMERALD), (" ▓░ ", S_JADE_DARK), ("┌─┴───┴─┐", S_JADE), (" ░▓ ", S_JADE_DARK), ("┃", S_EMERALD), ("▒╬░▌", S_JADE)],
        [("┃", S_EMERALD), (" ▒═ ", S_JADE), ("│ ", S_JADE), ("┌───┐", S_CYAN), (" │", S_JADE), (" ═▒ ", S_JADE), ("┃", S_EMERALD), ("▓║▒▌", S_JADE_DARK)],
        [("┃", S_EMERALD), (" ", None), (node_b, S_CYAN), ("─ ", S_JADE), ("│ ", S_JADE), ("│ ", S_CYAN), (core, glow), (" │", S_CYAN), (" │", S_JADE), (" ─", S_JADE), (node_a, S_CYAN), (" ", None), ("┃", S_EMERALD), ("░╬▓╱", S_JADE)],
        [("┃", S_EMERALD), (" ▒═ ", S_JADE), ("│ ", S_JADE), ("└───┘", S_CYAN), (" │", S_JADE), (" ═▒ ", S_JADE), ("┃", S_EMERALD), ("▒▓╱", S_JADE_DARK)],
        [("┃", S_EMERALD), (" ▓░ ", S_JADE_DARK), ("└─┬───┬─┘", S_JADE), (" ░▓ ", S_JADE_DARK), ("┃", S_EMERALD), ("░╱", S_JADE_DARK)],
        [("┗", S_EMERALD), ("━━━━━━━━━━━━━━━", S_EMERALD), ("┛", S_EMERALD), ("╱", S_JADE_DARK)],
    ]


def _borg_cube_medium(phase: int = 0, reduced: bool = False) -> list[list[tuple[str, Optional[str]]]]:
    """7-row isometric Borg Cube for 80x24 terminals."""
    core = "▣" if reduced else _CORE_FRAMES[phase % len(_CORE_FRAMES)]
    glow = S_EMERALD_HI if (reduced or phase % 2 == 0) else S_CYAN_BOLD
    return [
        [("    ", None), ("╱", S_CYAN), ("▀▀▀▀▀▀▀▀▀", S_EMERALD), ("╱", S_CYAN), ("▌", S_JADE_DARK)],
        [("  ", None), ("╱", S_CYAN), (" ░▓", S_JADE_DARK), ("═╬═", S_CYAN), ("▓░ ", S_JADE_DARK), ("╱", S_CYAN), ("▒▌", S_JADE_DARK)],
        [("┏", S_EMERALD), ("━━━━━━━━━━━", S_EMERALD), ("┓", S_EMERALD), ("▓▒▌", S_JADE_DARK)],
        [("┃", S_EMERALD), (" ▒ ", S_JADE_DARK), ("┌───┐", S_CYAN), (" ▒ ", S_JADE_DARK), ("┃", S_EMERALD), ("╬░▌", S_JADE)],
        [("┃", S_EMERALD), (" ═ ", S_JADE), ("│ ", S_CYAN), (core, glow), (" │", S_CYAN), (" ═ ", S_JADE), ("┃", S_EMERALD), ("▓╱", S_JADE_DARK)],
        [("┃", S_EMERALD), (" ▒ ", S_JADE_DARK), ("└───┘", S_CYAN), (" ▒ ", S_JADE_DARK), ("┃", S_EMERALD), ("╱", S_JADE_DARK)],
        [("┗", S_EMERALD), ("━━━━━━━━━━━", S_EMERALD), ("┛", S_EMERALD)],
    ]


def render_borg_hero(width: int, height: int, *,
                     model: str = "—",
                     session: str = "—",
                     drones_active: int = 0,
                     recall_status: str = "none",
                     blocked_count: int = 0,
                     phase: int = 0,
                     reduced: bool = False) -> list[Line]:
    """Render a centered, responsive Borg Cube startup chamber."""
    if height < 10 or width < 48:
        # Micro fallback for tiny viewports
        return [
            Line().add("  ┏━━━┓  ", S_EMERALD).add("UNIMATRIX  /  01", S_BRIGHT),
            Line().add("  ┃ ▣ ┃  ", S_EMERALD).add("Collective link ready", S_CYAN),
            Line().add("  ┗━━━┛  ", S_EMERALD).add("Type a message or ^G command", S_SLATE),
        ][:height]

    sig = _SIGNAL_FRAMES[0 if reduced else (phase % len(_SIGNAL_FRAMES))]

    if width >= 94 and height >= 20:
        cube = _borg_cube_full(phase, reduced)
        # Right-hand Unimatrix architectural masthead beside the cube
        right_rows = [
            [("SECTOR 001  ·  SUBSPACE CONDUIT  ", S_SLATE), (sig, S_CYAN)],
            [("UNIMATRIX  ", S_BRIGHT), ("//", S_CYAN_BOLD), ("  01", S_EMERALD_HI)],
            [("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━", S_BORDER_HI)],
            [("● ", S_EMERALD_HI), ("Collective link ready", S_EMERALD),
             ("   ·   ", S_MUTED), ("Neural interface online", S_MINT)],
            [],
            [("LINK     ", S_SLATE), (truncate(model, 34), S_CYAN_BOLD)],
            [("SESSION  ", S_SLATE), (truncate(session, 24), S_TEXT),
             ("   RECALL ", S_SLATE), (recall_status.upper(), S_EMERALD if recall_status == "injected" else S_SLATE)],
            [("DRONES   ", S_SLATE),
             (f"{drones_active} linked" if drones_active else "standby", S_EMERALD if drones_active else S_MINT),
             ("   GATES ", S_SLATE),
             (f"{blocked_count} awaiting review" if blocked_count else "clear",
              S_AMBER_BOLD if blocked_count else S_JADE)],
            [],
            [("Speak directly with ", S_SLATE), ("♛ QUEEN", S_EMERALD),
             (" below, or enter ", S_SLATE), ("/", S_CYAN_BOLD), (" for commands.", S_SLATE)],
        ]
        inner: list[Line] = []
        inner.append(Line(bg=BG_PANEL))
        for i in range(len(cube)):
            ln = Line(bg=BG_PANEL)
            ln.add("   ", BG_PANEL)
            for t, s in cube[i]:
                ln.add(t, s)
            pad = max(3, 27 - ln.cell_len())
            ln.add(" " * pad, BG_PANEL)
            if i < len(right_rows):
                for t, s in right_rows[i]:
                    ln.add(t, s)
            inner.append(ln)
        box_w = min(width - 4, 92)
        inner.append(Line(bg=BG_PANEL))
        # Subtle divider + Quick Command Discovery strip inside hero chamber
        inner.append(Line(bg=BG_PANEL).add("   " + "─" * max(20, box_w - 10), S_BORDER))
        inner.append(
            Line(bg=BG_PANEL)
            .add("   ", BG_PANEL)
            .add(" ^G ", S_KEYCAP).add(" Command Center   ", S_MINT)
            .add(" ^O ", S_KEYCAP_CYAN).add(" Providers & Roles   ", S_MINT)
            .add(" ^S ", S_KEYCAP).add(" Sessions   ", S_MINT)
            .add(" /help ", S_KEYCAP_CYAN).add(" Commands", S_MINT)
        )
        inner.append(Line(bg=BG_PANEL))
        boxed = panel_box(
            "▣  BORG UNIMATRIX  /  NEURAL ALCOVE",
            inner,
            box_w,
            right_tag="ONLINE",
            border_sgr=S_BORDER_HI,
            title_sgr=S_EMERALD,
            right_sgr=S_CYAN_BOLD,
            surface_bg=BG_PANEL,
            accent_corner=True,
        )
        margin_l = max(0, (width - box_w) // 2)
        pad_top = max(0, (height - len(boxed)) // 2)
        out = [Line() for _ in range(pad_top)]
        for row in boxed:
            if margin_l > 0:
                centered = Line(bg=BG_VOID).add(" " * margin_l, BG_VOID)
                centered.extend(row)
                out.append(centered)
            else:
                out.append(row)
        return out[:height]

    # Medium hero (e.g. 80x24)
    cube = _borg_cube_medium(phase, reduced)
    right_rows = [
        [("UNIMATRIX  ", S_BRIGHT), ("//", S_CYAN_BOLD), ("  01", S_EMERALD_HI)],
        [("● ", S_EMERALD_HI), ("Collective link ready", S_EMERALD)],
        [("──────────────────────────────", S_BORDER_HI)],
        [("MODEL   ", S_SLATE), (truncate(model, 28), S_CYAN_BOLD)],
        [("SESSION ", S_SLATE), (truncate(session, 28), S_MINT)],
        [(" ^G ", S_KEYCAP), (" command  ", S_SLATE),
         (" ^O ", S_KEYCAP_CYAN), (" providers  ", S_SLATE),
         (" ^S ", S_KEYCAP), (" sessions", S_SLATE)],
        [("Type a message or ", S_SLATE), ("/help", S_CYAN_BOLD), (" for commands.", S_SLATE)],
    ]
    inner = []
    for i in range(len(cube)):
        ln = Line(bg=BG_PANEL)
        ln.add("  ", BG_PANEL)
        for t, s in cube[i]:
            ln.add(t, s)
        pad = max(2, 20 - ln.cell_len())
        ln.add(" " * pad, BG_PANEL)
        if i < len(right_rows):
            for t, s in right_rows[i]:
                ln.add(t, s)
        inner.append(ln)
    box_w = min(width - 2, 76)
    boxed = panel_box(
        "▣  UNIMATRIX  /  01",
        inner,
        box_w,
        right_tag=sig,
        border_sgr=S_BORDER_HI,
        title_sgr=S_EMERALD,
        right_sgr=S_CYAN,
        surface_bg=BG_PANEL,
        accent_corner=True,
    )
    margin_l = max(0, (width - box_w) // 2)
    pad_top = max(0, (height - len(boxed)) // 2)
    out = [Line() for _ in range(pad_top)]
    for row in boxed:
        if margin_l > 0:
            centered = Line(bg=BG_VOID).add(" " * margin_l, BG_VOID)
            centered.extend(row)
            out.append(centered)
        else:
            out.append(row)
    return out[:height]
