"""Portable swarm store + protected dispatch-budget reservations (M3).

State lives at ``<root>/.unimatrix/swarm-state.json`` (schema v1) and is
the sole authority — branch entries are never read. Every mutation runs
load-modify-save under an exclusive ``flock`` on
``<root>/.unimatrix/swarm-state.lock`` with atomic replace (tmp + fsync +
``os.replace``), so admission decisions are deterministic across
processes. A corrupt/truncated store fails closed with
:class:`SwarmStoreError`; counters are never silently reset (G3.4).

Protected budget reservations (MASTER_PLAN Global rules / G3.6 / G3.7):
the dispatch budget (default 12) is split into per-kind pools —
Gather 3, Build 4, Verification 3 (protected), Corrections 2.
Draw order rolls unused capacity forward only:

- gather:       [gather]
- build:        [build, gather]
- corrections:  [corrections, build, gather]
- verification: [verification, corrections, build, gather]

The verification pool is drawn ONLY by verification-kind admissions;
Build/Gather can never spend it (no force/bypass path exists).
Allocation is per-mission configurable via :func:`validate_allocation`
(``verification >= 1`` mandatory). Cancellation refunds the origin pool
only before the dispatch has consumed provider resources
(:meth:`SwarmStore.mark_provider_started`); afterwards the reservation
is spent. :meth:`SwarmStore.recover` reconciles stranded in-flight
reservations deterministically at session startup. Exhaustion returns a
typed :class:`Denial` and puts the store in checkpoint-and-wait state
(``waiting_kinds``) — callers checkpoint and wait for recovery/new
mission; reservations are never force-admitted.
"""

from __future__ import annotations

import copy
import fcntl
import json
import os
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Union

from . import router as _router

SCHEMA = 1
POOLS = ("gather", "build", "verification", "corrections")
DEFAULT_ALLOCATION = {"gather": 3, "build": 4, "verification": 3, "corrections": 2}
DRAW_ORDER = {
    "gather": ("gather",),
    "build": ("build", "gather"),
    "corrections": ("corrections", "build", "gather"),
    "verification": ("verification", "corrections", "build", "gather"),
}
COOLDOWN_MS = 15 * 60 * 1000
TASK_STATUSES = frozenset({"pending", "running", "done", "failed", "blocked-approval"})


class SwarmStoreError(Exception):
    """Store file corrupt or operation invalid for current state (fail closed)."""


class AllocationError(ValueError):
    """Invalid per-mission budget allocation."""


@dataclass
class Reservation:
    reservation_id: str
    kind: str
    pool: str
    agent: str
    role: str
    model: Optional[str]
    seq: int
    task_id: Optional[str] = None


@dataclass
class Denial:
    kind: str
    reason: str  # budget_exhausted|circuit_breaker|halted|concurrency_full|pool_exhausted|approval_required
    message: str
    checkpoint_required: bool = False
    agent: str = ""
    role: str = ""


def validate_allocation(allocation, total=None) -> dict:
    """Normalize/validate a per-mission allocation. Raises AllocationError."""
    if not isinstance(allocation, dict):
        raise AllocationError("allocation must be a dict over pools gather/build/verification/corrections")
    keys = set(allocation)
    if keys != set(POOLS):
        raise AllocationError(
            f"allocation keys must be exactly {sorted(POOLS)}, got {sorted(keys)}")
    out = {}
    for pool in POOLS:
        value = allocation[pool]
        if isinstance(value, bool) or not isinstance(value, int):
            raise AllocationError(f"allocation[{pool!r}] must be an int, got {value!r}")
        if value < 0:
            raise AllocationError(f"allocation[{pool!r}] must be >= 0, got {value}")
        out[pool] = value
    if out["verification"] < 1:
        raise AllocationError(
            "allocation['verification'] must be >= 1: a mission may not "
            "configure away independent verification capacity")
    if total is not None and sum(out.values()) != total:
        raise AllocationError(
            f"allocation sum {sum(out.values())} must equal mission budget {total}")
    return out


def _now_ms() -> int:
    return int(time.time() * 1000)


def _fresh_state(root: Path) -> dict:
    return {
        "schema": SCHEMA,
        "swarm_id": "swarm-uninitialized",
        "goal": "",
        "root": str(root),
        "policy": "strict-go",
        "preset": "opencode-go",
        "max_concurrency": _router.DEFAULT_MAX_CONCURRENCY,
        "max_dispatches": _router.DEFAULT_MAX_DISPATCHES,
        "max_failures": _router.DEFAULT_MAX_FAILURES,
        "max_waves": _router.DEFAULT_MAX_WAVES,
        "allocation": dict(DEFAULT_ALLOCATION),
        "pools": dict(DEFAULT_ALLOCATION),
        "dispatches_used": 0,
        "failures": 0,
        "current_wave": 1,
        "waves": [],
        "active": False,
        "halted": False,
        "halt_reason": None,
        "objective": None,
        "last_checkpoint": None,
        "wrote": [],
        "cooling": {},
        "in_flight": [],
        "waiting_kinds": [],
        "seq": 0,
        "decisions": [],
        "updated_at_ms": 0,
    }


_TASK_DEFAULTS = {
    "files": [], "heavy": False, "requires_approval": False,
    "approval_reasons": [], "approved": False, "approved_consumed": False,
    "status": "pending", "note": None, "agent_name": None, "model": None,
    "job_id": None, "started_at_ms": None, "finished_at_ms": None, "auto": False,
}


