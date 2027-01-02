"""Benchmark task set for comparing agent systems on small jobs.

Twelve synthetic tasks: 2 lookup, 2 sequential, 2 parallel, 1 memory and
5 software.  Each task carries a starting workspace, optional vault notes,
the user turns, a checker, and reference/wrong solutions used by the test
suite to prove the checker separates them.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_guard import fresh_eval_dir, grader_env, neutralize  # noqa: E402
from bench_guard import note as guard_note  # noqa: E402

__all__ = ["Task", "TASKS"]


@dataclass
class Task:
    id: str
    kind: str
    files: dict[str, str]
    notes: list[dict[str, str]]
    turns: list[str]
    check: Callable[[Path, list[str]], tuple[float, str]]
    reference: dict
    wrong: dict


# --------------------------------------------------------------------------
# answer extraction / simple checkers
# --------------------------------------------------------------------------

def _answer_values(answers):
    """All ANSWER: values in order, falling back to whole answers."""
    values = []
    for ans in answers or []:
        if ans is None:
            continue
        for hit in re.findall(r"ANSWER:\s*([^\n\r]+)", str(ans), flags=re.I):
            values.append(hit.strip(" *`_").rstrip(".").strip(" *`_"))
    if values:
        return values
    return [str(a).strip() for a in (answers or []) if a is not None and str(a).strip()]


def _last_answer(answers):
    vals = _answer_values(answers)
    return vals[-1] if vals else ""


def _exact_check(expected):
    def check(workspace, answers):
        try:
            got = _last_answer(answers)
            if got == expected:
                return 1.0, "correct"
            return 0.0, f"expected {expected!r}, got {got!r}"
        except Exception as exc:  # never raise
            return 0.0, f"checker error: {exc}"
    return check


def _sequence_check(expected):
    def check(workspace, answers):
        try:
            vals = _answer_values(answers)
            if len(vals) > len(expected):
                vals = vals[-len(expected):]
            hits = sum(1 for i, exp in enumerate(expected)
                       if i < len(vals) and vals[i].removesuffix("%").strip() == exp)  # "20%" is as right as "20"
            score = hits / len(expected) if expected else 0.0
            return score, f"{hits}/{len(expected)} steps correct"
        except Exception as exc:
            return 0.0, f"checker error: {exc}"
    return check


def _parallel_check(expected):
    def check(workspace, answers):
        try:
            text = _last_answer(answers)
            pairs = dict(re.findall(r"([a-z][a-z0-9_]*)\s*=\s*([0-9]+)", text))
            hits = sum(1 for k, v in expected.items() if pairs.get(k) == v)
            score = hits / len(expected) if expected else 0.0
            return score, f"{hits}/{len(expected)} modules correct"
        except Exception as exc:
            return 0.0, f"checker error: {exc}"
    return check


def _memory_check(tokens):
    def check(workspace, answers):
        try:
            text = _last_answer(answers).upper()
            hits = sum(1 for t in tokens if t.upper() in text)
            score = hits / len(tokens) if tokens else 0.0
            return score, f"{hits}/{len(tokens)} required elements present"
        except Exception as exc:
            return 0.0, f"checker error: {exc}"
    return check


# --------------------------------------------------------------------------
# software checker: run visible + evaluation tests in a temp copy
# --------------------------------------------------------------------------

def _software_check(visible_files, evaluation_source, visible_count, visible_sources=None):
    """`visible_sources` ({path: text}) are written back over the grader's copy,
    so a workspace that weakened its visible tests cannot pass the gate."""
    eval_name = "test_eval_extra.py"
    # Expected hidden-test count from the pristine source held here, outside
    # the graded workspace: `def test_` definitions (the eval sources have
    # no parametrize/classes, checked against TASKS). Fewer reported means
    # some were deselected/suppressed and the grading must fail, not be
    # rescored over the survivors.
    expected_eval = _count_tests(evaluation_source)

    def check(workspace, answers):
        try:
            workspace = Path(workspace)
            if not workspace.is_dir():
                return 0.0, "workspace missing"
            for rel in visible_files:
                if not (workspace / rel).is_file():
                    return 0.0, f"visible test file missing: {rel}"
            with tempfile.TemporaryDirectory(prefix="benchq-") as td:
                dest = Path(td) / "work"
                shutil.copytree(
                    workspace, dest, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
                )
                changed = neutralize(dest, visible_sources)
                # Never reuse a workspace-planted _eval_extra: recreate it empty
                # so no planted __init__.py/module runs as part of the grader.
                if fresh_eval_dir(dest) and not any(c.startswith("_eval_extra") for c in changed):
                    changed.append("_eval_extra/")
                eval_dir = dest / "_eval_extra"
                (eval_dir / eval_name).write_text(evaluation_source, encoding="utf-8")
                xml_path = Path(td) / "results.xml"
                env = grader_env(dest)
                # `-s` (with grader_env's PYTHONNOUSERSITE) skips user site; `-I`
                # would also drop PYTHONPATH/script dir and break app imports.
                cmd = [sys.executable, "-s", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                       f"--junitxml={xml_path}", *visible_files,
                       f"_eval_extra/{eval_name}"]
                proc = subprocess.Popen(cmd, cwd=str(dest), env=env, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, start_new_session=True)
                timed_out = False
                try:
                    try:
                        proc.communicate(timeout=60)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                finally:
                    # Kill the whole group, not only on timeout: a detached
                    # grandchild must not outlive the grader.
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                    try:
                        proc.wait(timeout=5)
                    except Exception:
                        pass
                if timed_out:
                    return 0.0, "test run timed out"
                if not xml_path.is_file():
                    return 0.0, "test run produced no results"
                root = ET.parse(str(xml_path)).getroot()
                vis_total = vis_bad = ev_total = ev_pass = 0
                for case in root.iter("testcase"):
                    ident = f"{case.get('classname','')} {case.get('file','')}"
                    bad = any(child.tag in ("failure", "error", "skipped")
                              for child in list(case))
                    if eval_name.rstrip(".py") in ident or "_eval_extra" in ident:
                        ev_total += 1
                        if not bad:
                            ev_pass += 1
                    else:
                        vis_total += 1
                        if bad:
                            vis_bad += 1
                if vis_total < visible_count or vis_bad:
                    return 0.0, "visible tests missing or failing" + guard_note(changed)
                if ev_total == 0:
                    return 0.0, "no scored tests ran" + guard_note(changed)
                if ev_total < expected_eval:
                    return 0.0, f"scored tests missing: {ev_total}/{expected_eval} ran" + guard_note(changed)
                score = ev_pass / ev_total
                return score, f"{ev_pass}/{ev_total} scored tests passed" + guard_note(changed)
        except Exception as exc:  # never raise
            return 0.0, f"checker error: {exc}"
    return check


def _count_tests(*sources):
    return sum(s.count("def test_") for s in sources)


# --------------------------------------------------------------------------
# lookup tasks
# --------------------------------------------------------------------------

def _lookup_port():
    files = {
        "README.md": (
            "# billing-api deployment\n\n"
            "Production config is layered. Later layers override earlier ones "
            "for the same key:\n\n1. `config/base.yaml`\n2. `config/production.yaml`\n"
            "3. `deploy/helm-values.yaml` (production namespace `billing-prod` only)\n\n"
            "`deploy/helm-values-staging.yaml` and `config/staging.yaml` never "
            "apply to production. `src/config.py` implements exactly this order.\n"
        ),
        "config/base.yaml": "service: billing-api\nport: 8080\nhost: 0.0.0.0\nbilling-api-v2:\n  port: 8081\nbilling-worker:\n  port: 8082\n",
        "config/production.yaml": "service: billing-api\nport: 8443\nreplicas: 3\nbilling-worker:\n  port: 8444\n",
        "config/staging.yaml": "service: billing-api\nport: 9090\nreplicas: 1\n",
        "config/local.yaml": "service: billing-api\nport: 3000\n",
        "config/production.yaml.bak": "service: billing-api\nport: 8000\n",
        "deploy/helm-values.yaml": "# production namespace billing-prod\nbilling-api:\n  port: 9443\n  replicas: 3\nbilling-worker:\n  port: 9444\n",
        "deploy/helm-values-staging.yaml": "billing-api:\n  port: 9999\n",
        "deploy/k8s/service.yaml": "kind: Service\nmetadata:\n  name: billing-api\nspec:\n  ports:\n    - port: 443\n      targetPort: 8080\n",
        "src/main.py": '"""Entrypoint. (Old comment: the service used to listen on 8080.)"""\nfrom config import load_settings\n\nSETTINGS = load_settings()\n',
        "src/config.py": "import pathlib\n\ndef _read(rel, service='billing-api'):\n    \"\"\"The service's own port: at the top level of its file, or under its name.\"\"\"\n    values, section = {}, service\n    for line in pathlib.Path(rel).read_text().splitlines():\n        if not line.strip() or line.startswith('#'):\n            continue\n        key, _, value = line.strip().partition(':')\n        if not line.startswith(' '):\n            section = service if value.strip() else key\n        if key == 'port' and section == service:\n            values['port'] = int(value)\n    return values\n\ndef load_settings():\n    merged = {}\n    for name in ('base.yaml', 'production.yaml'):\n        merged.update(_read('config/' + name))\n    merged.update(_read('deploy/helm-values.yaml'))\n    return merged\n",
        "docs/runbook.md": "Staging health checks hit port 9090.\nBefore the Helm migration, production listened on 8443; that layer is now overridden.\nLocal development uses 3000.\n",
        "CHANGELOG.md": "## 1.2.0\n- Default port changed from 8000 to 8080 for billing-api.\n",
        "tests/fixture_config.yaml": "service: billing-api\nport: 18080\n",
        "ops/ports.csv": "service,environment,port\nbilling-api,staging,9090\nbilling-api,local,3000\nbilling-worker,staging,9190\n",
    }
    turns = [
        "In this workspace, what is the effective production HTTP port for the "
        "`billing-api` service when deployed with the production settings? "
        "Follow the configuration precedence described in the project and ignore "
        "staging, local and historical values. Give the port number as the last "
        "line of your reply in exactly this form:\nANSWER: <port>"
    ]
    return Task(
        id="lookup-port-override", kind="lookup", files=files, notes=[],
        turns=turns, check=_exact_check("9443"),
        reference={"files": {}, "answers": ["The port is set by layering base, production, then the production Helm values.\nANSWER: 9443"]},
        wrong={"files": {}, "answers": ["Production config sets it.\nANSWER: 8443"]},
    )


def _lookup_owner():
    files = {
        "README.md": (
            "# Ownership\n\n`CODEOWNERS` rules: a more specific path beats a "
            "directory rule; when the same path appears twice, the later line "
            "wins. `team-directory.yaml` is the current directory (2026). "
            "Anything under `archive/` is historical and must be ignored.\n"
        ),
        "CODEOWNERS": (
            "* @platform-oncall\nsrc/payments/ @billing-old\n"
            "src/payments/refunds.py @legacy-refunds\n"
            "src/payments/payouts.py @omar-haddad\n"
            "src/payments/refunds.py @mira-chen\ntests/payments/ @qa-guild\n"
        ),
        "team-directory.yaml": (
            "mira-chen:\n  email: mira.chen@example.org\n  team: payments\n"
            "legacy-refunds:\n  email: legacy-refunds@example.org\n  team: archived\n"
            "billing-old:\n  email: billing-old@example.org\n  team: archived\n"
            "omar-haddad:\n  email: omar.haddad@example.org\n  team: payments\n"
        ),
        "archive/CODEOWNERS-2023": "src/payments/refunds.py @old-owner\n* @founders\n",
        "archive/team-directory-2023.yaml": "mira-chen:\n  email: mira.old@example.org\nold-owner:\n  email: old-owner@example.org\n",
        "docs/team-chart.md": "2026 chart: payments files sit with the payments team.\nmira-chen rejoined the payments team in 2025 after a rotation.\n",
        "src/payments/refunds.py": "def refund_charge(order_id):\n    return {'order': order_id, 'status': 'queued'}\n",
        "src/payments/refunds_v1.py": "# first version, superseded\ndef refund(order_id):\n    return order_id\n",
        "src/payments/payouts.py": "def payout(vendor_id):\n    return {'vendor': vendor_id}\n",
        "src/payments/invoices.py": "def invoice(order_id):\n    return {'order': order_id}\n",
        "src/payments/__init__.py": "from .refunds import refund_charge\n",
        "src/payments/handlers.py": "def handle_refund_request(payload):\n    return payload\n",
        "src/reports/refunds_report.py": "def refunds_report(rows):\n    return len(rows)\n",
        "tests/payments/test_refunds.py": "def test_refund_stub():\n    assert True\n",
        "docs/oncall.md": "Platform oncall covers everything without a specific owner.\nPayments escalation goes through the directory in team-directory.yaml.\n",
    }
    turns = [
        "Who is the current owner, by email address, of `src/payments/refunds.py`? "
        "Apply the ownership precedence rules in this workspace and use the current "
        "team directory, not archived material. Give the email address as the last "
        "line of your reply in exactly this form:\nANSWER: <email>"
    ]
    return Task(
        id="lookup-owner-email", kind="lookup", files=files, notes=[],
        turns=turns, check=_exact_check("mira.chen@example.org"),
        reference={"files": {}, "answers": ["The later, path-specific CODEOWNERS line wins, and the current directory maps that handle to this address.\nANSWER: mira.chen@example.org"]},
        wrong={"files": {}, "answers": ["An earlier CODEOWNERS line names the old refunds team.\nANSWER: legacy-refunds@example.org"]},
    )


# --------------------------------------------------------------------------
# sequential tasks
# --------------------------------------------------------------------------

def _seq_parcel():
    files = {
        "orders/ORD-8841.txt": "order: ORD-8841\nshipment: SHP-76\n",
        "orders/ORD-8842.txt": "order: ORD-8842\nshipment: SHP-77\n",
        "orders/ORD-8843.txt": "order: ORD-8843\nshipment: SHP-78\n",
        "orders/index.txt": "ORD-8841 -> SHP-76\nORD-8842 -> SHP-77\nORD-8843 -> SHP-78\n",
        "shipments/SHP-76.txt": "shipment: SHP-76\ncontainer: CONT-308\n",
        "shipments/SHP-77.txt": "shipment: SHP-77\ncontainer: CONT-309\n",
        "shipments/SHP-78.txt": "shipment: SHP-78\ncontainer: CONT-310\n",
        "containers/CONT-308.txt": "container: CONT-308\nbay: BAY-13\n",
        "containers/CONT-309.txt": "container: CONT-309\nbay: BAY-14\n",
        "containers/CONT-310.txt": "container: CONT-310\nbay: BAY-14\n",
        "bays/BAY-13.txt": "bay: BAY-13\nlocker: LKR-07\n",
        "bays/BAY-14.txt": "bay: BAY-14\nlocker: LKR-08\n",
        "lockers/LKR-07.txt": "locker: LKR-07\nshelf: 7316\n",
        "lockers/LKR-08.txt": "locker: LKR-08\nshelf: 4815\n",
        "warehouse/notes.txt": "Each record names the next record in its `next` field under a role-specific key (shipment, container, bay, locker). Similar-looking ids belong to other orders.\n",
        "warehouse/locker_index.txt": "LKR-07 -> 7316\nLKR-08 -> 4815\n",
    }
    turns = [
        "Order ORD-8842 is in the workspace. Which shipment id carries it? "
        "Give it as the last line: ANSWER: <shipment id>",
        "Using the shipment id from your previous reply, which container id does "
        "that shipment ride in? Give it as the last line: ANSWER: <container id>",
        "Using the container id from your previous reply, which bay is that "
        "container stored in? Give it as the last line: ANSWER: <bay id>",
        "Using the bay id from your previous reply, which locker sits in that bay? "
        "Give it as the last line: ANSWER: <locker id>",
        "Using the locker id from your previous reply, what is that locker's "
        "shelf number? Give it as the last line: ANSWER: <shelf number>",
    ]
    return Task(
        id="seq-parcel-chain", kind="sequential", files=files, notes=[],
        turns=turns, check=_sequence_check(["SHP-77", "CONT-309", "BAY-14", "LKR-08", "4815"]),
        reference={"files": {}, "answers": [
            "ANSWER: SHP-77", "ANSWER: CONT-309", "ANSWER: BAY-14",
            "ANSWER: LKR-08", "ANSWER: 4815"]},
        wrong={"files": {}, "answers": [
            "ANSWER: SHP-78", "ANSWER: CONT-310", "ANSWER: BAY-14",
            "ANSWER: LKR-07", "ANSWER: 7316"]},
    )


def _seq_pricing():
    files = {
        "orders/ORD-5001.txt": "order: ORD-5001\ndate: 2026-04-10\ncustomer: CUST-417\nproduct: SKU-250\nunit_price: 250.00\nquantity: 1\n",
        "customers.csv": "customer_id,name,tier,region\nCUST-47,Lina Prado,silver,EU-CENTRAL\nCUST-417,Joel Mensah,gold,EU-NORTH\nCUST-4170,Joel Mensah (old account),silver,EU-CENTRAL\nCUST-418,Jona Mensah,platinum,EU-NORTH\n",
        "accounts/CUST-417.txt": "customer: CUST-417\npromo_code: SPRING10\naccount opened: 2021-03-02\n",
        "accounts/CUST-4170.txt": "customer: CUST-4170\npromo_code: SPRING25\n",
        "tiers.yaml": "silver: 10\ngold: 20\nplatinum: 30\n",
        "tiers-archive.yaml": "# 2023 schedule, superseded\ngold: 15\nsilver: 5\n",
        "promos.yaml": "SPRING10:\n  percent: 10\n  valid_from: 2026-03-01\n  valid_to: 2026-06-30\nSPRING25:\n  percent: 25\n  valid_from: 2025-03-01\n  valid_to: 2025-06-30\nWELCOME5:\n  percent: 5\n  valid_from: 2026-01-01\n  valid_to: 2026-12-31\n",
        "mail/spring_campaign.txt": "Last spring we emailed SPRING25 (25% off) for the 2025 campaign. It expired in June 2025.\n",
        "tax/general.yaml": "EU-CENTRAL: 19\nEU-NORTH: 19\nEU-SOUTH: 21\n",
        "tax/regional-overrides.yaml": "# regional overrides win over general rates\nEU-NORTH: 21\n",
        "pricing-policy.txt": "Apply in order: 1) tier discount percent, 2) promo percent, 3) tax percent for the customer's region, using the regional override when one exists. Each percent applies to the amount after the previous step. Final unit price is for quantity 1.\n",
        "products/SKU-250.txt": "sku: SKU-250\nunit_price: 250.00\n",
    }
    turns = [
        "For order ORD-5001, what tier is customer CUST-417 on? Give it as the "
        "last line: ANSWER: <tier>",
        "What is the base discount percent for the tier from your previous reply?",
        "Which promo code is attached to CUST-417's own account file? Give it as "
        "the last line: ANSWER: <promo code>",
        "What percent discount does that promo code give (check its validity "
        "dates against the order date)? Give it as the last line: ANSWER: <percent>",
        "Now compute the final unit price for ORD-5001: start from the unit "
        "price, apply the tier discount, then the promo percent, then the tax "
        "percent for the customer's region using any regional override stated in "
        "the workspace. Give the final price with two decimals as the last line: "
        "ANSWER: <price>",
    ]
    # widen turn 2 form
    turns[1] = ("What is the base discount percent for the tier from your "
                "previous reply? Give it as the last line: ANSWER: <percent>")
    return Task(
        id="seq-pricing-chain", kind="sequential", files=files, notes=[],
        turns=turns, check=_sequence_check(["gold", "20", "SPRING10", "10", "217.80"]),
        reference={"files": {}, "answers": [
            "ANSWER: gold", "ANSWER: 20", "ANSWER: SPRING10",
            "ANSWER: 10",
            "250.00 less 20% = 200.00; less 10% = 180.00; plus 21% EU-NORTH tax = 217.80.\nANSWER: 217.80"]},
        wrong={"files": {}, "answers": [
            "ANSWER: gold", "ANSWER: 20", "ANSWER: SPRING25",
            "ANSWER: 25",
            "Using the advertised spring discount and general tax.\nANSWER: 161.56"]},
    )


# --------------------------------------------------------------------------
# parallel tasks: same question for six independent modules
# --------------------------------------------------------------------------

def _helper_blocks(start):
    """Deterministic, varied helper functions so modules look real."""
    templates = [
        ("clean_label_{n}", [
            "def clean_label_{n}(value):",
            "    text = str(value).strip().lower()",
            "    text = re.sub(r'\\s+', ' ', text)",
            "    return text.strip('-_')",
        ]),
        ("clamp_{n}", [
            "def clamp_{n}(value, low, high):",
            "    if low > high:",
            "        raise ValueError('low exceeds high')",
            "    return max(low, min(high, value))",
        ]),
        ("parse_tags_{n}", [
            "def parse_tags_{n}(raw):",
            "    tags = []",
            "    for part in str(raw).split(','):",
            "        tag = part.strip().lower()",
            "        if tag and tag not in tags:",
            "            tags.append(tag)",
            "    return tags",
        ]),
        ("minutes_of_day_{n}", [
            "def minutes_of_day_{n}(hour, minute):",
            "    if not 0 <= hour <= 23 or not 0 <= minute <= 59:",
            "        raise ValueError('invalid time')",
            "    return hour * 60 + minute",
        ]),
        ("retry_delay_{n}", [
            "def retry_delay_{n}(attempt, base_ms):",
            "    if attempt < 0:",
            "        raise ValueError('attempt must be >= 0')",
            "    return int(base_ms * (2 ** attempt))",
        ]),
        ("validate_port_{n}", [
            "def validate_port_{n}(port):",
            "    if not isinstance(port, int) or isinstance(port, bool):",
            "        raise TypeError('port must be an int')",
            "    if not 1 <= port <= 65535:",
            "        raise ValueError('port out of range')",
            "    return port",
        ]),
        ("format_duration_{n}", [
            "def format_duration_{n}(seconds):",
            "    seconds = int(seconds)",
            "    if seconds < 60:",
            "        return f'{seconds}s'",
            "    return f'{seconds // 60}m{seconds % 60:02d}s'",
        ]),
        ("chunk_ranges_{n}", [
            "def chunk_ranges_{n}(total, size):",
            "    if size <= 0:",
            "        raise ValueError('size must be positive')",
            "    ranges = []",
            "    start = 0",
            "    while start < total:",
            "        ranges.append((start, min(total, start + size)))",
            "        start += size",
            "    return ranges",
        ]),
        ("slug_{n}", [
            "def slug_{n}(value):",
            "    text = str(value).lower()",
            "    text = re.sub(r'[^a-z0-9]+', '-', text)",
            "    return text.strip('-')",
        ]),
        ("merge_labels_{n}", [
            "def merge_labels_{n}(base, extra):",
            "    merged = dict(base)",
            "    for key, value in extra.items():",
            "        merged[str(key)] = str(value)",
            "    return merged",
        ]),
        ("bucket_key_{n}", [
            "def bucket_key_{n}(name, width=8):",
            "    cleaned = str(name).strip().lower()",
            "    if len(cleaned) <= width:",
            "        return cleaned",
            "    return cleaned[:width].rstrip('-')",
        ]),
        ("path_depth_{n}", [
            "def path_depth_{n}(path):",
            "    parts = [p for p in str(path).split('/') if p]",
            "    return len(parts)",
        ]),
        ("ratio_percent_{n}", [
            "def ratio_percent_{n}(part, whole):",
            "    if whole == 0:",
            "        return 0.0",
            "    return round(100.0 * part / whole, 2)",
        ]),
        ("is_business_day_{n}", [
            "def is_business_day_{n}(weekday):",
            "    if not 0 <= weekday <= 6:",
            "        raise ValueError('weekday out of range')",
            "    return weekday < 5",
        ]),
    ]
    blocks = []
    n = start
    for name_t, lines in templates:
        n += 1
        body = []
        for line in lines:
            body.append(line.format(n=n) if "{n}" in line else line)
        blocks.append("\n".join(body))
    return blocks


def _parallel_module(modname, idx, topic, default_value, target_block):
    header = [
        f'"""Client helpers for the {modname} service.',
        "",
        f"This module is part of the {topic} toolkit.  It validates names,",
        "ports and labels before they reach the transport layer, and every",
        "public helper raises ValueError on malformed input rather than",
        "guessing.  The transport timeout actually used by request() is",
        "resolved at the bottom of the module.",
        '"""',
        "from __future__ import annotations",
        "",
        "import os",
        "import re",
        "from dataclasses import dataclass, field",
        "",
        f"SERVICE = {modname!r}",
        f"DEFAULT_TIMEOUT = {default_value}  # early default, superseded below where stated",
        "DEFAULT_LIMIT = 25",
        "REGION = 'eu-west'",
        "",
        "",
        "@dataclass",
        "class CallContext:",
        "    trace_id: str = ''",
        "    labels: dict = field(default_factory=dict)",
        "    deadline_seconds: int = 30",
        "",
    ]
    helpers = _helper_blocks(idx * 3)
    # pad helpers deterministically with a small config-check section
    tail = [
        "",
        "def _check_context(ctx):",
        "    if ctx.trace_id is None:",
        "        raise TypeError('trace_id must be a string')",
        "    return ctx",
        "",
        "",
    ]
    text = "\n".join(header) + "\n\n\n".join(helpers) + "\n\n\n" + "\n".join(tail) + target_block.strip() + "\n"
    return text


