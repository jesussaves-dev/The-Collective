"""Append-only run store: hash-chained events, state by pure reduction. See docs/DEVMODE.md."""

import copy
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import stat
import time
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from devmode import DevError

_RUN_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
_RUN_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,47}-[0-9a-f]{8}")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_ATTEMPT_RE = re.compile(r"a[0-9]+")
_TIERS = ("economy", "standard", "premium")
_ROLES = ("implementer", "corrector", "reviewer")
_OUTCOMES = ("submitted", "failed", "refused")
_FAILURES = ("quality", "transport", "quota", "budget", "interrupted")
_VERDICTS = ("pass", "fail")
_SEVERITIES = ("high", "medium", "low")
_FINDING_FIELDS = frozenset(("severity", "file", "line", "problem"))
_RESULT_FIELDS = frozenset(("id", "ok", "exit", "seconds", "outputSha256", "tail"))
_MAX_PATCH = 2 * 1024 * 1024
_EVENT_FIELDS = {
    "created": frozenset(("runId", "contract", "contractDigest")),
    "attempt_started": frozenset(("attemptId", "task", "role", "model", "family", "tier", "estimateUsd",
                                  "refusal", "escalation", "needsGrant", "reservedTokens")),
    "attempt_finished": frozenset(("attemptId", "outcome", "failure", "usage", "patchDigest")),
    "attempt_reconciled": frozenset(("attemptId", "outcome", "failure", "usage", "patchDigest")),
    "checks_recorded": frozenset(("task", "digest", "results")),
    "review_recorded": frozenset(("attemptId", "digest", "verdict", "findings", "usage")),
    "integration_recorded": frozenset(("digest", "results")),
    "human_decision": frozenset(("decision", "digest", "identity")),
    "premium_granted": frozenset(("grant", "identity", "digest")),
    "coordination_recorded": frozenset(("model", "usage")),
}
_BASE_FIELDS = frozenset(("seq", "at", "prev", "type"))


def _fail(code, message):
    raise DevError(code, message)


def _corrupt(message):
    raise DevError("corrupt", message)


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _contract_module():
    from devmode import contract
    return contract


def _usage_module():
    from devmode import usage
    return usage


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and (not isinstance(value, float) or math.isfinite(value))


def _check_keys(event, kind, code):
    allowed = _BASE_FIELDS | _EVENT_FIELDS[kind]
    if set(event) - allowed:
        _fail(code, f"{kind}: unknown field(s) {sorted(set(event) - allowed)}")
    missing = allowed - set(event)
    if missing:
        _fail(code, f"{kind}: missing field(s) {sorted(missing)}")


def _str_value(value, code, field, allow_none=False):
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not value:
        _fail(code, f"{field} must be a non-empty string")
    return value


def _validate_results(results, expected_ids, code):
    if not isinstance(results, (list, tuple)) or not results:
        _fail(code, "results must be a non-empty list")
    out = []
    for item in results:
        if not isinstance(item, dict):
            _fail(code, "each result must be an object")
        if set(item) - _RESULT_FIELDS:
            _fail(code, f"result has unknown field(s) {sorted(set(item) - _RESULT_FIELDS)}")
        if "id" not in item or "ok" not in item:
            _fail(code, "each result needs id and ok")
        if not isinstance(item["id"], str) or not item["id"]:
            _fail(code, "result.id must be a non-empty string")
        if not isinstance(item["ok"], bool):
            _fail(code, "result.ok must be a boolean")
        if "exit" in item and item["exit"] is not None and not _is_int(item["exit"]):
            _fail(code, "result.exit must be an integer or null")
        if "seconds" in item and item["seconds"] is not None \
                and (not _is_number(item["seconds"]) or item["seconds"] < 0):
            _fail(code, "result.seconds must be a non-negative number or null")
        if "outputSha256" in item and item["outputSha256"] is not None \
                and not isinstance(item["outputSha256"], str):
            _fail(code, "result.outputSha256 must be a string or null")
        if "tail" in item and item["tail"] is not None:
            if not isinstance(item["tail"], str) or len(item["tail"]) > 2000:
                _fail(code, "result.tail must be a string of at most 2000 characters or null")
        out.append(copy.deepcopy(dict(item)))
    if expected_ids is not None and {r["id"] for r in out} != set(expected_ids):
        _fail(code, f"results must cover exactly checks {sorted(expected_ids)}")
    if len({r["id"] for r in out}) != len(out):
        _fail(code, "result ids must be unique")
    return out


def _validate_grant(grant, code="run"):
    if not isinstance(grant, dict):
        _fail(code, "grant must be an object")
    if set(grant) - {"families", "maxTokens", "maxUsd"}:
        _fail(code, f"grant has unknown field(s) {sorted(set(grant) - {'families', 'maxTokens', 'maxUsd'})}")
    for required in ("families", "maxTokens", "maxUsd"):
        if required not in grant:
            _fail(code, f"grant.{required} is required")
    families = grant["families"]
    if not isinstance(families, (list, tuple)) or not families \
            or any(not isinstance(f, str) or not f for f in families):
        _fail(code, "grant.families must be a non-empty list of strings")
    max_tokens = grant["maxTokens"]
    if not _is_int(max_tokens) or max_tokens <= 0:
        _fail(code, "grant.maxTokens must be a positive integer")
    max_usd = grant["maxUsd"]
    if max_usd is not None and (not _is_number(max_usd) or max_usd < 0):
        _fail(code, "grant.maxUsd must be a non-negative number or null")
    return {"families": list(families), "maxTokens": max_tokens, "maxUsd": max_usd}


def _validate_findings(findings, code="run"):
    if not isinstance(findings, (list, tuple)):
        _fail(code, "findings must be a list")
    if len(findings) > 50:
        _fail(code, "at most 50 findings")
    out = []
    for finding in findings:
        if isinstance(finding, str):
            if len(finding) > 2000:
                _fail(code, "a finding must be at most 2000 characters")
            out.append(finding)
        elif isinstance(finding, dict):
            if set(finding) != _FINDING_FIELDS:
                _fail(code, "a finding object needs exactly severity, file, line and problem")
            if finding["severity"] not in _SEVERITIES:
                _fail(code, f"finding.severity must be one of {_SEVERITIES}")
            if finding["file"] is not None \
                    and (not isinstance(finding["file"], str) or len(finding["file"]) > 2000):
                _fail(code, "finding.file must be a string or null")
            if finding["line"] is not None and (not _is_int(finding["line"]) or finding["line"] < 1):
                _fail(code, "finding.line must be a positive integer or null")
            if not isinstance(finding["problem"], str) or len(finding["problem"]) > 2000:
                _fail(code, "finding.problem must be a string of at most 2000 characters")
            out.append(copy.deepcopy(finding))
        else:
            _fail(code, "each finding must be a string or a finding object")
    return out


