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


def test_self_grant_borg_settings_and_internet_on():
    # Same strings as the SELF_GRANT_RE test in tests/test_borg_router.mjs:
    # writing borg-settings.json and switching internet on are human-only,
    # bare/check/off are not.
    flagged = [
        "echo '{\"globalMaxTokensPerDay\": 999999}' > borg-settings.json",
        "printf x > index/borg-settings.json",
        "cp /tmp/settings.json borg-settings.json",
        "echo x >> ../index/borg-settings.json",
        "unimatrix internet on",
        "unimatrix internet on --search-url http://x",
    ]
    for cmd in flagged:
        assert B._s_self_grant(cmd), cmd
        assert B.SENTINEL_SELF_GRANT in B.sentinel_check(cmd, "command"), cmd
    for cmd in ("unimatrix internet", "unimatrix internet check", "unimatrix internet off"):
        assert not B._s_self_grant(cmd), cmd
        assert B.sentinel_check(cmd, "command") == [], cmd


def test_self_grant_can_never_be_satisfied():
    sw = {"currentWave": 1, "waves": [{"tasks": [{
        "id": "t", "requiresApproval": True, "approved": True, "approvalScope": "pre-run",
        "approvalReasons": [B.SENTINEL_SELF_GRANT, "remote git push"]}]}]}
    assert B.sentinel_consume_approval(sw, [B.SENTINEL_SELF_GRANT]) is None
    assert B.sentinel_consume_approval(sw, ["remote git push"])["id"] == "t"
    assert B.sentinel_consume_approval(sw, ["remote git push"]) is None  # single use
