# Human-only authorization: operator guide

This is the implementation of `docs/security/THREAT-MODEL-AUTHORITY.md`. Read that first: it says what each level enforces and, as plainly, what it does not.

In one paragraph: a small daemon (`authority/authority.py`, stdlib Python) runs as its own system user, `collective-auth`. It keeps the human-only decisions (approvals, resumes, deploys over a stop, limit raises, Claude mode and internet access) in a directory nobody else can open, and accepts a decision only with a one-time code from an authenticator app on your phone. Every part of the Collective that acts on such a decision (the drone execution boundary, dispatch, resume, the web UI, OMP's `/drones`) asks the daemon, and refuses when it cannot get an answer. The presence of one root-owned file, `/etc/collective/authority.json`, turns this on. Without it nothing changes, and every surface says **"authorization not enforced (single user)"**.

## Levels

| | Level 0 (default) | Level 1 | Level 2 |
|---|---|---|---|
| Setup | none | `setup.sh --operator YOU`, enroll | `setup.sh --operator YOU --level2`, enroll, run agents as `collective-agent` |
| Human check | a terminal (`isatty`), the web token, an OMP slash command | one-time code, checked by the daemon | one-time code **and** your uid; agent uids always refused |
| Against the OMP main agent | not a boundary | it cannot forge, replay or rewrite a decision the system honours; it can still act outside the system with your credentials, and can watch codes you type in a terminal it can read | contained (no access to your credentials, terminal or the authority state) |
| Label | "authorization not enforced (single user)" | "authorization enforced (level 1), N pending requests" | "... (level 2) ..." |

## Install (level 1)

Run by you, as root, on your machine (nothing in the repo runs it):

```sh
sudo sh scripts/authority/setup.sh --operator "$USER"
```

It creates the system user `collective-auth`, installs `authority.py` root-owned in `/usr/local/lib/collective-authority/` (so an agent cannot change the daemon or its trusted client), makes `/var/lib/collective-auth` (0700) and `/run/collective-auth` (the socket), writes `/etc/collective/authority.json`, and, on OpenRC, installs and starts `contrib/openrc/collective-authority`. Without OpenRC, start it however you start services, or in the foreground:

```sh
sudo -u collective-auth python3 -I /usr/local/lib/collective-authority/authority.py serve
```

From the moment the configuration exists, everything fails closed until the daemon answers: nothing is approved and every workspace is held. Stops still work.

### Enroll your phone

Do this from a terminal no agent can read: a fresh login or the console, with OMP, the web UI and every agent stopped (a process running as you can read your terminal and its scrollback):

```sh
sudo -u collective-auth python3 -I /usr/local/lib/collective-authority/authority.py enroll
```

It prints an `otpauth://` URI once. Add it to any TOTP app (SHA-1, 6 digits, 30 s; type the `secret=` value by hand if you have no QR tool), then clear the terminal (`clear; printf '\033[3J'`, and close a tmux/screen scrollback). Until you enroll, nothing can be approved.

Check: `brain authority status` (any client) and `/usr/local/lib/collective-authority/authority.py status` (the trusted client) both show `"level": 1` and `"seedEnrolled": true`.

## Everyday use

Nothing new is asked for ordinary work: memory, search, the Queen's chat, drones that need no approval, stopping. A code is asked only where a person's decision was already required.

| You want to | Terminal | Web UI | OMP |
|---|---|---|---|
| Approve a gated task or command | `brain swarm approve ID TASK`, then type the code | press Approve; the page asks for the code | `/drones approve TASK` shows the request; `/drones approve TASK CODE` |
| Grant a mission read access to another repository | `brain swarm approve ID repo:NAME` | Approve on its card | — |
| Stop | `brain swarm stop ID` (no code) | Stop (no code) | `/drones stop` (no code) |
| Resume a stopped or halted mission | `brain swarm resume ID [--reset-failures]`, code | Resume, code | `/drones recover ID CODE` |
| Deploy over a stopped mission | `brain swarm deploy ... --new`, code | Deploy, code | `/drones deploy --supersede --code CODE GOAL` |
| Raise a limit / extend a budget | `brain swarm set-limits ...` / `brain swarm extend ...`, code | Settings, code | — |
| Lower a limit | same commands, no code | same, no code | — |
| Claude mode / internet access on | `unimatrix claude on` / `unimatrix internet on`, code | Settings, code | — |
| ... off | same, no code | same, no code | — |
| See what is pending, decide in the trusted client | `/usr/local/lib/collective-authority/authority.py pending`, `... decide REQ` | | |

Before asking for the code, each interface prints the **daemon's own description** of the request, for example:

```
Authorization request 5644965b: APPROVE task b1 of mission swarm-x in /home/you/proj, once: only the command with digest sha256:07ee…, for remote git push. The requesting program describes it as: "command: git push origin feature".
```

What is bound is the daemon's part (mission, task, workspace, digest, labels). The quoted part comes from the program that filed the request; at level 1 that program runs as you and could be altered by an agent, so when the stakes are high, read the pending request in the trusted client (root-owned, so an agent cannot change it) and decide there.

A code is accepted once. If you get "this code was already used", wait for the next one; if you did not use it yourself, someone else did: look at `brain authority audit`.

## What the daemon checks

Protocol: one JSON line each way over the Unix socket named in the configuration; 64 KiB per request; 5 s to send it; 16 connections at once. The daemon reads each peer's uid, pid and gid with `SO_PEERCRED`. Clients refuse a socket served by any uid but the configured daemon user's (a planted fake daemon is refused).

| Operation | Who | Checks |
|---|---|---|
| `request` | anyone | kind, ids, absolute workspace, `sha256:` digest, at most 16 labels, parameters validated; at most 200 pending; an identical pending request is returned instead of a new one; expires (15 min by default) |
| `decide` | at level 2 only `humanUids`, never `agentUids` (refused before the code is looked at, and not counted as a wrong code) | request pending and unexpired; not locked out; RFC 6238 code for the current step ±1, compared in constant time; that time step never used before (by any request); 5 wrong codes in a row lock decisions for 30 s, doubling to 15 min |
| `consume` | anyone | an unspent, unexpired grant of that kind: approve → same mission, same task, labels a subset of the approved ones, and the same command digest when one was approved; resume → same mission; deploy-over-stop → same workspace. Spent here, once |
| `stop` | anyone | mission and/or workspace; only an approved resume (that mission) or deploy-over-stop (that workspace, or inside or around it) clears it |
| `limits-lower`, `feature-off`, `extend-revoke` | anyone | only in the safe direction |
| `status`, `audit`, `verify` | anyone | read-only |

Approvals of kind approve/resume/deploy-over-stop are single use and expire after 24 h by default (at most 7 days); repository grants stay for the mission until they expire. Raised limits are kept as a ceiling: the limit in force is the stricter of the settings file and the ceiling, so raising a limit by editing `borg-settings.json` has no effect, and lowering it there still works. Budget allowances count only as the daemon recorded them.

The audit log (`/var/lib/collective-auth/audit.log`) is append-only and hash-chained: each line carries the sha256 of the line before; the daemon's state records the last one, so an edited, removed or cut-off line is found by `brain authority verify` (or `authority.py verify` as `collective-auth`, offline). A daemon that finds its chain broken keeps serving and reports `auditBroken` in every status.

## Failure and recovery

- **Daemon down or unreachable**: everything is held; drones and the Queen are refused provider calls; Claude mode and internet access count as off. Stops still work locally. Start the daemon again.
- **Configuration unsafe** (not root-owned, writable by others, a link, in a directory others can write): same as down, and the daemon refuses it too. Fix the file (`chown root:root`, `chmod 644`).
- **Phone lost**: from a root console, `sudo -u collective-auth python3 -I /usr/local/lib/collective-authority/authority.py enroll --force`, enroll the new phone. The old seed stops working at once. Stops keep holding through this.
- **Locked out after wrong codes**: wait (at most 15 minutes). At level 1 an agent can cause this on purpose by sending wrong codes; it shows in the audit log as `decide-wrong-code` rows. Stopping needs no code, so it cannot lock you out of stopping.
- **Clock**: codes depend on the time; keep NTP running on both the machine and the phone (one step of drift is tolerated).
- **Audit log broken**: keep a copy, find out why (root or the disk did it: only `collective-auth` can write it).

## Level 2: agents under their own user

Level 1 cannot contain a process that runs as you. Level 2 runs OMP, the web UI's missions and the harness as `collective-agent`, without your SSH keys, git credentials or terminal:

```sh
sudo sh scripts/authority/setup.sh --operator "$USER" --level2
sudo chgrp -R collective-work ~/proj && sudo chmod -R g+rwX ~/proj && sudo find ~/proj -type d -exec chmod g+s {} +
sudo -iu collective-agent omp          # or: sudo -iu collective-agent unimatrix web
```

The configuration then lists your uid in `humanUids` and `collective-agent` in `agentUids`: the daemon refuses every decision from the agent user, code or not. You approve from your own account (`brain swarm approve`, the trusted client, or a web UI you run as yourself).

Trade-offs: workspaces must be group-shared (setgid directories, `umask 002` for the agent); the Collective's own install and vault must be readable by the agent user and its store writable by it; pushes and deploys need credentials the agent user does not have, so they happen from your account or through a deploy key you give it on purpose; OMP's own login must be set up for that user. Whether to adopt it is your decision.

## Uninstall

```sh
sudo sh scripts/authority/setup.sh --uninstall          # keeps the audit log and seed
sudo sh scripts/authority/setup.sh --uninstall --purge  # also removes them and the user
```

Removing `/etc/collective/authority.json` returns every client to level 0.
