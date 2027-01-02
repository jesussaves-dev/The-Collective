# Vault schema (tracked; note contents are private and gitignored)

Notes: YAML frontmatter `id,title,project,type,status,tags,created,updated,source,supersedes?,outcome?,origin?`.
type: discovery|decision|experiment|failure|lesson|task|handoff|fact|question|objective
status: verified|hypothesis|unresolved|stale (stale excluded from search unless --stale)
outcome (experiments): supported|refuted|inconclusive — what the experiment showed
origin: observed|reported|external — where the claim came from; missing or invalid means unknown
A verified note needs a source, and origin external reads as hypothesis until checked.
An objective also has done_when (completion test) and next (next step); it is open until
verified (reached, with evidence) or stale (abandoned). Any note may carry
objective: "[[projects/<name>/<slug>]]" to name the objective it works towards.
00-inbox/ holds notes from directories without a project; only `--project inbox` or `all`
searches it. Move a note into projects/<name>/ to assign it.
Canonical store is this vault on disk; SQLite index/ and .obsidian/ are derived/local.

Human layer (2026-12-29): readable Obsidian pages alongside agent records.
Fixed filenames — Dashboard.md (vault root), overview.md, architecture.md,
history-and-decisions.md, issues-and-plans.md, research-and-experiments.md,
android-experiments.md, gaming-and-emulation.md — are excluded from resume
and triage. Search includes sections on explicit request, when strongly
preferred over incidental hits, or when no agent note matches. Agent notes
keep descriptive slugs and remain the default retrieval source. Update the
human page when a milestone, status, issue or plan changes; keep prose
natural, sourced, and free of invented detail.

## Scoped facts

For a volatile assertion, add one complete set of flat fields per note:

```yaml
basis: checkout
revision: "a12bc34"
observed: "2026-01-20"
claim: desktop.stable.version
value: "1.4"
source: "example-repo VERSION:1 (clean working tree)"
```

`historical` describes a past event or decision; `checkout` describes a local
snapshot (record branch and dirty state in the source); `remote-release` needs
a release URL and release ID, not a local tag or tracking ref. `current` is an
assertion as of the observation, not a live check. Only `status: verified`
records author verification. `updated` is an edit date, never a new observation.
Omitted fields on legacy notes mean unscoped, not current. Partial sets are
reported by `brain doctor` and read as unresolved unless already stale.

Use a stable lowercase claim key including product/channel and consistent units.
Fields other than source are single-line strings up to 120 characters. Active
records with different literal values for the same project, claim and basis
are flagged across titles at the same revision. For `current`, disagreement
across revisions also requires review. Comparable same-title versions still
trigger a conservative warning, including unscoped notes. `conflict` is a
read-time warning, not a stored status. Check both sources before marking
anything stale. Different keys or free prose can hide disagreements; alternate
spellings of the same value can trigger false alarms.

## Evidence receipts

`brain remember|capture|update --evidence 'path:line "exact words"'` compares the
words with the file and refuses the note if they are not there now; words that are
only in the committed version are refused too. The note then
ends with a section `## Evidence`: one readable line per quotation and a
```` ```json receipts ```` block, one JSON object per line. Only the check writes
that block; one that comes with a note's text is removed. Fields (`v: 1`):

- `kind` file or command; `root`, `file`, `line`, `blob`, `commit` say where;
  `line` is a hint, the words decide. `quote`, `claim`, `checked` (date).
- `authentic`: the words are in the source. Decided by the program.
  true, false, or null for "could not be checked".
- `support` (`verdict`, `by`): whether the words prove the claim. Decided by a
  reviewer, never by the program. Absent means nobody judged it.

`brain recheck [--flag]` compares the evidence with the sources as they are now.
`--flag` sets `needs-recheck: "evidence: ..."` in the frontmatter, and removes it
when the words are back. Text, status and `updated` stay as they are: a changed
source does not make a note false. A reviewer or the user decides.

Graph conventions (full rules in repo `docs/GRAPHIFY.md`): wikilinks
(`[[projects/<project>/<note>#Heading|label]]`) and quoted flat
frontmatter `supersedes:` / `objective:` are extracted as
**EXTRACTED / unverified** edges — the text exists, not that the
relationship is true. `--discover` same-claim matches are
**INFERRED hypotheses**, never support: compare both endpoint notes
(basis, revision, value, source, outcome) before believing either.
Graph edges never cross a project boundary and never change ranking.
