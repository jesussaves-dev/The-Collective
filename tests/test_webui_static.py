"""Static guarantees for the local web UI shell (harness/webui).

No browser: these assert, over the three shipped files, the security and
honesty invariants the CSP and the threat model rely on — no inline script
or style, no HTML-string DOM sinks, no remote resources, no persistent
browser storage, every /api path backed by a real route in harness/web.py,
and no leftover strings from the visual prototype's mock data.
"""
from __future__ import annotations

import re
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
