# Provenance of this staging repo

Prepared 2026-12-30 for remote development (Claude Duet). Production
installations were not modified; staging history is fresh so private vault
contents, index, backups, metrics, session state, and credentials are absent.

| Staging ref | Production source | Notes |
|---|---|---|
| `main` | `ce1404e` ("Document Borg qualification evidence…"), tag `borg-v1.0.0-qualified` = `7756408` | Tree imported via `git archive`; sanitized (below); fresh commits. |
| `candidate/borg-autonomy-repair` | `feat/borg-autonomy-repair` `e4b2067` (9 commits over `ce1404e`) | Unmerged candidate; includes `docs/BORG-PRODUCTION-MIGRATION.md`. |
| `candidate/op02-unified-consciousness` | `feat/op02-unified-consciousness` `24fd27f` (1 squash commit over `ce1404e`) | Unmerged candidate. |
| `candidate/unimatrix-main` | standalone unimatrix repo `main` `e2d2ef8` (upstream tag `unimatrix-v1.0.0-qualified`) | Reference snapshot: standalone M0–M6, M6 PASS. Root-layout orphan snapshot branch. |
| `candidate/unimatrix-01-visual-ux` | standalone `dev/unimatrix-01-visual-ux` `666375a` | Unmerged candidate (OP01 + visual UX); parent lineage of OP02/OP03. Root-layout snapshot. |
| `candidate/unimatrix-op02` | standalone `feat/op02-unified-consciousness` `119a2fe` | Unmerged candidate (shared consciousness, protocol 2.0/schema v3). Root-layout snapshot. |
| `candidate/unimatrix-op03-web-ui` | standalone `feat/op03-web-ui` `0f9e696` | Unmerged candidate; complete latest standalone (OP03 web UI `f0a2d92`, hardening `38d49f2`, provider timeout/recovery `4515a1e`, step budgets `0f9e696`). Root-layout snapshot. |

Standalone branches are independent root-layout snapshots (the standalone
tree at repo root), not subdirectories of `main` and not merged into the
Collective candidates. The non-visual `dev/unimatrix-01` line is an ancestor
of `666375a`, so it is not branched separately. Qualification reports
(`checkpoints/*.md`, `docs/OP03.md`) ship on the snapshot branches; mission
framing is in `docs/ASCENSION.md`.

Candidate commits are reproduced as branch imports against the sanitized
`main` tree (same sanitization applied), not as a merge. Original production
commit authorship: `jesussaves-dev <113861310+jesussaves-dev@users.noreply.github.com>`.

Sanitization applied to the `main` import (production untouched):

- Dropped private-corpus harnesses (`tests/audit_recall.py`, `bench_real.py`,
  `holdout.py`, `restore.py`, `wordforms.py`); synthetic suites retained.
- `brain/brain.py`: personal checkout-name mapping (`PROJECT_DIRS`) replaced
  with demo names (`demo-linux` → fixture slug). Fixture project slugs in
  tests are synthetic labels, not vault contents.
- `omp-extension/borg/types.ts`: removed machine-specific default brain path;
  sibling checkout resolution, then `brain` on PATH.
- Removed absolute home paths from docs; credential-shaped test literals
  assembled by concatenation so scanners see fixtures as fixtures.
- Added `frontend/prototype/test.html` (SHA-256
  `c40b9233148feabc814edef73fd76e91020aa1389a8d596b3f00b81898621772`,
  byte-identical to the source prototype), `CLAUDE.md`, `LICENSE`,
  `NOTICE.md`, and synthetic demo fixtures under `tests/fixtures/`.

Sanitization applied to the standalone snapshots (standalone repo untouched):

- Absolute home paths in docs/checkpoints/tests replaced with `~/…`;
  functional test paths (production-baseline location in
  `test_g64_isolation.py`, `test_m4_parity.py`, `test_op02_shared_mind.py`)
  made env/`Path.home()`-based with skip-if-absent.
- Personal repository-directory mappings replaced with demo entries in
  `brain/brain.py` `_DEFAULT_PROJECT_DIRS` and `project-registry.json`
  (slugs `unimatrix`/`collective`/`bananaos` retained; personal project
  lists dropped). Fixture codenames replaced consistently in tests/docs
  (personal project name → `demo`, `BananaLinux` → `demo-linux`); credential-shaped
  test literals assembled by concatenation as on `main`.
- Checkpoint PNG screenshots excluded (markdown/text reports retained):
  binary screenshots may depict development-vault titles.
- `LICENSE` (MIT, `jesussaves-dev`) and an adapted `NOTICE.md` added to
  each standalone snapshot branch.
- The AI Studio frontend prototype is `frontend/prototype/test.html` on
  `main` (provided as `~/test.html`, SHA-256 above; no generator marker in
  file). The implemented OP03 web UI is `harness/webui/` on
  `candidate/unimatrix-op03-web-ui` — a distinct artifact.

Not included, by design: `vault/` contents (except tracked
`vault/_meta/schema.md`), `vault/.brain/history.git`, `index/`, `backups/`,
`~/.omp` profile/config, installed skill/CLI links, session histories.

## Snapshots of 2026-12-31

| Ref | Local source |
|---|---|
| `candidate/queen-evolution` | `feat/queen-evolution` `14cfcbb` |
| `candidate/evolution-research` | `feat/research` `ac9d692` |

Each is one commit with the sanitized tree; the local commits in between are not published. Changed for publication:
the name of a private project in tests and docs (now `peachapp`), a person's first name in a test, a device name in
a report and a test, and the start section of `CLAUDE.md`. Code is otherwise the same as the source.
