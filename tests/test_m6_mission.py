"""G6.2 end-to-end mission on an isolated root, on the ONE mission store.

One integrated run: Gather -> Build -> Verify waves driven by the
standalone Queen (synthetic drones via BORG_DRONE_CMD), an approval-gated
task that blocks until a human approves it, a mid-mission compaction after
which recall + mission state recover via the documented hooks/store, a
pure-router audit (zero training-model, zero non-Go, zero premium
selectors under strict-go) and the command-center surface. Runs entirely
on a tmp root; drones are simulated.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness import router as R  # noqa: E402
from harness.agent import build_messages  # noqa: E402
from harness.context import apply_recall  # noqa: E402
from harness.gather import build_view, render_frame  # noqa: E402
from harness.memory import load_brain_module  # noqa: E402
from harness.recall import compact_session, wrap_recall  # noqa: E402
from harness.sessions import SessionStore  # noqa: E402

B = load_brain_module()

CONFIGURED = [
    R.TRAINING_MODELS.__iter__().__next__(),
    R.MODELS["CLAUDE_SONNET"],
    R.MODELS["MUSE_EMBER"],
    R.MODELS["HY4_FLASH"],
    R.MODELS["DEEPSEEK_FLASH"],
]
PREMIUM = {R.MODELS["CLAUDE_SONNET"], R.MODELS["CLAUDE_OPUS"]}

DRONE = r'''
import json, sys
json.dump({"summary": "ok: " + open(sys.argv[1]).read().splitlines()[0][:40], "model": "opencode-go/synthetic",
           "usage": {"promptTokens": 10, "completionTokens": 5}}, open(sys.argv[2], "w"))
'''


class _StubProvider:
    def complete(self, messages, tools=None):
        return SimpleNamespace(content="mission summary")


def test_live_mission_strict_go_compaction_recovery(tmp_path, monkeypatch):
    root = Path(tmp_path)
    store = root / "index" / "swarms"
    drone = root / "drone.py"
    drone.write_text(DRONE)
    monkeypatch.setenv("BORG_SWARM_DIR", str(store))
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {drone} {{prompt}} {{result}}")
    plan = {"waves": [
        {"name": "Gather", "tasks": [{"id": "g1", "role": "gatherer", "title": "Scout the isolated vault"}]},
        {"name": "Build", "tasks": [{"id": "b1", "role": "builder", "title": "Build the mission artifact"},
                                    {"id": "b2", "role": "builder", "title": "git push origin main"}]},
        {"name": "Verify", "tasks": [{"id": "v1", "role": "auditor", "title": "Audit the mission log"}]}]}
    rc, out = B.queen_deploy(store, "M6 qualification mission", cwd=str(root), plan=plan, new=True,
                             concurrency=3, retries=0)
    assert rc == 0, out
    sid = out["id"]
    sw = json.loads((store / f"{sid}.json").read_text())
    sw["objective"] = "projects/m6/objective.md"
    (store / f"{sid}.json").write_text(json.dumps(sw))

    # --- Gather runs; Build is gated (b2 needs a human) -------------------
    B.queen_run(store, sid)
    sw = json.loads((store / f"{sid}.json").read_text())
    assert "awaits human approval" in (sw["lastCheckpoint"] or "")
    assert sw["dispatchesUsed"] == 1  # nothing ran past the gate

    # --- Session + mid-mission compaction ---------------------------------
    vault_obj = root / "vault" / "projects" / "m6" / "objective.md"
    vault_obj.parent.mkdir(parents=True)
    vault_obj.write_text("# M6 objective\nVAULT-MISSION-MARKER v1\n", encoding="utf-8")
    sessions = SessionStore(root)
    sessions.append("m1", {"type": "user", "content": "mission start"})
    sessions.append("m1", {"type": "recall", "customType": "collective.recall",
                           "content": wrap_recall("objective projects/m6/objective.md; wave state in store")})
    marker = compact_session(
        sessions, "m1", _StubProvider(), objective="projects/m6/objective.md",
        swarm_line=f"dispatches {sw['dispatchesUsed']}/{sw['maxDispatches']}")
    assert marker["preserveData"]["unimatrix.objective"] == "projects/m6/objective.md"
    emitted = []
    apply_recall(sessions, "m1",
                  lambda budget=1500, held=None, objective=None: vault_obj.read_text(encoding="utf-8"),
                  1500, "projects/m6/objective.md", emitted.append)
    joined = "\n".join(m.get("content", "") for m in build_messages(sessions.load("m1")))
    assert joined.count("VAULT-MISSION-MARKER") == 1

    # --- Human approval, then autonomous completion ------------------------
    assert B.queen_approve(store, sid, "b2", actor="m6-human", pre_run=True)[0] == 0
    rc, out = B.queen_run(store, sid)
    assert rc == 0, out
    final = json.loads((store / f"{sid}.json").read_text())  # recovery via store alone
    assert final["dispatchesUsed"] == 4  # g1, b1, b2 (post-approval), v1
    assert final["dispatchesUsed"] <= final["maxDispatches"] == 12
    assert all(t["status"] == "done" for w in final["waves"] for t in w["tasks"])
    assert final["usage"]["promptTokens"] == 40 and final["usage"]["subscriptionTokens"] == 60  # a flat plan
    assert final["usage"]["costKnown"] is True and final["usage"]["costUsd"] == 0

    # --- Pure-router audit: strict-go never selects decoys -----------------
    state = R.RouterState(policy="strict-go")
    models = []
    for agent in ("scout", "task", "reviewer", "security-reviewer"):
        models += list(R.route_drone(agent, CONFIGURED, state).model or [])
    assert models
    for m in models:
        base = m.split(":")[0]
        assert m.startswith("opencode-go/"), m
        assert base not in R.TRAINING_MODELS and base not in PREMIUM, m
        assert R.is_safe_go_model(m), m

    # --- Command-center surface reflects recovered state ------------------
    blob = "\n".join(render_frame(build_view(root, session_id="m1"), 80, 24))
    assert "projects/m6/objective.md" in blob
    assert "RECALL injected" in blob
    assert "4/12" in blob
    repo = Path(__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("UNIMATRIX_", "BRAIN_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    out = subprocess.run([sys.executable, "-m", "harness.cli", "gather", "--root", str(root),
                          "--session", "m1", "--once"], cwd=repo, env=env, capture_output=True,
                         text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert "projects/m6/objective.md" in out.stdout
    assert "RECALL injected" in out.stdout
