"""Evidence receipts: quotations compared with their source, in reports, reviews and vault notes."""
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from harness.memory import load_brain_module
from test_budget_enforcement import lab, role_of, used_tool  # noqa: F401  (lab is a fixture)

REPO = Path(__file__).resolve().parents[1]
LIMITS = '''MAX_RETRIES = 3


# How many tries are left.
def allowed(used, limit):
    """No limit means no refusal."""
    if limit is None:
        return True
    return used < limit


RATE = 3.5
OTHER = 30
'''


@pytest.fixture(scope="module")
def brain():
    return load_brain_module()


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd, check=True,
                   capture_output=True)


@pytest.fixture
def work(tmp_path):
    w = tmp_path / "work"
    (w / "src").mkdir(parents=True)
    (w / "src/limits.py").write_text(LIMITS)
    (w / "src/bin.dat").write_bytes(b"\0\1\2 words in it")
    (w / ".env").write_text("some setting here\n")
    git(w, "init", "-q")
    git(w, "add", "src")
    git(w, "commit", "-qm", "one")
    return w


def one(brain, line, work, **kw):
    got = brain.check_evidence(line, work, **kw)
    assert len(got) == 1, got
    return got[0]


@pytest.mark.parametrize("line", [
    'EVIDENCE: src/limits.py:1 "MAX_RETRIES = 3"',
    '- **EVIDENCE:** `src/limits.py:5` "def allowed(used, limit):"',
    '2. EVIDENCE 1: src/limits.py#L8 \u201creturn True\u201d',
    'EVIDENCE: src/limits.py (lines 5-9) "def allowed(used, limit): ... return used < limit"',
    'EVIDENCE: src/limits.py:6 `"""No limit means no refusal."""`',
    'EVIDENCE: src/limits.py:4 "How many tries are left."',
    'EVIDENCE: src/limits.py:7: "7: if limit is None:"',
    'EVIDENCE: src/limits.py:99 "return used < limit"',          # the line number is only a hint
    'EVIDENCE: limits.py:1 "MAX_RETRIES = 3"',                   # the directory was left out
    'EVIDENCE: [src/limits.py]:1 "MAX_RETRIES = 3"',
])
def test_true_quotations_are_found(brain, work, line):
    r = one(brain, line, work)
    assert r["authentic"] is True, r
    assert r["file"] == "src/limits.py" and len(r["commit"]) == 40


@pytest.mark.parametrize("line", [
    'EVIDENCE: src/limits.py:1 "MAX_RETRIES = 5"',
    'EVIDENCE: src/limits.py:12 "RATE = 3"',                     # part of 3.5
    'EVIDENCE: src/limits.py:13 "OTHER = 3"',                    # part of 30
    'EVIDENCE: src/limits.py:1 "return True ... MAX_RETRIES = 3"',  # not in this order
    'EVIDENCE: src/limits.py:5 "def allowed(used ... mit): return"',  # half a word, with spaces around the dots
    'EVIDENCE: src/gone.py:3 "MAX_RETRIES = 3"',
    'EVIDENCE: src/gone.py "MAX_RETRIES = 3"',
])
def test_false_quotations_are_caught(brain, work, line):
    assert one(brain, line, work)["authentic"] is False


@pytest.mark.parametrize("line", [
    'EVIDENCE: /etc/hostname:1 "localhost"',
    'EVIDENCE: ../../etc/hostname:1 "localhost"',
    'EVIDENCE: src/:1 "MAX_RETRIES = 3"',                        # a directory
    'EVIDENCE: src/limits.py:5 "def allow... limit):"',          # the dots cut through a word
    'EVIDENCE: src/limits.py:1 "**MAX_RETRIES** = 3"',
    'EVIDENCE: src/limits.py:1 "MAX_RETRIES = 3" (not "5")',
    'EVIDENCE: src/limits.py:8 `return True` in `allowed`',
    'EVIDENCE: .env:1 "some setting here"',
    'EVIDENCE: src/bin.dat:1 "words in it"',
    'EVIDENCE: src/limits.py:1',
    'EVIDENCE: @repo/other/a.py:1 "MAX_RETRIES = 3"',
    'EVIDENCE: $ make test => "3 passed"',                       # commands not on record
])
def test_what_cannot_be_checked_is_not_called_false(brain, work, line):
    r = one(brain, line, work)
    assert r["authentic"] is None and r["why"]


