"""Queen autonomy (harness/missions.py): the conversational Queen decides to
delegate, deploys a mission into the ONE store, real `unimatrix drone`
subprocesses run it, and the Queen can wait and report. Synthetic loopback
provider throughout (SIMULATION, not a live-model qualification)."""
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from fake_provider import FakeProvider  # noqa: E402
from harness.agent import run_agent  # noqa: E402
from harness.missions import QUEEN_DIRECTIVE, MissionHub, register_mission_tools  # noqa: E402
from harness.provider import Provider  # noqa: E402
from harness.sessions import SessionStore  # noqa: E402
from harness.tools import ToolRegistry  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in ("UNIMATRIX_VAULT", "UNIMATRIX_DB", "COLLECTIVE_ROOT", "COLLECTIVE_VAULT", "COLLECTIVE_DB",
              "BORG_DRONE_CMD", "BORG_SWARM_DIR"):
        monkeypatch.delenv(k, raising=False)
    root = tmp_path / "root"
    (root / "index").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("UNIMATRIX_ROOT", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("UNIMATRIX_API_KEY", "sk-" + "synthetic-queen-0000")
    monkeypatch.setenv("UNIMATRIX_MODEL", "synthetic/queen")
    monkeypatch.setenv("UNIMATRIX_DRONE_EXECUTOR", "unimatrix")
    return {"root": root, "work": work}


def _task(tid, role):
    return {"id": tid, "role": role, "title": f"{role} {tid}", "prompt": f"prompt-{tid}"}


def _shape_of(spec):  # "g1:gatherer / b1:builder a1:auditor" -> [[("g1", "gatherer")], ...]
    return [[tuple(tok.split(":")) for tok in wave.split()] for wave in spec.split("/")]


def _waves_of(spec):
    return [{"tasks": [_task(i, r) for i, r in w]} for w in _shape_of(spec)]


def _shape(sw):
    return [[(t["id"], t["role"]) for t in w["tasks"]] for w in sw["waves"]]


def _set_max_waves(hub, n):
    hub.store.parent.mkdir(parents=True, exist_ok=True)  # fixture's root/index
    (hub.store.parent / "borg-settings.json").write_text(json.dumps({"maxWaves": n}))


def test_queen_has_no_approval_tool_and_carries_the_directive(env):
    reg = ToolRegistry()
    register_mission_tools(reg, MissionHub(env["root"], workspace=env["work"]))
    names = set(reg.names())
    assert {"mission_deploy", "mission_status", "mission_wait", "mission_stop"} <= names
    assert not any("approve" in n for n in names)
    assert "independent auditor" in QUEEN_DIRECTIVE and "cannot approve" in QUEEN_DIRECTIVE


def test_limits_requested_by_the_queen_are_capped_by_settings(env):
    hub = MissionHub(env["root"], workspace=env["work"])
    (hub.store.parent / "borg-settings.json").write_text(json.dumps({"maxDispatches": 5, "maxConcurrency": 2}))
    code, out = hub.deploy("cap check", budget=40, concurrency=4)
    sw = json.loads((hub.store / f"{out['id']}.json").read_text())
    assert (sw["maxDispatches"], sw["maxConcurrency"], sw["origin"]) == (5, 2, "unimatrix")


def test_queen_delegates_and_drones_complete_the_mission(env, monkeypatch):
    with FakeProvider() as fake:
        monkeypatch.setenv("UNIMATRIX_BASE_URL", fake.base_url)
        hub = MissionHub(env["root"], workspace=env["work"])
        reg = ToolRegistry()
        register_mission_tools(reg, hub)
        store = SessionStore(env["root"])
        final = run_agent(store, "q1", "QUEEN-DELEGATE build the greeting file", Provider(), reg,
                          max_steps=6, log=lambda _m: None, system_prompt=QUEEN_DIRECTIVE)
        missions = hub.list()
        assert len(missions) == 1 and missions[0]["origin"] == "queen"
        view = hub.wait(missions[0]["id"], 120)
    assert "SUMMARY" in final
    tasks = {t["id"]: t for w in view["waves"] for t in w["tasks"]}
    assert all(t["status"] == "done" for t in tasks.values()), tasks
    # The Queen's synthetic plan omitted any review wave (no "a1"): deployment
    # appended an independent auditor in a separate final wave, after the
    # builder wave, and a drone actually executed it.
    assert "a1" not in tasks
    auditors = [(wi, t) for wi, w in enumerate(view["waves"]) for t in w["tasks"] if t["role"] == "auditor"]
    builders = [wi for wi, w in enumerate(view["waves"]) for t in w["tasks"] if t["role"] == "builder"]
    assert len(auditors) == 1 and builders and auditors[0][0] > builders[-1]
    aud = auditors[0][1]
    assert int(aud.get("attempts") or 0) >= 1 and aud.get("result")
    assert (env["work"] / "hello.txt").read_text() == "assimilated\n"
    # Exactly the gatherer, builder and the appended auditor executed.
    assert view["usage"]["reported"] == 3
    drone_calls = [r for r in fake.requests
                   if not any(t["function"]["name"] == "mission_deploy" for t in r.get("tools") or [])]
    assert any("audit" in str(m.get("content")).lower()
               and any(t["function"]["name"] == "read_file" for t in r.get("tools") or [])
               for r in drone_calls for m in r.get("messages") or [])
    assert view["state"] == "COMPLETE"
    assert hub.list()[0]["state"] == "COMPLETE"
    # The Queen's own provider calls carried the directive as the first message.
    queen_calls = [r for r in fake.requests if any(t["function"]["name"] == "mission_deploy"
                                                   for t in r.get("tools") or [])]
    assert queen_calls and all(r["messages"][0]["content"] == QUEEN_DIRECTIVE for r in queen_calls)
    # Drone output reached the Queen only as wrapped, untrusted reference data.
    tool_results = [m for r in queen_calls for m in r["messages"] if m.get("role") == "tool"]
    assert tool_results


def test_stop_from_hub_checkpoints_running_mission(env, monkeypatch):
    import time
    sleeper = env["root"] / "sleep.py"
    sleeper.write_text("import time; time.sleep(30)\n")
    monkeypatch.setenv("BORG_DRONE_CMD", f"{sys.executable} {sleeper}")
    hub = MissionHub(env["root"], workspace=env["work"])
    code, out = hub.deploy("long", [{"tasks": [{"id": "s", "role": "gatherer", "title": "wait"}]}])
    sid = out["id"]
    hub.start(sid)
    for _ in range(100):
        if hub.live_drones():
            break
        time.sleep(0.05)
    assert hub.live_drones()
    hub.stop(sid, "test stop")
    view = hub.wait(sid, 15)
    assert not hub.is_running(sid)
    assert view["state"] == "HALTED" and view["waves"][0]["tasks"][0]["status"] == "pending"


# Matrix: (origin, plan, budget, max_waves, expected); expected None = refuse
# before creation. "*:auditor" is the auto-added independent auditor; input
# tasks keep their IDs/prompts (moved, never duplicated). Queen cases cover
# no-auditor, mixed-final (move), sentinel-only (add in-wave), parallel-earlier,
# valid-final (unchanged), tight budget, and the wave cap; human = unchanged.
_Q, _H = "queen", "unimatrix"
_CASES = [
    (_Q, "g1:gatherer / b1:builder", 3, None, "g1:gatherer / b1:builder / *:auditor"),
    (_Q, "g1:gatherer / b1:builder a1:auditor", 3, None, "g1:gatherer / b1:builder / a1:auditor"),
    (_Q, "b1:builder a1:auditor s1:sentinel", 3, None, "b1:builder / a1:auditor s1:sentinel"),
    (_Q, "b1:builder / s1:sentinel", 3, None, "b1:builder / s1:sentinel *:auditor"),
    (_Q, "b1:builder a1:auditor / b2:builder", 4, None, "b1:builder a1:auditor / b2:builder / *:auditor"),
    (_Q, "b1:builder / a1:auditor", 2, None, "b1:builder / a1:auditor"),
    (_Q, "b1:builder / a1:auditor s1:sentinel", 3, None, "b1:builder / a1:auditor s1:sentinel"),
    (_Q, "g1:gatherer / b1:builder", 2, None, None),
    (_Q, "b1:builder / s1:sentinel", 2, None, None),
    (_Q, "b1:builder a1:auditor / b2:builder", 3, None, None),
    (_Q, "g1:gatherer / b1:builder / b2:builder / b3:builder", None, 4, None),
    (_Q, "g1:gatherer / b1:builder / b2:builder / b3:builder a1:auditor", None, 4, None),
    (_Q, "g1:gatherer / b1:builder / b2:builder", 4, 4, "g1:gatherer / b1:builder / b2:builder / *:auditor"),
    (_Q, "g1:gatherer / b1:builder / b2:builder / s1:sentinel", 5, 4,
     "g1:gatherer / b1:builder / b2:builder / s1:sentinel *:auditor"),
    (_H, "g1:gatherer / b1:builder", 2, None, "g1:gatherer / b1:builder"),
    (_H, "b1:builder a1:auditor", 2, None, "b1:builder a1:auditor"),
    (_H, "b1:builder / s1:sentinel", 2, None, "b1:builder / s1:sentinel"),
    (_H, "b1:builder / b2:builder / b3:builder / b4:builder", None, 4,
     "b1:builder / b2:builder / b3:builder / b4:builder"),
]


@pytest.mark.parametrize("origin,plan,budget,max_waves,expected", _CASES)
def test_autonomous_auditor_matrix(env, origin, plan, budget, max_waves, expected):
    hub = MissionHub(env["root"], workspace=env["work"])
    if max_waves:
        _set_max_waves(hub, max_waves)
    code, out = hub.deploy("goal", _waves_of(plan), origin=origin, **({"budget": budget} if budget else {}))
    if expected is None:
        assert code != 0 and out.get("ok") is not True
        reason = str(out.get("reason") or "").lower()
        assert any(w in reason for w in ("auditor", "budget", "dispatch", "wave", "review")), out
        assert hub.list() == []
        if hub.store.is_dir():
            assert not list(hub.store.glob("*.json"))
        return
    assert code == 0, out
    sw = json.loads((hub.store / f"{out['id']}.json").read_text())
    assert sw["origin"] == origin
    assert [w["index"] for w in sw["waves"]] == list(range(1, len(sw["waves"]) + 1))
    in_ids = {i for w in _shape_of(plan) for i, _r in w}
    by_id = {t["id"]: t for w in sw["waves"] for t in w["tasks"]}
    assert all(by_id[i]["prompt"] == f"prompt-{i}" for i in in_ids)  # preserved, incl. moved tasks
    got = [[(i if i in in_ids else "*", r) for i, r in w] for w in _shape(sw)]
    assert got == _shape_of(expected)
    for t in by_id.values():
        if t["id"] not in in_ids:
            assert t["role"] == "auditor" and t["status"] == "pending"
            assert "audit" in t["title"].lower() or "review" in t["title"].lower()
