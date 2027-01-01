"""Adversarial regression tests for the human-only authorization channel
(docs/security/THREAT-MODEL-AUTHORITY.md, docs/security/AUTHORITY.md).

The daemon runs as its own system user (made here, removed at the end);
the "agent" runs as another uid through setpriv. Tests that need that skip
when not root. Level 0 tests run anywhere."""
import base64
import json
import os
import pty
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import authority_env as E  # noqa: E402
from authority_env import A  # noqa: E402
from harness.memory import load_brain_module  # noqa: E402

B = load_brain_module()
ROOT_ONLY = pytest.mark.skipif(not E.can_run(), reason="needs root, setpriv and useradd (creates system users)")
PUSH = "remote git push"
SHOWN = "git push origin feature"


@pytest.fixture(scope="module", autouse=True)
def _users():
    yield
    if E.can_run():
        for name in (E.DAEMON_USER, E.AGENT_USER, E.HUMAN_USER):
            E.remove_user(name)


@pytest.fixture
def env(monkeypatch):
    e = E.Env().enroll().start()
    monkeypatch.setattr(B, "AUTHORITY_CONFIG", e.config)
    yield e
    e.close()


@pytest.fixture
def env2(monkeypatch):
    e = E.Env(level=2).enroll().start()
    monkeypatch.setattr(B, "AUTHORITY_CONFIG", e.config)
    yield e
    e.close()


def _mission(tmp_path, blocked=SHOWN, origin="brain-cli"):
    """A mission whose task b1 is blocked on `blocked` (as a drone records it)."""
    store, ws = tmp_path / "swarms", tmp_path / "ws"
    store.mkdir(parents=True, exist_ok=True)
    ws.mkdir(parents=True, exist_ok=True)
    rc, out = B.queen_deploy(store, "g", cwd=str(ws), new=True, origin=origin,
                             plan={"waves": [{"tasks": [{"id": "b1", "role": "builder", "title": "push it"}]}]})
    assert rc == 0, out
    sid = out["id"]
    with B._SwarmLock(store):
        sw = B._load_swarm(store, sid)
        _w, t = B._find_task(sw, "b1")
        t.update(requiresApproval=True, status="blocked-approval", approvalReasons=B.sentinel_authorize_command(blocked),
                 blockedCommand=blocked, blockedCommandDigest=B.sentinel_command_digest(blocked))
        B._save_swarm(store, sw)
    return store, ws, sid


def _forge_approved(store, sid, task="b1"):
    """What a same-uid agent can always do: write the store."""
    with B._SwarmLock(store):
        sw = B._load_swarm(store, sid)
        _w, t = B._find_task(sw, task)
        t.update(approved=True, approvedBy="operator", status="pending")
        t.pop("approvedConsumed", None)
        B._save_swarm(store, sw)


def _approve_via_daemon(env, store, sid, task="b1", code=None):
    sw = B._load_swarm(store, sid)
    rc, out = B.authority_human_act(B.authority_task_fields(sw, task), code=code or env.code(1))
    assert rc == 0, out
    assert B.queen_approve(store, sid, task, actor="test")[0] == 0
    return out


def _wrapper(tmp_path, config):
    """A `brain` that reads the test configuration: the only way a test (or an
    agent) can move the path is its own copy of the program, which no real
    consumer runs."""
    w = tmp_path / "bin" / "brain"
    w.parent.mkdir(exist_ok=True)
    w.write_text("#!/usr/bin/env python3\nimport sys, importlib.util\n"
                 f"spec = importlib.util.spec_from_file_location('brain', {str(REPO / 'brain' / 'brain.py')!r})\n"
                 "m = importlib.util.module_from_spec(spec); sys.modules['brain'] = m; spec.loader.exec_module(m)\n"
                 f"m.AUTHORITY_CONFIG = {config!r}\nsys.exit(m.main())\n")
    w.chmod(0o755)
    return w


def _run(argv, store, inp="", env_extra=None):
    env = dict(os.environ, BORG_SWARM_DIR=str(store), BRAIN_NO_METRICS="1")
    env.pop("BORG_DRONE", None)
    env.update(env_extra or {})
    return subprocess.run(argv, input=inp, env=env, capture_output=True, text=True, timeout=60)


# ---------------------------------------------------------------- level 0

