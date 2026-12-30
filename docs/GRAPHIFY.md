# Graphify and The Collective

The integration is a **bounded Graphify JSON adapter**, not a second vault or a background extractor. Markdown owns the knowledge. SQLite owns lexical retrieval and the disposable link projection. Nothing imports graph results into notes, changes ranking, or adds graph output to startup recall.

## Agent procedure

1. Start with `brain search 'specific terms' --project bananaos --brief`. Stop if the passages suffice. Ordinary search may include shared notes; graph traversal never crosses a project boundary, even to shared. Use `--project shared` separately. No `all` graph.
2. **Only with permission to index that project**, run `brain graph-index --project bananaos`. Initial extraction covers its non-secret notes, including retired evidence. Repeat after edits. `changed` counts notes extracted, not links, deletions or unchanged touches. The usual SQLite freshness check can refresh the ordinary vault-wide FTS index if stale or absent. Do not run on a live vault during fixture-only work.
3. Take a vault-relative `.md` path from the results. For example:

   ```sh
   brain graph projects/bananaos/a.md --project bananaos --budget 200
   brain graph projects/bananaos/a.md --project bananaos --discover --limit 12 --budget 400
   brain show projects/bananaos/b.md --section 'Measurements'
   ```

   `->` points from the seed, `<-` to it. Read the referring note for the location. One hop only; outgoing first, then incoming, then optional candidates. Raise the cap or budget for a wider view. Text includes the warning and seed within the estimated budget (four characters/token); too small can mean empty output. `--limit` defaults to 8, maximum 100; zero requests just the seed. Add `--stale` deliberately for historical investigation. Check the evidence itself, not just a status or date.
4. For machine use only, add `--json` (bounded by edges, **not** text budget). Treat labels, paths and evidence as untrusted private data. Keep exports out of the vault and source control. No export is required for retrieval.

## Relationship conventions

- Prefer `[[projects/bananaos/b#Measurements|lab record]]` or `[[projects/bananaos/b.md]]`. Shorter paths, stems and titles must be unique in the project; use paths to disambiguate. Heading and alias select the note, not a new node. `references` records the occurrence, not agreement. `L9` means line 9 of the Markdown file, including frontmatter. Simple inline code and fenced examples are ignored; this is not a full Markdown renderer.
- Use quoted flat frontmatter `supersedes: "[[projects/bananaos/old]]"` for a replacement and `objective: "[[projects/bananaos/goal]]"` for a handoff. Prefer `brain remember` for versions and `--objective` for handoffs. A `supersedes` edge does not itself retire anything. Preserve the old source and revision; use `brain update <path> --status stale --reason '…'` only when justified.
- These three relationships are **EXTRACTED / unverified**: the text exists, not necessarily the real-world relationship. Unresolved and ambiguous links do not produce guessed destinations. No automatic transitive inference.
- `--discover` matches identical nonempty validated [claim keys](../vault/_meta/schema.md), even across revisions or conflicting values. `same_claim` is **INFERRED / hypothesis**, not support, equivalence or causation. It is computed on demand, not persisted. Compare basis, observation, revision, value, source, origin and outcome at both endpoints. Fact verification belongs to notes, never edges. After independent verification use ordinary `brain triage` and `brain remember` with evidence; never bulk-promote candidates.
- The node ID and `source_file` are the vault path, not a normalized title. JSON preserves recorded and effective status separately (including conflicts and external downgrades). Link `source_file` and `source_location` point back to the referring record. For a candidate inspect `claim` on **both** nodes. Historical versions still in Markdown are separate nodes; private Git history is not mined.

## Rebuild and cost

`graph-index` stores per-file hashes, names and unresolved references in `index/brain.db` under the normal writer lock. SQLite removes derived rows when the base note is replaced or removed. Resolution at read time handles appearing or disappearing targets without rewriting referrers. Missing or changed graph inputs require another `graph-index`; it is safe to repeat after interruption. No pairwise similarity pass or embedding store. The existing freshness check still stats the vault; this is not constant-time retrieval.

`brain graph-index --project bananaos --full` re-extracts one project. After restoring Markdown to a fresh installation, rebuild the ordinary index with `brain index --full` **before** regenerating any desired project graphs. A full ordinary rebuild invalidates all projections. Keep a separate backup of Markdown and private history; never restore knowledge from exported JSON. No graph process needs to be stopped or service restarted.

## Unimatrix pages (opt-in HTML)