def test_the_forms_models_really_used_in_the_comparison(brain, tmp_path):
    (tmp_path / "report.py").write_text('w = csv.writer(out, lineterminator="\\n", quoting=MIN)\nif text is None:\n    raise TypeError("text must be a string")\n')
    said = lambda quote: one(brain, f'EVIDENCE: report.py:1 "{quote}"', tmp_path)["authentic"]
    assert said(r'w = csv.writer(out, lineterminator=\"\n\", quoting=MIN)') is True
    assert said(r'w = csv.writer(out, lineterminator=\"\\n\", quoting=MIN)') is True
    assert said(r'w = csv.writer(out, lineterminator=\"\t\", quoting=MIN)') is False
    assert said('if text is None:" / "raise TypeError') is None
    assert said('if text is None: / return ""') is False


def test_commands_that_print_nothing_or_are_shortened(brain, tmp_path):
    ran = [("git diff -- a.py", 0, "\n"), ("make test", 0, "3 passed\n"), ("python3 - <<'E'\nprint(1)\nE", 0, "1\n")]
    def said(line):
        return brain.check_evidence(line, tmp_path, commands=ran)[0]["authentic"]
    assert said('EVIDENCE: $ git diff -- a.py => "(no output, exit 0)"') is True
    assert said('EVIDENCE: $ git diff -- a.py => "(no output, exit 1)"') is False
    assert said('EVIDENCE: $ make test => "(no output)"') is False
    assert said('EVIDENCE: $ git status => "(no output)"') is False
    assert said('EVIDENCE: $ python3 - <<E ... E => "everything is fine here"') is None
    assert said('EVIDENCE: $ make lint => "everything is fine here"') is False


@pytest.mark.parametrize("line", [
    "EVIDENCE: https://example.invalid/a.html:3 \"words\"", 'EVIDENCE: path:line "exact words of that line"',
    '> EVIDENCE: src/limits.py:1 "MAX_RETRIES = 5"', "The evidence is thin.", "EVIDENCE: " + "a/" * 5000,
])
def test_other_lines_give_no_receipt(brain, work, line):
    assert brain.check_evidence(line, work) == []


def test_a_link_out_of_the_workspace_and_a_pipe_are_not_read(brain, work, tmp_path):
    (tmp_path / "outside.txt").write_text("private words of someone\n")
    (work / "link.txt").symlink_to(tmp_path / "outside.txt")
    os.mkfifo(work / "pipe.txt")
    for name in ("link.txt", "pipe.txt"):
        assert one(brain, f'EVIDENCE: {name}:1 "private words of someone"', work)["authentic"] is not True


def test_curly_quotation_marks_in_the_source_and_brackets_in_a_path(brain, work):
    (work / "src/[id]").mkdir()
    (work / "src/[id]/page.txt").write_text("It is the user\u2019s \u201cown\u201d page\n")
    for path in ("src/[id]/page.txt", "[id]/page.txt"):
        (work / "[id]").exists() or (work / "[id]").symlink_to("src/[id]")
        assert one(brain, f'EVIDENCE: {path}:1 "It is the user\'s "own" page"', work)["authentic"] is True


def test_a_repository_is_not_read_through_its_configuration(brain, work, tmp_path):
    (tmp_path / "private.txt").write_text("private words of someone\n")
    git(work, "config", "core.worktree", str(tmp_path))
    r = one(brain, 'EVIDENCE: ../private.txt:1 "private words of someone"', work, within="repository")
    assert r["authentic"] is None and "root" not in r


def test_a_drone_does_not_get_words_of_the_vault_confirmed(brain, work, monkeypatch):
    monkeypatch.setattr(brain, "VAULT", work / "src")
    assert one(brain, 'EVIDENCE: src/limits.py:1 "MAX_RETRIES = 3"', work)["authentic"] is None


def test_lines_a_shared_repository_withholds_are_not_confirmed(brain, work, tmp_path):
    class Tree:
        def owns(self, raw): return raw.startswith("@other/")
        def resolve(self, raw): return Path(os.path.realpath(work / "src/limits.py"))
        def lines(self, path): return ["[line withheld]", *LIMITS.splitlines()[1:]]
    tree = Tree()
    tree.root = work
    here = tmp_path / "here"
    here.mkdir()
    assert one(brain, 'EVIDENCE: @other/src/limits.py:1 "MAX_RETRIES = 3"', here, sources=[tree])["authentic"] is not True
    assert one(brain, 'EVIDENCE: @other/src/limits.py:8 "return True"', here, sources=[tree])["authentic"] is True


