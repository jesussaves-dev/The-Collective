# Reversed test expectations — original vs revised behavior

Review artifact for the security candidate (`candidate/security-transfer-4069dd7`,
built from production `4069dd7` by the PATCH-MANIFEST series). Five existing
expectations changed on purpose. None was weakened to obtain a passing run:
each change is fail-closed or closes a classifier hole, and each is pinned by
a test asserting the *new* behavior. Original behavior is quoted from
production `4069dd7` (`git show 4069dd7:<path>`); revised behavior from the
candidate HEAD.

## 1. Name-only sibling drone (B-10)

- **Original (prod):** `tests/test_borg_commands.mjs` allowed an unidentified
  sibling drone to keep running while a cancelled drone finished; the guard
  keyed on agent naming.
- **Revised:** an unidentified sibling is refused (fail closed) while a
  cancelled drone finishes. If the host cannot name the drone, its tool
  calls are not trusted.
- **Justification:** a drone the Queen cannot identify is indistinguishable
  from an arbitrary subagent; trusting it by default lets an unapproved
  process act inside a guarded swarm.
- **Security implications:** strictly tighter. Availability cost: a host
  that fails to name drones loses guarded execution until naming works.
- **Evidence:** `tests/test_borg_commands.mjs` "name-only sibling";
  PATCH-MANIFEST item B-10.

## 2. `/new` does not leave the guard on (B-7)

- **Original (prod):** `tests/test_shared_store.mjs` "/new does not leave
  the guard on" asserted the stopped-mission guard switched off at `/new`.
- **Revised:** after `/new`, the guard stays on drones at work until the
  job reports or the drone timeout ends it.
- **Justification:** `/new` cancels a job in some hosts, but nothing proves
  it did; a live subagent may be that drone executing under no guard. The
  guard therefore drains (waits for report/timeout) instead of dropping.
- **Security implications:** closes a window where a still-running drone
  could execute unguarded. Cost: a cancelled-then-restarted session may
  refuse drone work until the old job drains or times out.
- **Evidence:** `tests/test_shared_store.mjs` "/new does not leave the
  guard on" (assertion inverted); PATCH-MANIFEST item B-7.

## 3. Budget-cap deploy message (A-1)

- **Original (prod):** at the budget cap, `deploy --new` replaced the
  stopped mission without requiring `--supersede`.
- **Revised:** deploy now says `--supersede` is required, because the
  mission it would replace has a builder whose work no auditor reviewed.
- **Justification:** silently displacing a mission with unaudited drone
  work destroys the review trail and can bury unreviewed changes.
- **Security implications:** integrity improvement (no silent displacement
  of unaudited work); no execution-surface change. Cost: one explicit flag
  for the operator.
- **Evidence:** `tests/test_borg_commands.mjs` budget-cap case;
  PATCH-MANIFEST item A-1.

## 4. Approval corpus verdicts

Source of truth for originals: production
`tests/fixtures/approval-corpus.json` (generated from prod `router.ts`).

| Case | Original (prod `4069dd7`) | Revised (candidate) |
|---|---|---|
| `find . -name x -exec rm {} \;` | `[]` (not gated) | `['destructive file/disk removal']` |
| `ssh host` | not gated (absent from corpus) | `['opaque code execution (unclassifiable command)']` |
| `bash -c 'echo $HOME'` | gated (over-broad) | `[]` (open) |
| `brain --root=$R search x` | not classified self-grant | `['approval self-grant (human only)']` |
| `python3 -c "import os; os.unlink('a')"` | not gated | `['opaque code execution (unclassifiable command)']` |

- **Justification:** `find -exec rm` and `ssh host <anything>` are
  destructive/remote execution the old classifier missed entirely.
  `brain --root=$R` with an unquoted expansion can point the store
  anywhere — a self-grant vector. Inline interpreter code cannot be read
  statically, so it is gated as unclassifiable rather than waved through.
  Conversely `bash -c 'echo $HOME'` only reads an environment variable;
  gating it was a false positive that trained operators to approve
  reflexively.
- **Security implications:** net tighter where it matters (execution and
  self-grant vectors) and looser only on a demonstrably read-only command.
  Corpus regeneration remains manual
  (`scripts/gen_approval_corpus.mjs` after reviewing every changed
  verdict), so no verdict changes silently.
- **Evidence:** `tests/fixtures/approval-corpus.json` (both revisions);
  `tests/test_sentinel_parity.py`.

## 5. Claude-mode e2e tests use HTTPS on 127.0.0.2

- **Original (prod):** the two e2e tests in `tests/test_claude_mode.py` set
  `UNIMATRIX_BASE_URL` to the fake provider's plain loopback URL
  (`fake.base_url`, http on 127.0.0.1).
- **Revised:** the fake provider binds 127.0.0.2 over HTTPS (self-signed,
  generated per-test), because a loopback base URL now marks a
  *rehearsal* — and Claude mode is refused in rehearsals.
- **Justification:** a rehearsal must never spend the operator's Claude
  plan; treating loopback HTTP as a rehearsal is the guard. The test
  needed a non-rehearsal shape (non-loopback-classified address + TLS) to
  exercise the real path.
- **Security implications:** production behavior is stricter (rehearsals
  cannot reach Claude mode). Test-only change widens nothing in
  production; the skip guard (`127.0.0.2 is not an address of this
  machine`) keeps it portable.
- **Evidence:** `tests/test_claude_mode.py` `fake_provider` fixture;
  rehearsal refusal in `harness/claude_mode.py`.

## Reviewer checklist

- [ ] Confirm each original above against `git show 4069dd7:<path>`.
- [ ] Confirm no assertion was deleted in the touched test files
      (`git diff 4069dd7..HEAD -- tests/` — setup changes only, per
      PATCH-MANIFEST).
- [ ] Confirm item 4 corpus diffs match the table (run
      `scripts/gen_approval_corpus.mjs` in a scratch copy and diff).
