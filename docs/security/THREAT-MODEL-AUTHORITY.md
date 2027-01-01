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

## Enforcement inventory (to be filled in by the implementation)

For each human-only act: where it is requested, where it is honoured, what the daemon checks, and what happens at Level 0, 1 and 2.
