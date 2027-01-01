"""Drone file tools against a path that changes between the check and the
open (audit finding C-4), and the result file's temporary name (C-10).

Two drones of one mission can share a workspace: one drone's sandboxed shell
can swap a directory for a symbolic link to somewhere outside while another
drone's host-side file tool runs. The tools check the real path first; the
tests make the swap happen deterministically right after that check (a hook
on DroneContext.resolve) instead of racing. On e37f59d every tool then
followed the fresh link out of the workspace. Host tests, no sandbox needed."""
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from harness import drone as D  # noqa: E402
from harness.memory import load_brain_module  # noqa: E402
from harness.tools import ToolRegistry  # noqa: E402

B = load_brain_module()
SECRET = "HOST-ONLY-CONTENT-outside-the-workspace"


@pytest.fixture
def race(tmp_path):
    work = tmp_path / "work"
    (work / "d").mkdir(parents=True)
    (work / "d" / "notes.txt").write_text("workspace notes\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.txt").write_text(SECRET + "\n")
    (outside / "host-only-entry").write_text("x")
    ctx = D.DroneContext(B, work, "builder", None, None)
    reg = ToolRegistry()
    D.register_drone_tools(reg, ctx)
    checked = ctx.resolve
    swaps = []
    plan = {"swap_at": 1, "restore_at": None}  # which check (1st, 2nd, ...) the other drone acts after
    calls = []

    def swap_after_check(raw, **kw):
        calls.append(raw)
        d = work / "d"
        if len(calls) == plan["restore_at"] and d.is_symlink():  # swapped back before this check
            d.unlink()
            (work / "d.real").rename(d)
        real = checked(raw, **kw)
        if len(calls) == plan["swap_at"] and d.is_dir() and not d.is_symlink():
            d.rename(work / "d.real")  # what the other drone's shell does, in one step
            d.symlink_to(outside)
            swaps.append(raw)
        return real

    ctx.resolve = swap_after_check
    return {"work": work, "outside": outside, "reg": reg, "ctx": ctx, "swaps": swaps, "plan": plan}


def call(race, tool, **args):
    return race["reg"].dispatch(tool, args)


def test_read_file_does_not_follow_a_link_swapped_in_after_the_check(race):
    out = call(race, "read_file", path="d/notes.txt")
    assert race["swaps"], "the hook did not run"
    assert SECRET not in out, out
    assert "error" in json.loads(out)


def test_write_file_does_not_land_outside_after_the_check(race):
    out = call(race, "write_file", path="d/new.txt", content="written by a drone\n")
    assert race["swaps"]
    assert not (race["outside"] / "new.txt").exists(), out
    assert not [p for p in race["outside"].iterdir() if p.name.startswith(".drone-")], "temp file left outside"
    assert "error" in json.loads(out)


def test_write_file_creating_directories_does_not_land_outside(race):
    out = call(race, "write_file", path="d/sub/new.txt", content="written by a drone\n")
    assert race["swaps"]
    assert not (race["outside"] / "sub").exists(), out


def test_replace_in_file_does_not_copy_an_outside_file_into_the_workspace(race):
    """Swapped after the check for the read, swapped back before the write:
    the outside file's text must not come back into the workspace."""
    (race["outside"] / "notes.txt").write_text(SECRET + " old\n")
    (race["work"] / "d" / "notes.txt").write_text("workspace old\n")
    race["plan"].update(swap_at=1, restore_at=2)
    out = call(race, "replace_in_file", path="d/notes.txt", old="old", new="new")
    assert race["swaps"]
    d = race["work"] / ("d.real" if (race["work"] / "d").is_symlink() else "d")  # the workspace's own directory
    assert SECRET not in (d / "notes.txt").read_text(), out
    assert (race["outside"] / "notes.txt").read_text() == SECRET + " old\n"


def test_list_dir_does_not_list_outside_after_the_check(race):
    out = call(race, "list_dir", path="d")
    assert race["swaps"]
    assert "host-only-entry" not in out, out


def test_search_text_does_not_read_outside_after_the_check(race):
    race["plan"]["swap_at"] = 2  # after the check of the file itself, not of the search root
    out = call(race, "search_text", pattern="HOST-ONLY", path="d")
    assert race["swaps"]
    assert SECRET not in out, out


def test_file_tools_still_work_without_a_race(tmp_path):
    work = tmp_path / "work"
    (work / "docs").mkdir(parents=True)
    (work / "docs" / "real.md").write_text("alpha\n")
    (work / "link.md").symlink_to(work / "docs" / "real.md")  # a link inside the workspace stays usable
    ctx = D.DroneContext(B, work, "builder", None, None)
    reg = ToolRegistry()
    D.register_drone_tools(reg, ctx)
    assert "1: alpha" in reg.dispatch("read_file", {"path": "link.md"})
    assert json.loads(reg.dispatch("write_file", {"path": "new/deep/f.txt", "content": "beta\n"}))["written"]
    assert (work / "new" / "deep" / "f.txt").read_text() == "beta\n"
    assert json.loads(reg.dispatch("replace_in_file", {"path": "link.md", "old": "alpha", "new": "gamma"}))
    assert (work / "docs" / "real.md").read_text() == "gamma\n" and (work / "link.md").is_symlink()
    assert json.loads(reg.dispatch("list_dir", {"path": "."}))["entries"] == ["docs/", "link.md", "new/"]
    assert "docs/real.md:1: gamma" in reg.dispatch("search_text", {"pattern": "gam+a"})
    assert "not a file" in reg.dispatch("read_file", {"path": "docs"})
    assert "not a directory" in reg.dispatch("list_dir", {"path": "link.md"})
    assert not [p for p in work.rglob(".drone-*")]


def test_write_result_does_not_follow_a_planted_link(tmp_path):
    """The Queen's result file lies in a shared temp directory; its `.tmp`
    sibling's name was predictable, and a link planted there was followed."""
    result = tmp_path / "borg-result-x.json"
    result.write_text("")
    victim = tmp_path / "victim.txt"
    victim.write_text("operator file\n")
    (tmp_path / "borg-result-x.json.tmp").symlink_to(victim)
    D.write_result(str(result), {"summary": "done"})
    assert victim.read_text() == "operator file\n"
    assert json.loads(result.read_text()) == {"summary": "done"}
    assert not result.is_symlink()
