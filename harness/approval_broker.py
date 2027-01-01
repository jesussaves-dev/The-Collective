#!/usr/bin/env python3
"""A-3 approval broker: issue single-use human-approval tickets for the
privileged gates (swarm approve, resume, recover --run, Claude mode on).

Why a separate process: the OMP main agent holds an unsandboxed shell as
the operator's user, so any in-process or same-user check (isatty(), a
typed task id, a yes/no prompt) can be satisfied by the agent itself with
a pty or by editing the swarm store. This broker is meant to run
PRIVILEGED -- as root through a sudoers-scoped entry point, for example:

    operator  ALL=(root) NOPASSWD: /usr/local/lib/collective/harness/approval_broker.py

with its HMAC key (BORG_APPROVAL_KEY) and its append-only ticket ledger
root-owned and not writable by the operator's uid. It shows the exact
action on /dev/tty, requires the approver to type back a one-time code,
and requires the approver's passphrase (verified against /etc/shadow when
running as root). Secret knowledge plus a root-held key/ledger are the
things a same-uid shell cannot forge. brain.py verifies the ticket
against the ledger (nonce + sha256 of the whole ticket), the binding
(action/swarm/task/digest), a 120 s expiry, and a spent-nonce ledger.

Protocol: one JSON line on stdin --
  {"action": "approve"|"resume"|"recover-run"|"claude-on",
   "swarm": "<id>", "task": "<id>"|null, "digest": "<bound digest>",
   "ledger": "<path the broker appends to>"}
On success the ticket JSON is printed on stdout (last line) and 0 is
returned; refusals print a reason on stderr and return 3.

Test mode (never production): BORG_APPROVAL_TEST_STDIN=1 reads the typed
code and passphrase from stdin lines instead of /dev/tty, accepts
BORG_APPROVAL_PASSPHRASE_HASH instead of /etc/shadow, tolerates a
group-readable key, and honors BORG_APPROVAL_FIXED_NONCE. brain.py labels
nothing here; tests that use this mode are simulated qualification, not a
live privileged deployment. See docs/ascension/A3-AUTHORIZATION.md.
"""

import ctypes
import ctypes.util
import hashlib
import hmac
import json
import os
import secrets
import stat
import sys
import termios
import time
from datetime import datetime, timezone
from pathlib import Path

def _libcrypt(password, salt):
    """crypt(3) via libcrypt: the stdlib crypt module was removed in
    Python 3.13, and /etc/shadow hashes are crypt(3) hashes."""
    libname = ctypes.util.find_library("crypt") or "libcrypt.so.1"
    try:
        lib = ctypes.CDLL(libname)
    except OSError as exc:
        raise BrokerRefused(f"libcrypt is unavailable ({exc}); cannot verify passphrases") from exc
    lib.crypt.restype = ctypes.c_char_p
    lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    out = lib.crypt(password.encode("utf-8", "surrogatepass"), salt.encode("utf-8", "replace"))
    if not out:
        raise BrokerRefused("libcrypt refused the password hash")
    return out.decode("utf-8", "replace")


ACTIONS = ("approve", "resume", "recover-run", "claude-on")
TICKET_TTL_SECONDS = 120


class BrokerRefused(Exception):
    pass


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


TEST_ENV_VARS = ("BORG_APPROVAL_TEST_STDIN", "BORG_APPROVAL_PASSPHRASE_HASH", "BORG_APPROVAL_FIXED_NONCE")


def _test_mode():
    return bool(os.environ.get("BORG_APPROVAL_TEST_STDIN"))


def _refuse_test_hooks_at_root():
    """Test hooks (stdin prompts, env passphrase hash, fixed nonce) must
    never be honored by a privileged broker: under sudo an inherited or
    env_keep-propagated variable would otherwise bypass /dev/tty and
    /etc/shadow."""
    if os.geteuid() == 0 and any(os.environ.get(k) for k in TEST_ENV_VARS):
        raise BrokerRefused("test-mode approval env vars are refused when running as root")


