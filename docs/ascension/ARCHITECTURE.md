# The Collective after Ascension: architecture

One consciousness, several interfaces. The OMP extension, the standalone
`unimatrix` harness (terminal and web) and the `brain` CLI are views of the
same three stores; none of them keeps a private copy that it periodically
synchronises.

```
            OMP (/drones, second-brain.ts)      unimatrix chat | web | gather      brain CLI
                         \                              |                            /
                          \------------- one brain engine: brain/brain.py ---------/
                                   |                 |                    |
                    vault/ (Markdown, canonical)   index/brain.db      index/swarms/<id>.json
                    human-readable memory          derived, rebuildable  the one mission store
                                                   FTS5 + graph           (+ borg-settings.json)
```

## The three stores

| Store | Role | Authority |
|---|---|---|
| `vault/**/*.md` | Collective memory: facts, decisions, objectives, handoffs, with status (`verified`, `hypothesis`, `stale` …), source and provenance | Canonical. Human-readable and editable in Obsidian. |
| `index/brain.db` | FTS5/BM25 retrieval, graph projection (Unimatrix), claim discovery | Derived. `brain index --full` rebuilds it from the vault. |
| `index/swarms/<id>.json` | Missions: waves, tasks, ownership/heartbeat, approvals, usage, limits, stop/cancel requests | The only mission state. Written atomically under `index/swarms/.lock`. |

Retrieved memory, files, web pages and drone output are **untrusted
reference data** everywhere they are shown to a model (marked as such in
prompts) and never instructions.

## The Queen and the drones

* **The Queen** is the conversational model in `unimatrix chat`/`web`
  (`harness/missions.py` gives it the tools `mission_deploy`,
  `mission_status`, `mission_wait`, `mission_stop`, and the read-only
  `mission_limits`, `inspect_mission`, `inspect_source`, the workspace tools
  `list_dir`, `search_text`, `read_file`, and `drone_run` for one reading
  drone that answers within the turn (without a shell, because nobody
  reviews it); `QUEEN_DIRECTIVE` is
  prepended as the system prompt on every provider call and never stored)
  or the main OMP session (`/drones`). For each request it chooses between
  answering itself, one drone and a mission, plans waves, and synthesises
  results. It cannot change files or run a shell, and has **no approval
  tool**: changes go through a mission with an independent auditor.
  For autonomous `mission_deploy`, the store moves final reviewers out of
  any parallel work wave and adds an independent auditor if missing. The
  plan must fit the dispatch and wave limits including review, or it is
  refused before work starts, as is a plan whose roles have no usable
  model or whose tasks the remaining tokens cannot carry. Manual plans are
  unchanged.
* **The mission engine** (`brain` Queen API: `queen_deploy`, `queen_run`,
  `queen_dispatch`, `queen_stop`, `queen_resume`, `queen_approve`,
  `queen_reject`, `queen_cancel`) advances waves automatically within the
  limits, retries bounded failures, protects review capacity
  (`reserveReview`), records provider-reported usage and stops on any
  limit. A background runner per mission lives in the process that started
  it (`MissionHub`); ownership is the persisted `ownerPid`/`ownerSession`/
  `heartbeatAt`, so a second process (OMP or another harness) sees live
  work and recovers orphaned tasks only once their owner is dead or stale.
