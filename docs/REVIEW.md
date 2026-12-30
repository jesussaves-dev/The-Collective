# Architectural review and proposal — 2026-12-29

Reviewed at `44baaea` with a 90-note vault. Findings come from reading the source and
running the CLI on a disposable copy. **The rename, priority 1 and most of priority 2
(items 6, 7, 8, 10) are done. Item 9 (startup recall in other clients) is deferred by
user decision and priority 3 is not approved** (see the Priority 2 status note below and
the vault decision “Automatic startup recall stays OMP-only for now”). The findings below
describe the code before those changes.

## Verdict

Keep the architecture. Canonical Markdown, a disposable SQLite FTS5 index and one
standard-library CLI fit this workload, and no measurement here justifies embeddings, a
graph database, an MCP server or a daemon. The weak part is what happens when knowledge
enters: the vault trusts the author's label, can mistake a contradiction for a duplicate,
and keeps no history of edits. Fix that before making assimilation more automatic.

## Findings

| # | Finding | Evidence |
|---|---|---|
| 1 | Triage can discard a contradiction. A note saying zram "has not reduced" stutter was called `skip-duplicate` (Jaccard 0.84) against one saying it did. | Probe; `triage()` compares word sets, and `not` is a stopword |
| 2 | `verified` needs no evidence. A claim with no source was saved as `verified` with source `omp-agent`. Nine of the vault's 64 verified notes carry that default. | Probe; index query |
| 3 | Private notes have no history. `update` rewrites a note in place without recording a reason, and Git ignores the vault. Before this review the newest vault archive was from 06:38 the same day, before later notes. | `update_note()`; `.gitignore`; `backups/` |
| 4 | Unmapped directories write to `shared`, which every project searches. A note saved from a new directory appeared in a BananaOS search. | Probe; `infer_project()` |
| 5 | Conflict detection is almost unused: 89 of 90 notes have no scoped fact, so `conflicts: []` says little about consistency. | `brain doctor` |
| 6 | Failed experiments, external claims and agents' own observations have no separate fields. A `verified` experiment may have succeeded or failed; only the prose says. | `TYPES`, `STATUSES` |
| 7 | Relationships are sparse and untyped: three links from two agent notes. `--expand` follows backlinks only, so it does not go from a new version to the one it supersedes. | Index query; `search()` |
| 8 | Different word forms miss. `sleeping`, `refactor` and `restarting` returned nothing for BananaOS although related notes exist. | Probe |
| 9 | Retrieval has two depths, passages or a whole note. There is no cheap list to choose from. | `search`, `show` |
| 10 | Objectives have no record of their own. `resume` shows only the newest handoff, so parallel work can hide a goal. Peelosophy has seven active handoffs. | `resume()`; index query |
| 11 | OMP receives up to 900 estimated tokens before every main prompt, not once per session as the comment in `config.yml` says. | `second-brain.ts` |
| 12 | Startup recall is automatic only in OMP. The global Codex, Claude Code and OpenCode instruction files checked do not mention `brain`. | Text search of those files |

The frozen holdout scored 14/18 at 400 tokens and 16/18 at 900 before any change in this
review. `VALIDATION.md` recorded 15/18 and 17/18. The cause was not isolated; growth of
the live vault is one possibility. Recall results need a pinned corpus to be comparable.

Usage is still too thin for ranking decisions: 36 searches on record, a 16.7% miss rate
and three feedback events, against the two-week minimum in `PHASE3.md`.

## Proposal

### Priority 1 — protect what enters the vault

1. **Local history for the vault.** Keep a separate private Git repository for
   `vault/`, with no remote. Commit each CLI write under the existing lock and pick up
   Obsidian edits at the next write. Scan before committing, because a secret in history
   is harder to remove. Add `update --reason`. This is history, not a backup: a copy on
   other storage is still needed.
2. **An evidence gate.** Save a `verified` claim without a source as `hypothesis`, and
   say so. Nothing is lost and existing callers keep working. List the nine existing
   cases in `doctor`; do not reclassify them automatically.
3. **Separate certainty, outcome and origin.** Add two optional fields:
   `outcome: supported|refuted|inconclusive` for experiments and
   `origin: observed|reported|external` for all notes. `status` keeps its meaning.
   Missing values read as unknown.
