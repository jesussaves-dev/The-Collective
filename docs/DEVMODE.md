# Development mode

Architect → contract → inexpensive implementer → checks → independent reviewer → bounded correction → human.

`devmode/` is a library of records and rules. It is not a scheduler, daemon, memory or authorization system: work is
executed by existing missions (`brain swarm`) or by whichever agent session asks for the next step, and protected
actions go through the Collective's existing gates. The workflow is adapted from ideas in OpenFactory (MIT, Agently);
no OpenFactory code is included.

## Rules every module follows

- Python standard library only. No module imports `brain` or `harness`; what they need from there (command
  authorization, sandboxed execution, human approval) is passed in as a callable. No network access.
- Errors a caller can act on are `devmode.DevError(code, message)`. Records from outside (contracts, registry, reports)
  are data: unknown fields, wrong types, NaN/infinite/negative numbers and booleans used as numbers are refused.
- No provider, model or vendor name in code, apart from the default `disabledFamilies: ["claude"]`.
- Unknown is never zero: an unknown price, cost or token count stays `None` and is reported as unknown.
- No record contains prompts, model output, credentials or file contents; reports carry digests, counts and short
  findings.

## Contract (`contract.py`)

```json
{"version": 1, "id": "slug", "title": "...", "goal": "...", "repository": "/abs/path", "base": "<40 hex>",
 "tasks": [{"id": "slug", "kind": "implement|test|docs|refactor|fix|investigate", "goal": "...",
            "owns": ["src/a.py", "docs/"], "reads": ["src/b.py"], "dependsOn": [], "nonGoals": [],
            "acceptance": ["..."], "checks": ["unit"], "risk": "low|medium|high", "sensitive": []}],
 "checks": [{"id": "unit", "argv": ["python3", "-m", "pytest", "-q", "tests/test_a.py"], "timeoutSeconds": 120}],
 "review": {"independence": "family|model", "maxCorrections": 1},
 "budget": {"maxTokens": 400000, "maxUsd": null, "maxAttempts": 8}}
```

- `validate(raw) -> dict`: normalized copy with defaults filled in, or `DevError("contract", ...)` naming the field.
  Defaults: `reads/dependsOn/nonGoals/sensitive` empty, `risk` low, review `{family, 1}`, `maxAttempts` 8.
  Required: everything else, except that `maxTokens` and `maxUsd` may be null (not both).
- Limits: 1–16 tasks, 1–50 `owns` (none for `investigate`), 1–10 `acceptance`, 1–10 checks per contract, at least one
  check per task except `investigate`, strings ≤ 2000 characters, goal ≤ 4000, `maxCorrections` 0–3, `maxAttempts`
  1–50, `timeoutSeconds` 1–600. Slugs: `[a-z0-9][a-z0-9-]{0,47}`.
- Paths are relative POSIX paths in normal form; a trailing `/` owns a directory. Refused: absolute, `..`, `.`, empty
  parts, backslash, control characters, glob characters, and any part equal to `.git` (any letter case).
- Dependencies exist and are acyclic. Two tasks with overlapping `owns` must be ordered by `dependsOn` (transitively),
  so unordered tasks can run in parallel.
- `digest(contract)`: sha256 hex of canonical JSON of the normalized contract.
- `owns(task, path) -> bool`.
- `classify(task) -> {"class": "routine|moderate|complex|sensitive", "reasons": [...]}`: any `sensitive` tag or a path
  part that names authorization, credentials, sandboxing, boot, migration or update code → sensitive; risk high,
  > 8 owned entries or an owned top-level directory → complex; risk medium, kinds `implement`/`refactor` with > 3 owned
  entries, or > 2 dependencies → moderate; else routine. A contract author cannot lower a class, only raise it.
- `brief(contract, task_id, role, *, findings=None, digest=None) -> str`: the complete prompt for `implementer`,
  `corrector` or `reviewer`; deterministic; at most 8000 characters. A contract that does not
  fit is refused; review findings are cut to the room left, most severe first, and the brief says how many.
- `check_briefs(contract)`: `plan`, `create` and `draft` refuse a contract with a task whose brief would be too long
  for any role, or leaves a corrector less than 1000 characters for findings, before a worker is paid.

## Workflows (`workflow.py`)

