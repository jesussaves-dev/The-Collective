#!/usr/bin/python3 -I
"""The Collective's authority daemon: human-only decisions kept outside the
operator's uid (docs/security/THREAT-MODEL-AUTHORITY.md, docs/security/AUTHORITY.md).

Installed root-owned (for example /usr/local/lib/collective-authority/) and
run as the system user named in /etc/collective/authority.json. Its state
directory belongs to that user (mode 0700): nobody else can read or write
the pending requests, grants, stops, the TOTP seed or the audit log. Other
processes talk to it over one Unix socket, one JSON line each way; the
daemon identifies every peer with SO_PEERCRED, and clients check that the
socket is served by the configured user.

What the daemon decides:
  * a human-only act (approve a command, resume a stopped mission, deploy
    over a stop, raise a limit, switch on Claude mode, internet access or
    another security switch) is a *request* anyone may file and only a
    one-time code (RFC 6238) can approve or deny; each time step is
    accepted once, for one request;
  * the text the person decides on is the daemon's own: for a command it
    keeps the words and computes their digest itself, so what is shown is
    what is bound;
  * approvals are grants bound to mission, task, workspace, that digest and
    the permission labels, single use, spent here;
  * stops can be recorded by anyone; only an approved resume or
    deploy-over-stop request clears them, and only the stops it named;
  * every change is appended to a hash-chained audit log before the state
    that records it is written (a failure changes nothing and is refused).

Stdlib only; no shell, no network. Subcommands:
  serve      run the daemon (as the configured user)
  enroll     create the TOTP seed (as the configured user; prints the URI once)
  verify     check the audit chain offline (as the configured user)
  status | pending | audit | decide REQ   the trusted client: talks to the
             daemon with the same peer check as brain.py. Trustworthy only
             when run as a user no agent controls, from a terminal no agent
             can reach, e.g.
             sudo -u collective-auth /usr/bin/python3 -I /usr/local/lib/collective-authority/authority.py pending
  reset-failures | repair-audit   root only (sudo), see docs/security/AUTHORITY.md
"""

import argparse
import base64
import datetime
import errno
import fcntl
import getpass
import hashlib
import hmac
import json
import os
import pwd
import re
import secrets
import signal
import socket
import stat
import struct
import sys
import threading
import time
import unicodedata

CONFIG_PATH = "/etc/collective/authority.json"
DEFAULT_STATE_DIR = "/var/lib/collective-auth"
DEFAULT_STOP_QUEUE = "/var/lib/collective-stops"   # used only while it is a root-owned sticky directory
MAX_LINE = 64 * 1024          # one request or answer
MAX_PENDING = 200             # pending requests kept at once
PER_UID_PENDING = 20          # ... of which one uid may have filed
PER_UID_REQUESTS_PER_HOUR = 60
MAX_CONNECTIONS = 64          # served at the same time
HUMAN_RESERVED = 16           # of those, kept for root and the configured humans
PER_UID_CONNECTIONS = 8       # any other uid, at once
IO_TIMEOUT = 5.0              # seconds to send one request
STEP = 30                     # RFC 6238 time step
DIGITS = 6
WINDOW = 1                    # steps accepted before and after now
LOCK_AFTER = 5                # wrong codes in a row before a lockout
LOCK_BASE = 30                # first lockout, seconds; doubles
LOCK_MAX = 900
FREEZE_AFTER = 20             # wrong codes in all (a success does not reset it): decisions stop until root resets
REQUEST_TTL = (60, 15 * 60, 3600)           # min, default, max (seconds)
GRANT_TTL = (60, 24 * 3600, 24 * 3600)
MAX_COMMAND = 1000            # brain.py and drones.ts send the words of commands under 500 characters
MAX_WORKSPACE = 512           # a workspace in a request or a stop (longer: refused; clients hold locally)
MAX_STOPS = 2000
PER_UID_STOPS = 100           # stops one uid other than root and the configured humans may have recorded
SUMMARY_MAX = 200             # the requester's note, whitespace collapsed
LIST_MAX = 20                 # entries of each list in a status answer (counts give the rest)
PAGE_BYTES = 32 * 1024        # one page of `pending` / `stops` (the trusted client reads 64 KiB per answer; one request is at most 48 KiB)
SAFE_OPS_PER_HOUR = 60        # logged safe-direction changes per hour from a uid that is not a person's
READ_EVERY = 10               # seconds between two `verify` or `audit` reads of such a uid
AUDIT_ROTATE = 8 * 1024 * 1024      # the log continues in a new file past this size (the chain carried over)
AUDIT_MAX_FILES = 16                # rotated files kept before root must archive them
AUDIT_SOFT_MAX = 64 * 1024 * 1024   # beyond this only decisions, stops and safe-direction changes are logged
RESERVE_BYTES = 1024 * 1024         # disk kept back so a person's decision or stop can always be logged
REFUSAL_ROW_EVERY = 60              # refused reads/consumes: one audit row per uid and kind per minute
QUEUE_MAX_AGE = 25 * 24 * 3600      # a stop-queue entry older than this is not recorded (ids are kept 30 days)
KINDS = ("approve", "repo-read", "resume", "deploy-over-stop", "limits-raise", "claude-on", "internet-on",
         "switch-on", "providers-add")
CONSUMABLE = ("approve", "resume", "deploy-over-stop")
# Security switches: off unless a person switched them on here.
FEATURES = {"claude-on": "claude", "internet-on": "internet"}
SWITCHES = {"sandboxOff": "drones may run without the sandbox (droneSandbox \"off\")",
            "unmeteredDrones": "drones whose usage is not metered may run under limits (allowUnmeteredDrones)",
            "repositories": "missions may read other repositories a person granted (allowRepositories)",
            "harnessSource": "drones may read the harness source (allowHarnessSource)"}
DEFAULT_PROVIDERS = ["opencode-go"]   # brain.py _BORG_DEFAULTS["subscriptionProviders"]
# Operations that must be logged even when the disk is nearly full (the reserve is used for them).
ESSENTIAL = ("decide", "stop", "feature-off", "limits-lower", "extend-revoke", "reset-failures", "repair-audit",
             "drop-stop", "clear-stops")
# Read-only operations: never logged, never refused for disk space.
READ_ONLY = ("status", "ping", "held", "get-request", "pending", "stops", "grant-query")

# The operator's limits (brain.py _BUDGET_KEYS hard limits and _RUN_KEYS):
# which direction is stricter, and the value that applies when none was
# ever recorded here. None means "off" (no limit) for a budget and "the
# default" for a run limit. tests/test_authority.py keeps this in parity.
LIMIT_KEYS = {
    "queenMaxTokensPerDay": ("lower", None), "queenMaxCostUsdPerDay": ("lower", None),
    "globalMaxTokensPerDay": ("lower", None), "globalMaxCostUsdPerDay": ("lower", None),
    "maxTokens": ("lower", None), "maxCostUsd": ("lower", None),
    "maxConcurrency": ("lower", 3), "maxDispatches": ("lower", 12), "maxFailures": ("lower", 4),
    "maxWaves": ("lower", 6), "reserveReview": ("higher", 1), "taskRetries": ("lower", 1),
    "droneTimeoutSeconds": ("lower", 1800),
}
_RUN_LIMITS = ("maxConcurrency", "maxDispatches", "maxFailures", "maxWaves", "reserveReview", "taskRetries",
               "droneTimeoutSeconds")

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,119}\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_SESSION = re.compile(r"[a-z0-9-]{1,64}\Z")
_PROVIDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}\Z")


class Refused(Exception):
    """A request the daemon answers with ok: false. commit=True: what the
    operation changed before refusing (a wrong-code count) is kept."""

    def __init__(self, why, commit=False):
        super().__init__(why)
        self.commit = commit


def now():
    return time.time()


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# What may be shown: mirrors brain.py terminal_safe (tests keep them in
# parity). Request fields holding any of these are refused; everything the
# daemon describes is escaped as well.

_UNPRINTABLE = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
_SHOWN_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t", "\\": "\\\\"}
_INVISIBLE = re.compile("[\u00a0\u034f\u061c\u115f\u1160\u1680\u17b4\u17b5\u180b-\u180f\u2000-\u200f\u202a-\u202f"
                        "\u205f-\u206f\u2800\u3000\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3"
                        "\U0001d173-\U0001d17a\U000e0000-\U000e0fff]")
_OVERLAY = re.compile("[\u0334-\u0338\u1cd4\u1ce2-\u1ce8\u20d2\u20d3\u20d8-\u20da\u20e5\u20e6\u20ea\u20eb\U00010a39"
                      "\U00016af0-\U00016af4\U0001bc9e\U0001d167-\U0001d169]")


def hidden_chars(text):
    out = []
    base = False
    for c in text:
        cat = unicodedata.category(c)
        if cat in ("Mn", "Me"):
            hide = not base or bool(_OVERLAY.match(c)) or bool(_INVISIBLE.match(c))
        else:
            hide = cat in _UNPRINTABLE or (cat == "Zs" and c != " ") or bool(_INVISIBLE.match(c))
            base = not hide and c != " "
        if hide:
            base = False
        out.append(hide)
    return out


def terminal_safe(text, always=False):
    """(text, escaped): brain.py terminal_safe. `always`: escape backslashes,
    line breaks and tabs even when nothing is hidden, so that two different
    commands never look the same (a real line break and a backslash-n)."""
    text = str(text)
    hidden = hidden_chars(text)
    if not any(hidden) and not (always and any(c in _SHOWN_ESCAPES for c in text)):
        return text, False
    out = []
    for c, h in zip(text, hidden):
        if c in _SHOWN_ESCAPES:
            out.append(_SHOWN_ESCAPES[c])
        elif h:
            n = ord(c)
            out.append(f"\\x{n:02x}" if n < 0x100 else f"\\u{n:04x}" if n < 0x10000 else f"\\U{n:08x}")
        else:
            out.append(c)
    return "".join(out), True


def shown(text, always=False):
    return terminal_safe("" if text is None else text, always)[0]


def exact(text):
    """A command or a path as shown to the person deciding: every backslash,
    line break and tab escaped (so the text is unambiguous), and, when it
    holds characters outside ASCII (look-alikes are possible), a warning
    with those characters escaped too."""
    out = shown(text, True)
    if out.isascii():
        return out
    return (f"{out} [CONTAINS NON-ASCII CHARACTERS, which may look like others; with them escaped: "
            f"{out.encode('ascii', 'backslashreplace').decode('ascii')}]")


def note(text):
    """The requester's note as shown: quoted and escaped, so it cannot pass
    for the daemon's own words."""
    return json.dumps(" ".join(str(text).split())[:SUMMARY_MAX], ensure_ascii=True)


def _printable(v, what, limit, allow=""):
    """A request field as given, or Refused: not a string, too long, or
    holding a control, bidi or other non-printing character (a request must
    not be able to redraw or disguise what the person is shown)."""
    if not isinstance(v, str):
        raise Refused(f"{what} must be text")
    if len(v) > limit:
        raise Refused(f"{what} is longer than {limit} characters")
    for c, h in zip(v, hidden_chars(v)):
        if h and c not in allow:
            raise Refused(f"{what} contains a control, bidi or other non-printing character (U+{ord(c):04X}); refused")
    return v


# --------------------------------------------------------------------------
# Commands: normalisation and digest exactly as brain.py
# sentinel_normalize_command/sentinel_command_digest and router.ts
# normalizeApprovedCommand (tests keep the three in parity).

def normalize_command(command):
    s = str(command or "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t\f\v]+", " ", s)
    s = re.sub(r" ?\n ?", "\n", s)
    return s.strip(" \n")


def command_digest(command):
    data = normalize_command(command).encode("utf-16", "surrogatepass").decode("utf-16", "replace").encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------
