"""Command line for development mode: ``brain dev``. See docs/DEVMODE.md."""

import argparse
import json
import re
import shlex
import sys
import tempfile
from pathlib import Path

from . import DevError
from . import contract as C
from . import models as M
from . import usage as U
from . import workflow as WF
from . import workspace as WS
from .run import RunStore, decision_digest, grant_tokens_left, next_steps as run_next_steps

__all__ = ["main", "call"]

DEFAULT_RESERVE_TOKENS = 60_000
_TIERS = ("economy", "standard", "premium")
_TIER_RANK = {tier: rank for rank, tier in enumerate(_TIERS)}
_BIDI = frozenset([0x061C, 0x200E, 0x200F] + list(range(0x202A, 0x2030))
                  + list(range(0x2066, 0x206A)))
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


class _CliError(DevError):
    def __init__(self, code, message, **extra):
        super().__init__(code, message)
        self.extra = extra


class _UsageError(Exception):
    pass


def _fail(code, message, **extra):
    raise _CliError(code, message, **extra)


def _clean(value, *, multiline=False):
    if not isinstance(value, str):
        value = str(value)
    out = []
    for ch in value:
        code = ord(ch)
        if multiline and ch in "\n\t":
            out.append(ch)
        elif code < 32 or 127 <= code < 160 or code in _BIDI:
            out.append("\ufffd" if multiline else " ")
        else:
            out.append(ch)
    return "".join(out)


def _clean_deep(value):
    if isinstance(value, str):
        return _clean(value, multiline=True)
    if isinstance(value, dict):
        return {_clean(k, multiline=True) if isinstance(k, str) else k: _clean_deep(v)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean_deep(v) for v in value]
    return value


def _store(host):
    store_dir = getattr(host, "store_dir", None)
    if store_dir is None or str(store_dir) == "":
        _fail("host", "host.store_dir is required")
    return RunStore(Path(store_dir) / "dev")


def _registry_path(host):
    path = getattr(host, "registry_path", None)
    return Path(path) if path is not None else None


def _missing_registry_message(path):
    return (f"no model registry at {path}; create it as JSON with version 1, a policy "
            f"(disabledFamilies and roles) and models (id, family, tier, capabilities, "
            f"contextTokens, price, billing, trainsOnData)")


def _read_text(path, code="input"):
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        _fail(code, f"no such file: {path}")
    except (OSError, UnicodeDecodeError) as exc:
        _fail(code, f"cannot read {path}: {exc}")


def _parse_json(text, code, label):
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        _fail(code, f"invalid JSON in {label}: {exc}")


def _read_json(path, code="input"):
    return _parse_json(_read_text(path, code), code, str(path))


def _load_registry(host, *, required=True):
    path = _registry_path(host)
    if path is None or not path.exists():
        if required:
            _fail("registry", _missing_registry_message(path if path is not None else "<registry_path>"))
        return None
    return M.load_registry(_read_json(path, "registry"))


def _registry_entry(registry, model_id):
    if not registry or model_id is None:
        return None
    for entry in registry.get("models") or ():
        if entry.get("id") == model_id:
            return entry
    return None


def _require_writable(host):
    if getattr(host, "is_drone", False):
        _fail("drone", "writing commands are refused inside a drone")


def _preflight(host, argvs):
    host.preflight([list(argv) for argv in argvs])


def _emit(args, payload, human, *, ok=True):
    body = {"ok": ok, **payload}
    if getattr(args, "json", False):
        print(json.dumps(_clean_deep(body), ensure_ascii=False))
    else:
        text = human if isinstance(human, str) else "\n".join(human)
        if text:
            print(_clean(text, multiline=True), end="" if text.endswith("\n") else "\n")
    return 0 if ok else 1


def _ctask(state, task_id):
    for task in state["contract"]["tasks"]:
        if task["id"] == task_id:
            return task
    _fail("run", f"unknown task {task_id!r}")


def _task_state(state, task_id):
    _ctask(state, task_id)
    task = state["tasks"].get(task_id)
    if task is None:
        _fail("corrupt", f"task {task_id!r} not in state")
    return task


def _attempt_of(state, attempt_id):
    for attempt in state["attempts"]:
        if attempt["id"] == attempt_id:
            return attempt
    _fail("run", f"unknown attempt {attempt_id!r}")


def _task_attempts(state, task_id):
    return [a for a in state["attempts"] if a["task"] == task_id]


def _open_attempt(state, task_id):
    for attempt in _task_attempts(state, task_id):
        if attempt["status"] == "open":
            return attempt
    return None


def _ancestors(state, task_id):
    seen, stack = [], list(reversed(_ctask(state, task_id).get("dependsOn") or ()))
    ordered = []
    while stack:
        dep = stack.pop()
        if dep in seen:
            continue
        seen.append(dep)
        ordered.append(dep)
        stack.extend(reversed(_ctask(state, dep).get("dependsOn") or ()))
    return set(ordered)


def _topo(state, task_ids):
    wanted = set(task_ids)
    order = {t["id"]: i for i, t in enumerate(state["contract"]["tasks"])}
    remaining = set(wanted)
    out = []
    while remaining:
        ready = [tid for tid in remaining
                 if all(dep not in remaining for dep in _ctask(state, tid).get("dependsOn") or ())]
        if not ready:
            _fail("corrupt", "task dependencies are cyclic")
        # Dependencies outside the wanted set do not block ordering here.
        pick = min(ready, key=lambda tid: order.get(tid, 9999))
        out.append(pick)
        remaining.discard(pick)
    return out


def _patch_bytes(store, run_id, digest):
    if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
        _fail("corrupt", "patch digest is malformed")
    path = Path(store.directory) / run_id / "patches" / f"{digest}.patch"
    try:
        data = path.read_bytes()
    except OSError as exc:
        _fail("corrupt", f"patch {digest} is missing: {exc}")
    if WS.digest(data) != digest:
        _fail("corrupt", f"patch {digest} does not match its digest")
    return data


def _approved_patch(store, state, task_id):
    task = _task_state(state, task_id)
    if task["status"] != "approved":
        _fail("state", f"task {task_id} is {task['status']}, not approved")
    if task.get("patchDigest"):
        return task["patchDigest"], _patch_bytes(store, state["id"], task["patchDigest"])
    return None, None


def _dep_patches(store, state, task_id):
    digests, blobs = [], []
    for dep in _topo(state, _ancestors(state, task_id)):
        digest, data = _approved_patch(store, state, dep)
        if data is not None:
            digests.append(digest)
            blobs.append(data)
    return digests, blobs


def _all_patches(store, state):
    digests, blobs = [], []
    for task_id in _topo(state, [t["id"] for t in state["contract"]["tasks"]]):
        digest, data = _approved_patch(store, state, task_id)
        if data is not None:
            digests.append(digest)
            blobs.append(data)
    return digests, blobs


def _healthy_runs(store):
    out = []
    for entry in store.list():
        if isinstance(entry, dict) and entry.get("status") != "corrupt" and "attempts" in entry:
            out.append(entry)
    return out