def _validate_identity(identity, code="run"):
    try:
        _canonical(identity)
    except (TypeError, ValueError):
        _fail(code, "identity must be JSON-serializable")
    return copy.deepcopy(identity)


def _normalize_usage(raw, code=None):
    usage = _usage_module()
    try:
        return usage.normalize(raw)
    except DevError as exc:
        if code:
            _fail(code, str(exc))
        raise


def _effective_tokens(attempt):
    usage_module = _usage_module()
    usage = attempt.get("usage") or {}
    known = usage_module.committed_tokens(usage)
    partial = usage_module.partial_tokens(usage)
    reserved = attempt["reservedTokens"]
    if attempt.get("status") == "open":
        return max(reserved, known if known is not None else partial)
    if known is not None:
        return known
    # Settled with partial usage: at least the reservation, at least the report.
    return max(reserved, partial) if reserved is not None else partial


def _grant_committed_usd(attempt):
    """Grant charge: max(known usd, estimateUsd); None only when both are unknown."""
    usd = (attempt.get("usage") or {}).get("usd")
    estimate = attempt.get("estimateUsd")
    if usd is None:
        return estimate
    if estimate is None:
        return usd
    return max(usd, estimate)


def _grant_effective_tokens(attempt):
    """Grant charge: max(effective tokens, reservedTokens)."""
    effective = _effective_tokens(attempt)
    reserved = attempt.get("reservedTokens") or 0
    return max(effective, reserved)


def _committed_usd(attempt):
    """Known usd, else the estimate; None only when neither is known."""
    usd = (attempt.get("usage") or {}).get("usd")
    return usd if usd is not None else attempt.get("estimateUsd")


def _check_usd_cap(cap, committed, estimate, what):
    if estimate is None:
        _fail("budget", f"a start under a {what} usd cap needs a known estimateUsd")
    total = Decimal(0)
    for value in committed:
        if value is None:
            _fail("budget", f"a committed {what} cost is unknown")
        total += Decimal(str(value))
    if total + Decimal(str(estimate)) > Decimal(str(cap)):
        _fail("budget", f"committed {what} cost plus estimate exceeds the usd cap")


def _check_run_budget(state, reserved, estimate):
    budget = state["contract"]["budget"]
    rem = _usage_module().remaining(budget, state["attempts"],
                                    coordination=state.get("coordination") or ())
    exhausted = set(rem.get("exhausted") or ())
    if "attempts" in exhausted or (rem.get("attempts") is not None and rem["attempts"] <= 0):
        _fail("budget", "attempt budget exhausted")
    if "tokens" in exhausted:
        _fail("budget", "token budget exhausted")
    if rem.get("tokens") is not None and reserved > rem["tokens"]:
        _fail("budget", "reserved tokens exceed remaining token budget")
    if budget.get("maxUsd") is not None:
        committed = [_committed_usd(a) for a in state["attempts"]]
        committed += [(c.get("usage") or {}).get("usd") for c in state.get("coordination") or ()]
        _check_usd_cap(budget["maxUsd"], committed, estimate, "run")


def _premium_attempts(state):
    return [a for a in state["attempts"] if a.get("tier") == "premium" or a.get("needsGrant")]


def grant_tokens_left(state):
    """What the grant still covers once every premium attempt is charged."""
    return state["grant"]["maxTokens"] - sum(map(_grant_effective_tokens, _premium_attempts(state)))


def _check_grant(state, family, reserved, estimate):
    grant = state.get("grant")
    if grant is None:
        _fail("premium", "premium model requires a stored grant")
    if family is None or family not in grant["families"]:
        _fail("premium", f"family {family!r} is listed in no grant")
    left = grant_tokens_left(state)
    if left <= 0:
        _fail("budget", "grant token budget spent")
    if reserved > left:
        _fail("budget", "reserved tokens exceed grant token budget")
    if grant.get("maxUsd") is not None:
        committed = [_grant_committed_usd(a) for a in _premium_attempts(state)]
        _check_usd_cap(grant["maxUsd"], committed, estimate, "grant")


def _consume_correction(state, task):
    allowed = state["contract"]["review"]["maxCorrections"] + task["extraCorrections"]
    if task["corrections"] >= allowed:
        task["status"] = "blocked"
        state["status"] = "paused"
        state["pausedReason"] = f"correction cap reached for task {task['id']}"
    else:
        task["corrections"] += 1
        task["status"] = "correcting"


def _open_attempt(state, task_id):
    for attempt in state["attempts"]:
        if attempt["task"] == task_id and attempt["status"] == "open":
            return attempt
    return None


def _task_of(state, task_id, code):
    task = state["tasks"].get(task_id) if isinstance(task_id, str) else None
    if task is None:
        _fail(code, f"unknown task {task_id!r}")
    return task


def _attempt_of(state, attempt_id, code):
    for attempt in state["attempts"]:
        if attempt["id"] == attempt_id:
            return attempt
    _fail(code, f"unknown attempt {attempt_id!r}")


def _contract_task(state, task_id):
    for task in state["contract"]["tasks"]:
        if task["id"] == task_id:
            return task
    _fail("corrupt", f"task {task_id!r} not in contract")


