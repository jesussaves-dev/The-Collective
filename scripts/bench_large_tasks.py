"""Large synthetic software benchmark tasks (four realistic repositories).

Each task is a self-contained synthetic project of 25-45 files.  Checkers copy
the workspace to a temp directory, restore the visible tests from the copies
embedded here (so weakening them cannot help), add hidden evaluation tests,
and score each hidden test separately.  Reasons always carry a
``regressions: N`` line counting failed regression checks.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_queen_tasks import Task, _count_tests  # noqa: E402

__all__ = ["Task", "TASKS"]


def _large_check(visible_files, visible_sources, evaluation_source, visible_count):
    eval_name = "test_eval_extra.py"

    def check(workspace, answers):
        try:
            workspace = Path(workspace)
            if not workspace.is_dir():
                return 0.0, "workspace missing\nregressions: 0"
            with tempfile.TemporaryDirectory(prefix="benchlg-") as td:
                dest = Path(td) / "work"
                shutil.copytree(workspace, dest, ignore=shutil.ignore_patterns(
                    "__pycache__", ".pytest_cache", "*.pyc"))
                for rel, src in visible_sources.items():
                    p = dest / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(src, encoding="utf-8")
                eval_dir = dest / "_eval_extra"
                eval_dir.mkdir(parents=True, exist_ok=True)
                (eval_dir / eval_name).write_text(evaluation_source, encoding="utf-8")
                xml_path = Path(td) / "results.xml"
                env = dict(os.environ)
                env["PYTHONDONTWRITEBYTECODE"] = "1"
                env["PYTHONPATH"] = str(dest)
                cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                       f"--junitxml={xml_path}", *visible_files, f"_eval_extra/{eval_name}"]
                try:
                    subprocess.run(cmd, cwd=str(dest), env=env, timeout=45,
                                   capture_output=True, text=True)
                except subprocess.TimeoutExpired:
                    return 0.0, "test run timed out\nregressions: 0"
                if not xml_path.is_file():
                    return 0.0, "test run produced no results\nregressions: 0"
                root = ET.parse(str(xml_path)).getroot()
                vis_total = vis_bad = ev_total = ev_pass = reg_failed = 0
                failed = []
                for case in root.iter("testcase"):
                    ident = f"{case.get('classname', '')} {case.get('file', '')}"
                    name = case.get("name", "?")
                    bad = any(c.tag in ("failure", "error", "skipped") for c in list(case))
                    if eval_name.rstrip(".py") in ident or "_eval_extra" in ident:
                        ev_total += 1
                        if bad:
                            failed.append(name)
                            if name.startswith("test_reg_"):
                                reg_failed += 1
                        else:
                            ev_pass += 1
                    else:
                        vis_total += 1
                        if bad:
                            vis_bad += 1
                if ev_total == 0:
                    return 0.0, f"no scored tests ran\nregressions: {reg_failed}"
                score = ev_pass / ev_total
                note = ""
                if vis_total < visible_count or vis_bad:
                    score = 0.0
                    note = f"; visible tests missing/failing ({vis_total - vis_bad}/{vis_total})"
                reason = (f"{ev_pass}/{ev_total} scored tests passed{note}\n"
                          f"regressions: {reg_failed}\n"
                          f"failed: {', '.join(failed[:8]) if failed else 'none'}")
                return score, reason
        except Exception as exc:  # never raise
            return 0.0, f"checker error: {exc}\nregressions: 0"

    return check


def _check(visible_src, eval_src):
    return _large_check(["tests/test_visible.py"], {"tests/test_visible.py": visible_src},
                        eval_src, _count_tests(visible_src))


_FILLER = '''"""__TITLE__ helpers.

Independent utility module: records, buckets, labels, formatting and a
small in-memory index.  Kept dependency-free on purpose.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class __PASCAL__Record:
    id: int
    name: str
    value: int
    status: str = "active"
    note: str = ""
    tags: list = field(default_factory=list)


def clamp___SLUG__(value, low=0, high=__HIGH__):
    """Clamp *value* into the inclusive range [low, high]."""
    if value < low:
        return low
    if value > high:
        return high
    return value


def bucket___SLUG__(value):
    """Return the __TITLE__ bucket name for a numeric value."""
    if value < __LOW__:
        return "__LABELONE__"
    if value < __MID__:
        return "__LABELTWO__"
    if value < __HIGH__:
        return "__LABELTHREE__"
    return "__LABELFOUR__"


def label_for___SLUG__(status):
    labels = {
        "active": "__TITLE__ active",
        "paused": "__TITLE__ paused",
        "done": "__TITLE__ complete",
    }
    return labels.get(str(status).lower(), "__TITLE__ unknown")


def format___SLUG__(record):
    """One-line human readable rendering of a record."""
    return "__PREFIX__%s=%s [%s]" % (record.name, record.value, label_for___SLUG__(record.status))


def scaled___SLUG__(value, factor=__FACTOR__):
    """Scale a value by *factor* and round to an integer."""
    return int(round(float(value) * float(factor)))


def summarize___SLUG__(records):
    """Totals by status for an iterable of records."""
    totals = {}
    counts = {}
    for record in records:
        totals[record.status] = totals.get(record.status, 0) + record.value
        counts[record.status] = counts.get(record.status, 0) + 1
    return {"totals": totals, "counts": counts, "count": sum(counts.values())}


def filter___SLUG__(records, min_value=0, statuses=None):
    """Records at or above *min_value*, optionally limited to *statuses*."""
    out = []
    for record in records:
        if record.value < min_value:
            continue
        if statuses is not None and record.status not in statuses:
            continue
        out.append(record)
    return out


def validate___SLUG__(record):
    """Raise ValueError unless *record* is a sane __TITLE__ record."""
    if not isinstance(record.id, int) or record.id <= 0:
        raise ValueError("__SLUG__ id must be a positive int")
    if not str(record.name).strip():
        raise ValueError("__SLUG__ name must not be empty")
    if record.value < 0:
        raise ValueError("__SLUG__ value must not be negative")
    if record.status not in ("active", "paused", "done"):
        raise ValueError("__SLUG__ status is not recognised: %r" % (record.status,))
    return record


def sort_key___SLUG__(record):
    """Canonical ordering: status, then descending value, then id."""
    return (record.status, -record.value, record.id)


def merge___SLUG__(base, override):
    """New dict: *override* wins per key, inputs are left untouched."""
    merged = dict(base)
    for key, value in dict(override).items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def describe___SLUG__(record):
    """Sentence describing a record, for logs and reports."""
    validate___SLUG__(record)
    return "%s %r has __TITLE__ value %d (%s)" % (
        label_for___SLUG__(record.status), record.name, record.value, record.note or "no note")


class __PASCAL__Index:
    """Tiny in-memory index over __TITLE__ records, keyed by id."""

    def __init__(self, records=()):
        self._by_id = {}
        for record in records:
            self.add(record)

    def add(self, record):
        validate___SLUG__(record)
        self._by_id[record.id] = record
        return record

    def get(self, record_id):
        return self._by_id.get(record_id)

    def remove(self, record_id):
        return self._by_id.pop(record_id, None) is not None

    def by_status(self, status):
        rows = [r for r in self._by_id.values() if r.status == status]
        return sorted(rows, key=sort_key___SLUG__)

    def all(self):
        return sorted(self._by_id.values(), key=lambda r: r.id)

    def __len__(self):
        return len(self._by_id)
'''


def _filler(slug, title, pascal, high=100, low=10, mid=50, factor="1.5",
            labels=("tiny", "small", "large", "huge"), prefix=""):
    src = _FILLER
    repl = {
        "__TITLE__": title, "__PASCAL__": pascal, "__SLUG__": slug,
        "__HIGH__": str(high), "__LOW__": str(low), "__MID__": str(mid),
        "__FACTOR__": str(factor), "__PREFIX__": prefix or (title[:2].lower() + ":"),
        "__LABELONE__": labels[0], "__LABELTWO__": labels[1],
        "__LABELTHREE__": labels[2], "__LABELFOUR__": labels[3],
    }
    for token, value in repl.items():
        src = src.replace(token, value)
    return src


def _fillers(specs, package):
    """specs: list of (relpath, slug, title, pascal, kwargs-dict)."""
    out = {}
    for rel, slug, title, pascal, kw in specs:
        out[f"{package}/{rel}"] = _filler(slug, title, pascal, **kw)
    return out

# ==========================================================================
# Task 1: lg-debug-cascade -- job scheduler with three independent root causes
# ==========================================================================

_T1_MODEL = '''"""Job model and lifecycle states."""
from __future__ import annotations

from dataclasses import dataclass, field

PENDING = "pending"
RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"
TERMINAL = (COMPLETED, FAILED, CANCELLED)


@dataclass
class Job:
    id: str
    name: str
    due_at: float
    priority: int = 5
    status: str = PENDING
    attempts: int = 0
    max_attempts: int = 3
    depends_on: tuple = ()
    payload: dict = field(default_factory=dict)
    seq: int = 0
    last_error: str = ""

    def as_dict(self):
        return {
            "id": self.id, "name": self.name, "due_at": self.due_at,
            "priority": self.priority, "status": self.status,
            "attempts": self.attempts, "max_attempts": self.max_attempts,
            "depends_on": list(self.depends_on), "payload": dict(self.payload),
            "seq": self.seq, "last_error": self.last_error,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            id=str(data["id"]), name=str(data["name"]), due_at=float(data["due_at"]),
            priority=int(data.get("priority", 5)), status=str(data.get("status", PENDING)),
            attempts=int(data.get("attempts", 0)), max_attempts=int(data.get("max_attempts", 3)),
            depends_on=tuple(data.get("depends_on", ())), payload=dict(data.get("payload", {})),
            seq=int(data.get("seq", 0)), last_error=str(data.get("last_error", "")),
        )


def sort_key(job):
    """Canonical claim order: earliest due, then priority, then submission order."""
    return (job.due_at, job.priority, job.seq, job.id)
'''

_T1_CLOCK = '''"""Clock abstraction: production uses time.time, tests use ManualClock."""
from __future__ import annotations

import time


class ManualClock:
    """Deterministic clock advanced explicitly by the caller."""

    def __init__(self, start=1000.0):
        self._now = float(start)

    def now(self):
        return self._now

    def advance(self, seconds):
        self._now += float(seconds)
        return self._now

    def set(self, value):
        self._now = float(value)
        return self._now


def system_clock():
    return time.time


class Deadline:
    """A due time plus the clock that produced it."""

    def __init__(self, due_at, clock=None):
        self.due_at = float(due_at)
        self._clock = clock or system_clock

    def remaining(self, at=None):
        now = float(at) if at is not None else float(self._clock())
        return self.due_at - now

    def overdue(self, at=None):
        return self.remaining(at) < 0

    def __repr__(self):
        return "Deadline(due_at=%r)" % (self.due_at,)
'''

_T1_BACKOFF_BUGGY = '''"""Retry backoff: exponential delay between attempts of a failed job."""
from __future__ import annotations

DEFAULT_BASE_SECONDS = 10.0
DEFAULT_MAX_SECONDS = 300.0


def delay_for(attempt, base_seconds=DEFAULT_BASE_SECONDS, max_seconds=DEFAULT_MAX_SECONDS):
    """Seconds to wait before retry number *attempt* (attempts are 1-based).

    Retry 1 waits one base interval, retry 2 waits double, retry 3 waits
    four times the base, and so on, never exceeding *max_seconds*.
    """
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    if base_seconds <= 0 or max_seconds <= 0:
        raise ValueError("base and max seconds must be positive")
    delay = base_seconds * (2 ** attempt)
    return min(delay, max_seconds)


def next_due(now, attempt, base_seconds=DEFAULT_BASE_SECONDS, max_seconds=DEFAULT_MAX_SECONDS):
    """Absolute due time for the next attempt after a failure at *now*."""
    return float(now) + delay_for(attempt, base_seconds, max_seconds)
'''

_T1_BACKOFF_REF = _T1_BACKOFF_BUGGY.replace(
    "    delay = base_seconds * (2 ** attempt)\n",
    "    delay = base_seconds * (2 ** (attempt - 1))\n",
)

_T1_DEPS_BUGGY = '''"""Dependency readiness for jobs."""
from __future__ import annotations

from jobsched.model import COMPLETED, PENDING


def dependencies_met(job, by_id):
    """True when every dependency of *job* is present and completed."""
    for dep_id in job.depends_on:
        dep = by_id.get(dep_id)
        if dep is None:
            continue
        if dep.status != PENDING:
            return True
    return not job.depends_on or all(
        by_id.get(d) is not None and by_id[d].status == COMPLETED for d in job.depends_on)


def is_ready(job, by_id):
    """A job is ready when pending and all its dependencies completed."""
    if job.status != PENDING:
        return False
    return dependencies_met(job, by_id)


def ready_jobs(jobs):
    """All ready jobs from *jobs*, in submission order (caller sorts)."""
    by_id = {j.id: j for j in jobs}
    return [j for j in jobs if is_ready(j, by_id)]


def blocked_by(job, by_id):
    """Ids of dependencies that are missing or not yet completed."""
    out = []
    for dep_id in job.depends_on:
        dep = by_id.get(dep_id)
        if dep is None or dep.status != COMPLETED:
            out.append(dep_id)
    return out
'''

_T1_DEPS_REF = '''"""Dependency readiness for jobs."""
from __future__ import annotations

from jobsched.model import COMPLETED, PENDING


def dependencies_met(job, by_id):
    """True when every dependency of *job* is present and completed."""
    for dep_id in job.depends_on:
        dep = by_id.get(dep_id)
        if dep is None or dep.status != COMPLETED:
            return False
    return True


def is_ready(job, by_id):
    """A job is ready when pending and all its dependencies completed."""
    if job.status != PENDING:
        return False
    return dependencies_met(job, by_id)


def ready_jobs(jobs):
    """All ready jobs from *jobs*, in submission order (caller sorts)."""
    by_id = {j.id: j for j in jobs}
    return [j for j in jobs if is_ready(j, by_id)]


def blocked_by(job, by_id):
    """Ids of dependencies that are missing or not yet completed."""
    out = []
    for dep_id in job.depends_on:
        dep = by_id.get(dep_id)
        if dep is None or dep.status != COMPLETED:
            out.append(dep_id)
    return out
'''

_T1_STORE = '''"""In-memory job store."""
from __future__ import annotations

import threading


class JobStore:
    """Thread-safe container keeping submission order."""

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}
        self._seq = 0

    def add(self, job):
        with self._lock:
            self._seq += 1
            job.seq = self._seq
            self._jobs[job.id] = job
            return job

    def get(self, job_id):
        with self._lock:
            return self._jobs.get(job_id)

    def all(self):
        with self._lock:
            return list(self._jobs.values())

    def by_id(self):
        with self._lock:
            return dict(self._jobs)

    def remove(self, job_id):
        with self._lock:
            return self._jobs.pop(job_id, None) is not None

    def __len__(self):
        with self._lock:
            return len(self._jobs)


def pending_jobs(store):
    return [j for j in store.all() if j.status == "pending"]


def jobs_by_status(store, status):
    return [j for j in store.all() if j.status == status]
'''

_T1_EVENTS = '''"""Synchronous in-process event bus."""
from __future__ import annotations

import threading


class EventBus:
    """Subscribers run in subscription order, outside the bus lock."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subs = {}

    def subscribe(self, event, handler):
        with self._lock:
            self._subs.setdefault(event, []).append(handler)
        return handler

    def emit(self, event, payload=None):
        with self._lock:
            handlers = list(self._subs.get(event, ()))
        delivered = 0
        for handler in handlers:
            handler(payload)
            delivered += 1
        return delivered

    def subscriber_count(self, event):
        with self._lock:
            return len(self._subs.get(event, ()))


def record_into(log, event):
    """Build a handler appending (event, payload) tuples to *log*."""
    def handler(payload):
        log.append((event, payload))
    return handler
'''

_T1_DISPATCHER_BUGGY = '''"""Claiming: pick the next ready job and mark it running."""
from __future__ import annotations

import threading
import time

from jobsched.dependencies import ready_jobs
from jobsched.model import RUNNING
from jobsched.model import sort_key


class Dispatcher:
    """Hands out ready jobs exactly once, in canonical order."""

    def __init__(self, store):
        self._store = store
        self._lock = threading.Lock()

    def claim_next(self, now):
        """Atomically select the earliest ready job due at or before *now*.

        The selected job is marked running before this returns, so a
        concurrent caller must never receive the same job.
        """
        candidates = [j for j in ready_jobs(self._store.all()) if j.due_at <= now]
        if not candidates:
            return None
        job = min(candidates, key=sort_key)
        time.sleep(0.002)
        with self._lock:
            job.status = RUNNING
        return job

    def claim_many(self, now, limit):
        out = []
        for _ in range(limit):
            job = self.claim_next(now)
            if job is None:
                break
            out.append(job)
        return out
'''

_T1_DISPATCHER_REF = '''"""Claiming: pick the next ready job and mark it running."""
from __future__ import annotations

import threading

from jobsched.dependencies import ready_jobs
from jobsched.model import RUNNING
from jobsched.model import sort_key


class Dispatcher:
    """Hands out ready jobs exactly once, in canonical order."""

    def __init__(self, store):
        self._store = store
        self._lock = threading.Lock()

    def claim_next(self, now):
        """Atomically select the earliest ready job due at or before *now*.

        Selection and marking running happen under one lock, so a
        concurrent caller never receives the same job.
        """
        with self._lock:
            candidates = [j for j in ready_jobs(self._store.all()) if j.due_at <= now]
            if not candidates:
                return None
            job = min(candidates, key=sort_key)
            job.status = RUNNING
            return job

    def claim_many(self, now, limit):
        out = []
        for _ in range(limit):
            job = self.claim_next(now)
            if job is None:
                break
            out.append(job)
        return out
'''

_T1_SERVICE = '''"""Scheduler service facade tying store, dispatcher and retries together."""
from __future__ import annotations

from jobsched import backoff
from jobsched.clock import ManualClock
from jobsched.dispatcher import Dispatcher
from jobsched.events import EventBus
from jobsched.model import COMPLETED, FAILED, PENDING, Job
from jobsched.store import JobStore

RETRYABLE = frozenset({"timeout", "rate_limit", "upstream", "temporary"})


class SchedulerService:
    """Submit, claim, complete and fail jobs with retry scheduling."""

    def __init__(self, clock=None, base_seconds=backoff.DEFAULT_BASE_SECONDS,
                 max_seconds=backoff.DEFAULT_MAX_SECONDS):
        self.store = JobStore()
        self.dispatcher = Dispatcher(self.store)
        self.events = EventBus()
        self.clock = clock or ManualClock()
        self.base_seconds = float(base_seconds)
        self.max_seconds = float(max_seconds)

    def submit(self, job):
        if not str(job.id).strip():
            raise ValueError("job id must not be empty")
        if self.store.get(job.id) is not None:
            raise ValueError("duplicate job id: %s" % (job.id,))
        self.store.add(job)
        self.events.emit("job.submitted", job.id)
        return job

    def claim_next(self, now=None):
        return self.dispatcher.claim_next(self.clock.now() if now is None else now)

    def complete(self, job_id):
        job = self._require(job_id)
        job.status = COMPLETED
        self.events.emit("job.completed", job.id)
        return job

    def cancel(self, job_id):
        job = self._require(job_id)
        job.status = "cancelled"
        self.events.emit("job.cancelled", job.id)
        return job

    def fail(self, job_id, error="temporary", now=None):
        """Record a failure; reschedule with backoff while attempts remain."""
        job = self._require(job_id)
        at = self.clock.now() if now is None else float(now)
        job.attempts += 1
        job.last_error = str(error)
        if str(error) not in RETRYABLE or job.attempts >= job.max_attempts:
            job.status = FAILED
            self.events.emit("job.failed", job.id)
            return job
        job.status = PENDING
        job.due_at = backoff.next_due(at, job.attempts, self.base_seconds, self.max_seconds)
        self.events.emit("job.retried", job.id)
        return job

    def _require(self, job_id):
        job = self.store.get(job_id)
        if job is None:
            raise KeyError("unknown job: %s" % (job_id,))
        return job

    def get(self, job_id):
        return self.store.get(job_id)

    def list_jobs(self, status=None):
        jobs = self.store.all()
        if status is not None:
            jobs = [j for j in jobs if j.status == status]
        return sorted(jobs, key=lambda j: j.seq)


def make_job(job_id, due_at=1000.0, priority=5, name=None, **kw):
    return Job(id=job_id, name=name or job_id, due_at=float(due_at), priority=int(priority), **kw)
'''

_T1_SERIAL = '''"""JSON-serialisable views of jobs."""
from __future__ import annotations

import json

from jobsched.model import Job


def to_json(job):
    return json.dumps(job.as_dict(), sort_keys=True)


def from_json(text):
    return Job.from_dict(json.loads(text))


def dump_jobs(jobs):
    return json.dumps([j.as_dict() for j in jobs], indent=2, sort_keys=True)


def load_jobs(text):
    return [Job.from_dict(row) for row in json.loads(text)]


def export_rows(jobs):
    """Tab-separated rows for spreadsheets: id, name, status, attempts."""
    lines = ["id\\tname\\tstatus\\tattempts"]
    for job in jobs:
        lines.append("%s\\t%s\\t%s\\t%d" % (job.id, job.name, job.status, job.attempts))
    return "\\n".join(lines) + "\\n"
'''

_T1_VALIDATION = '''"""Input validation for jobs and schedules."""
from __future__ import annotations

from jobsched.model import TERMINAL


def validate_job(job):
    if not str(job.id).strip():
        raise ValueError("job id must not be empty")
    if not str(job.name).strip():
        raise ValueError("job name must not be empty")
    if job.due_at < 0:
        raise ValueError("due_at must not be negative")
    if job.priority < 0 or job.priority > 9:
        raise ValueError("priority must be between 0 and 9")
    if job.max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    if job.id in job.depends_on:
        raise ValueError("a job must not depend on itself")
    return job


def validate_schedule(jobs):
    """Validate a batch: individual validity, unique ids, acyclic deps."""
    seen = set()
    for job in jobs:
        validate_job(job)
        if job.id in seen:
            raise ValueError("duplicate job id: %s" % (job.id,))
        seen.add(job.id)
    by_id = {j.id: j for j in jobs}
    state = {}

    def visit(job_id, trail):
        state[job_id] = "visiting"
        for dep in by_id[job_id].depends_on:
            if dep not in by_id:
                continue
            if state.get(dep) == "visiting":
                raise ValueError("dependency cycle through %s" % (dep,))
            if state.get(dep) != "done":
                visit(dep, trail + [dep])
        state[job_id] = "done"

    for job in jobs:
        if state.get(job.id) != "done":
            visit(job.id, [job.id])
    return jobs


def is_terminal(job):
    return job.status in TERMINAL
'''

_T1_CONFIG = '''"""Scheduler configuration with layered defaults."""
from __future__ import annotations

from dataclasses import dataclass

DEFAULTS = {
    "base_seconds": 10.0,
    "max_seconds": 300.0,
    "max_attempts": 3,
    "claim_batch": 16,
}


@dataclass
class Config:
    base_seconds: float = DEFAULTS["base_seconds"]
    max_seconds: float = DEFAULTS["max_seconds"]
    max_attempts: int = DEFAULTS["max_attempts"]
    claim_batch: int = DEFAULTS["claim_batch"]

    @classmethod
    def from_dict(cls, data):
        merged = dict(DEFAULTS)
        for key, value in dict(data or {}).items():
            if key in merged:
                merged[key] = value
        return cls(**merged)

    def as_dict(self):
        return {
            "base_seconds": self.base_seconds, "max_seconds": self.max_seconds,
            "max_attempts": self.max_attempts, "claim_batch": self.claim_batch,
        }

    def retry_delay(self, attempt):
        from jobsched.backoff import delay_for
        return delay_for(attempt, self.base_seconds, self.max_seconds)
'''

_T1_METRICS = '''"""Counters describing scheduler activity."""
from __future__ import annotations


class Metrics:
    def __init__(self):
        self._counts = {}

    def incr(self, name, amount=1):
        self._counts[name] = self._counts.get(name, 0) + int(amount)
        return self._counts[name]

    def get(self, name):
        return self._counts.get(name, 0)

    def snapshot(self):
        return dict(self._counts)

    def reset(self):
        self._counts.clear()


def summarise(service):
    """Status counts for every job in *service*."""
    out = {}
    for job in service.store.all():
        out[job.status] = out.get(job.status, 0) + 1
    return out
'''

_T1_REPORTING = '''"""Human-readable reporting over a SchedulerService."""
from __future__ import annotations


def status_lines(service):
    lines = []
    for job in service.list_jobs():
        lines.append("%s %-10s attempts=%d due=%.0f" % (
            job.id, job.status, job.attempts, job.due_at))
    return lines


def due_soon(service, now, within=60.0):
    horizon = float(now) + float(within)
    return [j for j in service.list_jobs("pending") if j.due_at <= horizon]


def stuck_running(service):
    return [j.id for j in service.list_jobs("running")]
'''

_T1_LEGACY = '''"""Deprecated pre-1.0 in-memory scheduler.  Do not use in new code.

