# Live qualification runbook — authorization broker (owner review)

Status: **owner review only. Nothing in this document is approved to run, and nothing described here has been installed.** Nothing may run without the owner's approval (gates G1–G5, §2; no gate implies the next). Candidate evidence so far is simulated (`tests/test_approval_broker.py` uses a temp key and stdin prompts).

Scope: the A-3 broker (`harness/approval_broker.py`) with broker-owned single-use consumption (`consume` mode), the root-owned enforcement config (`/etc/collective/approval-broker.json`), the execution boundaries in `brain/brain.py` (`queen_consume_approval`) and `omp-extension/borg/drones.ts` (`consumeMatchingApproval`), the loopback web UI (§7 step 11), and the interrupted-mission restart rule (§7 step 13; commit 601fb9c).

## Placeholders and assumptions (filled at approval time, recorded in the §4 manifest)

- `<COMMIT>`: the exact commit qualified. G2 records it in the manifest; install and every §7 step require a clean checkout at `<CHECKOUT>` with `git rev-parse HEAD` == `<COMMIT>`. A different commit is a new G1–G3 cycle.
- `<OPERATOR>`: the single sudoers principal. `<SUDOERS_FILE>`: the sudoers file (or `sudoers.d` fragment) holding the §5 entries.
- `sudo` is named by absolute path (`/usr/bin/sudo`); the owner confirms the real location at G1 and records it (and `visudo`/`sha256sum` locations) in the manifest. PATH lookup is not acceptable.
- This runbook installs only the §4 root-owned files. The brain, harness, web UI and OMP extension code is assumed already deployed from the clean `<CHECKOUT>` at `<COMMIT>`; deploying the checkout itself follows `docs/ascension/INSTALL.md` under separate approval.
- The approver is `<OPERATOR>` with a usable `/etc/shadow` password (the broker verifies it via libcrypt; under sudo it reads `SUDO_USER`). Test mode (`BORG_APPROVAL_TEST_STDIN`, `BORG_APPROVAL_PASSPHRASE_HASH`, `BORG_APPROVAL_FIXED_NONCE`) is refused at root and must never appear in a live environment.
- All §7 data is synthetic: a disposable store copy under an owner-only `<SYNTHETIC_ROOT>`, never the real project store.

## 1. Design invariants the install must preserve

1. The broker is an **on-demand subprocess**, not a daemon. No OpenRC service is added; there is nothing to start, stop, or supervise.
2. Paths (key, ledger, consumed-marker dir) are resolved by the broker from its environment or the root-owned config — never from the caller's payload. Under sudo the environment is stripped, so the root config is the operative source.
3. The caller can only *burn* tickets (`consume`), never mint them. Consumption markers live in a root-owned 0700 directory; the operator-writable swarm store cannot restore, replay, or extend a spent ticket.
4. Enforcement precedence: launcher env pin (`BORG_REQUIRE_APPROVAL_BROKER=1`) > trusted root config > operator settings (enable-only). Removing the root config and the env pin can return to legacy policy, including web approvals. That is a **downgrade**, not a neutral rollback (see §11).

## 2. Approval gates (each is separate)

| Gate | Owner approves | Required before |
|---|---|---|
| G1 | This runbook, the exact file list, and the exact argv/sudoers contract (§5) | Any live-path write |
| G2 | Live install naming `<COMMIT>`, paths and operator, after staging passes | Live install |
| G3 | Synthetic live matrix (§7), after install verification | Live tests |
| G4 | Downgrade/rollback (§11) | Any removal of enforcement |
| G5 | Named provider, allowed model and enforceable limits (§8) | Any paid or external call |

No gate implies the next. A rollback that removes enforcement needs its own explicit approval (G4) because it weakens the security posture.

## 3. Staged validation (in order; each stage must pass first)

- **Stage 0 — offline synthetic rehearsal.** Existing suites against the fake provider, using throwaway temp key/ledger/marker dirs and a disposable synthetic project/store. No live paths, no real project data, no provider calls.
- **Stage 1 — staging replica.** Obtain separate approval for privileged staging. Repeat the rehearsal on a disposable VM with the proposed absolute paths, owners, and modes. Include the negative argv tests (§7 step 12), the web checks (§7 step 11) and the restart rule (§7 step 13) here, where sudoers can be trialled safely. Submit eight simultaneous consume requests for one synthetic approval; require one success, seven refusals and one marker. Rehearse §11 here, including a spend made after backup, before G2.
- **Stage 2 — owner review of the staged diff.** Owner reviews: the backup manifest (§4), the rendered sudoers text against §5, and staged transcripts (redacted, §9). Unresolved mismatch = no-go.
- **Stage 3 — live install (G2).** Only the manifest-listed files, only to the manifest-listed paths, only after the §4 backup exists.
- **Stage 4 — live tests (G3)** on isolated synthetic data (§7), then the token-bounded provider workload (§8).

