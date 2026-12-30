# Notice — licensing and attribution

`LICENSE` (MIT) covers this repo's own code, documentation, tests, and the
frontend prototype in `frontend/prototype/test.html`.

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
- Research-stage projects credited in `docs/RESEARCH.md` (all MIT; ideas
  only, no code adopted wholesale).
- Obsidian is an optional external viewer/editor for the Markdown vault;
  it is not required and not included.

Test fixtures contain obviously synthetic credential-shaped strings used to
verify secret refusal (e.g. `password: hunter2…`, tokens assembled by string
concatenation). They are not real credentials.
