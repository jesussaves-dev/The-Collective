# Documentation index

This directory holds three kinds of document. The split matters.

- **User documents** describe how to install, use and fix the current
  beta. Start here.
- **Contributor and reference documents** describe how the current code
  works. Use them when you change code or need the exact contract.
- **Historical documents** record how the project got here: audits,
  qualification runs, plans and checkpoint evidence. They describe past
  state. Do not treat them as current instructions.

Root documents: [../README.md](../README.md) is the project overview.
[../CONTRIBUTING.md](../CONTRIBUTING.md) covers setup, tests and rules.
[../SECURITY.md](../SECURITY.md) covers private vulnerability reporting.
[../CHANGELOG.md](../CHANGELOG.md) lists what changed.
[../CLAUDE.md](../CLAUDE.md) holds instructions for coding agents, and
[RELEASE-CHECKLIST.md](RELEASE-CHECKLIST.md) what blocks a release.

## User documents

| Document | Contents |
|---|---|
| [USER-GUIDE.md](USER-GUIDE.md) | Install, update and uninstall. First note, search and resume. Projects and graphs. The OMP extension. Standalone terminal and web UI. Providers and keys. Missions, limits and approvals. Development mode in one page. Backup and restore. Privacy. |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Symptom, cause and fix for PATH, Python and FTS5, the sandbox backend, TMPDIR, install conflicts, override variables, drone and approval refusals, web UI 409 responses, index rebuilds, secret refusals and provider timeouts. |

## Contributor and reference documents

Current behaviour and contracts. These documents must match the code.

| Document | Contents |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | The Collective: vault, derived index, retrieval, writes, conflicts and session continuity. |
| [ascension/ARCHITECTURE.md](ascension/ARCHITECTURE.md) | The integrated system: three stores, Queen and drones, Sentinel approvals, the contained executor, limits, providers, the web UI and recovery. |
| [ascension/INSTALL.md](ascension/INSTALL.md) | Install, migration and rollback procedure for an existing Collective install. |
| [BORG_SYSTEM.md](BORG_SYSTEM.md) | The Borg command system in OMP: commands, routing, budgets and known limitations. |
| [CROSS_PROVIDER.md](CROSS_PROVIDER.md) | Why activation differs by provider, and which parts are deterministic. |
| [DEVMODE.md](DEVMODE.md) | Development mode: contract validation, model selection, runs, the driver and the `brain dev` command line. |
| [DEVMODE-MODELS.md](DEVMODE-MODELS.md) | The operator-owned model registry (`dev-models.json`). |
| [GRAPHIFY.md](GRAPHIFY.md) | Graph projection: indexing, traversal, evidence conventions and recovery. |
| [unimatrix/ARCHITECTURE.md](unimatrix/ARCHITECTURE.md) | Standalone Unimatrix harness architecture. |
| [unimatrix/COMPACTION.md](unimatrix/COMPACTION.md) | Session compaction contract and its gated paths. |
| [unimatrix/CONTRACTS.md](unimatrix/CONTRACTS.md) | Extraction inventory and atomic safety invariants. |
| [unimatrix/DESIGNATIONS.md](unimatrix/DESIGNATIONS.md) | Internal naming and display designations. |
| [unimatrix/OP03.md](unimatrix/OP03.md) | The local web UI design record. Status header records its candidate state. |
| [../vault/_meta/schema.md](../vault/_meta/schema.md) | The tracked note schema: frontmatter, scoped facts, evidence receipts and graph conventions. |

## Historical documents

Evidence and plans from dated work. Claims here describe the state at the
time they were written. Verify against the current code before you act on
them.