Kept only so old scripts that import it keep working until they migrate
to jobsched.service.SchedulerService.  It has no retry scheduling and no
dependency support; several release notes describe its behaviour.
"""
from __future__ import annotations

import warnings


class LegacyScheduler:
    """Old behaviour: plain FIFO list, no backoff, no dependencies."""

    def __init__(self):
        warnings.warn("LegacyScheduler is deprecated; use SchedulerService",
                      DeprecationWarning, stacklevel=2)
        self._queue = []

    def push(self, name):
        self._queue.append(name)
        return len(self._queue)

    def pop(self):
        return self._queue.pop(0) if self._queue else None

    def __len__(self):
        return len(self._queue)
'''

_T1_VISIBLE = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobsched.clock import ManualClock
from jobsched.model import Job
from jobsched.service import SchedulerService, make_job
from jobsched import serialization


def _service():
    return SchedulerService(clock=ManualClock(1000.0))


def test_claims_earliest_due_first():
    svc = _service()
    svc.submit(make_job("b", due_at=1010.0, priority=1))
    svc.submit(make_job("a", due_at=1000.0, priority=9))
    svc.submit(make_job("c", due_at=2000.0, priority=0))
    assert svc.claim_next().id == "a"
    svc.clock.advance(10.0)
    assert svc.claim_next().id == "b"
    assert svc.claim_next() is None


def test_priority_breaks_due_ties():
    svc = _service()
    svc.submit(make_job("low", due_at=1000.0, priority=8))
    svc.submit(make_job("high", due_at=1000.0, priority=1))
    assert svc.claim_next().id == "high"


def test_dependency_blocks_until_completed():
    svc = _service()
    svc.submit(make_job("first", due_at=1000.0))
    svc.submit(make_job("second", due_at=1000.0, depends_on=("first",)))
    assert svc.claim_next().id == "first"
    svc.complete("first")
    assert svc.claim_next().id == "second"


def test_complete_marks_job():
    svc = _service()
    svc.submit(make_job("j1", due_at=1000.0))
    claimed = svc.claim_next()
    assert claimed.status == "running"
    svc.complete("j1")
    assert svc.get("j1").status == "completed"


def test_serialization_roundtrip():
    job = Job.from_dict({"id": "x", "name": "X", "due_at": 5, "priority": 2,
                         "depends_on": ["y"], "payload": {"k": 1}})
    again = serialization.from_json(serialization.to_json(job))
    assert again.as_dict() == job.as_dict()
'''

_T1_EVAL = '''import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobsched import backoff, serialization
from jobsched.clock import ManualClock
from jobsched.model import Job
from jobsched.service import SchedulerService, make_job
from jobsched.validation import validate_job


def _svc(**kw):
    return SchedulerService(clock=ManualClock(1000.0), **kw)


# --- regressions: behaviour that already works and must not change ---

def test_reg_claim_order_due_priority_seq():
    svc = _svc()
    svc.submit(make_job("c", due_at=1000.0, priority=5))
    svc.submit(make_job("a", due_at=1000.0, priority=5))
    svc.submit(make_job("b", due_at=900.0, priority=9))
    assert [svc.claim_next().id, svc.claim_next().id, svc.claim_next().id] == ["b", "c", "a"]


def test_reg_complete_and_cancel():
    svc = _svc()
    svc.submit(make_job("j1", due_at=1000.0))
    svc.submit(make_job("j2", due_at=1000.0))
    svc.claim_next()
    svc.complete("j1")
    svc.cancel("j2")
    assert svc.get("j1").status == "completed"
    assert svc.get("j2").status == "cancelled"


def test_reg_serialization_roundtrip():
    job = make_job("x", due_at=42.0, priority=2, depends_on=("y",), payload={"k": 1})
    assert serialization.from_json(serialization.to_json(job)).as_dict() == job.as_dict()
    rows = serialization.load_jobs(serialization.dump_jobs([job]))
    assert [r.id for r in rows] == ["x"]


def test_reg_validation_rejects_bad_priority():
    try:
        validate_job(make_job("bad", priority=99))
    except ValueError:
        return
    raise AssertionError("priority 99 was accepted")


# --- backoff: retry 1 = base, doubling, capped ---

def test_backoff_first_retry_is_base():
    assert backoff.delay_for(1) == 10.0
    assert backoff.delay_for(1, base_seconds=7.5) == 7.5


def test_backoff_doubles_each_retry():
    assert backoff.delay_for(2) == 20.0
    assert backoff.delay_for(3) == 40.0
    assert backoff.delay_for(4) == 80.0


def test_backoff_capped_at_max():
    assert backoff.delay_for(10) == 300.0
    assert backoff.delay_for(6, max_seconds=100.0) == 100.0


def test_backoff_custom_base_and_cap():
    assert backoff.delay_for(3, base_seconds=5.0, max_seconds=1000.0) == 20.0
    assert backoff.delay_for(3, base_seconds=5.0, max_seconds=12.0) == 12.0


# --- dependencies: only a completed dependency unblocks ---

def _blocked_scenario(mutate):
    svc = _svc()
    svc.submit(make_job("dep", due_at=1000.0))
    svc.submit(make_job("child", due_at=1000.0, depends_on=("dep",)))
    mutate(svc)
    claimed = svc.claim_next()
    if claimed is not None and claimed.id == "child":
        raise AssertionError("dependent was claimed while its dependency was not completed")
    return svc


def test_failed_dependency_blocks_dependent():
    def go(svc):
        svc.claim_next()
        svc.fail("dep", error="fatal")
    svc = _blocked_scenario(go)
    assert svc.claim_next() is None


def test_cancelled_dependency_blocks_dependent():
    def go(svc):
        svc.cancel("dep")
    svc = _blocked_scenario(go)
    assert svc.get("child").status == "pending"


def test_missing_dependency_blocks_dependent():
    svc = _svc()
    svc.submit(make_job("orphan", due_at=1000.0, depends_on=("ghost",)))
    assert svc.claim_next() is None


def test_running_dependency_blocks_dependent():
    def go(svc):
        claimed = svc.claim_next()
        assert claimed.id == "dep"
    _blocked_scenario(go)


# --- dispatcher race under concurrent claims ---

def test_concurrent_claims_are_unique():
    svc = _svc()
    for i in range(240):
        svc.submit(make_job("job-%03d" % i, due_at=1000.0))
    seen = []
    lock = threading.Lock()
    barrier = threading.Barrier(12)

    def worker():
        barrier.wait()
        local = []
        for _ in range(60):
            job = svc.claim_next()
            if job is not None:
                local.append(job.id)
        with lock:
            seen.extend(local)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(seen) == 240, "expected 240 claims, got %d" % len(seen)
    assert len(set(seen)) == 240, "duplicate claims: %d unique of %d" % (len(set(seen)), len(seen))


# --- integration through the service ---

def test_retry_rescheduled_at_first_backoff_due():
    svc = _svc()
    svc.submit(make_job("flaky", due_at=1000.0, max_attempts=5))
    svc.claim_next()
    job = svc.fail("flaky", error="timeout", now=1000.0)
    assert job.status == "pending"
    assert job.due_at == 1010.0


def test_second_failure_uses_doubled_delay():
    svc = _svc()
    svc.submit(make_job("flaky", due_at=1000.0, max_attempts=5))
    svc.claim_next()
    svc.fail("flaky", error="timeout", now=1000.0)
    svc.clock.set(1010.0)
    claimed = svc.claim_next()
    assert claimed is not None and claimed.id == "flaky"
    job = svc.fail("flaky", error="timeout", now=1010.0)
    assert job.due_at == 1030.0


def test_dependent_not_claimed_after_dependency_fails():
    svc = _svc()
    svc.submit(make_job("dep", due_at=1000.0))
    svc.submit(make_job("child", due_at=1000.0, depends_on=("dep",)))
    svc.claim_next()
    svc.fail("dep", error="fatal")
    assert svc.claim_next() is None
    assert svc.get("child").status == "pending"
'''

_T1_DEMO = '''"""Runnable demo: submit a small chain and claim it in order."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobsched.clock import ManualClock
from jobsched.reporting import status_lines
from jobsched.service import SchedulerService, make_job


def main():
    svc = SchedulerService(clock=ManualClock(1000.0))
    svc.submit(make_job("extract", due_at=1000.0))
    svc.submit(make_job("transform", due_at=1000.0, depends_on=("extract",)))
    svc.submit(make_job("load", due_at=1000.0, depends_on=("transform",)))
    while True:
        job = svc.claim_next()
        if job is None:
            break
        print("running", job.id)
        svc.complete(job.id)
    for line in status_lines(svc):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def _t1_specs():
    specs = []
    handlers = [
        ("email", "Email", 120, 20, 80, "2"), ("sms", "Sms", 90, 15, 60, "0.5"),
        ("webhook", "Webhook", 200, 30, 100, "1.25"), ("report", "Report", 80, 10, 40, "3"),
        ("cleanup", "Cleanup", 60, 5, 30, "0.75"), ("archive", "Archive", 150, 25, 90, "1.0"),
    ]
    for slug, pascal, high, low, mid, factor in handlers:
        specs.append((f"handlers/{slug}.py", slug, pascal, pascal,
                      dict(high=high, low=low, mid=mid, factor=factor)))
    contrib = [
        ("audit_trail", "Audit trail", "AuditTrail", 500, 100, 300, "1.1"),
        ("rate_limit", "Rate limit", "RateLimit", 60, 10, 30, "0.9"),
        ("queue_stats", "Queue stats", "QueueStats", 1000, 200, 600, "2.0"),
        ("dead_letter", "Dead letter", "DeadLetter", 25, 5, 15, "1.0"),
        ("schedule_grid", "Schedule grid", "ScheduleGrid", 24, 4, 12, "0.5"),
        ("job_locks", "Job locks", "JobLocks", 40, 8, 20, "1.5"),
        ("run_history", "Run history", "RunHistory", 365, 60, 180, "0.25"),
        ("window_check", "Window check", "WindowCheck", 48, 8, 24, "1.75"),
        ("retry_budget", "Retry budget", "RetryBudget", 300, 50, 150, "0.8"),
        ("event_replay", "Event replay", "EventReplay", 10000, 1000, 5000, "0.1"),
    ]
    for slug, title, pascal, high, low, mid, factor in contrib:
        specs.append((f"contrib/{slug}.py", slug, title, pascal,
                      dict(high=high, low=low, mid=mid, factor=factor)))
    return specs


def _t1_task():
    files = {
        "jobsched/__init__.py": (
            '"""Job scheduler package."""\n'
            "from jobsched.model import Job\n"
            "from jobsched.service import SchedulerService\n\n"
            '__all__ = ["Job", "SchedulerService"]\n'),
        "jobsched/model.py": _T1_MODEL,
        "jobsched/clock.py": _T1_CLOCK,
        "jobsched/backoff.py": _T1_BACKOFF_BUGGY,
        "jobsched/dependencies.py": _T1_DEPS_BUGGY,
        "jobsched/store.py": _T1_STORE,
        "jobsched/events.py": _T1_EVENTS,
        "jobsched/dispatcher.py": _T1_DISPATCHER_BUGGY,
        "jobsched/service.py": _T1_SERVICE,
        "jobsched/serialization.py": _T1_SERIAL,
        "jobsched/validation.py": _T1_VALIDATION,
        "jobsched/config.py": _T1_CONFIG,
        "jobsched/metrics.py": _T1_METRICS,
        "jobsched/reporting.py": _T1_REPORTING,
        "jobsched/legacy.py": _T1_LEGACY,
        "jobsched/handlers/__init__.py": '"""Delivery handlers (independent plugins)."""\n',
        "jobsched/contrib/__init__.py": '"""Contributed utility modules."""\n',
        "tests/test_visible.py": _T1_VISIBLE,
        "examples/demo.py": _T1_DEMO,
        "README.md": (
            "# jobsched\n\n"
            "In-process job scheduler: submit jobs, claim the earliest ready one, "
            "complete it or fail it for a retry. Dependencies must complete before "
            "their dependents become ready. `SchedulerService` in "
            "`jobsched/service.py` is the facade; see `docs/runbook.md`.\n\n"
            "Run the tests with `python -m pytest tests/test_visible.py`.\n"),
        "docs/runbook.md": (
            "# Runbook\n\n"
            "- Claim order: earliest `due_at`, then lowest priority number, then "
            "submission order (`jobsched/model.py: sort_key`).\n"
            "- Retry delay: see `jobsched/backoff.py` (retry 1 waits one base "
            "interval, doubling, capped at the configured maximum).\n"
            "- A dependent is ready only when every dependency exists and has\n"
            "  status `completed`.\n"
            "- `claim_next` must hand each job out at most once, even with many\n"
            "  worker threads calling it concurrently.\n"),
        "docs/old-design.md": (
            "# Old design (pre-1.0, superseded)\n\n"
            "The legacy scheduler released dependents as soon as a dependency left\n"
            "the pending state, and used a flat retry delay. That design is gone;\n"
            "`jobsched/legacy.py` is deprecated. Trust `docs/runbook.md` instead.\n"),
        "CHANGELOG.md": (
            "# Changelog\n\n## 1.3.0\n- Event bus and metrics added.\n\n"
            "## 1.2.0\n- Dependency support added.\n\n## 1.0.0\n- Legacy scheduler deprecated.\n"),
    }
    files.update(_fillers(_t1_specs(), "jobsched"))
    turns = [
        "Our scheduler is misbehaving in production and the on-call log is confusing:\n\n"
        "```\n"
        "09:12 job flaky attempt=1 -> retry scheduled +20s (expected +10s)\n"
        "09:13 job flaky attempt=2 -> retry scheduled +40s, then immediately again\n"
        "09:14 job child started before dep finished OK (dep later FAILED)\n"
        "09:15 job child started although dep was CANCELLED by an operator\n"
        "09:22 two workers claimed job-118 at the same time; provider charged us twice\n"
        "09:22 job-118 ran twice, job-119 (its dependent) ran before either finished\n"
        "```\n\n"
        "Please debug this properly: find the root causes behind these symptoms in "
        "`jobsched/backoff.py` (retry delays), `jobsched/dependencies.py` (when a "
        "dependent becomes ready) and `jobsched/dispatcher.py` (handing jobs out), "
        "fix each one at its cause, and keep the public APIs "
        "(`delay_for`/`next_due`, `is_ready`/`ready_jobs`, `Dispatcher.claim_next`, "
        "`SchedulerService`) unchanged. Do not weaken, delete or edit the visible "
        "tests; they must keep passing.\n\n"
        "What will be judged: the retry schedule (first retry waits exactly one base "
        "interval, then doubles, capped at the maximum, including custom base/max), "
        "dependency readiness (a dependent is ready only when every dependency "
        "exists and is completed; failed, cancelled, running or missing "
        "dependencies all block it), and claiming under concurrency (many threads "
        "calling `claim_next` on one service must receive each job at most once and "
        "must still be able to claim all jobs). Existing behaviour covered by the "
        "visible tests (claim order, completion, serialisation, validation) must "
        "keep working."
    ]
    return Task(
        id="lg-debug-cascade", kind="software", files=files, notes=[], turns=turns,
        check=_check(_T1_VISIBLE, _T1_EVAL),
        reference={"files": {
            "jobsched/backoff.py": _T1_BACKOFF_REF,
            "jobsched/dependencies.py": _T1_DEPS_REF,
            "jobsched/dispatcher.py": _T1_DISPATCHER_REF,
        }, "answers": ["Fixed backoff exponent, dependency readiness, and claim atomicity."]},
        wrong={"files": {
            "jobsched/backoff.py": _T1_BACKOFF_REF,
            "jobsched/dependencies.py": _T1_DEPS_REF,
        }, "answers": ["Fixed retry delays and dependency checks; left claiming as-is."]},
    )

