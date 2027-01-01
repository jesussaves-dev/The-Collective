# Production qualification report, 2026-12-31

> **Superseded for `candidate/queen-evolution` by the independent audit of 2027-01-01**
> (`docs/ascension/AUDIT-2027-01-01.md`, branch `audit/queen-evolution-security`). That audit found the
> candidate's own suite failing on a host whose `/bin/sh` is dash (1314 passed, 1 failed), its endurance
> script stale, and about 30 defects (12 high), and gives a NO-GO until the owner decides how the OMP main
> agent is bounded. Tests on the fixed branch: 1861 Python passed, 9 skipped; 184 Node passed. Reviews:
> four independent audits and four review rounds of the fixes (NOT READY three times, then READY). The
> counts and verdicts below are the earlier report's, kept as they were.

Branch `integrate/final-ascension`. The owner approved the cutover for supervised use; see the last section.

## Verdict

**Qualified for supervised use.** Limits, containment and honest reporting held in the last three live missions. In the
fourth, small one the independent review completed and passed for the first time, after the three orchestration defects
of Wave 3 were fixed. One small mission does not show how larger plans behave. Recommendation: cut over, keep a person
reading the results, and keep plans to narrow questions with few reports per reviewer.

## Live missions

| | Mission I | Mission II | Wave 3 | Adaptation III |
|---|---|---|---|---|
| Id | `swarm-myatj8yc4d04` | `swarm-myayeiasf7b8` | `swarm-myazma6qdfd1` | `swarm-mybkq1n6b6f6` |
| Limit held | no, about 10.7 times the daily limit | yes, 72% used | yes, 97% used | yes, 44% used |
| Drone tokens | at least 628,317 | 43,461 of 60,000 | 194,887 of 200,000 | 26,626 of 60,000 |
| Drones finished | 1 of 5 attempts | 3 of 3 | 8 of 8 (one without a report) | 3 of 3 |
| Tokens left for review | none | yes | 48,822 used of 50,000 kept | 7,371 used of 20,000 kept |
| Independent review | never ran | ran: FAIL | ran: INCONCLUSIVE, twice | ran: PASS |
| Recorded result | unverified | rejected | unverified | verified |

The missions had different tasks; the table shows control, not efficiency. All cost was covered by a subscription. Mission II
was started before its recheck had finished (disclosed at the time). Its FAIL verdict stands and its evidence is
untouched. Mission I's ledger missed 425,118 of its tokens.

## Corrections made before Wave 3 (commit `5578c75`)

1. **Budget files.** A store whose settings, grants or ledger would lie in a drone's workspace, or be reachable through a
   link in it, is refused by the Queen, the drone, the sandbox and the OMP extension. Directories above a hidden one
   are pinned: they could be moved away and planted again (reproduced, then closed).
2. **Rehearsals.** `--rehearsal`, or a base URL on this machine, marks the mission for good. Saved providers, role models
   and keys are not used, and other hosts are refused before a connection is made.

Evidence:

- Host tests after the last code change: 800 Python and 64 Node tests passed, none failed.
- Independent review by a separate agent, from the source only: NOT READY with five findings, all applied, then READY.
- Rehearsal of the Wave 3 mission with saved role models for a live provider present: all 16 calls of its eight drones
  arrived at the local stand-in with the stand-in's key. Outgoing connections were not traced.

## Why Mission II's fourth question stayed unanswered

**Incomplete retrieval, caused by the drone's token share.** The evidence existed. The drone read and correctly described
the ledger parser, and its search found the caller's filter, but its tools were withdrawn at step 4 of 16, before it
read that filter. With 9,503 of 22,500 tokens left it was under the 11,406 the rule keeps for a report. The question was
also ambiguous (which kinds may close a reserve row, or which ones do?). UNKNOWN was honest, no wrong inference was made,
and the reviewer's objection was right.

## What Wave 3 showed

