# Notice — licensing and attribution

`LICENSE` (MIT) covers this repo's own code, documentation, tests, and the
frontend prototype in `frontend/prototype/test.html`.

The standalone Unimatrix harness (`harness/`, `harness/webui/`,
`bin/unimatrix`, its tests and `docs/unimatrix/`) was integrated from the
`candidate/unimatrix-op03-web-ui` snapshot (standalone `0f9e696`) on the
`ascension/collective-unimatrix` branch. It is original MIT code
(`Copyright (c) 2026 jesussaves-dev`) derived from the qualified Collective
baseline `ce1404e`; it now runs on this repo's single `brain/brain.py`.

The standalone Unimatrix snapshot branches (`candidate/unimatrix-main`,
`candidate/unimatrix-01-visual-ux`, `candidate/unimatrix-op02`,
`candidate/unimatrix-op03-web-ui`) carry the same MIT terms
(`Copyright (c) 2026 jesussaves-dev`; see each branch's `LICENSE`/`NOTICE.md`).
Their code is stdlib-only Python plus a dependency-free vanilla
HTML/CSS/JS web UI — no third-party code is vendored. Sanitization and
source commits are recorded in `docs/PROVENANCE.md`; mission framing in
`docs/ASCENSION.md`.

Upstream components this project *interoperates with or was inspired by* —
**none of their code is vendored in this repo**:

- **Graphify** (`graphifyy` 0.9.137 distribution reviewed): Apache-2.0, with
  an MIT `LICENSE-MIT` retaining terms for earlier contributions. This repo
  implements a bounded Graphify-JSON-compatible adapter only; see
  `docs/GRAPHIFY.md` for the reviewed upstream contract and interchange rules.
  Preserve upstream notices and review transitive licenses before ever
  redistributing upstream software itself.
- **Python** standard library (PSF License) and **SQLite** (public domain):
  runtime dependencies of `brain/brain.py`; no copies are included.
- **OMP / Oh My Pi** and model providers: host runtime only, not included.
- Research-stage projects credited in `docs/RESEARCH.md`: ideas only, no code
  taken from any of them. Most are MIT-licensed upstream;
  `CoMfUcIoS/second-brain-mcp` carried no licence file when checked.
- **OpenFactory** (AgentlyLabs/OpenFactory, MIT, `Copyright (c) 2026 Agently`):
  ideas for development mode, no code; see `docs/DEVMODE.md`.
- Optional or test-only tools, not included: `graphifyy` (only for
  `--validate`), `git`, bubblewrap or util-linux for the drone sandbox,
  `pytest`, Node.js, `jsdom` and Playwright.
- The README loads its badges from shields.io when it is viewed.
- Obsidian is an optional external viewer/editor for the Markdown vault;
  it is not required and not included.

Test fixtures contain obviously synthetic credential-shaped strings used to
verify secret refusal (e.g. `password: hunter2…`, tokens assembled by string
concatenation). They are not real credentials.
