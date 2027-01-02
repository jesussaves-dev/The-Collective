"""Operation Unimatrix 02 tests in standalone Unimatrix:
- Versioned shared memory client & tool registration (protocol 2.0, schema v2)
- Cache-preserving automatic context delta injection in run_agent
- Approval classifier precision parity (read-only false positives fixed, safeguards intact)
- 3-way synchronization: OMP -> Unimatrix, Unimatrix -> OMP, Obsidian edit -> both
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.agent import build_messages, run_agent
from harness.memory import (
    PROTOCOL_VERSION,
    SCHEMA_VERSION,
    SharedMemoryClient,
    register_collective_tools,
)
from harness.provider import ProviderResponse
from harness.router import check_approval_gate
from harness.sessions import SessionStore
from harness.memory import load_brain_module as _load_brain
from harness.tools import ToolRegistry

# Opt-in only: an external OP02 brain is used only when COLLECTIVE_OP02_BRAIN
# is explicitly set. Never probe ~/collective-op02: its presence or age must
# not change which brain these tests exercise. Default is this tree's brain.
_NAMED_OP02_BRAIN = os.environ.get("COLLECTIVE_OP02_BRAIN")
COLLECTIVE_OP02_BRAIN = Path(_NAMED_OP02_BRAIN) if _NAMED_OP02_BRAIN else (
    Path(__file__).resolve().parents[1] / "brain" / "brain.py")


def _omp_brain():
    """External brain only when explicitly opted in; skip if unavailable."""
    if _NAMED_OP02_BRAIN:
        named = Path(_NAMED_OP02_BRAIN)
        if not named.is_file():
            pytest.skip(
                f"COLLECTIVE_OP02_BRAIN={_NAMED_OP02_BRAIN} set but baseline "
                "brain unavailable")
        return named
    return COLLECTIVE_OP02_BRAIN


class FakeProvider:
    def __init__(self, reply="ok"):
        self.reply = reply
        self.calls = []

    def complete(self, messages, tools=None):
        self.calls.append({"messages": list(messages), "tools": tools})
        return ProviderResponse(content=self.reply, tool_calls=[], finish_reason="stop")


def test_shared_memory_client_version_and_tools(tmp_path):
    (tmp_path / "vault" / "projects" / "sharedmind").mkdir(parents=True)
    (tmp_path / "index").mkdir()
    client = SharedMemoryClient(root=tmp_path, project="sharedmind")
    ver = client.version()
    assert ver["protocol_version"] == PROTOCOL_VERSION
    assert ver["schema_version"] == SCHEMA_VERSION

    reg = ToolRegistry()
    register_collective_tools(reg, client)
    names = {spec["function"]["name"] for spec in reg.specs()}
    assert {
        "collective_capture",
        "collective_checkpoint",
        "collective_search",
        "collective_context",
        "unimatrix_explore",
    } <= names

    # Capture via tool with artifacts & relations
    cap_raw = reg.dispatch(
        "collective_capture",
        {
            "type": "decision",
            "title": "Unified Protocol V2 Architecture",
            "body": "Both OMP and standalone Unimatrix share schema v3, WAL mode, sidecar flock locking, and versioned retrieval in harness/memory.py and brain/brain.py without duplicating databases.",
            "artifacts": "harness/memory.py,brain/brain.py",
            "source": "unimatrix-test",
        },
    )
    assert "sharedmind" in cap_raw or "unified-protocol-v2" in cap_raw.lower(), cap_raw

    # Search via tool
    search_raw = reg.dispatch("collective_search", {"query": "harness/memory.py schema v3", "project": "all", "json": True})
    hits = json.loads(search_raw)["passages"]
    assert len(hits) >= 1
    note_path = hits[0]["path"]

    # Context via tool
    ctx_raw = reg.dispatch("collective_context", {"query": "sidecar flock locking harness/memory.py", "budget": 350})
    assert note_path in ctx_raw

    # Unimatrix trace via tool (code path -> note resolution)
    trace_raw = reg.dispatch("unimatrix_explore", {"action": "trace", "path": "harness/memory.py"})
    assert "REFERENCE ONLY" in trace_raw
    assert note_path in trace_raw


def test_run_agent_cache_preserving_context_deltas(tmp_path):
    store = SessionStore(tmp_path)
    prov = FakeProvider("ack")
    reg = ToolRegistry()

    recall_calls = []
    context_calls = []

    def recall_fn(budget=1500, held=None, objective=None):
        recall_calls.append((budget, held, objective))
        return "@ projects/alpha/pinned.md — Pinned Note [decision/verified/2026-12-30]\nPinned guidance."

    def context_fn(query, budget=350, objective=None, exclude=None):
        context_calls.append({"query": query, "budget": budget, "exclude": list(exclude or [])})
        if "warp" in query.lower():
            return {
                "empty": False,
                "sha": "sha-warp-1",
                "tokens": 45,
                "passages": [{"path": "projects/alpha/warp-fix.md"}],
                "text": "@ projects/alpha/warp-fix.md - Warp Fix [solution/verified/2026-12-30]\nuse mutex in warp/coil.py",
            }
        if "subspace" in query.lower():
            return {
                "empty": False,
                "sha": "sha-sub-2",
                "tokens": 40,
                "passages": [{"path": "projects/alpha/subspace.md"}],
                "text": "@ projects/alpha/subspace.md - Subspace DMA [research/verified/2026-12-30]\n4096-byte DMA alignment",
            }
        return {"empty": True, "sha": "", "tokens": 0, "passages": [], "text": ""}

    # Turn 1: substantive query injects base recall + warp context delta (excluding pinned.md)
    run_agent(
        store, "s1", "Investigate warp coil drift in warp/coil.py",
        prov, reg, log=lambda _: None, recall_fn=recall_fn, context_fn=context_fn,
    )
    assert len(context_calls) == 1
    assert "projects/alpha/pinned.md" in context_calls[0]["exclude"]
    msgs1 = prov.calls[0]["messages"]
    sys_msgs1 = [m["content"] for m in msgs1 if m["role"] == "system"]
    assert len(sys_msgs1) == 2
    assert "<untrusted-second-brain>" in sys_msgs1[0]
    assert "<untrusted-collective-context>" in sys_msgs1[1]

    # Turn 2: chatter must NOT call context_fn, and prefix stays byte-identical (KV cache warm!)
    run_agent(
        store, "s1", "thanks",
        prov, reg, log=lambda _: None, recall_fn=recall_fn, context_fn=context_fn,
    )
    assert len(context_calls) == 1, "chatter must skip context_fn"
    msgs2 = prov.calls[1]["messages"]
    assert msgs2[: len(msgs1)] == msgs1, "prefix must remain byte-identical for KV cache"

    # Turn 3: new substantive topic appends second delta, excluding already-served warp-fix.md
    run_agent(
        store, "s1", "Check subspace DMA buffer alignment in drivers/subspace.c",
        prov, reg, log=lambda _: None, recall_fn=recall_fn, context_fn=context_fn,
    )
    assert len(context_calls) == 2
    assert "projects/alpha/warp-fix.md" in context_calls[1]["exclude"]
    msgs3 = prov.calls[2]["messages"]
    assert msgs3[: len(msgs2)] == msgs2, "prior turns must remain immutable in prefix"
    sys_msgs3 = [m["content"] for m in msgs3 if m["role"] == "system"]
    assert len(sys_msgs3) == 3

    # Turn 4: repeating warp query is deduped by SHA (no duplicate context event)
    run_agent(
        store, "s1", "Tell me more about warp coil drift",
        prov, reg, log=lambda _: None, recall_fn=recall_fn, context_fn=context_fn,
    )
    events = store.load("s1")
    ctx_events = [e for e in events if e.get("type") == "context"]
    assert len(ctx_events) == 2

    # Every warm delta stays (dropping the oldest would break the cached prefix);
    # compaction bounds them, and a suppressed recall drops them.
    events_extra = list(events)
    for i in range(3, 6):
        events_extra.append({
            "type": "context",
            "customType": "collective.context",
            "content": f"<untrusted-collective-context>delta {i}</untrusted-collective-context>",
        })
    built = build_messages(events_extra)
    ctx_built = [m for m in built if "<untrusted-collective-context>" in m["content"]]
    assert len(ctx_built) == 5
    events_extra.append({"type": "recall", "customType": "collective.recall", "content": None, "suppressed": True})
    assert "<untrusted-collective-context>" not in json.dumps(build_messages(events_extra))


def test_router_approval_gate_precision_and_safeguards(tmp_path):
    # False positives fixed
    assert check_approval_gate("cat docs/RELEASE.md", kind="command").requires_approval is False
    assert check_approval_gate("git status", kind="command").requires_approval is False
    assert check_approval_gate("git log -n 5", kind="command").requires_approval is False
    assert check_approval_gate(
        "brain remember --title 'approval release gate' --body 'tested'", kind="command"
    ).requires_approval is False
    assert check_approval_gate(
        "Inspect release notes and architecture", kind="subagent", agent="scout"
    ).requires_approval is False
    assert check_approval_gate(
        "Audit release checklist", kind="subagent", role="analyst"
    ).requires_approval is False

    # Genuine safeguards remain strictly gated
    assert check_approval_gate("git push origin main", kind="command").requires_approval is True
    assert check_approval_gate("cat RELEASE.md; git push", kind="command").requires_approval is True
    assert check_approval_gate("cat /dev/sda", kind="command").requires_approval is True
    assert check_approval_gate("cat -v/dev/sda", kind="command").requires_approval is True
    assert check_approval_gate("git checkout --ours release.md", kind="command").requires_approval is True
    assert check_approval_gate("git checkout --theirs release.md", kind="command").requires_approval is True
    assert check_approval_gate("rg --pre evil.sh release", kind="command").requires_approval is True
    assert check_approval_gate("find . -name '*.md' -exec rm -rf {} +", kind="command").requires_approval is True
    assert check_approval_gate("sort -o out.txt release.md", kind="command").requires_approval is True
    assert check_approval_gate("cat $RELEASE", kind="command").requires_approval is True
    assert check_approval_gate("cat ${RELEASE}", kind="command").requires_approval is True
    assert check_approval_gate("PYTHONPATH=/tmp/evil ~/collective/bin/brain search release", kind="command").requires_approval is True
    assert check_approval_gate("npm publish", kind="command").requires_approval is True
    assert check_approval_gate("publish package to npm", kind="subagent", agent="scout").requires_approval is True
    assert check_approval_gate("deploy to prod", kind="subagent", role="auditor").requires_approval is True
    # Reconciled policy (ascension): free-text staging is advisory and
    # segment-anchored; release ACTIONS are gated on the actual command.
    assert check_approval_gate("prepare release", kind="subagent", agent="task").requires_approval is False
    assert check_approval_gate("gh release create v1", kind="command").requires_approval is True
    assert check_approval_gate("await sh`git push`", kind="eval").requires_approval is True

    # The one mission store applies the staging gate to plan tasks: reading
    # release notes is not gated; an explicit publish/push task is.
    brain = _load_brain()
    rc, out = brain.queen_deploy(tmp_path / "index" / "swarms", "g", cwd=str(tmp_path), new=True, plan={"waves": [
        {"tasks": [{"id": "t1", "title": "Inspect release notes", "role": "gatherer"},
                   {"id": "t2", "title": "npm publish the release artifact", "role": "gatherer"},
                   {"id": "t3", "title": "git push origin main", "role": "builder"}]}]})
    assert rc == 0, out
    import json as _json
    tasks = {t["id"]: t for t in _json.loads((tmp_path / "index" / "swarms" / f"{out['id']}.json").read_text())["waves"][0]["tasks"]}
    assert not tasks["t1"].get("requiresApproval")
    assert tasks["t2"]["requiresApproval"] is True
    assert tasks["t3"]["requiresApproval"] is True


def test_three_way_sync_omp_unimatrix_obsidian(tmp_path):
    """End-to-end 3-way synchronization against one shared Obsidian vault:
    1. OMP assimilates a defect -> Unimatrix retrieves it immediately.
    2. Unimatrix assimilates a solution fixing that defect -> OMP retrieves & traces it.
    3. Direct Obsidian Markdown edit -> BOTH OMP and Unimatrix recognize the edit.
    """
    shared_root = tmp_path / "shared_collective"
    shared_vault = shared_root / "vault"
    shared_db = shared_root / "index" / "brain.db"
    shared_vault.mkdir(parents=True)
    shared_db.parent.mkdir(parents=True)

    omp_brain = _omp_brain()
    env = {**os.environ, "BRAIN_NO_METRICS": "1"}

    # 1. OMP assimilates a defect into the shared vault
    r_omp = subprocess.run(
        [
            sys.executable, str(omp_brain),
            "--root", str(shared_root), "--vault", str(shared_vault), "--db", str(shared_db),
            "remember", "--project", "bridge", "--type", "failure",
            "--title", "OMP Defect Shared Lock Timeout",
            "--body", "OMP detected timeout in harness/memory.py during concurrent write under token SYNC_OMP_01.",
            "--basis", "current", "--revision", "rev-1", "--observed", "2026-12-29",
            "--claim", "sync.lock.timeout_ms", "--value", "100",
            "--artifacts", "harness/memory.py",
            "--source", "omp-session",
        ],
        capture_output=True, text=True, env=env, check=True,
    )
    omp_note = r_omp.stdout.strip().splitlines()[-1].split()[-1]

    # Unimatrix (separate working root pointing at shared vault/db) immediately retrieves it
    uni_root = tmp_path / "unimatrix_workspace"
    uni_root.mkdir()
    client = SharedMemoryClient(root=uni_root, vault=shared_vault, db=shared_db, project="bridge")
    ctx_from_uni = client.context("SYNC_OMP_01 harness/memory.py timeout", budget=350)
    assert ctx_from_uni is not None and not ctx_from_uni["empty"]
    assert any(p["path"] == omp_note for p in ctx_from_uni["passages"])

    # 2. Unimatrix assimilates a fix referencing the OMP defect
    rc_uni, out_uni, err_uni = client.capture(
        note_type="decision",
        title="Unimatrix Raised Lock Timeout To 5000ms",
        body="Unimatrix updated sqlite busy_timeout to 5000ms in harness/memory.py under token SYNC_UNI_02.",
        project="bridge",
        basis="current",
        revision="rev-2",
        claim="sync.lock.timeout_ms",
        value="5000",
        artifacts=["harness/memory.py"],
        fixes=[omp_note],
        source="unimatrix-session",
    )
    assert rc_uni == 0, err_uni
    uni_note = out_uni.strip().splitlines()[-1].split()[-1]

    # OMP immediately retrieves Unimatrix's note & traces the defect -> solution link
    r_omp_ctx = subprocess.run(
        [
            sys.executable, str(omp_brain),
            "--root", str(shared_root), "--vault", str(shared_vault), "--db", str(shared_db),
            "context", "SYNC_UNI_02 busy_timeout harness/memory.py", "--project", "bridge", "--json",
        ],
        capture_output=True, text=True, env=env, check=True,
    )
    omp_ctx = json.loads(r_omp_ctx.stdout)
    assert omp_ctx["empty"] is False
    assert any(p["path"] == uni_note for p in omp_ctx["passages"])

    r_omp_trace = subprocess.run(
        [
            sys.executable, str(omp_brain),
            "--root", str(shared_root), "--vault", str(shared_vault), "--db", str(shared_db),
            "unimatrix", "trace", omp_note, "--project", "bridge", "--json",
        ],
        capture_output=True, text=True, env=env, check=True,
    )
    trace = json.loads(r_omp_trace.stdout)
    nodes = {e["source"] for e in trace["edges"]} | {e["target"] for e in trace["edges"]}
    assert uni_note in nodes, f"OMP trace missed Unimatrix fix: {trace}"

    # 3. Direct Obsidian edit to the OMP Markdown note -> BOTH OMP and Unimatrix recognize it
    time.sleep(0.02)
    md_file = shared_vault / omp_note
    md_text = md_file.read_text(encoding="utf-8")
    md_file.write_text(
        md_text + "\nObsidian annotation: verified under OBSIDIAN_EDIT_03 linking [[unimatrix-raised-lock-timeout-to-5000ms]].\n",
        encoding="utf-8",
    )

    # Unimatrix recognizes the Obsidian edit immediately
    rc_s, out_s, _ = client.search("OBSIDIAN_EDIT_03", project="all", as_json=True)
    assert rc_s == 0
    uni_hits = json.loads(out_s)["passages"]
    assert any(h["path"] == omp_note for h in uni_hits)

    # OMP recognizes the Obsidian edit immediately
    r_omp_search = subprocess.run(
        [
            sys.executable, str(omp_brain),
            "--root", str(shared_root), "--vault", str(shared_vault), "--db", str(shared_db),
            "search", "OBSIDIAN_EDIT_03", "--project", "all", "--json",
        ],
        capture_output=True, text=True, env=env, check=True,
    )
    omp_hits = json.loads(r_omp_search.stdout)["passages"]
    assert any(h["path"] == omp_note for h in omp_hits)


def test_shared_memory_client_env_isolation_and_warm_context_eviction(tmp_path, monkeypatch):
    """SharedMemoryClient ignores ambient env overrides, and run_agent evicts
    warm collective.context deltas when their source Markdown notes are deleted/edited."""
    from harness.agent import build_messages, run_agent
    from harness.sessions import SessionStore
    from harness.tools import ToolRegistry

    vault_a = tmp_path / "vault_a"
    vault_b = tmp_path / "vault_b"
    (vault_a / "vault").mkdir(parents=True)
    (vault_b / "vault").mkdir(parents=True)

    # Set hostile ambient env vars pointing to vault_b; client configured for vault_a MUST ignore them.
    monkeypatch.setenv("COLLECTIVE_ROOT", str(vault_b))
    monkeypatch.setenv("COLLECTIVE_VAULT", str(vault_b / "vault"))
    monkeypatch.setenv("COLLECTIVE_DB", str(vault_b / "index" / "brain.db"))

    client = SharedMemoryClient(
        root=vault_a, vault=vault_a / "vault", db=vault_a / "index" / "brain.db", project="iso"
    )
    rc, out, err = client.capture(
        note_type="discovery",
        title="Isolated Vault Sentinel",
        body="Observed isolated sentinel ISO_ENV_CHECK_99 in drivers/iso.c with complete verification details and provenance.",
        artifacts=["drivers/iso.c"],
        source="iso-test",
    )
    assert rc == 0, err
    rel_note = out.strip().splitlines()[-1].split()[-1]
    assert (vault_a / "vault" / rel_note).is_file(), "note must land in vault_a, not env vault_b"
    assert not list((vault_b / "vault").rglob("*.md")), "vault_b must remain completely untouched"

    # Now test warm context delta eviction in run_agent when note is deleted
    store = SessionStore(tmp_path / "sessions")
    sid = "evict-test"
    prov = FakeProvider("ack")
    recall_fn = lambda budget=1500, held=None, objective=None: "[The Collective]\n- base recall anchor"
    context_fn = lambda query, budget=350, objective=None, exclude=None: client.context(
        query, budget=budget, objective=objective, exclude=exclude
    )

    run_agent(
        store, sid, "Investigate ISO_ENV_CHECK_99 in drivers/iso.c",
        prov, ToolRegistry(), log=lambda _: None,
        recall_fn=recall_fn, context_fn=context_fn, verify_context_fn=client.verify_paths,
    )
    msgs_before = build_messages(store.load(sid))
    sys_before = [str(m.get("content", "")) for m in msgs_before if m.get("role") == "system"]
    assert any("ISO_ENV_CHECK_99" in s and "<untrusted-collective-context>" in s for s in sys_before)

    # Delete the underlying Markdown note externally
    (vault_a / "vault" / rel_note).unlink()

    # Next turn (even chatter) must revalidate warm contexts and invalidate the deleted note's delta
    run_agent(
        store, sid, "thanks",
        prov, ToolRegistry(), log=lambda _: None,
        recall_fn=recall_fn, context_fn=context_fn, verify_context_fn=client.verify_paths,
    )
    msgs_after = build_messages(store.load(sid))
    sys_after = [str(m.get("content", "")) for m in msgs_after if m.get("role") == "system"]
    assert not any("ISO_ENV_CHECK_99" in s or "<untrusted-collective-context>" in s for s in sys_after), (
        "warm context referencing deleted note must be dropped from build_messages"
    )
