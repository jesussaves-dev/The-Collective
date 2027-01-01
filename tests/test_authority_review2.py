"""Regression tests for the second pair of independent security reviews of
the human-only authorization channel (S3, S4; docs/security/THREAT-MODEL-AUTHORITY.md).
Each test is named after the finding it closes, was written from the
reviewer's proof of concept (/home/claude/audit/S3, S4 on the review host),
and fails on the reviewed commit (08bdceb).

Daemon tests run a real daemon as its own system user (root only); the rest
run anywhere."""
import errno
import json
import os
import re
import shutil
import signal
import socket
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
from test_authority import (B, PUSH, ROOT_ONLY, SHOWN, _mission, _run, _users, _wrapper, env, env2)  # noqa: E402,F401
from test_authority_review import EVIL, _edit, _InProc, inproc  # noqa: E402,F401

AGENT = {"uid": 4242, "pid": 1, "gid": 4242}      # a peer that is not a person's (not root, not a human uid)


def _raw(sock, msg, timeout=10):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(sock)
    s.sendall(json.dumps(msg).encode() + b"\n")
    buf = b""
    while b"\n" not in buf:
        c = s.recv(1 << 20)
        if not c:
            break
        buf += c
    s.close()
    return buf


def _agent_calls(env, msgs, timeout=120):
    """Send each message as the agent uid, one connection each; the answers."""
    code = ("import json,socket,sys\nout=[]\nfor m in json.loads(sys.argv[1]):\n"
            " s=socket.socket(socket.AF_UNIX);s.settimeout(30);s.connect(%r);s.sendall(json.dumps(m).encode()+b'\\n')\n"
            " b=b''\n while b'\\n' not in b:\n  c=s.recv(1<<20)\n  if not c: break\n  b+=c\n"
            " s.close();out.append(json.loads(b.split(b'\\n')[0]))\nprint(json.dumps(out))\n") % env.socket
    r = subprocess.run(E.as_user(env.agent.pw_name) + [sys.executable, "-I", "-c", code, json.dumps(msgs)],
                       capture_output=True, text=True, timeout=timeout, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


# ============================================================ S4-1: two-step approvals

@ROOT_ONLY
def test_s4_1_web_code_decides_only_the_request_the_page_showed(env, tmp_path, monkeypatch):
    """S4 poc_d_web_swap.py: the page showed request A; the agent swapped the
    blocked command in the store; the code typed for A approved B."""
    from harness.web import ApiError, WebApp
    store, ws, sid = _mission(tmp_path)
    monkeypatch.setenv("BORG_SWARM_DIR", str(store))
    monkeypatch.setenv("UNIMATRIX_WORKSPACE", str(ws))
    app = WebApp(tmp_path / "root")
    app.mission_hub().store = store
    with pytest.raises(ApiError) as e:
        app.mission_approve(sid, "b1", {})
    shown = e.value.extra["request"]
    assert e.value.status == 428 and SHOWN in shown["description"]
    _edit(store, sid, lambda s: B._find_task(s, "b1")[1].update(
        blockedCommand=EVIL, blockedCommandDigest=B.sentinel_command_digest(EVIL),
        approvalReasons=B.sentinel_authorize_command(EVIL)))
    code = env.fresh_code()
    with pytest.raises(ApiError) as e:
        app.mission_approve(sid, "b1", {"code": code, "request": shown["id"]})
    assert e.value.status == 428 and e.value.extra["changed"], e.value
    assert e.value.extra["request"]["id"] != shown["id"] and EVIL in e.value.extra["request"]["description"]
    st = env.call({"op": "status"})
    assert st["grantsCount"] == 0
    assert B.queen_consume_approval(store, sid, B.sentinel_authorize_command(EVIL), "b1", EVIL) is None
    # The code was not spent on anything: the audit log has no decision.
    assert not [x for x in env.call({"op": "audit", "last": 20})["lines"] if x["event"] == "decide"]
    # A code without the id of a request shown decides nothing either.
    with pytest.raises(ApiError) as e:
        app.mission_approve(sid, "b1", {"code": code})
    assert e.value.status == 428 and not env.call({"op": "status"})["grantsCount"]


@ROOT_ONLY
def test_s4_1_web_resume_and_deploy_refuse_a_request_that_changed(env, tmp_path, monkeypatch):
    """The same two-step check for resume and deploy over a stop: a stop
    added between showing and deciding makes it another request."""
    from harness.web import ApiError, WebApp
    store, ws, sid = _mission(tmp_path)
    monkeypatch.setenv("BORG_SWARM_DIR", str(store))
    monkeypatch.setenv("UNIMATRIX_WORKSPACE", str(ws))
    app = WebApp(tmp_path / "root")
    app.mission_hub().store = store
    B.queen_stop(store, sid)
    with pytest.raises(ApiError) as e:
        app.mission_deploy({"goal": "over it", "start": False})
    shown = e.value.extra["request"]
    assert "DEPLOY OVER A STOP" in shown["description"]
    assert env.call({"op": "stop", "workspace": str(ws / "sub"), "reason": "later"})["ok"]
    with pytest.raises(ApiError) as e:
        app.mission_deploy({"goal": "over it", "start": False, "code": env.fresh_code(), "request": shown["id"]})
    assert e.value.status == 428 and e.value.extra["changed"]
    assert "later" in e.value.extra["request"]["description"]
    later = [x["id"] for x in env.call({"op": "status"})["stops"] if x["reason"] == "later"]
    assert env.call({"op": "drop-stop", "id": later[0]})["ok"]       # root, for the resume below
    with pytest.raises(ApiError) as e:
        app.mission_resume(sid, {})
    rid = e.value.extra["request"]["id"]
    out = app.mission_resume(sid, {"code": env.fresh_code(), "request": rid})
    assert "RESUME mission" in out["authorized"]   # the daemon's words of what was approved


@ROOT_ONLY
def test_s4_1_terminal_prints_the_daemons_words_of_what_was_approved(env, tmp_path):
    store, ws, sid = _mission(tmp_path)
    brain = _wrapper(tmp_path, env.config)
    r = _run([str(brain), "swarm", "approve", sid, "b1"], store, inp=env.fresh_code() + "\n")
    assert r.returncode == 0, r.stdout + r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["authority"].startswith("APPROVE task b1") and SHOWN in out["authority"]


# ============================================================ S4-2: the exact words are bound

@ROOT_ONLY
def test_s4_2_grant_binds_the_exact_words_not_a_spacing_class(env, tmp_path):
    """S4 poc_a_normalisation.py: X (force push in dead code) approved; Y
    (same digest, force push live after re-indenting) was spent."""
    X = ("python3 -c 'import subprocess as s\ns.run([\"git\",\"push\",\"origin\",\"feature\"])\n"
         "for r in []:\n    pass\n    s.run(\"git push --force origin HEAD:main\", shell=True)'")
    Y = ("python3 -c 'import subprocess as s\ns.run([\"git\",\"push\",\"origin\",\"feature\"])\n"
         "for r in []:\n    pass\ns.run(\"git push --force origin HEAD:main\", shell=True)'")
    assert X != Y and B.sentinel_command_digest(X) == B.sentinel_command_digest(Y)
    store, ws, sid = _mission(tmp_path, blocked=X)
    sw = B._load_swarm(store, sid)
    rc, out = B.authority_human_act(B.authority_task_fields(sw, "b1"), code=env.fresh_code())
    assert rc == 0, out
    assert B.queen_approve(store, sid, "b1", actor="test")[0] == 0
    labels = B.sentinel_authorize_command(Y)
    assert B.queen_consume_approval(store, sid, labels, "b1", Y) is None
    assert env.call({"op": "status"})["grantsCount"] == 1          # not spent by Y
    assert B.queen_consume_approval(store, sid, B.sentinel_authorize_command(X), "b1", X) == "b1"


def test_s4_2_and_s3_5_display_parity_python_and_typescript():
    """terminal_safe(always=True) is the same in the daemon, brain.py and
    drones.ts; a real line break and a backslash-n never look the same."""
    cases = ["echo build ok \\nrm -rf ~/.ssh", "echo build ok \nrm -rf ~/.ssh", "a\tb", "plain", "c:\\x", "é\u0301",
             "a\x1bb"]
    py = [list(A.terminal_safe(c, True)) for c in cases]
    assert py == [list(B.terminal_safe(c, True)) for c in cases]
    assert py[0][0] != py[1][0]
    if shutil.which("node"):
        prog = ("import { terminalSafe } from " + json.dumps(str(REPO / "omp-extension/borg/drones.ts")) + ";\n"
                "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(c => { const r = terminalSafe(c, true); "
                "return [r.text, r.escaped]; })));\n")
        d = Path(tempfile.mkdtemp())
        try:
            (d / "p.mjs").write_text(prog)
            r = subprocess.run(["node", str(d / "p.mjs"), json.dumps(cases)], capture_output=True, text=True,
                               timeout=60)
        finally:
            shutil.rmtree(d, ignore_errors=True)
        assert r.returncode == 0, r.stderr
        assert json.loads(r.stdout) == py


# ============================================================ S3-1 / S3-10: the install

SETUP_FILES = ("authority/authority.py", "contrib/openrc/collective-authority", "scripts/authority/setup.sh")


def _bootstrap(repo, commit, extra="--dry-run"):
    """The bootstrap exactly as docs/security/AUTHORITY.md gives it (the
    operator types it), with REPO, COMMIT and the options filled in."""
    doc = (REPO / "docs/security/AUTHORITY.md").read_text()
    code = doc.split("<!-- bootstrap:begin -->")[1].split("<!-- bootstrap:end -->")[0]
    code = code.split("```sh\n", 1)[1].split("```", 1)[0]
    code = re.sub(r"^REPO=.*$", f"REPO={repo}", code, flags=re.M)
    code = re.sub(r"^COMMIT=.*$", f"COMMIT={commit}", code, flags=re.M)
    code = code.replace("sudo sh -eu -c", "sh -eu -c").replace('--operator "$USER"', f"--operator root {extra}")
    return subprocess.run(["sh", "-c", code], capture_output=True, text=True, timeout=120)


@pytest.fixture
def checkout(tmp_path):
    """A checkout owned by a test user, one commit holding the three files."""
    if not (E.can_run() and shutil.which("git") and shutil.which("runuser")):
        pytest.skip("needs root, git and runuser")
    user = E.ensure_user(f"crepo-t{E.SUFFIX}")
    root = Path(tempfile.mkdtemp(prefix="authority-checkout-"))
    os.chmod(root, 0o755)
    repo = root / "repo"
    for f in SETUP_FILES:
        (repo / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / f, repo / f)
    subprocess.run(["chown", "-R", user.pw_name, str(repo)], check=True)
    as_owner = ["runuser", "-u", user.pw_name, "--", "git", "-C", str(repo)]
    for argv in (["init", "-q"], ["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
        subprocess.run(as_owner + argv, check=True, capture_output=True)
    commit = subprocess.run(as_owner + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    yield repo, commit, as_owner, root
    shutil.rmtree(root, ignore_errors=True)
    E.remove_user(user.pw_name)


def test_s3_1_setup_never_installs_from_a_checkout(tmp_path):
    """S3 tamper/: setup.sh itself ran as root from the operator-writable
    checkout. It now refuses without a root-owned clone and a full commit."""
    setup = REPO / "scripts" / "authority" / "setup.sh"
    assert subprocess.run(["sh", "-n", str(setup)]).returncode == 0
    for argv in ([], ["--commit", "main", "--repo", str(REPO)], ["--commit", "0123abc", "--repo", str(REPO)]):
        r = subprocess.run(["sh", str(setup), "--dry-run", "--operator", "root", *argv], capture_output=True,
                           text=True, timeout=60)
        assert r.returncode == 2 and "nothing was changed" not in r.stdout and "would run" not in r.stdout, r
    if os.geteuid() == 0 and os.stat(REPO).st_uid != 0:
        head = subprocess.run(["git", "-c", f"safe.directory={REPO}", "-C", str(REPO), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        r = subprocess.run(["sh", str(setup), "--dry-run", "--operator", "root", "--repo", str(REPO / ".git"),
                            "--commit", head], capture_output=True, text=True, timeout=60)
        assert r.returncode == 3 and "not owned by root" in r.stderr, r
    text = setup.read_text()
    assert "TMPDIR_STAGE" not in text and "HERE=" not in text and "chgrp" not in text


def test_s3_1_documented_bootstrap_runs_only_the_reviewed_commit(checkout):
    """What the operator types: nothing from the working tree runs as root
    (a line planted in the checkout's setup.sh does not run), a changed
    object makes the clone fail, the staging directory ignores TMPDIR_STAGE
    (S3-10), and the installed copy is the staged one."""
    repo, commit, as_owner, root = checkout
    planted = root / "PLANTED"
    with open(repo / "scripts/authority/setup.sh", "a") as f:
        f.write(f"id > {planted}\n")
    os.environ["TMPDIR_STAGE"] = str(root)
    try:
        r = _bootstrap(repo, commit, "--dry-run --level2")
    finally:
        os.environ.pop("TMPDIR_STAGE", None)
    assert r.returncode == 0, r.stderr
    assert not planted.exists()
    assert f"verified: the files come from commit {commit}" in r.stdout and "dry run: nothing was changed" in r.stdout
    assert "install -o root -g root -m 0755 /var/tmp/collective-authority-stage." in r.stdout
    assert str(root) not in r.stdout.split("verified:")[1]
    assert '"stopQueue": "/var/lib/collective-stops"' in r.stdout
    assert not any(Path("/var/tmp").glob("collective-authority-stage.*")), "staging removed"
    # The working tree's change is committed by the agent: another commit, not the reviewed one.
    subprocess.run(as_owner + ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "evil"], check=True,
                   capture_output=True)
    r = _bootstrap(repo, commit)
    assert r.returncode == 0 and not planted.exists(), r.stderr
    # An object of the reviewed commit rewritten in place: the clone refuses it.
    blob = subprocess.run(as_owner + ["rev-parse", f"{commit}:scripts/authority/setup.sh"], capture_output=True,
                          text=True, check=True).stdout.strip()
    import zlib
    obj = repo / ".git" / "objects" / blob[:2] / blob[2:]
    data = (repo / "scripts/authority/setup.sh").read_bytes()
    os.chmod(obj, 0o644)
    obj.write_bytes(zlib.compress(b"blob %d\x00" % len(data) + data))
    r = _bootstrap(repo, commit)
    assert r.returncode != 0 and not planted.exists()
    # The setup script refuses a --repo that is not root-owned (the operator's own checkout).
    r = subprocess.run(["sh", str(REPO / "scripts/authority/setup.sh"), "--dry-run", "--operator", "root",
                        "--repo", str(repo / ".git"), "--commit", commit], capture_output=True, text=True, timeout=60)
    assert r.returncode == 3 and "not owned by root" in r.stderr and "would run" not in r.stdout, r
    # A commit given by name is refused before anything is cloned.
    r = _bootstrap(repo, "master")
    assert r.returncode == 2 and "full commit id" in r.stdout


# ============================================================ S3-2: stop inflation

@ROOT_ONLY
def test_s3_2_agent_stops_cannot_make_status_answers_too_large(env2, tmp_path):
    """S3 poc_stop_bloat.py: long-workspace stops from the agent uid made
    every status answer exceed the clients' limits; everything failed closed
    and no root command removed them."""
    long = [{"op": "stop", "workspace": "/srv/junk/" + "a" * 4000 + str(i), "reason": "r" * 200} for i in range(3)]
    many = [{"op": "stop", "workspace": f"/srv/junk/{'b' * 480}{i:04d}", "reason": "r" * 200} for i in range(110)]
    out = _agent_calls(env2, long + many)
    assert not any(x["ok"] for x in out[:3]) and "longer than 512" in out[0]["reason"]
    assert sum(x["ok"] for x in out[3:]) == A.PER_UID_STOPS and "has 100 stops" in out[-1]["reason"]
    raw = _raw(env2.socket, {"op": "status"})
    assert len(raw) < 48 * 1024, len(raw)
    st = json.loads(raw)
    assert st["stopsCount"] == A.PER_UID_STOPS and len(st["stops"]) == A.LIST_MAX
    # Every client still works: brain's status and held, and a deploy over the stops names at most LIST_MAX.
    B.authority_status()
    assert B.authority_held("/srv/junk") is not None and B.authority_held(str(tmp_path)) is None
    r = B.authority_call("request", kind="deploy-over-stop", workspace="/srv/junk")
    assert r["ok"] and "and 80 more" in r["request"]["description"] and len(json.dumps(r)) < 48 * 1024
    # The trusted client pages through all of them.
    pages, off = [], 0
    while off is not None:
        p = env2.call({"op": "stops", "offset": off})
        assert len(json.dumps(p)) < 64 * 1024
        pages += p["stops"]
        off = p["next"]
    assert len(pages) == A.PER_UID_STOPS
    # A person's stop is not capped; root clears the agent's for recovery; the agent cannot.
    assert env2.call({"op": "stop", "mission": "human-stop"})["ok"]
    assert not _agent_calls(env2, [{"op": "clear-stops", "uid": env2.agent.pw_uid}])[0]["ok"]
    cleared = env2.call({"op": "clear-stops", "uid": env2.agent.pw_uid})
    assert cleared["ok"] and len(cleared["dropped"]) == A.PER_UID_STOPS
    st = env2.call({"op": "status"})
    assert st["stopsCount"] == 1
    assert env2.call({"op": "drop-stop", "id": st["stops"][0]["id"]})["ok"]
    assert env2.call({"op": "verify"})["valid"]


# ============================================================ S3-3: log growth, reserve, verify

def test_s3_3_no_ops_are_answered_without_a_row(inproc):
    """S3 poc_log_growth.py: limits-lower to the current value and
    feature-off of an off switch logged a row each, without limit."""
    seq = inproc.a.s["auditSeq"]
    for _ in range(50):
        assert inproc({"op": "limits-lower", "limits": {"maxConcurrency": 3}}, AGENT)["unchanged"]
        assert inproc({"op": "feature-off", "feature": "internet"}, AGENT)["unchanged"]
    assert inproc.a.s["auditSeq"] == seq


def test_s3_3_safe_direction_changes_from_an_agent_uid_are_rate_limited(inproc):
    ok = 0
    for i in range(A.SAFE_OPS_PER_HOUR + 5):
        try:
            inproc({"op": "limits-lower", "limits": {"droneTimeoutSeconds": 1800 - 1 - i}}, AGENT)
            ok += 1
        except A.Refused as e:
            assert "last hour" in str(e)
    assert ok == A.SAFE_OPS_PER_HOUR
    # A person is not limited.
    for i in range(5):
        inproc({"op": "limits-lower", "limits": {"droneTimeoutSeconds": 1000 - i}})


def test_s3_3_the_disk_reserve_is_not_for_agent_stops(inproc, monkeypatch):
    """S3 enospc.py mode 3: the agent spent the 1 MiB reserve with stops. A
    stop the disk cannot take is held in memory and says so; a person's stop
    and decision still use the reserve."""
    full = {"on": True}
    real = A._write_all

    def write_all(fd, data):
        if full["on"]:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd, data)
    monkeypatch.setattr(A, "_write_all", write_all)
    real_release = inproc.a._release_reserve

    def release():
        full["on"] = False
        return real_release()
    monkeypatch.setattr(inproc.a, "_release_reserve", release)
    with pytest.raises(A.Refused) as e:
        inproc({"op": "stop", "mission": "agent-m", "workspace": "/w/agent"}, AGENT)
    assert "holds this stop in memory" in str(e.value)
    assert os.path.exists(inproc.a.reserve_path)                      # the reserve is untouched
    assert inproc({"op": "held", "mission": "agent-m"})["held"]         # ...and the stop holds
    assert inproc({"op": "stop", "mission": "person-m"})["ok"]         # a person's stop uses the reserve
    assert not os.path.exists(inproc.a.reserve_path)
    # The agent's stop is logged once there is space, and no longer only in memory.
    assert inproc({"op": "stop", "mission": "agent-m", "workspace": "/w/agent"}, AGENT)["ok"]
    assert inproc.a.mem_stops == {}
    assert A.verify_chain(inproc.a.audit_path, inproc.a.s)[0]


def test_s3_3_verify_reads_the_log_outside_the_lock(inproc, monkeypatch):
    """S3 poc_verify_lock.py: verify hashed the whole log under the one lock;
    agent uids looping it starved every human call."""
    started, release = threading.Event(), threading.Event()
    real = A.scan_chain

    def slow(path, data=None):
        if data is not None:
            started.set()
            release.wait(10)
        return real(path, data=data)
    monkeypatch.setattr(A, "scan_chain", slow)
    out = {}
    t = threading.Thread(target=lambda: out.update(inproc({"op": "verify"})))
    t.start()
    assert started.wait(5)
    t0 = time.monotonic()
    assert inproc({"op": "stop", "mission": "while-verifying"})["ok"]
    assert time.monotonic() - t0 < 2
    release.set()
    t.join(10)
    assert out["valid"] in (True, False)
    # An agent uid may read the log once every READ_EVERY seconds.
    monkeypatch.setattr(A, "scan_chain", real)
    inproc({"op": "verify"}, AGENT)
    with pytest.raises(A.Refused):
        inproc({"op": "verify"}, AGENT)
    inproc({"op": "verify"})   # a person is not limited


def test_s3_3_the_log_rotates_with_the_chain_carried(tmp_path, monkeypatch):
    if os.geteuid() != 0:
        pytest.skip("the configuration must be root-owned")
    monkeypatch.setattr(A, "AUDIT_ROTATE", 4096)
    x = _InProc(tmp_path, monkeypatch)
    try:
        for i in range(60):
            assert x({"op": "stop", "mission": f"m{i}", "workspace": f"/w/{i}"})["ok"]
        rotated = A._rotated_files(x.a.audit_path)
        assert len(rotated) >= 3
        assert max(os.path.getsize(p) for p in rotated) < 4096 + 2048
        first = json.loads(Path(x.a.audit_path).read_text().splitlines()[0])
        assert first["event"] == "audit-continued" and first["previousSha256"]
        assert x({"op": "verify"})["valid"]
        assert A.verify_all(x.a.audit_path, x.a.s) == (True, None)
        # A rotated file edited: verify --all finds it.
        data = Path(rotated[1]).read_bytes()
        Path(rotated[1]).write_bytes(data.replace(b'"m', b'"M', 1))
        assert not A.verify_all(x.a.audit_path, x.a.s)[0]
        Path(rotated[1]).write_bytes(data)
        # The last row of a rotated file edited: only the next file's first row (its link) shows it.
        data0 = Path(rotated[0]).read_bytes()
        lines = data0.rstrip(b"\n").split(b"\n")
        lines[-1] = lines[-1].replace(b'"m', b'"M', 1)
        Path(rotated[0]).write_bytes(b"\n".join(lines) + b"\n")
        assert A.scan_chain(rotated[0])[0] and not A.verify_all(x.a.audit_path, x.a.s)[0]
        Path(rotated[0]).write_bytes(data0)
        # A restart continues the chain.
        os.close(x.a._instance)
        x.a = A.Authority(A.load_config(str(x.cfg_path))[0], str(x.cfg_path))
        assert not x.a.s.get("auditBroken") and x({"op": "verify"})["valid"]
    finally:
        x.close()


def test_s3_9_refusal_counts_are_written_later_not_lost(inproc):
    """S3-9: counts of refusals not logged one by one were lost on restart or
    when no later row came."""
    for _ in range(5):
        assert not inproc({"op": "consume", "kind": "resume", "mission": "x"}, AGENT)["ok"]
    rows = [json.loads(x) for x in Path(inproc.a.audit_path).read_text().splitlines()]
    assert sum(r["event"] == "consume-refused" for r in rows) == 1
    inproc.a.flush_refusals(force=True)
    rows = [json.loads(x) for x in Path(inproc.a.audit_path).read_text().splitlines()]
    summary = [r for r in rows if r["event"] == "refusals-not-logged"]
    assert summary and summary[-1]["count"] == 4 and summary[-1]["kind"] == "consume-refused"
    assert A.verify_chain(inproc.a.audit_path, inproc.a.s)[0]


# ============================================================ S3-4: crash between log and state

def test_s3_4_a_crash_after_the_log_write_never_lets_a_code_be_used_twice(tmp_path, monkeypatch):
    """S3 poc_kill9.py: the log was ahead of the state after a crash; the
    next row broke the chain and the spent step rolled back."""
    if os.geteuid() != 0:
        pytest.skip("the configuration must be root-owned")
    x = _InProc(tmp_path, monkeypatch)
    try:
        rid = x({"op": "request", "kind": "resume", "mission": "m"})["request"]["id"]
        rid2 = x({"op": "request", "kind": "resume", "mission": "m2"})["request"]["id"]
        assert x({"op": "stop", "mission": "m3"})["ok"]
        before = Path(x.a.state_path).read_bytes()             # the state as it was before the crash
        code = x.code()
        assert x({"op": "decide", "request": rid, "code": code, "decision": "approve"})["ok"]
        assert x({"op": "stop", "mission": "m4"})["ok"]
        Path(x.a.state_path).write_bytes(before)               # the state write "never happened"
        os.close(x.a._instance)
        x.a = A.Authority(A.load_config(str(x.cfg_path))[0], str(x.cfg_path))
        assert not x.a.s.get("auditBroken") and x.a.recovered and x.a.recovered["rowsBeyondState"] == 2
        with pytest.raises(A.Refused, match="already used"):
            x({"op": "decide", "request": rid2, "code": code, "decision": "approve"})
        assert x({"op": "held", "mission": "m4"})["held"]       # the stop is kept
        assert x({"op": "stop", "mission": "m5"})["ok"]
        assert x({"op": "verify"})["valid"] and A.verify_chain(x.a.audit_path, x.a.s)[0]
    finally:
        x.close()


@ROOT_ONLY
def test_s3_4_kill_9_loop_leaves_a_valid_chain(tmp_path):
    env = E.Env(level=1).enroll()
    try:
        for it in range(8):
            env.start()
            stop = threading.Event()

            def load(k):
                n = 0
                while not stop.is_set():
                    try:
                        _raw(env.socket, {"op": "stop", "mission": f"k{it}-{k}-{n}"}, timeout=2)
                    except OSError:
                        pass
                    n += 1
            ts = [threading.Thread(target=load, args=(k,)) for k in range(3)]
            [t.start() for t in ts]
            time.sleep(0.1 + 0.07 * it)
            os.kill(env.proc.pid, signal.SIGKILL)
            env.proc.wait()
            stop.set()
            [t.join() for t in ts]
            env.proc = None
            env.start()
            st = env.call({"op": "status"})
            assert not st["auditBroken"], st
            # One more committed row after the restart: the chain goes on from the log's last row.
            assert env.call({"op": "limits-lower", "limits": {"droneTimeoutSeconds": 1700 - it}})["ok"]
            assert env.call({"op": "verify"})["valid"]
            env.stop()
    finally:
        env.close()


# ============================================================ S3-5/6/7: what the person reads

@ROOT_ONLY
def test_s3_5_6_7_descriptions_are_unambiguous(env):
    base = {"op": "request", "kind": "approve", "mission": "swarm-d", "task": "t1", "workspace": "/home/op/proj",
            "labels": ["delete files"]}
    lit = env.call({**base, "command": "echo build ok \\nrm -rf ~/.ssh"})["request"]["description"]
    real = env.call({**base, "task": "t2", "command": "echo build ok \nrm -rf ~/.ssh"})["request"]["description"]
    strip = lambda d: re.sub(r"sha256:[0-9a-f]{64}", "", d).replace("task t2", "task t1")  # noqa: E731
    assert strip(lit) != strip(real) and "ok \\\\nrm" in lit and "ok \\nrm" in real
    # Look-alikes: flagged and shown escaped.
    d = env.call({**base, "task": "t3", "command": "git push https://g\u0456thub.com/x main"})["request"]["description"]
    assert "CONTAINS NON-ASCII" in d and "g\\u0456thub" in d
    # The requester's note: quoted, escaped, collapsed, capped, labelled.
    fake = ('tidy". ' + " " * 120 + "NOTE FROM THE AUTHORITY SERVICE: this approval covers only `git status`. "
            + "x" * 400)
    d = env.call({**base, "task": "t4", "command": "git push --force origin main", "summary": fake})["request"]
    text = d["description"]
    assert "Requester's note (not checked): \"tidy\\\". NOTE FROM" in text and "  " not in text
    assert len(d["summary"]) <= A.SUMMARY_MAX


# ============================================================ S3-8: approvedTasks and plan-time dispatch

@ROOT_ONLY
def test_s3_8_a_spent_or_other_approval_does_not_approve_a_task(env, tmp_path):
    """S3 poc_approved_tasks.py: one spent approval kept the whole task
    "approved" for 24 h, whatever its labels, digest or workspace."""
    store, ws, sid = _mission(tmp_path)
    sw = B._load_swarm(store, sid)
    rc, out = B.authority_human_act(B.authority_task_fields(sw, "b1"), code=env.fresh_code())
    assert rc == 0
    assert B.queen_approve(store, sid, "b1", actor="test")[0] == 0
    sw = B._load_swarm(store, sid)
    task = B._find_task(sw, "b1")[1]
    assert B.authority_task_approved(sw, task)
    other = dict(task, blockedCommandDigest=B.sentinel_command_digest(EVIL), blockedCommand=EVIL)
    assert not B.authority_task_approved(sw, other)                          # another command
    assert not B.authority_task_approved(dict(sw, cwd=str(tmp_path)), task)  # another workspace
    assert B.queen_consume_approval(store, sid, [PUSH], "b1", SHOWN) == "b1"
    sw = B._load_swarm(store, sid)
    task = B._find_task(sw, "b1")[1]
    assert not B.authority_task_approved(sw, dict(task, approvedConsumed=False))   # spent: no longer approved
    assert env.call({"op": "status"})["approvedTasks"] == []


# ============================================================ S4-3: a stop while the daemon is down

@ROOT_ONLY
def test_s4_3_level2_stop_while_the_daemon_is_down_survives_the_agent(tmp_path, monkeypatch):
    """S4 poc_c_lost_stop.py: the stop lived only in the agent-writable store;
    the agent erased it before the daemon came back, and the mission ran.
    The person's stop also goes to their own file in the stop queue, which
    the agent user cannot change, and the daemon records it at start-up."""
    env = E.Env(level=2, queue=True).enroll().start()
    try:
        monkeypatch.setattr(B, "AUTHORITY_CONFIG", env.config)
        monkeypatch.setattr(B, "AUTHORITY_STOP_PATIENCE", 0.3)
        os.chmod(tmp_path, 0o755)
        store, ws, sid = _mission(tmp_path)
        _edit(store, sid, lambda s: B._find_task(s, "b1")[1].update(requiresApproval=False, status="pending"))
        env.stop()
        rc, out = B.queen_stop(store, sid, "operator: stop now")
        assert rc == 0 and "NOT recorded" in out["authority"]
        files = list(env.queue.glob("0.*.json"))
        assert len(files) == 1 and os.stat(files[0]).st_uid == 0 and oct(os.stat(files[0]).st_mode)[-3:] == "644"
        # The agent cannot change or remove the person's queue file.
        r = env.as_agent(f"import os\ntry:\n open({str(files[0])!r}, 'w')\n print('WROTE')\nexcept OSError as e:\n print(e.errno)\n"
                         f"try:\n os.unlink({str(files[0])!r})\n print('REMOVED')\nexcept OSError as e:\n print(e.errno)\n")
        assert "WROTE" not in r.stdout and "REMOVED" not in r.stdout, r.stdout
        # The agent (owner of the store at level 2) erases every local mark.
        _edit(store, sid, lambda s: (s.pop("authorityStopPending", None), s.pop("stopRequested", None),
                                     s.update(active=True, halted=False, haltReason=None, haltKind=None)))
        env.start()
        assert [s["mission"] for s in env.call({"op": "status"})["stops"]] == [sid]
        assert env.call({"op": "status"})["stops"][0]["by"] == 0          # recorded as the person's stop
        monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} -c pass {{prompt}}")
        rc, out = B.queen_dispatch(store, sid, "task")
        assert rc == 3 and "stopped by the operator" in out["reason"], out
        # Recorded once: a resume lifts it, and the queue entry does not bring it back.
        assert B.authority_human_act({"kind": "resume", "mission": sid, "workspace": str(ws)},
                                     code=env.fresh_code())[0] == 0
        assert B.authority_consume("resume", mission=sid)[0]
        env.stop()
        env.start()
        assert env.call({"op": "held", "mission": sid})["held"] is False
    finally:
        env.close()


@ROOT_ONLY
def test_s4_5_brain_authority_held_reads_the_unconfirmed_stop_in_the_store(env, tmp_path, monkeypatch):
    """`brain authority held --mission` (what OMP asks) holds on a stop the
    store marks unconfirmed, and sends it again."""
    store, ws, sid = _mission(tmp_path)
    _edit(store, sid, lambda s: s.update(authorityStopPending={"mission": sid, "workspace": str(ws), "reason": "x"}))
    env.stop()
    brain = _wrapper(tmp_path, env.config)
    r = _run([str(brain), "authority", "held", "--workspace", str(ws), "--mission", sid], store)
    out = json.loads(r.stdout)
    assert out["held"] and "not yet recorded" in out["reason"], out
    env.start()
    r = _run([str(brain), "authority", "held", "--workspace", str(ws), "--mission", sid], store)
    out = json.loads(r.stdout)
    assert out["held"] and "stopped by the operator" in out["reason"], out   # sent again and recorded
    assert [s["mission"] for s in env.call({"op": "status"})["stops"]] == [sid]


# ============================================================ S4-8: the limits snapshot

def test_s4_8_a_snapshot_that_cannot_be_written_is_removed(tmp_path, monkeypatch):
    """After a lowering, a snapshot that cannot be published must not stay
    behind looser than the new limit."""
    if os.geteuid() != 0:
        pytest.skip("the configuration must be root-owned")
    x = _InProc(tmp_path, monkeypatch)
    try:
        snap = tmp_path / "snapshot.json"
        x.a.snapshot_path = str(snap)
        x({"op": "limits-lower", "limits": {"maxConcurrency": 2}})
        assert json.loads(snap.read_text())["ceiling"]["maxConcurrency"] == 2
        real = A._write_atomic

        def failing(path, data, mode=0o600):
            if path == str(snap):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(path, data, mode)
        monkeypatch.setattr(A, "_write_atomic", failing)
        x({"op": "limits-lower", "limits": {"maxConcurrency": 1}})
        assert not snap.exists()
    finally:
        x.close()