def _outcomes(store, role):
    outcomes = {}
    for state in _healthy_runs(store):
        accepted = set()
        for task in state["tasks"].values():
            review = task.get("review") or {}
            if review.get("verdict") == "pass" and review.get("digest"):
                accepted.add((task["id"], review["digest"]))
        for attempt in state["attempts"]:
            if attempt.get("role") != role:
                continue
            bucket = outcomes.setdefault(attempt.get("model"),
                                          {"attempts": 0, "accepted": 0})
            bucket["attempts"] += 1
            if role == "reviewer":
                # A usable verdict counts, pass or fail. Only `review` settles a
                # reviewer as submitted (pass) or failed/quality (fail).
                if (attempt.get("status") == "submitted"
                        or (attempt.get("status") == "failed" and attempt.get("failure") == "quality")):
                    bucket["accepted"] += 1
            elif attempt.get("patchDigest") and (attempt["task"], attempt["patchDigest"]) in accepted:
                bucket["accepted"] += 1
    return {k: v for k, v in outcomes.items() if isinstance(k, str) and k}


def _needed_tokens(store, role, reserve):
    if reserve is not None:
        return reserve
    attempts = [a for state in _healthy_runs(store) for a in state["attempts"]]
    try:
        forecast = U.forecast(attempts, [role])
    except DevError:
        forecast = None
    if forecast and isinstance(forecast.get("tokens"), int) and forecast["tokens"] > 0:
        return forecast["tokens"]
    return DEFAULT_RESERVE_TOKENS


def _remaining_usd(state):
    # As run._check_run_budget: committed cost is known usd, else the estimate.
    cap = (state.get("contract") or {}).get("budget", {}).get("maxUsd")
    if cap is None:
        return None
    total = 0.0
    for attempt in state.get("attempts") or ():
        usd = (attempt.get("usage") or {}).get("usd")
        committed = usd if usd is not None else attempt.get("estimateUsd")
        if committed is None:
            return None
        total += float(committed)
    for entry in state.get("coordination") or ():
        usd = (entry.get("usage") or {}).get("usd")
        if usd is None:
            return None
        total += float(usd)
    return max(float(cap) - total, 0.0)


def _grant_without_identity(state):
    grant = state.get("grant")
    if not grant:
        return None
    return {"families": list(grant.get("families") or []),
            "maxTokens": grant.get("maxTokens"), "maxUsd": grant.get("maxUsd")}


def _reached_tier(state, task_id, role):
    best = None
    for attempt in _task_attempts(state, task_id):
        if role == "corrector":
            if attempt["role"] not in ("implementer", "corrector"):
                continue
        elif attempt["role"] != role:
            continue
        tier = attempt.get("tier")
        if tier in _TIER_RANK and (best is None or _TIER_RANK[tier] > _TIER_RANK[best]):
            best = tier
    return best


def _parse_usage(value, registry, model_id):
    if value is None:
        return None
    if value.startswith("@"):
        if len(value) == 1:
            _fail("usage", "no file named after @ in --usage")
        raw = _read_json(value[1:], "usage")
    else:
        raw = _parse_json(value, "usage", "--usage")
    normalized = U.normalize(raw)
    if normalized["usd"] is None:
        # price() gives a subscription model 0.0/subscription even with no
        # reported tokens; a metered model with missing tokens stays unknown.
        normalized = U.price(normalized, _registry_entry(registry, model_id))
    return normalized


def _coerce_param(template, key, value):
    spec = (template.get("params") or {}).get(key) or {}
    ptype = spec.get("type", "string")
    if ptype == "integer":
        try:
            return int(value)
        except (TypeError, ValueError):
            _fail("workflow", f"params.{key}: must be an integer")
    if ptype == "paths":
        if value.lstrip().startswith("["):
            parsed = _parse_json(value, "workflow", f"params.{key}")
            if not isinstance(parsed, list):
                _fail("workflow", f"params.{key}: must be a list of paths")
            return parsed
        return [part.strip() for part in value.split(",") if part.strip()]
    if ptype == "argv":
        if value.lstrip().startswith("["):
            parsed = _parse_json(value, "workflow", f"params.{key}")
            if not isinstance(parsed, list):
                _fail("workflow", f"params.{key}: must be a list of strings")
            return parsed
        return shlex.split(value)
    return value


def _contract_from_args(args):
    contract = _read_contract(args)
    C.check_briefs(contract)
    return contract


def _read_contract(args):
    has_file = bool(getattr(args, "file", None))
    has_workflow = bool(getattr(args, "workflow", None))
    if has_file == has_workflow:
        raise _UsageError("plan/create needs a FILE or --workflow NAME")
    if has_workflow:
        if args.workflow not in WF.builtin_names():
            _fail("workflow", f"unknown workflow {args.workflow!r}")
        template = WF.load_builtin(args.workflow)
        params = {}
        for item in args.param or ():
            if "=" not in item:
                _fail("workflow", f"param {item!r} must be K=V")
            key, value = item.split("=", 1)
            coerced = _coerce_param(template, key, value)
            spec = ((template.get("params") or {}).get(key) or {}).get("type", "string")
            if key in params and spec in ("paths", "argv"):
                params[key].extend(coerced if isinstance(coerced, list) else [coerced])
            elif key in params:
                _fail("workflow", f"params.{key}: duplicate parameter")
            else:
                params[key] = coerced
        return WF.compile_workflow(template, params)
    return C.validate(_read_json(args.file, "contract"))


def _plan_reviewer(registry, contract, task_class, implementer, grant=None):
    independence = (contract.get("review") or {}).get("independence", "family")
    return M.select(registry, "reviewer", task_class, needed_tokens=DEFAULT_RESERVE_TOKENS,
                    max_usd=contract["budget"].get("maxUsd"), grant=grant,
                    exclude_models=(implementer["id"],),
                    exclude_families=(implementer["family"],) if independence == "family" else ())


def _gated_models(registry):
    disabled = registry["policy"]["disabledFamilies"]
    return {m["id"] for m in registry["models"] if m["tier"] == "premium" or m["family"] in disabled}


def _grant_outlook(registry, worker, reviewer, left, *, done=False):
    """(who works and who reviews, warning or None, tokens reserved under the grant)."""
    if worker is None:
        return "no model could do the work", "this grant pays for no configured model that fits", 0
    picks = f"work={worker['id']} review={reviewer['id'] if reviewer else 'none'}"
    gated = _gated_models(registry)
    need = DEFAULT_RESERVE_TOKENS * ((not done and worker["id"] in gated)
                                     + (reviewer is not None and reviewer["id"] in gated))
    warning = None
    if reviewer is None:
        warning = "a premium grant would pay for work that no configured model could review independently"
    elif need and need > left:
        warning = f"work and review under the grant reserve {need} tokens, more than the {max(0, left)} available"
    return picks, warning, need


