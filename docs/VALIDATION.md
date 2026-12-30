# Final qualification — 2026-12-29

## What transfers between clients

Real CLI processes used a disposable, synthetic vault. The OMP extension was
explicitly loaded with its executable path redirected to that copy; ordinary
context files and skills were disabled. No private project corpus was sent
to these test clients.

1. Fresh `codex exec` (0.172.0, gpt-6.1-terra) recorded a failed material,
   parcel ID and next experiment. Fresh OMP (19.8.15, gpt-6.3-astra) recovered
   the details by injection and saved the outcome and next measurement.
2. A second ephemeral Codex process used `resume` and targeted `search` to
   recover both the earlier failure and the new measurement. It recorded a
   calibration ID and pending check.
3. OMP resumed the **same session ID** as gpt-6.1-terra. Without tools it
   returned that previously unseen calibration ID and pending check.
4. A separate fresh OMP process received two contradictory scoped handoffs
   under different titles, named both values and the checkout revision, and
   declined to select a winner.

This tests saved knowledge, not transfer of chat history. Codex was prompted
to use the CLI; automatic startup was tested only for OMP. The switch was
between models on one provider, not a provider migration. No GUI test or
guarantee that an arbitrary model will respect a warning.

## Evidence limits

`tests/test_audit.py` exercises conflicting active assertions even when the
query matches only one, project isolation, concurrent writes, stale retirement,
observation dates and historical/checkout/release separation. See the
[schema](../vault/_meta/schema.md). The historical updater lesson was checked
against `ca65a4a6:README.md:77`. No bulk reclassification. Neither content nor
revision identifiers are authenticated. There is no remote fetch; a claimed
release still needs independent confirmation. No warnings in an unannotated
corpus does **not** establish consistency.

`python3 tests/holdout.py` uses separately authored questions frozen before
running them, excluding Peelosophy. Questions are new, not necessarily their
source notes or topics. A preflight source check caught a changed overview;
the historical explanation was retained, not the questions or thresholds
changed. A hit requires at least three expected tokens together in the
expected source's passage body. This is a proxy, not answer grading. Hashes
reduce verbatim content in Git; they do not anonymize predictable words.

| Estimated budget | Evidence | Controls | Mean JSON bytes, all cases |
|---|---:|---:|---:|
| 400 | 15/18 | 4/4 | ~2,160 |
| 900 | 17/18 | 4/4 | ~3,610 |

Share readiness and direct display/audio missed at 400. The vague capture
policy question missed at both budgets. Controls test forbidden evidence,
not silence: the absent topic still returned one unrelated passage.
`--strict` intentionally fails on misses. Do not tune on this set. First
try a focused second search after weak matches, then measure new questions,
total bytes including retries and irrelevant results before changing ranking.
Neither these results nor the earlier 20/20 justify a universal recall claim.

## Recovery

`python3 tests/restore.py` requires the private vault, including its stale
canary and annotated historical lesson. It takes a disposable backup of all
non-hidden Markdown, restores from that copy into an empty tree, compares
relative paths and SHA-256 digests before and after a full rebuild, then
checks link presence, scoped retrieval, stale exclusion and handoff recovery.
It never writes the original vault. It does **not** leave a durable backup.

For real recovery, pause writers including Obsidian. Copy the same Markdown
tree with paths and timestamps to a new private directory on protected
storage. Keep a separate digest manifest; compare it with a restore to an
empty checkout before using that copy. Run `brain index --full`, `brain doctor`
and project-specific `resume` there using that checkout's `bin/brain`, not
the globally installed launcher. No old index, metrics, lock files or editor
settings are required. Attachments and editor configuration need a separate
backup if used. This is not a crash-consistent snapshot or media failure test.

---

# Independent audit of 4147c5b — 2026-12-29

Scope: local checkout and local Git refs, not a network refresh or a release
certification. Private Markdown is untracked: the commit alone cannot
recreate these results. Comparisons used the same audit-start snapshot on
both sides. No Peelosophy project files were changed.

## Retrieval and fresh readers

The original `tests/bench_real.py` reproduced 20/20 at baseline (~747
estimated tokens/query). A path hit does not prove the answer was packed.
`tests/audit_recall.py` uses a separate non-Peelosophy set, checks groups
of answer strings within the expected source and measures complete CLI
stdout. It includes scoped/unscoped pairs and an explicit stale lookup.
Run the same script with each CLI and identical private input, not the
edited pages on just one side.

