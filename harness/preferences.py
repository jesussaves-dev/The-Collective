"""User-scoped provider bindings. Never load credentials or endpoints from a project."""
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from . import router
from .discovery import valid_model
from .provider import (_TIMEOUT_ENV, DEFAULT_BASE_URL, DEFAULT_CONNECT_TIMEOUT, DEFAULT_DEADLINE, DEFAULT_TIMEOUT,
                       MAX_TIMEOUT, MIN_TIMEOUT, Provider, ProviderConfigError, _validate_base_url, is_loopback,
                       offline)

_ENV_PROVIDER = ('UNIMATRIX_MODEL', 'UNIMATRIX_BASE_URL', 'UNIMATRIX_API_KEY', 'OPENCODE_API_KEY')
ENDPOINTS = {'opencode-go': DEFAULT_BASE_URL, 'openai': 'https://api.openai.com/v1',
             'openrouter': 'https://openrouter.ai/api/v1', 'deepseek': 'https://api.deepseek.com/v1',
             'groq': 'https://api.groq.com/openai/v1', 'mistral': 'https://api.mistral.ai/v1'}
KEYRING = '/usr/bin/secret-tool'
ERROR = 'Invalid provider preferences. Repair or move unimatrix/providers.json in your user config.'
CHAT_MAX_STEPS_DEFAULT = 24
CHAT_MAX_STEPS_MIN = 8
CHAT_MAX_STEPS_MAX = 200
# Seconds: (default, lowest, highest). What each one limits: provider.py.
TIMEOUTS = {'default': (DEFAULT_TIMEOUT, MIN_TIMEOUT, MAX_TIMEOUT), 'connect': (DEFAULT_CONNECT_TIMEOUT, 1, 60),
            'deadline': (DEFAULT_DEADLINE, 60, 3600)}


def path():
    parent = Path(os.environ.get('XDG_CONFIG_HOME', ''))
    if not parent.is_absolute():
        parent = Path.home() / '.config'
    return parent / 'unimatrix' / 'providers.json'


def endpoint(url):
    try:
        parts = urlsplit(_validate_base_url(url))
        if (parts.query or parts.fragment or parts.username is not None or not url.isascii()
                or '\\' in url or parts.port == 0):
            raise ValueError
    except ValueError:
        raise ProviderConfigError('Use an HTTPS API base URL without credentials, query or fragment.') from None
    return url.rstrip('/')


def chat_max_steps():
    """Steps of one Queen turn. An unreadable settings file never blocks chat."""
    try:
        return load().get('chat_max_steps', CHAT_MAX_STEPS_DEFAULT)
    except ProviderConfigError:
        return CHAT_MAX_STEPS_DEFAULT


def valid_name(name):
    return bool(re.fullmatch('[a-z][a-z0-9-]{0,39}', name))


def _check_timeouts(value):
    """Raises ValueError with a sentence that names the wrong value."""
    if not isinstance(value, dict) or set(value) - {*TIMEOUTS, 'models'}:
        raise ValueError('timeouts: use default, connect, deadline and models')
    models = value.get('models', {})
    if not isinstance(models, dict):
        raise ValueError('timeouts.models must map profile/model to seconds')
    rows = [(k, v, TIMEOUTS[k]) for k, v in value.items() if k != 'models']
    for label, seconds in models.items():
        name, _, mid = str(label).partition('/')
        if not valid_name(name) or not valid_model(mid):
            raise ValueError('a per-model timeout is set for profile/model (env/model for a model from the environment)')
        rows.append((label, seconds, TIMEOUTS['default']))
    for label, seconds, (_, low, high) in rows:
        if type(seconds) not in (int, float) or not low <= seconds <= high:
            raise ValueError(f'timeout {label} must be between {low:g} and {high:g} seconds')
    longest = max([value.get('default', DEFAULT_TIMEOUT), *models.values()])
    if value.get('deadline', DEFAULT_DEADLINE) < longest:
        raise ValueError(f'the deadline must not be shorter than the longest timeout ({longest:g} seconds)')


def timeouts():
    """The effective settings: {default, connect, deadline, models}."""
    saved = (_read() or {}).get('timeouts', {})
    return {**{k: saved.get(k, v[0]) for k, v in TIMEOUTS.items()}, 'models': dict(saved.get('models', {}))}


