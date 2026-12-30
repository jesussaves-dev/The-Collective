"""M0 scaffold qualification: provenance, isolation, registries, inventory.

Pins the M0 gate only (see MASTER_PLAN.md G0.1-G0.7). Never touches the real
production tree: seeder tests run under a sandboxed HOME with a fake
collective/vault, and assert zero filesystem creation on refusal.
"""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEEDER = ROOT / "scripts" / "seed_dev_vault.sh"
ID_RE = re.compile(r"^drone:\d{2}:\d{6}-[0-9a-f]{8}$")


def run_seeder(home: Path, target: Path, source: Path | None = None):
    env = {**os.environ, "HOME": str(home)}
    cmd = ["sh", str(SEEDER), str(target)]
    if source is not None:
        cmd.append(str(source))
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


class FakeHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.vault = self.home / "collective" / "vault"
        (self.vault / "projects" / "unimatrix").mkdir(parents=True)
        (self.vault / "projects" / "unimatrix" / "note.md").write_text("synthetic\n")

    def tearDown(self):
        self._tmp.cleanup()

    def assert_refused_creates_nothing(self, target: Path, source=None):
        before = {str(p.relative_to(self.home))
                  for p in self.home.rglob("*")}
        r = run_seeder(self.home, target, source)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("refusing", r.stderr)
        after = {str(p.relative_to(self.home))
                 for p in self.home.rglob("*")}
        self.assertEqual(before, after, "refused seeder created filesystem entries")
        self.assertEqual(
            (self.vault / "projects" / "unimatrix" / "note.md").read_text(),
            "synthetic\n")


class TestSeederIsolation(FakeHome):
    def test_refuses_production_root(self):
        self.assert_refused_creates_nothing(self.home / "collective")

    def test_refuses_inside_production_repo(self):
        self.assert_refused_creates_nothing(self.home / "collective" / "evil")

    def test_refuses_inside_source_vault(self):
        self.assert_refused_creates_nothing(self.vault / "dev-copy")

    def test_refuses_ancestor_of_source_vault(self):
        # HOME itself is an ancestor of the source vault: seeder must refuse
        # and create no vault/index dirs directly under HOME.
        r = run_seeder(self.home, self.home)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse((self.home / "vault").exists())
        self.assertFalse((self.home / "index").exists())

    def test_refuses_symlink_target(self):
        link2 = self.home / "link2"
        link2.symlink_to(self.vault)
        r2 = run_seeder(self.home, link2 / "sub")
        self.assertEqual(r2.returncode, 2, r2.stdout + r2.stderr)
        self.assertFalse((self.vault / "sub").exists())

    def test_happy_path_copies_markdown_only(self):
        (self.vault / ".brain").mkdir()
        (self.vault / ".brain" / "secret.md").write_text("hidden\n")
        target = self.home / "dev-vault"
        r = run_seeder(self.home, target)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        copied = target / "vault" / "projects" / "unimatrix" / "note.md"
        self.assertEqual(copied.read_text(), "synthetic\n")
        self.assertFalse((target / "vault" / ".brain").exists())


class TestBaselineProvenance(unittest.TestCase):
    def test_baseline_pins_commit_tag_and_isolation(self):
        text = (ROOT / "BASELINE.md").read_text()
        self.assertIn("ce1404eb0b5b14ea52a96813909cde8b5e087984", text)
        self.assertIn("borg-v1.0.0-qualified", text)
        self.assertIn("196/196", text)
        self.assertIn("never written", text)


class TestSyntheticVault(unittest.TestCase):
    def test_fixture_structure_and_no_production_notes(self):
        vault = ROOT / "fixtures" / "vault-synthetic"
        notes = sorted(p.relative_to(vault) for p in vault.rglob("*.md"))
        self.assertIn(Path("projects/unimatrix/overview.md"), notes)
        self.assertIn(Path("projects/unimatrix/operation-unimatrix-01.md"), notes)
        for p in vault.rglob("*.md"):
            self.assertNotIn("projects/collective", p.read_text())