def load_key(path):
    """The broker HMAC key. Outside test mode it must be a regular file
    owned by the broker's user, mode 0600, no symlinks: the operator's
    own shell must not be able to read or replace it to sign tickets."""
    p = Path(path)
    try:
        st = p.lstat()
    except OSError as exc:
        raise BrokerRefused(f"approval key {path} cannot be read: {exc}") from exc
    if not _test_mode():
        if not stat.S_ISREG(st.st_mode):
            raise BrokerRefused(f"approval key {path} is not a regular file")
        if st.st_uid != os.geteuid() or (st.st_mode & 0o077):
            raise BrokerRefused(f"approval key {path} must be owned by the broker's user with mode 0600 "
                                f"(uid {st.st_uid}, mode {oct(stat.S_IMODE(st.st_mode))})")
    key = p.read_bytes().strip()
    if len(key) < 16:
        raise BrokerRefused("approval key is too short (need at least 16 bytes)")
    return key


def _shadow_hash(user):
    try:
        for line in Path("/etc/shadow").read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split(":")
            if parts and parts[0] == user and len(parts) > 1:
                return parts[1]
    except OSError as exc:
        raise BrokerRefused(f"cannot read /etc/shadow: {exc}") from exc
    raise BrokerRefused(f"approver {user!r} has no shadow entry")


def verify_passphrase(passphrase, user):
    """Test mode: BORG_APPROVAL_PASSPHRASE_HASH. Production: the approver's
    /etc/shadow entry, which only root can check."""
    if not passphrase:
        return False
    _refuse_test_hooks_at_root()
    test_hash = os.environ.get("BORG_APPROVAL_PASSPHRASE_HASH") if _test_mode() else None
    if test_hash:
        return hmac.compare_digest(_libcrypt(passphrase, test_hash), test_hash)
    if os.geteuid() != 0:
        raise BrokerRefused("the broker must run as root to verify a passphrase (or set "
                            "BORG_APPROVAL_PASSPHRASE_HASH in test mode)")
    hashed = _shadow_hash(user)
    if hashed in ("", "!", "*", "x") or hashed.startswith("!"):
        raise BrokerRefused(f"approver {user!r} has no usable password")
    return hmac.compare_digest(_libcrypt(passphrase, hashed), hashed)


def make_ticket(payload, key, nonce=None, now=None):
    ticket = {"v": 1, "action": payload["action"], "swarm": payload.get("swarm") or "",
              "task": payload.get("task") or None, "digest": payload.get("digest") or "",
              "nonce": nonce or secrets.token_hex(8),
              "exp": int(now if now is not None else time.time()) + TICKET_TTL_SECONDS}
    ticket["sig"] = hmac.new(key, _canonical(ticket), hashlib.sha256).hexdigest()
    return ticket


def append_ledger(ledger_path, ticket):
    entry = {"nonce": ticket["nonce"], "ticketSha256": hashlib.sha256(_canonical(ticket)).hexdigest(),
             "action": ticket["action"], "swarm": ticket["swarm"], "task": ticket["task"],
             "digest": ticket["digest"], "exp": ticket["exp"],
             "issuedAt": datetime.now(timezone.utc).isoformat()}
    path = Path(ledger_path)
    if _test_mode():
        path.parent.mkdir(parents=True, exist_ok=True)
    else:
        try:
            pst = path.parent.lstat()
        except OSError as exc:
            raise BrokerRefused(f"approval ledger directory {path.parent} is unavailable: {exc}") from exc
        if pst.st_uid != os.geteuid() or (pst.st_mode & 0o022):
            raise BrokerRefused(f"approval ledger directory {path.parent} must be owned by the broker's "
                                "user and not group/world-writable")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o644)
    try:
        if not _test_mode():
            fst = os.fstat(fd)
            if fst.st_uid != os.geteuid() or (fst.st_mode & 0o022):
                raise BrokerRefused(f"approval ledger {path} must be owned by the broker's user and not "
                                    "group/world-writable")
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fd = -1
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    finally:
        if fd >= 0:
            os.close(fd)
    return entry


