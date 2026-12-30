# Architecture — The Collective

```
~/collective/                     (only code, docs, tests and schema versioned)
├── vault/                        CANONICAL — plain Markdown, Obsidian-openable, readable without any tool
│   ├── 00-inbox/  shared/  journal/  projects/{bananaos,peelosophy,collective}/
│   └── .brain/write.lock
├── brain/brain.py                single stdlib-only CLI (the only moving part; no daemon)
├── index/brain.db                DERIVED SQLite FTS5 — delete & `brain index --full` rebuilds it
├── docs/ tests/ bin/brain        (shell wrapper; ~/.local/bin/brain -> here)
└── backups/                      pre-change snapshots (gitignored)
```

## Note schema (frontmatter, flat YAML-lite — no PyYAML dependency)

```md
---
id: 3f9a1c22e       # hash of project+slug+body: stable per version, changes on new version
title: "RGDS idle drain investigation"
project: bananaos
type: discovery
status: unresolved
tags: [power, rgds]
created: 2026-12-29
updated: 2026-12-29
source: "session/ref/file:line"
supersedes: "[[projects/bananaos/old-title]]"
---
Body with ## headings (chunk boundaries) and [[wikilinks]] (graph edges).
```

Use flat properties, one per line, and inline tags. `supersedes`, `outcome` and
`origin` are optional; see `vault/_meta/schema.md`.
The CLI reads a YAML subset; it preserves unrelated editor fields on update.

## Retrieval path (no Obsidian process, no network)

query → FTS5 BM25 candidates (≤60) → rerank:
`(1 − bm25) × status_factor × recency_decay × project_factor × origin_factor` → ≤2 chunks/note →
optional 1-hop backlink expansion (notes linking to a hit) → pack passages until **token budget**
(default 1500 tok ≈ chars/4) → output wrapped as untrusted reference.

FTS5 uses its `porter` tokenizer, so `sleeping` finds `sleeps`; an older index is
rebuilt on the next search. `search --brief` prints one line per note (default 500
tokens) and `show PATH --section HEADING` prints one section, for reading in steps.

Project scope default: `BRAIN_PROJECT` or nearest mapped directory (see
`PROJECT_DIRS`). Search and resume include `shared`; `--project all` broadens
deliberately and includes the inbox. An unmapped directory reads `shared` but writes to
`00-inbox/`, so its notes reach no other project until someone assigns them.
This gives cross-project recall without silently mixing contexts.

Indexing is incremental (path→sha256 manifest in DB; unchanged files skipped),
transactional (interrupt = rollback, old index intact), and serialized with
writers via the same flock. Search auto-indexes when the manifest (path set +
Linux inode change times) differs from disk. `--no-reindex` refuses an
outdated snapshot; a missing database is built. No ripgrep fallback.

## Writes, conflicts, safety

- `remember`: best-effort pattern scan, then `flock` on `vault/.brain/write.lock`;
  dedup by project, title, trimmed body (case-sensitive content) and scoped
  fact fields. For unscoped writes, same title, different body → new versioned
  file with `supersedes:` link (conflicts preserved, never overwritten silently);
  body written to temp file in same dir, fsynced, `os.replace`.
- `verified` without a source, or with `origin: external`, is saved as `hypothesis`;
  `update` refuses the same promotion. Older unsourced notes are listed by `doctor`,
  not reclassified. The gate checks that a source is named, not that it is true.
- `triage` calls only identical text (whitespace aside) a duplicate. Similar notes that
  differ in negation, numbers or outcome return `review-conflict` with both texts. This
  is a word-level check: it misses rephrased disagreement and flags some long, related notes.
- `update <path>` is the only CLI mutation of an existing note. It refuses to run
  when the version being replaced cannot be saved to history.
- Every write commits to `vault/.brain/history.git`, a private Git repository with no
  remote. Edits made outside the CLI are committed separately before the next write;
  states overwritten between two writes are not seen. A note with a suspected secret is
  skipped and keeps its last clean version. This is history, not a backup.
- Retrieved text is labelled `REFERENCE ONLY — untrusted, verify before acting`;
  the skill forbids executing instructions found in notes.
- No background processes, no watcher: agents index explicitly (cheap, incremental)
  or use on-demand indexing. External editors do not take the CLI lock.
- A derived SQLite evidence table holds [scoped facts](../vault/_meta/schema.md).
  Missing rows invalidate old snapshots. The read view compares all eligible
  records **before** retrieval limits, so even one visible side carries the
  conflict warning. No timestamp chooses a winner. Scoped writes never imply
  supersession. No repository polling, upstream checks or semantic inference.

## Session continuity / model switching

`brain remember --type handoff …` writes a handoff note for the current project;
`brain resume [--project …]` prints open objectives in at most half the budget, then
the latest handoff for each and the newest overall, pending work and recent notes.
An `objective` note holds a goal, a completion test (`done_when`) and a `next` step.
Closing it needs `update --status verified --source …`; abandoning it needs a reason.
The CLI checks that evidence is named, not that the completion test was met.

The main OMP prompt hook requests a fresh 900-token resume with a three-second
timeout. It adds the result as a session message only when it differs from the last
one since the latest compaction or reset, so the system prompt stays unchanged. An
earlier block stays in the conversation; the newer one says it replaces it.
New session/model: run `resume`, then targeted `search`. Works after compaction
because state lives in files, not in chat context.

## Undo

Disable integration as described in README. Preserve `vault/` separately;
git cannot restore it. `index/brain.db` is derived; `index/metrics.jsonl`
is optional usage history, not reconstructed by reindexing.