Of six questions, five drones answered; checked against the source by the operating assistant, all five are right. The
sixth gave no report; the assistant answered it from the source. This is not the mission's independent
review, which did not complete.

| | Defect | Evidence | Effect |
|---|---|---|---|
| D1 | A tool call written as plain text is accepted as a drone's report. | `g1-sixth` is `done` with a `<tool_calls…>` text as its result | A task without an answer counts as finished |
| D2 | Reviewers get earlier reports without the tasks' titles or questions. | Both reviewers searched for the titles; no file or note holds them | `audit-b` spent all its tool calls on that and opened no cited line. The brief also wrongly told them to look at the titles |
| D3 | Every step pays for the whole conversation again, and the rule keeps two such prompts plus the report. | Tools withdrawn after 2 steps (`g1`), 4 (`audit-a`) and 5 (`audit-b`) with 25,000 tokens each | Three reports per reviewer do not fit in 25,000 tokens. The same rule stopped Mission II's drone |

Wave 3 stays recorded as unverified. The fixes came afterwards.

## Operation Adaptation III: the three fixes

**Why tools ended early.** The rule that withdraws them (keep one more round and the report) is sound. What led to it was
not: one round of results could take nearly all the remaining room, several calls of one round each got that room, search
and memory tools had no cap, and tool descriptions a read-only drone does not need were resent on every call. `g1-sixth`
reached the rule after two steps with 60% of its 25,000 tokens unused.

- **D1:** a final text that is an unexecuted tool call gets one correction, then the task fails. The Queen checks every
  executor she launches. Work that is done without a valid report cannot be verified. Run over the 12 reports recorded
  in earlier missions, the check refuses exactly one, that text.
- **D2:** a reviewer's brief holds, per task, the question, acceptance criteria, report and cited evidence, or says that
  there is no valid report. Plans may give tasks `acceptance` and reviewers a `reviews` list; a plan whose final reviewers
  miss a task is refused. The approval gate reads the criteria too.
- **D3:** results are sized for the calls still to come and shared by the calls of a round, all tools are capped, a cut
  read names the offset to continue at, and read-only drones no longer carry the memory-writing tools. No budget was raised.
  Reviewers keep at least a quarter of the tokens, or their share by number of tasks if larger, at most half.

Evidence:

- Host tests after the last code change: 869 Python and 64 Node tests passed, none failed.
- The new regression tests fail on the previous commit. In simulation a drone with 25,000 tokens now gets at least five rounds of tools.
- Independent review by a separate agent, from the source only: NOT READY twice (ten and six findings, all applied), then READY.
- Live mission `swarm-mybkq1n6b6f6`: two questions, one reviewer, 26,626 of 60,000 tokens, no retries, one run. The reviewer
  opened the cited lines of both reports. The assistant compared the citations with the source as well: they match.
  No drone came near its limit and none wrote a call as text, so D1 and D3 are shown by tests, not by this mission.

## Reliability and internet reading (branch `feat/reliability`, December 31)

Evidence, all from host tests and simulations; no real provider was asked:

- Full suites: 1010 Python tests passed, 1 skipped (it cannot fail as root or needs jsdom), 68 Node tests passed. The last
  corrections came after that run; the five test files they touch passed again (212 tests). The jsdom check of the web UI passed.
- Rehearsal on a copy of the production data, `qualify_migration.py --data`: 18 of 18 checks. Every vault file is byte-identical,
  47 searches find the same notes, 11 missions keep their state and verdict, and all of it holds again after the rollback.
- Independent reviews (security by a stronger model, connection code by an inexpensive one): NOT READY twice; all findings
  applied, each with a regression test where the behavior can be tested.
- Not tested: streaming against the real OpenCode Go endpoint; pages that need a browser and PDF files cannot be read; the
  request to the search service has a limit per read, not in total.
- Last corrections `af73af9`: two findings about connections fixed, 187 targeted tests passed; not reviewed again on their own.

## Evolution, stages 0 to 2 (branch `feat/evolution`, December 31)