# Configuration: root-owned, at a fixed path. Shared checks with brain.py.

def _safe_dirs(path):
    """Each directory above `path`: owned by root and writable by nobody
    else (a root-owned sticky directory such as /tmp passes: nobody else can
    rename or remove what root put in it). Returns why not, or None."""
    d = os.path.dirname(path)
    while True:
        try:
            st = os.lstat(d)
        except OSError as e:
            return f"{d}: {e.strerror}"
        if not stat.S_ISDIR(st.st_mode):
            return f"{d} is not a directory"
        if st.st_uid != 0:
            return f"{d} is not owned by root"
        if st.st_mode & 0o022 and not (st.st_mode & stat.S_ISVTX):
            return f"{d} is writable by group or others"
        if d == "/":
            return None
        d = os.path.dirname(d)


def load_config(path=CONFIG_PATH):
    """(config, None) or (None, why). A missing file is ("absent"); every
    other problem is a reason to fail closed."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None, "absent"
    except OSError as e:
        return None, f"{path}: {e.strerror}"
    if not stat.S_ISREG(st.st_mode):
        return None, f"{path} is not a regular file"
    if st.st_uid != 0:
        return None, f"{path} is not owned by root"
    if st.st_mode & 0o022:
        return None, f"{path} is writable by group or others"
    why = _safe_dirs(path)
    if why:
        return None, why
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            raw = f.read(MAX_LINE + 1)
        if len(raw) > MAX_LINE:
            return None, f"{path} is too large"
        cfg = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as e:
        return None, f"{path} cannot be read ({type(e).__name__})"
    return validate_config(cfg)


def validate_config(cfg):
    if not isinstance(cfg, dict):
        return None, "the configuration is not a JSON object"
    sock, user = cfg.get("socket"), cfg.get("daemonUser")
    if not isinstance(sock, str) or not sock.startswith("/") or "\0" in sock or len(sock) > 100:
        return None, "socket must be an absolute path (at most 100 characters)"
    if not isinstance(user, str) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
        return None, "daemonUser must be a user name"
    out = {"socket": os.path.normpath(sock), "daemonUser": user}
    for key in ("humanUids", "agentUids"):
        v = cfg.get(key, [])
        if not isinstance(v, list) or not all(type(u) is int and 0 <= u < 2 ** 32 for u in v) or len(v) > 64:
            return None, f"{key} must be a list of uids"
        out[key] = sorted(set(v))
    if set(out["humanUids"]) & set(out["agentUids"]):
        return None, "a uid cannot be both human and agent"
    if out["agentUids"] and not out["humanUids"]:
        return None, "agentUids needs humanUids (level 2 names who decides)"
    q = cfg.get("stopQueue", DEFAULT_STOP_QUEUE)   # an older configuration: where setup.sh makes it
    if q is not None and not (isinstance(q, str) and q.startswith("/") and "\0" not in q and len(q) <= 200):
        return None, "stopQueue must be an absolute path"
    out["stopQueue"] = q and os.path.normpath(q)
    state = cfg.get("stateDir", DEFAULT_STATE_DIR)
    if not isinstance(state, str) or not state.startswith("/") or "\0" in state:
        return None, "stateDir must be an absolute path"
    out["stateDir"] = os.path.normpath(state)
    out["level"] = 2 if out["agentUids"] else 1
    return out, None


# --------------------------------------------------------------------------
# TOTP (RFC 6238, HMAC-SHA1, 30 s, 6 digits).

def totp(key, step):
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    return f"{(struct.unpack('>I', mac[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS:0{DIGITS}d}"


def _seed_path(state_dir):
    return os.path.join(state_dir, "totp.seed")


def read_seed(state_dir):
    fd = os.open(_seed_path(state_dir), os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        text = f.read(256).decode("ascii").strip()
    key = base64.b32decode(text.upper() + "=" * (-len(text) % 8))
    if len(key) < 16:
        raise ValueError("seed too short")
    return key


def match_code(key, code, t):
    """The time step whose code `code` is, within the window, or None.
    Every candidate is compared, in constant time."""
    found = None
    cur = int(t // STEP)
    for step in range(cur - WINDOW, cur + WINDOW + 1):
        if hmac.compare_digest(totp(key, step), code):
            found = step
    return found


# --------------------------------------------------------------------------
# Input normalisation: everything from a peer is untrusted.

def _opt_id(v, what):
    if v is None or v == "":
        return None
    if not isinstance(v, str) or not _ID.match(v):
        raise Refused(f"{what} is not a valid id")
    return v


def _workspace(v, required=False):
    """A workspace in a request: absolute, printable, normalised. Clients
    send the real path (brain.py _workspace); the daemon compares exactly."""
    if v is None or v == "":
        if required:
            raise Refused("workspace is required")
        return None
    _printable(v, "workspace", MAX_WORKSPACE)
    if not v.startswith("/"):
        raise Refused("workspace must be an absolute path")
    return os.path.normpath(v)


def _stop_workspace(v):
    """A workspace in a stop: accepted whatever characters it holds (a stop
    is never refused for them), escaped wherever it is shown; at most
    MAX_WORKSPACE characters (longer: refused, and clients hold locally)."""
    if v is None or v == "":
        return None
    if not isinstance(v, str) or not v.startswith("/") or "\0" in v:
        raise Refused("workspace must be an absolute path")
    if len(v) > MAX_WORKSPACE:
        raise Refused(f"workspace is longer than {MAX_WORKSPACE} characters; not recorded (held locally)")
    return os.path.normpath(v)


def _digest(v):
    if v is None or v == "":
        return None
    if not isinstance(v, str) or not _DIGEST.match(v):
        raise Refused("digest must be sha256:<64 hex>")
    return v


def _labels(v):
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 16 or not all(isinstance(x, str) and 0 < len(x) <= 120 for x in v):
        raise Refused("labels must be a list of at most 16 short strings")
    return sorted({_printable(x, "a label", 120) for x in v})


def _command(v):
    if v is None or v == "":
        return None
    _printable(v, "command", MAX_COMMAND, allow="\n\r\t")
    if not normalize_command(v):
        raise Refused("command is empty")
    return v


def _ttl(v, bounds):
    lo, default, hi = bounds
    if v is None:
        return default
    if type(v) not in (int, float) or v != v:
        raise Refused(f"ttl must be between {lo} and {hi} seconds")
    return float(min(max(v, lo), hi))    # capped here, whatever the client asked


def _limit_value(key, v):
    if v is None:
        return None
    if key in _RUN_LIMITS:
        if type(v) is not int or not 0 <= v <= 10 ** 6:
            raise Refused(f"{key} must be a whole number")
        return v
    if "Tokens" in key:
        if type(v) is not int or not 0 < v <= 10 ** 12:
            raise Refused(f"{key} must be a whole number above 0")
        return v
    if type(v) not in (int, float) or v != v or not 0 <= v <= 10 ** 6:
        raise Refused(f"{key} must be a number from 0")
    return float(v)


def _limits(v):
    if not isinstance(v, dict) or not v or len(v) > len(LIMIT_KEYS) or set(v) - set(LIMIT_KEYS):
        raise Refused("limits must name one or more of: " + ", ".join(LIMIT_KEYS))
    return {k: _limit_value(k, x) for k, x in sorted(v.items())}


def stricter_or_equal(key, new, old):
    """Is `new` at least as strict as `old` for this limit? None: no limit
    for a budget; for a run limit None stands for its default."""
    direction, default = LIMIT_KEYS[key]
    if key in _RUN_LIMITS:
        new = default if new is None else new
        old = default if old is None else old
    if direction == "lower":
        if new is None:
            return old is None
        return old is None or new <= old
    return new >= old


def _extend(v):
    if not isinstance(v, dict):
        raise Refused("extend must be an object")
    pool, mission = v.get("pool"), _opt_id(v.get("mission"), "mission")
    tokens, usd, hours = v.get("tokens"), v.get("usd"), v.get("hours", 24)
    if pool not in ("global", "queen") or (mission and pool != "global"):
        raise Refused("extend: pool is global or queen; a mission allowance is global")
    if tokens is not None and not (type(tokens) is int and 0 < tokens <= 20_000_000):
        raise Refused("extend: tokens from 1 to 20000000")
    if usd is not None and not (type(usd) in (int, float) and 0 < usd <= 10_000):
        raise Refused("extend: usd above 0, at most 10000")
    if tokens is None and usd is None:
        raise Refused("extend: tokens, usd or both")
    if not (type(hours) in (int, float) and 0 < hours <= 24):
        raise Refused("extend: hours above 0, at most 24")
    return {"pool": pool, "mission": mission, "tokens": tokens, "usd": usd, "hours": hours}


def _homes():
    """Home directories from the password database (and their parents):
    a stop there holds only that exact directory, as in brain.py."""
    out = {"/root"}
    try:
        for p in pwd.getpwall():
            if p.pw_dir and p.pw_dir.startswith("/") and p.pw_dir != "/":
                out.add(os.path.normpath(p.pw_dir))
    except OSError:
        pass
    return out


def _broad(p, homes):
    p = p.rstrip("/") or "/"
    return p == "/" or p in homes or any(h.startswith(p + "/") for h in homes)


def nested(a, b, homes=None):
    """Same directory, or one inside the other, except at / and the home
    directories (and what lies above them): a stop there holds only that
    exact directory. Mirrors brain.py _authority_nested."""
    if not a or not b:
        return False
    a, b = os.path.normpath(a), os.path.normpath(b)
    if a == b:
        return True
    homes = _homes() if homes is None else homes
    if _broad(a, homes) or _broad(b, homes):
        return False
    return b.startswith(a.rstrip("/") + "/") or a.startswith(b.rstrip("/") + "/")


# --------------------------------------------------------------------------
# Persistent state, owned by the daemon user.

def _write_atomic(path, data, mode=0o600):
    d = os.path.dirname(path)
    tmp = os.path.join(d, f".{os.path.basename(path)}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _fresh_state():
    return {"version": 1, "requests": {}, "grants": {}, "stops": {}, "usedSteps": {}, "failures": 0,
            "failuresTotal": 0, "frozenAt": None, "lockedUntil": 0, "lockouts": 0, "ceiling": {},
            "features": {"claude": {"on": False, "session": None}, "internet": {"on": False},
                         **{k: {"on": False} for k in SWITCHES}},
            "providers": list(DEFAULT_PROVIDERS), "extends": {}, "queued": {}, "auditSeq": 0, "auditHead": "0" * 64}


class CommitFailed(Exception):
    pass


class Authority:
    """The daemon's state and operations. One instance per state directory;
    every operation runs under one lock, as a transaction: it changes a
    copy; the audit rows are appended and synced, then the state is written
    atomically; only then does the change count. Any failure restores the
    state as it was and refuses the operation."""

    def __init__(self, config, config_path=CONFIG_PATH, snapshot_path=None):
        self.config, self.config_path = config, config_path
        self.dir = config["stateDir"]
        self.state_path = os.path.join(self.dir, "state.json")
        self.audit_path = os.path.join(self.dir, "audit.log")
        self.reserve_path = os.path.join(self.dir, "reserve")
        self.snapshot_path = snapshot_path
        self.lock = threading.Lock()
        self._rows = []
        self._refusals = {}
        self._safe_ops = {}       # uid -> times of logged safe-direction changes (not a person's uid)
        self._reads = {}          # (uid, op) -> last verify/audit read (not a person's uid)
        self.mem_stops = {}       # stops the disk could not take: held here until they can be logged
        self.low_space = False
        self.damaged = None       # the audit log could not be put back after a failed write
        self.recovered = None     # what the start-up found in the log beyond the state (a crash)
        self.homes, self._homes_at = _homes(), time.monotonic()
        st = os.lstat(self.dir)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise SystemExit(f"{self.dir} must be a directory owned by this user with mode 0700")
        self._instance = os.open(os.path.join(self.dir, "lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self._instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"another authority daemon uses {self.dir}")
        fresh = False
        try:
            with open(self.state_path, "rb") as f:
                self.s = json.loads(f.read().decode("utf-8"))
            if not isinstance(self.s, dict) or self.s.get("version") != 1:
                raise SystemExit(f"{self.state_path}: unknown format")
        except FileNotFoundError:
            self.s, fresh = _fresh_state(), True
        base = _fresh_state()
        for k, v in base.items():        # state written by an older daemon
            self.s.setdefault(k, v)
        for k, v in base["features"].items():
            self.s["features"].setdefault(k, v)
        self.s.pop("auditBroken", None)
        ok, why, entries = scan_chain(self.audit_path)
        if ok and fresh and (entries or _rotated_files(self.audit_path)):
            ok, why = False, "the state is missing but the audit log has entries"
        elif ok and not fresh:
            ok, why = self._catch_up(entries)
        if not ok:
            # Keep serving (stops must still be recorded) but refuse every
            # decision until root repairs it (repair-audit), and say so.
            self.s["auditBroken"] = why
        self._ensure_reserve()
        peer = {"uid": os.geteuid(), "pid": os.getpid(), "gid": os.getegid()}
        self.transact("daemon-start", lambda: self._audit("daemon-start", {"level": config["level"],
                                                                           **({"recovered": self.recovered}
                                                                              if self.recovered else {})}) or {}, peer)
        self._queue_at = 0.0
        self.scan_queue()

    def scan_queue(self, force=True):
        """Stops people gave while this daemon could not record them, from
        the stop queue (configuration stopQueue: a root-owned sticky
        directory; each uid writes only its own <uid>.<16 hex>.json). Each
        entry is recorded once, as a stop by the file's owner (so at level 2
        a person's queued stop is theirs, not the agent's, and the agent can
        neither change nor remove it). The caller holds the lock, or this is
        start-up. At most once a second unless forced."""
        q = self.config.get("stopQueue")
        t = time.monotonic()
        if not q or (not force and t - self._queue_at < 1.0):
            return
        self._queue_at = t
        try:
            st = os.lstat(q)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or not st.st_mode & stat.S_ISVTX or _safe_dirs(q):
                return
            names = sorted(os.listdir(q))[:4096]
        except OSError:
            return
        for name in names:
            m = re.fullmatch(r"([0-9]{1,10})\.[0-9a-f]{16}\.json", name)
            if not m:
                continue
            try:
                fd = os.open(os.path.join(q, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as f:
                    fst = os.fstat(f.fileno())
                    if not stat.S_ISREG(fst.st_mode) or fst.st_uid != int(m.group(1)) or fst.st_size > MAX_LINE:
                        continue
                    data = json.loads(f.read(MAX_LINE).decode("utf-8"))
            except (OSError, ValueError, UnicodeDecodeError):
                continue
            owner = {"uid": fst.st_uid, "pid": 0, "gid": fst.st_gid, "queue": name}
            for e in (data.get("stops") if isinstance(data, dict) else None) or []:
                if not (isinstance(e, dict) and isinstance(e.get("qid"), str) and re.fullmatch(r"[0-9a-f]{16}", e["qid"])):
                    continue
                if e["qid"] in self.s["queued"]:
                    continue
                try:   # older than the daemon remembers queue ids: never recorded again
                    at = datetime.datetime.fromisoformat(str(e.get("at"))).timestamp()
                except ValueError:
                    at = None
                if at is None or now() - at > QUEUE_MAX_AGE:
                    continue
                msg = {"mission": e.get("mission"), "workspace": e.get("workspace"),
                       "reason": f"{str(e.get('reason') or 'stopped by operator')[:150]} (queued)"}
                try:
                    self.transact("stop", lambda: self._queued_stop(e["qid"], msg, owner), owner)
                except Refused:
                    pass   # not recorded now (disk, cap): tried again at the next scan

    def _queued_stop(self, qid, msg, owner):
        try:
            out = self.op_stop(msg, owner)
        except Refused as e:
            if "must be" in str(e) or "needs" in str(e) or "not a valid" in str(e):
                self.s["queued"][qid] = now()   # never a valid stop: do not try again
                return {}
            raise
        self.s["queued"][qid] = now()
        return out

    def _catch_up(self, entries):
        """At start-up, after a crash between the audit write and the state
        write (kill -9, power loss): the log holds committed rows the state
        does not. Those that only tighten or spend (used code steps, wrong
        codes, stops, consumed grants, lowered limits, switches off, revoked
        allowances) are applied again, so that no code is accepted twice and
        nothing spent is spendable; the rest (a grant, a raise, a request)
        is not: its caller never had an answer, and a person decides again.
        The state then continues the chain from the log's last row.
        (ok, why)."""
        seq, head = int(self.s.get("auditSeq") or 0), self.s.get("auditHead") or "0" * 64
        if not entries:
            if seq == 0 or _rotated_ends_at(self.audit_path, seq, head):
                return True, None
            return False, "the log does not contain the last entry the daemon recorded (cut off or replaced)"
        if seq == entries[0]["seq"] - 1 and head == entries[0]["row"].get("prev"):
            i = -1
        else:
            i = next((n for n, e in enumerate(entries) if e["seq"] == seq and e["hash"] == head), None)
            if i is None:
                return False, "the log does not contain the last entry the daemon recorded (cut off or replaced)"
        trailing = entries[i + 1:]
        if not trailing:
            return True, None
        applied, skipped = [], []
        for e in trailing:
            (applied if self._replay(e["row"]) else skipped).append(e["seq"])
        self.s["auditSeq"], self.s["auditHead"] = trailing[-1]["seq"], trailing[-1]["hash"]
        self.recovered = {"rowsBeyondState": len(trailing), "appliedAgain": applied, "notApplied": skipped}
        return True, None

    def _replay(self, row):
        """Apply one committed row the state lost (see _catch_up). True when
        applied."""
        ev, t = row.get("event"), now()
        if ev == "decide" and isinstance(row.get("step"), int):
            # The code's step is spent again. An approval's grant is not made
            # again (the request stays pending: a person decides once more);
            # a denial is kept.
            self.s["usedSteps"][str(row["step"])] = row.get("request")
            r = self.s["requests"].get(row.get("request"))
            if r is not None and r.get("status") == "pending" and row.get("decision") == "denied":
                r.update(status="denied", decidedAt=t)
            return True
        if ev == "decide-wrong-code":
            self.s["failuresTotal"] = max(int(self.s.get("failuresTotal") or 0), int(row.get("failuresTotal") or 0))
            if row.get("frozen"):
                self.s["frozenAt"] = self.s.get("frozenAt") or t
            if row.get("lockedUntil"):
                try:
                    until = datetime.datetime.fromisoformat(row["lockedUntil"]).timestamp()
                except (TypeError, ValueError):
                    until = t + LOCK_MAX
                self.s["lockedUntil"] = max(self.s.get("lockedUntil") or 0, until)
            return True
        if ev == "stop" and isinstance(row.get("stop"), str):
            self.s["stops"].setdefault(row["stop"], {"id": row["stop"], "mission": row.get("mission"),
                                                     "workspace": row.get("workspace"), "reason": row.get("reason"),
                                                     "at": t, "by": row.get("peer") or {}})
            return True
        if ev == "consume" and row.get("grant") in self.s["grants"]:
            self.s["grants"][row["grant"]].update(spent=True, spentAt=t, spentBy=row.get("peer"))
            return True
        if ev == "limits-lower" and isinstance(row.get("limits"), dict):
            for k, v in row["limits"].items():
                if k in LIMIT_KEYS and stricter_or_equal(k, v, self.s["ceiling"].get(k, LIMIT_KEYS[k][1])):
                    self.s["ceiling"][k] = v
            return True
        if ev == "feature-off" and row.get("feature") in self.s["features"]:
            f = row["feature"]
            self.s["features"][f] = {"on": False, **({"session": None} if f == "claude" else {})}
            return True
        if ev == "extend-revoke" and row.get("extend") in self.s["extends"]:
            e = self.s["extends"][row["extend"]]
            e["revoked"], e["until"] = True, min(e["until"], t)
            return True
        if ev in ("stop-dropped", "stops-cleared"):
            for sid in row.get("stops") or []:
                self.s["stops"].pop(sid, None)
            return True
        return False

    def _is_person(self, peer):
        """Root, this daemon's own user (only root can act as it) or a
        configured human uid: whose decisions and stops may use the disk
        reserve and are not rate-limited."""
        uid = peer.get("uid")
        return uid == 0 or uid == os.geteuid() or uid in self.config.get("humanUids", [])

    # -- transactions
    def transact(self, op, fn, peer=None):
        before = json.dumps(self.s, sort_keys=True)
        self._rows = []
        try:
            out = fn()
        except Refused as e:
            if e.commit and self._changed(before):
                self._commit(before, op, peer)
            else:
                self.s = json.loads(before)
            raise
        except BaseException:
            self.s = json.loads(before)
            raise
        if self._changed(before):
            self._commit(before, op, peer)
        return out

    def _changed(self, before):
        return bool(self._rows) or json.dumps(self.s, sort_keys=True) != before

    def _commit(self, before, op, peer=None):
        try:
            self._write()
            return
        except OSError as e:
            err = e
        # The reserve is for a person's decision or stop (and a decision at
        # level 1, which needs the code): an agent uid cannot spend it.
        person = peer is None or self._is_person(peer) or op == "decide"
        if err.errno in (errno.ENOSPC, errno.EDQUOT) and op in ESSENTIAL and person and self._release_reserve():
            try:
                self._write()
                return
            except OSError as e:
                err = e
        self.s = json.loads(before)
        self._rows = []
        raise Refused(f"the authority service could not record this ({errno.errorcode.get(err.errno, 'I/O error')}); "
                      "nothing was changed")

    def _write(self):
        size0 = None
        if self._rows:
            data = "".join(r + "\n" for r in self._rows).encode("ascii")
            fd = os.open(self.audit_path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            try:
                size0 = os.fstat(fd).st_size
                if size0 and os.pread(fd, 1, size0 - 1) != b"\n":
                    data = b"\n" + data    # after a torn line: keep new rows whole (verify still reports the tear)
                try:
                    _write_all(fd, data)
                    os.fsync(fd)
                except OSError:
                    self._truncate(fd, size0)
                    raise
            finally:
                os.close(fd)
        try:
            _write_atomic(self.state_path, json.dumps(self.s, sort_keys=True).encode("utf-8"))
        except OSError:
            if size0 is not None:
                try:
                    fd = os.open(self.audit_path, os.O_WRONLY | os.O_NOFOLLOW)
                    try:
                        self._truncate(fd, size0)
                    finally:
                        os.close(fd)
                except OSError as e:
                    self.damaged = f"the audit log could not be put back after a failed write ({e.strerror})"
            raise
        self._rows = []
        self._publish_snapshot()

    def _truncate(self, fd, size):
        try:
            os.ftruncate(fd, size)
            os.fsync(fd)
        except OSError as e:
            self.damaged = f"the audit log could not be put back after a failed write ({e.strerror})"

    def _maybe_rotate(self):
        """Past AUDIT_ROTATE the log continues in a new file: the old one is
        kept as audit.log.<its last entry's number>, and the new one starts
        with an "audit-continued" row that carries the chain (its `prev` is
        the old file's last hash) and the old file's sha256. Past
        AUDIT_MAX_FILES rotated files nothing is rotated: root archives them."""
        try:
            size = os.path.getsize(self.audit_path)
        except OSError:
            return
        seq = int(self.s.get("auditSeq") or 0)
        rotated = f"{self.audit_path}.{seq:012d}"
        if size < AUDIT_ROTATE or self.s.get("auditBroken") or self.damaged or os.path.lexists(rotated) \
                or len(_rotated_files(self.audit_path)) >= AUDIT_MAX_FILES:
            return
        h = hashlib.sha256()
        with open(self.audit_path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        os.rename(self.audit_path, rotated)
        _fsync_dir(self.dir)
        try:
            self.transact("audit-rotate", lambda: self._audit(
                "audit-continued", {"previousFile": os.path.basename(rotated), "previousSha256": h.hexdigest(),
                                    "previousEntries": seq}) or {})
        except (Refused, OSError):
            if not os.path.exists(self.audit_path) or os.path.getsize(self.audit_path) == 0:
                os.replace(rotated, self.audit_path)
                _fsync_dir(self.dir)

    def _ensure_reserve(self):
        try:
            if os.path.getsize(self.reserve_path) >= RESERVE_BYTES:
                self.low_space = False
                return True
        except OSError:
            pass
        try:
            _write_atomic(self.reserve_path, b"\0" * RESERVE_BYTES)
            self.low_space = False
            return True
        except OSError:
            self.low_space = True
            return False

    def _release_reserve(self):
        try:
            os.unlink(self.reserve_path)
        except OSError:
            return False
        self.low_space = True
        return True

    def _publish_snapshot(self):
        """A world-readable copy of the limits a person allowed (no
        secrets, no grants), for clients to keep ordinary work within them
        while the daemon cannot be reached. When it cannot be written, the
        old one is removed: a stale snapshot could be looser than a limit
        lowered since (clients then use the settings file, clamped)."""
        if not self.snapshot_path:
            return
        snap = {"version": 1, "level": self.config["level"], "at": iso(now()), "auditSeq": self.s.get("auditSeq"),
                "ceiling": {k: self.s["ceiling"].get(k, LIMIT_KEYS[k][1]) for k in LIMIT_KEYS}}
        try:
            _write_atomic(self.snapshot_path, json.dumps(snap, sort_keys=True).encode("utf-8"), mode=0o644)
        except OSError:
            try:
                os.unlink(self.snapshot_path)
            except FileNotFoundError:
                pass
            except OSError as e:
                print(f"collective authority: the limits snapshot could not be written or removed ({e.strerror})",
                      file=sys.stderr, flush=True)

    # -- the log
    def _audit(self, event, fields, peer=None):
        seq = int(self.s.get("auditSeq", 0)) + 1
        row = {"seq": seq, "at": iso(now()), "prev": self.s.get("auditHead", "0" * 64), "event": event, **fields}
        if peer:
            row["peer"] = peer
        line = json.dumps(row, sort_keys=True, ensure_ascii=True)
        self._rows.append(line)
        self.s["auditSeq"], self.s["auditHead"] = seq, hashlib.sha256(line.encode("ascii")).hexdigest()

    def _refusal(self, event, fields, peer):
        """Refusals anyone can cause at will: one row per uid and kind per
        minute; the ones not written are counted and written later
        (flush_refusals: every REFUSAL_ROW_EVERY seconds and at shutdown), so
        no peer can grow the log and no count is lost."""
        key = (peer.get("uid"), event)
        t = time.monotonic()
        last = self._refusals.get(key)
        if last and t - last[0] < REFUSAL_ROW_EVERY:
            last[1] += 1
            last[2] = peer
            return
        self._refusals[key] = [t, 0, peer]
        if len(self._refusals) > 10000:
            self._flush_refusal_rows(force=True)
            self._refusals = {key: self._refusals.get(key, [t, 0, peer])}
        self._audit(event, {**fields, "notLoggedBefore": last[1] if last else 0}, peer)

    def _flush_refusal_rows(self, force=False):
        t = time.monotonic()
        for key, v in list(self._refusals.items()):
            if v[1] and (force or t - v[0] >= REFUSAL_ROW_EVERY):
                self._audit("refusals-not-logged", {"kind": key[1], "count": v[1]}, v[2])
                v[0], v[1] = t, 0

    def flush_refusals(self, force=False):
        """Write the counts of refusals not logged one by one (a timer in
        serve calls this; shutdown calls it with force)."""
        with self.lock:
            try:
                self.transact("refusals", lambda: self._flush_refusal_rows(force) or {})
            except (Refused, OSError):
                pass

    # -- housekeeping
    def _prune(self, t):
        for rid, r in list(self.s["requests"].items()):
            if r["status"] == "pending" and r["expires"] <= t:
                r["status"] = "expired"
            if r["status"] != "pending" and t - r.get("decidedAt", r["expires"]) > 7 * 24 * 3600:
                del self.s["requests"][rid]
        for gid, g in list(self.s["grants"].items()):
            if (g.get("spent") or g["expires"] <= t) and t - max(g["expires"], g.get("spentAt") or 0) > 7 * 24 * 3600:
                del self.s["grants"][gid]
        for gid, g in list(self.s["extends"].items()):
            if g["until"] <= t - 7 * 24 * 3600:
                del self.s["extends"][gid]
        cur = int(t // STEP)
        self.s["usedSteps"] = {k: v for k, v in self.s["usedSteps"].items() if int(k) >= cur - WINDOW - 2}
        self.s["queued"] = {k: v for k, v in self.s["queued"].items() if t - v < 30 * 24 * 3600}

    def _new_id(self, table):
        while True:
            rid = secrets.token_hex(4)
            if rid not in self.s[table]:
                return rid

    def _stop_text(self, sid):
        s = self.s["stops"].get(sid)
        if not s:
            return f"stop {sid} (gone)"
        return (f"stop {sid} (mission {shown(s.get('mission') or '-')} in {exact(s.get('workspace') or '-')}: "
                f"{note(s.get('reason') or 'stop')})")

    def _stops_text(self, ids, empty):
        """At most LIST_MAX stops named, then how many more."""
        ids = list(ids)
        if not ids:
            return empty
        more = len(ids) - LIST_MAX
        return "; ".join(self._stop_text(x) for x in ids[:LIST_MAX]) + (
            f"; and {more} more (list them all: authority.py stops)" if more > 0 else "")

    # -- descriptions: what the human approves, in the daemon's words
    def describe(self, r):
        k, ws = r["kind"], exact(r.get("workspace") or "(no workspace)")
        said = f" Requester's note (not checked): {note(r['summary'])}." if r.get("summary") else ""
        ttl = (f" This request expires at {iso(r['expires'])}" if r.get("expires") else "")
        if k in CONSUMABLE or k == "repo-read":
            ttl += f"; once approved it is valid for {r.get('grantTtl', GRANT_TTL[1]) / 3600:g} h"
            ttl += "" if k == "repo-read" else " and can be used once"
        ttl += "." if ttl else ""
        if k == "approve":
            labels = ", ".join(shown(x) for x in r["labels"]) or "(no labels)"
            if r.get("command"):
                what = (f"only exactly this command, character for character (digest {r['digest']}; shown with \\n "
                        f"for a line break, \\t for a tab, \\\\ for a backslash): {exact(r['command'])}")
            elif r.get("digest"):
                what = (f"only the command with digest {r['digest']}. ITS WORDS WERE NOT GIVEN TO THIS SERVICE (cut at "
                        "500 characters or withheld by the secret scanner), so what you would approve cannot be "
                        "shown here: deny unless you know exactly which command this is")
            else:
                what = "any one command of this task gated for these reasons (no command was recorded yet)"
            return (f"APPROVE task {shown(r['task'])} of mission {shown(r['mission'])} in {ws}, for {labels}: "
                    f"{what}.{ttl}{said}")
        if k == "repo-read":
            return (f"GRANT mission {shown(r['mission'])} read access ({shown(r['task'])}, path digest "
                    f"{r.get('digest')}).{ttl}{said}")
        if k in ("resume", "deploy-over-stop"):
            cleared = self._stops_text(r.get("clears") or [], "none (nothing is stopped here)")
            stay = [x for x in r.get("stays") or [] if x in self.s["stops"]]
            left = (f" These stops also hold it and are NOT lifted by this decision (each needs its own): "
                    f"{self._stops_text(stay, '')}." if stay else "")
            if k == "resume":
                return (f"RESUME mission {shown(r['mission'])} in {ws}: lifts exactly these stops: {cleared}. A stop "
                        f"recorded after this request is not lifted.{left}{ttl}{said}")
            return (f"DEPLOY OVER A STOP in {ws}: lifts exactly these stops: {cleared}; a new mission may replace them. "
                    f"A stop recorded after this request is not lifted.{left}{ttl}{said}")
        if k == "limits-raise":
            p = r["params"]
            if "extend" in p:
                e = p["extend"]
                amount = " and ".join([f"{e['tokens']} tokens"] * (e["tokens"] is not None)
                                      + [f"${e['usd']}"] * (e["usd"] is not None))
                scope = f"mission {e['mission']} for {e['hours']:g} h" if e["mission"] else f"pool {e['pool']} today (UTC)"
                return f"EXTEND the daily limit by {amount} for {scope}.{ttl}{said}"
            changes = ", ".join(f"{key} -> {'off/default' if v is None else v}" for key, v in p["limits"].items())
            return f"RAISE limits: {changes}.{ttl}{said}"
        if k == "claude-on":
            sess = r["params"].get("session")
            return f"SWITCH ON Claude mode for {'session ' + sess if sess else 'all conversations'}.{ttl}{said}"
        if k == "internet-on":
            return f"SWITCH ON internet access (read-only web tools).{ttl}{said}"
        if k == "switch-on":
            sw = r["params"]["switch"]
            return f"SWITCH ON {sw}: {SWITCHES[sw]}.{ttl}{said}"
        if k == "providers-add":
            names = ", ".join(r["params"]["providers"])
            return (f"COUNT AS SUBSCRIPTION (no cost per token, so cost limits do not count them): {names}.{ttl}{said}")
        return k

    def _public_request(self, r, brief=False):
        """A request as clients see it. `brief`: without its words and
        description (a status answer stays small; `get-request` and
        `pending` give the whole of it)."""
        if brief:
            out = {k: r.get(k) for k in ("id", "kind", "mission", "task", "status")}
            out["expires"] = iso(r["expires"])
            return out
        out = {k: r.get(k) for k in ("id", "kind", "mission", "task", "workspace", "digest", "labels", "summary",
                                     "params", "status", "clears", "command")}
        out.update(created=iso(r["created"]), expires=iso(r["expires"]), description=self.describe(r),
                   grantTtlSeconds=r.get("grantTtl"))
        if r.get("decidedAt"):
            out["decidedAt"] = iso(r["decidedAt"])
        return out

    def _public_grant(self, g):
        out = {k: g.get(k) for k in ("id", "kind", "request", "mission", "task", "workspace", "digest", "labels",
                                     "spent")}
        out["exactCommand"] = g.get("command") is not None
        out["expires"] = iso(g["expires"])
        return out

    # -- operations
    def handle(self, msg, peer):
        op = msg.get("op")
        fn = {"request": self.op_request, "decide": self.op_decide, "consume": self.op_consume,
              "stop": self.op_stop, "status": self.op_status, "held": self.op_held,
              "get-request": self.op_get_request, "pending": self.op_pending, "stops": self.op_stops,
              "grant-query": self.op_grant_query,
              "limits-lower": self.op_limits_lower, "feature-off": self.op_feature_off,
              "extend-revoke": self.op_extend_revoke, "ping": self.op_ping,
              "reset-failures": self.op_reset_failures, "repair-audit": self.op_repair_audit,
              "drop-stop": self.op_drop_stop, "clear-stops": self.op_clear_stops}.get(op)
        if op in ("audit", "verify"):
            return self._read_log(op, msg, peer)
        if fn is None:
            raise Refused("unknown op")
        with self.lock:
            t = now()
            if time.monotonic() - self._homes_at > 60:
                self.homes, self._homes_at = _homes(), time.monotonic()
            if op not in READ_ONLY:
                self._maybe_rotate()
            if op in ("held", "status", "request", "consume", "stop"):
                self.scan_queue(force=False)

            def run():
                self._prune(t)
                if op not in ESSENTIAL and op not in READ_ONLY:
                    self._space_gate(op, peer)
                return fn(msg, peer)
            try:
                return self.transact(op, run, peer)
            except Refused as e:
                if op == "stop" and str(e).startswith("the authority service could not record this"):
                    return self._stop_in_memory(msg, peer, str(e))
                raise

    def _space_gate(self, op, peer):
        """Low on disk, or the log past its soft size (or too many rotated
        files): only what must always be recorded goes on (decisions, stops,
        safe-direction changes), and a request from someone who may decide."""
        big = False
        try:
            big = os.path.getsize(self.audit_path) > AUDIT_SOFT_MAX
        except OSError:
            pass
        if (self.low_space and not self._ensure_reserve()) or big:
            if op == "request" and self._peer_may_decide(peer) is None:
                return
            raise Refused("the authority service is low on disk space (or its log is full): only decisions, stops "
                          "and changes in the safe direction are accepted until root frees space")

    def _safe_op_allowed(self, peer):
        """A logged change in the safe direction from a uid that is not a
        person's: at most SAFE_OPS_PER_HOUR an hour (a person is never
        limited; stops have their own cap)."""
        if self._is_person(peer):
            return
        t = time.monotonic()
        times = [x for x in self._safe_ops.get(peer.get("uid"), []) if t - x < 3600]
        if len(times) >= SAFE_OPS_PER_HOUR:
            self._safe_ops[peer.get("uid")] = times
            self._refusal("safe-op-limited", {}, peer)
            raise Refused(f"this user made {SAFE_OPS_PER_HOUR} such changes in the last hour; try later", commit=True)
        times.append(t)
        self._safe_ops[peer.get("uid")] = times
        if len(self._safe_ops) > 10000:
            self._safe_ops = {peer.get("uid"): times}

    def _stop_in_memory(self, msg, peer, why):
        """A stop the disk could not take (full, and the reserve is not for
        this uid or is spent): the daemon holds it in memory (every `held`
        answer counts it) and says it is not logged, so that the client
        keeps it as unconfirmed and sends it again."""
        try:
            mission, ws = _opt_id(msg.get("mission"), "mission"), _stop_workspace(msg.get("workspace"))
        except Refused:
            raise Refused(why)
        key = (mission, ws)
        if key not in self.mem_stops and len(self.mem_stops) < MAX_STOPS:
            self.mem_stops[key] = {"id": "memory", "mission": mission, "workspace": ws,
                                   "reason": shown(str(msg.get("reason") or "stopped by operator")[:200]), "at": now(),
                                   "by": peer}
        raise Refused(f"{why}. The daemon holds this stop in memory until it can be logged (not across a restart); "
                      "it is not recorded yet, so the client keeps it and sends it again")

    def op_ping(self, msg, peer):
        return {"ok": True, "level": self.config["level"], "peer": peer}

    def _stops_for(self, kind, mission, ws):
        """(clears, stays) at request time, as stop ids: a resume lifts that
        mission's own stops; a deploy over a stop lifts those in, inside or
        around its workspace (not at / or a home directory). Stops that
        would still hold the workspace are named, not lifted."""
        clears, stays = [], []
        for sid, s in sorted(self.s["stops"].items(), key=lambda kv: kv[1].get("at", 0)):
            touches = bool(ws) and nested(s.get("workspace"), ws, self.homes)
            if kind == "resume":
                if s.get("mission") == mission:
                    clears.append(sid)
                elif touches:
                    stays.append(sid)
            elif touches:
                clears.append(sid)
        return clears, stays

    def op_request(self, msg, peer):
        kind = msg.get("kind")
        if kind not in KINDS:
            raise Refused("kind must be one of: " + ", ".join(KINDS))
        summary = msg.get("summary")
        r = {"kind": kind, "mission": _opt_id(msg.get("mission"), "mission"), "task": _opt_id(msg.get("task"), "task"),
             "workspace": _workspace(msg.get("workspace")), "digest": _digest(msg.get("digest")),
             "labels": _labels(msg.get("labels")), "params": {}, "command": None,
             "summary": " ".join(_printable(summary, "summary", 2000).split())[:SUMMARY_MAX]
             if summary not in (None, "") else ""}
        if kind in ("approve", "repo-read") and not (r["mission"] and r["task"]):
            raise Refused(f"{kind} needs mission and task")
        if kind == "approve":
            if not r["labels"]:
                raise Refused("approve needs the permission labels it is for")
            if not r["workspace"]:
                raise Refused("approve needs the workspace (the approval is bound to it)")
            r["command"] = _command(msg.get("command"))
            if r["command"] is not None:
                mine = command_digest(r["command"])
                if r["digest"] and r["digest"] != mine:
                    raise Refused("the digest given does not match the command given: nothing was filed "
                                  "(the words shown and the command bound must be the same)")
                r["digest"] = mine
        elif msg.get("command") not in (None, ""):
            raise Refused("only an approve request carries a command")
        if kind == "repo-read" and not (r["task"].startswith("repo:") and r["digest"]):
            raise Refused("repo-read needs task repo:NAME and the path digest")
        if kind == "resume" and not r["mission"]:
            raise Refused("resume needs mission")
        if kind == "deploy-over-stop" and not r["workspace"]:
            raise Refused("deploy-over-stop needs workspace")
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            raise Refused("params must be an object")
        if kind == "limits-raise":
            if len([k for k in ("limits", "extend") if k in params]) != 1:
                raise Refused("limits-raise needs params.limits or params.extend")
            r["params"] = {"limits": _limits(params["limits"])} if "limits" in params else {"extend": _extend(params["extend"])}
        if kind == "claude-on":
            sess = params.get("session")
            if sess is not None and not (isinstance(sess, str) and _SESSION.match(sess)):
                raise Refused("session must be a session id")
            r["params"] = {"session": sess}
        if kind == "switch-on":
            if params.get("switch") not in SWITCHES:
                raise Refused("switch must be one of: " + ", ".join(SWITCHES))
            r["params"] = {"switch": params["switch"]}
        if kind == "providers-add":
            names = params.get("providers")
            if not (isinstance(names, list) and 0 < len(names) <= 20
                    and all(isinstance(x, str) and _PROVIDER.match(x) for x in names)):
                raise Refused("providers must be a list of provider names")
            r["params"] = {"providers": sorted(set(names))}
        if kind in ("resume", "deploy-over-stop"):
            r["clears"], r["stays"] = self._stops_for(kind, r["mission"], r["workspace"])
        t = now()
        key = json.dumps({k: r.get(k) for k in ("kind", "mission", "task", "workspace", "digest", "labels", "params",
                                                  "command", "clears")}, sort_keys=True)
        for old in self.s["requests"].values():
            if old["status"] == "pending" and old["key"] == key:
                return {"ok": True, "request": self._public_request(old), "existing": True}
        pending = [x for x in self.s["requests"].values() if x["status"] == "pending"]
        if len(pending) >= MAX_PENDING:
            raise Refused("too many pending requests; decide or let some expire")
        mine = [x for x in self.s["requests"].values() if (x.get("requestedBy") or {}).get("uid") == peer["uid"]]
        if sum(1 for x in mine if x["status"] == "pending") >= PER_UID_PENDING:
            raise Refused(f"this user already has {PER_UID_PENDING} pending requests; decide or let some expire")
        if sum(1 for x in mine if t - x["created"] < 3600) >= PER_UID_REQUESTS_PER_HOUR:
            raise Refused(f"this user filed {PER_UID_REQUESTS_PER_HOUR} requests in the last hour; try later")
        r.update(id=self._new_id("requests"), key=key, status="pending", created=t,
                 expires=t + _ttl(msg.get("ttl"), REQUEST_TTL), grantTtl=_ttl(msg.get("grantTtl"), GRANT_TTL),
                 requestedBy=peer)
        if len(json.dumps(self._public_request(r))) > MAX_LINE * 3 // 4:
            # Every answer that carries it must stay within a client's limit.
            raise Refused("this request would be too long to show in full (words, workspace or stops); nothing was filed")
        self.s["requests"][r["id"]] = r
        self._audit("request", {"request": r["id"], "kind": kind, "description": self.describe(r)}, peer)
        return {"ok": True, "request": self._public_request(r)}

    def _peer_may_decide(self, peer):
        cfg, why = load_config(self.config_path)
        if cfg is None:
            return f"the authority configuration is not valid ({why}); nothing can be decided"
        if peer["uid"] in cfg["agentUids"]:
            return "this user is an agent user: human decisions are refused from it, code or not"
        # The daemon's own user counts as human: only root can act as it, and
        # it is how the trusted client runs (sudo -u collective-auth ...).
        if cfg["humanUids"] and peer["uid"] not in cfg["humanUids"] and peer["uid"] != os.geteuid():
            return "this user is not one of the configured humans"
        return None

    def op_decide(self, msg, peer):
        rid, code, decision = msg.get("request"), msg.get("code"), msg.get("decision")
        if decision not in ("approve", "deny"):
            raise Refused("decision is approve or deny")
        r = self.s["requests"].get(rid) if isinstance(rid, str) else None
        if r is None:
            raise Refused("no such request")
        if r["status"] != "pending":
            raise Refused(f"request {rid} is {r['status']}, not pending")
        who = self._peer_may_decide(peer)
        if who:
            self._refusal("decide-refused", {"request": rid, "why": who}, peer)
            raise Refused(who, commit=True)
        broken = self.s.get("auditBroken") or self.damaged
        if broken:
            self._refusal("decide-refused", {"request": rid, "why": "audit chain broken"}, peer)
            raise Refused(f"the audit log is broken ({broken}): no decision is taken until root repairs it "
                          "(authority.py repair-audit, docs/security/AUTHORITY.md); stops still work", commit=True)
        if self.s.get("frozenAt"):
            self._refusal("decide-frozen", {"request": rid}, peer)
            raise Refused(f"decisions are frozen after {FREEZE_AFTER} wrong codes in all (since "
                          f"{iso(self.s['frozenAt'])}): root must reset them (authority.py reset-failures); "
                          "stops still work", commit=True)
        t = now()
        if self.s["lockedUntil"] > t:
            self._refusal("decide-locked", {"request": rid}, peer)
            raise Refused(f"too many wrong codes: locked until {iso(self.s['lockedUntil'])}", commit=True)
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{%d}" % DIGITS, code):
            return self._wrong_code(rid, peer, t, "not a code")
        try:
            key = read_seed(self.dir)
        except (OSError, ValueError):
            raise Refused("no one-time code is enrolled: run enroll first")
        step = match_code(key, code, t)
        if step is None:
            return self._wrong_code(rid, peer, t, "wrong or expired code")
        if str(step) in self.s["usedSteps"]:
            self._refusal("decide-replay", {"request": rid, "usedFor": self.s["usedSteps"][str(step)]}, peer)
            raise Refused("this code was already used; wait for the next one. If you did not use it, "
                          "someone else did: check `audit`", commit=True)
        self.s["usedSteps"][str(step)] = rid
        self.s["failures"], self.s["lockouts"] = 0, 0      # failuresTotal is kept: only root resets it
        r["status"] = "approved" if decision == "approve" else "denied"
        r["decidedAt"], r["decidedBy"] = t, peer
        out = {"ok": True, "decision": r["status"]}
        if decision == "approve":
            out.update(self._apply(r, t))
        out["request"] = self._public_request(r)
        self._audit("decide", {"request": rid, "decision": r["status"], "description": self.describe(r), "step": step,
                               **{k: out[k] for k in ("grant", "cleared") if k in out}}, peer)
        return out

    def _wrong_code(self, rid, peer, t, why):
        self.s["failures"] += 1
        self.s["failuresTotal"] = int(self.s.get("failuresTotal") or 0) + 1
        locked = frozen = None
        if self.s["failuresTotal"] >= FREEZE_AFTER:
            self.s["frozenAt"], frozen = t, iso(t)
        if self.s["failures"] >= LOCK_AFTER:
            span = min(LOCK_BASE * 2 ** self.s["lockouts"], LOCK_MAX)
            self.s["lockedUntil"], locked = t + span, iso(t + span)
            self.s["lockouts"] += 1
            self.s["failures"] = 0
        self._audit("decide-wrong-code", {"request": rid, "why": why, "lockedUntil": locked,
                                          "failuresTotal": self.s["failuresTotal"], "frozen": frozen}, peer)
        extra = (f"; decisions are now frozen until root resets them (authority.py reset-failures)" if frozen
                 else f"; locked until {locked}" if locked else "")
        raise Refused(why + extra, commit=True)

    def _apply(self, r, t):
        k = r["kind"]
        out = {}
        if k in CONSUMABLE or k == "repo-read":
            g = {"id": self._new_id("grants"), "kind": k, "request": r["id"], "mission": r.get("mission"),
                 "task": r.get("task"), "workspace": r.get("workspace"), "digest": r.get("digest"),
                 "labels": r.get("labels") or [], "command": r.get("command"), "spent": False,
                 "expires": t + r["grantTtl"], "created": t}
            self.s["grants"][g["id"]] = g
            out["grant"] = g["id"]
        if k in ("resume", "deploy-over-stop"):
            out["cleared"] = self._clear(r.get("clears") or [])
        elif k == "limits-raise":
            p = r["params"]
            if "limits" in p:
                self.s["ceiling"].update(p["limits"])
                out["ceiling"] = dict(self.s["ceiling"])
            else:
                e = p["extend"]
                until = t + e["hours"] * 3600 if e["mission"] else _next_utc_day(t)
                gid = self._new_id("extends")
                self.s["extends"][gid] = {**e, "id": gid, "from": t, "until": until, "request": r["id"]}
                out["extend"] = self._public_extend(self.s["extends"][gid])
        elif k in FEATURES:
            f = FEATURES[k]
            self.s["features"][f] = {"on": True, **({"session": r["params"].get("session")} if f == "claude" else {})}
            out["features"] = dict(self.s["features"])
        elif k == "switch-on":
            self.s["features"][r["params"]["switch"]] = {"on": True}
            out["features"] = dict(self.s["features"])
        elif k == "providers-add":
            self.s["providers"] = sorted(set(self.s["providers"]) | set(r["params"]["providers"]))
            out["providers"] = list(self.s["providers"])
        return out

    def _clear(self, ids):
        out = []
        for sid in ids:
            s = self.s["stops"].pop(sid, None)
            if s:
                out.append(s.get("mission") or s.get("workspace"))
        return out

    def _public_extend(self, e):
        return {**{k: e.get(k) for k in ("id", "pool", "mission", "tokens", "usd", "request")},
                "from": iso(e["from"]), "until": iso(e["until"]), "revoked": bool(e.get("revoked"))}

    def op_consume(self, msg, peer):
        kind = msg.get("kind", "approve")
        if kind not in CONSUMABLE:
            raise Refused("kind must be approve, resume or deploy-over-stop")
        mission, task = _opt_id(msg.get("mission"), "mission"), _opt_id(msg.get("task"), "task")
        digest, labels = _digest(msg.get("digest")), _labels(msg.get("labels"))
        ws = _stop_workspace(msg.get("workspace"))
        command = msg.get("command")
        if command is not None and not (isinstance(command, str) and len(command) <= 64 * 1024):
            raise Refused("command must be text")
        t = now()
        for g in sorted(self.s["grants"].values(), key=lambda x: x["created"]):
            if g["kind"] != kind or g["spent"] or g["expires"] <= t:
                continue
            if kind == "approve":
                if g["mission"] != mission or g["task"] != task or not labels or not set(labels) <= set(g["labels"]):
                    continue
                if g["digest"] and g["digest"] != digest:
                    continue
                # The words the person read are bound exactly, character for
                # character (the digest alone would let another spacing of
                # them through: in `python3 -c` indentation is meaning).
                if g.get("command") is not None and command != g["command"]:
                    continue
                if g.get("workspace") != ws:
                    continue
            elif kind == "resume":
                if g["mission"] != mission:
                    continue
            elif g["workspace"] != ws:
                continue
            g.update(spent=True, spentAt=t, spentBy=peer)
            self._audit("consume", {"grant": g["id"], "kind": kind, "mission": mission, "task": task,
                                    "digest": digest, "labels": labels, "workspace": ws,
                                    "exactCommand": g.get("command") is not None}, peer)
            return {"ok": True, "grant": g["id"]}
        self._refusal("consume-refused", {"kind": kind, "mission": mission, "task": task, "digest": digest,
                                          "labels": labels, "workspace": ws}, peer)
        return {"ok": False, "reason": "no matching unspent approval"}

    def op_stop(self, msg, peer):
        mission, ws = _opt_id(msg.get("mission"), "mission"), _stop_workspace(msg.get("workspace"))
        if not mission and not ws:
            raise Refused("stop needs mission, workspace or both")
        reason = shown(str(msg.get("reason") or "stopped by operator")[:200])
        t = now()
        sid = next((k for k, s in self.s["stops"].items() if s.get("mission") == mission and s.get("workspace") == ws),
                   None)
        if sid is not None:
            self.mem_stops.pop((mission, ws), None)
            return {"ok": True, "stop": sid, "existing": True}   # already held: nothing new to log
        if len(self.s["stops"]) >= MAX_STOPS:
            raise Refused(f"{MAX_STOPS} stops are recorded already; clients hold locally until some are lifted")
        if not self._is_person(peer):
            mine = sum(1 for s in self.s["stops"].values() if (s.get("by") or {}).get("uid") == peer.get("uid"))
            if mine >= PER_UID_STOPS:
                raise Refused(f"this user has {PER_UID_STOPS} stops recorded already; not recorded (held locally; "
                              "root can clear them: authority.py clear-stops --uid UID)")
        sid = self._new_id("stops")
        self.s["stops"][sid] = {"id": sid, "mission": mission, "workspace": ws, "reason": reason, "at": t, "by": peer}
        self._audit("stop", {"stop": sid, "mission": mission, "workspace": ws, "reason": reason}, peer)
        self.mem_stops.pop((mission, ws), None)
        return {"ok": True, "stop": sid}

    def _public_stop(self, s):
        return {**{k: s.get(k) for k in ("id", "mission", "workspace", "reason")}, "at": iso(s["at"]),
                "by": (s.get("by") or {}).get("uid")}

    def op_held(self, msg, peer):
        """Is this workspace (or what lies inside or around it, not at / or
        a home directory) or this mission held by a stop? Only the stops that
        hold it are named (at most LIST_MAX), with their count."""
        mission, ws = _opt_id(msg.get("mission"), "mission"), _stop_workspace(msg.get("workspace"))
        if not mission and not ws:
            raise Refused("held needs mission, workspace or both")
        hits = [s for s in sorted([*self.s["stops"].values(), *self.mem_stops.values()], key=lambda x: x.get("at", 0))
                if (mission and s.get("mission") == mission) or (ws and nested(s.get("workspace"), ws, self.homes))]
        return {"ok": True, "held": bool(hits), "count": len(hits), "stops": [self._public_stop(s) for s in hits[:LIST_MAX]]}

    def op_get_request(self, msg, peer):
        r = self.s["requests"].get(msg.get("id")) if isinstance(msg.get("id"), str) else None
        if r is None:
            raise Refused("no such request")
        return {"ok": True, "request": self._public_request(r)}

    def _page(self, items, msg, render):
        """One page of a long list, at most PAGE_BYTES: (entries, next offset or None)."""
        off = msg.get("offset", 0)
        if type(off) is not int or off < 0:
            raise Refused("offset is a whole number from 0")
        out, size = [], 0
        for i in range(off, len(items)):
            x = render(items[i])
            n = len(json.dumps(x))
            if out and size + n > PAGE_BYTES:
                return out, i
            out.append(x)
            size += n
        return out, None

    def op_pending(self, msg, peer):
        items = sorted((r for r in self.s["requests"].values() if r["status"] == "pending"), key=lambda r: r["created"])
        page, nxt = self._page(items, msg, self._public_request)
        return {"ok": True, "pending": page, "next": nxt, "total": len(items)}

    def op_stops(self, msg, peer):
        items = sorted(self.s["stops"].values(), key=lambda s: s.get("at", 0))
        page, nxt = self._page(items, msg, self._public_stop)
        return {"ok": True, "stops": page, "next": nxt, "total": len(items), "inMemory": len(self.mem_stops)}

    def op_grant_query(self, msg, peer):
        """Does an unspent, unexpired grant bind exactly this? approve:
        mission, task, workspace, labels (those asked about within the
        grant's), command digest (and words, when the grant has them);
        repo-read: mission, task repo:NAME and path digest. Nothing is spent."""
        kind = msg.get("kind")
        if kind not in ("approve", "repo-read"):
            raise Refused("kind is approve or repo-read")
        mission, task = _opt_id(msg.get("mission"), "mission"), _opt_id(msg.get("task"), "task")
        digest, labels, ws = _digest(msg.get("digest")), _labels(msg.get("labels")), _stop_workspace(msg.get("workspace"))
        command = msg.get("command")
        t = now()
        for g in self.s["grants"].values():
            if g["kind"] != kind or g["spent"] or g["expires"] <= t or g["mission"] != mission or g["task"] != task:
                continue
            if kind == "repo-read":
                if g["digest"] == digest:
                    return {"ok": True, "match": True, "grant": g["id"]}
                continue
            if g.get("workspace") != ws or not set(labels) <= set(g["labels"]):
                continue
            if g["digest"] and g["digest"] != digest:
                continue
            if g.get("command") is not None and command is not None and command != g["command"]:
                continue
            return {"ok": True, "match": True, "grant": g["id"]}
        return {"ok": True, "match": False}

    def op_limits_lower(self, msg, peer):
        new = _limits(msg.get("limits"))
        cur = self.s["ceiling"]
        for key, v in new.items():
            if not stricter_or_equal(key, v, cur.get(key, LIMIT_KEYS[key][1])):
                raise Refused(f"{key}: {v} is not lower than what a human allowed; raising needs a code")
        changed = {k: v for k, v in new.items() if cur.get(k, LIMIT_KEYS[k][1]) != v}
        if not changed:
            return {"ok": True, "ceiling": dict(cur), "unchanged": True}   # a no-op: nothing to log
        self._safe_op_allowed(peer)
        cur.update(changed)
        self._audit("limits-lower", {"limits": changed}, peer)
        return {"ok": True, "ceiling": dict(cur)}

    def op_feature_off(self, msg, peer):
        f = msg.get("feature")
        if f not in ("claude", "internet", *SWITCHES):
            raise Refused("feature is one of: claude, internet, " + ", ".join(SWITCHES))
        off = {"on": False, **({"session": None} if f == "claude" else {})}
        if self.s["features"].get(f) == off:
            return {"ok": True, "features": dict(self.s["features"]), "unchanged": True}
        self._safe_op_allowed(peer)
        self.s["features"][f] = off
        self._audit("feature-off", {"feature": f}, peer)
        return {"ok": True, "features": dict(self.s["features"])}

    def op_extend_revoke(self, msg, peer):
        e = self.s["extends"].get(msg.get("id")) if isinstance(msg.get("id"), str) else None
        if e is None:
            raise Refused("no such allowance")
        if e.get("revoked"):
            return {"ok": True, "extend": self._public_extend(e), "unchanged": True}
        self._safe_op_allowed(peer)
        e["revoked"], e["until"] = True, min(e["until"], now())
        self._audit("extend-revoke", {"extend": e["id"]}, peer)
        return {"ok": True, "extend": self._public_extend(e)}

    def _root_only(self, peer, what):
        if peer.get("uid") != 0:
            raise Refused(f"{what} is for root only (sudo)")

    def op_drop_stop(self, msg, peer):
        """Root only, for recovery: remove one recorded stop (logged)."""
        self._root_only(peer, "drop-stop")
        sid = msg.get("id")
        if not isinstance(sid, str) or sid not in self.s["stops"]:
            raise Refused("no such stop")
        s = self.s["stops"].pop(sid)
        self._audit("stop-dropped", {"stops": [sid], "mission": s.get("mission"), "workspace": s.get("workspace")},
                    peer)
        return {"ok": True, "dropped": [sid]}

    def op_clear_stops(self, msg, peer):
        """Root only, for recovery: remove every stop one uid recorded (an
        agent user that filled its quota; logged)."""
        self._root_only(peer, "clear-stops")
        uid = msg.get("uid")
        if type(uid) is not int or uid < 0:
            raise Refused("uid must be a number")
        ids = sorted(k for k, s in self.s["stops"].items() if (s.get("by") or {}).get("uid") == uid)
        for k in ids:
            del self.s["stops"][k]
        self.mem_stops = {k: v for k, v in self.mem_stops.items() if (v.get("by") or {}).get("uid") != uid}
        if ids:
            self._audit("stops-cleared", {"uid": uid, "stops": ids}, peer)
        return {"ok": True, "dropped": ids}

    def op_reset_failures(self, msg, peer):
        self._root_only(peer, "reset-failures")
        old = {k: self.s.get(k) for k in ("failuresTotal", "frozenAt", "lockedUntil")}
        self.s.update(failures=0, failuresTotal=0, frozenAt=None, lockedUntil=0, lockouts=0)
        self._audit("reset-failures", {"before": old}, peer)
        return {"ok": True, "reset": old}

    def op_repair_audit(self, msg, peer):
        """Root only: keep the broken log aside (with its sha256 recorded)
        and start a new chain whose first row says so."""
        self._root_only(peer, "repair-audit")
        why = self.s.get("auditBroken") or self.damaged or verify_chain(self.audit_path, self.s)[1]
        if not why:
            return {"ok": True, "repaired": False, "why": "the audit chain is valid; nothing to repair"}
        kept = f"{self.audit_path}.broken-{int(now())}"
        h = hashlib.sha256()
        try:
            with open(self.audit_path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            os.rename(self.audit_path, kept)
        except FileNotFoundError:
            kept = None
        prev = {"seq": self.s.get("auditSeq"), "head": self.s.get("auditHead")}
        self.s["auditSeq"], self.s["auditHead"] = 0, "0" * 64
        self.s.pop("auditBroken", None)
        self.damaged = None
        self._audit("audit-restarted", {"why": why, "keptAs": kept, "keptSha256": h.hexdigest() if kept else None,
                                        "previous": prev}, peer)
        return {"ok": True, "repaired": True, "keptAs": kept}

    def op_status(self, msg, peer):
        """A summary, small whatever was recorded: at most LIST_MAX entries
        of each list (the newest pending requests, briefly; the oldest
        stops; unspent grants) and the counts. The whole of a request:
        `get-request`; every pending request or stop: `pending`, `stops`
        (paged); whether something is held: `held`; whether a grant binds
        something: `grant-query`."""
        t = now()
        ceiling = {k: self.s["ceiling"].get(k, LIMIT_KEYS[k][1]) for k in LIMIT_KEYS}
        pending = sorted((r for r in self.s["requests"].values() if r["status"] == "pending"), key=lambda r: r["created"])
        stops = sorted(self.s["stops"].values(), key=lambda s: s.get("at", 0))
        grants = sorted((g for g in self.s["grants"].values() if not g["spent"] and g["expires"] > t),
                        key=lambda g: g["created"])
        approved = [g for g in grants if g["kind"] == "approve"]
        return {"ok": True, "level": self.config["level"], "daemonUid": os.geteuid(), "peer": peer,
                "pending": [self._public_request(r, brief=True) for r in pending[-LIST_MAX:]],
                "pendingCount": len(pending),
                "grants": [self._public_grant(g) for g in grants[:LIST_MAX]], "grantsCount": len(grants),
                # Unspent approvals with what binds them (spent ones no longer approve anything).
                "approvedTasks": [{k: g.get(k) for k in ("mission", "task", "workspace", "digest", "labels")}
                                  for g in approved[:LIST_MAX]],
                "stops": [self._public_stop(s) for s in stops[:LIST_MAX]], "stopsCount": len(stops),
                "stopsInMemory": len(self.mem_stops),
                "ceiling": ceiling, "features": self.s["features"], "providers": list(self.s["providers"]),
                "extends": [self._public_extend(e) for e in self.s["extends"].values() if e["until"] > t],
                "lockedUntil": iso(self.s["lockedUntil"]) if self.s["lockedUntil"] > t else None,
                "failuresTotal": self.s.get("failuresTotal", 0),
                "decisionsFrozen": iso(self.s["frozenAt"]) if self.s.get("frozenAt") else None,
                "auditBroken": self.s.get("auditBroken") or self.damaged, "lowSpace": self.low_space,
                "recovered": self.recovered,
                "seedEnrolled": os.path.exists(_seed_path(self.dir)),
                "ttl": {"requestMaxSeconds": REQUEST_TTL[2], "grantMaxSeconds": GRANT_TTL[2]}}

    def _read_log(self, op, msg, peer):
        """`audit` and `verify`: the file is opened and the recorded head
        taken under the lock, and read and hashed outside it (a long log
        never holds up a decision or a stop). A uid that is not a person's
        may read once every READ_EVERY seconds."""
        n = msg.get("last", 50)
        if op == "audit" and (type(n) is not int or not 1 <= n <= 1000):
            raise Refused("last is 1 to 1000")
        if not self._is_person(peer):
            t = time.monotonic()
            key = (peer.get("uid"), op)
            last = self._reads.get(key)
            if last and t - last < READ_EVERY:
                raise Refused(f"{op} is answered once every {READ_EVERY} seconds for this user; try again shortly")
            self._reads[key] = t
            if len(self._reads) > 10000:
                self._reads = {key: t}
        with self.lock:
            head = {"auditSeq": self.s.get("auditSeq"), "auditHead": self.s.get("auditHead")}
            damaged = self.damaged
            try:
                f = open(self.audit_path, "rb")
                size = os.fstat(f.fileno()).st_size
            except FileNotFoundError:
                f, size = None, 0
        try:
            if op == "audit":
                if f is None:
                    return {"ok": True, "lines": []}
                f.seek(max(0, size - 4 * 1024 * 1024))
                lines = f.read(size - f.tell()).decode("ascii", "replace").splitlines()[-n:]
                out = []
                for x in lines:
                    try:
                        out.append(json.loads(x))
                    except ValueError:
                        out.append({"unreadable": x[:200]})
                return {"ok": True, "lines": out}
            data = f.read(size) if f is not None else b""
        finally:
            if f is not None:
                f.close()
        ok, why, _entries = scan_chain(self.audit_path, data=data)
        if ok:
            ok, why = _head_in(self.audit_path, _entries, head)
        return {"ok": True, "valid": ok and not damaged, "why": why or damaged, "entries": head["auditSeq"],
                "head": head["auditHead"]}


def _fsync_dir(d):
    dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _rotated_files(audit_path):
    """The log files rotated out (audit.log.<12 digits>), oldest first."""
    d, base = os.path.dirname(audit_path), os.path.basename(audit_path)
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return sorted(os.path.join(d, x) for x in names if re.fullmatch(re.escape(base) + r"\.[0-9]{12}", x))


def _last_line_hash(path):
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        f.seek(max(0, size - 256 * 1024))
        lines = [x for x in f.read().split(b"\n") if x]
    return hashlib.sha256(lines[-1]).hexdigest() if lines else None


def _rotated_ends_at(audit_path, seq, head):
    """The current log is empty after a rotation: the recorded head must be
    the last line of the file rotated at that entry."""
    p = f"{audit_path}.{int(seq):012d}"
    try:
        return _last_line_hash(p) == head
    except OSError:
        return False


def _head_in(path, entries, state):
    """Is the state's recorded head one of the entries (or where they start,
    or the end of the file rotated just before)? (ok, why)"""
    seq, head = int(state.get("auditSeq") or 0), state.get("auditHead")
    if not seq:
        return True, None
    if any(e["seq"] == seq and e["hash"] == head for e in entries):
        return True, None
    if entries and entries[0]["seq"] - 1 == seq and entries[0]["row"].get("prev") == head:
        return True, None
    if not entries and _rotated_ends_at(path, seq, head):
        return True, None
    return False, "the log does not contain the last entry the daemon recorded (cut off or replaced)"


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def _next_utc_day(t):
    d = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return (d + datetime.timedelta(days=1)).timestamp()


def scan_chain(path, data=None):
    """(valid, why, entries). Each line must name the sha256 of the line
    before it, sequence numbers must run on by one, and the file must end
    with a whole line (a torn write is found). The file starts at entry 1,
    or, after a rotation, with an "audit-continued" row whose `prev` is the
    last hash of the file rotated out (verify --all checks that link).
    entries: [{"seq", "hash", "row"}]."""
    if data is None:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            data = b""
    if data and not data.endswith(b"\n"):
        return False, "the last line is incomplete (a write was torn)", []
    prev, seq, entries = None, None, []
    for n, raw in enumerate(data.split(b"\n"), 1):
        if not raw:
            continue
        try:
            row = json.loads(raw.decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            return False, f"line {n} is not a JSON record", []
        if seq is None and isinstance(row, dict):
            if row.get("seq") == 1:
                prev, seq = "0" * 64, 0
            elif row.get("event") == "audit-continued" and type(row.get("seq")) is int and row["seq"] > 1:
                prev, seq = row.get("prev"), row["seq"] - 1
            else:
                return False, f"line {n} neither starts the log nor continues a rotated one", []
        if not isinstance(row, dict) or row.get("prev") != prev or row.get("seq") != seq + 1:
            return False, f"line {n} does not follow line {n - 1} (edited, removed or reordered)", []
        prev, seq = hashlib.sha256(raw).hexdigest(), seq + 1
        entries.append({"seq": seq, "hash": prev, "row": row})
    return True, None, entries


def verify_chain(path, state=None):
    """(valid, why): scan_chain, and the state's recorded head must be one
    of the entries (so a cut-off tail is found)."""
    ok, why, entries = scan_chain(path)
    if not ok or state is None:
        return ok, why
    return _head_in(path, entries, state)


def verify_all(path, state=None):
    """Offline: every rotated file and the current one, each continuing the
    one before (its first row's `prev` is the last hash of the previous
    file, and names that file's sha256)."""
    files = [*_rotated_files(path), path]
    last = None
    for p in files:
        try:
            with open(p, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            data = b""
        ok, why, entries = scan_chain(p, data=data)
        if not ok:
            return False, f"{os.path.basename(p)}: {why}"
        if entries and last is not None:
            first = entries[0]["row"]
            if (entries[0]["seq"] != last["seq"] + 1 or first.get("prev") != last["hash"]
                    or first.get("previousSha256") != last["sha256"]):
                return False, f"{os.path.basename(p)} does not continue the file before it"
        if entries:
            last = {"seq": entries[-1]["seq"], "hash": entries[-1]["hash"], "sha256": hashlib.sha256(data).hexdigest()}
    if state is not None:
        ok, why, entries = scan_chain(path)
        return _head_in(path, entries, state)
    return True, None


# --------------------------------------------------------------------------
# The server.

def _peercred(sock):
    pid, uid, gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    return {"pid": pid, "uid": uid, "gid": gid}


def _read_line(conn, deadline=None):
    """One line, at most MAX_LINE bytes, within IO_TIMEOUT in all (a peer
    that sends a byte at a time does not hold a slot for longer)."""
    deadline = deadline or time.monotonic() + IO_TIMEOUT
    buf = b""
    while b"\n" not in buf:
        left = deadline - time.monotonic()
        if left <= 0:
            raise socket.timeout("request not complete in time")
        conn.settimeout(left)
        chunk = conn.recv(4096)
        if not chunk:
            break
        buf += chunk
        if len(buf) > MAX_LINE:
            raise Refused("request too large")
    return buf.split(b"\n", 1)[0]


def _serve_one(auth, conn, peer, done):
    try:
        conn.settimeout(IO_TIMEOUT)
        try:
            raw = _read_line(conn)
            msg = json.loads(raw.decode("utf-8"))
            if not isinstance(msg, dict):
                raise Refused("a request is a JSON object")
            out = auth.handle(msg, peer)
        except Refused as e:
            out = {"ok": False, "reason": str(e)}
        except (ValueError, UnicodeDecodeError):
            out = {"ok": False, "reason": "not a JSON request"}
        except socket.timeout:
            return
        except Exception as e:  # never die on one request; fail closed for it
            out = {"ok": False, "reason": f"internal error ({type(e).__name__})"}
        conn.sendall(json.dumps(out, sort_keys=True).encode("utf-8") + b"\n")
    except OSError:
        pass
    finally:
        conn.close()
        done()


class Slots:
    """Connection slots: any uid but root and the configured humans gets at
    most PER_UID_CONNECTIONS at once, and all of them together at most
    MAX_CONNECTIONS - HUMAN_RESERVED, so an agent user can never take the
    slots a person needs to decide or to stop (docs/security/AUTHORITY.md)."""

    def __init__(self, humans):
        self.humans = set(humans) | {0}
        self.lock = threading.Lock()
        self.per_uid, self.total, self.general = {}, 0, 0

    def take(self, uid):
        with self.lock:
            if uid in self.humans:
                if self.total >= MAX_CONNECTIONS:
                    return False
            else:
                if self.per_uid.get(uid, 0) >= PER_UID_CONNECTIONS or self.general >= MAX_CONNECTIONS - HUMAN_RESERVED:
                    return False
                self.general += 1
            self.total += 1
            self.per_uid[uid] = self.per_uid.get(uid, 0) + 1
            return True

    def give(self, uid):
        with self.lock:
            self.total -= 1
            if uid not in self.humans:
                self.general -= 1
            self.per_uid[uid] -= 1
            if not self.per_uid[uid]:
                del self.per_uid[uid]


def serve(config, config_path=CONFIG_PATH):
    if pwd.getpwuid(os.geteuid()).pw_name != config["daemonUser"]:
        raise SystemExit(f"run the daemon as {config['daemonUser']}")
    path = config["socket"]
    d = os.path.dirname(path)
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o022:
        raise SystemExit(f"{d} must be a directory of {config['daemonUser']}, writable only by it")
    auth = Authority(config, config_path, snapshot_path=os.path.join(d, "snapshot.json"))
    auth._publish_snapshot()
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o111)   # the socket: anyone may connect; the peer check is per request
    try:
        srv.bind(path)
    finally:
        os.umask(old)
    os.chmod(path, 0o666)
    srv.listen(128)
    slots = Slots(config["humanUids"])
    stopping = threading.Event()

    def _term(_signum, _frame):
        stopping.set()
        srv.close()

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)

    def _flusher():
        # Counts of refusals not logged one by one are written every minute.
        while not stopping.wait(REFUSAL_ROW_EVERY / 2):
            auth.flush_refusals()
            with auth.lock:
                auth.scan_queue()
    threading.Thread(target=_flusher, daemon=True).start()
    print(f"collective authority: level {config['level']}, socket {path}", file=sys.stderr, flush=True)
    while not stopping.is_set():
        try:
            conn, _ = srv.accept()
        except OSError:
            if stopping.is_set():
                break
            continue
        try:
            peer = _peercred(conn)
        except OSError:
            conn.close()
            continue
        if not slots.take(peer["uid"]):
            try:
                conn.setblocking(False)
                conn.send(b'{"ok": false, "reason": "busy", "busy": true}\n')
            except OSError:
                pass
            conn.close()
            continue
        uid = peer["uid"]
        threading.Thread(target=_serve_one, args=(auth, conn, peer, lambda u=uid: slots.give(u)), daemon=True).start()
    try:
        os.unlink(path)
    except OSError:
        pass
    auth.flush_refusals(force=True)
    return 0