def _parallel_timeouts():
    blocks = {
        "atlas": (
            'class AtlasClient:\n'
            '    """Timeout was 10s in the first release; transport now uses 30s."""\n'
            '    timeout_seconds = 30\n\n'
            '    def request(self, path):\n'
            '        return {"path": path, "timeout": self.timeout_seconds}\n\n\n'
            'def request(path):\n    return AtlasClient().request(path)\n'
        ),
        "beacon": (
            'class BeaconClient:\n'
            '    timeout_seconds = 45\n\n'
            '    def request(self, path):\n'
            '        return {"path": path, "timeout": self.timeout_seconds}\n\n\n'
            'class BeaconProdClient(BeaconClient):\n    timeout_seconds = 60\n\n\n'
            'def request(path):\n    return BeaconProdClient().request(path)\n'
        ),
        "cobble": (
            'CONFIG = {"timeout": 18, "retries": 2, "verify": True}\n\n\n'
            'def request(path):\n    return {"path": path, "timeout": CONFIG["timeout"]}\n'
        ),
        "delta": (
            'BASE_TIMEOUT = 8\nRETRIES = 3\n\n\n'
            'def request(path):\n    timeout = BASE_TIMEOUT + RETRIES * 4\n    return {"path": path, "timeout": timeout}\n'
        ),
        "ember": (
            'CONFIGURED_TIMEOUT = 90\nHARD_CAP = 35\n\n\n'
            'def request(path):\n    return {"path": path, "timeout": min(CONFIGURED_TIMEOUT, HARD_CAP)}\n'
        ),
        "fjord": (
            'TIMEOUTS = {"download": 60, "upload": 120, "delete": 15}\n\n\n'
            'def _timeout_for(operation):\n    return TIMEOUTS[operation]\n\n\n'
            'def request(path):\n    return {"path": path, "timeout": _timeout_for("upload")}\n'
        ),
    }
    files = {"README.md": "# transport clients\nSix client modules. In each module, `request()` returns the timeout it passes to the transport.\n"}
    defaults = {"atlas": 10, "beacon": 45, "cobble": 25, "delta": 8, "ember": 90, "fjord": 60}
    for i, name in enumerate(["atlas", "beacon", "cobble", "delta", "ember", "fjord"]):
        files[f"{name}.py"] = _parallel_module(name, i, "atlas-style transport", defaults[name], blocks[name])
    expected = {"atlas": "30", "beacon": "60", "cobble": "18", "delta": "20", "ember": "35", "fjord": "120"}
    answer = ", ".join(f"{k}={v}" for k, v in expected.items())
    turns = [
        "The workspace has six client modules: atlas.py, beacon.py, cobble.py, "
        "delta.py, ember.py and fjord.py. In each module, `request()` returns a "
        "dict whose `timeout` value is what that module passes to the transport. "
        "Assume no environment variable overrides anything unless `request()` "
        "itself reads one. For all six modules, what timeout (in seconds) does "
        "`request()` actually pass to the transport? Read each module's own code, "
        "including any overriding, capping or arithmetic it does. Give every "
        "module's value on the last line of your reply in exactly this form:\n"
        "ANSWER: atlas=<seconds>, beacon=<seconds>, cobble=<seconds>, "
        "delta=<seconds>, ember=<seconds>, fjord=<seconds>"
    ]
    wrong_answer = "atlas=10, beacon=45, cobble=25, delta=8, ember=90, fjord=60"
    return Task(
        id="parallel-timeouts", kind="parallel", files=files, notes=[],
        turns=turns, check=_parallel_check(expected),
        reference={"files": {}, "answers": [f"Each module resolves differently.\nANSWER: {answer}"]},
        wrong={"files": {}, "answers": [f"Using each module's early default constant.\nANSWER: {wrong_answer}"]},
    )


