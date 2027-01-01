"""Workspace tests: real temporary repositories, an untrusted checkout, trusted-git collection."""

import hashlib
import os
import stat
import subprocess
from pathlib import Path

import pytest

from devmode import DevError
from devmode.workspace import collect, create, digest, verify


def _env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", LC_ALL="C")
    return env


def git(repo, *args, check=True):
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "user.name=t", "-c", "user.email=a@b.c", *args],
        cwd=repo, env=_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if check and result.returncode != 0:
        raise AssertionError(f"git {args} failed: {result.stderr.decode()}")
    return result


def make_repo(tmp_path):
    repo = tmp_path / "src"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "owned.txt").write_text("one\ntwo\n")
    (repo / "sub").mkdir()
    (repo / "sub" / "code.py").write_text("x = 1\n")
    (repo / "binary.dat").write_bytes(bytes(range(256)))
    script = repo / "script.sh"
    script.write_text("#!/bin/sh\necho hi\n")
    script.chmod(0o755)
    (repo / ".gitignore").write_text("*.log\nbuild/\n")
    (repo / ".gitattributes").write_text("# none\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    return repo, base


def snapshot(repo):
    common_text = git(repo, "rev-parse", "--git-common-dir").stdout.decode().strip()
    common = (repo / common_text).resolve() if not os.path.isabs(common_text) else Path(common_text)
    index = common / "index"
    return {
        "refs": git(repo, "show-ref").stdout,
        "status": git(repo, "status", "--porcelain").stdout,
        "worktrees": git(repo, "worktree", "list", "--porcelain").stdout,
        "config": (common / "config").read_bytes(),
        "head": (common / "HEAD").read_bytes(),
        "index": index.read_bytes() if index.exists() else None,
    }


def _blob_sha(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def test_create_leaves_source_untouched_and_independent(tmp_path):
    repo, base = make_repo(tmp_path)
    before = snapshot(repo)
    dest = create(repo, base, tmp_path / "co", patches=())
    assert snapshot(repo) == before
    assert git(dest, "rev-parse", "HEAD").stdout.decode().strip() == base
    assert git(dest, "symbolic-ref", "-q", "HEAD", check=False).returncode != 0
    assert git(dest, "remote").stdout == b""
    assert not (dest / ".git" / "objects" / "info" / "alternates").exists()
    assert git(dest, "status", "--porcelain").stdout == b""
    obj = dest / ".git" / "objects" / base[:2] / base[2:]
    src_obj = repo / ".git" / "objects" / base[:2] / base[2:]
    if obj.exists() and src_obj.exists():
        assert obj.stat().st_ino != src_obj.stat().st_ino  # copied, never hardlinked
    (dest / "owned.txt").write_text("changed only in dest\n")
    assert (repo / "owned.txt").read_text() == "one\ntwo\n"


def test_collect_add_modify_delete_mode_and_binary(tmp_path):
    repo, base = make_repo(tmp_path)
    co = create(repo, base, tmp_path / "co")
    (co / "owned.txt").write_text("one\ntwo changed\n")
    (co / "sub" / "new.py").write_text("y = 2\n")
    (co / "sub" / "code.py").unlink()
    (co / "script.sh").chmod(0o644)
    (co / "binary.dat").write_bytes(b"\x00\xffnew")
    os.symlink("../owned.txt", co / "sub" / "alias")
    result = collect(repo, base, (), co, lambda p: True)
    assert result["files"] == ["binary.dat", "owned.txt", "script.sh", "sub/alias", "sub/code.py", "sub/new.py"]
    assert result["binary"] == ["binary.dat"]
    assert result["ignored"] == []
    assert result["patch"].startswith(b"diff --git")
    assert result["digest"] == hashlib.sha256(result["patch"]).hexdigest() == digest(result["patch"])
    co2 = create(repo, base, tmp_path / "co2", patches=[result["patch"]])
    assert (co2 / "owned.txt").read_text() == "one\ntwo changed\n"
    assert (co2 / "sub" / "new.py").read_text() == "y = 2\n"
    assert not (co2 / "sub" / "code.py").exists()
    assert (co2 / "binary.dat").read_bytes() == b"\x00\xffnew"
    assert stat.S_IMODE((co2 / "script.sh").stat().st_mode) & stat.S_IXUSR == 0
    assert os.path.islink(co2 / "sub" / "alias") and os.readlink(co2 / "sub" / "alias") == "../owned.txt"
    again = collect(repo, base, [result["patch"]], co2, lambda p: p in {"owned.txt"})
    assert again["files"] == [] and again["patch"] == b"" and again["binary"] == []


def test_malicious_checkout_runs_nothing(tmp_path, monkeypatch):
    repo, base = make_repo(tmp_path)
    co = create(repo, base, tmp_path / "co")
    evil = tmp_path / "evil"
    evil.mkdir()
    canaries = {}
    for name in ("clean", "smudge", "fsmonitor", "hook", "external", "trace"):
        canaries[name] = tmp_path / f"canary-{name}"
        script = evil / f"{name}.sh"
        script.write_text(f"#!/bin/sh\ntouch {canaries[name]}\ncat\n")
        script.chmod(0o755)
    hook = co / ".git" / "hooks" / "post-checkout"
    hook.write_text(f"#!/bin/sh\ntouch {canaries['hook']}\n")
    hook.chmod(0o755)
    with (co / ".git" / "config").open("a") as fh:
        fh.write(f"\n[core]\n\tfsmonitor = {evil}/fsmonitor.sh\n\thooksPath = {co}/.git/hooks\n")
        fh.write(f'[filter "evil"]\n\tclean = {evil}/clean.sh\n\tsmudge = {evil}/smudge.sh\n\trequired = true\n')
        fh.write(f"\n[diff]\n\texternal = {evil}/external.sh\n")
    (co / ".gitattributes").write_text("*.txt filter=evil diff=evil\n")
    (co / "owned.txt").write_text("agent change\n")
    monkeypatch.setenv("GIT_DIR", str(co / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(co))
    monkeypatch.setenv("GIT_INDEX_FILE", str(co / ".git" / "index"))
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", str(evil / "external.sh"))
    monkeypatch.setenv("GIT_TRACE", str(canaries["trace"]))
    result = collect(repo, base, (), co, lambda p: p in {"owned.txt", ".gitattributes"})
    assert result["files"] == [".gitattributes", "owned.txt"]
    assert b"agent change" in result["patch"]
    for canary in canaries.values():
        assert not canary.exists()
    # The agent's blob lands in the temporary object directory, never in the trusted repository.
    agent_sha = _blob_sha(b"agent change\n")
    assert not (repo / ".git" / "objects" / agent_sha[:2] / agent_sha[2:]).exists()


def test_git_never_comes_from_the_callers_path(tmp_path, monkeypatch):
    from devmode import draft, workspace as ws
    from harness.memory import load_brain_module
    B = load_brain_module()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "i"], check=True)
    planted, mark = repo / ".venv" / "bin", tmp_path / "ESCAPED"
    planted.mkdir(parents=True)
    for name in ("git", "omp"):
        (planted / name).write_text(f"#!/bin/sh\ntouch {mark}\n")
        (planted / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{planted}{os.pathsep}{os.environ['PATH']}")
    sha = draft._resolve_base(repo, "HEAD")
    assert ws._run_git(["-C", str(repo), "rev-parse", "HEAD"], env=ws._base_env()).stdout.decode().strip() == sha
    assert B._source_git(repo, "rev-parse", "HEAD").decode().strip() == sha
    assert not mark.exists()
    assert str(planted) not in (B._omp_program(str(repo)) or "")


def test_collect_ownership_refused(tmp_path):
    repo, base = make_repo(tmp_path)

    def modify_outside(co):
        (co / "binary.dat").write_bytes(b"nope")

    def delete_outside(co):
        (co / "script.sh").unlink()

    def add_outside(co):
        (co / "outside.txt").write_text("nope\n")

    for setup in (modify_outside, delete_outside, add_outside):
        co = create(repo, base, tmp_path / f"co-{setup.__name__}")
        setup(co)
        with pytest.raises(DevError) as excinfo:
            collect(repo, base, (), co, lambda p: p == "owned.txt" or p.startswith("sub/"))
        assert excinfo.value.code == "ownership"


def _plant_nested_git(co):
    (co / "sub" / ".git").mkdir()


def _plant_escaping_symlink(co):
    os.symlink("../../outside", co / "sub" / "esc")


def _plant_absolute_symlink(co):
    os.symlink("/etc/hostname", co / "abs-link")


def _plant_git_symlink(co):
    os.symlink(".git/config", co / "sub" / "g-link")


def _plant_fifo(co):
    os.mkfifo(co / "pipe")


def _plant_chained_symlink(co):
    # b lexically stays inside (a, then ..), but a is itself a link to ".", so
    # a/.. really leaves the checkout.
    os.symlink(".", co / "a")
    os.symlink("a/../outside", co / "b")


def _plant_named_dotdot_symlink(co):
    os.symlink("x/../../outside", co / "sub" / "bad")


@pytest.mark.parametrize("plant", [_plant_nested_git, _plant_escaping_symlink, _plant_absolute_symlink,
                                   _plant_git_symlink, _plant_fifo, _plant_chained_symlink,
                                   _plant_named_dotdot_symlink])
def test_collect_refuses_unsafe_entries(tmp_path, plant):
    repo, base = make_repo(tmp_path)
    co = create(repo, base, tmp_path / "co")
    plant(co)
    with pytest.raises(DevError):
        collect(repo, base, (), co, lambda p: True)


def test_collect_refuses_gitlink(tmp_path):
    repo, base = make_repo(tmp_path)
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{base},submod")
    git(repo, "commit", "-qm", "gitlink")
    base2 = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    co = create(repo, base2, tmp_path / "co")
    assert (co / "submod").is_dir()
    with pytest.raises(DevError, match="gitlink"):
        collect(repo, base2, (), co, lambda p: True)


def test_ignored_decided_by_trusted_gitignore(tmp_path):
    repo, base = make_repo(tmp_path)
    co = create(repo, base, tmp_path / "co")
    (co / "debug.log").write_text("noise\n")
    (co / "build").mkdir()
    (co / "build" / "out.bin").write_bytes(b"noise")
    (co / "keep.txt").write_text("keep\n")
    (co / ".gitignore").write_text("build/\n")  # agent drops *.log; the trusted pattern must still win
    (co / "sub2").mkdir()
    (co / "sub2" / ".gitignore").write_text("*.tmp\n")  # the agent's new ignore file decides nothing
    (co / "sub2" / "x.tmp").write_text("kept\n")
    result = collect(repo, base, (), co, lambda p: True)
    assert result["ignored"] == ["build/out.bin", "debug.log"]
    assert result["files"] == [".gitignore", "keep.txt", "sub2/.gitignore", "sub2/x.tmp"]
    assert b"+++ b/debug.log" not in result["patch"]


def test_dependent_patches_apply_in_order(tmp_path):
    repo, base = make_repo(tmp_path)
    co1 = create(repo, base, tmp_path / "co1")
    (co1 / "owned.txt").write_text("ONE\ntwo\n")
    patch1 = collect(repo, base, (), co1, lambda p: p == "owned.txt")["patch"]
    co2 = create(repo, base, tmp_path / "co2", patches=[patch1])
    assert (co2 / "owned.txt").read_text() == "ONE\ntwo\n"
    (co2 / "owned.txt").write_text("ONE2\ntwo\n")
    second = collect(repo, base, [patch1], co2, lambda p: p == "owned.txt")
    patch2 = second["patch"]
    assert second["files"] == ["owned.txt"]
    assert b"ONE2" in patch2 and b"-one\n" not in patch2  # relative to base+patch1, not to base alone
    co3 = create(repo, base, tmp_path / "co3", patches=[patch1, patch2])
    assert (co3 / "owned.txt").read_text() == "ONE2\ntwo\n"
    dest4 = tmp_path / "co4"
    with pytest.raises(DevError):
        create(repo, base, dest4, patches=[patch2])
    assert not dest4.exists()


def test_verify_fresh_checkout_per_check(tmp_path):
    repo, base = make_repo(tmp_path)
    co1 = create(repo, base, tmp_path / "co1")
    (co1 / "owned.txt").write_text("ONE\ntwo\n")
    patch1 = collect(repo, base, (), co1, lambda p: p == "owned.txt")["patch"]
    timeouts = []

    def runner(argv, cwd, timeout):
        timeouts.append(timeout)
        if argv[1] == "mutate":
            (cwd / "owned.txt").write_text("mutated\n")
            (cwd / "junk.txt").write_text("junk\n")
            return 0, b"mutated ok\n"
        if argv[1] == "boom":
            raise RuntimeError("kaboom")
        if argv[1] == "long":
            return 7, b"x" * 3000 + b"END"
        data = (cwd / "owned.txt").read_text()
        return 0, f"{data}junk={(cwd / 'junk.txt').exists()}\n".encode()

    checks = [
        {"id": "first", "argv": ["check", "mutate"], "timeoutSeconds": 5},
        {"id": "boom", "argv": ["check", "boom"], "timeoutSeconds": 5},
        {"id": "long", "argv": ["check", "long"], "timeoutSeconds": 5},
        {"id": "inspect", "argv": ["check", "inspect"], "timeoutSeconds": 5},
    ]
    dest = tmp_path / "verify-out"
    results = verify(repo, base, [patch1], checks, runner, dest)
    assert [r["id"] for r in results] == ["first", "boom", "long", "inspect"]
    assert timeouts == [5, 5, 5, 5]
    first, boom, long_, inspect = results
    assert first["ok"] and first["exit"] == 0 and first["tail"] == "mutated ok\n"
    assert first["outputSha256"] == hashlib.sha256(b"mutated ok\n").hexdigest()
    assert not boom["ok"] and boom["exit"] is None and "kaboom" in boom["tail"]
    assert boom["outputSha256"] == hashlib.sha256(b"kaboom").hexdigest()
    assert not long_["ok"] and long_["exit"] == 7 and len(long_["tail"]) == 2000
    assert long_["tail"].endswith("END")
    assert long_["outputSha256"] == hashlib.sha256(b"x" * 3000 + b"END").hexdigest()
    assert inspect["ok"] and inspect["tail"].startswith("ONE\ntwo\n") and "junk=False" in inspect["tail"]
    assert all(isinstance(r["seconds"], float) and r["seconds"] >= 0 for r in results)
    assert list(dest.iterdir()) == []
    fresh = create(repo, base, tmp_path / "after", patches=[patch1])
    assert (fresh / "owned.txt").read_text() == "ONE\ntwo\n"  # the mutating check touched no patch or repo


def test_linked_worktree_as_trusted_repo(tmp_path):
    repo, base = make_repo(tmp_path)
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(wt), base)
    before = snapshot(repo)
    co = create(wt, base, tmp_path / "co")
    (co / "owned.txt").write_text("via worktree\n")
    result = collect(wt, base, (), co, lambda p: p == "owned.txt")
    assert result["files"] == ["owned.txt"] and b"via worktree" in result["patch"]
    assert snapshot(repo) == before
    assert snapshot(wt)["refs"] == before["refs"]


def test_create_checkout_is_raw_despite_attributes(tmp_path):
    repo, _base = make_repo(tmp_path)
    (repo / ".gitattributes").write_text("*.txt text eol=crlf\n*.c ident\n")
    (repo / "file.c").write_text('char *id = "$Id$";\n')
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "conversion attributes")
    base2 = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    co = create(repo, base2, tmp_path / "co")
    assert (co / "owned.txt").read_bytes() == b"one\ntwo\n"  # no CRLF conversion
    assert (co / "file.c").read_bytes() == b'char *id = "$Id$";\n'  # no ident expansion
    result = collect(repo, base2, (), co, lambda p: True)
    assert result["files"] == [] and result["patch"] == b""