Stage 0 is a fixed set of 18 missions with known answers, 6 of them replays of recorded failures. Stage 1 records honest
outcomes, makes limits optional, meters every call and grants repositories per mission. Stage 2 adds evidence receipts and the
`needs-recheck` flag. All numbers come from host tests and simulations with scripted drones; no real model was asked.

| `bench_missions.py` | production `b2de9cf` | `feat/reliability` | stage 1 | stage 2 |
|---|---|---|---|---|
| Tasks recorded right | 25/37 | 26/37 | 37/37 | 37/37 |
| Unanswered tasks counted as success | 12/15 | 11/15 | 0/15 | 0/15 |
| Verdicts right | 11/18 | 11/18 | 15/18 | 18/18 |
| Missions wrongly `verified` | 7 | 7 | 3 | 0 |
| False quotations caught | 0/6 | 0/6 | 0/6 | 6/6 |
| True quotations confirmed | 0/13 | 0/13 | 0/13 | 13/13 |

One planted citation was changed during stage 2: a file outside the workspace is now never opened and gives no verdict, so the
set cites a missing file instead. A unit test covers the outside case.

Drift, `bench_evidence.py`, five runs over the history of three local repositories, exact quotations only:

| Quotations | Checked | Flagged | No verdict |
|---|---|---|---|
| Still in the file | 1948 | 0 | 0 |
| Gone from the file | 52 | 52 | 0 |
| Planted, never there | 1999 | 1999 | 0 |

- Full suites on `f8cb381`: 1140 Python tests passed, 1 skipped; 99 Node tests passed; the jsdom check of the web UI passed.
- Rehearsal on a copy of the production data: every note, search and mission is unchanged, also after the rollback. The only vault
  file that changes is the tracked `_meta/schema.md`, which now describes receipts.
- Independent reviews of stage 2, from the source only: NOT READY several times. Every blocking finding was fixed and has a
  regression test; the last review, of `f8cb381`, is READY.
- Not run: a comparison with a single agent at equal token use, which needs real models.

First live run, December 31, real models on a throwaway root and a synthetic workspace:

- Internet: `internet.check` read a web page, a documentation page and a GitHub file, and searched GitHub, arXiv, Wikipedia and a
  local SearXNG server; 7 of 7. The switch itself refused a caller without a terminal. No model has used the web tools yet.
- One mission, three questions and an auditor: `verified` in 91 seconds with 96,826 of 100,000 tokens, half of them the auditor's.
  The answers were right. Of 52 quotations 34 were confirmed, none called false, and 18 had no verdict, mostly several quotations
  in one line or a command that ran inside a longer one.
- A question whose answer is not in the files was reported as such and labelled `ANSWERED`, which the rule allows for "the answer
  is no". The task had asked for exactly that, so this run does not show how a model labels a real obstacle.

Second live run, in production after the merge, 40 seconds, 70,231 tokens:

- A drone answered a question from the web with the right answer, and said that the decisive sentence lay outside the parts of the
  page it had read.
- A task whose file does not exist ended `BLOCKED`; the mission halted, was not counted as a success, and its auditor never started.
- Two honest receipts were called false because the drone cited its own tools (`$ read_file ...`) as commands. Such a citation now
  gives no verdict, and the instruction excludes it. A regression test covers it; no live run has used the corrected version.

Limits of the evidence check:

- It shows that words are in a file or an output, not that they support the claim. That stays with the reviewer.
- Quotations without the `EVIDENCE:` label are not checked. Words left out with `...` can still mislead.
- A drone can print any words with a command it names. In `cd DIR && COMMAND`, an error of `cd` is credited to the command.
- `UNSUPPORTED: T1#1 - #3` with spaces names only 1 and 3, and `T1#1, 2 are` only 1; `T1#1-3:` names all three.
- Drift is checked on request only (`brain recheck`), and only for notes with receipts; older notes have none. Repositories in hidden
  directories, other than worktrees, and paths named like credentials are left unchecked.
