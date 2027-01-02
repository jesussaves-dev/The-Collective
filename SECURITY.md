# Security policy

## Supported version

This project is in public beta. This release is version **1.0.0-beta.1**;
only this release is supported. Fixes land in the current beta. Older
commits, historical snapshot documents and candidate branches are not
supported versions. There is no separate long-term support branch.

Print the version you are running with `brain --version`. `brain version`
also prints the protocol and schema versions, and `brain version --json`
includes a top-level `"version"` key. Tell us the version and the exact
commit you tested, and add the output of `brain doctor` with vault paths
removed.

## Reporting a vulnerability

Report vulnerabilities privately through GitHub private vulnerability
reporting:

https://github.com/jesussaves-dev/The-Collective/security/advisories/new

Do not open a public issue for a vulnerability. Do not put an exploit, a
working credential, vault contents or provider keys in any report.

Include, when you can:

- The commit or release you tested.
- A minimal reproduction: commands, configuration and observed output.
- The impact you observed. State facts. Do not claim access you did not
  demonstrate.
- Redacted logs. Remove note bodies, tokens, URLs with access tokens and
  absolute home paths before you paste anything.

A maintainer will reply on the private advisory. There is no promised
response time and no service level agreement. Reports are handled on a
best-effort basis. A fix is released when one is ready and verified.

## Threat model in short

The Collective is a local-first tool for one operator on one machine.

- The vault, index, mission store and sessions are files owned by the
  operator. Anyone who can read those files as the operator already has
  the data. The local vault history is a private Git repository with no
  remote.
- Retrieved vault text, web pages and drone output are untrusted
  reference data. They are passed to a model as data, not executed as
  instructions. A model can still be misled by them. Verify before acting.
- Drones are the untrusted workers. Their shell commands are classified by
  the Sentinel and run in a namespace sandbox. The workspace is the only
  writable path. Home, the vault, the index, the mission store and
  credential files are hidden. Network access stays available in the
  sandbox. Credentials do not.
- The Sentinel is a check on command text, not a boundary. It cannot know
  every way to change a file, and it cannot always tell a file from a branch.
  It does not stop a local `git rebase`, `git commit --amend` or `git pull`:
  git keeps the earlier commits in the reflog, and publishing them needs a
  push, which is stopped. The sandbox is the boundary: a drone can damage
  its workspace, so keep work you care about committed.
- The standalone Queen has structured tools and no shell. She has no
  approval tool. Changes go through missions with an independent reviewer.
- The web UI binds loopback and needs a per-run token. The token in the
  URL is a bearer credential. Anyone with the URL has the UI.
- Provider keys stay in the operating system keyring, a read-only OMP auth
  link, or environment variables. They are not written to the vault, the
  repository, prompts, mission files or web responses.
- Models that train on submitted data are refused by the router. A
  provider still sees the prompts you send it, including retrieved note
  text. Local storage is not local inference.

## Known limits

Read these before you rely on a boundary:

- The secret scanner is pattern-based. It refuses credential-shaped text
  on write. It can miss a secret and it can flag harmless text. A pass is
  no guarantee. A secret that enters a note can persist in
  `vault/.brain/history.git` until that history is deleted and recreated.
  Rotate any credential that may have been exposed.
- The default approval gate is a terminal confirmation. It binds an
  operator's own scripts. It is not a boundary against a same-user OMP main
  agent, which holds an unsandboxed shell as the operator. That agent can
  satisfy a terminal check with a pty or edit the mission store directly.
  The **EXPERIMENTAL** approval broker is off by default
  (`requireApprovalBroker`), `install.sh` never installs it, and it has
  passed simulations and a disposable-VM staging run only, never a live
  host; live qualification gates G2–G5 in
  [docs/ascension/LIVE-QUALIFICATION-PLAN.md](docs/ascension/LIVE-QUALIFICATION-PLAN.md)
  are deferred to a future milestone, so do not rely on it. See the full
  statement in
  [README.md](README.md#security-model-and-honest-limits).
- The sandbox opt-out `droneSandbox: "off"` removes containment. A drone
  then runs unconfined as the operator. Development mode refuses to run
  workers in that mode.
- Claude mode is not inside the drone sandbox. It is confined by its own
  permission rules, a git guard and output checks. See
  [docs/ascension/ARCHITECTURE.md](docs/ascension/ARCHITECTURE.md).
- A sandboxed drone shell keeps network access, for dependency installs.
  A drone with a shell can send data out through the network
  even though credentials are hidden. Treat drone network results as
  untrusted and review consequential actions.
- Metrics store query hashes and counts, not raw text. A query hash is not
  anonymisation. Keep `index/metrics.jsonl` private.
- Generated Unimatrix HTML and exported graph JSON contain note titles,
  paths and link structure. They are private derived data. Keep them out
  of source control.

## Out of scope

- Vulnerabilities in Obsidian, OMP itself, a model provider, bubblewrap,
  util-linux or any other upstream program. Report those to that project.
  A report that shows this code mishandling their output is in scope.
- Attacks that already require write access to the operator account, the
  vault or the mission store, except where this code claims a boundary
  against that access and the boundary fails.
- Denial of service against your own machine by your own commands.
- Social engineering, phishing and physical access.

## Public reports

For non-security bugs, use the issue forms. Never paste vault contents,
note bodies, provider keys, access tokens or unredacted logs into an
issue. See [CONTRIBUTING.md](CONTRIBUTING.md) for test and fixture rules.

Support the project: https://ko-fi.com/bananaos
