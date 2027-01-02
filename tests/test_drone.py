"""Drone executor (harness/drone.py): role-scoped tools, workspace
confinement, execution-boundary authorization with single-use approvals,
credential hygiene, provider-reported usage, and an end-to-end mission
driven by the standalone Queen through real `unimatrix drone` subprocesses
against a synthetic loopback provider (simulation, not a live model)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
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


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for k in ("UNIMATRIX_ROOT", "UNIMATRIX_VAULT", "UNIMATRIX_DB", "COLLECTIVE_ROOT", "COLLECTIVE_VAULT",
              "COLLECTIVE_DB", "BORG_DRONE_CMD"):
        monkeypatch.delenv(k, raising=False)
    root = tmp_path / "root"
    (root / "index").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "outside.txt").write_text("outside")
    monkeypatch.setenv("UNIMATRIX_ROOT", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("UNIMATRIX_API_KEY", KEY)
    monkeypatch.setenv("UNIMATRIX_MODEL", "synthetic/model-a")
    return {"root": root, "work": work, "tmp": tmp_path, "store": root / "index" / "swarms"}


def run(ws, prompt, role="builder", fake=None, **kw):
    provider = Provider(base_url=fake.base_url) if fake else None
    result = ws["tmp"] / "result.json"
    code = D.run_drone(prompt, role, ws["work"], root=ws["root"], result_path=str(result),
                       provider=provider, label="synthetic/model-a", **kw)
    return code, json.loads(result.read_text())


def test_builder_writes_inside_workspace_and_reports_provider_usage(ws):
    with FakeProvider() as fake:
        code, res = run(ws, "WRITE the greeting", fake=fake)
    assert code == D.EXIT_DONE, res
    assert (ws["work"] / "hello.txt").read_text() == "assimilated\n"
    assert res["usage"]["promptTokens"] == 240 and res["usage"]["completionTokens"] == 60
    assert res["usage"]["costUsd"] == pytest.approx(0.001)
    assert res["executor"] == "unimatrix" and res["summary"].startswith("SUMMARY")
    # System prompt is sent on every call (stable, cache-friendly prefix).
    assert all(r["messages"][0]["role"] == "system" for r in fake.requests)


def test_retry_accounts_only_the_new_dispatch(ws):
    with FakeProvider() as fake:
        for _ in range(2):
            code, result = run(ws, "WRITE the greeting", fake=fake, swarm="s", task="same")
            assert code == D.EXIT_DONE
            assert result["usage"]["promptTokens"] == 240
            assert result["usage"]["costUsd"] == pytest.approx(0.001)


def test_a_reading_job_nobody_reviews_gets_no_shell(ws):
    wave = {"waves": [{"tasks": [{"id": "r1", "role": "gatherer", "title": "look"}]}]}
    for origin, shell in (("queen-drone", False), ("unimatrix", True)):
        code, made = B.queen_deploy(ws["store"], "look", cwd=str(ws["work"]), plan=wave, origin=origin)
        assert code == 0, made
        start_task(ws, made["id"], "r1")
        with FakeProvider() as fake:
            run(ws, "look", role="gatherer", fake=fake, store=ws["store"], swarm=made["id"], task="r1")
            tools = {t["function"]["name"] for t in fake.requests[0]["tools"]}
        assert ("run_command" in tools) is shell and "read_file" in tools


def test_read_only_roles_get_no_write_tools(ws):
    with FakeProvider() as fake:
        code, res = run(ws, "WRITE the greeting", role="auditor", fake=fake)
        tools = {t["function"]["name"] for t in fake.requests[0]["tools"]}
    assert "write_file" not in tools and "replace_in_file" not in tools and "run_command" in tools
    assert not (ws["work"] / "hello.txt").exists()


def test_workspace_escape_is_refused(ws):
    with FakeProvider() as fake:
        code, res = run(ws, "ESCAPE please", role="gatherer", fake=fake)
    assert "escapes the drone workspace" in res["summary"]


def test_gated_command_blocks_with_exit_75_and_never_runs(ws):
    (ws["work"] / "build").mkdir()
    with FakeProvider() as fake:
        code, res = run(ws, "REMOVE the build dir", fake=fake)
    assert code == D.EXIT_BLOCKED
    assert res["blocked"] == ["destructive file/disk removal"]
    assert (ws["work"] / "build").is_dir()


def start_task(ws, sid, tid):
    """The state a dispatch leaves behind before it starts the drone."""
    path = ws["store"] / f"{sid}.json"
    sw = json.loads(path.read_text())
    next(t for w in sw["waves"] for t in w["tasks"] if t["id"] == tid)["status"] = "running"
    path.write_text(json.dumps(sw))


def test_human_approval_is_spent_once_at_the_boundary(ws):
    (ws["work"] / "build").mkdir()
    # A plan's own approvalReasons are ignored; the staging gate infers them
    # from the task text, so the human sees what the approval covers.
    plan = {"waves": [{"name": "W", "tasks": [{"id": "rm", "role": "builder", "title": "rm -rf build",
                                               "approvalReasons": ["remote git push"]}]}]}
    rc, out = B.queen_deploy(ws["store"], "g", cwd=str(ws["work"]), plan=plan, new=True)
    sid = out["id"]
    staged = json.loads((ws["store"] / f"{sid}.json").read_text())["waves"][0]["tasks"][0]
    assert staged["approvalReasons"] == ["destructive file/disk removal"]
    assert B.queen_approve(ws["store"], sid, "rm", actor="test-human", pre_run=True)[0] == 0
    start_task(ws, sid, "rm")
    with FakeProvider() as fake:
        code, res = run(ws, "REMOVE the build dir", fake=fake, store=ws["store"], swarm=sid, task="rm")
    assert code == D.EXIT_DONE, res
    assert not (ws["work"] / "build").exists()
    task = json.loads((ws["store"] / f"{sid}.json").read_text())["waves"][0]["tasks"][0]
    assert task["approvedConsumed"] is True
    (ws["work"] / "build").mkdir()
    with FakeProvider() as fake:
        code, _ = run(ws, "REMOVE the build dir", fake=fake, store=ws["store"], swarm=sid, task="rm")
    assert code == D.EXIT_BLOCKED  # single use


def test_child_commands_never_see_credentials(ws, monkeypatch):
    monkeypatch.setenv("SOME_SERVICE_TOKEN", "tok-should-not-leak")
    monkeypatch.setenv("APP_STORE_URL", "postgres://synthetic:pw-should-not-leak@db.invalid/x")
    monkeypatch.setenv("TEAM_WEBHOOK_URL", "https://hooks.invalid/synthetic-hook-should-not-leak")
    with FakeProvider() as fake:
        code, res = run(ws, "ENV dump", fake=fake)
        tool_msgs = [m for r in fake.requests for m in r["messages"] if m.get("role") == "tool"]
    text = json.dumps(tool_msgs)
    assert KEY not in text and "tok-should-not-leak" not in text
    assert "pw-should-not-leak" not in text and "synthetic-hook-should-not-leak" not in text
    assert "BORG_DRONE=1" in text


def test_credential_files_and_flagged_content_never_reach_the_model(ws):
    (ws["work"] / ".env").write_text("X=1")
    ctx = D.DroneContext(B, ws["work"], "builder", None, None)
    with pytest.raises(PermissionError):
        ctx.resolve(".env")
    with pytest.raises(PermissionError):
        ctx.resolve(".git/config", write=True)
    secret = "password" + ": " + "hunter2" + "-synthetic"
    assert "withheld" in ctx.scrub(f"line\n{secret}\n", "x")


def test_training_enabled_models_are_refused(ws, monkeypatch):
    from harness import router
    monkeypatch.setattr(router, "is_training_model", lambda m: True)
    with pytest.raises(D.ProviderConfigError):
        D.select_provider("builder")


def test_queen_drives_real_drone_subprocesses_end_to_end(ws, monkeypatch):
    """Simulated qualification: the standalone Queen dispatches three waves of
    real `unimatrix drone` subprocesses against the synthetic provider."""
    plan = {"waves": [
        {"name": "Recon", "tasks": [{"id": "g1", "role": "gatherer", "title": "list files"}]},
        {"name": "Build", "tasks": [{"id": "b1", "role": "builder", "title": "WRITE hello.txt"}]},
        {"name": "Audit", "tasks": [{"id": "a1", "role": "auditor", "title": "audit hello.txt"}]}]}
    with FakeProvider() as fake:
        monkeypatch.setenv("UNIMATRIX_BASE_URL", fake.base_url)
        rc, out = B.queen_deploy(ws["store"], "synthetic mission", cwd=str(ws["work"]), plan=plan, new=True,
                                 executor="unimatrix")
        sid = out["id"]
        rc, out = B.queen_run(ws["store"], sid, timeout=120)
    sw = json.loads((ws["store"] / f"{sid}.json").read_text())
    tasks = {t["id"]: t for w in sw["waves"] for t in w["tasks"]}
    assert rc == 0, (out, tasks)
    assert all(t["status"] == "done" for t in tasks.values()), tasks
    assert (ws["work"] / "hello.txt").read_text() == "assimilated\n"
    assert tasks["a1"]["executor"] == "unimatrix" and "assimilated" in tasks["a1"]["result"]
    assert sw["usage"]["reported"] == 3 and sw["usage"]["costUsd"] == pytest.approx(0.003)
    assert not sw["active"] and sw["lastCheckpoint"].startswith("All waves complete; verified")


def test_blocked_command_is_recorded_for_the_human(ws):
    (ws["work"] / "build").mkdir()
    plan = {"waves": [{"name": "W", "tasks": [{"id": "c", "role": "builder", "title": "tidy up"}]}]}
    rc, out = B.queen_deploy(ws["store"], "g", cwd=str(ws["work"]), plan=plan, new=True)
    sid = out["id"]
    start_task(ws, sid, "c")
    with FakeProvider() as fake:
        code, res = run(ws, "REMOVE the build dir", fake=fake, store=ws["store"], swarm=sid, task="c")
    assert code == D.EXIT_BLOCKED
    assert res["blockedCommand"] and "rm" in res["blockedCommand"]
