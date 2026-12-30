# NOTICE — standalone Unimatrix snapshot branches

This branch is a sanitized snapshot of the standalone Unimatrix repository
(`~/unimatrix`, branch `dev/unimatrix-01-visual-ux` @ `666375a`) published in
jesussaves-dev/The-Collective as a development candidate. It is the parent
lineage of OP02 (`119a2fe`) and OP03 (`0f9e696`); see those branches for the
later shared-consciousness and web-UI work. Not merged, not
production-qualified.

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