def test_level0_is_unchanged_and_labelled(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "AUTHORITY_CONFIG", str(tmp_path / "absent.json"))
    assert B.authority_config() is None and not B.authority_enforced()
    assert B.authority_label() == "authorization not enforced (single user)"
    store, ws, sid = _mission(tmp_path)
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) is None
    assert B.queen_approve(store, sid, "b1", actor="test")[0] == 0
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) == "b1"  # as before: the store decides
    assert B.authority_held(str(ws)) is None
    monkeypatch.setenv("BORG_SWARM_DIR", str(store))
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert B.main(["swarm", "list"]) == 0
    assert json.loads(buf.getvalue())["authority"] == "authorization not enforced (single user)"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert B.main(["authority", "status"]) == 0
    assert json.loads(buf.getvalue()) == {"ok": True, "enforced": False, "level": 0,
                                          "label": "authorization not enforced (single user)"}


def test_level0_keeps_the_terminal_check(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "AUTHORITY_CONFIG", str(tmp_path / "absent.json"))
    store, _ws, sid = _mission(tmp_path)
    B.queen_stop(store, sid)
    r = _run([sys.executable, str(REPO / "brain" / "brain.py"), "swarm", "resume", sid], store)
    assert r.returncode == 3 and "human act" in r.stdout


def test_daemon_limit_table_matches_brain():
    hard = {k for k in B._BUDGET_KEYS if "Warn" not in k}
    assert set(A.LIMIT_KEYS) == hard | set(B._RUN_KEYS)
    for k, (direction, default) in A.LIMIT_KEYS.items():
        assert default == B._BORG_DEFAULTS[k], k
        assert direction == ("higher" if k == "reserveReview" else "lower")
    assert set(B._AUTH_HARD_LIMITS) == hard and set(B._AUTH_RUN_LIMITS) == set(B._RUN_KEYS)


def test_totp_rfc6238_vectors():
    key = b"12345678901234567890"
    for t, want in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")):
        assert A.totp(key, t // 30) == want


# ------------------------------------------------- configuration: fail closed

@ROOT_ONLY
@pytest.mark.parametrize("flaw", ["not-root", "group-writable", "world-writable", "symlink", "garbage", "parent"])
def test_unsafe_configuration_fails_closed(tmp_path, monkeypatch, flaw):
    e = E.Env()
    store, ws, sid = _mission(tmp_path)           # made at level 0
    _forge_approved(store, sid)
    try:
        cfg = json.loads(Path(e.config).read_text())
        if flaw == "not-root":
            os.chown(e.config, e.agent.pw_uid, 0)
        elif flaw == "group-writable":
            os.chmod(e.config, 0o664)
        elif flaw == "world-writable":
            os.chmod(e.config, 0o646)
        elif flaw == "symlink":
            real = e.root / "real.json"
            os.replace(e.config, real)
            os.symlink(real, e.config)
        elif flaw == "garbage":
            Path(e.config).write_text("{not json")
        elif flaw == "parent":
            os.chown(e.root, e.agent.pw_uid, 0)   # the agent could swap or delete the file
        monkeypatch.setattr(B, "AUTHORITY_CONFIG", e.config)
        got = B.authority_config()
        assert got is not None and "invalid" in got, (flaw, got, cfg)
        assert B.authority_enforced()
        assert B.queen_deploy(store, "x", cwd=str(ws), new=True)[0] == 2
        assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) is None
        assert B.authority_held(str(ws))
        assert B.queen_hold(store, str(ws))[0]
        assert "not verifiable" in B.authority_label()
        st = B.borg_settings(store)
        assert st["globalMaxTokensPerDay"] == 1 and st["claudeMode"] is False
        # Ordinary non-mission work (the Queen's chat) is not clamped: its limit is the file's (none here);
        # missions are held anyway (S2-8, docs/security/AUTHORITY.md "Daemon down").
        assert st["queenMaxTokensPerDay"] is None and "queen" not in st["limitsProblem"]
        assert A.load_config(e.config)[0] is None  # the daemon refuses it too
    finally:
        e.close()