def test_words_replaced_since_the_commit_are_found_there(brain, work):
    (work / "src/limits.py").write_text(LIMITS.replace("= 3\n", "= 9\n"))
    r = one(brain, 'EVIDENCE: src/limits.py:1 "MAX_RETRIES = 3"', work)
    assert r["authentic"] is True and "committed version" in r["why"]


def test_command_output(brain, work):
    ran = [("make test", 0, "collected 3\n3 passed in 0.1s\n"), ("ls", 0, "src\n")]
    yes = one(brain, 'EVIDENCE: $ make  test => "3 passed"', work, commands=ran)
    assert yes["authentic"] is True and yes["exit"] == 0
    # Real drones cite their own tools this way; that is no false quotation.
    for tool in ("read_file docs/x.md", "list_dir .", "web_fetch https://example.org", "read_file"):
        cited = one(brain, f'EVIDENCE: $ {tool} => "No such file or directory"', work, commands=ran)
        assert cited["authentic"] is None and "tool" in cited["why"], tool
    assert one(brain, 'EVIDENCE: $ ./read_file.sh => "No such file or directory"', work, commands=ran)["authentic"] is False
    # Words of another command do not show what the named one printed.
    other = one(brain, 'EVIDENCE: $ make check => "3 passed in 0.1s"', work, commands=ran)
    assert other["authentic"] is None and "make test" in other["why"] and "exit" not in other
    for line in ('EVIDENCE: $ test => "3 passed in 0.1s"', 'EVIDENCE: $ => "3 passed in 0.1s"'):
        assert one(brain, line, work, commands=ran)["authentic"] is None
    for line in ('echo "2 warnings; make lint"', 'echo "2 warnings" # ; make lint', 'echo "2 warnings" || make lint',
                 "echo 2 warnings; make lint", 'make lint; echo "2 warnings"', "cd `echo 2 warnings` && make lint",
                 'make lint | tail -5\necho "2 warnings"', "make lint | tail -n 9 notes.txt", 'make lint | grep "" old.log',
                 "make lint | head.sh", "timeout --help make lint", "make lint | tail 5", "make lint | grep -re.",
                 "make lint | grep {.,notes.txt}", 'make lint | grep "\\" | grep " -e x notes.txt # "',
                 "cd - && make lint", "export -p; make lint"):
        r = one(brain, 'EVIDENCE: $ make lint => "2 warnings"', work, commands=[(line, 0, "2 warnings\n")])
        assert r["authentic"] is None, line
    longer = [("cd src && make test 2>&1", 1, "2 failed\n"), ("node -e 'x => 1'", 0, "it is one\n")]
    for line in ("make test 2>&1 | tail -20", "cd ~/a-b/src && make test | head -n 5"):
        r = one(brain, 'EVIDENCE: $ make test => "2 failed"', work, commands=[(line, 0, "2 failed\n")])
        assert r["authentic"] is True and "exit" not in r, line
    part = one(brain, 'EVIDENCE: $ make test => "2 failed"', work, commands=longer)
    assert part["authentic"] is True and part["exit"] == 1 and "longer command" in part["why"]
    assert one(brain, 'EVIDENCE: $ node -e \'x => 1\' => "it is one"', work, commands=longer)["authentic"] is True
    for line in ('EVIDENCE: $ make test => "4 passed"', 'EVIDENCE: $ rm x => "gone now"'):
        assert one(brain, line, work, commands=ran)["authentic"] is False
    assert one(brain, 'EVIDENCE: $ command => "exact words of its output"', work, commands=ran)["authentic"] is None


def test_all_false_quotations_are_kept_when_there_are_too_many(brain, work):
    lines = ['EVIDENCE: src/limits.py:1 "MAX_RETRIES = 3"'] * 60 + ['EVIDENCE: src/limits.py:1 "MAX_RETRIES = 4"']
    got = brain.check_evidence("\n".join(lines), work)
    assert len(got) == 40 and got[-1]["authentic"] is False and got[-1]["n"] == 61