def _validate_task(task) -> dict:
    if not isinstance(task, dict):
        raise SwarmStoreError(f"wave task must be an object, got {type(task).__name__}")
    for required in ("id", "role", "title"):
        if not isinstance(task.get(required), str) or not task.get(required):
            raise SwarmStoreError(f"wave task missing/invalid {required!r}: {task.get(required)!r}")
    if task["role"] not in _router.WRITER_ROLES:
        raise SwarmStoreError(f"wave task {task['id']!r} has unknown role {task['role']!r}")
    status = task.get("status", "pending")
    if not isinstance(status, str) or status not in TASK_STATUSES:
        raise SwarmStoreError(f"wave task {task['id']!r} has unknown status {status!r}")
    files = task.get("files")
    if files is not None and (not isinstance(files, list)
                              or any(not isinstance(f, str) for f in files)):
        raise SwarmStoreError(f"wave task {task['id']!r} field 'files' invalid")
    for flag in ("requires_approval", "approved", "approved_consumed", "heavy"):
        if flag in task and not isinstance(task[flag], bool):
            raise SwarmStoreError(f"wave task {task['id']!r} field {flag!r} invalid")
    reasons = task.get("approval_reasons")
    if reasons is not None and (not isinstance(reasons, list)
                                or any(not isinstance(r, str) for r in reasons)):
        raise SwarmStoreError(f"wave task {task['id']!r} field 'approval_reasons' invalid")
    normalized = dict(_TASK_DEFAULTS)
    normalized.update(task)
    normalized["status"] = status
    return normalized


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _eligible_role_preference(candidate, role: str,
                              router_state: _router.RouterState) -> Optional[str]:
    """Return ``candidate`` iff it may be promoted for ``role``, else None.

    A persisted preference is user data, so it is re-checked against every
    router/admission constraint at dispatch time (the UI validates too,
    but a stale or tampered preferences file must not widen policy):
    unsafe patterns and training-contributor models are never eligible;
    under strict-go only safe ``opencode-go/`` models are; a sentinel
    preference must be ZDR when it is a Go model; an auditor preference
    must be from a family no writer has used (the admission hard rule);
    a queen preference must differ from the lead's family when a lead is
    known; and a cooling model is skipped exactly as the router skips it.
    Ineligible preferences fall back silently to the router defaults.
    """
    if not isinstance(candidate, str):
        return None
    candidate = candidate.strip()
    if _router._is_unsafe_pattern(candidate) or _router.is_training_model(candidate):
        return None
    strict_go = _router.effective_policy(
        router_state.policy, router_state.preset) == "strict-go"
    if strict_go and not _router.is_safe_go_model(candidate):
        return None
    bare = _router.bare(candidate)
    if bare in router_state.cooling:
        return None
    family = _router.family_of(candidate)
    if role == "sentinel":
        if bare.startswith(_router.GO_PREFIX) and not _router.is_zdr_go_model(candidate):
            return None
        wrote_families = {_router.family_of(m) for m in router_state.wrote}
        if bare in router_state.wrote or family in wrote_families:
            return None
    elif role == "auditor":
        if family in {_router.family_of(m) for m in router_state.wrote}:
            return None
    elif role == "queen":
        if router_state.lead and family == _router.family_of(router_state.lead):
            return None
    return candidate