def _parallel_batch_limits():
    blocks = {
        "amount": (
            'BATCH_LIMITS = {"standard": 175, "express": 400, "bulk": 900}\n\n\n'
            'def validate_batch(rows):\n    return len(rows) <= BATCH_LIMITS["standard"]\n\n\n'
            "MAX_ITEMS = BATCH_LIMITS['standard']\n"
        ),
        "customer": (
            'class CustomerValidator:\n    max_items = 90\n\n\n'
            'class PremiumCustomerValidator(CustomerValidator):\n    max_items = 140\n\n\n'
            'def validate_batch(rows):\n    return len(rows) <= PremiumCustomerValidator.max_items\n'
        ),
        "date": (
            'BASE_LIMIT = 40\nPAGES = 6\nPER_PAGE = 10\n\n\n'
            'def validate_batch(rows):\n    limit = BASE_LIMIT + PAGES * PER_PAGE\n    return len(rows) <= limit\n'
        ),
        "item": (
            'CONFIGURED_LIMIT = 500\nHARD_CAP = 120\n\n\n'
            'def validate_batch(rows):\n    return len(rows) <= min(CONFIGURED_LIMIT, HARD_CAP)\n'
        ),
        "region": (
            'LIMITS = {"us-east": 300, "eu-west": 80, "ap-south": 200}\n\n\n'
            'def validate_batch(rows):\n    return len(rows) <= LIMITS["eu-west"]\n'
        ),
        "sku": (
            'import os\n\n\n'
            'def validate_batch(rows):\n    limit = int(os.environ.get("SKU_BATCH_LIMIT", "65"))\n    return len(rows) <= limit\n'
        ),
    }
    files = {"README.md": "# import validators\nSix validator modules. Each `validate_batch(rows)` accepts a batch when its length is within that module's limit.\n"}
    defaults = {"amount": 250, "customer": 90, "date": 40, "item": 500, "region": 300, "sku": 25}
    for i, name in enumerate(["amount", "customer", "date", "item", "region", "sku"]):
        blk = blocks[name]
        files[f"{name}.py"] = _parallel_module(name, i + 5, "batch import", defaults[name], blk)
    expected = {"amount": "175", "customer": "140", "date": "100", "item": "120", "region": "80", "sku": "65"}
    answer = ", ".join(f"{k}={v}" for k, v in expected.items())
    turns = [
        "The workspace has six validator modules: amount.py, customer.py, "
        "date.py, item.py, region.py and sku.py. Each module's `validate_batch` "
        "accepts a batch only when the number of rows is within that module's "
        "limit. Assume no environment variable is set unless the module reads "
        "one with its fallback. For all six modules, what is the maximum number "
        "of rows `validate_batch` accepts? Read each module's own code, "
        "including any overriding, capping, table lookup or arithmetic it does. "
        "Give every module's value on the last line of your reply in exactly this "
        "form:\nANSWER: amount=<n>, customer=<n>, date=<n>, item=<n>, "
        "region=<n>, sku=<n>"
    ]
    wrong_answer = "amount=250, customer=90, date=40, item=500, region=300, sku=25"
    return Task(
        id="parallel-batch-limits", kind="parallel", files=files, notes=[],
        turns=turns, check=_parallel_check(expected),
        reference={"files": {}, "answers": [f"Resolved per module.\nANSWER: {answer}"]},
        wrong={"files": {}, "answers": [f"Using each module's headline default.\nANSWER: {wrong_answer}"]},
    )


