"""Trusted workspaces: create, collect and verify without executing checkout git config."""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path

from devmode import DevError
from harness.sandbox import SAFE_PATH, system_tool

__all__ = ["create", "collect", "digest", "verify", "MAX_PATCH_BYTES", "MAX_CHANGED_FILES",
           "MAX_FILE_BYTES"]

MAX_PATCH_BYTES = 2 * 1024 * 1024
MAX_CHANGED_FILES = 200
MAX_FILE_BYTES = 16 * 1024 * 1024

# Host git runs uncontained: never the caller's PATH, which can name a
# virtualenv in a workspace where a drone may have planted its own `git`.
GIT = system_tool("git") or "/usr/bin/git"

_BASE_RE = re.compile(r"[0-9a-f]{40}\Z")
_SHA_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
# The checkout is written by an untrusted agent: no caller GIT_* variables, hooks, fsmonitor or filters reach git.
_GIT_CONFIG_ARGS = (
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.fsmonitor=false",
    "-c", "core.attributesFile=/dev/null",
    "-c", "core.pager=cat",
    "-c", "credential.helper=",
    "-c", "protocol.file.allow=always",
)


def _fail(message, code="workspace"):
    raise DevError(code, message)


def _base_env():
    return {
        "PATH": SAFE_PATH,
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "LC_ALL": "C",
        "GIT_TERMINAL_PROMPT": "0",
    }


def _temp_env(common, tmp, index_path):
    env = _base_env()
    env["GIT_INDEX_FILE"] = str(index_path)
    env["GIT_OBJECT_DIRECTORY"] = str(Path(tmp) / "objects")
    env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(Path(common) / "objects")
    return env