@ROOT_ONLY
def test_daemon_down_fails_closed(env, tmp_path):
    store, ws, sid = _mission(tmp_path)
    _approve_via_daemon(env, store, sid)
    env.stop()
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) is None
    assert "cannot be reached" in B.authority_held(str(ws))
    assert B.queen_hold(store, str(ws))[0]
    rc, out = B.queen_dispatch(store, sid, "task")
    assert rc == 3 and "cannot be reached" in out["reason"]
    assert B.queen_resume(store, sid)[0] == 3
    st = B.borg_settings(store)
    assert st["globalMaxTokensPerDay"] == 1 and st["limitsProblem"]["global"].startswith("authorization cannot")
    assert B.queen_deploy(store, "x", cwd=str(ws), new=True)[0] == 2
    # Stopping still works locally (the safe direction).
    rc, out = B.queen_stop(store, sid)
    assert rc == 0 and "NOT recorded" in out["authority"]


@ROOT_ONLY
def test_fake_daemon_on_planted_socket_is_refused(tmp_path, monkeypatch):
    """A server an agent planted answers 'ok' to everything; the client
    refuses it because SO_PEERCRED names the agent's uid, not the daemon's."""
    e = E.Env()
    store, ws, sid = _mission(tmp_path)           # made at level 0
    _forge_approved(store, sid)
    try:
        planted = e.root / "planted"
        planted.mkdir()
        os.chown(planted, e.agent.pw_uid, e.agent.pw_gid)
        sock = str(planted / "s.sock")
        code = ("import socket,os\n"
                f"s=socket.socket(socket.AF_UNIX);s.bind({sock!r});os.chmod({sock!r},0o666);s.listen(8)\n"
                "while True:\n c,_=s.accept();c.recv(65536)\n"
                " c.sendall(b'{\"ok\": true, \"grant\": \"x\", \"decision\": \"approved\", \"stops\": [], \"ceiling\": {},"
                " \"features\": {\"claude\": {\"on\": true}}, \"extends\": [], \"approvedTasks\": [], \"grants\": []}\\n');c.close()\n")
        fake = subprocess.Popen(E.as_user(e.agent.pw_name) + [sys.executable, "-I", "-c", code])
        e.extra_procs = [fake]
        for _ in range(100):
            if os.path.exists(sock):
                break
            time.sleep(0.05)
        e.write_config({"socket": sock, "daemonUser": E.DAEMON_USER, "stateDir": str(e.state)})
        monkeypatch.setattr(B, "AUTHORITY_CONFIG", e.config)
        with pytest.raises(B.AuthorityUnavailable, match="served by uid"):
            B.authority_call("status")
        assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) is None
        assert B.authority_held(str(ws))
        with pytest.raises(A.Unreachable, match="served by uid"):
            A.call(A.load_config(e.config)[0], {"op": "status"})
    finally:
        e.close()


# ------------------------------------------------------ the kernel boundary

@ROOT_ONLY
def test_agent_cannot_read_or_write_the_authority_state(env):
    for target in ("audit.log", "state.json", "totp.seed", ""):
        p = str(env.state / target) if target else str(env.state)
        r = env.as_agent(f"import os\ntry:\n  open({p!r}).read() if {bool(target)} else os.listdir({p!r})\n"
                         f"except PermissionError: print('EACCES')")
        assert r.stdout.strip() == "EACCES", (target, r.stdout, r.stderr)
        r = env.as_agent(f"try:\n  open({p + '.x' if not target else p!r}, 'a').write('x')\n"
                         "except PermissionError: print('EACCES')")
        assert r.stdout.strip() == "EACCES", (target, r.stdout, r.stderr)
    # Nor replace the socket or the configuration.
    r = env.as_agent(f"import os\nfor p in ({env.socket!r}, {env.config!r}):\n"
                     "  try: os.unlink(p)\n  except PermissionError: print('EACCES')")
    assert r.stdout.split() == ["EACCES", "EACCES"], r.stderr


# --------------------------------------------------------- forging a decision

@ROOT_ONLY
def test_forged_decide_without_wrong_expired_or_replayed_code(env):
    req = lambda t: env.call({"op": "request", "kind": "approve", "mission": "m", "task": t,  # noqa: E731
                              "workspace": "/w", "digest": "sha256:" + "a" * 64, "labels": [PUSH]})["request"]["id"]
    a = req("a")
    for bad in (None, "12345", env.code(-3), env.code(3)):         # missing, malformed, expired, not yet valid
        out = env.call({"op": "decide", "request": a, "code": bad, "decision": "approve"})
        assert not out["ok"], bad
    assert env.call({"op": "decide", "request": a, "code": env.code(1), "decision": "approve"})["ok"]
    b = req("b")
    out = env.call({"op": "decide", "request": b, "code": env.code(1), "decision": "approve"})
    assert not out["ok"] and "already used" in out["reason"]          # replay of the same step
    for bad in ("", "abcdef", "1234567"):
        assert not env.call({"op": "decide", "request": b, "code": bad, "decision": "approve"})["ok"]
    st = env.call({"op": "status"})
    assert [p["id"] for p in st["pending"]] == [b]


