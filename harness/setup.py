"""Provider station, shared by first launch and the running console."""
import copy
import os
import re
import shutil
import signal
import sys
import termios
import tty

from . import preferences as prefs, router
from .discovery import discover, valid_model
from .provider import ProviderConfigError, ProviderError, _matches_key, load_config
from .theme import (
    BG_ALERT,
    BG_ERR,
    BG_HEADER,
    BG_PANEL,
    BG_VOID,
    C_BRIGHT,
    C_CYAN,
    C_EMERALD,
    C_HEADER,
    C_SLATE,
    C_TEXT,
    Line,
    S_ALERT_TEXT,
    S_AMBER,
    S_AMBER_BOLD,
    S_BADGE_AMBER,
    S_BADGE_EMERALD,
    S_BADGE_ROSE,
    S_BORDER,
    S_BORDER_AMBER,
    S_BORDER_CYAN,
    S_BORDER_HI,
    S_BRIGHT,
    S_CYAN,
    S_CYAN_BOLD,
    S_EMERALD,
    S_EMERALD_HI,
    S_JADE,
    S_JADE_DARK,
    S_KEYCAP,
    S_KEYCAP_CYAN,
    S_MINT,
    S_MUTED,
    S_ROSE,
    S_SLATE,
    S_TEXT,
    cell_width,
    style,
    truncate,
)

_PROVIDER_HINTS = {
    'opencode-go': 'strict-go · ZDR eligible',
    'openai': 'api.openai.com/v1',
    'openrouter': 'multi-provider gateway',
    'deepseek': 'api.deepseek.com/v1',
    'groq': 'low-latency inference',
    'mistral': 'api.mistral.ai/v1',
    'Custom OpenAI-compatible': 'self-hosted or custom endpoint',
}

_ACTION_RE = re.compile(r'^([a-z])\s{2,}(.+)$')
_NUM_RE = re.compile(r'^\s*(\d+)\s{2,}(.+)$')

_S_HDR_BRAND = style(C_EMERALD, C_HEADER, bold=True)
_S_HDR_TAG = style(C_BRIGHT, C_HEADER, bold=True)
_S_HDR_SEP = style(C_SLATE, C_HEADER)
_S_HDR_DIM = style(C_CYAN, C_HEADER)
_S_HIDDEN_TAG = style(C_TEXT, C_HEADER)


def _mini_cube_rows():
    return [
        [('  ', None), ('╱', S_CYAN), ('▀▀▀▀▀', S_EMERALD), ('╱', S_CYAN), ('▌', S_JADE_DARK)],
        [('┏', S_EMERALD), ('━━━━━━━', S_EMERALD), ('┓', S_EMERALD), ('▓▌', S_JADE_DARK)],
        [('┃', S_EMERALD), ('  ', None), ('▣', S_EMERALD_HI), ('  ', None), ('┃', S_EMERALD), ('╱', S_JADE_DARK)],
        [('┗', S_EMERALD), ('━━━━━━━', S_EMERALD), ('┛', S_EMERALD)],
    ]


class Back(Exception):
    pass