def with_timeouts(data, changes):
    """``data`` with some of them changed; None returns one to its default."""
    merged = dict(data.get('timeouts', {}))
    if not isinstance(changes.get('models', {}), dict):
        raise ProviderConfigError('timeouts.models must map profile/model to seconds')
    models = {**merged.get('models', {}), **changes.get('models', {})}
    merged.update({k: v for k, v in changes.items() if k != 'models'})
    merged['models'] = {k: v for k, v in models.items() if v is not None}
    merged = {k: v for k, v in merged.items() if v is not None and v != {}}
    try:
        _check_timeouts(merged)
    except ValueError as exc:
        raise ProviderConfigError(str(exc)) from None
    data = {k: v for k, v in data.items() if k != 'timeouts'}
    return {**data, 'timeouts': merged} if merged else data


def set_timeouts(changes):
    previous = load()
    save(with_timeouts(previous, changes), previous)
    return timeouts()


def _limits(label):
    """Provider arguments for one model. UNIMATRIX_PROVIDER_TIMEOUT wins over
    the saved silence limit. A settings file that cannot be read does not stop
    a provider that needs nothing from it."""
    try:
        saved = timeouts()
    except ProviderConfigError:
        return {}
    out = {'connect_timeout': saved['connect'], 'deadline': saved['deadline']}
    if os.environ.get(_TIMEOUT_ENV) is None:
        out['timeout'] = saved['models'].get(label, saved['default'])
    return out


def _from_env(transport):
    provider = Provider(transport=transport)
    limits = _limits(f'env/{provider.model}')
    return Provider(transport=transport, **limits) if limits else provider


def _validate(data):
    if not isinstance(data, dict):
        raise ValueError
    if not {'active', 'profiles', 'roles'} <= set(data) <= {'active', 'profiles', 'roles', 'chat_max_steps', 'timeouts'}:
        raise ValueError
    if 'chat_max_steps' in data:
        steps = data['chat_max_steps']
        if type(steps) is not int or not CHAT_MAX_STEPS_MIN <= steps <= CHAT_MAX_STEPS_MAX:
            raise ValueError
    _check_timeouts(data.get('timeouts', {}))
    profiles = data['profiles']
    if not isinstance(profiles, dict) or not isinstance(data['roles'], dict):
        raise ValueError
    if data['active'] not in profiles and (profiles or data['active'] is not None):
        raise ValueError
    for name, item in profiles.items():
        if not valid_name(name) or not isinstance(item, dict) or set(item) != {'url', 'auth', 'model', 'models'}:
            raise ValueError
        url, auth, models = item['url'], item['auth'], item['models']
        if not isinstance(url, str) or endpoint(url) != ENDPOINTS.get(name, url):
            raise ValueError
        if not isinstance(models, list) or item['model'] not in models or not all(map(valid_model, models)):
            raise ValueError
        if type(auth) is int:
            if auth <= 0 or name not in ENDPOINTS or url != ENDPOINTS[name]:
                raise ValueError
        elif not isinstance(auth, str) or not re.fullmatch('[0-9a-f]{32}', auth):
            raise ValueError
    for role, model in data['roles'].items():
        if role not in router.WRITER_ROLES or not isinstance(model, str):
            raise ValueError
        name, _, mid = model.partition('/')
        if mid not in profiles.get(name, {}).get('models', []):
            raise ValueError


def load() -> dict:
    return _read() or {'active': None, 'profiles': {}, 'roles': {}, 'chat_max_steps': CHAT_MAX_STEPS_DEFAULT}


def _read():
    try:
        data = json.loads(path().read_text(encoding='utf-8'))
        _validate(data)
        return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, RecursionError, ProviderConfigError):
        raise ProviderConfigError(ERROR) from None


def save(data, previous):
    dest = path()
    try:
        _validate(data)
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with dest.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if load() != previous:
                raise ProviderConfigError('Preferences changed elsewhere. Reopen providers and retry.')
            with tempfile.NamedTemporaryFile('w', dir=dest.parent, delete=False) as tmp:
                try:
                    json.dump(data, tmp, indent=2)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    os.replace(tmp.name, dest)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
    except (OSError, ValueError, TypeError):
        raise ProviderConfigError('Cannot save providers. Check configuration values and user config permissions.') from None


def role_models():
    return load()['roles']


