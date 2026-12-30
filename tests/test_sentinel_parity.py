"""Sentinel parity: brain.py's Python port of the approval policy must give
exactly router.ts's verdict for every case in the shared corpus (the corpus
is generated from router.ts by scripts/gen_approval_corpus.mjs)."""
import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("brain_sentinel_parity", REPO / "brain" / "brain.py")
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)
CORPUS = json.loads((REPO / "tests" / "fixtures" / "approval-corpus.json").read_text())


def test_python_sentinel_matches_router_ts_on_every_case():
    mismatches = []
    for c in CORPUS["cases"]:
        got = sorted(B.sentinel_check(c["text"], c["kind"]))
        if got != c["expect"]:
            mismatches.append((c["kind"], c["text"], c["expect"], got))
    assert not mismatches, mismatches[:10]


def test_self_grant_can_never_be_satisfied():
    sw = {"currentWave": 1, "waves": [{"tasks": [{
        "id": "t", "requiresApproval": True, "approved": True,
        "approvalReasons": [B.SENTINEL_SELF_GRANT, "remote git push"]}]}]}
    assert B.sentinel_consume_approval(sw, [B.SENTINEL_SELF_GRANT]) is None
    assert B.sentinel_consume_approval(sw, ["remote git push"])["id"] == "t"
    assert B.sentinel_consume_approval(sw, ["remote git push"]) is None  # single use
