#!/usr/bin/env python3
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
    over a stop, raise a limit, switch Claude mode or internet access on)
    is a *request* anyone may file and only a one-time code (RFC 6238) can
    approve or deny; each time step is accepted once, for one request;
  * approvals are grants bound to mission, task, workspace, the digest of
    the exact command and the permission labels, single use, spent here;
  * stops can be recorded by anyone; only an approved resume or
    deploy-over-stop request clears them;
  * every change is appended to a hash-chained audit log.

Stdlib only; no shell, no network. Subcommands:
  serve      run the daemon (as the configured user)
  enroll     create the TOTP seed (as the configured user; prints the URI once)
  verify     check the audit chain offline (as the configured user)
  status | pending | audit | decide REQ   the trusted client (any user):
             talks to the daemon with the same peer check as brain.py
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

CONFIG_PATH = "/etc/collective/authority.json"
DEFAULT_STATE_DIR = "/var/lib/collective-auth"
MAX_LINE = 64 * 1024          # one request or answer
MAX_PENDING = 200             # pending requests kept at once
MAX_CONNECTIONS = 16          # served at the same time; the rest are refused
IO_TIMEOUT = 5.0              # seconds to send one request
STEP = 30                     # RFC 6238 time step
DIGITS = 6
WINDOW = 1                    # steps accepted before and after now
LOCK_AFTER = 5                # wrong codes in a row before a lockout
LOCK_BASE = 30                # first lockout, seconds; doubles
LOCK_MAX = 900
REQUEST_TTL = (60, 15 * 60, 24 * 3600)      # min, default, max (seconds)
GRANT_TTL = (60, 24 * 3600, 7 * 24 * 3600)
KINDS = ("approve", "repo-read", "resume", "deploy-over-stop", "limits-raise", "claude-on", "internet-on")
CONSUMABLE = ("approve", "resume", "deploy-over-stop")
FEATURES = {"claude-on": "claude", "internet-on": "internet"}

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
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


class Refused(Exception):
    """A request the daemon answers with ok: false."""


def now():
    return time.time()


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat(timespec="seconds")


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

def _text(v, limit):
    return _CTRL.sub(" ", str(v))[:limit] if v is not None else ""


def _opt_id(v, what):
    if v is None or v == "":
        return None
    if not isinstance(v, str) or not _ID.match(v):
        raise Refused(f"{what} is not a valid id")
    return v


def _workspace(v, required=False):
    if v is None or v == "":
        if required:
            raise Refused("workspace is required")
        return None
    if not isinstance(v, str) or not v.startswith("/") or "\0" in v or len(v) > 4096:
        raise Refused("workspace must be an absolute path")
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
    return sorted({_text(x, 120) for x in v})


def _ttl(v, bounds):
    lo, default, hi = bounds
    if v is None:
        return default
    if type(v) not in (int, float) or v != v or not lo <= v <= hi:
        raise Refused(f"ttl must be between {lo} and {hi} seconds")
    return float(v)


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
    if not (type(hours) in (int, float) and 0 < hours <= 168):
        raise Refused("extend: hours above 0, at most 168")
    return {"pool": pool, "mission": mission, "tokens": tokens, "usd": usd, "hours": hours}


def nested(a, b):
    """Same directory, or one inside the other."""
    if not a or not b:
        return False
    a, b = a.rstrip("/") or "/", b.rstrip("/") or "/"
    return a == b or b.startswith(a + "/") or a.startswith(b + "/") or "/" in (a, b)


# --------------------------------------------------------------------------
# Persistent state, owned by the daemon user.

def _write_atomic(path, data):
    d = os.path.dirname(path)
    tmp = os.path.join(d, f".{os.path.basename(path)}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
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
            "lockedUntil": 0, "lockouts": 0, "ceiling": {},
            "features": {"claude": {"on": False, "session": None}, "internet": {"on": False}},
            "extends": {}, "auditSeq": 0, "auditHead": "0" * 64}