4. **Contradiction-aware triage.** Return `skip-duplicate` only when the text matches
   after normalisation. When similar notes differ in negation, numbers or outcome,
   return `review-conflict` and show both. This catches common cases, not all of them.
5. **Quarantine unmapped projects.** Write to `inbox`, outside normal searches, and
   print how to choose a project. Writing to `shared` becomes an explicit choice.

How the four kinds of knowledge would be stored:

| Knowledge | Recorded as | Default retrieval |
|---|---|---|
| Verified fact | `verified`, `origin: observed`, real source | Yes, ranked first |
| Hypothesis | `hypothesis` | Yes, labelled |
| Failed experiment | `experiment`, `outcome: refuted`, real source | Yes, shown as a failure |
| Untrusted information | `origin: external`, cannot be `verified` until checked | Labelled, ranked lower |
| Secret | Refused, as now | Never |

### Priority 2 — continuity and cheaper recall

Items 6, 7, 8 and 10 were implemented on 2026-12-29. Item 9 awaits approval. For item 8,
OMP lets an extension add a session message, so recall no longer changes the system
prompt. The stemming result is in `VALIDATION.md`.

6. **Objectives.** Add a note type `objective` with a goal, a completion test and a next
   step. `resume` reserves its first slot for open objectives, then shows the latest
   handoff for each. Closing one requires evidence.
7. **Three-step retrieval.** `search --brief` returns paths, titles, status and one line;
   normal search returns passages; `show --section` returns one section. In one probe
   the four result headers were 782 of 3,395 bytes.
8. **Inject only on change.** The extension would send recall at session start, after
   compaction and when its content changes. Check that the OMP API supports this first.
   Changing the system prompt may also defeat provider prompt caching; not measured.
9. **Startup recall in other agents.** Use a `SessionStart` hook in Codex, whose
   installed version lists hooks as stable, and in Claude Code; add a short pointer to
   the shared instructions for OpenCode. This edits global client settings, so it needs
   separate approval.
10. **Word stemming.** Switch FTS5 to its built-in `porter` tokenizer. On a copy, the
    three queries in finding 8 went from no results to 4, 4 and 1. The regression set
    stayed at 20/20 with output size within 2%. Decide using new questions, not the
    frozen holdout, since broader matching can also add noise.

### Priority 3 — relationships and assimilation across projects

11. **Typed relations.** Add optional `supports`, `contradicts`, `refutes` and
    `derived_from` links, stored as a relation column in the existing table. Let
    `--expand` follow links both ways. `contradicts` would feed `doctor`.
12. **Assimilation queue.** `brain assimilate` would read recent handoffs and propose
    candidates in `inbox` as hypotheses. An agent or the user confirms each one. Moving a
    finding into `shared` creates a linked copy and leaves the original untouched.
    Fully automatic promotion is not recommended: an error would reach every project.
13. **Source freshness.** For facts scoped to a local checkout, `doctor --sources` would
    report when the cited file changed since the recorded revision. It flags; it never
    retires a note.
14. **Obsidian views.** Add Bases files for open objectives, hypotheses, failed
    experiments and unsourced claims. Read-time conflicts are not stored in notes, so
    they would remain visible only through the CLI.

### Not recommended

- **Embeddings or a graph database:** no failure so far needs them, and there are too
  few links to traverse.
- **An MCP server or file watcher:** the CLI already serves every agent with a shell.
- **LLM summaries that replace notes:** they would break the evidence trail.
- **Automatic retirement by age:** old evidence is not wrong evidence.

Recent work supports explicit supersession and evidence links:
[MemStrata](https://arxiv.org/html/2606.26511),
[MemoryLACE](https://arxiv.org/html/2609.03201) and
[SodaMem](https://arxiv.org/html/2608.08055). Only search excerpts were read, and their
results were not reproduced here.

## Acceptance and order

Implement 1–5 first, as separate commits. Each needs a test that fails today:

- A negated or renumbered finding never returns `skip-duplicate`.
- An unsourced `verified` write is stored as `hypothesis` with a notice.
- A note from an unmapped directory does not appear in another project's search.
- Every CLI edit can be recovered from history, and a note with a detected secret is
  never committed.
- Existing notes and commands work without migration.

Then do 6–8, then 10 with new questions. Do 9 when the client settings are approved.
Revisit 11–14 after 1–5 have been in use.