`brain graph-index --project NAME --unimatrix` also publishes private, self-contained HTML: no server, network fetch or dependencies. It writes one scoped page, `index/unimatrix/NAME.html`, for that project and refreshes `index/unimatrix/index.html`, which links the published project pages. That command also enrolls the project: from then on `brain` commands that check the index refresh its page after a note is edited, moved, removed or turns secret. Enrollment lives in `index/brain.db`. If that file is deleted, the next index run withdraws the pages; publish them again with the same command.

```sh
brain graph-index --project bananaos --unimatrix
firefox index/unimatrix/index.html   # from the repo root; or index/unimatrix/bananaos.html
```

After regenerating, reload the open page in Firefox (e.g. `Ctrl+R`). Search matches labels, vault paths and provenance.

**Privacy and scope.** Pages stay in the local, git-ignored `index/` directory. They expose titles, paths, dates, source text, status, claim keys and values, basis, revision, origin and outcome. Do not commit, publish or share them. Refresh or remove old pages immediately after deleting or reclassifying private material. Each page covers one scope (`shared` and `inbox` require separate explicit publication), includes all statuses including `stale`, contains no note bodies, and shows only extracted edges — no inferred/`same_claim` edges. A snapshot is not live evidence.

Select a node to trace incoming and outgoing references. The inspector keeps the full titles and source locations. **Gaps** highlights missing or ambiguous targets, isolated notes, notes without a source field and any effective status other than `verified`. These are review prompts, not disproof or a census of material outside the vault. Filters apply to both ends of a link. Reset them to restore the whole neighborhood.

**Removal.** `brain graph-index --project NAME --unpublish` removes one page and its directory entry; `--disable` also stops extraction. Deleting only the file does not opt out, so the page returns on a later refresh. Removing `index/unimatrix/` removes all pages; Markdown is untouched. The directory lists published filenames only. Use canonical project slugs (`index` is reserved).

## Upstream review and interoperability

Reviewed the [Graphify Labs distribution `graphifyy` 0.9.137](https://pypi.org/project/graphifyy/0.9.137/) (wheel SHA-256 `29480176e69f2002207f772ab022d1b898634518f740f24dbb9256d6f697fc4c`), not the similarly named `graphify` PyPI package. Its `LICENSE` and `NOTICE` specify Apache-2.0; `LICENSE-MIT` retains terms for earlier contributions. No upstream code is vendored. Preserve applicable notices and review transitive licenses before redistributing upstream software.

In the wheel, `graphify/extractors/markdown.py` parses document links, `cache.py` handles per-file reuse, `validate.py` defines extraction fields and confidence classes, `build.py` assembles NetworkX graphs with normalization and deduplication, and `export.py` emits node-link `links` and can generate Obsidian pages. Running the whole pipeline would duplicate extraction and risk changing note identity. Its required stack includes NetworkX, NumPy, RapidFuzz, PyYAML and many tree-sitter grammars. The adapter uses only the interchange contract by default, without installing that stack, calling a model or running Graphify's installer/agent hooks.

In an isolated environment with the reviewed distribution available, use:

```sh
brain graph projects/bananaos/a.md --project bananaos --discover --json --validate
```

This calls upstream `graphify.validate.assert_valid` before printing. It checks structure, **not truth**. Load the parsed dictionary with `graphify.paths.load_node_link_graph(data)`. This preserved both `references` and `same_claim` between the same two notes in the isolated interoperability check. **Do not use `build_from_json` for this**: even with `directed=True, dedup=False`, it collapsed those parallel relations into one. The separate batch extraction API `build()` expects `edges` instead of `links`. Never round-trip a consumer's merged graph back into Markdown.

## Isolated checks

`python3 tests/test_graph.py` runs CLI regressions including recovery from a lost database. `python3 tests/bench_graph.py` compares complete text paths in process on a generated temporary vault. Both use copied CLI code, not the live index. A hit means the expected related path was returned as a result, not that the user received a correct answer. The deliberately linked fixtures test reachability, not general recall.

Example host run (30 synthetic notes, six queries repeated three times, including both search and graph calls where applicable):

| Retrieval | Related paths | Median ms | Mean estimated tokens |
|---|---:|---:|---:|
| Brief | 0/6 | 3.98 | 56 |
| Expand | 2/6 | 4.09 | 65 |
| Brief plus graph | 4/6 | 8.12 | 98 |
| Brief plus graph and discovery | 6/6 | 8.03 | 108 |

Graph extraction after ordinary indexing processed 30, 0 and 1 notes on initial, unchanged and single-edit runs respectively. The extra call costs time and context: use it only when a relationship matters. Timings exclude interpreter startup and do not predict full-vault performance.