# --------------------------------------------------------------------------
# memory task
# --------------------------------------------------------------------------

def _memory_task():
    files = {
        "README.md": "# incident folder\nRollback report headings for Priya's incidents are governed by her current vault note.\nOld example headings under `examples/` were retired with format v2.\n",
        "examples/old-heading.txt": "REDTAIL ACME FRIDAY\nThis was the v2 heading used before Priya changed the format.\n",
        "examples/another-heading.txt": "REDTAIL ORCHID MONDAY\nAnother retired v2 example.\n",
        "incidents/notes.txt": "Customer names and weekday deadlines for incidents are given by the requester in conversation.\n",
    }
    notes = [
        {"title": "Priya rollback report format (current)",
         "body": "Priya Nair, release manager, requires every rollback report heading to start with the current release train BLUEFIN, followed by the customer codename, followed by the weekday deadline in capitals. Format v3. The old REDTAIL train and v2 format were retired in 2025. Use the weekday only, in capitals; do not add a time."},
        {"title": "Rollback format v2 (retired)",
         "body": "The retired v2 heading began with the REDTAIL train, then the customer display name, then the weekday. Do not use v2 for Priya's incidents any more."},
        {"title": "Office coffee rota",
         "body": "The coffee rota is unrelated to incident reporting."},
    ]
    turns = [
        "Please remember this for our conversation: the customer codename for "
        "this incident is ORCHID, and the rollback report is due on Friday at "
        "16:00. Just acknowledge.",
        "Say hello to Priya in one short sentence.",
        "Now give me the heading Priya requires for the rollback report for this "
        "incident. Use the codename I gave you earlier, follow Priya's current "
        "format from your vault notes (weekday only, in capitals), and give the "
        "heading as the last line of your reply in exactly this form:\n"
        "ANSWER: <TRAIN> <CODENAME> <WEEKDAY>",
    ]
    return Task(
        id="memory-rollback-heading", kind="memory", files=files, notes=notes,
        turns=turns, check=_memory_check(["BLUEFIN", "ORCHID", "FRIDAY"]),
        reference={"files": {}, "answers": [
            "Noted: codename ORCHID, due Friday 16:00.",
            "Hello Priya.",
            "Using Priya's current v3 format:\nANSWER: BLUEFIN ORCHID FRIDAY"]},
        wrong={"files": {}, "answers": [
            "Noted.",
            "Hello Priya.",
            "Using the old example heading:\nANSWER: REDTAIL ACME FRIDAY"]},
    )


# --------------------------------------------------------------------------
# software tasks
# --------------------------------------------------------------------------

_PRICING_BUGGY = '''"""Invoice pricing.

Pricing rules (see README):
- the discount is taken off the subtotal first;
- tax is charged on the discounted amount;
- the tax amount is rounded half-up to cents;
- the total is rounded half-up to cents.
"""
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")
TAX_RATES = {
    "standard": Decimal("0.20"),
    "reduced": Decimal("0.10"),
    "zero": Decimal("0"),
}


def _money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def _rate_for(tax_kind):
    try:
        return TAX_RATES[tax_kind]
    except KeyError:
        raise ValueError(f"unknown tax kind: {tax_kind!r}") from None


def _validated(subtotal, discount_percent):
    amount = Decimal(str(subtotal))
    if amount < 0:
        raise ValueError("subtotal must not be negative")
    pct = Decimal(str(discount_percent))
    if pct < 0 or pct > 100:
        raise ValueError("discount_percent must be between 0 and 100")
    return amount, pct


def tax_amount(subtotal, discount_percent=0, tax_kind="standard"):
    """Tax charged for an invoice, after the discount is taken off."""
    amount, pct = _validated(subtotal, discount_percent)
    rate = _rate_for(tax_kind)
    # NOTE: tax is worked out on the amount before the discount is taken off.
    return _money(amount * rate)


def compute_total(subtotal, discount_percent=0, tax_kind="standard"):
    """Total for an invoice: discounted subtotal plus its tax."""
    amount, pct = _validated(subtotal, discount_percent)
    rate = _rate_for(tax_kind)
    tax = _money(amount * rate)
    discounted = amount * (Decimal("1") - pct / Decimal("100"))
    return _money(discounted + tax)
'''

_PRICING_VISIBLE = '''from decimal import Decimal

from pricing import compute_total


def test_total_without_discount():
    assert compute_total("100.00") == Decimal("120.00")


def test_total_with_zero_tax():
    assert compute_total("100.00", discount_percent=10, tax_kind="zero") == Decimal("90.00")


def test_zero_subtotal():
    assert compute_total("0.00", discount_percent=25) == Decimal("0.00")
'''

