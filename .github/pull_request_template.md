## What changed

One purpose per pull request. State behaviour changes plainly.

## Verification

- [ ] Narrowest relevant suite run. Name it and paste the result summary.
- [ ] Full suites run before merge, or the reason they were not is stated below.
- [ ] Documented commands were run against a synthetic root.
- [ ] New tests use synthetic fixtures only. No real vault, provider or network.

Evidence is labelled by source: reading the code, a host test, a
simulation, or real hardware. Only real hardware counts as hardware
validation.

Suites I ran:

Suites I did not run, and why:

## Rules check

- [ ] No new runtime dependency, or owner approval is recorded.
- [ ] No vault data, index, metrics, session files, credentials or absolute home paths added.
- [ ] Secret-shaped test strings are built by concatenation from synthetic parts.
- [ ] Documentation updated in the same pull request, if behaviour or commands changed.
- [ ] No claim of savings, adoption, CI status or security certification.

## Security-sensitive areas

Tick any area this pull request touches. One tick means a security review
is required before merge. See [SECURITY.md](../SECURITY.md).

- [ ] Sentinel classifier or approval binding
- [ ] Sandbox or workspace path checks
- [ ] Approval broker or ticket verification
- [ ] Budgets, usage ledger or mission store
- [ ] Provider credentials, discovery, timeouts or retries
- [ ] Web UI server routes, token or session handling
- [ ] Secret scanner, vault writes, triage or evidence receipts
- [ ] Internet access or cross-repository reads

## Not verified

What remains unverified, blocked or needing a decision:
