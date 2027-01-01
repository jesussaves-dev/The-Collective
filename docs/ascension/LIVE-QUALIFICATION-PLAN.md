# Live qualification plan — authorization broker (Artix/OpenRC)

Status: **plan only. Nothing in this document has been installed.**
Privileged components and sudoers changes require explicit owner
approval. All candidate evidence so far is simulated
(`tests/test_approval_broker.py` uses a temp key and stdin prompts).

Scope: the A-3 broker (`harness/approval_broker.py`) with broker-owned
single-use consumption (`consume` mode), the root-owned enforcement
config (`/etc/collective/approval-broker.json`), and the execution
boundaries in `brain/brain.py` (`queen_consume_approval`) and
`omp-extension/borg/drones.ts` (`consumeMatchingApproval`).

## Design invariants the install must preserve

1. The broker is an **on-demand subprocess**, not a daemon. No OpenRC
   service is added; there is nothing to start, stop, or supervise.
2. Paths (key, ledger, consumed-marker dir) are resolved by the broker
   from its environment or the root-owned config — never from the
   caller's payload. Under `sudo` the environment is stripped, so the
   root config is the operative source.
3. The caller can only *burn* tickets (`consume`), never mint them.
   Consumption markers live in a root-owned 0700 directory; the
   operator-writable swarm store cannot restore, replay, or extend a
   spent ticket.
4. Enforcement precedence: launcher env pin
   (`BORG_REQUIRE_APPROVAL_BROKER=1`) > trusted root config >
   operator settings (enable-only). Removing the root config and the
   env pin returns to today's TTY-only behavior — that is the rollback.

## Installation procedure (requires owner approval)

Artix/OpenRC host; operator user `<op>`; candidate tree checked out at
the approved commit. All commands run as root unless noted.

```sh
# 1. Deploy the broker at a fixed root-owned path
install -d -o root -g root -m 0755 /usr/lib/collective/harness
install -o root -g root -m 0755 harness/approval_broker.py \
  /usr/lib/collective/harness/approval_broker.py

# 2. Root-owned state (ledger readable by the operator uid for
#    brain.py/TS membership checks; key and markers root-only)
install -d -o root -g root -m 0755 /etc/collective
install -d -o root -g root -m 0755 /var/lib/borg
install -d -o root -g root -m 0700 /var/lib/borg/approval-consumed
umask 077; openssl rand -hex 32 > /etc/collective/approval.key
chmod 0600 /etc/collective/approval.key
touch /var/lib/borg/approval-tickets.jsonl
chmod 0644 /var/lib/borg/approval-tickets.jsonl

# 3. Root config: authoritative enforcement switch + broker paths
cat > /etc/collective/approval-broker.json <<'EOF'
{"key": "/etc/collective/approval.key",
 "ledger": "/var/lib/borg/approval-tickets.jsonl",
 "consumedDir": "/var/lib/borg/approval-consumed",
 "brokerCmd": "sudo -n /usr/lib/collective/harness/approval_broker.py",
 "requireApprovalBroker": true}
EOF
chmod 0644 /etc/collective/approval-broker.json

# 4. Sudoers: exactly the broker, issue and consume forms. No wildcards.
cat > /etc/sudoers.d/collective-broker <<EOF
<op> ALL=(root) NOPASSWD: /usr/lib/collective/harness/approval_broker.py, /usr/lib/collective/harness/approval_broker.py consume
EOF
chmod 0440 /etc/sudoers.d/collective-broker
visudo -c
```

Launcher environment for both the standalone CLI and OMP processes:

```sh
export BORG_REQUIRE_APPROVAL_BROKER=1
```
(`brokerCmd` in the root config is authoritative for both issue and
consume; do not set `BORG_APPROVAL_BROKER_CMD` in the live install —
when a root config is present the verifiers ignore the env override,
so a fake consume helper injected via env cannot attest consumption.)

