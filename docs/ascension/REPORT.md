# Operation Unimatrix — Collective Ascension: candidate report

Branch `ascension/collective-unimatrix`, built 2026-12-30 from `main`
`a2a7e51` and the candidate branches `candidate/op02-unified-consciousness`,
`candidate/borg-autonomy-repair`, `candidate/unimatrix-op02`,
`candidate/unimatrix-op03-web-ui`, then extended by the Final Ascension
round (same day). For owner review; not merged, no release.

**What "qualified" means here.** Everything below was run in a disposable
Linux container (Python 3.13, Node 22, util-linux 2.39, running as root,
no systemd as PID 1) against synthetic vaults, synthetic credentials and a
synthetic loopback model provider (`tests/fake_provider.py`). No real
model, provider account, OMP install, production vault, browser or
hardware was used. Where those are needed, a local qualification script is
provided instead; see "Qualify on your own machine". Unverified parts are
listed at the end.

## What changed

1. **One Collective.** OP02 (protocol 2.0/schema v3) and the autonomy repair
   (shared mission store, cross-process ownership, standalone Queen) are
   reconciled on one `brain.py`; the standalone Unimatrix harness runs on
   that same brain. `index/swarms/<id>.json` is the only mission state for
   OMP, terminal and web.
2. **Autonomous Queen within limits.** Concurrency 3, dispatches 12,
   failures 4 per mission by default, plus retries, review reserve, cost and
   token limits, stop/resume/cancel, held tasks, automatic wave advance,
   provider-reported usage. The Queen cannot approve anything.
