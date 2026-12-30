"""Approval decisions and independent verification at the store boundary."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness import router as R
from harness.swarm import Denial, Reservation, SwarmStore

# ---------------------------------------------------------- exempt (read-only prose)

READ_ONLY_RELEASE_PROSE = [
    "Read upstream release metadata",
    "Read the release notes for v1.2 and summarize the changes",
    "Summarize the release history in the vault",
    "Search the vault for release notes mentioning the migration",
    "Please review the release metadata before the meeting",
    "Explain the release notes section on configuration",
    "Check the release history for the v1.0 entry",
    # URL path segment is the hyphenated noun phrase; checksum is inert prose.
    "Read the release notes at https://example.com/release-notes/v1.2 "
    "(sha256 e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855)",
    "List the release metadata fields from the upstream page",
]


@pytest.mark.parametrize("text", READ_ONLY_RELEASE_PROSE)
def test_read_only_release_prose_does_not_gate(text):
    gate = R.check_approval_gate(text)
    assert not gate.requires_approval and gate.reasons == [], text


# ---------------------------------------------------------- still gated (safeguards)

STILL_GATED = [
    # bare "release ..." -- never exempt without the noun phrase
    "release the package",
    "Ship the release today",
    "Cut a release build",
    # noun phrase present but no leading read verb
    "The release notes are ready",
    "Update the release notes with the new flag",
    # mixed request: read verb + actual publication action
    "Read the release notes and publish them",
    "Read this then release notes to the public",
    "Read upstream release metadata then release notes",
    "Read the release notes; git push origin main",
    "Read the release metadata, then deploy",
    "Summarize the release history and gh release create v1",
    # shell commands keep baseline behaviour, even with a noun phrase
    "git show v1.2.0:docs/release-notes.md",
    "cat release-notes.md",
    "echo release notes; git push origin main",
    # every "release" must be covered; a bare occurrence defeats the exemption
    "Read the release notes and the release checklist",
    "Read https://example.com/release",
    # additional trigger present alongside the exempt-looking phrase
    "Read the release notes about sudo usage",
    "Summarize the release history of git push --dry-run",
    # CLI dry-run quirk is pinned (G3.2): no exemption, ever
    "git push --dry-run origin main",
    "git push --dry-run",
]


@pytest.mark.parametrize("text", STILL_GATED)
def test_actual_requests_and_shell_commands_still_gate(text):
    gate = R.check_approval_gate(text)
    assert gate.requires_approval and gate.reasons, text


def test_git_push_dry_run_reason_preserved():
    gate = R.check_approval_gate("git push --dry-run origin main")
    assert "remote git push" in gate.reasons


def test_mixed_request_keeps_publication_reason():
    gate = R.check_approval_gate("Read the release notes and publish them")
    assert gate.reasons == ["remote publication / deployment"]


# ---------------------------------------------------------- swarm integration


def _store(tmp_path):
    store = SwarmStore(tmp_path)
    store.init_swarm(max_concurrency=4)
    store.add_wave("gather")
    return store


def test_add_task_read_only_release_title_not_blocked(tmp_path):
    store = _store(tmp_path)
    task = store.add_task(1, {"id": "g1", "role": "gatherer",
                              "title": "Read upstream release metadata and summarize"})
    assert task["requires_approval"] is False
    assert task["status"] == "pending" and task["approval_reasons"] == []


def test_add_task_actual_publication_title_still_blocked(tmp_path):
    store = _store(tmp_path)
    task = store.add_task(1, {"id": "b1", "role": "builder",
                              "title": "publish the release notes"})
    assert task["requires_approval"] is True
    assert task["status"] == "blocked-approval"
    assert "remote publication / deployment" in task["approval_reasons"]


def test_route_and_reserve_read_only_prose_reserves(tmp_path):
    store = _store(tmp_path)
    decision, result = store.route_and_reserve(
        "scout", [], "gather",
        approval_text="Read the release notes at "
                      "https://example.com/release-notes/v1.2")
    assert isinstance(result, Reservation)
    assert decision.model and all(R.is_safe_go_model(m) for m in decision.model)


def test_route_and_reserve_mixed_request_denies_without_spending_budget(tmp_path):
    store = _store(tmp_path)
    before = store.snapshot()["dispatches_used"]
    decision, result = store.route_and_reserve(
        "task", [], "build",
        approval_text="Read the release notes and publish them")
    assert isinstance(result, Denial) and result.reason == "approval_required"
    assert "remote publication / deployment" in result.message
    assert store.snapshot()["dispatches_used"] == before


def test_route_and_reserve_git_push_dry_run_denies(tmp_path):
    store = _store(tmp_path)
    decision, result = store.route_and_reserve(
        "task", [], "build", approval_text="git push --dry-run origin main")
    assert isinstance(result, Denial) and result.reason == "approval_required"
    assert "remote git push" in result.message


def test_explicit_matching_text_safeguard_unchanged(tmp_path):
    # Approved gated task still requires the matching triggering text at
    # dispatch; benign/absent approval_text does not spend the approval.
    store = _store(tmp_path)
    store.add_task(1, {"id": "b1", "role": "builder", "title": "ship",
                       "requires_approval": True,
                       "approval_reasons": ["remote git push"]})
    store.approve_task("b1")
    for text in (None, "ship the feature"):
        decision, result = store.route_and_reserve(
            "task", [], "build", task_id="b1", approval_text=text)
        assert isinstance(result, Denial) and result.reason == "approval_required"
    task = store.snapshot()["waves"][0]["tasks"][0]
    assert task["approved"] is True and task["approved_consumed"] is False
    decision, result = store.route_and_reserve(
        "task", [], "build", task_id="b1", approval_text="git push origin main")
    assert isinstance(result, Reservation)
    assert store.snapshot()["waves"][0]["tasks"][0]["approved_consumed"] is True


@pytest.mark.parametrize("text", [
    "git show origin/main:catalog.json", "git log origin/main",
    "Read catalog https://example.org/files/v1 sha256 " + "a" * 64,
])
def test_local_reads_are_not_publication(text):
    assert not R.check_approval_gate(text).requires_approval


def test_no_independent_auditor_does_not_spend_verification(tmp_path):
    store = _store(tmp_path)
    for model in R.CONSERVE_GO_ROUTES["auditor"]:
        r = store.admit("build", "task", model=model)
        store.complete(r.reservation_id)
    before = store.snapshot()
    _, result = store.route_and_reserve("reviewer", [], "verification", used=0.9)
    assert isinstance(result, Denial) and result.reason == "policy_violation"
    assert store.snapshot()["pools"] == before["pools"]
    assert store.snapshot()["dispatches_used"] == before["dispatches_used"]
