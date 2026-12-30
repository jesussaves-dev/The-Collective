# Collective coverage audit — 2026-12-29

**All 134 inventoried directory names are retrievable within their assigned scopes.** This is coverage of the approved inventory, not proof that every file has been read, every repository is an independent project, or every historic claim is true today. No project source or automatic routing configuration was changed.

## What was missing

The first Graphify pass covered the registered groups. It did not discover unregistered directories. A case-insensitive comparison against the original 113 Markdown files found 78 directory names without a literal mention. These included two previously unrepresented research families, sibling labs, historical experiments, deployment kits, worktrees, evidence archives and empty containers. Conversely, a name already on the dashboard was not evidence that its history had been captured.

The local inventory covers non-hidden project areas and project-related research in the approved home workspace. It found 210 Git markers (109 gitfiles), not 210 independent projects. Of these, 177 resolved to 167 distinct HEAD revisions. The other 33 are explicitly unresolved, including empty repositories and nested checkouts without usable Git history. Revision IDs do not describe local modifications. The document inventory records 41,506 distinct relative paths by hashed identifier and extension, including upstream documentation and repeated worktrees. Four top-level project documents were considered separately. Personal material, hidden application data, credentials, private logs, generated trees and unrelated files were excluded. No private repository names or document contents are needed in this report.

Four vault backup manifests and private note history were checked for missing paths. No missing historical note path was found. This was not a comparison of every revision's contents or a restore test. Original evidence stays in place.

## What changed

| Measure | Before | After |
|---|---:|---:|
| Project scopes, excluding shared metadata | 9 | 11 |
| Vault Markdown files | 113 | 139 |
| Indexed passages | 257 | 306 |
| Projected notes | 110 | 137 |
| Extracted reference occurrences | 79 | 178 |
| Resolved within-scope occurrences | 61 | 157 |
| Retired notes | 18 | 23 |
| Verified records lacking usable source pointers | 9 | 0 |

Added 20 targeted evidence records, one audit handoff and five human navigation or history pages. Updated 22 existing files. The new material distinguishes prototypes from deployed results, a failed relaunch from initial success, an unsuccessful learning intervention from later experiments, and offline evaluations from permission for live use. Separate histories preserve hardware investigations, software restorations, discontinued utilities, research comparisons, release failures and unfinished work. Five superseded checkpoints were retired rather than deleted; their measurements remain available. Historical reports were not rerun or promoted to present-day hardware or service qualification.

The dashboard and project pages connect the evidence. Topic guides reconnect previously isolated failures, decisions, trial gates and retired test fixtures. A previously unprojected objective is now present. The 137 eligible notes all have a relationship. The other two indexed files are the human dashboard and schema, intentionally outside project graphs. The schema is available via `brain show _meta/schema.md`. The 21 nonprojected references are 14 dashboard links and seven links to other scopes, not guessed edges. The project maps render 157 directed occurrences between 156 distinct ordered pairs. Links show where evidence was mentioned, not that the evidence is correct.

## Validation and remaining gaps

- Vault paths and hashes matched the index; all original paths remain. The private snapshot contains all 139 paths. Every note has a passage. All 306 FTS rows matched their chunk heading and body. No exact duplicate note bodies, broken human links, secret flags, unsourced verified notes or pending private history changes were reported. This does not rule out semantic overlap or undetected private content.
- All project graph seeds were read with historical records included. Each SVG node count and every edge, relation and source location matched its scoped adapter output. No graph crossed a project boundary. Three scope-specific body terms were absent in all 30 foreign-scope checks. Dashboard labels are searchable in the Collective scope by design; they do not grant traversal into other projects. Explicit scope selection is not access control against a user with filesystem access.
- Four aliases initially existed only in source metadata. Adding them to evidence navigation made all 134 names recoverable at a 300-token budget with no foreign project result paths. A directory-name hit indicates navigation, not a verified project outcome. Unmapped working directories still need explicit `--project` selection.
- Across all 11 project scopes, 17 fresh questions were translated into short lexical queries. All 17 returned the expected answer fragment, averaging 182 estimated tokens and peaking at 298. A retired canary appeared as a result only with `--stale`. These are targeted passage checks, not a blind model evaluation or evidence of arbitrary natural-language recall.
- **Metrics caveat:** the initial live probes affected passive counters. The 30-day agent-note miss rate reached 29.5%, triggering the >20% flag. Of 157 audit searches, 112 returned human fallback passages without an agent result and four returned nothing before alias repair. The metric counts both as misses. Follow-up checks opted out of metrics; historical telemetry was not rewritten. Separate human-only hits from empty searches before deciding whether ranking changes are warranted.
- Material was selected from first-party evidence, not bulk imported from repositories. Unresolved tips, undocumented artifacts, excluded sources, changes hidden in unexamined historical revisions and the contents of unreviewed research documents remain limits. Empty folders are catalogued rather than assigned fabricated histories. Project families share a scope where they already belonged together; the inventory is not an automatic project classifier.

## Local evidence

Open `index/coverage/index.html` in the private checkout for the per-scope maps and tab-separated ledgers of roots, revisions, document identifiers, note hashes and question results. The ledgers and SVGs are private, disposable snapshots, not tracked source files or a substitute for the vault. See [Graphify](GRAPHIFY.md) for projection rebuild and isolation rules. A full text-index rebuild invalidates projections; refresh each authorized project before relying on a new graph. Static maps describe the audit date only.
