"""Round 4 (fix/round4-final): the last cheap leftovers of the Sentinel
execution-boundary classifier and of the swarm lifecycle (Python side; the
TypeScript side is tests/test_sentinel_round4.mjs). Both are pinned to the
round4 section of tests/fixtures/classifier-boundary.json."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness.memory import load_brain_module  # noqa: E402

B = load_brain_module()
ROUND4 = json.loads((REPO / "tests" / "fixtures" / "classifier-boundary.json").read_text()).get("round4", {})

_CASES = [(cat, c) for cat, v in sorted(ROUND4.items()) if cat != "note" for c in v["gated"]]
_OPEN = [(cat, c) for cat, v in sorted(ROUND4.items()) if cat != "note" for c in v["open"]]


def _flagged(cat, cmd):
    r = B.sentinel_authorize_command(cmd)
    return B.SENTINEL_SELF_GRANT in r if cat.startswith("self_grant") else bool(r)


@pytest.mark.parametrize("cat,cmd", _CASES)
def test_round4_gated_cases_need_a_human(cat, cmd):
    assert _flagged(cat, cmd), (cat, cmd)


@pytest.mark.parametrize("cat,cmd", _OPEN)
def test_round4_near_misses_stay_ungated(cat, cmd):
    assert not _flagged(cat, cmd), (cat, cmd, B.sentinel_authorize_command(cmd))


# -- finding 5: what an approval shows cannot hide or disguise part of itself --

HIDDEN = ["\u115f", "\u1160", "\u3164", "\uffa0", "\u2800", "\u034f", "\u00a0", "\u2007", "\u202f", "\u3000", "\u1680",
          "\ufe0f", "\U000e0041", "\U000e0100", "\u180e", "\u200b", "\u2066"]


@pytest.mark.parametrize("ch", HIDDEN)
def test_round4_terminal_safe_escapes_blanks_fillers_and_ignorables(ch):
    text, escaped = B.terminal_safe(f"rm -rf build{ch}/x")
    assert escaped and ch not in text, (hex(ord(ch)), text)
    assert f"\\u{ord(ch):04x}" in text or f"\\U{ord(ch):08x}" in text or f"\\x{ord(ch):02x}" in text


def test_round4_terminal_safe_combining_marks_need_a_base_and_overlays_always_show():
    # A mark with nothing to sit on (start, after a blank) and an overlay mark
    # (a\u0338 can pass for another letter) are escaped.
    for s in ["\u0338rm", "rm \u0301x", "a\u0338", "x \u20d2"]:
        text, escaped = B.terminal_safe(s)
        assert escaped, repr(s)
    # Ordinary accents are text: precomposed, decomposed on a letter, stacked.
    for s in ["caf\u00e9", "cafe\u0301", "e\u0323\u0302", "na\u00efve", "plain ascii $HOME", "back\\slash"]:
        assert B.terminal_safe(s) == (s, False), repr(s)


def test_round4_repository_approval_shows_its_path_escaped(tmp_path, monkeypatch, capsys):
    store = tmp_path / "swarms"
    store.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    rc, out = B.queen_deploy(store, "read a repo", cwd=str(ws), new=True,
                             plan={"waves": [{"tasks": [{"id": "b1", "role": "builder", "title": "x"}]}]})
    sid = out["id"]
    with B._SwarmLock(store):
        sw = B._load_swarm(store, sid)
        sw["repositories"] = [{"name": "other", "path": "/srv/ok\u2800\u3164\x1b[2K/evil", "granted": False}]
        B._save_swarm(store, sw)
    monkeypatch.setenv("BORG_SWARM_DIR", str(store))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": "no")
    B.main(["swarm", "approve", sid, "repo:other"])
    err = capsys.readouterr().err
    assert "Let the drones of this mission read" in err
    assert "\u2800" not in err and "\u3164" not in err and "\x1b" not in err, repr(err)
    assert "\\u2800" in err and "\\x1b" in err


# -- finding 3: a drone's children that cleared their environment are reaped --

def _group(pgid):
    out = []
    for e in os.listdir("/proc"):
        if e.isdigit():
            try:
                f = Path(f"/proc/{e}/stat").read_text().rsplit(")", 1)[1].split()
            except OSError:
                continue
            if f[3] == str(pgid) and f[0] != "Z":
                out.append(int(e))
    return out


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
def test_round4_reaper_ends_children_that_cleared_their_environment():
    mark = "sw/t1/" + os.urandom(8).hex()
    env = dict(os.environ, BORG_DRONE_MARK=mark)
    p = subprocess.Popen(["sh", "-c", "sleep 61 & env -u BORG_DRONE_MARK sleep 62 & env -i sleep 63 & sleep 0.3"],
                         env=env, start_new_session=True)
    ident = dict(B._process_identity(p.pid), pgid=os.getpgid(p.pid), mark=mark)
    p.wait()
    time.sleep(0.2)
    left = _group(ident["pgid"])
    try:
        assert len(left) == 3, left
        B._reap_orphan_drone({"status": "running", "drone": ident})
        time.sleep(0.3)
        assert _group(ident["pgid"]) == []
    finally:
        for pid in left:
            try:
                os.kill(pid, 9)
            except OSError:
                pass


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
def test_round4_reaper_spares_a_group_with_no_marked_member():
    # The leader is gone and no member carries the mark: the group id may be a
    # reused number, so nothing in it is signalled (pid-reuse protection).
    p = subprocess.Popen(["sh", "-c", "env -i sleep 64 & sleep 0.3"], start_new_session=True)
    ident = dict(B._process_identity(p.pid), pgid=os.getpgid(p.pid), mark="sw/t1/" + os.urandom(8).hex())
    p.wait()
    time.sleep(0.2)
    left = _group(ident["pgid"])
    try:
        assert len(left) == 1, left
        B._reap_orphan_drone({"status": "running", "drone": ident})
        time.sleep(0.3)
        assert _group(ident["pgid"]) == left
    finally:
        for pid in left:
            try:
                os.kill(pid, 9)
            except OSError:
                pass


# -- finding 4: a stop holds the workspaces inside and around the stopped one --

def test_round4_a_stop_holds_nested_workspaces_for_cli_deploy_and_the_queen(tmp_path):
    store = tmp_path / "s"
    store.mkdir()
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    rc, out = B.queen_deploy(store, "g", cwd=str(ws), new=True, origin="brain-cli")
    sid = out["id"]
    B.queen_stop(store, sid, "stopped by operator")
    env = dict(os.environ, BORG_SWARM_DIR=str(store), BRAIN_NO_METRICS="1")
    env.pop("BORG_DRONE", None)
    for cwd in (ws, ws / "sub", tmp_path):
        r = subprocess.run([sys.executable, str(REPO / "brain" / "brain.py"), "swarm", "deploy", "g2", "--cwd", str(cwd),
                            "--new"], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        assert r.returncode == 3 and '"refused": true' in r.stdout, (cwd, r.stdout, r.stderr)
    held = B._load_swarm(store, sid)
    assert held.get("halted") and not held.get("active")
    plan = {"waves": [{"tasks": [{"id": "b1", "role": "builder", "title": "edit"}]}]}
    why, _ = B.queen_hold(store, str(ws / "sub"))
    assert why and sid in why
    rc, out = B.queen_deploy(store, "g3", cwd=str(ws / "sub" / "x"), plan=plan, new=True, origin="queen")
    assert rc != 0 and sid in str(out.get("reason")), out
    # A workspace beside it is not held.
    assert B.queen_hold(store, str(tmp_path / "other"))[0] is None
    r = subprocess.run([sys.executable, str(REPO / "brain" / "brain.py"), "swarm", "deploy", "g4", "--cwd",
                        str(tmp_path / "other"), "--new"], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, (r.stdout, r.stderr)