| Estimated budget | Evidence returned, before → after | First result, before → after | Mean output bytes, before → after |
|---|---|---|---|
| 400 | 17/20 → 20/20 | 17/20 → 20/20 | 1516 → 1510 |
| 1500 | 17/20 → 20/20 | 17/20 → 20/20 | 3754 → 3263 |

Misses: open plans and two unscoped human-page answers. The set informed
the fixes; it is now regression coverage, not a held-out estimate. Bytes
are not billed tokens. The CLI estimates characters/4; wrappers, model
tokenization, repeated injections and follow-up reads affect actual cost.

Two separate readers used the CLI without prior project conversation. The
baseline reader found inactive-slot rationale, Etcher failures and pending
work with full-note reads but treated a checkout version as current. With
revised pages and retrieval, a fresh reader used seven bounded queries
without `show`, distinguished checkout, tracking ref, product tag and EA
branches, and recovered the decision, writer failure and open plans.
Generic failure/conflict queries were weak: Bluetooth disagreement surfaced
through plans. Different readers and inputs, not a controlled speedup.
See the private checkout `ca65a4a6:README.md`, `docs/ROADMAP.md:90–93`,
`issues.md:1`, `734ba53b:VERSION`, `v0.8.1:VERSION` and `v1.0.1:README.md`.
The numerically highest tag did not even identify the same product.

## Persistence, privacy and integration

Seven new CLI scenarios failed on the baseline. Run `python3 tests/test_audit.py`
for the fixes and further editor cases: concurrent same-title processes,
metadata round trips, exact code case, preserved timestamps, retired notes,
pending work, manual exclusion, heading search and evidence near the end.
Use `python3 tests/test_brain.py` for rollback, rebuild, scoping, expansion,
metrics and other regression coverage. Cold readers also exercise nested
checkout inference and serialized index initialization. There is no
automatic repair of a corrupt database. These are host tests, not crash or
power-loss qualification. Obsidian and other editors don't take the CLI lock.

`node --test tests/test_extension.mjs` exercises the hook with a simulated
host and real disposable CLI. Not a new live OMP session, provider switch
or Obsidian GUI test. The installed CLI and extension point at this tree.
The vault and index are not Git backups. The local Obsidian filesystem
override grants the vault rather than home. Retrieval can enter remote
model prompts. Query hashes and feedback paths are metadata; pattern
filtering is not proof of secrecy. No penetration testing or vulnerability
discovery. A separate YAML parser found invalid frontmatter in Peelosophy;
it was left untouched (11 files; six outside that project corrected).
The runtime supports flat properties, not full YAML.

## Priorities and decision gates

1. Record revision, branch/product and observation date for volatile claims.
   Track unscoped version answers and conflicting statements under different
   titles. Require zero unqualified answers on a new mixed-ref challenge
   before considering automated promotion. Never retire evidence by age alone.
