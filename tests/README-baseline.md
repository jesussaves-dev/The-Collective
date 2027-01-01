# Adapted baseline suite (M1)

The 8 `test_*.py` files `test_brain, test_gate, test_audit, test_autonomy,
test_graph, test_recall, test_unimatrix, test_unimatrix_explore` are copies
of the qualified Collective baseline suite (ce1404e, 166 tests) placed flat
in `tests/` so their repo-relative `brain/` lookups resolve to this repo.

Adaptations vs upstream (only these):

1. `test_brain.py` setUp adds `B.ROOT = self.tmp` so tests that probe
   `B.ROOT / "nonexistent-dir-xyz"` never touch the install root.
2. Its setUp also unsets `BRAIN_NO_METRICS` (see below).
3. Nothing else. No path substitutions (upstream tests contain zero
   hardcoded `~/collective` strings; fake `demo-linux` cwd
   inference works via the port's built-in PROJECT_DIRS fallback and
   `project-registry.json` repoDirs).

`test_brain.py` reads the metrics it causes, so its setUp removes
`BRAIN_NO_METRICS`; the suite gives the same result with and without it. Harness tests strip
`BRAIN_*`/`GIT_*` themselves. Unset `UNIMATRIX_ROOT/VAULT/DB` and
`COLLECTIVE_ROOT` when running the full suite (they are part of the port's
configuration surface), and keep the checkout outside the temporary directory,
which the sandbox hides as a whole.

Upstream telemetry is fail-silent (`BRAIN_NO_METRICS` opt-out) and writes
only beside the (temp) index DB; the standalone suite makes no network
calls and never writes to the production vault.