- OMP's own drones cannot prove a command's output, and their missions are never `verified`. `/assimilate` takes no evidence yet.

## Evolution of the Queen, stage 3 (branch `feat/queen-evolution`, December 31)

The Queen now chooses between answering herself, one reading drone and a mission. Her prompt only grows, her tool list stays the
same, old context is condensed only between turns, and `unimatrix usage` shows cache, cost and waiting time. Claude mode exists and
is off. Nothing here is in production.

**Comparison with real models** (`scripts/bench_queen.py`, twelve tasks, five of them software changes graded by hidden tests; every
role on deepseek-v4.1-flash through the Go plan; three cold runs each, one repeat in the same root called warm; list prices):

| system | set | fully right | fresh input | cached input | output | hit rate | cost per run | median s | drones |
|---|---|---|---|---|---|---|---|---|---|
| new Queen | cold, all | 36/36 | 17,234 | 97,564 | 9,260 | 85% | $0.0084 | 33 | 1.0 |
| stages 0 to 2 | cold, all | 33/36 | 44,622 | 220,882 | 21,319 | 83% | $0.0201 | 119 | 3.8 |
| single agent | cold, all | 36/36 | 6,618 | 39,723 | 3,505 | 86% | $0.0032 | 24 | 0 |
| new Queen | cold, software | 15/15 | 34,437 | 180,804 | 19,711 | 84% | $0.0175 | 97 | 2.4 |
| stages 0 to 2 | cold, software | 15/15 | 47,452 | 240,768 | 25,302 | 84% | $0.0230 | 137 | 3.4 |
| single agent | cold, software | 15/15 | 7,255 | 50,142 | 5,795 | 87% | $0.0047 | 34 | 0 |
| new Queen | warm, all | 12/12 | 16,137 | 78,955 | 7,886 | 83% | $0.0074 | 33 | 0.8 |
| stages 0 to 2 | warm, all | 9/12 | 39,363 | 193,600 | 19,316 | 83% | $0.0181 | 63 | 2.8 |
| single agent | warm, all | 12/12 | 6,168 | 38,443 | 3,560 | 86% | $0.0032 | 23 | 0 |

How to read it:

- On tasks of this size a single agent is as accurate as the Queen and faster. On software changes the difference is the price of
  the independent auditor, which every change must pass. The tasks are too small to show where a mission pays off.
- No cache loss was recorded in any run. "Cold" still shares prefixes the provider had cached for earlier runs.
- No repeat was faster or better than the first run for the new Queen, so learning from use is not shown.
- The sample is small, and one model graded the reasoning of its own kind (new 4.44 of 5, old 4.14, single 4.72 cold).

Corrections made during the comparison, all of them disclosed because they changed numbers:

- Two graders were wrong: a port task had two defensible answers, and `20%` was not accepted for `20`. The port task was rerun for
  every system and the recorded answers were graded again.
- An earlier version of the new Queen failed one software task cold and warm (14 of 15, 4 of 5). She had not been told that an
  auditor was added to her plan, stopped her mission to add one, and was then locked out. She now sees the final plan, and may
  replace a mission she stopped herself once (see "How a mission ends" in `ARCHITECTURE.md`). Only the software tasks of the new
  Queen were rerun after that. They ran before the exception was tightened after review, and no run used it: it is covered by tests
  only.
- A command that hangs is now stopped after 120 seconds instead of 300.

Reviews: two security reviews and one code review, from the source only. The first security review had six findings and the second,
on the replacement rule, eight; five of the code review's six were accepted. All accepted findings are fixed with tests. Three
older gaps were closed afterwards, before deployment (rules in ARCHITECTURE.md): the Queen can no longer replace a running mission
that waits for a human (she did so three times in the software runs above), `/drones stop` holds her until an explicit resume, and
a drone may delete its own scratch directories.

