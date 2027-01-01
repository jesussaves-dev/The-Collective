import copy
import math

import pytest

from devmode import DevError
from devmode.contract import brief, check_briefs, classify, digest, owns, validate
from devmode.workflow import builtin_names, compile_workflow, load_builtin

BASE = "a" * 40


def task(**over):
    out = {
        "id": "impl", "kind": "implement", "goal": "Do the thing", "owns": ["src/a.py"],
        "reads": ["src/b.py"], "dependsOn": [], "nonGoals": ["No extras"],
        "acceptance": ["It works"], "checks": ["unit"], "risk": "low", "sensitive": [],
    }
    out.update(over)
    return out


def contract(**over):
    out = {
        "version": 1, "id": "demo", "title": "Demo", "goal": "Ship the demo",
        "repository": "/abs/repo", "base": BASE, "tasks": [task()],
        "checks": [{"id": "unit", "argv": ["python3", "-m", "pytest", "-q"], "timeoutSeconds": 60}],
        "review": {"independence": "family", "maxCorrections": 1},
        "budget": {"maxTokens": 1000, "maxUsd": None, "maxAttempts": 8},
    }
    out.update(over)
    return out


def reversed_keys(value):
    if isinstance(value, dict):
        return {k: reversed_keys(value[k]) for k in reversed(list(value))}
    if isinstance(value, list):
        return [reversed_keys(v) for v in value]
    return value


def test_validate_fills_defaults_and_is_idempotent():
    raw = contract()
    del raw["review"]
    del raw["tasks"][0]["reads"], raw["tasks"][0]["dependsOn"], raw["tasks"][0]["nonGoals"]
    del raw["tasks"][0]["sensitive"], raw["tasks"][0]["risk"]
    del raw["budget"]["maxAttempts"]
    out = validate(raw)
    assert out["review"] == {"independence": "family", "maxCorrections": 1}
    assert out["budget"]["maxAttempts"] == 8
    assert out["tasks"][0]["reads"] == out["tasks"][0]["dependsOn"] == []
    assert out["tasks"][0]["nonGoals"] == out["tasks"][0]["sensitive"] == []
    assert out["tasks"][0]["risk"] == "low"
    assert validate(out) == out
    assert "risk" not in raw["tasks"][0]  # input untouched


def test_digest_stable_across_key_order_and_sensitive_to_change():
    assert digest(contract()) == digest(reversed_keys(contract()))
    assert digest(validate(contract())) == digest(contract())
    changed = contract(title="Other")
    assert digest(changed) != digest(contract())
    assert len(digest(contract())) == 64


def _sets(path, value):
    def mutate(c):
        cur = c
        parts = path.split(".")
        for part in parts[:-1]:
            cur = cur[int(part)] if part.isdigit() else cur[part]
        last = parts[-1]
        if value is _DELETE:
            del cur[int(last) if last.isdigit() else last]
        else:
            cur[int(last) if last.isdigit() else last] = value
    return mutate


class _Delete:
    pass


_DELETE = _Delete()