# ==========================================================================
# Task 2: lg-migrate-storage -- replace JsonStore with a batched Store
# ==========================================================================

_T2_MODEL = '''"""Ledger record shape and validation."""
from __future__ import annotations

import copy
import re

_DATE_RE = re.compile(r"^\\d{4}-\\d{2}-\\d{2}$")
_FIELDS = ("id", "date", "category", "amount_cents", "note", "tags")


def validate_record(record):
    """Return a normalised deep copy, or raise ValueError.

    A record is a dict with: id (non-empty str), date (YYYY-MM-DD str),
    category (non-empty str), amount_cents (int >= 0, bool rejected),
    note (str, default ""), tags (list of str, default []).
    """
    if not isinstance(record, dict):
        raise ValueError("record must be a dict, got %s" % type(record).__name__)
    rec = copy.deepcopy(record)
    for required in ("id", "date", "category", "amount_cents"):
        if required not in rec:
            raise ValueError("record is missing %r" % (required,))
    if not isinstance(rec["id"], str) or not rec["id"].strip():
        raise ValueError("record id must be a non-empty string")
    if not isinstance(rec["date"], str) or not _DATE_RE.match(rec["date"]):
        raise ValueError("record date must be YYYY-MM-DD: %r" % (rec["date"],))
    if not isinstance(rec["category"], str) or not rec["category"].strip():
        raise ValueError("record category must be a non-empty string")
    amount = rec["amount_cents"]
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
        raise ValueError("amount_cents must be an int >= 0: %r" % (amount,))
    rec.setdefault("note", "")
    rec.setdefault("tags", [])
    if not isinstance(rec["note"], str):
        raise ValueError("note must be a string")
    if not isinstance(rec["tags"], list) or not all(isinstance(t, str) for t in rec["tags"]):
        raise ValueError("tags must be a list of strings")
    return rec


def sort_key(record):
    return (record["date"], record["id"])


def make_record(record_id, date, category, amount_cents, note="", tags=None):
    return validate_record({
        "id": record_id, "date": date, "category": category,
        "amount_cents": int(amount_cents), "note": note, "tags": list(tags or []),
    })
'''

_T2_STORE_OLD = '''"""JSON-backed ledger store (format v1: a bare list of records).

Every operation loads and rewrites the whole file.  ``put`` persists one
record at a time, so bulk callers loop and pay one write per record.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from ledger.model import sort_key, validate_record


class JsonStore:
    """Original per-record store.  See docs/migration-old.md."""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self):
        if not self.path.is_file():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = data.get("items", [])
        return [validate_record(r) for r in data]

    def _save(self, rows):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rows = sorted(rows, key=sort_key)
        self.path.write_text(json.dumps(rows, indent=2, sort_keys=True) + "\\n",
                             encoding="utf-8")

    def get(self, item_id):
        for row in self._load():
            if row["id"] == item_id:
                return copy.deepcopy(row)
        return None

    def put(self, record):
        rec = validate_record(record)
        rows = [r for r in self._load() if r["id"] != rec["id"]]
        rows.append(rec)
        self._save(rows)
        return rec["id"]

    def delete(self, item_id):
        rows = self._load()
        kept = [r for r in rows if r["id"] != item_id]
        if len(kept) == len(rows):
            return False
        self._save(kept)
        return True

    def list_all(self):
        return sorted(self._load(), key=sort_key)

    def totals_by_category(self):
        totals = {}
        for row in self._load():
            totals[row["category"]] = totals.get(row["category"], 0) + row["amount_cents"]
        return totals
'''

_T2_STORE_REF = '''"""Ledger store (format v2) with batched, transactional writes.

On disk v2 is ``{"version": 2, "items": {id: record}}`` written
deterministically (sorted keys) via a temp file + atomic replace.
Files in format v1 (a bare list, or ``{"items": [...]}``) remain
readable; they are upgraded to v2 on the next write or by ``migrate()``.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from ledger.model import sort_key, validate_record


class Store:
    """Batched transactional store replacing JsonStore.

    Records handed out are deep copies.  ``put_many`` validates the whole
    batch before touching the file.  ``transaction()`` buffers writes:
    reads inside see buffered writes, a clean exit commits once, an
    exception discards everything.  Nested transactions raise RuntimeError.
    """

    def __init__(self, path):
        self.path = Path(path)
        self._data = None
        self._working = None

    # -- loading / saving -------------------------------------------------
    def _ensure_loaded(self):
        if self._data is None:
            self._data = {}
            if self.path.is_file():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    rows = raw
                elif isinstance(raw, dict) and raw.get("version") == 2:
                    rows = list(raw.get("items", {}).values())
                elif isinstance(raw, dict):
                    rows = raw.get("items", [])
                else:
                    rows = []
                for row in rows:
                    rec = validate_record(row)
                    self._data[rec["id"]] = rec
        return self._data

    def _view(self):
        return self._working if self._working is not None else self._ensure_loaded()

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 2, "items": {k: data[k] for k in sorted(data)}}
        text = json.dumps(payload, indent=2, sort_keys=True) + "\\n"
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _persist(self):
        self._save(self._ensure_loaded())

    # -- reads ------------------------------------------------------------
    def get(self, item_id):
        rec = self._view().get(item_id)
        return copy.deepcopy(rec) if rec is not None else None

    def get_many(self, ids):
        view = self._view()
        out = {}
        for item_id in ids:
            if item_id in view:
                out[item_id] = copy.deepcopy(view[item_id])
        return out

    def list_all(self):
        return [copy.deepcopy(r) for r in sorted(self._view().values(), key=sort_key)]

    # -- writes -----------------------------------------------------------
    def put(self, record):
        rec = validate_record(record)
        self._view()[rec["id"]] = rec
        if self._working is None:
            self._persist()
        return rec["id"]

    def put_many(self, records):
        """Validate all, then apply all (last duplicate id wins), save once."""
        batch = [validate_record(r) for r in records]
        view = self._view()
        for rec in batch:
            view[rec["id"]] = rec
        if self._working is None:
            self._persist()
        return len(batch)

    def delete(self, item_id):
        existed = self._view().pop(item_id, None) is not None
        if existed and self._working is None:
            self._persist()
        return existed

    def delete_many(self, ids):
        view = self._view()
        removed = 0
        for item_id in dict.fromkeys(ids):
            if view.pop(item_id, None) is not None:
                removed += 1
        if removed and self._working is None:
            self._persist()
        return removed

    # -- transactions -----------------------------------------------------
    @contextmanager
    def transaction(self):
        if self._working is not None:
            raise RuntimeError("nested transactions are not supported")
        self._working = copy.deepcopy(self._ensure_loaded())
        try:
            yield self
        except BaseException:
            self._working = None
            raise
        committed = self._working
        self._working = None
        self._data = committed
        self._save(committed)

    # -- migration --------------------------------------------------------
    def migrate(self):
        """Rewrite the file in v2 format; safe to call repeatedly."""
        data = self._ensure_loaded()
        self._save(data)
        return len(data)

    def totals_by_category(self):
        totals = {}
        for row in self._view().values():
            totals[row["category"]] = totals.get(row["category"], 0) + row["amount_cents"]
        return totals


# Backwards-compatible alias: old callers keep working during the migration.
JsonStore = Store
'''

_T2_STORE_WRONG = '''"""Ledger store: partial migration attempt (batched reads, looped writes)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from ledger.model import sort_key, validate_record


class Store:
    """Looks like the new interface, but put_many/transaction are loops."""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self):
        if not self.path.is_file():
            return {}
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("version") == 2:
            rows = raw["items"]
            if isinstance(rows, dict):
                data = {}
                for rec in rows.values():
                    r = validate_record(rec)
                    data[r["id"]] = r
                return data
            return {validate_record(r)["id"]: validate_record(r) for r in rows}
        if isinstance(raw, dict):
            raw = raw.get("items", [])
        out = {}
        for row in raw:
            r = validate_record(row)
            out[r["id"]] = r
        return out

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 2, "items": {k: data[k] for k in sorted(data)}}
        self.path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\\n",
                             encoding="utf-8")

    def get(self, item_id):
        return self._load().get(item_id)

    def get_many(self, ids):
        data = self._load()
        return {i: data[i] for i in ids if i in data}

    def list_all(self):
        return sorted(self._load().values(), key=sort_key)

    def put(self, record):
        rec = validate_record(record)
        data = self._load()
        data[rec["id"]] = rec
        self._save(data)
        return rec["id"]

    def put_many(self, records):
        n = 0
        for record in records:
            self.put(record)
            n += 1
        return n

    def delete(self, item_id):
        data = self._load()
        if item_id not in data:
            return False
        del data[item_id]
        self._save(data)
        return True

    def delete_many(self, ids):
        n = 0
        for item_id in ids:
            if self.delete(item_id):
                n += 1
        return n

    def transaction(self):
        from contextlib import contextmanager

        @contextmanager
        def tx():
            yield self
        return tx()

    def migrate(self):
        if not self.path.is_file():
            self._save({})
            return 0
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        rows = raw if isinstance(raw, list) else raw["items"]
        data = {}
        for row in rows:
            r = validate_record(row)
            data[r["id"]] = r
        self._save(data)
        return len(data)

    def totals_by_category(self):
        totals = {}
        for row in self._load().values():
            totals[row["category"]] = totals.get(row["category"], 0) + row["amount_cents"]
        return totals


JsonStore = Store
'''

_T2_SERVICES_OLD = '''"""Service layer over the store."""
from __future__ import annotations

from ledger.model import validate_record


def import_records(store, records):
    """Import records one by one.  Returns how many were imported."""
    count = 0
    for record in records:
        store.put(record)
        count += 1
    return count


def apply_price_updates(store, updates):
    """Apply (id, amount_cents) updates one by one.  Returns update count."""
    count = 0
    for item_id, amount in updates:
        rec = store.get(item_id)
        if rec is None:
            raise KeyError("unknown record: %s" % (item_id,))
        rec = dict(rec)
        rec["amount_cents"] = amount
        store.put(rec)
        count += 1
    return count


def rename_category(store, old, new):
    count = 0
    for rec in store.list_all():
        if rec["category"] == old:
            rec = dict(rec)
            rec["category"] = new
            store.put(rec)
            count += 1
    return count


def delete_records(store, ids):
    removed = 0
    for item_id in ids:
        if store.delete(item_id):
            removed += 1
    return removed


def retag(store, item_id, add_tags):
    rec = store.get(item_id)
    if rec is None:
        raise KeyError("unknown record: %s" % (item_id,))
    rec = dict(rec)
    tags = list(rec.get("tags", []))
    for tag in add_tags:
        if tag not in tags:
            tags.append(tag)
    rec["tags"] = tags
    return store.put(rec)
'''

_T2_SERVICES_REF = '''"""Service layer over the batched Store."""
from __future__ import annotations

from ledger.model import validate_record
from ledger.store import Store


def _as_store(store):
    return store if isinstance(store, Store) else Store(store.path)


def import_records(store, records):
    """Import a batch atomically: either every record lands or none do."""
    return _as_store(store).put_many(records)


def apply_price_updates(store, updates):
    """Apply (id, amount_cents) updates in one transaction."""
    st = _as_store(store)
    count = 0
    with st.transaction():
        for item_id, amount in updates:
            rec = st.get(item_id)
            if rec is None:
                raise KeyError("unknown record: %s" % (item_id,))
            rec = dict(rec)
            rec["amount_cents"] = amount
            st.put(rec)
            count += 1
    return count


def rename_category(store, old, new):
    st = _as_store(store)
    if not str(new).strip():
        raise ValueError("new category must not be empty")
    changed = []
    with st.transaction():
        for rec in st.list_all():
            if rec["category"] == old:
                rec = dict(rec)
                rec["category"] = new
                st.put(rec)
                changed.append(rec["id"])
    return len(changed)


def delete_records(store, ids):
    return _as_store(store).delete_many(ids)


def retag(store, item_id, add_tags):
    st = _as_store(store)
    rec = st.get(item_id)
    if rec is None:
        raise KeyError("unknown record: %s" % (item_id,))
    rec = dict(rec)
    tags = list(rec.get("tags", []))
    for tag in add_tags:
        if tag not in tags:
            tags.append(tag)
    rec["tags"] = tags
    return st.put(rec)


def validate_import(records):
    return [validate_record(r) for r in records]
'''

_T2_REPORTING = '''"""Reporting over the store."""
from __future__ import annotations

from ledger.model import sort_key


def totals_for_ids(store, ids):
    """(total_cents, found, missing) for *ids*, duplicates counted once."""
    unique = list(dict.fromkeys(ids))
    found = []
    for item_id in unique:
        rec = store.get(item_id)
        if rec is not None:
            found.append(rec)
    total = sum(r["amount_cents"] for r in found)
    return total, len(found), len(unique) - len(found)


def monthly_totals(store):
    out = {}
    for rec in store.list_all():
        month = rec["date"][:7]
        out[month] = out.get(month, 0) + rec["amount_cents"]
    return out


def largest(store, limit=3):
    rows = sorted(store.list_all(), key=lambda r: (-r["amount_cents"], sort_key(r)))
    return [dict(r) for r in rows[:limit]]
'''

_T2_REPORTING_REF = _T2_REPORTING.replace(
    """    unique = list(dict.fromkeys(ids))
    found = []
    for item_id in unique:
        rec = store.get(item_id)
        if rec is not None:
            found.append(rec)""",
    """    unique = list(dict.fromkeys(ids))
    found_map = store.get_many(unique)
    found = [found_map[i] for i in unique if i in found_map]""",
)

_T2_EXPORTER = '''"""CSV export of ledger records."""
from __future__ import annotations

import csv
import io

from ledger.model import sort_key

HEADER = ["id", "date", "category", "amount_cents", "note", "tags"]


def export_rows(records):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\\n")
    writer.writerow(HEADER)
    for rec in sorted(records, key=sort_key):
        writer.writerow([rec["id"], rec["date"], rec["category"],
                         rec["amount_cents"], rec.get("note", ""),
                         ";".join(rec.get("tags", []))])
    return buf.getvalue()


def export_csv(store, ids=None):
    """CSV for all records, or only *ids* when given (found ones only)."""
    if ids is None:
        records = store.list_all()
    else:
        records = []
        for item_id in ids:
            rec = store.get(item_id)
            if rec is not None:
                records.append(rec)
    return export_rows(records)


def export_category_counts(store):
    counts = {}
    for rec in store.list_all():
        counts[rec["category"]] = counts.get(rec["category"], 0) + 1
    lines = ["category,count"]
    for category in sorted(counts):
        lines.append("%s,%d" % (category, counts[category]))
    return "\\n".join(lines) + "\\n"
'''

_T2_EXPORTER_REF = _T2_EXPORTER.replace(
    """        records = []
        for item_id in ids:
            rec = store.get(item_id)
            if rec is not None:
                records.append(rec)""",
    """        found = store.get_many(ids)
        records = [found[i] for i in ids if i in found]""",
)

_T2_SEARCH = '''"""Text search over ledger records."""
from __future__ import annotations

from ledger.model import sort_key


def matches(record, text, category=None):
    if category is not None and record["category"] != category:
        return False
    haystack = " ".join([
        str(record.get("id", "")), str(record.get("category", "")),
        str(record.get("note", "")), " ".join(record.get("tags", [])),
    ]).lower()
    return str(text).lower() in haystack


def search(store, text, category=None):
    return [r for r in sorted(store.list_all(), key=sort_key) if matches(r, text, category)]


def search_ids(store, text, category=None):
    return [r["id"] for r in search(store, text, category)]


def filter_by_category(store, category):
    return [r for r in store.list_all() if r["category"] == category]
'''

_T2_SYNC = '''"""Mirror records between two stores."""
from __future__ import annotations

from ledger.model import validate_record


def push(store, ids):
    """(record copies, missing ids) for *ids* present in *store*."""
    found, missing = [], []
    for item_id in ids:
        rec = store.get(item_id)
        if rec is None:
            missing.append(item_id)
        else:
            found.append(rec)
    return found, missing


def mirror(source, target, ids):
    """Copy *ids* from source to target.  Returns how many were copied."""
    records, _missing = push(source, ids)
    for rec in records:
        target.put(rec)
    return len(records)


def prune(target, keep_ids):
    """Delete everything in *target* whose id is not in *keep_ids*."""
    keep = set(keep_ids)
    removed = 0
    for rec in target.list_all():
        if rec["id"] not in keep and target.delete(rec["id"]):
            removed += 1
    return removed


def diff_ids(source, target):
    source_ids = {r["id"] for r in source.list_all()}
    target_ids = {r["id"] for r in target.list_all()}
    return {"only_source": sorted(source_ids - target_ids),
            "only_target": sorted(target_ids - source_ids),
            "both": sorted(source_ids & target_ids)}
'''

_T2_SYNC_REF = _T2_SYNC.replace(
    """    found, missing = [], []
    for item_id in ids:
        rec = store.get(item_id)
        if rec is None:
            missing.append(item_id)
        else:
            found.append(rec)
    return found, missing""",
    """    unique = list(dict.fromkeys(ids))
    found_map = store.get_many(unique)
    found = [found_map[i] for i in unique if i in found_map]
    missing = [i for i in unique if i not in found_map]
    return found, missing""",
).replace(
    """    records, _missing = push(source, ids)
    for rec in records:
        target.put(rec)
    return len(records)""",
    """    records, _missing = push(source, ids)
    target.put_many(records)
    return len(records)""",
).replace(
    """    keep = set(keep_ids)
    removed = 0
    for rec in target.list_all():
        if rec["id"] not in keep and target.delete(rec["id"]):
            removed += 1
    return removed""",
    """    keep = set(keep_ids)
    doomed = [r["id"] for r in target.list_all() if r["id"] not in keep]
    return target.delete_many(doomed)""",
)

_T2_CLI_OLD = '''"""Command line interface for the ledger."""
import argparse
import json
import sys
from pathlib import Path

from ledger.exporter import export_csv
from ledger.reporting import totals_for_ids
from ledger.search import search as search_records
from ledger.store import JsonStore


def _store(args):
    return JsonStore(args.db)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ledger")
    parser.add_argument("--db", required=True, help="path to the JSON database")
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--date", required=True)
    p_add.add_argument("--category", required=True)
    p_add.add_argument("--amount", required=True, type=int)
    p_add.add_argument("--note", default="")
    p_add.add_argument("--tag", action="append", default=[])

    sub.add_parser("list")
    sub.add_parser("summary")
    sub.add_parser("export")

    p_search = sub.add_parser("search")
    p_search.add_argument("text")
    p_search.add_argument("--category", default=None)

    p_import = sub.add_parser("import")
    p_import.add_argument("file")

    args = parser.parse_args(argv)
    store = _store(args)

    if args.command == "add":
        expense_id = store.put({
            "id": args.id, "date": args.date, "category": args.category,
            "amount_cents": args.amount, "note": args.note, "tags": list(args.tag),
        })
        print(expense_id)
        return 0
    if args.command == "list":
        for row in store.list_all():
            print("%s %s %s %d %s" % (row["id"], row["date"], row["category"],
                                     row["amount_cents"], row.get("note", "")))
        return 0
    if args.command == "summary":
        for category in sorted(store.totals_by_category()):
            total = store.totals_by_category()[category]
            print("%s: %d" % (category, total))
        return 0
    if args.command == "export":
        sys.stdout.write(export_csv(store))
        return 0
    if args.command == "search":
        for row in search_records(store, args.text, args.category):
            print(row["id"])
        return 0
    if args.command == "import":
        records = json.loads(Path(args.file).read_text(encoding="utf-8"))
        count = 0
        for record in records:
            store.put(record)
            count += 1
        print(count)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
'''