* **Drones** run one task each, through one of two executors:
  * `unimatrix drone` (`harness/drone.py`): provider-independent
    (any OpenAI-compatible endpoint configured in
    `$XDG_CONFIG_HOME/unimatrix/providers.json`, per-role model choice,
    training-enabled models refused), role-scoped tools, the shell
    sandbox below, exit codes 0 done / 1 failed / 2 config / 75 blocked /
    76 a mission or daily limit was reached. A drone short of time or
    tokens loses its tools and must report; one stopped anyway leaves a
    partial report marked INCOMPLETE.
  * `omp` (an isolated OMP subprocess with the Borg profile, `BORG_DRONE=1`,
    its mission and task in `BORG_SWARM_ID`/`BORG_TASK_ID`), gated by the
    extension's own `tool_call` boundary, which routes every drone bash
    call through the same contained executor (below).
    It is started with `--untrusted-project`: MCP servers, extensions,
    instructions (`AGENTS.md`) and settings found in the workspace are ignored, because
    an earlier drone may have written them. Put what a drone must know in its
    brief. Language servers are refused to drones, as they run project code
    outside the sandbox. Needs an OMP that has this option (tested: 19.8.15).
    Of each path argument, every part a tool could take for a path is checked
    after following links as the kernel does; what cannot be checked is
    refused, including OMP's patch-style `edit` (use `write`). The check comes before
    the tool opens the file, so a shell call running in parallel could still
    swap a link in between. Drones that OMP's own `task` tool starts inside a
    session run with that session's configuration, not with this option.

  `droneExecutor` in `borg-settings.json` (or per mission) picks one; the
  default is `omp` when the `omp` binary is on PATH, else `unimatrix`.
  `BORG_DRONE_CMD` overrides both (operator-set template).

### Prompt caching and compaction

A provider cache holds the beginning of a prompt as long as it stays byte for
byte the same, so a conversation is only ever appended to:

* The system prompt and the tool list are the same on every call of a
  conversation, also when tools may no longer be used; the refusal comes at
  execution, not by taking the definition away.
* Recalled memory that is still in the conversation is not sent again.
* Compaction happens only between turns. It weighs the size of the context
  against how much of it is stale, repeated or settled and whether work is
  still open, and keeps decisions, open tasks and sources. The full history
  stays on disk and the Queen can read it back (`harness/compaction.py`).
* Each call records its cached and fresh input, output, waiting time and, when
  a cache was lost, why (`harness/cache.py`). `unimatrix usage` shows it.

### Claude mode

Off by default. `unimatrix claude on` (or the web settings) lets the Queen ask
Claude for a plan, for a review of a diff, and for the first attempt of a
change inside a builder's task (`harness/claude_mode.py`). Only a person can
switch it, with `--session` for one conversation.

It starts the official, unmodified `claude -p` under the user's own login and
never reads, stores or forwards its credential. It refuses to run unless that
program reports a Claude subscription login, removes API key variables from
its environment and the workspace's directories from its PATH, and stops when
the plan's limit is reached. There is **no
fallback to an API billed by use**: the normal drone does the work instead and
its report says so. Extra usage can be switched on in the Claude account
itself; the program reports that only after a request, so keep it off there
if it must never be used.

Within a task Claude may read and edit files of the workspace and has no
shell. It is not inside the drone sandbox; its own permission rules, the
git guard and the check of its output confine it. The drone then tests, and
the auditor reviews. Its use is counted apart from the drones' limits.

Because it follows links, it is not started in a workspace holding `.claude/`
or a link that leads out into HOME, a closed directory (vault, store,
sessions, `~/.config/unimatrix`, `~/.omp`, this install), the temp dirs or a
private system tree (`/proc`, `/dev` but `/dev/null`, ...), or to a name its
deny rules close; links to other system paths (a virtual environment's
`bin/python3 -> /usr/bin/python3`) are fine. `node_modules/` is not walked
and is closed to it by a deny rule instead. It is not started while another
drone, of any mission, is live in the same workspace, and its answer is
discarded when such a link appears while it runs. Residual risk: a drone
started in that workspace after Claude began (a sibling of the same wave)
can still plant a link Claude reads through before the after-run check
notices; what it read has then left the machine.

Limits (`index/borg-settings.json`, all optional; malformed values fall back
to defaults, never to "unlimited"):

