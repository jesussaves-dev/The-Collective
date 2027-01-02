"""Daily budgets: a person's own chat is not stopped by default, drones are.
SIMULATION: stand-in providers, a pseudo-terminal, a loopback web server."""
import json
import os
import pty
import subprocess
import sys

import pytest

from test_adaptation_two import MSG, Chat
from test_budget_enforcement import AUDIT, PASS, REPO, lab, reviewer  # noqa: F401
from test_op03_web import _request, web  # noqa: F401

from harness.metering import RecordingProvider  # noqa: E402

KEYS = {"queenMaxTokensPerDay", "queenMaxCostUsdPerDay", "queenWarnTokensPerDay", "queenWarnCostUsdPerDay",
        "globalMaxTokensPerDay", "globalMaxCostUsdPerDay", "maxTokens", "maxCostUsd", "maxDispatches",
        "maxFailures", "maxWaves", "maxConcurrency", "reserveReview", "taskRetries", "droneTimeoutSeconds"}


def cli(root, *args, typed=None, env=None):
    """(exit code, output) of `brain swarm ...`; `typed`: in a terminal."""
    args = [sys.executable, str(REPO / "brain" / "brain.py"), "swarm", *args]
    env = {**os.environ, "UNIMATRIX_ROOT": str(root), **(env or {})}
    if typed is None:
        r = subprocess.run(args, env=env, input="yes\n", capture_output=True, text=True, timeout=30)
        return r.returncode, r.stdout + r.stderr
    parent, child = pty.openpty()
    os.write(parent, (typed + "\n").encode())
    try:
        rc = subprocess.run(args, env=env, stdin=child, stdout=child, stderr=child, timeout=30).returncode
        return rc, os.read(parent, 65536).decode()
    finally:
        os.close(parent)
        os.close(child)


def settings_file(lab):
    return lab.root / "index" / "borg-settings.json"


def queen(lab, chat, told=None):
    return RecordingProvider(chat, lab.brain, lab.hub.store, notify=None if told is None else told.append)


def test_the_queen_goes_on_past_her_notice_level_while_drones_stop_at_their_limit(lab):
    lab.settings(globalMaxTokensPerDay=1000, globalMaxCostUsdPerDay=0.5, queenWarnTokensPerDay=2500, taskRetries=0)
    told, chat = [], Chat()
    q = queen(lab, chat, told)
    seen = []
    for _ in range(7):
        q.complete(MSG)
        seen.append(len(told))
    # 1100 a call: 2500 is passed by the third, 5000 by the fifth, 7500 by the seventh.
    assert seen == [0, 0, 1, 1, 2, 2, 3] and "3,300 tokens" in told[0] and "Nothing is blocked" in told[0]
    assert chat.calls == [None] * 7
    use = lab.brain.global_usage(lab.hub.store)
    assert use["queenTokens"] == 7700 and len(use["queenWarnings"]) == 1
    p = lab.provider(reviewer(PASS))
    code, out = lab.deploy([("g1", "gatherer", "x")], AUDIT)
    assert code == 2 and "limit" in str(out) and p.spent() == 0


def test_a_notice_level_in_dollars(lab):
    lab.settings(queenWarnTokensPerDay=None, queenWarnCostUsdPerDay=0.01)
    told = []
    q = queen(lab, Chat(cost=0.004), told)
    for _ in range(4):
        q.complete(MSG)
    assert len(told) == 1 and "$0.01" in told[0]


class Silent(Chat):
    def complete(self, messages, tools=None, max_tokens=None):
        return {**super().complete(messages, tools, max_tokens), "usage": {}, "telemetry": {}}


def test_use_the_provider_does_not_report_is_still_on_record_without_a_limit(lab):
    lab.settings(queenWarnTokensPerDay=5000)
    told = []
    queen(lab, Silent(), told).complete(MSG)
    use = lab.brain.global_usage(lab.hub.store)
    assert use["queenReservedTokens"] == use["queenTokens"] > 5000 and len(told) == 1


def test_a_ledger_that_cannot_be_written_does_not_stop_a_person(lab):
    lab.settings()
    lab.hub.store.mkdir(parents=True, exist_ok=True)
    (lab.hub.store / "usage-ledger.jsonl").mkdir()
    chat = Chat()
    queen(lab, chat).complete(MSG)
    assert len(chat.calls) == 1


@pytest.mark.parametrize("raw,level", [({}, 500000), ({"queenWarnTokensPerDay": None}, None), ({"queenWarnTokensPerDay": 0}, None),
                                       ({"queenWarnTokensPerDay": "x"}, 500000), ({"queenWarnTokensPerDay": -1}, 500000),
                                       ({"queenWarnTokensPerDay": True}, 500000), ({"queenWarnTokensPerDay": 7}, 7)])
def test_notice_level_setting(lab, raw, level):
    lab.settings(**raw)
    assert lab.brain.borg_settings(lab.hub.store)["queenWarnTokensPerDay"] == level