# --------------------------------------------------------------------------
# The trusted client. Root-owned like the daemon, but only as trustworthy as
# the account and terminal it runs in: a process running as the same user
# can draw on that terminal. Run it as collective-auth from a terminal no
# agent can reach (docs/security/AUTHORITY.md).

class Unreachable(Exception):
    pass


def call(config, msg, timeout=IO_TIMEOUT):
    """One request to the daemon the configuration names. Raises
    Unreachable when it cannot be reached or is not who it must be."""
    try:
        want = pwd.getpwnam(config["daemonUser"]).pw_uid
    except KeyError:
        raise Unreachable(f"no user {config['daemonUser']}")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(config["socket"])
        got = _peercred(s)["uid"]
        if got != want:
            raise Unreachable(f"the socket {config['socket']} is served by uid {got}, not by {config['daemonUser']}")
        s.sendall(json.dumps(msg).encode("utf-8") + b"\n")
        raw = _read_line(s)
        out = json.loads(raw.decode("utf-8"))
        if not isinstance(out, dict) or not isinstance(out.get("ok"), bool):
            raise Unreachable("the daemon gave no valid answer")
        return out
    except (OSError, ValueError, UnicodeDecodeError, Refused) as e:
        if isinstance(e, Unreachable):
            raise
        raise Unreachable(f"the authority daemon cannot be reached ({type(e).__name__}: {e})")
    finally:
        s.close()