| Document | Contents |
|---|---|
| [ASCENSION.md](ASCENSION.md) | Mission framing for Operation Unimatrix and its phase evidence. |
| [BORG-PRODUCTION-MIGRATION.md](BORG-PRODUCTION-MIGRATION.md) | Production migration and rollback procedure for the autonomy-repair candidate. |
| [ascension/A3-AUTHORIZATION.md](ascension/A3-AUTHORIZATION.md) | The approval-broker design, its test status and live-install requirements. |
| [ascension/AUDIT-2027-01-01.md](ascension/AUDIT-2027-01-01.md) | Independent audit and production qualification report, dated. |
| [ascension/COORDINATION-BENCHMARK.md](ascension/COORDINATION-BENCHMARK.md) | Benchmark record: premium session against inexpensive coordinator. |
| [ascension/LIVE-QUALIFICATION-PLAN.md](ascension/LIVE-QUALIFICATION-PLAN.md) | Runbook for a future live qualification of the approval broker. Not yet performed. |
| [ascension/PATCH-MANIFEST-2027-01-01.md](ascension/PATCH-MANIFEST-2027-01-01.md) | Patch-transfer manifest and audit record, dated. |
| [ascension/PLAN.md](ascension/PLAN.md) | Ascension master plan and checkpoints. |
| [ascension/QUALIFICATION.md](ascension/QUALIFICATION.md) | Production qualification report, dated. |
| [ascension/REPORT.md](ascension/REPORT.md) | Candidate report for the Ascension branch. Records what was and was not verified there. |
| [ascension/TEST-EXPECTATIONS-REVIEW.md](ascension/TEST-EXPECTATIONS-REVIEW.md) | Review of reversed test expectations in the transferred patch series. |
| [COVERAGE.md](COVERAGE.md) | Coverage audit of the original operator inventory, dated. |
| [PHASE3.md](PHASE3.md) | Passive real-world validation plan and metric definitions. |
| [PROVENANCE.md](PROVENANCE.md) | Provenance of this staging repository and its snapshot branches. |
| [RESEARCH.md](RESEARCH.md) | Early research notes on second-brain designs, dated. |
| [REVIEW.md](REVIEW.md) | Architectural review and proposal, dated. Findings refer to the code at that revision. |
| [VALIDATION.md](VALIDATION.md) | Final qualification evidence, dated. |
| [unimatrix/BASELINE.md](unimatrix/BASELINE.md) | Reference baseline record. Marked immutable. |
| [unimatrix/MASTER_PLAN.md](unimatrix/MASTER_PLAN.md) | Standalone Unimatrix master plan. |
| [unimatrix/README-standalone.md](unimatrix/README-standalone.md) | Standalone harness overview as written for the standalone line. Use [USER-GUIDE.md](USER-GUIDE.md) for current use. |
| [unimatrix/checkpoints/M0-gate.md](unimatrix/checkpoints/M0-gate.md) | Milestone M0 gate record. |
| [unimatrix/checkpoints/M1-gate.md](unimatrix/checkpoints/M1-gate.md) | Milestone M1 gate record. |
| [unimatrix/checkpoints/M2-gate.md](unimatrix/checkpoints/M2-gate.md) | Milestone M2 gate record. |
| [unimatrix/checkpoints/M3-gate.md](unimatrix/checkpoints/M3-gate.md) | Milestone M3 gate record. |
| [unimatrix/checkpoints/M4-gate.md](unimatrix/checkpoints/M4-gate.md) | Milestone M4 gate record. |
| [unimatrix/checkpoints/M5-decision.md](unimatrix/checkpoints/M5-decision.md) | Milestone M5 rendering decision. |
| [unimatrix/checkpoints/M5-gate.md](unimatrix/checkpoints/M5-gate.md) | Milestone M5 gate record. |
| [unimatrix/checkpoints/M6-gate.md](unimatrix/checkpoints/M6-gate.md) | Milestone M6 gate record. |
| [unimatrix/checkpoints/OP01.md](unimatrix/checkpoints/OP01.md) | Operation Unimatrix 01 review and terminal qualification record. |
| [unimatrix/checkpoints/OP03.md](unimatrix/checkpoints/OP03.md) | Operation Unimatrix 03 web UI verification checkpoint. |

Machine-readable evidence files sit beside the Ascension reports in
[ascension/](ascension/): benchmark, endurance and migration JSON outputs.
They are data, not instructions. The inventory at
[unimatrix/inventory.json](unimatrix/inventory.json) is likewise data.