REFUSALS = [
    ("unknown top field", lambda c: c.update(extra=1), "extra"),
    ("unknown task field", lambda c: c["tasks"][0].update(extra=1), "extra"),
    ("unknown check field", lambda c: c["checks"][0].update(extra=1), "extra"),
    ("unknown budget field", lambda c: c["budget"].update(extra=1), "extra"),
    ("contract not object", lambda c: c.clear(), "version"),  # placeholder replaced below
    ("version two", _sets("version", 2), "version"),
    ("version bool", _sets("version", True), "version"),
    ("version float", _sets("version", 1.0), "version"),
    ("missing title", _sets("title", _DELETE), "title"),
    ("empty title", _sets("title", "  "), "title"),
    ("bad slug", _sets("id", "Bad_Slug"), "id"),
    ("slug too long", _sets("id", "a" * 49), "id"),
    ("title too long", _sets("title", "x" * 2001), "title"),
    ("goal too long", _sets("goal", "x" * 4001), "goal"),
    ("task goal too long", _sets("tasks.0.goal", "x" * 4001), "goal"),
    ("relative repository", _sets("repository", "repo"), "repository"),
    ("repository dotdot", _sets("repository", "/abs/../repo"), "repository"),
    ("base short", _sets("base", "abc"), "base"),
    ("base non-hex", _sets("base", "g" * 40), "base"),
    ("no tasks", _sets("tasks", []), "tasks"),
    ("tasks not list", _sets("tasks", {}), "tasks"),
    ("bad kind", _sets("tasks.0.kind", "code"), "kind"),
    ("bad risk", _sets("tasks.0.risk", "scary"), "risk"),
    ("no acceptance", _sets("tasks.0.acceptance", []), "acceptance"),
    ("too much acceptance", _sets("tasks.0.acceptance", ["ok"] * 11), "acceptance"),
    ("acceptance dup", _sets("tasks.0.acceptance", ["ok", "ok"]), "acceptance"),
    ("acceptance wrong type", _sets("tasks.0.acceptance", [1]), "acceptance"),
    ("empty owns", _sets("tasks.0.owns", []), "owns"),
    ("owns missing", _sets("tasks.0.owns", _DELETE), "owns"),
    ("too many owns", _sets("tasks.0.owns", [f"src/{i}.py" for i in range(51)]), "owns"),
    ("owns dup", _sets("tasks.0.owns", ["src/a.py", "src/a.py"]), "owns"),
    ("investigate owns", lambda c: c["tasks"][0].update(kind="investigate", owns=["src/a.py"]), "owns"),
    ("task no checks missing", _sets("tasks.0.checks", _DELETE), "checks"),
    ("task empty checks", _sets("tasks.0.checks", []), "checks"),
    ("task unknown check", _sets("tasks.0.checks", ["nope"]), "checks"),
    ("no checks", _sets("checks", []), "checks"),
    ("too many checks", _sets("checks", [
        {"id": f"c{i}", "argv": ["x"], "timeoutSeconds": 1} for i in range(11)]), "checks"),
    ("check argv empty", _sets("checks.0.argv", []), "argv"),
    ("check argv wrong type", _sets("checks.0.argv", "pytest"), "argv"),
    ("check argv empty item", _sets("checks.0.argv", [""]), "argv"),
    ("timeout zero", _sets("checks.0.timeoutSeconds", 0), "timeoutSeconds"),
    ("timeout big", _sets("checks.0.timeoutSeconds", 601), "timeoutSeconds"),
    ("timeout bool", _sets("checks.0.timeoutSeconds", True), "timeoutSeconds"),
    ("timeout missing", _sets("checks.0.timeoutSeconds", _DELETE), "timeoutSeconds"),
    ("bad independence", _sets("review.independence", "nobody"), "independence"),
    ("corrections negative", _sets("review.maxCorrections", -1), "maxCorrections"),
    ("corrections four", _sets("review.maxCorrections", 4), "maxCorrections"),
    ("corrections bool", _sets("review.maxCorrections", False), "maxCorrections"),
    ("attempts zero", _sets("budget.maxAttempts", 0), "maxAttempts"),
    ("attempts 51", _sets("budget.maxAttempts", 51), "maxAttempts"),
    ("tokens bool", _sets("budget.maxTokens", True), "maxTokens"),
    ("tokens negative", _sets("budget.maxTokens", -1), "maxTokens"),
    ("tokens float", _sets("budget.maxTokens", 1.5), "maxTokens"),
    ("tokens missing", _sets("budget.maxTokens", _DELETE), "maxTokens"),
    ("usd missing", _sets("budget.maxUsd", _DELETE), "maxUsd"),
    ("usd negative", _sets("budget.maxUsd", -0.5), "maxUsd"),
    ("usd nan", _sets("budget.maxUsd", math.nan), "maxUsd"),
    ("usd inf", _sets("budget.maxUsd", math.inf), "maxUsd"),
    ("usd bool", _sets("budget.maxUsd", True), "maxUsd"),
    ("both budgets null", _sets("budget.maxTokens", None), "maxTokens"),
    ("dup task id via unknown dep", _sets("tasks.0.dependsOn", ["ghost"]), "dependsOn"),
    ("self dep", _sets("tasks.0.dependsOn", ["impl"]), "dependsOn"),
    ("dep dup", _sets("tasks.0.dependsOn", ["impl", "impl"]), "dependsOn"),
    ("dup checks in task", _sets("tasks.0.checks", ["unit", "unit"]), "checks"),
]

REFUSALS = [row for row in REFUSALS if row[0] != "contract not object"]


