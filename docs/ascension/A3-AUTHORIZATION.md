# A-3: a real human authorization boundary for privileged gates

Status: implemented, tested with simulations and in one staging run in a
disposable virtual machine (2027-01-01, commit `d3b00bd`: the runbook's test
matrix, eight simultaneous spends of one ticket, and a rollback). A live
privileged install (below) is still required before this can be called
qualified on real hardware.

## The problem (A-3)

`brain swarm approve`, `resume`, `recover --run`, and turning Claude mode
on were gated by `isatty()` plus a typed confirmation. That binds
nothing against the actual threat: the OMP main agent holds an
unsandboxed shell as the operator's user. It can satisfy `isatty()` with
a pty (`script -qc ...`), echo the confirmation, or edit the swarm store
JSON directly. A same-user TTY check is a speed bump for the operator's
own scripts, not an authorization boundary.

## The broker (`harness/approval_broker.py`)

A small separate process, meant to run **privileged** (root, via a
sudoers-scoped entry point:
one entry without arguments, one with the single argument `consume`; literal text in
`LIVE-QUALIFICATION-PLAN.md` §5):

- holds an HMAC key (`BORG_APPROVAL_KEY`, mode 0600, owned by the broker
  user; the broker refuses a group/world-readable key);
- holds an append-only ticket ledger the operator's uid cannot write
  (path from the broker's own root-owned environment only — never from
  the request payload; opened `O_NOFOLLOW` after owner/mode checks);
- shows the exact action (approve/resume/recover-run/claude-on, swarm,
  task, bound digest) on `/dev/tty`;
- requires the approver to type back a one-time code printed on the tty
  **and** their passphrase, verified against `/etc/shadow` (root only);
- issues a single-use ticket: HMAC-signed canonical payload
  (action/swarm/task/digest, nonce, 120 s expiry), appended to the
  ledger (nonce + sha256 of the whole ticket, fsynced) before printing.

`brain.py` verifies a presented ticket against the broker ledger,
the binding, expiry, and a spent-nonce ledger (`verify_approval_ticket`,
spending under an exclusive flock). The ledger must be root-owned,
not group/world-writable, and outside the operator-writable swarm
store (default `/var/lib/borg/approval-tickets.jsonl`), or verification
refuses. A settings file that exists but cannot be read or parsed
counts as broker-required (fail closed, never silently disarmed).
Gates wired behind the `requireApprovalBroker` setting (default off =
legacy TTY behavior; `BORG_REQUIRE_APPROVAL_BROKER=1` also enables):

- `queen_approve` (CLI `brain swarm approve`; ticket action `approve`,
  bound to the blocked-command digest or, for label-only, the reasons;
  `repo:` read grants are gated the same way, bound to `repo:<name>`);
  on success the task records `approvalTicketSha`, and the execution
  boundary (`queen_consume_approval` / OMP `consumeMatchingApproval`)
  only spends a broker-mode approval whose ledger entry matches that
  sha bound to (approve, swarm, task, digest) and is unexpired — a
  same-uid store edit that sets `approved:true`, or copies another
  task's ticket sha, spends nothing. OMP `/drones approve` and
  `/drones recover` refuse outright in broker mode (CLI/broker only);
- `queen_resume` (action `resume`, bound to `reset-failures:0|1` so a
  plain-resume ticket cannot clear a tripped breaker);
- CLI `recover --run` (action `recover-run`, spent per mission);
- `claude_set(on)` (action `claude-on`; turning off never needs one),
  including the `unimatrix claude on` CLI path.

The CLI obtains tickets from `BORG_APPROVAL_TICKET` (JSON) or by running
`BORG_APPROVAL_BROKER_CMD` (production: the sudoers-scoped broker) with
the payload on stdin; the broker prompts on `/dev/tty` and prints the
ticket on stdout.

Residuals, honestly: the spent-nonce ledger is operator-writable, so a
same-uid attacker who truncates it could replay a ticket inside its
120 s life; and within that life, resetting a consumed task's
`approvedConsumed` flag in the store re-spends the same bound approval
for the same task/digest. Forgery and cross-task/cross-action reuse
are closed (ledger + key are outside operator reach; the boundary
checks the binding, not a bare hash); replay is bounded by expiry.
Fully closing replay needs the broker (root daemon) to also own
consumption. Broker test hooks (stdin prompts, env passphrase hash,
fixed nonce) are refused when the broker runs as root, the HMAC key
must be a broker-owned 0600 regular file, and no environment variable
disables the ledger trust checks in the (unprivileged) verifier.
Note the remaining settings caveat: `borg-settings.json` is
operator-writable, so a same-uid attacker can write
`requireApprovalBroker: false`; pin `BORG_REQUIRE_APPROVAL_BROKER=1`
in the launcher environment (or root-owned config) for live use.

