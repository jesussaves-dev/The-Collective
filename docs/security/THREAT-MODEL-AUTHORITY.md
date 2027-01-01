# Threat model: human-only authorization (2027-01-01)

Owner's requirement: the Queen, the OMP main agent, Claude and every drone stay subordinate to the human operator. No AI agent may approve its own restricted actions, resume a mission the operator stopped, or pass itself off as the operator. This document says what can really be enforced, under which setup, and what cannot.

## Assets

1. **Authority state:** approvals (which action, mission, task, scope), stops and resumes, raised limits, Claude mode on/off.
2. **The audit history** of those decisions.
3. **The operator's credentials and workspaces** (git remotes, keys, files).

## Actors

| Actor | Runs as | Today's containment |
|---|---|---|
| Operator (human) | operator uid | — |
| OMP main agent (acts as the Queen in OMP) | operator uid, unsandboxed shell | text classifier on its tool calls |
| Standalone Queen (harness) | operator uid | structured tools, no shell |
| Drones (harness or OMP) | operator uid, shell in the sandbox | sandbox (user/mount/pid namespaces, no capabilities), store hidden, `BORG_DRONE=1` |
| Claude mode (`claude -p`) | operator uid, outside the sandbox | deny rules given to an external program |

## The central fact

**A process running as the operator's uid can do anything the operator can**: read and write every file the operator owns (mission store, settings, ledger, grants, the install itself), start a pseudo-terminal, open the operator's terminal devices and read or write them, signal and (where ptrace is allowed) inspect the operator's processes, and connect to every socket the operator can. Nothing implemented inside that uid (a check in brain.py, a flag in a JSON file, a token file, a TTY test, a text classifier) is a security boundary against it. The OMP main agent is such a process.

So there are three honest levels.

### Level 0 — one user (today's default, no setup)

- **Not a boundary.** Authority state lives in operator-owned files. The OMP main agent can forge approvals, resume stopped missions, raise limits, or simply act directly with the operator's credentials.
- What still holds by enforcement: drones cannot (sandbox hides the store, `BORG_DRONE=1`); the standalone Queen cannot (no such tool).
- The system must say so: every surface that shows authority state labels it "not enforced (single user)".

### Level 1 — separated authority (setup: one system user, one root-owned config file)

- Authority state and its audit log live in a directory owned by a dedicated system user (`collective-auth`, mode 0700), kept by a small daemon running as that user. Other users (the operator, agents) reach it only through a Unix socket; the daemon identifies every peer by `SO_PEERCRED`.
- **Reading or writing the authority files directly is refused by the kernel** (file permissions), whoever the caller is within the operator's uid.
- **A human-only act needs a human factor the operator's uid cannot produce**: a one-time code (RFC 6238 TOTP) from a device the operator holds, whose seed only `collective-auth` can read. Each code is accepted once, for one pending request, within its time window.
- Approvals are **bound** to mission id, task id, the digest of the exact action, the permission labels and an expiry, and are **single use**; the daemon spends them, not the caller.
- Stops can be requested by anyone (stopping is the safe direction). **Resuming** a stop needs the human factor.
- **Fail closed:** when the root-owned config says authority is enforced and the daemon cannot be reached or gives no valid answer, every consumer treats the action as not approved and the workspace as stopped.
- The **audit history** is an append-only, hash-chained log written only by the daemon.

