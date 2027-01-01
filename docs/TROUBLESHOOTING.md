# Troubleshooting

Each entry gives a symptom, the cause and the fix. Messages in quotes are
printed by the code in this checkout. Check which checkout produced the
message before you change anything. One checkout is one install.

## Command not found: `brain` or `unimatrix`

- Symptom: the shell prints `command not found`, or runs an old command
  from another checkout.
- Cause: `~/.local/bin` is not on your `PATH`, or another checkout comes
  first on `PATH`.
- Fix:
  1. Add the bin directory to `PATH` for the session, for example
     `export PATH="$HOME/.local/bin:$PATH"`.
  2. Or install with `./install.sh --bin-dir DIR` using a directory that
     is already on your `PATH`.
  3. Or run `./bin/brain` and `./bin/unimatrix` from the checkout.
  4. Run `which brain` and `brain doctor`. The doctor output prints the
     vault and index paths. Confirm they belong to the checkout you mean.

## No python3 in the system directories

- Symptom: `brain: no python3 in the system directories (set BORG_PYTHON
  to an absolute path)` and exit code 126. `borg-sandbox` prints a similar
  message.
- Cause: the wrappers look for Python in fixed system directories, not on
  `PATH`. This stops a drone workspace from planting a fake `python3`.
- Fix: install Python 3.10 or newer in a system directory, or set
  `BORG_PYTHON` to an absolute path to an interpreter, then run the
  command again.

## Python or SQLite without FTS5

- Symptom: indexing or search fails with a SQLite error naming `fts5`, or
  a missing-module error when the index is created.
- Cause: your Python is linked against a SQLite build compiled without
  FTS5.
- Fix:
  1. Test the interpreter that `bin/brain` will use:
     `python3 -c "import sqlite3; sqlite3.connect(':memory:').execute(\"CREATE VIRTUAL TABLE t USING fts5(x)\")"`
  2. If the test fails, install a Python with FTS5 enabled, or point
     `BORG_PYTHON` at one.
  3. Rebuild the index after the fix: `brain index --full`.

## Sandbox backend missing or user namespaces restricted

- Symptom: `borg-sandbox: no sandbox backend (bubblewrap or
  unprivileged user namespaces) on this host; refusing to run unconfined
  (operator opt-out: BORG_SANDBOX=off)`. In OMP a drone shell is refused
  with `Drone shell refused: no sandbox backend (bubblewrap or
  unprivileged user namespaces) on this host.`
- Cause: neither `bwrap` nor `unshare` can create the namespaces the
  sandbox needs. Some distributions restrict unprivileged user namespaces
  to bubblewrap with AppArmor.
- Fix:
  1. Run `unshare --user --map-root-user --mount true && echo ok`.
  2. If that fails, install `bubblewrap`. It is the first backend tried.
  3. If neither works, the drone gets no shell. File tools still work
     within their own checks.
  4. The only opt-out is `droneSandbox: "off"` in
     `index/borg-settings.json`, or `BORG_SANDBOX=off` for `borg-sandbox`.
     That runs drone shell commands unconfined as your user. A drone could
     then read credentials and rewrite the mission store. Do not use it to
     silence the message on a machine you care about.
  5. Development mode checks refuse to run with `droneSandbox` set to
     `"off"`. That refusal is deliberate.

## TMPDIR under /dev/shm or /run/user, and shared temp workspaces

- Symptom: a drone workspace is refused as a shared system directory, or
  `TMPDIR is the filesystem root, so it cannot be hidden from drones; set
  it to a directory of its own`.
- Cause: the sandbox hides `/tmp`, `/var/tmp`, `/run/user`, `/dev/shm` and
  your `TMPDIR` from drones behind empty tmpfs mounts. It also needs a
  staging directory from that same list. A workspace inside one of those
  directories, or equal to your `TMPDIR`, would be writable in full or
  hidden from the drone.
- Fix:
  1. Give drones a project directory outside shared temp directories. The
     checkout of the project you want changed is the normal choice.
  2. If you set `TMPDIR`, set it to a directory of its own. Never set it
     to `/`.
  3. Do not run a mission from a workspace under `/dev/shm` or
     `/run/user/<uid>`. Move the project checkout to a normal directory
     and deploy the mission again.
  4. Files a drone writes to its own `/tmp` inside the sandbox are gone
     when the command ends. That is the design. Write results into the
     workspace.

## Existing install conflict

- Symptom: `brain` runs, but `brain doctor` shows a vault or index in a
  checkout you did not mean to use. Two installs seem to fight over one
  vault.
- Cause: one checkout is one install. Links in `~/.local/bin`, `PATH`
  order, or override variables point at different checkouts. Two checkouts
  writing to one vault, or one checkout writing to two vaults, produces
  this state.