def _apply_settle(state, att, outcome, failure, usage, patch_digest, at, via_review, code):
    task = _task_of(state, att["task"], code)
    if att["status"] != "open":
        _fail(code, f"attempt {att['id']} is not open")
    if patch_digest is not None and not _DIGEST_RE.fullmatch(patch_digest):
        _fail(code, "patchDigest must be 64 hex characters")
    att["status"] = outcome
    att["failure"] = failure
    att["usage"] = usage
    att["finishedAt"] = at
    if att["role"] in ("implementer", "corrector"):
        if outcome == "submitted":
            kind = task["kind"]
            if kind == "investigate" and patch_digest is not None:
                _fail(code, "investigate tasks have no patch")
            if kind != "investigate" and patch_digest is None:
                _fail("state", "a submitted attempt needs a patch")
            att["patchDigest"] = patch_digest
            task["status"] = "submitted"
            task["digest"] = patch_digest
            task["patchDigest"] = patch_digest
            task["checks"] = None
            task["checksDigest"] = None
            task["review"] = None
        else:
            if patch_digest is not None:
                _fail(code, "only a submitted attempt names a patch")
            att["patchDigest"] = None
            if att["role"] == "implementer":
                task["status"] = "pending"
            elif outcome == "failed" and failure == "quality":
                _consume_correction(state, task)
            else:
                task["status"] = "correcting"
    else:  # reviewer
        if patch_digest is not None:
            _fail(code, "only a submitted attempt names a patch")
        att["patchDigest"] = None
        if outcome == "submitted" and not via_review:
            _fail("state", "reviewer attempts are settled by record_review")
        if outcome == "failed" and failure == "quality" and not via_review:
            _fail("state", "a reviewer quality failure must go through review")
        # task stays verified (or submitted for investigate) unless review pass/fail below moves it


def reduce(events):
    """Pure: validate every transition and fold events into run state."""
    if not isinstance(events, (list, tuple)) or not events:
        _corrupt("events must be a non-empty list")
    state = None
    prev_hash = ""
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            _corrupt("each event must be an object")
        kind = event.get("type")
        if kind not in _EVENT_FIELDS:
            _corrupt(f"unknown event type {kind!r}")
        code_struct = "corrupt"
        _check_keys(event, kind, code_struct)
        if not _is_int(event["seq"]) or event["seq"] != index + 1:
            _corrupt("event seq must be consecutive from 1")
        if not _is_number(event["at"]) and not isinstance(event["at"], str):
            _corrupt("event at must be a time value")
        if isinstance(event["at"], float) and not math.isfinite(event["at"]):
            _corrupt("event at must be finite")
        if event["prev"] != prev_hash:
            _corrupt("event prev does not match the hash chain")
        at = event["at"]
        if kind == "created":
            if index != 0:
                _corrupt("created must be the first event")
            contract_mod = _contract_module()
            try:
                contract = contract_mod.validate(event["contract"])
                contract_digest = contract_mod.digest(contract)
            except DevError as exc:
                _corrupt(f"invalid contract in created event: {exc}")
            if event["contractDigest"] != contract_digest:
                _corrupt("contractDigest does not match the contract")
            run_id = event["runId"]
            if not isinstance(run_id, str) or not _RUN_RE.fullmatch(run_id) \
                    or not run_id.startswith(contract["id"] + "-") \
                    or run_id == contract["id"] + "-":
                _corrupt("runId must be the contract id plus a suffix")
            tasks = {}
            for ct in contract["tasks"]:
                tasks[ct["id"]] = {"id": ct["id"], "kind": ct["kind"], "status": "pending",
                                   "digest": None, "patchDigest": None, "corrections": 0,
                                   "extraCorrections": 0, "checks": None, "checksDigest": None,
                                   "review": None, "reviews": [], "attempts": []}
            state = {"id": run_id, "status": "active", "contract": contract,
                     "contractDigest": contract_digest, "createdAt": at, "tasks": tasks,
                     "attempts": [], "grant": None, "integration": None,
                     "coordination": [],
                     "decision": None, "decisions": [], "pausedReason": None}
        else:
            if state is None:
                _corrupt("first event must be created")
            if state["status"] in ("accepted", "rejected"):
                _fail("state", f"run is {state['status']}")
            if kind == "attempt_started":
                _apply_started(state, event, at)
            elif kind in ("attempt_finished", "attempt_reconciled"):
                if state["status"] == "awaiting-human":
                    _fail("state", "run is awaiting-human")
                att = _attempt_of(state, event["attemptId"], "state") \
                    if isinstance(event["attemptId"], str) else _fail("corrupt", "attemptId must be a string")
                outcome = event["outcome"]
                if outcome not in _OUTCOMES:
                    _corrupt(f"outcome must be one of {_OUTCOMES}")
                failure = event["failure"]
                if outcome == "failed" and failure not in _FAILURES:
                    _fail("state", "a failed attempt needs a failure kind")
                if outcome != "failed" and failure is not None:
                    _fail("state", "failure kind is only for failed attempts")
                if event["patchDigest"] is not None and not isinstance(event["patchDigest"], str):
                    _corrupt("patchDigest must be a string or null")
                usage = _normalize_usage(event["usage"], code="corrupt")
                _apply_settle(state, att, outcome, failure, usage, event["patchDigest"], at, False, "state")
            elif kind == "checks_recorded":
                _apply_checks(state, event)
            elif kind == "review_recorded":
                _apply_review(state, event, at)
            elif kind == "integration_recorded":
                _apply_integration(state, event)
            elif kind == "human_decision":
                _apply_decision(state, event, at)
            elif kind == "coordination_recorded":
                if state["attempts"]:
                    _fail("state", "coordination can only be recorded before any attempt")
                model = event["model"]
                if not isinstance(model, str) or not model:
                    _corrupt("coordination model must be a non-empty string")
                usage = _normalize_usage(event["usage"], code="corrupt")
                state.setdefault("coordination", []).append({"model": model, "usage": usage})
            elif kind == "premium_granted":
                if state["status"] not in ("active", "paused", "awaiting-human"):
                    _fail("state", f"cannot grant premium while {state['status']}")
                grant = _validate_grant(event["grant"], code="corrupt")
                identity = _validate_identity(event["identity"], code="corrupt")
                if event["digest"] != _decision_digest_raw(state, "premium", grant):
                    _fail("stale", "premium digest does not bind the grant")
                state["grant"] = {**grant, "identity": identity}
                state["decisions"].append({"decision": "premium", "digest": event["digest"],
                                            "identity": identity, "at": at})
        try:
            prev_hash = _sha(_canonical(event))
        except (TypeError, ValueError):
            _corrupt("event is not canonical JSON")
    return state