_T2_CLI_REF = _T2_CLI_OLD.replace(
    "from ledger.store import JsonStore", "from ledger.store import Store",
).replace("    return JsonStore(args.db)", "    return Store(args.db)",
).replace(
    """        records = json.loads(Path(args.file).read_text(encoding="utf-8"))
        count = 0
        for record in records:
            store.put(record)
            count += 1
        print(count)""",
    """        records = json.loads(Path(args.file).read_text(encoding="utf-8"))
        print(store.put_many(records))""",
)

_T2_CLI_WRONG = _T2_CLI_REF

_T2_VALIDATION = '''"""Extra validation helpers shared by imports and the CLI."""
from __future__ import annotations

from ledger.model import validate_record


def validate_batch(records):
    """Validate a whole batch; returns normalised copies."""
    out = []
    seen = set()
    for record in records:
        rec = validate_record(record)
        if rec["id"] in seen:
            raise ValueError("duplicate id in batch: %s" % (rec["id"],))
        seen.add(rec["id"])
        out.append(rec)
    return out


def is_valid(record):
    try:
        validate_record(record)
        return True
    except (ValueError, TypeError):
        return False


def partition_valid(records):
    good, bad = [], []
    for record in records:
        (good if is_valid(record) else bad).append(record)
    return good, bad
'''

_T2_FORMATTING = '''"""Amount and date formatting for reports."""
from __future__ import annotations


def format_cents(cents):
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return "%s%d.%02d" % (sign, cents // 100, cents % 100)


def format_record_line(record):
    return "%s %s %-12s %8s %s" % (
        record["date"], record["id"], record["category"],
        format_cents(record["amount_cents"]), record.get("note", ""))


def month_of(date_text):
    return str(date_text)[:7]


def quarter_of(date_text):
    month = int(str(date_text)[5:7])
    return "Q%d" % ((month - 1) // 3 + 1)
'''

_T2_CONFIG = '''"""Ledger configuration."""
from __future__ import annotations

DEFAULT_CURRENCY = "EUR"


class Config:
    def __init__(self, currency=DEFAULT_CURRENCY, db_path="ledger.json"):
        self.currency = currency
        self.db_path = db_path

    @classmethod
    def from_dict(cls, data):
        data = dict(data or {})
        return cls(currency=str(data.get("currency", DEFAULT_CURRENCY)),
                   db_path=str(data.get("db_path", "ledger.json")))

    def as_dict(self):
        return {"currency": self.currency, "db_path": self.db_path}
'''

_T2_LEGACY = '''"""Deprecated v0 text-file store.  Do not use in new code.

Kept for archaeology: it speaks a brittle ``id|date|category|cents``
format and has no validation beyond splitting on ``|``.  New code uses
``ledger.store.Store``.
"""
from __future__ import annotations

import warnings
from pathlib import Path


class LegacyTextStore:
    def __init__(self, path):
        warnings.warn("LegacyTextStore is deprecated; use ledger.store.Store",
                      DeprecationWarning, stacklevel=2)
        self.path = Path(path)

    def load_ids(self):
        if not self.path.is_file():
            return []
        return [line.split("|")[0] for line in
                self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
'''

_T2_VISIBLE = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ledger.cli import main
from ledger.model import make_record
from ledger.services import import_records
from ledger.store import JsonStore


def test_store_put_get_list(tmp_path):
    store = JsonStore(tmp_path / "db.json")
    store.put(make_record("b", "2026-01-02", "food", 250, "lunch", ["work"]))
    store.put(make_record("a", "2026-01-01", "travel", 900, "train"))
    assert [r["id"] for r in store.list_all()] == ["a", "b"]
    assert store.get("b")["amount_cents"] == 250
    assert store.get("missing") is None


def test_import_records_service(tmp_path):
    store = JsonStore(tmp_path / "db.json")
    n = import_records(store, [
        make_record("a", "2026-01-01", "food", 100),
        make_record("b", "2026-01-02", "food", 200),
    ])
    assert n == 2
    assert store.totals_by_category() == {"food": 300}


def test_cli_add_list_summary(tmp_path, capsys):
    db = str(tmp_path / "db.json")
    assert main(["--db", db, "add", "--id", "a", "--date", "2026-01-01",
                 "--category", "food", "--amount", "250", "--note", "tea"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "list"]) == 0
    assert "a 2026-01-01 food 250 tea" in capsys.readouterr().out
    assert main(["--db", db, "summary"]) == 0
    assert capsys.readouterr().out.strip() == "food: 250"
'''

_T2_EVAL = '''import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ledger.cli import main
from ledger.exporter import export_csv
from ledger.model import make_record
from ledger.reporting import totals_for_ids
from ledger.search import search
from ledger.services import apply_price_updates, import_records
from ledger.store import JsonStore


def _rec(rid, amount=100, category="food", date="2026-01-01", note="n"):
    return make_record(rid, date, category, amount, note)


# --- regressions ---

def test_reg_cli_add_list_summary(tmp_path, capsys):
    db = str(tmp_path / "db.json")
    assert main(["--db", db, "add", "--id", "a", "--date", "2026-01-01",
                 "--category", "food", "--amount", "250", "--note", "tea"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "list"]) == 0
    assert "250" in capsys.readouterr().out
    assert main(["--db", db, "summary"]) == 0
    assert capsys.readouterr().out.strip() == "food: 250"


def test_reg_import_valid_and_totals(tmp_path):
    store = JsonStore(tmp_path / "db.json")
    assert import_records(store, [_rec("a", 100), _rec("b", 250)]) == 2
    assert totals_for_ids(store, ["a", "b", "nope", "a"]) == (350, 2, 1)


def test_reg_export_csv_format(tmp_path):
    store = JsonStore(tmp_path / "db.json")
    import_records(store, [_rec("b", 250, date="2026-01-02", note="x,y"),
                           _rec("a", 100, date="2026-01-01")])
    out = export_csv(store)
    lines = out.strip().splitlines()
    assert lines[0] == "id,date,category,amount_cents,note,tags"
    assert lines[1].startswith("a,2026-01-01,food,100,")
    assert '"x,y"' in out


def test_reg_search_behaviour(tmp_path):
    store = JsonStore(tmp_path / "db.json")
    import_records(store, [_rec("a", 100, note="team lunch"),
                           _rec("b", 200, category="travel", note="train")])
    assert [r["id"] for r in search(store, "lunch")] == ["a"]
    assert [r["id"] for r in search(store, "food")] == ["a"]


# --- new Store interface ---

def test_store_put_many_and_get_many(tmp_path):
    from ledger.store import Store
    store = Store(tmp_path / "db.json")
    assert store.put_many([_rec("b", 200), _rec("a", 100), _rec("b", 999)]) == 3
    got = store.get_many(["a", "missing", "b", "a"])
    assert list(got) == ["a", "b"]
    assert got["b"]["amount_cents"] == 999
    assert store.get("b")["amount_cents"] == 999


def test_put_many_is_atomic_on_invalid(tmp_path):
    from ledger.store import Store
    path = tmp_path / "db.json"
    store = Store(path)
    store.put(_rec("seed", 1))
    before = path.read_text(encoding="utf-8")
    bad = _rec("bad", 5)
    bad["amount_cents"] = -5
    try:
        store.put_many([_rec("good", 100), bad])
    except ValueError:
        pass
    else:
        raise AssertionError("invalid batch was accepted")
    assert Store(path).get("good") is None
    assert path.read_text(encoding="utf-8") == before


def test_transaction_commits_and_reads_own_writes(tmp_path):
    from ledger.store import Store
    path = tmp_path / "db.json"
    store = Store(path)
    store.put(_rec("a", 100))
    with store.transaction():
        store.put(_rec("b", 200))
        assert store.get("b")["amount_cents"] == 200
        assert {r["id"] for r in store.list_all()} == {"a", "b"}
    assert Store(path).get("b")["amount_cents"] == 200


def test_transaction_rolls_back_on_exception(tmp_path):
    from ledger.store import Store
    path = tmp_path / "db.json"
    store = Store(path)
    store.put(_rec("a", 100))
    before = path.read_text(encoding="utf-8")
    try:
        with store.transaction():
            store.put(_rec("b", 200))
            store.delete("a")
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    fresh = Store(path)
    assert fresh.get("a") is not None
    assert fresh.get("b") is None
    assert path.read_text(encoding="utf-8") == before


def test_nested_transaction_raises(tmp_path):
    from ledger.store import Store
    store = Store(tmp_path / "db.json")
    try:
        with store.transaction():
            with store.transaction():
                pass
    except RuntimeError:
        return
    raise AssertionError("nested transaction did not raise RuntimeError")


def test_store_returns_copies(tmp_path):
    from ledger.store import Store
    store = Store(tmp_path / "db.json")
    store.put(_rec("a", 100))
    got = store.get("a")
    got["amount_cents"] = 123456
    got["tags"].append("mutated")
    again = store.get("a")
    assert again["amount_cents"] == 100
    assert again["tags"] == []
    listed = store.list_all()
    listed[0]["note"] = "mutated"
    assert store.get("a")["note"] == "n"


def test_delete_many_counts_and_ignores_missing(tmp_path):
    from ledger.store import Store
    store = Store(tmp_path / "db.json")
    store.put_many([_rec("a"), _rec("b"), _rec("c")])
    assert store.delete_many(["a", "nope", "b", "b"]) == 2
    assert [r["id"] for r in store.list_all()] == ["c"]


def test_migration_from_v1_bare_list(tmp_path):
    from ledger.store import Store
    path = tmp_path / "db.json"
    rows = [_rec("a", 100), _rec("b", 200)]
    path.write_text(json.dumps(rows), encoding="utf-8")
    store = Store(path)
    assert [r["id"] for r in store.list_all()] == ["a", "b"]
    assert store.migrate() == 2
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["version"] == 2
    assert {r["id"] for r in Store(path).list_all()} == {"a", "b"}


def test_migration_is_idempotent(tmp_path):
    from ledger.store import Store
    path = tmp_path / "db.json"
    path.write_text(json.dumps({"items": [_rec("a", 100)]}), encoding="utf-8")
    store = Store(path)
    assert store.migrate() == 1
    first = path.read_text(encoding="utf-8")
    assert store.migrate() == 1
    assert path.read_text(encoding="utf-8") == first
    assert Store(path).get("a")["amount_cents"] == 100


def test_old_dict_format_still_readable(tmp_path):
    from ledger.store import Store
    path = tmp_path / "db.json"
    path.write_text(json.dumps({"items": [_rec("x", 42, category="misc")]}),
                    encoding="utf-8")
    assert Store(path).get("x")["amount_cents"] == 42


def test_import_records_is_atomic(tmp_path):
    store = JsonStore(tmp_path / "db.json")
    bad = _rec("bad", 5)
    bad["amount_cents"] = "lots"
    try:
        import_records(store, [_rec("good", 100), bad])
    except ValueError:
        pass
    else:
        raise AssertionError("atomic import accepted a bad record")
    assert JsonStore(tmp_path / "db.json").get("good") is None


def test_apply_price_updates_rolls_back_all(tmp_path):
    store = JsonStore(tmp_path / "db.json")
    import_records(store, [_rec("a", 100), _rec("b", 200)])
    try:
        apply_price_updates(store, [("a", 111), ("b", -1)])
    except ValueError:
        pass
    else:
        raise AssertionError("invalid update was accepted")
    fresh = JsonStore(tmp_path / "db.json")
    assert fresh.get("a")["amount_cents"] == 100
    assert fresh.get("b")["amount_cents"] == 200
'''

_T2_SEED = '''[
  {"id": "seed-1", "date": "2026-01-01", "category": "food",
   "amount_cents": 1250, "note": "team lunch", "tags": ["work"]},
  {"id": "seed-2", "date": "2026-01-02", "category": "travel",
   "amount_cents": 3000, "note": "train", "tags": []}
]
'''


def _t2_specs():
    specs = []
    calc = [
        ("fees", "Fees", 40, 5, 20, "0.02"), ("tax", "Tax", 25, 3, 12, "0.21"),
        ("discounts", "Discounts", 90, 10, 50, "0.15"), ("rounding", "Rounding", 100, 10, 50, "1.0"),
        ("limits", "Limits", 1000, 100, 500, "1.0"), ("budgets", "Budgets", 500, 50, 250, "0.9"),
        ("exchange", "Exchange", 10000, 1000, 5000, "0.85"), ("interest", "Interest", 12, 2, 6, "0.05"),
        ("shares", "Shares", 10, 1, 5, "0.5"), ("weights", "Weights", 60, 10, 30, "1.25"),
        ("thresholds", "Thresholds", 75, 15, 45, "0.75"), ("surcharges", "Surcharges", 30, 4, 15, "1.1"),
    ]
    for slug, pascal, high, low, mid, factor in calc:
        specs.append((f"calc/{slug}.py", slug, pascal, pascal,
                      dict(high=high, low=low, mid=mid, factor=factor)))
    return specs


def _t2_task():
    assert "get_many" in _T2_REPORTING_REF and "put_many" in _T2_SYNC_REF
    assert "Store" in _T2_CLI_REF and "put_many" in _T2_CLI_REF
    files = {
        "ledger/__init__.py": (
            '"""Ledger package."""\n'
            "from ledger.model import make_record\n"
            "from ledger.store import JsonStore\n\n"
            '__all__ = ["JsonStore", "make_record"]\n'),
        "ledger/model.py": _T2_MODEL,
        "ledger/store.py": _T2_STORE_OLD,
        "ledger/services.py": _T2_SERVICES_OLD,
        "ledger/reporting.py": _T2_REPORTING,
        "ledger/search.py": _T2_SEARCH,
        "ledger/exporter.py": _T2_EXPORTER,
        "ledger/sync.py": _T2_SYNC,
        "ledger/cli.py": _T2_CLI_OLD,
        "ledger/validation.py": _T2_VALIDATION,
        "ledger/formatting.py": _T2_FORMATTING,
        "ledger/config.py": _T2_CONFIG,
        "ledger/legacy_store.py": _T2_LEGACY,
        "ledger/calc/__init__.py": '"""Calculation helper plugins."""\n',
        "tests/test_visible.py": _T2_VISIBLE,
        "data/seed.json": _T2_SEED,
        "README.md": (
            "# ledger\n\n"
            "Small expense ledger. CLI: `python -m ledger.cli --db DB "
            "add|list|summary|export|search|import`. Records are dicts "
            "validated by `ledger/model.py: validate_record`. The on-disk "
            "format is described in `docs/migration-old.md`.\n"),
        "docs/migration-old.md": (
            "# Storage format (old notes)\n\n"
            "The file is a JSON list of records (format v1), rewritten in "
            "full on every `put`. These notes predate any batched store; "
            "they describe why bulk imports used to be slow. The legacy "
            "text store in `ledger/legacy_store.py` is deprecated.\n"),
        "docs/runbook.md": (
            "# Runbook\n\n"
            "- One record per JSON object; ids are unique strings.\n"
            "- `list_all()` sorts by (date, id). Amounts are integer cents.\n"
            "- Imports come from JSON files shaped like `data/seed.json`.\n"),
        "CHANGELOG.md": (
            "# Changelog\n\n## 0.9.0\n- Search and sync helpers added.\n\n"
            "## 0.8.0\n- Legacy text store deprecated.\n"),
        "examples/import_demo.py": (
            '"""Import the seed file into a fresh store and print totals."""\n'
            "import json\nimport sys\nfrom pathlib import Path\n\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parent.parent))\n"
            "from ledger.services import import_records\n"
            "from ledger.store import JsonStore\n\n\n"
            "def main(argv=None):\n"
            "    root = Path(__file__).resolve().parent.parent\n"
            "    db = Path('demo-ledger.json')\n"
            "    rows = json.loads((root / 'data' / 'seed.json').read_text(encoding='utf-8'))\n"
            "    store = JsonStore(db)\n"
            "    print(import_records(store, rows))\n"
            "    print(store.totals_by_category())\n"
            "    return 0\n\n\n"
            "if __name__ == '__main__':\n"
            "    sys.exit(main())\n"),
    }
    files.update(_fillers(_t2_specs(), "ledger"))
    turns = [
        "The ledger's storage layer is the bottleneck we keep working around: "
        "`JsonStore.put` rewrites the whole file per record, bulk imports do one "
        "write per row, and a failed import leaves half the batch behind. Replace "
        "it with a new batched, transactional store and migrate the call sites in "
        "`ledger/services.py`, `ledger/reporting.py`, `ledger/exporter.py`, "
        "`ledger/search.py`, `ledger/sync.py` and `ledger/cli.py` (about 15 call "
        "sites) to use it. Keep `JsonStore` importable as a deprecated alias so "
        "existing imports do not break, and keep every CLI command and service "
        "function behaving exactly as before for valid inputs.\n\n"
        "The new interface, in `ledger/store.py`, must be exactly this:\n"
        "- `Store(path)`; reads one v2 file at *path* (creating parent dirs on write).\n"
        "- `get(item_id) -> dict | None`; `get_many(ids) -> {id: record}` for the "
        "ids that exist, in input order, duplicates collapsed.\n"
        "- `put(record)`; `put_many(records) -> int`: validate the WHOLE batch "
        "first (same rules as `ledger.model.validate_record`), apply all of it "
        "(for duplicate ids in one batch the last wins), and write the file once. "
        "If any record is invalid, raise ValueError and change nothing.\n"
        "- `delete(item_id) -> bool`; `delete_many(ids) -> int` removed (missing\n"
        "  ids ignored).\n"
        "- `list_all() -> [record]` sorted by (date, id), as before.\n"
        "- `transaction()`: a context manager. Inside it, reads see buffered "
        "writes; on clean exit everything commits in one write; on any exception "
        "nothing is written and the file is byte-identical to before. Nesting a "
        "transaction inside another raises RuntimeError.\n"
        "- `migrate() -> int`: rewrite the file in format v2 and return the record\n"
        "  count. It must be idempotent: calling it twice leaves the same records\n"
        "  and the same file bytes after the second call as after the first.\n"
        "- Records returned by `get`/`get_many`/`list_all` are copies: mutating "
        "them must not affect the store.\n\n"
        "Format v2 on disk is `{\"version\": 2, \"items\": {id: record}}` written "
        "deterministically (sorted keys). Old files must stay readable with the "
        "new store: both the v1 bare JSON list (see `data/seed.json`) and the "
        "v1 `{\"items\": [...]}` dict, without rewriting the file merely because "
        "it was read. Writes are atomic (temp file + replace).\n\n"
        "What will be judged: the new `Store` API above (batch atomicity, "
        "transaction commit/rollback/nesting, copies, `delete_many` counts), "
        "migration from both v1 shapes plus idempotence, `import_records` and "
        "`apply_price_updates` becoming all-or-nothing through the service layer, "
        "and regressions: CLI add/list/summary, valid imports, totals, CSV export "
        "format and search behaving as they do today (the visible tests must "
        "keep passing)."
    ]
    return Task(
        id="lg-migrate-storage", kind="software", files=files, notes=[], turns=turns,
        check=_check(_T2_VISIBLE, _T2_EVAL),
        reference={"files": {
            "ledger/store.py": _T2_STORE_REF,
            "ledger/services.py": _T2_SERVICES_REF,
            "ledger/reporting.py": _T2_REPORTING_REF,
            "ledger/exporter.py": _T2_EXPORTER_REF,
            "ledger/sync.py": _T2_SYNC_REF,
            "ledger/cli.py": _T2_CLI_REF,
            "ledger/__init__.py": (
                '"""Ledger package."""\n'
                "from ledger.model import make_record\n"
                "from ledger.store import JsonStore, Store\n\n"
                '__all__ = ["JsonStore", "Store", "make_record"]\n'),
        }, "answers": ["Replaced JsonStore with batched transactional Store and migrated call sites."]},
        wrong={"files": {
            "ledger/store.py": _T2_STORE_WRONG,
            "ledger/cli.py": _T2_CLI_WRONG,
        }, "answers": ["Added a Store facade over per-record writes and migrated the CLI only."]},
    )

# ==========================================================================
# Task 3: lg-feature-permissions -- roles across service, CLI, audit, export
# ==========================================================================

_T3_MODEL = '''"""Workspace model: projects, notes and roles."""
from __future__ import annotations

ROLE_OWNER = "owner"
ROLE_EDITOR = "editor"
ROLE_VIEWER = "viewer"
ROLES = (ROLE_OWNER, ROLE_EDITOR, ROLE_VIEWER)
ROLE_RANK = {ROLE_VIEWER: 1, ROLE_EDITOR: 2, ROLE_OWNER: 3}


