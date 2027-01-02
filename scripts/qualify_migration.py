#!/usr/bin/env python3
"""Migration and rollback qualification on a synthetic copy of an install.

    python3 scripts/qualify_migration.py [--from main] [--to HEAD] [--json out.json]

Builds a representative installation from the `--from` revision in a temp
dir, laid out like ~/collective (code + vault/ + index/): a vault with
notes and its .brain history written by that revision's own brain, its
derived index, and a mission written by the autonomy-repair Queen
(origin/candidate/borg-autonomy-repair) in index/swarms/. Then it follows
docs/ascension/INSTALL.md: back up index/, put the `--to` code in place
(tracked files only, like a checkout; data untouched), check that notes,
search results and missions carry over and that a new mission runs, then
roll back (restore the old code, remove the files only the new code has,
move new missions aside) and check that the old code sees exactly what it
saw before. Restoring index/ from the backup is checked too.

Everything is synthetic and local (HOME and XDG in temp dirs, a scripted
drone). It never reads or writes a real ~/collective, except with
`--data INSTALL`: then vault/, index/ and sessions/ of that install are copied
(it is only read), and the report names counts, never titles or note paths.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
QUERIES = ["unimatrix", "drone sandbox", "synthetic migration marker"]
FAKE_DRONE = (
    "import json, sys\n"
    "prompt, result = sys.argv[1], sys.argv[2]\n"
    "json.dump({'summary': 'migrated drone ok', 'executor': 'fake',"
    " 'usage': {'promptTokens': 3, 'completionTokens': 2, 'costUsd': 0.0}}, open(result, 'w'))\n"
)


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(REPO), *args], check=True, capture_output=True).stdout


def extract(rev: str, dest: Path) -> list[str]:
    data = git("archive", "--format=tar", rev)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        names = [m.name for m in tf.getmembers() if m.isfile()]
        tf.extractall(dest, filter="data")
    return names


def run(argv, env, cwd, check=True):
    r = subprocess.run(argv, env=env, cwd=str(cwd), capture_output=True, text=True, timeout=180)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, argv))} -> {r.returncode}: {(r.stderr or r.stdout)[-600:]}")
    return r


def vault_hashes(install: Path) -> dict:
    out = {}
    for p in sorted((install / "vault").rglob("*")):
        if p.is_file() and ".brain" not in p.parts:
            out[str(p.relative_to(install))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def fingerprint(install: Path, env: dict) -> dict:
    brain = ["sh", str(install / "bin" / "brain")]
    doctor = run([*brain, "doctor"], env, install).stdout
    searches = {}
    for q in QUERIES:
        r = run([*brain, "search", q, "--project", "all", "--json"], env, install, check=False)
        try:
            data = json.loads(r.stdout)
        except ValueError:
            data = {}
        hits = data.get("passages", data.get("results", [])) if isinstance(data, dict) else data
        searches[q] = [h.get("path") for h in hits if isinstance(h, dict)][:5] if isinstance(hits, list) else []
    notes = run([*brain, "list"], env, install, check=False).stdout
    history = install / "vault" / ".brain" / "history.git"
    head = run(["git", "--git-dir", str(history), "rev-parse", "HEAD"], env, install, check=False).stdout.strip() \
        if history.exists() else None
    listed = json.loads(run([*brain, "swarm", "list"], env, install).stdout)["swarms"]
    return {"vault": vault_hashes(install), "searches": searches, "noteCount": len(notes.splitlines()),
            "doctorHead": doctor.splitlines()[:3], "historyHead": head,
            "missions": {m["id"]: (m["state"], m["wave"], (m.get("verification") or {}).get("status")) for m in listed}}


def sample_queries(vault: Path, n: int = 40) -> list:
    """Titles of notes spread over the vault: each has an answer."""
    notes = [p for p in sorted(vault.rglob("*.md")) if ".brain" not in p.parts and "_meta" not in p.parts]
    out = []
    for p in notes[::max(1, len(notes) // n)]:
        m = re.search(r"^title:\s*(.+)$", p.read_text(encoding="utf-8", errors="replace"), re.M)
        words = re.findall(r"[A-Za-z0-9]{3,}", m.group(1)) if m else []
        if len(words) >= 2:
            out.append(" ".join(words[:6]))
    return out


def same_hits(a: dict, b: dict) -> bool:
    """Same notes found for each query. Order can shift between near ties as
    the index records usage, so order is compared only after an index restore."""
    return {q: sorted(v) for q, v in a.items()} == {q: sorted(v) for q, v in b.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="old", default="main")
    ap.add_argument("--to", dest="new", default="HEAD")
    ap.add_argument("--autonomy", default="origin/candidate/borg-autonomy-repair")
    ap.add_argument("--data", type=Path, help="rehearse on a copy of this install's data")
    ap.add_argument("--json")
    a = ap.parse_args()
    checks: list = []
    searches_by_phase: dict = {}

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:400]})

    tmp = Path(tempfile.mkdtemp(prefix="borg-migrate-"))
    try:
        install = tmp / "collective"
        install.mkdir()
        (tmp / "home").mkdir()
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TERM")}
        env.update(HOME=str(tmp / "home"), XDG_CONFIG_HOME=str(tmp / "cfg"), BRAIN_NO_METRICS="1",
                   BORG_SWARM_DIR=str(install / "index" / "swarms"), PYTHONDONTWRITEBYTECODE="1",
                   GIT_AUTHOR_NAME="synthetic", GIT_AUTHOR_EMAIL="synthetic@example.invalid",
                   GIT_COMMITTER_NAME="synthetic", GIT_COMMITTER_EMAIL="synthetic@example.invalid")

        # 1. A representative install at the old revision, with its own data.
        old_files = extract(a.old, install)
        brain = ["sh", str(install / "bin" / "brain")]
        if a.data:
            for part in ("vault", "index", "sessions"):
                if (a.data / part).is_dir():
                    shutil.copytree(a.data / part, install / part, dirs_exist_ok=True, symlinks=True)
            QUERIES[:] = sample_queries(install / "vault")
            run([*brain, "index"], env, install)
        else:
            shutil.copytree(REPO / "fixtures" / "vault-synthetic", install / "vault", dirs_exist_ok=True)
            run([*brain, "index", "--full"], env, install)
            for i, title in enumerate(["Synthetic migration marker", "Drone sandbox decision", "Unimatrix rollout note"]):
                run([*brain, "remember", "--title", title, "--type", "decision", "--status", "verified",
                     "--project", "unimatrix", "--body", f"Synthetic note {i} for the migration rehearsal.",
                     "--source", "qualify_migration"], env, install)
            auto_brain = tmp / "autonomy_brain.py"
            auto_brain.write_bytes(git("show", f"{a.autonomy}:brain/brain.py"))
            run([sys.executable, str(auto_brain), "swarm", "deploy", "legacy autonomy mission", "--cwd",
                 str(tmp / "ws-legacy"), "--new"], env, install)
        settings = install / "index" / "borg-settings.json"
        settings_bytes = settings.read_bytes() if settings.exists() else None
        legacy = sorted((install / "index" / "swarms").glob("*.json"))
        check("representative install seeded (notes, index, history, legacy mission)",
              legacy and (install / "index" / "brain.db").exists(), [p.name for p in legacy])
        f0 = fingerprint(install, env)
        searches_by_phase["f0"] = f0["searches"]
        legacy_bytes = {p.name: p.read_bytes() for p in legacy}

        # 2. Back up index/ (INSTALL.md step 1).
        backup = tmp / "index-backup"
        shutil.copytree(install / "index", backup)

        # 3. Migrate: the new code in place, tracked files only.
        new_files = extract(a.new, install)
        f1 = fingerprint(install, env)
        searches_by_phase["f1"] = f1["searches"]
        # The schema is part of the code: it may change, but only to the new revision's text.
        schema = "vault/_meta/schema.md"
        changed = sorted(p for p in {*f0["vault"], *f1["vault"]} if f0["vault"].get(p) != f1["vault"].get(p))
        check("migration leaves every vault file byte-identical, except the note schema that comes with the code",
              not changed or (changed == [schema] and (install / schema).read_bytes() == git("show", f"{a.new}:{schema}")),
              changed)
        check("vault history is untouched", f1["historyHead"] == f0["historyHead"], f1["historyHead"])
        check("the same notes are listed", f1["noteCount"] == f0["noteCount"], (f0["noteCount"], f1["noteCount"]))
        check("the rehearsal searches are not vacuous", all(f0["searches"].values()), f0["searches"])
        check("search finds the same top notes without a rebuild", same_hits(f1["searches"], f0["searches"]),
              json.dumps({"before": f0["searches"], "after": f1["searches"]}))
        check("every mission keeps its state and verdict", f1["missions"] == f0["missions"], f1["missions"])
        ids = set(f1["missions"])
        check("the legacy mission is visible to the new Queen",
              {json.loads(b)["id"] for b in legacy_bytes.values()} <= ids, sorted(ids))
        check("the operator's settings file is untouched",
              (settings.read_bytes() if settings.exists() else None) == settings_bytes)
        if settings_bytes is not None:  # today's budget of the copied install may be used up
            settings.write_text("{}")
        fake = tmp / "drone.py"
        fake.write_text(FAKE_DRONE)
        env_run = dict(env, BORG_DRONE_CMD=f"{sys.executable} {fake} {{prompt}} {{result}}")
        plan = tmp / "plan.json"
        plan.write_text(json.dumps({"waves": [{"name": "W", "tasks": [{"id": "t1", "role": "gatherer", "title": "post-migration task"}]}]}))
        dep = json.loads(run([*brain, "swarm", "deploy", "post-migration mission", "--plan", str(plan),
                              "--cwd", str(tmp / "ws-new"), "--new"], env_run, install).stdout)
        run([*brain, "swarm", "run", dep["id"]], env_run, install)
        new_sw = json.loads((install / "index" / "swarms" / f"{dep['id']}.json").read_text())
        if settings_bytes is not None:
            settings.write_bytes(settings_bytes)
        check("a new mission runs to completion after migration, unverified as nobody reviewed it",
              new_sw.get("lastCheckpoint") == "All waves complete; unverified: no independent review was planned",
              new_sw.get("lastCheckpoint"))
        sub = run([sys.executable, str(install / "bin" / "unimatrix"), "--help"], env, install, check=False)
        check("the standalone harness starts from the migrated install", sub.returncode == 0, sub.stderr[-200:])

        # 4. Roll back (INSTALL.md "Rollback").
        only_new = sorted(set(new_files) - set(old_files))
        for rel in only_new:
            (install / rel).unlink(missing_ok=True)
        extract(a.old, install)
        aside = install / "index" / "swarms-ascension"
        aside.mkdir()
        for p in (install / "index" / "swarms").glob("*.json"):
            if p.name not in legacy_bytes:
                p.rename(aside / p.name)
        f2 = fingerprint(install, env)
        searches_by_phase["f2"] = f2["searches"]
        check("after rollback the old code sees byte-identical vault files", f2["vault"] == f0["vault"])
        check("after rollback the same notes and search results",
              f2["noteCount"] == f0["noteCount"] and same_hits(f2["searches"], f0["searches"]),
              json.dumps({"before": f0["searches"], "after": f2["searches"]}))
        check("after rollback every mission has its earlier state", f2["missions"] == f0["missions"])
        check("legacy mission file preserved byte-for-byte through migration and rollback",
              all((install / "index" / "swarms" / n).read_bytes() == b for n, b in legacy_bytes.items()))
        leftovers = [rel for rel in only_new if (install / rel).exists()]
        check("no new-code files left after rollback", not leftovers, leftovers[:10])
        check("the old code runs after rollback", run([*brain, "doctor"], env, install, check=False).returncode == 0)

        # 5. Index restore path.
        shutil.rmtree(install / "index")
        shutil.copytree(backup, install / "index")
        f3 = fingerprint(install, env)
        searches_by_phase["f3"] = f3["searches"]
        check("restoring index/ from the backup gives the pre-migration state, ranking included",
              f3["searches"] == f0["searches"] and f3["noteCount"] == f0["noteCount"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    report = {"from": a.old, "to": a.new, "checks": checks, "ok": all(c["ok"] for c in checks),
              "searches": searches_by_phase}
    if a.data:
        report["checks"] = [{"name": c["name"], "ok": c["ok"]} for c in checks]
        report["searches"] = {k: sum(map(bool, v.values())) for k, v in searches_by_phase.items()}
        report["data"] = {"files": len(f0["vault"]), "notes": f0["noteCount"], "missions": len(f0["missions"]),
                          "queries": len(QUERIES)}
    print(json.dumps(report, indent=2))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=2) + "\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
