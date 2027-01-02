#!/usr/bin/env python3
"""Measure evidence checks against the real history of a git repository.

Lines are quoted from an old commit, then checked against the files as they
are now, the way `brain recheck` does. What is expected comes from git and a
plain text search, not from the checker:

  valid   the quoted words are still in the file: a flag is a false alarm
  gone    the words are no longer in the file, or the file is gone: a flag is due
  planted a quotation with one word changed, absent from the file: must be caught

Reads the repository, writes nothing in it. Exit 1 if a target is missed:
every planted quotation caught, at most 5% of the valid ones flagged.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness.memory import load_brain_module  # noqa: E402


def git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace", check=True)
    return r.stdout


def flat(text: str) -> str:
    return " ".join(text.split())


def change_word(line: str, rng: random.Random) -> str:
    """The same line with one word or number replaced."""
    words = list(re.finditer(r"[A-Za-z]{3,}|\d+", line))
    m = rng.choice(words)
    new = str(int(m.group()) + 1) if m.group().isdigit() else m.group()[::-1] + "x"
    return line[:m.start()] + new + line[m.end():]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--back", type=int, default=15, help="how many commits ago the lines are quoted")
    ap.add_argument("--count", type=int, default=400)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    brain, rng = load_brain_module(), random.Random(a.seed)
    repo = a.repo.resolve()
    old = git(repo, "rev-parse", f"HEAD~{a.back}").strip()
    names = [n for n in git(repo, "ls-tree", "-r", "--name-only", old).splitlines()
             if re.search(r"\.(py|ts|mjs|js|sh|md|c|h|cpp|dts|toml|yml|yaml)$", n) and '"' not in n]
    changed = set(git(repo, "diff", "--name-only", old, "HEAD").splitlines())
    # Half the lines come from files that changed since: those are the hard ones.
    pools = [sorted(set(names) & changed), sorted(set(names) - changed)]
    pools = [p for p in pools if p]
    out: dict = {k: {"checked": 0, "flagged": 0, "no_verdict": 0, "wrong": []} for k in ("valid", "gone", "planted")}
    with tempfile.TemporaryDirectory(prefix="bench-evidence-") as d:
        was, now = Path(d, "old"), Path(d, "now")
        for commit, where in ((old, was), ("HEAD", now)):
            git(repo, "clone", "-q", "--shared", "--no-checkout", str(repo), str(where))
            git(where, "checkout", "-q", "--detach", git(repo, "rev-parse", commit).strip())
        for i in range(a.count * 20):
            if sum(out[k]["checked"] + out[k]["no_verdict"] for k in ("valid", "gone")) >= a.count:
                break
            name = rng.choice(pools[i % len(pools)])
            try:
                lines = Path(was, name).read_text().splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            if not lines:
                continue
            n = rng.randrange(len(lines))
            line = lines[n].strip()
            if not 15 <= len(line) <= 160 or not re.search(r"[A-Za-z]{3}", line):
                continue
            [r] = brain.check_evidence(f'EVIDENCE: {name}:{n + 1} "{line}"', was) or [None]
            if not r or r["authentic"] is not True:
                out["valid"]["wrong"].append(f"not found when quoted: {name}:{n + 1} {line}")
                out["valid"]["checked"] += 1
                out["valid"]["flagged"] += 1
                continue
            r["root"] = str(now)
            state, _why = brain._recheck_receipt(r)
            current = Path(now, name)
            kind = "valid" if current.is_file() and flat(line) in flat(current.read_text(errors="replace")) else "gone"
            row, due = out[kind], kind == "gone"
            flagged = state in ("changed", "missing")
            if state in ("unchecked", "unreachable"):
                row["no_verdict"] += 1
                row["wrong"].append(f"{state}: {name}:{n + 1} {line}")
            else:
                row["checked"] += 1
                row["flagged"] += flagged
                if flagged != due:
                    row["wrong"].append(f"{state}: {name}:{n + 1} {line}")
            false = change_word(line, rng)
            if flat(false) in flat("\n".join(lines)):
                continue
            [p] = brain.check_evidence(f'EVIDENCE: {name}:{n + 1} "{false}"', was) or [None]
            row = out["planted"]
            if p and p["authentic"] is not None:
                row["checked"] += 1
                row["flagged"] += p["authentic"] is False
            else:
                row["no_verdict"] += 1
            if not p or p["authentic"] is not False:
                row["wrong"].append(f"{name}:{n + 1} {false}")
    for kind, row in out.items():
        print(f"{kind:8} {row['checked']:5} checked  {row['flagged']:5} flagged  {row['no_verdict']:3} no verdict")
        for w in row["wrong"][:8]:
            print("   ", w[:200])
    if a.json:
        a.json.write_text(json.dumps(out, indent=2))
    v, p = out["valid"], out["planted"]
    ok = v["flagged"] + v["no_verdict"] <= 0.05 * (v["checked"] + v["no_verdict"]) and p["flagged"] == p["checked"] + p["no_verdict"] and v["checked"] and p["checked"]
    print("targets met" if ok else "TARGET MISSED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
