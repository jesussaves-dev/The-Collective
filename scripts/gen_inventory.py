#!/usr/bin/env python3
"""Generate docs/inventory.json from the read-only baseline (G0.2).

Extracts, without executing baseline code:
- top-level brain subcommands: literal `sub.add_parser("...")` in brain.py main()
- unimatrix sub-subcommands: literal `um_sub.add_parser("...")` plus the
  loop-generated names in the `for name, hlp in (...)` tuple (brain.py:2370-2377)
- router.ts exports: `^export (const|type|function|class|let) NAME` declarations

Usage: gen_inventory.py [--baseline DIR] [--check]
--check: exit 1 if committed docs/inventory.json differs from a fresh parse.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "inventory.json"


def parse_brain(text: str) -> dict:
    top = re.findall(r'\bsub\.add_parser\("([^"]+)"', text)
    uni = re.findall(r'\bum_sub\.add_parser\("([^"]+)"', text)
    m = re.search(r"for name, hlp in \(\s*(.*?)\)\s*:", text, re.S)
    if m:
        uni += re.findall(r'\("([^"]+)"', m.group(1))
    return {"top_level": top, "unimatrix": sorted(set(uni), key=uni.index) if uni else uni,
            "unimatrix_count": len(set(uni))}


def parse_router(text: str) -> list:
    names = re.findall(r"^export\s+(?:const|type|function|class|let)\s+(\w+)", text, re.M)
    return sorted(set(names))


def build(baseline: Path) -> dict:
    brain = parse_brain((baseline / "brain" / "brain.py").read_text())
    exports = parse_router(
        (baseline / "omp-extension" / "borg" / "router.ts").read_text())
    return {
        "baseline": "ce1404eb0b5b14ea52a96813909cde8b5e087984",
        "brain_subcommands": brain["top_level"],
        "brain_subcommand_count": len(brain["top_level"]),
        "unimatrix_subcommands": brain["unimatrix"],
        "unimatrix_subcommand_count": brain["unimatrix_count"],
        "router_exports": exports,
        "router_export_count": len(exports),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default=str(Path.home() / "collective"))
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    data = build(Path(args.baseline))
    rendered = json.dumps(data, indent=2) + "\n"
    if args.check:
        current = OUT.read_text() if OUT.exists() else ""
        if current != rendered:
            print("inventory drift: run scripts/gen_inventory.py", file=sys.stderr)
            return 1
        print(f"inventory ok: {data['brain_subcommand_count']} top-level, "
              f"{data['unimatrix_subcommand_count']} unimatrix, "
              f"{data['router_export_count']} router exports")
        return 0
    OUT.write_text(rendered)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