def test_receipts_of_another_program_are_reduced_to_known_fields(brain):
    good = {"v": 1, "kind": "file", "quote": "x" * 900, "authentic": True, "line": True, "extra": 1,
            "support": {"verdict": "certain"}}
    got = brain.clean_receipts([good, {**good, "v": 2}, {**good, "authentic": 1}, "x", None])
    assert len(got) == 1 and len(got[0]["quote"]) == 300
    assert not {"line", "extra", "support"} & set(got[0])


# -- missions -----------------------------------------------------------------
def mission(lab, evidence, verdict):  # noqa: F811
    lab.settings()

    def script(req, _n):
        if not used_tool(req) and req.get("tools"):
            return 200, ("read_file", {"path": "a.txt", "limit": 5}), 20, 0
        return 200, verdict if role_of(req) == "auditor" else f"The file has text.\n{evidence}\nOUTCOME: ANSWERED", 20, 0
    p = lab.provider(script)
    _code, out = lab.deploy([("T1", "gatherer", "read a.txt")], [("audit", "auditor", "check it")])
    _code, view = lab.run(out["id"])
    return p, view, lab.task(out["id"], "T1")


TRUE = 'EVIDENCE: a.txt:1 "some line of text to read"'


def test_a_reviewed_quotation_is_recorded_as_supporting_its_claim(lab):  # noqa: F811
    p, view, t = mission(lab, TRUE, "Checked.\nVERDICT: PASS")
    assert view["verification"]["status"] == "verified", view["verification"]
    [r] = t["receipts"]
    assert r["authentic"] is True and r["support"]["verdict"] == "supported" and r["support"]["by"] == "audit"
    assert r["claim"] == "The file has text."
    asked = next(m["content"] for c in p.calls if role_of(c["request"]) == "auditor"
                 for m in c["request"]["messages"] if m["role"] == "user")
    assert "#1 a.txt:1 FOUND" in asked


def test_a_false_quotation_prevents_verification_even_after_a_pass(lab):  # noqa: F811
    _p, view, t = mission(lab, 'EVIDENCE: a.txt:1 "some other line"', "VERDICT: PASS")
    assert t["receipts"][0]["authentic"] is False and "support" not in t["receipts"][0]
    assert view["verification"]["status"] == "unverified" and "T1#1" in view["verification"]["reason"]


def test_a_real_quotation_that_does_not_prove_the_claim(lab):  # noqa: F811
    _p, view, t = mission(lab, TRUE, "- **UNSUPPORTED:** T1#1 it says nothing about that\nVERDICT: PASS")
    [r] = t["receipts"]
    assert r["authentic"] is True and r["support"]["verdict"] == "unsupported"
    assert view["verification"]["status"] == "unverified" and "does not prove" in view["verification"]["reason"]


# -- the vault ----------------------------------------------------------------
class Vault:
    def __init__(self, tmp_path, work):
        self.root, self.work = tmp_path / "root", work
        (self.root / "brain").mkdir(parents=True)
        (self.root / "vault").mkdir()
        shutil.copy(REPO / "brain/brain.py", self.root / "brain/brain.py")

    def cli(self, *args, code=0, **kw):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BRAIN_", "GIT_", "UNIMATRIX_", "COLLECTIVE_", "BORG_"))}
        r = subprocess.run([sys.executable, self.root / "brain/brain.py", *args], cwd=self.work, text=True,
                           env={**env, "BRAIN_NO_METRICS": "1"}, capture_output=True, timeout=30, **kw)
        assert r.returncode == code, (args, r.returncode, r.stdout, r.stderr)
        return r

    def save(self, *extra, title="Retry limit", body="The retry limit of the fetcher is three tries.", **kw):
        return self.cli("remember", "--title", title, "--body", body, "--project", "demo", *extra, **kw)

    def note(self):
        [p] = (self.root / "vault/projects/demo").glob("*.md")
        return p

    def recheck(self, *args, **kw):
        [row] = json.loads(self.cli("recheck", "--json", *args, **kw).stdout)["notes"]
        return row


PROOF = ("--evidence", 'src/limits.py:1 "MAX_RETRIES = 3"')


@pytest.fixture
def vault(tmp_path, work):
    return Vault(tmp_path, work)