The approver passphrase is the operator's existing account password,
verified by the root broker against `/etc/shadow` (libcrypt). No new
credential is created. Claude coding mode stays disabled by default
(it is a broker-gated `claude-on` action, unchanged).

## Rollback procedure

Reversible at every step; the mission store is never modified.

```sh
# 0. Preserve evidence first (optional but recommended)
tar czf /root/collective-broker-backup-$(date +%F).tar.gz \
  /etc/collective /var/lib/borg /usr/lib/collective
chmod 0600 /root/collective-broker-backup-*.tar.gz

# 1. Remove the privilege grant
rm /etc/sudoers.d/collective-broker; visudo -c

# 2. Remove enforcement (root config gone + env pins unset = TTY-only mode)
rm -rf /etc/collective
unset BORG_REQUIRE_APPROVAL_BROKER BORG_APPROVAL_BROKER_CMD

# 3. Remove state and deployed code
rm -rf /var/lib/borg /usr/lib/collective
```

Verify after rollback: `brain swarm status` works, and a gated task can
be approved through the pre-existing TTY-only path (broker mode off).
Re-installing from the backup tar restores the exact prior state.

## Live test matrix (real terminal, after install)

Run in order; each step must pass before the next. Record transcripts.

1. **Issue refusal:** wrong passphrase, then wrong code → broker exits 3,
   no ledger line appended (`wc -l /var/lib/borg/approval-tickets.jsonl`
   unchanged).
2. **Issue + approve:** `brain swarm approve` on a gated task → broker
   prompt on `/dev/tty`, type code + passphrase → ticket recorded,
   task `approved=true` with `approvalTicketSha`.
3. **Boundary spend:** drone executes once; marker file appears in
   `/var/lib/borg/approval-consumed/`; ledger entry unchanged.
4. **Replay refusal:** reset `approvedConsumed=false` in the store JSON
   → execution refused (marker exists). Truncate the operator-side spent
   ledger if present → still refused.
5. **Forged ticket:** overwrite `approvalTicketSha` with a fabricated
   sha in the store → boundary refuses (no ledger entry).
6. **Expiry:** issue a ticket, wait 121 s, attempt spend → refused
   expired; the approval stays unspent and the human re-approves.
7. **Cross-process interop (standalone → OMP):** approve via standalone
   CLI, then let an OMP drone spend it (`consumeMatchingApproval` →
   broker `consume` as root). Marker path identical.
8. **Cross-process interop (OMP → standalone):** in OMP with broker mode
   on, `/drones approve` refuses and directs to `brain swarm approve`;
   the standalone Queen then spends the approval.
9. **Non-bypassable enforcement:** fresh OMP process *without*
   `BORG_REQUIRE_APPROVAL_BROKER` in env → root config still requires
   the broker (direct approval refused). Fresh process with root config
   temporarily moved aside and operator settings `false` → broker off
   (documented rollback state; restore immediately).
10. **Alternate CLI:** `brain swarm resume`, `recover --run`, and
    `claude_set(on)` each require their bound broker tickets; a ticket
    for one action does not satisfy another.

## Minimal live-provider workload (token-bounded)

Purpose: prove one end-to-end gated execution against a real provider
without burning quota.

1. First rehearse the identical mission against the fake provider
   (existing suites) — must pass before any live call.
2. One mission, two waves: one read-only scout task (no approval), one
   builder task gated on a single destructive-class command.
3. Cheapest available model (`:low` reasoning), `maxTokens` cap 20k,
   cost cap $0.50 for the mission. Expect ≤ 3 provider calls total.
4. Approve the gated task through the live broker (step 2 above);
   observe exactly one execution and one consumption marker.
5. Stop the mission; confirm no further dispatches.

## Explicit non-goals / not yet proven

- No live install, sudoers change, or root path has been created in the
  cycles that produced this plan.
- Loopback/fake-provider evidence does not qualify bwrap backend,
  real-browser, or hardware paths.
- Broker runs as root via sudoers-scoped invocation only; there is no
  broker daemon and no new network surface.
