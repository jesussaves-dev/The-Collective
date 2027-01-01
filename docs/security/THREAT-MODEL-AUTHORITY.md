# Threat model: human-only authorization (2027-01-01, revised after two security reviews)

Owner's requirement: the Queen, the OMP main agent, Claude and every drone stay subordinate to the human operator. No AI agent may approve its own restricted actions, resume a mission the operator stopped, or pass itself off as the operator. This document says what is really enforced, under which setup, and what is not. The operator guide is `docs/security/AUTHORITY.md`.

## Assets

1. **Authority state:** approvals (which action, mission, task, workspace, command, scope), stops and resumes, raised limits, security switches (Claude mode, internet access, sandbox opt-out, unmetered drones, repository and harness-source reading, subscription providers).
2. **The audit history** of those decisions.
3. **The operator's credentials, terminal and workspaces** (git remotes, keys, files).

## Actors

| Actor | Runs as | Containment |
|---|---|---|
| Operator (human) | operator uid | — |
| OMP main agent (acts as the Queen in OMP) | operator uid (level 0/1) or `collective-agent` (level 2), unsandboxed shell | text classifier on its tool calls |
| Standalone Queen (harness) | same as OMP | structured tools, no shell |
| Drones (harness or OMP) | same, shell in the sandbox | sandbox (user/mount/pid namespaces, no capabilities), store and the authorization socket directory hidden, `BORG_DRONE=1` |
| Claude mode (`claude -p`) | same, outside the sandbox | deny rules given to an external program |

## The central fact

