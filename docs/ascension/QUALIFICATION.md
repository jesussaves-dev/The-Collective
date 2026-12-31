# Production qualification report, 2026-12-30

Branch `integrate/final-ascension`. Not merged, not deployed: the cutover needs the owner's approval.

## Verdict

**Qualified for supervised use. Not qualified to verify its own work without a person.** Limits, containment and
honest reporting held in the last two live missions. The independent review passed in neither of them, and three
defects below are behind that. Recommendation: fix D1 and D2, show one live mission whose review completes, then cut
over.

## Live missions

| | Mission I | Mission II | Wave 3 |
|---|---|---|---|
| Id | `swarm-myatj8yc4d04` | `swarm-myayeiasf7b8` | `swarm-myazma6qdfd1` |
| Limit held | no, about 10.7 times the daily limit | yes, 72% used | yes, 97% used |
| Drone tokens | at least 628,317 | 43,461 of 60,000 | 194,887 of 200,000 |
| Drones finished | 1 of 5 attempts | 3 of 3 | 8 of 8 (one without a report) |
| Tokens left for review | none | yes | 48,822 used of 50,000 kept |
| Independent review | never ran | ran: FAIL | ran: INCONCLUSIVE, twice |
| Recorded result | unverified | rejected | unverified |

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
sixth (Mini Flip) gave no report; the assistant answered it from the source. This is not the mission's independent
review, which did not complete.

| | Defect | Evidence | Effect |
|---|---|---|---|
| D1 | A tool call written as plain text is accepted as a drone's report. | `g1-miniflip` is `done` with a `<tool_calls…>` text as its result | A task without an answer counts as finished |
| D2 | Reviewers get earlier reports without the tasks' titles or questions. | Both reviewers searched for the titles; no file or note holds them | `audit-b` spent all its tool calls on that and opened no cited line. The brief also wrongly told them to look at the titles |
| D3 | Every step pays for the whole conversation again, and the rule keeps two such prompts plus the report. | Tools withdrawn after 2 steps (`g1`), 4 (`audit-a`) and 5 (`audit-b`) with 25,000 tokens each | Three reports per reviewer do not fit in 25,000 tokens. The same rule stopped Mission II's drone |

D1 and D2 are small changes in `harness/agent.py` and `brain/brain.py`. For D3, plan one report per reviewer or about
twice the share. None is fixed here: 5,113 tokens of the allowance remain, too few to show a fix live.

## Known limits

- Token use reported by OMP is a lower bound. Under limits OMP drones are refused unless `allowUnmeteredDrones` is set; they can
  use `write` but not `edit`.
- Drones started by OMP's own `task` tool run with that session's configuration, and an OMP session acting as the Queen
  is not counted in the Queen's pool.
- A parallel shell command can race the extension's path check. The sandbox does not have this gap for shell commands.
- A drone's shell has network access, in rehearsals too. `BORG_DRONE_CMD` is the operator's own program and is not checked.
- Calls in flight can pass a token limit slightly, by the error of their estimate.
- The budget grants for Mission II and Wave 3 were entered by the assistant from the owner's chat messages; the grant
  records say so.

## Cutover, when approved

Not performed. Production stays on `main` at `ce1404e`. Read from its source, it has no usage ledger and no per-call token
limits, so do not start autonomous missions from production before the cutover.
