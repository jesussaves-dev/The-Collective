"""A-3 approval broker tickets (simulated privileged mode).

The broker runs here as a subprocess with a temp key, a test passphrase
hash (BORG_APPROVAL_PASSPHRASE_HASH) and stdin prompts
(BORG_APPROVAL_TEST_STDIN=1): that simulates the privileged deployment
(root-owned key + ledger, /dev/tty prompts, /etc/shadow passphrase) but
is NOT one. A live install still needs: root-owned key file (0600),
root-owned append-only ledger, a sudoers-scoped broker entry, and the
operator's real terminal. See docs/ascension/A3-AUTHORIZATION.md.
"""
import ctypes
import ctypes.util
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from harness.memory import load_brain_module  # noqa: E402

B = load_brain_module()
BROKER = REPO / "harness" / "approval_broker.py"
PASSPHRASE = "correct horse battery staple (synthetic test passphrase)"


def _crypt(password, salt):
    lib = ctypes.CDLL(ctypes.util.find_library("crypt") or "libcrypt.so.1")
    lib.crypt.restype = ctypes.c_char_p
    lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    return lib.crypt(password.encode(), salt.encode()).decode()


@pytest.fixture
def broker_env(tmp_path, monkeypatch):
    key = tmp_path / "approval.key"
    key.write_text("synthetic-test-hmac-key-material-0123456789\n")
    os.chmod(key, 0o600)
    salt = "$6$syntheticsalt1234$"
    pw_hash = _crypt(PASSPHRASE, salt)
    assert pw_hash.startswith("$6$")
    store = tmp_path / "store"
    store.mkdir()
    ledger = tmp_path / "approval-tickets.jsonl"
    monkeypatch.setenv("BORG_APPROVAL_KEY", str(key))
    monkeypatch.setenv("BORG_APPROVAL_PASSPHRASE_HASH", pw_hash)
    monkeypatch.setenv("BORG_APPROVAL_TEST_STDIN", "1")
    monkeypatch.setenv("BORG_APPROVAL_LEDGER", str(ledger))
    monkeypatch.setenv("BORG_APPROVAL_CONSUMED_DIR", str(tmp_path / "consumed"))
    monkeypatch.setenv("BORG_APPROVAL_BROKER_CMD", f"{sys.executable} {BROKER}")
    monkeypatch.setenv("BORG_REQUIRE_APPROVAL_BROKER", "1")
    # Simulated ledger: tmp files cannot be root-owned, and production
    # code has no env switch for this (the caller controls its env).
    # Tests patch the trust check explicitly; the untrusted-ledger test
    # restores the original to prove the real check refuses.
    orig_trusted = B._approval_ledger_trusted
    monkeypatch.setattr(B, "_approval_ledger_trusted", lambda store: (True, ""))
    return {"key": key, "store": store, "ledger": ledger, "tmp": tmp_path, "orig_trusted": orig_trusted}


def issue(env, action="approve", swarm="m1", task="t1", digest="sha256:abc", passphrase=PASSPHRASE,
          code=None, nonce="abcdef0123456789abcdef01", extra_env=None):
    if code is None:
        code = nonce[:6]
    payload = {"action": action, "swarm": swarm, "task": task, "digest": digest,
               "ledger": str(env["ledger"])}
    run_env = dict(os.environ)
    run_env["BORG_APPROVAL_FIXED_NONCE"] = nonce
    if extra_env:
        run_env.update(extra_env)
    ran = subprocess.run([sys.executable, str(BROKER)],
                         input=json.dumps(payload) + "\n" + code + "\n" + passphrase + "\n",
                         capture_output=True, text=True, env=run_env, timeout=30)
    return ran


def ticket_from(ran):
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout.strip().splitlines()[-1])


# -- broker subprocess -----------------------------------------------------

