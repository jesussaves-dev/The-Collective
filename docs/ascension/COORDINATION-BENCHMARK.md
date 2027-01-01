# Who coordinates: premium session or inexpensive coordinator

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
