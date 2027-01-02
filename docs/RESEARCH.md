# Research — Obsidian second brain for OMP (2026-12-29)

Local host facts (inspected): no Obsidian app/vault installed; `~/collective` empty;
OMP skills = `~/.omp/agent/skills/<name>/SKILL.md`; Python 3.14 + SQLite 3.55 (FTS5 OK),
ripgrep 15/16, 15 GiB RAM, Ollama present but **no embedding model** (qwen3:4b only).

## Existing implementations (MIT unless noted in NOTICE.md; all immature — 0–6 stars, checked via GitHub API)

| Project | Idea | Why not adopt wholesale |
|---|---|---|
| seyhunak/mnemosyne | Markdown-canonical, Obsidian-native memory | 1★; own runtime/deps |
| macbyclp/memorry | SQLite+FTS5 MCP, no LLM/embeddings, optional Obsidian sync | 3★; MCP server = long-lived process |
| Memstem/memstem | Markdown canonical + SQLite hybrid + MCP, watcher ingestion | 6★; watcher daemon against "no background processes" |
| AstinSeverino/obsidian-mcp-server | BM25+sqlite-vec hybrid, wikilink graph, RRF | 0★; TypeScript/Node, vectors need embedding model we lack |
| CoMfUcIoS/second-brain-mcp, remember-md/mcp, debashishthakur/brain-mcp | Read-only MCP over vault | Read-only; MCP overhead vs one CLI call |

Pattern convergence (the useful part): **Markdown files are truth, SQLite is a
rebuildable derived index, BM25/FTS5 first, vectors optional.** We adopt that
pattern in one stdlib-only Python file — no daemon, no Node, no API keys.

## Retrieval evidence

- GraphRAG vs plain/hybrid RAG: GraphRAG is *not* generally superior — embedding
  RAG beat GraphRAG on page-level QA (arXiv:2509.16780: voyage-3-large 99.4% top-10,
  BM25 a strong baseline); WildGraphBench (arXiv:2602.02053) shows NaiveRAG/BM25
  competitive, graph methods win mainly on multi-fact aggregation. For a personal
  notes vault (exact names, error strings, decisions), lexical BM25 matches the
  query distribution; graph expansion is kept as cheap 1-hop wikilink follow.
- Hybrid BM25+dense+RRF helps on BEIR-like semantic queries (tiny-hybrid-rag reports
  Recall@5 ≈0.95 both BM25-only and hybrid on its corpus; hybrid-rag-benchmark on
  BEIR NFCorpus: hybrid 0.170 vs BM25 0.153 Recall@10 — small gain, needs an
  embedding model + vector store). Deferred: add embeddings only if Phase-4
  benchmark on *our* queries shows lexical recall failing.
- Agent memory papers/systems: Mem0 (2025) token-efficient curated memory beats
  full-context on LoCoMo/LongMemEval at ~7k tokens vs ~100k+; Letta/MemGPT shows a
  filesystem + tiered memory (core/archival) reaches 74% LoCoMo with a small model —
  "filesystem is all you need" for retrieval, curation is the hard part. Hence:
  retrieve *passages within a token budget*, never whole vault; curate status/type.

## Obsidian itself

Obsidian app is free/proprietary; CLI exists (obsidian.md/cli, incl. headless beta)
but requires the app. Vault = plain `.md` + optional `.obsidian/` — our system must
work with Obsidian **closed** (requirement) ⇒ plain Markdown + our own index,
Obsidian as optional human viewer/editor later. No Obsidian installation made
(needs user decision; nothing here depends on it).

## Evidence and drift (2026-12-31)

Ideas compared before building evidence receipts. Read as search excerpts, not in full; no code was taken:
ECT (arXiv 2608.23623), PCM (2610.39109), Maat (2609.34017), MemTrace (2610.04838), Concord (2610.05281),
ClickHouse Loom, KellerAI/freshlint, alchimestre/stale-recall-bench, "Reconstructed, Not Stale".

## Caching, context and delegation (2026-12-31)

| Finding | Source |
|---|---|
| Masking old tool results halves cost at equal quality | arXiv 2508.21433 |
| Editing history breaks prompt caches | arXiv 2610.28577 |
| Stable prefixes save 41 to 80% of input cost | arXiv 2601.06007 |
| Several agents: +80.8% on parallel work, −39 to −70% on sequential work | arXiv 2512.08296 |
| Clear roles and a verification step prevent many failures of agent teams | arXiv 2503.13657 |
| A strong planner with a second editor model: 79.7 to 85.0% | aider, architect mode |

Own probe of the configured provider, three runs each: appending keeps 98 to 100% of the input cached; removing or
reordering tools leaves 0 to 9%; editing an old result 0 to 57%. Hence append-only context and a fixed tool list.

## Licensing

Only *ideas* were borrowed (see NOTICE.md); code here is new, stdlib-only (Python PSF, SQLite
public domain). No paid APIs, no network at runtime.

## Decision

Markdown vault + SQLite FTS5/BM25 derived index + heading-chunk passages +
status/recency/project reranking + token budget + flock/atomic writes +
secret scan. Baselines measured in
`tests/bench.py` before any future embedding/graph complexity is justified.