## 4. Installed files, backup manifest, and hash checks (before any live write)

Blanket-overwrite and blanket-delete are prohibited: shared directories may hold files this broker does not own. Before G2, record a manifest (owner-only storage, outside shared dirs) with one row per target path: path; prior existence (present / absent); owner/group; mode; size; disposition on rollback (`restore prior file` | `remove broker-created file` | `leave untouched`); whether its directory pre-existed or the broker created it; and the hash below.

The complete install set (nothing else is installed by this runbook):

| Installed file | Source at `<COMMIT>` | Owner/mode | Hash check |
|---|---|---|---|
| `/usr/local/lib/collective/harness/approval_broker.py` | `<CHECKOUT>/harness/approval_broker.py` (`git show <COMMIT>:harness/approval_broker.py`) | root 0755 | `sha256sum` of source and installed file are identical; both hashes recorded |
| `/etc/collective/approval-broker.json` | staged rendered copy in the manifest | root 0644 | `sha256sum` staged == installed |
| `/etc/collective/approval-key` | generated in place, create-if-absent | root 0600 | manifest (owner-only) records size and `sha256sum` of the file, rechecked after install and rollback; the hash never enters transcripts (§9) |
| `/var/lib/borg/approval-tickets.jsonl` | created empty, create-if-absent | root 0644 | manifest records initial `sha256sum` + line count; thereafter append-only: count never decreases, earlier lines never change (§11) |
| `/var/lib/borg/approval-consumed/` | created, create-if-absent | root 0700 dir | no file hash; owner/mode and marker count recorded |
| `<SUDOERS_FILE>` (broker entries only if shared) | staged rendered copy | root 0440 | `sha256sum` staged == installed; `visudo -cf` passes on the staged copy before swap |

Rules:

- Any pre-existing target not explained by the manifest is a no-go: stop and get an owner decision, do not overwrite it.
- Back up only the manifest-listed prior files. Do not tar entire shared directories (`/etc/collective`, `/var/lib/borg`, `/usr/local/lib/collective`); if they pre-exist, they are out of scope except for the individually listed broker-owned files inside them.
- Genesis is create-if-absent: ledger/key/config are created only where the manifest says *absent*; where present, they are preserved or restored, never silently replaced.
- Also record in the manifest: `<COMMIT>`, checkout path and clean-tree check, `<OPERATOR>`, `<SUDOERS_FILE>`, absolute `sudo`/`visudo`/`sha256sum` paths, and the sudoers `secure_path` (root-owned dirs only, containing the `python3` the broker's `#!/usr/bin/env python3` shebang resolves to).
- Verify the manifest by re-reading it against the live filesystem immediately before G2; stale manifest = redo it.

## 5. Exact argv and sudoers contract (reviewed at G1/G2)

All broker invocation is by argv array, never a shell string. `sudo` is named by **absolute path** (`/usr/bin/sudo` — confirmed at G1, see Assumptions); the end-of-options marker prevents caller-supplied flags from being parsed as sudo options. One install path is used everywhere: `/usr/local/lib/collective/harness/approval_broker.py`.

| Form | Exact argv (element order fixed, no extra elements) |
|---|---|
| Issue | `["/usr/bin/sudo", "-n", "--", "/usr/local/lib/collective/harness/approval_broker.py"]` |
| Consume | `["/usr/bin/sudo", "-n", "--", "/usr/local/lib/collective/harness/approval_broker.py", "consume"]` |

Sudoers contract the owner verifies in the rendered file before it is applied (text reviewed at G2, syntax-checked on a copy, never edited live in place):

- Principal: the single named operator user, run-as root, no password prompt (`NOPASSWD` scoped to this broker only).
- **Two separate entries**, matching the table exactly: issue entry restricted to **zero arguments** (the sudoers empty-argument restriction `""` — a bare path entry that would permit arbitrary arguments is a defect and a no-go); consume entry restricted to **exactly one literal argument**, `consume`.
- No wildcards, no argument patterns, no other commands, no env overrides that would let the caller redirect key/ledger/marker paths.
- Root config `/etc/collective/approval-broker.json` (0644, root-owned parent) contains exactly: `requireApprovalBroker: true`, explicit absolute `key` (`/etc/collective/approval-key`), `ledger` (`/var/lib/borg/approval-tickets.jsonl`) and `consumedDir` (`/var/lib/borg/approval-consumed`) paths, and `brokerCmd` set to the issue argv table above as one whitespace-separated string (no quoting or spaces within arguments); consume appends `consume`. Require a root-only secure search path for the env-based Python shebang, no inherited Python or broker variables, and no caller-settable environment. Do not set `BORG_APPROVAL_BROKER_CMD` in the live install: with a root config present the verifiers ignore that env override and trust only `brokerCmd` (a fake env consume helper cannot attest consumption). Note: `docs/ascension/A3-AUTHORIZATION.md` still lists `BORG_APPROVAL_BROKER_CMD` among live-install requirements; the code (root config wins, env ignored) governs.

Any deviation between the rendered sudoers/config and the table above is a no-go, not a fix-up during install.

## 6. Install outline (prose only; executed only after G1+G2)

1. Stop all launchers and drain broker calls before the final §4 snapshot. Confirm the manifest is current, prior files are backed up, and `git rev-parse HEAD` in `<CHECKOUT>` is `<COMMIT>` with a clean tree.
2. Deploy the broker script to `/usr/local/lib/collective/harness/approval_broker.py` with owner root and mode 0755 (create-if-absent per manifest; restore-prior disposition otherwise); verify its `sha256sum` equals the §4 source hash at `<COMMIT>`.
3. Create broker state create-if-absent: root config (0644), ledger (0644, operator-readable for membership checks), key (0600, root-only, generated only if absent: ≥16 random bytes), consumed-marker dir (0700, root-only). Verify each §4 hash/mode.
4. Apply the reviewed sudoers file (0440); `visudo -cf` the staged copy before swap, re-verify the installed text and hash match §5 exactly.
5. Set the launcher env pin `BORG_REQUIRE_APPROVAL_BROKER=1` for both the standalone CLI and OMP processes (and the web backend, §7.11).
6. **Restart every launcher** (§10) and only then begin §7.

The approver passphrase is the operator's existing account password, verified by the root broker against `/etc/shadow` (libcrypt). No new credential is created. Claude coding mode stays disabled by default (it is a broker-gated `claude-on` action, unchanged).

## 7. Live test matrix (real terminal, synthetic data only, after install)

Run in order; each step must pass before the next. Use an isolated synthetic mission/project and a disposable store copy — never the real project store. Record redacted transcripts (§9): exit codes, counts, and hashes only.

1. **Issue refusal:** wrong passphrase, then wrong code → broker exits 3, no ledger line appended (ledger line count and hash unchanged).
2. **Issue + approve:** `brain swarm approve <ID> <TASK_ID>` on a gated synthetic task → type the task id, then broker prompt on `/dev/tty`, type code + passphrase → exit 0, ticket recorded, task `approved=true` with `approvalTicketSha`; ledger grows by one line.
3. **Boundary spend:** drone executes once; marker file appears in the consumed-marker dir; ledger entry unchanged.
4. **Replay refusal:** in the synthetic store copy, reset `approvedConsumed=false` → execution refused (marker exists). Truncate the operator-side spent ledger copy if present → still refused.
5. **Forged ticket:** overwrite `approvalTicketSha` with a fabricated sha in the synthetic store → boundary refuses (no ledger entry).
6. **Expiry:** issue a ticket, wait 121 s, attempt spend → refused expired; the approval stays unspent and the human re-approves.
7. **Cross-process interop (standalone → OMP):** approve via standalone CLI, then let an OMP drone spend it (`consumeMatchingApproval` → broker `consume` argv, §5). Marker path identical.
8. **Cross-process interop (OMP → standalone):** in OMP with broker mode on, `/drones approve` refuses ("Nothing approved: requireApprovalBroker is on; approvals need a broker-issued ticket via `brain swarm approve` (A-3)"); the standalone Queen then spends it.
9. **Non-bypassable enforcement:** a fresh OMP process *without* `BORG_REQUIRE_APPROVAL_BROKER` in env → root config still requires the broker (direct approval refused). The broker-off sub-case (no root config + operator settings false) is rehearsed only on the Stage-1 replica, not by moving the live root config aside.
10. **Alternate CLI:** `brain swarm resume <ID>`, `brain swarm recover --run` (§7 step 13), and `<CHECKOUT>/bin/unimatrix claude on` each require their bound broker tickets; a ticket for one action does not satisfy another. Inspect each recover `runs` entry, not just the outer exit status. Keep Claude off; test the `claude on` refusal path only (wrong passphrase → exit 3, mode stays off), with successful toggles confined to fake fixtures.
11. **Web surface:** the web UI is loopback-only and token-gated, and the browser is never an approver. Verify: (a) approve/spend/resume attempts from web surfaces are refused in broker mode (HTTP 409, nothing minted or consumed) or directed to the broker CLI path; (b) no key, ledger, or marker material is exposed to the browser; (c) a gated task dispatched from the web still goes through the broker boundary; (d) starting an interrupted mission from the web is refused — see step 13c. Any web path that dispatches a gated execution without the broker is a **fail / no-go**. The web backend process is restarted like every other launcher (§10) before this step.
12. **Argv/sudoers negatives (Stage-1 replica):** issue invoked with any extra argument is refused by sudoers; consume with any argument other than the literal `consume` is refused; a PATH-shadowed `sudo` name has no effect because the argv uses the absolute path (§5).
13. **Interrupted-mission restart rule (broker mode).** Fixture: a synthetic mission that is active and interrupted — its store record holds a `parked` marker or a dead `runner` record (recreate this fixture state before each sub-step that needs it). Broker mode is on (root config + env pin).
    1. `brain swarm run <ID>` → exit 3, `{"ok": false, "refused": true, "reason": "mission <ID> was interrupted; starting it again is a human act: \`brain swarm recover --run\` or \`brain swarm resume <ID>\` in an interactive terminal, the web UI, or /drones recover in OMP"}`; no runner starts, the interrupted marker remains.
    2. `brain swarm dispatch <ID>` → exit 3, same refused shape and reason; no drone starts. (The OMP spawn gate likewise blocks drone spawns for the mission.)
    3. Web UI start: `POST /api/missions/<ID>/start` (loopback, token) → HTTP 409 `{"error": "mission <ID> was interrupted; …"}`; no runner starts, nothing is minted or consumed.
    4. `brain swarm recover --run` in an interactive terminal (this CLI has no mission-ID argument; it walks every interrupted mission) → broker prompts code + passphrase for a `recover-run` ticket bound to `<ID>`; on success the ticket is issued and spent at the broker (consumed marker created, local spent entry appended), the mission starts, its `runs[<ID>]` entry is `ok: true`, and the outer exit is 0. A refused ticket leaves the mission interrupted (recoverable again) and makes the exit 3 with `refused: true` — inspect `runs[<ID>].reason`.
    5. **Replay refusal:** obtain one `recover-run` ticket for `<ID>` by invoking the §5 issue argv directly (payload `{"action":"recover-run","swarm":"<ID>","task":null,"digest":""}` on stdin; ticket JSON is the last stdout line), present it to `brain swarm recover --run` via `BORG_APPROVAL_TICKET` (the env ticket is verified against the root ledger like any other) with the fixture re-parked: first presentation spends it and starts the mission. Re-park the fixture and present the same ticket again within its 120 s life → refused ("approval ticket already spent"). Truncate the local spent-ledger copy, re-park, present a third time → still refused ("approval ticket could not be spent at the broker (already spent or broker unavailable)", because the broker marker exists). The mission stays interrupted throughout the refused attempts; no second start.
    6. **`autoResumeMissions: true` ignored:** set `autoResumeMissions: true` in the synthetic store's `borg-settings.json`, restart the web backend (§10): no runner starts, the mission remains interrupted, and startup reports "`<N>` interrupted mission(s) wait for you to start them: `<ID>`" instead of continuing it.

## 8. Minimal live-provider workload (token-bounded)

Purpose: prove one end-to-end gated execution against a real provider without burning quota.

1. First rehearse the identical mission against the fake provider (existing suites) — must pass before any live call.
2. One mission, two waves: one read-only scout task (no approval), one builder task gated on a single destructive-class command, against synthetic data only.
3. Only after G5: cheapest policy-eligible approved model, hard limits of 20k total tokens, $0.50 and three calls including retries. If the limits cannot be enforced up front, skip and mark unqualified.
4. Approve the gated task through the live broker (§7 step 2); observe exactly one execution and one consumption marker.
5. Stop the mission; confirm no further dispatches.

## 9. Logging and secret hygiene

- Transcripts record: timestamps, step numbers, exit codes, ledger line counts, file hashes, marker existence. Redact before storing.
- Never log or store in the manifest/transcripts: passphrases, approval codes, key material, full ledger lines, or environment secrets. Broker prompts go to `/dev/tty`, not redirected output. (File hashes in the owner-only manifest, §4, are the sole exception.)
- If a secret appears in any log, stop the run, treat the affected credential as exposed, and get an owner decision before continuing.

## 10. Launcher restart

Broker, root-config, sudoers, and env-pin changes take effect only in fresh processes. Before each validation stage and after any rollback:

- fully restart every launcher process: standalone CLI, OMP host, Queen/drone supervisors, and the web backend if present;
- confirm no pre-change process survives (a stale process with the old config or pin is a failed restart, not a pass);
- re-verify the env pin per process (present for enforcement, absent only in the deliberate Stage-1 downgrade rehearsal).

## 11. Rollback / downgrade (full rollback)

Removing enforcement is a downgrade to legacy policy and requires explicit owner approval (G4, §2) naming the reason and window.

1. **Stop all launchers and drain broker calls.** Ledger appends and consumption markers created after the §4 backup are security state: a spent ticket must never become spendable again. Rollback must not delete them and must not restore the backup ledger over a newer ledger (that would resurrect spent tickets). Verify counts/hashes before and after: ledger may grow, markers persist.
2. Preserve key, ledger and markers together regardless of manifest disposition. Keep launchers stopped until step 5.
3. **Restore prior files only**, per manifest disposition, for every §4 file (broker script, root config, sudoers, key, ledger, consumed-marker dir): `remove broker-created file` — remove that exact broker-owned file (a single path, never a recursive sweep of a shared directory; remove a broker-created directory only if the manifest says the broker created it and it is now empty of non-broker files, otherwise leave it and record why); `restore prior file` — restore that exact file from backup and verify owner/mode/`sha256sum` against the manifest; `leave untouched` — do not modify. Exception to restore: if spends occurred after backup, the ledger/markers are **preserved as-is** (the newer state), even where the manifest disposition was `restore prior file`; record the divergence in the rollback note.
4. **Sudoers:** remove/restore only the broker entry (whole file only if the manifest shows it broker-created; otherwise only the broker entry in the shared file). Syntax-check the result on a copy (`visudo -cf`) before it takes effect; verify the §4 hash.
5. **Enforcement config/env:** remove or restore the root config and launcher env pin per manifest; restart approved launchers (§10), excluding web if enforcement is removed.
6. **Verify:** broker mode is off (or prior enforcement restored), `brain swarm list` exits 0, a synthetic gated task can be approved through the intended prior path. With enforcement active verify replay refusal; otherwise keep the web backend offline, record the downgrade and require replay verification before reactivation of the broker.
7. Retiring broker state entirely (key/ledger/markers) is a separate owner decision after all tickets have expired and spends are reconciled — never part of a rushed rollback. Reinstalling later is a new G1–G3 cycle, not a blanket restore of a backup archive.

## 12. Stop / no-go criteria

Stop and escalate to the owner if any of: unexplained pre-existing target path; manifest/backup incomplete or stale; rendered sudoers/config deviates from §5 (including an issue entry that permits arbitrary arguments, or a non-absolute sudo path); web bypass (§7.11); replay succeeds; expected marker missing; a secret in logs (§9); a stale launcher survives restart; rollback would overwrite a newer spend (§11.1).

## 13. Explicit non-goals / not yet proven

- No live install, sudoers change, or root path has been created in the cycles that produced this plan.
- Loopback/fake-provider evidence does not qualify bwrap backend, real-browser, or hardware paths.
- Broker runs as root via sudoers-scoped invocation only; there is no broker daemon and no new network surface.
- This runbook qualifies the broker boundary only; it does not approve the web UI, providers, or any mission beyond the single capped workload in §8.