A workflow is a JSON template with parameters that compiles to a contract. `compile_workflow(template, params) -> dict`
(a validated contract), `load_builtin(name)`, `builtin_names()`. Templates live in `devmode/workflows/*.json`:
`{"version": 1, "name", "description", "params": {"name": {"type": "string|path|paths|argv|sha|integer",
"required": true, "default": ...}}, "contract": {...}}`. A string that is exactly `"${name}"` is replaced by the value
with its type; `${name}` inside a longer string accepts only `string`, `path`, `sha`, `integer`. One pass: substituted
values are never expanded again. No expressions, conditions, loops, environment or file access. Unknown, missing or
unused parameters are refused. Built in: `feature` (implement → tests → docs), `bugfix`, `docs`.

## Models (`models.py`)

Operator-owned registry, `dev-models.json` beside `borg-settings.json`; no registry, no selection.

```json
 {"version": 1,
 "policy": {"disabledFamilies": ["claude"],
            "roles": {"implementer": {"capabilities": ["code", "tools"], "prefer": [],
                                      "minContextTokens": 100000}}},
 "models": [{"id": "provider/model", "family": "slug", "tier": "economy|standard|premium",
             "capabilities": ["code", "tools", "review"], "contextTokens": 200000,
             "price": {"input": 0.1, "cachedInput": 0.01, "output": 0.4}, "billing": "metered|subscription",
             "trainsOnData": false, "source": "operator", "observed": "2027-01-01"}]}
```

- Prices are USD per million tokens or null. A missing tier is `premium`; `trainsOnData` other than `false` excludes
  the model.
- A role policy may set `minContextTokens` (a positive integer; optional, with no default, so an absent field
  imposes no floor). A model whose `contextTokens` is smaller is excluded for that role, with a reason naming
  `minContextTokens`; other roles are unaffected. `needed_tokens` is spending over the whole attempt, not a
  context size, so it never excludes a model for having a smaller `contextTokens`.
- `load_registry(raw) -> registry` validates. `select(registry, role, task_class, *, needed_tokens, max_usd=None,
  exclude_models=(), exclude_families=(), min_tier=None, grant=None, outcomes=None) -> {"model": entry|None,
  "refusal": code|None, "estimateUsd": n|None, "needsGrant": bool, "considered": [{"id", "verdict", "reason"}]}`.
  `needsGrant` is true when the model was eligible only because of the grant.
  Roles: `implementer`, `corrector`, `reviewer`. Class → starting tier: routine, moderate: economy; complex, sensitive:
  standard. Cheapest suitable tier first; within a tier: the role's `prefer` order, then expected cost per accepted
  result (known before unknown), then id. Acceptance rates count only from 5 recorded attempts. With `max_usd` set, a
  metered model with an unknown price is not eligible. A subscription model's marginal cost is 0 and labelled as such.
- `outcomes` is `{id: {"attempts", "accepted"}}`. A reviewer attempt counts as accepted when it delivered a
  verdict, pass or fail alike, also when a later review replaced it, so reviewers are not rewarded for passing.
- `grant` is `{"families": [...], "maxTokens": n, "maxUsd": n|None}`, recorded by a human gate. Without one, no premium
  model and no disabled family is ever returned: the refusal is `needs-premium-approval` if one would have qualified,
  else `no-model`.
- `escalate(registry, role, task_class, failure, current, **same) -> decision`: failure `quality` → next tier up;
  `transport`, `quota` → another model of the same tier, never a higher one; `budget`, `refused` → no model. The result
  adds `"escalation": {"from", "to", "why"}`.

## Usage (`usage.py`)

A usage record: `{"input", "cachedInput", "output"}` token counts or None, `"usd"` or None, `"basis":
"actual|estimated|subscription|unknown"`, `"source": "ledger|reported|none"`. `cachedInput` is part of `input`.
Committed tokens of a record are `input - cachedInput + output`, with an unreported `cachedInput` counting as 0
(caching is never assumed). An agent loop re-reads its cached context on every request, so cached input does not
commit again. Every token budget, reservation, forecast, total and comparison uses committed tokens;
`committed_tokens(usage)` is that definition, and `partial_tokens(usage)` applies it to the reported parts of a
partial record. Pricing still charges cached input at the cached price.

- `normalize(raw) -> usage`; `price(usage, model_entry) -> usage` fills `usd` from prices, basis `estimated`, only when
  input and output are known, never replacing an actual cost.
- `totals(attempts) -> {"tokens", "cachedTokens", "usd", "unknownTokens", "unknownUsd", "byModel", "byRole", "byTier"}`:
  `tokens` are committed tokens; cached input is reported separately as `cachedTokens` (also in each bucket). Unknown
  entries are counted, not added as zero.
