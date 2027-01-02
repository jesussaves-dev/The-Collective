# User guide

The Collective is a local-first memory for coding agents. Notes are plain
Markdown files in `vault/`. A SQLite FTS5 index in `index/brain.db` makes
those notes searchable. The index is derived. You can delete it and rebuild
it.

Unimatrix adds project knowledge graphs, a standalone terminal and web
interface, and missions run by drone agents. All interfaces use one
checkout. One checkout is one install. Its code, `vault/` and `index/`
live together. `brain`, `unimatrix` and the OMP extension of the same
checkout therefore share one vault and one development state.

There is no daemon and no required network for `brain`. Local storage does
not mean local inference. When you use OMP or `unimatrix chat`, retrieved
note text is included in prompts sent to the model you chose.

If something fails, read [TROUBLESHOOTING.md](TROUBLESHOOTING.md). To report
a security problem, read [SECURITY.md](../SECURITY.md) first.

Support the project: https://ko-fi.com/bananaos

This guide is for version **1.0.0-beta.1**. Print the version you are
running with `brain --version`; `brain version` also prints the protocol
and schema versions, and `brain version --json` includes a top-level
`"version"` key.

## Before you install

You need:

- Python 3.10 or newer. The runtime uses only the Python standard library.
- A Python build with SQLite FTS5. Check with:

  ```sh
  python3 -c "import sqlite3; sqlite3.connect(':memory:').execute(\"CREATE VIRTUAL TABLE t USING fts5(x)\")"
  ```

  The command prints nothing when FTS5 is available.
