"""One schema for what every benchmark run records, and how it is summarised.

A row answers, for one condition on one task (or session) and one repetition:
was it right (score, fully_right, regressions), what did it cost (tokens
fresh/cached/output per model and role, list-price cost, cost as if nothing
had been cached), how long did it take (wall seconds), and how often did a
person have to step in (interventions). Prices come from a table the
operator passes; a model without a price is priced NaN, never zero.

Summaries compare conditions only on blocks (task, repetition) that every
condition finished, so a time limit that stops some conditions early cannot
bias the means, and give a paired difference with a deterministic bootstrap
interval.
"""
from __future__ import annotations

import json
import math
import random
import re
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Optional

SCHEMA = 2
# dollars per million tokens: fresh input, cached input, output
PRICES = {"opencode-go/deepseek-v4.1-flash": (.15, .003, .6),
          "scripted": (0.0, 0.0, 0.0)}  # the dry run's stand-in answers cost nothing
REQUIRED = ("schema", "system", "task", "run", "score", "fully_right", "regressions", "seconds", "calls",
            "fresh", "cached", "output", "interventions", "by_model", "roles")
NAN = float("nan")


def load_prices(path: Optional[str]) -> dict:
    """PRICES, extended by a JSON file {"profile/model": [fresh, cached, output]}."""
    table = dict(PRICES)
    if path:
        for model, triple in json.loads(Path(path).read_text(encoding="utf-8")).items():
            if not (isinstance(triple, list) and len(triple) == 3 and all(isinstance(x, (int, float)) for x in triple)):
                raise ValueError(f"price of {model} must be [fresh, cached, output] dollars per million tokens")
            table[model] = tuple(float(x) for x in triple)
    return table


def _model_key(model: Optional[str], fallback: str) -> str:
    """Telemetry reports the provider's own model id (no profile); prices are keyed
    profile/model. Match the id to the configured binding that ends with it."""
    return model or fallback or "unknown"


def by_model(calls: Iterable[dict], bindings: Iterable[str] = ()) -> dict:
    """{model: {calls, fresh, cached, output, who: {queen|drone: calls}}} from provider calls."""
    bindings = list(bindings)
    out: dict = {}
    for c in calls:
        raw = c.get("model") or ""
        key = next((b for b in bindings if raw and (b == raw or b.split("/", 1)[-1] == raw)), None) or \
            _model_key(raw, bindings[0] if len(set(bindings)) == 1 else "")
        m = out.setdefault(key, {"calls": 0, "fresh": 0, "cached": 0, "output": 0, "who": {}})
        cached = int(c.get("cached") or 0)
        m["calls"] += 1
        m["fresh"] += int(c.get("prompt") or 0) - cached
        m["cached"] += cached
        m["output"] += int(c.get("output") or 0)
        who = c.get("role") or c.get("who") or "?"
        m["who"][who] = m["who"].get(who, 0) + 1
    return out


def cost(models: dict, prices: dict, cached_as_fresh: bool = False) -> float:
    """List-price dollars. `cached_as_fresh` prices every input token as fresh: a cost that
    does not depend on what the provider happened to have cached from earlier runs."""
    total = 0.0
    for model, m in models.items():
        fresh, cached, output = prices.get(model, (NAN, NAN, NAN))
        inp = (m["fresh"] + m["cached"]) * fresh if cached_as_fresh else m["fresh"] * fresh + m["cached"] * cached
        total += (inp + m["output"] * output) / 1e6
    return total


def regressions(reason: str) -> Optional[int]:
    """The checker's `regressions: N` line; None when it has none."""
    found = re.search(r"^regressions: (\d+)$", str(reason or ""), flags=re.M)
    return int(found.group(1)) if found else None


def human_waits(root: Path) -> int:
    """How many times work stopped for a person: mission tasks blocked for approval and
    missions halted until someone resumes, from the run's own mission store."""
    n = 0
    for path in sorted((Path(root) / "index" / "swarms").glob("*.json")):
        try:
            sw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(sw, dict):
            continue
        blocked = sum(1 for wave in sw.get("waves") or [] for task in wave.get("tasks") or []
                      if isinstance(task, dict) and (task.get("blocked") or task.get("status") == "blocked"))
        # brain._queen_halt ends a mission until a person resumes it; a halt for blocked tasks is counted once.
        n += blocked or int(sw.get("halted") is True)
    return n


def roles_of(root: Path, calls: list) -> list:
    """`calls` with a `role` per drone call where the run's mission store names it."""
    prefixes = []
    for path in (Path(root) / "index" / "swarms").glob("*.json"):
        try:
            sw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for wave in (sw.get("waves") or []) if isinstance(sw, dict) else []:
            for task in wave.get("tasks") or []:
                if isinstance(task, dict) and task.get("role"):
                    p = re.sub(r"[^a-z0-9-]", "-", f"{sw.get('id') or 'adhoc'}-{task.get('id') or 'task'}".lower())
                    prefixes.append((p[:51].strip("-"), task["role"]))
    out = []
    for c in calls:
        c = dict(c)
        if c.get("who") == "queen":
            c["role"] = "queen"
        else:
            c["role"] = next((r for p, r in sorted(prefixes, key=lambda x: -len(x[0]))
                              if str(c.get("session", "")).startswith(p + "-")), "drone")
        out.append(c)
    return out


def validate(row: dict) -> list:
    """Missing fields of a row of this schema; [] when complete."""
    return [k for k in REQUIRED if k not in row]


# -- summaries -------------------------------------------------------------------

def complete_blocks(rows: list, key=("task", "run", "warm")) -> tuple:
    """(rows of blocks every system finished, number of blocks left out)."""
    systems = {r["system"] for r in rows}
    blocks = defaultdict(dict)
    for r in rows:
        blocks[tuple(r.get(k) for k in key)][r["system"]] = r
    kept = [r for b in blocks.values() if set(b) == systems for r in b.values()]
    return kept, sum(set(b) != systems for b in blocks.values())


def bootstrap(diffs: list, n: int = 2000, seed: int = 0) -> tuple:
    """(mean, low, high) of a 95% percentile bootstrap; deterministic for a seed."""
    diffs = [d for d in diffs if not math.isnan(d)]
    if not diffs:
        return NAN, NAN, NAN
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(diffs, k=len(diffs))) for _ in range(n))
    return statistics.fmean(diffs), means[int(.025 * n)], means[int(.975 * n) - 1]


def paired(rows: list, baseline: str, metric: str, key=("task", "run", "warm")) -> dict:
    """{system: (n, mean, low, high)} of `metric` minus the baseline's, per block."""
    blocks = defaultdict(dict)
    for r in rows:
        blocks[tuple(r.get(k) for k in key)][r["system"]] = r
    out = {}
    for system in sorted({r["system"] for r in rows} - {baseline}):
        diffs = [float(b[system][metric]) - float(b[baseline][metric])
                 for b in blocks.values() if system in b and baseline in b]
        out[system] = (len(diffs), *bootstrap(diffs))
    return out