- Fix:
  1. Run `./install.sh --check` in the checkout you intend to use. It names
     every link and registration that points elsewhere.
  2. Run `brain doctor` and `brain version`. Note the printed `vault:` and
     `db=` paths.
  3. Run `./install.sh --uninstall` in the other checkout, then
     `./install.sh` in this one. If the other checkout is gone, use
     `./install.sh --replace`; it prints how to undo each step.
  4. Never run two writers against different copies of the same data.
     Pick one checkout and one data tree. See the migration steps in
     [ascension/INSTALL.md](ascension/INSTALL.md).

## Two vaults by override variables

- Symptom: a note you saved with `brain remember` is missing from search
  in OMP, or the web UI shows a different project. `brain doctor` prints
  unexpected vault or index paths.
- Cause: an override variable sends one interface to a different root.
  `UNIMATRIX_ROOT`, `UNIMATRIX_VAULT` and `UNIMATRIX_DB` win over the
  layout. The older `COLLECTIVE_ROOT`, `COLLECTIVE_VAULT` and
  `COLLECTIVE_DB` still work. `BORG_SWARM_DIR` moves only the mission
  store. `BRAIN_PROJECT` changes project scope, not the vault.
- Fix:
  1. Print the variables in the shell that launched the interface:
     `env | grep -E '^(UNIMATRIX_|COLLECTIVE_|BORG_SWARM_DIR|BRAIN_)'`
  2. Run `brain version`. It prints the vault and db paths it resolved.
  3. Remove stale overrides, or set the same values for every interface:
     `brain`, `unimatrix`, the web service and OMP.
  4. Remember that `--root`, `--vault` and `--db` must precede the `brain`
     subcommand, as in `brain --root /path/to/root doctor`.
  5. If `BORG_SWARM_DIR` points into a drone workspace, missions refuse
     it. The store files beside it could be written by drones. Point it at
     the `index/swarms` directory of the same checkout, or unset it.

## Drone refused

- Symptom: a drone exits with code 75, or a task reports `blocked`, or the
  Queen reports a drone was refused.
