# Operation Unimatrix — Collective Ascension: candidate report

Branch `ascension/collective-unimatrix`, built 2026-12-30 from `main`
`a2a7e51` and the candidate branches `candidate/op02-unified-consciousness`,
`candidate/borg-autonomy-repair`, `candidate/unimatrix-op02`,
`candidate/unimatrix-op03-web-ui`. For owner review; not merged.

**What "qualified" means here.** Everything below was run in a disposable
Linux container (Python 3.13, Node 22) against synthetic vaults, synthetic
credentials and a synthetic loopback model provider
(`tests/fake_provider.py`). No real model, provider account, OMP install,
production vault, browser or hardware was used. Those parts are listed as
unverified at the end.

## What changed

1. **One Collective.** OP02 (protocol 2.0/schema v3) and the autonomy repair
   (shared mission store, cross-process ownership, standalone Queen) are
   reconciled on one `brain.py`; the standalone Unimatrix harness runs on
   that same brain. The standalone pool store (`harness/swarm.py`,
   `.unimatrix/swarm-state.json`) is retired; `index/swarms/<id>.json` is
   the only mission state for OMP, terminal and web.
2. **Autonomous Queen within limits.** Concurrency 3, dispatches 12,
   failures 4 per mission by default, plus retries, review reserve, cost
   and token limits, stop/resume/cancel, held tasks, automatic wave
   advance, provider-reported usage. The Queen deploys and waits on
   missions through tools; it cannot approve anything.
3. **Provider-independent drones** (`unimatrix drone`), per-role models,
   training-enabled models refused, OS-sandboxed shell.
4. **One authorization policy at the execution boundary**, TS and Python
   pinned to the same 250 cases; human-only, single-use, task-bound
   approvals; the blocked command shown to the human.
5. **Borg web interface** built from `frontend/prototype/test.html`'s look
   on live endpoints: Queen chat, Command Center, Unimatrix graph,
   Collective Memory, Assimilation, Sentinel, Settings.
6. Docs: [architecture](ARCHITECTURE.md), [install, migration and
   rollback](INSTALL.md), [plan and checkpoints](PLAN.md).

## Test results (container, synthetic)

| Suite | main `a2a7e51` | this branch |
|---|---|---|
| Python (`pytest tests`) | 167 passed, 1 failed (root-only chmod test) | 554 passed, 7 skipped, 0 failed |
| Node (`node --test tests/*.mjs`) | 30 passed | 49 passed |
| Sentinel TS/Python parity | — | 250/250 |
| CLI parity vs main's brain (`test_m4_parity`, `UNIMATRIX_BASELINE_BRAIN`) | — | 4/4 (`--discover` is an intentional OP02 change and excluded) |

The 7 skips: production-tree isolation and baseline-parity checks that need
the owner's production tree (absent by design), and one permission test
that cannot fail as root.

Simulated end-to-end mission (`tests/test_drone.py`): the standalone Queen
runs a three-wave mission through real `unimatrix drone` subprocesses
against the synthetic provider until "All waves complete". Separate tests
drive a drone into a gated command (exit 75, never runs), record the
blocked command, spend a human approval exactly once, and try to escape
the sandbox. These exercise the real code paths; the model is scripted.

## Independent review

Two review rounds by separate reviewer agents with no part in writing the
code, each reproducing findings against the real tool path.

* **Round 1** (after the first build): drones could approve themselves by
  editing the store, the classifier had ~20 bypass shapes, many git/gh
  operations were unclassified, OMP could write back stale state over a
  stop or an approval, spending limits accepted NaN, an empty lock file
  spun the CPU, the Queen could supersede a stopped mission. All fixed
  (commits `e5979ab` … `c707983`), with tests.