2. Hold out blind paraphrases for failed experiments and contradictions.
   Compare heading weights and [FTS5 snippets](https://sqlite.org/fts5.html#the_snippet_function)
   against current first-result evidence at 400 tokens; keep only a gain
   without regression in isolation, stale exclusion or mean bytes.
3. Measure repeated prompt overhead, follow-up reads and misses over at least
   30 searches and two weeks. Evaluate caching only with invalidation tests.
   No embedding service or graph database on current evidence.

---

# Historical report — Phase 1 (2026-12-29) + Phase 2 deployment

The following describes earlier builds, not current guarantees or a new review.

All measurements: host tests on this machine (15 GiB RAM class, Python 3.14), not hardware qualification.

## Unit/regression (`python3 tests/test_brain.py`)
14/14 pass: remember/search/project isolation, secret refusal (incl. metadata
fields), dedup + conflict versioning, stale exclusion, token budgets, unicode
search, expand must not leak secret/other-project notes, older-mtime restore
indexing, outside-vault path rejection, concurrent writes (threads + 6 parallel
processes, no loss), interrupted index keeps committed data.

## Synthetic baseline (`python3 tests/bench.py`)
300 notes / 316 KB: full index 0.09–0.11 s, DB 0.85 MB; marker queries
recall@5 1.00 (brain and ripgrep tie — lexical ceiling), ~3–5 ms/query,
~249 tokens/query vs ~78,924 tokens dumping the whole corpus (99.7% saving).

## Real questions (`python3 tests/bench_real.py`)
20 questions authored from harvested BananaOS/Peelosophy notes (best-case
lexical queries — a ceiling test, not a semantic benchmark):
brain recall@5 20/20, ripgrep (`--no-ignore`, term-count ranking) 20/20;
brain mean 532 tokens/query at budget 1500, ~3.6 ms mean / 7.1 ms p95;
cross-project isolation probes 2/2 (no other-project passages under default scope).
6 additional paraphrase probes (vocabulary deliberately changed): 6/6 top-5 hits.
Note: the first rg run scored 0/20 because rg respects `.gitignore` and skips
`vault/**` — baseline fixed with `--no-ignore`; brain is unaffected (own index).

## Fresh-session resume test
A canary unfinished task was recorded *only* in the vault. A fresh subagent
(no conversation history, CLI-only) recovered the exact next step, blocker,
and the do-not-substitute warning via `brain resume`/`search` — PASS.

## Selective capture (`brain triage`)
Advisory Jaccard gate verified live: near-duplicate → `skip-duplicate`,
novel → `save-new`, <80-char body → `low-value`. Routine conversation is not captured.

## Obsidian
Installed `md.obsidian.Obsidian` 1.16.2 via Flatpak user install (no sudo).
Vault registered in the Flatpak config dir
(`~/.var/app/md.obsidian.Obsidian/config/obsidian/obsidian.json` — the sandbox
ignores `~/.config/obsidian`; `filesystems=home` already granted), minimal
`vault/.obsidian/{app,core-plugins}.json`; smoke-launched twice (update check
OK, registry intact). GUI state itself was not visually verified.
Uninstall: `flatpak uninstall --user md.obsidian.Obsidian`.

## Git privacy
Tracked: code/docs/tests/extension + `vault/_meta/schema.md` only.
Vault note bodies, `index/`, `backups/`, `.obsidian/` are gitignored.
Nothing is pushed anywhere.

## Phase-2 security review (independent, read-only)
No Critical/High. Git privacy verified clean (HEAD `396f454`, 13 tracked files,
only `schema.md` under `vault/`, 40 private notes untracked). Fixed: M1 broader
credential patterns (JSON/prefixed keys, GitHub PAT/GitLab/Slack families) with
placeholder exclusions; M2 mtime-manifest convergence on unchanged content;
M3 extension keyed by session cwd with switch/branch invalidation; M4
`--no-reindex` snapshot reads + 3 s timeout + lazy bounded retry + absolute
brain path; L1 vanished-file tolerance; L2 triage same-scope verdicts + SQL
project predicate before LIMIT; L3 update rejects non-`.md`/`.obsidian`/`.brain`
and basename fallback only for bare filenames; L4 delimited
`<untrusted-second-brain>` injection block. Obsidian registration set
`open: false`; Flatpak filesystem narrowed from `home` to the vault directory.
Post-fix: 17/17 unit tests, bench_real unchanged (20/20, 0 secret-flagged notes).

## Word stemming (2026-12-29)
Old and new code were run on the same vault copy with `tests/wordforms.py`, whose 24
questions were written from note titles before either run.

| Measure | Unstemmed | Porter |
|---|---|---|
| Word-form questions answered at 400 tokens (of 12) | 8 | 9 |
| Word-form questions answered at 900 tokens (of 12) | 10 | 11 |
| Expected note ranked first (of 12, both budgets) | 6 | 8 |
| Plain questions ranked first (of 8, both budgets) | 8 | 8 |
| Absent topics returning any note (of 4, both budgets) | 1 | 2 |
| Frozen holdout positives at 400 tokens (of 18) | 13 | 15 |
| Frozen holdout positives at 900 tokens (of 18) | 16 | 15 |

The gain is small. "bluetooth pairing" now returns two or three unrelated notes, and the
holdout gains two at 400 tokens and loses one at 900. One of those two came from cutting
long passages around the word the index matched, not from stemming itself. Porter was
kept because single-word queries such as `sleeping` no longer return nothing. The
question set is small and its author knew the titles.

## Remaining weaknesses (measured/open)
- No semantic embeddings: justified only by absence of measured failure
  (6/6 paraphrase probes hit). Larger vaults / synonym-heavy queries may
  eventually warrant FTS5-trigram or embeddings — revisit when a real query misses.
- Benchmark queries were authored from the notes (ceiling test); true
  figure needs questions written before notes exist.
- `brain resume` injection costs up to ~900 tokens at session start and again each time
  the project's notes change; earlier blocks stay in the conversation until compaction.
  The effect on provider prompt caching has not been measured.
- Capture quality depends on agents running `triage`/recording handoffs;
  the AGENTS.md policy + skill make it default behaviour, but it is not
  mechanically enforced for every turn.
