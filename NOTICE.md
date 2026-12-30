# NOTICE — standalone Unimatrix snapshot branches

This branch is a sanitized snapshot of the standalone Unimatrix repository
(`~/unimatrix`, branch `feat/op02-unified-consciousness` @ `119a2fe`)
published in jesussaves-dev/The-Collective as a development candidate. It is
**not** merged into `main` and is **not** a production-qualified release.
The later OP03 web-UI candidate is on `candidate/unimatrix-op03-web-ui`.

- Original code (Python `harness/`, `brain/`, `bin/unimatrix`, tests): MIT,
  `Copyright (c) 2026 jesussaves-dev`. See `LICENSE`.
- Derived from the qualified Collective baseline `ce1404e`
  (tag `borg-v1.0.0-qualified`); `brain/brain.py` derives from that baseline.
- Sanitization applied for publication: absolute home-directory paths in
  docs/checkpoints/tests replaced with `~/…` (functional test paths made
  env/`Path.home()`-based with skip-if-absent); personal repository-directory
  mappings in `brain/brain.py` defaults and `project-registry.json` replaced
  with demo entries; fixture codenames (`peelosophy` → `demo`,
  `BananaLinux` → `demo-linux`) replaced consistently; checkpoint PNG
  screenshots excluded (markdown/text qualification reports retained).
  See `docs/PROVENANCE.md` on `main` for the full record.
- No vault contents, indexes, sessions, runtime state, or credentials are
  included.