* **Round 2** (re-review of the fixes): the `unshare` sandbox could be
  undone with `umount` from inside; more classifier bypasses
  (`g\it push`, `xargs git`, functions, `awk system()` …); a drone could
  plant `.git` hooks/config that later run on the host; re-approval could be
  erased by a stale merge. All fixed (`c2985c5`, `6d1529a`, `56399d2`),
  with tests that try the escapes; verified as root and as an unprivileged
  user.

## Performance (same container, same run; `scripts/bench_ascension.py`)

Raw numbers: [bench-2026-12-30.json](bench-2026-12-30.json).

| Measure | main | OP03 web candidate | this branch | Target |
|---|---|---|---|---|
| `bin/brain --help` (median of 9) | 83 ms | — | 70 ms | < 1 s |
| `unimatrix --help` | — | 24 ms | 30 ms | < 1 s |
| Web server ready (start → `/api/status` 200) | — | 122 ms | 133 ms | < 1 s |
| Web RSS at ready / after 120 API calls | — | 28.4 / 31.9 MB | 29.3 / 32.1 MB | < 150 MB |
| Web idle CPU (10 s, no browser attached) | — | 0.0 % | 0.0 % | < 1 % |
| API latency p50 / p95 | — | 7.0 / 18.2 ms (20 of 120 calls hit endpoints it lacks) | 1.5 / 18.2 ms | — |
| Retrieval bench (`tests/bench.py`, 300 notes) | recall@5 1.00, 13.0 ms | — | recall@5 1.00, 12.2 ms | — |

Running `brain/brain.py` directly as a script costs ~140 ms here because
Python recompiles the 6k-line entry module each call; `bin/brain` (what OMP
and users run) imports it from cached bytecode instead.

With a browser attached, the UI keeps one long-poll open for mission events
and refreshes telemetry every 10 s; that idle cost was not measured (no
browser here).

## Known limitations

* **The `omp` drone executor has no OS sandbox.** Its commands are gated by
  the same boundary policy inside OMP, but a determined drone can still use
  forms the classifier cannot see (code inside scripts it writes, `make`
  targets, `npm test` scripts). Use `droneExecutor: "unimatrix"` for
  untrusted work. OMP drones also spend an approval from any enforced
  mission task rather than only their own task.
* **The classifier is not a proof.** It sees the command a drone sends; it
  cannot see inside script files (`bash x.sh`, `. x.sh`) or build tools.
  For `unimatrix` drones the sandbox is the boundary: no credentials, no
  store, read-only everything outside the workspace.
* Network stays open inside the sandbox (for dependency installs), so a
  drone can send out workspace contents; it cannot reach the operator's
  credentials, vault or mission store.
* OMP does not interrupt a drone that is already running when a stop or
  cancel is requested from another interface; it stops dispatching new ones.
* Usage and cost are what providers report. The `omp` executor writes no
  result file, so missions run through it record no usage; cost limits are
  then not enforced for those dispatches.
* The store lock is advisory (unlink-then-create steal of a stale lock has a
  narrow race when two waiters steal at once).
* Some web responses include absolute paths in task notes and checkpoints
  (loopback-only, token-protected UI).
* `.git` protection covers a workspace whose `.git` is a directory; a linked
  worktree (`.git` file) points elsewhere and is not covered.
* The sandbox needs Linux with bubblewrap or unprivileged user namespaces;
  elsewhere `unimatrix` drones get no shell unless the operator opts out.

## Not verified here

* Any real model or provider (streaming, timeouts, quotas, caching) — only
  the synthetic provider.
* The OMP extension inside a running OMP; only its Node tests ran.
* The `omp` drone executor end to end.
* The web UI in a browser: no screenshots (no browser in this container;
  `scripts/screenshot_views.py` is provided, not yet run). Layout,
  accessibility and responsiveness are checked only by static tests.
* Long-running sessions, many concurrent missions, recovery after a real
  machine restart.
* macOS, bubblewrap (only the `unshare` backend ran), Ubuntu's AppArmor
  user-namespace restriction.
* Anything on the owner's machine, production install or hardware
  (BananaOS work included).
