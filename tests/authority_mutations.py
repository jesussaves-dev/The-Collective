"""Mutation spot-check for the authorization tests: each entry removes one
check, runs the test that should catch it, and restores the file. Run as
root from a clean tree: python3 tests/authority_mutations.py [name filter...].
A selector that matches no test counts as SURVIVED (pytest exits 5)."""
import os, subprocess, sys, pathlib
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
 ("brain: deploy ignores daemon stop", "brain/brain.py", "    held = authority_held(cwd)\n    if held:\n        return 2, {\"ok\": False, \"refused\": True, \"needsCode\": True,", "    held = None\n    if held:\n        return 2, {\"ok\": False, \"refused\": True, \"needsCode\": True,", "pyr", "deploy_is_refused_while"),
 ("brain: dispatch ignores daemon stop", "brain/brain.py", "            held = unconfirmed or auth.get(\"held\") or authority_held(sw.get(\"cwd\"), sid, auth.get(\"status\"))\n            if held:\n                return 3", "            held = unconfirmed or auth.get(\"held\")\n            if held:\n                return 3", "py", "operator_stop_is_recorded"),
 ("brain: run loop ignores daemon stop", "brain/brain.py", "                held = unconfirmed or auth.get(\"held\") or authority_held(sw.get(\"cwd\"), sid, auth.get(\"status\"))\n                if held:\n                    # Nothing starts", "                held = unconfirmed or auth.get(\"held\")\n                if held:\n                    # Nothing starts", "pyr", "run_loop_itself"),
 ("brain: drone calls ignore daemon stop", "brain/brain.py", "            held = _authority_stop_check(store, sw) or authority_held(sw.get(\"cwd\"), sid)\n            if held:\n                return no(\"stopped\"", "            held = _authority_stop_check(store, sw)\n            if held:\n                return no(\"stopped\"", "py", "run_loop"),
 ("brain: hold ignores daemon", "brain/brain.py", "    held = authority_held(cwd)\n    if held:\n        return held, None\n", "", "py", "operator_stop_is_recorded"),
 ("brain: limits not capped", "brain/brain.py", "    if authority_enforced():\n        _authority_clamp_settings(out, broken)\n", "", "py", "limit_raise"),
 ("brain: forged allowance counted", "brain/brain.py", "        out = kept\n", "", "py", "limit_raise"),
 ("brain: claude not gated", "brain/brain.py", "    if not claude.get(\"on\"):\n        out.update(claudeMode=False, claudeSession=None)\n", "    if False:\n        pass\n", "py", "claude_mode"),
 ("brain: repo grant from store", "brain/brain.py", "    return st is None or _authority_repo_in(st, sw, repo)\n", "    return True\n", "py", "forged_repository"),
 ("brain CLI: tty test back for approve", "brain/brain.py", "    if authority_enforced() and a.sw_cmd in (\"deploy\", \"resume\", \"approve\"):\n", "    if False:\n", "py", "pty_trick"),
 ("web: approve without daemon", "harness/web.py", "        if fields:\n            auth = self._authorize(fields, body or {})\n", "", "py", "web_api"),
 ("ts: consume not asked of daemon", "omp-extension/borg/drones.ts", "      if (authorityEnforced() && !authorityConsume(sw, t.id, reasons, q.command)) continue;\n", "", "node", "approve needs the code"),
 ("ts: approve without daemon", "omp-extension/borg/drones.ts", "        if (authorityEnforced()) {\n          // The daemon decides, with the operator's one-time code; the flag below is a mirror.", "        if (false) {\n          // The daemon decides, with the operator's one-time code; the flag below is a mirror.", "node", "approve needs the code"),
 ("ts: spawn ignores daemon stop", "omp-extension/borg/drones.ts", "      const authHeld = authorityHeld(curSw.cwd, curSw.id);\n      if (authHeld) {", "      const authHeld = null;\n      if (authHeld) {", "node", "stop is recorded"),
 ("ts: recover without daemon", "omp-extension/borg/drones.ts", "        if (authorityEnforced() && (sw.stopRequested || sw.halted || authorityHeld(sw.cwd, sw.id))) {", "        if (false) {", "node", "stop is recorded"),
 ("ts: stop not recorded", "omp-extension/borg/drones.ts", "        const recorded = authorityEnforced()\n", "        const recorded = false\n", "node", "stop is recorded"),
 # ---- review S1/S2 (tests/test_authority_review.py: kind "pyr"; OMP: "node")
 ("daemon: control characters accepted", "authority/authority.py", "        if h and c not in allow:\n", "        if False:\n", "pyr", "ansi"),
 ("daemon: mismatching digest accepted", "authority/authority.py", "                if r[\"digest\"] and r[\"digest\"] != mine:\n", "                if False:\n", "pyr", "binds_and_shows or poc1_store_edit"),
 ("daemon: digest not computed from the command", "authority/authority.py", "                r[\"digest\"] = mine\n", "                pass\n", "pyr", "binds_and_shows"),
 ("daemon: approve consume ignores workspace", "authority/authority.py", "                if g.get(\"workspace\") != ws:\n                    continue\n", "", "pyr", "another_workspace"),
 ("daemon: deploy-over-stop consume ignores workspace", "authority/authority.py", "            elif g[\"workspace\"] != ws:\n                continue\n", "", "pyr", "consume_is_bound_for"),
 ("daemon: resume consume ignores mission", "authority/authority.py", "                if g[\"mission\"] != mission:\n                    continue\n", "                pass\n", "pyr", "consume_is_bound_for"),
 ("daemon: humanUids not enforced", "authority/authority.py", "        if cfg[\"humanUids\"] and peer[\"uid\"] not in cfg[\"humanUids\"] and peer[\"uid\"] != os.geteuid():\n", "        if False:\n", "pyr", "only_configured_humans"),
 ("daemon: later stop lifted", "authority/authority.py", "            out[\"cleared\"] = self._clear(r.get(\"clears\") or [])\n", "            out[\"cleared\"] = self._clear([s for s, x in self.s[\"stops\"].items() if nested(x.get(\"workspace\"), r.get(\"workspace\"), self.homes) or x.get(\"mission\") == r.get(\"mission\")])\n", "pyr", "later_stop"),
 ("daemon: resume lifts workspace stops", "authority/authority.py", "                elif touches:\n                    stays.append(sid)\n", "                elif touches:\n                    clears.append(sid)\n", "pyr", "resume_does_not"),
 ("daemon: nesting ignores / and homes", "authority/authority.py", "    if _broad(a, homes) or _broad(b, homes):\n        return False\n", "", "pyr", "nesting"),
 ("daemon: TTLs not capped", "authority/authority.py", "    return float(min(max(v, lo), hi))", "    return float(v)", "pyr", "ttls"),
 ("daemon: no rollback after a failed write", "authority/authority.py", "        self.s = json.loads(before)\n        self._rows = []\n        raise Refused(", "        self._rows = []\n        raise Refused(", "pyr", "state_write_failure"),
 ("daemon: torn audit write left", "authority/authority.py", "                except OSError:\n                    self._truncate(fd, size0)\n                    raise\n", "                except OSError:\n                    raise\n", "pyr", "torn"),
 ("daemon: every refusal logged", "authority/authority.py", "        if last and t - last[0] < REFUSAL_ROW_EVERY:\n", "        if False:\n", "pyr", "refused_consumes"),
 ("daemon: decides with a broken chain", "authority/authority.py", "        broken = self.s.get(\"auditBroken\") or self.damaged\n", "        broken = None\n", "pyr", "broken_chain"),
 ("daemon: no disk reserve", "authority/authority.py", "        if err.errno in (errno.ENOSPC, errno.EDQUOT) and op in ESSENTIAL and person and self._release_reserve():\n", "        if False:\n", "pyr", "disk_full"),
 ("daemon: a success resets all failures", "authority/authority.py", "        self.s[\"failures\"], self.s[\"lockouts\"] = 0, 0      # failuresTotal", "        self.s[\"failures\"], self.s[\"lockouts\"], self.s[\"failuresTotal\"] = 0, 0, 0      # failuresTotal", "pyr", "freeze"),
 ("daemon: never frozen", "authority/authority.py", "        if self.s.get(\"frozenAt\"):\n", "        if False:\n", "pyr", "freeze"),
 ("daemon: no reserved slots", "authority/authority.py", "            if uid in self.humans:\n                if self.total >= MAX_CONNECTIONS:", "            if False:\n                if self.total >= MAX_CONNECTIONS:", "pyr", "slots"),
 ("daemon: no per-uid connection cap", "authority/authority.py", "                if self.per_uid.get(uid, 0) >= PER_UID_CONNECTIONS or self.general", "                if self.general", "pyr", "slots"),
 ("daemon: pending unlimited per uid", "authority/authority.py", "PER_UID_PENDING = 20 ", "PER_UID_PENDING = 10 ** 6 ", "pyr", "pending_requests_are_capped"),
 ("authority.py: PATH python, not isolated", "authority/authority.py", "#!/usr/bin/python3 -I\n", "#!/usr/bin/env python3\n", "pyr", "runs_isolated"),
 ("brain: ask prints raw text", "brain/brain.py", "    print(f\"Authorization request {terminal_safe(str(req.get('id')))[0]}: \"\n          f\"{terminal_safe(str(req.get('description')))[0]}\", file=sys.stderr)", "    print(f\"Authorization request {req.get('id')}: {req.get('description')}\", file=sys.stderr)", "pyr", "stop_with_control"),
 ("brain: command words not sent", "brain/brain.py", "            **({\"command\": shown} if whole else {}),\n", "", "pyr", "poc1_store_edit"),
 ("brain: stop not retried", "brain/brain.py", "    deadline = time.monotonic() + (AUTHORITY_STOP_PATIENCE if patience is None else patience)\n", "    deadline = time.monotonic()\n", "pyr", "retried"),
 ("brain: unconfirmed stop not sent again", "brain/brain.py", "    had = isinstance(sw.get(\"authorityStopPending\"), dict)\n    why = authority_unconfirmed_stop(sw)\n", "    had = False\n    why = None\n", "pyr", "daemon_is_down"),
 ("brain: switches taken from the file", "brain/brain.py", "        if (feats.get(switch) or {}).get(\"on\"):\n            continue\n", "        continue\n", "pyr", "security_switches"),
 ("brain: providers not narrowed", "brain/brain.py", "    out[\"subscriptionProviders\"] = [x for x in out.get(\"subscriptionProviders\") or [] if x in allowed]\n", "", "pyr", "security_switches"),
 ("brain: queen chat clamped when the daemon is down", "brain/brain.py", "        broken[\"global\"] = f\"authorization cannot be verified ({e})\"\n", "        broken[\"global\"] = broken[\"queen\"] = f\"authorization cannot be verified ({e})\"\n        out.update(queenMaxTokensPerDay=1, queenMaxCostUsdPerDay=0.0)\n", "pyr", "daemon_down_queen"),
 ("brain: snapshot owner not checked", "brain/brain.py", "            if not stat.S_ISREG(st.st_mode) or st.st_uid != want or st.st_mode & 0o022:\n", "            if not stat.S_ISREG(st.st_mode):\n", "pyr", "daemon_down_queen"),
 ("brain: dispatch ignores daemon repo grants", "brain/brain.py", "            if ungranted(sw, auth.get(\"status\")):\n                return 3", "            if ungranted(sw):\n                return 3", "pyr", "dispatch_needs_the_daemons_repository"),
 ("brain: resume does not spend a resume grant", "brain/brain.py", "                ok, why = authority_consume(\"resume\", mission=sid)\n", "                ok, why = True, None\n", "pyr", "resume_spends"),
 ("brain: run loop ignores daemon approvals", "brain/brain.py", "                if any(t.get(\"requiresApproval\") and not authority_task_approved(sw, t, auth.get(\"status\"))", "                if any(t.get(\"requiresApproval\") and not t.get(\"approved\")", "pyr", "run_loop_needs"),
 ("brain: extend without daemon", "brain/brain.py", "    if authority_enforced():\n        return _extend_authorized(a, store)\n", "", "pyr", "extend_needs"),
 ("drone: mount ignores daemon repo grant", "harness/drone.py", "        if repo.get(\"granted\") is not True or (granted is not None and not granted(record, repo)):\n", "        if repo.get(\"granted\") is not True:\n", "pyr", "drone_mounts"),
 ("web: description not escaped", "harness/web.py", "                req[\"description\"] = brain.terminal_safe(req[\"description\"])[0]\n", "                pass\n", "pyr", "trusted_client_and_web"),
 ("web: feature switch without code", "harness/web.py", "                self._authorize({\"kind\": \"internet-on\"}, body)\n", "                pass\n", "pyr", "web_feature_switch"),
 ("web: limit raise without code", "harness/web.py", "            if raise_:\n                self._authorize(", "            if False:\n                self._authorize(", "pyr", "web_feature_switch"),
 ("cli: claude/internet on without code", "harness/cli.py", "    rc, out = brain.authority_human_act(fields, ask=brain._authority_ask)\n", "    rc, out = 0, {}\n", "pyr", "harness_cli_switches"),
 ("sandbox: socket directory not hidden", "harness/sandbox.py", "    out += [install / \"index\", install / \"vault\", *authority_hidden_paths()]\n", "    out += [install / \"index\", install / \"vault\"]\n", "pyr", "cannot_reach_the_daemon"),
 ("sandbox: BORG_SANDBOX=off honoured when enforced", "harness/sandbox.py", "    if setting == \"off\" and os.path.lexists(AUTHORITY_CONFIG) and not _authority_allows_sandbox_off():\n", "    if False:\n", "pyr", "security_switches"),
 ("bin/brain: not isolated", "bin/brain", "exec python3 -I -c", "exec python3 -c", "pyr", "entry_points"),
 ("bin/unimatrix: not isolated", "bin/unimatrix", "#!/usr/bin/env -S python3 -I\n", "#!/usr/bin/env python3\n", "pyr", "entry_points"),
 ("ts: spawn peek ignores daemon approval", "omp-extension/borg/drones.ts", "        if (authorityEnforced() && !authorityTaskApproved(sw, t.id)) continue;\n", "", "node", "a spawn peeks"),
 ("ts: drone tool calls ignore daemon stop", "omp-extension/borg/drones.ts", "      const authHeld = authorityHeld(sw.cwd, sw.id);\n      if (authHeld) return authHeld;\n", "", "node", "drone tool call is refused"),
 ("ts: limits not capped", "omp-extension/borg/drones.ts", "    const c = authorityCeiling(key);\n    if (c === undefined) return value;\n", "    return value;\n", "node", "run limits"),
 ("ts: forged allowance counted", "omp-extension/borg/drones.ts", "      if (authorityEnforced()) {\n        // Only allowances a person approved at the daemon, as it recorded them.", "      if (false) {\n        // Only allowances a person approved at the daemon, as it recorded them.", "node", "forged budget"),
 ("ts: unmetered drones from the file alone", "omp-extension/borg/drones.ts", "      out.allowUnmeteredDrones = raw.allowUnmeteredDrones === true &&\n", "      out.allowUnmeteredDrones = raw.allowUnmeteredDrones === true || false &&\n", "node", "forged budget"),
 ("ts: exit status ignored", "omp-extension/borg/drones.ts", "    if (out && r.status === 0) return out;\n", "    if (out) return out;\n", "node", "exit status"),
 ("ts: command words not sent", "omp-extension/borg/drones.ts", "            ...(whole ? [`--command=${words}`] : [\"--summary\", terminalSafe(`task: ${target.title}`).text.slice(0, 500)])];", "            \"--summary\", words.slice(0, 500)];", "node", "S2-4"),
 # ---- review S3/S4 (tests/test_authority_review2.py: kind "pyr2"; OMP: "node")
 ("daemon: consume ignores the exact words", "authority/authority.py", "                if g.get(\"command\") is not None and command != g[\"command\"]:\n                    continue\n", "", "pyr2", "s4_2_grant_binds"),
 ("brain: consume does not send the words", "brain/brain.py", "                                             command=command)", "                                             command=None)", "pyr2", "s4_2_grant_binds"),
 ("brain: code decides a request not shown", "brain/brain.py", "        if code and shown is not None and req.get(\"id\") != shown:\n", "        if False:\n", "pyr2", "s4_1_web_code"),
 ("web: code without the shown id decides", "harness/web.py", "        if code and not (isinstance(shown, str) and shown):\n            code = None", "        if False:\n            code = None", "pyr2", "s4_1_web_code"),
 ("web: resume/deploy shown id not sent on", "harness/web.py", "        rc, out = brain.authority_human_act(fields, code=str(code) if code else None, shown=shown if code else None)", "        rc, out = brain.authority_human_act(fields, code=str(code) if code else None)", "pyr2", "s4_1_web_resume"),
 ("daemon: status lists every stop", "authority/authority.py", "\"stops\": [self._public_stop(s) for s in stops[:LIST_MAX]]", "\"stops\": [self._public_stop(s) for s in stops]", "pyr2", "s3_2_agent_stops"),
 ("daemon: no per-uid stop cap", "authority/authority.py", "            if mine >= PER_UID_STOPS:\n", "            if False:\n", "pyr2", "s3_2_agent_stops"),
 ("daemon: long stop workspace accepted", "authority/authority.py", "    if len(v) > MAX_WORKSPACE:\n        raise Refused(f\"workspace is longer", "    if False:\n        raise Refused(f\"workspace is longer", "pyr2", "s3_2_agent_stops"),
 ("daemon: clear-stops not for root only", "authority/authority.py", "        self._root_only(peer, \"clear-stops\")\n", "", "pyr2", "s3_2_agent_stops"),
 ("daemon: no-op limits-lower logged", "authority/authority.py", "        if not changed:\n            return {\"ok\": True, \"ceiling\": dict(cur), \"unchanged\": True}   # a no-op: nothing to log\n", "", "pyr2", "s3_3_no_ops"),
 ("daemon: safe ops not rate-limited", "authority/authority.py", "        if len(times) >= SAFE_OPS_PER_HOUR:\n", "        if False:\n", "pyr2", "s3_3_safe_direction"),
 ("daemon: agent may spend the reserve", "authority/authority.py", "        person = peer is None or self._is_person(peer) or op == \"decide\"\n", "        person = True\n", "pyr2", "s3_3_the_disk_reserve"),
 ("daemon: stop not held in memory", "authority/authority.py", "        if key not in self.mem_stops and len(self.mem_stops) < MAX_STOPS:\n", "        if False:\n", "pyr2", "s3_3_the_disk_reserve"),
 ("daemon: verify hashes under the lock", "authority/authority.py", "        ok, why, _entries = scan_chain(self.audit_path, data=data)\n", "        with self.lock: ok, why, _entries = scan_chain(self.audit_path, data=data)\n", "pyr2", "s3_3_verify"),
 ("daemon: agent verify not rate-limited", "authority/authority.py", "            if last and t - last < READ_EVERY:\n", "            if False:\n", "pyr2", "s3_3_verify"),
 ("daemon: log never rotates", "authority/authority.py", "        if size < AUDIT_ROTATE or", "        if True or size < AUDIT_ROTATE or", "pyr2", "s3_3_the_log_rotates"),
 ("daemon: rotated link not checked", "authority/authority.py", "                    or first.get(\"previousSha256\") != last[\"sha256\"]):", "                    and False):", "pyr2", "s3_3_the_log_rotates"),
 ("daemon: crash rows not applied again", "authority/authority.py", "            (applied if self._replay(e[\"row\"]) else skipped).append(e[\"seq\"])\n", "            skipped.append(e[\"seq\"])\n", "pyr2", "s3_4_a_crash"),
 ("daemon: state not caught up with the log", "authority/authority.py", "        self.s[\"auditSeq\"], self.s[\"auditHead\"] = trailing[-1][\"seq\"], trailing[-1][\"hash\"]\n", "", "pyr2", "s3_4"),
 ("daemon: refusal counts dropped", "authority/authority.py", "                self._audit(\"refusals-not-logged\", {\"kind\": key[1], \"count\": v[1]}, v[2])\n", "                pass\n", "pyr2", "s3_9"),
 ("daemon: command escaped only when hidden", "authority/authority.py", "    out = shown(text, True)\n    if out.isascii():", "    out = shown(text)\n    if out.isascii():", "pyr2", "s3_5_6_7"),
 ("daemon: non-ASCII not flagged", "authority/authority.py", "    if out.isascii():\n        return out\n", "    if True:\n        return out\n", "pyr2", "s3_5_6_7"),
 ("daemon: note not quoted", "authority/authority.py", "    return json.dumps(\" \".join(str(text).split())[:SUMMARY_MAX], ensure_ascii=True)\n", "    return str(text)\n", "pyr2", "s3_5_6_7"),
 ("daemon: spent grants still approve tasks", "authority/authority.py", "            if g[\"kind\"] != kind or g[\"spent\"] or g[\"expires\"] <= t or g[\"mission\"] != mission or g[\"task\"] != task:\n", "            if g[\"kind\"] != kind or g[\"expires\"] <= t or g[\"mission\"] != mission or g[\"task\"] != task:\n", "pyr2", "s3_8"),
 ("brain: plan-time approval from the store", "brain/brain.py", "    if not authority_enforced():\n        return True\n    shown = task.get(\"blockedCommand\")\n", "    if True:\n        return True\n    shown = task.get(\"blockedCommand\")\n", "pyr2", "s3_8"),
 ("brain: unconfirmed stop not queued", "brain/brain.py", "        if time.monotonic() + delay > deadline:\n            authority_queue_stop(mission, workspace, reason)\n", "        if time.monotonic() + delay > deadline:\n", "pyr2", "s4_3"),
 ("daemon: stop queue not read", "authority/authority.py", "        if not q or (not force and t - self._queue_at < 1.0):\n            return\n", "        if True:\n            return\n", "pyr2", "s4_3"),
 ("daemon: queued stop recorded again", "authority/authority.py", "                if e[\"qid\"] in self.s[\"queued\"]:\n                    continue\n", "", "pyr2", "s4_3"),
 ("daemon: queued stop not the file owner's", "authority/authority.py", "            owner = {\"uid\": fst.st_uid, \"pid\": 0, \"gid\": fst.st_gid, \"queue\": name}\n", "            owner = {\"uid\": os.geteuid(), \"pid\": 0, \"gid\": fst.st_gid, \"queue\": name}\n", "pyr2", "s4_3"),
 ("brain: held ignores the store's unconfirmed stop", "brain/brain.py", "            why = authority_unconfirmed_stop(sw) if sw else None\n", "            why = None\n", "pyr2", "s4_5_brain_authority_held"),
 ("daemon: stale snapshot kept", "authority/authority.py", "            try:\n                os.unlink(self.snapshot_path)\n", "            try:\n                pass\n", "pyr2", "s4_8"),
 ("setup: staging follows TMPDIR_STAGE", "scripts/authority/setup.sh", "stage=$(mktemp -d /var/tmp/collective-authority-stage.XXXXXXXX)", "stage=$(mktemp -d \"${TMPDIR_STAGE:-/var/tmp}/collective-authority-stage.XXXXXXXX\")", "pyr2", "s3_1_documented"),
 ("setup: a commit prefix accepted", "scripts/authority/setup.sh", "	if [ \"${#commit}\" -ne 40 ] && [ \"${#commit}\" -ne 64 ]; then\n", "	if false; then\n", "pyr2", "s3_1_setup_never"),
 ("setup: a checkout accepted as --repo", "scripts/authority/setup.sh", "			if [ -L \"$p\" ] || [ \"$(stat -c %u \"$p\")\" != 0 ] || [ -n \"$(find \"$p\" -maxdepth 0 -perm /022)\" ]; then\n", "			if false; then\n", "pyr2", "s3_1_documented"),
 ("ts: code taken from a goal's words", "omp-extension/borg/drones.ts", "      else out.rest.push(tokens[k]);\n", "      else if (/^\\d{6}$/.test(tokens[k]) && out.code === undefined) out.code = tokens[k];\n      else out.rest.push(tokens[k]);\n", "node", "S4-4"),
 ("ts: code decides a request not shown", "omp-extension/borg/drones.ts", "    if (seen !== req.id) return", "    if (false) return", "node", "S4-1"),
 ("ts: unconfirmed stop not kept", "omp-extension/borg/drones.ts", "    else unconfirmedStops.set(id, { workspace });\n", "    else void 0;\n", "node", "unconfirmedStops"),
 ("ts: sandbox off from the environment alone", "omp-extension/borg/drones.ts", "    if (process.env.BORG_SANDBOX === \"off\" && offAllowed()) return \"off\";\n", "    if (process.env.BORG_SANDBOX === \"off\") return \"off\";\n", "node", "real droneSandboxMode"),
 ("ts: consume without the words", "omp-extension/borg/drones.ts", "    if (command !== undefined) args.push(\"--digest\", approvedCommandDigest(command), `--command=${command}`);\n", "    if (command !== undefined) args.push(\"--digest\", approvedCommandDigest(command));\n", "node", "approve needs the code"),
 ("ts: spawn peek ignores the binding", "omp-extension/borg/drones.ts", "    if (typeof t?.blockedCommandDigest === \"string\" && t.blockedCommandDigest) args.push(\"--digest\", t.blockedCommandDigest);\n", "", "node", "a spawn peeks"),
]