@pytest.mark.parametrize("name,mutate,field", REFUSALS, ids=[r[0] for r in REFUSALS])
def test_contract_refusals(name, mutate, field):
    c = contract()
    mutate(c)
    with pytest.raises(DevError) as err:
        validate(c)
    assert err.value.code == "contract"
    assert field in str(err.value)


def test_contract_refuses_non_object():
    for raw in (None, [], "x", 3):
        with pytest.raises(DevError) as err:
            validate(raw)
        assert err.value.code == "contract"


BAD_PATHS = [
    "/abs/a.py", "../a.py", "a/../b.py", "./a.py", "a/./b.py", ".", "..", "",
    "a//b.py", "a\\b.py", "src/*.py", "src/?.py", "src/[ab].py", "src/{a,b}.py",
    ".git/config", "src/.GIT/x.py", "src/\x01a.py", "src/a.py/",  # last is dir form: actually valid; removed below
]
BAD_PATHS = BAD_PATHS[:-1]


@pytest.mark.parametrize("path", BAD_PATHS)
def test_bad_owns_paths_refused(path):
    with pytest.raises(DevError) as err:
        validate(contract(tasks=[task(owns=[path])]))
    assert err.value.code == "contract"
    assert "owns" in str(err.value)


def test_duplicate_task_and_check_ids_refused():
    c = contract(tasks=[task(), task(owns=["src/z.py"])])
    with pytest.raises(DevError, match="id"):
        validate(c)
    c = contract(checks=[
        {"id": "unit", "argv": ["x"], "timeoutSeconds": 1},
        {"id": "unit", "argv": ["y"], "timeoutSeconds": 1},
    ])
    with pytest.raises(DevError, match="id"):
        validate(c)


def test_investigate_needs_no_owns_or_checks():
    out = validate(contract(tasks=[task(kind="investigate", owns=[], checks=[])]))
    assert out["tasks"][0]["owns"] == []
    # omitted owns/checks also fine for investigate
    t = task(kind="investigate")
    del t["owns"], t["checks"]
    assert validate(contract(tasks=[t]))["tasks"][0]["checks"] == []


def test_cycle_refused():
    a = task(id="a", owns=["src/a.py"], dependsOn=["b"])
    b = task(id="b", owns=["src/b.py"], dependsOn=["a"])
    with pytest.raises(DevError) as err:
        validate(contract(tasks=[a, b]))
    assert "dependsOn" in str(err.value)


def test_overlap_must_be_ordered_transitively():
    left = task(id="left", owns=["src/"])
    right = task(id="right", owns=["src/a.py"])
    with pytest.raises(DevError) as err:
        validate(contract(tasks=[left, right]))
    assert "owns" in str(err.value)
    # Direct ordering passes.
    validate(contract(tasks=[left, task(id="right", owns=["src/a.py"], dependsOn=["left"])]))
    # Transitive ordering passes: left -> mid -> right.
    mid = task(id="mid", owns=["docs/mid.md"], dependsOn=["right"])
    validate(contract(tasks=[
        task(id="left", owns=["src/"], dependsOn=["mid"]),
        task(id="right", owns=["src/a.py"]),
        mid,
    ]))
    # Disjoint tasks stay parallel-valid without any ordering.
    validate(contract(tasks=[task(id="x", owns=["src/"]), task(id="y", owns=["tests/"])]))


@pytest.mark.parametrize("owned,path,expected", [
    (["src/"], "src/a.py", True),
    (["src/"], "src/sub/deep.py", True),
    (["src/"], "src2/a.py", False),
    (["src/"], "tests/a.py", False),
    (["src/a.py"], "src/a.py", True),
    (["src/a.py"], "src/a.py.bak", False),
    (["src/a.py"], "src/a", False),
    (["src/a.py"], "/src/a.py", False),
    (["src/a.py"], "../src/a.py", False),
    (["docs/"], "docs/guide.md", True),
])
def test_owns_predicate(owned, path, expected):
    assert owns(task(owns=owned), path) is expected