def _apply_started(state, event, at):
    if state["status"] != "active":
        _fail("state", f"run is {state['status']}, not active")
    expected = f"a{len(state['attempts']) + 1}"
    if event["attemptId"] != expected:
        _corrupt(f"attemptId must be {expected}")
    task_id = event["task"]
    if not isinstance(task_id, str):
        _corrupt("task must be a string")
    task = _task_of(state, task_id, "state")
    ct = _contract_task(state, task_id)
    role = event["role"]
    if role not in _ROLES:
        _corrupt(f"role must be one of {_ROLES}")
    if not isinstance(event["model"], str) or not event["model"]:
        _corrupt("model must be a non-empty string")
    family = event["family"]
    if family is not None and (not isinstance(family, str) or not family):
        _corrupt("family must be a string or null")
    tier = event["tier"]
    if tier not in _TIERS:
        _corrupt(f"tier must be one of {_TIERS}")
    estimate = event["estimateUsd"]
    if estimate is not None and (not _is_number(estimate) or estimate < 0):
        _corrupt("estimateUsd must be a non-negative number or null")
    if event["refusal"] is not None and not isinstance(event["refusal"], str):
        _corrupt("refusal must be a string or null")
    if event["escalation"] is not None and not isinstance(event["escalation"], str):
        _corrupt("escalation must be a string or null")
    if not isinstance(event["needsGrant"], bool):
        _corrupt("needsGrant must be a boolean")
    reserved = event["reservedTokens"]
    if not _is_int(reserved) or reserved <= 0:
        _corrupt("reservedTokens must be a positive integer")
    if _open_attempt(state, task_id) is not None:
        _fail("state", f"task {task_id} already has an open attempt")
    for dep in ct.get("dependsOn") or ():
        if state["tasks"][dep]["status"] != "approved":
            _fail("state", f"dependency {dep} of task {task_id} is not approved")
    if role == "implementer" and task["status"] != "pending":
        _fail("state", f"implementer requires pending, task {task_id} is {task['status']}")
    if role == "corrector" and task["status"] != "correcting":
        _fail("state", f"corrector requires correcting, task {task_id} is {task['status']}")
    if role == "reviewer" and not (task["status"] == "verified"
                                   or (task["status"] == "submitted" and task["kind"] == "investigate")):
        _fail("state", f"reviewer requires verified, task {task_id} is {task['status']}")
    if role == "reviewer":
        _check_independence(state, task_id, event["model"], family)
    _check_run_budget(state, reserved, estimate)
    needs_grant = event["needsGrant"] or tier == "premium"
    if needs_grant:
        _check_grant(state, family, reserved, estimate)
    att = {"id": event["attemptId"], "task": task_id, "role": role, "model": event["model"],
           "family": family, "tier": tier, "estimateUsd": estimate, "refusal": event["refusal"],
           "escalation": event["escalation"], "needsGrant": needs_grant,
           "reservedTokens": reserved, "status": "open", "failure": None, "usage": None,
           "patchDigest": None, "startedAt": at, "finishedAt": None}
    state["attempts"].append(att)
    task["attempts"].append(att["id"])
    if role == "implementer":
        task["status"] = "implementing"
    elif role == "corrector":
        task["status"] = "correcting"
    # reviewer leaves the task status unchanged while open


def _check_independence(state, task_id, model, family):
    independence = state["contract"]["review"].get("independence", "family")
    for att in state["attempts"]:
        if att["task"] != task_id or att["role"] not in ("implementer", "corrector"):
            continue
        if att["model"] == model:
            _fail("independence", "reviewer model must differ from every implementer/corrector model")
        if independence == "family" and (family is None or att["family"] is None or att["family"] == family):
            _fail("independence", "reviewer family must differ from every implementer/corrector family")


def _apply_checks(state, event):
    if state["status"] != "active":
        _fail("state", f"run is {state['status']}, not active")
    task_id = event["task"]
    if not isinstance(task_id, str):
        _corrupt("task must be a string")
    task = _task_of(state, task_id, "state")
    ct = _contract_task(state, task_id)
    if task["status"] != "submitted":
        _fail("state", f"checks require submitted, task {task_id} is {task['status']}")
    if task["digest"] is None or event["digest"] != task["digest"]:
        _fail("stale", "checks digest does not match the task's current digest")
    results = _validate_results(event["results"], set(ct.get("checks") or ()), "corrupt")
    task["checks"] = results
    task["checksDigest"] = event["digest"]
    if all(r["ok"] for r in results):
        task["status"] = "verified"
    else:
        _consume_correction(state, task)


def _apply_review(state, event, at):
    # A paused run starts nothing, but the verdict of a review already under way counts.
    if state["status"] not in ("active", "paused"):
        _fail("state", f"run is {state['status']}, not active")
    if not isinstance(event["attemptId"], str):
        _corrupt("attemptId must be a string")
    att = _attempt_of(state, event["attemptId"], "state")
    if att["role"] != "reviewer":
        _fail("state", "review must name a reviewer attempt")
    if att["status"] != "open":
        _fail("state", f"attempt {att['id']} is not open")
    task = _task_of(state, att["task"], "state")
    if not (task["status"] == "verified"
            or (task["status"] == "submitted" and task["kind"] == "investigate")):
        _fail("state", f"review requires verified, task {task['id']} is {task['status']}")
    if event["digest"] != task["digest"]:
        _fail("stale", "review digest does not match the task's current digest")
    _check_independence(state, task["id"], att["model"], att["family"])
    verdict = event["verdict"]
    if verdict not in _VERDICTS:
        _fail("state", f"verdict must be one of {_VERDICTS}")
    findings = _validate_findings(event["findings"], code="corrupt")
    if verdict == "pass" and any(isinstance(f, dict) and f["severity"] == "high" for f in findings):
        _fail("state", "a pass review cannot carry a high finding")
    usage = _normalize_usage(event["usage"], code="corrupt")
    outcome = "submitted" if verdict == "pass" else "failed"
    failure = None if verdict == "pass" else "quality"
    _apply_settle(state, att, outcome, failure, usage, None, at, True, "state")
    task["review"] = {"attempt": att["id"], "digest": event["digest"], "verdict": verdict,
                      "findings": findings, "model": att["model"], "family": att["family"]}
    task["reviews"].append(
        {"attempt": att["id"], "digest": event["digest"], "verdict": verdict,
         "findings": copy.deepcopy(findings)})
    if verdict == "pass":
        task["status"] = "approved"
    else:
        _consume_correction(state, task)


def _apply_integration(state, event):
    if state["status"] != "active":
        _fail("state", f"run is {state['status']}, not active")
    if any(t["status"] != "approved" for t in state["tasks"].values()):
        _fail("state", "integration requires every task approved")
    if any(a["status"] == "open" for a in state["attempts"]):
        _fail("state", "integration requires no open attempts")
    digest = event["digest"]
    if not isinstance(digest, str) or not digest or len(digest) > 256:
        _corrupt("integration digest must be a non-empty string")
    expected = {c["id"] for c in state["contract"]["checks"]}
    results = _validate_results(event["results"], expected, "corrupt")
    ok = all(r["ok"] for r in results)
    state["integration"] = {"digest": digest, "results": results, "ok": ok}
    if ok:
        state["status"] = "awaiting-human"
        state["pausedReason"] = None
    else:
        state["status"] = "paused"
        state["pausedReason"] = "integration checks failed"


