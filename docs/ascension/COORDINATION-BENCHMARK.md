# Who coordinates: premium session or inexpensive coordinator

## First round: two routine tasks

Two small development tasks on `c20f031`, each done twice with the same goal text, models, checks,
independent review and final human gate. In both arms a premium session (claude-opus-5-6) held the
responsibility and the same inexpensive models worked (muse-ember-1.1 implements, hy4-flash reviews).

- **premium-led**: the premium session writes the contract and calls `start`, `collect`, `check`, `review`
  and `integrate` itself.
- **inexpensive**: `brain dev draft` (muse-ember-1.1) writes the contract, `brain dev drive` (plain code) runs
  it; the premium session reads the contract, the report and the patch.

Real runs, measured from the host's session records, not from what the models reported.

| Task | Arm | Premium requests | Cached input | Cache write | Output | Premium cost | Time | Worker tokens | Known worker cost |
|---|---|---|---|---|---|---|---|---|---|
| run timing | premium-led | 14 | 646,445 | 71,000 | 9,999 | $0.897 | 328 s | 105,653 | $0.0115 |
| run timing | inexpensive | 8 | 147,370 | 23,566 | 4,604 | $0.310 | 229 s | 130,834 | $0.0165 |
| review history | premium-led | 11 | 473,882 | 61,898 | 6,566 | $0.721 | 526 s | 173,216 | $0.0135 |
| review history | inexpensive | 7 | 157,920 | 31,425 | 3,885 | $0.361 | 225 s | 133,417 | $0.0153 |

Both tasks together: premium cost $1.619 against $0.671 (59 % less), premium output 16,565 against 8,489
tokens (49 % less), time 854 s against 454 s. hy4-flash has no recorded price, so worker cost is a lower bound.

Quality: all four patches passed tests written before the runs and never shown to any arm, and the development
suite. None needed a correction. Reading the patches, the premium-led one was the simpler of the two for
run timing (the other had needless fallbacks); for review history the inexpensive one was slightly leaner.

Limits: two tasks, one run per arm, both routine and small. Time also depends on provider load. Nothing here
says how the arms compare on complex or sensitive work, which the router does not give to inexpensive models.

## Second round: three tasks of rising difficulty

Historic bug fixes redone from a base without the later history, one run per arm (code of `d88069f`, same models).
The tests that came with the original fix were held out: no arm was shown them, and all of them were applied to the
patch afterwards. At the base, each set fails.

| Task | Arm | Premium requests | Output | Premium cost | Time | Worker tokens | Known worker cost | Reached the human gate | Held-out tests |
|---|---|---|---|---|---|---|---|---|---|
| stale resume (small) | premium-led | 14 | 7,326 | $0.646 | 219 s | 67,418 | $0.0053 | yes | 60/60 |
| stale resume (small) | inexpensive | 9 | 4,922 | $0.367 | 146 s | 83,029 | $0.0076 | yes | 60/60 |
| one name lookup (medium) | premium-led | 12 | 9,377 | $0.888 | 474 s | 151,289 | $0.0144 | yes | 40/40 |
| one name lookup (medium) | inexpensive | 15 | 13,282 | $0.842 | 680 s | 207,487 | $0.0280 | yes, second run | 40/40 |
| judge whole reports (hard) | premium-led | 19 | 20,284 | $1.706 | 1,317 s, cut off | 382,978 | $0.0423 | no | 103/103, patches joined by hand |
| judge whole reports (hard) | inexpensive | 13 | 12,661 | $1.209 | 765 s | 371,546 | $0.0566 | no | 103/103, patches joined by hand |

What it shows:

- The saving shrinks as the work gets harder: 43 % on the small task, 5 % on the medium one (and slower). The hard
  one has no finished pair, so it gives no saving at all: the benchmark's own time limit ended the premium-led arm.
- The premium cost is mostly the premium session itself (reading, its own probes, cached input), not the workers.
- Neither arm finished the hard task, for the same reason: each contract had a check that also fails on the
  untouched base inside the sandbox (tests of terminal prompts behave differently under `BORG_DRONE=1`). That used up
  corrections no worker could turn into a pass. The skill now says to rule this out first.
- The medium task's first inexpensive run was wasted: the contract fitted the implementer's brief but not the
  reviewer's. `plan`, `create` and `draft` now refuse such a contract before a worker is paid.
- On the hard task the premium session's own reading found a defect that the held-out tests and the inexpensive reviewer
  both missed (an unrequested restore of an old result next to a new `reportChecked`). The final premium
  reading is worth its price on such work.
- On the hard task the drafter rated one part high risk, which needs premium. The premium session lowered it to
  medium. `risk` is the contract author's judgement; the class that comes from the paths and `sensitive` tags cannot be
  lowered that way.

Limits: one run per arm, so these are indications, not rates. Provider load and a dropped connection affect the
times; the small task ran while tests ran on the same machine. hy4-flash has no recorded price.