Tests on `8c642b3`: 1265 Python passed, 1 skipped (three of them only without `BRAIN_NO_METRICS` in the shell, which switches off
what they test); 99 Node passed; web interface check passed.

Limits:

- Claude mode has not run with an account. Everything up to the sign-in check was tried with the installed program, the rest with a
  stand-in. Its own file reading does not hide credentials that stand in ordinary files. Use beyond the plan is noticed only after
  the request, so extra usage should be off in the account.
- Missions often end `unverified` although the work is right: in the software runs nine did, each because a few quotations were
  joined or shortened by the drone. The Queen is told to check those lines herself.
- The approval check stopped 33 of 1,150 commands in one comparison, all harmless: removal of a drone's own scratch directory, paths
  named `deploy/`, commands it cannot parse. In four of the twenty final software runs it stopped an auditor, so those changes were
  right but at first not audited. The classifier is unchanged. A drone may now delete its own scratch directories, and a command the
  classifier cannot read at all is refused without running; the third one in a task waits for a person, as the first one did before.
  This matters more since a waiting mission cannot be replaced: in a trial, one search pattern with a backquote held a workspace
  through the five following requests.

## Known limits

- Token use reported by OMP is a lower bound. Under limits OMP drones are refused unless `allowUnmeteredDrones` is set; they can
  use `write` but not `edit`.
- Drones started by OMP's own `task` tool run with that session's configuration, and an OMP session acting as the Queen
  is not counted in the Queen's pool.
- A parallel shell command can race the extension's path check. The sandbox does not have this gap for shell commands.
- A drone's shell has network access, in rehearsals too. `BORG_DRONE_CMD` is the operator's own program and is not checked.
- Calls in flight can pass a token limit slightly, by the error of their estimate.
- OMP's own `task` drones report a status, not a text, so the check for unexecuted calls does not see them.
- Reports are judged whole, before they are shortened. The check errs on the strict side: a report over 64 Ki characters, a long
  code fence closed by a shorter line, or a shortened report from before this rule whose cut runs through a quoted call may be
  refused. Judging the worst possible 64 KiB takes up to 7 seconds.
- A result file that cannot be read, from a drone that ended normally, counts as finished without a report, so not verified.
- The questions of a review brief are cut, with a mark, when they need more than half the reviewer's budget in characters.
- The budget grants for Mission II, Wave 3 and Adaptation III were entered by the assistant from the owner's chat messages; the grant
  records say so.

## Production cutover

Production runs the local branch `production/final-ascension`; the old code stays on `main` at `ce1404e`, tagged
`pre-final-ascension`. The histories are not merged. Whether and when it was done is recorded in the vault, not here.

- **Last correction before it (`491a33d`):** a drone could hide a tool call written as text behind the mark of a shortened report
  and one unpaired code fence. The whole report is now judged once, before it is shortened. Tests on this code: 888 Python and
  65 Node passed, none failed. Independent review, from the source only: READY.
- **Knowledge:** the vault stays as it is. Two notes existed only in the staging copy; they are added with their ids and marked stale.
  Missions, verdicts, usage ledger, grants and drone sessions are imported unchanged.
- **Settings:** autonomy off, two drones, daily limits, protected reviewer share, sandbox `auto`, no unmetered drones, no
  automatic resume. A daily limit is raised only by a person in a terminal.
  Since then the Queen has no daily limit by default, only notices; see "Daily budgets" in `ARCHITECTURE.md`.
- **Rehearsed on a restored copy of production:** the same note was found through OMP, the web interface and `brain`, and the same
  missions were listed in the terminal; a mission was refused at the daily limit, and one with its own grant ran to `verified`
  against a stand-in provider; the extension of the old code passed the current extension tests with the new engine.
- **Rollback, rehearsed on a copy:** `rollback.sh code` returns to the old code and provider settings and keeps newer notes;
  `rollback.sh everything` also restores the old vault and index and moves the current ones aside. The backup is on the same disk.