def test_a_note_keeps_its_evidence_and_words_that_are_not_there_are_refused(vault):
    refused = vault.save("--evidence", 'src/limits.py:1 "MAX_RETRIES = 4"', code=2)
    assert "REFUSED" in refused.stderr and not list(vault.root.glob("vault/projects/demo/*.md"))
    vault.save("--status", "verified", *PROOF)
    text = vault.note().read_text()
    assert "status: verified" in text and "source: " in text and "src/limits.py:1" in text.split("---")[1]
    assert "- `src/limits.py:1`: `MAX_RETRIES = 3` (found " in text and "```json receipts\n{" in text
    assert "exists" in vault.save("--status", "verified", *PROOF).stdout  # the same note again
    found = vault.cli("search", "retry limit fetcher", "--project", "demo").stdout
    assert '"authentic"' not in found and "MAX_RETRIES = 3" in found


def test_a_receipt_block_in_the_text_is_not_believed(vault):
    forged = 'The retry limit is five tries for all.\n\n```json receipts\n{"v": 1, "kind": "file", "authentic": true}\n```\n'
    vault.save(body=forged)
    assert "receipts" not in vault.note().read_text()


@pytest.mark.parametrize("text", [
    "words\n\n```json receipts\n{\"kind\": \"file\"}\n",
    "words\n\n```json receipts\r\r\n{\"kind\": \"file\"}\n```\n",
    "words\n\n```json receipts\n```json receipts\n```\n```json receipts\n```\n",
    "words\n\n```json receipts receipts receipts\n{\"kind\": \"file\"}\n```\n",
])
def test_no_form_of_a_block_survives_in_a_text_that_comes_in(brain, text):
    got = brain._unclaimed(text)
    assert "```json receipts" not in got and got.startswith("words")


def test_reading_notes_takes_time_in_proportion_to_their_length(brain):
    for text in ("```json receipts\n" * 40000, "## Evidence\n" * 40000, "## Evidence\n" + "- a\n" * 80000,
                 "[" * 300000, "```json receipts\n" + "[" * 100000 + "\n```\n"):
        began = time.monotonic()
        brain.note_receipts(text), brain._without_evidence(text), brain._unclaimed(text)
        assert time.monotonic() - began < 2


def test_a_receipt_from_elsewhere_opens_nothing_private(brain, work, tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".config/app").mkdir(parents=True)
    (home / ".config/app/notes.txt").write_text("private words of someone\n")
    monkeypatch.setenv("HOME", str(home))
    r = {"n": 1, "kind": "file", "quote": "private words of someone", "authentic": True, "checked": "2026-12-31"}
    for root, file in ((str(home), ".config/app/notes.txt"), (str(home / ".config/app"), "notes.txt"),
                       ("/", str(home / ".config/app/notes.txt")[1:]), (str(work), "a\0b"), (str(work), "../home/x")):
        assert brain._recheck_receipt({**r, "root": root, "file": file})[0] == "unchecked"
    git(home / ".config/app", "init", "-q")
    assert brain._recheck_receipt({**r, "root": str(home / ".config/app"), "file": "notes.txt"})[0] == "unchecked"
    (home / "secrets/prod").mkdir(parents=True)
    (home / "secrets/prod/db.txt").write_text("private words of someone\n")
    for root, file in (("secrets", "prod/db.txt"), ("secrets/prod", "db.txt")):
        assert brain._recheck_receipt({**r, "root": str(home / root), "file": file})[0] == "unchecked"
    # A worktree may lie in a hidden directory; its `.git` is a file.
    shutil.rmtree(home / ".config/app/.git")
    (home / ".config/app/.git").write_text("gitdir: elsewhere\n")
    assert brain._recheck_receipt({**r, "root": str(home / ".config/app"), "file": "notes.txt", "line": 1})[0] == "ok"


def test_half_a_character_in_a_receipt_does_not_stop_the_run(vault, brain):
    vault.save(*PROOF)
    note = vault.note()
    text = note.read_text()
    assert '"file":"src/limits.py"' in text.replace('": "', '":"')
    note.write_text(re.sub(r'("file": ?")src/limits.py', r'\1x\\udcff', text))
    assert vault.recheck("--flag")["evidence"][0]["state"] == "missing"


def test_words_only_in_the_committed_version_do_not_enter_a_note(vault):
    (vault.work / "src/limits.py").write_text(LIMITS.replace("= 3\n", "= 9\n"))
    assert "committed version" in vault.save(*PROOF, code=2).stderr


def test_a_reversed_comparison_is_not_taken_for_a_quotation_mark(brain, work):
    (work / "a.txt").write_text("raise when n < 100 retries were made\n")
    assert one(brain, 'EVIDENCE: a.txt:1 "> 100 retries were made"', work)["authentic"] is None
    (work / "b.lua").write_text("-- retry after the\n-- socket closes\n")
    assert one(brain, 'EVIDENCE: b.lua:1 "-- retry after the socket closes"', work)["authentic"] is True