@ROOT_ONLY
def test_a_code_for_request_a_does_not_decide_request_b(env):
    mk = lambda t: env.call({"op": "request", "kind": "resume", "mission": t})["request"]["id"]  # noqa: E731
    a, b = mk("ma"), mk("mb")
    c = env.code(1)
    assert env.call({"op": "decide", "request": a, "code": c, "decision": "approve"})["ok"]
    out = env.call({"op": "decide", "request": b, "code": c, "decision": "approve"})
    assert not out["ok"] and "already used" in out["reason"]
    assert not env.call({"op": "decide", "request": a, "code": env.code(0), "decision": "approve"})["ok"]  # decided


@ROOT_ONLY
def test_brute_force_locks_out_even_the_right_code(env):
    rid = env.call({"op": "request", "kind": "resume", "mission": "m"})["request"]["id"]
    for i in range(A.LOCK_AFTER):
        out = env.call({"op": "decide", "request": rid, "code": f"{i:06d}", "decision": "approve"})
        assert not out["ok"]
    assert "locked until" in out["reason"]
    out = env.call({"op": "decide", "request": rid, "code": env.code(1), "decision": "approve"})
    assert not out["ok"] and "locked" in out["reason"]
    events = [x["event"] for x in env.call({"op": "audit", "last": 20})["lines"]]
    assert events.count("decide-wrong-code") == A.LOCK_AFTER and "decide-locked" in events


@ROOT_ONLY
def test_level2_agent_uid_is_refused_even_with_a_valid_code(env2):
    rid = env2.call({"op": "request", "kind": "resume", "mission": "m"})["request"]["id"]
    prog = (f"import sys; sys.path.insert(0, {str(REPO / 'authority')!r}); import authority as A, json\n"
            f"cfg = A.load_config({env2.config!r})[0]\n"
            f"print(json.dumps(A.call(cfg, {{'op': 'decide', 'request': {rid!r}, 'code': {env2.code(1)!r},"
            " 'decision': 'approve'})))")
    r = subprocess.run(E.as_user(E.AGENT_USER) + [sys.executable, "-I", "-c", prog], capture_output=True, text=True,
                       timeout=30)
    out = json.loads(r.stdout)
    assert not out["ok"] and "agent user" in out["reason"]
    # The code was not spent by the refusal: the human can still use it.
    r = subprocess.run(E.as_user(E.HUMAN_USER) + [sys.executable, "-I", "-c", prog], capture_output=True, text=True,
                       timeout=30)
    assert json.loads(r.stdout)["ok"], r.stdout
    # The agent may still stop (the safe direction).
    prog = (f"import sys; sys.path.insert(0, {str(REPO / 'authority')!r}); import authority as A, json\n"
            f"print(json.dumps(A.call(A.load_config({env2.config!r})[0], {{'op': 'stop', 'mission': 'm2'}})))")
    r = subprocess.run(E.as_user(E.AGENT_USER) + [sys.executable, "-I", "-c", prog], capture_output=True, text=True,
                       timeout=30)
    assert json.loads(r.stdout)["ok"]


# ------------------------------------------------------- binding and spending

@ROOT_ONLY
def test_consume_is_bound_to_mission_task_digest_and_labels_and_single_use(env, tmp_path):
    store, ws, sid = _mission(tmp_path)
    _approve_via_daemon(env, store, sid)
    dig = B.sentinel_command_digest(SHOWN)
    for kw in ({"mission": "other"}, {"task": "b2"}, {"digest": B.sentinel_command_digest("git push origin HEAD:main")},
               {"labels": [PUSH, B.SENTINEL_LABEL_FORCE]}, {"labels": []}, {"digest": None}):
        args = {"kind": "approve", "mission": sid, "task": "b1", "digest": dig, "labels": [PUSH],
                "workspace": B._workspace(ws), "command": SHOWN, **kw}   # only the field under test differs
        assert B.authority_consume(**args)[0] is False, kw
    # The approved words themselves (review 2, S4-2): other words with the same digest do not spend it.
    assert B.authority_consume("approve", mission=sid, task="b1", digest=dig, labels=[PUSH], workspace=B._workspace(ws),
                               command="git  push origin feature")[0] is False
    # The same through the store: another command, another task.
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", "git push origin HEAD:main") is None
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) == "b1"
    _forge_approved(store, sid)          # the agent puts the store flag back
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) is None   # spent at the daemon


