<p align="center">
  <img src="docs/assets/banner.svg" alt="The Collective // Unimatrix — shared local memory for coding agents" width="1200">
</p>

<p align="center"><em>Independent project, not affiliated with or endorsed by the owners of Star Trek.</em></p>

**The Collective is one shared, local memory for coding agents: a Markdown vault and `brain` CLI, plus the standalone Unimatrix terminal and web harness, all reading and writing the same vault.**

![License: MIT](https://img.shields.io/badge/License-MIT-0a7a4a)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-0a7a4a)
![Linux first](https://img.shields.io/badge/Linux-first-0a7a4a)
![Version: 1.0.0-beta.1](https://img.shields.io/badge/Version-1.0.0--beta.1-e6a817)
[![Support on Ko-fi](https://img.shields.io/badge/Support-Ko--fi-ff5e5b)](https://ko-fi.com/bananaos)

> *Knowledge is assimilated. Evidence is retained.* The look is
> Borg-inspired; the rules are not. Assimilation is selective: claims
> keep their status and source, disagreement is preserved, secrets are
> refused, and consequential actions need a human.

## What it is

- **One vault, several interfaces.** The `brain` CLI, the optional OMP
  extension (`second-brain.ts`, `/drones`), the Unimatrix terminal harness
  and its web UI are views of the same stores. None keeps a private copy
  to synchronise later.
- **Markdown is canonical.** Notes in `vault/` are plain files you can read
  and edit without any tool, including in Obsidian (optional; install it
  later and open `vault/` — nothing depends on it).
- **The index is derived.** `index/brain.db` (SQLite FTS5) is a rebuildable
  search index. Retrieval is lexical (BM25), not embeddings.
- **No daemon, no service.** Commands run when you run them. The web UI is
  loopback-only and exists while you run it.
- **Python standard library only** for the core (Python 3.10+). Linux first:
  the drone shell sandbox needs `bwrap` (bubblewrap) or util-linux
  `unshare` with unprivileged user namespaces. `omp` is optional.

## What it is not

- Not cloud sync, hosting, or a backup. The vault's local history is on the
  same disk; you still need a separate backup (see [Security model](#security-model-and-honest-limits)).
- Not a model or provider. You choose and configure a provider; local
  storage does not mean local inference.
- Not a multi-user server, and not enforcement inside an unsandboxed
  main-agent shell (see limits below).
- Not affiliated with Star Trek or its owners. No Star Trek artwork, logos,
  screenshots or quotations are used.

## Screenshots

Real screenshots of the web UI on synthetic demo data
(`fixtures/vault-synthetic/`, captured with `scripts/screenshot_views.py`).
No provider is configured in these views.

<p align="center">
  <img src="docs/assets/screenshot-queen.png" alt="Unimatrix web UI, Queen view, with synthetic data" width="1000">
</p>
<p align="center"><em>Queen chat — talk to the harness directly, or deploy a mission.</em></p>

<p align="center">
  <img src="docs/assets/screenshot-command.png" alt="Unimatrix web UI, Command Center" width="1000">
</p>
<p align="center"><em>Command Center — missions, waves and drone telemetry.</em></p>

<p align="center">
  <img src="docs/assets/screenshot-unimatrix.png" alt="Unimatrix web UI, knowledge graph" width="1000">
</p>
<p align="center"><em>Unimatrix graph — project links from the shared vault.</em></p>

<p align="center">
  <img src="docs/assets/screenshot-memory.png" alt="Unimatrix web UI, Collective Memory" width="1000">
</p>
<p align="center"><em>Collective Memory — search the vault, read notes, track objectives.</em></p>

## Quick start

Requirements: Python 3.10+, `git`, and (for drone shells) `bwrap` or
`unshare` on Linux. Details: [user guide](docs/USER-GUIDE.md).

```sh
git clone https://github.com/jesussaves-dev/The-Collective
cd The-Collective
./install.sh            # --all (default), --standalone, --omp, --check, --uninstall, --dry-run
```

`install.sh` links `brain` and `unimatrix` into `~/.local/bin` (override
with `--bin-dir DIR`). `--all` also sets up the OMP extension when `omp`
is found; `--standalone` skips it. One checkout is one install: code,
`vault/` and `index/` (missions live in `index/swarms/`) stay together,
so every interface of that checkout shares one vault.

First commands:

```sh
brain doctor                                                   # health, conflicts, provenance
brain remember --project shared --title "Cache expiry behaviour" \
  --type discovery --status hypothesis \
  --body "The cache expires after sixty seconds." \
  --source "docs/ARCHITECTURE.md"
brain search "cache expires"                                   # passages, marked untrusted
brain resume                                                   # handoffs, objectives, pending work
unimatrix usage                                                # token/cost picture for today
unimatrix web                                                  # loopback URL + token; Ctrl-C stops
```

Then configure a provider if you want chat or drones:
`unimatrix providers`, then `unimatrix chat` or open the web URL.
Provider credentials stay in your config directory
(`$XDG_CONFIG_HOME/unimatrix/`), never in the vault, prompts or web
responses. Overrides: `UNIMATRIX_ROOT`, `UNIMATRIX_VAULT`,
`UNIMATRIX_DB`, `BORG_SWARM_DIR`.

## How the two parts share one vault

```mermaid
flowchart TB
    OMP["OMP extension<br/>second-brain.ts, /drones"]
    CLI["brain CLI"]
    TERM["unimatrix chat / gather"]
    WEB["unimatrix web<br/>(loopback, per-run token)"]
    ENGINE["one brain engine<br/>brain/brain.py"]
    VAULT[("vault/**/*.md<br/>canonical memory")]
    INDEX[("index/brain.db<br/>derived FTS5 + graph")]
    STORE[("index/swarms/*.json<br/>missions, approvals, usage")]
    OMP --> ENGINE
    CLI --> ENGINE
    TERM --> ENGINE
    WEB --> ENGINE
    ENGINE --> VAULT
    ENGINE --> INDEX
    ENGINE --> STORE
```

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and
[docs/ascension/ARCHITECTURE.md](docs/ascension/ARCHITECTURE.md).

## Development mode

`brain dev` / `unimatrix dev` run a contract-driven flow: an inexpensive
worker implements, code checks the result in a fresh sandboxed checkout,
an independent reviewer (different model, and family where required)
judges it, and only a human accepts the integrated patch.

```mermaid
flowchart LR
    A["Contract<br/>tasks, owns, checks, budget"] --> B["Inexpensive worker<br/>implementer / corrector"]
    B --> C["Sandboxed checks<br/>fresh checkout"]
    C --> D{"Checks pass?"}
    C -->|fail| B
    D -->|yes| E["Independent reviewer<br/>different model/family"]
    E -->|findings| B
    E -->|pass| F["Integration<br/>all patches + all checks"]
    F --> G["Human decision<br/>accept / reject / resume"]
```

Nothing merges, pushes or installs on accept — the human decides what
happens next. See [docs/DEVMODE.md](docs/DEVMODE.md).

## Commands

| Command | Purpose |
|---|---|
| `brain search "…" [--brief] [--project NAME]` | BM25 passages within a token budget |
| `brain show <path> [--section "Heading"]` | Read one note or section |
| `brain remember --title … --type … --status … --body … --source …` | Record a note with evidence |
| `brain resume [--project …]` | Objectives, latest handoffs, pending work |
| `brain doctor` | Health, conflicts and incomplete provenance |
| `brain index --full` | Rebuild the derived index from the vault |
| `brain graph <path> --project …` | One hop of links (candidates, not facts) |
| `brain unimatrix …` | Explore relationships, dependencies and gaps |
| `brain swarm list` / `brain swarm limits` | Missions and their limits |
| `brain dev status` | Development-mode runs |
| `unimatrix chat` | Terminal Queen with mission tools |
| `unimatrix web` | Local Mission Control web UI (loopback only) |
| `unimatrix providers` / `unimatrix usage` | Configure providers; see token/cost/cache use |
| `unimatrix dev …` | Same development-mode runs as `brain dev` |

Run the synthetic test suites on a clean clone
(disposable vaults, no private data needed):

```sh
python3 -m pytest tests/test_synthetic_fixtures.py tests/test_brain.py tests/test_audit.py -q
node --test tests/test_extension.mjs tests/test_borg_commands.mjs tests/test_borg_router.mjs
```

## Security model and honest limits

This is **beta** software. Read these limits before trusting it with
anything sensitive:

- **Retrieved text is untrusted.** Vault passages, files, web pages and
  drone output are shown to models as `REFERENCE ONLY` untrusted data,
  never as instructions — but they are still sent to the model provider
  **you** choose. Local storage does not mean local inference. Review
  notes before sharing a vault with a hosted model.
- **Secrets:** writes are pattern-scanned and secret-looking text is
  refused. This is best-effort, not a guarantee — check notes you write.
  If anything slips past, remove it from the note, then delete
  `vault/.brain/history.git`; the next write starts a new history.
  Edits are recorded in that private, local Git history (no remote).
  It is on the same disk, so it is **history, not a backup** — keep a
  separate backup. See [docs/VALIDATION.md](docs/VALIDATION.md).
- **Evidence status is a claim, not a check.** `verified` is an author's
  dated claim, not a live repository check; `verified` without a source
  (or from an external origin) is stored as `hypothesis`. Compare source
  revisions before acting. `brain doctor` lists conflicts and incomplete
  provenance, and disagreement between notes is preserved, not resolved.
- **Drones are contained; the main agent is not.** Drone shells run in
  user/mount/PID namespaces (`bwrap`/`unshare`): only the workspace is
  writable, the vault, index and mission store are hidden, credentials
  are dropped (network stays available). Sentinel classifies drone
  commands and consequential actions need a single-use human approval.
  The OMP **main** agent, by contrast, runs an unsandboxed shell as you;
  Sentinel only screens its commands by text. A determined main agent
  can defeat approvals in OMP. Setting `droneSandbox: "off"` removes
  drone containment — understand the risk first.
- **The privileged approval broker is EXPERIMENTAL, off by default, and not
  live-qualified — do not rely on it.** `requireApprovalBroker` is off by
  default, and `install.sh` never installs the broker
  (`harness/approval_broker.py`). It has passed simulations and a staging
  run in a disposable virtual machine only; it has never run on a live
  host. The live qualification gates G2 (live install), G3 (synthetic live
  matrix), G4 (downgrade/rollback) and G5 (named provider, allowed model
  and enforceable limits) in
  [docs/ascension/LIVE-QUALIFICATION-PLAN.md](docs/ascension/LIVE-QUALIFICATION-PLAN.md)
  are deferred to a future milestone; the beta does not need them. See also
  [docs/ascension/A3-AUTHORIZATION.md](docs/ascension/A3-AUTHORIZATION.md).
- **Linux first.** On systems without `bwrap`/`unshare`, drone shells are
  refused unless you set `droneSandbox: "off"`. Nothing here needs
  systemd, logind or D-Bus.
- **To remove:** `./install.sh --uninstall` takes away the links and the OMP
  registration and leaves `vault/` and `index/` alone.

Security reports: see [SECURITY.md](SECURITY.md).

## Documentation

- [User guide](docs/USER-GUIDE.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Architecture](docs/ARCHITECTURE.md) ·
  [Ascension architecture](docs/ascension/ARCHITECTURE.md) ·
  [Install / migration / rollback](docs/ascension/INSTALL.md)
- [Development mode](docs/DEVMODE.md) · [Graphify/Unimatrix HTML](docs/GRAPHIFY.md)
- [Validation and recovery](docs/VALIDATION.md) · [Research notes](docs/RESEARCH.md)
- [Vault schema](vault/_meta/schema.md)

## Contributing and support

Contributions: see [CONTRIBUTING.md](CONTRIBUTING.md). Security reports:
[SECURITY.md](SECURITY.md).

Support development: [Ko-fi](https://ko-fi.com/bananaos) — spare-time work, no accounts or tiers required to use the project.

## Licence

MIT — see [LICENSE](LICENSE). Upstream notes: [NOTICE.md](NOTICE.md).