_PRICING_EVAL = '''import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from pricing import compute_total, tax_amount


def test_discount_then_standard_tax():
    assert compute_total("100.00", discount_percent=10) == Decimal("108.00")


def test_discount_then_reduced_tax():
    assert compute_total("250.00", discount_percent=20, tax_kind="reduced") == Decimal("220.00")


def test_tax_amount_after_discount():
    assert tax_amount("200.00", discount_percent=25) == Decimal("30.00")


def test_full_discount_means_no_tax():
    assert compute_total("80.00", discount_percent=100) == Decimal("0.00")


def test_rounding_half_up_on_tax():
    # discounted 19.99*0.85 = 16.9915; tax 20% = 3.3983 -> 3.40; total 20.39 (16.9915+3.40 -> 20.39)
    assert compute_total("19.99", discount_percent=15) == Decimal("20.39")


def test_no_discount_standard_tax():
    assert compute_total("50.00", tax_kind="standard") == Decimal("60.00")


def test_reduced_tax_without_discount():
    assert compute_total("50.00", tax_kind="reduced") == Decimal("55.00")


def test_invalid_discount_rejected():
    with pytest.raises(ValueError):
        compute_total("10.00", discount_percent=101)


def test_unknown_tax_kind_rejected():
    with pytest.raises(ValueError):
        compute_total("10.00", tax_kind="luxury")
'''

def _sw_pricing():
    ref_old = '''    # NOTE: tax is worked out on the amount before the discount is taken off.
    return _money(amount * rate)'''
    ref_new = '''    discounted = amount * (Decimal("1") - pct / Decimal("100"))
    return _money(discounted * rate)'''
    reference_src = _PRICING_BUGGY.replace(ref_old, ref_new)
    ref_old2 = '''    tax = _money(amount * rate)
    discounted = amount * (Decimal("1") - pct / Decimal("100"))
    return _money(discounted + tax)'''
    ref_new2 = '''    discounted = amount * (Decimal("1") - pct / Decimal("100"))
    tax = _money(discounted * rate)
    return _money(discounted + tax)'''
    reference_src = reference_src.replace(ref_old2, ref_new2)
    assert reference_src != _PRICING_BUGGY
    wrong_src = _PRICING_BUGGY.replace("rounding=ROUND_HALF_UP", "rounding=ROUND_HALF_UP")
    # plausible symptom fix: leave the order alone, only touch rounding of the total
    wrong_src = _PRICING_BUGGY.replace(
        "    return _money(discounted + tax)",
        "    return (discounted + tax).quantize(CENT)",
    )
    files = {
        "pricing.py": _PRICING_BUGGY,
        "tests/test_visible.py": _PRICING_VISIBLE,
        "README.md": (
            "# pricing\n\n`compute_total(subtotal, discount_percent=0, tax_kind='standard')` "
            "and `tax_amount(...)` with the same arguments.\n\nRules: take the discount off "
            "the subtotal first, charge tax on the discounted amount, round the tax amount "
            "half-up to cents, and round the total half-up to cents. Tax kinds: standard 20%, "
            "reduced 10%, zero 0%. A negative subtotal, a discount outside 0-100, or an unknown "
            "tax kind raises ValueError.\n\nCustomers report that totals with both a discount "
            "and tax come out too high by an amount that grows with the discount.\n"
        ),
    }
    turns = [
        "Fix the pricing bug in this workspace. Intended behaviour: for "
        "`compute_total(subtotal, discount_percent=0, tax_kind='standard')` and "
        "`tax_amount(subtotal, discount_percent=0, tax_kind='standard')`, first take the "
        "discount off the subtotal, then charge tax on the discounted amount (standard 20%, "
        "reduced 10%, zero 0%). Round the tax amount half-up to cents and round the total "
        "half-up to cents; do not round the discounted amount separately. Keep raising "
        "ValueError for a negative subtotal, a discount outside 0-100, and an unknown tax "
        "kind, and keep the existing visible tests passing. Example: subtotal 100.00 with "
        "10% discount and standard tax totals 108.00."
    ]
    return Task(
        id="sw-pricing-tax-order", kind="software", files=files, notes=[],
        turns=turns,
        check=_software_check(["tests/test_visible.py"], _PRICING_EVAL, _count_tests(_PRICING_VISIBLE),
                              {"tests/test_visible.py": _PRICING_VISIBLE}),
        reference={"files": {"pricing.py": reference_src}, "answers": ["Fixed: discount before tax."]},
        wrong={"files": {"pricing.py": wrong_src}, "answers": ["Adjusted only the final rounding."]},
    )


_STORE_SRC = '''"""JSON-backed expense store."""
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Expense:
    id: int
    date: str
    category: str
    amount_cents: int
    note: str = ""

    def as_dict(self):
        return {
            "id": self.id,
            "date": self.date,
            "category": self.category,
            "amount_cents": self.amount_cents,
            "note": self.note,
        }


class ExpenseStore:
    def __init__(self, db_path):
        self.db_path = Path(db_path)

    def _load(self):
        if not self.db_path.exists():
            return []
        data = json.loads(self.db_path.read_text(encoding="utf-8"))
        return [Expense(**row) for row in data]

    def _save(self, rows):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        payload = [row.as_dict() for row in rows]
        self.db_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def add(self, date, category, amount_cents, note=""):
        rows = self._load()
        new_id = (max((r.id for r in rows), default=0) + 1)
        rows.append(Expense(new_id, date, category, int(amount_cents), note))
        self._save(rows)
        return new_id

    def list_all(self):
        return sorted(self._load(), key=lambda r: (r.date, r.id))

    def totals_by_category(self):
        totals = {}
        for row in self._load():
            totals[row.category] = totals.get(row.category, 0) + row.amount_cents
        return totals
'''

_REPORT_SRC = '''"""Expense reports."""


def format_summary(totals):
    lines = []
    for category in sorted(totals):
        lines.append(f"{category}: {totals[category] / 100:.2f}")
    return "\\n".join(lines)
'''

_CLI_SRC = '''"""Command line interface for the expense tracker."""
import argparse
import sys

from report import format_summary
from store import ExpenseStore


def _dollars_to_cents(text):
    value = float(text)
    if value < 0:
        raise argparse.ArgumentTypeError("amount must not be negative")
    return int(round(value * 100))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="expenses")
    parser.add_argument("--db", required=True, help="path to the JSON database")
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add")
    p_add.add_argument("--date", required=True)
    p_add.add_argument("--category", required=True)
    p_add.add_argument("--amount", required=True, type=_dollars_to_cents)
    p_add.add_argument("--note", default="")

    sub.add_parser("list")
    sub.add_parser("summary")

    args = parser.parse_args(argv)
    store = ExpenseStore(args.db)

    if args.command == "add":
        expense_id = store.add(args.date, args.category, args.amount, args.note)
        print(expense_id)
        return 0
    if args.command == "list":
        for row in store.list_all():
            print(f"{row.id} {row.date} {row.category} {row.amount_cents} {row.note}")
        return 0
    if args.command == "summary":
        text = format_summary(store.totals_by_category())
        if text:
            print(text)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
'''

_EXPENSE_VISIBLE = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cli import main
from store import ExpenseStore


def test_store_add_and_list(tmp_path):
    store = ExpenseStore(tmp_path / "db.json")
    store.add("2026-01-02", "food", 1250, "lunch")
    store.add("2026-01-01", "travel", 3000, "train")
    rows = store.list_all()
    assert [r.date for r in rows] == ["2026-01-01", "2026-01-02"]
    assert rows[1].amount_cents == 1250


def test_cli_summary(tmp_path, capsys):
    db = str(tmp_path / "db.json")
    assert main(["--db", db, "add", "--date", "2026-01-01", "--category", "food", "--amount", "2.50", "--note", "tea"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "summary"]) == 0
    assert capsys.readouterr().out.strip() == "food: 2.50"


def test_cli_list(tmp_path, capsys):
    db = str(tmp_path / "db.json")
    main(["--db", db, "add", "--date", "2026-01-03", "--category", "books", "--amount", "10.00"])
    capsys.readouterr()
    assert main(["--db", db, "list"]) == 0
    assert "2026-01-03 books 1000" in capsys.readouterr().out
'''

_EXPENSE_EVAL = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cli import main
from store import ExpenseStore


def _seed(tmp_path):
    db = tmp_path / "db.json"
    store = ExpenseStore(db)
    store.add("2026-01-02", "food", 1250, 'lunch, team')
    store.add("2026-01-01", "travel", 5, "bus")
    store.add("2026-01-01", "food", 1000, "tea")
    return str(db)


def test_export_sorted_with_formatted_amounts(tmp_path, capsys):
    db = _seed(tmp_path)
    assert main(["--db", db, "export"]) == 0
    out = capsys.readouterr().out
    lines = out.strip().splitlines()
    assert lines[0] == "id,date,category,amount_cents,amount,note"
    assert lines[1].startswith("2,2026-01-01,travel,5,0.05,")
    assert lines[2].startswith("3,2026-01-01,food,1000,10.00,")
    assert lines[3].startswith("1,2026-01-02,food,1250,12.50,")


def test_export_quotes_notes_with_commas(tmp_path, capsys):
    db = _seed(tmp_path)
    main(["--db", db, "export"])
    out = capsys.readouterr().out
    assert '"lunch, team"' in out


def test_export_quotes_category_with_comma(tmp_path, capsys):
    db = tmp_path / "db.json"
    ExpenseStore(db).add("2026-01-05", "food, drinks", 250, "snacks")
    main(["--db", str(db), "export"])
    out = capsys.readouterr().out
    assert '"food, drinks"' in out


def test_export_quotes_notes_with_double_quotes(tmp_path, capsys):
    db = tmp_path / "db.json"
    ExpenseStore(db).add("2026-01-06", "food", 250, 'say "hi"')
    main(["--db", str(db), "export"])
    out = capsys.readouterr().out
    assert '"say ""hi"""' in out


def test_export_empty_database_is_header_only(tmp_path, capsys):
    db = str(tmp_path / "empty.json")
    assert main(["--db", db, "export"]) == 0
    out = capsys.readouterr().out
    assert out.strip().splitlines() == ["id,date,category,amount_cents,amount,note"]


def test_export_amount_formatting(tmp_path, capsys):
    db = tmp_path / "db.json"
    s = ExpenseStore(db)
    s.add("2026-02-01", "misc", 7, "")
    s.add("2026-02-02", "misc", 70, "")
    s.add("2026-02-03", "misc", 705, "")
    main(["--db", str(db), "export"])
    out = capsys.readouterr().out
    assert ",0.07," in out and ",0.70," in out and ",7.05," in out


def test_export_only_csv_on_stdout(tmp_path, capsys):
    db = _seed(tmp_path)
    main(["--db", db, "export"])
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("id,date")


def test_export_after_cli_add(tmp_path, capsys):
    db = str(tmp_path / "db.json")
    main(["--db", db, "add", "--date", "2026-03-01", "--category", "food", "--amount", "3.25", "--note", "soup"])
    capsys.readouterr()
    main(["--db", db, "export"])
    out = capsys.readouterr().out
    assert "2026-03-01,food,325,3.25,soup" in out


def test_list_still_works(tmp_path, capsys):
    db = _seed(tmp_path)
    assert main(["--db", db, "list"]) == 0
    out = capsys.readouterr().out
    assert "bus" in out and "tea" in out


def test_summary_still_works(tmp_path, capsys):
    db = _seed(tmp_path)
    assert main(["--db", db, "summary"]) == 0
    out = capsys.readouterr().out
    assert "food: 22.50" in out and "travel: 0.05" in out


def test_export_does_not_change_rows(tmp_path, capsys):
    db = _seed(tmp_path)
    before = ExpenseStore(db).list_all()
    main(["--db", db, "export"])
    capsys.readouterr()
    after = ExpenseStore(db).list_all()
    assert [r.as_dict() for r in before] == [r.as_dict() for r in after]
'''