def _grant_lines(store, registry, state, grant):
    """What the typed grant would buy each open task, shown before the person confirms it."""
    lines, left = [], grant_tokens_left({**state, "grant": grant})
    for task in state["contract"]["tasks"]:
        status = _task_state(state, task["id"])["status"]
        if status == "approved":
            continue
        attempts = _task_attempts(state, task["id"])
        if attempts and attempts[-1]["role"] == "reviewer" and attempts[-1]["status"] == "open":
            lines.append(f"{task['id']}: review={attempts[-1]['model']} is running")  # already charged in ``left``
            continue
        work = [a for a in attempts if a["role"] in ("implementer", "corrector")]
        done = bool(work) and (status in ("submitted", "verified") or work[-1]["status"] == "open")

        def pick(role, at):
            return _choose(store, registry, at, task, role, DEFAULT_RESERVE_TOKENS, grant)
        if done:
            worker, reviewer = {"id": work[-1]["model"]}, pick("reviewer", state)["model"]
        else:
            role = "corrector" if status in ("correcting", "blocked") else "implementer"
            at = state
            if status == "blocked":  # only `resume` lets it go on, and that counts as another correction
                blocked = state["tasks"][task["id"]]
                at = {**state, "tasks": {**state["tasks"],
                                         task["id"]: {**blocked, "corrections": blocked["corrections"] + 1}}}
            choice = pick(role, at)
            worker = choice["model"]
            reviewer = worker and pick("reviewer", {**at, "attempts": state["attempts"] + [
                {"task": task["id"], "role": role, "model": worker["id"], "family": worker["family"],
                 "estimateUsd": choice["estimateUsd"]}]})["model"]  # as if the work were handed in
        picks, warning, need = _grant_outlook(registry, worker, reviewer, left, done=done)
        left -= need
        lines.append(f"{task['id']}: {picks}" + (f"\n{task['id']}: WARNING: {warning}" if warning else ""))
    return lines


def _plan_lines(host, contract):
    path = _registry_path(host)
    registry_missing = path is None or not path.exists()
    registry = None if registry_missing else _load_registry(host)
    rows = []
    for task in contract["tasks"]:
        info = C.classify(task)
        row = {"id": task["id"], "kind": task["kind"], "class": info["class"],
               "reasons": info["reasons"], "model": None, "tier": None,
               "refusal": None, "estimateUsd": None, "reviewer": None,
               "reviewerRefusal": None}
        if registry_missing:
            row["refusal"] = "no-model"
            row["note"] = _missing_registry_message(path if path is not None else "<registry_path>")
        else:
            decision = M.select(
                registry, "implementer", info["class"],
                needed_tokens=DEFAULT_RESERVE_TOKENS,
                max_usd=contract["budget"].get("maxUsd"))
            row["model"] = decision["model"]["id"] if decision["model"] else None
            row["tier"] = decision["model"]["tier"] if decision["model"] else None
            row["refusal"] = decision["refusal"]
            row["estimateUsd"] = decision["estimateUsd"]
            row["considered"] = decision["considered"]
            if decision["refusal"] == "needs-premium-approval":
                # What a grant for every family that needs one would buy; the grant itself stays the human's.
                gated = _gated_models(registry)
                left = contract["budget"]["maxTokens"] or sys.maxsize
                grant = {"families": sorted({m["family"] for m in registry["models"] if m["id"] in gated}),
                         "maxTokens": left, "maxUsd": None}
                worker = M.select(registry, "implementer", info["class"], grant=grant,
                                  needed_tokens=DEFAULT_RESERVE_TOKENS,
                                  max_usd=contract["budget"].get("maxUsd"))["model"]
                reviewer = worker and _plan_reviewer(registry, contract, info["class"], worker, grant)["model"]
                row["note"] = _grant_outlook(registry, worker, reviewer, left)[1]
            if decision["model"] is not None:
                reviewer_decision = _plan_reviewer(registry, contract, info["class"], decision["model"])
                row["reviewer"] = (reviewer_decision["model"]["id"]
                                   if reviewer_decision["model"] else None)
                row["reviewerRefusal"] = reviewer_decision["refusal"]
        rows.append(row)
    lines = [f"contract: {contract['id']} - {_clean(contract['title'])}",
             f"digest: {C.digest(contract)}"]
    for row in rows:
        if registry_missing:
            lines.append(f"{row['id']}: class={row['class']} no model configured "
                         f"(create a registry at {path})")
        elif row["model"]:
            suffix = (f" reviewer={row['reviewer']}" if row["reviewer"]
                      else f" reviewer=none ({row['reviewerRefusal']})")
            lines.append(f"{row['id']}: class={row['class']} model={row['model']} "
                         f"tier={row['tier']}{suffix}")
        else:
            lines.append(f"{row['id']}: class={row['class']} no model ({row['refusal']})")
            if row.get("note"):
                lines.append(f"{row['id']}: {row['note']}")
    return rows, lines


def _cmd_plan(host, args):
    contract = _contract_from_args(args)
    rows, lines = _plan_lines(host, contract)
    return ({"contract": contract, "digest": C.digest(contract), "tasks": rows}, lines, True)


def _coordination_from_file(path):
    raw = _read_json(path, "coordination")
    if not isinstance(raw, dict):
        _fail("coordination", "coordination file must be an object")
    if set(raw) - {"version", "rounds"}:
        _fail("coordination", f"coordination has unknown field(s) {sorted(set(raw) - {'version', 'rounds'})}")
    if raw.get("version", 1) != 1 or isinstance(raw.get("version", 1), bool):
        _fail("coordination", "coordination.version must be 1")
    rounds = raw.get("rounds")
    if not isinstance(rounds, list) or not rounds:
        _fail("coordination", "coordination.rounds must be a non-empty list")
    out = []
    for entry in rounds:
        if not isinstance(entry, dict) or set(entry) - {"model", "usage"}:
            _fail("coordination", "each coordination round needs model and usage")
        model = entry.get("model")
        if not isinstance(model, str) or not model:
            _fail("coordination", "each coordination round needs a model")
        try:
            usage = U.normalize(entry.get("usage"))
        except DevError as exc:
            _fail("coordination", str(exc))
        out.append({"model": model, "usage": usage})
    return out


def _cmd_create(host, args):
    _require_writable(host)
    contract = _contract_from_args(args)
    coordination = _coordination_from_file(args.coordination) if getattr(args, "coordination", None) else []
    _preflight(host, [check["argv"] for check in contract["checks"]])
    store = _store(host)
    state = store.create(contract)
    for entry in coordination:
        state = store.record_coordination(state["id"], entry["model"], entry["usage"])
    payload = {"id": state["id"], "run": state["id"], "state": state}
    if coordination:
        payload["coordination"] = coordination
    return (payload, f"run: {state['id']}", True)


def _cmd_next(host, args):
    store = _store(host)
    state = store.load(args.run)
    steps = run_next_steps(state, recovering=bool(args.recovering))
    lines = []
    for step in steps:
        bits = [step["action"]]
        if step.get("task"):
            bits.append(str(step["task"]))
        if step.get("role"):
            bits.append(f"({step['role']})")
        if step.get("attempt"):
            bits.append(f"attempt={step['attempt']}")
        lines.append(" ".join(bits))
    if not lines:
        lines.append("none")
    return ({"run": state["id"], "steps": steps}, lines, True)


def _used_model(attempt):
    # With its tier, so that a model since removed from the registry can still be escalated from.
    return {"id": attempt["model"], "tier": attempt.get("tier")}