def _validate_state(state, root: Path) -> None:
    """Fail closed on any malformed/untrusted store content.

    Every counter, pool invariant, and in-flight entry shape is
    checked so a parseable-but-corrupt store raises SwarmStoreError
    instead of distorting budgets or crashing callers with KeyError.
    """
    if not isinstance(state, dict):
        raise SwarmStoreError("swarm store is not a JSON object")
    # Depth bound: legitimate stores nest <10 deep; hostile nesting at
    # depth 350-500 would escape deepcopy/json.dump as bare
    # RecursionError instead of SwarmStoreError.
    stack = [(state, 0)]
    while stack:
        value, depth = stack.pop()
        if depth > 64:
            raise SwarmStoreError("swarm store nesting too deep (fail closed)")
        if isinstance(value, dict):
            stack.extend((v, depth + 1) for v in value.values())
        elif isinstance(value, list):
            stack.extend((v, depth + 1) for v in value)
    if type(state.get("schema")) is not int or state.get("schema") != SCHEMA:
        raise SwarmStoreError(f"unsupported swarm store schema {state.get('schema')!r}")
    for key in ("dispatches_used", "failures", "max_dispatches", "max_failures",
                "max_concurrency", "max_waves", "current_wave", "seq"):
        if not _is_int(state.get(key)) or state[key] < 0:
            raise SwarmStoreError(f"swarm store field {key!r} invalid: {state.get(key)!r}")
    if state["max_dispatches"] < 1 or state["max_concurrency"] < 1 or state["max_waves"] < 1:
        raise SwarmStoreError("swarm store limits must be >= 1")
    if state["dispatches_used"] > state["max_dispatches"]:
        raise SwarmStoreError("swarm store dispatches_used exceeds max_dispatches")
    if not isinstance(state.get("halted"), bool):
        raise SwarmStoreError("swarm store field 'halted' invalid")
    if state.get("halt_reason") is not None and not isinstance(state.get("halt_reason"), str):
        raise SwarmStoreError("swarm store field 'halt_reason' invalid")
    for key in ("policy", "preset"):
        if state.get(key) is not None and not isinstance(state.get(key), str):
            raise SwarmStoreError(f"swarm store field {key!r} invalid")
    try:
        allocation = validate_allocation(state.get("allocation"), total=state["max_dispatches"])
    except AllocationError as exc:
        raise SwarmStoreError(f"invalid allocation in swarm store: {exc}") from exc
    state["allocation"] = allocation
    pools = state.get("pools")
    if not isinstance(pools, dict) or set(pools) != set(POOLS) or any(
            not _is_int(v) or v < 0 for v in pools.values()):
        raise SwarmStoreError("swarm store pools are invalid")
    if sum(pools.values()) + state["dispatches_used"] != state["max_dispatches"]:
        raise SwarmStoreError(
            "swarm store pool/counter invariant violated: "
            "sum(pools) + dispatches_used != max_dispatches")
    for key in ("waves", "in_flight", "decisions", "wrote", "waiting_kinds"):
        if not isinstance(state.get(key), list):
            raise SwarmStoreError(f"swarm store field {key!r} invalid")
    if not isinstance(state.get("cooling"), dict) or any(
            not isinstance(k, str) or not _is_int(v) for k, v in state["cooling"].items()):
        raise SwarmStoreError("swarm store field 'cooling' invalid")
    if any(not isinstance(m, str) for m in state["wrote"]):
        raise SwarmStoreError("swarm store field 'wrote' invalid")
    if any(not isinstance(k, str) or k not in DRAW_ORDER for k in state["waiting_kinds"]):
        raise SwarmStoreError("swarm store field 'waiting_kinds' invalid")
    if any(not isinstance(d, dict) for d in state["decisions"]):
        raise SwarmStoreError("swarm store decisions malformed")
    for entry in state["in_flight"]:
        if not isinstance(entry, dict):
            raise SwarmStoreError("swarm store in_flight entry malformed")
        for field in ("reservation_id", "kind", "pool", "agent", "role"):
            if not isinstance(entry.get(field), str) or not entry.get(field):
                raise SwarmStoreError(f"swarm store in_flight entry missing {field!r}")
        if entry["pool"] not in POOLS or entry["kind"] not in DRAW_ORDER \
                or entry["pool"] not in DRAW_ORDER[entry["kind"]]:
            raise SwarmStoreError("swarm store in_flight entry kind/pool invalid")
        if not isinstance(entry.get("provider_started"), bool):
            raise SwarmStoreError("swarm store in_flight entry 'provider_started' invalid")
        if entry.get("model") is not None and not isinstance(entry.get("model"), str):
            raise SwarmStoreError("swarm store in_flight entry 'model' invalid")
    if len(state["in_flight"]) > state["dispatches_used"]:
        raise SwarmStoreError(
            "swarm store in_flight count exceeds dispatches_used "
            "(refund would underflow the counter)")
    if state["seq"] != len(state["decisions"]):
        raise SwarmStoreError("swarm store seq does not match decision log length")
    if not 1 <= state["current_wave"] <= max(1, len(state["waves"])):
        raise SwarmStoreError("swarm store current_wave out of range")
    seen_task_ids = set()
    for expected, wave in enumerate(state["waves"], start=1):
        if not isinstance(wave, dict) or not _is_int(wave.get("index")) \
                or wave["index"] != expected or not isinstance(wave.get("tasks"), list):
            raise SwarmStoreError("swarm store wave malformed")
        wave["tasks"] = [_validate_task(t) for t in wave["tasks"]]
        for t in wave["tasks"]:
            if t["id"] in seen_task_ids:
                raise SwarmStoreError(f"swarm store duplicate task id {t['id']!r}")
            seen_task_ids.add(t["id"])