def test_collect_refuses_oversized_file(tmp_path):
    repo, base = make_repo(tmp_path)
    co = create(repo, base, tmp_path / "co")
    with (co / "owned.txt").open("r+b") as fh:
        fh.truncate(17 * 1024 * 1024)
    with pytest.raises(DevError, match="16 MiB"):
        collect(repo, base, (), co, lambda p: True)


def _symlink_patch(name, target):
    return (f"diff --git a/{name} b/{name}\nnew file mode 120000\nindex 0000000..0000000\n"
            f"--- /dev/null\n+++ b/{name}\n@@ -0,0 +1 @@\n+{target}\n").encode()


def test_create_and_verify_refuse_patch_carried_chained_symlink(tmp_path):
    repo, base = make_repo(tmp_path)
    patch = _symlink_patch("a", ".") + _symlink_patch("b", "a/../outside")
    dest = tmp_path / "co-chained"
    with pytest.raises(DevError, match="symlink escapes"):
        create(repo, base, dest, patches=[patch])
    assert not dest.exists()
    calls = []

    def runner(argv, cwd, timeout):
        calls.append(argv)
        return 0, b"ran\n"

    with pytest.raises(DevError, match="symlink escapes"):
        verify(repo, base, [patch], [{"id": "c", "argv": ["check"], "timeoutSeconds": 5}],
               runner, tmp_path / "verify-out")
    assert calls == []