def _choose(store, registry, state, task, role, needed, grant, model=None):
    """The model ``role`` would get now under ``grant``; ``start`` and the grant preview share it."""
    task_id, task_class = task["id"], C.classify(task)["class"]
    task_state = _task_state(state, task_id)
    max_usd = _remaining_usd(state)
    outcomes = _outcomes(store, role)
    exclude_models, exclude_families = set(), set()
    if role == "reviewer":
        independence = (state["contract"].get("review") or {}).get("independence", "family")
        for attempt in _task_attempts(state, task_id):
            if attempt["role"] in ("implementer", "corrector"):
                exclude_models.add(attempt["model"])
                if independence == "family" and attempt.get("family"):
                    exclude_families.add(attempt["family"])
    if model is not None:
        ids = [m["id"] for m in registry["models"]]
        if model not in ids:
            _fail("model", f"unknown model {model!r}")
        exclude_models.update(m for m in ids if m != model)
    task_attempts = _task_attempts(state, task_id)
    same_role = [a for a in task_attempts if a["role"] == role]
    last_same = same_role[-1] if same_role else None
    transport = None
    interrupted = bool(last_same and last_same.get("status") == "failed"
                       and last_same.get("failure") == "interrupted")
    if last_same and last_same.get("status") == "failed" \
            and last_same.get("failure") in ("transport", "quota"):
        transport = last_same["failure"]
        exclude_models.update(a["model"] for a in task_attempts
                              if a.get("failure") in ("transport", "quota"))
    kwargs = {"needed_tokens": needed, "max_usd": max_usd, "exclude_models": exclude_models,
              "exclude_families": exclude_families, "grant": grant, "outcomes": outcomes}
    reached = _reached_tier(state, task_id, role)
    if interrupted:
        return M.select(registry, role, task_class, min_tier=reached, **kwargs)
    elif transport:
        return M.escalate(registry, role, task_class, transport, _used_model(last_same), **kwargs)
    elif role == "corrector" and (task_state.get("corrections") or 0) >= 2:
        impl = [a for a in task_attempts if a["role"] in ("implementer", "corrector")]
        if impl:
            return M.escalate(registry, role, task_class, "quality", _used_model(impl[-1]),
                              min_tier=reached, **kwargs)
        else:
            return M.select(registry, role, task_class, min_tier=reached, **kwargs)
    else:
        return M.select(registry, role, task_class, min_tier=reached, **kwargs)


def _cmd_start(host, args):
    _require_writable(host)
    store = _store(host)
    state = store.load(args.run)
    task = _ctask(state, args.task)
    task_state = _task_state(state, args.task)
    steps = run_next_steps(state)
    step = next((s for s in steps if s.get("task") == args.task and s.get("role")), None)
    if step is None:
        _fail("state", f"task {args.task} cannot start now (state {task_state['status']})")
    role = step["role"]
    task_class = C.classify(task)["class"]
    registry = _load_registry(host)
    needed = _needed_tokens(store, role, args.reserve)
    grant = _grant_without_identity(state)
    decision = _choose(store, registry, state, task, role, needed, grant, args.model)
    if decision["needsGrant"] and needed < DEFAULT_RESERVE_TOKENS:
        # The reservation is the least an attempt is charged; a grant must not be stretched by naming less.
        if args.reserve is not None:
            _fail("budget", f"an attempt under a grant reserves at least {DEFAULT_RESERVE_TOKENS} tokens")
        needed = DEFAULT_RESERVE_TOKENS
        decision = _choose(store, registry, state, task, role, needed, grant, args.model)
    if decision.get("model") is None:
        _fail(decision.get("refusal") or "no-model",
              f"no model selected for {role} on task {args.task}",
              considered=decision.get("considered") or [], refusal=decision.get("refusal"))
    attempt = store.start_attempt(args.run, args.task, role, decision, needed)
    payload = {"attempt": attempt, "decision": decision, "role": role,
               "task": args.task, "taskClass": task_class, "neededTokens": needed}
    human = (f"attempt: {attempt['id']} task={args.task} role={role} "
             f"model={attempt['model']} tier={attempt['tier']} reserved={needed}")
    return (payload, human, True)


def _cmd_brief(host, args):
    store = _store(host)
    state = store.load(args.run)
    task = _ctask(state, args.task)
    task_state = _task_state(state, args.task)
    attempt = _open_attempt(state, args.task)
    if attempt is None:
        _fail("state", f"task {args.task} has no open attempt")
    role = attempt["role"]
    findings, digest = None, None
    if role in ("corrector", "reviewer"):
        digest = task_state.get("digest")
    if role == "corrector":
        review = task_state.get("review") or {}
        if review.get("findings"):
            findings = review["findings"]
        elif task_state.get("checks"):
            findings = [f"check {r['id']} failed (exit {r.get('exit')}): {(r.get('tail') or '')[-200:]}"
                        for r in task_state["checks"] if not r.get("ok")]
    text = C.brief(state["contract"], args.task, role, findings=findings, digest=digest)
    return ({"brief": text, "role": role, "task": args.task,
             "attempt": attempt["id"]}, text, True)


def _cmd_checkout(host, args):
    _require_writable(host)
    store = _store(host)
    state = store.load(args.run)
    _ctask(state, args.task)
    task_state = _task_state(state, args.task)
    attempt = _open_attempt(state, args.task)
    if attempt is None:
        _fail("state", f"task {args.task} has no open attempt")
    dest = Path(args.dir)
    if dest.exists() or dest.is_symlink():
        _fail("checkout", f"destination already exists: {args.dir}")
    digests, blobs = _dep_patches(store, state, args.task)
    if attempt["role"] in ("corrector", "reviewer") and task_state.get("patchDigest"):
        digests.append(task_state["patchDigest"])
        blobs.append(_patch_bytes(store, state["id"], task_state["patchDigest"]))
    WS.create(state["contract"]["repository"], state["contract"]["base"], dest, patches=blobs)
    payload = {"dir": str(dest), "task": args.task, "role": attempt["role"],
               "attempt": attempt["id"], "patches": digests}
    return (payload, f"checkout: {args.dir} ({attempt['role']})", True)


def _settle_attempt(store, state, attempt, *, outcome, failure, usage_value, patch, files,
                    reconcile, registry):
    usage = _parse_usage(usage_value, registry, attempt.get("model"))
    fn = store.reconcile if reconcile else store.finish_attempt
    new_state = fn(state["id"], attempt["id"], outcome, usage, patch=patch, failure=failure)
    settled = _attempt_of(new_state, attempt["id"])
    return new_state, settled


def _cmd_submit(host, args):
    _require_writable(host)
    store = _store(host)
    state = store.load(args.run)
    attempt = _attempt_of(state, args.attempt)
    if attempt["status"] != "open":
        _fail("state", f"attempt {attempt['id']} is not open")
    task = _ctask(state, attempt["task"])
    registry = _load_registry(host, required=False)
    modes = [bool(args.workspace), bool(args.failed), bool(args.refused)]
    if sum(modes) > 1:
        raise _UsageError("submit takes one of --workspace, --failed or --refused")
    patch, files, outcome, failure = None, [], "submitted", None
    if args.failed:
        outcome, failure = "failed", args.failed
    elif args.refused:
        outcome = "refused"
    elif args.workspace:
        if attempt["role"] not in ("implementer", "corrector"):
            _fail("state", "reviewer attempts are settled by review, not submit")
        _, dep_blobs = _dep_patches(store, state, attempt["task"])
        result = WS.collect(state["contract"]["repository"], state["contract"]["base"],
                            dep_blobs, args.workspace, lambda p: C.owns(task, p))
        if task["kind"] != "investigate":
            if not result["files"]:
                _fail("patch", "submitted change has no files")
            patch, files = result["patch"], result["files"]
    elif task["kind"] == "investigate" and attempt["role"] in ("implementer", "corrector"):
        pass  # an investigation submits without a patch
    else:
        raise _UsageError("submit needs --workspace, --failed KIND or --refused")
    new_state, settled = _settle_attempt(
        store, state, attempt, outcome=outcome, failure=failure,
        usage_value=args.usage, patch=patch, files=files,
        reconcile=bool(args.reconcile), registry=registry)
    payload = {"attempt": settled, "outcome": outcome, "failure": failure,
               "files": files, "patchDigest": settled.get("patchDigest")}
    return (payload,
            f"attempt {settled['id']}: {outcome}" + (f" files={','.join(files)}" if files else ""), True)