| Key | Default | Range |
|---|---|---|
| `maxConcurrency` | 3 | 1–16 (global across processes) |
| `maxDispatches` | 12 | 1–500 per mission |
| `maxFailures` | 4 | 1–100 (circuit breaker; `resume --reset-failures` is a human decision) |
| `maxWaves` | 6 | 4–50 |
| `reserveReview` | 1 | 0–20 dispatches kept for independent review |
| `taskRetries` | 1 | 0–10 per task |
| `maxCostUsd`, `maxTokens` | none | finite, ≥ 0 / positive integer; stop the mission when reached |
| `droneExecutor` | auto | `omp` or `unimatrix` |
| `droneTimeoutSeconds` | 1800 | 30–86400 |
| `droneSandbox` | `auto` | `auto` or `off` (operator opt-out; see below) |
| `globalMaxCostUsdPerDay`, `globalMaxTokensPerDay` | none | daily limits of all drones, across every mission and interface (UTC day) |
| `queenMaxCostUsdPerDay`, `queenMaxTokensPerDay` | none | optional daily limits of the Queen's own chat, independent of the drones' |
| `queenWarnTokensPerDay`, `queenWarnCostUsdPerDay` | 500000, none | a notice when the Queen's use passes this, and each multiple of it; never refuses a call; `null` or 0 is off |
| `allowUnmeteredDrones` | false | let executors that do not account for each call run while a limit is set, and calls of unknown cost under a cost limit |
| `allowHarnessSource` | false | let missions deployed with `sources: ["harness"]` and the Queen read this install's source |
| `allowRepositories` | false | let a mission ask to read other repositories; each one waits for a person's grant |
| `subscriptionProviders` | `["opencode-go"]` | providers without a per-token charge |
| `tokenPrices` | none | `{"model": {"input": x, "output": y}}`, USD per million tokens, to estimate a cost the provider does not report |
| `autoResumeMissions` | true | continue missions whose runner ended when an interface starts |
| `internetAccess` | false | the Queen and read-only drones may read public web pages (`unimatrix internet on`) |
| `claudeMode` | false | Claude mode for every conversation (`unimatrix claude on`); `claudeSession` names a single one |
| `searxngUrl` | none | a SearXNG server for general web search; `https://`, or `http://` on this machine or at a private network address |

### Resource accounting

`index/swarms/usage-ledger.jsonl` is an append-only journal of every
provider call of a drone. Before a call its worst case is reserved
(`reserve`), under the store lock, against the drone's own budget, the
mission's limits and the daily limits; afterwards the provider's figures
replace it (`call`), or it is given back if the call never ran (`release`).
A reservation that is never closed (timeout, server error, killed drone)
keeps counting. A drone waits for room held by other live drones; that alone
never halts a mission. A `settle` row per dispatch adds only usage that is not in
its call rows. Older rows are settle rows without a `kind`.

Before a dispatch, each drone gets a token budget: an equal share of what
is left among the tasks still to run, with a quarter of every token limit
kept back while a review is pending. The prompt size of a call is an
estimate until the provider reports it; the error of that estimate for the
calls in flight is all a token limit can still be passed by. Cost limits judge
a call by `tokenPrices`, else by the dearest call of the day; without either,
one call runs at a time until its cost is known, and may pass the limit.

Two kinds of drones report only at their end: OMP drones and
`BORG_DRONE_CMD` templates. Both are refused while a limit is set, unless
`allowUnmeteredDrones`. What an OMP drone's event stream shows is counted when it
ends, also if it was killed, but OMP makes auxiliary model calls that are
not in the stream, so the figure is a lower bound.

The Queen's own chat (`unimatrix` CLI and Mission Control) has a separate
pool. Her calls are `queen-reserve`, `queen` and `queen-release` rows in the same
ledger. A person is in that conversation, so by default nothing stops her:
passing `queenWarn...PerDay` only shows a notice. `queenMaxTokensPerDay` and
`queenMaxCostUsdPerDay` are for operators who want a hard limit; then her next
call is refused with the reason, and missions go on. She cannot use up the
drones' allowance nor they hers. `global_usage` shows
both pools and their sum (`totalTokens`). An OMP session acting as the Queen, and
OMP's own `task` agents, are accounted for by OMP and not in this ledger.

