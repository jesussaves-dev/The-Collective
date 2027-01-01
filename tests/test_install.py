"""Tests for install.sh.

OMP is faked: a small Python script stands in for `omp` (plugin
link/list/uninstall and config path/get/set over a disposable HOME), with
the same shapes the installer relies on (plugin list --json entries with
a path, config get --json with a value list, plugin link creating a
node_modules/<name> symlink). The checkout under test is a copy of this
repository in a temp dir, so the real bin/brain and bin/unimatrix version
output is exercised. Nothing touches the real HOME or ~/.omp.
"""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

FAKE_OMP = r'''#!/usr/bin/env python3
import json, os, shutil, sys
from pathlib import Path

HOME = Path(os.environ["HOME"])
AGENT = HOME / ".omp" / "agent"
PLUGINS = HOME / ".omp" / "plugins"
CONFIG = AGENT / "config.yml"


def read_config(path=None):
    path = CONFIG if path is None else path
    sections = {}
    order = []
    current = None
    if path.is_file():
        for line in path.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith("- "):
                if current:
                    sections.setdefault(current, []).append(stripped[2:].strip())
            elif stripped.endswith(":") and not line.startswith((" ", "\t")):
                current = stripped[:-1].strip()
                if current not in sections:
                    sections[current] = []
                    order.append(current)
    return order, sections


def effective_sections():
    # Mirrors omp: a project .omp/config.yml in cwd replaces the global
    # value for that key on reads; writes still go to the global file.
    _, sections = read_config()
    proj = Path.cwd() / ".omp" / "config.yml"
    if proj.is_file():
        _, proj_sections = read_config(proj)
        sections.update(proj_sections)
    return sections


def write_config(order, sections):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for key in order:
        lines.append(key + ":")
        for value in sections.get(key, []):
            lines.append("  - " + value)
    CONFIG.write_text("\n".join(lines) + ("\n" if lines else ""))


def plugin_entries():
    root = PLUGINS / "node_modules"
    entries = []
    if root.is_dir():
        for entry in sorted(root.iterdir()):
            pkg = entry / "package.json"
            name, version = entry.name, "0.0.0"
            try:
                data = json.loads(pkg.read_text())
                name = data.get("name", name)
                version = str(data.get("version", version))
            except Exception:
                pass
            entries.append({"name": name, "version": version, "path": str(entry)})
    return entries


def main(argv):
    if len(argv) < 2:
        print("fake omp: no command", file=sys.stderr)
        return 2
    cmd = argv[1:]
    if cmd[0] == "config" and len(cmd) >= 2:
        action = cmd[1]
        if action == "path":
            print(AGENT)
            return 0
        if action == "get" and len(cmd) >= 3:
            if os.environ.get("FAKE_OMP_FAIL_CONFIG_GET") == "1":
                print("fake omp: config get failed (forced)", file=sys.stderr)
                return 1
            if os.environ.get("FAKE_OMP_GARBAGE_CONFIG_GET") == "1":
                print("not json {{{")
                return 0
            key = cmd[2]
            sections = effective_sections()
            value = sections.get(key, [])
            if "--json" in cmd:
                print(json.dumps({"key": key, "value": value}))
            else:
                print(json.dumps(value))
            return 0
        if action == "set" and len(cmd) >= 4:
            if os.environ.get("FAKE_OMP_FAIL_CONFIG_SET") == "1":
                print("fake omp: config set failed (forced)", file=sys.stderr)
                return 1
            key, raw = cmd[2], cmd[3]
            try:
                value = json.loads(raw)
            except Exception:
                print("fake omp: bad value", file=sys.stderr)
                return 1
            order, sections = read_config()
            if key not in sections:
                order.append(key)
            sections[key] = [str(v) for v in value]
            write_config(order, sections)
            print("Set %s = %s" % (key, raw))
            return 0
        print("fake omp: unsupported config", file=sys.stderr)
        return 2
    if cmd[0] == "plugin" and len(cmd) >= 2:
        action = cmd[1]
        args = [a for a in cmd[2:] if not a.startswith("--")]
        if action == "link":
            if os.environ.get("FAKE_OMP_FAIL_LINK") == "1":
                print("fake omp: link failed (forced)", file=sys.stderr)
                return 1
            target = Path(args[0]).resolve()
            pkg = target / "package.json"
            name = json.loads(pkg.read_text())["name"]
            if "--dry-run" in cmd:
                print(json.dumps({"dryRun": True, "action": "link", "path": str(target)}))
                return 0
            dest_root = PLUGINS / "node_modules"
            dest_root.mkdir(parents=True, exist_ok=True)
            dest = dest_root / name
            if dest.is_symlink() or dest.exists():
                if dest.is_dir() and not dest.is_symlink():
                    shutil.rmtree(dest)
                else:
                    dest.unlink()
            dest.symlink_to(target, target_is_directory=True)
            print("Linked %s from %s" % (name, target))
            return 0
        if action == "list":
            if os.environ.get("FAKE_OMP_FAIL_PLUGIN_LIST") == "1":
                print("fake omp: plugin list failed (forced)", file=sys.stderr)
                return 1
            if os.environ.get("FAKE_OMP_GARBAGE_PLUGIN_LIST") == "1":
                print("not json {{{")
                return 0
            print(json.dumps({"npm": plugin_entries(), "marketplace": []}))
            return 0
        if action == "uninstall":
            if os.environ.get("FAKE_OMP_FAIL_PLUGIN_UNINSTALL") == "1":
                print("fake omp: plugin uninstall failed (forced)", file=sys.stderr)
                return 1
            dest = PLUGINS / "node_modules" / args[0]
            if not (dest.is_symlink() or dest.exists()):
                print("fake omp: not installed", file=sys.stderr)
                return 1
            if dest.is_dir() and not dest.is_symlink():
                shutil.rmtree(dest)
            else:
                dest.unlink()
            print("Uninstalled %s" % args[0])
            return 0
        print("fake omp: unsupported plugin action", file=sys.stderr)
        return 2
    print("fake omp: unsupported command %r" % (cmd,), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
'''