3. **One contained executor for every drone** (Final Ascension).
   `bin/borg-sandbox` runs drone shell commands in user + mount + PID
   namespaces for `unimatrix` drones and for drones inside OMP alike: OMP
   drone bash must be sent as `<borg-sandbox> -c '<command>'`, drone `eval`
   and other command-running tools are refused, and every path a drone tool
   names is checked (writes stay in the workspace; reads stay off home,
   `/proc`, runtime directories and the Collective's own data).
4. **Global resource accounting** (Final Ascension). Every settled dispatch,
   from any mission and interface, appends to
   `index/swarms/usage-ledger.jsonl`. Daily limits
   (`globalMaxCostUsdPerDay`, `globalMaxTokensPerDay`) hold across missions,
   reserve for drones still in flight, and refuse executors that cannot
   report usage unless the operator opts in (`allowUnmeteredDrones`).
5. **Cross-interface cancellation** (Final Ascension). A stop or cancel from
   the web, terminal or `brain swarm` kills a standalone drone's whole
   process group, and blocks every further tool call of a drone running
   inside OMP, which then can only report back.
6. **Restart recovery** (Final Ascension). Each mission records its runner
   (pid, boot id, start time) and each drone's identity. After a crash,
   shutdown or reboot, the next interface continues the mission; orphan
   drones are ended first; a human stop or cancel is never undone; a live
   runner is never doubled.
7. **Long sessions** (Final Ascension). The Queen's prompt is bounded by
   automatic, extractive compaction (no model call; raw history kept).
8. **Borg web interface** on live endpoints; a service mode
   (`unimatrix web --url-file`) and an optional OpenRC service for Artix.
9. Docs: [architecture](ARCHITECTURE.md), [install, migration and
   rollback](INSTALL.md), [plan and checkpoints](PLAN.md).

## Test results (container, synthetic)

| Suite | main `a2a7e51` | first candidate | this branch |
|---|---|---|---|
| Python (`pytest tests`) | 167 passed, 1 failed (root-only chmod test) | 554 passed, 7 skipped | 596 passed, 8 skipped, 0 failed |
| Node (`node --test tests/*.mjs`) | 30 passed | 49 passed | 54 passed |
| Sentinel TS/Python parity | — | 250/250 | 260/260 |

The 8 skips: production-tree isolation and baseline-parity checks that need
the owner's production tree (absent by design), one permission test that
cannot fail as root, and the jsdom web check unless `UNIMATRIX_JSDOM` points
at a jsdom install.

## Qualification runs (container, synthetic; reports in this directory)

| Run | Script | Result |
|---|---|---|
| Web UI against a live synthetic backend (jsdom, every view, real API) | `scripts/qualify_webui.py --dom <node_modules>` | 21/21 checks ([webui-dom](webui-dom-2026-12-30.json)) |
| Endurance: 30 concurrent missions / 120 drones; a 400-turn Queen session | `scripts/qualify_endurance.py` | 11/11 checks ([endurance](endurance-2026-12-30.json)): 12.1 s, hub RSS 27.8 → 35.9 MB peak, fds 5 → 5, no leftover processes, one ledger row per dispatch; turn p50 7.9 → 13.5 ms, RSS 57.7 → 59.5 MB after warm-up, last prompt 24,446 chars with a 40,000-char compaction limit |
| Migration and rollback on a synthetic copy of an install at `main` (vault, history, index, a legacy mission) | `scripts/qualify_migration.py` | 15/15 checks ([migration](migration-2026-12-30.json)): vault byte-identical both ways, same notes and search hits, legacy mission preserved byte-for-byte, a new mission runs after migration, old code runs after rollback |
| Host prerequisites (no init system needed) | `scripts/qualify_host.sh` | host qualified (unshare backend) |
| Crash, shutdown and reboot recovery with real processes (SIGKILL of a runner, orphan drones) | `tests/test_recovery.py` | 5/5 |

The jsdom check proves the views render and talk to the real API; it is not
a browser. No screenshots exist (see "Not verified here").

## Independent review

Four rounds by separate reviewer agents with no part in writing the code,
each reproducing findings against the real tool path.

* **Rounds 1 and 2** (first candidate): self-approval by editing the store,
  classifier bypasses, unclassified git/gh operations, stale OMP
  write-back, NaN limits, a CPU-spinning lock, `umount` out of the
  `unshare` sandbox, planted `.git` hooks. All fixed with tests.
* **Round 3** (Final Ascension changes): replacing `.git` from inside the
  sandbox, a PATH-planted `python3` running the launcher uncontained, a
  drone rewriting the sandbox when the workspace is the install, OMP write
  and command tools other than `bash` passing unchecked, cancelling one OMP
  drone halting its siblings, recovery undoing a human cancel, a second
  runner after recovery, daily limits overrun by concurrent dispatch,
  missed credential variables, compaction losing middle history and putting
  quoted text in the system role, timeouts leaving the command running, a
  malformed ledger row disabling limits, quoted mission-control verbs, the
  endurance script reading a real index. All 14 fixed with tests
  (`4985da1`, `1912ad9`).
* **Round 4** (re-review of those fixes): host git still reachable through a
  `commondir` redirect, a nested repository staged as a gitlink, missing
  control directories and a new repository; a fake `readlink` on PATH; a
  workspace inside the install or equal to home; reads of runtime and temp
  directories; certificates and git identity dropped from the
  environment; the contained tree surviving a killed launcher; a busy lock
  allowing a second runner; mission verbs built by backticks, globs, braces
  or `xargs`; more OMP tool shapes. All fixed with tests (`e737582`);
  the reviewer's proof-of-concept attacks were re-run and now fail.

## Performance (same container, same run; `scripts/bench_ascension.py`)

Raw numbers: [bench-final](bench-final-2026-12-30.json) (main and this
branch measured in one run), [first candidate](bench-2026-12-30.json).

| Measure | main | first candidate | this branch | Target |
|---|---|---|---|---|
| `bin/brain --help` (median of 9) | 79 ms | 70 ms | 62 ms | < 1 s |
| `unimatrix --help` | — | 30 ms | 24 ms | < 1 s |
| Web server ready (start → `/api/status` 200) | — | 133 ms | 106 ms | < 1 s |
| Web RSS at ready / after 120 API calls | — | 29.3 / 32.1 MB | 29.3 / 32.1 MB | < 150 MB |
| Web idle CPU (10 s, no browser attached) | — | 0.0 % | 0.0 % | < 1 % |
| API latency p50 / p95 | — | 1.5 / 18.2 ms | 1.5 / 19.2 ms | — |

Running `brain/brain.py` directly as a script costs ~120 ms here because
Python recompiles the entry module each call; `bin/brain` (what OMP and
users run) imports it from cached bytecode. Each contained command now
also reads the workspace's git index once (to detect planted gitlinks);
that cost was not separately measured.

## Known limitations

* **Inside OMP, containment covers what the extension can see.** OMP drone
  bash runs in the sandbox and drone file tools are path-checked, but a
  stop or cancel takes effect at the drone's next tool call (OMP gives an
  extension no way to abort a subagent), and a per-task cancel reaches an
  in-process subagent only when OMP tells the extension which spawn it came
  from, or its name is unique; otherwise only a mission stop halts it.
  Tool classification is by name and input shape and fails closed for
  unknown command runners; a new OMP tool that writes through an unusual
  input key could still need adding.
