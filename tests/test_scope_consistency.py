"""Project-scope consistency across collective_search/context/unimatrix_explore.

Synthetic two-project vault: a session scoped to ``bananaos`` must be able to
search ``collective``, then traverse the returned path without re-specifying
the project (path-derived), while contradictions, ``all`` for graph views,
and traversal/invalid project names are refused on every tool.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from harness.memory import SharedMemoryClient, register_collective_tools
from harness.tools import ToolRegistry

COLLECTIVE_X = "projects/collective/x.md"
COLLECTIVE_Y = "projects/collective/y.md"
COLLECTIVE_STALE = "projects/collective/stale-note.md"
COLLECTIVE_SECRET = "projects/collective/secret-note.md"
BANANA_B = "projects/bananaos/b.md"


def _note(vault: Path, rel: str, body: str, **meta) -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + "---\n\n" + body + "\n"
    path.write_text(text, encoding="utf-8")
    return rel


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_NO_METRICS", "1")
    # Inference must not leak from the host cwd/env into the synthetic vault.
    monkeypatch.delenv("BRAIN_PROJECT", raising=False)
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "collective"
    vault = root / "vault"
    (root / "index").mkdir(parents=True)
    _note(vault, COLLECTIVE_X, "Links to [[y]].\nUnique collective token QUOKKA_SCOPE_1.", title="X Note", status="hypothesis")
    _note(vault, COLLECTIVE_Y, "Why body. QUOKKA_SCOPE_1 target.", title="Y Note", status="hypothesis")
    _note(vault, COLLECTIVE_STALE, "Stale body QUOKKA_STALE_9.", title="Stale Note", status="stale")
    _note(
        vault, COLLECTIVE_SECRET,
        "Secret body QUOKKA_SECRET_7 sk-" + "x" * 20 + ".",
        title="Secret Note", status="hypothesis",
    )
    _note(vault, BANANA_B, "Banana body BANANA_SCOPE_2.", title="B Note", status="hypothesis")

    # Session project is bananaos, like the failed mission.
    client = SharedMemoryClient(root=root, project="bananaos")
    rc, out, err = client._run_cli(["graph-index", "--project", "collective"])
    assert rc == 0, err or out
    rc, out, err = client._run_cli(["graph-index", "--project", "bananaos"])
    assert rc == 0, err or out

    reg = ToolRegistry()
    register_collective_tools(reg, client)
    return {"root": root, "vault": vault, "client": client, "reg": reg}


def _dispatch(reg, name, args):
    return reg.dispatch(name, args)


def _error(raw):
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    return str(data.get("error") or raw) if isinstance(data, dict) else raw


def test_search_then_traverse_same_path_without_project(env):
    reg = env["reg"]

    # Search reaches collective from a bananaos session only via explicit project.
    raw = _dispatch(reg, "collective_search", {"query": "QUOKKA_SCOPE_1", "project": "collective", "json": True})
    data = json.loads(raw)
    assert data["project"] == "collective"
    paths = [p["path"] for p in data["passages"]]
    assert COLLECTIVE_X in paths

    # Default (bananaos) search does not reach it, and says which project it used.
    raw_default = _dispatch(reg, "collective_search", {"query": "QUOKKA_SCOPE_1"})
    assert COLLECTIVE_X not in raw_default
    assert "bananaos" in raw_default

    # The regression: traversing the searched path with no project derives
    # 'collective' from projects/collective/x.md instead of using bananaos.
    raw_explore = _dispatch(reg, "unimatrix_explore", {"action": "neighbors", "path": COLLECTIVE_X})
    assert COLLECTIVE_Y in raw_explore, raw_explore
    assert "collective" in raw_explore, raw_explore
    assert "error" not in json.loads(raw_explore) if raw_explore.startswith("{") else True

    # Explicit matching project also works.
    raw_explicit = _dispatch(
        reg, "unimatrix_explore",
        {"action": "neighbors", "path": COLLECTIVE_X, "project": "collective"},
    )
    assert COLLECTIVE_Y in raw_explicit, raw_explicit


def test_context_honours_project_and_names_scope(env):
    reg = env["reg"]

    raw = _dispatch(
        reg, "collective_context",
        {"query": "Unique collective token QUOKKA_SCOPE_1", "project": "collective"},
    )
    assert COLLECTIVE_Y in raw or COLLECTIVE_X in raw, raw
    assert "collective" in raw

    # Session default names bananaos instead of silently returning nothing.
    raw_default = _dispatch(reg, "collective_context", {"query": "Unique collective token QUOKKA_SCOPE_1"})
    assert COLLECTIVE_X not in raw_default and COLLECTIVE_Y not in raw_default, raw_default
    assert "bananaos" in raw_default

    # 'all' remains valid for context (unlike graph views).
    raw_all = _dispatch(
        reg, "collective_context",
        {"query": "Unique collective token QUOKKA_SCOPE_1", "project": "all"},
    )
    assert COLLECTIVE_X in raw_all or COLLECTIVE_Y in raw_all, raw_all


def test_explicit_project_contradicting_path_is_error(env):
    reg = env["reg"]
    raw = _dispatch(
        reg, "unimatrix_explore",
        {"action": "neighbors", "path": COLLECTIVE_X, "project": "bananaos"},
    )
    err = _error(raw)
    assert "contradict" in err, err
    assert "bananaos" in err and "collective" in err, err
    assert COLLECTIVE_Y not in raw, raw

    # Client-level API agrees.
    rc, _out, cerr = env["client"].explore("neighbors", path=COLLECTIVE_X, project="bananaos")
    assert rc == 2 and "contradict" in cerr, cerr


def test_all_refused_for_explore_but_allowed_for_search(env):
    reg = env["reg"]
    for args in (
        {"action": "status", "project": "all"},
        {"action": "neighbors", "path": COLLECTIVE_X, "project": "all"},
        {"action": "gaps", "project": "all"},
        {"action": "hubs", "project": "all"},
    ):
        raw = _dispatch(reg, "unimatrix_explore", args)
        err = _error(raw)
        assert "single-project" in err, (args, err)
        assert "all" in err, err

    raw_search = _dispatch(
        reg, "collective_search",
        {"query": "QUOKKA_SCOPE_1", "project": "all", "json": True},
    )
    assert COLLECTIVE_X in [p["path"] for p in json.loads(raw_search)["passages"]]


@pytest.mark.parametrize("tool,args", [
    ("collective_search", {"query": "QUOKKA_SCOPE_1"}),
    ("collective_context", {"query": "Unique collective token QUOKKA_SCOPE_1"}),
    ("unimatrix_explore", {"action": "neighbors", "path": COLLECTIVE_X}),
])
@pytest.mark.parametrize("bad", ["../etc", "foo/bar", "..\\windows", "foo..bar", "bad name!", "index", ".hidden"])
def test_invalid_project_names_refused_on_all_tools(env, tool, args, bad):
    raw = _dispatch(env["reg"], tool, {**args, "project": bad})
    err = _error(raw)
    assert "invalid" in err.lower(), (tool, bad, raw)
    # Nothing from the searched/traversed notes leaks through a refused scope.
    assert COLLECTIVE_X not in raw or "error" in raw, raw


def test_not_found_distinguishes_missing_unindexed_and_secret(env):
    reg = env["reg"]

    # No such note in the (path-derived) project: names the project used.
    raw_missing = _dispatch(
        reg, "unimatrix_explore",
        {"action": "neighbors", "path": "projects/collective/missing-note.md"},
    )
    err_missing = _error(raw_missing)
    assert "No such note" in err_missing and "collective" in err_missing, err_missing

    # Note exists in the project but is stale/not visible in the graph index.
    # (client.explore always refreshes, so this exercises the indexed-but-stale
    # arm; the unindexed arm shares the same 'exists in project' wording.)
    raw_stale = _dispatch(
        reg, "unimatrix_explore",
        {"action": "neighbors", "path": COLLECTIVE_STALE},
    )
    err_stale = _error(raw_stale)
    assert "exists in project 'collective'" in err_stale, err_stale
    assert "No such note" not in err_stale, err_stale

    # Secret notes stay refused exactly as search refuses them: not found,
    # and their existence/content is not revealed by either tool.
    raw_secret_search = _dispatch(
        reg, "collective_search",
        {"query": "QUOKKA_SECRET_7", "project": "all", "json": True},
    )
    assert COLLECTIVE_SECRET not in [p.get("path") for p in json.loads(raw_secret_search)["passages"]]
    raw_secret = _dispatch(
        reg, "unimatrix_explore",
        {"action": "neighbors", "path": COLLECTIVE_SECRET},
    )
    err_secret = _error(raw_secret)
    assert "No such note" in err_secret and "collective" in err_secret, err_secret
    assert "exists in project" not in err_secret, err_secret


def test_search_no_matches_names_project(env):
    raw = _dispatch(
        env["reg"], "collective_search",
        {"query": "ZZZZNOMATCHZZZZ", "project": "collective"},
    )
    assert "no matches" in raw and "collective" in raw, raw


def test_path_action_across_projects_refused(env):
    raw = _dispatch(
        env["reg"], "unimatrix_explore",
        {"action": "path", "path": COLLECTIVE_X, "target": BANANA_B},
    )
    err = _error(raw)
    # Banana target is not in the path-derived collective graph.
    assert "collective" in err or "bananaos" in err, err
    assert "error" in raw, raw


def test_client_context_invalid_project_raises(env):
    with pytest.raises(ValueError, match="invalid project"):
        env["client"].context("Unique collective token QUOKKA_SCOPE_1", project="../etc")