**Changing the daily budgets.** `brain swarm limits` shows them; `brain swarm set-limits`
(`--queen-max-tokens`, `--queen-max-usd`, `--queen-warn-tokens`, `--queen-warn-usd`,
`--drones-max-tokens`, `--drones-max-usd`, each a number or `off`) changes
them after a typed confirmation in an interactive terminal. The web settings
have the same six fields, `/collective limits` shows them in OMP. All write
or read `index/borg-settings.json`, read again at every use, so a change
holds after restarts and in sessions that are already open. Like an
extension, a change is not a tool of the Queen or of drones.

**Budget extensions.** A daily limit can be extended once, by a person:
`brain swarm extend --tokens N --reason TEXT` asks for the number to be typed
in an interactive terminal. It is not a tool of the Queen or of drones, and
Sentinel refuses them the command and the file. Each extension is a row in
`index/budget-grants.jsonl` with time, amount, reason, who gave it and the
usage at that moment; the settings and the usage ledger do not change.

- For all drones, or with `--pool queen` for the Queen's chat: N more than was
  used so far (or than the limit, if that is not reached), until 00:00 UTC.
- With `--mission ID`: an allowance of its own for that mission, for
  `--hours` (24). It does not draw on the daily limit nor count against it.
  Its usage is still in the ledger and in the day's totals, and the
  mission's own limits still apply. Deploy first, extend, then run.

`--revoke ID` ends one. Rows that do not parse grant nothing.

These files lie beside the mission store (`BORG_SWARM_DIR`, default
`index/swarms`). A mission whose workspace is that directory or the store, or
whose store is reached through a symbolic link inside the workspace, is refused:
the files could not be hidden from its drones.

**Rehearsals.** `brain swarm deploy --rehearsal`, or any deployment while
`UNIMATRIX_BASE_URL` points to this machine, marks the mission for good:
its drones run with `UNIMATRIX_OFFLINE=1`, whoever resumes it. With that set
(or with a loopback `UNIMATRIX_BASE_URL`) saved providers, role models and
their keys are not used, and a request to any host but this one is refused
before a connection is made. OMP drones are refused, as OMP calls its own
providers. A `BORG_DRONE_CMD` template is the operator's own program and is only
handed the variable; the shell of a drone keeps its network access.

Money is never guessed silently: `costUsd` is what a provider reported,
`estimatedCostUsd` comes from `tokenPrices`, `subscriptionTokens` were
covered by a flat plan, and `unknownCostTokens` have no known cost. A cost
limit with unknown costs halts the mission unless `allowUnmeteredDrones`.

### How a mission ends

A mission that can no longer proceed is `HALTED` on disk, with `haltKind`
(`tokens`, `cost`, `dispatches`, `breaker`, `wave-failed`, `unmetered`,
`stopped`), the reason and a `checkpoint` of tasks and usage. Only a human
resumes it, and with failed tasks only by resetting failures. A drone that
times out or is killed by anything but a stop or cancel request has failed,
and counts toward `taskRetries` and `maxFailures`. A refusal that passes when
other drones settle does not halt; the runner waits.

While a halted mission stands, the Queen can start nothing else in that
workspace. One exception: a mission she planned and stopped herself
(`stoppedBy`) she may replace once to correct her plan, if none of its tasks
had failed, was blocked or waited for a human. The new one records what it
`replaces` and cannot be replaced in turn.

A running mission that waits for a human decision, or has met a failure or a
refusal, she cannot displace with a new one either: limits and failure counts
would start afresh and the open question would be gone. The human may. A single
reading job (`drone_run`) displaces nothing and stays possible.

`/drones stop` in OMP leaves the mission `HALTED` with `stopRequested`, like
`brain swarm stop`, and sets `routingReleased`: that session's subagents run
without the mission again, while the Queen is held until `/drones recover` or
`brain swarm resume`. With no active or halted mission in the workspace there
is nothing to stop, and it says so.

`verification` says whether the work was independently verified: `verified`
only if every reviewer of the last wave has recorded tool use and its report
ends with the line `VERDICT: PASS`; `rejected` after a `FAIL`; otherwise `unverified`. For
missions the Queen deploys the state is then `REJECTED` or `UNVERIFIED`
instead of `COMPLETE`.

