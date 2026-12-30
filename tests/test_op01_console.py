"""Drive the real console and its turn subprocess with an offline transport."""
import os
import pty
import select
import subprocess
import sys
import termios
import time
import unicodedata
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from harness.gather import build_view, render_frame
from harness.sessions import SessionStore


def test_session_selection_and_cell_width(tmp_path):
    store = SessionStore(tmp_path)
    for sid in ('z', 'a'):
        store.append(sid, {'type': 'user', 'content': sid})
    os.utime(tmp_path / 'sessions/z.jsonl', (1, 1))
    view = build_view(tmp_path, conversation=True)
    assert view['messages'] == [('user', 'a')]
    assert build_view(tmp_path, 'missing', conversation=True)['messages'] == []
    view['objective'] = 123
    assert '123' in render_frame(view, 80, 24)[0]
    view['objective'] = '資料e\u0301' * 60
    for width, height in ((42, 14), (160, 48), (12, 4)):
        lines = render_frame(view, width, height)
        assert len(lines) == height
        for line in lines:
            assert sum(1 + (unicodedata.east_asian_width(c) in 'WF') for c in line
                       if not unicodedata.combining(c)) == width


def test_directory_watch_receives_in_place_appends(tmp_path):
    import pytest
    from harness.console import Watch

    if not sys.platform.startswith('linux'):
        pytest.skip('inotify is Linux-only')
    paths = [tmp_path / 'sessions/demo.jsonl', tmp_path / 'index/brain.db-wal']
    for path in paths:
        path.parent.mkdir()
        path.touch()
    watch = Watch(tmp_path, None)
    try:
        assert watch.fd >= 0 and watch.complete
        for path in paths:
            with path.open('ab', buffering=0) as stream:
                stream.write(b'additional data')
                assert select.select([watch.fd], [], [], 1)[0]
                watch.drain()
            # Drain CLOSE_WRITE separately to avoid mistaking it for the next append.
            if select.select([watch.fd], [], [], 0)[0]:
                watch.drain()
    finally:
        watch.close()


def test_chat_switch_paste_telemetry_cancel_and_reap(tmp_path):
    (tmp_path / 'sitecustomize.py').write_text('''
import signal
from harness.provider import Provider

def offline(self, request, timeout):
    if request['messages'][-1]['content'] == 'hold':
        signal.pause()
    return {'choices': [{'message': {'role': 'assistant', 'content': 'Queen replied'}}],
            'model': 'served', 'context_window': 4096,
            'usage': {'prompt_tokens': 11, 'completion_tokens': 5, 'cost': 0.02,
                      'prompt_tokens_details': {'cached_tokens': 9}}}
Provider._default_transport = offline
''')
    env = {'PATH': os.environ['PATH'], 'TERM': 'xterm-256color', 'NO_COLOR': '1',
           'PYTHONPATH': os.pathsep.join(map(str, (tmp_path, REPO))),
           'PYTHONDONTWRITEBYTECODE': '1', 'UNIMATRIX_API_KEY': 'offline-only',
           'UNIMATRIX_MODEL': 'offline', 'UNIMATRIX_BASE_URL': 'https://127.0.0.1:1'}
    master, slave = pty.openpty()
    termios.tcsetwinsize(slave, (24, 80))
    old = termios.tcgetattr(slave)
    proc = subprocess.Popen([sys.executable, 'bin/unimatrix', 'chat', '--root', str(tmp_path),
                             '--session', 'demo', '--no-recall', '--reduced-motion'],
                            cwd=REPO, env=env, stdin=slave, stdout=slave, stderr=slave,
                            start_new_session=True)

    def expect(text, keys=b''):
        if keys:
            os.write(master, keys)
        buf = b''
        end = time.monotonic() + 5
        while text.encode() not in buf:
            if not select.select([master], [], [], max(0, end - time.monotonic()))[0]:
                raise AssertionError((text, buf[-2048:]))
            buf += os.read(master, 65536)
        return buf

    try:
        expect('Collective link ready')
        expect('draft text', b'\x1b[200~draft\ntext\x1b[201~')
        expect('COMMAND CENTER', b'\x07')
        expect('COMMAND INTERFACE', b'?')
        expect('Activity motion   reduced', b's')
        expect('Activity motion   enabled', b'm')
        expect('Activity motion   reduced', b'm')
        expect('latest first', b'l')
        expect('draft text', b'\x07')
        assert not SessionStore(tmp_path).load('demo')
        reply = expect('cost 0.02', b'\r')
        assert b'Queen replied' in reply and b'in 11 / ctx 4096' in reply and b'cache 9' in reply
        # The persisted reply can precede child exit. Wait for the idle frame.
        if b'Transmitting' in reply.rsplit(b'\x1b[H', 1)[-1]:
            expect('cost 0.02')
        expect('hold', b'hold\r')
        expect('Turn stopped', b'\x18')
        os.write(master, b'\x04')
        assert proc.wait(timeout=3) == 0
        assert termios.tcgetattr(slave) == old
        events = SessionStore(tmp_path).load('demo')
        assert [e['content'] for e in events if e['type'] == 'user'] == ['draft text', 'hold']
        assert [e['content'] for e in events if e['type'] == 'assistant'] == ['Queen replied']
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=3)
        os.close(master)
        os.close(slave)
