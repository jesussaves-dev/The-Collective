# Migrating an existing Collective, and rolling back

For a new install use `install.sh` and the [user guide](../USER-GUIDE.md).

**Status:** the migration was rehearsed on a restored copy of the owner's
`~/collective`; see the last section of QUALIFICATION.md. Every step that
changes a production install is its owner's decision.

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
SIGTERM, which parks running missions until you start them again.
Not tested under a real `openrc-run` (see REPORT.md).

## Evaluating from a checkout without installing

```sh
git clone https://github.com/jesussaves-dev/The-Collective.git ~/collective-dev
cd ~/collective-dev
python3 -m pytest -q tests          # expect: all pass; skips name what the host lacks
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

1. Stop writers (including OMP sessions and any web service). Record the old
   revision, executable paths, extension path and all root/vault/db overrides.
   Keep a private, offline snapshot of the complete data tree, including
   `vault/.brain`, `index/`, sessions, local project registry and any external
   vault or index. Keep credentials in the existing provider store, not Git.
2. Stage the candidate in a separate checkout. Never merge unrelated private
   and sanitized histories to deploy it. Copy the frozen data into a private
   staging root, without hard links or symlinks back to live state. Keep the
   original installation intact. Disable mission auto-resume during evaluation.
3. Point `UNIMATRIX_ROOT` at that staging root for **every** interface; remove
   stale `COLLECTIVE_*`, `UNIMATRIX_VAULT`, `UNIMATRIX_DB` and `BORG_SWARM_DIR`
   overrides unless explicitly mapped to staged paths. Use candidate `bin/`
   first in PATH and load only its `omp-extension/second-brain.ts`.
4. Compare `brain doctor`, `brain list`, representative searches, objectives,
   graph counts and `brain swarm list` against the snapshot. Older revisions
   may not have `swarm`. Rebuild only a disposable copy when testing reindexing.
5. Test a small mission in a separate scratch workspace, not the install.
   After approval, repeat the copy from a fresh frozen snapshot before
   switching the launch paths. Never run both writers against different copies.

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
Without a remote that has the autonomy-repair branch, name the local one with
`--autonomy`.

New settings after migration (all optional): `globalMaxCostUsdPerDay`,
`globalMaxTokensPerDay`, `queenMaxCostUsdPerDay`, `queenMaxTokensPerDay`, `queenWarnTokensPerDay`, `queenWarnCostUsdPerDay`, `allowUnmeteredDrones`, `autoResumeMissions`,
`allowHarnessSource`, `allowRepositories`, `claudeMode`, `claudeSession`, `subscriptionProviders`, `tokenPrices` (see ARCHITECTURE.md). `brain swarm limits` shows every limit, `brain swarm set-limits` changes them one by one; no token or cost limit is set by default. `brain swarm extend` allows more
than a daily limit once (a person, in a terminal). `brain swarm recover [--run]` lists or restarts
missions whose runner ended; they no longer restart by themselves when the web UI starts unless
`autoResumeMissions` is `true`.

`unimatrix timeouts` shows and changes the provider timeouts, `unimatrix internet on|off|check` the internet tools.
`unimatrix usage` shows tokens, cache hits, cost and waiting time. `unimatrix claude on|off|status` switches Claude mode, which
needs the official `claude` program, signed in with a Claude plan (`claude auth login`).
For general web search, run [SearXNG](https://docs.searxng.org) on this machine with its JSON format enabled, then
`unimatrix internet --search-url http://127.0.0.1:8888`.

## Rollback

Stop the candidate and its drones. Preserve its entire data tree separately,
including unfinished missions and the spending ledger. Restore the old PATH,
OMP extension, provider settings and data paths together, then restart with
the untouched old installation. Compare doctor, list and search to the
pre-switch results. Do not delete new missions or overwrite newly written
notes: reconcile post-switch work separately before resuming writes.

## Screenshots of the web views

To reproduce the views on a machine with a browser:

```sh
python3 -m pip install playwright && python3 -m playwright install chromium
python3 scripts/screenshot_views.py --out docs/ascension/screenshots
```

The script starts `unimatrix web` on a disposable synthetic root and saves
one PNG per view.
