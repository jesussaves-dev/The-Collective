"""Mutation spot-check for the authorization tests: each entry removes one
check, runs the test that should catch it, and restores the file. Run as
root from a clean tree: python3 tests/authority_mutations.py [name filter...]."""
import subprocess, sys, pathlib
R = pathlib.Path(__file__).resolve().parents[1]
M = [
 ("daemon: any well-formed code accepted", "authority/authority.py", "        step = match_code(key, code, t)\n", "        step = int(t // STEP)\n", "py", "forged_decide"),
 ("daemon: time steps not burnt", "authority/authority.py", "        self.s[\"usedSteps\"][str(step)] = rid\n", "        pass\n", "py", "code_for_request_a"),
 ("daemon: no lockout", "authority/authority.py", "        if self.s[\"lockedUntil\"] > t:\n", "        if False:\n", "py", "brute_force"),
 ("daemon: agent uids may decide", "authority/authority.py", "        if peer[\"uid\"] in cfg[\"agentUids\"]:\n", "        if False:\n", "py", "level2"),
 ("daemon: digest not compared", "authority/authority.py", "                if g[\"digest\"] and g[\"digest\"] != digest:\n", "                if False:\n", "py", "consume_is_bound"),
 ("daemon: labels not compared", "authority/authority.py", " or not labels or not set(labels) <= set(g[\"labels\"]):", ":", "py", "consume_is_bound"),
 ("daemon: spent grants reusable", "authority/authority.py", "            if g[\"kind\"] != kind or g[\"spent\"] or g[\"expires\"] <= t:\n", "            if g[\"kind\"] != kind or g[\"expires\"] <= t:\n", "py", "consume_is_bound"),
 ("daemon: expired grants spendable", "authority/authority.py", "            if g[\"kind\"] != kind or g[\"spent\"] or g[\"expires\"] <= t:\n", "            if g[\"kind\"] != kind or g[\"spent\"]:\n", "py", "grant_expiry"),
 ("daemon: chain not checked", "authority/authority.py", "        if not isinstance(row, dict) or row.get(\"prev\") != prev or row.get(\"seq\") != seq + 1:\n", "        if not isinstance(row, dict):\n", "py", "audit_tampering"),
 ("client: peer uid not checked", "brain/brain.py", "        if uid != want:\n            raise AuthorityUnavailable", "        if False:\n            raise AuthorityUnavailable", "py", "fake_daemon"),
 ("client: config owner not checked", "brain/brain.py", "    elif st.st_uid != 0:\n        why = f\"{path} is not owned by root\"\n", "", "py", "unsafe_configuration_fails_closed and not-root"),
 ("client: config mode not checked", "brain/brain.py", "    elif st.st_mode & 0o022:\n        why = f\"{path} is writable by group or others\"\n", "", "py", "unsafe_configuration_fails_closed and group"),
 ("client: parent dirs not checked", "brain/brain.py", "    else:\n        why = _authority_safe_dirs(path)\n", "", "py", "unsafe_configuration_fails_closed and parent"),
 ("brain: boundary does not spend at daemon", "brain/brain.py", "            if t is not None and authority_enforced():\n", "            if False:\n", "py", "forged_store_approval"),
 ("brain: dispatch ignores daemon approvals", "brain/brain.py", "            if any(t.get(\"requiresApproval\") and not authority_task_approved(sw, t, auth.get(\"status\"))\n                   for t in wave.get(\"tasks\") or []):\n                return 3", "            if any(t.get(\"requiresApproval\") and not t.get(\"approved\")\n                   for t in wave.get(\"tasks\") or []):\n                return 3", "py", "forged_store_approval"),
 ("brain: resume without daemon", "brain/brain.py", "            if authority_enforced():\n                held = authority_held(sw.get(\"cwd\"), sid)\n", "            if False:\n                held = authority_held(sw.get(\"cwd\"), sid)\n", "py", "daemon_down_fails_closed"),
 ("brain: deploy ignores daemon stop", "brain/brain.py", "    held = authority_held(cwd)\n    if held:\n        return 2, {\"ok\": False, \"refused\": True, \"needsCode\": True,", "    held = None\n    if held:\n        return 2, {\"ok\": False, \"refused\": True, \"needsCode\": True,", "py", "deploy_over_stop"),
 ("brain: dispatch ignores daemon stop", "brain/brain.py", "            held = auth.get(\"held\") or authority_held(sw.get(\"cwd\"), sid, auth.get(\"status\"))\n            if held:\n                return 3", "            held = None\n            if held:\n                return 3", "py", "operator_stop_is_recorded"),
 ("brain: run loop ignores daemon stop", "brain/brain.py", "                held = auth.get(\"held\") or authority_held(sw.get(\"cwd\"), sid, auth.get(\"status\"))\n                if held:\n                    # Nothing starts", "                held = None\n                if held:\n                    # Nothing starts", "py", "run_loop"),
 ("brain: drone calls ignore daemon stop", "brain/brain.py", "            held = authority_held(sw.get(\"cwd\"), sid)\n            if held:\n                return no(\"stopped\"", "            held = None\n            if held:\n                return no(\"stopped\"", "py", "run_loop"),
 ("brain: hold ignores daemon", "brain/brain.py", "    held = authority_held(cwd)\n    if held:\n        return held, None\n", "", "py", "operator_stop_is_recorded"),
 ("brain: limits not capped", "brain/brain.py", "    if authority_enforced():\n        _authority_clamp_settings(out, broken)\n", "", "py", "limit_raise"),
 ("brain: forged allowance counted", "brain/brain.py", "        out = kept\n", "", "py", "limit_raise"),
 ("brain: claude not gated", "brain/brain.py", "    if not claude.get(\"on\"):\n        out.update(claudeMode=False, claudeSession=None)\n", "    if False:\n        pass\n", "py", "claude_mode"),
 ("brain: repo grant from store", "brain/brain.py", "    return st is None or _authority_repo_in(st, sw, repo)\n", "    return True\n", "py", "forged_repository"),
 ("brain CLI: tty test back for approve", "brain/brain.py", "    if authority_enforced() and a.sw_cmd in (\"deploy\", \"resume\", \"approve\"):\n", "    if False:\n", "py", "pty_trick"),
 ("web: approve without daemon", "harness/web.py", "        if fields:\n            self._authorize(fields, body or {})\n", "", "py", "web_api"),
 ("ts: consume not asked of daemon", "omp-extension/borg/drones.ts", "      if (authorityEnforced() && !authorityConsume(sw, t.id, reasons, q.command)) continue;\n", "", "node", "approve needs the code"),
 ("ts: approve without daemon", "omp-extension/borg/drones.ts", "        if (authorityEnforced()) {\n          // The daemon decides, with the operator's one-time code; the flag below is a mirror.", "        if (false) {\n          // The daemon decides, with the operator's one-time code; the flag below is a mirror.", "node", "approve needs the code"),
 ("ts: spawn ignores daemon stop", "omp-extension/borg/drones.ts", "      const authHeld = authorityHeld(curSw.cwd, curSw.id);\n      if (authHeld) {", "      const authHeld = null;\n      if (authHeld) {", "node", "stop is recorded"),
 ("ts: recover without daemon", "omp-extension/borg/drones.ts", "        if (authorityEnforced() && (sw.stopRequested || sw.halted || authorityHeld(sw.cwd, sw.id))) {", "        if (false) {", "node", "stop is recorded"),
 ("ts: stop not recorded", "omp-extension/borg/drones.ts", "        const recorded = authorityEnforced()\n", "        const recorded = false\n", "node", "stop is recorded"),
]
only = sys.argv[1:]
res = []
for name, f, old, new, kind, sel in M:
    if only and not any(o in name for o in only):
        continue
    p = R / f
    orig = p.read_text()
    if orig.count(old) != 1:
        res.append((name, f"PATTERN COUNT {orig.count(old)}")); continue
    p.write_text(orig.replace(old, new))
    try:
        if kind == "py":
            try:
                r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "tests/test_authority.py", "-k", sel], cwd=R, capture_output=True, text=True, timeout=120)
                last = (r.stdout.strip().splitlines() or ["(no output)"])[-1]
                failed = r.returncode != 0
            except subprocess.TimeoutExpired:
                last, failed = "TIMEOUT (hang)", True
        else:
            r = subprocess.run(["node", "--test", "--test-name-pattern", sel, "tests/test_authority_omp.mjs"], cwd=R, capture_output=True, text=True, timeout=600)
            last = [l for l in r.stdout.splitlines() if l.startswith("# fail") or l.startswith("# pass")]
            failed = r.returncode != 0
        res.append((name, ("CAUGHT" if failed else "SURVIVED") + f"  [{sel}] {last}"))
    finally:
        p.write_text(orig)
for n, s in res:
    print(f"{n:45s} {s}")