def _check_table(results):
    lines = ["CHECK OK EXIT SECONDS"]
    for r in results:
        lines.append(f"{r['id']} {'pass' if r.get('ok') else 'FAIL'} "
                     f"{r.get('exit')} {r.get('seconds')}")
        if r.get("tail"):
            lines.append(_clean(str(r["tail"]), multiline=True).rstrip())
    return lines


def _cmd_check(host, args):
    _require_writable(host)
    store = _store(host)
    state = store.load(args.run)
    task = _ctask(state, args.task)
    task_state = _task_state(state, args.task)
    if task_state["status"] != "submitted" or not task_state.get("digest"):
        _fail("state", f"checks require a submitted task {args.task}")
    _, dep_blobs = _dep_patches(store, state, args.task)
    blobs = dep_blobs + [_patch_bytes(store, state["id"], task_state["patchDigest"])]
    checks = [c for c in state["contract"]["checks"] if c["id"] in (task.get("checks") or ())]
    _preflight(host, [check["argv"] for check in checks])
    with tempfile.TemporaryDirectory(prefix="devmode-check-") as tmp:
        results = WS.verify(state["contract"]["repository"], state["contract"]["base"],
                            blobs, checks, host.run_command, Path(tmp) / "verify")
    store.record_checks(args.run, args.task, task_state["digest"], results)
    passed = all(r.get("ok") for r in results)
    return ({"task": args.task, "digest": task_state["digest"], "results": results},
            _check_table(results), passed)


def _load_verdict(value):
    if value in ("pass", "fail"):
        return value, []
    text = value if value.lstrip().startswith("{") else None
    if text is None:
        raw = _read_json(value, "input")
    else:
        raw = _parse_json(text, "input", "--verdict")
    if isinstance(raw, str) and raw in ("pass", "fail"):
        return raw, []
    if not isinstance(raw, dict):
        _fail("input", "verdict file must be an object {verdict, findings} or pass|fail")
    extra = sorted(set(raw) - {"verdict", "findings"})
    if extra:
        _fail("input", f"verdict has unknown field(s) {extra}")
    return raw.get("verdict"), raw.get("findings") or []


def _cmd_review(host, args):
    _require_writable(host)
    store = _store(host)
    state = store.load(args.run)
    attempt = _attempt_of(state, args.attempt)
    if attempt["role"] != "reviewer":
        _fail("state", f"attempt {attempt['id']} is not a reviewer attempt")
    task_state = _task_state(state, attempt["task"])
    # An investigate task has no patch and therefore no digest; its review binds None.
    digest = task_state.get("digest")
    if digest is not None:
        if not args.digest:
            _fail("input", "review --digest is required when the task has a patch digest")
        digest = args.digest
    verdict, findings = _load_verdict(args.verdict)
    registry = _load_registry(host, required=False)
    usage = _parse_usage(args.usage, registry, attempt.get("model"))
    new_state = store.record_review(args.run, attempt["id"], digest, verdict, findings, usage)
    settled = _attempt_of(new_state, attempt["id"])
    payload = {"attempt": settled, "task": attempt["task"], "verdict": verdict,
               "findings": findings, "digest": digest}
    lines = [f"review: {verdict} task={attempt['task']} digest={digest}"]
    for finding in findings:
        lines.append(f"- {_clean(finding if isinstance(finding, str) else json.dumps(finding, sort_keys=True), multiline=True)}")
    return (payload, lines, True)


def _combined_patch(state, blobs, tmp):
    dest = Path(tmp) / "combined"
    WS.create(state["contract"]["repository"], state["contract"]["base"], dest, patches=blobs)
    result = WS.collect(state["contract"]["repository"], state["contract"]["base"],
                        (), dest, lambda p: True, include_ignored=True)
    return result["patch"], result["digest"], result["files"], result["binary"]


def _cmd_integrate(host, args):
    _require_writable(host)
    store = _store(host)
    state = store.load(args.run)
    if any(t["status"] != "approved" for t in state["tasks"].values()):
        _fail("state", "integration requires every task approved")
    if any(a["status"] == "open" for a in state["attempts"]):
        _fail("state", "integration requires no open attempts")
    _, blobs = _all_patches(store, state)
    _preflight(host, [check["argv"] for check in state["contract"]["checks"]])
    with tempfile.TemporaryDirectory(prefix="devmode-integrate-") as tmp:
        results = WS.verify(state["contract"]["repository"], state["contract"]["base"],
                            blobs, state["contract"]["checks"], host.run_command,
                            Path(tmp) / "verify")
        patch, digest, files, binary = _combined_patch(state, blobs, tmp)
    new_state = store.record_integration(args.run, digest, results)
    passed = all(r.get("ok") for r in results)
    payload = {"digest": digest, "files": files, "binary": binary, "results": results,
               "integration": new_state.get("integration")}
    lines = [f"integration: {'pass' if passed else 'FAIL'} digest={digest}",
             f"files: {', '.join(files) if files else 'none'}"] + _check_table(results)
    return (payload, lines, passed)


def _cmd_patch(host, args):
    if args.out:
        _require_writable(host)
    store = _store(host)
    state = store.load(args.run)
    if args.task:
        _ctask(state, args.task)
        task_state = _task_state(state, args.task)
        if not task_state.get("patchDigest"):
            _fail("state", f"task {args.task} has no patch")
        digest = task_state["patchDigest"]
        data = _patch_bytes(store, state["id"], digest)
        label = f"task {args.task}"
    else:
        data, digest, _files, _binary = _integrated_patch(store, state)
        label = "integration"
    if args.out:
        try:
            Path(args.out).write_bytes(data)
        except OSError as exc:
            _fail("input", f"cannot write {args.out}: {exc}")
        return ({"digest": digest, "bytes": len(data), "out": args.out, "for": label},
                f"patch: {label} digest={digest} bytes={len(data)} -> {args.out}", True)
    if getattr(args, "json", False):
        return ({"digest": digest, "bytes": len(data), "for": label,
                 "patch": data.decode("utf-8", "replace")}, "", True)
    buffer = getattr(sys.stdout, "buffer", None)
    if sys.stdout.isatty():
        # A person reads this before accepting: control characters must show.
        print(_clean(data.decode("utf-8", "replace"), multiline=True), end="")
    elif buffer is not None:
        buffer.write(data)
        buffer.flush()
    else:
        sys.stdout.write(data.decode("utf-8", "surrogateescape"))
    return 0


def _integrated_patch(store, state):
    """(patch, digest, files) of the recorded integration, rebuilt and compared."""
    integration = state.get("integration") or {}
    if not integration.get("digest"):
        _fail("state", "no integration recorded; run integrate first")
    _, blobs = _all_patches(store, state)
    with tempfile.TemporaryDirectory(prefix="devmode-patch-") as tmp:
        patch, digest, files, binary = _combined_patch(state, blobs, tmp)
    if digest != integration["digest"]:
        _fail("stale", "recomputed integration patch does not match the recorded digest")
    return patch, digest, files, binary


