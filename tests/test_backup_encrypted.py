"""1.1 local encrypted recovery drill: synthetic fixture only, GnuPG lab keys.

No live vault, credentials, cloud folders or plaintext staging outside memory.
Run: python3 tests/test_backup_encrypted.py
"""
import fcntl, hashlib, io, json, os, secrets, shutil, subprocess, sys, tarfile, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE_VAULT = (ROOT / "vault").resolve()

def require(ok, msg):
    if not ok: raise RuntimeError(msg)

def sha_bytes(b): return hashlib.sha256(b).hexdigest()

EXCLUDED = {".brain/write.lock", ".brain/metrics.jsonl"}

def inventory(vault: Path):
    """(entries, excluded) or raise on links/special/unaccounted files."""
    entries, excluded = [], []
    for path in sorted(vault.rglob("*")):
        rel = path.relative_to(vault).as_posix()
        if path.is_symlink():
            raise RuntimeError(f"symlink in snapshot: {rel}")
        if path.is_dir(): continue
        if not path.is_file():
            raise RuntimeError(f"special file in snapshot: {rel}")
        if rel.startswith(".brain/") and not rel.startswith(".brain/history.git/"):
            if rel not in EXCLUDED: raise RuntimeError(f"unaccounted hidden file: {rel}")
            excluded.append(rel); continue
        require(rel.startswith(".brain/history.git/") or rel == "assets/blob.bin" or path.suffix == ".md",
                f"unaccounted fixture file: {rel}")
        data = path.read_bytes()
        entries.append({"path": rel, "size": len(data), "sha256": sha_bytes(data)})
    require(entries, "empty snapshot")
    return entries, excluded