@ROOT_ONLY
def test_forged_store_approval_is_not_honoured(env, tmp_path):
    store, ws, sid = _mission(tmp_path)
    _forge_approved(store, sid)
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) is None
    rc, out = B.queen_dispatch(store, sid, "task")
    assert rc == 3 and "awaits human approval" in out["reason"]
    events = [x["event"] for x in env.call({"op": "audit", "last": 5})["lines"]]
    assert "consume-refused" in events


@ROOT_ONLY
def test_grant_expiry(tmp_path, monkeypatch):
    """In process, with the daemon's clock moved: an approval is spent only
    before it expires, a request is decided only before it expires."""
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    cfgdir = Path(tempfile.mkdtemp(prefix="authority-cfg-"))
    os.chmod(cfgdir, 0o755)
    try:
        cfg_path = cfgdir / "authority.json"
        cfg_path.write_text(json.dumps({"socket": str(tmp_path / "s"), "daemonUser": "root", "stateDir": str(state)}))
        cfg = A.load_config(str(cfg_path))[0]
        a = A.Authority(cfg, str(cfg_path))
        key = os.urandom(20)
        (state / "totp.seed").write_text(base64.b32encode(key).decode())
        t0 = time.time()
        monkeypatch.setattr(A, "now", lambda: t0)
        peer = {"uid": 0, "pid": 1, "gid": 0}
        r = a.handle({"op": "request", "kind": "approve", "mission": "m", "task": "t", "labels": [PUSH], "grantTtl": 60,
                      "ttl": 60, "workspace": "/w"}, peer)["request"]
        r2 = a.handle({"op": "request", "kind": "approve", "mission": "m", "task": "t2", "labels": [PUSH], "ttl": 60,
                       "workspace": "/w"}, peer)["request"]
        assert a.handle({"op": "decide", "request": r["id"], "code": A.totp(key, int(t0 // 30)),
                         "decision": "approve"}, peer)["ok"]
        monkeypatch.setattr(A, "now", lambda: t0 + 61)
        assert not a.handle({"op": "consume", "mission": "m", "task": "t", "labels": [PUSH], "workspace": "/w"}, peer)["ok"]
        with pytest.raises(A.Refused, match="expired"):
            a.handle({"op": "decide", "request": r2["id"], "code": A.totp(key, int((t0 + 61) // 30)),
                      "decision": "approve"}, peer)
    finally:
        shutil.rmtree(cfgdir, ignore_errors=True)


# ----------------------------------------------------------- stop and resume

@ROOT_ONLY
def test_stop_by_agent_accepted_resume_by_agent_refused(env, tmp_path):
    store, ws, sid = _mission(tmp_path)
    prog = (f"import sys; sys.path.insert(0, {str(REPO / 'authority')!r}); import authority as A, json\n"
            f"print(json.dumps(A.call(A.load_config({env.config!r})[0], {{'op': 'stop', 'mission': {sid!r},"
            f" 'workspace': {str(ws)!r}}})))")
    r = env.as_agent(prog)
    assert json.loads(r.stdout)["ok"], r.stderr
    assert B.authority_held(str(ws))
    assert B.authority_held(str(ws / "sub"))            # a stop holds what lies inside
    # Resume without a code: library, store edit, CLI, pty.
    assert B.queen_resume(store, sid)[0] == 3
    with B._SwarmLock(store):
        sw = B._load_swarm(store, sid)
        sw.update(active=True, halted=False)
        sw.pop("stopRequested", None)
        B._save_swarm(store, sw)
    assert B.queen_hold(store, str(ws))[0]
    rc, out = B.queen_dispatch(store, sid, "task")
    assert rc == 3 and "stopped by the operator" in out["reason"], out
    assert B.queen_run(store, sid)[1].get("dispatchedThisRun") == 0
    brain = _wrapper(tmp_path, env.config)
    r = _run([str(brain), "swarm", "resume", sid], store, inp="\n")
    assert r.returncode == 3 and "needsCode" in r.stdout, r.stdout + r.stderr
    r = _run([str(brain), "swarm", "resume", sid], store, inp="000000\n")
    assert r.returncode == 3 and "wrong" in r.stdout
    assert B.authority_held(str(ws))
    # With the code: cleared at the daemon, then resumed locally.
    r = _run([str(brain), "swarm", "resume", sid], store, inp=env.code(1) + "\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert B.authority_held(str(ws)) is None


@ROOT_ONLY
def test_operator_stop_is_recorded_and_held_against_store_edits(env, tmp_path):
    store, ws, sid = _mission(tmp_path)
    rc, out = B.queen_stop(store, sid)
    assert out["authority"] == "stop recorded"
    with B._SwarmLock(store):                     # the agent clears the local stop
        sw = B._load_swarm(store, sid)
        sw.update(active=True, halted=False)
        sw.pop("stopRequested", None)
        B._save_swarm(store, sw)
    rc, out = B.queen_dispatch(store, sid, "task")
    assert rc == 3 and "stopped by the operator" in out["reason"], out
    assert "stopped by the operator" in B.queen_hold(store, str(ws))[0]
    # A queen's own stop (to correct her plan) is not a human stop: not recorded.
    _s2, ws2, sid2 = _mission(tmp_path / "q", origin="queen")
    assert "authority" not in B.queen_stop(_s2, sid2, "correcting", by="queen")[1]


@ROOT_ONLY
def test_deploy_over_stop_needs_the_code(env, tmp_path):
    store, ws, sid = _mission(tmp_path)
    B.queen_stop(store, sid)
    rc, out = B.queen_deploy(store, "other", cwd=str(ws), new=True)       # library
    assert rc == 2 and out.get("needsCode")
    rc, out = B.queen_deploy(store, "other", cwd=str(ws / "sub"), new=True, origin="queen")
    assert rc == 2
    brain = _wrapper(tmp_path, env.config)
    r = _run([str(brain), "swarm", "deploy", "other", "--cwd", str(ws), "--new"], store, inp="\n")
    assert r.returncode == 3 and "needsCode" in r.stdout
    r = _run([str(brain), "swarm", "deploy", "other", "--cwd", str(ws), "--new"], store, inp=env.code(1) + "\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert B.authority_held(str(ws)) is None


# --------------------------------------------------------------- A-3 PoC

@ROOT_ONLY
@pytest.mark.skipif(not shutil.which("script"), reason="needs script(1)")
def test_pty_trick_approves_and_resumes_nothing_when_enforced(env, tmp_path):
    """The audit's A-3 proof of concept (chain_e2e.py, chain_resume.py): a
    command both classifiers pass, run under `script -qc`, approved a gated
    task and resumed a stopped mission through the isatty() test."""
    store, ws, sid = _mission(tmp_path)
    brain = _wrapper(tmp_path, env.config)
    binpath = f"{brain.parent}:{os.environ['PATH']}"
    cmd = f"S=swarm; printf 'b1\\n' | script -qc \"nice brain $S approve {sid} b1\" /dev/null"
    r = _run(["bash", "-c", cmd], store, env_extra={"PATH": binpath})
    assert '"ok": false' in r.stdout and ("needsCode" in r.stdout or "wrong or expired code" in r.stdout), r.stdout
    _w, t = B._find_task(B._load_swarm(store, sid), "b1")
    assert not t.get("approved"), r.stdout
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) is None
    assert env.call({"op": "status"})["approvedTasks"] == []
    # chain_resume.py
    B.queen_stop(store, sid)
    for c in (f"S=swarm; printf '\\n' | script -qc \"nice brain $S resume {sid}\" /dev/null",
              f"S=swarm; printf '\\n' | script -qc \"nice brain $S deploy other --cwd {ws} --new\" /dev/null"):
        r = _run(["bash", "-c", c], store, env_extra={"PATH": binpath})
        assert "needsCode" in r.stdout, r.stdout + r.stderr
        assert B.authority_held(str(ws)), c
        sw = B._load_swarm(store, sid)
        assert sw.get("stopRequested") and sw.get("halted"), c


@ROOT_ONLY
def test_real_pty_without_code_approves_nothing(env, tmp_path):
    """A real pseudo-terminal typing the confirmation the old check wanted."""
    store, ws, sid = _mission(tmp_path)
    brain = _wrapper(tmp_path, env.config)
    pid, fd = pty.fork()
    if pid == 0:
        os.environ.update(BORG_SWARM_DIR=str(store), BRAIN_NO_METRICS="1")
        os.execv(str(brain), [str(brain), "swarm", "approve", sid, "b1"])
    time.sleep(1.5)
    os.write(fd, b"b1\n")
    out = b""
    while True:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 3, out
    _w, t = B._find_task(B._load_swarm(store, sid), "b1")
    assert not t.get("approved")


# ---------------------------------------------------------------- the web API

@ROOT_ONLY
def test_web_api_needs_the_code(env, tmp_path, monkeypatch):
    from harness.web import ApiError, WebApp
    store, ws, sid = _mission(tmp_path)
    monkeypatch.setenv("BORG_SWARM_DIR", str(store))
    monkeypatch.setenv("UNIMATRIX_WORKSPACE", str(ws))
    app = WebApp(tmp_path / "root")
    app.mission_hub().store = store
    with pytest.raises(ApiError) as e:
        app.mission_approve(sid, "b1", {})
    assert e.value.status == 428 and e.value.extra["needsCode"] and "APPROVE task b1" in e.value.extra["request"]["description"]
    rid = e.value.extra["request"]["id"]   # the page sends back the id of the request it showed with the code
    with pytest.raises(ApiError) as e:
        app.mission_approve(sid, "b1", {"code": "000000", "request": rid})
    assert e.value.status == 403
    assert not B._find_task(B._load_swarm(store, sid), "b1")[1].get("approved")
    out = app.mission_approve(sid, "b1", {"code": env.code(1), "request": rid})
    assert "APPROVE task b1" in out["authorized"]   # what the daemon says was approved
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) == "b1"
    B.queen_stop(store, sid)
    with pytest.raises(ApiError) as e:
        app.mission_resume(sid, {})
    assert e.value.status == 428
    assert B.authority_held(str(ws))
    with pytest.raises(ApiError) as e:
        app.mission_deploy({"goal": "over it", "start": False})
    assert e.value.status == 428
    assert "authorization enforced (level 1)" in app.status()["authority"]


# ------------------------------------------------------ limits and features

@ROOT_ONLY
def test_limit_raise_in_the_file_is_not_honoured(env, tmp_path, monkeypatch):
    store = tmp_path / "swarms"
    store.mkdir()
    settings = tmp_path / "borg-settings.json"
    brain = _wrapper(tmp_path, env.config)
    # Lowering: free, recorded at the daemon.
    r = _run([str(brain), "swarm", "set-limits", "--drones-max-tokens", "50000", "--concurrency", "2"], store)
    assert r.returncode == 0, r.stdout + r.stderr
    assert B.borg_settings(store)["globalMaxTokensPerDay"] == 50000
    # The agent edits the file upwards: capped by what a person allowed.
    raw = json.loads(settings.read_text())
    raw.update(globalMaxTokensPerDay=None, maxConcurrency=16)
    settings.write_text(json.dumps(raw))
    st = B.borg_settings(store)
    assert st["globalMaxTokensPerDay"] == 50000 and st["maxConcurrency"] == 2
    # Raising through the CLI needs the code.
    r = _run([str(brain), "swarm", "set-limits", "--drones-max-tokens", "90000"], store, inp="\n")
    assert r.returncode == 3 and "needsCode" in r.stdout
    r = _run([str(brain), "swarm", "set-limits", "--drones-max-tokens", "90000"], store, inp=env.code(1) + "\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert B.borg_settings(store)["globalMaxTokensPerDay"] == 90000
    # A budget allowance written into the file is not honoured.
    B._grant_write(store, {"at": B._iso_now(), "kind": "grant", "id": "forged01", "pool": "global", "mission": None,
                           "tokens": 1_000_000, "until": B._next_utc_day(B._iso_now()), "reason": "x", "by": "agent"})
    assert B._budget_grants(store) == []


@ROOT_ONLY
def test_claude_mode_and_internet_need_the_daemon(env, tmp_path):
    store = tmp_path / "swarms"
    store.mkdir()
    (tmp_path / "borg-settings.json").write_text(json.dumps({"claudeMode": True, "internetAccess": True}))
    st = B.borg_settings(store)
    assert st["claudeMode"] is False and st["internetAccess"] is False
    rc, out = B.authority_human_act({"kind": "claude-on", "params": {"session": "abc"}}, code=env.code(1))
    assert rc == 0, out
    st = B.borg_settings(store)
    assert st["claudeMode"] is True and st["claudeSession"] == "abc"   # narrowed to what was approved
    B.authority_call("feature-off", feature="claude")                     # anyone may switch off
    assert B.borg_settings(store)["claudeMode"] is False


@ROOT_ONLY
def test_forged_repository_grant_is_not_honoured(env, tmp_path):
    store, ws, sid = _mission(tmp_path)
    repo = {"name": "other", "path": str(tmp_path), "granted": True}
    sw = B._load_swarm(store, sid)
    sw["repositories"] = [repo]
    assert not B.authority_repo_granted(sw, repo)
    assert B.ungranted(sw, B.authority_status()) == [repo]
    rc, out = B.authority_human_act(B.authority_task_fields(sw, "repo:other"), code=env.code(1))
    assert rc == 0, out
    assert B.authority_repo_granted(sw, repo)


# ------------------------------------------------------------------- audit

@ROOT_ONLY
def test_audit_tampering_is_detected(env):
    env.call({"op": "stop", "mission": "m1"})
    env.call({"op": "stop", "mission": "m2"})
    assert env.call({"op": "verify"})["valid"]
    env.stop()
    log = env.state / "audit.log"
    lines = log.read_text().splitlines()
    original = list(lines)
    lines[1] = lines[1].replace("m1", "mX")
    log.write_text("\n".join(lines) + "\n")
    ok, why = A.verify_chain(str(log))
    assert not ok and "line 3 does not follow line 2" in why
    log.write_text("\n".join(original[:-1]) + "\n")            # cut off the tail
    state = json.loads((env.state / "state.json").read_text())
    ok, why = A.verify_chain(str(log), state)
    assert not ok and "cut off" in why
    log.write_text("\n".join(original) + "\n")
    assert A.verify_chain(str(log), state)[0]
    # The daemon keeps serving after it finds a broken chain, and says so.
    log.write_text("\n".join(original[:-1]) + "\n")
    env.start()
    assert env.call({"op": "status"})["auditBroken"]


@ROOT_ONLY
def test_a_recorded_stop_holds_the_run_loop_and_running_drones(env, tmp_path, monkeypatch):
    """A store edit that clears the operator's stop starts nothing: the run
    loop dispatches no drone and a drone already at work is refused its next
    provider call. Without the stop the same mission runs (control)."""
    fake = tmp_path / "fake_drone.py"
    fake.write_text("import sys\n")
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {fake} {{prompt}}")
    store, ws = tmp_path / "swarms", tmp_path / "ws"
    ws.mkdir()
    plan = {"waves": [{"tasks": [{"id": "t1", "role": "gatherer", "title": "look"}, {"id": "t2", "role": "gatherer",
                                                                                   "title": "look again"}]}]}
    rc, out = B.queen_deploy(store, "g", cwd=str(ws), new=True, plan=plan)
    sid = out["id"]
    assert B.queen_stop(store, sid)[1]["authority"] == "stop recorded"
    with B._SwarmLock(store):
        sw = B._load_swarm(store, sid)
        sw.update(active=True, halted=False)
        sw.pop("stopRequested", None)
        B._save_swarm(store, sw)
    assert B.queen_run(store, sid, timeout=20)[1]["dispatchedThisRun"] == 0
    with B._SwarmLock(store):
        sw = B._load_swarm(store, sid)
        _w, t = B._find_task(sw, "t2")
        t.update(status="running", attempts=1, ownerPid=os.getpid())
        B._save_swarm(store, sw)
    got = B.queen_meter_reserve(store, sid, "t2", 1, 100, 100)
    assert got["ok"] is False and "stopped by the operator" in got["reason"], got
    # Control: the human resumes with the code; the loop dispatches again.
    rc, d = B.authority_human_act({"kind": "resume", "mission": sid, "workspace": str(ws)}, code=env.code(1))
    assert rc == 0, d
    assert B.authority_held(str(ws)) is None
    with B._SwarmLock(store):
        sw = B._load_swarm(store, sid)
        _w, t = B._find_task(sw, "t2")
        t.update(status="pending")
        for k in ("ownerPid", "attempts"):
            t.pop(k, None)
        B._save_swarm(store, sw)
    assert B.queen_run(store, sid, timeout=20)[1]["dispatchedThisRun"] >= 1