def test_broker_issues_a_ticket_and_appends_the_ledger(broker_env):
    ran = issue(broker_env)
    ticket = ticket_from(ran)
    assert ticket["action"] == "approve" and ticket["swarm"] == "m1" and ticket["task"] == "t1"
    assert ticket["digest"] == "sha256:abc" and ticket["nonce"].startswith("abcdef")
    assert int(ticket["exp"]) > int(time.time())
    entries = [json.loads(x) for x in broker_env["ledger"].read_text().splitlines()]
    assert len(entries) == 1 and entries[0]["nonce"] == ticket["nonce"]
    assert entries[0]["ticketSha256"] == hashlib.sha256(
        json.dumps(ticket, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def test_broker_refuses_a_wrong_passphrase_and_a_wrong_code(broker_env):
    ran = issue(broker_env, passphrase="not the passphrase", nonce="1111111111111111")
    assert ran.returncode == 3 and "passphrase" in ran.stderr
    assert not broker_env["ledger"].exists()
    ran = issue(broker_env, code="zzzzzz", nonce="2222222222222222")
    assert ran.returncode == 3 and "code" in ran.stderr


@pytest.mark.skipif(not os.path.exists("/usr/bin/python3"), reason="the broker is installed for /usr/bin/python3")
def test_the_caller_cannot_choose_what_the_broker_runs_with(broker_env, tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("python3", "hmac.py"):
        (fake / name).write_text("#!/bin/sh\necho hijacked\n" if name == "python3" else "print('hijacked')\n")
        (fake / name).chmod(0o755)
    payload = json.dumps({"action": "approve", "swarm": "m1", "task": "t1", "digest": "d"})
    ran = subprocess.run([str(BROKER)], input=f"{payload}\nwrong\nwrong\n", capture_output=True, text=True, timeout=30,
                         env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "PYTHONPATH": str(fake)})
    assert ran.returncode == 3 and "hijacked" not in ran.stdout + ran.stderr


def test_broker_refuses_a_group_readable_key_outside_test_mode(broker_env):
    os.chmod(broker_env["key"], 0o644)
    ran = issue(broker_env, extra_env={"BORG_APPROVAL_TEST_STDIN": ""})
    assert ran.returncode == 3 and "0600" in ran.stderr


# -- verification in brain.py ----------------------------------------------

def test_a_valid_ticket_is_accepted_once_then_spent(broker_env):
    ticket = ticket_from(issue(broker_env))
    ok, why = B.verify_approval_ticket(ticket, "approve", "m1", "t1", "sha256:abc", broker_env["store"])
    assert ok, why
    ok, why = B.verify_approval_ticket(ticket, "approve", "m1", "t1", "sha256:abc", broker_env["store"])
    assert not ok and "spent" in why


def test_a_forged_ticket_is_not_in_the_ledger(broker_env):
    ticket = ticket_from(issue(broker_env))
    forged = dict(ticket, nonce="9999999999999999")
    ok, why = B.verify_approval_ticket(forged, "approve", "m1", "t1", "sha256:abc", broker_env["store"])
    assert not ok and "ledger" in why
    tampered = dict(ticket, digest="sha256:evil")
    ok, why = B.verify_approval_ticket(tampered, "approve", "m1", "t1", "sha256:abc", broker_env["store"])
    assert not ok and "does not match" in why


def test_binding_and_expiry_are_enforced(broker_env):
    ticket = ticket_from(issue(broker_env))
    for action, swarm, task, digest in (("resume", "m1", "t1", "sha256:abc"),
                                        ("approve", "other", "t1", "sha256:abc"),
                                        ("approve", "m1", "t2", "sha256:abc"),
                                        ("approve", "m1", "t1", "sha256:xyz")):
        ok, why = B.verify_approval_ticket(ticket, action, swarm, task, digest, broker_env["store"])
        assert not ok and "does not match" in why, (action, swarm, task, digest)
    expired = dict(ticket, exp=int(time.time()) - 5)
    # Re-ledger the expired copy so only expiry can refuse it.
    ticket2 = ticket_from(issue(broker_env, nonce="3333333333333333"))
    lines = broker_env["ledger"].read_text().splitlines()
    entry = json.loads(lines[-1])
    entry["ticketSha256"] = hashlib.sha256(
        json.dumps(expired | {"nonce": ticket2["nonce"]}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    expired["nonce"] = ticket2["nonce"]
    broker_env["ledger"].write_text(broker_env["ledger"].read_text() + json.dumps(entry) + "\n")
    ok, why = B.verify_approval_ticket(expired, "approve", "m1", "t1", "sha256:abc", broker_env["store"])
    assert not ok and "expired" in why


def test_no_ticket_is_refused_when_the_broker_is_required(broker_env):
    ok, why = B.verify_approval_ticket(None, "approve", "m1", "t1", "sha256:abc", broker_env["store"])
    assert not ok and "no approval broker ticket" in why


def test_queen_approve_requires_the_ticket_and_records_scope(broker_env):
    store = broker_env["store"]
    ticket = ticket_from(issue(broker_env, digest="label:destructive file/disk removal"))
    sw = {"id": "m1", "currentWave": 1, "waves": [{"tasks": [
        {"id": "t1", "role": "builder", "title": "rm", "status": "pending",
         "requiresApproval": True, "approvalReasons": ["destructive file/disk removal"]}]}]}
    (store / "m1.json").write_text(json.dumps(sw))
    rc, out = B.queen_approve(store, "m1", "t1", actor="operator", pre_run=True)
    assert rc == 3 and "ticket" in out["reason"], out
    rc, out = B.queen_approve(store, "m1", "t1", actor="operator", pre_run=True, ticket=ticket)
    assert rc == 0, out
    task = json.loads((store / "m1.json").read_text())["waves"][0]["tasks"][0]
    assert task["approved"] and task["approvalScope"] == "pre-run"
    # The spent ticket cannot approve a second task.
    sw["waves"][0]["tasks"][0]["approved"] = False
    (store / "m1.json").write_text(json.dumps(sw))
    rc, out = B.queen_approve(store, "m1", "t1", actor="operator", pre_run=True, ticket=ticket)
    assert rc == 3 and "spent" in out["reason"], out


def test_claude_on_requires_a_ticket_but_off_does_not(broker_env, tmp_path):
    store = broker_env["store"]
    (store.parent / "borg-settings.json").write_text("{}")
    rc, out = B.claude_set(store, True)
    assert rc == 3 and "ticket" in out["reason"], out
    assert not B.borg_settings(store)["claudeMode"]
    ticket = ticket_from(issue(broker_env, action="claude-on", swarm="", task="", digest="claudeMode:on",
                               nonce="4444444444444444"))
    rc, out = B.claude_set(store, True, ticket=ticket)
    assert rc == 0, out
    assert B.borg_settings(store)["claudeMode"]
    rc, out = B.claude_set(store, False)
    assert rc == 0, out


def test_a_ledger_inside_the_store_is_not_trusted(broker_env, monkeypatch):
    # The real trust check (fixture patch removed): an attacker-written
    # ledger inside the operator-writable store proves nothing, and no
    # env var (BORG_APPROVAL_TEST_STDIN=1 from the caller) disables it.
    store = broker_env["store"]
    ticket = ticket_from(issue(broker_env))
    monkeypatch.setattr(B, "_approval_ledger_trusted", broker_env["orig_trusted"])
    monkeypatch.setenv("BORG_APPROVAL_LEDGER", str(store / "approval-tickets.jsonl"))
    (store / "approval-tickets.jsonl").write_text(broker_env["ledger"].read_text())
    ok, why = B.verify_approval_ticket(ticket, "approve", "m1", "t1", "sha256:abc", store)
    assert not ok and "store" in why, why


def test_a_ticket_sha_copied_to_another_task_spends_nothing(broker_env):
    # Broker mode at the execution boundary: task B carrying task A's
    # approvalTicketSha (read from the store/ledger) must not spend.
    store = broker_env["store"]
    digest = "label:destructive file/disk removal"
    ticket = ticket_from(issue(broker_env, digest=digest))
    sw = {"id": "m1", "currentWave": 1, "waves": [{"tasks": [
        {"id": "t1", "role": "builder", "title": "rm", "status": "pending",
         "requiresApproval": True, "approvalReasons": ["destructive file/disk removal"]},
        {"id": "t2", "role": "builder", "title": "rm2", "status": "pending",
         "requiresApproval": True, "approvalReasons": ["destructive file/disk removal"],
         "approvalScope": "pre-run", "approved": True}]}]}
    (store / "m1.json").write_text(json.dumps(sw))
    rc, out = B.queen_approve(store, "m1", "t1", actor="operator", pre_run=True, ticket=ticket)
    assert rc == 0, out
    sw = json.loads((store / "m1.json").read_text())
    sha = sw["waves"][0]["tasks"][0]["approvalTicketSha"]
    sw["waves"][0]["tasks"][1]["approvalTicketSha"] = sha  # the copy attack
    (store / "m1.json").write_text(json.dumps(sw))
    assert B.queen_consume_approval(store, "m1", ["destructive file/disk removal"], "t2") is None
    assert B.queen_consume_approval(store, "m1", ["destructive file/disk removal"], "t1") == "t1"


def test_the_broker_ignores_a_caller_supplied_ledger_path(broker_env, tmp_path):
    ran = issue(broker_env, extra_env={"BORG_APPROVAL_LEDGER": str(broker_env["ledger"])})
    assert ran.returncode == 0, ran.stderr
    # payload.ledger is ignored: a decoy path in the request never appears.
    decoy = tmp_path / "decoy.jsonl"
    payload = {"action": "approve", "swarm": "m1", "task": "t1", "digest": "sha256:abc",
               "ledger": str(decoy)}
    env = dict(os.environ)
    env["BORG_APPROVAL_FIXED_NONCE"] = "9999999999999999999999"
    ran = subprocess.run([sys.executable, str(BROKER)],
                         input=json.dumps(payload) + "\n999999\n" + PASSPHRASE + "\n",
                         capture_output=True, text=True, env=env, timeout=30)
    assert ran.returncode == 0, ran.stderr
    assert not decoy.exists()


def test_resume_ticket_is_bound_to_reset_failures(broker_env):
    store = broker_env["store"]
    sw = {"id": "m1", "active": False, "halted": True, "failures": 9, "maxFailures": 4,
          "currentWave": 1, "waves": [{"tasks": []}]}
    (store / "m1.json").write_text(json.dumps(sw))
    ticket = ticket_from(issue(broker_env, action="resume", task="", digest="reset-failures:0",
                               nonce="5555555555555555555555"))
    rc, out = B.queen_resume(store, "m1", reset_failures=True, ticket=ticket)
    assert rc == 3 and "does not match" in out["reason"], out
    rc, out = B.queen_resume(store, "m1", reset_failures=False, ticket=ticket)
    assert rc == 3 and "circuit breaker" in out["reason"], out  # ticket spent-check passed, breaker refuses


def test_cli_ticket_from_broker_command(broker_env, monkeypatch):
    monkeypatch.setenv("BORG_APPROVAL_BROKER_CMD", f"{sys.executable} {BROKER}")
    ticket, problem = B._cli_approval_ticket("resume", "m1", None, "", broker_env["store"])
    # The subprocess has no fixed nonce and stdin prompts are pipes here:
    # in test-stdin mode the broker reads code/passphrase lines from the
    # payload pipe, which carries only the payload, so it must refuse
    # (fail-closed) rather than issue.
    assert ticket is None and problem, (ticket, problem)


# -- broker-owned consumption (root boundary single-use) -------------------

LABEL_REASON = "destructive file/disk removal"
LABEL_DIGEST = "label:" + LABEL_REASON


def _approved_task(broker_env, nonce="c0ffee00c0ffee00c0ffee01"):
    store = broker_env["store"]
    sw = {"id": "m1", "currentWave": 1, "waves": [{"tasks": [
        {"id": "t1", "role": "builder", "title": "rm", "status": "pending",
         "requiresApproval": True, "approvalReasons": [LABEL_REASON]}]}]}
    (store / "m1.json").write_text(json.dumps(sw))
    ticket = ticket_from(issue(broker_env, digest=LABEL_DIGEST, nonce=nonce))
    rc, out = B.queen_approve(store, "m1", "t1", actor="operator", pre_run=True, ticket=ticket)
    assert rc == 0, out
    return ticket


def _consume_payload(ticket):
    return {"sha": hashlib.sha256(json.dumps(ticket, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "action": "approve", "swarm": "m1", "task": "t1", "digest": LABEL_DIGEST}


def _broker_consume(payload, env_extra=None):
    run_env = dict(os.environ)
    if env_extra:
        run_env.update(env_extra)
    return subprocess.run([sys.executable, str(BROKER), "consume"],
                          input=json.dumps(payload) + "\n", capture_output=True, text=True,
                          env=run_env, timeout=30)


def test_boundary_consume_spends_the_marker_and_refuses_replay(broker_env):
    store = broker_env["store"]
    ticket = _approved_task(broker_env)
    assert B.queen_consume_approval(store, "m1", [LABEL_REASON], "t1") == "t1"
    markers = list((broker_env["tmp"] / "consumed").glob("*"))
    assert [m.name for m in markers] == [ticket["nonce"]]
    # Store rollback: reset the consumed flag; the broker marker refuses.
    sw = json.loads((store / "m1.json").read_text())
    sw["waves"][0]["tasks"][0]["approvedConsumed"] = False
    (store / "m1.json").write_text(json.dumps(sw))
    assert B.queen_consume_approval(store, "m1", [LABEL_REASON], "t1") is None


def test_spent_ledger_truncation_and_store_rollback_cannot_unconsume(broker_env):
    store = broker_env["store"]
    _approved_task(broker_env, nonce="c0ffee00c0ffee00c0ffee02")
    snapshot = (store / "m1.json").read_text()
    assert B.queen_consume_approval(store, "m1", [LABEL_REASON], "t1") == "t1"
    # Attacker controls the operator-writable store: truncate the local
    # spent ledger and roll the swarm file back to pre-consume state.
    spent = B._approval_spent_path(store)
    if spent.exists():
        spent.write_text("")
    (store / "m1.json").write_text(snapshot)
    assert B.queen_consume_approval(store, "m1", [LABEL_REASON], "t1") is None


def test_repeated_broker_consume_submission_is_refused(broker_env):
    ticket = _approved_task(broker_env, nonce="c0ffee00c0ffee00c0ffee03")
    payload = _consume_payload(ticket)
    first = _broker_consume(payload)
    assert first.returncode == 0 and json.loads(first.stdout)["ok"] is True, first.stderr
    second = _broker_consume(payload)
    assert second.returncode == 3 and "already consumed" in second.stderr, second.stderr


def test_cross_task_broker_consume_is_refused(broker_env):
    ticket = _approved_task(broker_env, nonce="c0ffee00c0ffee00c0ffee04")
    payload = _consume_payload(ticket) | {"task": "t2"}
    ran = _broker_consume(payload)
    assert ran.returncode == 3 and "binding mismatch" in ran.stderr, ran.stderr


def test_expired_ticket_can_never_consume(broker_env):
    store = broker_env["store"]
    ticket = _approved_task(broker_env, nonce="c0ffee00c0ffee00c0ffee05")
    entries = [json.loads(line) for line in broker_env["ledger"].read_text().splitlines()]
    for entry in entries:
        if entry.get("ticketSha256") == _consume_payload(ticket)["sha"]:
            entry["exp"] = int(time.time()) - 5
    broker_env["ledger"].write_text("".join(json.dumps(e) + "\n" for e in entries))
    payload = _consume_payload(ticket)
    ran = _broker_consume(payload)
    assert ran.returncode == 3 and "expired" in ran.stderr, ran.stderr
    assert B.queen_consume_approval(store, "m1", [LABEL_REASON], "t1") is None


def test_concurrent_broker_consume_is_atomic(broker_env):
    ticket = _approved_task(broker_env, nonce="c0ffee00c0ffee00c0ffee06")
    payload = _consume_payload(ticket)
    procs = [subprocess.Popen([sys.executable, str(BROKER), "consume"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              env=dict(os.environ))
             for _ in range(8)]
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    start = Barrier(len(procs))
    request = json.dumps(payload) + "\n"

    def consume(proc):
        start.wait(timeout=10)
        proc.communicate(request, timeout=30)
        return proc.returncode

    try:
        with ThreadPoolExecutor(max_workers=len(procs)) as pool:
            results = list(pool.map(consume, procs))
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    assert results.count(0) == 1, results
    assert results.count(3) == 7, results


def test_resume_ticket_cannot_replay_after_spent_truncation(broker_env):
    store = broker_env["store"]
    sw = {"id": "m1", "active": False, "halted": True, "failures": 9, "maxFailures": 4,
          "currentWave": 1, "waves": [{"tasks": []}]}
    (store / "m1.json").write_text(json.dumps(sw))
    ticket = ticket_from(issue(broker_env, action="resume", task="", digest="reset-failures:1",
                               nonce="c0ffee00c0ffee00c0ffee08"))
    rc, out = B.queen_resume(store, "m1", reset_failures=True, ticket=ticket)
    assert rc == 0, out
    spent = B._approval_spent_path(store)
    if spent.exists():
        spent.write_text("")
    rc, out = B.queen_resume(store, "m1", reset_failures=True, ticket=ticket)
    assert rc == 3 and "broker" in out["reason"], out


def test_fake_env_broker_cmd_cannot_attest_consumption_when_root_config_present(broker_env, monkeypatch, tmp_path):
    # A present (here: untrusted, operator-owned) root config makes the
    # verifiers ignore BORG_APPROVAL_BROKER_CMD entirely: a fake helper
    # printing {"ok": true} in the attacker-controlled env must not
    # attest consumption, or store rollback would replay the ticket.
    cfg = tmp_path / "approval-broker.json"
    cfg.write_text('{"requireApprovalBroker": true}')
    monkeypatch.setattr(B, "_ROOT_BROKER_CONFIG", str(cfg))
    fake = tmp_path / "fakeconsume"
    fake.write_text("#!/bin/sh\necho '{\"ok\": true}'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("BORG_APPROVAL_BROKER_CMD", str(fake))
    assert B._broker_cmd() is None
    store = broker_env["store"]
    ticket = _approved_task(broker_env, nonce="c0ffee00c0ffee00c0ffee09")
    assert B.queen_consume_approval(store, "m1", [LABEL_REASON], "t1") is None
    assert not (broker_env["tmp"] / "consumed" / ticket["nonce"]).exists()


VECTORS = json.loads((Path(__file__).parent / "fixtures" / "broker-policy.json").read_text())


@pytest.mark.parametrize("vector", VECTORS, ids=lambda v: json.dumps(v["policy"]))
def test_broker_policy_vectors_match_the_omp_reader(vector, monkeypatch, tmp_path):
    monkeypatch.delenv("BORG_REQUIRE_APPROVAL_BROKER", raising=False)
    store = tmp_path / "swarms"
    store.mkdir()
    if isinstance(vector["policy"], dict):  # any other root policy never gets past _root_broker_config
        monkeypatch.setattr(B, "_root_broker_config", lambda: (True, vector["policy"]))
        assert B._approval_broker_required(store) is vector["root"]
    monkeypatch.setattr(B, "_root_broker_config", lambda: (False, {}))
    (tmp_path / "borg-settings.json").write_text(json.dumps(vector["policy"]))
    assert B._approval_broker_required(store) is vector["settings"]


def test_recover_run_reports_a_refused_mission_as_refused(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(B, "queen_recover", lambda _store: ["m1", "m2"])
    monkeypatch.setattr(B, "_cli_approval_ticket",
                        lambda _a, sid, *_: (None, "no ticket" if sid == "m2" else ""))
    monkeypatch.setattr(B, "queen_run", lambda _s, sid, **_k: (0, {"ok": True, "id": sid}))
    monkeypatch.setattr(B, "_cli_layout", lambda: None)
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True, raising=False)
    rc = B._queen_command(SimpleNamespace(sw_cmd="recover", run=True), tmp_path)
    out = json.loads(capsys.readouterr().out)
    assert rc == 3 and out["ok"] is False and "m2" in out["reason"]
    assert out["runs"]["m1"]["ok"] is True and out["runs"]["m2"]["refused"] is True


@pytest.mark.parametrize("value", ["null", "[]", "0", "false", '"x"', "{"])
def test_a_ticket_that_is_no_object_is_a_problem_not_an_absent_broker(value, monkeypatch, tmp_path):
    monkeypatch.setenv("BORG_REQUIRE_APPROVAL_BROKER", "1")
    monkeypatch.setenv("BORG_APPROVAL_TICKET", value)
    ticket, problem = B._cli_approval_ticket("recover-run", "m1", None, "", tmp_path / "swarms")
    assert ticket is None and problem


def test_recover_run_with_a_null_ticket_starts_nothing_and_stays_recoverable(monkeypatch, tmp_path, capsys):
    store = tmp_path / "swarms"
    store.mkdir()
    (store / "m1.json").write_text(json.dumps({"id": "m1", "active": True, "parked": True, "waves": []}))
    monkeypatch.setenv("BORG_REQUIRE_APPROVAL_BROKER", "1")
    monkeypatch.setenv("BORG_APPROVAL_TICKET", "null")
    monkeypatch.setattr(B, "queen_run", lambda *_a, **_k: pytest.fail("drones were started"))
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True, raising=False)
    rc = B._queen_command(SimpleNamespace(sw_cmd="recover", run=True), store)
    assert rc == 3 and json.loads(capsys.readouterr().out)["refused"] is True
    assert B.queen_recover(store) == ["m1"]


@pytest.mark.parametrize("content", [b'{"requireApprovalBroker": false, "x": NaN}', b'{"x": "\xff"}',
                                     b'\xef\xbb\xbf{}', "dangling", "loop"])
def test_unreadable_broker_settings_require_the_broker(content, monkeypatch, tmp_path):
    monkeypatch.delenv("BORG_REQUIRE_APPROVAL_BROKER", raising=False)
    monkeypatch.setattr(B, "_root_broker_config", lambda: (False, {}))
    settings = tmp_path / "borg-settings.json"
    if isinstance(content, bytes):
        settings.write_bytes(content)
    else:
        settings.symlink_to(settings if content == "loop" else tmp_path / "nowhere")
    assert B._approval_broker_required(tmp_path / "swarms") is True


def test_precreated_marker_from_interruption_counts_as_consumed(broker_env):
    ticket = _approved_task(broker_env, nonce="c0ffee00c0ffee00c0ffee07")
    consumed = broker_env["tmp"] / "consumed"
    consumed.mkdir(parents=True, exist_ok=True)
    (consumed / ticket["nonce"]).write_text("")  # interrupted right after create
    ran = _broker_consume(_consume_payload(ticket))
    assert ran.returncode == 3 and "already consumed" in ran.stderr, ran.stderr
    assert B.queen_consume_approval(broker_env["store"], "m1", [LABEL_REASON], "t1") is None


def test_restarting_an_interrupted_mission_spends_a_recover_run_ticket(broker_env, monkeypatch):
    """The kernel asks for the ticket itself, whichever front end calls it."""
    store = broker_env["store"]
    monkeypatch.setenv("BORG_REQUIRE_APPROVAL_BROKER", "1")
    parked = {"id": "m1", "active": True, "parked": {"at": "x", "reason": "x"}, "waves": []}
    (store / "m1.json").write_text(json.dumps(parked))
    other = ticket_from(issue(broker_env, action="resume", task=None, digest="reset-failures:0",
                              nonce="c0ffee00c0ffee00c0ffee21"))
    for ticket in (None, other):
        rc, out = B.queen_run(store, "m1", restart=True, ticket=ticket)
        assert rc == 3 and out["refused"], out
        assert json.loads((store / "m1.json").read_text())["parked"]
    good = ticket_from(issue(broker_env, action="recover-run", task=None, digest="",
                             nonce="c0ffee00c0ffee00c0ffee22"))
    assert B.queen_run(store, "m1", ticket=good)[0] == 3  # a ticket is no restart request
    assert B.queen_run(store, "m1", restart=True, ticket=good)[0] == 0
    (store / "m1.json").write_text(json.dumps(parked))
    rc, out = B.queen_run(store, "m1", restart=True, ticket=good)
    assert rc == 3 and "spent" in out["reason"], out