class SwarmStore:
    """Single-swarm portable store at ``<root>/.unimatrix/swarm-state.json``."""

    def __init__(self, root, clock: Optional[Callable[[], int]] = None):
        self.root = Path(root)
        self.dir = self.root / ".unimatrix"
        self.path = self.dir / "swarm-state.json"
        self.lock_path = self.dir / "swarm-state.lock"
        self._clock = clock or _now_ms

    # -- low-level locked persistence ------------------------------------
    @contextmanager
    def _locked(self):
        if self.dir.is_symlink():
            raise SwarmStoreError("'.unimatrix' dir is a symlink")
        try:
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as exc:
            raise SwarmStoreError(
                f"swarm store dir unusable (fail closed): {exc}") from exc
        if self.dir.is_symlink():
            raise SwarmStoreError("'.unimatrix' dir is a symlink")
        # O_NOFOLLOW: a planted symlink at the lock path must fail
        # closed, never silently lock a different inode (split-brain).
        try:
            fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise SwarmStoreError(f"swarm lock file unusable (fail closed): {exc}") from exc
        try:
            locked_stat = os.fstat(fd)
            try:
                path_stat = os.lstat(self.lock_path)
            except OSError as exc:
                raise SwarmStoreError(
                    f"swarm lock file vanished (fail closed): {exc}") from exc
            if (locked_stat.st_dev, locked_stat.st_ino) != (path_stat.st_dev, path_stat.st_ino):
                raise SwarmStoreError("swarm lock file identity changed under open (fail closed)")
            fcntl.flock(fd, fcntl.LOCK_EX)
            # Re-verify identity after acquiring: an unlink/recreate
            # racing the open must not leave us holding an orphan inode.
            try:
                path_stat = os.lstat(self.lock_path)
            except OSError as exc:
                raise SwarmStoreError(f"swarm lock file vanished (fail closed): {exc}") from exc
            if (locked_stat.st_dev, locked_stat.st_ino) != (path_stat.st_dev, path_stat.st_ino):
                raise SwarmStoreError("swarm lock file identity changed under lock (fail closed)")
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _load_unlocked(self) -> dict:
        if self.dir.is_symlink():
            raise SwarmStoreError("'.unimatrix' dir is a symlink")
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return _fresh_state(self.root)
        except OSError as exc:
            raise SwarmStoreError(f"swarm store unreadable (fail closed): {exc}") from exc
        try:
            with os.fdopen(fd, encoding="utf-8") as fh:
                state = json.load(fh)
        except (ValueError, RecursionError, OSError) as exc:
            # ValueError covers JSONDecodeError (incl. int-digit-limit)
            # and UnicodeDecodeError; RecursionError covers hostile nesting.
            raise SwarmStoreError(f"swarm store corrupt (fail closed): {exc}") from exc
        _validate_state(state, self.root)
        return state

    def _save_unlocked(self, state: dict) -> None:
        state["updated_at_ms"] = self._clock()
        _validate_state(state, self.root)
        # mkstemp: O_EXCL, 0600, unpredictable name — a pre-planted
        # symlink at a predictable tmp path cannot redirect the write.
        fd, tmp_name = tempfile.mkstemp(dir=str(self.dir), prefix=".swarm-state.json.tmp-")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, indent=2, sort_keys=True)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    def _log(self, state: dict, entry: dict) -> int:
        seq = state["seq"]
        state["seq"] = seq + 1
        state["decisions"].append({"seq": seq, "ts_ms": self._clock(), **entry})
        return seq

    def snapshot(self) -> dict:
        with self._locked():
            return copy.deepcopy(self._load_unlocked())

    def read_snapshot(self) -> dict:
        """Zero-write lockless read for presentation layers (M5).

        Never creates the dir/lock/state file (unlike `snapshot()`,
        whose `_locked()` mkdirs + O_CREATs the lock). Safe against
        concurrent writers because saves are atomic `os.replace`
        (`_save_unlocked`): a reader sees a whole old or new file.
        Missing file returns the in-memory fresh-state shape. NOT for
        mutation paths — every write must go through `_locked()`.
        """
        return copy.deepcopy(self._load_unlocked())

    # -- lifecycle ---------------------------------------------------------
    def init_swarm(self, goal: str = "", *, swarm_id: str = "swarm-1",
                   policy: str = "strict-go", preset: Optional[str] = "opencode-go",
                   max_concurrency=None, max_dispatches=None, max_failures=None,
                   max_waves=None, allocation=None, objective=None) -> dict:
        with self._locked():
            if self.path.exists():
                existing = self._load_unlocked()
                if existing["dispatches_used"] or existing["in_flight"] or existing["decisions"]:
                    raise SwarmStoreError(
                        "swarm already initialized and spent; use a new root/mission")
                state = existing
            else:
                state = _fresh_state(self.root)
            if allocation is not None:
                alloc = validate_allocation(allocation, total=max_dispatches)
            elif max_dispatches is not None:
                alloc = validate_allocation(DEFAULT_ALLOCATION, total=max_dispatches)
            else:
                alloc = dict(DEFAULT_ALLOCATION)
            state.update({
                "swarm_id": swarm_id, "goal": goal, "policy": policy, "preset": preset,
                "max_concurrency": _router.clamp_concurrency(
                    _router.DEFAULT_MAX_CONCURRENCY if max_concurrency is None else max_concurrency),
                "max_dispatches": sum(alloc.values()),
                "max_failures": _router.DEFAULT_MAX_FAILURES if max_failures is None else max_failures,
                "max_waves": _router.DEFAULT_MAX_WAVES if max_waves is None else max_waves,
                "allocation": alloc, "pools": dict(alloc),
                "dispatches_used": 0, "failures": 0, "current_wave": 1,
                "active": True, "halted": False, "halt_reason": None,
                "objective": objective,
            })
            self._log(state, {"type": "init", "swarm_id": swarm_id,
                              "allocation": alloc, "policy": policy})
            self._save_unlocked(state)
            return copy.deepcopy(state)

    def configure_allocation(self, allocation) -> dict:
        """Reconfigure pools before any dispatch has been admitted."""
        alloc = validate_allocation(allocation)
        with self._locked():
            state = self._load_unlocked()
            if state["dispatches_used"] or state["in_flight"]:
                raise AllocationError(
                    "allocation is locked once dispatches have been admitted")
            state["allocation"] = alloc
            state["pools"] = dict(alloc)
            state["max_dispatches"] = sum(alloc.values())
            self._log(state, {"type": "configure_allocation", "allocation": alloc})
            self._save_unlocked(state)
            return copy.deepcopy(state)

    # -- reservations --------------------------------------------------------
    def _deny(self, state, kind, reason, message, checkpoint_required, agent, role) -> Denial:
        # Checkpoint-and-wait registers whenever the requested kind has
        # no drawable capacity: its own pools are empty (pool_exhausted)
        # or the mission budget/breaker is spent (for verification this
        # is the reachable exhaustion path — its draw order spans all
        # pools, so pool_exhausted implies total exhaustion).
        if kind not in state["waiting_kinds"] and reason in ("pool_exhausted", "budget_exhausted"):
            state["waiting_kinds"].append(kind)
        self._log(state, {"type": "deny", "kind": kind, "reason": reason,
                          "agent": agent, "role": role,
                          "checkpoint_required": checkpoint_required})
        return Denial(kind=kind, reason=reason, message=message,
                      checkpoint_required=checkpoint_required, agent=agent, role=role)

    @staticmethod
    def _kind_satisfiable(state, kind) -> bool:
        return (state["dispatches_used"] < state["max_dispatches"]
                and state["failures"] < state["max_failures"]
                and not state["halted"]
                and any(state["pools"][p] > 0 for p in DRAW_ORDER[kind]))

    def _maybe_clear_halt(self, state) -> None:
        """Auto-clear a budget-exhaustion halt after a refund restores
        capacity (circuit-breaker halts clear via ``recover_swarm``,
        which resets the failure count). Also prunes waiting kinds
        that are satisfiable again."""
        if (state["halted"]
                and not (state["halt_reason"] or "").startswith("circuit breaker")
                and state["dispatches_used"] < state["max_dispatches"]
                and state["failures"] < state["max_failures"]):
            state["halted"] = False
            state["halt_reason"] = None
        state["waiting_kinds"] = [
            k for k in state["waiting_kinds"] if not self._kind_satisfiable(state, k)]

    def _admit_unlocked(self, state, kind, agent, model, role, task_id
                        ) -> Union[Reservation, Denial]:
        """Admission core; caller holds the lock and saves."""
        if kind == "verification" and role not in ("auditor", "sentinel"):
            return self._deny(
                state, kind, "role_kind_mismatch",
                f"verification budget may only be drawn by auditor/sentinel "
                f"roles, not {role!r} (agent {agent!r})", False, agent, role)
        if model:
            if role == "auditor" and any(
                    _router.family_of(model) == _router.family_of(writer)
                    for writer in state["wrote"]):
                return self._deny(
                    state, kind, "policy_violation",
                    "An independent auditor family is required; no dispatch spent.",
                    False, agent, role)
            if _router.is_training_model(model):
                return self._deny(
                    state, kind, "policy_violation",
                    f"training-contributor model {model!r} is never admissible",
                    False, agent, role)
            strict = (_router.effective_policy(state.get("policy") or "strict-go",
                                               state.get("preset")) == "strict-go")
            if strict and not _router.is_safe_go_model(model):
                return self._deny(
                    state, kind, "policy_violation",
                    f"model {model!r} is not an admissible Go model under "
                    f"policy {state.get('policy')!r}", False, agent, role)
        if state["dispatches_used"] >= state["max_dispatches"]:
            state["halted"] = True
            state["halt_reason"] = (
                f"dispatch budget exhausted "
                f"({state['dispatches_used']}/{state['max_dispatches']})")
            return self._deny(state, kind, "budget_exhausted", state["halt_reason"],
                              True, agent, role)
        if state["failures"] >= state["max_failures"]:
            state["halted"] = True
            state["halt_reason"] = (
                f"circuit breaker tripped after {state['failures']} failures")
            return self._deny(state, kind, "circuit_breaker", state["halt_reason"],
                              True, agent, role)
        if state["halted"]:
            return self._deny(state, kind, "halted",
                              state["halt_reason"] or "swarm halted", True, agent, role)
        if len(state["in_flight"]) >= state["max_concurrency"]:
            return self._deny(
                state, kind, "concurrency_full",
                f"concurrency full ({len(state['in_flight'])}/{state['max_concurrency']} "
                "in flight); wait for completion", False, agent, role)
        drawn = next((p for p in DRAW_ORDER[kind] if state["pools"][p] > 0), None)
        if drawn is None:
            return self._deny(
                state, kind, "pool_exhausted",
                f"{kind} dispatch budget exhausted: no capacity in "
                f"{list(DRAW_ORDER[kind])}; checkpoint and wait for budget "
                "recovery (verification capacity is never force-admitted)",
                True, agent, role)
        state["pools"][drawn] -= 1
        state["dispatches_used"] += 1
        if kind in state["waiting_kinds"]:
            state["waiting_kinds"].remove(kind)
        if model and _router.WRITER_ROLES.get(role) and not _router.is_training_model(model):
            bare_model = _router.bare(model)
            if bare_model not in state["wrote"]:
                state["wrote"].append(bare_model)
        seq = self._log(state, {"type": "admit", "kind": kind, "pool": drawn,
                                "agent": agent, "role": role, "model": model,
                                "task_id": task_id})
        reservation_id = f"rsv-{seq:06d}"
        entry = {"reservation_id": reservation_id, "kind": kind, "pool": drawn,
                 "agent": agent, "role": role, "model": model, "task_id": task_id,
                 "seq": seq, "started_at_ms": self._clock(), "provider_started": False}
        state["in_flight"].append(entry)
        return Reservation(reservation_id=reservation_id, kind=kind, pool=drawn,
                           agent=agent, role=role, model=model, seq=seq,
                           task_id=task_id)

    def admit(self, kind: str, agent: str, model: Optional[str] = None,
              role: Optional[str] = None, task_id: Optional[str] = None
              ) -> Union[Reservation, Denial]:
        """Atomically reserve one dispatch from per-kind pools (see module doc).

        Role is always derived from ``agent`` — a caller-supplied
        ``role`` cannot spoof auditor/sentinel pool access or writer
        attribution.
        """
        if kind not in DRAW_ORDER:
            raise ValueError(f"unknown reservation kind {kind!r}; expected one of {sorted(DRAW_ORDER)}")
        role = _router.resolve_role(agent)
        with self._locked():
            state = self._load_unlocked()
            result = self._admit_unlocked(state, kind, agent, model, role, task_id)
            self._save_unlocked(state)
            return result

    def _find_in_flight(self, state, reservation_id) -> dict:
        for entry in state["in_flight"]:
            if entry["reservation_id"] == reservation_id:
                return entry
        raise KeyError(f"unknown reservation {reservation_id!r}")

    def mark_provider_started(self, reservation_id: str) -> None:
        """Record that the provider call is being dispatched.

        After this point the reservation is spent: cancellation no
        longer refunds (accurate accounting, no free retries).
        """
        with self._locked():
            state = self._load_unlocked()
            entry = self._find_in_flight(state, reservation_id)
            entry["provider_started"] = True
            self._log(state, {"type": "provider_started",
                              "reservation_id": reservation_id, "kind": entry["kind"]})
            self._save_unlocked(state)

    def complete(self, reservation_id: str, outcome: str = "done") -> None:
        if outcome not in ("done", "failed"):
            raise ValueError(f"outcome must be 'done' or 'failed', got {outcome!r}")
        with self._locked():
            state = self._load_unlocked()
            entry = self._find_in_flight(state, reservation_id)
            state["in_flight"].remove(entry)
            if outcome == "failed":
                state["failures"] += 1
                model = entry.get("model")
                if model:
                    state["cooling"][_router.bare(model)] = self._clock()
                if state["failures"] >= state["max_failures"]:
                    state["halted"] = True
                    state["halt_reason"] = (
                        f"circuit breaker tripped after {state['failures']} failures")
            if entry.get("task_id"):
                for wave in state["waves"]:
                    for task in wave["tasks"]:
                        if task["id"] == entry["task_id"]:
                            task["status"] = "done" if outcome == "done" else "failed"
                            task["finished_at_ms"] = self._clock()
            self._log(state, {"type": "complete", "reservation_id": reservation_id,
                              "kind": entry["kind"], "outcome": outcome,
                              "model": entry.get("model")})
            self._save_unlocked(state)

    def cancel(self, reservation_id: str) -> str:
        """Cancel an in-flight reservation.

        Returns ``"refunded"`` (origin pool restored; only when no
        provider resources were consumed) or ``"spent"``.
        """
        with self._locked():
            state = self._load_unlocked()
            entry = self._find_in_flight(state, reservation_id)
            state["in_flight"].remove(entry)
            if entry["provider_started"]:
                result = "spent"
            else:
                state["pools"][entry["pool"]] += 1
                state["dispatches_used"] -= 1
                result = "refunded"
                self._maybe_clear_halt(state)
            self._log(state, {"type": f"cancel_{result}",
                              "reservation_id": reservation_id,
                              "kind": entry["kind"], "pool": entry["pool"]})
            self._save_unlocked(state)
            return result

    def recover(self) -> dict:
        """Startup reconciliation of stranded in-flight reservations.

        Unstarted reservations refund to their origin pool; started
        ones are marked spent. Reconciliation is recorded in the
        decision log. Call only at session startup, before new
        admissions — it clears ALL in-flight entries by design.
        """
        with self._locked():
            state = self._load_unlocked()
            refunded = spent = 0
            for entry in list(state["in_flight"]):
                if entry["provider_started"]:
                    spent += 1
                    self._log(state, {"type": "recover_spent",
                                      "reservation_id": entry["reservation_id"],
                                      "kind": entry["kind"], "pool": entry["pool"]})
                else:
                    state["pools"][entry["pool"]] += 1
                    state["dispatches_used"] -= 1
                    refunded += 1
                    self._log(state, {"type": "recover_refund",
                                      "reservation_id": entry["reservation_id"],
                                      "kind": entry["kind"], "pool": entry["pool"]})
            state["in_flight"] = []
            self._maybe_clear_halt(state)
            for wave in state["waves"]:
                for task in wave["tasks"]:
                    if task["status"] == "running":
                        task["status"] = "pending"
            self._log(state, {"type": "recover", "refunded": refunded, "spent": spent})
            self._save_unlocked(state)
            return {"refunded": refunded, "spent": spent}

    def recover_swarm(self) -> None:
        """Baseline ``/drones recover``: reset failures/halt (pools stay spent)."""
        with self._locked():
            state = self._load_unlocked()
            state["failures"] = 0
            state["halted"] = False
            state["halt_reason"] = None
            state["waiting_kinds"] = []
            self._log(state, {"type": "recover_swarm"})
            self._save_unlocked(state)

    def checkpoint(self, note: str) -> str:
        with self._locked():
            state = self._load_unlocked()
            text = f"[Swarm {state['swarm_id']} wave {state['current_wave']}] {note[:220]}"
            state["last_checkpoint"] = text
            self._log(state, {"type": "checkpoint", "note": text,
                              "waiting_kinds": list(state["waiting_kinds"])})
            self._save_unlocked(state)
            return text

    # -- routing integration ---------------------------------------------------
    def _router_state_from(self, snap, used=None, lead=None) -> _router.RouterState:
        now = self._clock()
        cooling = {m for m, ts in snap["cooling"].items() if now - int(ts) < COOLDOWN_MS}
        return _router.RouterState(
            policy=snap.get("policy") or "strict-go",
            preset=snap.get("preset"), used=used, lead=lead,
            cooling=cooling, wrote=set(snap["wrote"]),
            dispatches_used=snap["dispatches_used"],
            max_dispatches=snap["max_dispatches"],
            failures=snap["failures"], max_failures=snap["max_failures"])

    def router_state(self, used=None, lead=None) -> _router.RouterState:
        return self._router_state_from(self.snapshot(), used=used, lead=lead)

    @staticmethod
    def _find_task(state, task_id):
        for wave in state["waves"]:
            for task in wave["tasks"]:
                if task["id"] == task_id:
                    return wave, task
        return None, None

    def _consume_approval_unlocked(self, state, gate, task_id=None):
        """Match+mark an approval in memory only (caller saves).

        Returns the matched task id or None. Only tasks that are
        approval-gated (``requires_approval``), approved, and not yet
        consumed match; an empty ``approval_reasons`` list matches
        nothing (baseline ``?? []`` semantics). When ``task_id`` is
        given, only that task can match.
        """
        for wave in state["waves"]:
            if wave["index"] != state["current_wave"]:
                continue
            for task in wave["tasks"]:
                if task_id is not None and task["id"] != task_id:
                    continue
                if not task.get("requires_approval") or not task.get("approved") \
                        or task.get("approved_consumed"):
                    continue
                wanted = set(task.get("approval_reasons") or [])
                if set(gate.reasons) <= wanted:
                    task["approved_consumed"] = True
                    return task["id"]
        return None

    def route_and_reserve(self, agent: str, configured, kind: str, used=None,
                          lead=None, task_id: Optional[str] = None,
                          approval_text: Optional[str] = None,
                          role_models=None):
        """Route via pure policy, then atomically reserve budget.

        Returns ``(decision, reservation_or_denial)``. Routing,
        approval consumption, and admission all happen under one
        store lock: a denial at any step is recorded exactly once,
        and a single-use approval is never burned by an admission
        that fails (it is restored before save). The store admission
        is authoritative; the pure router mirrors it from the same
        in-memory snapshot.

        ``configured=None`` (and only ``None``) consults persisted drone
        role preferences — ``harness.preferences.role_models()``, loaded
        lazily, or the ``role_models`` mapping injected here (keyed by
        router role, e.g. ``"builder"``). Any explicit caller config,
        including ``[]``, takes precedence and preferences are not even
        loaded. An eligible preference (see
        :func:`_eligible_role_preference`) is passed to the router as the
        configured model and promoted to the front of its list, keeping
        the router's choices as fallbacks; policy, family, cooling, and
        approval constraints all still apply.
        """
        if kind not in DRAW_ORDER:
            raise ValueError(f"unknown reservation kind {kind!r}; expected one of {sorted(DRAW_ORDER)}")
        with self._locked():
            state = self._load_unlocked()
            router_state = self._router_state_from(state, used=used, lead=lead)
            preference = None
            effective_configured = configured
            if configured is None:
                role = _router.resolve_role(agent)
                from . import preferences
                prefs = role_models if role_models is not None else preferences.role_models()
                candidate = prefs.get(role) if isinstance(prefs, dict) else None
                preference = _eligible_role_preference(candidate, role, router_state)
                effective_configured = [preference] if preference else []
            decision = _router.route_drone(agent, effective_configured, router_state)
            if preference is not None and not decision.blocked:
                bare_pref = _router.bare(preference)
                decision.model = [preference, *(
                    m for m in decision.model if _router.bare(m) != bare_pref)]
                decision.note = f"{decision.note}; role preference"
            if decision.blocked:
                reason = ("circuit_breaker" if "circuit breaker" in decision.blocked
                          else "budget_exhausted")
                if reason == "budget_exhausted":
                    state["halted"] = True
                    state["halt_reason"] = (
                        f"dispatch budget exhausted "
                        f"({state['dispatches_used']}/{state['max_dispatches']})")
                else:
                    state["halted"] = True
                    state["halt_reason"] = (
                        f"circuit breaker tripped after {state['failures']} failures")
                denial = self._deny(state, kind, reason, state["halt_reason"],
                                    True, agent, decision.role)
                self._save_unlocked(state)
                return decision, denial

            gate = (_router.check_approval_gate(
                        approval_text, kind="subagent", agent=agent, role=decision.role)
                    if approval_text is not None else None)
            _, task = self._find_task(state, task_id) if task_id else (None, None)
            needs_approval = bool(
                (gate and gate.requires_approval)
                or (task is not None and task.get("requires_approval")))
            matched_id = None
            consumed_task = None
            if needs_approval:
                reasons = (list(gate.reasons) if (gate and gate.requires_approval)
                           else list((task or {}).get("approval_reasons") or []))
                if gate is None or not gate.requires_approval:
                    denial = self._deny(
                        state, kind, "approval_required",
                        "approval required: " + ", ".join(reasons),
                        False, agent, decision.role)
                    self._save_unlocked(state)
                    return decision, denial
                matched_id = self._consume_approval_unlocked(state, gate, task_id)
                if matched_id is None:
                    denial = self._deny(
                        state, kind, "approval_required",
                        "approval required: " + ", ".join(gate.reasons),
                        False, agent, decision.role)
                    self._save_unlocked(state)
                    return decision, denial
                _, consumed_task = self._find_task(state, matched_id)

            model = decision.model[0] if decision.model else None
            result = self._admit_unlocked(
                state, kind, agent, model, decision.role,
                matched_id or task_id)
            if isinstance(result, Denial) and consumed_task is not None:
                # Admission failed: do not burn the human's approval.
                consumed_task["approved_consumed"] = False
            elif consumed_task is not None:
                self._log(state, {"type": "approval_consumed",
                                  "task_id": matched_id, "reasons": gate.reasons})
            self._save_unlocked(state)
            return decision, result

    # -- waves / approvals -------------------------------------------------------
    def add_wave(self, name: str) -> int:
        with self._locked():
            state = self._load_unlocked()
            if len(state["waves"]) >= state["max_waves"]:
                raise SwarmStoreError(f"max waves ({state['max_waves']}) reached")
            index = len(state["waves"]) + 1
            state["waves"].append({"index": index, "name": name, "tasks": []})
            state["current_wave"] = index
            self._log(state, {"type": "wave_add", "index": index, "name": name})
            self._save_unlocked(state)
            return index

    def add_task(self, wave_index: int, task: dict) -> dict:
        normalized = _validate_task(task)
        # Baseline spawn derivation (drones.ts wave add): approvals are
        # minted ONLY by approve_task — caller payload can never arrive
        # pre-approved, and a destructive title cannot be un-gated by
        # passing requires_approval=False.
        normalized["approved"] = False
        normalized["approved_consumed"] = False
        gate = _router.check_approval_gate(
            normalized["title"], kind="subagent", role=normalized.get("role"))
        normalized["requires_approval"] = bool(
            gate.requires_approval or task.get("requires_approval", False))
        if gate.requires_approval:
            merged = set(normalized.get("approval_reasons") or []) | set(gate.reasons)
            normalized["approval_reasons"] = sorted(merged)
        if normalized["requires_approval"]:
            normalized["status"] = "blocked-approval"
        with self._locked():
            state = self._load_unlocked()
            wave = next((w for w in state["waves"] if w["index"] == wave_index), None)
            if wave is None:
                raise SwarmStoreError(f"no wave with index {wave_index}")
            if any(t["id"] == normalized["id"] for w in state["waves"] for t in w["tasks"]):
                raise SwarmStoreError(f"duplicate task id {normalized['id']!r}")
            wave["tasks"].append(normalized)
            active = [t for t in wave["tasks"] if t["status"] not in ("done", "failed")]
            validation = _router.validate_wave(
                active, max_concurrency=state["max_concurrency"])
            if not validation.ok:
                wave["tasks"].remove(normalized)
                raise SwarmStoreError(
                    "wave validation failed: " + "; ".join(validation.errors))
            self._log(state, {"type": "task_add", "wave": wave_index,
                              "task_id": normalized["id"]})
            self._save_unlocked(state)
            return copy.deepcopy(normalized)

    def approve_task(self, task_id: str) -> None:
        with self._locked():
            state = self._load_unlocked()
            for wave in state["waves"]:
                for task in wave["tasks"]:
                    if task["id"] == task_id:
                        if not task.get("requires_approval"):
                            raise SwarmStoreError(
                                f"task {task_id!r} is not approval-gated; "
                                "nothing to approve")
                        if task.get("status") == "failed":
                            raise SwarmStoreError(
                                f"task {task_id!r} was rejected/failed; "
                                "cannot approve")
                        task["approved"] = True
                        task["approved_consumed"] = False
                        if task["status"] == "blocked-approval":
                            task["status"] = "pending"
                        self._log(state, {"type": "approve", "task_id": task_id})
                        self._save_unlocked(state)
                        return
            raise KeyError(f"unknown task {task_id!r}")

    def reject_task(self, task_id: str, reason: str = "") -> None:
        """Explicitly reject a pending approval-gated task without admitting it."""
        clean_reason = str(reason or "").strip()[:240]
        with self._locked():
            state = self._load_unlocked()
            for wave in state["waves"]:
                for task in wave["tasks"]:
                    if task["id"] == task_id:
                        if not task.get("requires_approval"):
                            raise SwarmStoreError(
                                f"task {task_id!r} is not approval-gated; "
                                "nothing to reject")
                        if task.get("approved"):
                            raise SwarmStoreError(
                                f"task {task_id!r} is already approved")
                        task["approved"] = False
                        task["approved_consumed"] = False
                        task["status"] = "failed"
                        task["note"] = (
                            f"rejected: {clean_reason}" if clean_reason
                            else "rejected by operator"
                        )
                        self._log(state, {
                            "type": "reject",
                            "task_id": task_id,
                            "reason": clean_reason or "rejected by operator",
                        })
                        self._save_unlocked(state)
                        return
            raise KeyError(f"unknown task {task_id!r}")

    def consume_approval(self, text: str, task_id: Optional[str] = None):
        """Baseline single-use approval consumption (reasons subset-match).

        Only approval-gated, approved, unconsumed tasks in the
        current wave match; ``task_id`` binds consumption to one task.
        Returns ``(ok, reasons)``; denial is logged exactly once.
        """
        gate = _router.check_approval_gate(text)
        if not gate.requires_approval:
            return True, []
        with self._locked():
            state = self._load_unlocked()
            matched_id = self._consume_approval_unlocked(state, gate, task_id)
            if matched_id is not None:
                self._log(state, {"type": "approval_consumed",
                                  "task_id": matched_id, "reasons": gate.reasons})
                self._save_unlocked(state)
                return True, gate.reasons
            self._log(state, {"type": "deny", "kind": "approval",
                              "reason": "approval_required", "reasons": gate.reasons})
            self._save_unlocked(state)
            return False, gate.reasons