- `remaining(budget, attempts) -> {"tokens", "usd", "attempts", "exhausted": [..]}`: the token remainder is over
  committed tokens. An attempt with unknown usage counts as its `reservedTokens`.
- `forecast(attempts, remaining_steps) -> {"tokens", "usd", "basis", "samples"}`; None with fewer than 3 samples of the
  role. Forecast tokens are committed tokens.
- `effectiveness(run_summaries, baseline=None) -> dict`: premium share of committed tokens, accepted at first review,
  corrections, committed tokens per accepted task, and `cachedTokens` reported separately. Savings are only given
  against a supplied baseline of the same work.
- `timing(created_at, attempts) -> {"wallSeconds": W, "workerSeconds": {ROLE: S}}`: how long one run took. `W` is the
  seconds from the run's creation (`createdAt`) to the latest finish (`finishedAt`) of any attempt, or null when no
  attempt has finished. `S` is, per role, the sum over that role's finished attempts of finish minus start
  (`startedAt`); a role without a finished attempt is absent. Finished means settled with any outcome (submitted,
  failed, refused, or a recorded review); an open attempt adds nothing. When a clock went backwards a duration counts
  as 0, never negative: each attempt's duration is floored at 0 before it is added to the sum, and `W` is floored at 0.
  JSON values stay unrounded numbers; only the text line rounds (whole seconds to the nearest).

## Workspace (`workspace.py`)

- `create(repo, base, dest, patches=()) -> Path`: independent clone (`--no-hardlinks`, no remotes, no alternates) at
  detached `base` with `patches` applied. The source repository's working tree, index, refs, config and worktree list
  do not change.
- `collect(repo, base, patches, checkout, owned, *, include_ignored=False) -> {"patch": bytes, "digest", "files": [...],
  "ignored": [...], "binary": [...]}`: compares the files in `checkout` with base + patches using only the trusted
  repository's git directory, a temporary index and a temporary object directory. The checkout's own `.git`,
  attributes filters, hooks and config are never executed. `owned` is a predicate; a change outside it is
  `DevError("ownership")`. Refused: gitlinks, submodules, nested `.git`, symlinks pointing outside the tree, special
  files, patch > 2 MiB, > 200 files. Ignored files are reported, not collected, unless `include_ignored` is set (then
  `ignored` is `[]`); `binary` lists the changed paths whose patch is binary. The combined patch used for integration
  is collected with `include_ignored=True`, and the accept summary marks binary files as such.
- `digest(patch) -> sha256 hex`.
- `verify(repo, base, patches, checks, runner, dest) -> [{"id", "ok", "exit", "seconds", "outputSha256", "tail"}]`:
  runs each check in a fresh checkout. `runner(argv, cwd, timeout) -> (exit, output bytes)` is supplied by the caller,
  which authorizes and sandboxes it; a runner that raises is a failed check. `tail` ≤ 2000 characters.

## Runs (`run.py`)

`RunStore(directory)`; one run is `<directory>/<id>/events.jsonl`, append-only, each line with `seq`, `at`, `prev`
(sha256 of the previous line), fsynced under an exclusive `flock`. Files 0600, directories 0700. State is
`reduce(events)`; nothing else is stored, apart from patches as `<id>/patches/<digest>.patch`. An incomplete last line
is a crash during append and is dropped on the next append; any other damage is `DevError("corrupt")` and the run is
read-only. The hash chain detects damage, not tampering by the same user.

Task states: `pending → implementing → submitted → verified → approved`, with `correcting` after a failed check or
review, and `blocked`. Run states: `active`, `paused`, `awaiting-human`, `accepted`, `rejected`.

- `create(contract) -> state`; `load(id)`; `list()`.
- `start_attempt(id, task, role, decision, reserved_tokens) -> attempt`: the intent is on disk before anything is
  launched. Refused when dependencies are not approved, the budget would be exceeded, the task has an open attempt, or
  the role does not match the task state. A reviewer's model must differ from that of every implementer and corrector of
  the task, and its family too under `independence: family`. Under a USD cap (run or grant) a start needs a known
  estimate; an attempt counts as its known cost, else its estimate. Grant caps differ: usage is self-reported by
  the calling agent, so for grant enforcement each attempt is charged `max(effective committed tokens, reservedTokens)` and
  `max(known usd, estimateUsd)` (unknown only when both are unknown), while the run budget keeps accepting reports
  as known-else-estimate. A reviewer attempt cannot be settled as `failed`/`quality` (that would bypass the
  correction count); its judgement goes through `review`, other failure kinds stay allowed.