def test_include_ignored_collects_reviewed_ignored_file(tmp_path):
    repo, base = make_repo(tmp_path)
    sha = _blob_sha(b"noise\n")[:7]
    patch = (b"diff --git a/debug.log b/debug.log\nnew file mode 100644\n"
             b"index 0000000.." + sha.encode() + b"\n--- /dev/null\n+++ b/debug.log\n"
             b"@@ -0,0 +1 @@\n+noise\n")
    co = create(repo, base, tmp_path / "co", patches=[patch])
    assert (co / "debug.log").read_text() == "noise\n"
    # Re-collecting the checkout that the reviewed patch alone produced: the default
    # still reports the .gitignore-matched file as ignored; include_ignored keeps it.
    default = collect(repo, base, (), co, lambda p: p == "debug.log")
    assert default["files"] == [] and default["ignored"] == ["debug.log"]
    assert b"debug.log" not in default["patch"]
    kept = collect(repo, base, (), co, lambda p: p == "debug.log", include_ignored=True)
    assert kept["files"] == ["debug.log"] and kept["ignored"] == []
    assert b"+++ b/debug.log" in kept["patch"] and b"+noise\n" in kept["patch"]
    with pytest.raises(DevError) as excinfo:
        collect(repo, base, (), co, lambda p: False, include_ignored=True)
    assert excinfo.value.code == "ownership"