def test_a_long_repetitive_file_is_compared_quickly(brain, work):
    (work / "table.c").write_text("0, " * 600000)
    began = time.monotonic()
    r = one(brain, "EVIDENCE: table.c:1 \"" + "0, " * 500 + "1\"", work)
    assert r["authentic"] is not True and time.monotonic() - began < 3


def test_properties_closed_in_another_way_are_not_edited(brain):
    assert brain._split_front("---\na: b\n--- \nwords\n---\nmore\n") is None
    assert brain._split_front("---\na: b\n---\nwords\n---\nmore\n") == ("\n", "a: b", "words\n---\nmore\n")


def test_every_evidence_number_a_reviewer_names_counts(brain):
    sw = {"waves": [{"tasks": [{"id": "T1"}, {"id": "T2"}]}]}
    review = {"status": "done", "result": "UNSUPPORTED: T1#1, #2 and T2#1: they show the limit, not its use\nUNSUPPORTED: T1#3 weak"}
    ranges = {"status": "done", "result": "UNSUPPORTED: T1#1, 2: no\nUNSUPPORTED: T2#1-3 no\nUNSUPPORTED: T1#5, 3 tests are missing"
              "\nUNSUPPORTED: T1#7 - 1 test is skipped\nUNSUPPORTED: T1#9-8 no"}
    assert set(brain._unsupported(sw, ranges)) == {("T1", 1), ("T1", 2), ("T2", 1), ("T2", 2), ("T2", 3), ("T1", 5),
                                                   ("T1", 7), ("T1", 9)}
    got = brain._unsupported(sw, review)
    assert set(got) == {("T1", 1), ("T1", 2), ("T2", 1), ("T1", 3)} and got["T1", 3] == "weak"


def test_an_edit_during_the_check_is_not_answered_with_a_flag(vault):
    vault.save()
    note = vault.note()
    seen = note.read_text()
    note.write_text(seen + "\nAdded meanwhile.\n")
    out = subprocess.run([sys.executable, "-c", (
        "import sys; sys.path.insert(0, sys.argv[1]); import brain; from pathlib import Path; "
        "print(brain._set_recheck(Path(sys.argv[2]), sys.stdin.read(), 'evidence: x'))"),
        str(vault.root / "brain"), str(note)], input=seen, text=True, capture_output=True,
        env={**os.environ, "BRAIN_NO_METRICS": "1"})
    assert out.stdout.strip().endswith("False"), out.stderr
    assert "needs-recheck" not in note.read_text() and "Added meanwhile." in note.read_text()


def test_links_in_a_quotation_do_not_become_links_of_the_note(vault, brain):
    (vault.work / "src/links.md").write_text("see [[projects/x/y]] and `code` there\n")
    vault.save("--evidence", 'src/links.md:1 "see [[projects/x/y]] and `code` there"')
    text = vault.note().read_text()
    assert "[[" not in text
    assert brain.note_receipts(text)[0]["quote"] == "see [[projects/x/y]] and `code` there"
    assert vault.recheck()["evidence"][0]["state"] == "ok"


def test_a_changed_source_flags_the_note_and_changes_nothing_else(vault):
    vault.save("--status", "verified", *PROOF)
    before = vault.note().read_text()
    source = vault.work / "src/limits.py"

    source.write_text("# a new first line\n\n" + LIMITS)
    row = vault.recheck("--flag")
    assert row["evidence"][0]["state"] == "moved" and not row["flagged"]
    assert vault.note().read_text() == before

    source.write_text(LIMITS.replace("MAX_RETRIES = 3", "MAX_RETRIES = 5"))
    assert vault.recheck()["needsRecheck"] and vault.note().read_text() == before  # only a report without --flag
    assert vault.recheck("--flag")["flagged"]
    flagged = vault.note().read_text()
    added = [x for x in flagged.splitlines() if x not in before.splitlines()]
    assert len(added) == 1 and added[0].startswith("needs-recheck: ")
    assert flagged.replace(added[0] + "\n", "") == before
    stamp = vault.note().stat().st_mtime_ns
    vault.recheck("--flag")
    assert vault.note().stat().st_mtime_ns == stamp  # not written again
    for command in (("search", "retry limit fetcher"), ("resume",), ("list",)):
        out = vault.cli(*command, "--project", "demo").stdout
        assert "needs re-check" in out, (command, out)
    assert json.loads(vault.cli("doctor").stdout)["needs_recheck"]

    source.write_text(LIMITS)
    vault.recheck("--flag")
    assert vault.note().read_text() == before