What Level 1 **does** enforce (against the OMP main agent and everything else in the operator's uid):

- No forged approval, resume, limit raise or Claude-mode switch is ever *recorded or honoured by the system*: every component that executes on authority (drone execution boundary, dispatch, resume, the web UI, OMP commands) asks the daemon, and the daemon answers from state nobody else can write.
- The history of authorization decisions cannot be rewritten.

What Level 1 **does not** enforce, stated plainly:

- **A same-uid agent can still bypass the system instead of forging it.** The OMP main agent holds the operator's credentials and a shell; it can push, delete, or run its own unguarded drone processes without asking the system at all. Level 1 stops impersonation of the human *within* the system; it does not contain an agent that acts outside it.
- **Codes typed into a terminal the operator's uid owns can be observed.** A same-uid process can read the operator's terminal. A stolen code can be raced to approve a different pending request within its window. The daemon accepts each code once, so the operator's own attempt then fails visibly ("code already used"), which is detection, not prevention. The display in OMP and in the operator-run web UI is drawn by operator-uid code, which an agent can alter; the daemon's answer states exactly what was approved, and the daemon's own status page (served by `collective-auth`) is the trustworthy view.
- The install, if operator-owned, can be modified by an agent to skip the checks. Level 1 requires the authority daemon's own files to be root-owned; the rest of the install may stay operator-owned, with the consequence above.

### Level 2 — separated agents (setup: run OMP and the harness as their own system user)

- The OMP main agent, the Queen, drones and Claude mode run as a dedicated user (`collective-agent`) without the operator's credentials; workspaces are shared through a group. The daemon refuses every human-only act from that uid outright (peer uid), code or not.
- This is the only level at which the OMP main agent is **contained**: it cannot reach the operator's credentials, the operator's terminal, or the authority state, and it cannot act as the operator outside the system either.
- It costs setup and some friction (group permissions on workspaces, credentials for pushes provided only through operator-approved actions). It is documented with a setup script; whether to adopt it is the owner's decision.

## What this means for the OMP slash commands and the web UI

Both stay **convenience channels**: they show pending requests from the daemon and submit the operator's code to it. At Level 1 their display can be altered by a same-uid agent, so the daemon echoes the exact action it approved, and its own page is the reference. At Level 2 they run under the agent user only if the operator chooses that; the operator's own CLI or the daemon page then carry the code.

## Out of scope

Root compromise, kernel exploits, a compromised phone holding the TOTP seed, a malicious operator, physical access.

## Enforcement inventory

Implemented by `authority/authority.py` (daemon), the client in `brain/brain.py` (`authority_*`), `harness/web.py`, `harness/cli.py`, `harness/drone.py` and `omp-extension/borg/drones.ts` (through `brain authority`). Operator guide: `docs/security/AUTHORITY.md`. "Enforced" means level 1 and 2; level 2 adds the peer-uid refusal of agent users to every `decide`. At level 0 every act behaves as before this work, and every surface showing authority state says "authorization not enforced (single user)".

| Human-only act | Requested at | Honoured at (asks the daemon) | Daemon checks | Level 0 | Enforced |
|---|---|---|---|---|---|
| Approve a command blocked at the execution boundary | `brain swarm approve`, web Approve, `/drones approve TASK [CODE]` | `queen_consume_approval` (harness drones), TS `consumeMatchingApproval` (OMP drones and the main session): `consume` | code; grant bound to mission, task, command digest, labels ⊆ approved, workspace; single use; 24 h | tty / web token / slash command; store flag | code; the store flag is a mirror; a forged flag spends nothing |
| Approve a task gated at plan time | same | `queen_dispatch` and the run loop (`authority_task_approved`), TS spawn check (`approvedTasks`); its commands at the boundary as above | as above, without a digest (labels only) | as above | code; dispatch refused without a daemon grant |
| Grant read access to another repository | `brain swarm approve ID repo:NAME`, web | `harness/drone.py` (mount), `ungranted(sw, status)` at dispatch | code; standing grant bound to mission, `repo:NAME`, path digest | tty / web | code; forged `granted: true` not mounted |
| Stop a mission | `brain swarm stop`, web Stop, `/drones stop`, (the Queen's own stop is not a human stop and is not recorded) | `queen_hold`, `queen_deploy`, `queen_dispatch`, the run loop, every drone provider call (`queen_meter_reserve`), TS spawn and drone tool calls: `status` (stops nested with the workspace, except `/` and the real home directory) | anyone may record; no code | store flag | recorded at the daemon; a store edit that clears it starts nothing; if the daemon is unreachable the local stop stands and everything is held anyway |
| Resume a stopped or halted mission | `brain swarm resume`, web Resume, `/drones recover ID CODE` | `queen_resume` (`consume` kind resume) and the daemon no longer reporting the stop; TS recover the same | code; clears that mission's stops; single-use resume grant | tty / web / slash command | code |
| Deploy over a stop | `brain swarm deploy` (over stopped missions), web Deploy, `/drones deploy --supersede --code` | `queen_deploy` (refuses while the daemon holds the workspace), CLI/web/TS consume kind deploy-over-stop | code; clears stops in, inside or around the workspace | tty for the CLI | code |
| Raise a limit (`set-limits`, web settings) | CLI, web | `borg_settings` (the limit in force is the stricter of file and daemon ceiling), TS `loadBorgSettings`, `missionLimitDefaults`, `globalLimits`, `settingsDroneTimeoutS` | code; ceiling raised to the approved values; lowering recorded without a code (`limits-lower`) | tty / web | code; a raise written into `borg-settings.json` is not honoured |
| Extend a budget (`extend`) | CLI | `_budget_grants`, TS `globalLimits` | code; allowance recorded with pool, mission, amount, expiry; revocation by anyone | tty | code; a row written into `budget-grants.jsonl` is not honoured |
| Claude mode on (or to another session) | `unimatrix claude on`, web settings | `borg_settings` (`claudeMode` only if the daemon's switch is on; session narrowed to the approved one) | code; off by anyone | tty / web | code |
| Internet access on | `unimatrix internet on`, web settings | `borg_settings` (`internetAccess`) | code; off by anyone | tty / web | code |
| `recover --run` (continue missions whose runner died) | CLI | every dispatch (stops, approvals) | — | tty | no code: it only continues missions nobody stopped or halted, as the web UI does at start; every dispatch is checked |

Fail closed: when the configuration exists but is unsafe or unparseable, or the daemon is unreachable, not the configured user (`SO_PEERCRED`), or gives no valid answer, then: nothing is consumed or approved, every workspace is held, drones and the Queen are refused provider calls, Claude mode and internet access count as off, budget allowances count as none. Stops still apply locally.

### What the implementation showed (additions to the analysis above)

- **Enrollment** prints the seed once. At level 1 a same-uid process can read the terminal and its scrollback, so enrollment must happen with no agent running (a fresh login or the console). The seed file itself is readable only by `collective-auth`.
- **Lockout is a denial of service at level 1**: a same-uid agent can send wrong codes to lock decisions for up to 15 minutes at a time. It is recorded in the audit log; stopping needs no code. At level 2 agent uids are refused before the code check and cannot cause it.
- **Only operator stops are recorded at the daemon.** Breaker, budget and other halts are local store state: resuming them through any interface needs the code (`queen_resume` consumes a resume grant), but at level 1 a same-uid store edit can clear them. Their limits stay capped by the daemon, so a budget halt cleared that way is refused again at the next provider call; a breaker halt cleared that way lets the mission try again.
- **The display is not the binding.** What a person approves is the daemon's record (mission, task, workspace, digest, labels). The command text shown beside it comes from the requesting program; the stored command is clipped to 500 characters and may be shortened. The root-owned trusted client (`authority.py pending` / `decide`) is the reference view.
- **Warning levels** (`queenWarn...`) inform and never refuse; they are not limits and need no code.
- The old nesting rule excluded `$HOME` read from the environment; the daemon-stop check uses the home directory from the password database, which an agent cannot move.
- Same-uid bypass, unchanged: at level 1 an agent can run its own copy of the program (with its own configuration path), its own drones, or act with the operator's credentials outside the system. The guarantee is that the system's own components honour only the daemon's decisions, not that a same-uid agent is contained.