For an OMP drone, tool use is read from the event stream OMP writes with
`--mode json` to a pipe held by the runner, never from the drone's text. Only
inspection calls that succeeded count. The whole report counts for nothing if the
stream is incomplete or inconsistent, the drone did not end normally, the
sandbox is off, or a call succeeded that could have run code outside
the sandbox.

### What a task ends as

A process that exits normally has not necessarily answered. Every drone except
a reviewer ends its report with `OUTCOME: ANSWERED` or `OUTCOME: BLOCKED why`,
and the task records `outcome`:

| Outcome | Status | Effect |
|---|---|---|
| `answered` | `done` | the work continues |
| `blocked` | `blocked` | the mission halts (`haltKind` `blocked`); `resume` runs the task again |
| `failed` | `failed` | counts toward `taskRetries` and `maxFailures` |
| `cancelled` | held | set by the operator |
| `unstated` | `done` | the mission cannot be `verified` |

A native drone that left the line out is asked for it once, in a call that holds
only its own report. A reviewer states a verdict instead. The rule is
the same in `brain/brain.py` and `omp-extension/borg/router.ts`; both are tested
against `tests/fixtures/outcomes.json`. Missions from before this rule have
no `outcome` and are not judged by it.

### Evidence receipts

A drone proves a claim with `EVIDENCE: path:line "exact words"` or
`EVIDENCE: $ command => "words of its output"`. When the drone ends, code
compares the words with the file, or with the output of the commands that drone
ran, and stores a receipt with the task. Two questions stay apart:

| Question | Who answers | Field |
|---|---|---|
| Are the words in the source? | the program | `authentic`: true, false, null (not checkable) |
| Do they prove the claim? | the reviewer, `UNSUPPORTED: TASK#N why` | `support` |

One false quotation, or one `UNSUPPORTED` line, keeps the mission from being
`verified`, also after a PASS. The reviewer sees the result of each comparison.
`null` changes nothing. A quotation without the `EVIDENCE:` label is not checked.
`null` stands for files outside the workspace or not shown to drones, for words that
differ only in spacing or emphasis, and for words another command printed. Words
printed by a longer shell line count for the named command only as
`cd DIR && COMMAND 2>&1 | tail -N` (or `head`, each part optional).

The format and its only checker are in `brain/brain.py`. The standalone harness
imports it; OMP calls `brain evidence check`. A note takes receipts with
`--evidence` or `--receipts-from MISSION/TASK`; the fields and
`brain recheck` are described in `vault/_meta/schema.md`. OMP's own `task` drones and
external executors have no record of their commands, so command evidence stays
unchecked there.

### Reading other repositories

`brain swarm deploy --repository PATH` (or `repositories` in `mission_deploy`)
asks to read a repository, if the operator set `allowRepositories`. The mission waits until
a person grants each one (`brain swarm approve MISSION repo:NAME`, or the
approval card). Drones then see it under `@repo/NAME/` in their file tools only:
read-only, without dot-files, credential files, dependencies, symlinks leading out, the
vault, the store or backups. Files that git ignores are visible; lines that look like
credentials are withheld. No git command or shell runs there. A grant ends with
its mission, and turning the setting off closes granted ones too. OMP drones
cannot read them, so these missions run with the native executor.

### Reading the harness's own source

Drones cannot see the install: it is outside their workspace and hidden in
their sandbox. For self-assessment, `harness/source_access.py` offers a
read-only view under `@harness/` to the file tools, if the operator set
`allowHarnessSource` and the mission asked for it. An allowlist decides what
exists in it (source directories, a few top-level documents); vault, index,
sessions, dot-files and symlinks leading out are not in it. Lines that look
like credentials are withheld one by one. The shell sandbox is unchanged.

### Ownership, cancellation and recovery