## Approval scope tightening (same change set)

- `sentinel_approval_covers` / TS `approvalCovers`: a label-only approval
  (no blocked command recorded) covers **only** when the approval was
  explicitly recorded as `approvalScope: "pre-run"` by a caller that
  showed the human the reasons (`queen_approve(pre_run=True)`, the web
  UI approve path, OMP `/drones approve`). Approvals with a shown
  command record `approvalScope: "shown-command"` and cover exactly
  that command's digest. Legacy approvals with neither no longer cover
  anything (fail-closed; the human re-approves).
- OMP `/drones approve` refuses when `/drones status` has not shown the
  task in this session (`seen === undefined`), and refuses when the
  blocked command changed since it was shown.

## Digest whitespace (same change set)

`sentinel_normalize_command` / `normalizeApprovedCommand` collapsed
whitespace runs **inside quotes**, so `rm -rf "build dir"` and
`rm -rf "build  dir"` had the same digest: an approval could be spent
on a different command than the one shown. Normalization is now
quote-aware (single quotes verbatim; double quotes verbatim with
backslash escaping; runs collapse only outside quotes), identical in
Python and TS, with parity tests. **Migration:** digests recorded
before this change will not match; approvals fail closed and the human
approves again after seeing the command.

## Reversed test expectations (from PATCH-MANIFEST, confirmed)

These existing expectations changed on purpose in the transferred
series; each is a fail-closed or correctness improvement, not a
regression. Confirm at review:

1. `test_borg_commands.mjs` "name-only sibling": an unidentified sibling
   drone is refused while a cancelled drone finishes (B-10 fail-closed:
   if the host cannot name the drone, its tool calls are not trusted).
2. `test_shared_store.mjs` "/new does not leave the guard on": after
   `/new`, the stopped-mission guard now stays on drones at work until
   the job reports or the drone timeout ends it (B-7: `/new` cancels a
   job in some hosts, but nothing proves it did; a subagent may be that
   drone, so the guard drains instead of dropping).
3. `test_borg_commands.mjs` budget-cap deploy now says `--supersede`:
   the mission it would replace has a builder whose work no auditor
   reviewed (A-1: unaudited work must not be silently displaced).
4. Approval corpus: `find . -name x -exec rm {} \;` and `ssh host` are
   now gated (destructive/remote execution the classifier previously
   missed); `bash -c 'echo $HOME'` is open again (reading an env var in
   a subshell, previously over-gated); `brain --root=$R search x` is a
   self-grant (unquoted expansion can point the store anywhere);
   `python3 -c "import os; os.unlink('a')"` is unclassifiable (inline
   interpreter code the gate cannot read statically).