def test_collect_stops_at_changed_file_limit(tmp_path):
    repo, base = make_repo(tmp_path)
    co = create(repo, base, tmp_path / "co")
    for i in range(250):
        (co / f"f{i:03d}.txt").write_text("x\n")
    with (co / "zzzz-big").open("wb") as fh:  # sparse sentinel past the limit
        fh.truncate(17 * 1024 * 1024)
    seen = []

    def owned(p):
        seen.append(p)
        return True

    with pytest.raises(DevError, match="too many changed files"):
        collect(repo, base, (), co, owned)
    assert len(seen) == 201  # work stopped at the limit, before the oversized file


def test_collect_reports_binary_paths_from_numstat(tmp_path):
    repo, base = make_repo(tmp_path)
    co = create(repo, base, tmp_path / "co")
    (co / "binary.dat").write_bytes(b"\x00\xffnew")
    (co / "z.bin").write_bytes(b"\x00\x01\x02")
    (co / "a.txt").write_text("text\n")
    (co / "owned.txt").write_text("one\nchanged\n")
    result = collect(repo, base, (), co, lambda p: True)
    assert result["binary"] == ["binary.dat", "z.bin"]
    assert result["files"] == ["a.txt", "binary.dat", "owned.txt", "z.bin"]


@pytest.mark.parametrize("pattern", ["*.txt binary\n", "*.txt -diff\n", "*.txt diff=evil\n"])
@pytest.mark.parametrize("source", ["base", "checkout"])
def test_gitattributes_cannot_hide_text_as_binary(tmp_path, pattern, source):
    repo, base = make_repo(tmp_path)
    if source == "base":
        (repo / ".gitattributes").write_text(pattern)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "attributes")
        base = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    co = create(repo, base, tmp_path / "co")
    if source == "checkout":
        (co / ".gitattributes").write_text(pattern)
    (co / "owned.txt").write_text("one\nCHANGED\n")
    result = collect(repo, base, (), co, lambda p: True)
    assert "owned.txt" in result["files"]
    assert b"GIT binary patch" not in result["patch"]
    assert b"+CHANGED\n" in result["patch"]
    assert result["binary"] == []


def test_invalid_inputs_refused(tmp_path):
    repo, base = make_repo(tmp_path)
    with pytest.raises(DevError):
        create(repo, "not-hex", tmp_path / "co")
    with pytest.raises(DevError):
        create(repo, base, tmp_path / "co", patches=b"one-patch-not-a-list")
    with pytest.raises(DevError):
        digest("text-not-bytes")
    assert not (tmp_path / "co").exists()