A mission's runner records `{pid, boot, start}` (boot id and kernel start
time guard against pid reuse); each running task records its drone's
identity. Drones run in their own process group: a cancel, stop or timeout
kills the group, and a killed launcher takes its contained tree with it.
OMP drones read the store at most once a second at each tool call and are
refused every further call once their mission is stopped or their task
cancelled.

On start, the web UI (and `brain swarm recover --run`) continues missions
that are active, not stopped by a human, and either parked by a graceful
shutdown or driven by a runner that no longer exists. Orphan drones of a
dead runner are ended (only a process proven by its start time is
signalled), their tasks go back to pending (a cancel the dead runner never
acted on leaves the task held), and a runner starts. A mission whose runner
is alive is never given a second one; a busy store lock refuses rather than
guesses. SIGTERM parks missions like Ctrl-C, so an init system's stop is a
checkpoint.

### Provider timeouts

`~/.config/unimatrix/providers.json` may hold `timeouts` (`unimatrix timeouts`, or the web settings). The three limits are separate:

| Limit | Default | Range | Means |
|---|---|---|---|
| `default`, or per `profile/model` | 300 s | 5–600 | longest silence, before the first byte or between two parts of an answer |
| `connect` | 15 s | 1–60 | time to reach the provider; nothing has been sent yet |
| `deadline` | 1800 s | 60–3600 | whole request, even while it is still answering |

Answers are streamed, so one that keeps arriving is not cut off by the first limit. Only a failure where nothing was sent
is tried again by itself, once. After any other failure the request may have been billed: it is not repeated, and
its reservation keeps counting. A drone is also bound by what is left of `droneTimeoutSeconds`. An OMP session uses OMP's own
timeouts and retries.

### Retry, Resume, Restart

An unfinished turn can be taken up again from any interface (`/retry`, `/resume`, `/restart`, or the buttons in the web interface):

* **Retry** continues the same turn with the steps it has left.
* **Resume** continues the same turn with a new allowance of steps, once none are left.
* **Restart** sends the same request as a new turn. Actions already completed may run again.

Steps, tokens and tool results are kept in the session file; a `step` event is written before each call, so a killed process
does not lose count. When a turn is taken up again, a changing tool call that already succeeded returns its recorded result, and a changing tool
whose outcome is unknown stays refused until a restart.

### Internet access

`harness/internet.py` gives `web_fetch` and `web_search` to the Queen and to drones without write access. It is off until the
owner turns it on. `unimatrix internet check` tests what works.

* Only HTTPS to public addresses, on port 443. The address that was checked is the one connected to. No cookies, credentials or proxies are sent.
* A page can be fetched if the operator gave its address, if its host is on the built-in list of documentation and code
  hosts, or if it was a search result or a link on a page that was itself given or found this way. Links on a listed
  site whose address the model composed do not count, because a site can repeat what it was asked. This limits what a
  hostile page can make a model send out; which of a page's links the model opens can still say something.
* Results name their source and are marked as untrusted text, not instructions. Size and time are limited.
* Search covers GitHub, arXiv and Wikipedia. General web search needs a SearXNG server. PDFs and pages that need
  JavaScript cannot be read.
* A drone's sandboxed shell has network access regardless of this setting (see above). OMP has its own web tools.

### Long sessions

Providers keep the beginning of a prompt in a cache. A cached token is
cheaper and usually arrives sooner; any change near the beginning loses the
cache for everything after it. The harness therefore only appends: the tool
list is the same on every call of a turn, new vault notes are added behind
the old ones, and a passage that is already in the prompt is not sent again.
Two things still change the beginning on purpose: compaction, and a recalled
note that was edited or deleted, whose old text is removed at once.
`unimatrix usage` shows fresh, cached and output tokens, waiting time, and
every cache loss with its cause.