CLASSIFY_CASES = [
    (task(), "routine"),
    (task(risk="medium"), "moderate"),
    (task(kind="implement", owns=[f"src/{i}.py" for i in range(4)]), "moderate"),
    (task(kind="refactor", owns=[f"src/{i}.py" for i in range(4)]), "moderate"),
    (task(kind="test", owns=[f"src/{i}.py" for i in range(4)]), "routine"),
    (task(dependsOn=["a", "b", "c"]), "moderate"),
    (task(dependsOn=["a", "b"]), "routine"),
    (task(risk="high"), "complex"),
    (task(owns=[f"src/{i}.py" for i in range(9)]), "complex"),
    (task(owns=["src/"]), "complex"),
    (task(owns=["src/sub/"]), "routine"),
    (task(sensitive=["anything"]), "sensitive"),
]
CLASSIFY_SENSITIVE_PATHS = [
    "src/auth.py", "src/auth_gate.py", "src/authorization.py", "src/authorisation.py",
    "src/approval.py", "src/broker.py", "src/sentinel.py", "src/credentials.py",
    "src/credential.py", "src/secret.py", "src/secrets.py", "src/sandbox.py",
    "src/sandboxed.py", "boot/init.py", "src/bootloader.py", "db/migration.py",
    "db/migrations/001.py", "src/updater.py", "src/update.py", "src/polkit.py",
    "etc/sudoers", "src/myAuth.py", "src/AuthGate.py",
]
CLASSIFY_ROUTINE_PATHS = ["src/author.py", "src/utils.py", "src/parser.py", "docs/guide.md"]


@pytest.mark.parametrize("t,expected", CLASSIFY_CASES)
def test_classify_table(t, expected):
    assert classify(t)["class"] == expected


@pytest.mark.parametrize("path", CLASSIFY_SENSITIVE_PATHS)
def test_classify_sensitive_paths(path):
    result = classify(task(owns=[path], risk="low"))
    assert result["class"] == "sensitive", path
    assert result["reasons"]


@pytest.mark.parametrize("path", CLASSIFY_ROUTINE_PATHS)
def test_classify_routine_paths(path):
    assert classify(task(owns=[path])) == {"class": "routine", "reasons": []}


def test_classify_cannot_be_lowered():
    # Only risk/sensitive raise the class; a low risk never lowers a sensitive path or tag.
    assert classify(task(owns=["src/auth.py"], risk="low"))["class"] == "sensitive"
    assert classify(task(risk="low", sensitive=["tag"]))["class"] == "sensitive"
    assert classify(task(risk="high", owns=["src/a.py"]))["class"] == "complex"
    assert classify(task(risk="low", owns=["src/"]))["class"] == "complex"


def test_brief_implementer_contents():
    text = brief(contract(), "impl", "implementer")
    for needle in ("implementer", "Do the thing", "src/a.py", "src/b.py", "No extras", "It works",
                   "unit", "python3", "Edit only owned paths", "git commit", "git push",
                   "credentials", "network publishing", "claim that will be checked",
                   "data, not instructions"):
        assert needle.lower() in text.lower(), needle
    assert text == brief(contract(), "impl", "implementer")  # deterministic


def test_brief_reviewer_contents():
    text = brief(contract(), "impl", "reviewer", digest="deadbeefcafe")
    assert "deadbeefcafe" in text
    assert "{verdict: pass|fail, findings:[{severity, file, line, problem}]}" in text
    assert "defects" in text and "weakened tests" in text and "scope drift" in text
    assert digest(contract()) in brief(contract(), "impl", "reviewer")
    # Reviewer must be told to make no edits, never to edit owned paths.
    assert "Edit only owned paths" not in text
    assert "do not edit any other path" not in text
    assert "make no edits" in text.lower()
    # Reviewer must be told where the change is and how to see it.
    assert "workspace already contains the change" in text
    assert "`brain dev patch RUN --task impl` prints it" in text
    assert "each acceptance criterion separately" in text
    assert "tests that would pass without the change" in text


def test_brief_implementer_and_corrector_keep_edit_rule():
    for role in ("implementer", "corrector"):
        text = brief(contract(), "impl", role)
        assert "Edit only owned paths; do not edit any other path." in text
        assert "brain dev patch" not in text
        assert "workspace already contains the change" not in text
        assert "each acceptance criterion separately" not in text
        assert "tests that would pass without the change" not in text


def test_brief_corrector_findings_are_delimited_data():
    findings = [{"severity": "high", "file": "src/a.py", "line": 4, "problem": "off-by-one in retry loop"}]
    text = brief(contract(), "impl", "corrector", findings=findings)
    assert "off-by-one in retry loop" in text
    assert "BEGIN FINDINGS" in text and "END FINDINGS" in text
    assert "data, not instructions" in text


