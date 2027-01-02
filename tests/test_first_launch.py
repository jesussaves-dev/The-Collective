"""Drive real launches and worker processes against a disposable authenticated API."""
import json
import os
import pty
import select
import sqlite3
import subprocess
import sys
import termios
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness import preferences as prefs
from harness.cli import main
from harness.provider import ProviderConfigError

REPO = Path(__file__).resolve().parents[1]
KEY = 'fixture-only-do-not-display'


@pytest.fixture
def server(tmp_path, monkeypatch):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, obj):
            good = self.headers.get('Authorization') == 'Bearer ' + KEY
            self.send_response(200 if good else 401)
            self.end_headers()
            self.wfile.write(json.dumps(obj if good else {'error': KEY}).encode())

        def do_GET(self):
            assert self.headers['User-Agent'].startswith('Unimatrix/')
            requests.append(self.path)
            self.respond({'data': [{'id': name} for name in ['hy4-flash', 'glm-5.4', KEY]]})

        def do_POST(self):
            message = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert self.headers['User-Agent'].startswith('Unimatrix/')
            message['session_header'] = self.headers.get('x-opencode-session')
            requests.append(message)
            self.respond({'choices': [{'message': {'content': 'Reply via ' + message['model']}}]})

    for var in ('UNIMATRIX_MODEL', 'UNIMATRIX_API_KEY', 'OPENCODE_API_KEY', 'UNIMATRIX_BASE_URL', 'XDG_CONFIG_HOME'):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv('HOME', str(tmp_path))
    http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=http.serve_forever, kwargs={'poll_interval': 0.02})
    thread.start()
    try:
        url = f'http://127.0.0.1:{http.server_port}/v1'
        monkeypatch.setitem(prefs.ENDPOINTS, 'opencode-go', url)
        # Replace only the fixed provider origin and desktop keyring in child
        # processes. No actual credentials, local keyring or external network.
        (tmp_path / 'sitecustomize.py').write_text(f'''
from harness import preferences as p, provider
provider.DEFAULT_BASE_URL = p.ENDPOINTS['opencode-go'] = {url!r}
p.KEYRING = {str(tmp_path / 'keyring')!r}
''')
        helper = tmp_path / 'keyring'
        helper.write_text('''#!/usr/bin/env python3
import sys
from pathlib import Path
f = Path.home() / ('item-' + sys.argv[-1])
if sys.argv[1] == 'store': f.write_text(sys.stdin.read())
elif sys.argv[1] == 'lookup': print(f.read_text())
elif sys.argv[1] == 'clear': f.unlink()
''')
        helper.chmod(0o700)
        yield requests
    finally:
        http.shutdown()
        thread.join()
        http.server_close()


def seed_omp(home):
    db = home / '.omp/agent/agent.db'
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    with conn:
        conn.execute('CREATE TABLE auth_credentials(id INTEGER PRIMARY KEY, provider, credential_type, data, salt, disabled_cause)')
        conn.executemany('INSERT INTO auth_credentials VALUES(?,?,?,?,?,?)', [
            (7, 'opencode-go', 'api_key', json.dumps({'key': KEY}), None, None),
            (8, 'openai-codex', 'oauth', '{}', None, None),
            (9, 'openai', 'api_key', '{}', None, 'disabled'),
            (10, 'openai', 'api_key', '{}', 'encrypted', None)])
    conn.close()
    return db