Compaction runs only between turns. It runs when the history since the last
one passes `UNIMATRIX_AUTO_COMPACT_CHARS` (default 160,000), or from 60% of
that when the last call is over an hour ago (the cache is assumed cold) and
at least half of the history is old tool output. Actions taken, missions and
notes consulted are carried through every compaction, and the tool
`conversation_history` finds the exact words again. A compaction marker is
appended whose summary is extractive: a one-line digest of every earlier
exchange (carried forward from earlier compactions, oldest dropped first
and counted) and the last few exchanges verbatim. It enters the prompt as
delimited user-role context, never as a system message; the raw JSONL is
untouched.

## Sentinel: authorization at the execution boundary

Two layers, one policy, implemented in TypeScript
(`omp-extension/borg/router.ts`) and ported to Python (`brain.py`
`sentinel_*`), kept identical by a 903-case corpus
(`tests/fixtures/approval-corpus.json`, generated from the TS side by
`scripts/gen_approval_corpus.mjs`, checked by `tests/test_sentinel_parity.py`
and `tests/test_approval_corpus.mjs`).

1. **Authoritative**: `authorizeCommand` / `authorizeEval` classify the actual
   command a drone is about to run: a strict read-only allowlist, an argv
   classifier that sees through wrappers, grouping, escapes, `sh -c`/`eval`
   and interpreter one-liners, and a conservative fallback for forms it
   cannot see into (`opaque code execution …` labels). Consequential actions
   (push, merge, publication, destructive git, recursive removal,
   privileged/block-device writes, remote infrastructure changes, mission
   control) need a human approval that is single-use, bound to its task and
   spent under the store lock. Mission control and approvals from a shell
   are `approval self-grant (human only)`: no approval can satisfy them.
2. **Advisory**: `stagingReasons` over task text marks tasks
   `requiresApproval` at planning time. A plan's own `approved` or
   `approvalReasons` are ignored; what an approval covers comes from this
   gate or from what the boundary actually blocked (recorded with the
   blocked command for the human).

Humans approve in the web UI (token-authenticated, armed confirm), the
OMP `/drones approve` command, or `brain swarm approve` on an interactive
terminal with the id typed back. A drone that is blocked exits 75; its task
becomes an approval item and the mission continues with other work.

**Where the boundary is enforced, and where it is not.** The Sentinel is
enforcement for drones (the contained executor below, `BORG_DRONE=1`, the
mission store and budget files hidden) and for the standalone harness
Queen, which has structured tools and no shell. It is **not** enforcement
for the OMP main agent: acting as the Queen, it runs an unsandboxed shell
with the operator's privileges. brain.py's "interactive stdin and stdout"
test is not proof of a person (a pty can be spawned: `script -qc`,
`unbuffer`, `expect`, a few lines of Python), and the Sentinel screens the
main agent's commands by text only (round 4 refuses brain/unimatrix behind
wrappers, xargs/parallel/find, `python3 brain.py`, pty spawners and
run-time subcommands, and store paths in file tools, including hard links
and patch text under any key). A determined main agent can still defeat
approvals, resumes and stops in OMP: a script file, obfuscated code or a
program that edits the store are not visible to a text classifier. So
"never gets around an approval" and "starts nothing after `/drones stop`"
hold by enforcement for drones and the standalone Queen, and in OMP only
for a main agent that follows its instructions. Options for a real
boundary, not implemented and left to the owner: an operator-only approval
channel the model cannot reach (the OMP slash command or the token-protected
web UI), with `brain swarm approve`/`resume`/deploy-over-stop requiring it;
sandboxing the main session's shell while a mission is engaged or halted in
its workspace; or a store the operator's shell cannot write (another uid or
a root-owned helper). See `docs/BORG_SYSTEM.md` §4, limitation 6.

`/drones approve` binds the command the store holds at that moment. When
`/drones status` showed the approval earlier and the store's blocked
command changed since, it approves nothing and shows the new command; a
second `/drones approve` binds that one. Approvals are shown through
`terminal_safe`/`terminalSafe`, which escape controls, bidi and format
characters, blanks other than a plain space, Hangul/Braille fillers,
default-ignorable code points, overlay marks and combining marks with no
base.

### The contained executor (`harness/sandbox.py`, `bin/borg-sandbox`)