5. `test_claude_mode.py`: two e2e tests use HTTPS on 127.0.0.2 because
   a loopback base URL now marks a rehearsal, in which Claude mode is
   refused (a rehearsal must never spend the operator's Claude plan).

## Broker-owned consumption (single-use at the trust boundary)

Spending is authoritative in the broker, not in operator-writable
state. At the execution boundary (`queen_consume_approval` /
`consumeMatchingApproval`), when broker mode is on, the boundary must
also call `approval_broker.py consume` with
`{sha, action, swarm, task, digest}`. The broker re-verifies the
binding and expiry against its own ledger entry, then atomically
creates a marker file (`O_CREAT|O_EXCL`, 0600) in the broker-owned
consumed directory (`/var/lib/borg/approval-consumed`, root 0700),
keyed by the ledger nonce. Marker creation is the commit point: a
second submission, a store rollback (`approvedConsumed` reset), or
truncation of the local spent ledger (retained as a secondary,
approve-time record) cannot un-consume; an interruption after marker
creation counts as consumed (fail closed); an expired entry is refused
and can never become valid. The unprivileged caller can only burn
tickets, never mint them. Concurrent submissions are serialized by
`O_EXCL` (exactly one wins). Covered in
`tests/test_approval_broker.py`: repeated submission, cross-task,
expired, truncation+rollback, 8-way concurrency, pre-created marker.

One-shot gates with no later execution boundary (`resume`,
`recover --run`, `claude-on`) spend at the broker during verification
(`spend_at_broker=True`), so truncating the local spent ledger cannot
replay them either. Accepted tradeoff: `consume` needs no passphrase,
so any local user who can invoke the sudoers-scoped broker can burn
(but never mint) a ticket — availability only, bounded by re-approval.

Enforcement precedence is env pin > trusted root-owned config
(`/etc/collective/approval-broker.json`, readable only when file and
parent are root-owned and not group/world-writable; an untrusted or
corrupt existing root config fails closed) > operator settings
(enable-only: `borg-settings.json` can turn the broker on, never off
against a root/env requirement).
Only a literal `false` turns the requirement off: a trusted root config
that omits or misspells `requireApprovalBroker`, or gives it any other
value, requires the broker; in operator settings a missing key leaves it
off and any value other than `false` turns it on. `brain.py` and the OMP
extension read both files by this rule (shared vectors:
`tests/fixtures/broker-policy.json`). `recover --run` exits 3 with
`refused: true` when any recovered mission was refused its ticket; a
refused mission stays interrupted and can be recovered again. A ticket
that is not a JSON object is a refusal, not an absent ticket. A settings
path that exists but cannot be read, including a dangling or looping
link, requires the broker.

A mission whose runner ended before it did (crash, shutdown, reboot) is
*interrupted*: the store holds its `parked` marker or the record of a
runner that no longer exists. `queen_run` and `queen_dispatch` refuse it,
whichever front end calls them, and so does the OMP spawn gate. Two acts
clear it: `queen_run(restart=True)`, which a caller sets only for a
person's act (`recover --run` at a terminal, the web UI's start button,
or the operator's standing `autoResumeMissions: true`) and which spends a
`recover-run` ticket itself where the broker is required; and a resume
(`brain swarm resume`, the web UI, `/drones recover`), with its own
ticket there. In broker mode the web UI cannot restart a mission and
`autoResumeMissions` is ignored. `brain swarm recover` without `--run`
only cleans up and lists.

Not covered: a drone started by a single `brain swarm dispatch` whose
process dies leaves no runner record, so its task may be dispatched again
without a person; and a program may deploy a new mission over an
interrupted one, as over any other active one (a stopped or halted one it
may not). Either way each gated task needs its own approval.

The broker executable itself
(`brokerCmd` in the root config) is pinned the same way: when a root
config is present, `BORG_APPROVAL_BROKER_CMD` from the process
environment is ignored for both issue and consume, so a fake consume
helper injected via env cannot attest consumption (independent
re-review Finding A). The env command is trusted only when no root
config exists (simulated/manual deployments). Residual: a
settings-only deployment (broker required via `borg-settings.json`
with no root config) still trusts the env broker command for
consumption, so a fake env helper can replay a spent ticket within
its TTL there. Broker-required deployments must therefore install
the root config (as the live plan does); settings-only mode is for
manual/simulated use.

## Qualification status and live-install requirements

Tested here (simulated): broker subprocess issue/refusal paths,
forged/expired/wrong-binding/spent ticket rejection, broker-owned
consumption (above), `queen_approve` and `claude_set` ticket
enforcement, digest parity Python↔TS.
`tests/test_approval_broker.py` is labelled simulated: it uses a temp
key, `BORG_APPROVAL_PASSPHRASE_HASH`, and stdin prompts.

Before claiming live qualification, an operator must install and prove
the procedure in `docs/ascension/LIVE-QUALIFICATION-PLAN.md`
(reversible install + rollback + live test matrix + token-bounded
provider workload; not yet performed):

1. root-owned broker key (0600), append-only ledger and consumed-marker
   directory outside the swarm store, sudoers-scoped broker entry
   (issue and consume forms, no wildcards), approver passphrase in
   `/etc/shadow`;
2. `requireApprovalBroker: true` in the root config (with the env pin
   as belt-and-braces) and `brokerCmd` in that same root
   config naming the scoped entry (`BORG_APPROVAL_BROKER_CMD` is ignored
   while a root config exists), on a real terminal (Artix/OpenRC host);
3. one live approve/resume/claude-on flow through the broker, a
   forged-ticket refusal, and a replay-after-rollback refusal, on
   that host.

Until then: same-uid forgery and replay are closed by construction
and by simulated tests; the TTY-only path remains available by
default and is documented as the weaker mode it is. The five reversed
test expectations are itemized in
`docs/ascension/TEST-EXPECTATIONS-REVIEW.md`.