class TestDroneRegistry(unittest.TestCase):
    def setUp(self):
        self.drones = json.loads((ROOT / "designations.json").read_text())["drones"]

    def test_internal_ids_hex_unique_and_display_independent(self):
        ids = [d["internalId"] for d in self.drones]
        self.assertEqual(len(ids), len(set(ids)))
        for d in self.drones:
            self.assertRegex(d["internalId"], ID_RE)
            # Hex-grammar IDs contain no display text: renumbering a display
            # designation cannot change the ID (DESIGNATIONS.md §5.3).

    def test_reserved_seats_unique_case_insensitive(self):
        for reserved in ("borg-queen", "seven-of-nine"):
            holders = [d for d in self.drones if d.get("reservedSeat") == reserved]
            self.assertEqual(len(holders), 1, reserved)
        displays = [d["display"].lower() for d in self.drones]
        self.assertEqual(displays.count("borg queen · queen · m0"), 1)
        # No non-reserved record may render the reserved displays.
        for d in self.drones:
            if d.get("reservedSeat") != "seven-of-nine":
                self.assertFalse(d["display"].lower().startswith("seven of nine"), d)
            if d.get("reservedSeat") != "borg-queen":
                self.assertFalse(d["display"].lower().startswith("borg queen"), d)

    def test_schema_fields_present(self):
        for d in self.drones:
            for key in ("internalId", "seat", "reservedSeat", "agentKind",
                        "instanceAlias", "display", "mission", "subgroup"):
                self.assertIn(key, d)


class TestProjectRegistry(unittest.TestCase):
    def setUp(self):
        self.reg = json.loads((ROOT / "project-registry.json").read_text())
        self.slugs = {p["slug"]: p for p in self.reg["projects"]}

    def resolve(self, rel_path: str, frontmatter_project: str | None,
                brain_project: str | None = None) -> str:
        # Rule under test (G0.5): BRAIN_PROJECT > projects/<slug>/ prefix >
        # vault-root frontmatter project: > unmapped shared/inbox slugs.
        if brain_project:
            return brain_project
        parts = Path(rel_path).parts
        if len(parts) >= 2 and parts[0] == "projects" and parts[1] in self.slugs:
            return parts[1]
        if frontmatter_project in self.slugs:
            return frontmatter_project
        return self.reg["unmapped"]["read"]

    def test_slug_map_and_fallback(self):
        self.assertIn("unimatrix", self.slugs)
        self.assertEqual(self.slugs["unimatrix"]["vaultRelPath"], "projects/unimatrix")
        self.assertEqual(self.reg["unmapped"]["read"], "shared")
        self.assertEqual(self.reg["unmapped"]["write"], "inbox")
        self.assertEqual(self.reg["unmapped"]["writeDir"], "00-inbox")
        self.assertEqual(self.reg["precedence"][0], "BRAIN_PROJECT")

    def test_every_fixture_note_resolves(self):
        vault = ROOT / "fixtures" / "vault-synthetic"
        for p in vault.rglob("*.md"):
            fm = None
            for line in p.read_text().splitlines():
                if line.startswith("project:"):
                    fm = line.split(":", 1)[1].strip().strip('"')
            slug = self.resolve(str(p.relative_to(vault)), fm)
            self.assertIn(slug, self.slugs, f"{p} resolved to unregistered {slug!r}")

    def test_objective_binding_exists_in_fixture(self):
        binding = self.slugs["unimatrix"]["objectiveBinding"]
        self.assertTrue((ROOT / "fixtures" / "vault-synthetic" / binding).exists())

    def test_brain_project_overrides_cwd_and_unmapped_fallback(self):
        self.assertEqual(
            self.resolve("projects/unimatrix/x.md", "unimatrix", "collective"),
            "collective")
        self.assertEqual(self.resolve("elsewhere/x.md", None), "shared")


class TestInventory(unittest.TestCase):
    def test_inventory_matches_baseline(self):
        baseline = Path.home() / "collective"
        # M0 mandates baseline read access (G0.1); a missing baseline is a
        # gate failure, never a silent skip.
        self.assertTrue((baseline / "brain" / "brain.py").exists(),
                        "baseline brain.py must exist for G0.2")
        r = subprocess.run(
            ["python3", str(ROOT / "scripts" / "gen_inventory.py"),
             "--baseline", str(baseline), "--check"],
            capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        data = json.loads((ROOT / "docs" / "inventory.json").read_text())
        self.assertEqual(data["brain_subcommand_count"], 16)
        self.assertEqual(data["unimatrix_subcommand_count"], 8)
        self.assertEqual(data["router_export_count"], 33)


if __name__ == "__main__":
    unittest.main()
