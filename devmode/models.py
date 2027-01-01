"""Operator model registry and tiered selection. See docs/DEVMODE.md (Models)."""

import math
import re

from devmode import DevError

__all__ = ["load_registry", "select", "escalate", "INPUT_SHARE", "OUTPUT_SHARE"]

# Estimate split for a token budget: the rest is assumed uncached input, never a cache discount.
INPUT_SHARE = 0.8
OUTPUT_SHARE = 0.2

TIERS = ("economy", "standard", "premium")
_TIER_RANK = {tier: rank for rank, tier in enumerate(TIERS)}
ROLES = ("implementer", "corrector", "reviewer")
TASK_CLASSES = ("routine", "moderate", "complex", "sensitive")
_START_TIER = {"routine": "economy", "moderate": "economy", "complex": "standard", "sensitive": "standard"}
FAILURES = ("quality", "transport", "quota", "budget", "refused")
_DEFAULT_DISABLED = ["claude"]  # sole vendor name allowed in code; operator policy may replace it
_MIN_ATTEMPTS_FOR_RATE = 5

_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_MODEL_FIELDS = {"id", "family", "tier", "capabilities", "contextTokens", "price", "billing",
                 "trainsOnData", "source", "observed"}
_PRICE_FIELDS = {"input", "cachedInput", "output"}


def _registry_fail(message):
    raise DevError("registry", message)


def _fail(message):
    raise DevError("models", message)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_string(value, field, fail):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 or ord(c) == 127 for c in value):
        fail(f"{field} must be a non-empty string")
    return value.strip()


def _string_list(value, field, fail, *, lower=False):
    if not isinstance(value, list):
        fail(f"{field} must be a list of strings")
    out = []
    for item in value:
        item = _check_string(item, field, fail)
        item = item.lower() if lower else item
        if item not in out:
            out.append(item)
    return out


def _family(value, field, fail):
    value = _check_string(value, field, fail).lower()
    if not _SLUG.match(value):
        fail(f"{field} must be a slug")
    return value


def _price(value, field):
    if value is None:
        return {"input": None, "cachedInput": None, "output": None}
    if not isinstance(value, dict):
        _registry_fail(f"{field} must be an object or null")
    unknown = set(value) - _PRICE_FIELDS
    if unknown:
        _registry_fail(f"{field} has unknown fields: {sorted(unknown)}")
    if not {"input", "output"} <= set(value):
        _registry_fail(f"{field} must have both input and output keys")
    out = {}
    for key in ("input", "cachedInput", "output"):
        price = value.get(key)
        if price is not None and (not _is_number(price) or price < 0):
            _registry_fail(f"{field}.{key} must be a non-negative number or null")
        out[key] = price
    return out


def _load_model(raw, index):
    field = f"models[{index}]"
    if not isinstance(raw, dict):
        _registry_fail(f"{field} must be an object")
    unknown = set(raw) - _MODEL_FIELDS
    if unknown:
        _registry_fail(f"{field} has unknown fields: {sorted(unknown)}")
    for required in ("id", "family", "contextTokens"):
        if required not in raw:
            _registry_fail(f"{field}.{required} is required")
    context = raw["contextTokens"]
    if isinstance(context, bool) or not isinstance(context, int) or context <= 0:
        _registry_fail(f"{field}.contextTokens must be a positive integer")
    tier = raw.get("tier", "premium")  # an unlabelled model is never assumed cheap
    if tier not in TIERS:
        _registry_fail(f"{field}.tier must be one of {TIERS}")
    billing = raw.get("billing", "metered")
    if billing not in ("metered", "subscription"):
        _registry_fail(f"{field}.billing must be metered or subscription")
    trains = raw.get("trainsOnData")
    if trains is not None and not isinstance(trains, bool):
        _registry_fail(f"{field}.trainsOnData must be a boolean")
    source = raw.get("source", "operator")
    if not isinstance(source, str) or not source.strip():
        _registry_fail(f"{field}.source must be a non-empty string")
    if isinstance(raw["id"], str) and any(c.isspace() for c in raw["id"]):
        _registry_fail(f"{field}.id must not contain whitespace")
    observed = raw.get("observed")
    if observed is not None:
        observed = _check_string(observed, f"{field}.observed", _registry_fail)
    return {
        "id": _check_string(raw["id"], f"{field}.id", _registry_fail),
        "family": _family(raw["family"], f"{field}.family", _registry_fail),
        "tier": tier,
        "capabilities": _string_list(raw.get("capabilities", []), f"{field}.capabilities", _registry_fail),
        "contextTokens": context,
        "price": _price(raw.get("price"), f"{field}.price"),
        "billing": billing,
        "trainsOnData": trains,
        "source": source.strip(),
        "observed": observed,
    }