- `finish_attempt(id, attempt, outcome, usage, patch=None)`; outcome `submitted|failed|refused`, failure kind
  `quality|transport|quota|budget`.
- `record_checks(id, task, digest, results)`; `record_review(id, attempt, digest, verdict, findings, usage)`: both must
  name the task's current digest. A new patch voids earlier checks and reviews. Findings are strings or
  `{"severity": "high|medium|low", "file", "line", "problem"}`, at most 50; a `pass` cannot carry a high finding.
  Every task's run state also preserves `reviews`: one `{attempt, digest, verdict, findings}` entry per recorded
  review, oldest first, rebuilt from the events; `review` stays the verdict object for the current change (null once a
  new change is submitted) and submitting a new change does not clear `reviews`. `brain dev status` shows the
  preserved reviews in its JSON `tasks` entries and as review/finding lines in its text output.
- After `maxCorrections` corrections a further failure pauses the run for a human; `resume` allows each blocked task one
  more. Corrections are never reset. Budgets are not extended: reject the run and plan a new one.
- An attempt left open by a crash is `open`: it keeps its token reservation, counts as an attempt, is never repeated
  automatically, and is settled by `reconcile(id, attempt, outcome, usage)`.
- `next_steps(state) -> [{"action": "implement|check|review|correct|integrate|human|reconcile", "task", ...}]`: all
  steps that can go ahead now, so unordered tasks run in parallel.
- `record_integration(id, digest, results)`: all approved patches together on the base, all checks; only then
  `awaiting-human`. A failure pauses the run.
- `decide(id, decision, digest, authorize, grant=None)`: `accept` (from `awaiting-human`), `reject` (any time before the
  end), `resume` (from `paused`) or `premium`. `authorize(decision, run_id, digest) -> identity` is the Collective's
  human gate, called without the lock, and raises to refuse. The digest is `decision_digest(state, decision, grant)`:
  the integrated change for accept and reject, the granted amounts for premium. Accepting records the decision; it does
  not merge, push or install anything.

## Driver (`drive.py`)

`drive` runs a contract without a model in charge. It repeats: read
`next_steps`, do each step, until nothing is left that code may do. Everything
below is code; no model is asked what to do next.

| Step | What the driver does |
|---|---|
| implement, correct | start, checkout, launch, submit; the worker's usage is settled from its own event stream |
| check | the task's checks, in a fresh clone, sandboxed |
| review | start, checkout with the change as `DEV-CHANGE.patch`, launch, record the verdict |
| integrate | all patches together, every check |
| reconcile | only for attempts the driver itself launched: end the orphan, settle it `interrupted` |
| decide, paused | stop: a person decides |