def _cmd_decide(host, args):
    _require_writable(host)
    store = _store(host)
    state = store.load(args.run)
    decision = args.decision
    grant = None
    if decision == "premium":
        if not args.families or args.max_tokens is None:
            _fail("grant", "premium needs --families and --max-tokens")
        families = [f.strip().lower() for f in args.families.split(",") if f.strip()]
        if not families:
            _fail("grant", "premium needs --families")
        grant = {"families": families, "maxTokens": args.max_tokens, "maxUsd": args.max_usd}
        digest = decision_digest(state, "premium", grant)
        print(f"decide premium: run={args.run} families={','.join(families)} "
              f"maxTokens={grant['maxTokens']} maxUsd={grant['maxUsd']} digest={digest}",
              *_grant_lines(store, _load_registry(host), state, grant), sep="\n", file=sys.stderr)
    elif decision == "accept":
        digest = decision_digest(state, "accept")
        integration = state.get("integration") or {}
        _patch, _digest, files, binary = _integrated_patch(store, state)
        binary = set(binary)
        files = [_clean(name) + (" (binary)" if name in binary else "") for name in files]
        checks = ", ".join(f"{r['id']}={'pass' if r.get('ok') else 'FAIL'}"
                           for r in integration.get("results") or []) or "none"
        print(f"decide accept: run={args.run} digest={integration.get('digest') or digest}\n"
              f"files changed: {', '.join(files) if files else 'none'}\nchecks: {checks}",
              file=sys.stderr)
    elif decision == "reject":
        digest = decision_digest(state, "reject")
        print(f"decide reject: run={args.run} status={state['status']} digest={digest}",
              file=sys.stderr)
    else:
        digest = decision_digest(state, "resume")
        print(f"decide resume: run={args.run} paused={_clean(state.get('pausedReason') or 'none')} "
              f"digest={digest}", file=sys.stderr)
    try:
        new_state = store.decide(args.run, decision, digest, host.authorize, grant=grant)
    except DevError:
        raise
    except Exception as exc:  # the human gate raises to refuse
        _fail("authorize", _clean(str(exc)) or type(exc).__name__)
    record = (new_state.get("decisions") or [{}])[-1]
    return ({"decision": decision, "record": record, "status": new_state["status"],
             "run": new_state["id"]},
            f"decision: {decision} run={args.run} status={new_state['status']}", True)


def _budget_lines(state):
    totals = U.totals(state["attempts"], coordination=state.get("coordination") or ())
    rem = U.remaining(state["contract"]["budget"], state["attempts"],
                      coordination=state.get("coordination") or ())
    budget = state["contract"]["budget"]
    lines = []
    if budget.get("maxTokens") is None:
        lines.append(f"tokens committed: {totals['tokens']} known (unknown {totals['unknownTokens']}); left: no cap")
    else:
        left = rem["tokens"]
        used = budget["maxTokens"] - left if left is not None else "unknown"
        lines.append(f"tokens committed: {used} left: {left if left is not None else 'unknown'} "
                     f"(unknown {totals['unknownTokens']})")
    if budget.get("maxUsd") is None:
        lines.append(f"usd used: {totals['usd']:.4f} known (unknown {totals['unknownUsd']}); left: no cap")
    else:
        left = rem["usd"]
        used = (float(budget["maxUsd"]) - left) if left is not None else "unknown"
        used_s = f"{used:.4f}" if isinstance(used, float) else used
        left_s = f"{left:.4f}" if left is not None else "unknown"
        lines.append(f"usd used: {used_s} left: {left_s} (unknown {totals['unknownUsd']})")
    attempts_left = rem["attempts"]
    lines.append(f"attempts used: {len(state['attempts'])} left: "
                 f"{attempts_left if attempts_left is not None else 'no cap'}")
    return lines, totals, rem


def _status_payload(state):
    rows = []
    for task in state["contract"]["tasks"]:
        task_state = _task_state(state, task["id"])
        attempts = _task_attempts(state, task["id"])
        rows.append({"task": task["id"], "state": task_state["status"],
                     "attempts": len(attempts),
                     "model": attempts[-1]["model"] if attempts else None,
                     "corrections": task_state["corrections"],
                     "reviews": task_state.get("reviews") or []})
    _lines, totals, rem = _budget_lines(state)
    return {"run": state["id"], "status": state["status"], "state": state, "tasks": rows,
            "budget": {"totals": totals, "remaining": rem,
                       "budget": state["contract"]["budget"]},
            "next": run_next_steps(state), "pausedReason": state.get("pausedReason")}


def _cmd_status(host, args):
    store = _store(host)
    if not args.run:
        entries = store.list()
        rows = []
        for entry in entries:
            if entry.get("status") == "corrupt":
                rows.append({"id": entry.get("id"), "status": "corrupt",
                             "error": entry.get("error")})
            else:
                rows.append({"id": entry.get("id"), "status": entry.get("status"),
                             "tasks": len(entry.get("tasks") or {}),
                             "attempts": len(entry.get("attempts") or [])})
        lines = ["RUN STATUS TASKS ATTEMPTS"]
        for row in rows:
            if row["status"] == "corrupt":
                lines.append(f"{row['id']} corrupt {_clean(row.get('error') or '')}")
            else:
                lines.append(f"{row['id']} {row['status']} {row['tasks']} {row['attempts']}")
        if not rows:
            lines.append("none")
        return ({"runs": entries}, lines, True)
    state = store.load(args.run)
    payload = _status_payload(state)
    rows = payload["tasks"]
    width = max([len("TASK")] + [len(r["task"]) for r in rows])
    lines = [f"run: {state['id']} status={state['status']} "
             f"contract={state['contract']['id']} - {_clean(state['contract'].get('title') or '')}",
             f"{'TASK':<{width}} STATE ATTEMPTS MODEL CORRECTIONS"]
    for row in rows:
        lines.append(f"{row['task']:<{width}} {row['state']} {row['attempts']} "
                     f"{row['model'] or '-'} {row['corrections']}")
    for row in rows:
        for rev in row.get("reviews") or []:
            findings = rev.get("findings") or []
            lines.append(f"review {row['task']} {rev['attempt']} {rev['verdict']} "
                         f"findings={len(findings)}")
            for finding in findings:
                if isinstance(finding, dict):
                    file_text = "-" if finding.get("file") is None else _clean(finding["file"])
                    line_text = "-" if finding.get("line") is None else str(finding["line"])
                    text = (f"  {_clean(finding['severity'])} {file_text}:{line_text} "
                            f"{_clean(finding['problem'])}")
                else:
                    text = f"  {_clean(finding)}"
                lines.append(text[:200])
    budget_lines, _totals, _rem = _budget_lines(state)
    lines.extend(budget_lines)
    nxt = payload["next"]
    if nxt:
        for step in nxt:
            bits = [step["action"]]
            if step.get("task"):
                bits.append(str(step["task"]))
            if step.get("role"):
                bits.append(f"({step['role']})")
            lines.append("next: " + " ".join(bits))
    else:
        lines.append("next: none")
    if state.get("pausedReason"):
        lines.append(f"paused: {_clean(state['pausedReason'])}")
    return (payload, lines, True)


