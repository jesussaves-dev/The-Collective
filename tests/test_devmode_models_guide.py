"""The DEVMODE-MODELS guide example must load and behave as documented."""

import copy
import json
import re
from pathlib import Path

import pytest

from devmode.models import load_registry, select

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "DEVMODE-MODELS.md"
NEEDED = 10_000


def _example():
    text = GUIDE.read_text(encoding="utf-8")
    blocks = re.findall(r"```json\n(.*?)```", text, flags=re.S)
    assert len(blocks) == 1, "guide must contain exactly one json example"
    return json.loads(blocks[0])


@pytest.fixture(scope="module")
def registry():
    return load_registry(_example())


def _by_id(registry, model_id):
    return next(m for m in registry["models"] if m["id"] == model_id)


def test_guide_is_at_most_80_lines():
    lines = GUIDE.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 80


def test_example_loads_and_selects_implementer_and_reviewer_of_different_families(registry):
    implementer = select(registry, "implementer", "routine", needed_tokens=NEEDED)
    assert implementer["model"] is not None
    assert implementer["model"]["id"] == "example-provider/model-a"
    assert implementer["refusal"] is None and implementer["needsGrant"] is False

    reviewer = select(registry, "reviewer", "routine", needed_tokens=NEEDED)
    assert reviewer["model"] is not None
    assert reviewer["model"]["id"] == "example-provider/model-b"
    assert reviewer["model"]["family"] != implementer["model"]["family"]


def test_disabled_family_model_is_excluded_without_grant(registry):
    result = select(registry, "implementer", "routine", needed_tokens=NEEDED)
    blocked = next(c for c in result["considered"]
                   if c["id"] == "example-provider/model-blocked")
    assert blocked["verdict"] == "excluded"
    assert "disabled family 'example-blocked-family' without a grant" in blocked["reason"]


def test_premium_refused_without_grant_and_selected_with_one(registry):
    premium_id = "example-provider/model-premium"
    others = tuple(m["id"] for m in registry["models"] if m["id"] != premium_id)

    refused = select(registry, "implementer", "routine", needed_tokens=NEEDED,
                     exclude_models=others)
    assert refused["model"] is None
    assert refused["refusal"] == "needs-premium-approval"
    assert refused["needsGrant"] is False
    premium_entry = next(c for c in refused["considered"] if c["id"] == premium_id)
    assert premium_entry["verdict"] == "excluded"
    assert "without a grant naming it" in premium_entry["reason"]

    granted = select(registry, "implementer", "routine", needed_tokens=NEEDED,
                     exclude_models=others,
                     grant={"families": ["example-premium-family"],
                            "maxTokens": 100_000, "maxUsd": None})
    assert granted["model"]["id"] == premium_id
    assert granted["needsGrant"] is True
    assert _by_id(registry, premium_id)["tier"] == "premium"


def test_example_is_a_fresh_copy_not_the_loaded_registry(registry):
    raw = _example()
    assert raw["models"] is not registry["models"]
    assert copy.deepcopy(raw) == raw