def test_each_budget_is_changed_alone_and_the_rest_of_the_file_is_kept(lab):
    lab.settings(globalMaxTokensPerDay=60000, queenMaxTokensPerDay=60000, maxTokens=60000, mine={"a": 1})
    settings_file(lab).chmod(0o640)
    before = json.loads(settings_file(lab).read_text())
    rc, out = cli(lab.root, "set-limits", "--queen-max-tokens", "off", "--queen-warn-usd", "2.5", typed="yes")
    assert rc == 0 and "60,000 -> off" in out
    after = json.loads(settings_file(lab).read_text())
    assert settings_file(lab).stat().st_mode & 0o777 == 0o640
    assert after == {**before, "queenMaxTokensPerDay": None, "queenWarnCostUsdPerDay": 2.5}
    assert cli(lab.root, "set-limits", "--drones-max-tokens", "90,000", typed="yes")[0] == 0
    assert cli(lab.root, "set-limits", "--drones-max-usd", "off", "--queen-max-tokens", "70000", typed="yes")[0] == 0
    rc, out = cli(lab.root, "limits", "--json")
    got = json.loads(out)["limits"]
    assert rc == 0 and set(got) == KEYS and got["globalMaxTokensPerDay"] == 90000 and got["queenMaxTokensPerDay"] == 70000
    assert lab.hub.settings()["maxTokens"] == 60000


def test_only_a_person_changes_a_budget(lab):
    lab.settings(globalMaxTokensPerDay=60000)
    before = settings_file(lab).read_bytes()
    change = ("set-limits", "--drones-max-tokens", "off")
    assert cli(lab.root, *change)[0] == 3
    assert cli(lab.root, *change, typed="no")[0] == 3
    assert cli(lab.root, *change, typed="yes", env={"BORG_DRONE": "1"})[0] == 2
    for bad in ("0", "-5", "1.5", "None", "nan"):
        assert cli(lab.root, "set-limits", f"--drones-max-tokens={bad}", typed="yes")[0] == 2
    for bad in ("0", "nan", "inf", "-1"):
        assert cli(lab.root, "set-limits", f"--drones-max-usd={bad}", typed="yes")[0] == 2
    assert settings_file(lab).read_bytes() == before
    assert cli(lab.root, "set-limits", typed="yes")[0] == 2
    settings_file(lab).write_text('{"globalMaxTokensPerDay": 60000,')
    assert cli(lab.root, *change, typed="yes")[0] == 2
    assert settings_file(lab).read_text() == '{"globalMaxTokensPerDay": 60000,'
    assert "WARNING" in cli(lab.root, "limits")[1]


@pytest.mark.parametrize("args", [("--pool", "queen"), ("--reason", "x"), ("--tokens", "5")])
def test_extend_without_amount_or_reason_explains_itself_and_asks_nothing(lab, args):
    lab.settings(queenMaxTokensPerDay=1000)
    rc, out = cli(lab.root, "extend", *args, typed="None")
    assert rc == 2 and "--tokens 60000 --reason" in out and "to allow it" not in out and "None to" not in out
    assert not (lab.root / "index" / "budget-grants.jsonl").exists()


def test_web_and_terminal_share_the_budgets(web):
    req = lambda method="GET", body=None, token=web["token"]: _request(web["base"], "/api/limits", token, method, body)  # noqa: E731
    assert req(token=None)[0] == 401 and req("POST", {"globalMaxTokensPerDay": None}, None)[0] == 401
    status, body = req("POST", {"globalMaxTokensPerDay": 60000, "queenWarnTokensPerDay": None})
    assert status == 200 and json.loads(body)["globalMaxTokensPerDay"] == 60000
    rc, out = cli(web["root"], "limits", "--json")
    assert json.loads(out)["limits"] == json.loads(body)
    assert cli(web["root"], "set-limits", "--queen-warn-tokens", "9000", typed="yes")[0] == 0
    assert json.loads(req()[1])["queenWarnTokensPerDay"] == 9000  # the running server, no restart
    before = (web["root"] / "index" / "borg-settings.json").read_bytes()
    for bad in ({}, {"autonomy": True}, {"globalMaxTokensPerDay": 0}, {"globalMaxTokensPerDay": "off"},
                {"globalMaxTokensPerDay": True}, {"globalMaxTokensPerDay": 1.5}):
        assert req("POST", bad)[0] == 400
    assert (web["root"] / "index" / "borg-settings.json").read_bytes() == before


def test_a_web_chat_is_told_once_and_finishes(web, monkeypatch):
    from harness.web import WebApp
    from test_op03_web import FakeProvider
    monkeypatch.setattr(WebApp, "_provider_for", lambda self, binding=None: (FakeProvider(), "fake/model"))
    web["app"].set_budget_limits({"queenWarnTokensPerDay": 100})
    sid = json.loads(_request(web["base"], "/api/sessions", web["token"], "POST", {})[1])["id"]
    _, body = _request(web["base"], "/api/chat", web["token"], "POST", {"session_id": sid, "text": "hello"})
    events = [json.loads(x) for x in body.splitlines() if x.strip()]
    assert [e["type"] for e in events].count("notice") == 1 and events[-1]["type"] == "done"
    assert "notice level" not in json.dumps(web["app"].session_store().load(sid))


def test_the_terminal_shows_the_notice_and_the_budgets(lab):
    from harness.gather import build_view, render_frame
    lab.settings(queenWarnTokensPerDay=1000, globalMaxTokensPerDay=60000)
    queen(lab, Chat()).complete(MSG)
    view = build_view(lab.root)
    assert "The Queen has used 1,100 tokens today" in "\n".join(render_frame(view, 120, 40))
    panel = "\n".join(render_frame(view, 120, 40, focus="settings"))
    assert "limit off" in panel and "notice at 1,000" in panel and "limit 60,000" in panel