- One driver per run (`flock` on `drive.lock` in the run's directory). Up to
  `--parallel` workers; checks and integration run one at a time. The store is
  only written from the main thread.
- Launch records are `launch/<attempt>.json` in the run's directory, written
  before the worker starts. An open attempt without one was started by someone
  else: the driver leaves it and stops with `needs: reconcile`.
- Failures. `transport` and `quota`: `start` picks another model of the tier.
  `interrupted`: the same model may be used again. `budget` (token or time
  limit): retried once per task and role, then the task stops. Work that
  `collect` refuses (no change, a file outside the contract, a symlink):
  `quality`, and the refusal is added to the next worker's prompt. More
  quality failures in a row than `maxCorrections`, or four failures of any
  kind in a row for one task and role, stop the task (`needs: attention`).
- A reviewer's verdict is the last JSON object in its final text with exactly
  `verdict` and `findings`. No such object, one the store refuses, or a pass
  from a reviewer that inspected nothing: `transport`.
- A worker may spend at most four reservations, and never more than the run's
  budget has left once the limits of the workers already running are set aside.
  A budget whose remainder is unknown starts nothing.
- A contract with an `investigate` task is refused: it has no change to check.
- A refusal from `start` (`no-model`, `budget`, `needs-premium-approval`) ends
  that task, not the others. The driver never grants anything.
- SIGINT and SIGTERM end the workers, settle them `interrupted` and exit.
- It ends with a report for the senior reviewer, at most 6 KiB as JSON:
  `run, status, needs, command, tasks[], integration, usage, notes[]`. `needs`
  is one of `decision`, `premium-approval`, `reconcile`, `no-model`, `budget`,
  `attention`, `null`; `command` is the exact command for it. Each task has
  `id, status, models, attempts, corrections, files, findings` (findings
  clipped). Patches are never in it: `brain dev patch` shows them.

Host interface: `launch(model, workspace, prompt_path, *, mark, max_tokens,
timeout, record, stop) -> {failure, reason, text, inspected, usage}` and
`end_orphan(identity)`.

## Drafting a contract (`draft.py`)

`draft --goal TEXT --repository DIR --base REV --out FILE` lets an inexpensive
model (role `coordinator`, class `routine`) write the contract. It reads a
disposable checkout of the base and answers with the contract as JSON. Code
then sets `version`, `repository`, `base`, `budget` (from flags or the
defaults) and `review` (independence `family`); the model cannot. An answer
that does not validate, or names a check the host refuses, goes back with the
error, at most twice. Every check also runs once on the base; the results are
shown, not judged, since a check may name a test still to be written.

`FILE.usage.json` keeps what drafting cost; `create FILE --coordination
FILE.usage.json` records it in the run (`coordination_recorded`), where it
counts towards the budget and the totals.

The senior reviewer reads two things: the contract before `create`, and the
report with the patch before a person decides.

## Command line (`cli.py`)

OMP and the standalone harness use the same command, `brain dev`, and the same store (`<swarm store>/dev/`).
`main(argv, host) -> exit code`; `host` is supplied by `brain.py` and has `store_dir`, `registry_path`, `is_drone`,
`preflight(argvs)` (raises when a check is not authorized or there is no sandbox; called before a contract is created
and before anything is verified, so a broken environment never counts as a failed check), `run_command(argv, cwd,
timeout) -> (exit, bytes)` (authorized and sandboxed, also with `BORG_SANDBOX=off`) and `authorize(decision, run_id,
digest) -> identity` (the human gate: a terminal, plus the approval broker where required). Every command takes `--json`. Exit codes: 0 done, 1 refused or failed, 2 usage.

| Command | Does |
|---|---|
| `plan FILE` / `plan --workflow NAME --param K=V ...` | Validates, shows tasks with class and the model that would be chosen, and shows the reviewer that would be chosen; says when a premium grant would buy a change nobody could review independently; writes nothing |
| `create` (same arguments) | Creates a run |
| `next RUN [--recovering]` | Steps that can go ahead now |
| `start RUN TASK [--model ID] [--reserve N]` | Records the attempt and its model |
| `brief RUN TASK` | Prompt for the task's open attempt |
| `checkout RUN TASK DIR` | Workspace for the open attempt: base, dependency patches, and the task's own patch for corrector and reviewer |
| `submit RUN ATTEMPT --workspace DIR` / `--failed KIND` / `--refused`, `[--usage JSON] [--reconcile]` | Collects the change and settles the attempt |
| `check RUN TASK` | Runs the task's checks in fresh checkouts |
| `review RUN ATTEMPT --digest D --verdict FILE [--usage JSON]` | Records the verdict |
| `integrate RUN` | All approved patches together, all checks |
| `patch RUN [--task T] [--out FILE]` | The integrated (or one task's) patch |
| `decide RUN accept\|reject\|resume\|premium [--families A,B --max-tokens N --max-usd N]` | Human gate; before a premium grant is confirmed it shows, per open task, who would work and review under it and warns when nobody could review or the tokens left after the tasks listed before it do not cover both; a USD limit in the grant is not part of this preview, only enforced at `start` (each attempt under a grant reserves at least 60,000, and no worker is started with more than the grant has left) |
| `status [RUN]`, `usage [RUN]`, `models`, `workflows` | Read only; `usage RUN` also carries the run timing: JSON key `timing` (`wallSeconds`, `workerSeconds`) and a `time:` text line right after `attempts:` (`time: wall=<W>s <role>=<S>s ...` in alphabetical role order, whole seconds rounded to nearest, or exactly `time: unknown` when no attempt has finished; an open attempt adds nothing and a backwards clock is floored at 0) |

`--model` narrows the selection to one registered model; it never bypasses the policy. The role follows from the task's
state. A start after a `transport` or `quota` failure takes another model of the same tier; from the second correction
on, the next tier up. Inside a drone every command that writes is refused.