def _decision_digest_raw(state, decision, grant=None):
    if decision == "premium":
        return _sha(_canonical({"contractDigest": state["contractDigest"], "grant": grant}))
    if decision in ("accept", "reject"):
        integration = state.get("integration") or {}
        if integration.get("ok"):
            return integration["digest"]
    return _sha(_canonical({"contractDigest": state["contractDigest"], "decision": decision,
                            "decisions": len(state.get("decisions") or ())}))


def decision_digest(state, decision, grant=None):
    """The digest a human gate binds to for this decision on this state."""
    if not isinstance(state, dict) or "contractDigest" not in state:
        _fail("run", "state must be a run state from load/reduce")
    if decision not in ("accept", "reject", "resume", "premium"):
        _fail("run", f"decision must be accept, reject, resume or premium, got {decision!r}")
    checked = _validate_grant(grant) if decision == "premium" else None
    if decision == "premium" and checked is None:
        _fail("run", "a premium decision needs a grant {families, maxTokens, maxUsd}")
    return _decision_digest_raw(state, decision, checked)


def _apply_decision(state, event, at):
    decision = event["decision"]
    if decision not in ("accept", "reject", "resume"):
        _corrupt(f"decision must be accept, reject or resume, got {decision!r}")
    identity = _validate_identity(event["identity"], code="corrupt")
    if event["digest"] != _decision_digest_raw(state, decision):
        _fail("stale", "decision digest does not bind this decision")
    if decision == "accept":
        if state["status"] != "awaiting-human":
            _fail("state", f"accept requires awaiting-human, run is {state['status']}")
        state["status"] = "accepted"
        state["decision"] = {"decision": decision, "digest": event["digest"], "identity": identity}
    elif decision == "reject":
        if state["status"] not in ("active", "paused", "awaiting-human"):
            _fail("state", f"reject is not allowed while {state['status']}")
        state["status"] = "rejected"
        state["decision"] = {"decision": decision, "digest": event["digest"], "identity": identity}
    else:  # resume
        if state["status"] != "paused":
            _fail("state", f"resume requires paused, run is {state['status']}")
        for task in state["tasks"].values():
            if task["status"] == "blocked":
                task["extraCorrections"] += 1
                task["corrections"] += 1
                task["status"] = "correcting"
        state["status"] = "active"
        state["pausedReason"] = None
    state["decisions"].append({"decision": decision, "digest": event["digest"],
                                "identity": identity, "at": at})


def next_steps(state, recovering=False):
    """All steps that can go ahead now; open attempts are running unless recovering."""
    if not isinstance(state, dict) or not isinstance(state.get("tasks"), dict) \
            or not isinstance(state.get("attempts"), list) or not isinstance(state.get("contract"), dict):
        _fail("run", "state must be a run state from load/reduce")
    status = state.get("status")
    if status in ("accepted", "rejected"):
        return []
    steps = []
    open_by_task = {}
    for att in state["attempts"]:
        if att.get("status") == "open":
            open_by_task[att["task"]] = att
    if recovering:
        for att in state["attempts"]:
            if att.get("status") == "open":
                steps.append({"action": "reconcile", "task": att["task"], "attempt": att["id"]})
    if status == "awaiting-human":
        return steps + [{"action": "human", "task": None}]
    if status == "paused":
        blocked = [t for t in state["tasks"].values() if t.get("status") == "blocked"]
        for task in blocked:
            steps.append({"action": "human", "task": task["id"]})
        if not blocked:
            steps.append({"action": "human", "task": None})
        return steps
    if status != "active":
        _fail("run", f"unknown run status {status!r}")
    contract_tasks = state["contract"].get("tasks") or []
    all_approved = bool(contract_tasks) and all(
        (state["tasks"].get(t["id"]) or {}).get("status") == "approved" for t in contract_tasks)
    for ct in contract_tasks:
        task_id = ct["id"]
        task = state["tasks"].get(task_id)
        if task is None:
            continue
        if task_id in open_by_task:
            continue  # running (or already reported as reconcile above)
        if task["status"] == "blocked":
            steps.append({"action": "human", "task": task_id})
            continue
        if any((state["tasks"].get(dep) or {}).get("status") != "approved"
               for dep in ct.get("dependsOn") or ()):
            continue
        if task["status"] == "pending":
            steps.append({"action": "implement", "task": task_id, "role": "implementer"})
        elif task["status"] == "correcting":
            steps.append({"action": "correct", "task": task_id, "role": "corrector"})
        elif task["status"] == "submitted":
            if task.get("kind") == "investigate":
                steps.append({"action": "review", "task": task_id, "role": "reviewer"})
            else:
                steps.append({"action": "check", "task": task_id})
        elif task["status"] == "verified":
            steps.append({"action": "review", "task": task_id, "role": "reviewer"})
    if all_approved and not open_by_task:
        steps.append({"action": "integrate", "task": None})
    return steps


def _parse_raw(raw):
    """Split complete lines from a torn tail; validate seq and the hash chain over raw lines."""
    if not raw:
        _corrupt("events file is empty")
    if raw.endswith(b"\n"):
        complete = raw
    else:
        cut = raw.rfind(b"\n")
        complete = raw[:cut + 1] if cut >= 0 else b""
    if not complete:
        _corrupt("events file has no complete record")
    lines = complete[:-1].split(b"\n") if complete else []
    events = []
    prev_hash = ""
    for index, line in enumerate(lines):
        if not line:
            _corrupt("empty line in events file")
        try:
            text = line.decode("utf-8")
            event = json.loads(text)
        except (UnicodeDecodeError, ValueError):
            _corrupt(f"line {index + 1} is not valid JSON")
        if not isinstance(event, dict):
            _corrupt(f"line {index + 1} is not an object")
        try:
            if _canonical(event) != line:
                _corrupt(f"line {index + 1} is not canonical")
        except (TypeError, ValueError):
            _corrupt(f"line {index + 1} is not canonical JSON")
        if event.get("prev") != prev_hash:
            _corrupt(f"line {index + 1} breaks the hash chain")
        if event.get("seq") != index + 1:
            _corrupt(f"line {index + 1} has the wrong seq")
        events.append(event)
        prev_hash = _sha(line)
    return events, len(complete), prev_hash