def enroll(config, force=False):
    d = config["stateDir"]
    path = _seed_path(d)
    if os.path.exists(path) and not force:
        raise SystemExit("a seed is already enrolled; --force replaces it (the old phone entry stops working)")
    key = secrets.token_bytes(20)
    text = base64.b32encode(key).decode("ascii").rstrip("=")
    _write_atomic(path, (text + "\n").encode("ascii"))
    os.chmod(path, 0o600)
    print("Add this to an authenticator app (TOTP, SHA1, 6 digits, 30 s), then clear this terminal:")
    print(f"otpauth://totp/Collective:operator?secret={text}&issuer=Collective&algorithm=SHA1&digits=6&period=30")
    return 0


def _client_main(args, config_path=CONFIG_PATH):
    cfg, why = load_config(config_path)
    if cfg is None:
        print(f"authorization not enforced: {why}" if why == "absent" else f"configuration invalid: {why}",
              file=sys.stderr)
        return 3
    try:
        if args.cmd == "decide":
            got = call(cfg, {"op": "get-request", "id": args.request})
            r = got.get("request") if got.get("ok") else None
            if r is None or r.get("status") != "pending":
                print(f"no pending request {shown(args.request)}", file=sys.stderr)
                return 2
            print(shown(r["description"]))
            code = getpass.getpass("One-time code (or empty to cancel): ").strip()
            if not code:
                return 3
            out = call(cfg, {"op": "decide", "request": args.request, "code": code,
                             "decision": "deny" if args.deny else "approve"})
            if out.get("ok"):
                # What was decided, in the daemon's words (its answer, not what was printed above).
                print(f"{out.get('decision', '').upper()}: {shown((out.get('request') or {}).get('description'))}")
        elif args.cmd == "audit":
            out = call(cfg, {"op": "audit", "last": args.last})
        elif args.cmd in ("reset-failures", "repair-audit"):
            out = call(cfg, {"op": args.cmd})
        elif args.cmd == "drop-stop":
            out = call(cfg, {"op": "drop-stop", "id": args.id})
        elif args.cmd == "clear-stops":
            out = call(cfg, {"op": "clear-stops", "uid": args.uid})
        elif args.cmd in ("pending", "stops"):
            # Every page (each answer stays under the client's 64 KiB limit).
            items, off = [], 0
            while off is not None:
                page = call(cfg, {"op": args.cmd, "offset": off})
                if not page.get("ok"):
                    out = page
                    break
                items += page.get(args.cmd) or []
                off = page.get("next")
            else:
                out = {"ok": True, args.cmd: items}
        else:
            out = call(cfg, {"op": "status"})
    except Unreachable as e:
        print(shown(str(e)), file=sys.stderr)
        return 3
    # ensure_ascii: every control, bidi or other non-ASCII character is printed as an escape
    print(json.dumps(out, indent=2, sort_keys=True, ensure_ascii=True))
    return 0 if out.get("ok") else 3