def _run_git(args, *, env, cwd=None, stdin_data=None, stdin_fd=None):
    argv = [GIT, *_GIT_CONFIG_ARGS, *args]
    try:
        if stdin_fd is not None:
            return subprocess.run(argv, env=env, cwd=cwd, stdin=stdin_fd,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        return subprocess.run(argv, env=env, cwd=cwd, input=stdin_data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    except OSError as exc:
        _fail(f"cannot run git: {exc}")


def _tail(data, limit=500):
    return data.decode("utf-8", "replace").strip()[-limit:]


def _git_ok(args, *, env, cwd=None, stdin_data=None, stdin_fd=None):
    result = _run_git(args, env=env, cwd=cwd, stdin_data=stdin_data, stdin_fd=stdin_fd)
    if result.returncode != 0:
        _fail(f"git command failed: {_tail(result.stderr)}")
    return result.stdout


def _rmtree(path):
    def _fix(func, p, _exc):
        try:
            os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass

    try:
        shutil.rmtree(path, onexc=_fix, ignore_errors=True)
    except TypeError:  # Python without onexc
        shutil.rmtree(path, onerror=lambda f, p, e: _fix(f, p, e), ignore_errors=True)


def _validate_base(base):
    if not isinstance(base, str) or not _BASE_RE.match(base.lower()):
        _fail("base must be a 40-hex commit id")
    return base.lower()


def _patch_bytes(patch):
    if not isinstance(patch, (bytes, bytearray, memoryview)):
        _fail("patch must be bytes")
    data = bytes(patch)
    if len(data) > MAX_PATCH_BYTES:
        _fail(f"patch exceeds {MAX_PATCH_BYTES} bytes")
    return data


def _validate_patches(patches):
    if patches is None or isinstance(patches, (bytes, bytearray, memoryview, str)):
        _fail("patches must be an iterable of bytes")
    try:
        items = list(patches)
    except TypeError:
        _fail("patches must be an iterable of bytes")
    return [_patch_bytes(p) for p in items]


def digest(patch):
    return hashlib.sha256(_patch_bytes(patch)).hexdigest()


def patch_files(patch):
    """Paths a stored patch changes, as git reads it (no repository needed)."""
    with tempfile.TemporaryDirectory(prefix="devmode-patch-") as tmp:
        rows = _git_ok(["apply", "--numstat", "-z", "-"], env=_base_env(), cwd=tmp,
                       stdin_data=_patch_bytes(patch))
    return sorted(os.fsdecode(row.split(b"\t", 2)[2]) for row in rows.split(b"\0") if row)


def create(repo, base, dest, patches=()):
    """Independent clone at detached base with patches applied; the source is never written."""
    base = _validate_base(base)
    patch_list = _validate_patches(patches)
    repo_path = Path(repo)
    if not repo_path.is_absolute():
        repo_path = Path.cwd() / repo_path
    dest_given = Path(dest)
    dest_path = dest_given if dest_given.is_absolute() else Path.cwd() / dest_given
    if not repo_path.exists():
        _fail(f"repository does not exist: {repo}")
    if dest_path.exists() and not (dest_path.is_dir() and not any(dest_path.iterdir())):
        _fail(f"destination exists and is not an empty directory: {dest}")
    env = _base_env()
    created = False
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        _git_ok(["clone", "--quiet", "--no-hardlinks", "--no-checkout", str(repo_path), str(dest_path)], env=env)
        created = True
        # A clone records the source as origin; independence means no remotes and no alternates remain.
        _run_git(["-C", str(dest_path), "remote", "remove", "origin"], env=env)
        alternates = dest_path / ".git" / "objects" / "info" / "alternates"
        try:
            alternates.unlink()
        except OSError:
            pass
        # Tree .gitattributes must not convert bytes on checkout: collect() hashes raw bytes and would
        # report phantom changes. info/attributes outranks tree attributes, so this pins raw checkout.
        try:
            info_dir = dest_path / ".git" / "info"
            info_dir.mkdir(parents=True, exist_ok=True)
            (info_dir / "attributes").write_bytes(
                b"* -text -eol -ident -filter -working-tree-encoding -diff\n")
        except OSError as exc:
            _fail(f"cannot write .git/info/attributes in {dest}: {exc}")
        _git_ok(["-C", str(dest_path), "checkout", "--quiet", "--detach", base], env=env)
        for patch in patch_list:
            if patch:
                _git_ok(["-C", str(dest_path), "apply", "--binary", "--recount", "--whitespace=nowarn", "-"],
                        env=env, stdin_data=patch)
        # Links arriving via base or a patch must meet the same rules collect() enforces;
        # verify() reaches checkouts only through here, so this covers it too.
        _walk(dest_path)
    except DevError:
        if created or dest_path.exists():
            _rmtree(dest_path)
        raise
    return dest_given


def _resolve_common(repo):
    repo_path = Path(repo)
    if not repo_path.exists():
        _fail(f"repository does not exist: {repo}")
    out = _git_ok(["-C", str(repo_path), "rev-parse", "--git-common-dir"], env=_base_env())
    text = out.decode("utf-8", "surrogateescape").strip()
    if not text:
        _fail(f"not a git repository: {repo}")
    common = Path(text)
    if not common.is_absolute():
        common = repo_path / common
    common = common.resolve()
    if not (common / "objects").is_dir():
        _fail(f"not a git repository: {repo}")
    return common


def _owned_predicate(owned):
    if callable(owned):
        return owned
    # A bare collection of owned paths is accepted as shorthand for the contract's owns() rules.
    if isinstance(owned, (set, frozenset, list, tuple)) and all(isinstance(p, str) for p in owned):
        entries = tuple(owned)
        return lambda rel: any(rel == e or (e.endswith("/") and rel.startswith(e)) for e in entries)
    _fail("owned must be a predicate")


def _check_owned(owned, rel):
    try:
        ok = owned(rel)
    except DevError:
        raise
    except Exception as exc:
        raise DevError("ownership", f"ownership check failed for {rel}: {exc}") from exc
    if not ok:
        raise DevError("ownership", f"change outside owned paths: {rel}")


def _validate_symlink(rel, target):
    if not target:
        _fail(f"empty symlink target: {rel}")
    if os.path.isabs(target):
        _fail(f"absolute symlink refused: {rel}")
    target_parts = target.split("/")
    if any(part.lower() == ".git" for part in target_parts):
        _fail(f"symlink into .git refused: {rel}")
    # Lexical resolution only: the target must stay inside the tree without following any link.
    # A ".." after a named component is refused outright: that component may itself be a
    # link, so lexical depth says nothing about the real depth. Leading ".." components
    # (before any named one) cannot traverse a link, so they stay allowed while inside.
    resolved = rel.split("/")[:-1]
    seen_named = False
    for part in target_parts:
        if part in ("", "."):
            continue
        if part == "..":
            if seen_named or not resolved:
                _fail(f"symlink escapes the tree: {rel}")
            resolved.pop()
        else:
            seen_named = True
            resolved.append(part)
    if any(part.lower() == ".git" for part in resolved):
        _fail(f"symlink into .git refused: {rel}")


def _walk(checkout):
    entries = []
    stack = [(Path(checkout), "")]
    while stack:
        dir_abs, prefix = stack.pop()
        try:
            with os.scandir(dir_abs) as it:
                elems = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            _fail(f"cannot read checkout directory {prefix or '.'}: {exc}")
        for entry in elems:
            if prefix == "" and entry.name.lower() == ".git":
                continue  # the checkout's own git metadata is never read or executed
            if entry.name.lower() == ".git":
                _fail(f"nested .git refused: {prefix + '/' + entry.name}")
            rel = entry.name if not prefix else f"{prefix}/{entry.name}"
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError as exc:
                _fail(f"cannot stat {rel}: {exc}")
            mode = st.st_mode
            if stat.S_ISLNK(mode):
                try:
                    target = os.readlink(entry.path)
                except OSError as exc:
                    _fail(f"cannot read symlink {rel}: {exc}")
                _validate_symlink(rel, target)
                entries.append((rel, "link", "120000", Path(entry.path), os.fsencode(target)))
            elif stat.S_ISDIR(mode):
                stack.append((Path(entry.path), rel))
            elif stat.S_ISREG(mode):
                file_mode = "100755" if mode & stat.S_IXUSR else "100644"
                entries.append((rel, "file", file_mode, Path(entry.path), None))
            else:
                _fail(f"special file refused: {rel}")
    entries.sort(key=lambda item: item[0])
    return entries


def _algo_for(sha):
    if len(sha) == 64:
        return "sha256"
    if len(sha) == 40:
        return "sha1"
    _fail("unexpected object id in trusted tree")


def _hash_object(common, tmp, index_path, *, data=None, fd=None):
    env = _temp_env(common, tmp, index_path)
    out = _git_ok(["--git-dir", str(common), "hash-object", "-w", "--no-filters", "--stdin"],
                  env=env, cwd=str(tmp), stdin_data=data, stdin_fd=fd)
    sha = out.decode("ascii", "replace").strip()
    if not _SHA_RE.match(sha):
        _fail("git hash-object returned an invalid object id")
    return sha


def _ignored_paths(common, tmp, expected, candidates):
    if not candidates:
        return []
    gitignores = [(p, sha) for p, (mode, sha) in sorted(expected.items())
                  if mode in ("100644", "100755") and p.rsplit("/", 1)[-1] == ".gitignore"]
    if not gitignores:
        return []
    skel = Path(tmp) / "skel"
    skel.mkdir()
    env = _temp_env(common, tmp, Path(tmp) / "expected-index")
    for rel, sha in gitignores:
        parts = rel.split("/")
        if any(part in ("", ".", "..") for part in parts):
            continue
        data = _git_ok(["--git-dir", str(common), "cat-file", "blob", sha], env=env, cwd=str(tmp))
        dest = skel.joinpath(*parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    payload = b"\0".join(os.fsencode(c) for c in candidates) + b"\0"
    result = _run_git(
        ["--git-dir", str(common), "--work-tree", str(skel), "check-ignore", "--no-index", "-z", "--stdin"],
        env=env, cwd=str(skel), stdin_data=payload)
    if result.returncode == 1:
        return []
    if result.returncode != 0:
        _fail(f"git check-ignore failed: {_tail(result.stderr)}")
    candidate_set = set(candidates)
    ignored = []
    for part in result.stdout.split(b"\0"):
        if part:
            rel = os.fsdecode(part)
            if rel in candidate_set and rel not in ignored:
                ignored.append(rel)
    return ignored


def collect(repo, base, patches, checkout, owned, *, include_ignored=False):
    """Diff checkout against base+patches using only the trusted repo, a temp index and temp objects."""
    base = _validate_base(base)
    patch_list = _validate_patches(patches)
    owned = _owned_predicate(owned)
    checkout_path = Path(checkout)
    if not checkout_path.is_dir():
        _fail(f"checkout is not a directory: {checkout}")
    common = _resolve_common(repo)
    entries = _walk(checkout_path)
    with tempfile.TemporaryDirectory(prefix="devmode-workspace-") as tmp_name:
        tmp = Path(tmp_name)
        (tmp / "objects").mkdir()
        exp_index = tmp / "expected-index"
        env_exp = _temp_env(common, tmp, exp_index)
        tree_out = _git_ok(["--git-dir", str(common), "rev-parse", "--verify", f"{base}^{{tree}}"],
                           env=_base_env())
        base_tree = tree_out.decode("ascii", "replace").strip()
        if not _SHA_RE.match(base_tree):
            _fail("base tree resolution returned an invalid object id")
        _git_ok(["--git-dir", str(common), "read-tree", base_tree], env=env_exp, cwd=str(tmp))
        for patch in patch_list:  # trusted patches land in the temp index only, never the checkout
            if patch:
                _git_ok(["--git-dir", str(common), "apply", "--cached", "--binary", "--recount", "-"],
                        env=env_exp, cwd=str(tmp), stdin_data=patch)
        expected = {}
        ls_out = _git_ok(["--git-dir", str(common), "ls-files", "--stage", "-z"], env=env_exp, cwd=str(tmp))
        for record in ls_out.split(b"\0"):
            if not record:
                continue
            meta, raw_path = record.split(b"\t", 1)
            mode, sha, stage = meta.decode("ascii").split()
            if stage != "0":
                _fail("conflicts in trusted tree are refused")
            if mode == "160000":
                _fail(f"gitlink refused: {os.fsdecode(raw_path)}")
            expected[os.fsdecode(raw_path)] = (mode, sha)
        exp_tree = _git_ok(["--git-dir", str(common), "write-tree"], env=env_exp, cwd=str(tmp))
        exp_tree = exp_tree.decode("ascii", "replace").strip()

        candidates = [rel for rel, _k, _m, _p, _t in entries if rel not in expected]
        ignored = [] if include_ignored else _ignored_paths(common, tmp, expected, candidates)
        ignored_set = set(ignored)

        co_index = tmp / "checkout-index"
        if exp_index.exists():
            shutil.copyfile(exp_index, co_index)
        else:
            co_index.write_bytes(b"")
        env_co = _temp_env(common, tmp, co_index)

        seen = set()
        changed = []
        deletions = []
        additions = []

        def _note_changed(rel):
            changed.append(rel)
            if len(changed) > MAX_CHANGED_FILES:
                _fail(f"too many changed files (> {MAX_CHANGED_FILES})")

        for rel, kind, _mode, path, target in entries:
            seen.add(rel)
            exp = expected.get(rel)
            if exp is None and rel in ignored_set:
                continue  # ignored files are reported, not collected, and need no ownership
            if kind == "link":
                algo = _algo_for(exp[1]) if exp else "sha1"
                local = hashlib.new(algo, f"blob {len(target)}\0".encode() + target).hexdigest()
                if exp is not None and local == exp[1]:
                    continue  # symlink blobs are their target text; mode is fixed
                _check_owned(owned, rel)
                _note_changed(rel)
                sha = exp[1] if exp is not None and local == exp[1] else None
                if sha is None:
                    sha = _hash_object(common, tmp, co_index, data=target)
                additions.append(("120000", sha, rel))
                continue
            if exp is None:
                _check_owned(owned, rel)
            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except OSError as exc:
                _fail(f"cannot open {rel}: {exc}")
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode):
                    _fail(f"special file refused: {rel}")
                # A large tracked file may be unchanged: it is streamed below, and refused only if it differs.
                if exp is None and fst.st_size > MAX_FILE_BYTES:
                    _fail(f"file larger than 16 MiB refused: {rel}")
                file_mode = "100755" if fst.st_mode & stat.S_IXUSR else "100644"
                if exp is not None:
                    algo = _algo_for(exp[1])
                    hasher = hashlib.new(algo)
                    hasher.update(f"blob {fst.st_size}\0".encode())
                    total = 0
                    while True:
                        chunk = os.read(fd, 65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        hasher.update(chunk)
                    if total == fst.st_size and hasher.hexdigest() == exp[1]:
                        if file_mode == exp[0]:
                            continue
                        _check_owned(owned, rel)
                        _note_changed(rel)
                        additions.append((file_mode, exp[1], rel))
                        continue
                    _check_owned(owned, rel)
                    if fst.st_size > MAX_FILE_BYTES:
                        _fail(f"file larger than 16 MiB refused: {rel}")
                    _note_changed(rel)
                    os.lseek(fd, 0, os.SEEK_SET)
                    sha = _hash_object(common, tmp, co_index, fd=fd)
                else:
                    _note_changed(rel)
                    sha = _hash_object(common, tmp, co_index, fd=fd)
                additions.append((file_mode, sha, rel))
            except OSError as exc:
                _fail(f"cannot read {rel}: {exc}")
            finally:
                os.close(fd)
        for rel in sorted(set(expected) - seen):
            _check_owned(owned, rel)
            _note_changed(rel)
            deletions.append(("0", "0" * len(expected[rel][1]), rel))
        # Deletions first so a file<->directory replacement cannot hit a D/F conflict in the index.
        lines = deletions + additions
        if lines:
            payload = b"".join(f"{mode} blob {sha}\t".encode() + os.fsencode(rel) + b"\0"
                               for mode, sha, rel in lines)
            _git_ok(["--git-dir", str(common), "update-index", "-z", "--index-info"],
                    env=env_co, cwd=str(tmp), stdin_data=payload)
        co_tree = _git_ok(["--git-dir", str(common), "write-tree"], env=env_co, cwd=str(tmp))
        co_tree = co_tree.decode("ascii", "replace").strip()
        patch = _git_ok(
            ["--git-dir", str(common), "diff", "--binary", "--full-index", "--no-ext-diff",
             "--no-textconv", "--no-renames", "--no-color", exp_tree, co_tree],
            env=env_co, cwd=str(tmp))
        if len(patch) > MAX_PATCH_BYTES:
            _fail(f"patch exceeds {MAX_PATCH_BYTES} bytes")
        binary = []
        if changed:
            numstat = _git_ok(
                ["--git-dir", str(common), "diff", "--numstat", "-z", "--no-renames", "--no-color",
                 exp_tree, co_tree],
                env=env_co, cwd=str(tmp))
            for record in numstat.split(b"\0"):
                if not record:
                    continue
                fields = record.split(b"\t", 2)
                if len(fields) == 3 and fields[0] == b"-" and fields[1] == b"-":
                    binary.append(os.fsdecode(fields[2]))
        return {"patch": patch, "digest": digest(patch), "files": sorted(changed),
                "ignored": sorted(ignored), "binary": sorted(binary)}


def _validate_checks(checks):
    if checks is None or isinstance(checks, (str, bytes, Mapping)):
        _fail("checks must be a list of check records")
    try:
        items = list(checks)
    except TypeError:
        _fail("checks must be a list of check records")
    out = []
    for item in items:
        if not isinstance(item, Mapping):
            _fail("each check must be a record with id, argv and timeoutSeconds")
        check_id = item.get("id")
        if not isinstance(check_id, str) or not check_id.strip() or \
                any(ord(c) < 32 or ord(c) == 127 for c in check_id):
            _fail("check id must be a non-empty string")
        argv = item.get("argv")
        if not isinstance(argv, (list, tuple)) or not argv or \
                any(not isinstance(a, str) for a in argv) or not argv[0]:
            _fail(f"check {check_id} argv must be a non-empty list of strings")
        timeout = item.get("timeoutSeconds", item.get("timeout", 120))
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 600:
            _fail(f"check {check_id} timeoutSeconds must be an integer in 1..600")
        out.append((check_id, list(argv), timeout))
    return out


def verify(repo, base, patches, checks, runner, dest):
    """Run each check in a fresh checkout; the caller-supplied runner authorizes and sandboxes execution."""
    patch_list = _validate_patches(patches)
    validated = _validate_checks(checks)
    if not callable(runner):
        _fail("runner must be callable")
    dest_path = Path(dest)
    if dest_path.exists() and not dest_path.is_dir():
        _fail(f"verify destination is not a directory: {dest}")
    dest_path.mkdir(parents=True, exist_ok=True)
    results = []
    for index, (check_id, argv, timeout) in enumerate(validated):
        checkout_path = Path(tempfile.mkdtemp(prefix=f"check-{index}-", dir=str(dest_path)))
        try:
            create(repo, base, checkout_path, patches=patch_list)
            started = time.monotonic()
            try:
                raw = runner(list(argv), checkout_path, timeout)
                if not isinstance(raw, (list, tuple)) or len(raw) != 2:
                    raise ValueError("runner must return (exit, output bytes)")
                exit_code, output = raw
                if isinstance(exit_code, bool) or not isinstance(exit_code, int):
                    raise ValueError("runner exit must be an integer")
                if not isinstance(output, (bytes, bytearray, memoryview)):
                    raise ValueError("runner output must be bytes")
                out_bytes = bytes(output)
                ok = exit_code == 0
            except Exception as exc:  # a runner that raises is a failed check, never a crash here
                exit_code = None
                ok = False
                out_bytes = str(exc).encode("utf-8", "replace") or b"runner failed"
            seconds = round(time.monotonic() - started, 6)
            results.append({
                "id": check_id,
                "ok": ok,
                "exit": exit_code,
                "seconds": seconds,
                "outputSha256": hashlib.sha256(out_bytes).hexdigest(),
                "tail": out_bytes.decode("utf-8", "replace")[-2000:],
            })
        finally:
            _rmtree(checkout_path)
    return results