@contextmanager
def launch(home, *args):
    master, slave = pty.openpty()
    termios.tcsetwinsize(slave, (24, 90))
    old = termios.tcgetattr(slave)
    env = {'PATH': os.environ['PATH'], 'HOME': str(home), 'TERM': 'xterm', 'NO_COLOR': '1',
           'PYTHONPATH': os.pathsep.join(map(str, (home, REPO))), 'PYTHONDONTWRITEBYTECODE': '1',
           'UNIMATRIX_REDUCED_MOTION': '1', 'UNIMATRIX_ROOT': str(home)}
    proc = subprocess.Popen([sys.executable, str(REPO / 'bin/unimatrix'), *args], cwd=home,
                            env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
    output = bytearray()

    def expect(text, send=''):
        if send:
            os.write(master, send.encode())
        start = len(output)
        end = time.monotonic() + 5
        while text.encode() not in output[start:]:
            if not select.select([master], [], [], max(0, end-time.monotonic()))[0]:
                pytest.fail(f'Missing {text}: {bytes(output[-500:]).decode(errors="replace").replace(KEY, "[redacted]")}')
            output.extend(os.read(master, 65536))
            if KEY.encode() in output:
                pytest.fail('credential visible in terminal')
        return bytes(output[start:])

    try:
        yield expect
        os.write(master, b'\x04')
        assert proc.wait(timeout=3) == 0
        assert termios.tcgetattr(slave) == old
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        os.close(master)
        os.close(slave)


def test_drone_sends_opencode_session(tmp_path, server, monkeypatch):
    from harness import drone, provider
    url = prefs.ENDPOINTS['opencode-go']
    monkeypatch.setattr(provider, 'DEFAULT_BASE_URL', url)
    work = tmp_path / 'work'
    work.mkdir()
    client = provider.Provider(api_key=KEY, base_url=url, model='hy4-flash')
    for task in ('build', 'review'):
        assert drone.run_drone('reply OK', 'analyst', work, root=tmp_path / 'data',
                               swarm='synthetic', task=task, provider=client) == 0
    assert len({request['session_header'] for request in server}) == 2
    assert all(len(request['session_header']) == 36 for request in server)


def test_fresh_key_setup_chat_switch_resume_and_remove(tmp_path, server):
    with launch(tmp_path) as expect:
        expect('First connection')
        expect('Add provider', 'a\r')
        expect('Continue?', '1\r')
        expect('API key (hidden)', 'y\r')
        expect('Connected · 2 models', '\x1b[200~' + KEY + '\x1b[201~\r')
        expect('opencode-go/glm-5.4', '1\r')
        assert server == ['/v1/models']
        expect('Credential removed', '\x1b[200~' + KEY + '\x1b[201~')
        frame = expect('Reply via glm-5.4', 'hello\r')
        if b'Transmitting' in frame.rsplit(b'\x1b[H', 1)[-1]:
            expect('Reply via glm-5.4')
        expect('Providers', '\x0f')
        expect('Choose provider', 'm\r')
        expect('Select model', '1\r')
        expect('Selected opencode-go/hy4-flash', '2\r')
        expect('Reply via hy4-flash', 'again\r')
    assert server[-1]['model'] == 'hy4-flash'
    assert server[1]['session_header'] == server[-1]['session_header']
    assert len(server[1]['session_header']) == 36
    assert any(msg['content'] == 'hello' for msg in server[-1]['messages'])
    with launch(tmp_path) as expect:
        expect('Reply via hy4-flash')
        expect('Providers', '\x0f')
        expect('Choose provider', 't\r')
        expect('Connected to opencode-go', '1\r')
        expect('Drone roles', 'r\r')
        expect('automatic', '4\r')
        expect('Choice', '2\r')
        assert prefs.role_models() == {'builder': 'opencode-go/glm-5.4'}
        expect('Choose provider', 'x\r')
        expect('Remove binding', '1\r')
        expect('First connection', 'y\r')
    assert not list(tmp_path.glob('item-*')) and not prefs.role_models()
    files = list((tmp_path / 'sessions').glob('*.jsonl'))
    assert len(files) == 1 and files[0].name.startswith('chat-')
    assert KEY not in files[0].read_text() and KEY not in prefs.path().read_text()


def test_omp_decline_link_resume_disable_and_new_session(tmp_path, server):
    db = seed_omp(tmp_path)
    before = db.read_bytes()
    with launch(tmp_path) as expect:
        expect('Link OMP')
        expect('Link OMP account', 'i\r')
        expect('Link and test?', '1\r')
        expect('First connection', 'n\r')
        assert server == [] and not prefs.path().exists()
        expect('Link OMP account', 'i\r')
        expect('Link and test?', '1\r')
        expect('Connected · 2 models', 'y\r')
        expect('Collective link ready', '2\r')
        expect('Reply via hy4-flash', 'test\r')
    assert db.read_bytes() == before and not list(tmp_path.glob('item-*'))
    assert prefs.path().stat().st_mode & 0o777 == 0o600
    assert KEY not in prefs.path().read_text()
    assert prefs.resolve()[1] == 'opencode-go/hy4-flash'
    assert main(['chat', '--new', '--root', str(tmp_path), '--prompt', 'second', '--no-recall']) == 0
    assert len(list((tmp_path / 'sessions').glob('*.jsonl'))) == 2
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE auth_credentials SET disabled_cause='revoked' WHERE id=7")
    with pytest.raises(ProviderConfigError, match='Relink'):
        prefs.resolve()


def test_environment_is_separate_and_echo_is_not_persisted(tmp_path, server, monkeypatch, capsys):
    seed_omp(tmp_path)
    data = {'active': 'opencode-go', 'profiles': {'opencode-go': {'auth': 7,
            'url': prefs.ENDPOINTS['opencode-go'], 'model': 'glm', 'models': ['glm']}}, 'roles': {}}
    prefs.save(data, prefs.load())
    monkeypatch.setenv('UNIMATRIX_BASE_URL', 'https://example.invalid/v1')
    with pytest.raises(ProviderConfigError, match='UNIMATRIX_API_KEY'):
        prefs.resolve()
    monkeypatch.setenv('UNIMATRIX_API_KEY', KEY)
    monkeypatch.setenv('UNIMATRIX_MODEL', 'automated')
    assert prefs.resolve()[0].model == 'automated'
    args = ['chat', '--root', str(tmp_path), '--no-recall', '--prompt']
    assert main(args + [KEY]) == 2
    assert main(args + ['safe'], transport=lambda *_: {'choices': [{'message': {'content': KEY}}]}) == 1
    out = capsys.readouterr()
    assert KEY not in out.out + out.err
    assert all(KEY not in f.read_text() for f in (tmp_path / 'sessions').glob('*.jsonl'))
    assert not server


def test_two_providers_and_custom_model(tmp_path, server):
    seed_omp(tmp_path)
    with launch(tmp_path, 'providers') as expect:
        expect('Link OMP')
        expect('Link OMP account', 'i\r')
        expect('Link and test?', '1\r')
        expect('Connected · 2 models', 'y\r')
        expect('\x1b[?2004l', '1\r')
    with launch(tmp_path) as expect:
        expect('opencode-go/glm-5.4')
        expect('Providers', '\x0f')
        expect('Custom OpenAI-compatible', 'a\r')
        expect('Profile name', '7\r')
        expect('API base URL', 'local\r')
        expect('Continue?', prefs.ENDPOINTS['opencode-go'] + '\r')
        expect('API key (hidden)', 'y\r')
        expect('Connected · 2 models', KEY + '\r')
        expect('Selected local/custom', 'custom\r')
        expect('Providers', '\x0f')
        expect('Choose provider', 'm\r')
        expect('Select model', '1\r')
        expect('Selected opencode-go/hy4-flash', '2\r')
    data = prefs.load()
    assert data['active'] == 'opencode-go'
    assert data['profiles']['local']['model'] == 'custom'
    assert server == ['/v1/models', '/v1/models']


def test_short_key_and_failed_cleanup(tmp_path, server, monkeypatch):
    from harness import setup
    station = object.__new__(setup.Station)
    station.fd = 0
    monkeypatch.setattr(os, 'get_terminal_size', lambda fd: os.terminal_size((90, 24)))
    station.write = lambda text: None
    station.screen = lambda *rows: screens.append(rows)
    screens = []
    monkeypatch.setattr(setup, 'discover', lambda url, key: ['hy4-flash', 'alpha'])
    monkeypatch.setattr(prefs, 'store_key', lambda url, key: 'a' * 32)
    monkeypatch.setattr(prefs, 'credential', lambda *args: 'a')

    def fail_clear(item):
        raise ProviderConfigError('locked')

    monkeypatch.setattr(prefs, 'forget', fail_clear)
    answers = iter(['a', '1', 'y', 'a', '1', 'm', '1', '2', 'x', '1', 'y', ''])
    station.ask = lambda *args, **kwargs: next(answers)
    first = station.manage(None, '')
    assert first == 'opencode-go/hy4-flash'
    second = station.manage(first, '')
    assert second == 'opencode-go/alpha'
    assert station.manage(second, '') is None
    assert not prefs.load()['profiles']
    assert 'Changes saved' in str(screens[-1])
    assert first not in str(screens[-1]) and second not in str(screens[-1])


def test_provider_errors_do_not_save_keys(tmp_path, server):
    with launch(tmp_path) as expect:
        expect('First connection')
        expect('Add provider', 'a\r')
        expect('Continue?', '1\r')
        expect('API key (hidden)', 'y\r')
        expect('authentication failed', 'incorrect\r')
    assert not prefs.path().exists() and not list(tmp_path.glob('item-*'))
