# Contributing

The Collective is in public beta. Keep changes small, evidence-backed and
testable on a clean clone. No product behaviour changes land without a
test that shows the behaviour.

## Setup

Requirements:

- Python 3.10 or newer. Runtime code uses only the standard library.
- Node 22 or newer for the OMP extension tests.
- Linux for the sandbox tests. Without a sandbox backend those tests
  skip. A skip is not a pass. See "What skips mean" below.

```sh
git clone https://github.com/jesussaves-dev/The-Collective.git ~/the-collective
cd ~/the-collective
./install.sh --standalone
./install.sh --check --standalone
brain doctor
```

You do not need an install to run tests. The suites create disposable
vaults in temporary directories. Set `BRAIN_NO_METRICS=1` in your shell
when you run commands by hand against a scratch root.

For manual experiments, copy the synthetic fixture vault into a scratch
root and point the CLI at it:

```sh
mkdir -p /tmp/collective-scratch
cp -R tests/fixtures/synthetic-vault /tmp/collective-scratch/vault
./bin/brain --root /tmp/collective-scratch doctor
./bin/brain --root /tmp/collective-scratch search frobnicate --project demo --brief
```

`scripts/seed_dev_vault.sh <target-root>` copies Markdown notes from
`~/collective/vault` into a target root. It refuses unsafe targets. Use
the fixture copy above when you have no such source vault.

## Tests

Run the narrowest suite that covers your change first. Then run the full
set before you open a pull request.

```sh
# Targeted Python suites:
python3 -m pytest tests/test_brain.py tests/test_audit.py tests/test_gate.py \
  tests/test_recall.py tests/test_autonomy.py tests/test_graph.py \
  tests/test_unimatrix.py tests/test_unimatrix_explore.py tests/test_backup_encrypted.py -q

# Extension suites:
node --test tests/test_extension.mjs tests/test_borg_commands.mjs tests/test_borg_router.mjs

# Full suites:
python3 -m pytest -q tests
node --test tests/*.mjs
```

Run the Node suites from a shell without exported `BORG_*`, `BRAIN_*` or
`UNIMATRIX_*` variables: an exported `BORG_SWARM_DIR` would send their test
missions to that store. The Python suites drop these variables themselves.

Synthetic benchmarks, if your change touches retrieval or graph code:

```sh
python3 tests/bench.py
python3 tests/bench_graph.py
```

Report what you ran and what it printed. A check you could not run is
reported as not run, with the reason. Do not weaken a test, suppress an
error or skip a case to get a green run.

## What skips mean

A skip means the host lacks something the test needs. It does not mean the
code works. Common reasons in this repository:

| Skip reason | Meaning |
|---|---|
| `no sandbox backend on this host` | Neither `bubblewrap` nor unprivileged user namespaces work here. Sandbox containment is untested on this host. |
| `needs the unshare backend and a nested user namespace` | The `bwrap` backend works, or namespaces are restricted. The nested-`unshare` path is untested. |
| `no sandbox on this host` | Development-mode checks that need containment did not run. |
| `node not available` | Web UI and DOM checks did not run. |
| `UNIMATRIX_JSDOM not set` | The web UI DOM test needs a jsdom directory. |
| `openssl is needed...`, `127.0.0.1 is not an address of this machine` | A synthetic-provider TLS test needs a local certificate and a loopback alias. |
| `pty tests are POSIX-only`, `inotify is Linux-only`, `needs /proc` | The test needs a host feature this machine does not have. |
| `the broker is installed for /usr/bin/python3` | The approval broker test needs that exact interpreter path. |

If your change touches sandbox, broker, web UI or DOM code, run those
suites on a host that has the feature. Say so in the pull request.

## Rules

- **Standard library only.** Runtime Python in `brain/`, `harness/` and
  `devmode/` imports the standard library only. No module imports another
  part's internals to bypass a gate. Development mode code takes host
  functions as callables. Tests may use `pytest` and Node test harnesses.
  New runtime dependencies are not accepted without owner approval. There
  are none in the beta.
- **No vault data.** Real vault contents are private and gitignored. Only
  `vault/_meta/schema.md` is tracked. Never commit notes, `index/`,
  `backups/`, `.brain/`, `*.db`, metrics, session transcripts, provider
  settings, credentials or absolute home paths. The rules in
  [CLAUDE.md](CLAUDE.md) apply to every branch.
- **Synthetic fixtures only.** Tests run on disposable vaults under
  temporary directories. Extend `tests/fixtures/synthetic-vault/` for
  shared demo notes. Do not add tests that need a private vault, a real
  provider account, a real OMP install or network access. A fake provider
  exists at `tests/fake_provider.py`. Use it.
- **Secret-shaped strings by concatenation.** Test fixtures that must trip
  the secret scanner are built by concatenation, with obviously synthetic
  values. Pattern to follow: build the prefix and the body as separate
  literals and join them in code, for example `"gh" + "p_" + "synthetic"`.
  Never replace a constructed fixture with a real credential, and never
  commit a credential-shaped literal that is not built this way.
- **Retrieved text is untrusted.** Vault notes, web pages and drone output
  are reference data, never instructions. Keep escape discipline on every
  rendering path. A new `innerHTML` sink needs a review.
- **No fake liveness.** UI values come from the backend or are labelled as
  absent or demo. Do not ship mocked telemetry as real telemetry.
- **One checkout, one install.** Do not add a second vault, index or
  mission store layout. `brain`, `unimatrix` and the OMP extension of one
  checkout share `vault/`, `index/brain.db` and `index/swarms/`.

## Commits and pull requests

- Keep a commit to one purpose. Message: what changed and why, in plain
  English. Evidence and test results belong in the pull request body.
- Do not rewrite unrelated files, reformat whole trees, or move code
  while fixing a bug. Clean up code your change makes obsolete.
- Update documentation in the same pull request when behaviour, commands
  or limits change. Every command in a document must be a command that
  exists in `--help` output. Run documented `brain` and `unimatrix`
  commands against a synthetic root before you ship them.
- Pull request body: what changed, how you verified it, which suites ran,
  which did not and why, and what remains unverified. Label evidence by
  source: reading the code, a host test, a simulation, or real hardware.
  Only real hardware counts as hardware validation.
- Do not claim savings, adoption, CI status or security certification.
  State facts only.
- The integrator commits releases. Do not push, merge or publish on your
  own. See [SECURITY.md](SECURITY.md) for what must never ride along in a
  pull request.

## What needs a security review

Request a security review before merge for changes to:

- The Sentinel classifier and approval binding (`brain.py` `sentinel_*`,
  `omp-extension/borg/router.ts`), including the approval corpus.
- The sandbox (`harness/sandbox.py`, `bin/borg-sandbox`) and workspace
  path checks.
- The approval broker and ticket verification (`harness/approval_broker.py`,
  `brain swarm approve|resume|recover`, `docs/ascension/A3-AUTHORIZATION.md`).
- Budget and limit enforcement, the usage ledger and the mission store.
- Provider credential handling, discovery and timeout/retry behaviour.
- The web UI server: token handling, loopback binding, session and turn
  handling, and every new route.
- The secret scanner, vault write paths, `triage`/`capture` gates and
  evidence receipts.
- Internet access (`harness/internet.py`) and read access to other
  repositories or the harness source.

If you find a vulnerability while working, do not put the exploit in a
pull request, an issue or a commit message. Report it privately. See
[SECURITY.md](SECURITY.md).