class Authority:
    """The daemon's state and operations. One instance per state directory;
    every operation runs under one lock."""

    def __init__(self, config, config_path=CONFIG_PATH):
        self.config, self.config_path = config, config_path
        self.dir = config["stateDir"]
        self.state_path = os.path.join(self.dir, "state.json")
        self.audit_path = os.path.join(self.dir, "audit.log")
        self.lock = threading.Lock()
        st = os.lstat(self.dir)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise SystemExit(f"{self.dir} must be a directory owned by this user with mode 0700")
        self._instance = os.open(os.path.join(self.dir, "lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self._instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"another authority daemon uses {self.dir}")
        try:
            with open(self.state_path, "rb") as f:
                self.s = json.loads(f.read().decode("utf-8"))
            if not isinstance(self.s, dict) or self.s.get("version") != 1:
                raise SystemExit(f"{self.state_path}: unknown format")
        except FileNotFoundError:
            self.s = _fresh_state()
            self._save()
        ok, why = verify_chain(self.audit_path, self.s)
        if not ok:
            # Keep serving (stops must still work) but say so in every status.
            self.s["auditBroken"] = why
        self._audit("daemon-start", {"level": config["level"]})

    # -- persistence
    def _save(self):
        _write_atomic(self.state_path, json.dumps(self.s, sort_keys=True).encode("utf-8"))

    def _audit(self, event, fields, peer=None):
        seq = int(self.s.get("auditSeq", 0)) + 1
        row = {"seq": seq, "at": iso(now()), "prev": self.s.get("auditHead", "0" * 64), "event": event, **fields}
        if peer:
            row["peer"] = peer
        line = json.dumps(row, sort_keys=True, ensure_ascii=True)
        fd = os.open(self.audit_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="ascii") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
        self.s["auditSeq"], self.s["auditHead"] = seq, hashlib.sha256(line.encode("ascii")).hexdigest()
        self._save()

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

    def _new_id(self, table):
        while True:
            rid = secrets.token_hex(4)
            if rid not in self.s[table]:
                return rid

    # -- descriptions: what the human approves, in the daemon's words
    def describe(self, r):
        k, ws = r["kind"], r.get("workspace") or "(no workspace)"
        said = f' The requesting program describes it as: "{r["summary"]}".' if r.get("summary") else ""
        if k == "approve":
            what = (f"only the command with digest {r['digest']}" if r.get("digest")
                    else "commands of its plan (no command recorded yet)")
            return (f"APPROVE task {r['task']} of mission {r['mission']} in {ws}, once: {what}, for "
                    f"{', '.join(r['labels']) or '(no labels)'}.{said}")
        if k == "repo-read":
            return (f"GRANT mission {r['mission']} read access ({r['task']}, path digest {r.get('digest')}).{said}")
        if k == "resume":
            return f"RESUME mission {r['mission']} in {ws}: clears its stop; its drones may start again.{said}"
        if k == "deploy-over-stop":
            held = ", ".join(r.get("clears") or []) or "none recorded here"
            return f"DEPLOY OVER A STOP in {ws}: clears the stops of {held}; a new mission may replace them.{said}"
        if k == "limits-raise":
            p = r["params"]
            if "extend" in p:
                e = p["extend"]
                amount = " and ".join([f"{e['tokens']} tokens"] * (e["tokens"] is not None)
                                      + [f"${e['usd']}"] * (e["usd"] is not None))
                scope = f"mission {e['mission']} for {e['hours']:g} h" if e["mission"] else f"pool {e['pool']} today (UTC)"
                return f"EXTEND the daily limit by {amount} for {scope}.{said}"
            changes = ", ".join(f"{key} -> {'off/default' if v is None else v}" for key, v in p["limits"].items())
            return f"RAISE limits: {changes}.{said}"
        if k == "claude-on":
            sess = r["params"].get("session")
            return f"SWITCH ON Claude mode for {'session ' + sess if sess else 'all conversations'}.{said}"
        if k == "internet-on":
            return f"SWITCH ON internet access (read-only web tools).{said}"
        return k

    def _public_request(self, r):
        out = {k: r.get(k) for k in ("id", "kind", "mission", "task", "workspace", "digest", "labels", "summary",
                                     "params", "status", "clears")}
        out.update(created=iso(r["created"]), expires=iso(r["expires"]), description=self.describe(r))
        if r.get("decidedAt"):
            out["decidedAt"] = iso(r["decidedAt"])
        return out

    def _public_grant(self, g):
        out = {k: g.get(k) for k in ("id", "kind", "request", "mission", "task", "workspace", "digest", "labels",
                                     "spent")}
        out["expires"] = iso(g["expires"])
        return out

    # -- operations
    def handle(self, msg, peer):
        op = msg.get("op")
        fn = {"request": self.op_request, "decide": self.op_decide, "consume": self.op_consume,
              "stop": self.op_stop, "status": self.op_status, "audit": self.op_audit, "verify": self.op_verify,
              "limits-lower": self.op_limits_lower, "feature-off": self.op_feature_off,
              "extend-revoke": self.op_extend_revoke, "ping": self.op_ping}.get(op)
        if fn is None:
            raise Refused("unknown op")
        with self.lock:
            self._prune(now())
            return fn(msg, peer)

    def op_ping(self, msg, peer):
        return {"ok": True, "level": self.config["level"], "peer": peer}

    def op_request(self, msg, peer):
        kind = msg.get("kind")
        if kind not in KINDS:
            raise Refused("kind must be one of: " + ", ".join(KINDS))
        r = {"kind": kind, "mission": _opt_id(msg.get("mission"), "mission"), "task": _opt_id(msg.get("task"), "task"),
             "workspace": _workspace(msg.get("workspace")), "digest": _digest(msg.get("digest")),
             "labels": _labels(msg.get("labels")), "params": {}, "summary": _text(msg.get("summary"), 500)}
        if kind in ("approve", "repo-read") and not (r["mission"] and r["task"]):
            raise Refused(f"{kind} needs mission and task")
        if kind == "approve" and not r["labels"]:
            raise Refused("approve needs the permission labels it is for")
        if kind == "repo-read" and not (r["task"].startswith("repo:") and r["digest"]):
            raise Refused("repo-read needs task repo:NAME and the path digest")
        if kind == "resume" and not r["mission"]:
            raise Refused("resume needs mission")
        if kind == "deploy-over-stop" and not r["workspace"]:
            raise Refused("deploy-over-stop needs workspace")
        if kind == "limits-raise":
            params = msg.get("params") or {}
            if not isinstance(params, dict) or len([k for k in ("limits", "extend") if k in params]) != 1:
                raise Refused("limits-raise needs params.limits or params.extend")
            r["params"] = {"limits": _limits(params["limits"])} if "limits" in params else {"extend": _extend(params["extend"])}
        if kind == "claude-on":
            sess = (msg.get("params") or {}).get("session") if isinstance(msg.get("params"), dict) else None
            if sess is not None and not (isinstance(sess, str) and _SESSION.match(sess)):
                raise Refused("session must be a session id")
            r["params"] = {"session": sess}
        t = now()
        key = json.dumps({k: r[k] for k in ("kind", "mission", "task", "workspace", "digest", "labels", "params")},
                         sort_keys=True)
        for old in self.s["requests"].values():
            if old["status"] == "pending" and old["key"] == key:
                return {"ok": True, "request": self._public_request(old), "existing": True}
        if sum(1 for x in self.s["requests"].values() if x["status"] == "pending") >= MAX_PENDING:
            raise Refused("too many pending requests; decide or let some expire")
        if kind == "deploy-over-stop":
            r["clears"] = sorted({s.get("mission") or s["id"] for s in self.s["stops"].values()
                                  if nested(s.get("workspace"), r["workspace"])})
        r.update(id=self._new_id("requests"), key=key, status="pending", created=t,
                 expires=t + _ttl(msg.get("ttl"), REQUEST_TTL), grantTtl=_ttl(msg.get("grantTtl"), GRANT_TTL),
                 requestedBy=peer)
        self.s["requests"][r["id"]] = r
        self._audit("request", {"request": r["id"], "kind": kind, "description": self.describe(r)}, peer)
        return {"ok": True, "request": self._public_request(r)}

    def _peer_may_decide(self, peer):
        cfg, why = load_config(self.config_path)
        if cfg is None:
            return f"the authority configuration is not valid ({why}); nothing can be decided"
        if peer["uid"] in cfg["agentUids"]:
            return "this user is an agent user: human decisions are refused from it, code or not"
        if cfg["humanUids"] and peer["uid"] not in cfg["humanUids"]:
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
            self._audit("decide-refused", {"request": rid, "why": who}, peer)
            raise Refused(who)
        t = now()
        if self.s["lockedUntil"] > t:
            self._audit("decide-locked", {"request": rid}, peer)
            raise Refused(f"too many wrong codes: locked until {iso(self.s['lockedUntil'])}")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{%d}" % DIGITS, code):
            return self._wrong_code(rid, peer, t, "not a code")
        try:
            key = read_seed(self.dir)
        except (OSError, ValueError):
            self._audit("decide-refused", {"request": rid, "why": "no seed enrolled"}, peer)
            raise Refused("no one-time code is enrolled: run enroll first")
        step = match_code(key, code, t)
        if step is None:
            return self._wrong_code(rid, peer, t, "wrong or expired code")
        if str(step) in self.s["usedSteps"]:
            self._audit("decide-replay", {"request": rid, "usedFor": self.s["usedSteps"][str(step)]}, peer)
            raise Refused("this code was already used; wait for the next one. If you did not use it, "
                          "someone else did: check `audit`")
        self.s["usedSteps"][str(step)] = rid
        self.s["failures"], self.s["lockouts"] = 0, 0
        r["status"] = "approved" if decision == "approve" else "denied"
        r["decidedAt"], r["decidedBy"] = t, peer
        out = {"ok": True, "decision": r["status"], "request": self._public_request(r)}
        if decision == "approve":
            out.update(self._apply(r, t))
        self._audit("decide", {"request": rid, "decision": r["status"], "description": self.describe(r),
                               **{k: out[k] for k in ("grant", "cleared") if k in out}}, peer)
        return out

    def _wrong_code(self, rid, peer, t, why):
        self.s["failures"] += 1
        locked = None
        if self.s["failures"] >= LOCK_AFTER:
            span = min(LOCK_BASE * 2 ** self.s["lockouts"], LOCK_MAX)
            self.s["lockedUntil"], locked = t + span, iso(t + span)
            self.s["lockouts"] += 1
            self.s["failures"] = 0
        self._audit("decide-wrong-code", {"request": rid, "why": why, "lockedUntil": locked}, peer)
        raise Refused(why + (f"; locked until {locked}" if locked else ""))

    def _apply(self, r, t):
        k = r["kind"]
        out = {}
        if k in CONSUMABLE or k == "repo-read":
            g = {"id": self._new_id("grants"), "kind": k, "request": r["id"], "mission": r.get("mission"),
                 "task": r.get("task"), "workspace": r.get("workspace"), "digest": r.get("digest"),
                 "labels": r.get("labels") or [], "spent": False, "expires": t + r["grantTtl"], "created": t}
            self.s["grants"][g["id"]] = g
            out["grant"] = g["id"]
        if k == "resume":
            gone = [sid for sid, s in self.s["stops"].items() if s.get("mission") == r["mission"]
                    or (not s.get("mission") and r.get("workspace") and s.get("workspace") == r["workspace"])]
            out["cleared"] = self._clear(gone)
        elif k == "deploy-over-stop":
            gone = [sid for sid, s in self.s["stops"].items() if nested(s.get("workspace"), r["workspace"])
                    or (s.get("mission") and s.get("mission") in (r.get("clears") or []))]
            out["cleared"] = self._clear(gone)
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
        digest, labels, ws = _digest(msg.get("digest")), _labels(msg.get("labels")), _workspace(msg.get("workspace"))
        t = now()
        for g in sorted(self.s["grants"].values(), key=lambda x: x["created"]):
            if g["kind"] != kind or g["spent"] or g["expires"] <= t:
                continue
            if kind == "approve":
                if g["mission"] != mission or g["task"] != task or not labels or not set(labels) <= set(g["labels"]):
                    continue
                if g["digest"] and g["digest"] != digest:
                    continue
            elif kind == "resume":
                if g["mission"] != mission:
                    continue
            elif g["workspace"] != ws:
                continue
            g.update(spent=True, spentAt=t, spentBy=peer)
            self._audit("consume", {"grant": g["id"], "kind": kind, "mission": mission, "task": task,
                                    "digest": digest, "labels": labels}, peer)
            return {"ok": True, "grant": g["id"]}
        self._audit("consume-refused", {"kind": kind, "mission": mission, "task": task, "digest": digest,
                                        "labels": labels, "workspace": ws}, peer)
        return {"ok": False, "reason": "no matching unspent approval"}

    def op_stop(self, msg, peer):
        mission, ws = _opt_id(msg.get("mission"), "mission"), _workspace(msg.get("workspace"))
        if not mission and not ws:
            raise Refused("stop needs mission, workspace or both")
        reason = _text(msg.get("reason") or "stopped by operator", 200)
        t = now()
        sid = next((k for k, s in self.s["stops"].items() if s.get("mission") == mission and s.get("workspace") == ws),
                   None) or self._new_id("stops")
        self.s["stops"][sid] = {"id": sid, "mission": mission, "workspace": ws, "reason": reason, "at": t, "by": peer}
        self._audit("stop", {"stop": sid, "mission": mission, "workspace": ws, "reason": reason}, peer)
        return {"ok": True, "stop": sid}

    def op_limits_lower(self, msg, peer):
        new = _limits(msg.get("limits"))
        cur = self.s["ceiling"]
        for key, v in new.items():
            if not stricter_or_equal(key, v, cur.get(key, LIMIT_KEYS[key][1])):
                raise Refused(f"{key}: {v} is not lower than what a human allowed; raising needs a code")
        cur.update(new)
        self._audit("limits-lower", {"limits": new}, peer)
        return {"ok": True, "ceiling": dict(cur)}

    def op_feature_off(self, msg, peer):
        f = msg.get("feature")
        if f not in ("claude", "internet"):
            raise Refused("feature is claude or internet")
        self.s["features"][f] = {"on": False, **({"session": None} if f == "claude" else {})}
        self._audit("feature-off", {"feature": f}, peer)
        return {"ok": True, "features": dict(self.s["features"])}

    def op_extend_revoke(self, msg, peer):
        e = self.s["extends"].get(msg.get("id")) if isinstance(msg.get("id"), str) else None
        if e is None:
            raise Refused("no such allowance")
        e["revoked"], e["until"] = True, min(e["until"], now())
        self._audit("extend-revoke", {"extend": e["id"]}, peer)
        return {"ok": True, "extend": self._public_extend(e)}

    def op_status(self, msg, peer):
        t = now()
        ceiling = {k: self.s["ceiling"].get(k, LIMIT_KEYS[k][1]) for k in LIMIT_KEYS}
        return {"ok": True, "level": self.config["level"], "daemonUid": os.geteuid(), "peer": peer,
                "pending": [self._public_request(r) for r in self.s["requests"].values() if r["status"] == "pending"],
                "grants": [self._public_grant(g) for g in self.s["grants"].values()
                           if not g["spent"] and g["expires"] > t],
                "approvedTasks": sorted({(g["mission"], g["task"]) for g in self.s["grants"].values()
                                         if g["kind"] == "approve" and g["expires"] > t}),
                "stops": [{**{k: s.get(k) for k in ("id", "mission", "workspace", "reason")}, "at": iso(s["at"])}
                          for s in self.s["stops"].values()],
                "ceiling": ceiling, "features": self.s["features"],
                "extends": [self._public_extend(e) for e in self.s["extends"].values() if e["until"] > t],
                "lockedUntil": iso(self.s["lockedUntil"]) if self.s["lockedUntil"] > t else None,
                "auditBroken": self.s.get("auditBroken"), "seedEnrolled": os.path.exists(_seed_path(self.dir))}

    def op_audit(self, msg, peer):
        n = msg.get("last", 50)
        if type(n) is not int or not 1 <= n <= 1000:
            raise Refused("last is 1 to 1000")
        try:
            with open(self.audit_path, "rb") as f:
                lines = f.read().decode("ascii", "replace").splitlines()[-n:]
        except FileNotFoundError:
            lines = []
        return {"ok": True, "lines": [json.loads(x) for x in lines if x.startswith("{")]}

    def op_verify(self, msg, peer):
        ok, why = verify_chain(self.audit_path, self.s)
        return {"ok": True, "valid": ok, "why": why, "entries": self.s.get("auditSeq"), "head": self.s.get("auditHead")}


def _next_utc_day(t):
    d = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return (d + datetime.timedelta(days=1)).timestamp()


def verify_chain(path, state=None):
    """(valid, why). Each line must name the sha256 of the line before it,
    sequence numbers must run 1, 2, 3..., and the state's recorded head must
    be one of the lines (so a cut-off tail is found)."""
    prev, seq, heads = "0" * 64, 0, {}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        data = b""
    for n, raw in enumerate(data.split(b"\n"), 1):
        if not raw:
            continue
        try:
            row = json.loads(raw.decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            return False, f"line {n} is not a JSON record"
        if not isinstance(row, dict) or row.get("prev") != prev or row.get("seq") != seq + 1:
            return False, f"line {n} does not follow line {n - 1} (edited, removed or reordered)"
        prev, seq = hashlib.sha256(raw).hexdigest(), seq + 1
        heads[seq] = prev
    if state is not None and state.get("auditSeq"):
        if heads.get(state["auditSeq"]) != state.get("auditHead"):
            return False, "the log does not contain the last entry the daemon recorded (cut off or replaced)"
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


def _serve_one(auth, conn, slots):
    try:
        conn.settimeout(IO_TIMEOUT)
        peer = _peercred(conn)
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
        slots.release()


def serve(config, config_path=CONFIG_PATH):
    if pwd.getpwuid(os.geteuid()).pw_name != config["daemonUser"]:
        raise SystemExit(f"run the daemon as {config['daemonUser']}")
    auth = Authority(config, config_path)
    path = config["socket"]
    d = os.path.dirname(path)
    st = os.lstat(d)
    if st.st_uid != os.geteuid() or st.st_mode & 0o022:
        raise SystemExit(f"{d} must belong to {config['daemonUser']} and be writable only by it")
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
    srv.listen(64)
    slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
    stopping = threading.Event()

    def _term(_signum, _frame):
        stopping.set()
        srv.close()

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    print(f"collective authority: level {config['level']}, socket {path}", file=sys.stderr, flush=True)
    while not stopping.is_set():
        try:
            conn, _ = srv.accept()
        except OSError:
            if stopping.is_set():
                break
            continue
        if not slots.acquire(blocking=False):
            try:
                conn.sendall(b'{"ok": false, "reason": "busy"}\n')
            except OSError:
                pass
            conn.close()
            continue
        threading.Thread(target=_serve_one, args=(auth, conn, slots), daemon=True).start()
    try:
        os.unlink(path)
    except OSError:
        pass
    return 0


# --------------------------------------------------------------------------
# The trusted client: root-owned like the daemon, so an agent cannot alter
# what it shows. Same checks as brain.py's client.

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


def _client_main(args):
    cfg, why = load_config(CONFIG_PATH)
    if cfg is None:
        print(f"authorization not enforced: {why}" if why == "absent" else f"configuration invalid: {why}",
              file=sys.stderr)
        return 3
    try:
        if args.cmd == "decide":
            st = call(cfg, {"op": "status"})
            r = next((x for x in st.get("pending", []) if x["id"] == args.request), None)
            if r is None:
                print(f"no pending request {args.request}", file=sys.stderr)
                return 2
            print(r["description"])
            code = getpass.getpass("One-time code (or empty to cancel): ").strip()
            if not code:
                return 3
            out = call(cfg, {"op": "decide", "request": args.request, "code": code,
                             "decision": "deny" if args.deny else "approve"})
        elif args.cmd == "audit":
            out = call(cfg, {"op": "audit", "last": args.last})
        else:
            out = call(cfg, {"op": "status"})
            if args.cmd == "pending":
                out = {"ok": out["ok"], "pending": out.get("pending", [])}
    except Unreachable as e:
        print(str(e), file=sys.stderr)
        return 3
    print(json.dumps(out, indent=2, sort_keys=True))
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
    sub.add_parser("status", help="ask the daemon (trusted client)")
    sub.add_parser("pending", help="pending requests (trusted client)")
    a = sub.add_parser("audit", help="last audit entries (trusted client)")
    a.add_argument("--last", type=int, default=50)
    d = sub.add_parser("decide", help="approve or deny one request with a code (trusted client)")
    d.add_argument("request")
    d.add_argument("--deny", action="store_true")
    args = p.parse_args(argv)
    if args.cmd in ("status", "pending", "audit", "decide"):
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
    ok, why = verify_chain(os.path.join(cfg["stateDir"], "audit.log"), st)
    print("audit chain valid" if ok else f"audit chain BROKEN: {why}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