def history_head(vault: Path):
    gitdir = vault / ".brain/history.git"
    if not (gitdir / "HEAD").exists(): return "none"
    r = subprocess.run(["git", f"--git-dir={gitdir}", "rev-parse", "HEAD"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else "unreadable"

def gpg(home: Path, *args, inp=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("BRAIN_")}
    env.update(GNUPGHOME=str(home), HOME=str(home.parent))
    return subprocess.run(["gpg", "--batch", "--yes", "--pinentry-mode", "loopback", *args],
                          input=inp, capture_output=True, env=env, timeout=120)

def create_backup(vault: Path, dest_dir: Path, gnupg_home: Path, recipient: str, on_staged=None):
    vault = vault.resolve(); dest_dir = dest_dir.resolve(); gnupg_home = gnupg_home.resolve()
    require(shutil.which("gpg"), "gpg unavailable: report dependency, do not invent crypto or fall back to plaintext")
    require(vault != LIVE_VAULT, "refusing the live vault: lab is synthetic-only")
    require(not dest_dir.is_relative_to(vault) and not vault.is_relative_to(dest_dir), "dest overlaps source")
    require(not gnupg_home.is_relative_to(vault) and not gnupg_home.is_relative_to(dest_dir), "keyring inside source/dest")
    require(dest_dir.is_dir(), "destination directory missing")
    require(dest_dir.stat().st_mode & 0o077 == 0, "destination must be owner-only (0700)")
    require(vault.parent.parent == Path(tempfile.gettempdir()).resolve()
            and vault.parent.name.startswith("collective-lab-") and vault.name == "vault"
            and dest_dir == vault.parent / "artifacts" and gnupg_home == vault.parent / "gnupg",
            "synthetic-only fixture paths required")
    with (vault / ".brain/write.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return snapshot(vault, dest_dir, gnupg_home, recipient, on_staged)

def snapshot(vault, dest_dir, gnupg_home, recipient, on_staged):
    entries, excluded = inventory(vault)
    before = {e["path"]: e["sha256"] for e in entries}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for e in entries:
            data = (vault / e["path"]).read_bytes()
            require(sha_bytes(data) == e["sha256"], "source changed during snapshot")
            info = tarfile.TarInfo(f"vault/{e['path']}"); info.size = len(data); info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
        manifest = {"version": "lab-v1", "revision": history_head(vault),
                    "scopes": {"proj-a": "projects/proj-a", "proj-b": "projects/proj-b"},
                    "published": ["proj-a"], "files": entries, "excluded": excluded}
        blob = json.dumps(manifest, sort_keys=True).encode()
        info = tarfile.TarInfo("manifest.json"); info.size = len(blob); info.mtime = 0
        tar.addfile(info, io.BytesIO(blob))
    if on_staged: on_staged()  # test hook: simulate concurrent edit / interruption
    after_entries, _ = inventory(vault)
    require({e["path"]: e["sha256"] for e in after_entries} == before,
            "source changed during snapshot; aborting without an artifact")
    name = f"bundle-{secrets.token_hex(16)}.gpg"
    with tempfile.TemporaryDirectory(dir=dest_dir) as staging:
        part = Path(staging) / name
        r = gpg(gnupg_home, "--trust-model", "always", "-e", "-r", recipient, "-o", str(part), "-", inp=buf.getvalue())
        require(r.returncode == 0, f"encryption failed: {r.stderr.decode(errors='replace')[:200]}")
        sidecar = part.with_suffix(".gpg.sha256")
        sidecar.write_text(sha_bytes(part.read_bytes()) + "\n")
        os.link(sidecar, dest_dir / sidecar.name)
        try:
            os.link(part, dest_dir / name)  # final commit; cannot overwrite a previous generation
        except BaseException:
            (dest_dir / sidecar.name).unlink()
            raise
    return dest_dir / name, manifest

def restore_backup(artifact: Path, dest_root: Path, gnupg_home: Path):
    dest_root = dest_root.resolve()
    require(dest_root != LIVE_VAULT and not dest_root.is_relative_to(LIVE_VAULT),
            "refusing the live vault: lab is synthetic-only")
    require(dest_root.is_dir() and not any(dest_root.iterdir()),
            "restore destination must be a new empty directory")
    require(dest_root.stat().st_mode & 0o077 == 0, "restore destination must be owner-only (0700)")
    r = gpg(gnupg_home, "-d", str(artifact))
    require(r.returncode == 0 and r.stdout, "decrypt failed (wrong identity or corruption)")
    seen = {}
    with tarfile.open(fileobj=io.BytesIO(r.stdout), mode="r:") as tar:
        members = tar.getmembers()
        for m in members:
            require(not m.issym() and not m.islnk(), f"link member refused: {m.name}")
            require(not Path(m.name).is_absolute() and ".." not in Path(m.name).parts,
                    f"unsafe member path: {m.name}")
        manifest = json.loads(tar.extractfile("manifest.json").read())
        for m in members:
            if m.name == "manifest.json": continue
            seen[m.name.removeprefix("vault/")] = tar.extractfile(m).read()
    expect = {e["path"]: e["sha256"] for e in manifest["files"]}
    got = {k: sha_bytes(v) for k, v in seen.items()}
    require(got == expect, "restored bytes differ from encrypted manifest")
    for rel, data in seen.items():  # write only after every hash verifies in memory
        target = dest_root / "vault" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return manifest, seen

def make_fixture(root: Path):
    vault = root / "vault"; gnupg_home = root / "gnupg"; dest = root / "artifacts"
    for d in (vault / "projects/proj-a", vault / "projects/proj-b", vault / "shared",
              vault / "00-inbox", vault / "assets", vault / ".brain", dest):
        d.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700); os.chmod(gnupg_home.parent, 0o700)
    (vault / "_meta").mkdir()
    (vault / "_meta/schema.md").write_text("# Synthetic schema v1\n")
    (vault / "Dashboard.md").write_text("# Lab dashboard\n[[projects/proj-a/fact]]\n")
    (vault / "projects/proj-a/fact.md").write_text(
        "---\ntitle: Lab fact\nproject: proj-a\ntype: fact\nstatus: verified\nsource: 'fixture:1'\n---\n\nlabword alpha v1\n")
    (vault / "projects/proj-a/ref.md").write_text("See [[projects/proj-a/fact]].\n")
    (vault / "projects/proj-b/other.md").write_text("# Other\n\nbeta word\n")
    (vault / "shared/common.md").write_text("# Shared\n\ncommon word\n")
    (vault / "assets/blob.bin").write_bytes(bytes(range(256)))
    (vault / ".brain/metrics.jsonl").write_text('{"kind":"search"}\n')  # excluded
    cli_root = root; (cli_root / "brain").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "brain/brain.py", cli_root / "brain/brain.py")
    shutil.copyfile(ROOT / "brain/unimatrix.html", cli_root / "brain/unimatrix.html")
    # CLI-driven history in the fixture only (two versions of one note).
    env = {**os.environ, "BRAIN_NO_METRICS": "1"}
    def run(*a): subprocess.run([sys.executable, str(cli_root / "brain/brain.py"), *a],
                                cwd=cli_root, env=env, check=True, capture_output=True, text=True, timeout=30)
    run("remember", "--project", "proj-a", "--title", "History note", "--type", "fact",
        "--body", "historyword version one", "--source", "fixture:history")
    run("remember", "--project", "proj-a", "--title", "History note", "--type", "fact",
        "--body", "historyword version two", "--source", "fixture:history")
    require((vault / ".brain/history.git/HEAD").exists(), "fixture history missing")
    return vault, gnupg_home, dest, cli_root

def make_key(home: Path, email: str):
    home.mkdir(parents=True, exist_ok=True); os.chmod(home, 0o700)
    params = f"Key-Type: RSA\nKey-Length: 2048\nSubkey-Type: RSA\nSubkey-Length: 2048\nName-Real: Lab\nName-Email: {email}\n%no-protection\n%commit\n"
    r = gpg(home, "--gen-key", "--batch", inp=params.encode())
    require(r.returncode == 0, f"keygen failed: {r.stderr.decode(errors='replace')[:200]}")
    listing = gpg(home, "--list-keys", "--with-colons").stdout.decode()
    for line in listing.splitlines():
        if line.startswith("pub:"):
            return line.split(":")[4]
    raise RuntimeError("no key generated")

def main():
    with tempfile.TemporaryDirectory(prefix="collective-lab-") as td:
        root = Path(td)
        vault, gnupg_home, dest, cli_root = make_fixture(root)
        keyid = make_key(gnupg_home, "lab@example.invalid")
        wrong_home = root / "gnupg-wrong"; make_key(wrong_home, "other@example.invalid")
        expect, _excluded = inventory(vault)

        # Guard: live vault refused without touching it.
        try:
            create_backup(LIVE_VAULT, dest, gnupg_home, keyid); require(False, "live vault accepted")
        except RuntimeError as e: require("synthetic-only" in str(e), str(e))

        artifact, manifest = create_backup(vault, dest, gnupg_home, keyid)
        require(artifact.name.startswith("bundle-") and artifact.suffix == ".gpg", "opaque artifact name")
        require({e["path"]: e["sha256"] for e in manifest["files"]} ==
                {e["path"]: e["sha256"] for e in expect}, "manifest != independent inventory")
        require(".brain/metrics.jsonl" in manifest["excluded"], "metrics not excluded")
        require(not any("gnupg" in e["path"] or e["path"].endswith(".part") for e in manifest["files"]),
                "key material in archive")
        digest = (dest / (artifact.name + ".sha256")).read_text().strip()
        require(digest == sha_bytes(artifact.read_bytes()), "digest sidecar mismatch")
        require(manifest["revision"] not in ("none", "unreadable"), "history revision missing")
        second, _ = create_backup(vault, dest, gnupg_home, keyid)
        require(second != artifact and sha_bytes(artifact.read_bytes()) == digest, "earlier generation replaced")
        from unittest.mock import patch
        original_link = os.link
        def interrupt(src, dst):
            if dst.suffix == ".gpg": raise InterruptedError("publication stopped")
            original_link(src, dst)
        prior_files = set(dest.iterdir())
        with patch.object(os, "link", interrupt):
            try: create_backup(vault, dest, gnupg_home, keyid)
            except InterruptedError: pass
            else: raise RuntimeError("interruption ignored")
        require(set(dest.iterdir()) == prior_files, "partial generation published")

        # Changed source during snapshot: no new artifact, earlier one intact.
        before_names = sorted(p.name for p in dest.iterdir())
        def mutate(): (vault / "projects/proj-a/fact.md").write_text("# mutated concurrently\n")
        try:
            create_backup(vault, dest, gnupg_home, keyid, on_staged=mutate); require(False, "concurrent edit accepted")
        except RuntimeError as e: require("changed during snapshot" in str(e), str(e))
        require(sorted(p.name for p in dest.iterdir()) == before_names, "failed snapshot published something")
        orig = [e for e in expect if e["path"] == "projects/proj-a/fact.md"][0]
        require(orig["sha256"] != sha_bytes((vault / "projects/proj-a/fact.md").read_bytes()), "mutation lost")

        # Symlink in source: fail visibly.
        link = vault / "projects/proj-b/link.md"; link.symlink_to("../proj-a/fact.md")
        try:
            create_backup(vault, dest, gnupg_home, keyid); require(False, "symlink accepted")
        except RuntimeError as e: require("symlink" in str(e), str(e))
        link.unlink()
        (vault / "projects/proj-a/fact.md").write_text(
            "---\ntitle: Lab fact\nproject: proj-a\ntype: fact\nstatus: verified\nsource: 'fixture:1'\n---\n\nlabword alpha v1\n")

        # Wrong identity, corruption, truncation: fail, destination stays empty.
        wrong_dest = root / "wrong-out"; wrong_dest.mkdir(); os.chmod(wrong_dest, 0o700)
        try: restore_backup(artifact, wrong_dest, wrong_home); require(False, "wrong identity decrypted")
        except RuntimeError as e: require("decrypt failed" in str(e), str(e))
        require(not any(wrong_dest.iterdir()), "wrong-identity restore wrote files")
        corrupt = root / "corrupt.gpg"; blob = bytearray(artifact.read_bytes()); blob[-10] ^= 0xFF
        corrupt.write_bytes(bytes(blob))
        corrupt_dest = root / "corrupt-out"; corrupt_dest.mkdir(); os.chmod(corrupt_dest, 0o700)
        try: restore_backup(corrupt, corrupt_dest, gnupg_home); require(False, "corruption decrypted")
        except RuntimeError as e: require("decrypt failed" in str(e), str(e))
        require(not any(corrupt_dest.iterdir()), "corrupt restore wrote files")
        trunc = root / "trunc.gpg"; trunc.write_bytes(artifact.read_bytes()[:100])
        trunc_dest = root / "trunc-out"; trunc_dest.mkdir(); os.chmod(trunc_dest, 0o700)
        try: restore_backup(trunc, trunc_dest, gnupg_home); require(False, "truncated decrypted")
        except RuntimeError as e: require("decrypt failed" in str(e), str(e))
        require(not any(trunc_dest.iterdir()), "truncated restore wrote files")

        # Nonempty destination refused and unchanged; source artifact unchanged.
        busy = root / "busy-out"; busy.mkdir(); os.chmod(busy, 0o700); (busy / "keep.txt").write_text("keep\n")
        art_hash = sha_bytes(artifact.read_bytes())
        try: restore_backup(artifact, busy, gnupg_home); require(False, "nonempty dest accepted")
        except RuntimeError as e: require("empty" in str(e), str(e))
        require((busy / "keep.txt").read_text() == "keep\n", "busy destination modified")
        require(sha_bytes(artifact.read_bytes()) == art_hash, "source artifact modified")

        # Happy path into a new empty root; history + CLI qualification there.
        restored = root / "restored"; restored.mkdir(); os.chmod(restored, 0o700)
        man2, _seen = restore_backup(artifact, restored, gnupg_home)
        require(history_head(restored / "vault") == manifest["revision"] == man2["revision"],
                "history HEAD differs after restore")
        actual = {str(p.relative_to(restored / "vault")): sha_bytes(p.read_bytes())
                  for p in (restored / "vault").rglob("*") if p.is_file()}
        expected = {str(p.relative_to(vault)): sha_bytes(p.read_bytes())
                    for p in vault.rglob("*") if p.is_file() and str(p.relative_to(vault)) not in EXCLUDED}
        require(actual == expected, "restored inventory differs from source")
        gitdir = restored / "vault/.brain/history.git"
        subprocess.run(["git", f"--git-dir={gitdir}", "fsck", "--full"], check=True, capture_output=True)
        log = subprocess.run(["git", f"--git-dir={gitdir}", "log", "--format=%H"], capture_output=True, text=True)
        require(log.returncode == 0 and len(log.stdout.split()) >= 2, "history log broken")
        prior = subprocess.run(["git", f"--git-dir={gitdir}", "show",
                                f"{log.stdout.split()[1]}:projects/proj-a/history-note.md"],
                               capture_output=True, text=True)
        require("version one" in prior.stdout, "prior note version not retrievable")
        (restored / "brain").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "brain/brain.py", restored / "brain/brain.py")
        shutil.copyfile(ROOT / "brain/unimatrix.html", restored / "brain/unimatrix.html")
        env = {**os.environ, "BRAIN_NO_METRICS": "1"}
        def run(*a):
            return subprocess.run([sys.executable, str(restored / "brain/brain.py"), *a],
                                  cwd=restored, env=env, check=True, capture_output=True, text=True, timeout=60)
        stats = json.loads(run("index", "--full").stdout)
        require(stats["notes"] >= 4, "restored index incomplete")
        doctor = json.loads(run("doctor").stdout)
        require(doctor["health"]["backup"]["state"] == "unknown",
                "restored doctor must not claim production backup")
        (restored / "index").mkdir(exist_ok=True)
        (restored / "index/backup-status.json").write_text(json.dumps(
            {"state": "lab-only", "kind": "gpg", "last_success": "2026-12-29",
             "last_verified_restore": "2026-12-29"}))
        doctor = json.loads(run("doctor").stdout)
        require(doctor["health"]["backup"]["state"] == "lab-only", "lab-only status not reported")
        resume = run("resume", "--project", "proj-a").stdout
        require("historyword" in resume, "restored resume lost handoff/fact")
        hits = json.loads(run("search", "labword", "--project", "proj-a", "--json").stdout)["passages"]
        require(any("labword alpha v1" in p["text"] for p in hits), "restored search lost fact")
        require(not json.loads(run("search", "labword", "--project", "proj-b", "--json").stdout)["passages"],
                "restored project isolation failed")
        require(man2["published"] == ["proj-a"], "projection authorization changed")
        run("graph-index", "--project", "proj-a", "--unimatrix")
        folder = restored / "index/unimatrix"
        require({p.name for p in folder.iterdir()} == {"proj-a.html", "index.html"}, "foreign projection")
        html = (folder / "proj-a.html").read_text()
        data = json.loads(html.split('<script id="data" type="application/json">')[1].split("</script>")[0])
        scope = man2["scopes"]["proj-a"]
        scoped = {name for name in expected if name.startswith(scope + "/") and name.endswith(".md")}
        newer, = [name for name in scoped if name.startswith(f"{scope}/history-note-")]
        links = {(e["source"], e["target"], e["relation"]) for e in data["links"]}
        require({n["id"] for n in data["nodes"]} == scoped and links == {
            (f"{scope}/ref.md", f"{scope}/fact.md", "references"),
            (newer, f"{scope}/history-note.md", "supersedes"),
        }, "restored scope or links differ")
        print(f"PASS encrypted lab drill: {len(manifest['files'])} files, "
              f"artifact {artifact.stat().st_size} bytes, revision {manifest['revision'][:8]}; "
              "wrong-key/corrupt/truncated/concurrent/symlink/nonempty all refused")

if __name__ == "__main__":
    main()
