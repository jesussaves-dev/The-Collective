"""Usage records, pricing, budgets, forecasts and effectiveness. See docs/DEVMODE.md."""

from decimal import Decimal, InvalidOperation
from fractions import Fraction

from devmode import DevError

_TOKEN_FIELDS = ("input", "cachedInput", "output")
_USAGE_FIELDS = frozenset(_TOKEN_FIELDS + ("usd", "basis", "source"))
_BASIS = ("actual", "estimated", "subscription", "unknown")
_SOURCES = ("ledger", "reported", "none")
_ATTEMPT_STATUSES = ("open", "submitted", "failed", "refused", "pass", "fail")
_TIERS = ("economy", "standard", "premium")
_REVIEWED_STATES = ("submitted", "verified", "approved", "accepted", "correcting", "blocked")


def _refuse(field, why):
    raise DevError("usage", f"usage.{field}: {why}")


def _token(value, field):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        _refuse(field, "token count must be an integer or null")
    if value < 0:
        _refuse(field, "token count must not be negative")
    return value


def _decimal(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        _refuse(field, "amount must be a number or null")
    try:
        amount = Decimal(str(value)) if not isinstance(value, Decimal) else value
    except InvalidOperation:
        _refuse(field, "amount must be a finite number")
    if not amount.is_finite():
        _refuse(field, "amount must be finite")
    if amount < 0:
        _refuse(field, "amount must not be negative")
    return amount


def _usd(value, field="usd"):
    if value is None:
        return None
    return float(_decimal(value, field))


def normalize(raw):
    """Validate a usage record; missing fields are unknown, never zero."""
    if raw is None:
        return {"input": None, "cachedInput": None, "output": None, "usd": None,
                "basis": "unknown", "source": "none"}
    if not isinstance(raw, dict):
        _refuse("record", "usage must be an object or null")
    for key in raw:
        if key not in _USAGE_FIELDS:
            _refuse(str(key), "unknown field")

    tokens = {field: _token(raw.get(field), field) for field in _TOKEN_FIELDS}
    if tokens["cachedInput"] is not None and tokens["input"] is not None \
            and tokens["cachedInput"] > tokens["input"]:
        _refuse("cachedInput", "cached input is part of input and must not exceed it")

    basis = raw.get("basis")
    if basis is None:
        basis = "actual" if raw.get("usd") is not None else "unknown"
    elif basis not in _BASIS:
        _refuse("basis", f"must be one of {_BASIS}")

    source = raw.get("source")
    if source is None:
        known = raw.get("usd") is not None or any(tokens[f] is not None for f in _TOKEN_FIELDS)
        source = "reported" if known else "none"
    elif source not in _SOURCES:
        _refuse("source", f"must be one of {_SOURCES}")

    return {**tokens, "usd": _usd(raw.get("usd")), "basis": basis, "source": source}


def _price_value(model_entry, field):
    price = (model_entry or {}).get("price") if isinstance(model_entry, dict) else None
    if price is None:
        return None
    if not isinstance(price, dict):
        _refuse("price", "model price must be an object or null")
    value = price.get(field)
    return None if value is None else _decimal(value, f"price.{field}")


def price(usage, model_entry):
    """Fill an estimated cost; a known cost (actual or subscription) is never replaced."""
    priced = normalize(usage)
    if priced["usd"] is not None:
        return priced
    if isinstance(model_entry, dict) and model_entry.get("billing") == "subscription":
        # Marginal cost of a subscription is known zero even when tokens are not reported.
        return {**priced, "usd": 0.0, "basis": "subscription"}
    if priced["input"] is None or priced["output"] is None:
        return {**priced, "basis": "unknown"}

    cached = priced["cachedInput"] or 0  # cached is a split of input; no split reported means none cached
    parts = (
        (priced["input"] - cached, _price_value(model_entry, "input")),
        (cached, _price_value(model_entry, "cachedInput")),
        (priced["output"], _price_value(model_entry, "output")),
    )
    if any(count and rate is None for count, rate in parts):
        return {**priced, "basis": "unknown"}  # an unknown price stays unknown, not zero
    cost = sum(Decimal(count) * rate for count, rate in parts if rate is not None) / Decimal(1_000_000)
    return {**priced, "usd": float(cost), "basis": "estimated"}


def _attempt(attempt):
    if not isinstance(attempt, dict):
        _refuse("attempts", "each attempt must be an object")
    status = attempt.get("status")
    if status is not None and status not in _ATTEMPT_STATUSES:
        _refuse("status", f"must be one of {_ATTEMPT_STATUSES}")
    reserved = attempt.get("reservedTokens")
    if reserved is not None:
        reserved = _token(reserved, "reservedTokens")
    tier = attempt.get("tier")
    if tier is not None and tier not in _TIERS:
        _refuse("tier", f"must be one of {_TIERS}")
    usage = normalize(attempt["usage"]) if attempt.get("usage") is not None else normalize(None)
    return {
        "role": attempt.get("role"), "model": attempt.get("model"), "tier": tier,
        "status": status, "reservedTokens": reserved, "usage": usage,
        "hasUsage": attempt.get("usage") is not None,
    }


def _attempts(attempts):
    if not isinstance(attempts, (list, tuple)):
        _refuse("attempts", "attempts must be a list")
    return [_attempt(attempt) for attempt in attempts]


def committed_tokens(usage):
    """Fresh tokens committed by a fully reported usage record.

    Cached input is context re-read on every request, already committed
    when first read, so it does not commit again. An unreported cached
    split counts as zero: caching is never assumed.
    """
    if usage.get("input") is None or usage.get("output") is None:
        return None
    return usage["input"] - (usage.get("cachedInput") or 0) + usage["output"]


def partial_tokens(usage):
    """Committed tokens from the reported parts of a usage record."""
    total = 0
    if usage.get("input") is not None:
        total += usage["input"] - (usage.get("cachedInput") or 0)
    if usage.get("output") is not None:
        total += usage["output"]
    return total


def _group_key(value):
    return value if isinstance(value, str) and value else "unknown"


def _empty_bucket():
    # Decimal keeps money sums exact; floats are only produced at the boundary.
    return {"tokens": 0, "cachedTokens": 0, "usd": Decimal(0), "attempts": 0,
            "unknownTokens": 0, "unknownUsd": 0}


def _bucket_out(bucket):
    return {"tokens": bucket["tokens"], "cachedTokens": bucket["cachedTokens"],
            "usd": float(bucket["usd"]), "attempts": bucket["attempts"],
            "unknownTokens": bucket["unknownTokens"], "unknownUsd": bucket["unknownUsd"]}


# What a drafting round that reported no usage is assumed to have used, so the
# run's remaining budget stays known; the same as an attempt's reservation.
_UNKNOWN_ROUND_TOKENS = 60_000


def _coordination_entries(coordination):
    """Coordination rounds count like settled attempts, but are not attempts."""
    if coordination is None:
        return []
    if not isinstance(coordination, (list, tuple)):
        _refuse("coordination", "coordination must be a list")
    out = []
    for entry in coordination:
        if not isinstance(entry, dict):
            _refuse("coordination", "each coordination entry must be an object")
        unknown = set(entry) - {"model", "usage"}
        if unknown:
            _refuse("coordination", f"unknown field(s) {sorted(unknown)}")
        model = entry.get("model")
        if not isinstance(model, str) or not model:
            _refuse("coordination.model", "must be a non-empty string")
        out.append({"role": "coordinator", "model": model, "tier": None,
                    "status": "submitted", "reservedTokens": _UNKNOWN_ROUND_TOKENS,
                    "usage": normalize(entry.get("usage")),
                    "hasUsage": entry.get("usage") is not None})
    return out


def totals(attempts, coordination=()):
    """Sum known values; unknown token/cost entries are counted, not added as zero."""
    total, by_model, by_role, by_tier = _empty_bucket(), {}, {}, {}
    parsed = [(attempt, True) for attempt in _attempts(attempts)]
    parsed += [(entry, False) for entry in _coordination_entries(coordination)]
    for attempt, is_attempt in parsed:
        groups = (
            (by_model, _group_key(attempt["model"])),
            (by_role, _group_key(attempt["role"])),
            (by_tier, _group_key(attempt["tier"])),
        )
        for bucket in (total,) + tuple(b.setdefault(k, _empty_bucket()) for b, k in groups):
            if is_attempt:
                bucket["attempts"] += 1
            bucket["tokens"] += partial_tokens(attempt["usage"])
            bucket["cachedTokens"] += attempt["usage"].get("cachedInput") or 0
            if committed_tokens(attempt["usage"]) is None:
                bucket["unknownTokens"] += 1
            if attempt["usage"]["usd"] is None:
                bucket["unknownUsd"] += 1
            else:
                bucket["usd"] += _decimal(attempt["usage"]["usd"], "usd")
    return {"tokens": total["tokens"], "cachedTokens": total["cachedTokens"],
            "usd": float(total["usd"]),
            "unknownTokens": total["unknownTokens"], "unknownUsd": total["unknownUsd"],
            "byModel": {k: _bucket_out(v) for k, v in by_model.items()},
            "byRole": {k: _bucket_out(v) for k, v in by_role.items()},
            "byTier": {k: _bucket_out(v) for k, v in by_tier.items()}}


def timing(created_at, attempts):
    """Seconds a run took: wall clock to the latest finish, and sums per role.

    A finished attempt is settled (``finishedAt`` set) with any outcome; an open
    attempt adds nothing. A clock that went backwards never yields a negative
    duration: each attempt's duration and the wall time are floored at 0. Values
    are unrounded; callers round only for display.
    """
    worker = {}
    latest = None
    for attempt in attempts or ():
        finished = attempt.get("finishedAt")
        if finished is None or attempt.get("status") == "open":
            continue
        if latest is None or finished > latest:
            latest = finished
        started = attempt.get("startedAt")
        duration = 0 if started is None else max(finished - started, 0)
        role = _group_key(attempt.get("role"))
        worker[role] = worker.get(role, 0) + duration
    wall = None if latest is None else max(latest - created_at, 0)
    return {"wallSeconds": wall,
            "workerSeconds": {role: worker[role] for role in sorted(worker)}}


def _budget(budget):
    if budget is None:
        budget = {}
    if not isinstance(budget, dict):
        _refuse("budget", "budget must be an object")
    for key in budget:
        if key not in ("maxTokens", "maxUsd", "maxAttempts"):
            _refuse(f"budget.{key}", "unknown field")
    max_tokens = budget.get("maxTokens")
    if max_tokens is not None:
        max_tokens = _token(max_tokens, "budget.maxTokens")
    max_usd = budget.get("maxUsd")
    max_usd = None if max_usd is None else _decimal(max_usd, "budget.maxUsd")
    max_attempts = budget.get("maxAttempts")
    if max_attempts is not None:
        max_attempts = _token(max_attempts, "budget.maxAttempts")
    return max_tokens, max_usd, max_attempts


def _effective_tokens(attempt):
    """Tokens already committed: open attempts hold their reservation."""
    known = committed_tokens(attempt["usage"])
    partial = partial_tokens(attempt["usage"])
    if attempt["status"] == "open" and attempt["reservedTokens"] is not None:
        return max(attempt["reservedTokens"], known if known is not None else partial), True
    if known is not None:
        return known, True
    if attempt["reservedTokens"] is not None:
        # A settled attempt with only one side reported commits at least its
        # reservation and at least what was actually reported.
        return max(attempt["reservedTokens"], partial), True
    return partial, False  # incomplete: counted, but cannot prove what remains


def remaining(budget, attempts, coordination=()):
    max_tokens, max_usd, max_attempts = _budget(budget)
    attempt_count = len(_attempts(attempts))
    parsed = _attempts(attempts) + _coordination_entries(coordination)
    spent_tokens, spent_usd, tokens_unknown, usd_unknown = 0, Decimal(0), False, False
    for attempt in parsed:
        effective, proven = _effective_tokens(attempt)
        spent_tokens += effective
        tokens_unknown = tokens_unknown or not proven
        if attempt["usage"]["usd"] is None:
            usd_unknown = True
        else:
            spent_usd += _decimal(attempt["usage"]["usd"], "usd")

    exhausted = []
    if max_tokens is not None and spent_tokens >= max_tokens:
        exhausted.append("tokens")
    if max_usd is not None and spent_usd >= max_usd:
        exhausted.append("usd")
    if max_attempts is not None and attempt_count >= max_attempts:
        exhausted.append("attempts")

    return {
        "tokens": None if max_tokens is None or tokens_unknown else max_tokens - spent_tokens,
        # Unknown costs cannot prove a USD remainder, so it stays None rather than a partial sum.
        "usd": None if max_usd is None or usd_unknown else float(max_usd - spent_usd),
        "attempts": None if max_attempts is None else max_attempts - attempt_count,
        "exhausted": exhausted,
    }


def _step_roles(remaining_steps):
    if isinstance(remaining_steps, bool) or remaining_steps is None:
        _refuse("remaining_steps", "must be a count or a list of steps")
    if isinstance(remaining_steps, int):
        if remaining_steps < 0:
            _refuse("remaining_steps", "must not be negative")
        return None, remaining_steps
    if isinstance(remaining_steps, (list, tuple)):
        roles = []
        for step in remaining_steps:
            if isinstance(step, str) and step:
                roles.append(step)
            elif isinstance(step, dict) and isinstance(step.get("role"), str) and step["role"]:
                roles.append(step["role"])
            else:
                _refuse("remaining_steps", "each step must name a role")
        return roles, len(roles)
    _refuse("remaining_steps", "must be a count or a list of steps")


def forecast(attempts, remaining_steps):
    """Average committed usage per sample, projected; fewer than 3 samples proves nothing."""
    roles, steps = _step_roles(remaining_steps)
    parsed = _attempts(attempts)

    def samples_for(role):
        return [a for a in parsed if (role is None or a["role"] == role)
                and committed_tokens(a["usage"]) is not None]

    if roles is None:
        groups = [(None, steps, samples_for(None))]
    else:
        groups = [(role, roles.count(role), samples_for(role)) for role in dict.fromkeys(roles)]
    if any(len(samples) < 3 for _, _, samples in groups):
        return None

    total_tokens, total_usd, samples_used, usd_unknown = Fraction(0), Fraction(0), 0, False
    bases = set()
    for _, count, samples in groups:
        samples_used += len(samples)
        bases.update(a["usage"]["basis"] for a in samples)
        total_tokens += Fraction(sum(committed_tokens(a["usage"]) for a in samples), len(samples)) * count
        if any(a["usage"]["usd"] is None for a in samples):
            usd_unknown = True
        else:
            total_usd += sum(Fraction(_decimal(a["usage"]["usd"], "usd")) for a in samples) \
                / len(samples) * count

    if bases == {"subscription"}:
        basis = "subscription"
    elif bases == {"actual"}:
        basis = "actual"
    else:
        basis = "estimated"  # a projection over mixed or estimated samples stays an estimate
    return {
        "tokens": _round_fraction(total_tokens),
        "usd": None if usd_unknown else float(total_usd),
        "basis": basis,
        "samples": samples_used,
    }


def _round_fraction(value):
    quotient, remainder = divmod(value.numerator, value.denominator)
    if 2 * remainder > value.denominator or (2 * remainder == value.denominator and quotient % 2):
        quotient += 1
    return quotient


def _task(task):
    if not isinstance(task, dict):
        _refuse("tasks", "each task must be an object")
    corrections = task.get("corrections", 0)
    if isinstance(corrections, bool) or not isinstance(corrections, int) or corrections < 0:
        _refuse("corrections", "corrections must be a non-negative integer")
    passed = task.get("firstReviewPassed", False)
    if not isinstance(passed, bool):
        _refuse("firstReviewPassed", "must be a boolean")
    return {"id": task.get("id"), "state": task.get("state"),
            "corrections": corrections, "firstReviewPassed": passed}


def _summaries(run_summaries):
    if not isinstance(run_summaries, (list, tuple)):
        _refuse("run_summaries", "run summaries must be a list")
    runs = []
    for run in run_summaries:
        if not isinstance(run, dict):
            _refuse("run_summaries", "each run summary must be an object")
        tasks = run.get("tasks") or []
        if not isinstance(tasks, (list, tuple)):
            _refuse("tasks", "tasks must be a list")
        coordination = run.get("coordination")
        if coordination is None:
            coordination = []
        else:
            _coordination_entries(coordination)  # validate now; totals re-checks on aggregation
        runs.append({"run": run.get("run"), "tasks": [_task(t) for t in tasks],
                     "attempts": _attempts(run.get("attempts") or []),
                     "coordination": coordination})
    return runs


def _metrics(runs):
    tasks = [task for run in runs for task in run["tasks"]]
    attempts = [attempt for run in runs for attempt in run["attempts"]]
    aggregate = totals([{"role": a["role"], "model": a["model"], "tier": a["tier"],
                         "status": a["status"], "reservedTokens": a["reservedTokens"],
                         "usage": a["usage"]} for a in attempts],
                       coordination=[entry for run in runs
                                     for entry in run.get("coordination") or []])
    premium = sum(partial_tokens(a["usage"]) for a in attempts if a["tier"] == "premium")
    accepted = sum(1 for t in tasks if t["state"] in ("approved", "accepted"))
    reviewed = sum(1 for t in tasks if t["state"] in _REVIEWED_STATES or t["firstReviewPassed"])
    first_passed = sum(1 for t in tasks if t["firstReviewPassed"])
    architect = [a for a in attempts if a["role"] == "architect"]

    notes = []
    if not architect:
        notes.append("architect usage absent; premium share excludes any architect usage")
    elif any(committed_tokens(a["usage"]) is None for a in architect):
        unknown = sum(1 for a in architect if committed_tokens(a["usage"]) is None)
        notes.append(f"architect usage unknown for {unknown} attempt(s); premium share is incomplete")
    if aggregate["unknownTokens"]:
        notes.append(f"tokens unknown for {aggregate['unknownTokens']} attempt(s); totals are partial")

    return {
        "runs": len(runs),
        "tasks": len(tasks),
        "taskIds": sorted(t["id"] for t in tasks if isinstance(t["id"], str)),
        "acceptedTasks": accepted,
        "firstReviewPassed": first_passed,
        "reviewedTasks": reviewed,
        "acceptedAtFirstReviewRate": first_passed / reviewed if reviewed else None,
        "corrections": sum(t["corrections"] for t in tasks),
        "tokens": aggregate["tokens"],
        "cachedTokens": aggregate["cachedTokens"],
        "usd": aggregate["usd"],
        "unknownTokens": aggregate["unknownTokens"],
        "unknownUsd": aggregate["unknownUsd"],
        "premiumTokens": premium,
        "premiumShare": premium / aggregate["tokens"] if aggregate["tokens"] else None,
        "tokensPerAcceptedTask": aggregate["tokens"] / accepted if accepted else None,
        "notes": notes,
    }


def _baseline_metrics(baseline):
    if isinstance(baseline, (list, tuple)):
        return _metrics(_summaries(baseline)), True
    if isinstance(baseline, dict) and ("tasks" in baseline and "attempts" in baseline or "run" in baseline):
        return _metrics(_summaries([baseline])), True
    if isinstance(baseline, dict):
        return baseline, False
    _refuse("baseline", "baseline must be run summaries or an effectiveness result")


def _baseline_amount(metrics, field):
    value = metrics.get(field)
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    amount = _decimal(value, field)
    return amount


def effectiveness(run_summaries, baseline=None):
    """Compare runs on premium share and first-review yield; savings need same-work baseline."""
    current = _metrics(_summaries(run_summaries))
    savings = None
    if baseline is None:
        current["notes"].append("no baseline supplied; no savings claimed")
    else:
        base, from_summaries = _baseline_metrics(baseline)
        same_work = True
        if from_summaries:
            same_work = base.get("taskIds") == current["taskIds"] and bool(current["taskIds"])
        elif isinstance(base.get("taskIds"), list) and base["taskIds"]:
            same_work = base["taskIds"] == current["taskIds"]
        base_usd, base_per_task = _baseline_amount(base, "usd"), _baseline_amount(base, "tokensPerAcceptedTask")
        cur_usd = _decimal(current["usd"], "usd")
        cur_per_task = None if current["tokensPerAcceptedTask"] is None \
            else _decimal(current["tokensPerAcceptedTask"], "tokensPerAcceptedTask")
        if not same_work:
            current["notes"].append("baseline is not the same work; no savings claimed")
        elif base_usd is None or cur_per_task is None or base_per_task is None:
            current["notes"].append("baseline lacks comparable cost per accepted task; no savings claimed")
        elif current["unknownUsd"] or base.get("unknownUsd"):
            current["notes"].append("costs are incomplete; no savings claimed")
        else:
            saved = base_usd - cur_usd
            per_task_saved = base_per_task - cur_per_task
            savings = {
                "baselineUsd": float(base_usd),
                "usd": float(cur_usd),
                "savedUsd": float(saved),
                "savingsFraction": float(saved / base_usd) if base_usd else None,
                "baselineTokensPerAcceptedTask": float(base_per_task),
                "tokensPerAcceptedTask": float(cur_per_task),
                "savedTokensPerAcceptedTask": float(per_task_saved),
            }
    return {**current, "savings": savings}