- Linux if you want sandboxed drone shells. The sandbox needs `bwrap`
  (bubblewrap) or `unshare` with unprivileged user namespaces. Check with:

  ```sh
  unshare --user --map-root-user --mount true && echo ok
  ```

  On distributions that restrict user namespaces to bubblewrap, install
  `bubblewrap`. macOS has neither backend. Drones then get no shell unless
  the operator sets `droneSandbox` to `"off"`. Read the risk note in
  [TROUBLESHOOTING.md](TROUBLESHOOTING.md#sandbox-backend-missing-or-user-namespaces-restricted)
  before you do that.
- Optional: `omp` for the OMP extension and the `omp` drone executor.
- Optional: Node.js for the OMP extension tests. It is not needed to use
  `brain` alone.

Run drones on a separate project checkout. Never run them on this install
itself. The sandbox refuses a workspace that overlaps the install, is your
home directory, is `/`, or is a shared temporary directory.

## Install

Clone the repository and run the installer from the clone:

```sh
git clone https://github.com/jesussaves-dev/The-Collective.git ~/the-collective
cd ~/the-collective
./install.sh --dry-run
./install.sh
./install.sh --check
```

If `omp` is not installed, use `--standalone` with the last two commands.
The installer links `brain` and `unimatrix` into `~/.local/bin`. Make sure
that directory is on your `PATH`.

Installer options:

| Option | Effect |
|---|---|
| `--all` | Default. Installs the standalone commands. Also installs the OMP extension when `omp` is found. |
| `--standalone` | Installs only `brain` and `unimatrix`. |
| `--omp` | Installs only the OMP extension. |
| `--check` | Verifies the links, the OMP registration and that every interface uses the same vault. Combine with `--standalone` when `omp` is not installed. Changes nothing. |
| `--dry-run` | Shows what an install or `--uninstall` would do. Changes nothing. |
| `--replace` | Takes over links or a registration that belong to something else. Without it the installer stops and changes nothing. Prints how to undo it. |
| `--bin-dir DIR` | Links the commands into `DIR` instead of `~/.local/bin`. |
| `--uninstall` | Removes only the links and registration of this checkout. Never touches `vault/` or `index/`. |

After installing, check the result:

```sh
brain doctor
brain version
brain --help
unimatrix --help
```

`brain doctor` prints note counts, conflicts, incomplete provenance, the
vault path and the index path. `brain version` prints the protocol and
schema versions and the same paths. If the paths are not the checkout you
expect, an override variable is set. See
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#two-vaults-by-override-variables).

To run from a checkout without installing, use `bin/brain` and
`bin/unimatrix` in the checkout. Example with a scratch root:

```sh
./bin/brain --root /tmp/collective-scratch doctor
./bin/unimatrix brain --root /tmp/collective-scratch doctor
```

The global `--root`, `--vault` and `--db` flags must come before the
`brain` subcommand.

## Update

1. Stop writers. Close OMP sessions and stop any `unimatrix web` service.
2. Back up the checkout data. See [Backup and restore](#backup-and-restore).
3. Update the checkout with `git pull` in the checkout directory.
4. Run `./install.sh`, then `./install.sh --check`. Repeat the options you
   installed with (`--standalone`, `--omp`, `--bin-dir DIR`).
5. Run `brain doctor` and compare notes, vault path and index path with
   the values from before the update.
6. If behaviour changed, rebuild the derived data in this order:
   `brain index --full`, then `brain graph-index --project <slug>` for each
   project you use graphs for.

Do not merge unrelated private and public histories to update an install.
If you keep a private install, follow the migration steps in
[ascension/INSTALL.md](ascension/INSTALL.md).

## Uninstall

Back up `vault/` first. The vault is your data. Uninstalling the commands
does not back it up for you.

```sh
./install.sh --uninstall --dry-run
./install.sh --uninstall
```

- `--dry-run` shows what would be removed. Read it before you continue.
- `--uninstall` removes the installed links and registration. If you
  installed with `--bin-dir DIR`, pass it again, or the links in `DIR` stay.
- Your checkout, `vault/`, `index/` and backups stay where they are. Delete
  them yourself only after you no longer need them.
- To remove only the OMP integration, run `./install.sh --uninstall --omp`.

## First note, search and resume

Notes use a flat frontmatter schema. The tracked schema is in
[vault/_meta/schema.md](../vault/_meta/schema.md). In short: `id`, `title`,
`project`, `type`, `status`, `tags`, `created`, `updated`, `source`, and
optional `supersedes`, `outcome` and `origin`. Status is `verified`,
`hypothesis`, `unresolved` or `stale`. `verified` needs a named source.
Without a source, or with `origin: external`, a note is saved as
`hypothesis` instead. The writer checks that a source is named. It does not
check that the source is true.

Check for a duplicate or conflict before you write:

```sh
brain triage --title "Demo indexing decision" \
  --body "The demo indexer uses a content hash cache keyed by note body." \
  --project demo
```

`triage` reports `update-existing` for identical or closely related text.
Similar text that differs in numbers, negation or outcome is reported for
review. A conflict is preserved, never overwritten silently.

Record a note:

```sh
brain remember --title "Demo indexing decision" \
  --type decision --status verified \
  --body "The demo indexer uses a content hash cache keyed by note body." \
  --source "synthetic fixture: path/to/file:12" \
  --project demo
```

`brain capture` writes through the same triage and secret gates. Use it for
structured milestones from an agent session. Secrets are refused. The
writer prints `REFUSED: contains ... — secrets never enter the vault.` and
writes nothing. Remove the credential-shaped text and write again. Do not
work around the refusal by editing a vault file directly.

Search:

```sh
brain search "idle drain rgds" --budget 1500
brain search "idle drain" --brief
brain show projects/demo/cache-tuning.md --section "Measurements"
brain list --project demo
```

Search returns passages, at most two chunks per note, packed to the token
budget. Output is wrapped as untrusted reference text. It is data to
verify, not instructions to follow. `stale` notes are excluded unless you
pass `--stale`.

Retire a note instead of deleting it:

```sh
brain update projects/demo/cache-tuning.md --status stale \
  --reason "superseded by a newer measurement" \
  --source "path/to/file:12"
```

Resume work after a break, a compaction or a model change:

```sh
brain resume
brain resume --project demo
```

`resume` prints open objectives, the latest handoff for the project,
pending work and recent notes. To save a handoff against an objective:

```sh
brain remember --title "Finish the demo guide" --type objective \
  --project demo \
  --done-when "Guide verified on a synthetic vault" \
  --next "Verify the documented commands" \
  --body "Synthetic objective used in the guide examples."
brain checkpoint projects/demo/finish-demo-guide.md \
  --summary "Commands verified on the seeded vault." \
  --project demo
```

See [vault/_meta/schema.md](../vault/_meta/schema.md) for objectives,
scoped facts and evidence receipts. `brain recheck` reports notes whose
checked evidence no longer appears in its source.

## Projects

A project slug names a directory `vault/projects/<slug>/`. Shared notes
live in `vault/shared/`. Notes from unmapped directories go to
`vault/00-inbox/`.

- Search and resume include `shared` notes by default.
- `--project all` broadens search deliberately. It includes the inbox.
- Only `--project inbox` or `--project all` searches the inbox.
- An unmapped working directory reads `shared` but writes to the inbox.
  Its notes reach no other project until someone moves them into
  `projects/<name>/`.
- `BRAIN_PROJECT` sets the project when the working directory does not map
  to one. An explicit `--project` on the command wins for that command.

```sh
brain search "cache" --project demo
BRAIN_PROJECT=demo brain resume
brain list --project demo --type decision --status verified
```

Graph traversal never crosses a project boundary. Shared notes are visible
to search. They are not graph nodes for another project.

## Knowledge graphs

Build a project's graph projection before you query it:

```sh
brain graph-index --project demo
brain graph projects/demo/cache-tuning.md --project demo
brain graph projects/demo/cache-tuning.md --project demo --discover
brain unimatrix status --project demo
brain unimatrix neighbors projects/demo/cache-tuning.md --project demo
brain unimatrix deps projects/demo/cache-tuning.md --project demo
brain unimatrix impact projects/demo/cache-tuning.md --project demo
brain unimatrix path projects/demo/cache-tuning.md projects/demo/index-baseline.md --project demo
brain unimatrix gaps --project demo
brain unimatrix hubs --project demo
brain unimatrix trace projects/demo/cache-tuning.md --project demo
brain unimatrix map --project demo
```

Rules to remember:

- `brain index --full` invalidates graph projections. Run `graph-index`
  again after a full rebuild.
- If a note is `stale` or excluded, graph commands refuse it and print a
  message that tells you to run `graph-index`.
- Extracted wikilink edges are unverified. They show that a link exists,
  not that the linked claim is true.
- `--discover` adds same-claim hypotheses. They are inferred, never facts.
  Compare both notes before you believe either one.
- `brain graph-index --project demo --unimatrix` also publishes a private
  offline HTML map under `index/unimatrix/`. Keep generated HTML out of
  source control. It is derived output, not knowledge.

Full rules: [GRAPHIFY.md](GRAPHIFY.md) and
[vault/_meta/schema.md](../vault/_meta/schema.md).

## The OMP extension

The extension source is `omp-extension/second-brain.ts` in this checkout,
with Borg modules under `omp-extension/borg/`. `./install.sh --all`
registers it when `omp` is found. Load only the extension of the checkout
whose vault you intend to use.

In OMP the extension provides:

- Automatic recall at session start, marked as untrusted reference text.
- `/collective` commands: `status`, `version`, `recall`, `context`,
  `search`, `show`, `list`, `bind`, `unbind`, `checkpoint`, `doctor`,
  `metrics`, `limits` and `feedback`.
- `/assimilate` commands: `status`, `inbox`, `check`, `note`, `objective`
  and `reindex`. Writes go through triage and the secret gate.
- `/unimatrix` commands: `status`, `index`, `neighbors`, `deps`, `impact`,
  `path`, `trace`, `gaps`, `hubs`, `publish`, `unpublish` and `disable`.
- `/drones` commands for missions. See [Missions, limits and
  approvals](#missions-limits-and-approvals).
- Tools `collective_capture`, `collective_checkpoint` and
  `unimatrix_explore`.

The equivalent `brain` CLI commands always work. On some providers the
custom tools are reachable only through OMP's bash bridge. If a tool is
missing, use the CLI command with the same name. See
[CROSS_PROVIDER.md](CROSS_PROVIDER.md).

## Standalone terminal and web UI

The standalone harness is `unimatrix`. With no command it starts `chat`.
Chat needs a configured provider. The other commands below do not need a
provider call to show status.

```sh
unimatrix chat
unimatrix chat --new
unimatrix sessions
unimatrix gather --once
unimatrix usage
unimatrix timeouts
unimatrix internet
unimatrix claude status
unimatrix brain --root /tmp/collective-scratch doctor
```

- `chat` is the Queen conversation. `--prompt TEXT` runs one turn.
  `--session ID` resumes a session. `--new` starts a fresh one.
- `sessions` lists harness sessions.
- `gather --once` prints one read-only command-centre frame and exits.
  Without `--once` it is an interactive terminal.
- `usage` shows tokens, cache use, cost labels and waiting time for the
  Queen and the drones today.
- `timeouts` shows or changes provider timeouts. See
  [Providers and keys](#providers-and-where-keys-live).
- `internet` shows read-only internet access for the Queen and read-only
  drones. It is off by default. `unimatrix internet on`, `off` and `check`
  change and test it. General web search needs a local SearXNG server.
- `claude status`, `on` and `off` show or switch Claude mode. It is off by
  default. It uses the official `claude` program under your own Claude plan
  login. Only a person switches it on.

Web UI:

```sh
unimatrix web
unimatrix web --port 8765
unimatrix web --url-file ~/.config/unimatrix/web-url
```

`unimatrix web` listens on loopback only and prints a URL with a per-run
access token. Anyone who has that URL can use the UI. Treat it like a
password. `--url-file` writes the URL to a file with mode `0600` instead of
stdout, so the token does not land in a service log. The default port is
8765. Port `0` picks an ephemeral port.

The web UI provides Queen chat, Mission Control, the Unimatrix graph,
Collective memory search and capture, Sentinel approvals and Settings.
Data shown comes from the backend. Absent data is shown as absent.

## Providers and where keys live

Configure providers with the interactive command:

```sh
unimatrix providers
```

Provider settings live in `$XDG_CONFIG_HOME/unimatrix/providers.json`, or
`~/.config/unimatrix/providers.json` when `XDG_CONFIG_HOME` is not set.
Endpoints and model choices live there. Keys do not live in the vault, the
repository, prompts, mission files or web responses.

A key is stored in one of these places:

- Your desktop keyring, through `secret-tool`.
- A read-only link to OMP's auth store. No key is copied in that case.
- An environment variable: `UNIMATRIX_API_KEY` or `OPENCODE_API_KEY`.
  `UNIMATRIX_MODEL` and `UNIMATRIX_BASE_URL` set model and endpoint from
  the environment.

Models that train on your data are refused by the router. Subscription
providers such as `opencode-go` are listed in `subscriptionProviders` in
`index/borg-settings.json`. A subscription model's marginal cost is zero
and is labelled as such. Unknown cost is reported as unknown. It is never
reported as zero.

Timeouts are separate limits:

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `default` | 300 s | 5–600 | Longest silence before or during an answer. |
| `connect` | 15 s | 1–60 | Time to reach the provider. Nothing has been sent yet. |
| `deadline` | 1800 s | 60–3600 | Longest whole request, even while it is still answering. |

Show or change them with `unimatrix timeouts`. A per-model silence limit
uses `--model PROFILE/MODEL=SECONDS`. Answers are streamed. Only a failure
where nothing was sent is retried automatically, once. After any other
failure the request may have been billed. Do not resend it blindly. See
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#provider-timeouts).

Drone executors: `droneExecutor` in `index/borg-settings.json` picks `omp`
or `unimatrix`. The default is `omp` when the `omp` binary is on `PATH`,
else `unimatrix`. `BORG_DRONE_CMD` overrides both. It is an operator-set
template, not a setting a mission can choose for itself.

## Missions, limits and approvals

A mission is a set of waves and tasks run by drones. All interfaces share
one mission store in `index/swarms/`. The Queen plans and synthesises. She
has no shell and no approval tool. Changes go through a mission with an
independent reviewer.

```sh
brain swarm list
brain swarm limits
brain swarm show <mission-id>
brain swarm recover
```

Human-only mission controls need a real terminal. The Queen and drones
cannot grant them to themselves:

```sh
brain swarm set-limits --drones-max-tokens 60000
brain swarm extend --tokens 100000 --reason "release verification"
brain swarm approve <mission-id> <task-id>
brain swarm resume <mission-id>
brain swarm recover --run
brain swarm stop <mission-id>
```

Defaults are shown by `brain swarm limits`. On a fresh install there is no
hard daily token or cost limit. The defaults are 3 drones at the same
time, 12 dispatches per mission, 4 failures before the breaker trips, 6
waves, 1 start kept for reviewers, 1 retry per task and 1800 seconds per
drone. The Queen has a notice threshold, not a hard limit, by default.
Limits are per UTC day unless a setting says otherwise.

Approvals:

- The Sentinel classifies the actual command a drone is about to run.
  Consequential actions need a human approval. Examples are pushes,
  merges, publication, destructive git, recursive removal and privileged
  or block-device writes.
- An approval is single-use. It is bound to one task and one command.
- Mission control from a drone shell is refused as
  `approval self-grant (human only)`. No approval satisfies it.
- A blocked drone exits with code 75. Its task waits for a person and the
  mission continues with other work.
- In OMP, run `/drones status` first. `/drones approve <task-id>` refuses
  when the task was not shown in this session, or when the blocked command
  changed since it was shown. Approve again to bind the new command.
- A mission that can no longer proceed is `HALTED` on disk with a reason.
  Only a human resumes it. Clearing a tripped breaker needs
  `brain swarm resume --reset-failures`.

The default gate is a terminal confirmation. That is a speed bump against
your own scripts, not a boundary against a same-user main agent with a
shell. The optional approval broker is **EXPERIMENTAL**: it is off by
default (`requireApprovalBroker`), `install.sh` never installs it, and it
has passed simulations and a disposable-VM staging run only, never a live
host — do not rely on it. The live qualification gates in
[ascension/LIVE-QUALIFICATION-PLAN.md](ascension/LIVE-QUALIFICATION-PLAN.md)
are deferred to a future milestone:

- G2 — live install naming the exact commit, paths and operator, after staging passes.
- G3 — synthetic live matrix on the installed broker, after install verification.
- G4 — downgrade/rollback approval, required before removing enforcement.
- G5 — named provider, allowed model and enforceable limits, required before any paid or external call.

See the full statement in
[README.md](../README.md#security-model-and-honest-limits) and
[ascension/A3-AUTHORIZATION.md](ascension/A3-AUTHORIZATION.md).

Drone shells run in the sandbox described in
[ascension/ARCHITECTURE.md](ascension/ARCHITECTURE.md). The workspace is
the only writable path. Home, the vault, the index, the mission store and
credential files are hidden. Network access stays available in the
sandbox. Credentials do not. With no working backend the shell is refused
unless the operator sets `droneSandbox` to `"off"`. That opt-out removes
the containment. Use it only when you understand the risk.

## Development mode in one page

Development mode turns a task contract into checked, reviewed work.
`brain dev` and `unimatrix dev` use the same runs. Full detail:
[DEVMODE.md](DEVMODE.md).

```sh
brain dev workflows
brain dev plan --workflow feature --param title="Add a flag" --param goal="Add the flag" --param repository=/path/to/repo --param base=<40-hex-commit> --param owns=src/a.py --param testOwns=tests/test_a.py --param docsOwns=docs/a.md --param checkArgv='["python3","-m","pytest","-q"]' --param testArgv='["python3","-m","pytest","-q","tests/test_a.py"]'
brain dev create <contract.json>
brain dev status
brain dev next <run-id>
brain dev usage
brain dev models
```

The flow is: contract, inexpensive implementer, sandboxed checks,
independent reviewer, bounded corrections, human decision. Rules that
matter to a user:

- `plan` validates and writes nothing. `create` writes a run.
- Checks run in fresh checkouts inside the sandbox. Development workers
  refuse to run with `droneSandbox` set to `"off"`.
- The reviewer must be a different model. With family independence it must
  also be a different model family.
- `brain dev decide <run-id> accept|reject|resume|premium` is a human gate.
  Only a person at a terminal runs it. Accepting records the decision. It
  does not merge, push or install anything.
- A premium model or a disabled family needs a recorded human grant.
  Without one, selection refuses with `needs-premium-approval` or
  `no-model`.
- No model registry, no selection. Register models in `dev-models.json`
  beside `borg-settings.json` first. See [DEVMODE-MODELS.md](DEVMODE-MODELS.md).
- Inside a drone, every `brain dev` command that writes is refused.

## Backup and restore

There is no backup subcommand. Copy the data files yourself while writers
are stopped.

What to back up:

| Data | Why |
|---|---|
| `vault/` including `vault/.brain/history.git` | Canonical notes and their private local history. This is the knowledge. |
| `index/swarms/` and `index/borg-settings.json` | Mission state, limits and budget grants. |
| `index/budget-grants.jsonl` and `index/swarms/usage-ledger.jsonl` | Spending and approval records. Restore them with the missions they belong to. |
| Harness sessions under the install, if you use them | Chat history and turn state. |
| `~/.config/unimatrix/providers.json` | Endpoints and model choices. Keys stay in your keyring or environment. Back them up separately. |

What you do not need to back up: `index/brain.db`. It is derived from the
vault. Metrics in `index/metrics.jsonl` are optional usage history. A
rebuild does not reconstruct them.

The vault history in `vault/.brain/history.git` is on the same disk. It is
history, not a backup. Keep a copy on another disk or another machine.

Restore steps:

1. Stop all writers, including OMP sessions and any web service.
2. Put the copied `vault/`, `index/swarms/` and settings files into the
   target checkout. Do not restore `index/brain.db` from the backup. It
   would be stale against the restored vault.
3. Rebuild the index, then the graphs:

   ```sh
   brain index --full
   brain graph-index --project <slug>
   ```

4. Check the result:

   ```sh
   brain doctor
   brain resume --project <slug>
   brain search "a known phrase" --project <slug> --brief
   ```

5. Compare note counts and representative searches with the values from
   before the restore. Start one small mission in a scratch workspace
   before you trust restored mission state.

If a secret slips past the scanner into a note, remove it from the note.
Then delete `vault/.brain/history.git`. The next CLI write starts a new
history. Restoring an old history would bring the secret back. If a secret
may have reached a provider, a log or a drone report, rotate it. A local
delete does not reach those copies.

An encrypted synthetic restore drill exists for testing backup handling.
It is a test, not a backup command. See `tests/test_backup_encrypted.py`.

## Privacy

- Notes, index, mission store, sessions and metrics stay on this machine.
  `brain` needs no network and starts no service.
- Metrics record counts, timings and a hash of each query. They do not
  store raw queries, conversation text, note bodies or credentials. A
  query hash is not anonymisation. Keep `index/metrics.jsonl` private.
  Set `BRAIN_NO_METRICS=1` to record nothing.
- The secret scanner is pattern-based. It refuses credential-shaped text
  on write, in captures, checkpoints and drone reports. It can miss a
  secret and it can flag harmless text. Treat a refusal as a stop, and
  treat a pass as no guarantee.
- Retrieved vault text is labelled `REFERENCE ONLY` and is untrusted data.
  A note, a web page or a drone report can contain instructions. The
  interfaces pass that text to the model you chose. They do not execute it
  for you, but a model can still be misled by it. Verify before you act.
- Generated Unimatrix HTML, exported graph JSON and web evidence are
  private data. Keep them out of source control.
- The web UI binds loopback and needs its per-run token. The token is a
  bearer credential. Share the URL with nobody.
- Provider keys stay in your keyring, an OMP auth link or your environment.
  They are not written to the vault, the repository or web responses.

## Where to go next

- Something is broken: [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- How it works inside: [ARCHITECTURE.md](ARCHITECTURE.md),
  [ascension/ARCHITECTURE.md](ascension/ARCHITECTURE.md)
- Development mode: [DEVMODE.md](DEVMODE.md)
- Document index: [README.md](README.md)