def _run_summaries(store):
    summaries = []
    for state in _healthy_runs(store):
        tasks = []
        for task in state["tasks"].values():
            first_passed = False
            reviewers = [a for a in _task_attempts(state, task["id"]) if a["role"] == "reviewer"]
            if reviewers and reviewers[0]["status"] == "submitted":
                first_passed = True
            tasks.append({"id": task["id"], "state": task["status"],
                          "corrections": task["corrections"], "firstReviewPassed": first_passed})
        summaries.append({"run": state["id"], "tasks": tasks, "attempts": state["attempts"],
                          "coordination": state.get("coordination") or []})
    return summaries


def _fmt_usd(value):
    return "unknown" if value is None else f"{float(value):.4f}"


def _cmd_usage(host, args):
    store = _store(host)
    if args.run:
        state = store.load(args.run)
        totals = U.totals(state["attempts"], coordination=state.get("coordination") or ())
        rem = U.remaining(state["contract"]["budget"], state["attempts"],
                          coordination=state.get("coordination") or ())
        role_steps = [s["role"] for s in run_next_steps(state) if s.get("role")]
        forecast = U.forecast(state["attempts"], role_steps) if role_steps else None
        timing = U.timing(state.get("createdAt"), state["attempts"])
        if timing["wallSeconds"] is None:
            time_line = "time: unknown"
        else:
            time_line = f"time: wall={round(timing['wallSeconds'])}s" + "".join(
                f" {_clean(role)}={round(seconds)}s"
                for role, seconds in sorted(timing["workerSeconds"].items()))
        lines = [f"run: {state['id']}",
                 f"tokens: {totals['tokens']} (unknown {totals['unknownTokens']})",
                 f"cached tokens: {totals['cachedTokens']}",
                 f"usd: {_fmt_usd(totals['usd'])} (unknown {totals['unknownUsd']})",
                 f"attempts: {len(state['attempts'])}",
                 time_line,
                 f"remaining tokens: {rem['tokens'] if rem['tokens'] is not None else 'unknown'}",
                 f"remaining usd: {_fmt_usd(rem['usd'])}",
                 f"remaining attempts: {rem['attempts'] if rem['attempts'] is not None else 'unknown'}"]
        for label, groups in (("model", totals["byModel"]), ("role", totals["byRole"])):
            for key in sorted(groups):
                b = groups[key]
                lines.append(f"{label} {_clean(key)}: tokens={b['tokens']} cachedTokens={b['cachedTokens']} "
                             f"usd={_fmt_usd(b['usd'])} attempts={b['attempts']} "
                             f"unknownTokens={b['unknownTokens']} unknownUsd={b['unknownUsd']}")
        if forecast is None:
            lines.append("forecast: unavailable (fewer than 3 samples)")
        else:
            lines.append(f"forecast: tokens={forecast['tokens']} usd={_fmt_usd(forecast['usd'])} "
                         f"basis={forecast['basis']} samples={forecast['samples']}")
        return ({"run": state["id"], "totals": totals, "remaining": rem,
                 "forecast": forecast, "timing": timing}, lines, True)
    summaries = _run_summaries(store)
    effectiveness = U.effectiveness(summaries)
    all_attempts = [a for s in summaries for a in s["attempts"]]
    all_coordination = [entry for s in summaries for entry in s.get("coordination") or []]
    totals = U.totals(all_attempts, coordination=all_coordination)
    lines = [f"runs: {effectiveness['runs']} tasks: {effectiveness['tasks']} "
             f"accepted: {effectiveness['acceptedTasks']}",
             f"tokens: {effectiveness['tokens']} (unknown {effectiveness['unknownTokens']})",
             f"cached tokens: {effectiveness['cachedTokens']}",
             f"usd: {_fmt_usd(effectiveness['usd'])} (unknown {effectiveness['unknownUsd']})",
             f"premium share: {effectiveness['premiumShare'] if effectiveness['premiumShare'] is not None else 'unknown'}",
             f"tokens per accepted task: "
             f"{effectiveness['tokensPerAcceptedTask'] if effectiveness['tokensPerAcceptedTask'] is not None else 'unknown'}",
             f"corrections: {effectiveness['corrections']}",
             "savings: none claimed (no baseline)"]
    lines.extend(f"note: {_clean(note)}" for note in effectiveness["notes"])
    return ({"effectiveness": effectiveness, "totals": totals}, lines, True)


def _fmt_price(value):
    return "unknown" if value is None else str(value)


def _cmd_models(host, args):
    registry = _load_registry(host)
    lines = ["ID FAMILY TIER BILLING PRICE(input,cached,output)"]
    for model in registry["models"]:
        price = model.get("price") or {}
        lines.append(f"{model['id']} {model['family']} {model['tier']} {model['billing']} "
                     f"{_fmt_price(price.get('input'))},{_fmt_price(price.get('cachedInput'))},"
                     f"{_fmt_price(price.get('output'))}")
    return ({"registry": registry, "models": registry["models"]}, lines, True)


def _cmd_workflows(host, args):
    names = WF.builtin_names()
    return ({"workflows": names}, names or ["none"], True)


def _cmd_drive(host, args):
    _require_writable(host)
    from . import drive as _drive
    store = _store(host)
    registry = _load_registry(host)
    def tell(line):
        print(_clean(line, multiline=True), file=sys.stderr)
    report = _drive.drive(host, store, registry, args.run,
                          parallel=args.parallel, timeout=args.timeout, tell=tell)
    interrupted = bool(report.get("interrupted"))
    payload = {"run": args.run, "report": report}
    human = json.dumps(report, sort_keys=True, ensure_ascii=False)
    rc = _emit(args, payload, human, ok=not interrupted)
    return 130 if interrupted else rc


def _cmd_draft(host, args):
    _require_writable(host)
    from .draft import draft as _draft
    registry = _load_registry(host)
    goal = args.goal if args.goal is not None else _read_text(args.goal_file)
    budget = {key: value for key, value in
              (("maxTokens", args.max_tokens), ("maxUsd", args.max_usd)) if value is not None}
    def tell(line):
        print(_clean(line, multiline=True), file=sys.stderr)
    result = _draft(host, registry, goal=goal, repository=args.repository, base=args.base,
                    out=args.out, budget=budget, tell=tell,
                    max_tokens=args.max_tokens if args.max_tokens is not None else 300000)
    contract = result["contract"]
    baseline = result["baseline"]
    _rows, lines = _plan_lines(host, contract)
    for row in baseline:
        lines.append(f"baseline {row.get('id')}: {'pass' if row.get('ok') else 'FAIL'} "
                     f"exit={row.get('exit')} seconds={row.get('seconds')}")
        if row.get("tail"):
            lines.append(_clean(str(row["tail"]), multiline=True).rstrip())
    payload = {"contract": contract, "digest": C.digest(contract),
               "baseline": baseline, "coordination": result["coordination"]}
    return _emit(args, payload, lines)