def first_available(bindings):
    """The first of these that the active saved provider offers. None if the
    environment names the provider, or it offers none of them."""
    if offline() or any(os.getenv(k) for k in _ENV_PROVIDER):
        return None
    try:
        data = load()
    except ProviderConfigError:
        return None
    name = data['active']
    models = (data['profiles'].get(name) or {}).get('models') or []
    return next((b for b in bindings if b.partition('/')[0] == name and b.partition('/')[2] in models), None)


@contextmanager
def _omp():
    # Never initialize, migrate, refresh or write the OMP database. Use live WAL
    # snapshots only when the sidecars already exist; immutable ignores WAL.
    db = Path.home() / '.omp/agent/agent.db'
    wal = db.with_name('agent.db-wal').exists()
    if wal and not db.with_name('agent.db-shm').exists():
        raise ProviderConfigError('OMP database is busy. Open OMP and retry the link.')
    uri = db.as_uri() + ('?mode=ro' if wal else '?mode=ro&immutable=1')
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as conn:
            yield conn
    except sqlite3.Error:
        raise ProviderConfigError('Cannot read OMP provider metadata. Check OMP or add an API key.') from None


def candidates():
    if not (Path.home() / '.omp/agent/agent.db').is_file():
        return [], 0
    with _omp() as db:
        rows = db.execute('SELECT id, provider, credential_type, salt IS NULL FROM auth_credentials '
                          'WHERE disabled_cause IS NULL ORDER BY provider, id').fetchall()
    available = [(name, ident) for ident, name, kind, plain in rows
                 if kind == 'api_key' and plain and name in ENDPOINTS and type(ident) is int]
    return available, len(rows) - len(available)


def _keyring(action, url, ident, key=None):
    args = [KEYRING, action]
    if action == 'store':
        args.append('--label=Unimatrix provider')
    args += ['application', 'unimatrix', 'endpoint', url, 'binding', ident]
    try:
        result = subprocess.run(args, input=key or '', text=True, timeout=20, check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return result.stdout.rstrip('\n')
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ProviderConfigError('Keyring unavailable. Install secret-tool, unlock Secret Service or link OMP.') from None


def store_key(url, key):
    ident = uuid.uuid4().hex
    _keyring('store', url, ident, key)
    return ident


def forget(item):
    if isinstance(item['auth'], str):
        _keyring('clear', item['url'], item['auth'])


def credential(name, item):
    if offline():
        raise ProviderConfigError('Offline: saved provider keys are not used.')
    ident = item['auth']
    if isinstance(ident, str):
        return _keyring('lookup', item['url'], ident)
    if name in ENDPOINTS and item['url'] == ENDPOINTS[name]:
        with _omp() as db:
            row = db.execute("SELECT data FROM auth_credentials WHERE id=? AND provider=? AND "
                             "credential_type='api_key' AND disabled_cause IS NULL AND salt IS NULL",
                             (ident, name)).fetchone()
        try:
            value = json.loads(row[0])['key'] if row else None
            if isinstance(value, str) and value.strip():
                return value
        except (ValueError, TypeError, KeyError, RecursionError):
            pass
    raise ProviderConfigError('OMP key unavailable. Relink the account or add a new key.')


def resolve(transport=None, binding=None):
    # A rehearsal: saved providers (all live) and role bindings do not apply,
    # and their keys are not read.
    if offline():
        provider = _from_env(transport)
        if transport is None and not is_loopback(provider.base_url):
            raise ProviderConfigError('Offline: set UNIMATRIX_BASE_URL to a provider on this machine.')
        return provider, 'env'
    # Environment and saved configurations are separate units. Never combine
    # a saved credential with a shell-supplied destination (or vice versa).
    if binding == 'env' or (binding is None and any(os.getenv(k) for k in _ENV_PROVIDER)):
        return _from_env(transport), 'env'
    data = load()
    name = data['active']
    if not name and binding is None:
        return _from_env(transport), 'env'
    if binding:
        name, _, mid = binding.partition('/')
    item = data['profiles'].get(name)
    if not item or (binding and mid not in item['models']):
        raise ProviderConfigError('Selected provider changed. Reopen providers to select a model.')
    model = mid if binding else item['model']
    return Provider(api_key=credential(name, item), base_url=item['url'], model=model,
                    transport=transport, environ={}, **_limits(f'{name}/{model}')), f'{name}/{model}'
