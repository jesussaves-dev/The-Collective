# Frontend prototype

`prototype/test.html` is the AI Studio frontend prototype (provided as
`~/test.html`; the file carries no generator marker) — the standalone
"THE COLLECTIVE // UNIMATRIX 01 ORCHESTRATION" console prototype: one
self-contained HTML file, inline
CSS/JS, canvas cube + knowledge graph, Queen chat, memory bank,
assimilation chamber, sentinel approvals, configuration, drone drawer.

Status: **visual/UX prototype with mocked state.** It makes no network
requests; provider bridges are labelled "(Mocked)" and all telemetry,
missions, memories, and approvals are in-memory demo data. Open the file
directly in a browser to review it.

Integration requirements for wiring it to The Collective/Unimatrix live in
`../CLAUDE.md` ("Frontend integration requirements"). In short: no direct
vault access from the browser, writes only through `brain triage` →
`brain remember`/`capture`, real data only via bounded `brain` CLI calls
behind a local adapter, untrusted note text always escaped, no fake
liveness presented as real.