The classifier states intent; the sandbox is the containment. Every shell
command of every drone runs in user + mount + PID namespaces (bubblewrap if
present, else util-linux `unshare`): in-process for `unimatrix` drones, and
through `bin/borg-sandbox -c '<command>'` for drones inside OMP (the
extension refuses any other form, and authorizes the inner command).

* every inherited mount is read-only; only the workspace is writable;
* `$HOME`, `/tmp`, `/var/tmp`, `/run/user`, `/dev/shm`, the mission store,
  the vault and the index are empty tmpfs; inside the workspace, the
  directories above a hidden one are pinned so it cannot be moved away;
* the workspace's `.git` is pinned in place (a mount point cannot be
  renamed or replaced) and its config, hooks, info, modules, worktrees and
  commondir are read-only; missing control directories are created empty
  first so they are protected too. After every command, planted git
  metadata that host git would run code from (a new repository, a
  `commondir` redirect, a new or changed gitlinked nested repository, read
  from the index without running git) is moved aside and reported (exit
  125); ordinary commits still work;
* under `unshare` the command runs in a nested user namespace, so those
  mounts are locked and cannot be unmounted;
* a `unimatrix` drone may delete its own scratch files: a command of exactly
  the form `rm -rf /tmp/NAME` (literal names directly under the private
  `/tmp`) is taken out of what the classifier judges (`scratch_cleanup`), and
  runs as the system's `rm` with `--preserve-root=all --one-file-system`.
  The rest of the command is judged as before. Variables, globs, deeper or
  relative paths, a workspace under `/tmp`, commands that mention mounts, and
  drones without the sandbox or inside OMP get no exemption;
* a command refused only because the classifier cannot read it does not run
  and does not end the task the first two times (`UNJUDGED_REWRITES`): the
  drone is told to do it plainly. Anything recognised as consequential, and
  the third unreadable command, waits for a person;
* the launcher and its helpers come from fixed system directories, never
  the caller's PATH; a workspace that overlaps the install, or is home,
  `/` or a shared temp directory, is refused;
* the command gets an allowlisted environment (plus names listed in
  `BORG_SANDBOX_ENV`); credential-looking prefix matches and any URL with
  userinfo are dropped;
* timeouts and aborts kill the whole contained tree;
* with no working backend the shell is refused unless the operator sets
  `droneSandbox: "off"` (or `BORG_SANDBOX=off` for `borg-sandbox`).

Network stays available (dependency installs); credentials do not.

### OMP drone tools

Every tool call of an OMP drone is classified by lower-cased name and input
shape: `bash` (contained form only, in the workspace), `eval` and any other
tool that carries code or a program to run (refused), writes (every path
field, nested edits, output keys and `file:` URLs must resolve inside the
workspace and off git control files and the Collective's data) and the
rest (paths they name may not be under home outside the workspace, `/proc`,
`/sys`, `/dev`, runtime and shared temp directories, or the store, index
and vault). `~`, `@` and URL-scheme paths are refused because the boundary
cannot see how the host expands them.

## Interfaces

* **Web** (`unimatrix web`, loopback only, per-run token): Queen chat with
  Markdown/code rendering and session management, Command Center (missions,
  waves, tasks, live drone telemetry from a long-poll feed, deploy/start/
  stop/resume/cancel), Unimatrix graph, Collective Memory (search, triage,
  capture), Assimilation, Sentinel (approval queue with the blocked command),
  Settings (providers, models, roles). Everything shown comes from the
  backend; absent data is shown as absent, never simulated.
* **Terminal**: `unimatrix chat` (Queen with the same mission tools),
  `unimatrix gather` (read-only command-centre frame).
* **OMP**: `second-brain.ts` (memory injection, capture, checkpoint) and
  `borg/drones.ts` (`/drones`), writing the same mission store. On every
  write OMP merges, under the lock, the one-way facts other processes may
  have recorded (stop requests, approvals and rejections, spent approvals,
  cancel requests, usage), so a stale in-memory copy cannot erase them.