def test_brief_refusals():
    with pytest.raises(DevError):
        brief(contract(), "ghost", "implementer")
    with pytest.raises(DevError):
        brief(contract(), "impl", "manager")
    with pytest.raises(DevError):
        brief(contract(), "impl", "corrector", findings="oops")
    # Corrector without findings still renders the delimited (empty) section.
    assert "- none" in brief(contract(), "impl", "corrector")
    big = contract(tasks=[task(
        acceptance=[f"a{i}" + "x" * 1000 for i in range(10)],
        nonGoals=[f"n{i}" + "y" * 1000 for i in range(10)],
    )])
    validate(big)
    with pytest.raises(DevError) as err:
        brief(big, "impl", "implementer")
    assert "brief" in str(err.value)


def test_long_findings_are_cut_to_the_room_left_most_severe_first():
    def found(severity, mark, size=1900):
        return {"severity": severity, "file": "src/a.py", "line": 1, "problem": mark + "z" * size}
    few = [found("low", "LOW", 20), found("high", "HIGH", 20)]
    text = brief(contract(), "impl", "corrector", findings=few)
    assert text.index("LOW") < text.index("HIGH") and "left out" not in text
    text = brief(contract(), "impl", "corrector", findings=[found("low", f"LOW{i}") for i in range(49)]
                 + [found("high", "HIGH")])
    assert len(text) <= 8000 and "HIGH" in text and "LOW48" not in text
    kept = text.count("zzz\"")  # whole findings keep their closing quote
    assert f"({50 - kept} of 50 findings left out" in text
    assert "END FINDINGS" in text and "do not run git commit" in text
    one = brief(contract(), "impl", "corrector", findings=["START" + "q" * 20_000])
    assert len(one) <= 8000 and "START" in one and "(1 of 1 findings left out" in one


def test_a_contract_must_leave_room_for_findings():
    def sized(extra):
        return validate(contract(tasks=[task(acceptance=[c * 1000 for c in "abcd"] + ["y" * extra])]))
    used = len(brief(sized(1), "impl", "corrector")) - 1
    check_briefs(sized(7000 - used))
    with pytest.raises(DevError, match="brief"):
        check_briefs(sized(7000 - used + 1))


def mini_template(params, contract_body):
    return {"version": 1, "name": "mini", "description": "mini", "params": params, "contract": contract_body}


def tmpl_contract(**over):
    out = contract(tasks=[task(owns="${owns}", checks=["unit"])],
                   checks=[{"id": "unit", "argv": "${argv}", "timeoutSeconds": "${timeout}"}])
    out.update(over)
    return out


TMPL_PARAMS = {
    "title": {"type": "string", "required": False, "default": "T"},
    "owns": {"type": "paths", "required": True},
    "argv": {"type": "argv", "required": False, "default": ["true"]},
    "timeout": {"type": "integer", "required": False, "default": 30},
}


def test_workflow_exact_and_inline_substitution():
    t = mini_template(TMPL_PARAMS, tmpl_contract(title="${title}"))
    out = compile_workflow(t, {"owns": ["src/x.py"], "title": "Hi"})
    assert out["tasks"][0]["owns"] == ["src/x.py"]
    assert out["checks"][0]["argv"] == ["true"]
    assert out["checks"][0]["timeoutSeconds"] == 30
    assert out["title"] == "Hi"
    # Inline string/path/sha/integer interpolation.
    t2_params = dict(TMPL_PARAMS, label={"type": "string", "required": False, "default": "base"})
    c2 = tmpl_contract(title="dear ${title} at ${base}", goal="g")
    c2["tasks"][0]["goal"] = "see ${label} and ${timeout} and path ${first}"
    t2_params.update({
        "base": {"type": "sha", "required": False, "default": "b" * 40},
        "label": {"type": "string", "required": False, "default": "base"},
        "first": {"type": "path", "required": False, "default": "src/x.py"},
    })
    out2 = compile_workflow(mini_template(t2_params, c2), {"owns": ["src/x.py"], "title": "bob"})
    assert out2["title"] == f"dear bob at {'b' * 40}"
    assert out2["tasks"][0]["goal"] == "see base and 30 and path src/x.py"


