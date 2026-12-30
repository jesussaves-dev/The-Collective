# Provenance of this staging repo

Prepared 2026-12-30 for remote development (Claude Duet). Production
installations were not modified; staging history is fresh so private vault
contents, index, backups, metrics, session state, and credentials are absent.

| Staging ref | Production source | Notes |
|---|---|---|
| `main` | `ce1404e` ("Document Borg qualification evidence…"), tag `borg-v1.0.0-qualified` = `7756408` | Tree imported via `git archive`; sanitized (below); fresh commits. |
| `candidate/borg-autonomy-repair` | `feat/borg-autonomy-repair` `5f86922` (8 commits over `ce1404e`) | Unmerged candidate; includes `docs/BORG-PRODUCTION-MIGRATION.md`. |
| `candidate/op02-unified-consciousness` | `feat/op02-unified-consciousness` `24fd27f` (1 squash commit over `ce1404e`) | Unmerged candidate. |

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

Not included, by design: `vault/` contents (except tracked
`vault/_meta/schema.md`), `vault/.brain/history.git`, `index/`, `backups/`,
`~/.omp` profile/config, installed skill/CLI links, session histories.