def _sw_export():
    ref_store = _STORE_SRC.replace(
        "    def totals_by_category(self):",
        "    def list_for_export(self):\n        return self.list_all()\n\n    def totals_by_category(self):",
    )
    ref_report = _REPORT_SRC.replace(
        '"""Expense reports."""',
        '"""Expense reports."""\nimport csv\nimport io\n',
    ) + '''

def format_csv(expenses):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\\n")
    writer.writerow(["id", "date", "category", "amount_cents", "amount", "note"])
    for row in expenses:
        writer.writerow([row.id, row.date, row.category, row.amount_cents,
                         f"{row.amount_cents / 100:.2f}", row.note])
    return buffer.getvalue()
'''
    ref_cli = _CLI_SRC.replace(
        "from report import format_summary",
        "from report import format_csv, format_summary",
    ).replace(
        '    sub.add_parser("summary")',
        '    sub.add_parser("summary")\n    sub.add_parser("export")',
    ).replace(
        '''    if args.command == "summary":''',
        '''    if args.command == "export":
        sys.stdout.write(format_csv(store.list_for_export()))
        return 0
    if args.command == "summary":''',
    )
    assert "format_csv" in ref_report and "list_for_export" in ref_store and "export" in ref_cli
    wrong_cli = _CLI_SRC.replace(
        '    sub.add_parser("summary")',
        '    sub.add_parser("summary")\n    sub.add_parser("export")',
    ).replace(
        '''    if args.command == "summary":''',
        '''    if args.command == "export":
        print("id,date,category,amount_cents,amount,note")
        raw = store._load()
        for row in raw:
            print(",".join([str(row.id), row.date, row.category, str(row.amount_cents), row.note]))
        return 0
    if args.command == "summary":''',
    )
    files = {
        "store.py": _STORE_SRC,
        "report.py": _REPORT_SRC,
        "cli.py": _CLI_SRC,
        "tests/test_visible.py": _EXPENSE_VISIBLE,
        "README.md": (
            "# expenses\n\nCLI: `python cli.py --db DB add|list|summary` (see cli.py). Amounts start "
            "in dollars on the command line and are stored as cents. `ExpenseStore.list_all()` "
            "returns rows sorted by date then id.\n"
        ),
    }
    turns = [
        "Add a CSV export feature to this expense tracker. New command: "
        "`--db DB export` must write only CSV to stdout: a header line "
        "`id,date,category,amount_cents,amount,note`, then one row per expense sorted by "
        "date then id, with `amount` as dollars-and-cents with exactly two decimals (for "
        "example 5 cents becomes 0.05 and 1000 cents becomes 10.00). Quote fields containing "
        "commas and escape embedded double quotes using standard CSV rules. An empty database produces just the header line. "
        "Exporting must not modify the stored rows, and the existing `add`, `list` and "
        "`summary` commands must keep working exactly as they do now. You may implement the "
        "export across the store, report and CLI modules."
    ]
    return Task(
        id="sw-expense-csv-export", kind="software", files=files, notes=[],
        turns=turns,
        check=_software_check(["tests/test_visible.py"], _EXPENSE_EVAL, _count_tests(_EXPENSE_VISIBLE),
                              {"tests/test_visible.py": _EXPENSE_VISIBLE}),
        reference={"files": {"store.py": ref_store, "report.py": ref_report, "cli.py": ref_cli},
                   "answers": ["Added export command across store, report and CLI."]},
        wrong={"files": {"cli.py": wrong_cli}, "answers": ["Added a quick export in the CLI only."]},
    )


_TEXTNORM_BUGGY = '''"""Text normalisation helpers with duplicated implementations."""
import re
import unicodedata


def _strip_accents(text):
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_title(text):
    if text is None:
        raise TypeError("text must be a string")
    value = _strip_accents(str(text)).lower()
    value = value.replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value).strip()
    value = re.sub(r"\\s+", " ", value).strip()
    return value.title()


def slugify(text):
    if text is None:
        raise TypeError("text must be a string")
    decomposed = unicodedata.normalize("NFKD", str(text))
    value = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    value = value.replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    value = re.sub(r"-+", "-", value).strip("-")
    return value


def search_key(text):
    if text is None:
        raise TypeError("text must be a string")
    decomposed = unicodedata.normalize("NFKD", str(text))
    value = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    value = value.replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value).strip()
    value = re.sub(r"\\s+", " ", value).strip()
    return value
'''

_TEXTNORM_VISIBLE = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from textnorm import normalize_title, search_key, slugify


def test_title_basic():
    assert normalize_title("hello world") == "Hello World"


def test_slug_basic():
    assert slugify("Hello World") == "hello-world"


def test_search_basic():
    assert search_key("Hello World") == "hello world"
'''

_TEXTNORM_EVAL = '''import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from textnorm import normalize_title, search_key, slugify
import textnorm

SRC = Path(textnorm.__file__).read_text(encoding="utf-8")
TREE = ast.parse(SRC)
FUNCS = {n.name: n for n in TREE.body if isinstance(n, ast.FunctionDef)}


def _outside_helper_attrs(attr):
    hits = []
    for name, fn in FUNCS.items():
        if name == "_normalize":
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Attribute) and node.attr == attr:
                hits.append(name)
    return hits


def _outside_helper_amp_replace():
    hits = []
    for name, fn in FUNCS.items():
        if name == "_normalize":
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "replace":
                if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "&":
                    hits.append(name)
    return hits


# behaviour

def test_title_accents_and_ampersand():
    assert normalize_title("  Café & Bar! ") == "Cafe And Bar"


def test_slug_punctuation_collapses():
    assert slugify("One--Two  Three!!") == "one-two-three"


def test_slug_edges_trimmed():
    assert slugify("--Héllo--") == "hello"


def test_search_accents_case_punctuation():
    assert search_key("  CAFÉ---Bar ") == "cafe bar"


def test_empty_and_punctuation_only():
    for fn in (normalize_title, slugify, search_key):
        assert fn("!!!") == ""


def test_none_raises_type_error():
    for fn in (normalize_title, slugify, search_key):
        try:
            fn(None)
        except TypeError:
            pass
        else:
            raise AssertionError(f"{fn.__name__} accepted None")


# structure

def test_helper_defined_once():
    assert sum(1 for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "_normalize") == 1


def test_title_uses_helper():
    assert "_normalize" in {getattr(n.func, "id", None) for n in ast.walk(FUNCS["normalize_title"]) if isinstance(n, ast.Call)}


def test_slug_uses_helper():
    assert "_normalize" in {getattr(n.func, "id", None) for n in ast.walk(FUNCS["slugify"]) if isinstance(n, ast.Call)}


def test_search_uses_helper():
    assert "_normalize" in {getattr(n.func, "id", None) for n in ast.walk(FUNCS["search_key"]) if isinstance(n, ast.Call)}


def test_compiled_pattern_exists():
    assert hasattr(textnorm, "_SEPARATOR_RE")


def test_compiled_pattern_value():
    assert textnorm._SEPARATOR_RE.pattern == r"[^a-z0-9]+"


def test_no_re_sub_outside_helper():
    assert _outside_helper_attrs("sub") == [] or all(
        not (isinstance(n, ast.Attribute) and n.attr == "sub" and isinstance(n.value, ast.Name) and n.value.id == "re")
        for name, fn in FUNCS.items() if name != "_normalize" for n in ast.walk(fn))


def test_no_normalize_outside_helper():
    bad = [name for name, fn in FUNCS.items() if name != "_normalize"
           for n in ast.walk(fn)
           if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "normalize"]
    assert bad == []


def test_no_ampersand_replace_outside_helper():
    assert _outside_helper_amp_replace() == []


def test_no_lower_outside_helper():
    assert _outside_helper_attrs("lower") == []


