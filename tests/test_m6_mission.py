"""G6.2 live end-to-end mission on an isolated vault (strict-go).

One integrated run over the M1-M5 surfaces: Gather -> Build -> Verify
dispatch waves through the protected budget store, an approval-gated
task that blocks until approved, a mid-mission compaction after which
recall + swarm state recover via the documented hooks/store, and a
decision-log audit (zero training-model, zero non-Go, zero premium
selectors; budgets respected). Runs entirely on a tmp root.
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness import router as R
from harness.agent import _apply_recall, build_messages
from harness.gather import build_view, render_frame
from harness.recall import compact_session, wrap_recall
from harness.sessions import SessionStore
from harness.swarm import Denial, Reservation, SwarmStore

# Configured pool deliberately includes decoys the strict-go router must
# never select: a training model and a non-Go premium model.
CONFIGURED = [
    R.TRAINING_MODELS.__iter__().__next__(),
    R.MODELS["CLAUDE_SONNET"],
    R.MODELS["MUSE_EMBER"],
    R.MODELS["HY4_FLASH"],
    R.MODELS["DEEPSEEK_FLASH"],
]
PREMIUM = {R.MODELS["CLAUDE_SONNET"], R.MODELS["CLAUDE_OPUS"]}


class _StubProvider:
    def complete(self, messages, tools=None):
        return SimpleNamespace(content="mission summary")


def _dispatch(store, agent, kind, task_id=None, approval_text=None):
    decision, result = store.route_and_reserve(
        agent, CONFIGURED, kind, task_id=task_id,
        approval_text=approval_text)
    return decision, result


def test_live_mission_strict_go_compaction_recovery(tmp_path):
    root = Path(tmp_path)
    store = SwarmStore(root)
    store.init_swarm("M6 qualification mission",
                     objective="projects/m6/objective.md",
                     max_concurrency=3)
    # Waves are added as the mission reaches them: the store's current
    # wave is the approval-matching scope (pinned by M3 tests).
    w_gather = store.add_wave("Gather")
    store.add_task(w_gather, {"id": "g1", "role": "gatherer",
                              "title": "Scout the isolated vault"})

    decisions = []

    # --- Gather wave -------------------------------------------------
    decision, res = _dispatch(store, "scout", "gather", task_id="g1")
    assert isinstance(res, Reservation)
    decisions.append(decision)
    store.mark_provider_started(res.reservation_id)
    store.complete(res.reservation_id)

    # --- Build wave, incl. approval gate -----------------------------
    w_build = store.add_wave("Build")
    store.add_task(w_build, {"id": "b1", "role": "builder",
                             "title": "Build the mission artifact"})
    gated = store.add_task(
        w_build, {"id": "b2", "role": "builder",
                  "title": "git push origin main"})
    assert gated["status"] == "blocked-approval"
    decision, res = _dispatch(store, "task", "build", task_id="b1")
    assert isinstance(res, Reservation)
    decisions.append(decision)
    store.mark_provider_started(res.reservation_id)
    store.complete(res.reservation_id)

    decision, res = _dispatch(store, "task", "build", task_id="b2",
                              approval_text="git push origin main")
    assert isinstance(res, Denial) and res.reason == "approval_required"
    decisions.append(decision)
    store.approve_task("b2")
    decision, res = _dispatch(store, "task", "build", task_id="b2",
                              approval_text="git push origin main")
    assert isinstance(res, Reservation)
    decisions.append(decision)
    store.mark_provider_started(res.reservation_id)
    store.complete(res.reservation_id)

    # --- Session + mid-mission compaction ----------------------------
    # A real (tmp) vault exists for this mission; the recall resolver
    # below reads it from disk on every call, so post-compaction
    # recovery is proven against persisted vault state, not a stub
    # string captured before compaction.
    vault_obj = root / "vault" / "projects" / "m6" / "objective.md"
    vault_obj.parent.mkdir(parents=True)
    vault_obj.write_text("# M6 objective\nVAULT-MISSION-MARKER v1\n",
                         encoding="utf-8")
    sessions = SessionStore(root)
    sessions.append("m1", {"type": "user", "content": "mission start"})
    raw_notes = "objective projects/m6/objective.md; wave state in store"
    sessions.append("m1", {"type": "recall",
                           "customType": "collective.recall",
                           "content": wrap_recall(raw_notes)})
    snapshot = store.read_snapshot()
    marker = compact_session(
        sessions, "m1", _StubProvider(),
        objective="projects/m6/objective.md",
        swarm_line=f"dispatches {snapshot['dispatches_used']}"
                   f"/{snapshot['max_dispatches']}")
    assert marker["preserveData"]["unimatrix.objective"] == \
        "projects/m6/objective.md"

    # Recall recovers post-compaction via the before_agent_start hook,
    # resolved fresh from the vault file on disk.
    emitted = []
    _apply_recall(
        sessions, "m1",
        lambda budget=1500, held=None, objective=None:
            vault_obj.read_text(encoding="utf-8"),
        1500, "projects/m6/objective.md", emitted.append)
    messages = build_messages(sessions.load("m1"))
    joined = "\n".join(m.get("content", "") for m in messages)
    assert joined.count("VAULT-MISSION-MARKER") == 1

    # --- Verify wave ---------------------------------------------------
    w_verify = store.add_wave("Verify")
    store.add_task(w_verify, {"id": "v1", "role": "auditor",
                              "title": "Audit the mission log"})
    decision, res = _dispatch(store, "reviewer", "verification",
                              task_id="v1")
    assert isinstance(res, Reservation)
    decisions.append(decision)
    store.mark_provider_started(res.reservation_id)
    store.complete(res.reservation_id)

    # --- Decision-log audit ---------------------------------------------
    final = SwarmStore(root).read_snapshot()  # recovery via store alone
    assert final["dispatches_used"] == 4  # g1, b1, b2 (post-approval), v1
    assert final["dispatches_used"] <= final["max_dispatches"] == 12
    pool_total = sum(final["pools"].values()) + final["dispatches_used"]
    assert pool_total == final["max_dispatches"]
    seqs = [d["seq"] for d in final["decisions"]]
    assert seqs == list(range(len(seqs)))  # 0-based, contiguous
    def _as_list(value):
        if not value:
            return []
        return [value] if isinstance(value, str) else list(value)

    models = []
    for d in final["decisions"]:
        models += _as_list(d.get("model"))
    for d in decisions:
        models += _as_list(getattr(d, "model", None))
    assert models, "mission must have selected models"
    for m in models:
        base = m.split(":")[0]
        assert m.startswith("opencode-go/"), m
        assert base not in R.TRAINING_MODELS, m
        assert base not in PREMIUM, m
        assert R.is_safe_go_model(m), m

    # --- Command-center surface reflects recovered state ----------------
    frame = render_frame(build_view(root, session_id="m1"), 80, 24)
    blob = "\n".join(frame)
    assert "projects/m6/objective.md" in blob
    assert "RECALL injected" in blob
    assert "4/12" in blob

    # Real CLI round-trip over the same on-disk tmp root.
    repo = Path(__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("UNIMATRIX_", "BRAIN_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    out = subprocess.run(
        [sys.executable, "-m", "harness.cli", "gather", "--root",
         str(root), "--session", "m1", "--once"],
        cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert "projects/m6/objective.md" in out.stdout
    assert "RECALL injected" in out.stdout