def _load_policy(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        _registry_fail("policy must be an object")
    unknown = set(raw) - {"disabledFamilies", "roles"}
    if unknown:
        _registry_fail(f"policy has unknown fields: {sorted(unknown)}")
    disabled = raw.get("disabledFamilies", list(_DEFAULT_DISABLED))
    disabled = [_family(f, "policy.disabledFamilies", _registry_fail)
                for f in _string_list(disabled, "policy.disabledFamilies", _registry_fail)]
    roles_raw = raw.get("roles", {})
    if not isinstance(roles_raw, dict):
        _registry_fail("policy.roles must be an object")
    roles = {}
    for role, value in roles_raw.items():
        if role not in ROLES:
            _registry_fail(f"policy.roles has unknown role: {role!r}")
        if not isinstance(value, dict):
            _registry_fail(f"policy.roles.{role} must be an object")
        unknown = set(value) - {"capabilities", "prefer", "minContextTokens"}
        if unknown:
            _registry_fail(f"policy.roles.{role} has unknown fields: {sorted(unknown)}")
        role_policy = {
            "capabilities": _string_list(value.get("capabilities", []), f"policy.roles.{role}.capabilities",
                                         _registry_fail),
            "prefer": _string_list(value.get("prefer", []), f"policy.roles.{role}.prefer", _registry_fail),
        }
        if "minContextTokens" in value:
            min_context = value["minContextTokens"]
            if isinstance(min_context, bool) or not isinstance(min_context, int) or min_context <= 0:
                _registry_fail(f"policy.roles.{role}.minContextTokens must be a positive integer")
            role_policy["minContextTokens"] = min_context
        roles[role] = role_policy
    return {"disabledFamilies": list(dict.fromkeys(disabled)), "roles": roles}


def load_registry(raw) -> dict:
    """Validate an operator registry into a normalized copy, or refuse it whole."""
    if not isinstance(raw, dict):
        _registry_fail("registry must be an object")
    unknown = set(raw) - {"version", "policy", "models"}
    if unknown:
        _registry_fail(f"registry has unknown fields: {sorted(unknown)}")
    if isinstance(raw.get("version"), bool) or not isinstance(raw.get("version"), int) or raw.get("version") != 1:
        _registry_fail("registry.version must be 1")
    if "models" not in raw:
        _registry_fail("registry.models is required")
    if not isinstance(raw["models"], list):
        _registry_fail("registry.models must be a list")
    models = [_load_model(model, index) for index, model in enumerate(raw["models"])]
    ids = [model["id"] for model in models]
    if len(set(ids)) != len(ids):
        _registry_fail("registry.models has duplicate ids")
    return {"version": 1, "policy": _load_policy(raw.get("policy")), "models": models}


def _estimate(model, needed_tokens):
    if model["billing"] == "subscription":
        return 0.0
    price = model["price"]
    if price["input"] is None or price["output"] is None:
        return None  # unknown is never zero
    return needed_tokens * (INPUT_SHARE * price["input"] + OUTPUT_SHARE * price["output"]) / 1_000_000


def _validate_grant(grant):
    if grant is None:
        return None
    if not isinstance(grant, dict):
        _fail("grant must be an object or null")
    unknown = set(grant) - {"families", "maxTokens", "maxUsd"}
    if unknown:
        _fail(f"grant has unknown fields: {sorted(unknown)}")
    if "families" not in grant or "maxTokens" not in grant or "maxUsd" not in grant:
        _fail("grant must have families, maxTokens and maxUsd")
    families = [_family(f, "grant.families", _fail)
                for f in _string_list(grant["families"], "grant.families", _fail)]
    if not families:
        _fail("grant.families must be non-empty")
    max_tokens = grant.get("maxTokens")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
        _fail("grant.maxTokens must be a positive integer")
    max_usd = grant.get("maxUsd")
    if max_usd is not None and (not _is_number(max_usd) or max_usd < 0):
        _fail("grant.maxUsd must be a non-negative number or null")
    return {"families": families, "maxTokens": max_tokens, "maxUsd": max_usd}


def _validate_id_set(value, field):
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        _fail(f"{field} must be a collection of strings")
    return {_check_string(item, field, _fail) for item in value}


def _validate_outcomes(outcomes):
    """Exactly {modelId: {"attempts": int, "accepted": int}}, already filtered by role."""
    if outcomes is None:
        return {}
    if not isinstance(outcomes, dict):
        _fail("outcomes must be an object keyed by model id or null")
    rates = {}
    for model_id, counts in outcomes.items():
        if not isinstance(model_id, str) or not model_id.strip() or any(c.isspace() for c in model_id):
            _fail("outcomes keys must be model ids without whitespace")
        if not isinstance(counts, dict) or set(counts) != {"attempts", "accepted"}:
            _fail(f"outcomes.{model_id} must have exactly attempts and accepted")
        attempts, accepted = counts["attempts"], counts["accepted"]
        for name, value in (("attempts", attempts), ("accepted", accepted)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                _fail(f"outcomes.{model_id}.{name} must be a non-negative integer")
        if accepted > attempts:
            _fail(f"outcomes.{model_id}.accepted exceeds attempts")
        rates[model_id] = (attempts, accepted)
    return rates


def _expected_cost(estimate, counts):
    if estimate is None:
        return None
    if counts is None or counts[0] < _MIN_ATTEMPTS_FOR_RATE:
        return estimate  # too few attempts: no rate can be claimed
    attempts, accepted = counts
    if accepted == 0:
        return math.inf
    return estimate * attempts / accepted


def _evaluate(registry, role, floor, cap, *, needed_tokens, max_usd, excluded_models, excluded_families,
              grant, rates, min_context_tokens=None):
    policy = registry["policy"]
    role_policy = policy["roles"].get(role, {"capabilities": [], "prefer": []})
    required = role_policy["capabilities"]
    prefer = role_policy["prefer"]
    min_context = role_policy.get("minContextTokens")
    if min_context_tokens is not None:
        min_context = min_context_tokens if min_context is None else max(min_context, min_context_tokens)
    disabled = set(policy["disabledFamilies"])
    grant_families = set(grant["families"]) if grant else set()
    evaluated = []
    for model in registry["models"]:
        estimate = _estimate(model, needed_tokens)
        relies_on_grant = model["tier"] == "premium" or model["family"] in disabled
        # hard exclusions first, in spec order, so preference and cost can never rescue them
        reason = None
        gate_only = False
        if model["trainsOnData"] is not False:
            reason = "excluded: trainsOnData is not false"
        elif model["family"] in disabled and model["family"] not in grant_families:
            reason = f"excluded: disabled family '{model['family']}' without a grant naming it"
            gate_only = True
        elif model["id"] in excluded_models:
            reason = "excluded: model in exclude_models"
        elif model["family"] in excluded_families:
            reason = "excluded: family in exclude_families"
        elif any(cap not in model["capabilities"] for cap in required):
            missing = [cap for cap in required if cap not in model["capabilities"]]
            reason = f"excluded: missing capabilities {missing}"
        elif min_context is not None and model["contextTokens"] < min_context:
            reason = f"excluded: contextTokens {model['contextTokens']} < minContextTokens {min_context}"
        elif _TIER_RANK[model["tier"]] < _TIER_RANK[floor]:
            reason = f"excluded: tier '{model['tier']}' below required tier '{floor}'"
        elif _TIER_RANK[model["tier"]] > _TIER_RANK[cap]:
            reason = f"excluded: tier '{model['tier']}' above allowed tier '{cap}'"
        elif model["tier"] == "premium" and model["family"] not in grant_families:
            reason = f"excluded: premium family '{model['family']}' without a grant naming it"
            gate_only = True
        elif relies_on_grant and grant and grant["maxTokens"] is not None and needed_tokens > grant["maxTokens"]:
            reason = "excluded: needed_tokens exceeds grant maxTokens"
        elif model["billing"] == "metered" and estimate is None and max_usd is not None:
            reason = "excluded: unknown price with max_usd set"
        elif relies_on_grant and grant and grant["maxUsd"] is not None and estimate is None:
            reason = "excluded: unknown estimated cost with grant maxUsd set"
        elif estimate is not None and max_usd is not None and estimate > max_usd:
            reason = "excluded: estimated cost exceeds max_usd"
        elif relies_on_grant and grant and grant["maxUsd"] is not None and estimate is not None \
                and estimate > grant["maxUsd"]:
            reason = "excluded: estimated cost exceeds grant maxUsd"
        # would this model qualify if the approval gate alone were lifted?
        blocked_except_gate = reason is not None and not gate_only
        if gate_only:
            blocked_except_gate = any([
                model["trainsOnData"] is not False,
                model["id"] in excluded_models,
                model["family"] in excluded_families,
                any(cap not in model["capabilities"] for cap in required),
                min_context is not None and model["contextTokens"] < min_context,
                _TIER_RANK[model["tier"]] < _TIER_RANK[floor] or _TIER_RANK[model["tier"]] > _TIER_RANK[cap],
                model["billing"] == "metered" and estimate is None and max_usd is not None,
                estimate is not None and max_usd is not None and estimate > max_usd,
            ])
        expected = _expected_cost(estimate, rates.get(model["id"]))
        evaluated.append({
            "model": model, "estimate": estimate, "reason": reason, "expected": expected,
            "eligible": reason is None, "blocked_only_by_gate": gate_only and not blocked_except_gate,
            "prefer_index": prefer.index(model["id"]) if model["id"] in prefer else len(prefer),
        })
    return evaluated


def _rank_key(entry):
    expected = entry["expected"]
    known = (0, expected) if expected is not None else (1, 0.0)
    return (_TIER_RANK[entry["model"]["tier"]], entry["prefer_index"], known, entry["model"]["id"])


def _run_select(registry, role, floor, cap, *, needed_tokens, max_usd, excluded_models, excluded_families,
                grant, rates, min_context_tokens=None):
    evaluated = _evaluate(registry, role, floor, cap, needed_tokens=needed_tokens, max_usd=max_usd,
                          excluded_models=excluded_models, excluded_families=excluded_families,
                          grant=grant, rates=rates, min_context_tokens=min_context_tokens)
    eligible = sorted((entry for entry in evaluated if entry["eligible"]), key=_rank_key)
    winner = eligible[0] if eligible else None
    considered = []
    for entry in eligible:
        model = entry["model"]
        if entry is winner:
            verdict = "selected"
            if _TIER_RANK[model["tier"]] > _TIER_RANK[floor]:
                reason = (f"selected: escalated from '{floor}' to '{model['tier']}' "
                          f"(no suitable '{floor}' model)")
            else:
                reason = f"selected: cheapest suitable tier '{model['tier']}'"
            if model["billing"] == "subscription":
                reason += "; subscription marginal cost 0"
        else:
            verdict = "eligible"
            if _TIER_RANK[model["tier"]] > _TIER_RANK[winner["model"]["tier"]]:
                reason = f"eligible: tier '{model['tier']}' not needed while '{winner['model']['tier']}' available"
            else:
                reason = f"eligible: ranked behind selected model in tier '{model['tier']}'"
        considered.append({"id": model["id"], "verdict": verdict, "reason": reason})
    for entry in sorted((e for e in evaluated if not e["eligible"]),
                        key=lambda e: (_TIER_RANK[e["model"]["tier"]], e["model"]["id"])):
        considered.append({"id": entry["model"]["id"], "verdict": "excluded", "reason": entry["reason"]})
    if winner is not None:
        refusal = None
    elif any(entry["blocked_only_by_gate"] for entry in evaluated):
        refusal = "needs-premium-approval"
    else:
        refusal = "no-model"
    needs_grant = winner is not None and (winner["model"]["tier"] == "premium"
                                          or winner["model"]["family"] in registry["policy"]["disabledFamilies"])
    return {
        "model": winner["model"] if winner else None,
        "refusal": refusal,
        "estimateUsd": winner["estimate"] if winner else None,
        "needsGrant": needs_grant,
        "considered": considered,
    }


def _prepare(registry, role, task_class, *, needed_tokens, max_usd, exclude_models, exclude_families,
             min_tier, grant, outcomes, min_context_tokens=None):
    if role not in ROLES:
        _fail(f"role must be one of {ROLES}")
    if task_class not in TASK_CLASSES:
        _fail(f"task_class must be one of {TASK_CLASSES}")
    if isinstance(needed_tokens, bool) or not isinstance(needed_tokens, int) or needed_tokens < 0:
        _fail("needed_tokens must be a non-negative integer")
    if max_usd is not None and (not _is_number(max_usd) or max_usd < 0):
        _fail("max_usd must be a non-negative number or null")
    if min_tier is not None and min_tier not in TIERS:
        _fail(f"min_tier must be one of {TIERS} or null")
    if min_context_tokens is not None and (isinstance(min_context_tokens, bool)
                                           or not isinstance(min_context_tokens, int)
                                           or min_context_tokens <= 0):
        _fail("min_context_tokens must be a positive integer or null")
    floor = _START_TIER[task_class]  # a caller may raise the floor, never lower the class tier
    if min_tier is not None and _TIER_RANK[min_tier] > _TIER_RANK[floor]:
        floor = min_tier
    return {
        "registry": load_registry(registry),
        "floor": floor,
        "needed_tokens": needed_tokens,
        "max_usd": max_usd,
        "excluded_models": _validate_id_set(exclude_models, "exclude_models"),
        "excluded_families": {family.lower() for family in _validate_id_set(exclude_families,
                                                                             "exclude_families")},
        "grant": _validate_grant(grant),
        "rates": _validate_outcomes(outcomes),
        "min_context_tokens": min_context_tokens,
    }


def select(registry, role, task_class, *, needed_tokens, max_usd=None, exclude_models=(), exclude_families=(),
           min_tier=None, grant=None, outcomes=None, min_context_tokens=None) -> dict:
    """Cheapest suitable tier first; premium and disabled families need a naming grant."""
    prepared = _prepare(registry, role, task_class, needed_tokens=needed_tokens, max_usd=max_usd,
                        exclude_models=exclude_models, exclude_families=exclude_families,
                        min_tier=min_tier, grant=grant, outcomes=outcomes,
                        min_context_tokens=min_context_tokens)
    return _run_select(prepared["registry"], role, prepared["floor"], "premium",
                       needed_tokens=prepared["needed_tokens"], max_usd=prepared["max_usd"],
                       excluded_models=prepared["excluded_models"],
                       excluded_families=prepared["excluded_families"], grant=prepared["grant"],
                       rates=prepared["rates"], min_context_tokens=prepared["min_context_tokens"])


def _current_id_and_tier(registry, current):
    if isinstance(current, str):
        current_id, current_model = current.strip(), None
    elif isinstance(current, dict):
        current_id = current.get("id")
        if not isinstance(current_id, str) or not current_id.strip():
            _fail("current must name a model id")
        current_id = current_id.strip()
        current_model = current
    else:
        _fail("current must be a model entry or id")
    by_id = {model["id"]: model for model in registry["models"]}
    if current_id in by_id:
        return current_id, by_id[current_id]["tier"]
    if current_model is not None and current_model.get("tier") in TIERS:
        return current_id, current_model["tier"]
    _fail(f"current model '{current_id}' is not in the registry")


def escalate(registry, role, task_class, failure, current, **same) -> dict:
    """quality steps up a tier; transport/quota stay in tier; budget/refused return no model."""
    if failure not in FAILURES:
        _fail(f"failure must be one of {FAILURES}")
    if "needed_tokens" not in same:
        _fail("escalate requires needed_tokens")
    prepared = _prepare(registry, role, task_class,
                        needed_tokens=same.pop("needed_tokens"),
                        max_usd=same.pop("max_usd", None),
                        exclude_models=same.pop("exclude_models", ()),
                        exclude_families=same.pop("exclude_families", ()),
                        min_tier=same.pop("min_tier", None),
                        grant=same.pop("grant", None),
                        outcomes=same.pop("outcomes", None),
                        min_context_tokens=same.pop("min_context_tokens", None))
    if same:
        _fail(f"escalate has unknown arguments: {sorted(same)}")
    current_id, current_tier = _current_id_and_tier(prepared["registry"], current)
    base = {"needed_tokens": prepared["needed_tokens"], "max_usd": prepared["max_usd"],
            "excluded_models": prepared["excluded_models"] | {current_id},
            "excluded_families": prepared["excluded_families"], "grant": prepared["grant"],
            "rates": prepared["rates"], "min_context_tokens": prepared["min_context_tokens"]}
    floor = prepared["floor"]
    if failure in ("budget", "refused"):
        considered = [{"id": model["id"], "verdict": "excluded",
                       "reason": f"excluded: escalation failure '{failure}' returns no model"}
                      for model in sorted(prepared["registry"]["models"],
                                          key=lambda m: (_TIER_RANK[m["tier"]], m["id"]))]
        return {"model": None, "refusal": failure, "estimateUsd": None, "needsGrant": False,
                "considered": considered,
                "escalation": {"from": current_id, "to": None, "why": f"{failure}: no model"}}
    if failure == "quality":
        rank = _TIER_RANK[current_tier]
        if rank >= len(TIERS) - 1:
            considered = [{"id": model["id"], "verdict": "excluded",
                           "reason": "excluded: quality failure at premium tier has no higher tier"}
                          for model in sorted(prepared["registry"]["models"],
                                              key=lambda m: (_TIER_RANK[m["tier"]], m["id"]))]
            return {"model": None, "refusal": "no-model", "estimateUsd": None, "needsGrant": False,
                    "considered": considered,
                    "escalation": {"from": current_id, "to": None,
                                  "why": "quality: already at premium, no higher tier"}}
        floor = TIERS[max(_TIER_RANK[floor], rank + 1)]
        result = _run_select(prepared["registry"], role, floor, "premium", **base)
        why = (f"quality: escalated from tier '{current_tier}'"
               + (f" to '{result['model']['tier']}'" if result["model"] else ", no model"))
        result["escalation"] = {"from": current_id,
                                "to": result["model"]["id"] if result["model"] else None, "why": why}
        return result
    # transport/quota: another model, but a transport failure says nothing about needed capability
    floor = TIERS[max(_TIER_RANK[floor], _TIER_RANK[current_tier])]
    result = _run_select(prepared["registry"], role, floor, current_tier, **base)
    if result["model"] is None:
        result["refusal"] = "no-model"
    result["escalation"] = {"from": current_id, "to": result["model"]["id"] if result["model"] else None,
                            "why": f"{failure}: another model in tier '{current_tier}'"}
    return result
