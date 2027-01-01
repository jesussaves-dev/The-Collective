# Human-only authorization: operator guide

This is the implementation of `docs/security/THREAT-MODEL-AUTHORITY.md`. Read that first: it says what each level enforces and, as plainly, what it does not. In particular, **level 1 is tamper-evident authorization, not a boundary against the OMP main agent**: an agent running as you cannot forge or erase a decision the daemon records, but it can change the operator-owned code that honours those records, act outside the system with your credentials, and draw on or read your terminal.

In one paragraph: a small daemon (`authority/authority.py`, stdlib Python) runs as its own system user, `collective-auth`. It keeps the human-only decisions (approvals, resumes, deploys over a stop, limit raises, security switches) in a directory nobody else can open, and accepts a decision only with a one-time code from an authenticator app on your phone. Every part of the Collective that acts on such a decision (the drone execution boundary, dispatch, resume, the web UI, OMP's `/drones`) asks the daemon, and refuses when it cannot get an answer. The presence of one root-owned file, `/etc/collective/authority.json`, turns this on. Without it nothing changes, and every surface says **"authorization not enforced (single user)"**.

## Levels

| | Level 0 (default) | Level 1 | Level 2 |
|---|---|---|---|
| Setup | none | `setup.sh --operator YOU --expect-sha256 ...`, enroll | the same with `--level2`, enroll, run agents as `collective-agent` in their own clone |
| Human check | a terminal (`isatty`), the web token, an OMP slash command | one-time code, checked by the daemon | one-time code **and** your uid; agent uids always refused |
| Against the OMP main agent | not a boundary | cannot forge, replay or erase a recorded decision; **can** change operator-owned code, the store, the ledger and settings, act with your credentials, and read or draw on your terminal | contained, under the conditions (a)-(c) of the threat model; budgets still not enforced while the store is agent-writable |
| Label | "authorization not enforced (single user)" | "authorization enforced (level 1), N pending requests" | "... (level 2) ..." |

## Install (level 1)

Run by you, as root, on your machine (nothing in the repo runs it). First get the sha256 of the reviewed `authority/authority.py` (and, on OpenRC, of `contrib/openrc/collective-authority`) through a channel no agent controls: the pull request page, or `git show COMMIT:authority/authority.py | sha256sum` in a clone the agent cannot write. `sh scripts/authority/setup.sh --print-hashes` shows this checkout's hashes, which are only as trustworthy as the checkout. Then:

```sh
sudo sh scripts/authority/setup.sh --operator "$USER" --expect-sha256 HEX [--expect-openrc-sha256 HEX]
sh scripts/authority/setup.sh --operator "$USER" --expect-sha256 HEX --dry-run   # to see every step first
```

The script copies the files into a root-only staging directory, checks the copies against your hashes (any mismatch installs nothing), and installs only the checked copies: `authority.py` root-owned in `/usr/local/lib/collective-authority/`, `/var/lib/collective-auth` (0700), `/run/collective-auth` (the socket and the limits snapshot), `/etc/tmpfiles.d/collective-authority.conf` (remakes `/run/collective-auth` at boot), `/etc/collective/authority.json`, and on OpenRC `contrib/openrc/collective-authority`. It creates the system user `collective-auth` and records what it created in `/etc/collective/setup-created`. Nothing installed runs as root: its one check of the installed daemon runs as `collective-auth`, `python3 -I`, from `/`.

Without OpenRC, remake the socket directory after each boot if no tmpfiles implementation runs, then start the daemon however you start services, or in the foreground:

```sh
sudo install -d -o collective-auth -g collective-auth -m 0755 /run/collective-auth
cd / && sudo -u collective-auth /usr/bin/python3 -I /usr/local/lib/collective-authority/authority.py serve
```

From the moment the configuration exists, everything that needs a decision fails closed until the daemon answers. Stops still work.

### Enroll your phone

From a terminal no agent can reach (a separate login on a virtual console, or ssh from another machine), with OMP, the web UI and every agent stopped (a process running as you can read your terminal and its scrollback):

```sh
sudo -u collective-auth /usr/bin/python3 -I /usr/local/lib/collective-authority/authority.py enroll
```

It prints an `otpauth://` URI once. Add it to any TOTP app (SHA-1, 6 digits, 30 s; type the `secret=` value by hand if you have no QR tool), then clear the terminal (`clear; printf '\033[3J'`, and close a tmux/screen scrollback). Until you enroll, nothing can be approved.

Check: `brain authority status` shows `"level": 1` and `"seedEnrolled": true`.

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
| Sandbox off, unmetered drones, other repositories, harness source | `brain authority switch sandboxOff\|unmeteredDrones\|repositories\|harnessSource on`, code (and the setting in `borg-settings.json`) | — | — |
| Count a provider as subscription (no cost per token) | `brain authority providers-add NAME`, code | — | — |
| ... any switch off | `brain authority switch NAME off`, or the file; no code | same | — |
| See what is pending, decide, trustworthy view | `sudo -u collective-auth /usr/bin/python3 -I /usr/local/lib/collective-authority/authority.py pending`, `... decide REQ` from a terminal no agent can reach | | |

Before asking for the code, each interface prints the **daemon's own description** of the request (escaped: control and bidi characters appear as `\x1b`, `\u202e`), for example:

```
Authorization request 5644965b: APPROVE task b1 of mission swarm-x in /home/you/proj, for remote git push: only this command (digest sha256:07ee…): git push origin feature. This request expires at 2027-01-01T12:15:00+00:00; once approved it is valid for 24 h and can be used once.
```

The command shown is the one bound: the daemon computed its digest from those words. If the store had no whole command (cut at 500 characters, or withheld by the secret scanner), the text says **"ITS WORDS WERE NOT GIVEN TO THIS SERVICE"**: deny unless you know exactly which command it is. A resume or deploy over a stop lists exactly the stops it lifts, and the stops that stay.

At level 1 the program that prints this runs as you, and an agent running as you can alter it or draw text on your terminal that looks like it. When the stakes are high, read and decide in the trusted client as `collective-auth` from a terminal no agent can reach. A code is accepted once: if you get "this code was already used" and did not use it yourself, someone else did: look at `brain authority audit`.

## What the daemon checks

Protocol: one JSON line each way over the Unix socket named in the configuration; 64 KiB per request; 5 s to send it. Connections: 64 at once; root and `humanUids` can always use 16 of them; any other uid at most 8 at once. The daemon reads each peer's uid, pid and gid with `SO_PEERCRED`. Clients refuse a socket served by any uid but the configured daemon user's.

| Operation | Who | Checks |
|---|---|---|
| `request` | anyone | kind, ids, absolute workspace, labels, command, summary: **refused if any holds a control, bidi or other non-printing character** (a command may hold newlines and tabs); `sha256:` digest, which for a command the daemon computes itself and must match any given; at most 200 pending, 20 per uid, 60 new per uid per hour; an identical pending request (same text) is returned instead of a new one; request TTL ≤ 1 h (default 15 min), grant TTL ≤ 24 h, both shown |
| `decide` | at level 2 only `humanUids` and `collective-auth` itself (only root can act as it: the trusted client), never `agentUids` (refused before the code is looked at) | request pending and unexpired; audit chain intact; not frozen; not locked out; RFC 6238 code for the current step ±1, compared in constant time; that time step never used before; 5 wrong codes in a row lock decisions for 30 s doubling to 15 min; 20 wrong codes in all freeze them (a success does not reset this) |
| `consume` | anyone | an unspent, unexpired grant of that kind: approve → same mission, task, workspace, labels a subset, the same command digest when one was approved; resume → same mission; deploy-over-stop → same workspace. Spent here, once |
| `stop` | anyone | mission and/or workspace (never refused for its characters, escaped wherever shown); a repeated stop is not logged again; at most 2000 |
| `limits-lower`, `feature-off`, `extend-revoke` | anyone | only in the safe direction |
| `status`, `audit`, `verify`, `ping` | anyone | read-only |
| `reset-failures`, `repair-audit` | root only | see Failure and recovery |

Raised limits are kept as a ceiling: the limit the system's own code applies is the stricter of the settings file and the ceiling, so raising a limit by editing `borg-settings.json` is not honoured by it, and lowering it there still works. Security switches are off unless switched on here; the settings file can only make them stricter. Budget allowances count only as the daemon recorded them. **Usage is not kept here**: the ledger, a mission's recorded usage and its per-mission limits are in the operator-writable store, so budgets are not enforced against a same-uid agent (level 1), nor at level 2 while the store is agent-writable.

Every operation is a transaction: the audit rows are appended and synced, then the state is written atomically, and only then does the change count; on any failure nothing changes and the request is refused. The audit log (`/var/lib/collective-auth/audit.log`) is append-only and hash-chained: each line carries the sha256 of the line before; the state records the last one, so an edited, removed, cut-off or torn line is found by `brain authority verify` (or `authority.py verify` as `collective-auth`, offline). Refusals any peer can cause at will (refused consumes, refused decisions) are logged once per minute per uid and kind, with a count.

## Failure and recovery

- **Daemon down or unreachable**: everything that needs a decision is held; drones are refused provider calls; every switch counts as off. The Queen's own chat goes on within the limits the daemon last published (`/run/collective-auth/snapshot.json`, world-readable, written by `collective-auth`; a snapshot owned by anyone else is ignored), or within the settings file's limits when there is none. Stops still work locally. Start the daemon again.
- **A stop not recorded** (daemon busy or down): it is stopped locally, marked unconfirmed in the store, sent again at every check, and everything in that workspace is held until the daemon has it.
- **Configuration unsafe** (not root-owned, writable by others, a link, in a directory others can write): same as down, and the daemon refuses it too. Fix the file (`chown root:root`, `chmod 644`).
- **Phone lost**: from a terminal no agent can reach, `sudo -u collective-auth /usr/bin/python3 -I /usr/local/lib/collective-authority/authority.py enroll --force` and enroll the new phone. The old seed stops working at once. Stops keep holding through this.
- **Locked out after wrong codes**: wait (at most 15 minutes). **Frozen after 20 wrong codes in all**: `sudo /usr/bin/python3 -I /usr/local/lib/collective-authority/authority.py reset-failures` (root only; logged). At level 1 an agent can cause both on purpose; they show in the audit log as `decide-wrong-code` rows. Stopping needs no code, so neither locks you out of stopping.
- **Audit log broken** (the daemon refuses every decision and says so; stops still work): keep a copy, find out why (only `collective-auth` can write it, so root or the disk did it), then `sudo /usr/bin/python3 -I /usr/local/lib/collective-authority/authority.py repair-audit`: the broken log is kept aside as `audit.log.broken-TIME` with its sha256 recorded in the first row of a new chain.
- **Disk full**: a 1 MiB reserve lets a decision and a stop still be logged; other requests are refused until you free space (the reserve is then remade). The same applies once the log passes 64 MiB, until you archive it: stop the daemon, move `audit.log` aside as root, start the daemon (it then reports the chain broken: the log no longer holds its last entry) and run `repair-audit`, which starts a new chain.
- **Clock**: codes depend on the time; keep NTP running on both the machine and the phone (one step of drift is tolerated).

## Level 2: agents under their own user

Level 1 cannot contain a process that runs as you. Level 2 runs OMP, the web UI's missions and the harness as `collective-agent`, without your SSH keys, git credentials or terminal:

```sh
sudo sh scripts/authority/setup.sh --operator "$USER" --expect-sha256 HEX --level2
sudo -iu collective-agent git clone /path/to/your/proj ~collective-agent/work/proj   # the agent's own clone
sudo -iu collective-agent omp                                                         # or: unimatrix web
```

The configuration then lists your uid in `humanUids` and `collective-agent` in `agentUids`: the daemon refuses every decision from the agent user, code or not. You approve from your own account (`brain swarm approve`, the trusted client, or a web UI you run as yourself).

The conditions under which this contains the agent (threat model, level 2):

- **(a)** The Collective's install, the OMP extension and the authority client must not be writable by `collective-agent` (keep them owned by root or by you, not group-writable for `collective-work`).
- **(b)** Never run git or Python inside a directory the agent can write: review and take its work from your own checkout, `git -c core.fsmonitor= -c core.hooksPath=/dev/null fetch ~collective-agent/work/proj BRANCH`, then read the diff there. The setup no longer makes your workspaces group-writable, because a group-writable `.git` lets the agent plant hooks or config that run as you.
- **(c)** The mission store, settings and ledger: missions run as the agent and must write the store, so the setup cannot make it yours. Budgets and usage accounting are therefore not enforced against the agent at level 2 while the store is agent-writable; stops, approvals, resumes, limit ceilings and security switches are still the daemon's.

Trade-offs: a separate clone; pushes and deploys from your account or through a deploy key you give the agent on purpose; OMP's own login for that user. Whether to adopt it is your decision.

## Uninstall

```sh
sudo sh scripts/authority/setup.sh --uninstall          # keeps the audit log and seed (made root-owned)
sudo sh scripts/authority/setup.sh --uninstall --purge  # also removes them
```

Either removes the users, groups and group memberships the setup created (`/etc/collective/setup-created`). Removing `/etc/collective/authority.json` returns every client to level 0.