class Station:
    def __init__(self):
        self.fd = sys.stdin.fileno()
        self.color = not os.getenv('NO_COLOR') and os.getenv('TERM') != 'dumb'

    def write(self, text):
        sys.stdout.write(text)
        sys.stdout.flush()

    def _term_width(self) -> int:
        try:
            cols = os.get_terminal_size(self.fd).columns
        except OSError:
            cols = shutil.get_terminal_size((92, 28)).columns
        return max(60, min(cols, 108))

    def _render_styled_row(self, raw: str, inner: int) -> Line:
        ln = Line(bg=BG_PANEL).add('│ ', S_BORDER)
        text = str(raw)
        if not text:
            ln.pad_to(inner + 2, sgr=BG_PANEL).add(' │', S_BORDER)
            return ln

        # Active connection pill row
        if text.startswith('Active  '):
            val = text[len('Active  '):].strip()
            connected = bool(val) and val.lower() != 'not connected'
            ln.add(' ACTIVE LINK ', S_BADGE_EMERALD if connected else S_BADGE_AMBER)
            ln.add('  ', BG_PANEL)
            ln.add(truncate(val, max(8, inner - 16)), S_CYAN_BOLD if connected else S_AMBER)
            ln.pad_to(inner + 2, sgr=BG_PANEL).add(' │', S_BORDER)
            return ln

        # Error alert row
        if text.startswith('!! '):
            msg = text[3:].strip()
            err_ln = Line(bg=BG_ERR).add('│ ', S_ROSE)
            err_ln.add(' FAULT ', S_BADGE_ROSE).add(' ', BG_ERR)
            err_ln.add(truncate(msg, max(8, inner - 9)), S_ROSE)
            err_ln.pad_to(inner + 2, sgr=BG_ERR).add(' │', S_ROSE)
            return err_ln

        # Connected / confirmation banner row
        if text.startswith('Connected') or text.startswith('Changes saved'):
            ok_ln = Line(bg=BG_PANEL).add('│ ', S_BORDER_HI)
            ok_ln.add(' LINK OK ', S_BADGE_EMERALD).add(' ', BG_PANEL)
            ok_ln.add(truncate(text, max(8, inner - 11)), S_EMERALD)
            ok_ln.pad_to(inner + 2, sgr=BG_PANEL).add(' │', S_BORDER_HI)
            return ok_ln

        # Single-key action menu item (a, i, m, t, r, x)
        m_act = _ACTION_RE.match(text)
        if m_act:
            key, desc = m_act.group(1), m_act.group(2)
            key_style = S_KEYCAP_CYAN if key in ('a', 'i', 'm') else S_KEYCAP
            ln.add(f' {key} ', key_style).add('  ', BG_PANEL)
            if ' · ' in desc:
                head, _, tail = desc.partition(' · ')
                ln.add(head, S_BRIGHT)
                ln.add('  ·  ', S_MUTED)
                ln.add(truncate(tail, max(6, inner - len(head) - 12)), S_CYAN)
            else:
                ln.add(truncate(desc, max(8, inner - 6)), S_BRIGHT)
            ln.pad_to(inner + 2, sgr=BG_PANEL).add(' │', S_BORDER)
            return ln

        # Numbered choice item (from pick())
        m_num = _NUM_RE.match(text)
        if m_num:
            num, label = m_num.group(1), m_num.group(2)
            idx_badge = f'{int(num):>2}'
            ln.add(f' {idx_badge} ', S_KEYCAP).add('  ', BG_PANEL)
            if '  ·  ' in label:
                head, _, tail = label.partition('  ·  ')
                ln.add(head, S_BRIGHT).add('  ·  ', S_MUTED)
                ln.add(truncate(tail, max(6, inner - len(head) - 13)), S_CYAN)
            else:
                hint = _PROVIDER_HINTS.get(label)
                if hint and inner >= 46:
                    max_lbl = max(12, inner - len(hint) - 10)
                    lbl_t = truncate(label, max_lbl)
                    ln.add(lbl_t, S_BRIGHT)
                    gap = max(2, inner - 6 - cell_width(lbl_t) - len(hint))
                    ln.add(' ' * gap, BG_PANEL).add(hint, S_SLATE)
                else:
                    ln.add(truncate(label, max(8, inner - 7)), S_BRIGHT)
            ln.pad_to(inner + 2, sgr=BG_PANEL).add(' │', S_BORDER)
            return ln

        # Saved providers summary
        if text.strip().startswith('Saved:'):
            _, _, rest = text.partition('Saved:')
            ln.add('  ◈ Saved uplinks: ', S_JADE)
            for idx, prov in enumerate(p.strip() for p in rest.split(',') if p.strip()):
                if idx:
                    ln.add('  ', BG_PANEL)
                ln.add(f' {prov} ', S_KEYCAP)
            ln.pad_to(inner + 2, sgr=BG_PANEL).add(' │', S_BORDER)
            return ln

        # URL line
        if text.startswith('http://') or text.startswith('https://'):
            ln.add('◈ Endpoint  ', S_SLATE)
            ln.add(truncate(text, max(8, inner - 12)), S_CYAN)
            ln.pad_to(inner + 2, sgr=BG_PANEL).add(' │', S_BORDER)
            return ln

        # Warning / replacement notice
        if text.startswith('Replaces ') or text.startswith('No model listing'):
            w_ln = Line(bg=BG_ALERT).add('│ ', S_BORDER_AMBER)
            w_ln.add('◈ ', S_AMBER_BOLD)
            w_ln.add(truncate(text, max(8, inner - 3)), S_ALERT_TEXT)
            w_ln.pad_to(inner + 2, sgr=BG_ALERT).add(' │', S_BORDER_AMBER)
            return w_ln

        # Indented note (e.g. skipped OMP entries)
        if text.startswith('    '):
            ln.add('  · ', S_MUTED)
            ln.add(truncate(text.strip(), max(8, inner - 4)), S_SLATE)
            ln.pad_to(inner + 2, sgr=BG_PANEL).add(' │', S_BORDER)
            return ln

        # General guidance / security attestation line
        ln.add('◈ ', S_JADE)
        ln.add(truncate(text, max(8, inner - 3)), S_TEXT)
        ln.pad_to(inner + 2, sgr=BG_PANEL).add(' │', S_BORDER)
        return ln

    def screen(self, title, *rows):
        if not getattr(self, 'color', False):
            self.write(f'\033[2J\033[H ▣  UNIMATRIX   /   {title}\n\n')
            for row in rows:
                self.write('  ' + row + '\n')
            return

        width = self._term_width()
        inner = max(40, width - 6)
        out: list[str] = ['\033[2J\033[H']

        # Top Borg chrome header
        hdr = Line(bg=BG_HEADER)
        hdr.add(' ▣ ', _S_HDR_BRAND)
        hdr.add('UNIMATRIX 01', _S_HDR_BRAND)
        hdr.add('  │  ', _S_HDR_SEP)
        hdr.add(str(title).upper(), _S_HDR_TAG)
        right_tag = 'SUBSPACE UPLINK STATION '
        if width - hdr.cell_len() > len(right_tag) + 2:
            hdr.add(' ' * (width - hdr.cell_len() - len(right_tag)), BG_HEADER)
            hdr.add(right_tag, _S_HDR_DIM)
        out.append(hdr.render(width, True))

        # Subtle mini-cube banner on primary station screens
        if title in ('First connection', 'Providers', 'Authorize provider'):
            cube = _mini_cube_rows()
            sub_lines = (
                ('SUBSPACE TRANSCEIVER', S_EMERALD),
                ('Credentials stay in your desktop keyring or read-only OMP link.', S_SLATE),
                ('Zero project-scoped secrets · GET /models verification only.', S_MUTED),
                ('', None),
            ) if title != 'Authorize provider' else (
                ('SECURITY ATTESTATION', S_AMBER_BOLD),
                ('Review the uplink endpoint and storage policy before authorizing.', S_SLATE),
                ('No conversation payload is transmitted during connection probe.', S_MUTED),
                ('', None),
            )
            out.append(Line(bg=BG_VOID).render(width, True))
            for i, cube_row in enumerate(cube):
                cln = Line(bg=BG_VOID).add('  ', BG_VOID)
                for seg_t, seg_s in cube_row:
                    cln.add(seg_t, seg_s)
                pad_gap = max(2, 16 - cln.cell_len())
                cln.add(' ' * pad_gap, BG_VOID)
                if i < len(sub_lines) and sub_lines[i][0]:
                    cln.add(truncate(sub_lines[i][0], max(12, width - 16)), sub_lines[i][1])
                out.append(cln.render(width, True))
            out.append(Line(bg=BG_VOID).render(width, True))
        else:
            out.append(Line(bg=BG_VOID).render(width, True))

        # Main framed Borg panel
        accent = S_BORDER_AMBER if title == 'Authorize provider' else (
            S_BORDER_CYAN if title in ('Drone roles', 'Select model') else S_BORDER_HI
        )
        title_str = f' ◈ {str(title).upper()} '
        fill_top = max(0, inner + 1 - cell_width(title_str))
        top = Line(bg=BG_PANEL).add('┏━', accent).add(title_str, S_BRIGHT)
        top.add('━' * fill_top + '┓', accent)
        out.append(' ' + top.render(inner + 4, True))

        # Breathing room top
        pad_row = Line(bg=BG_PANEL).add('│', S_BORDER)
        pad_row.pad_to(inner + 3, sgr=BG_PANEL).add('│', S_BORDER)
        out.append(' ' + pad_row.render(inner + 4, True))

        # Body rows (collapse leading empty note rows)
        cleaned_rows = list(rows)
        while cleaned_rows and cleaned_rows[0] == '':
            cleaned_rows.pop(0)
        for row in cleaned_rows:
            out.append(' ' + self._render_styled_row(row, inner).render(inner + 4, True))

        # Breathing room bottom + panel foot
        out.append(' ' + pad_row.render(inner + 4, True))
        foot = Line(bg=BG_PANEL).add('┗' + '━' * (inner + 2) + '┛', S_BORDER)
        out.append(' ' + foot.render(inner + 4, True))

        self.write('\n'.join(out) + '\n')

    def ask(self, label, *, hidden=False):
        # Never fall back to echoed input or a shell/readline history. Read one
        # byte at a time so a paste cannot spill into the next prompt.
        if getattr(self, 'color', False):
            hint_tag = f' \033[{_S_HIDDEN_TAG}m[HIDDEN]\033[0m' if hidden else ''
            self.write(f'\n  \033[{S_EMERALD}m❯\033[0m \033[{S_MINT}m{label}\033[0m{hint_tag}  ')
        else:
            self.write('\n  ❯ ' + label + '  ')
        value = ''
        paste = False
        while True:
            ch = os.read(self.fd, 1)
            if not ch or ch == b'\x04':
                raise EOFError
            if ch == b'\x1b':
                import select
                seq = b''
                while len(seq) < 5 and select.select([self.fd], [], [], 0.05)[0]:
                    part = os.read(self.fd, 1)
                    if not part:
                        raise EOFError
                    seq += part
                    if seq in (b'[200~', b'[201~'):
                        paste = seq == b'[200~'
                        break
                    if not seq or (len(seq) > 1 and seq[-1] in range(64, 127)):
                        break
                continue
            if ch in (b'\n', b'\r'):
                if paste:
                    continue
                self.write('\n')
                return value.strip()
            if ch in (b'\x7f', b'\x08', b'\x15'):
                count = len(value) if ch == b'\x15' else min(1, len(value))
                if not hidden:
                    self.write('\b \b' * count)
                value = value[:len(value)-count]
            elif b' ' <= ch <= b'~' and len(value) < 4096:
                value += ch.decode('ascii')
                if not hidden:
                    self.write(ch.decode('ascii'))

    def pick(self, title, choices, *, manual=False, note=''):
        start = 0
        while True:
            page = max(1, os.get_terminal_size(self.fd).lines - 12)
            rows = [f'{i+1:>3}  {name}' for i, name in enumerate(choices) if start <= i < start+page]
            hint = 'Number' + (' or model ID' if manual else '') + ' · Enter back'
            if len(choices) > page:
                cur_p = start // page + 1
                tot_p = (len(choices) - 1) // page + 1
                hint += f' · n/p page ({cur_p}/{tot_p})'
            self.screen(title, note, *rows)
            answer = self.ask(hint)
            if not answer:
                raise Back
            if answer.isdigit() and len(answer) < 8 and 1 <= int(answer) <= len(choices):
                return choices[int(answer)-1]
            if answer in ('n', 'p') and len(choices) > page:
                start = max(0, min(start + (page if answer == 'n' else -page),
                                   (len(choices)-1)//page*page))
            elif manual and valid_model(answer) and not answer.isdigit():
                return answer
            else:
                note = 'Choose a listed number or press Enter to go back.'

    def add(self, data, links, link):
        ident = None
        if link:
            labels = {f'{name}  ·  OMP account {ident}': (name, ident) for name, ident in links}
            label = self.pick('Link OMP account', list(labels), note='Only supported API keys are listed.')
            name, ident = labels[label]
            url = prefs.ENDPOINTS[name]
        else:
            name = self.pick('Add provider', [*prefs.ENDPOINTS, 'Custom OpenAI-compatible'])
            url = prefs.ENDPOINTS.get(name)
            if not url:
                name = self.ask('Profile name (lowercase, digits, hyphens)')
                if not prefs.valid_name(name) or name in prefs.ENDPOINTS:
                    raise ProviderConfigError('Choose a unique lowercase profile name starting with a letter.')
                url = prefs.endpoint(self.ask('API base URL · no key or query', hidden=True))
        old = data['profiles'].get(name)
        self.screen('Authorize provider', name, url,
                    'Read-only OMP link. No key is copied.' if link else 'API key stored in your desktop keyring.',
                    'Test with GET /models. No conversation is sent.',
                    'Your next chat message will include this session’s history.',
                    'Replaces your existing binding.' if old else '')
        if self.ask('Link and test? [y/N]' if link else 'Continue? [y/N]').lower() != 'y':
            raise Back
        key = (prefs.credential(name, {'auth': ident, 'url': url}) if link else
               self.ask('API key (hidden)', hidden=True))
        load_config(api_key=key, base_url=url, model='probe', environ={})
        if getattr(self, 'color', False):
            self.write(f'  \033[{S_CYAN}m◈ Probing GET /models…\033[0m\n')
        else:
            self.write('  Testing connection…\n')
        try:
            models = discover(url, key)
            note = f'Connected · {len(models)} models · {name}'
        except ProviderError as exc:
            if exc.status not in (404, 405):
                raise
            models, note = [], 'No model listing. Enter a model ID; access is unverified.'
        model = self.pick('Select model', models, manual=True, note=note)
        if _matches_key(model, key):
            raise ProviderConfigError('Invalid model selection.')
        if model not in models:
            models.append(model)
        if not link:
            ident = prefs.store_key(url, key)
        data['profiles'][name] = {'url': url, 'auth': ident, 'models': models, 'model': model}
        data['active'] = name
        data['roles'] = {r: m for r, m in data['roles'].items()
                         if not m.startswith(name+'/') or m.partition('/')[2] in models}
        return name

    def manage(self, current, error):
        while True:
            try:
                original = prefs.load()
                data = copy.deepcopy(original)
                profiles = data['profiles']
                try:
                    links, skipped = prefs.candidates()
                except ProviderConfigError as exc:
                    links, skipped = [], 0
                    error = error or str(exc)
                active = data['active']
                saved = active + '/' + profiles[active]['model'] if active else None
                rows = [f'Active  {current or saved or "not connected"}', '']
                if links:
                    rows.append('i   Link OMP · ' + ', '.join(n for n, _ in links))
                if skipped:
                    rows.append(f'    {skipped} other OMP entries · OAuth or incompatible, not imported')
                rows.append('a   Add provider / replace key')
                if profiles:
                    rows += ['m   Switch provider or model', 't   Test connection / refresh models',
                             'r   Drone role assignments', 'x   Remove provider',
                             '    Saved: ' + ', '.join(profiles)]
                if error:
                    rows += ['', error if error.startswith('Connected') else '!! ' + error]
                self.screen('Providers' if current or active else 'First connection', *rows)
                cmd = self.ask('Choice · Enter ' + ('chat' if current or active else 'quit')).lower()
                error = ''
                if not cmd:
                    return current or saved
                replaced = None
                if cmd == 'a' or (cmd == 'i' and links):
                    replaced = self.add(data, links, cmd == 'i')
                elif cmd == 'r' and profiles:
                    roles = {r + '  ·  ' + data['roles'].get(r, 'automatic'): r for r in router.WRITER_ROLES}
                    role = roles[self.pick('Drone roles', list(roles), note='Strict Go · policy and review gates still apply')]
                    choices = ['automatic']
                    for mid in profiles.get('opencode-go', {}).get('models', []):
                        full = 'opencode-go/' + mid
                        if router.is_safe_go_model(full) and (role != 'sentinel' or router.is_zdr_go_model(full)):
                            choices.append(full)
                    selected = self.pick(role, choices, note='Add OpenCode Go for eligible models.' if len(choices)==1 else '')
                    if selected == 'automatic':
                        data['roles'].pop(role, None)
                    else:
                        data['roles'][role] = selected
                elif cmd in ('m', 't', 'x') and profiles:
                    name = self.pick('Choose provider', list(profiles))
                    item = profiles[name]
                    if cmd == 'x':
                        if self.ask('Remove binding and its role assignments? [y/N]').lower() != 'y':
                            raise Back
                        del profiles[name]
                        data['roles'] = {r: v for r, v in data['roles'].items() if not v.startswith(name+'/')}
                        if name == active:
                            data['active'] = next(iter(profiles), None)
                        replaced = name
                    elif cmd == 't':
                        if getattr(self, 'color', False):
                            self.write(f'  \033[{S_CYAN}m◈ Probing GET /models…\033[0m\n')
                        else:
                            self.write('  Testing GET /models…\n')
                        found = discover(item['url'], prefs.credential(name, item))
                        item['models'] = list(dict.fromkeys(found + item['models']))
                        error = f'Connected to {name} · {len(found)} models returned'
                    else:
                        mid = self.pick('Select model', item['models'], manual=True,
                                        note=name + ' · Next message includes this session’s history.')
                        if _matches_key(mid, prefs.credential(name, item)):
                            raise ProviderConfigError('Invalid model selection.')
                        if mid not in item['models']:
                            item['models'].append(mid)
                        item['model'], data['active'] = mid, name
                else:
                    error = 'Choose an action from the list.'
                    continue
                try:
                    prefs.save(data, original)
                except ProviderConfigError as exc:
                    if replaced in profiles:
                        try:
                            prefs.forget(profiles[replaced])
                        except ProviderConfigError:
                            raise ProviderConfigError(
                                f'{exc} New key may remain in the desktop keyring; remove it there.'
                            ) from None
                    raise
                if cmd == 'x' and current and replaced and current.startswith(replaced+'/'):
                    current = None
                if cmd in ('m', 'a', 'i'):
                    name = data['active']
                    current = name + '/' + profiles[name]['model']
                if replaced in original['profiles']:
                    try:
                        prefs.forget(original['profiles'][replaced])
                    except ProviderConfigError:
                        error = 'Changes saved. Remove the old Unimatrix key from your desktop keyring.'
                        continue
                if cmd in ('m', 'a', 'i'):
                    return current
            except Back:
                continue
            except (ProviderConfigError, ProviderError) as exc:
                if str(exc) == prefs.ERROR:
                    raise
                error = str(exc)


def configure(current=None, error=''):
    station = Station()
    old = termios.tcgetattr(station.fd)
    def stop(sig, _frame):
        raise SystemExit(128 + sig)

    old_term = signal.signal(signal.SIGTERM, stop)
    old_hup = signal.signal(signal.SIGHUP, stop)
    try:
        tty.setcbreak(station.fd)
        station.write('\033[?2004h\033[?25h')
        return station.manage(current, error)
    except (EOFError, KeyboardInterrupt):
        return None
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGHUP, old_hup)
        termios.tcsetattr(station.fd, termios.TCSAFLUSH, old)
        station.write('\033[?2004l\033[2J\033[H')