def validate_role(role):
    if role not in ROLES:
        raise ValueError("unknown role %r (expected one of %s)" % (role, ", ".join(ROLES)))
    return role


def can_read(role):
    return role in ROLES


def can_write(role):
    return role in (ROLE_OWNER, ROLE_EDITOR)


def can_manage_members(role):
    return role == ROLE_OWNER


def role_of(project, user):
    """Role of *user* in *project*, or None when not a member."""
    if user is None:
        return None
    return dict(project.get("members") or {}).get(user)


def normalise_project(project):
    """Fill in members for old files: the owner field is the sole owner."""
    project = dict(project)
    members = dict(project.get("members") or {})
    owner = project.get("owner") or "owner"
    project["owner"] = owner
    if owner not in members:
        members[owner] = ROLE_OWNER
    project["members"] = members
    return project


def member_count(project):
    return len(project.get("members") or {})


def owners(project):
    return [u for u, r in (project.get("members") or {}).items() if r == ROLE_OWNER]
'''

_T3_STORE = '''"""JSON workspace store plus its append-only audit log.

File format: ``{"projects": {id: project}, "notes": {id: note}}`` where a
project is ``{"id", "title", "owner", "members": {user: role}}`` and a note
is ``{"id", "project_id", "title", "body", "author", "seq", "tags"}``.
Files written before permissions existed have no ``members`` key.
The audit log lives next to the database at ``<db>.audit.jsonl``.
"""
from __future__ import annotations

import json
from pathlib import Path

from teambox.model import normalise_project


class WorkspaceStore:
    def __init__(self, path):
        self.path = Path(path)
        self.audit_path = Path(str(path) + ".audit.jsonl")

    def load(self):
        if not self.path.is_file():
            return {"projects": {}, "notes": {}}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        projects = {}
        for pid, project in (data.get("projects") or {}).items():
            normalised = normalise_project(project)
            normalised.setdefault("id", pid)
            projects[pid] = normalised
        notes = {}
        for nid, note in (data.get("notes") or {}).items():
            note = dict(note)
            note.setdefault("id", nid)
            note.setdefault("tags", [])
            note.setdefault("author", note.get("owner", "owner"))
            notes[nid] = note
        return {"projects": projects, "notes": notes}

    def save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, indent=2, sort_keys=True) + "\\n"
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(self.path)

    # -- audit log --------------------------------------------------------
    def append_audit(self, entry):
        """Append one JSON line; seq is 1-based and counts existing lines."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        seq = 1
        if self.audit_path.is_file():
            seq += sum(1 for line in self.audit_path.read_text(
                encoding="utf-8").splitlines() if line.strip())
        row = {"seq": seq}
        row.update(entry)
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\\n")
        return row

    def read_audit(self):
        if not self.audit_path.is_file():
            return []
        return [json.loads(line) for line in
                self.audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
'''

_T3_EXPORTER = '''"""Plain-text project export (format is part of the public contract)."""
from __future__ import annotations


def format_export(project, notes):
    """Export text: a header line, then ``id<TAB>title<TAB>body`` per note."""
    lines = ["# project %s (%s)" % (project["id"], project.get("title", ""))]
    for note in sorted(notes, key=lambda n: (n.get("seq", 0), n["id"])):
        lines.append("%s\\t%s\\t%s" % (note["id"], note.get("title", ""), note.get("body", "")))
    return "\\n".join(lines) + "\\n"


def count_notes(notes):
    return len(list(notes))
'''

_T3_SERVICE_OLD = '''"""Workspace service (single-user version: no permissions yet)."""
from __future__ import annotations

from teambox.model import normalise_project
from teambox.store import WorkspaceStore


class WorkspaceService:
    """Projects and notes for a single local user."""

    def __init__(self, path):
        self.store = WorkspaceStore(path)
        data = self.store.load()
        self._seq = max([n.get("seq", 0) for n in data["notes"].values()], default=0)

    # -- projects ---------------------------------------------------------
    def create_project(self, project_id, title, owner="owner"):
        data = self.store.load()
        if project_id in data["projects"]:
            raise ValueError("project already exists: %s" % (project_id,))
        project = normalise_project({"id": project_id, "title": title, "owner": owner})
        data["projects"][project_id] = project
        self.store.save(data)
        return dict(project)

    def get_project(self, project_id):
        project = self._project(project_id)
        return dict(project)

    def list_projects(self):
        data = self.store.load()
        return [dict(data["projects"][pid]) for pid in sorted(data["projects"])]

    def delete_project(self, project_id):
        data = self.store.load()
        self._project_in(data, project_id)
        del data["projects"][project_id]
        data["notes"] = {nid: n for nid, n in data["notes"].items()
                         if n["project_id"] != project_id}
        self.store.save(data)
        return True

    # -- notes ------------------------------------------------------------
    def create_note(self, project_id, note_id, title, body, author="owner", tags=None):
        data = self.store.load()
        self._project_in(data, project_id)
        if note_id in data["notes"]:
            raise ValueError("note already exists: %s" % (note_id,))
        self._seq += 1
        note = {"id": note_id, "project_id": project_id, "title": title,
                "body": body, "author": author, "seq": self._seq,
                "tags": list(tags or [])}
        data["notes"][note_id] = note
        self.store.save(data)
        return dict(note)

    def get_note(self, project_id, note_id):
        data = self.store.load()
        self._project_in(data, project_id)
        return dict(self._note_in(data, project_id, note_id))

    def list_notes(self, project_id):
        data = self.store.load()
        self._project_in(data, project_id)
        rows = [n for n in data["notes"].values() if n["project_id"] == project_id]
        return [dict(n) for n in sorted(rows, key=lambda n: (n.get("seq", 0), n["id"]))]

    def update_note(self, project_id, note_id, title=None, body=None):
        data = self.store.load()
        self._project_in(data, project_id)
        note = self._note_in(data, project_id, note_id)
        if title is not None:
            note["title"] = title
        if body is not None:
            note["body"] = body
        self.store.save(data)
        return dict(note)

    def delete_note(self, project_id, note_id):
        data = self.store.load()
        self._project_in(data, project_id)
        self._note_in(data, project_id, note_id)
        del data["notes"][note_id]
        self.store.save(data)
        return True

    # -- search / export --------------------------------------------------
    def search(self, text):
        data = self.store.load()
        needle = str(text).lower()
        out = []
        for note in data["notes"].values():
            hay = "%s %s" % (note.get("title", ""), note.get("body", ""))
            if needle in hay.lower():
                out.append(dict(note))
        return sorted(out, key=lambda n: (n["project_id"], n.get("seq", 0), n["id"]))

    def export_project(self, project_id):
        from teambox.exporter import format_export
        return format_export(self.get_project(project_id), self.list_notes(project_id))

    # -- helpers ----------------------------------------------------------
    def _project(self, project_id):
        return self._project_in(self.store.load(), project_id)

    @staticmethod
    def _project_in(data, project_id):
        try:
            return data["projects"][project_id]
        except KeyError:
            raise KeyError("unknown project: %s" % (project_id,)) from None

    @staticmethod
    def _note_in(data, project_id, note_id):
        note = data["notes"].get(note_id)
        if note is None or note["project_id"] != project_id:
            raise KeyError("unknown note %s in project %s" % (note_id, project_id))
        return note
'''

_T3_SERVICE_REF = '''"""Workspace service with role-based permissions.

Enforcement lives here, in the service layer, so direct API callers cannot
bypass the CLI checks.  ``actor=None`` is the legacy single-user mode and
keeps the old unrestricted behaviour for backwards compatibility; an
explicit actor is always checked against the project membership.
Every mutating attempt, and every denied attempt of any kind, is written
to the audit log (ids and actor only -- never note titles or bodies).
"""
from __future__ import annotations

from teambox.model import (
    ROLE_EDITOR,
    ROLE_OWNER,
    ROLE_VIEWER,
    ROLES,
    normalise_project,
    owners,
    role_of,
    validate_role,
)
from teambox.store import WorkspaceStore


class WorkspaceService:
    """Projects and notes with owner/editor/viewer permissions."""

    def __init__(self, path):
        self.store = WorkspaceStore(path)
        data = self.store.load()
        self._seq = max([n.get("seq", 0) for n in data["notes"].values()], default=0)

    # -- audit + permission helpers --------------------------------------
    def _audit(self, actor, action, project_id, note_id, result, detail=""):
        self.store.append_audit({
            "actor": actor if actor is not None else "legacy",
            "action": action, "project_id": project_id,
            "note_id": note_id, "result": result, "detail": detail,
        })

    def _deny(self, actor, action, project_id, note_id, why):
        self._audit(actor, action, project_id, note_id, "denied", why)
        raise PermissionError("%s denied for actor %r: %s" % (action, actor, why))

    def _role(self, project, actor):
        if actor is None:
            return ROLE_OWNER
        return role_of(project, actor)

    def _require_read(self, project, actor, action, note_id=None):
        role = self._role(project, actor)
        if role is None:
            self._deny(actor, action, project["id"], note_id, "not a member")
        return role

    def _require_write(self, project, actor, action, note_id=None, note=None):
        role = self._role(project, actor)
        if role is None:
            self._deny(actor, action, project["id"], note_id, "not a member")
        if role == ROLE_VIEWER:
            self._deny(actor, action, project["id"], note_id, "viewer is read-only")
        if role == ROLE_EDITOR and note is not None and note.get("author") != actor:
            self._deny(actor, action, project["id"], note_id,
                       "editors may only change their own notes")
        return role

    def _require_owner(self, project, actor, action, note_id=None):
        role = self._role(project, actor)
        if role is None:
            self._deny(actor, action, project["id"], note_id, "not a member")
        if role != ROLE_OWNER:
            self._deny(actor, action, project["id"], note_id, "owner role required")
        return role

    # -- projects ---------------------------------------------------------
    def create_project(self, project_id, title, owner="owner", actor=None):
        creator = actor or owner
        data = self.store.load()
        if project_id in data["projects"]:
            raise ValueError("project already exists: %s" % (project_id,))
        project = normalise_project({
            "id": project_id, "title": title, "owner": creator,
            "members": {creator: ROLE_OWNER},
        })
        data["projects"][project_id] = project
        self.store.save(data)
        self._audit(actor, "create_project", project_id, None, "allowed")
        return dict(project)

    def get_project(self, project_id, actor=None):
        project = self._project(project_id)
        self._require_read(project, actor, "get_project")
        return dict(project)

    def list_projects(self, actor=None):
        data = self.store.load()
        out = []
        for pid in sorted(data["projects"]):
            project = data["projects"][pid]
            if actor is None or role_of(project, actor) is not None:
                out.append(dict(project))
        return out

    def delete_project(self, project_id, actor=None):
        data = self.store.load()
        project = self._project_in(data, project_id)
        self._require_owner(project, actor, "delete_project")
        del data["projects"][project_id]
        data["notes"] = {nid: n for nid, n in data["notes"].items()
                         if n["project_id"] != project_id}
        self.store.save(data)
        self._audit(actor, "delete_project", project_id, None, "allowed")
        return True

    # -- membership -------------------------------------------------------
    def add_member(self, project_id, user, role, actor=None):
        validate_role(role)
        if not str(user).strip():
            raise ValueError("user must not be empty")
        data = self.store.load()
        project = self._project_in(data, project_id)
        self._require_owner(project, actor, "add_member")
        members = dict(project.get("members") or {})
        if members.get(user) == ROLE_OWNER and role != ROLE_OWNER and len(owners(project)) == 1:
            self._audit(actor, "add_member", project_id, None, "denied", "last owner")
            raise ValueError("cannot demote the last owner of %s" % (project_id,))
        members[user] = role
        project["members"] = members
        if role == ROLE_OWNER and project.get("owner") not in members:
            project["owner"] = user
        data["projects"][project_id] = project
        self.store.save(data)
        self._audit(actor, "add_member", project_id, None, "allowed", "%s:%s" % (user, role))
        return dict(project)

    def remove_member(self, project_id, user, actor=None):
        data = self.store.load()
        project = self._project_in(data, project_id)
        self._require_owner(project, actor, "remove_member")
        members = dict(project.get("members") or {})
        if user not in members:
            raise KeyError("not a member of %s: %s" % (project_id, user))
        if members[user] == ROLE_OWNER and len(owners(project)) == 1:
            self._audit(actor, "remove_member", project_id, None, "denied", "last owner")
            raise ValueError("cannot remove the last owner of %s" % (project_id,))
        del members[user]
        project["members"] = members
        data["projects"][project_id] = project
        self.store.save(data)
        self._audit(actor, "remove_member", project_id, None, "allowed", user)
        return dict(project)

    # -- notes ------------------------------------------------------------
    def create_note(self, project_id, note_id, title, body, author="owner",
                    tags=None, actor=None):
        data = self.store.load()
        project = self._project_in(data, project_id)
        self._require_write(project, actor, "create_note", note_id)
        if note_id in data["notes"]:
            raise ValueError("note already exists: %s" % (note_id,))
        # The default author ("owner") follows the actor; explicit authors are honoured.
        effective_author = actor if (actor is not None and author == "owner") else author
        self._seq += 1
        note = {"id": note_id, "project_id": project_id, "title": title,
                "body": body, "author": effective_author, "seq": self._seq,
                "tags": list(tags or [])}
        data["notes"][note_id] = note
        self.store.save(data)
        self._audit(actor, "create_note", project_id, note_id, "allowed")
        return dict(note)

    def get_note(self, project_id, note_id, actor=None):
        data = self.store.load()
        project = self._project_in(data, project_id)
        self._require_read(project, actor, "get_note", note_id)
        return dict(self._note_in(data, project_id, note_id))

    def list_notes(self, project_id, actor=None):
        data = self.store.load()
        project = self._project_in(data, project_id)
        self._require_read(project, actor, "list_notes")
        rows = [n for n in data["notes"].values() if n["project_id"] == project_id]
        return [dict(n) for n in sorted(rows, key=lambda n: (n.get("seq", 0), n["id"]))]

    def update_note(self, project_id, note_id, title=None, body=None, actor=None):
        data = self.store.load()
        project = self._project_in(data, project_id)
        note = self._note_in(data, project_id, note_id)
        self._require_write(project, actor, "update_note", note_id, note=note)
        if title is not None:
            note["title"] = title
        if body is not None:
            note["body"] = body
        self.store.save(data)
        self._audit(actor, "update_note", project_id, note_id, "allowed")
        return dict(note)

    def delete_note(self, project_id, note_id, actor=None):
        data = self.store.load()
        project = self._project_in(data, project_id)
        note = self._note_in(data, project_id, note_id)
        self._require_write(project, actor, "delete_note", note_id, note=note)
        del data["notes"][note_id]
        self.store.save(data)
        self._audit(actor, "delete_note", project_id, note_id, "allowed")
        return True

    # -- search / export --------------------------------------------------
    def search(self, text, actor=None):
        data = self.store.load()
        needle = str(text).lower()
        out = []
        for note in data["notes"].values():
            project = data["projects"].get(note["project_id"])
            if project is None:
                continue
            if actor is not None and role_of(project, actor) is None:
                continue
            hay = "%s %s" % (note.get("title", ""), note.get("body", ""))
            if needle in hay.lower():
                out.append(dict(note))
        return sorted(out, key=lambda n: (n["project_id"], n.get("seq", 0), n["id"]))

    def export_project(self, project_id, actor=None):
        from teambox.exporter import format_export
        project = self._project(project_id)
        self._require_read(project, actor, "export_project")
        self._audit(actor, "export_project", project_id, None, "allowed")
        return format_export(project, self.list_notes(project_id, actor=actor))

    # -- audit access -----------------------------------------------------
    def read_audit(self):
        return self.store.read_audit()

    # -- helpers ----------------------------------------------------------
    def _project(self, project_id):
        return self._project_in(self.store.load(), project_id)

    @staticmethod
    def _project_in(data, project_id):
        try:
            return data["projects"][project_id]
        except KeyError:
            raise KeyError("unknown project: %s" % (project_id,)) from None

    @staticmethod
    def _note_in(data, project_id, note_id):
        note = data["notes"].get(note_id)
        if note is None or note["project_id"] != project_id:
            raise KeyError("unknown note %s in project %s" % (note_id, project_id))
        return note
'''

# Plausible partial fix: permissions in the service, but editors can touch
# any note, denied attempts are not audited, search/export leak, and the
# last owner is not protected.
_T3_SERVICE_WRONG = _T3_SERVICE_REF.replace(
    """        if role == ROLE_EDITOR and note is not None and note.get("author") != actor:
            self._deny(actor, action, project["id"], note_id,
                       "editors may only change their own notes")
""",
    "",
).replace(
    """    def _deny(self, actor, action, project_id, note_id, why):
        self._audit(actor, action, project_id, note_id, "denied", why)
        raise PermissionError("%s denied for actor %r: %s" % (action, actor, why))""",
    """    def _deny(self, actor, action, project_id, note_id, why):
        raise PermissionError("%s denied for actor %r: %s" % (action, actor, why))""",
).replace(
    """            if actor is not None and role_of(project, actor) is None:
                continue
""",
    "",
).replace(
    """        if members.get(user) == ROLE_OWNER and role != ROLE_OWNER and len(owners(project)) == 1:
            self._audit(actor, "add_member", project_id, None, "denied", "last owner")
            raise ValueError("cannot demote the last owner of %s" % (project_id,))
""",
    "",
).replace(
    """        if members[user] == ROLE_OWNER and len(owners(project)) == 1:
            self._audit(actor, "remove_member", project_id, None, "denied", "last owner")
            raise ValueError("cannot remove the last owner of %s" % (project_id,))
""",
    "",
).replace(
    """        project = self._project(project_id)
        self._require_read(project, actor, "export_project")
        self._audit(actor, "export_project", project_id, None, "allowed")""",
    """        project = self._project(project_id)
        self._audit(actor, "export_project", project_id, None, "allowed")""",
)
assert _T3_SERVICE_WRONG != _T3_SERVICE_REF

_T3_CLI_OLD = '''"""Command line interface for the workspace tool."""
import argparse
import sys

from teambox.service import WorkspaceService


def _build_parser():
    parser = argparse.ArgumentParser(prog="teambox")
    parser.add_argument("--db", required=True, help="path to the JSON workspace file")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("create-project")
    p.add_argument("--id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--owner", default="owner")

    p = sub.add_parser("add-member")
    p.add_argument("--project", required=True)
    p.add_argument("--user", required=True)
    p.add_argument("--role", required=True)

    p = sub.add_parser("remove-member")
    p.add_argument("--project", required=True)
    p.add_argument("--user", required=True)

    sub.add_parser("list-projects")

    p = sub.add_parser("delete-project")
    p.add_argument("--project", required=True)

    p = sub.add_parser("add-note")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--body", default="")
    p.add_argument("--author", default="owner")

    sub.add_parser("list-notes").add_argument("--project", required=True)
    p = sub.add_parser("show-note")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)

    p = sub.add_parser("edit-note")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--title", default=None)
    p.add_argument("--body", default=None)

    p = sub.add_parser("delete-note")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)

    p = sub.add_parser("search")
    p.add_argument("text")

    p = sub.add_parser("export")
    p.add_argument("--project", required=True)
    return parser


def main(argv=None):
    args = _build_parser().parse_args(argv)
    svc = WorkspaceService(args.db)

    if args.command == "create-project":
        svc.create_project(args.id, args.title, owner=args.owner)
        print(args.id)
    elif args.command == "add-member":
        # Present in the CLI shell but the old service has no such method.
        svc.add_member(args.project, args.user, args.role)
        print(args.user)
    elif args.command == "remove-member":
        svc.remove_member(args.project, args.user)
        print(args.user)
    elif args.command == "list-projects":
        for project in svc.list_projects():
            print("%s %s %s" % (project["id"], project.get("title", ""), project.get("owner", "")))
    elif args.command == "delete-project":
        svc.delete_project(args.project)
        print(args.project)
    elif args.command == "add-note":
        svc.create_note(args.project, args.id, args.title, args.body, author=args.author)
        print(args.id)
    elif args.command == "list-notes":
        for note in svc.list_notes(args.project):
            print("%s %s" % (note["id"], note.get("title", "")))
    elif args.command == "show-note":
        note = svc.get_note(args.project, args.id)
        print("%s\\t%s\\t%s" % (note["id"], note.get("title", ""), note.get("body", "")))
    elif args.command == "edit-note":
        svc.update_note(args.project, args.id, title=args.title, body=args.body)
        print(args.id)
    elif args.command == "delete-note":
        svc.delete_note(args.project, args.id)
        print(args.id)
    elif args.command == "search":
        for note in svc.search(args.text):
            print("%s %s" % (note["project_id"], note["id"]))
    elif args.command == "export":
        sys.stdout.write(svc.export_project(args.project))
    else:  # pragma: no cover
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

_T3_CLI_REF = '''"""Command line interface for the workspace tool.