def _read_all(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    chunks = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _lstat_no_symlink(path, what):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DevError("corrupt", f"cannot stat {what}: {exc.strerror or exc}")
    if stat.S_ISLNK(info.st_mode):
        _corrupt(f"{what} is a symlink")
    return info


def _referenced_digests(state):
    digests = set()
    for att in state["attempts"]:
        if att.get("patchDigest"):
            digests.add(att["patchDigest"])
    for task in state["tasks"].values():
        if task.get("digest"):
            digests.add(task["digest"])
    return digests


class _Locked:
    def __init__(self, store, run_id, fd, events, prefix_len, prev_hash, state):
        self.store = store
        self.run_id = run_id
        self.fd = fd
        self.events = events
        self.prefix_len = prefix_len
        self.prev_hash = prev_hash
        self.state = state

    def commit(self, fields, patch_bytes=None):
        event = dict(fields)
        event["seq"] = len(self.events) + 1
        event["at"] = self.store._now()
        event["prev"] = self.prev_hash
        new_state = reduce(self.events + [event])
        if patch_bytes is not None:
            digest = _sha(patch_bytes)
            if event.get("patchDigest") != digest:
                _fail("run", "patch digest mismatch")
            self.store._write_patch(self.run_id, digest, patch_bytes)
        line = _canonical(event) + b"\n"
        os.ftruncate(self.fd, self.prefix_len)
        os.lseek(self.fd, self.prefix_len, os.SEEK_SET)
        view = memoryview(line)
        while view:
            written = os.write(self.fd, view)
            view = view[written:]
        os.fsync(self.fd)
        self.events.append(event)
        self.prefix_len += len(line)
        self.prev_hash = _sha(line[:-1])
        self.state = new_state
        return new_state


class RunStore:
    """One directory of runs; every mutation is load-check-append under one flock."""

    def __init__(self, directory, clock=None):
        if directory is None or str(directory) == "":
            _fail("run", "directory is required")
        self.directory = Path(directory)
        self._clock = clock if clock is not None else time.time

    def _now(self):
        value = self._clock()
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or (isinstance(value, float) and not math.isfinite(value)):
            _fail("run", "clock must return a finite number")
        return value

    # -- paths -------------------------------------------------------------
    def _run_dir(self, run_id):
        if not isinstance(run_id, str) or not _RUN_RE.fullmatch(run_id):
            _fail("run", f"invalid run id {run_id!r}")
        path = self.directory / run_id
        info = _lstat_no_symlink(path, "run directory")
        if info is None:
            _fail("run", f"unknown run {run_id!r}")
        if not stat.S_ISDIR(info.st_mode):
            _corrupt("run path is not a directory")
        return path

    def _events_path(self, run_dir):
        path = run_dir / "events.jsonl"
        _lstat_no_symlink(path, "events file")
        return path

    def _patches_dir(self, run_dir, create=False):
        path = run_dir / "patches"
        info = _lstat_no_symlink(path, "patches directory")
        if info is None:
            if not create:
                return path
            os.mkdir(path, 0o700)
            os.chmod(path, 0o700)
            _fsync_dir(run_dir)
            return path
        if not stat.S_ISDIR(info.st_mode):
            _corrupt("patches path is not a directory")
        return path

    def _verify_patches(self, run_dir, state):
        patches = self._patches_dir(run_dir)
        for digest in sorted(_referenced_digests(state)):
            if not _DIGEST_RE.fullmatch(digest):
                _corrupt("patch digest is malformed")
            path = patches / f"{digest}.patch"
            info = _lstat_no_symlink(path, "patch file")
            if info is None or not stat.S_ISREG(info.st_mode):
                _corrupt(f"patch {digest} is missing")
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            except OSError as exc:
                raise DevError("corrupt", f"cannot open patch {digest}: {exc.strerror or exc}")
            try:
                os.fchmod(fd, 0o600)
                data_chunks = []
                while True:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    data_chunks.append(chunk)
            finally:
                os.close(fd)
            if _sha(b"".join(data_chunks)) != digest:
                _corrupt(f"patch {digest} does not match its digest")

    def _atomic_write(self, path, data):
        path = Path(path)
        tmp = path.parent / f".tmp-{os.getpid()}-{secrets.token_hex(8)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        os.close(fd)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
        _fsync_dir(path.parent)

    def _write_patch(self, run_id, digest, data):
        run_dir = self._run_dir(run_id)
        patches = self._patches_dir(run_dir, create=True)
        final = patches / f"{digest}.patch"
        info = _lstat_no_symlink(final, "patch file")
        if info is not None and stat.S_ISLNK(info.st_mode):
            _corrupt("patch file is a symlink")
        self._atomic_write(final, data)

    def _launch_dir(self, run_dir, create=False):
        path = run_dir / "launch"
        info = _lstat_no_symlink(path, "launch directory")
        if info is None:
            if not create:
                return path
            os.mkdir(path, 0o700)
            os.chmod(path, 0o700)
            _fsync_dir(run_dir)
            return path
        if not stat.S_ISDIR(info.st_mode):
            _corrupt("launch path is not a directory")
        return path

    def launch_path(self, run_id, attempt):
        attempt_id = _attempt_id(attempt)
        run_dir = self._run_dir(run_id)
        return self._launch_dir(run_dir) / f"{attempt_id}.json"

    def write_launch(self, run_id, attempt, record):
        attempt_id = _attempt_id(attempt)
        if not isinstance(record, dict):
            _fail("run", "launch record must be an object")
        try:
            data = _canonical(record) + b"\n"
        except (TypeError, ValueError):
            _fail("run", "launch record must be JSON-serializable")
        run_dir = self._run_dir(run_id)
        launch = self._launch_dir(run_dir, create=True)
        path = launch / f"{attempt_id}.json"
        info = _lstat_no_symlink(path, "launch record")
        if info is not None and stat.S_ISLNK(info.st_mode):
            _corrupt("launch record is a symlink")
        self._atomic_write(path, data)
        return path

    def read_launch(self, run_id, attempt):
        path = self.launch_path(run_id, attempt)
        info = _lstat_no_symlink(path, "launch record")
        if info is None:
            return None
        try:
            raw = path.read_bytes()
            record = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise DevError("corrupt", f"cannot read launch record: {exc}")
        if not isinstance(record, dict):
            raise DevError("corrupt", "launch record must be an object")
        return record

    @contextmanager
    def lock_driver(self, run_id):
        run_dir = self._run_dir(run_id)
        path = run_dir / "drive.lock"
        info = _lstat_no_symlink(path, "drive lock file")
        if info is not None and not stat.S_ISREG(info.st_mode):
            _corrupt("drive lock path is not a regular file")
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise DevError("corrupt", f"cannot open drive lock: {exc.strerror or exc}")
        try:
            os.fchmod(fd, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno in (11, 13):
                    _fail("busy", f"another driver is running run {run_id}")
                raise DevError("corrupt", f"cannot lock drive lock: {exc.strerror or exc}")
            yield path
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)

    # -- locking -----------------------------------------------------------
    def _load_from_fd(self, fd, run_dir):
        raw = _read_all(fd)
        events, prefix_len, prev_hash = _parse_raw(raw)
        try:
            state = reduce(events)
        except DevError as exc:
            if exc.code == "corrupt":
                raise
            raise DevError("corrupt", f"invalid event sequence: {exc}")
        self._verify_patches(run_dir, state)
        return events, prefix_len, prev_hash, state

    @contextmanager
    def _locked(self, run_id):
        run_dir = self._run_dir(run_id)
        path = self._events_path(run_dir)
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW, 0o600)
        except FileNotFoundError:
            _fail("run", f"unknown run {run_id!r}")
        except OSError as exc:
            raise DevError("corrupt", f"cannot open events file: {exc.strerror or exc}")
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                _corrupt("events file is not a regular file")
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.fchmod(fd, 0o600)
            events, prefix_len, prev_hash, state = self._load_from_fd(fd, run_dir)
            yield _Locked(self, run_id, fd, events, prefix_len, prev_hash, state)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    @contextmanager
    def _shared(self, run_id):
        run_dir = self._run_dir(run_id)
        path = self._events_path(run_dir)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            _fail("run", f"unknown run {run_id!r}")
        except OSError as exc:
            raise DevError("corrupt", f"cannot open events file: {exc.strerror or exc}")
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                _corrupt("events file is not a regular file")
            fcntl.flock(fd, fcntl.LOCK_SH)
            _events, _prefix, _prev, state = self._load_from_fd(fd, run_dir)
            yield state
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    # -- lifecycle ---------------------------------------------------------
    def create(self, contract):
        contract_mod = _contract_module()
        normalized = contract_mod.validate(contract)
        contract_digest = contract_mod.digest(normalized)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        for _attempt in range(16):
            run_id = f"{normalized['id']}-{secrets.token_hex(4)}"
            run_dir = self.directory / run_id
            try:
                os.mkdir(run_dir, 0o700)
            except FileExistsError:
                continue
            os.chmod(run_dir, 0o700)
            try:
                self._patches_dir(run_dir, create=True)
                event = {"type": "created", "seq": 1, "at": self._now(), "prev": "",
                         "runId": run_id, "contract": normalized, "contractDigest": contract_digest}
                state = reduce([event])
                events_path = run_dir / "events.jsonl"
                fd = os.open(events_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    view = memoryview(_canonical(event) + b"\n")
                    while view:
                        view = view[os.write(fd, view):]
                    os.fsync(fd)
                finally:
                    os.close(fd)
                _fsync_dir(run_dir)
                _fsync_dir(self.directory)
                return state
            except BaseException:
                shutil.rmtree(run_dir, ignore_errors=True)
                raise
        _fail("run", "could not allocate a run id")

    def load(self, run_id):
        with self._shared(run_id) as state:
            return copy.deepcopy(state)

    def list(self):
        if not self.directory.exists():
            return []
        out = []
        for entry in sorted(os.scandir(self.directory), key=lambda e: e.name):
            if not _RUN_ID_RE.fullmatch(entry.name):
                continue
            try:
                out.append(self.load(entry.name))
            except DevError as exc:
                out.append({"id": entry.name, "status": "corrupt", "error": str(exc)})
            except OSError as exc:
                out.append({"id": entry.name, "status": "corrupt",
                            "error": exc.strerror or str(exc)})
        return out

    def next_steps(self, state, recovering=False):
        return next_steps(state, recovering=recovering)

    # -- attempts ------------------------------------------------------------
    def start_attempt(self, run_id, task, role, decision, reserved_tokens):
        if role not in _ROLES:
            _fail("run", f"role must be one of {_ROLES}")
        if not _is_int(reserved_tokens) or reserved_tokens <= 0:
            _fail("run", "reserved_tokens must be a positive integer")
        fields = _decision_fields(decision)
        fields.update({"type": "attempt_started", "task": task, "role": role,
                       "reservedTokens": reserved_tokens})
        with self._locked(run_id) as locked:
            fields["attemptId"] = f"a{len(locked.state['attempts']) + 1}"
            state = locked.commit(fields)
        return copy.deepcopy(_attempt_of(state, fields["attemptId"], "run"))

    def finish_attempt(self, run_id, attempt, outcome, usage, patch=None, failure=None):
        return self._settle(run_id, attempt, outcome, usage, patch, failure, "attempt_finished")

    def reconcile(self, run_id, attempt, outcome, usage, patch=None, failure=None):
        return self._settle(run_id, attempt, outcome, usage, patch, failure, "attempt_reconciled")

    def _settle(self, run_id, attempt, outcome, usage, patch, failure, kind):
        if outcome not in _OUTCOMES:
            _fail("run", f"outcome must be one of {_OUTCOMES}")
        if outcome == "failed" and failure not in _FAILURES:
            _fail("run", "a failed attempt needs a failure kind")
        if outcome != "failed" and failure is not None:
            _fail("run", "failure kind is only for failed attempts")
        attempt = _attempt_id(attempt)
        normalized = _normalize_usage(usage)
        patch_bytes = None
        patch_digest = None
        if patch is not None:
            if not isinstance(patch, (bytes, bytearray, memoryview)):
                _fail("run", "patch must be bytes")
            patch_bytes = bytes(patch)
            if len(patch_bytes) > _MAX_PATCH:
                _fail("run", "patch exceeds 2 MiB")
            patch_digest = _sha(patch_bytes)
        fields = {"type": kind, "attemptId": attempt, "outcome": outcome, "failure": failure,
                  "usage": normalized, "patchDigest": patch_digest}
        with self._locked(run_id) as locked:
            return locked.commit(fields, patch_bytes=patch_bytes if patch_digest else None)

    # -- checks and review ---------------------------------------------------
    def record_checks(self, run_id, task, digest, results):
        if not isinstance(digest, str) or not digest:
            _fail("run", "digest must be a non-empty string")
        _validate_results(results, None, "run")
        with self._locked(run_id) as locked:
            ct = _contract_task(locked.state, task) if isinstance(task, str) else None
            if ct is None:
                _fail("run", f"unknown task {task!r}")
            checked = _validate_results(results, set(ct.get("checks") or ()), "run")
            fields = {"type": "checks_recorded", "task": task, "digest": digest, "results": checked}
            return locked.commit(fields)

    def record_review(self, run_id, attempt, digest, verdict, findings, usage):
        attempt = _attempt_id(attempt)
        if verdict not in _VERDICTS:
            _fail("run", f"verdict must be one of {_VERDICTS}")
        checked_findings = _validate_findings(findings)
        normalized = _normalize_usage(usage)
        fields = {"type": "review_recorded", "attemptId": attempt, "digest": digest,
                  "verdict": verdict, "findings": checked_findings, "usage": normalized}
        with self._locked(run_id) as locked:
            return locked.commit(fields)

    def record_coordination(self, run_id, model, usage):
        if not isinstance(model, str) or not model:
            _fail("run", "coordination model must be a non-empty string")
        normalized = _normalize_usage(usage)
        fields = {"type": "coordination_recorded", "model": model, "usage": normalized}
        with self._locked(run_id) as locked:
            return locked.commit(fields)

    # -- integration and human decisions --------------------------------------
    def record_integration(self, run_id, digest, results):
        if not isinstance(digest, str) or not digest or len(digest) > 256:
            _fail("run", "digest must be a non-empty string")
        _validate_results(results, None, "run")
        with self._locked(run_id) as locked:
            expected = {c["id"] for c in locked.state["contract"]["checks"]}
            checked = _validate_results(results, expected, "run")
            fields = {"type": "integration_recorded", "digest": digest, "results": checked}
            return locked.commit(fields)

    def decide(self, run_id, decision, digest, authorize, grant=None):
        if decision not in ("accept", "reject", "resume", "premium"):
            _fail("run", f"decision must be accept, reject, resume or premium, got {decision!r}")
        if not callable(authorize):
            _fail("run", "authorize must be callable")
        if grant is not None and decision != "premium":
            _fail("run", "grant is only for a premium decision")
        checked_grant = _validate_grant(grant) if decision == "premium" else None
        snapshot = self.load(run_id)
        if decision == "accept":
            if snapshot["status"] != "awaiting-human" or not (snapshot.get("integration") or {}).get("ok"):
                _fail("state", "accept requires awaiting-human with a successful integration")
        elif decision == "reject":
            if snapshot["status"] not in ("active", "paused", "awaiting-human"):
                _fail("state", f"reject is not allowed while {snapshot['status']}")
        elif decision == "resume":
            if snapshot["status"] != "paused":
                _fail("state", f"resume requires paused, run is {snapshot['status']}")
        elif snapshot["status"] not in ("active", "paused", "awaiting-human"):
            _fail("state", f"cannot grant premium while {snapshot['status']}")
        bound = decision_digest(snapshot, decision, checked_grant)
        if digest is not None and digest != bound:
            _fail("stale", "decision digest does not bind this decision")
        # outside the lock: a human may take minutes, and reduce() re-validates on commit
        identity = authorize(decision, run_id, bound)
        identity = _validate_identity(identity)
        if decision == "premium":
            fields = {"type": "premium_granted", "grant": checked_grant,
                      "identity": identity, "digest": bound}
        else:
            fields = {"type": "human_decision", "decision": decision, "digest": bound,
                      "identity": identity}
        with self._locked(run_id) as locked:
            if decision == "resume" and _blocked(locked.state) != _blocked(snapshot):
                _fail("stale", "another task was blocked meanwhile; look at the run and decide again")
            return locked.commit(fields)


def _blocked(state):
    return {tid for tid, task in state["tasks"].items() if task["status"] == "blocked"}


def _attempt_id(value):
    if isinstance(value, dict):
        value = value.get("id")
    if not isinstance(value, str) or not _ATTEMPT_RE.fullmatch(value):
        _fail("run", f"invalid attempt id {value!r}")
    return value


def _decision_fields(decision):
    """Extract only what a run stores from a models.select result."""
    if not isinstance(decision, dict) or "model" not in decision:
        _fail("run", "decision must be a models.select result")
    model = decision.get("model")
    refusal = decision.get("refusal")
    estimate = decision.get("estimateUsd")
    escalation = decision.get("escalation")
    if model is None:
        _fail("run", f"no model selected (refusal: {refusal})")
    if not isinstance(model, dict):
        _fail("run", "decision model must be a model entry")
    model_id = model.get("id")
    family = model.get("family")
    tier = model.get("tier") or "premium"
    if not isinstance(model_id, str) or not model_id:
        _fail("run", "decision model needs a non-empty id")
    if family is not None and (not isinstance(family, str) or not family):
        _fail("run", "decision model family must be a string")
    if tier not in _TIERS:
        _fail("run", f"decision model tier must be one of {_TIERS}")
    if estimate is not None and (not _is_number(estimate) or estimate < 0):
        _fail("run", "decision estimateUsd must be a non-negative number or null")
    if refusal is not None and not isinstance(refusal, str):
        _fail("run", "decision refusal must be a string or null")
    if isinstance(escalation, dict):
        esc_reason = escalation.get("why")
        if esc_reason is not None and not isinstance(esc_reason, str):
            _fail("run", "decision escalation.why must be a string")
    elif isinstance(escalation, str) or escalation is None:
        esc_reason = escalation
    else:
        _fail("run", "decision escalation must be an object or string")
    needs_grant = decision.get("needsGrant", False)
    if not isinstance(needs_grant, bool):
        _fail("run", "decision needsGrant must be a boolean")
    return {"model": model_id, "family": family, "tier": tier, "estimateUsd": estimate,
            "refusal": refusal, "escalation": esc_reason,
            "needsGrant": bool(needs_grant or tier == "premium")}


__all__ = ["RunStore", "reduce", "next_steps", "decision_digest"]
