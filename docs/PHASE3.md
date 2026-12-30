# Phase 3 — passive real-world validation (started 2026-12-29)

Goal: learn from real use whether Collective reduces total token consumption
and repeated work, without changing architecture on speculation.

## What is collected (and what is not)
Local append-only counters in `index/metrics.jsonl` (gitignored, alongside the
derived index; delete it any time — nothing depends on it):

| event | fields |
|---|---|
| `search` | project scope, #agent results (human-fallback passages counted separately in `fallback`, never as results), est. tokens, latency ms, expand?, `qhash` (SHA-256 of query, 12 hex), query length |
| `resume` | project, notes shown, est. tokens, source (`cli`/`extension`), outcome (`generated`; `unchanged` when the session already holds the same block, 0 tokens; `suppressed` for an empty scope) |
| `remember` | project, outcome (`saved`/`versioned`/`duplicate`), type |
| `triage` | project, verdict, Jaccard |
| `feedback` | kind (`miss`/`irrelevant`/`duplicate`/`stale`/`useful`/`inject-failed`), project, optional note path |

Never stored: raw queries, conversation text, note bodies, credentials.
Query hashes link repeats; they are not anonymisation. Scope and feedback
paths are also visible. Keep metrics private. A fallback may precede weak
agent matches; explicit human-page requests count as ordinary results.
Bounded: overflow retains at most 1000 complete lines within 512,000 bytes.
Fail-silent: telemetry errors are swallowed; they can never break a command.
No daemon, no polling, no network — writes happen only inside commands an
agent already ran. Explicit feedback is opt-in, one cheap call by the agent
that observed the failure (see skill).

## Report
`brain metrics [--days N] [--json]` aggregates the window plus current
stale-knowledge analysis (notes `stale`; `unresolved`/`hypothesis` untouched
>60d). Flags are signals, not verdicts:

- miss rate >20% over ≥30 searches → inspect hashed miss clusters first
- ≥5 `irrelevant` feedbacks → ranking/scoping review warranted
- ≥3 `inject-failed` → extension path needs attention
- ≥5 old unresolved notes → retire or re-verify them

## Cadence and honesty limits
- At each multi-step handoff: glance at `brain metrics` (30d); copy any FLAG
  lines into the handoff body. Full assessment roughly monthly, appended to
  the log below.
- Proxy limit: metrics measure Collective's own token spend (resume/search
  est. tokens) and quality signals. The counterfactual — tokens that *would*
  have been spent re-deriving knowledge — is not directly observable; claims
  of savings must be phrased as proxies (e.g. passages returned per query,
  `useful`/`miss` feedback, handoffs recovered across sessions), never as
  exact accounting.
- A single window never justifies architecture change. Embeddings, GraphRAG
  or new dependencies require sustained flags plus a reproduced failure class
  (per `docs/RESEARCH.md` evidence bar), and an independent review of the
  change before adoption. Keep the current implementation stable meanwhile.

## Survival rule (unchanged)
Discoveries, failed experiments, decisions and unfinished tasks are recorded
as notes/handoffs the same turn they are verified (skill + AGENTS.md policy);
the extension requests resume for the session cwd before each main prompt. Compaction does not
delete vault files — that is the mechanism; metrics only observe it.

## Assessment log
- 2026-12-29 (baseline): telemetry instrumented; zero production events yet.
  Historical anchors: bench_real 20/20 recall@5 at 532 tok/query; fresh-session
  resume canary passed. First real assessment needs ≥30 searches / ≥2 weeks
  of normal use, whichever is later.