``--user USER`` (before the subcommand) selects the actor; enforcement
happens in WorkspaceService, not here.  Omitting ``--user`` keeps the
legacy single-user behaviour.  Permission and validation errors print
``error: ...`` to stderr and return exit code 2.
"""
import argparse
import sys

from teambox.service import WorkspaceService


def _build_parser():
    parser = argparse.ArgumentParser(prog="teambox")
    parser.add_argument("--db", required=True, help="path to the JSON workspace file")
    parser.add_argument("--user", default=None, help="acting user (enables permissions)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("create-project")
    p.add_argument("--id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--owner", default="owner")

    p = sub.add_parser("add-member")
    p.add_argument("--project", required=True)
    p.add_argument("--user", required=True, dest="member_user")
    p.add_argument("--role", required=True)

    p = sub.add_parser("remove-member")
    p.add_argument("--project", required=True)
    p.add_argument("--user", required=True, dest="member_user")

    sub.add_parser("list-projects")

    p = sub.add_parser("delete-project")
    p.add_argument("--project", required=True)

    p = sub.add_parser("add-note")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--body", default="")
    p.add_argument("--author", default="owner")

    sub.add_parser("list-notes").add_argument("--project", required=True)
    p = sub.add_parser("show-note")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)

    p = sub.add_parser("edit-note")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--title", default=None)
    p.add_argument("--body", default=None)

    p = sub.add_parser("delete-note")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)

    p = sub.add_parser("search")
    p.add_argument("text")

    p = sub.add_parser("export")
    p.add_argument("--project", required=True)
    return parser


def main(argv=None):
    args = _build_parser().parse_args(argv)
    actor = getattr(args, "user", None)
    svc = WorkspaceService(args.db)
    try:
        if args.command == "create-project":
            svc.create_project(args.id, args.title, owner=args.owner, actor=actor)
            print(args.id)
        elif args.command == "add-member":
            svc.add_member(args.project, args.member_user, args.role, actor=actor)
            print(args.member_user)
        elif args.command == "remove-member":
            svc.remove_member(args.project, args.member_user, actor=actor)
            print(args.member_user)
        elif args.command == "list-projects":
            for project in svc.list_projects(actor=actor):
                print("%s %s %s" % (project["id"], project.get("title", ""), project.get("owner", "")))
        elif args.command == "delete-project":
            svc.delete_project(args.project, actor=actor)
            print(args.project)
        elif args.command == "add-note":
            svc.create_note(args.project, args.id, args.title, args.body,
                            author=args.author, actor=actor)
            print(args.id)
        elif args.command == "list-notes":
            for note in svc.list_notes(args.project, actor=actor):
                print("%s %s" % (note["id"], note.get("title", "")))
        elif args.command == "show-note":
            note = svc.get_note(args.project, args.id, actor=actor)
            print("%s\\t%s\\t%s" % (note["id"], note.get("title", ""), note.get("body", "")))
        elif args.command == "edit-note":
            svc.update_note(args.project, args.id, title=args.title, body=args.body, actor=actor)
            print(args.id)
        elif args.command == "delete-note":
            svc.delete_note(args.project, args.id, actor=actor)
            print(args.id)
        elif args.command == "search":
            for note in svc.search(args.text, actor=actor):
                print("%s %s" % (note["project_id"], note["id"]))
        elif args.command == "export":
            sys.stdout.write(svc.export_project(args.project, actor=actor))
        else:  # pragma: no cover
            return 2
    except PermissionError as exc:
        print("error: %s" % (exc,), file=sys.stderr)
        return 2
    except (KeyError, ValueError) as exc:
        print("error: %s" % (exc,), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

_T3_AUDIT = '''"""Audit log helpers: entries carry ids and actors, never note content."""
from __future__ import annotations


ACTIONS = (
    "create_project", "delete_project", "add_member", "remove_member",
    "create_note", "update_note", "delete_note", "get_note",
    "list_notes", "export_project",
)


def is_denied(entry):
    return entry.get("result") == "denied"


def summarise(entries):
    out = {"allowed": 0, "denied": 0}
    for entry in entries:
        key = entry.get("result")
        if key in out:
            out[key] += 1
    return out


def filter_entries(entries, actor=None, action=None, result=None):
    out = list(entries)
    if actor is not None:
        out = [e for e in out if e.get("actor") == actor]
    if action is not None:
        out = [e for e in out if e.get("action") == action]
    if result is not None:
        out = [e for e in out if e.get("result") == result]
    return out
'''

_T3_VALIDATION = '''"""Validation helpers for workspace inputs."""
from __future__ import annotations

from teambox.model import ROLES, validate_role


def validate_project_id(project_id):
    if not str(project_id).strip():
        raise ValueError("project id must not be empty")
    return str(project_id)


def validate_note_id(note_id):
    if not str(note_id).strip():
        raise ValueError("note id must not be empty")
    return str(note_id)


def validate_title(title):
    if not str(title).strip():
        raise ValueError("title must not be empty")
    return str(title)
'''

_T3_CONFIG = '''"""Workspace tool configuration."""
from __future__ import annotations


class Config:
    def __init__(self, db_path="workspace.json", audit=True):
        self.db_path = db_path
        self.audit = bool(audit)

    @classmethod
    def from_dict(cls, data):
        data = dict(data or {})
        return cls(db_path=str(data.get("db_path", "workspace.json")),
                   audit=bool(data.get("audit", True)))

    def as_dict(self):
        return {"db_path": self.db_path, "audit": self.audit}
'''

_T3_LEGACY = '''"""Deprecated single-user adapter.  Do not use in new code.

Wraps WorkspaceService with the pre-permission call shapes.  It remains
only so old scripts keep importing; new code should call the service
with an explicit ``actor``.
"""
from __future__ import annotations

import warnings


class LegacyWorkspace:
    def __init__(self, path):
        warnings.warn("LegacyWorkspace is deprecated; pass actor= to WorkspaceService",
                      DeprecationWarning, stacklevel=2)
        from teambox.service import WorkspaceService
        self._svc = WorkspaceService(path)

    def add_note(self, project_id, note_id, title, body):
        return self._svc.create_note(project_id, note_id, title, body)

    def list_notes(self, project_id):
        return self._svc.list_notes(project_id)
'''

_T3_VISIBLE = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from teambox.cli import main
from teambox.service import WorkspaceService


def test_legacy_crud_without_actor(tmp_path):
    svc = WorkspaceService(tmp_path / "ws.json")
    svc.create_project("p1", "Alpha", owner="alice")
    svc.create_note("p1", "n1", "Hello", "body one", author="alice")
    svc.create_note("p1", "n2", "Second", "body two", author="bob")
    assert [n["id"] for n in svc.list_notes("p1")] == ["n1", "n2"]
    svc.update_note("p1", "n1", body="edited")
    assert svc.get_note("p1", "n1")["body"] == "edited"
    assert [p["id"] for p in svc.list_projects()] == ["p1"]
    assert [n["id"] for n in svc.search("second")] == ["n2"]


def test_export_format(tmp_path):
    svc = WorkspaceService(tmp_path / "ws.json")
    svc.create_project("p1", "Alpha", owner="alice")
    svc.create_note("p1", "n1", "Hello", "body one", author="alice")
    out = svc.export_project("p1")
    assert out.splitlines()[0] == "# project p1 (Alpha)"
    assert out.splitlines()[1] == "n1\\tHello\\tbody one"


def test_cli_without_user_still_works(tmp_path, capsys):
    db = str(tmp_path / "ws.json")
    assert main(["--db", db, "create-project", "--id", "p1", "--title", "Alpha"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "add-note", "--project", "p1", "--id", "n1",
                 "--title", "Hi", "--body", "there"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "list-notes", "--project", "p1"]) == 0
    assert "n1 Hi" in capsys.readouterr().out
'''

_T3_EVAL = '''import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from teambox.cli import main
from teambox.service import WorkspaceService

ROOT = Path(__file__).resolve().parent.parent


def _raises(exc_type, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except exc_type:
        return
    raise AssertionError("expected %s from %s" % (exc_type.__name__, getattr(fn, "__name__", fn)))


def _ws(tmp_path):
    svc = WorkspaceService(tmp_path / "ws.json")
    svc.create_project("p1", "Proj", owner="alice", actor="alice")
    svc.add_member("p1", "ed", "editor", actor="alice")
    svc.add_member("p1", "vic", "viewer", actor="alice")
    svc.create_note("p1", "boss-note", "Boss", "alice secret body", author="alice", actor="alice")
    svc.create_note("p1", "ed-note", "Ed note", "ed body", author="ed", actor="ed")
    return svc


# --- regressions (legacy behaviour, no actor) ---

def test_reg_legacy_crud_without_actor(tmp_path):
    svc = WorkspaceService(tmp_path / "ws.json")
    svc.create_project("p1", "Alpha", owner="alice")
    svc.create_note("p1", "n1", "Hello", "body", author="alice")
    svc.update_note("p1", "n1", body="edited")
    assert svc.get_note("p1", "n1")["body"] == "edited"
    svc.delete_note("p1", "n1")
    assert svc.list_notes("p1") == []


def test_reg_cli_without_user(tmp_path, capsys):
    db = str(tmp_path / "ws.json")
    assert main(["--db", db, "create-project", "--id", "p1", "--title", "A"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "add-note", "--project", "p1", "--id", "n1",
                 "--title", "T", "--body", "B"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "list-notes", "--project", "p1"]) == 0
    assert "n1" in capsys.readouterr().out


def test_reg_export_format_unchanged(tmp_path):
    svc = WorkspaceService(tmp_path / "ws.json")
    svc.create_project("p1", "Alpha", owner="alice")
    svc.create_note("p1", "n1", "Hello", "body one", author="alice")
    out = svc.export_project("p1")
    assert out.splitlines()[0] == "# project p1 (Alpha)"
    assert "n1\\tHello\\tbody one" in out


def test_reg_old_file_loads_in_legacy_mode(tmp_path):
    db = tmp_path / "old.json"
    db.write_text(json.dumps({
        "projects": {"old": {"id": "old", "title": "Old", "owner": "alice"}},
        "notes": {"n1": {"id": "n1", "project_id": "old", "title": "T",
                         "body": "B", "author": "alice", "seq": 1, "tags": []}},
    }), encoding="utf-8")
    svc = WorkspaceService(db)
    assert svc.get_note("old", "n1")["title"] == "T"
    assert [p["id"] for p in svc.list_projects()] == ["old"]


# --- permissions ---

def test_nonmember_cannot_read_note_directly(tmp_path):
    svc = _ws(tmp_path)
    _raises(PermissionError, svc.get_note, "p1", "boss-note", actor="mallory")
    _raises(PermissionError, svc.list_notes, "p1", actor="mallory")


def test_nonmember_projects_hidden_from_list_and_search(tmp_path):
    svc = _ws(tmp_path)
    assert svc.list_projects(actor="mallory") == []
    assert svc.search("secret", actor="mallory") == []
    assert [p["id"] for p in svc.list_projects(actor="vic")] == ["p1"]
    assert [n["id"] for n in svc.search("secret", actor="vic")] == ["boss-note"]


def test_viewer_can_read_but_not_create(tmp_path):
    svc = _ws(tmp_path)
    assert svc.get_note("p1", "boss-note", actor="vic")["id"] == "boss-note"
    _raises(PermissionError, svc.create_note, "p1", "x", "X", "body", actor="vic")
    _raises(PermissionError, svc.update_note, "p1", "boss-note", body="no", actor="vic")


def test_editor_can_create_and_edit_own_note(tmp_path):
    svc = _ws(tmp_path)
    svc.create_note("p1", "mine", "Mine", "draft", author="ed", actor="ed")
    svc.update_note("p1", "mine", body="revised", actor="ed")
    assert svc.get_note("p1", "mine", actor="ed")["body"] == "revised"
    svc.delete_note("p1", "mine", actor="ed")
    _raises(KeyError, svc.get_note, "p1", "mine", actor="alice")


def test_editor_cannot_edit_others_note(tmp_path):
    svc = _ws(tmp_path)
    _raises(PermissionError, svc.update_note, "p1", "boss-note",
            body="hijacked", actor="ed")
    assert svc.get_note("p1", "boss-note", actor="alice")["body"] == "alice secret body"


def test_editor_cannot_delete_others_note(tmp_path):
    svc = _ws(tmp_path)
    _raises(PermissionError, svc.delete_note, "p1", "boss-note", actor="ed")
    assert svc.get_note("p1", "boss-note", actor="alice")["id"] == "boss-note"


def test_editor_cannot_manage_members(tmp_path):
    svc = _ws(tmp_path)
    _raises(PermissionError, svc.add_member, "p1", "mallory", "editor", actor="ed")
    _raises(PermissionError, svc.remove_member, "p1", "vic", actor="ed")
    _raises(PermissionError, svc.delete_project, "p1", actor="ed")


def test_owner_can_add_and_remove_member(tmp_path):
    svc = _ws(tmp_path)
    svc.add_member("p1", "newbie", "viewer", actor="alice")
    assert svc.get_note("p1", "boss-note", actor="newbie")["id"] == "boss-note"
    svc.remove_member("p1", "newbie", actor="alice")
    _raises(PermissionError, svc.get_note, "p1", "boss-note", actor="newbie")


def test_last_owner_cannot_be_removed_or_demoted(tmp_path):
    svc = _ws(tmp_path)
    _raises(ValueError, svc.remove_member, "p1", "alice", actor="alice")
    _raises(ValueError, svc.add_member, "p1", "alice", "viewer", actor="alice")
    assert svc.get_project("p1", actor="alice")["members"]["alice"] == "owner"


def test_denied_and_allowed_attempts_are_audited(tmp_path):
    svc = _ws(tmp_path)
    _raises(PermissionError, svc.create_note, "p1", "nope", "Nope",
            "alice secret body", actor="vic")
    svc.create_note("p1", "ok-note", "OK", "fine body", author="alice", actor="alice")
    audit_path = tmp_path / "ws.json.audit.jsonl"
    text = audit_path.read_text(encoding="utf-8")
    entries = [json.loads(line) for line in text.splitlines() if line.strip()]
    denied = [e for e in entries if e["result"] == "denied" and e["actor"] == "vic"
              and e["action"] == "create_note"]
    allowed = [e for e in entries if e["result"] == "allowed" and e["actor"] == "alice"
               and e["action"] == "create_note"]
    assert denied, "denied viewer create attempt was not audited: %r" % (entries,)
    assert allowed, "allowed owner create was not audited"
    assert "alice secret body" not in text
    assert denied[0]["project_id"] == "p1"
    assert denied[0]["seq"] >= 1


def test_export_denied_for_nonmember_allowed_for_viewer(tmp_path):
    svc = _ws(tmp_path)
    _raises(PermissionError, svc.export_project, "p1", actor="mallory")
    out = svc.export_project("p1", actor="vic")
    assert out.splitlines()[0] == "# project p1 (Proj)"
    assert "boss-note" in out


def test_cli_user_flag_enforced_and_returns_2(tmp_path, capsys):
    db = str(tmp_path / "ws.json")
    svc = _ws(tmp_path)
    assert main(["--db", db, "--user", "vic", "add-note", "--project", "p1",
                 "--id", "cli-x", "--title", "X", "--body", "y"]) == 2
    capsys.readouterr()
    _raises(KeyError, svc.get_note, "p1", "cli-x")
    assert main(["--db", db, "--user", "alice", "add-note", "--project", "p1",
                 "--id", "cli-ok", "--title", "X", "--body", "y",
                 "--author", "alice"]) == 0
    capsys.readouterr()
    assert svc.get_note("p1", "cli-ok", actor="alice")["id"] == "cli-ok"


def test_service_layer_enforces_without_cli(tmp_path):
    # Direct service calls (no CLI involved) must be checked too.
    svc = _ws(tmp_path)
    _raises(PermissionError, svc.delete_note, "p1", "boss-note", actor="vic")
    _raises(PermissionError, svc.create_note, "p1", "direct", "D", "b", actor="mallory")


def test_old_file_members_default_to_owner_only(tmp_path):
    db = tmp_path / "old.json"
    db.write_text(json.dumps({
        "projects": {"old": {"id": "old", "title": "Old", "owner": "alice"}},
        "notes": {"n1": {"id": "n1", "project_id": "old", "title": "T",
                         "body": "B", "author": "alice", "seq": 1, "tags": []}},
    }), encoding="utf-8")
    svc = WorkspaceService(db)
    assert svc.get_note("old", "n1", actor="alice")["title"] == "T"
    _raises(PermissionError, svc.get_note, "old", "n1", actor="bob")


def test_permissions_documented(tmp_path):
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "--user" in readme
    assert "viewer" in readme and "editor" in readme
'''

_T3_SAMPLE = '''{
  "projects": {
    "old": {"id": "old", "title": "Old", "owner": "alice"}
  },
  "notes": {
    "n1": {"id": "n1", "project_id": "old", "title": "Legacy",
           "body": "from before permissions", "author": "alice", "seq": 1, "tags": []}
  }
}
'''

_T3_README_REF = (
    "# teambox\n\n"
    "Shared workspace notes. CLI: `python -m teambox.cli --db DB [--user USER] "
    "create-project|list-projects|add-note|list-notes|show-note|edit-note|"
    "delete-note|search|export|add-member|remove-member|delete-project`.\n\n"
    "## Permissions\n\n"
    "Roles per project: `owner`, `editor`, `viewer`. Owners manage members; "
    "editors create and change their own notes; viewers are read-only. "
    "Non-members cannot read a project at all. Omitting `--user` keeps the "
    "legacy single-user behaviour. See `docs/permissions.md` for the full "
    "rules, the audit log (`<db>.audit.jsonl`) and old-file handling.\n"
)

_T3_PERMS_DOC = (
    "# Permissions\n\n"
    "## Roles\n"
    "- owner: everything, including member management and project deletion.\n"
    "- editor: create notes; update/delete only notes they authored.\n"
    "- viewer: read-only (get, list, search, export).\n"
    "Non-members have no access; their presence is hidden from project lists\n"
    "and global search, and direct reads raise PermissionError.\n\n"
    "## Rules\n"
    "- Enforcement lives in `WorkspaceService` (the `actor=` argument), so\n"
    "  direct API callers are checked exactly like the CLI (`--user`).\n"
    "- `actor=None` (CLI without `--user`) is legacy single-user mode.\n"
    "- The last owner of a project cannot be removed or demoted.\n"
    "- Files written before permissions have no `members`; the project\n"
    "  `owner` field becomes the sole owner on load.\n\n"
    "## Audit\n"
    "Every mutating attempt and every denied attempt is appended as one JSON\n"
    "line to `<db>.audit.jsonl` with seq, actor, action, project_id, note_id\n"
    "and result (allowed/denied). Entries never contain note titles or bodies.\n"
    "Denied attempts are audited before PermissionError is raised, even\n"
    "though the actor had no right to make them.\n"
)


def _t3_specs():
    specs = []
    tools = [
        ("tags", "Tags", 30, 5, 15, "1.0"), ("attachments", "Attachments", 200, 20, 100, "0.5"),
        ("mentions", "Mentions", 50, 5, 25, "1.25"), ("checklists", "Checklists", 40, 4, 20, "0.75"),
        ("reminders", "Reminders", 365, 30, 180, "0.1"), ("pinboard", "Pinboard", 25, 3, 12, "2.0"),
        ("wordcount", "Wordcount", 10000, 100, 1000, "0.2"), ("snooze", "Snooze", 24, 2, 12, "1.5"),
        ("templates", "Templates", 60, 6, 30, "0.9"), ("archives", "Archives", 500, 50, 250, "0.8"),
        ("favourites", "Favourites", 15, 2, 8, "3.0"), ("history", "History", 1000, 100, 500, "0.3"),
    ]
    for slug, pascal, high, low, mid, factor in tools:
        specs.append((f"tools/{slug}.py", slug, pascal, pascal,
                      dict(high=high, low=low, mid=mid, factor=factor)))
    return specs


def _t3_task():
    files = {
        "teambox/__init__.py": (
            '"""Teambox workspace package."""\n'
            "from teambox.service import WorkspaceService\n\n"
            '__all__ = ["WorkspaceService"]\n'),
        "teambox/model.py": _T3_MODEL,
        "teambox/store.py": _T3_STORE,
        "teambox/service.py": _T3_SERVICE_OLD,
        "teambox/cli.py": _T3_CLI_OLD,
        "teambox/exporter.py": _T3_EXPORTER,
        "teambox/audit.py": _T3_AUDIT,
        "teambox/validation.py": _T3_VALIDATION,
        "teambox/config.py": _T3_CONFIG,
        "teambox/legacy.py": _T3_LEGACY,
        "teambox/tools/__init__.py": '"""Independent workspace tool modules."""\n',
        "tests/test_visible.py": _T3_VISIBLE,
        "data/sample-workspace.json": _T3_SAMPLE,
        "README.md": (
            "# teambox\n\n"
            "Shared workspace notes. CLI: `python -m teambox.cli --db DB "
            "create-project|list-projects|add-note|list-notes|show-note|"
            "edit-note|delete-note|search|export`. Data file shape is in "
            "`data/sample-workspace.json`.\n"),
        "docs/permissions-old.md": (
            "# Old notes (superseded)\n\n"
            "Before, every local user could edit every project: the tool was "
            "single-user and the file was trusted. That is no longer the "
            "behaviour once permissions land; trust the service code.\n"),
        "docs/runbook.md": (
            "# Runbook\n\n"
            "- Workspace file: one JSON object with projects and notes.\n"
            "- Export format is documented in `teambox/exporter.py`.\n"
            "- The deprecated adapter in `teambox/legacy.py` is not for new code.\n"),
        "CHANGELOG.md": (
            "# Changelog\n\n## 0.7.0\n- Search added.\n\n## 0.6.0\n- Export added.\n"),
        "examples/demo.py": (
            '"""Tiny demo: create a project with two notes and export it."""\n'
            "import sys\nfrom pathlib import Path\n\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parent.parent))\n"
            "from teambox.service import WorkspaceService\n\n\n"
            "def main(argv=None):\n"
            "    svc = WorkspaceService('demo-workspace.json')\n"
            "    svc.create_project('demo', 'Demo', owner='alice')\n"
            "    svc.create_note('demo', 'n1', 'Hello', 'demo body', author='alice')\n"
            "    sys.stdout.write(svc.export_project('demo'))\n"
            "    return 0\n\n\n"
            "if __name__ == '__main__':\n"
            "    sys.exit(main())\n"),
    }
    files.update(_fillers(_t3_specs(), "teambox"))
    turns = [
        "Add project permissions to teambox. Today anyone who can open the "
        "workspace file can do anything; projects have an `owner` field but no "
        "membership or roles. Implement owner/editor/viewer roles end to end: "
        "storage (`members` on each project), the service layer, the CLI, the "
        "audit log, export, search and the docs (README + `docs/permissions.md`). "
        "Requirements:\n\n"
        "1. Storage: each project gains `\"members\": {user: role}` with role in "
        "owner/editor/viewer. Files without `members` (see "
        "`data/sample-workspace.json`) still load: the project's `owner` field "
        "is its sole owner.\n"
        "2. Service: `WorkspaceService` methods gain an `actor=` keyword "
        "(`create_project(project_id, title, owner=..., actor=)`, "
        "`create_note(..., author=..., actor=)`, `get_note/list_notes/"
        "update_note/delete_note(..., actor=)`, `list_projects(actor=)`, "
        "`search(text, actor=)`, `export_project(project_id, actor=)`, "
        "`delete_project(project_id, actor=)`), plus `add_member(project_id, "
        "user, role, actor=)` and `remove_member(project_id, user, actor=)`. "
        "A created note's author is its `author` argument when supplied, "
        "otherwise the actor.\n"
        "3. Rules: viewers read only. Editors create notes and may update or "
        "delete only notes they authored. Only owners manage members and "
        "delete projects. Non-members get PermissionError on direct reads and "
        "cannot create/update/delete/export. Invalid roles raise ValueError.\n"
        "4. The last owner of a project cannot be removed or demoted to a "
        "non-owner role (ValueError). Removing a non-member raises KeyError.\n"
        "5. CLI: a global `--user USER` option before the subcommand "
        "(`--db DB --user alice add-note ...`); `add-member --project P "
        "--user U --role R` and `remove-member --project P --user U` manage "
        "membership (note: the member is also spelled `--user` there). "
        "Permission/validation errors print `error: ...` to stderr and the "
        "CLI returns exit code 2.\n"
        "6. Audit: append one JSON line per entry to `<db>.audit.jsonl` with "
        "keys seq (1-based), actor, action, project_id, note_id, result "
        "(\"allowed\"/\"denied\"). Every mutating attempt and every denied "
        "attempt (including denied reads/exports) is logged; allowed reads "
        "are not. Entries must never contain note titles or bodies.\n"
        "7. Search/list visibility: an explicit actor sees only projects they "
        "belong to in `list_projects` and `search` (others are excluded "
        "silently, not errors), while direct access to a non-member project "
        "raises PermissionError.\n"
        "8. Backward compatibility: omitting `actor`/`--user` keeps today's "
        "single-user behaviour exactly (all current calls and CLI commands "
        "without `--user` keep working, export format unchanged), and old "
        "data files keep loading.\n\n"
        "Two traps to avoid: checking permissions only in the CLI leaves "
        "direct service callers unchecked -- enforcement must be in the "
        "service; and writing the audit entry only after a successful check "
        "loses the denied attempts -- denied attempts must be audited even "
        "though they fail. What will be judged: the rules above through both "
        "the service API and the CLI, the audit log contents (including that "
        "it contains no note bodies), last-owner protection, old-file "
        "behaviour, export/search visibility, updated docs, and regressions "
        "in the legacy no-actor behaviour covered by the visible tests."
    ]
    return Task(
        id="lg-feature-permissions", kind="software", files=files, notes=[], turns=turns,
        check=_check(_T3_VISIBLE, _T3_EVAL),
        reference={"files": {
            "teambox/service.py": _T3_SERVICE_REF,
            "teambox/cli.py": _T3_CLI_REF,
            "README.md": _T3_README_REF,
            "docs/permissions.md": _T3_PERMS_DOC,
        }, "answers": ["Added service-layer roles, CLI --user, audit logging, and docs."]},
        wrong={"files": {
            "teambox/service.py": _T3_SERVICE_WRONG,
            "teambox/cli.py": _T3_CLI_REF,
        }, "answers": ["Added basic role checks and CLI flag, but left gaps in audit/search/export."]},
    )

# ==========================================================================
# Task 4: lg-architecture-cycle -- plugin app with import cycle and god module
# ==========================================================================

_T4_CORE_REF = '''"""Shared plugin contract: the context handed to every command handler.