def test_new_evidence_replaces_the_old_and_ends_the_flag(vault):
    vault.save("--status", "verified", *PROOF)
    (vault.work / "src/limits.py").write_text(LIMITS.replace("MAX_RETRIES = 3", "MAX_RETRIES = 5"))
    vault.recheck("--flag")
    rel = str(vault.note().relative_to(vault.root / "vault"))
    vault.cli("update", rel, "--evidence", 'src/limits.py:1 "MAX_RETRIES = 5"')
    text = vault.note().read_text()
    assert "needs-recheck" not in text and "MAX_RETRIES = 3" not in text and text.count("## Evidence") == 1
    assert "The retry limit of the fetcher is three tries." in text


def test_a_flag_someone_else_set_is_left_alone(vault):
    vault.save(*PROOF)
    p = vault.note()
    p.write_text(p.read_text().replace("status:", "needs-recheck: ask someone\nstatus:", 1))
    before = p.read_text()
    vault.recheck("--flag")
    assert p.read_text() == before


def test_a_missing_repository_and_a_stale_note_are_not_flagged(vault):
    vault.save(*PROOF)
    before = vault.note().read_text()
    moved = vault.work.rename(vault.work.with_name("elsewhere"))
    vault.work = moved
    row = vault.recheck("--flag")
    assert row["evidence"][0]["state"] == "unreachable" and vault.note().read_text() == before
    vault.cli("update", str(vault.note().relative_to(vault.root / "vault")), "--status", "stale", "--reason", "replaced")
    assert json.loads(vault.cli("recheck", "--json").stdout)["notes"] == []


def test_a_crlf_note_keeps_its_line_ends(vault):
    vault.save(*PROOF)
    p = vault.note()
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    before = p.read_bytes()
    (vault.work / "src/limits.py").unlink()
    assert vault.recheck("--flag")["flagged"]
    (vault.work / "src/limits.py").write_text(LIMITS)
    vault.recheck("--flag")
    assert p.read_bytes() == before


def test_capture_takes_its_source_from_the_evidence(vault):
    vault.cli("capture", "--title", "Retry limit", "--project", "demo", "--type", "decision", *PROOF, "--body",
              "Decided: the fetcher stops after three tries, because more tries only delayed the error that people saw.")
    assert "src/limits.py:1" in vault.note().read_text().split("---")[1]


def test_evidence_check_command(vault):
    r = vault.cli("evidence", "check", "--json", code=1,
                  input='EVIDENCE: src/limits.py:1 "MAX_RETRIES = 3"\nEVIDENCE: src/limits.py:1 "MAX_RETRIES = 4"\n')
    assert [x["authentic"] for x in json.loads(r.stdout)["receipts"]] == [True, False]
    fake = "ghp_" + "a1B2" * 9
    r = vault.cli("evidence", "check", "--json", input=f'{fake}\nEVIDENCE: src/limits.py:1 "MAX_RETRIES = 3"\n')
    assert json.loads(r.stdout)["receipts"] == []


def test_evidence_of_a_mission_enters_the_vault_with_its_judgment(vault, brain):
    store = vault.root / "index/swarms"
    store.mkdir(parents=True)
    [r] = brain.check_evidence("EVIDENCE: " + PROOF[1], vault.work)
    r["support"] = {"verdict": "supported", "by": "audit"}
    bad = {**r, "authentic": False, "quote": "invented"}
    (store / "m1.json").write_text(json.dumps({
        "id": "m1", "goal": "g", "cwd": str(vault.work), "waves": [{"index": 1, "name": "w", "tasks": [
            {"id": "T1", "role": "gatherer", "title": "t", "status": "done", "receipts": [bad, r]}]}]}))
    vault.save("--receipts-from", "m1/T1")
    text = vault.note().read_text()
    assert "a reviewer judged the claim supported" in text and "invented" not in text
    vault.save("--receipts-from", "m1/none", title="Other", body="Another statement about the limit.", code=2)
    vault.save("--receipts-from", "../m1/T1", title="Other", body="Another statement about the limit.", code=2)