def _read_line_tty(prompt, secret=False):
    tty = open("/dev/tty", "r+b", buffering=0)
    try:
        tty.write((prompt + " ").encode("utf-8", "replace"))
        if secret:
            fd = tty.fileno()
            old = termios.tcgetattr(fd)
            try:
                new = termios.tcgetattr(fd)
                new[3] &= ~termios.ECHO
                termios.tcsetattr(fd, termios.TCSADRAIN, new)
                line = tty.readline()
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
                tty.write(b"\n")
        else:
            line = tty.readline()
        return line.decode("utf-8", "replace").strip()
    finally:
        tty.close()


def _describe(payload):
    action, swarm, task, digest = (payload.get("action"), payload.get("swarm") or "",
                                   payload.get("task") or "", payload.get("digest") or "")
    what = {"approve": f"APPROVE task {task} in mission {swarm}",
            "resume": f"RESUME mission {swarm} ({digest})",
            "recover-run": f"RUN recovered mission {swarm}",
            "claude-on": f"turn Claude mode ON for {task or 'all conversations'}"}.get(action, action)
    return f"{what}\nbound digest: {digest}\nThis ticket is single-use and expires in {TICKET_TTL_SECONDS} seconds."


def main(stdin=None, stdout=None):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    test_stdin = _test_mode()
    try:
        _refuse_test_hooks_at_root()
        first = stdin.readline()
        if not first.strip():
            raise BrokerRefused("no request on stdin")
        try:
            payload = json.loads(first)
        except ValueError as exc:
            raise BrokerRefused(f"request is not JSON: {exc}") from exc
        if payload.get("action") not in ACTIONS:
            raise BrokerRefused(f"unknown action {payload.get('action')!r} (want one of {', '.join(ACTIONS)})")
        # The ledger path comes only from the broker's own environment
        # (root-owned configuration under sudo): a caller-supplied path
        # would let the unprivileged requester redirect root appends.
        ledger = os.environ.get("BORG_APPROVAL_LEDGER")
        if not ledger:
            raise BrokerRefused("no ledger path (BORG_APPROVAL_LEDGER is not set for the broker)")
        key_path = os.environ.get("BORG_APPROVAL_KEY")
        if not key_path:
            raise BrokerRefused("BORG_APPROVAL_KEY is not set")
        key = load_key(key_path)
        user = os.environ.get("SUDO_USER") or os.environ.get("BORG_APPROVER_USER") or "root"
        nonce = os.environ.get("BORG_APPROVAL_FIXED_NONCE") if test_stdin else None
        ticket = make_ticket(payload, key, nonce=nonce)
        code = ticket["nonce"][:6]
        shown = ("APPROVAL BROKER\n" + _describe(payload) +
                 f"\nType the code {code} and the approver passphrase to issue the ticket.")
        if test_stdin:
            print(shown, file=sys.stderr)
            typed_code = stdin.readline().strip()
            passphrase = stdin.readline().rstrip("\n")
        else:
            print(shown, file=open("/dev/tty", "w", encoding="utf-8"))
            typed_code = _read_line_tty("code:")
            passphrase = _read_line_tty("passphrase:", secret=True)
        if not hmac.compare_digest(typed_code, code):
            raise BrokerRefused("the code typed does not match; nothing was approved")
        if not verify_passphrase(passphrase, user):
            raise BrokerRefused("passphrase refused; nothing was approved")
        append_ledger(ledger, ticket)
        print(json.dumps(ticket, sort_keys=True), file=stdout)
        return 0
    except BrokerRefused as exc:
        print(f"approval broker refused: {exc}", file=sys.stderr)
        return 3
    except (OSError, termios.error) as exc:
        print(f"approval broker refused: no usable terminal ({exc}); run it in the operator's real terminal",
              file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
