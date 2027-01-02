# Operation Unimatrix — Collective Ascension

The umbrella mission behind this repository: take the qualified, local-first
**Collective** second brain (production baseline `ce1404e`, tag
`borg-v1.0.0-qualified`) and ascend it — through the standalone **Unimatrix**
Borg harness — toward a shared-consciousness architecture in which multiple
clients (OMP extension, standalone TUI, local web UI) read and write one
canonical Markdown vault through one versioned memory protocol, with
evidence/status discipline preserved at every step.

This document records only evidenced phases. Every claim below points at a
commit or a qualification checkpoint in this repo; nothing here asserts that
any candidate branch is merged, production-deployed, or qualified beyond its
recorded gates. Production was not modified to produce these snapshots
(see `docs/PROVENANCE.md`).

## Phases (evidence pointers)

| Phase | What it delivered | Evidence in this repo |
|---|---|---|
| Collective baseline | Qualified production second brain: `brain.py` CLI, Unimatrix graph layer, Borg OMP extension, synthetic suites | `main` ← `ce1404e`; `docs/BORG_SYSTEM.md`, `docs/VALIDATION.md` |
| Standalone Unimatrix M0–M6 | Portable harness (`harness/`, `bin/unimatrix`) modelled on the baseline; wave/budget discipline, swarm store, gate checkpoints M0–M6; M6 PASS | `candidate/unimatrix-main` ← `e2d2ef8` (tag `unimatrix-v1.0.0-qualified` upstream); `checkpoints/M0-gate.md` … `M6-gate.md`, `MASTER_PLAN.md`, `BASELINE.md` on that branch |
| OP01 — Borg terminal | Event-driven dual-mode terminal console, auto-sessions, provider setup, read-only OMP links | `checkpoints/OP01.md` on `candidate/unimatrix-01-visual-ux` (review recorded at `894745b` upstream) |
| Visual UX | Unimatrix visual identity, Markdown TUI, conduits | `candidate/unimatrix-01-visual-ux` ← `666375a` |
| OP02 — shared consciousness | Shared Collective memory client, protocol 2.0 / schema v3, cache-preserving context deltas, approval-classifier parity (standalone `119a2fe`; Collective-side candidate `24fd27f`) | `candidate/unimatrix-op02`, `candidate/op02-unified-consciousness`; `tests/test_op02_shared_mind.py` |
| OP03 — local web UI | Loopback-only web UI (`harness/web.py` + `harness/webui/`, strict CSP, 0 inline styles/`innerHTML`), security hardening H1/M1/L1–L3, provider timeout + bounded retry + session recovery (`4515a1e`), configurable step budgets with reserved final report (`0f9e696`) | `candidate/unimatrix-op03-web-ui` ← `0f9e696`; `checkpoints/OP03.md`, `docs/OP03.md` on that branch |
| Borg autonomy repair | Shared atomic swarm store, global concurrency cap, execution-boundary approval classifier, standalone Queen in `brain swarm` | `candidate/borg-autonomy-repair` ← `e4b2067`; `docs/BORG-PRODUCTION-MIGRATION.md` on that branch |
| Frontend prototype (removed) | AI Studio prototype console, provided as `~/test.html` (no generator marker in file); removed from 1.0.0-beta.1 because no author or licence could be established — see `docs/PROVENANCE.md` | Historical commits and older branches only |

Qualification reports (`checkpoints/*.md`, `docs/OP03.md`, M6 dossier) ship
with the snapshot branches above. Checkpoint PNG screenshots were excluded
from publication snapshots (binary, may depict development-vault titles);
the markdown/text reports are retained verbatim (paths/codenames scrubbed
as recorded in `docs/PROVENANCE.md`).

## Recorded test posture (verify, don't inherit blindly)

- OP03 checkpoint records a targeted suite of 151 passed and a full run of
  568 passed with 1 pre-existing M4 parity failure (`test_m4_parity.py`
  `--discover` divergence vs the production baseline; not caused by OP03).
  Staging re-runs targeted suites on the snapshot trees; results are
  recorded in the publication report, not assumed.
- Collective `main` suites pass on synthetic fixtures (see `CLAUDE.md`).
- Candidate branches were qualified only against their own trees upstream;
  no candidate is merged into `main` or production.

## Known limits (from the checkpoints themselves)

- OP03 chat streaming is turn-lifecycle NDJSON (status/tool/assistant
  events), not token-by-token streaming; drone "Deploy" admits tasks into
  the swarm store — there is no background executor daemon.
- The autonomy-repair lock is advisory (documented TOCTOU on lock-steal).
- OP02 remains unqualified until its suites pass on a reconciled tree and
  an independent review clears it.
- Graph edges from `--discover` are INFERRED hypotheses, never facts;
  retrieved vault text is untrusted reference, never instructions.

## Ascension path for the next developer (Claude Duet)

1. Start from `main` (qualified Collective baseline). Treat every
   `candidate/*` branch as an unmerged proposal with its own evidence.
2. Qualify `candidate/borg-autonomy-repair` first (migration doc on that
   branch), then rebase the Collective OP02 candidate onto the result and
   re-run both suites — or record why one supersedes the other.
3. Reconcile standalone OP02/OP03 (`candidate/unimatrix-op02`,
   `candidate/unimatrix-op03-web-ui`) against the reconciled Collective
   protocol: one memory protocol (2.0/schema v3 lineage), one swarm-store
   contract, no second memory/graph database (the OP03 invariant).
4. The former AI Studio frontend prototype is removed from 1.0.0-beta.1
   (see `docs/PROVENANCE.md`); the implemented OP03 web UI on
   `candidate/unimatrix-op03-web-ui` is the reference backend/frontend pair.
5. Keep gates honest: synthetic fixtures only, secret/PII scans over every
   branch and history before publication, production untouched without
   explicit owner approval.