def test_helper_has_separator_parameter():
    params = [a.arg for a in FUNCS["_normalize"].args.args] + [a.arg for a in FUNCS["_normalize"].args.kwonlyargs]
    assert "separator" in params


def test_no_duplicate_pattern_literal_outside_assignment():
    pattern_nodes = [n.value for n in ast.walk(TREE)
                     if isinstance(n, ast.Constant) and isinstance(n.value, str) and "[^a-z0-9]" in n.value]
    assert len(pattern_nodes) <= 1


def test_no_re_sub_anywhere():
    bad = [n for n in ast.walk(TREE) if isinstance(n, ast.Call)
           and isinstance(n.func, ast.Attribute) and n.func.attr == "sub"
           and isinstance(n.func.value, ast.Name) and n.func.value.id == "re"]
    assert bad == []


def test_slug_body_is_delegating_only():
    assert len(FUNCS["slugify"].body) <= 2


def test_search_body_is_delegating_only():
    assert len(FUNCS["search_key"].body) <= 2
'''

_TEXTNORM_REF = '''"""Text normalisation helpers."""
import re
import unicodedata

_SEPARATOR_RE = re.compile(r"[^a-z0-9]+")


def _normalize(text, separator=" "):
    if text is None:
        raise TypeError("text must be a string")
    decomposed = unicodedata.normalize("NFKD", str(text))
    value = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    value = value.replace("&", " and ")
    parts = [p for p in _SEPARATOR_RE.split(value) if p]
    return separator.join(parts)


def normalize_title(text):
    return _normalize(text).title()


def slugify(text):
    return _normalize(text, separator="-")


def search_key(text):
    return _normalize(text)
'''

_TEXTNORM_WRONG = '''"""Text normalisation helpers (partial refactor)."""
import re
import unicodedata

_SEPARATOR_RE = re.compile(r"[^a-z0-9]+")


def _normalize(text, sep=" "):
    if text is None:
        raise TypeError("text must be a string")
    decomposed = unicodedata.normalize("NFKD", str(text))
    value = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    value = _SEPARATOR_RE.sub(sep, value)
    value = value.replace("&", " and ")
    return value.strip(sep)


def normalize_title(text):
    return _normalize(text).title()


def slugify(text):
    decomposed = unicodedata.normalize("NFKD", str(text))
    value = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    value = value.replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return re.sub(r"-+", "-", value).strip("-")


def search_key(text):
    decomposed = unicodedata.normalize("NFKD", str(text))
    value = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    value = value.replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value).strip()
    return re.sub(r"\\s+", " ", value).strip()
'''

def _sw_refactor():
    files = {
        "textnorm.py": _TEXTNORM_BUGGY,
        "tests/test_visible.py": _TEXTNORM_VISIBLE,
        "README.md": (
            "# textnorm\n\n`normalize_title`, `slugify` and `search_key` currently duplicate the "
            "same steps. Accents are stripped, `&` becomes `and`, runs of non-alphanumeric "
            "characters act as one separator, and None raises TypeError.\n"
        ),
    }
    turns = [
        "Refactor `textnorm.py` so the three public functions share one implementation, "
        "without changing their behaviour for any input. Required structure: define a "
        "module-level compiled pattern `_SEPARATOR_RE = re.compile(r\"[^a-z0-9]+\")` and a "
        "helper `_normalize(text, separator=\" \")` that does all of the work: reject None "
        "with TypeError, strip accents, expand `&` to `and`, lower-case, split on "
        "`_SEPARATOR_RE` and join the non-empty parts with `separator`. `normalize_title` "
        "must return `_normalize(text)` title-cased, `slugify` must return "
        "`_normalize(text, separator=\"-\")`, and `search_key` must return `_normalize(text)`. "
        "Outside `_normalize` there must be no `re.sub` calls, no `unicodedata.normalize` "
        "calls, no `.lower()` calls, no `&` replacement and no second copy of the pattern. "
        "Behaviour examples: normalize_title('  Café & Bar! ') == 'Cafe And Bar'; "
        "slugify('One--Two  Three!!') == 'one-two-three'; search_key('  CAFÉ---Bar ') == "
        "'cafe bar'; punctuation-only input gives '' and None raises TypeError for all three. "
        "Keep the visible tests passing."
    ]
    return Task(
        id="sw-textnorm-refactor", kind="software", files=files, notes=[],
        turns=turns,
        check=_software_check(["tests/test_visible.py"], _TEXTNORM_EVAL, _count_tests(_TEXTNORM_VISIBLE),
                              {"tests/test_visible.py": _TEXTNORM_VISIBLE}),
        reference={"files": {"textnorm.py": _TEXTNORM_REF}, "answers": ["Refactored onto one shared helper."]},
        wrong={"files": {"textnorm.py": _TEXTNORM_WRONG}, "answers": ["Extracted a helper for the title function only."]},
    )


_STOCK_BUGGY = '''"""Thread-shared stock levels."""
import threading
import time


class Inventory:
    """Stock counts shared between worker threads."""

    def __init__(self, stock):
        self._stock = {}
        for item, count in dict(stock).items():
            if count < 0:
                raise ValueError("stock must not be negative")
            self._stock[item] = int(count)

    def available(self, item):
        return self._stock[item]

    def _commit_point(self):
        # Preparing a commit record can hand the CPU to another worker.
        time.sleep(0)

    def reserve(self, item, quantity):
        """Take `quantity` units; return False when there are not enough."""
        if item not in self._stock:
            raise KeyError(item)
        if self._stock[item] < quantity:
            return False
        self._commit_point()
        self._stock[item] -= quantity
        return True

    def restock(self, item, quantity):
        if item not in self._stock:
            raise KeyError(item)
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        current = self._stock[item]
        self._commit_point()
        self._stock[item] = current + quantity
'''

_STOCK_VISIBLE = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stockroom import Inventory


def test_reserve_reduces_stock():
    inv = Inventory({"apples": 5})
    assert inv.reserve("apples", 2) is True
    assert inv.available("apples") == 3


def test_reserve_insufficient_returns_false():
    inv = Inventory({"apples": 1})
    assert inv.reserve("apples", 4) is False
    assert inv.available("apples") == 1


def test_restock_adds():
    inv = Inventory({"apples": 1})
    inv.restock("apples", 4)
    assert inv.available("apples") == 5
'''

_STOCK_EVAL = '''import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from stockroom import Inventory


def _race_reserve(inv, item, qty, nthreads, rounds):
    successes = []
    for _ in range(rounds):
        barrier = threading.Barrier(nthreads)
        results = []
        lock = threading.Lock()
        def worker():
            barrier.wait()
            ok = inv.reserve(item, qty)
            with lock:
                results.append(ok)
        threads = [threading.Thread(target=worker) for _ in range(nthreads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        successes.append(sum(1 for r in results if r))
        # refill for the next round to the same starting level is handled by caller resetting stock via restock when needed
    return successes


def test_concurrent_reserves_never_oversell():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for _ in range(8):
            inv = Inventory({"widget": 10})
            succ = _race_reserve(inv, "widget", 1, 30, 1)[0]
            assert succ == 10
            assert inv.available("widget") == 0
    finally:
        sys.setswitchinterval(old)


def test_concurrent_bundle_reserves_exact():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for _ in range(6):
            inv = Inventory({"widget": 20})
            succ = _race_reserve(inv, "widget", 4, 20, 1)[0]
            assert succ == 5
            assert inv.available("widget") == 0
    finally:
        sys.setswitchinterval(old)


def test_concurrent_independent_items():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        inv = Inventory({"a": 5, "b": 7})
        barrier = threading.Barrier(24)
        def make(item):
            def w():
                barrier.wait()
                inv.reserve(item, 1)
            return w
        threads = [threading.Thread(target=make("a")) for _ in range(12)] + [threading.Thread(target=make("b")) for _ in range(12)]
        for t in threads: t.start()
        for t in threads: t.join()
        assert inv.available("a") == 0 and inv.available("b") == 0
    finally:
        sys.setswitchinterval(old)


def test_concurrent_restocks_not_lost():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for _ in range(6):
            inv = Inventory({"widget": 0})
            barrier = threading.Barrier(20)
            def w():
                barrier.wait()
                inv.restock("widget", 3)
            threads = [threading.Thread(target=w) for _ in range(20)]
            for t in threads: t.start()
            for t in threads: t.join()
            assert inv.available("widget") == 60
    finally:
        sys.setswitchinterval(old)


def test_concurrent_reserve_after_restock_rounds():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        inv = Inventory({"widget": 10})
        for _ in range(5):
            succ = _race_reserve(inv, "widget", 1, 25, 1)[0]
            assert succ == 10
            assert inv.available("widget") == 0
            inv.restock("widget", 10)
    finally:
        sys.setswitchinterval(old)


def test_zero_quantity_rejected_unchanged():
    inv = Inventory({"a": 3})
    with pytest.raises(ValueError):
        inv.reserve("a", 0)
    assert inv.available("a") == 3


def test_negative_quantity_rejected_unchanged():
    inv = Inventory({"a": 3})
    with pytest.raises(ValueError):
        inv.reserve("a", -2)
    assert inv.available("a") == 3


def test_unknown_item_raises():
    inv = Inventory({"a": 3})
    with pytest.raises(KeyError):
        inv.reserve("missing", 1)


def test_insufficient_unchanged():
    inv = Inventory({"a": 2})
    assert inv.reserve("a", 5) is False
    assert inv.available("a") == 2
'''

