"""Conversational Markdown, code-block syntax highlighting, and message card renderer.

Pure stdlib, zero external dependencies, deterministic cell-width wrapping.
Every emitted string flows through `Line.add()` -> `_clean()`.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence

from .theme import (
    BG_CODE,
    BG_CODE_HDR,
    BG_PANEL,
    BG_VOID,
    C_AMBER,
    C_BRIGHT,
    C_CYAN,
    C_EMERALD,
    C_JADE,
    C_MINT,
    C_ROSE,
    C_SLATE,
    C_TEXT,
    C_USER,
    C_VIOLET,
    Line,
    S_AMBER,
    S_AMBER_BOLD,
    S_BORDER,
    S_BORDER_CYAN,
    S_BORDER_HI,
    S_BRIGHT,
    S_CYAN,
    S_CYAN_BOLD,
    S_CYAN_DIM,
    S_EMERALD,
    S_EMERALD_HI,
    S_EMERALD_REG,
    S_INLINE_CODE,
    S_ITALIC,
    S_JADE,
    S_LINK,
    S_MINT,
    S_MUTED,
    S_ROSE,
    S_SLATE,
    S_SLATE_ITALIC,
    S_TEXT,
    _clean,
    _clip,
    cell_width,
    style,
    truncate,
)

# -- Lightweight pure-Python syntax highlighter ------------------------------

_KEYWORDS = frozenset({
    # Python
    "and", "as", "assert", "async", "await", "break", "class", "continue",
    "def", "del", "elif", "else", "except", "finally", "for", "from", "global",
    "if", "import", "in", "is", "lambda", "match", "case", "nonlocal", "not",
    "or", "pass", "raise", "return", "try", "while", "with", "yield",
    # JS / TS / Go / Rust / C / Shell / SQL
    "const", "let", "var", "function", "export", "default", "interface",
    "type", "struct", "enum", "impl", "fn", "pub", "mod", "use", "mut", "ref",
    "package", "func", "go", "defer", "chan", "select", "switch", "static",
    "void", "int", "str", "bool", "float", "then", "fi", "do", "done", "esac",
    "SELECT", "FROM", "WHERE", "INSERT", "UPDATE", "DELETE", "CREATE", "TABLE",
    "JOIN", "ORDER", "BY", "GROUP", "LIMIT", "VALUES", "INTO", "SET",
})

_CONSTANTS = frozenset({
    "True", "False", "None", "self", "cls", "true", "false", "null",
    "undefined", "nil", "NaN", "Infinity", "super", "this",
})

_S_CODE_TEXT = style(C_TEXT, BG_CODE.split(";", 2)[2] if False else (10, 16, 15))
_CODE_BG_RGB = (10, 16, 15)
_SC_TEXT = style(C_TEXT, _CODE_BG_RGB)
_SC_KW = style(C_VIOLET, _CODE_BG_RGB, bold=True)
_SC_STR = style(C_AMBER, _CODE_BG_RGB)
_SC_NUM = style(C_CYAN, _CODE_BG_RGB)
_SC_CMT = style(C_SLATE, _CODE_BG_RGB, italic=True)
_SC_DEC = style(C_CYAN, _CODE_BG_RGB, bold=True)
_SC_FN = style(C_EMERALD, _CODE_BG_RGB, bold=True)
_SC_CONST = style(C_MINT, _CODE_BG_RGB, bold=True)
_SC_GUTTER = style(C_SLATE, _CODE_BG_RGB)
_SC_DIFF_ADD = style(C_EMERALD, _CODE_BG_RGB)
_SC_DIFF_DEL = style(C_ROSE, _CODE_BG_RGB)
_SC_DIFF_HUNK = style(C_CYAN, _CODE_BG_RGB, bold=True)
_SC_HDR_TEXT = style(C_CYAN, (17, 32, 28), bold=True)
_SC_HDR_DIM = style(C_SLATE, (17, 32, 28))

_TOKEN_RE = re.compile(
    r"""(?P<cmt>\#.*|//.*|--\s.*)"""
    r"""|(?P<str>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
    r"""|(?P<dec>@[A-Za-z_][A-Za-z0-9_.]*)"""
    r"""|(?P<num>\b0[xXoObB][0-9A-Fa-f_]+\b|\b\d+(?:\.\d+)?\b)"""
    r"""|(?P<ident>\b[A-Za-z_][A-Za-z0-9_]*\b)"""
)


def _highlight_code_line(raw: str, lang: str) -> list[tuple[str, str]]:
    text = _clean(raw)
    low_lang = lang.lower()
    if low_lang in ("diff", "patch"):
        if text.startswith("+++") or text.startswith("---"):
            return [(text, _SC_HDR_DIM)]
        if text.startswith("@@"):
            return [(text, _SC_DIFF_HUNK)]
        if text.startswith("+"):
            return [(text, _SC_DIFF_ADD)]
        if text.startswith("-"):
            return [(text, _SC_DIFF_DEL)]
        return [(text, _SC_TEXT)]

    tokens: list[tuple[str, str]] = []
    pos = 0
    prev_ident = ""
    for m in _TOKEN_RE.finditer(text):
        if m.start() > pos:
            tokens.append((text[pos:m.start()], _SC_TEXT))
        kind = m.lastgroup
        val = m.group()
        if kind == "cmt":
            # Avoid treating SQL/JS comments wrongly for JSON
            if low_lang == "json" and val.startswith("#"):
                tokens.append((val, _SC_TEXT))
            else:
                tokens.append((val, _SC_CMT))
        elif kind == "str":
            tokens.append((val, _SC_STR))
        elif kind == "dec":
            tokens.append((val, _SC_DEC))
        elif kind == "num":
            tokens.append((val, _SC_NUM))
        elif kind == "ident":
            if prev_ident in ("def", "class", "function", "func", "fn"):
                tokens.append((val, _SC_FN))
            elif val in _KEYWORDS:
                tokens.append((val, _SC_KW))
            elif val in _CONSTANTS:
                tokens.append((val, _SC_CONST))
            else:
                tokens.append((val, _SC_TEXT))
            prev_ident = val
            pos = m.end()
            continue
        prev_ident = ""
        pos = m.end()
    if pos < len(text):
        tokens.append((text[pos:], _SC_TEXT))
    return tokens or [("", _SC_TEXT)]


# -- Inline Markdown tokenizer & cell-aware word wrapper ---------------------

_INLINE_RE = re.compile(
    r"`(?P<code>[^`\n]+)`"
    r"|\*\*(?P<bold>[^*\n]+)\*\*"
    r"|__(?P<bold2>[^_\n]+)__"
    r"|\*(?P<ital>[^*\n]+)\*"
    r"|\[(?P<ltext>[^\]\n]+)\]\((?P<lurl>[^)\n]+)\)"
)


def _parse_inline(text: str, base_sgr: str = S_TEXT) -> list[tuple[str, str]]:
    clean = _clean(text)
    out: list[tuple[str, str]] = []
    pos = 0
    for m in _INLINE_RE.finditer(clean):
        if m.start() > pos:
            out.append((clean[pos:m.start()], base_sgr))
        if m.group("code") is not None:
            out.append((" " + m.group("code") + " ", S_INLINE_CODE))
        elif m.group("bold") is not None:
            out.append((m.group("bold"), S_BRIGHT))
        elif m.group("bold2") is not None:
            out.append((m.group("bold2"), S_BRIGHT))
        elif m.group("ital") is not None:
            out.append((m.group("ital"), S_ITALIC))
        elif m.group("ltext") is not None:
            out.append((m.group("ltext"), S_LINK))
            out.append((" (" + m.group("lurl") + ")", S_SLATE))
        pos = m.end()
    if pos < len(clean):
        out.append((clean[pos:], base_sgr))
    return out or [("", base_sgr)]


def _wrap_tokens(tokens: Sequence[tuple[str, str]], max_w: int) -> list[list[tuple[str, str]]]:
    """Word-wrap styled (text, sgr) tokens to `max_w` terminal cells."""
    if max_w <= 2:
        max_w = 2
    # Split tokens into word/space pieces while preserving styles
    pieces: list[tuple[str, str]] = []
    for txt, sgr in tokens:
        if not txt:
            continue
        if sgr == S_INLINE_CODE:
            # Keep inline code chips atomic unless wider than max_w
            pieces.append((txt, sgr))
            continue
        for part in re.findall(r"\S+|\s+", txt):
            pieces.append((part, sgr))

    lines: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    cur_w = 0

    for piece, sgr in pieces:
        pw = cell_width(piece)
        is_space = piece.isspace()
        if is_space and cur_w == 0:
            continue
        if cur_w + pw <= max_w:
            cur.append((piece, sgr))
            cur_w += pw
            continue
        if cur and not is_space:
            lines.append(cur)
            cur = []
            cur_w = 0
        if is_space:
            continue
        # Piece fits cleanly on fresh line?
        if pw <= max_w:
            cur.append((piece, sgr))
            cur_w = pw
            continue
        # Hard-wrap extra-long word / URL / inline code
        rem = piece
        while rem:
            head, hw = _clip(rem, max(1, max_w - cur_w))
            if not head:
                lines.append(cur)
                cur, cur_w = [], 0
                head, hw = _clip(rem, max_w)
            cur.append((head, sgr))
            cur_w += hw
            rem = rem[len(head):]
            if rem:
                lines.append(cur)
                cur, cur_w = [], 0

    if cur or not lines:
        lines.append(cur)
    return lines


def _render_code_block(code_lines: Sequence[str], lang: str,
                       rail_sgr: str, content_w: int) -> list[Line]:
    """Render a framed dark-surface Borg code chamber with syntax highlighting."""
    box_w = max(14, content_w)
    inner_w = max(6, box_w - 4)
    gutter_w = max(2, len(str(max(1, len(code_lines)))))
    code_w = max(4, inner_w - gutter_w - 3)
    label = (lang.upper() if lang else "CODE")
    meta = f"{len(code_lines)} ln"

    out: list[Line] = []
    # Top header strip
    hdr = Line(bg=BG_VOID)
    hdr.add(" │ ", rail_sgr)
    hdr.add("┌─ ", S_BORDER_CYAN)
    hdr.add(f" {label} ", _SC_HDR_TEXT)
    fill = max(0, box_w - 8 - cell_width(label) - cell_width(meta))
    hdr.add("─" * fill + " ", S_BORDER_CYAN)
    hdr.add(meta + " ", _SC_HDR_DIM)
    hdr.add("┐", S_BORDER_CYAN)
    out.append(hdr)

    for idx, raw_line in enumerate(code_lines, 1):
        hl = _highlight_code_line(raw_line, lang)
        # Wrap code lines cleanly when wider than code_w
        wrapped: list[list[tuple[str, str]]] = [[]]
        used = 0
        for tok, sgr in hl:
            rem = tok
            while rem:
                room = code_w - used
                if room <= 0:
                    wrapped.append([])
                    used = 0
                    room = code_w
                head, hw = _clip(rem, room)
                if not head:
                    wrapped.append([])
                    used = 0
                    head, hw = _clip(rem, code_w)
                wrapped[-1].append((head, sgr))
                used += hw
                rem = rem[len(head):]

        for sub_idx, segs in enumerate(wrapped):
            ln = Line(bg=BG_VOID)
            ln.add(" │ ", rail_sgr)
            ln.add("│", S_BORDER_CYAN)
            num_txt = f"{idx:>{gutter_w}}" if sub_idx == 0 else " " * gutter_w
            ln.add(f" {num_txt} ", _SC_GUTTER)
            ln.add("│ ", style(C_JADE, _CODE_BG_RGB, dim=True))
            written = 0
            for t, sgr in segs:
                ln.add(t, sgr)
                written += cell_width(t)
            if written < code_w:
                ln.add(" " * (code_w - written), _SC_TEXT)
            ln.add(" ", _SC_TEXT)
            ln.add("│", S_BORDER_CYAN)
            out.append(ln)

    bot = Line(bg=BG_VOID)
    bot.add(" │ ", rail_sgr)
    bot.add("└" + "─" * max(0, box_w - 2) + "┘", S_BORDER_CYAN)
    out.append(bot)
    return out


def _render_table(table_lines: Sequence[str], rail_sgr: str, content_w: int) -> list[Line]:
    """Render a Markdown pipe table as a crisp bordered Borg data grid."""
    rows = []
    for raw in table_lines:
        cells = [c.strip() for c in raw.strip().strip("|").split("|")]
        rows.append(cells)
    if len(rows) < 2:
        return []
    # Skip separator row (---)
    if all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in rows[1] if c):
        header, body = rows[0], rows[2:]
    else:
        header, body = rows[0], rows[1:]
    ncols = max(len(header), *(len(r) for r in body)) if body else len(header)
    if ncols <= 0:
        return []
    col_w = [3] * ncols
    for row in [header, *body]:
        for i in range(min(ncols, len(row))):
            col_w[i] = max(col_w[i], min(28, cell_width(_clean(row[i]))))
    # Scale down if table exceeds content_w
    overhead = ncols * 3 + 1
    avail = max(ncols * 3, content_w - overhead)
    total_w = sum(col_w)
    if total_w > avail and total_w > 0:
        col_w = [max(3, int(w * avail / total_w)) for w in col_w]

    out: list[Line] = []
    top = "┌" + "┬".join("─" * (w + 2) for w in col_w) + "┐"
    mid = "├" + "┼".join("─" * (w + 2) for w in col_w) + "┤"
    bot = "└" + "┴".join("─" * (w + 2) for w in col_w) + "┘"
    out.append(Line().add(" │ ", rail_sgr).add(top, S_BORDER))

    def _emit_row(cells, text_sgr):
        ln = Line().add(" │ ", rail_sgr).add("│", S_BORDER)
        for i, w in enumerate(col_w):
            val = truncate(cells[i] if i < len(cells) else "", w)
            pad = max(0, w - cell_width(val))
            ln.add(" " + val + " " * pad + " ", text_sgr)
            ln.add("│", S_BORDER)
        return ln

    out.append(_emit_row(header, S_CYAN_BOLD))
    out.append(Line().add(" │ ", rail_sgr).add(mid, S_BORDER))
    for r in body:
        out.append(_emit_row(r, S_TEXT))
    out.append(Line().add(" │ ", rail_sgr).add(bot, S_BORDER))
    return out


# -- Public conversational message renderer ----------------------------------

def render_message(role: str, text: str, width: int, *,
                   designation: Optional[str] = None) -> list[Line]:
    """Render one user or Queen chat message with full Borg Markdown styling."""
    is_user = role == "user"
    content_w = max(12, min(width - 5, 102))
    rail_sgr = S_BORDER_CYAN if is_user else S_BORDER_HI
    lines: list[Line] = []

    # Speaker header rail
    hdr = Line()
    if is_user:
        hdr.add(" ┌─ ", S_BORDER_CYAN)
        hdr.add(" ◈ YOU ", style(C_CYAN, C_USER, bold=True))
        rule_n = max(2, content_w - 10)
        hdr.add(" " + "─" * rule_n, S_BORDER_CYAN)
    else:
        badge = " ♛ QUEEN "
        if designation:
            badge = f" ♛ QUEEN · {truncate(designation, 20)} "
        hdr.add(" ┌─ ", S_BORDER_HI)
        hdr.add(badge, style(C_EMERALD, (16, 36, 29), bold=True))
        rule_n = max(2, content_w - cell_width(badge) - 3)
        hdr.add(" " + "─" * rule_n, S_BORDER_HI)
    lines.append(hdr)

    raw_lines = text.splitlines() or [""]
    i = 0
    n = len(raw_lines)
    while i < n:
        raw = raw_lines[i]
        stripped = raw.strip()

        # Blank line -> gentle paragraph rhythm (avoid duplicate blanks)
        if not stripped:
            if lines and len(lines) > 1 and lines[-1].cell_len() > 3:
                lines.append(Line().add(" │ ", rail_sgr))
            i += 1
            continue

        # Fenced code block ```lang
        fence = re.match(r"^```([A-Za-z0-9_+-]*)\s*$", stripped)
        if fence:
            lang = fence.group(1)
            code_buf: list[str] = []
            i += 1
            while i < n and not raw_lines[i].strip().startswith("```"):
                code_buf.append(raw_lines[i])
                i += 1
            if i < n:
                i += 1  # consume closing fence
            lines.extend(_render_code_block(code_buf, lang, rail_sgr, content_w))
            continue

        # Markdown table block
        if "|" in stripped and i + 1 < n and "|" in raw_lines[i + 1] and "-" in raw_lines[i + 1]:
            tbl: list[str] = []
            while i < n and "|" in raw_lines[i]:
                tbl.append(raw_lines[i])
                i += 1
            rendered_tbl = _render_table(tbl, rail_sgr, content_w)
            if rendered_tbl:
                lines.extend(rendered_tbl)
                continue

        # Horizontal rule
        if re.fullmatch(r"[-*_]{3,}", stripped):
            half = max(3, (content_w - 5) // 2)
            lines.append(
                Line().add(" │ ", rail_sgr)
                .add("─" * half, S_BORDER)
                .add("  ◆  ", S_CYAN_DIM)
                .add("─" * half, S_BORDER)
            )
            i += 1
            continue

        # Headings (#, ##, ###)
        hm = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if hm and not is_user:
            level = len(hm.group(1))
            htext = _clean(hm.group(2).strip())
            if level == 1:
                lines.append(Line().add(" │ ", rail_sgr).add(htext, S_EMERALD_HI))
                lines.append(Line().add(" │ ", rail_sgr).add("━" * min(content_w, cell_width(htext) + 2), S_BORDER_HI))
            elif level == 2:
                lines.append(Line().add(" │ ", rail_sgr).add("◆ ", S_CYAN_BOLD).add(htext, S_BRIGHT))
            else:
                lines.append(Line().add(" │ ", rail_sgr).add("▹ ", S_EMERALD_REG).add(htext, S_MINT))
            i += 1
            continue

        # Blockquote (> ...)
        qm = re.match(r"^>\s?(.*)$", stripped)
        if qm:
            qbody = qm.group(1)
            is_warn = bool(re.match(r"^\*{0,2}(warning|caution|important)\b", qbody, re.I))
            bar_sgr = S_AMBER_BOLD if is_warn else S_CYAN_DIM
            txt_sgr = S_AMBER if is_warn else S_ITALIC
            wrapped = _wrap_tokens(_parse_inline(qbody, txt_sgr), max(10, content_w - 4))
            for wline in wrapped:
                ln = Line().add(" │ ", rail_sgr).add("▎ ", bar_sgr)
                for t, s in wline:
                    ln.add(t, s)
                lines.append(ln)
            i += 1
            continue

        # Unordered list item (- / * / +)
        um = re.match(r"^(\s*)[-*+]\s+(.+)$", raw)
        if um and not is_user:
            indent_n = min(6, len(um.group(1)))
            bullet = "▪ " if indent_n == 0 else "◦ "
            lead_w = indent_n + 2
            wrapped = _wrap_tokens(_parse_inline(um.group(2), S_TEXT), max(10, content_w - lead_w))
            for idx_w, wline in enumerate(wrapped):
                ln = Line().add(" │ ", rail_sgr)
                if idx_w == 0:
                    ln.add(" " * indent_n).add(bullet, S_EMERALD if indent_n == 0 else S_CYAN)
                else:
                    ln.add(" " * lead_w)
                for t, s in wline:
                    ln.add(t, s)
                lines.append(ln)
            i += 1
            continue

        # Ordered list item (1. / 2.)
        om = re.match(r"^(\s*)(\d+)\.\s+(.+)$", raw)
        if om and not is_user:
            indent_n = min(6, len(om.group(1)))
            num_lbl = f"{om.group(2)}. "
            lead_w = indent_n + len(num_lbl)
            wrapped = _wrap_tokens(_parse_inline(om.group(3), S_TEXT), max(10, content_w - lead_w))
            for idx_w, wline in enumerate(wrapped):
                ln = Line().add(" │ ", rail_sgr)
                if idx_w == 0:
                    ln.add(" " * indent_n).add(num_lbl, S_CYAN_BOLD)
                else:
                    ln.add(" " * lead_w)
                for t, s in wline:
                    ln.add(t, s)
                lines.append(ln)
            i += 1
            continue

        # Standard prose line (parsed for inline Markdown when Queen)
        base_sgr = S_BRIGHT if is_user else S_TEXT
        toks = [( _clean(raw), base_sgr)] if is_user else _parse_inline(raw, base_sgr)
        for wline in _wrap_tokens(toks, content_w):
            ln = Line().add(" │ ", rail_sgr)
            for t, s in wline:
                ln.add(t, s)
            lines.append(ln)
        i += 1

    # Subtle bottom turn closer + spacing line
    lines.append(Line().add(" └─", rail_sgr))
    lines.append(Line())
    return lines


def render_transmitting_card(width: int, model: str, phase: int = 0,
                             reduced: bool = False) -> list[Line]:
    """Animated subspace assimilation card shown while Queen is transmitting."""
    bar_w = max(8, min(28, width - 42))
    glyph = "◉" if reduced else "◐◓◑◒"[phase % 4]
    wave = "▪▪▪▪▪" if reduced else ("▁▃▅▇▅", "▃▅▇▅▃", "▅▇▅▃▁", "▇▅▃▁▃")[phase % 4]
    ln = Line(bg=BG_PANEL)
    ln.add(" │ ", S_BORDER_HI)
    ln.add(f" {glyph} ", S_EMERALD_HI)
    ln.add("ASSIMILATING  ", S_EMERALD)
    ln.add(wave + "  ", S_CYAN)
    if bar_w >= 8:
        pos = 0 if reduced else (phase % bar_w)
        track = "".join("━" if idx == pos else ("═" if idx == (pos - 1) % bar_w else "─")
                        for idx in range(bar_w))
        ln.add(track + "  ", S_JADE)
    ln.add(truncate(model, 24), S_MINT)
    ln.add("  ·  ^X cancel", S_SLATE)
    return [ln]