**A process running as the operator's uid can do anything the operator can**: read and write every file the operator owns (mission store, settings, ledger, the operator-owned parts of the install, the OMP extension, the checkout), start a pseudo-terminal, open the operator's terminal devices and read or write them (so it can both watch a code being typed and draw text that looks like the daemon's), signal and (where ptrace is allowed) inspect the operator's processes, and connect to every socket the operator can. Nothing implemented inside that uid (a check in brain.py, a flag in a JSON file, a token file, a TTY test, a text classifier) is a security boundary against it. The OMP main agent is such a process at levels 0 and 1.

So there are three honest levels.

## Level 0: one user (default, no setup)

- **Not a boundary.** Authority state lives in operator-owned files. The OMP main agent can forge approvals, resume stopped missions, raise limits, or simply act directly with the operator's credentials.
- What still holds by enforcement: drones cannot (the sandbox hides the store; `BORG_DRONE=1`); the standalone Queen cannot (no such tool).
- Every surface that shows authority state says "authorization not enforced (single user)".

## Level 1: separated authority, tamper-evident authorization (setup: one system user, one root-owned config file)

Setup: `scripts/authority/setup.sh` (checks the files it installs against hashes the operator gives; see AUTHORITY.md). Authority state and its audit log live in a directory owned by a dedicated system user (`collective-auth`, mode 0700), kept by a small daemon running as that user. Other users reach it only through a Unix socket; the daemon identifies every peer by `SO_PEERCRED`; clients refuse a socket served by any other uid.

**What Level 1 guarantees** (enforced by the kernel and the daemon, whatever runs as the operator):

- **The daemon's records and its audit history cannot be forged or rewritten** from the operator's uid: the files are readable and writable only by `collective-auth`. The log is hash-chained; every change is appended and synced before the state that records it is written, and a failed write changes nothing. A broken chain is detected and stops every decision until root repairs it.
- **Every grant needs a valid one-time code** (RFC 6238) from a device the operator holds, whose seed only `collective-auth` can read. Each time step is accepted once, for one pending request. Wrong codes lock decisions (30 s doubling to 15 min after 5 in a row) and, after 20 in all (a success does not reset this count), freeze them until root resets the counter.
- **What the person decides on is the daemon's own text.** For a command the daemon keeps the words, computes their digest itself (with the same normalisation as brain.py and router.ts, parity-tested), refuses a request whose digest does not match its words, merges requests only when the text is identical, and shows those words. Every request field holding a control, bidi or other non-printing character is refused; everything the daemon describes is escaped.
- **Grants are bound** to mission, task, workspace (exact real path), command digest, permission labels and an expiry (requests at most 1 h, grants at most 24 h, both shown), single use, and spent by the daemon. A resume or deploy over a stop lifts exactly the stops its request named when it was filed; a stop recorded later needs a new decision. A resume lifts only that mission's own stops and names the workspace-wide stops that stay.
- **Stops** can be recorded by anyone (stopping is the safe direction); only a code lifts them.

**What Level 1 does not guarantee: it is not a boundary against the OMP main agent.** Whether running components *honour* the daemon's records depends on the integrity of operator-owned code (brain.py, the harness, the OMP extension, the bin wrappers, the mission store), which a same-uid agent can change. Concretely, a same-uid agent can:

- act outside the system: push, delete, or run its own unguarded copy of the program or its own drones, with the operator's credentials;
- edit operator-owned code so it skips a check, or edit the store, the ledger or `borg-settings.json`; the unmodified code refuses such edits (a forged approval is not spent, a raised limit or switch is not honoured), but modified code does whatever it likes;
- **draw on the operator's terminal**: fake a prompt that looks like the daemon's description, or read a code as it is typed and race it to another pending request within its window (the operator's own attempt then fails visibly with "code already used": detection, not prevention);
- deny service (see below).

The trustworthy way to view and decide at Level 1 is the daemon's own client run **as `collective-auth`, from a terminal no agent can reach** (a separate login on a virtual console, or an ssh session from another machine), e.g. `sudo -u collective-auth /usr/bin/python3 -I /usr/local/lib/collective-authority/authority.py pending`. The client file is root-owned and runs isolated (`/usr/bin/python3 -I`: no PATH, user site-packages, `PYTHON*` variables or current directory), under another uid and HOME. Run from a terminal the agent can write to, it is only as trustworthy as that terminal. There is no daemon-served status page.

So Level 1 is **tamper-evident authorization**: nothing an agent does can create a record of a human decision that was not made, or erase one that was, and every action the unmodified system takes on authority is checked against those records. It stops impersonation of the human *within* the system; it does not contain an agent that acts *outside* it.

## Level 2: separated agents (setup: run OMP and the harness as their own system user)

The OMP main agent, the Queen, drones and Claude mode run as `collective-agent`, without the operator's credentials or terminal. The daemon refuses every human decision from that uid outright (peer uid, before the code is looked at), and only the uids in `humanUids` (and `collective-auth` itself, which only root can act as) may decide.

Level 2 **contains** the agent only if all of these hold:

- **(a)** The install (brain.py, harness, bin wrappers), the OMP extension and the authority client are **not writable by the agent user** (root- or operator-owned, not group-writable for `collective-work`). Otherwise the agent changes the code that reads the daemon's records.
- **(b)** The operator **never executes content from agent-writable places**: a workspace the agent writes can hold git hooks, `core.fsmonitor` or other config, or a module (`json.py`) that runs when the operator runs git or Python there. The setup no longer makes operator workspaces group-writable. The agent works in its own clone (owned by `collective-agent`); the operator reviews and pulls from it into their own checkout, with `git -c core.fsmonitor= -c core.hooksPath=/dev/null fetch ...`, and never runs git inside the agent's clone. The Collective's own entry points run `python3 -I`, so they import nothing from the current directory.
- **(c)** The mission store, settings and ledger are owned by the operator or the daemon, not the agent. **The setup cannot arrange this**: missions run as the agent and must write the store (mission records, usage ledger, per-mission limits). Hence, stated plainly: **budgets and usage accounting are not enforced against the agent at Level 2 while the store is agent-writable**, any more than at Level 1. What the daemon does hold at Level 2 regardless of the store: stops, approvals, resumes, raised-limit ceilings and security switches (as read by unmodified code, which (a) protects).

It costs setup and friction (a separate clone, pushes from the operator's account or through a deploy key given on purpose, OMP's own login for that user). Whether to adopt it is the owner's decision.

## Budgets and limits

The daemon keeps **ceilings** (a limit in force is the stricter of `borg-settings.json` and the ceiling; raising needs a code) and **security switches**. It does **not** keep usage. What is used today (the ledger), what a mission used (`sw.usage`) and per-mission limits copied into the mission record live in the operator-writable store. So **budgets are not enforced against a same-uid agent at Level 1, nor at Level 2 while the store is agent-writable**: truncating the ledger or editing a mission record readmits provider calls. No usage service is built on purpose (lightweight); a budget is a guard against runaway models, not against a hostile agent. `tokenPrices` is treated the same way: it only labels estimated costs, it is accounting input like the ledger, and routing it through the daemon would not make budgets enforceable while the ledger is not.

## Denial of service (what remains)

- **Level 1 (same uid):** the daemon cannot tell the agent from the operator. The agent can take the operator uid's connection slots (8 at once), so a stop may be answered "busy": clients retry stops with backoff for 10 s, mark a stop not yet recorded as unconfirmed in the store, send it again at every hold check, dispatch, run-loop tick, provider call and OMP tool call, and hold the mission until the daemon has it (fail closed; the agent can erase that mark in the store, as it can erase anything there). It can fill the uid's 20 pending requests for up to an hour, lock decisions for up to 15 minutes, or freeze them with 20 wrong codes (root resets: `authority.py reset-failures`). All of this is logged and none of it approves anything.
- **Level 2:** the agent uid gets at most 8 connections and never the 16 slots kept for root and `humanUids`, at most 20 pending requests and 60 new requests an hour; it cannot lock or freeze decisions (refused before the code check); refusals it causes are logged once a minute, not once each. It can record up to 2000 distinct stops, after which further stops are refused by the daemon and held locally by clients (the safe direction).
- **Disk:** the daemon keeps a 1 MiB reserve so that a decision and a stop can be logged when the disk is full; meanwhile other requests are refused. Past 64 MiB of audit log the same applies until root archives it.
- **Daemon down:** everything that needs a decision is held (approvals, resumes, consumes, switches, missions). Ordinary non-mission work (the Queen's chat) goes on within the limits the daemon last published (a world-readable snapshot it writes in its socket directory), or the settings file's when there is none.

## Out of scope

Root compromise, kernel exploits, a compromised phone holding the TOTP seed, a malicious operator, physical access.

## Enforcement inventory

Implemented by `authority/authority.py` (daemon and trusted client), the client in `brain/brain.py` (`authority_*`), `harness/web.py`, `harness/cli.py`, `harness/drone.py`, `harness/sandbox.py` and `omp-extension/borg/drones.ts` (through `brain authority`, exit status 0 and the JSON answer both required). "Enforced" means levels 1 and 2 **as far as the unmodified code runs** (see Level 1); level 2 adds the peer-uid refusal of agent users to every decision. At level 0 every act behaves as before this work, labelled "authorization not enforced (single user)". Adversarial tests: `tests/test_authority.py`, `tests/test_authority_review.py`, `tests/test_authority_omp.mjs`; mutation check: `tests/authority_mutations.py`.

| Human-only act | Requested at | Honoured at (asks the daemon) | Daemon checks |
|---|---|---|---|
| Approve a command blocked at the execution boundary | `brain swarm approve`, web Approve, `/drones approve TASK [CODE]` | `queen_consume_approval` (harness drones), TS `consumeMatchingApproval` (OMP drones, main session), TS spawn peek | code; the daemon's own words and digest; grant bound to mission, task, workspace, digest, labels ⊆ approved; single use; ≤ 24 h |
| Approve a task gated at plan time | same | `queen_dispatch` and the run loop (`authority_task_approved`), TS spawn | as above, without a command (labels only) |
| Grant read access to another repository | `brain swarm approve ID repo:NAME`, web | `ungranted(sw, status)` at dispatch and run loop; `harness/drone.py` mount | code; grant bound to mission, `repo:NAME`, path digest; ≤ 24 h |
| Stop a mission | `brain swarm stop`, web Stop, `/drones stop` (the Queen's own stop is not a human stop) | `queen_hold`, `queen_deploy`, `queen_dispatch`, run loop, every drone provider call, TS spawn and drone tool calls, `brain authority held` | anyone may record; retried while busy; re-sent while unconfirmed; nested with the workspace except at `/` and home directories (both sides) |
| Resume a stopped or halted mission | `brain swarm resume`, web Resume, `/drones recover ID CODE` | `queen_resume` (spends a resume grant), the daemon no longer reporting the stop | code; lifts exactly that mission's stops named at request time; names workspace stops that stay |
| Deploy over a stop | `brain swarm deploy`, web Deploy, `/drones deploy --supersede --code` | `queen_deploy` (refuses while held), consume kind deploy-over-stop | code; lifts exactly the stops named at request time; bound to the workspace |
| Raise a limit | `brain swarm set-limits`, web settings | `borg_settings` (stricter of file and ceiling), TS `loadBorgSettings`, `missionLimitDefaults`, `globalLimits`, drone timeout | code; lowering without one |
| Extend a budget | `brain swarm extend` | `_budget_grants`, TS `globalLimits` (only allowances the daemon recorded) | code; pool, mission, amount, ≤ 24 h; revocation by anyone |
| Claude mode, internet access on | `unimatrix claude on`, `unimatrix internet on`, web settings, `brain authority switch` | `borg_settings` | code; off by anyone |
| Sandbox off, unmetered drones, other repositories, harness source | `brain authority switch NAME on` | `borg_settings` (`droneSandbox`, `allowUnmeteredDrones`, `allowRepositories`, `allowHarnessSource`), TS sandbox mode and limits, `borg-sandbox` (`BORG_SANDBOX=off`) | code; off by anyone; the file can only tighten |
| Count a provider as subscription | `brain authority providers-add NAME` | `borg_settings` (`subscriptionProviders` narrowed to the daemon's list) | code |
| `recover --run` | CLI | every dispatch | no code: it continues only missions nobody stopped or halted |

Fail closed: when the configuration exists but is unsafe or unparseable, or the daemon is unreachable, not the configured user, or gives no valid answer: nothing is consumed or approved, every workspace is held, drones are refused provider calls, every switch counts as off, subscription providers as none, budget allowances as none. Stops still apply locally. The Queen's chat goes on within the published limits.