def main(argv=None):
    p = argparse.ArgumentParser(prog="authority.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the daemon (as the configured user)")
    s.add_argument("--config", default=CONFIG_PATH)
    e = sub.add_parser("enroll", help="create the one-time-code seed (as the configured user)")
    e.add_argument("--config", default=CONFIG_PATH)
    e.add_argument("--force", action="store_true", help="replace an enrolled seed (lost phone)")
    v = sub.add_parser("verify", help="check the audit chain offline (as the configured user)")
    v.add_argument("--config", default=CONFIG_PATH)
    v.add_argument("--all", action="store_true", help="also every rotated log file and their links")
    sub.add_parser("status", help="ask the daemon (trusted client)")
    sub.add_parser("pending", help="every pending request, in full (trusted client)")
    sub.add_parser("stops", help="every recorded stop (trusted client)")
    a = sub.add_parser("audit", help="last audit entries (trusted client)")
    a.add_argument("--last", type=int, default=50)
    d = sub.add_parser("decide", help="approve or deny one request with a code (trusted client)")
    d.add_argument("request")
    d.add_argument("--deny", action="store_true")
    sub.add_parser("reset-failures", help="root only: end a freeze after too many wrong codes")
    sub.add_parser("repair-audit", help="root only: keep a broken audit log aside and start a new chain")
    ds = sub.add_parser("drop-stop", help="root only: remove one recorded stop (recovery; logged)")
    ds.add_argument("id")
    cs = sub.add_parser("clear-stops", help="root only: remove every stop one uid recorded (recovery; logged)")
    cs.add_argument("--uid", type=int, required=True)
    args = p.parse_args(argv)
    if args.cmd in ("status", "pending", "stops", "audit", "decide", "reset-failures", "repair-audit", "drop-stop",
                    "clear-stops"):
        return _client_main(args)
    cfg, why = load_config(args.config)
    if cfg is None:
        print(f"{args.config}: {why}", file=sys.stderr)
        return 2
    if args.cmd == "serve":
        return serve(cfg, args.config)
    if args.cmd == "enroll":
        return enroll(cfg, args.force)
    st = None
    try:
        with open(os.path.join(cfg["stateDir"], "state.json"), "rb") as f:
            st = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError) as err:
        if getattr(err, "errno", None) in (errno.EACCES, errno.EPERM):
            print("run verify as the daemon user", file=sys.stderr)
            return 2
    log = os.path.join(cfg["stateDir"], "audit.log")
    ok, why = verify_all(log, st) if args.all else verify_chain(log, st)
    print("audit chain valid" if ok else f"audit chain BROKEN: {why}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