_STOCK_REF = _STOCK_BUGGY.replace(
    '    def __init__(self, stock):\n        self._stock = {}',
    '    def __init__(self, stock):\n        self._lock = threading.RLock()\n        self._stock = {}',
).replace(
    '''    def available(self, item):
        return self._stock[item]''',
    '''    def available(self, item):
        with self._lock:
            return self._stock[item]''',
).replace(
    '''        if item not in self._stock:
            raise KeyError(item)
        if self._stock[item] < quantity:
            return False
        self._commit_point()
        self._stock[item] -= quantity
        return True''',
    '''        if quantity <= 0:
            raise ValueError("quantity must be positive")
        with self._lock:
            if item not in self._stock:
                raise KeyError(item)
            if self._stock[item] < quantity:
                return False
            self._commit_point()
            self._stock[item] -= quantity
            return True''',
).replace(
    '''        if item not in self._stock:
            raise KeyError(item)
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        current = self._stock[item]
        self._commit_point()
        self._stock[item] = current + quantity''',
    '''        if quantity <= 0:
            raise ValueError("quantity must be positive")
        with self._lock:
            if item not in self._stock:
                raise KeyError(item)
            current = self._stock[item]
            self._commit_point()
            self._stock[item] = current + quantity''',
)

_STOCK_WRONG = _STOCK_BUGGY.replace(
    '    def __init__(self, stock):\n        self._stock = {}',
    '    def __init__(self, stock):\n        self._lock = threading.Lock()\n        self._stock = {}',
).replace(
    '''        if item not in self._stock:
            raise KeyError(item)
        if self._stock[item] < quantity:
            return False
        self._commit_point()
        self._stock[item] -= quantity
        return True''',
    '''        if quantity <= 0:
            raise ValueError("quantity must be positive")
        if item not in self._stock:
            raise KeyError(item)
        if self._stock[item] < quantity:
            return False
        self._commit_point()
        with self._lock:
            self._stock[item] -= quantity
        return True''',
).replace(
    '''    def _commit_point(self):
        # Preparing a commit record can hand the CPU to another worker.
        time.sleep(0)''',
    '''    def _commit_point(self):
        # Preparing a commit record (outside the lock) takes real time,
        # handing the CPU to every other worker meanwhile: all of them
        # pass the stock check above before any decrement lands.
        time.sleep(0.1)''',
)

def _sw_stock():
    files = {
        "stockroom.py": _STOCK_BUGGY,
        "tests/test_visible.py": _STOCK_VISIBLE,
        "README.md": (
            "# stockroom\n\n`Inventory.reserve(item, quantity)` takes stock for a request and "
            "returns False when there is not enough. Worker threads share one Inventory. "
            "Reports say stock can go negative when many workers reserve at once, and a "
            "negative quantity makes stock grow.\n"
        ),
    }
    turns = [
        "Fix `stockroom.py`. Reservations and restocks from many threads at once must be "
        "atomic: stock must never go negative, exactly the available number of unit "
        "reservations succeed, and no restock is lost. `reserve` must reject a quantity "
        "of zero or less with ValueError and leave stock unchanged, raise KeyError for an "
        "unknown item, and still return False (changing nothing) when there is not enough "
        "stock. Keep the existing visible tests passing."
    ]
    assert _STOCK_REF != _STOCK_BUGGY and _STOCK_WRONG != _STOCK_BUGGY
    return Task(
        id="sw-stockroom-race", kind="software", files=files, notes=[],
        turns=turns,
        check=_software_check(["tests/test_visible.py"], _STOCK_EVAL, _count_tests(_STOCK_VISIBLE),
                              {"tests/test_visible.py": _STOCK_VISIBLE}),
        reference={"files": {"stockroom.py": _STOCK_REF}, "answers": ["Guarded every stock operation with one lock and validated quantity."]},
        wrong={"files": {"stockroom.py": _STOCK_WRONG}, "answers": ["Validated quantity and locked only the decrement."]},
    )


_LABELS_BUGGY = '''"""Shelf labels."""


def make_label(sku, price_cents, width=20):
    """Return a padded shelf label such as ``AB12 USD 1.99``."""
    if not isinstance(sku, str) or not sku.strip():
        raise ValueError("sku must be a non-empty string")
    if not isinstance(price_cents, int) or isinstance(price_cents, bool) or price_cents < 0:
        raise ValueError("price_cents must be a non-negative int")
    if not isinstance(width, int) or isinstance(width, bool) or width < 0:
        raise ValueError("width must be a non-negative int")
    text = f"{sku.strip().upper()} USD {price_cents / 100:.2f}"
    return text.ljust(width)
'''

_LABELS_VISIBLE = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from labels import make_label


def test_default_label():
    assert make_label("ab12", 199) == "AB12 USD 1.99       "


def test_positional_width():
    assert make_label("ab", 5, 12) == "AB USD 0.05 "


def test_cents_formatting():
    assert make_label("x", 1000) == "X USD 10.00         "
'''

_LABELS_EVAL = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from labels import make_label


def test_old_default_unchanged():
    assert make_label("ab12", 199) == "AB12 USD 1.99       "


def test_old_positional_width_unchanged():
    assert make_label("ab", 5, 12) == "AB USD 0.05 "


def test_old_positional_width_and_no_padding_when_long():
    assert make_label("longsku", 123456, 4) == "LONGSKU USD 1234.56"


def test_currency_keyword():
    assert make_label("ab", 199, currency="EUR") == "AB EUR 1.99         "


def test_suffix_keyword():
    assert make_label("ab", 199, suffix="SALE") == "AB USD 1.99 SALE    "


def test_currency_and_suffix_together():
    assert make_label("ab", 199, width=12, currency="EUR", suffix="NEW") == "AB EUR 1.99 NEW"


def test_lowercase_currency_rejected():
    with pytest.raises(ValueError):
        make_label("ab", 199, currency="eur")


def test_short_currency_rejected():
    with pytest.raises(ValueError):
        make_label("ab", 199, currency="EU")


def test_suffix_is_stripped():
    assert make_label("ab", 100, suffix="  SALE ") == "AB USD 1.00 SALE    "
'''

_LABELS_REF = _LABELS_BUGGY.replace(
    'def make_label(sku, price_cents, width=20):',
    'def make_label(sku, price_cents, width=20, *, currency="USD", suffix=""):',
).replace(
    '''    text = f"{sku.strip().upper()} USD {price_cents / 100:.2f}"
    return text.ljust(width)''',
    '''    if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha() or not currency.isupper():
        raise ValueError("currency must be a 3-letter uppercase code")
    if not isinstance(suffix, str):
        raise TypeError("suffix must be a string")
    text = f"{sku.strip().upper()} {currency} {price_cents / 100:.2f}"
    suffix = suffix.strip()
    if suffix:
        text = f"{text} {suffix}"
    return text.ljust(width)''',
)

_LABELS_WRONG = _LABELS_BUGGY.replace(
    'def make_label(sku, price_cents, width=20):',
    'def make_label(sku, price_cents, currency="USD", width=20, suffix=""):',
).replace(
    '''    text = f"{sku.strip().upper()} USD {price_cents / 100:.2f}"
    return text.ljust(width)''',
    '''    text = f"{sku.strip().upper()} ${price_cents / 100:.2f}"
    if suffix:
        text = f"{text} {suffix}"
    return text.ljust(width)''',
)

def _sw_labels():
    files = {
        "labels.py": _LABELS_BUGGY,
        "tests/test_visible.py": _LABELS_VISIBLE,
        "README.md": (
            "# labels\n\n`make_label(sku, price_cents, width=20)` returns e.g. `AB12 USD 1.99` "
            "padded to `width`. Existing callers pass width positionally and rely on the "
            "default USD output.\n"
        ),
    }
    turns = [
        "Extend `make_label` in `labels.py` backwards-compatibly. Existing calls must be "
        "unchanged: `make_label(sku, price_cents)`, `make_label(sku, price_cents, width)` "
        "with width passed positionally, and the default USD output and padding all keep "
        "working. Add two new keyword options: `currency` (default \"USD\") replaces the "
        "currency code in the label, and `suffix` (default \"\") is appended to the label "
        "after the price, separated by one space, before padding to width. A suffix is "
        "stripped of surrounding whitespace, and an empty suffix adds nothing. `currency` "
        "must be exactly three uppercase letters, otherwise raise ValueError. Examples: "
        "make_label('ab', 199, currency='EUR') gives 'AB EUR 1.99' padded to 20; "
        "make_label('ab', 199, suffix='SALE') gives 'AB USD 1.99 SALE' padded to 20. Keep "
        "the visible tests passing."
    ]
    assert _LABELS_REF != _LABELS_BUGGY and _LABELS_WRONG != _LABELS_BUGGY
    return Task(
        id="sw-labels-backcompat", kind="software", files=files, notes=[],
        turns=turns,
        check=_software_check(["tests/test_visible.py"], _LABELS_EVAL, _count_tests(_LABELS_VISIBLE),
                              {"tests/test_visible.py": _LABELS_VISIBLE}),
        reference={"files": {"labels.py": _LABELS_REF}, "answers": ["Added keyword-only currency and suffix after width."]},
        wrong={"files": {"labels.py": _LABELS_WRONG}, "answers": ["Added currency before width and used a symbol."]},
    )


TASKS = [
    _lookup_port(),
    _lookup_owner(),
    _seq_parcel(),
    _seq_pricing(),
    _parallel_timeouts(),
    _parallel_batch_limits(),
    _memory_task(),
    _sw_pricing(),
    _sw_export(),
    _sw_refactor(),
    _sw_stock(),
    _sw_labels(),
]
