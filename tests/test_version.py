"""Every user-facing surface reports the same release version.

The version lives in ``brain/brain.py`` (next to PROTOCOL_VERSION, so
brain.py still works copied alone). This suite pins that value and
checks the other surfaces against it: the CLIs, package.json,
install.sh, the CHANGELOG heading and the README badge.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EXPECTED = "1.0.0-beta.1"


def clean_env():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("BORG_", "BRAIN_", "UNIMATRIX_"))}
    env["BRAIN_NO_METRICS"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run(args):
    return subprocess.run(args, cwd=REPO, env=clean_env(), text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=60)


def brain_py():
    return str(REPO / "brain" / "brain.py")


def test_brain_py_version_constant():
    text = Path(brain_py()).read_text(encoding="utf-8")
    m = re.search(r'^VERSION = "([^"]+)"$', text, flags=re.M)
    assert m, "VERSION constant missing from brain/brain.py"
    assert m.group(1) == EXPECTED
    # Protocol and schema versions are a separate contract; unchanged.
    assert re.search(r'^PROTOCOL_VERSION = "2\.0"$', text, flags=re.M)
    assert re.search(r"^SCHEMA_VERSION = 3$", text, flags=re.M)


def test_brain_dash_version():
    r = run([sys.executable, brain_py(), "--version"])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"brain {EXPECTED}"


def test_brain_version_text_and_json():
    r = run([sys.executable, brain_py(), "version"])
    assert r.returncode == 0, r.stderr
    assert EXPECTED in r.stdout

    r = run([sys.executable, brain_py(), "version", "--json"])
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    assert payload["version"] == EXPECTED
    assert payload["protocol_version"] == "2.0"
    assert payload["schema_version"] == 3


def test_unimatrix_version():
    r = run([sys.executable, str(REPO / "bin" / "unimatrix"), "--version"])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"unimatrix {EXPECTED}"

    r = run([sys.executable, "-c", "import harness; print(harness.__version__)"])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == EXPECTED


def test_package_json_version():
    data = json.loads((REPO / "omp-extension" / "package.json").read_text(encoding="utf-8"))
    assert data["version"] == EXPECTED


def test_install_sh_version():
    r = run(["sh", str(REPO / "install.sh"), "--version"])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"install.sh {EXPECTED}"


def test_changelog_top_heading():
    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    heading = re.search(r"^## .+$", text, flags=re.M)
    assert heading, "no release heading in CHANGELOG.md"
    assert re.fullmatch(rf"## {re.escape(EXPECTED)} \(\d{{4}}-\d\d-\d\d\)", heading.group(0))


def test_readme_version_badge():
    text = (REPO / "README.md").read_text(encoding="utf-8")
    m = re.search(
        r"!\[Version: ([^\]]+)\]\(https://img\.shields\.io/badge/Version-"
        r"([0-9A-Za-z.\-]+)-[0-9a-f]+\)", text)
    assert m, "version badge not found in README.md"
    assert m.group(1) == EXPECTED
    # shields.io escaping: a literal hyphen in the value is doubled.
    assert m.group(2).replace("--", "-") == EXPECTED