def make_checkout(dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        REPO,
        dest,
        ignore=shutil.ignore_patterns(
            ".git", "__pycache__", "index", ".unimatrix", ".pytest_cache"
        ),
    )
    return dest


def make_fake_omp(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    script = dest / "omp"
    script.write_text(FAKE_OMP)
    script.chmod(0o755)
    return dest


@pytest.fixture()
def workspace(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    fakebin = make_fake_omp(tmp_path / "fakebin")
    checkout = make_checkout(tmp_path / "checkout")
    return {"root": tmp_path, "home": home, "fakebin": fakebin, "checkout": checkout}


def host_clean_path():
    # PATH without the host's own ~/.local/bin (which may hold another
    # checkout's brain/unimatrix links): tests must not see those.
    host_bin = Path.home() / ".local" / "bin"
    parts = []
    for part in os.environ.get("PATH", "").split(os.pathsep):
        if part and Path(part) != host_bin:
            parts.append(part)
    return os.pathsep.join(parts)


def make_env(ws, **extra):
    env = dict(os.environ)
    for key in (
        "UNIMATRIX_ROOT", "COLLECTIVE_ROOT", "UNIMATRIX_VAULT", "COLLECTIVE_VAULT",
        "UNIMATRIX_DB", "COLLECTIVE_DB", "BORG_SWARM_DIR", "BRAIN_BIN",
        "BORG_PYTHON",
        "FAKE_OMP_FAIL_LINK", "FAKE_OMP_FAIL_CONFIG_GET",
        "FAKE_OMP_FAIL_CONFIG_SET", "FAKE_OMP_FAIL_PLUGIN_LIST",
        "FAKE_OMP_FAIL_PLUGIN_UNINSTALL", "FAKE_OMP_GARBAGE_CONFIG_GET",
        "FAKE_OMP_GARBAGE_PLUGIN_LIST",
    ):
        env.pop(key, None)
    env.update(
        HOME=str(ws["home"]),
        PATH=str(ws["fakebin"]) + os.pathsep + host_clean_path(),
        BRAIN_NO_METRICS="1",
        XDG_CONFIG_HOME=str(ws["home"] / ".config"),
        XDG_DATA_HOME=str(ws["home"] / ".local" / "share"),
    )
    env.update(extra)
    return env


def run_install(ws, checkout, *args, extra_env=None):
    env = make_env(ws, **(extra_env or {}))
    return subprocess.run(
        ["sh", str(checkout / "install.sh"), *args],
        cwd=str(checkout),
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )


def combined(result):
    return result.stdout + result.stderr


def snapshot(root: Path):
    result = {}
    if not root.exists():
        return result
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if path.is_symlink():
            result[rel] = ("link", os.readlink(path))
        elif path.is_dir():
            result[rel] = ("dir",)
        elif path.is_file():
            result[rel] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
    return result


def installed_paths(ws, checkout):
    home = ws["home"]
    return {
        "brain": home / ".local" / "bin" / "brain",
        "unimatrix": home / ".local" / "bin" / "unimatrix",
        "plugin": home / ".omp" / "plugins" / "node_modules" / "the-collective",
        "skill": home / ".omp" / "agent" / "skills" / "second-brain",
        "checkout": checkout,
    }


def test_fresh_install_then_check(workspace):
    ws = workspace
    checkout = ws["checkout"]
    result = run_install(ws, checkout)
    assert result.returncode == 0, result.stdout + result.stderr

    paths = installed_paths(ws, checkout)
    for name in ("brain", "unimatrix"):
        link = paths[name]
        assert link.is_symlink(), name
        assert os.path.realpath(link) == os.path.realpath(checkout / "bin" / name)
    assert os.path.realpath(paths["plugin"]) == os.path.realpath(checkout / "omp-extension")
    assert os.path.realpath(paths["skill"]) == os.path.realpath(checkout / "skills" / "second-brain")

    version = subprocess.run(
        [str(paths["brain"]), "version", "--json"],
        env=make_env(ws), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
    )
    assert version.returncode == 0, version.stderr
    payload = json.loads(version.stdout)
    assert payload["root"] == os.path.realpath(checkout)
    assert payload["vault"] == os.path.join(os.path.realpath(checkout), "vault")

    check = run_install(ws, checkout, "--check")
    assert check.returncode == 0, check.stdout + check.stderr
    assert "root=" in check.stdout


def test_second_run_is_idempotent(workspace):
    ws = workspace
    checkout = ws["checkout"]
    first = run_install(ws, checkout)
    assert first.returncode == 0, first.stdout + first.stderr
    before = snapshot(ws["home"])

    second = run_install(ws, checkout)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "already" in second.stdout
    assert snapshot(ws["home"]) == before

    check = run_install(ws, checkout, "--check")
    assert check.returncode == 0, check.stdout + check.stderr


def test_bin_conflict_refused_and_nothing_changed(workspace):
    ws = workspace
    checkout = ws["checkout"]
    bindir = ws["home"] / ".local" / "bin"
    bindir.mkdir(parents=True)
    foreign = bindir / "brain"
    foreign.write_text("foreign brain\n")
    before = snapshot(ws["home"])

    result = run_install(ws, checkout)
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert str(foreign) in combined
    assert snapshot(ws["home"]) == before
    assert foreign.read_text() == "foreign brain\n"
    assert not (bindir / "unimatrix").exists()
    assert not (ws["home"] / ".omp" / "plugins" / "node_modules" / "the-collective").exists()


def test_omp_other_checkout_refused_then_replace(workspace):
    ws = workspace
    checkout = ws["checkout"]
    other = make_checkout(ws["root"] / "other-checkout")

    first = run_install(ws, other)
    assert first.returncode == 0, first.stdout + first.stderr
    plugin = ws["home"] / ".omp" / "plugins" / "node_modules" / "the-collective"
    assert os.path.realpath(plugin) == os.path.realpath(other / "omp-extension")

    # Remove the other checkout's bin links and skill link so neither
    # bin conflicts nor the skill conflict can mask omp extension
    # conflict detection: the plugin registration alone must refuse.
    bindir = ws["home"] / ".local" / "bin"
    for name in ("brain", "unimatrix"):
        (bindir / name).unlink()
    skill = ws["home"] / ".omp" / "agent" / "skills" / "second-brain"
    skill.unlink()

    refused = run_install(ws, checkout)
    assert refused.returncode != 0
    assert str(other) in refused.stdout + refused.stderr
    # Still pointing at the other checkout, nothing switched.
    assert os.path.realpath(plugin) == os.path.realpath(other / "omp-extension")

    replaced = run_install(ws, checkout, "--replace")
    assert replaced.returncode == 0, replaced.stdout + replaced.stderr
    assert str(other) in replaced.stdout + replaced.stderr  # undo info names it
    assert os.path.realpath(plugin) == os.path.realpath(checkout / "omp-extension")

    check = run_install(ws, checkout, "--check")
    assert check.returncode == 0, check.stdout + check.stderr


def test_replace_moves_foreign_file_aside(workspace):
    ws = workspace
    checkout = ws["checkout"]
    bindir = ws["home"] / ".local" / "bin"
    bindir.mkdir(parents=True)
    foreign = bindir / "brain"
    foreign.write_text("foreign brain\n")

    result = run_install(ws, checkout, "--replace")
    assert result.returncode == 0, result.stdout + result.stderr
    backup = bindir / "brain.collective-backup"
    assert backup.read_text() == "foreign brain\n"
    assert "undo" in result.stdout + result.stderr
    assert os.path.realpath(foreign) == os.path.realpath(checkout / "bin" / "brain")

    check = run_install(ws, checkout, "--check")
    assert check.returncode == 0, check.stdout + check.stderr


def test_dry_run_writes_nothing(workspace):
    ws = workspace
    checkout = ws["checkout"]
    before_home = snapshot(ws["home"])
    before_checkout = snapshot(checkout)

    result = run_install(ws, checkout, "--dry-run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "dry-run:" in result.stdout
    assert snapshot(ws["home"]) == before_home
    assert snapshot(checkout) == before_checkout


def test_uninstall_removes_links_but_keeps_vault_and_index(workspace):
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(ws, checkout)
    assert install.returncode == 0, install.stdout + install.stderr

    note = checkout / "vault" / "keep-me.md"
    note.write_text("# keep me\n")
    mission = checkout / "index" / "swarms" / "keep.json"
    mission.parent.mkdir(parents=True)
    mission.write_text("{}\n")

    result = run_install(ws, checkout, "--uninstall")
    assert result.returncode == 0, result.stdout + result.stderr

    paths = installed_paths(ws, checkout)
    for name in ("brain", "unimatrix", "plugin", "skill"):
        assert not paths[name].exists() and not paths[name].is_symlink(), name
    assert note.read_text() == "# keep me\n"
    assert mission.read_text() == "{}\n"

    check = run_install(ws, checkout, "--check")
    assert check.returncode != 0


def test_paths_with_spaces(workspace):
    ws = workspace
    spaced_home = ws["root"] / "home with spaces"
    spaced_home.mkdir()
    ws2 = dict(ws, home=spaced_home)
    checkout = make_checkout(ws["root"] / "checkout with spaces")
    bin_dir = spaced_home / "bin dir with spaces"

    result = run_install(ws2, checkout, "--bin-dir", str(bin_dir))
    assert result.returncode == 0, result.stdout + result.stderr
    assert os.path.realpath(bin_dir / "brain") == os.path.realpath(checkout / "bin" / "brain")
    plugin = spaced_home / ".omp" / "plugins" / "node_modules" / "the-collective"
    assert os.path.realpath(plugin) == os.path.realpath(checkout / "omp-extension")

    check = run_install(ws2, checkout, "--check", "--bin-dir", str(bin_dir))
    assert check.returncode == 0, check.stdout + check.stderr


def test_check_detects_mismatch(workspace):
    ws = workspace
    checkout = ws["checkout"]
    other = make_checkout(ws["root"] / "other-checkout")
    install = run_install(ws, checkout)
    assert install.returncode == 0, install.stdout + install.stderr

    ok_check = run_install(ws, checkout, "--check")
    assert ok_check.returncode == 0, ok_check.stdout + ok_check.stderr

    link = ws["home"] / ".local" / "bin" / "unimatrix"
    link.unlink()
    link.symlink_to(other / "bin" / "unimatrix")

    bad_check = run_install(ws, checkout, "--check")
    assert bad_check.returncode != 0
    combined = bad_check.stdout + bad_check.stderr
    assert "unimatrix" in combined
    assert "mismatch" in combined


def test_standalone_install_skips_omp(workspace):
    ws = workspace
    checkout = ws["checkout"]
    result = run_install(ws, checkout, "--standalone")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (ws["home"] / ".omp" / "plugins" / "node_modules" / "the-collective").exists()

    check = run_install(ws, checkout, "--standalone", "--check")
    assert check.returncode == 0, check.stdout + check.stderr

    all_check = run_install(ws, checkout, "--check")
    assert all_check.returncode != 0


def test_extensions_setting_fallback_when_plugin_link_fails(workspace):
    ws = workspace
    checkout = ws["checkout"]
    # Existing user extensions entries must survive the fallback install
    # (and its uninstall), not be wiped by the config set.
    config = ws["home"] / ".omp" / "agent" / "config.yml"
    config.parent.mkdir(parents=True)
    config.write_text("extensions:\n  - /user/one.ts\n  - /user/two.ts\n")
    result = run_install(
        ws, checkout, "--omp", extra_env={"FAKE_OMP_FAIL_LINK": "1"}
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert str(checkout / "omp-extension" / "second-brain.ts") in config.read_text()
    assert "/user/one.ts" in config.read_text()
    assert "/user/two.ts" in config.read_text()

    check = run_install(
        ws, checkout, "--omp", "--check", extra_env={"FAKE_OMP_FAIL_LINK": "1"}
    )
    assert check.returncode == 0, check.stdout + check.stderr

    removed = run_install(
        ws, checkout, "--omp", "--uninstall", extra_env={"FAKE_OMP_FAIL_LINK": "1"}
    )
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert str(checkout / "omp-extension" / "second-brain.ts") not in config.read_text()
    assert "/user/one.ts" in config.read_text()
    assert "/user/two.ts" in config.read_text()


NO_OMP_PATH = "/usr/bin:/bin"


def test_failing_or_garbage_omp_queries_abort_install_before_changes(workspace):
    # H1: a failing/unparsable omp config get / plugin list is never an
    # empty registration: install stops (exit 1, naming the command)
    # before changing anything, and user entries are not wiped.
    ws = workspace
    checkout = ws["checkout"]
    config = ws["home"] / ".omp" / "agent" / "config.yml"
    config.parent.mkdir(parents=True)
    config.write_text("extensions:\n  - /user/one.ts\n")
    before = snapshot(ws["home"])

    cases = [
        ({"FAKE_OMP_FAIL_CONFIG_GET": "1"}, "omp config get extensions"),
        ({"FAKE_OMP_GARBAGE_CONFIG_GET": "1"}, "unparsable"),
        ({"FAKE_OMP_FAIL_PLUGIN_LIST": "1"}, "omp plugin list"),
        ({"FAKE_OMP_GARBAGE_PLUGIN_LIST": "1"}, "unparsable"),
    ]
    for env_extra, needle in cases:
        result = run_install(ws, checkout, extra_env=env_extra)
        assert result.returncode == 1, combined(result)
        assert needle in combined(result), combined(result)
        assert snapshot(ws["home"]) == before


def test_omp_query_failure_aborts_uninstall_before_changes(workspace):
    # H1 for uninstall: nothing is removed when the registration state
    # cannot be queried.
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(ws, checkout)
    assert install.returncode == 0, combined(install)
    before = snapshot(ws["home"])

    result = run_install(
        ws, checkout, "--uninstall", extra_env={"FAKE_OMP_FAIL_CONFIG_GET": "1"}
    )
    assert result.returncode == 1, combined(result)
    assert "omp config get" in combined(result)
    assert snapshot(ws["home"]) == before


def test_plugin_uninstall_failure_is_reported_not_ok(workspace):
    # M1: failed plugin uninstall -> no ok line, nonzero, names what is left.
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(ws, checkout)
    assert install.returncode == 0, combined(install)
    plugin = ws["home"] / ".omp" / "plugins" / "node_modules" / "the-collective"

    result = run_install(
        ws, checkout, "--uninstall",
        extra_env={"FAKE_OMP_FAIL_PLUGIN_UNINSTALL": "1"},
    )
    assert result.returncode == 1, combined(result)
    assert "unlinked" not in result.stdout
    assert "still registered" in combined(result)
    assert "the-collective" in combined(result)
    assert os.path.realpath(plugin) == os.path.realpath(checkout / "omp-extension")


def test_config_set_failure_on_uninstall_is_reported_not_ok(workspace):
    # M1: failed config set during uninstall -> entry left, named, nonzero.
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(
        ws, checkout, "--omp", extra_env={"FAKE_OMP_FAIL_LINK": "1"}
    )
    assert install.returncode == 0, combined(install)
    config = ws["home"] / ".omp" / "agent" / "config.yml"
    assert str(checkout / "omp-extension" / "second-brain.ts") in config.read_text()

    result = run_install(
        ws, checkout, "--omp", "--uninstall",
        extra_env={"FAKE_OMP_FAIL_CONFIG_SET": "1"},
    )
    assert result.returncode == 1, combined(result)
    assert "removed entry from omp extensions" not in result.stdout
    assert "still present" in combined(result)
    assert str(checkout / "omp-extension" / "second-brain.ts") in config.read_text()


def test_uninstall_without_omp_removes_filesystem_links_and_says_unchecked(workspace):
    # M1: no omp on PATH: our filesystem links are removed and the
    # unchecked registration is said clearly; exit 1 in --omp mode and
    # in --all when the agent dir exists, exit 0 in --all when it does not.
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(ws, checkout)
    assert install.returncode == 0, combined(install)
    paths = installed_paths(ws, checkout)

    omp_only = run_install(
        ws, checkout, "--omp", "--uninstall", extra_env={"PATH": NO_OMP_PATH}
    )
    assert omp_only.returncode == 1, combined(omp_only)
    assert "OMP registration was not checked" in combined(omp_only)
    assert not paths["skill"].exists() and not paths["skill"].is_symlink()
    assert not paths["plugin"].exists() and not paths["plugin"].is_symlink()
    # --omp mode does not touch the bin links.
    assert paths["brain"].is_symlink()

    all_mode = run_install(ws, checkout, "--uninstall", extra_env={"PATH": NO_OMP_PATH})
    assert all_mode.returncode == 1, combined(all_mode)  # agent dir exists
    assert not paths["brain"].exists() and not paths["brain"].is_symlink()

    # Fresh home with no agent dir at all: --all without omp exits 0.
    ws2_home = ws["root"] / "home2"
    ws2_home.mkdir()
    ws2 = dict(ws, home=ws2_home)
    standalone = run_install(ws2, checkout, "--standalone")
    assert standalone.returncode == 0, combined(standalone)
    assert not (ws2_home / ".omp" / "agent").exists()
    clean = run_install(ws2, checkout, "--uninstall", extra_env={"PATH": NO_OMP_PATH})
    assert clean.returncode == 0, combined(clean)
    assert not (ws2_home / ".local" / "bin" / "brain").is_symlink()


def test_unwritable_destinations_refused_before_any_registration(workspace):
    # M2: bin dir is a regular file / not writable -> refused in
    # preflight, before omp registration is touched.
    ws = workspace
    checkout = ws["checkout"]
    plugin = ws["home"] / ".omp" / "plugins" / "node_modules" / "the-collective"

    binfile = ws["home"] / "binfile"
    binfile.write_text("not a dir\n")
    by_file = run_install(ws, checkout, "--bin-dir", str(binfile))
    assert by_file.returncode == 1, combined(by_file)
    assert "not a directory" in combined(by_file)
    assert not plugin.exists()
    assert binfile.read_text() == "not a dir\n"

    readonly = ws["home"] / "readonly-bin"
    readonly.mkdir()
    readonly.chmod(0o555)
    try:
        by_perm = run_install(ws, checkout, "--bin-dir", str(readonly))
    finally:
        readonly.chmod(0o755)
    assert by_perm.returncode == 1, combined(by_perm)
    assert "not writable" in combined(by_perm)
    assert not plugin.exists()
    assert list(readonly.iterdir()) == []


def test_later_failure_lists_steps_done_and_says_rerun_is_safe(workspace):
    # M2: bins go first; when the omp fallback then fails, the completed
    # steps are listed exactly and re-running/--uninstall is said safe.
    ws = workspace
    checkout = ws["checkout"]
    result = run_install(
        ws, checkout,
        extra_env={"FAKE_OMP_FAIL_LINK": "1", "FAKE_OMP_FAIL_CONFIG_SET": "1"},
    )
    assert result.returncode == 1, combined(result)
    assert "steps already completed" in combined(result)
    assert "re-running" in combined(result).lower()
    bindir = ws["home"] / ".local" / "bin"
    assert os.path.realpath(bindir / "brain") == os.path.realpath(checkout / "bin" / "brain")
    assert str(bindir / "brain") in combined(result)


def test_check_detects_nonabsolute_env_and_path_shadowing(workspace):
    # M3 + M4: relative/literal-~ overrides and a shadowing brain on
    # PATH fail --check; a PATH lacking the bin dir stays a warning.
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(ws, checkout)
    assert install.returncode == 0, combined(install)

    tilde = run_install(
        ws, checkout, "--check", extra_env={"UNIMATRIX_ROOT": "~/data"}
    )
    assert tilde.returncode != 0, combined(tilde)
    assert "UNIMATRIX_ROOT" in combined(tilde)
    assert "non-absolute" in combined(tilde)

    relative = run_install(
        ws, checkout, "--check", extra_env={"BORG_SWARM_DIR": "relative/swarms"}
    )
    assert relative.returncode != 0, combined(relative)
    assert "BORG_SWARM_DIR" in combined(relative)
    assert "non-absolute" in combined(relative)

    shadowbin = ws["root"] / "shadowbin"
    shadowbin.mkdir()
    shadow = shadowbin / "brain"
    shadow.write_text("#!/bin/sh\necho shadow\n")
    shadow.chmod(0o755)
    # The bin dir is NOT on PATH here: a brain found by name that
    # resolves elsewhere must still fail the check (no bin-dir guard).
    shadowed = run_install(
        ws, checkout, "--check",
        extra_env={"PATH": str(shadowbin) + os.pathsep + str(ws["fakebin"]) + os.pathsep + NO_OMP_PATH},
    )
    assert shadowed.returncode != 0, combined(shadowed)
    assert "shadows" in combined(shadowed)

    # Bin dir not on PATH (and nothing else named brain/unimatrix found):
    # warning only, check still passes.
    no_bindir = run_install(
        ws, checkout, "--check",
        extra_env={"PATH": str(ws["fakebin"]) + os.pathsep + NO_OMP_PATH},
    )
    assert no_bindir.returncode == 0, combined(no_bindir)


def test_check_writes_nothing_including_checkout(workspace):
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(ws, checkout)
    assert install.returncode == 0, combined(install)
    before_home = snapshot(ws["home"])
    before_checkout = snapshot(checkout)

    check = run_install(ws, checkout, "--check")
    assert check.returncode == 0, combined(check)
    assert snapshot(ws["home"]) == before_home
    assert snapshot(checkout) == before_checkout
    assert not (checkout / "brain" / "__pycache__").exists()


def test_dry_runs_print_only_real_actions_and_write_nothing(workspace):
    # LOW: install dry-run prints only the plugin link (no fallback
    # config set); uninstall/replace dry-runs print their planned omp
    # actions with no ok claims, and write nothing anywhere.
    ws = workspace
    checkout = ws["checkout"]
    before_home = snapshot(ws["home"])
    before_checkout = snapshot(checkout)

    dry_install = run_install(ws, checkout, "--dry-run")
    assert dry_install.returncode == 0, combined(dry_install)
    assert "omp plugin link" in dry_install.stdout
    assert "config set" not in dry_install.stdout
    assert snapshot(ws["home"]) == before_home
    assert snapshot(checkout) == before_checkout

    install = run_install(ws, checkout)
    assert install.returncode == 0, combined(install)
    plugin = ws["home"] / ".omp" / "plugins" / "node_modules" / "the-collective"
    before_home = snapshot(ws["home"])
    before_checkout = snapshot(checkout)

    dry_uninstall = run_install(ws, checkout, "--uninstall", "--dry-run")
    assert dry_uninstall.returncode == 0, combined(dry_uninstall)
    assert "omp plugin uninstall" in dry_uninstall.stdout
    assert "unlinked" not in dry_uninstall.stdout
    assert snapshot(ws["home"]) == before_home
    assert snapshot(checkout) == before_checkout
    assert plugin.is_symlink()

    other = make_checkout(ws["root"] / "other-checkout")
    before_other = snapshot(other)
    dry_replace = run_install(ws, other, "--replace", "--dry-run")
    assert dry_replace.returncode == 0, combined(dry_replace)
    assert snapshot(ws["home"]) == before_home
    assert snapshot(other) == before_other
    assert os.path.realpath(plugin) == os.path.realpath(checkout / "omp-extension")


def test_bin_dir_refusals(workspace):
    # LOW: empty --bin-dir '' is exit 2; the checkout's own bin/ is
    # refused even with --replace (real bin/brain is never moved aside).
    ws = workspace
    checkout = ws["checkout"]
    before = snapshot(ws["home"])

    empty = run_install(ws, checkout, "--bin-dir", "")
    assert empty.returncode == 2, combined(empty)
    assert snapshot(ws["home"]) == before

    own_bin = run_install(ws, checkout, "--bin-dir", str(checkout / "bin"))
    assert own_bin.returncode == 2, combined(own_bin)
    own_bin_replace = run_install(
        ws, checkout, "--replace", "--bin-dir", str(checkout / "bin")
    )
    assert own_bin_replace.returncode == 2, combined(own_bin_replace)
    assert (checkout / "bin" / "brain").is_file()
    assert not (checkout / "bin" / "brain").is_symlink()
    assert not list((checkout / "bin").glob("*.collective-backup*"))
    assert snapshot(ws["home"]) == before


def test_replace_handles_several_foreign_checkouts(workspace):
    # LOW: --replace removes every foreign checkout's registration
    # (plugin, extensions entry, extensions-dir link), not just one.
    ws = workspace
    checkout = ws["checkout"]
    other1 = make_checkout(ws["root"] / "other1")
    other2 = make_checkout(ws["root"] / "other2")
    other3 = make_checkout(ws["root"] / "other3")

    first = run_install(ws, other1)
    assert first.returncode == 0, combined(first)

    config = ws["home"] / ".omp" / "agent" / "config.yml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        "extensions:\n"
        "  - /user/keep.ts\n"
        f"  - {other2}/omp-extension/second-brain.ts\n"
    )
    ext_dir = ws["home"] / ".omp" / "agent" / "extensions"
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "other3-link").symlink_to(other3 / "omp-extension", target_is_directory=True)

    replaced = run_install(ws, checkout, "--replace")
    assert replaced.returncode == 0, combined(replaced)
    plugin = ws["home"] / ".omp" / "plugins" / "node_modules" / "the-collective"
    assert os.path.realpath(plugin) == os.path.realpath(checkout / "omp-extension")
    text = config.read_text()
    assert "/user/keep.ts" in text
    assert str(other1) not in text
    assert str(other2) not in text
    assert not (ext_dir / "other3-link").exists()
    assert not (ext_dir / "other3-link").is_symlink()

    check = run_install(ws, checkout, "--check")
    assert check.returncode == 0, combined(check)


def test_uninstall_leaves_other_checkouts_links_alone(workspace):
    ws = workspace
    checkout = ws["checkout"]
    other = make_checkout(ws["root"] / "other-checkout")
    first = run_install(ws, other)
    assert first.returncode == 0, combined(first)

    result = run_install(ws, checkout, "--uninstall")
    assert result.returncode == 0, combined(result)
    paths = installed_paths(ws, other)
    for name in ("brain", "unimatrix", "plugin", "skill"):
        assert paths[name].exists() or paths[name].is_symlink(), name
    assert os.path.realpath(paths["plugin"]) == os.path.realpath(other / "omp-extension")
    assert os.path.realpath(paths["brain"]) == os.path.realpath(other / "bin" / "brain")


def test_check_success_text_says_only_what_was_checked(workspace):
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(ws, checkout, "--standalone")
    assert install.returncode == 0, combined(install)

    standalone_check = run_install(ws, checkout, "--standalone", "--check")
    assert standalone_check.returncode == 0, combined(standalone_check)
    assert "was not checked" in combined(standalone_check)
    assert "resolve the same root" not in combined(standalone_check)

    full = run_install(ws, checkout)
    assert full.returncode == 0, combined(full)
    omp_check = run_install(ws, checkout, "--omp", "--check")
    assert omp_check.returncode == 0, combined(omp_check)
    assert "was not checked" in combined(omp_check) or "were not checked" in combined(omp_check)
    assert "resolve the same root" not in combined(omp_check)


def test_preflight_uses_brain_interpreter_not_path_python3(workspace):
    # bin/brain ignores PATH python3: it uses $BORG_PYTHON (absolute) or
    # the first python3 in the system directories. Preflight must test
    # that interpreter (version + FTS5), fail with the BORG_PYTHON
    # advice when it is unusable, and the installer must use it for its
    # own python calls too. A PATH python3 that fails the version/FTS5
    # probes must therefore not stop an install the system python3 can do.
    ws = workspace
    checkout = ws["checkout"]
    real_python = str(Path(shutil.which("python3")).resolve())
    badpath = ws["root"] / "badpath"
    badpath.mkdir()
    fake_python = badpath / "python3"
    fake_python.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "  *version_info*|*fts5*) echo 'fake old python3' >&2; exit 1 ;;\n"
        "esac\n"
        f"exec {real_python} \"$@\"\n"
    )
    fake_python.chmod(0o755)
    path_with_fake = (
        str(badpath) + os.pathsep + str(ws["fakebin"])
        + os.pathsep + host_clean_path()
    )

    result = run_install(ws, checkout, extra_env={"PATH": path_with_fake})
    assert result.returncode == 0, combined(result)
    bindir = ws["home"] / ".local" / "bin"
    assert os.path.realpath(bindir / "brain") == os.path.realpath(checkout / "bin" / "brain")

    # An unusable BORG_PYTHON overrides even a good PATH/system python3,
    # and fails with the same advice bin/brain gives, before any change.
    home2 = ws["root"] / "home2"
    home2.mkdir()
    ws2 = dict(ws, home=home2)
    for borg_python in ("relative/python3", "/nonexistent/python3"):
        refused = run_install(ws2, checkout, extra_env={"BORG_PYTHON": borg_python})
        assert refused.returncode == 1, combined(refused)
        assert "BORG_PYTHON" in combined(refused)
        assert "absolute path" in combined(refused)
        assert snapshot(home2) == {}
    assert not (home2 / ".local" / "bin" / "brain").exists()


def test_no_omp_install_suggests_standalone_check(workspace):
    # LOW: with omp absent the suggested --check must be the standalone
    # one that can actually pass.
    ws = workspace
    checkout = ws["checkout"]
    result = run_install(ws, checkout, extra_env={"PATH": NO_OMP_PATH})
    assert result.returncode == 0, combined(result)
    assert "omp not found" in combined(result)
    assert "--check --standalone" in combined(result)
    bindir = ws["home"] / ".local" / "bin"
    assert os.path.realpath(bindir / "brain") == os.path.realpath(checkout / "bin" / "brain")
    assert not (ws["home"] / ".omp" / "plugins" / "node_modules" / "the-collective").exists()


def test_tilde_extensions_entries_are_expanded(workspace):
    # F1: ~/ registry entries (and --bin-dir) expand against HOME.
    ws = workspace
    checkout = ws["checkout"]
    home = ws["home"]
    other = make_checkout(home / "other-clone")
    config = home / ".omp" / "agent" / "config.yml"
    config.parent.mkdir(parents=True)
    config.write_text(
        "extensions:\n  - ~/other-clone/omp-extension/second-brain.ts\n"
    )
    before = snapshot(home)

    refused = run_install(ws, checkout)
    assert refused.returncode == 2, combined(refused)
    assert str(other) in combined(refused)
    assert snapshot(home) == before

    replaced = run_install(ws, checkout, "--replace")
    assert replaced.returncode == 0, combined(replaced)
    assert "~/other-clone" not in config.read_text()
    plugin = home / ".omp" / "plugins" / "node_modules" / "the-collective"
    assert os.path.realpath(plugin) == os.path.realpath(checkout / "omp-extension")

    # A ~/ entry for this checkout must not survive --uninstall.
    home2 = ws["root"] / "home2"
    home2.mkdir()
    ws2 = dict(ws, home=home2)
    checkout2 = make_checkout(home2 / "mycheckout")
    tmpbin = run_install(
        ws2, checkout2, "--standalone", "--bin-dir", "~/altbin"
    )
    assert tmpbin.returncode == 0, combined(tmpbin)
    assert (home2 / "altbin" / "brain").is_symlink()
    assert not (home2 / "~" / "altbin").exists()

    full = run_install(ws2, checkout2)
    assert full.returncode == 0, combined(full)
    config2 = home2 / ".omp" / "agent" / "config.yml"
    config2.parent.mkdir(parents=True, exist_ok=True)
    config2.write_text(
        "extensions:\n  - ~/mycheckout/omp-extension/second-brain.ts\n"
    )
    removed = run_install(ws2, checkout2, "--uninstall")
    assert removed.returncode == 0, combined(removed)
    assert "mycheckout" not in config2.read_text()


def test_omp_calls_ignore_project_config_override(workspace):
    # F2: every omp call runs from a neutral directory, so a project
    # .omp/config.yml in cwd cannot shadow the global values the
    # installer reads (and then writes back over the global file).
    ws = workspace
    checkout = ws["checkout"]
    config = ws["home"] / ".omp" / "agent" / "config.yml"
    config.parent.mkdir(parents=True)
    config.write_text("extensions:\n  - /user/one.ts\n  - /user/two.ts\n")
    proj = checkout / ".omp"
    proj.mkdir()
    (proj / "config.yml").write_text("extensions:\n  - /project/c.ts\n")

    result = run_install(
        ws, checkout, "--omp", extra_env={"FAKE_OMP_FAIL_LINK": "1"}
    )
    assert result.returncode == 0, combined(result)
    text = config.read_text()
    assert "/user/one.ts" in text
    assert "/user/two.ts" in text
    assert "/project/c.ts" not in text
    assert str(checkout / "omp-extension" / "second-brain.ts") in text

    check = run_install(ws, checkout, "--omp", "--check")
    assert check.returncode == 0, combined(check)


def test_relative_registry_entries_ignored_and_never_deleted(workspace):
    # F5: a relative skills.customDirectories entry is project-relative
    # for omp; it is never counted as this checkout's skill and never
    # deleted by uninstall.
    ws = workspace
    checkout = ws["checkout"]
    config = ws["home"] / ".omp" / "agent" / "config.yml"
    config.parent.mkdir(parents=True)
    config.write_text("skills.customDirectories:\n  - skills\n")

    result = run_install(ws, checkout)
    assert result.returncode == 0, combined(result)
    skill = ws["home"] / ".omp" / "agent" / "skills" / "second-brain"
    assert skill.is_symlink()
    assert os.path.realpath(skill) == os.path.realpath(checkout / "skills" / "second-brain")

    removed = run_install(ws, checkout, "--uninstall")
    assert removed.returncode == 0, combined(removed)
    assert "- skills" in config.read_text()


def test_replace_moves_real_skill_dir_outside_skills(workspace):
    # F6: a replaced real skill directory backs up outside skills/,
    # where omp's skills/*/SKILL.md scan cannot still load it.
    ws = workspace
    checkout = ws["checkout"]
    agent = ws["home"] / ".omp" / "agent"
    foreign = agent / "skills" / "second-brain"
    foreign.mkdir(parents=True)
    (foreign / "SKILL.md").write_text("foreign skill\n")

    result = run_install(ws, checkout, "--replace")
    assert result.returncode == 0, combined(result)
    assert os.path.realpath(foreign) == os.path.realpath(checkout / "skills" / "second-brain")
    backup = agent / "second-brain-skill.collective-backup"
    assert (backup / "SKILL.md").read_text() == "foreign skill\n"
    assert not (agent / "skills" / "second-brain.collective-backup").exists()
    assert "second-brain-skill.collective-backup" in result.stdout
    assert "undo:" in result.stdout


def test_check_does_not_execute_foreign_unimatrix(workspace):
    # F7: --check reports a foreign $BIN_DIR/unimatrix without running it.
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(ws, checkout)
    assert install.returncode == 0, combined(install)

    link = ws["home"] / ".local" / "bin" / "unimatrix"
    link.unlink()
    marker = ws["home"] / "foreign-ran"
    link.write_text(
        "#!/usr/bin/env python3\n"
        "import os\n"
        "from pathlib import Path\n"
        'Path(os.environ["HOME"], "foreign-ran").write_text("ran\\n")\n'
        'print("foreign")\n'
    )
    link.chmod(0o755)

    check = run_install(ws, checkout, "--check")
    assert check.returncode != 0, combined(check)
    assert "unimatrix" in combined(check)
    assert not marker.exists()


def test_check_symlinked_vault_agrees(workspace):
    # F3 contract: brain and the extension both realpath the vault
    # before taking its parent, so a symlinked vault still agrees.
    ws = workspace
    checkout = ws["checkout"]
    install = run_install(ws, checkout)
    assert install.returncode == 0, combined(install)

    real_vault = ws["root"] / "realvault"
    real_vault.mkdir()
    vault_link = ws["home"] / "vaultlink"
    vault_link.symlink_to(real_vault, target_is_directory=True)

    check = run_install(
        ws, checkout, "--check", extra_env={"UNIMATRIX_VAULT": str(vault_link)}
    )
    assert check.returncode == 0, combined(check)


def test_dry_run_replace_wording_would(workspace):
    # F9: dry-run replace lines say "would …", never past-tense claims.
    ws = workspace
    checkout = ws["checkout"]
    other = make_checkout(ws["root"] / "other-checkout")
    bindir = ws["home"] / ".local" / "bin"
    bindir.mkdir(parents=True)
    (bindir / "brain").write_text("foreign brain\n")
    ext_dir = ws["home"] / ".omp" / "agent" / "extensions"
    ext_dir.mkdir(parents=True)
    other_link = ext_dir / "other-link"
    other_link.symlink_to(other / "omp-extension", target_is_directory=True)
    before = snapshot(ws["home"])

    result = run_install(ws, checkout, "--replace", "--dry-run")
    assert result.returncode == 0, combined(result)
    assert "would move" in result.stdout
    assert "would remove" in result.stdout
    assert "replace: moved" not in result.stdout
    assert "replace: removed" not in result.stdout
    assert (bindir / "brain").read_text() == "foreign brain\n"
    assert other_link.is_symlink()
    assert snapshot(ws["home"]) == before