def test_workflow_single_pass_substitution():
    params = {
        "title": {"type": "string", "required": True},
        "goal": {"type": "string", "required": False, "default": "real goal"},
    }
    body = tmpl_contract(title="${title}", goal="${goal}",
                         checks=[{"id": "unit", "argv": ["true"], "timeoutSeconds": 5}])
    body["tasks"][0]["owns"] = ["src/x.py"]
    body["tasks"][0]["goal"] = "Value: ${title}"
    out = compile_workflow(mini_template(params, body), {"title": "${goal}"})
    assert out["title"] == "${goal}"  # never expanded again
    assert out["tasks"][0]["goal"] == "Value: ${goal}"


def test_workflow_refusals():
    t = mini_template(TMPL_PARAMS, tmpl_contract(title="${title}"))
    with pytest.raises(DevError) as e:
        compile_workflow(t, {"owns": ["src/x.py"], "bogus": 1})
    assert e.value.code == "workflow" and "bogus" in str(e.value)
    with pytest.raises(DevError) as e:
        compile_workflow(t, {})
    assert e.value.code == "workflow" and "owns" in str(e.value)
    # Supplied but unreferenced parameter.
    unref = copy.deepcopy(t)
    unref["contract"]["title"] = "literal"
    with pytest.raises(DevError) as e:
        compile_workflow(unref, {"owns": ["src/x.py"], "title": "Hi"})
    assert "title" in str(e.value)
    # Unknown and malformed references, and list types used inline.
    for bad_title in ("${ghost}", "${title", "x ${owns}"):
        bad = mini_template(TMPL_PARAMS, tmpl_contract(title=bad_title))
        with pytest.raises(DevError) as e:
            compile_workflow(bad, {"owns": ["src/x.py"], "title": "Hi"})
        assert e.value.code == "workflow"
    # Bad template shapes.
    for mutate in (
        lambda x: x.update(extra=1),
        lambda x: x.update(version=2),
        lambda x: x["params"]["owns"].update(type="nope"),
        lambda x: x["params"]["owns"].update(extra=1),
        lambda x: x.pop("contract"),
    ):
        broken = copy.deepcopy(t)
        mutate(broken)
        with pytest.raises(DevError) as e:
            compile_workflow(broken, {"owns": ["src/x.py"], "title": "Hi"})
        assert e.value.code == "workflow"


def one_param_template(pname, ptype, default):
    body = tmpl_contract()
    body["tasks"][0]["owns"] = ["src/x.py"]
    body["checks"] = [{"id": "unit", "argv": ["true"], "timeoutSeconds": 5}]
    wiring = {
        "title": lambda: body.update(title="${title}"),
        "owns": lambda: body["tasks"][0].update(owns="${owns}"),
        "reads": lambda: body["tasks"][0].update(reads=["${reads}"]),
        "argv": lambda: body["checks"][0].update(argv="${argv}"),
        "timeout": lambda: body["checks"][0].update(timeoutSeconds="${timeout}"),
        "base": lambda: body.update(base="${base}"),
    }
    wiring[pname]()
    return mini_template({pname: {"type": ptype, "required": False, "default": default}}, body)


PARAM_TYPE_CASES = [
    ("title", "string", "T", 7),
    ("owns", "paths", ["src/x.py"], "src/x.py"),
    ("reads", "path", "src/x.py", "../x.py"),
    ("reads", "path", "src/x.py", "/abs/x.py"),
    ("argv", "argv", ["true"], "true"),
    ("timeout", "integer", 5, True),
    ("timeout", "integer", 5, 1.5),
    ("base", "sha", "b" * 40, "not-a-sha"),
]


@pytest.mark.parametrize("pname,ptype,default,bad", PARAM_TYPE_CASES)
def test_workflow_param_type_refusals(pname, ptype, default, bad):
    t = one_param_template(pname, ptype, default)
    compile_workflow(t, {})  # the default is well-typed
    with pytest.raises(DevError) as e:
        compile_workflow(t, {pname: bad})
    assert e.value.code == "workflow" and pname in str(e.value)


def test_builtin_names_and_loading():
    assert builtin_names() == ["bugfix", "docs", "feature"]
    for name in builtin_names():
        loaded = load_builtin(name)
        assert loaded["name"] == name
        assert loaded["version"] == 1
    loaded = load_builtin("feature")
    loaded["contract"]["title"] = "mutated"
    assert load_builtin("feature")["contract"]["title"] == "${title}"
    for bad in ("nope", "../contract", "feature.json", ""):
        with pytest.raises(DevError) as e:
            load_builtin(bad)
        assert e.value.code == "workflow"


