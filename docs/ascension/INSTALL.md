# Installing, migrating to and rolling back the Ascension candidate

**Status: not executed anywhere real.** Nothing here was run against the
owner's production `~/collective`, a real vault, a real provider or real
hardware. Every step that changes the production install is the owner's
decision; this branch is never merged by an agent.

## Requirements

* Python 3.10+ (stdlib only), Node 22+ for the OMP extension tests.
* Linux for the drone shell sandbox: either `bwrap` (bubblewrap) or
  util-linux `unshare` with unprivileged user namespaces enabled. Check with
  `unshare --user --map-root-user --mount true && echo ok`. On distributions
  that restrict user namespaces to bubblewrap (Ubuntu 24.04 AppArmor), install
  `bubblewrap`. macOS has neither: `unimatrix` drones then get no shell
  unless `droneSandbox` is set to `"off"` (understand the risk first).
* Optional: `omp` for the OMP extension and the `omp` drone executor.
* No new runtime dependencies, services, daemons or paid components, and no
  init-system dependency: nothing uses systemd, logind or D-Bus.
  `sh scripts/qualify_host.sh` checks a host's prerequisites (add `--tests`
  to run both suites).
* Run drones on a project checkout, never on the Collective install itself:
  the sandbox refuses a workspace that overlaps the install, or that is
  home, `/` or a shared temp directory.

## Artix Linux / OpenRC

Everything runs by hand with no service. To keep the web UI running for one
user, an optional OpenRC service is in `contrib/openrc/`:

```sh
doas install -m 755 contrib/openrc/unimatrix-web /etc/init.d/unimatrix-web
doas install -m 644 contrib/openrc/unimatrix-web.conf /etc/conf.d/unimatrix-web   # set UNIMATRIX_USER
doas rc-service unimatrix-web start
doas rc-update add unimatrix-web default    # optional: start at boot
```

It runs `unimatrix web --url-file ~/.config/unimatrix/web-url` as that
user, loopback only; the access URL with its token is written to that file
(mode 0600), never to the log. `rc-service unimatrix-web stop` sends
SIGTERM, which parks running missions; the next start continues them.
Not tested under a real `openrc-run` (see REPORT.md).

## Fresh install (development / evaluation)

```sh
git clone <your copy of The-Collective> ~/collective-dev
cd ~/collective-dev
git checkout ascension/collective-unimatrix
python3 -m pytest -q tests          # expect: all pass (7 skips)
node --test tests/*.mjs             # expect: all pass
scripts/seed_dev_vault.sh /tmp/collective-dev-vault   # or use fixtures/vault-synthetic
bin/brain --root /tmp/collective-dev-root doctor
bin/unimatrix providers             # configure an OpenAI-compatible provider + per-role models
bin/unimatrix web --root /tmp/collective-dev-root    # prints a loopback URL with its token
```

Provider credentials live in `$XDG_CONFIG_HOME/unimatrix/` (or the
provider's own env var); they never go into the vault, the repo, prompts,
mission files or web responses.

## Migrating an existing Collective (owner-approved step)

What changes for an install at `main` (`a2a7e51`):

| Piece | `main` | This branch |
|---|---|---|
| `brain/brain.py`, `bin/brain` | protocol 2.0 brain | + Sentinel port, Queen API, `brain swarm deploy|run|dispatch|stop|resume|approve|cancel|list|show`; `bin/brain` imports the engine (cached bytecode) |
| `omp-extension/borg/*.ts` | autonomy-repair-era drones/router | one boundary policy (hardened), shared-store merge, stop/held/limit honouring |
| `harness/`, `bin/unimatrix` | absent | standalone Queen, drones, sandbox, web UI, terminal |
| `index/swarms/`, `index/borg-settings.json` | may exist (autonomy repair) | same format; extra fields are preserved by both sides |
| vault, `index/brain.db` | — | unchanged format; the index stays rebuildable |

Steps:

1. **Back up first.** `cp -a ~/collective/index ~/collective-index-backup-$(date +%F)`.
   The vault keeps its own history in `vault/.brain/history.git`; note its
   HEAD too.
2. Record provenance: `git -C ~/collective rev-parse HEAD`, and confirm
   `git -C ~/collective status --porcelain` shows nothing unexpected.
3. Land the branch by your chosen route (review the PR, merge it yourself,
   or cherry-pick). Do not rewrite shared history.
4. `brain index --full` is **not** required (no schema change), but is safe.
5. Restart OMP so the updated extension loads. In a scratch session:
   `/drones status` shows idle; `brain swarm list` returns JSON.
6. Optional: create `index/borg-settings.json` to change limits, for
   example `{"maxCostUsd": 2, "droneExecutor": "unimatrix"}`.
   `droneExecutor: "unimatrix"` is the executor with the OS sandbox.
7. Smoke test with one trivial mission in a scratch repository (never your
   real projects first): `bin/unimatrix web`, deploy a two-task mission,
   watch it advance, approve one gated task, stop and resume it.

Existing missions in `index/swarms/` keep working: unknown fields are
preserved, plan-supplied approval reasons in *new* missions are ignored.

### Rehearse the migration first

`python3 scripts/qualify_migration.py` builds a synthetic install laid out
like `~/collective` from `main` (vault notes and history written by main's
own brain, its index, a mission written by the autonomy-repair Queen),
then follows this section and the rollback below, and checks that vault
files and history are byte-identical, the same notes and search hits are
found, the legacy mission survives and a new one runs, and that rollback
restores the old code's view exactly. It never reads your real install.

New settings after migration (all optional): `globalMaxCostUsdPerDay`,
`globalMaxTokensPerDay`, `allowUnmeteredDrones`, `autoResumeMissions`
(see ARCHITECTURE.md). `brain swarm recover [--run]` lists or continues
missions whose runner ended.

## Rollback

1. Stop any running `unimatrix web`/`chat` (they checkpoint their missions
   on exit) and OMP sessions.
2. `git -C ~/collective checkout <recorded HEAD> -- brain bin omp-extension`
   (or revert the merge commit). Remove `harness/` and `bin/unimatrix` if
   you want the old tree exactly.
3. Missions created under this branch stay readable by the old code (same
   JSON); to be safe, move them aside:
   `mkdir -p ~/collective/index/swarms-ascension && mv ~/collective/index/swarms/swarm-*.json ~/collective/index/swarms-ascension/`
   (only the ones you created during evaluation).
4. Restore `index/` from step 1 of the migration if anything there looks
   wrong, then `brain index --full` and `brain doctor`.
5. Restart OMP; `/drones status` idle, `brain doctor` healthy.

Rollback needs no data migration: the vault format and the index schema are
unchanged, and the mission store only gained optional fields.

## Screenshots of the web views

This container has no browser (the Playwright browser download is blocked
here), so no screenshots were taken. On a machine with a browser:

```sh
python3 -m pip install playwright && python3 -m playwright install chromium
python3 scripts/screenshot_views.py --out docs/ascension/screenshots
```

The script starts `unimatrix web` on a disposable synthetic root and saves
one PNG per view. It was written here but has **not** been run.