- Cause: one of these, named in the refusal reason:

  - The command needs human approval. The drone exits 75 and the task
    waits. See [Approval refused](#approval-refused).
  - No sandbox backend works. See
    [Sandbox backend missing](#sandbox-backend-missing-or-user-namespaces-restricted).
  - The workspace overlaps the install, is your home directory, or is a
    shared temp directory. The refusal says the workspace `overlaps the
    Collective install` or `is or contains your home directory`. Run the
    drone on a separate project checkout, for example a `git worktree`
    beside the install.
  - The chosen model trains on data. Training-enabled models are refused
    by the router. Configure a permitted model with `unimatrix providers`.
  - A hard token or cost limit is set and the executor does not report
    usage per call. Raise the limit, or set `allowUnmeteredDrones` only if
    you accept uncounted usage. Prefer the limit change:
    `brain swarm limits`, then `brain swarm set-limits` in a terminal.
  - The mission store lies directly in the workspace. Move the workspace
    or the store. See the override entry above.
  - The drone ran out of time or tokens. It loses its tools and must
    report. A report that ends without `OUTCOME: ANSWERED` is recorded as
    unstated or blocked, not as success.

- Fix: read the reason on the task. Fix that one cause. Then resume the
  mission from a terminal or the web UI. A refusal that passes when other
  drones settle does not halt the mission. The runner waits.

## Approval refused

- Symptom: `brain swarm approve`, a web approval or `/drones approve`
  refuses, or prints `confirmation did not match`, `not confirmed; nothing
  changed`, or `approval self-grant (human only)`.
- Cause and fix, by message:

  - `approval self-grant (human only)`: a drone or the Queen asked for an
    approval, a resume, a limit change or mission control from a shell. No
    approval satisfies this. A person runs the command in a terminal, in
    the token-protected web UI, or with `/drones` in OMP.
  - `Nothing approved: task ... was not shown by /drones status in this
    session`: in OMP, approval binds what `/drones status` showed. Run
    `/drones status`, read the blocked command, then approve.
  - `the command task ... waits on changed since /drones status showed
    it`: the blocked command changed. The first approval bound to the old
    command was refused. Run `/drones approve` again to approve the new
    command.
  - `confirmation did not match` or `not confirmed; nothing changed`: the
    typed confirmation did not match the prompt. Nothing changed. Run the
    command again in an interactive terminal and type exactly what is
    asked.
  - The command refuses outside a terminal: `approve`, `set-limits`,
    `extend`, `recover --run` and `brain dev decide` are human acts. Run
    them yourself in a terminal. A script, a pty wrapper or a drone shell
    does not count.
  - Broker required: with `requireApprovalBroker` on, a ticket from the
    approval broker is required and OMP approval commands refuse. Use
    `brain swarm approve` or `brain swarm resume` in a terminal so the
    broker can issue a ticket. Tickets expire in 120 seconds and are
    single-use. Ask again instead of retrying an expired ticket.

An approval covers exactly one command digest on one task. It is spent on
first use. Re-approval after a command change is normal behaviour, not a
failure.

## Web UI 409

- Symptom: the web UI reports `409`, with the message `session '<id>'
  already has a turn in flight`, or a deploy refused with `409`.
- Cause: a turn is already running in that session, or a mission action
  conflicts with the current mission state. The server refuses a second,
  conflicting action instead of queueing it silently.
- Fix:
  1. Wait for the running turn to finish. Watch `unimatrix usage` or the
     session view for progress.
  2. If the turn is interrupted, use Retry to continue with the steps it
     has left, Resume to continue with a fresh step allowance, or Restart
     to send the request again as a new turn. Restart can repeat actions
     that already completed.
  3. Open a new session for a second, independent conversation. Do not
     send the same message twice into one session.
  4. For a refused deploy, read the reason. Stop or finish the active
     mission in that workspace first, then deploy again.

## Index rebuild and stale graph

- Symptom: search returns nothing for text that is in a note, or graph
  commands print `Note exists in project '<slug>' but is not visible in
  the graph index (stale or excluded); run graph-index --project <slug>`.
- Cause: the derived index is older than the vault, or a full rebuild
  invalidated the graph projection. A `stale` or secret-flagged note is
  also excluded from the graph.
- Fix, in this order:

  ```sh
  brain index --full
  brain graph-index --project <slug>
  brain graph <vault-relative-path> --project <slug>
  ```

  Ordinary search auto-indexes when the manifest differs from disk. A
  missing index is built on demand. `--no-reindex` refuses an outdated
  snapshot instead. Run without `--no-reindex` to refresh.

## Secret refused

- Symptom: `REFUSED: contains ... — secrets never enter the vault.`, or
  `capture refused: low-value ...`, or a checkpoint prints `REFUSED:
  checkpoint contains a suspected secret.`
- Cause: the pattern scanner found credential-shaped text in the title,
  body, source, tags or attached fields. `capture` also refuses routine
  or very short input as low-value.
- Fix:
  1. Remove the credential value from the text. Refer to a key by where it
     lives, for example `UNIMATRIX_API_KEY` in your environment, not by
     its value.
  2. If a value was real, treat it as exposed. Rotate it. A local refusal
     does not reach copies already sent elsewhere.
  3. Run `triage` or `remember` again with the cleaned text.
  4. Do not bypass the refusal by writing the vault file directly. The
     next CLI write commits changes made outside the CLI to the private
     vault history, and a note with a suspected secret keeps its last clean
     version there.
  5. If a secret already entered a note, remove it from the note, then
     delete `vault/.brain/history.git`. The next write starts a new
     history. See [Backup and restore](USER-GUIDE.md#backup-and-restore).

## Provider timeouts

- Symptom: `provider request timed out after <n>s of silence`, `provider
  request timed out after <n>s with no ...`, or a drone fails with
  `drone timed out after <n>s`.
- Cause: the provider stayed silent past the silence limit, the deadline
  passed, or a drone exceeded its own timeout. Defaults are 300 s silence,
  15 s connect and 1800 s deadline.
- Fix:
  1. Show the current values: `unimatrix timeouts`.
  2. Check the base URL and network path to the provider. A wrong URL
     looks like a timeout.
  3. Raise only the limit that fired. Examples:
     `unimatrix timeouts --default 600`,
     `unimatrix timeouts --deadline 3600`,
     `unimatrix timeouts --model PROFILE/MODEL=600`.
  4. Remember the retry rule. Only a failure where nothing was sent is
     retried automatically, once. After any other failure the request may
     have been billed and its reservation keeps counting. Check
     `unimatrix usage` before you resend a large request.
  5. A drone timeout is separate. `brain swarm limits` shows the per-drone
     seconds. Raise it with `brain swarm set-limits` in a terminal only if
     the work genuinely needs longer.

## Doctor reports conflicts or incomplete provenance

- Symptom: `brain doctor` lists conflicts, unsourced `verified` notes, or
  incomplete provenance.
- Cause: two active notes make conflicting scoped claims, a claim is
  missing part of its basis set, or a note was marked `verified` without a
  source before the current gate.
- Fix: read both notes named in the conflict. Compare basis, revision and
  source before you mark either one `stale`. Add the missing source with
  `brain update <path> --source <ref>`. `conflict` is a read-time warning.
  It is not a stored status, and no timestamp picks a winner for you.
