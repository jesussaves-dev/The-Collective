# The Collective

*Knowledge is assimilated. Evidence is retained.*

A local-first, Obsidian-compatible second brain shared by coding agents. Markdown is
canonical; SQLite FTS5 is a derived, rebuildable index. No daemon, no paid APIs, works
with Obsidian closed (install Obsidian later and open `vault/` — nothing depends on it).

The identity is Borg-inspired; the rules are not. Assimilation is selective: claims
keep their status and source, disagreement is preserved, and secrets are refused.

| In The Collective | Means | Command |
|---|---|---|
| Assimilate | Check a finding, then record it with its evidence | `brain triage`, `brain remember` |
| Drone | Any agent or session that reads or writes the vault | — |
| Regenerate | Recover context at the start of a session | `brain resume` |
| Designation | A note's path, used to cite it | `brain show <path>` |

"Second brain" was the former name. The `brain` command, the `second-brain` skill and
extension file, the `BRAIN_*` variables and the injected `<untrusted-second-brain>`
marker keep their names, so existing integrations continue to work.

```sh
brain search "idle drain rgds" --budget 1500     # passages only, ~tokens shown
brain search "idle drain" --brief                # one line per note
brain show <path> --section "Heading"             # one section of a note
brain graph-index --project collective             # opt-in project links, incremental
brain graph-index --project collective --unimatrix # also publish local HTML pages (see docs/GRAPHIFY.md)
brain graph <path> --project collective --discover # one hop; candidates, not facts
brain resume                                      # objectives, latest handoffs, pending work
brain remember --title "…" --type decision --status verified --body "…" --source "file:line"
brain update <path> --status stale --reason "…"   # retire, don't delete
brain doctor                                      # health/stats
brain index --full                                # rebuild derived index
```

[Graphify integration](docs/GRAPHIFY.md): project indexing, opt-in private Unimatrix
HTML (`--unimatrix`), progressive retrieval, evidence conventions, optional upstream
validation, recovery and synthetic benchmark.

Layout & decisions: `docs/ARCHITECTURE.md` · evidence: `docs/RESEARCH.md` ·
review and proposed improvements: `docs/REVIEW.md` ·
OMP skill sources: `skills/second-brain/` (check for a separately installed copy) and `skills/development-mode/`.

Development mode (`brain dev`, `unimatrix dev`): contract, inexpensive implementer, sandboxed checks, independent
reviewer, human decision. See `docs/DEVMODE.md`.
Run the synthetic suites (see `CLAUDE.md` "Synthetic fixtures & tests") —
all disposable-vault, no private corpus needed on a clean clone:
`python3 -m pytest tests/test_synthetic_fixtures.py tests/test_brain.py tests/test_audit.py -q`
and `node --test tests/test_extension.mjs tests/test_borg_commands.mjs tests/test_borg_router.mjs`.
Remote-development notes, branch status, and the publication gate: `CLAUDE.md`.
Mission framing (Operation Unimatrix — Collective Ascension), phase evidence,
and the candidate-branch map: `docs/ASCENSION.md`. The integrated candidate
(Queen, drones, Sentinel sandbox, web UI): `docs/ascension/ARCHITECTURE.md`,
install/migration/rollback in `docs/ascension/INSTALL.md`, results and
limitations in `docs/ascension/REPORT.md`.

`verified` is an author's dated claim, not a live repository check. Compare
source revisions before acting. `brain doctor` lists conflicts and incomplete
provenance. Use [scoped facts](vault/_meta/schema.md) for volatile answers;
ordinary prose still needs review. Local storage does not mean local inference: the OMP
extension includes retrieved text in prompts sent to the chosen model.

Edits to private notes are kept in a local Git repository inside the vault. Read it with
`git --git-dir ~/collective/vault/.brain/history.git log -p -- <path>`, or print an old
version with `… show <commit>:<path>`. If a secret slips past the filter, remove it from
the note, then delete `history.git`; the next write starts a new history.

That history is on the same disk, so the vault still needs a separate backup. See [qualification and
recovery](docs/VALIDATION.md) for the restore rehearsal and independent holdout.
To disable, unregister the extension in OMP, remove its automatic instructions
and disable the installed skill and CLI link. Keep the vault and backups.
Prior config backup: `backups/pre-second-brain-20261229/` (vault was empty before).