* **Unmetered drones.** OMP drones and `BORG_DRONE_CMD` templates without a
  result file report no usage. When any limit is set they are refused
  unless `allowUnmeteredDrones` is true, in which case their usage is
  simply not counted. Daily limits use UTC days.
* **Drone-written repositories.** The sandbox pins `.git` and makes its
  control files read-only, and every contained command is followed by a
  check that moves aside planted git metadata (new repository, `commondir`,
  new or changed gitlinked nested repositories). Hooks that live in the
  worktree itself (husky's `.husky/`, the pre-commit framework's config)
  are ordinary project files a drone may edit: review drone changes before
  committing in a repository that uses them. Untracked nested repositories
  a drone creates are left alone; do not run git inside one without
  checking its config.
* The classifier is not a proof; the sandbox is the boundary. Network stays
  open inside the sandbox, so a drone can send out workspace contents (not
  credentials, the vault or the store).
* A drone workspace may not be the install itself, contain it, sit inside
  it, or be home, `/` or a shared temp directory. Develop the Collective on
  a separate checkout (`git worktree add`).
* The store lock is advisory (unlink-then-create steal of a stale lock has a
  narrow race when two waiters steal at once). Heartbeats older than 60 s
  are treated as a dead owner even if its pid lives (a suspended laptop).
* Some web responses include absolute paths in task notes and checkpoints
  (loopback-only, token-protected UI).
* Hand-written `unimatrix compact` summaries still enter the prompt with
  system authority (they are written by the operator's own model call);
  automatic digests do not.
* The sandbox needs Linux with bubblewrap or unprivileged user namespaces;
  elsewhere drones get no shell unless the operator opts out.

## Qualify on your own machine

These run locally against synthetic data and never touch `~/collective`:

```sh
sh scripts/qualify_host.sh --tests                 # prerequisites + both suites (Artix/OpenRC or any Linux)
python3 scripts/qualify_migration.py --json /tmp/mig.json
python3 scripts/qualify_endurance.py --missions 30 --turns 400
python3 scripts/qualify_webui.py --dom <dir with node_modules/jsdom> --screenshots /tmp/shots   # screenshots need Playwright + a browser
```

## Not verified here

* Any real model or provider (streaming, timeouts, quotas, caching) — only
  the synthetic provider.
* The OMP extension inside a running OMP, and OMP drones end to end; only
  its Node tests (with a mocked host) ran. Whether OMP expands `~` or `@` in
  tool paths, and which ids it gives a subagent's context, is unknown; the
  boundary refuses or ignores what it cannot verify.
* The web UI in a real browser: no screenshots and no responsive-layout
  check in a rendering engine (no browser in this container;
  `scripts/screenshot_views.py` captures desktop, tablet and phone sizes
  and has not been run).
* Artix Linux itself and a real `openrc-run`: the OpenRC script was only
  sourced and checked under `sh`; the container has no systemd as PID 1,
  so no systemd dependency was exercised, but it is not Artix.
* bubblewrap (only the `unshare` backend ran), macOS, Ubuntu's AppArmor
  user-namespace restriction, a non-root operator for the newest sandbox
  tests.
* Recovery after a real machine restart (simulated by changing the boot id).
* Anything on the owner's machine, production install or hardware
  (BananaOS work included).
