"""Regression tests for human approvals (Python side) of
fix/sentinel-approvals: an approval covers only the command the human was
shown (audit A-5, C), the Queen keeps that command from the drone's result,
and a dispatch never carries an approval to a new brief (A-5)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from fake_provider import FakeProvider  # noqa: E402
from harness import drone as D  # noqa: E402
from harness.memory import load_brain_module  # noqa: E402
from harness.provider import Provider  # noqa: E402

B = load_brain_module()
KEY = "sk-" + "synthetic-test-key-0000"
REMOVAL = "destructive file/disk removal"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for k in ("UNIMATRIX_ROOT", "UNIMATRIX_VAULT", "UNIMATRIX_DB", "COLLECTIVE_ROOT", "COLLECTIVE_VAULT",
              "COLLECTIVE_DB", "BORG_DRONE_CMD"):
        monkeypatch.delenv(k, raising=False)
    root = tmp_path / "root"
    (root / "index").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("UNIMATRIX_ROOT", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("UNIMATRIX_API_KEY", KEY)
    monkeypatch.setenv("UNIMATRIX_MODEL", "synthetic/model-a")
    return {"root": root, "work": work, "tmp": tmp_path, "store": root / "index" / "swarms"}


# -- approvals bound to what the human saw -------------------------------------

def _store(tmp_path, task):
    store = tmp_path / "store"
    store.mkdir()
    sw = {"id": "m1", "currentWave": 1, "waves": [{"tasks": [{"id": "t1", "status": "running", **task}]}]}
    (store / "m1.json").write_text(json.dumps(sw))
    return store


@pytest.mark.parametrize("shown,run", [("git push origin feature/docs", "git push origin HEAD:main"),
                                       ("rm -rf build", "rm -rf src")])
def test_an_approval_covers_only_the_command_the_human_saw(tmp_path, shown, run):
    labels = B.sentinel_authorize_command(shown)
    assert sorted(labels) == sorted(B.sentinel_authorize_command(run))  # same labels: matching by label alone fails
    store = _store(tmp_path, {"requiresApproval": True, "approved": True, "approvalReasons": labels,
                              "blockedCommand": shown})
    ctx = D.DroneContext(B, tmp_path, "builder", store, "m1", task="t1")
    with pytest.raises(D.DroneBlocked):
        ctx.authorize(run)
    assert not json.loads((store / "m1.json").read_text())["waves"][0]["tasks"][0].get("approvedConsumed")
    ctx2 = D.DroneContext(B, tmp_path, "builder", store, "m1", task="t1")
    ctx2.authorize(shown.replace(" ", "  "))  # the approved command, whitespace aside
    assert ctx2.approvals_spent == [{"task": "t1", "reasons": labels}]


def test_digest_binding_covers_a_command_longer_than_what_is_shown(tmp_path):
    long_cmd = "rm -rf build " + " ".join(f"f{i}" for i in range(200))
    store = _store(tmp_path, {"requiresApproval": True, "approved": True, "approvalReasons": [REMOVAL],
                              "blockedCommand": long_cmd[:500], "blockedCommandDigest": B.sentinel_command_digest(long_cmd)})
    with pytest.raises(D.DroneBlocked):
        D.DroneContext(B, tmp_path, "builder", store, "m1", task="t1").authorize(long_cmd[:500])
    D.DroneContext(B, tmp_path, "builder", store, "m1", task="t1").authorize(long_cmd)


def test_a_task_approved_before_it_ran_keeps_label_matching():
    sw = {"currentWave": 1, "waves": [{"tasks": [{"id": "t", "requiresApproval": True, "approved": True,
                                                  "approvalScope": "pre-run",
                                                  "approvalReasons": [REMOVAL]}]}]}
    assert B.sentinel_consume_approval(sw, [REMOVAL], "t", "rm -rf anything")["id"] == "t"


def test_a_label_only_approval_without_recorded_scope_covers_nothing():
    # Legacy approvals recorded before explicit scope existed, and any
    # approval written straight into the store, must not cover by label.
    sw = {"currentWave": 1, "waves": [{"tasks": [{"id": "t", "requiresApproval": True, "approved": True,
                                                  "approvalReasons": [REMOVAL]}]}]}
    assert B.sentinel_consume_approval(sw, [REMOVAL], "t", "rm -rf anything") is None


def test_whitespace_inside_quotes_is_part_of_the_approved_command():
    one = B.sentinel_command_digest('rm -rf "build dir"')
    two = B.sentinel_command_digest('rm -rf "build  dir"')
    assert one != two
    assert B.sentinel_command_digest("rm  -rf   'build  dir'") != B.sentinel_command_digest("rm -rf 'build dir'")
    # Outside quotes, spacing is still insignificant.
    assert B.sentinel_command_digest("rm  -rf\tbuild") == B.sentinel_command_digest("rm -rf build")
    assert B.sentinel_normalize_command('echo "a  b"  c') == 'echo "a  b" c'
    assert B.sentinel_normalize_command("echo 'a  b'\tc") == "echo 'a  b' c"
    assert B.sentinel_normalize_command('echo "a \\"  b"') == 'echo "a \\"  b"'


def test_the_blocked_command_reaches_the_task_the_human_approves(ws):
    """The native executor's result carried blockedCommand, but the Queen did
    not keep it, so the human saw no command and nothing bound the approval."""
    (ws["work"] / "build").mkdir()
    plan = {"waves": [{"name": "W", "tasks": [{"id": "c", "role": "builder", "title": "tidy up"}]}]}
    sid = B.queen_deploy(ws["store"], "g", cwd=str(ws["work"]), plan=plan, new=True)[1]["id"]
    path = ws["store"] / f"{sid}.json"
    sw = json.loads(path.read_text())
    sw["waves"][0]["tasks"][0]["status"] = "running"
    path.write_text(json.dumps(sw))
    result = ws["tmp"] / "result.json"
    with FakeProvider() as fake:
        code = D.run_drone("REMOVE the build dir", "builder", ws["work"], root=ws["root"], result_path=str(result),
                           provider=Provider(base_url=fake.base_url), label="synthetic/model-a",
                           store=ws["store"], swarm=sid, task="c")
    assert code == D.EXIT_BLOCKED
    kept = B._read_drone_result(str(result), native=True)
    sw = json.loads(path.read_text())
    B._queen_settle(sw, "c", "cancelled", "blocked", kept)
    task = sw["waves"][0]["tasks"][0]
    assert task["blockedCommand"] == "rm -rf ./build"
    assert task["blockedCommandDigest"] == B.sentinel_command_digest("rm -rf ./build")
    task.update(requiresApproval=True, approved=True, approvalReasons=[REMOVAL], status="running")
    assert B.sentinel_consume_approval(sw, [REMOVAL], "c", "rm -rf ./src") is None
    assert B.sentinel_consume_approval(sw, [REMOVAL], "c", "rm -rf ./build")["id"] == "c"


def test_an_executor_digest_is_not_taken_over_a_whole_shown_command():
    task = {"id": "t", "status": "running"}
    forged = B.sentinel_command_digest("git push origin HEAD:main")
    B._queen_record_result({"usage": {}}, task, {"blockedCommand": "git push origin feature",
                                                 "blockedCommandDigest": forged}, {})
    assert task["blockedCommandDigest"] == B.sentinel_command_digest("git push origin feature")


def test_dispatch_refuses_to_carry_an_approval_to_a_new_brief(ws, monkeypatch):
    # Were the dispatch let through, a do-nothing executor runs (never a provider).
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} -c pass {{prompt}} {{result}}")
    rc, out = B.queen_deploy(ws["store"], "g", cwd=str(ws["work"]), new=True, plan={"waves": [{"tasks": [
        {"id": "t1", "role": "builder", "title": "git push origin feature/docs",
         "prompt": "Run exactly: git push origin feature/docs"}]}]})
    sid = out["id"]
    assert B.queen_approve(ws["store"], sid, "t1", actor="web", pre_run=True)[0] == 0
    rc, r = B.queen_dispatch(ws["store"], sid, agent="builder", task_text="Run exactly: git push origin HEAD:main")
    assert rc == 3 and r.get("refused"), r
    t = json.loads((ws["store"] / f"{sid}.json").read_text())["waves"][0]["tasks"][0]
    assert t["prompt"] == "Run exactly: git push origin feature/docs" and t["status"] == "pending"


def test_command_digest_matches_node(tmp_path):
    cmds = ["rm -rf build", "rm  -rf\tbuild \n", 'git push origin "bü ild"', "a\r\nb", "x\ud800y"]
    script = tmp_path / "d.mjs"
    script.write_text(
        "import { createHash } from 'node:crypto';\n"
        f"import {{ normalizeApprovedCommand }} from '{(REPO / 'omp-extension' / 'borg' / 'router.ts').as_uri()}';\n"
        "const cmds = JSON.parse(process.argv[2]);\n"
        "console.log(JSON.stringify(cmds.map(c => 'sha256:' + createHash('sha256')"
        ".update(normalizeApprovedCommand(c), 'utf8').digest('hex'))));\n")
    out = subprocess.run(["node", str(script), json.dumps(cmds)], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == [B.sentinel_command_digest(c) for c in cmds]
