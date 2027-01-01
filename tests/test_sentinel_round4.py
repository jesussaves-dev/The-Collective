"""Round 4 (fix/round4-final): the last cheap leftovers of the Sentinel
execution-boundary classifier and of the swarm lifecycle (Python side; the
TypeScript side is tests/test_sentinel_round4.mjs). Both are pinned to the
round4 section of tests/fixtures/classifier-boundary.json."""
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness.memory import load_brain_module  # noqa: E402

B = load_brain_module()
ROUND4 = json.loads((REPO / "tests" / "fixtures" / "classifier-boundary.json").read_text()).get("round4", {})

_CASES = [(cat, c) for cat, v in sorted(ROUND4.items()) if cat != "note" for c in v["gated"]]
_OPEN = [(cat, c) for cat, v in sorted(ROUND4.items()) if cat != "note" for c in v["open"]]


def _flagged(cat, cmd):
    r = B.sentinel_authorize_command(cmd)
    return B.SENTINEL_SELF_GRANT in r if cat.startswith("self_grant") else bool(r)


@pytest.mark.parametrize("cat,cmd", _CASES)
def test_round4_gated_cases_need_a_human(cat, cmd):
    assert _flagged(cat, cmd), (cat, cmd)


@pytest.mark.parametrize("cat,cmd", _OPEN)
def test_round4_near_misses_stay_ungated(cat, cmd):
    assert not _flagged(cat, cmd), (cat, cmd, B.sentinel_authorize_command(cmd))