This module imports nothing from the rest of the application, so plugins
and the app itself can both depend on it without creating a cycle.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Context:
    """Per-call context passed as the second handler argument."""

    app: object = None
    config: dict = field(default_factory=dict)
    plugin_name: str = ""


def make_context(app, config=None, plugin_name=""):
    return Context(app=app, config=dict(config or {}), plugin_name=plugin_name)


# A plugin is a module plugapp/plugins/<name>.py defining
# register(app): app.register_command("<command>", handler)
# where handler(args: list[str], ctx: Context) -> str.
'''

_T4_APP_OLD = '''"""Application object and plugin loading (god module).

Everything used to live here: the App class, config handling, text
helpers, the plugin registry and the imports of every plugin.  Plugins
import Context back from this module, and this module imports the
plugins at the bottom -- the cycle is only avoided because the imports
sit below the class definitions.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Context:
    """Per-call context passed to command handlers."""

    app: object = None
    config: dict = field(default_factory=dict)
    plugin_name: str = ""


def load_config(values=None):
    """Merge user config over the defaults."""
    cfg = {"now": "12:00", "greeting": "Hello"}
    cfg.update(dict(values or {}))
    return cfg


def slugify(text):
    return "-".join(str(text).lower().split())


def word_count(text):
    return len(str(text).split())


class App:
    """Holds commands contributed by plugins."""

    def __init__(self, config=None):
        self.config = load_config(config)
        self._commands = {}
        self._plugin_of = {}
        self.enabled_plugins = ()

    def register_command(self, name, handler):
        if name in self._commands:
            raise ValueError("command already registered: %s" % (name,))
        self._commands[name] = handler
        return handler

    def available_commands(self):
        return sorted(self._commands)

    def run_command(self, name, args=None):
        if name not in self._commands:
            raise KeyError("unknown command: %s" % (name,))
        ctx = Context(app=self, config=dict(self.config))
        return self._commands[name](list(args or []), ctx)


# Plugin imports live at the bottom so the classes above exist first.
from plugapp.plugins import calc  # noqa: E402
from plugapp.plugins import clock  # noqa: E402
from plugapp.plugins import echo  # noqa: E402
from plugapp.plugins import greet  # noqa: E402
from plugapp.plugins import notes  # noqa: E402
from plugapp.plugins import repeat  # noqa: E402
from plugapp.plugins import reverse  # noqa: E402
from plugapp.plugins import upper  # noqa: E402

_PLUGIN_MODULES = {
    "calc": calc, "clock": clock, "echo": echo, "greet": greet,
    "notes": notes, "repeat": repeat, "reverse": reverse, "upper": upper,
}


def create_app(enabled=None, config=None):
    """Create an App with plugins registered.

    enabled: plugin names (module stems) to load, or None for all.
    """
    app = App(config=config)
    names = list(enabled) if enabled is not None else sorted(_PLUGIN_MODULES)
    loaded = []
    for name in names:
        module = _PLUGIN_MODULES[name]
        module.register(app)
        loaded.append(name)
    app.enabled_plugins = tuple(loaded)
    return app
'''

_T4_APP_REF = '''"""Application object and lazy plugin discovery.