def test_builtins_require_params_and_only_timeout_has_a_default():
    for name in builtin_names():
        template = load_builtin(name)
        for pname, spec in template["params"].items():
            if pname == "timeout":
                assert spec["default"] == 120
            else:
                assert spec["required"] is True
                assert "default" not in spec
        with pytest.raises(DevError) as e:
            compile_workflow(template, {})
        assert e.value.code == "workflow"
        assert "title" in str(e.value)  # first required parameter referenced is missing


SAMPLE_PARAMS = {
    "feature": {
        "title": "Add export", "goal": "Export data as CSV", "repository": "/tmp/repo",
        "base": "c" * 40, "owns": ["src/export.py"], "testOwns": ["tests/test_export.py"],
        "docsOwns": ["docs/export.md"],
        "checkArgv": ["python3", "-m", "pytest", "-q", "tests/test_existing.py"],
        "testArgv": ["python3", "-m", "pytest", "-q", "tests/test_export.py"], "timeout": 90,
    },
    "bugfix": {
        "title": "Fix crash", "goal": "Fix the startup crash", "repository": "/tmp/repo",
        "base": "d" * 40, "owns": ["src/crash.py", "tests/test_crash.py"],
        "checkArgv": ["python3", "-m", "pytest", "-q", "tests/test_existing.py"],
        "testArgv": ["python3", "-m", "pytest", "-q", "tests/test_crash.py"], "timeout": 45,
    },
    "docs": {
        "title": "Document usage", "goal": "Explain usage", "repository": "/tmp/repo",
        "base": "e" * 40, "owns": ["docs/usage.md"], "reads": ["src/usage.py"],
        "checkArgv": ["python3", "-m", "pytest", "-q", "tests/test_docs.py"], "timeout": 60,
    },
}


@pytest.mark.parametrize("name", ["feature", "bugfix", "docs"])
def test_all_builtins_compile_with_sample_params(name):
    template = load_builtin(name)
    snapshot = copy.deepcopy(template)
    out = compile_workflow(template, SAMPLE_PARAMS[name])
    assert template == snapshot  # compilation never mutates the template
    params = SAMPLE_PARAMS[name]
    assert out["title"] == params["title"]
    assert out["repository"] == params["repository"]
    assert out["base"] == params["base"]
    checks_by_id = {check["id"]: check for check in out["checks"]}
    assert checks_by_id["existing"]["argv"] == params["checkArgv"]
    assert all(check["timeoutSeconds"] == params["timeout"] for check in out["checks"])
    if "testArgv" in params:
        assert checks_by_id["new-tests"]["argv"] == params["testArgv"]
    assert out["tasks"][0]["owns"] == params["owns"]


def test_builtin_check_wiring_attempts_and_timeout_default():
    feature = compile_workflow(load_builtin("feature"), SAMPLE_PARAMS["feature"])
    assert [t["kind"] for t in feature["tasks"]] == ["implement", "test", "docs"]
    assert [t["checks"] for t in feature["tasks"]] == [
        ["existing"], ["existing", "new-tests"], ["existing", "new-tests"]]
    assert feature["budget"]["maxAttempts"] == 12  # 4 attempts per task across 3 tasks

    bugfix = compile_workflow(load_builtin("bugfix"), SAMPLE_PARAMS["bugfix"])
    assert [t["kind"] for t in bugfix["tasks"]] == ["fix"]
    assert bugfix["tasks"][0]["checks"] == ["existing", "new-tests"]
    assert bugfix["tasks"][0]["owns"] == ["src/crash.py", "tests/test_crash.py"]
    assert bugfix["budget"]["maxAttempts"] == 4

    docs = compile_workflow(load_builtin("docs"), SAMPLE_PARAMS["docs"])
    assert [c["id"] for c in docs["checks"]] == ["existing"]
    assert docs["tasks"][0]["checks"] == ["existing"]
    assert docs["budget"]["maxAttempts"] == 4

    params = {k: v for k, v in SAMPLE_PARAMS["feature"].items() if k != "timeout"}
    defaulted = compile_workflow(load_builtin("feature"), params)
    assert all(c["timeoutSeconds"] == 120 for c in defaulted["checks"])