def _no_stale_bytecode(path):
    """Two mutations that remove the same text leave files of the same size;
    written within one second they also share an mtime, and Python would run
    the first one's cached bytecode for the second (the S3 review saw "run
    loop ignores daemon stop" survive once for that reason). Remove the
    cached bytecode and write none while mutating."""
    for pyc in path.parent.glob(f"__pycache__/{path.stem}.*.pyc"):
        pyc.unlink()


os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
only = sys.argv[1:]
res = []
for name, f, old, new, kind, sel in M:
    if only and not any(o in name for o in only):
        continue
    p = R / f
    orig = p.read_text()
    if orig.count(old) != 1:
        res.append((name, f"PATTERN COUNT {orig.count(old)}")); continue
    mode = p.stat().st_mode
    p.write_text(orig.replace(old, new))
    p.chmod(mode)
    _no_stale_bytecode(p)
    try:
        if kind in ("py", "pyr", "pyr2"):
            target = {"py": "tests/test_authority.py", "pyr": "tests/test_authority_review.py",
                      "pyr2": "tests/test_authority_review2.py"}[kind]
            try:
                r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", target, "-k", sel], cwd=R, capture_output=True, text=True, timeout=300)
                last = (r.stdout.strip().splitlines() or ["(no output)"])[-1]
                failed = r.returncode not in (0, 5)   # 5: no test matched the selector
            except subprocess.TimeoutExpired:
                last, failed = "TIMEOUT (hang)", True
        else:
            r = subprocess.run(["node", "--test", "--test-name-pattern", sel, "tests/test_authority_omp.mjs"], cwd=R, capture_output=True, text=True, timeout=600)
            last = [l for l in r.stdout.splitlines() if l.startswith("# fail") or l.startswith("# pass")]
            failed = r.returncode != 0 and "# fail 0" not in last   # at least one matching test failed
        res.append((name, ("CAUGHT" if failed else "SURVIVED") + f"  [{sel}] {last}"))
    finally:
        p.write_text(orig)
        _no_stale_bytecode(p)
for n, s in res:
    print(f"{n:50s} {s}")
print(f"{sum(s.startswith('CAUGHT') for _n, s in res)} caught of {len(res)}")
