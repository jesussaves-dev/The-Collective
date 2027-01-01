"""Static guarantees for the local web UI shell (harness/webui).

No browser: these assert, over the three shipped files, the security and
honesty invariants the CSP and the threat model rely on — no inline script
or style, no HTML-string DOM sinks, no remote resources, no persistent
browser storage, every /api path backed by a real route in harness/web.py,
and no leftover strings from the visual prototype's mock data.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEBUI = ROOT / "harness" / "webui"
INDEX = (WEBUI / "index.html").read_text(encoding="utf-8")
APP_JS = (WEBUI / "app.js").read_text(encoding="utf-8")
APP_CSS = (WEBUI / "app.css").read_text(encoding="utf-8")
WEB_PY = (ROOT / "harness" / "web.py").read_text(encoding="utf-8")

ALL_FILES = {"index.html": INDEX, "app.js": APP_JS, "app.css": APP_CSS}


# -- index.html: CSP-compatible markup ------------------------------------

def test_no_inline_script_bodies():
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script\s*>", INDEX, re.S | re.I)
    assert scripts, "index.html must load app.js"
    for attrs, body in scripts:
        assert "src=" in attrs, "every <script> must be external"
        assert not body.strip(), "inline <script> body would be blocked by CSP"


def test_no_inline_style_or_handlers():
    assert 'style="' not in INDEX.lower()
    assert "style='" not in INDEX.lower()
    assert not re.search(r"<style\b", INDEX, re.I), "inline <style> would be blocked by CSP"
    handlers = re.findall(r"\son[a-z]+\s*=", INDEX, re.I)
    assert not handlers, f"inline event handlers: {handlers}"
    assert "javascript:" not in INDEX.lower()


def test_index_references_only_shipped_assets():
    refs = re.findall(r"\b(?:src|href)\s*=\s*[\"']([^\"']*)[\"']", INDEX, re.I)
    allowed = {"/app.css", "/app.js", "/favicon.svg"}
    for ref in refs:
        assert ref in allowed or ref.startswith("#"), f"unexpected reference {ref!r}"
    assert "/app.css" in refs and "/app.js" in refs


def test_no_remote_urls_in_markup_or_css():
    for name in ("index.html", "app.css"):
        text = ALL_FILES[name]
        assert not re.search(r"https?://", text), f"remote URL in {name}"
        assert "@import" not in text, f"@import in {name}"
        assert not re.search(r"url\(\s*['\"]?\s*(?:https?:)?//", text), f"remote url() in {name}"
    assert not re.search(r"url\(", APP_CSS), "the stylesheet loads no images or fonts"


# -- app.js: safe DOM construction ----------------------------------------

@pytest.mark.parametrize("needle", [
    "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
    "eval(", "new Function", "localStorage", "http://", "https://",
    "setAttribute(\"style\"", "setAttribute('style'", ".style.cssText",
])
def test_app_js_forbidden_constructs(needle):
    assert needle not in APP_JS, f"app.js must not contain {needle!r}"


def test_app_js_no_string_timers():
    # setTimeout/setInterval with a string argument is eval in disguise.
    assert not re.search(r"set(?:Timeout|Interval)\(\s*[\"'`]", APP_JS)


def test_token_kept_in_session_storage_and_sent_as_header():
    assert 'sessionStorage.setItem("unimatrix-token"' in APP_JS
    assert APP_JS.count('"X-Unimatrix-Token": TOKEN') >= 2  # api() and the chat stream


def test_every_api_path_has_a_route():
    paths = set(re.findall(r"[\"'`](/api/[A-Za-z0-9_./-]*)", APP_JS))
    assert len(paths) >= 15, f"unexpectedly few API paths parsed: {sorted(paths)}"
    for path in sorted(paths):
        assert f'"{path}' in WEB_PY, f"app.js calls {path!r} but harness/web.py has no such route"


def test_mission_action_verbs_exist_server_side():
    verbs = set(re.findall(r"[\"']/(start|stop|resume|approve|reject|cancel)[\"']", APP_JS))
    assert verbs, "mission actions not found in app.js"
    for verb in verbs:
        assert f'== "{verb}"' in WEB_PY, f"no server route for mission action {verb!r}"


def test_approvals_only_from_sentinel_panel():
    # The approve route is a human act; it must appear exactly once in the
    # client (the Sentinel panel), never wired into chat or automation.
    assert APP_JS.count('"/approve"') == 1
    sentinel = APP_JS[APP_JS.index("10. Sentinel"):APP_JS.index("11. Queen conversation")]
    assert '"/approve"' in sentinel


# -- honesty: nothing from the prototype's mock survives --------------------

@pytest.mark.parametrize("needle", ["SIMULATED", "Mocked", "Queen-Prime", "CUBE-774", "COHERENCE"])
def test_no_prototype_mock_strings(needle):
    for name, text in ALL_FILES.items():
        assert needle.lower() not in text.lower(), f"prototype mock string {needle!r} in {name}"


def test_no_random_numbers_feed_the_display():
    assert "Math.random" not in APP_JS


# -- accessibility basics -----------------------------------------------------

def test_reduced_motion_supported():
    assert "prefers-reduced-motion" in APP_CSS
    assert "prefers-reduced-motion" in APP_JS
    assert 'id="motion-toggle"' in INDEX


def test_icon_only_buttons_are_labelled():
    for m in re.finditer(r"<button\b([^>]*)>(.*?)</button>", INDEX, re.S | re.I):
        attrs, inner = m.groups()
        visible = re.sub(r"<span[^>]*aria-hidden=\"true\"[^>]*>.*?</span>", "", inner, flags=re.S)
        visible = re.sub(r"<[^>]+>", "", visible).strip()
        if not re.search(r"[A-Za-z]{2,}", visible):
            assert "aria-label=" in attrs, f"icon-only button needs aria-label: {m.group(0)[:80]}"


def test_buttons_declare_type():
    for m in re.finditer(r"<button\b([^>]*)>", INDEX, re.I):
        assert "type=" in m.group(1), f"button without type: {m.group(0)}"


# -- cost basis: never show unknown/subscription use as $0.00 ----------------

def _js_slice(start, end):
    return APP_JS[APP_JS.index(start):APP_JS.index(end)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_cost_text_composes_cost_basis_parts():
    helpers = _js_slice("function fmtNum", "function fmtTime")
    cases = {
        "subscription_only": {"promptTokens": 100, "completionTokens": 50, "costUsd": 0,
                              "costKnown": True, "reported": 1, "subscriptionTokens": 150},
        "unknown_only": {"promptTokens": 100, "completionTokens": 0, "costUsd": 0,
                         "costKnown": False, "reported": 1, "unknownCostTokens": 100},
        "estimated_only": {"promptTokens": 100, "completionTokens": 50, "costUsd": 0,
                           "costKnown": True, "reported": 1, "estimatedCostUsd": 0.25},
        "mixed": {"promptTokens": 200, "completionTokens": 100, "costUsd": 1.5,
                  "estimatedCostUsd": 0.5, "subscriptionTokens": 10, "unknownCostTokens": 20,
                  "unreported": 1, "costKnown": False, "reported": 2},
        "legacy_zero": {"promptTokens": 10, "completionTokens": 5, "costUsd": 0,
                        "costKnown": True, "reported": 1},
        "legacy_partial": {"promptTokens": 10, "completionTokens": 5, "costUsd": 2,
                           "costKnown": False, "reported": 1},
        "legacy_cost_na": {"promptTokens": 10, "completionTokens": 0, "costUsd": 0,
                           "costKnown": False, "reported": 1},
        "no_usage": {"promptTokens": 0, "completionTokens": 0, "costUsd": 0, "reported": 0},
        "unreported_money": {"promptTokens": 10, "completionTokens": 5, "costUsd": 1,
                             "costKnown": True, "reported": 1, "unreported": 2},
    }
    task_cases = {
        "task_subscription": {"promptTokens": 100, "completionTokens": 50, "costBasis": "subscription", "costUsd": 0},
        "task_estimated": {"promptTokens": 10, "completionTokens": 5, "costBasis": "estimated", "estimatedCostUsd": 0.25},
        "task_unknown": {"promptTokens": 10, "completionTokens": 5, "costBasis": "unknown"},
        "task_actual": {"promptTokens": 10, "completionTokens": 5, "costUsd": 0.5},
        "task_no_cost": {"promptTokens": 10, "completionTokens": 5},
    }
    driver = (
        helpers
        + "\nconst cases = " + json.dumps(cases) + ";\n"
        + "const tasks = " + json.dumps(task_cases) + ";\n"
        + "const out = {};\n"
        + "for (const [k, v] of Object.entries(cases)) out[k] = costText(v);\n"
        + "for (const [k, v] of Object.entries(tasks)) out[k] = taskUsageText(v);\n"
        + "console.log(JSON.stringify(out));\n"
    )
    r = subprocess.run(["node", "-e", driver], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads(r.stdout)

    assert out["subscription_only"] == {"text": "subscription", "tone": ""}
    assert "$0.00" not in out["subscription_only"]["text"]
    assert out["unknown_only"] == {"text": "cost unknown for 100 tok", "tone": "amber"}
    assert "$0.00" not in out["unknown_only"]["text"]
    assert out["estimated_only"]["text"] == "~$0.2500 est."
    mixed = out["mixed"]["text"]
    assert mixed.startswith("≥ $1.50"), mixed
    assert "~$0.5000 est." in mixed and "subscription" in mixed, mixed
    assert "cost unknown for 20 tok" in mixed, mixed
    assert out["mixed"]["tone"] == "amber"
    assert out["legacy_zero"] == {"text": "$0.00", "tone": ""}
    assert out["legacy_partial"] == {"text": "≥ $2.00 (partial)", "tone": "amber"}
    assert out["legacy_cost_na"] == {"text": "cost n/a", "tone": "dim"}
    assert out["no_usage"] == {"text": "no usage reported", "tone": "dim"}
    assert out["unreported_money"]["text"].startswith("≥ $1.00"), out["unreported_money"]
    assert out["unreported_money"]["tone"] == "amber"

    assert "subscription" in out["task_subscription"] and "$0.00" not in out["task_subscription"]
    assert "~$0.2500 est." in out["task_estimated"]
    assert "cost unknown for 15 tok" in out["task_unknown"]
    assert "$0.5000" in out["task_actual"]
    assert "cost not reported by provider" in out["task_no_cost"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_state_tag_unverified_and_rejected_tones():
    state_tag = _js_slice("function stateTag", "function taskTone")
    driver = (
        "function tag(text, tone) { return { text, tone }; }\n"
        + state_tag
        + "\nconsole.log(JSON.stringify({"
        + "unverified: stateTag('UNVERIFIED', {}), "
        + "rejected: stateTag('REJECTED', {}), "
        + "complete: stateTag('COMPLETE', {})}));\n"
    )
    r = subprocess.run(["node", "-e", driver], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads(r.stdout)
    assert out["unverified"] == {"text": "UNVERIFIED", "tone": "amber"}
    assert out["rejected"] == {"text": "REJECTED", "tone": "crimson"}
    assert out["complete"] == {"text": "COMPLETE", "tone": "emerald"}


def test_mission_detail_and_daily_usage_labels_present():
    # Rendered via el()/kv() (textContent), never an HTML sink: the labels are
    # composed as strings and passed to those helpers.
    assert '"Verification: " +' in APP_JS and "m.verification.status" in APP_JS
    assert "m.haltKind" in APP_JS
    assert '"reservedTokens" in gu' in APP_JS
    assert '"queenPromptTokens" in gu' in APP_JS
    assert '"queenCompletionTokens" in gu' in APP_JS
    assert "Queen use outside the drone limit" in APP_JS
    assert "tok reserved" in APP_JS