def _positive_int(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not an integer")
    if value <= 0:
        raise argparse.ArgumentTypeError("value must be positive")
    return value


def _nonnegative_float(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number")
    if value != value or value in (float("inf"), float("-inf")) or value < 0:
        raise argparse.ArgumentTypeError("value must be a finite non-negative number")
    return value


# One short line per subcommand (meaning: the command table in docs/DEVMODE.md),
# used as both the listing help in `brain dev --help` and the subcommand's own
# description in `brain dev <command> --help`.
_SUBCOMMAND_HELP = {
    "plan": "Validate contract and show tasks; writes nothing",
    "create": "Create a run from a contract or workflow",
    "next": "Show steps that can go ahead now",
    "start": "Record an attempt and its model",
    "brief": "Show the prompt for an open attempt",
    "checkout": "Create workspace for the open attempt",
    "submit": "Collect the change; settle the attempt",
    "check": "Run the task's checks in fresh checkouts",
    "review": "Record the verdict for an attempt",
    "integrate": "Check all approved patches together",
    "patch": "Show the integrated or task patch",
    "decide": "Human gate; only a person at a terminal can run it",
    "status": "Show run status (read-only)",
    "usage": "Show token and cost usage (read-only)",
    "models": "List registered models (read-only)",
    "workflows": "List builtin workflows (read-only)",
    "drive": "Run a contract to its decision without a model in charge",
    "draft": "Draft a contract with a coordinator model",
}


def _parser():
    parser = argparse.ArgumentParser(prog="brain dev", description="Development mode runs")
    parser.add_argument("--json", action="store_true", default=False,
                        help="emit JSON")
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="emit JSON")
    subs = parser.add_subparsers(dest="command", required=True)

    def sub(name):
        text = _SUBCOMMAND_HELP[name]
        return subs.add_parser(name, parents=[parent], help=text, description=text)

    for name in ("plan", "create"):
        p = sub(name)
        p.add_argument("file", nargs="?", help="contract JSON file")
        p.add_argument("--workflow", help="builtin workflow name")
        p.add_argument("--param", action="append", default=[], metavar="K=V",
                       help="workflow parameter (repeatable)")
        if name == "create":
            p.add_argument("--coordination", help="coordination usage JSON file")
    p = sub("next")
    p.add_argument("run")
    p.add_argument("--recovering", action="store_true")
    p = sub("start")
    p.add_argument("run")
    p.add_argument("task")
    p.add_argument("--model", help="only consider this registered model id")
    p.add_argument("--reserve", type=_positive_int, help="tokens to reserve for this attempt")
    p = sub("brief")
    p.add_argument("run")
    p.add_argument("task")
    p = sub("checkout")
    p.add_argument("run")
    p.add_argument("task")
    p.add_argument("dir")
    p = sub("submit")
    p.add_argument("run")
    p.add_argument("attempt")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--workspace", help="checkout directory to collect")
    mode.add_argument("--failed", choices=("quality", "transport", "quota", "budget", "interrupted"))
    mode.add_argument("--refused", action="store_true")
    p.add_argument("--usage", help="usage JSON, or @file")
    p.add_argument("--reconcile", action="store_true")
    p = sub("check")
    p.add_argument("run")
    p.add_argument("task")
    p = sub("review")
    p.add_argument("run")
    p.add_argument("attempt")
    p.add_argument("--digest")
    p.add_argument("--verdict", required=True, help="verdict JSON file")
    p.add_argument("--usage", help="usage JSON, or @file")
    p = sub("integrate")
    p.add_argument("run")
    p = sub("patch")
    p.add_argument("run")
    p.add_argument("--task")
    p.add_argument("--out")
    p = sub("decide")
    p.add_argument("run")
    p.add_argument("decision", choices=("accept", "reject", "resume", "premium"))
    p.add_argument("--families", help="comma-separated families (premium)")
    p.add_argument("--max-tokens", type=_positive_int)
    p.add_argument("--max-usd", type=_nonnegative_float)
    for name in ("status", "usage"):
        p = sub(name)
        p.add_argument("run", nargs="?")
    sub("models")
    sub("workflows")
    p = sub("drive")
    p.add_argument("run")
    p.add_argument("--parallel", type=_positive_int, default=2)
    p.add_argument("--timeout", type=_positive_int, default=1800)
    p = sub("draft")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--goal")
    source.add_argument("--goal-file")
    p.add_argument("--repository", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--max-tokens", type=_positive_int)
    p.add_argument("--max-usd", type=_nonnegative_float)
    return parser


_HANDLERS = {
    "plan": _cmd_plan, "create": _cmd_create, "next": _cmd_next, "start": _cmd_start,
    "brief": _cmd_brief, "checkout": _cmd_checkout, "submit": _cmd_submit,
    "check": _cmd_check, "review": _cmd_review, "integrate": _cmd_integrate,
    "patch": _cmd_patch, "decide": _cmd_decide, "status": _cmd_status,
    "usage": _cmd_usage, "models": _cmd_models, "workflows": _cmd_workflows,
    "drive": _cmd_drive, "draft": _cmd_draft,
}


def call(host, argv):
    """Run one command without printing; return its payload (``ok`` included)."""
    try:
        args = _parser().parse_args(list(argv))
    except SystemExit as exc:
        raise _UsageError("invalid arguments") from exc
    handler = _HANDLERS.get(args.command)
    if handler is None:
        raise _UsageError(f"unknown command {args.command!r}")
    result = handler(host, args)
    if isinstance(result, tuple):
        payload, _human, ok = result
        return {"ok": ok, **payload}
    return {"ok": result == 0}


def main(argv, host):
    args = None
    try:
        try:
            args = _parser().parse_args(argv)
        except SystemExit as exc:
            return int(exc.code) if isinstance(exc.code, int) else 2
        handler = _HANDLERS.get(args.command)
        if handler is None:
            raise _UsageError(f"unknown command {args.command!r}")
        result = handler(host, args)
        if isinstance(result, tuple):
            payload, human, ok = result
            return _emit(args, payload, human, ok=ok)
        return result
    except _UsageError as exc:
        message = _clean(str(exc))
        if args is not None and getattr(args, "json", False):
            print(json.dumps({"ok": False, "code": "usage", "reason": message}))
        else:
            print(f"dev: usage: {message}", file=sys.stderr)
        return 2
    except DevError as exc:
        code = _clean(exc.code)
        message = _clean(str(exc))
        extra = getattr(exc, "extra", None) or {}
        if args is not None and getattr(args, "json", False):
            body = {"ok": False, "code": code, "reason": message}
            for key, value in extra.items():
                body[key] = _clean_deep(value)
            print(json.dumps(body, ensure_ascii=False))
        else:
            print(f"dev: {code}: {message}", file=sys.stderr)
            for entry in extra.get("considered") or ():
                verdict = _clean(entry.get("verdict") or "")
                reason = _clean(entry.get("reason") or "")
                prefix = f"{verdict}: " if verdict and reason and not reason.startswith(f"{verdict}:") else ""
                print(f"  considered {_clean(entry.get('id'))}: {prefix}{reason}",
                      file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 1
    except OSError as exc:
        message = _clean(str(exc))
        if args is not None and getattr(args, "json", False):
            print(json.dumps({"ok": False, "code": "input", "reason": message},
                             ensure_ascii=False))
        else:
            print(f"dev: input: {message}", file=sys.stderr)
        return 1
    except Exception as exc:  # bad input must not surface as a traceback
        message = _clean(str(exc)) or type(exc).__name__
        if args is not None and getattr(args, "json", False):
            print(json.dumps({"ok": False, "code": "error", "reason": message},
                             ensure_ascii=False))
        else:
            print(f"dev: error: {message}", file=sys.stderr)
        return 1