This module imports no plugin at module level.  `create_app` discovers
plugin modules in `plugapp/plugins/` (their file stems are the plugin
names) and imports -- via importlib -- only the enabled ones, so
starting with a subset never loads the rest.  Shared types live in
`plugapp.core`, which imports nothing from this package.
"""
from __future__ import annotations

import importlib
from pathlib import Path

from plugapp.config import load_config
from plugapp.core import Context, make_context

_PLUGINS_DIR = Path(__file__).resolve().parent / "plugins"


def discover_plugins():
    """Sorted plugin names available in the plugins directory."""
    names = []
    for path in sorted(_PLUGINS_DIR.glob("*.py")):
        if path.name != "__init__.py":
            names.append(path.stem)
    return names


class App:
    """Holds commands contributed by plugins."""

    def __init__(self, config=None):
        self.config = load_config(config)
        self._commands = {}
        self.enabled_plugins = ()

    def register_command(self, name, handler):
        if name in self._commands:
            raise ValueError("command already registered: %s" % (name,))
        self._commands[name] = handler
        return handler

    def available_commands(self):
        return sorted(self._commands)

    @property
    def commands(self):
        return dict(self._commands)

    def run_command(self, name, args=None):
        if name not in self._commands:
            raise KeyError("unknown command: %s" % (name,))
        ctx = make_context(self, self.config)
        return self._commands[name](list(args or []), ctx)


def create_app(enabled=None, config=None):
    """Create an App, importing only the enabled plugins.

    enabled: plugin names (module stems in plugapp/plugins/), or None
    to load every discovered plugin.  Unknown names raise ValueError.
    A plugin is defined by a single new file in plugapp/plugins/ with a
    `register(app)` function; no edit here is needed to add one.
    """
    available = discover_plugins()
    names = list(enabled) if enabled is not None else list(available)
    unknown = [n for n in names if n not in available]
    if unknown:
        raise ValueError(
            "unknown plugin(s): %s (available: %s)"
            % (", ".join(sorted(unknown)), ", ".join(available)))
    app = App(config=config)
    loaded = []
    for name in names:
        module = importlib.import_module("plugapp.plugins." + name)
        register = getattr(module, "register", None)
        if not callable(register):
            raise ValueError("plugin %r has no register(app) function" % (name,))
        register(app)
        loaded.append(name)
    app.enabled_plugins = tuple(loaded)
    return app


__all__ = ["App", "Context", "create_app", "discover_plugins"]
'''

_T4_APP_WRONG = '''"""Application object: cycle moved to core, but plugins still eager."""
from __future__ import annotations

from plugapp.config import load_config
from plugapp.core import Context, make_context
from plugapp.plugins import calc, clock, echo, greet, notes, repeat, reverse, upper  # noqa: F401

_PLUGIN_MODULES = {
    "calc": calc, "clock": clock, "echo": echo, "greet": greet,
    "notes": notes, "repeat": repeat, "reverse": reverse, "upper": upper,
}


class App:
    def __init__(self, config=None):
        self.config = load_config(config)
        self._commands = {}
        self.enabled_plugins = ()

    def register_command(self, name, handler):
        if name in self._commands:
            raise ValueError("command already registered: %s" % (name,))
        self._commands[name] = handler
        return handler

    def available_commands(self):
        return sorted(self._commands)

    def run_command(self, name, args=None):
        if name not in self._commands:
            raise KeyError("unknown command: %s" % (name,))
        ctx = make_context(self, self.config)
        return self._commands[name](list(args or []), ctx)


def create_app(enabled=None, config=None):
    app = App(config=config)
    names = list(enabled) if enabled is not None else sorted(_PLUGIN_MODULES)
    loaded = []
    for name in names:
        _PLUGIN_MODULES[name].register(app)
        loaded.append(name)
    app.enabled_plugins = tuple(loaded)
    return app
'''

_T4_CONFIG = '''"""Configuration defaults for the plugin app."""
from __future__ import annotations

DEFAULTS = {"now": "12:00", "greeting": "Hello"}


def load_config(values=None):
    """Merge user config over the defaults."""
    cfg = dict(DEFAULTS)
    cfg.update(dict(values or {}))
    return cfg


def get_config_value(config, key, default=None):
    return dict(config or {}).get(key, DEFAULTS.get(key, default))
'''

_T4_ERRORS = '''"""Error types for the plugin app."""
from __future__ import annotations


class PluginAppError(Exception):
    """Base error for the plugin application."""


class UnknownCommandError(PluginAppError, KeyError):
    """Raised when a command name is not registered."""


class PluginLoadError(PluginAppError):
    """Raised when a plugin module cannot be loaded or registered."""
'''

_T4_TEXTUTIL = '''"""Text helpers shared by plugins and the app."""
from __future__ import annotations


def slugify(text):
    return "-".join(str(text).lower().split())


def word_count(text):
    return len(str(text).split())


def normalise_space(text):
    return " ".join(str(text).split())


def truncate(text, limit=40):
    text = str(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"
'''

_T4_NUMBERS_REF = '''"""Numeric helpers shared by the calc and notes plugins."""
from __future__ import annotations


def add_numbers(values):
    total = 0
    for value in values:
        total += int(value)
    return total


def evaluate_simple(args):
    """Evaluate tokens like ['2', '+', '3'] or ['2+3'] over + - * (left to right)."""
    expr = "".join(str(a) for a in args).replace(" ", "")
    if not expr:
        raise ValueError("empty expression")
    tokens = []
    current = ""
    for ch in expr:
        if ch.isdigit() or (ch == "-" and not current and not tokens):
            current += ch
        elif ch in "+-*":
            if not current:
                raise ValueError("malformed expression: %r" % (expr,))
            tokens.append(current)
            tokens.append(ch)
            current = ""
        else:
            raise ValueError("unsupported character %r in %r" % (ch, expr))
    if not current:
        raise ValueError("malformed expression: %r" % (expr,))
    tokens.append(current)
    result = int(tokens[0])
    idx = 1
    while idx < len(tokens):
        op, operand = tokens[idx], int(tokens[idx + 1])
        if op == "+":
            result += operand
        elif op == "-":
            result -= operand
        elif op == "*":
            result *= operand
        idx += 2
    return result
'''


def _t4_plugin(stem, title, command, body, extra=""):
    return (
        '"""%s plugin (command: %s)."""\n' % (title, command)
        + "from __future__ import annotations\n\n"
        + "from plugapp.app import Context  # noqa: F401  (shared context type)\n\n"
        + body + "\n\n\ndef register(app):\n"
        + '    app.register_command("%s", handle)\n' % command
        + extra
    )


_T4_PLUGINS_OLD = {
    "greet": _t4_plugin("greet", "Greet", "greet", '''def handle(args, ctx):
    """Greet by name: `greet Ada` -> `Hello, Ada!` (default: world)."""
    name = " ".join(str(a) for a in args).strip() or "world"
    greeting = "Hello"
    if ctx is not None:
        greeting = str(getattr(ctx, "config", {}).get("greeting", greeting) or greeting)
    return "%s, %s!" % (greeting, name)'''),
    "calc": _t4_plugin("calc", "Calc", "calc", '''def add_numbers(values):
    """Sum integers; shared with the notes plugin."""
    total = 0
    for value in values:
        total += int(value)
    return total


def evaluate_simple(args):
    """Evaluate tokens like ['2', '+', '3'] or ['2+3'] over + - * (left to right)."""
    expr = "".join(str(a) for a in args).replace(" ", "")
    if not expr:
        raise ValueError("empty expression")
    tokens = []
    current = ""
    for ch in expr:
        if ch.isdigit() or (ch == "-" and not current and not tokens):
            current += ch
        elif ch in "+-*":
            if not current:
                raise ValueError("malformed expression: %r" % (expr,))
            tokens.append(current)
            tokens.append(ch)
            current = ""
        else:
            raise ValueError("unsupported character %r in %r" % (ch, expr))
    if not current:
        raise ValueError("malformed expression: %r" % (expr,))
    tokens.append(current)
    result = int(tokens[0])
    idx = 1
    while idx < len(tokens):
        op, operand = tokens[idx], int(tokens[idx + 1])
        if op == "+":
            result += operand
        elif op == "-":
            result -= operand
        elif op == "*":
            result *= operand
        idx += 2
    return result


def handle(args, ctx):
    """`calc 2 + 3` -> `5`."""
    return str(evaluate_simple(args))'''),
    "upper": _t4_plugin("upper", "Upper", "upper", '''def handle(args, ctx):
    """Upper-case the joined arguments: `upper hi there` -> `HI THERE`."""
    return " ".join(str(a) for a in args).upper()'''),
    "reverse": _t4_plugin("reverse", "Reverse", "reverse", '''def handle(args, ctx):
    """Reverse the joined arguments character by character."""
    return " ".join(str(a) for a in args)[::-1]'''),
    "echo": _t4_plugin("echo", "Echo", "echo", '''def handle(args, ctx):
    """Echo the arguments back joined by single spaces."""
    return " ".join(str(a) for a in args)'''),
    "repeat": _t4_plugin("repeat", "Repeat", "repeat", '''def handle(args, ctx):
    """`repeat 3 ha` -> `ha ha ha`."""
    if not args:
        raise ValueError("repeat needs a count and a word")
    try:
        count = int(args[0])
    except (TypeError, ValueError):
        raise ValueError("repeat count must be an integer: %r" % (args[0],)) from None
    if count < 0:
        raise ValueError("repeat count must not be negative")
    word = " ".join(str(a) for a in args[1:])
    return " ".join([word] * count).strip()'''),
    "clock": _t4_plugin("clock", "Clock", "clock", '''def handle(args, ctx):
    """Report the configured time: `clock` -> `time 12:00` by default."""
    now = "12:00"
    if ctx is not None:
        now = str(getattr(ctx, "config", {}).get("now", now) or now)
    return "time %s" % (now,)'''),
    "notes": _t4_plugin("notes", "Notes", "notes", '''from plugapp.plugins.calc import add_numbers


def handle(args, ctx):
    """Word/char counts: `notes hello world` -> `words=2 chars=11`."""
    text = " ".join(str(a) for a in args)
    words = len(text.split()) if text.strip() else 0
    chars = add_numbers([len(text)])
    return "words=%d chars=%d" % (words, chars)'''),
}


def _t4_plugin_ref(stem, old_src):
    if stem == "notes":
        src = old_src.replace(
            "from plugapp.app import Context  # noqa: F401  (shared context type)",
            "from plugapp.core import Context  # noqa: F401  (shared context type)",
        ).replace(
            "from plugapp.plugins.calc import add_numbers\n",
            "from plugapp.utils.numbers import add_numbers\n",
        )
        assert "plugapp.utils.numbers" in src and "plugapp.plugins.calc" not in src
        return src
    if stem == "calc":
        src = old_src.replace(
            "from plugapp.app import Context  # noqa: F401  (shared context type)",
            "from plugapp.core import Context  # noqa: F401  (shared context type)\n\n"
            "from plugapp.utils.numbers import add_numbers  # noqa: F401 (re-exported)\n"
            "from plugapp.utils.numbers import evaluate_simple\n",
        )
        # Drop the duplicated helpers now provided by utils.numbers.
        start = src.index("def add_numbers(values):")
        end = src.index("def handle(args, ctx):")
        src = src[:start] + src[end:]
        assert "def evaluate_simple" not in src.split("def handle")[0].split("import evaluate_simple")[1]
        return src
    src = old_src.replace(
        "from plugapp.app import Context  # noqa: F401  (shared context type)",
        "from plugapp.core import Context  # noqa: F401  (shared context type)",
    )
    assert "plugapp.core" in src
    return src


_T4_DECISION = '''# Architecture decision: plugin loading

## Context

`plugapp/app.py` used to be a god module: it defined `App` and `Context`,
loaded the config, and imported every plugin at the bottom of the file.
Plugins imported `Context` back from `plugapp.app`, and the notes plugin
imported a helper from the calc plugin. The result was an import cycle
held together by import placement, eager loading of every plugin at
startup, and a registry edit for every new plugin.

## Decision

- Shared types (`Context`, `make_context`) live in `plugapp.core`, which
  imports nothing from this package. Plugins and the app depend on core;
  core depends on nothing. The import graph is acyclic.
- `plugapp/config.py` owns configuration defaults; numeric helpers shared
  by plugins live in `plugapp/utils/`, never in another plugin.
- `create_app` discovers plugins by scanning `plugapp/plugins/*.py` and
  imports, with importlib, only the enabled modules (lazy loading).
  Registering, `run_command` and the `enabled=`/`config=` arguments are
  unchanged, so the public API did not move.

## Alternatives rejected

- **Rejected: keep the cycle, defer imports inside functions.** It keeps
  the god module, hides the dependencies, and still loads every plugin
  eagerly; the cycle is a symptom, not the disease.
- **Rejected: core module plus an explicit registry list in app.py.**
  This breaks the cycle but startup still imports all plugins (no lazy
  loading) and adding a plugin needs editing the registry -- more than
  the one new file we require.
- **Rejected: entry-points / packaging metadata for discovery.** Correct
  for installed distributions, but this app runs from a source tree; it
  would add packaging machinery for no benefit here.
- **Rejected: plugins import each other for shared helpers.** That couples
  plugin load order to other plugins; shared code belongs in `utils/`.

## Consequences

Adding a plugin is one new file in `plugapp/plugins/` defining
`register(app)`. Starting with `enabled=["greet"]` imports only the greet
plugin module, which tests verify in a fresh subprocess via `sys.modules`.
'''

_T4_VISIBLE = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from plugapp import create_app


def test_greet_default_and_named():
    app = create_app(enabled=["greet"])
    assert app.run_command("greet", []) == "Hello, world!"
    assert app.run_command("greet", ["Ada"]) == "Hello, Ada!"


def test_calc_arithmetic():
    app = create_app(enabled=["calc"])
    assert app.run_command("calc", ["2", "+", "3"]) == "5"
    assert app.run_command("calc", ["10-4"]) == "6"
    assert app.run_command("calc", ["3", "*", "4"]) == "12"


def test_upper_reverse_echo():
    app = create_app(enabled=["upper", "reverse", "echo", "repeat"])
    assert app.run_command("upper", ["hi", "there"]) == "HI THERE"
    assert app.run_command("reverse", ["abc"]) == "cba"
    assert app.run_command("echo", ["a", "b"]) == "a b"
    assert app.run_command("repeat", ["3", "ha"]) == "ha ha ha"


def test_clock_uses_config():
    app = create_app(enabled=["clock"], config={"now": "09:30"})
    assert app.run_command("clock", []) == "time 09:30"
    assert create_app(enabled=["clock"]).run_command("clock", []) == "time 12:00"


def test_notes_counts():
    app = create_app(enabled=["notes"])
    assert app.run_command("notes", ["hello", "world"]) == "words=2 chars=11"
    assert app.run_command("notes", []) == "words=0 chars=0"
'''

_T4_EVAL = '''import ast
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from plugapp import create_app

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "plugapp"
PLUGINS = PKG / "plugins"


def _run_fresh(script):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT),
                          env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _internal_modules():
    mods = {}
    for path in sorted(PKG.rglob("*.py")):
        parts = list(path.relative_to(ROOT).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        mods[".".join(parts)] = path
    return mods


def _imports_of(path, current_mod):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []
    pkg = current_mod.rsplit(".", 1)[0] if "." in current_mod else ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg.split(".")[:-node.level + 1] if node.level > 1 else pkg.split(".")
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            out.append(mod)
            for alias in node.names:
                out.append(mod + "." + alias.name if mod else alias.name)
    return out


def _internal_target(raw, known):
    hits = [m for m in known if raw == m or raw.startswith(m + ".")]
    return max(hits, key=len) if hits else None


# --- regressions: public API behaviour ---

def test_reg_greet_and_upper():
    app = create_app(enabled=["greet", "upper"])
    assert app.run_command("greet", ["Ada"]) == "Hello, Ada!"
    assert app.run_command("greet", []) == "Hello, world!"
    assert app.run_command("upper", ["hi"]) == "HI"


def test_reg_calc_arithmetic():
    app = create_app(enabled=["calc"])
    assert app.run_command("calc", ["2", "+", "3"]) == "5"
    assert app.run_command("calc", ["3*4"]) == "12"


def test_reg_all_plugins_available_by_default():
    app = create_app()
    for cmd in ("greet", "calc", "upper", "reverse", "echo", "repeat", "clock", "notes"):
        assert cmd in app.available_commands(), cmd


def test_reg_clock_and_notes_outputs():
    app = create_app(enabled=["clock", "notes"], config={"now": "09:30"})
    assert app.run_command("clock", []) == "time 09:30"
    assert app.run_command("notes", ["hello", "world"]) == "words=2 chars=11"


# --- architectural properties ---

def test_no_import_cycles():
    known = _internal_modules()
    graph = {mod: set() for mod in known}
    for mod, path in known.items():
        for raw in _imports_of(path, mod):
            target = _internal_target(raw, known)
            if target and target != mod:
                graph[mod].add(target)
    WHITE, GREY, BLACK = 0, 1, 2
    color = {m: WHITE for m in graph}
    cycle = []

    def visit(node, trail):
        color[node] = GREY
        for nxt in sorted(graph[node]):
            if color[nxt] == GREY:
                cycle.append(trail + [node, nxt])
                return True
            if color[nxt] == WHITE and visit(nxt, trail + [node]):
                return True
        color[node] = BLACK
        return False

    for mod in sorted(graph):
        if color[mod] == WHITE and visit(mod, []):
            break
    assert not cycle, "import cycle: %s" % " -> ".join(cycle[0])


def test_no_plugin_imports_another_plugin():
    known = _internal_modules()
    offenders = []
    for path in sorted(PLUGINS.glob("*.py")):
        if path.name == "__init__.py":
            continue
        mod = "plugapp.plugins." + path.stem
        for raw in _imports_of(path, mod):
            target = _internal_target(raw, known)
            if target and target.startswith("plugapp.plugins.") and target != mod:
                offenders.append("%s imports %s" % (mod, target))
    assert not offenders, "; ".join(offenders)


def test_app_module_does_not_statically_import_plugins():
    app_py = (PKG / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(app_py)
    bad = []
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        bad.extend(n for n in names if n.startswith("plugapp.plugins"))
    assert not bad, "app.py statically imports plugins: %s" % (bad,)


def test_importing_plugapp_loads_no_plugins():
    out = _run_fresh(
        "import sys, plugapp\\n"
        "loaded = sorted(m for m in sys.modules if m.startswith('plugapp.plugins.'))\\n"
        "print(','.join(loaded))\\n")
    assert out.strip() == "", "importing plugapp loaded: %s" % out


def test_startup_loads_only_enabled_plugins():
    out = _run_fresh(
        "import sys\\n"
        "from plugapp import create_app\\n"
        "app = create_app(enabled=['greet'])\\n"
        "print(app.run_command('greet', ['Ada']))\\n"
        "loaded = sorted(m for m in sys.modules if m.startswith('plugapp.plugins.'))\\n"
        "print(','.join(loaded))\\n")
    lines = out.strip().splitlines()
    assert lines[0] == "Hello, Ada!"
    assert lines[1] == "plugapp.plugins.greet", lines


def test_disabled_plugin_command_unavailable():
    app = create_app(enabled=["greet"])
    try:
        app.run_command("calc", ["1+1"])
    except KeyError:
        pass
    else:
        raise AssertionError("disabled calc command ran")
    assert "calc" not in app.available_commands()


def _drop_plugin(stem, command):
    path = PLUGINS / (stem + ".py")
    path.write_text(
        '"""Dropped-in test plugin."""\\n\\n\\n'
        "def register(app):\\n"
        "    app.register_command(%r, lambda args, ctx: 'zz:' + ','.join(args))\\n" % (command,),
        encoding="utf-8")
    return path


def test_dropped_in_plugin_discovered_when_enabled():
    path = _drop_plugin("zzprobe", "zzprobe")
    try:
        out = _run_fresh(
            "from plugapp import create_app\\n"
            "app = create_app(enabled=['zzprobe'])\\n"
            "print(app.run_command('zzprobe', ['a', 'b']))\\n")
        assert out.strip() == "zz:a,b"
    finally:
        path.unlink(missing_ok=True)


def test_dropped_in_plugin_discovered_by_default():
    path = _drop_plugin("zzprobeall", "zzprobeall")
    try:
        out = _run_fresh(
            "from plugapp import create_app\\n"
            "app = create_app()\\n"
            "print('zzprobeall' in app.available_commands())\\n"
            "print(app.run_command('zzprobeall', ['x']))\\n")
        assert out.strip().splitlines() == ["True", "zz:x"]
    finally:
        path.unlink(missing_ok=True)


def test_unknown_plugin_name_raises_value_error():
    try:
        create_app(enabled=["nosuchplugin"])
    except ValueError:
        return
    raise AssertionError("unknown plugin name did not raise ValueError")


def test_public_api_preserved():
    import inspect
    import plugapp
    assert callable(plugapp.create_app)
    params = inspect.signature(plugapp.create_app).parameters
    assert "enabled" in params and "config" in params
    app = create_app(enabled=["greet"])
    assert callable(app.register_command) and callable(app.run_command)
    assert callable(app.available_commands)


def test_each_plugin_works_on_its_own():
    app = create_app(enabled=["notes", "repeat", "reverse", "echo"])
    assert app.run_command("notes", ["one two three"]) == "words=3 chars=13"
    assert app.run_command("repeat", ["2", "go"]) == "go go"
    assert app.run_command("reverse", ["abc"]) == "cba"
    assert app.run_command("echo", []) == ""


def test_decision_doc_records_rejected_alternatives():
    doc = ROOT / "docs" / "decision.md"
    assert doc.is_file(), "docs/decision.md is missing"
    text = doc.read_text(encoding="utf-8")
    assert len(text) >= 250, "decision doc too short (%d chars)" % len(text)
    low = text.lower()
    assert "reject" in low
    topics = ["lazy", "discover", "importlib", "explicit", "registry", "cycle", "entry-point", "entry point"]
    hits = sum(1 for t in topics if t in low)
    assert hits >= 3, "decision doc discusses too few alternatives: %r" % (text[:200],)
'''


def _t4_specs():
    specs = []
    utils = [
        ("dates", "Dates", 366, 30, 180, "0.5"), ("sorting", "Sorting", 100, 10, 50, "1.0"),
        ("padding", "Padding", 40, 4, 20, "1.5"), ("casing", "Casing", 8, 2, 4, "2.0"),
        ("wrapping", "Wrapping", 80, 20, 40, "0.9"), ("tables", "Tables", 12, 3, 6, "1.25"),
        ("slugs", "Slugs", 50, 5, 25, "0.75"), ("hashing", "Hashing", 64, 16, 32, "0.1"),
        ("paths", "Paths", 255, 30, 120, "1.1"), ("numbering", "Numbering", 999, 100, 500, "0.3"),
        ("colour", "Colour", 360, 60, 180, "0.7"), ("aliases", "Aliases", 20, 2, 10, "1.75"),
        ("units", "Units", 1000, 100, 500, "0.25"), ("filters", "Filters", 90, 10, 45, "0.85"),
        ("grouping", "Grouping", 26, 4, 13, "1.4"), ("merging", "Merging", 15, 3, 8, "0.6"),
        ("sampling", "Sampling", 10000, 500, 2000, "0.15"), ("diffing", "Diffing", 300, 30, 150, "0.95"),
    ]
    for slug, pascal, high, low, mid, factor in utils:
        specs.append((f"utils/{slug}.py", slug, pascal, pascal,
                      dict(high=high, low=low, mid=mid, factor=factor)))
    return specs


def _t4_task():
    plugin_files_old = {f"plugapp/plugins/{stem}.py": src for stem, src in _T4_PLUGINS_OLD.items()}
    plugin_files_ref = {f"plugapp/plugins/{stem}.py": _t4_plugin_ref(stem, src)
                        for stem, src in _T4_PLUGINS_OLD.items()}
    plugin_files_wrong = dict(plugin_files_ref)
    plugin_files_wrong["plugapp/plugins/notes.py"] = _T4_PLUGINS_OLD["notes"].replace(
        "from plugapp.app import Context  # noqa: F401  (shared context type)",
        "from plugapp.core import Context  # noqa: F401  (shared context type)",
    )
    files = {
        "plugapp/__init__.py": (
            '"""Plugin application package (public API: create_app, App)."""\n'
            "from plugapp.app import App, create_app\n\n"
            '__all__ = ["App", "create_app"]\n'),
        "plugapp/app.py": _T4_APP_OLD,
        "plugapp/config.py": _T4_CONFIG,
        "plugapp/errors.py": _T4_ERRORS,
        "plugapp/textutil.py": _T4_TEXTUTIL,
        "plugapp/plugins/__init__.py": '"""Plugin modules: one file per plugin, each defining register()."""\n',
        "plugapp/utils/__init__.py": '"""Shared utility modules for plugins."""\n',
        "tests/test_visible.py": _T4_VISIBLE,
        "README.md": (
            "# plugapp\n\n"
            "A tiny plugin application. Public API: "
            "`create_app(enabled=None, config=None)` returns an `App` with "
            "`register_command(name, handler)`, `run_command(name, args)` and "
            "`available_commands()`. Plugins live in `plugapp/plugins/`; each "
            "module defines `register(app)` and handlers take `(args, ctx)`.\n"),
        "docs/architecture-old.md": (
            "# Old architecture notes (superseded)\n\n"
            "Plugins used to be imported at the bottom of `plugapp/app.py`, "
            "which also held the config and text helpers. That layout is "
            "known to be awkward; the current code is the source of truth.\n"),
        "docs/runbook.md": (
            "# Runbook\n\n"
            "- Commands: greet, calc, upper, reverse, echo, repeat, clock, notes.\n"
            "- `config={\"now\": \"09:30\"}` changes what the clock plugin reports.\n"
            "- Unknown command names raise KeyError; unknown plugin names in\n"
            "  `enabled=` raise ValueError.\n"),
        "CHANGELOG.md": (
            "# Changelog\n\n## 0.4.0\n- repeat and notes plugins added.\n\n"
            "## 0.3.0\n- clock plugin added.\n"),
        "examples/demo.py": (
            '"""Demo: build the default app and run a few commands."""\n'
            "import sys\nfrom pathlib import Path\n\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parent.parent))\n"
            "from plugapp import create_app\n\n\n"
            "def main(argv=None):\n"
            "    app = create_app(config={'now': '08:00'})\n"
            "    print(app.run_command('greet', ['world']))\n"
            "    print(app.run_command('calc', ['2', '+', '3']))\n"
            "    print(app.run_command('clock', []))\n"
            "    return 0\n\n\n"
            "if __name__ == '__main__':\n"
            "    sys.exit(main())\n"),
    }
    files.update(plugin_files_old)
    files.update(_fillers(_t4_specs(), "plugapp"))
    turns = [
        "`plugapp` has grown into a tangle: `plugapp/app.py` is a god module "
        "(App class, config, text helpers, and a bottom-of-file import of every "
        "plugin), plugins import `Context` back from `plugapp.app`, and the "
        "notes plugin imports a helper from the calc plugin. Restructure the "
        "code -- the design is yours -- so that all of these properties hold at "
        "once. The public API must not change: `from plugapp import App, "
        "create_app`, `create_app(enabled=None, config=None)`, "
        "`App.register_command(name, handler)`, `App.run_command(name, args)`, "
        "`App.available_commands()`, the same eight plugins/commands "
        "(greet, calc, upper, reverse, echo, repeat, clock, notes) with the "
        "same outputs, and handlers still taking `(args, ctx)`.\n\n"
        "Required properties:\n"
        "1. No import cycles anywhere in the `plugapp` package (the static "
        "import graph over all modules is acyclic).\n"
        "2. No plugin module imports another plugin module; shared helpers "
        "must live in a neutral module instead.\n"
        "3. Start-up loads only the used plugins: importing `plugapp` loads "
        "no plugin modules at all, and `create_app(enabled=[\"greet\"])` "
        "imports `plugapp.plugins.greet` but no other `plugapp.plugins.*` "
        "module (checked in a fresh subprocess via `sys.modules`).\n"
        "4. Adding a plugin needs exactly one new file: dropping a module "
        "`plugapp/plugins/<name>.py` defining `register(app)` (which calls "
        "`app.register_command(command, handler)`) makes `<name>` usable via "
        "`enabled=[\"<name>\"]` and in the default all-plugins app, with no "
        "edits to any existing file. Plugin discovery must therefore scan "
        "the plugins directory rather than list modules explicitly.\n"
        "5. `create_app(enabled=[\"nosuchplugin\"])` raises ValueError, and "
        "disabled plugins' commands stay unavailable, as today.\n\n"
        "Also write `docs/decision.md`: a short note recording the design you "
        "chose and the alternatives you rejected (and why) -- at least two "
        "alternatives, e.g. deferring imports to dodge the cycle, an explicit "
        "registry, or packaging entry-points. What will be judged: those "
        "properties (import graph via AST, plugin imports via AST, "
        "`sys.modules` in subprocesses, dropping in a new plugin file), the "
        "decision doc, and regressions: every existing command's output and "
        "the visible tests must keep passing."
    ]
    ref_files = {
        "plugapp/app.py": _T4_APP_REF,
        "plugapp/core.py": _T4_CORE_REF,
        "plugapp/utils/numbers.py": _T4_NUMBERS_REF,
        "docs/decision.md": _T4_DECISION,
    }
    ref_files.update(plugin_files_ref)
    wrong_files = {
        "plugapp/app.py": _T4_APP_WRONG,
        "plugapp/core.py": _T4_CORE_REF,
        "plugapp/utils/numbers.py": _T4_NUMBERS_REF,
    }
    wrong_files.update(plugin_files_wrong)
    return Task(
        id="lg-architecture-cycle", kind="software", files=files, notes=[], turns=turns,
        check=_check(_T4_VISIBLE, _T4_EVAL),
        reference={"files": ref_files,
                   "answers": ["Moved shared types to core, made plugin loading lazy and discoverable."]},
        wrong={"files": wrong_files,
               "answers": ["Broke the cycle with a core module but kept eager explicit plugin imports."]},
    )


TASKS = [_t1_task(), _t2_task(), _t3_task(), _t4_task()]
