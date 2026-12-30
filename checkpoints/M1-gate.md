# M1 gate record — Operation Unimatrix 01

Date: 2026-12-29. Verdict: **PASS**. Scope: standalone `brain` CLI port with
parameterized paths + Pi-runtime core (direct provider transport, agent
loop, tool handling, session management), stdlib only.

| Gate | Evidence (observed) |
|---|---|
| G1.1 | Adapted baseline suite vs port: 166 passed (8 files, flat in `tests/`; only adaptation `B.ROOT = self.tmp` in test_brain setUp). Full run incl. runtime+M0: **217 passed** (166 + 35 runtime + 16 scaffold), 0 skips shown |
| G1.2 | Zero silent skips: pytest summary `217 passed`, no skipped/xfailed counts |
| G1.3 | Synthetic fixture (/tmp/uni-probe2): `--root` flag → 3 notes/0 secret; `UNIMATRIX_ROOT` env → identical; empty `UNIMATRIX_ROOT=''` + `--root` → flag wins, vault=/tmp/uni-probe2/vault (never cwd) |
| G1.4 | Hidden compat flags preserved (reviewer diff: `resume --held/--objective`, `show --open-objective` SUPPRESS unchanged) |
| G1.5 | Rebuild: delete-equivalent fresh `--db` + `index --full` → 3 notes, 0 secret, conflicts [] |
| G1.6 | `grep -rn ~/collective brain/ harness/ bin/ project-registry.json` → no matches |
| G1.7 | Sentinel (security-reviewer, kimi-k3.2-flash:high): round 1 BLOCKED (key leak via exception text, empty-env→cwd) → round 2 **CLEAR**. Reviewer (kimi, non-author): BLOCKED→BLOCKED(orphan-flush P2)→**CLEAR** |

## Review findings fixed (root cause, regression-tested)

- P1 empty `UNIMATRIX_ROOT/VAULT/DB` resolved to cwd (production-write risk)
  → normalized to unset in `main()` + `configure()`; regression test.
- P1 API key leaked via `str(exc)` (http.client header ValueError) →
  key charset validation at load; errors carry exception class name only.
- P1/P2 orphan tool results → assistant `tool_calls` persisted before
  dispatch; prompt view pairs results, synthesizes interrupted-turn
  results immediately after the call block.
- P2 malformed tool-arg JSON coerced to `{}` and dispatched →
  `arguments_error` propagated; never dispatched.
- P2 cleartext/cross-origin redirect credential forwarding → https-only
  (loopback exception), userinfo rejected, cross-origin redirects refused.
- P3 registry JSON shape validation; session listing/symlink guards; log
  control-char sanitization. Residual P3s (in-process main() state,
  symlink TOCTOU, C1 controls) recorded by Sentinel as non-blocking.

## Resource consumption (actual)

- Gather: 3 scouts (hy4-flash:low), 0 failures.
- Build: 1 builder (muse-ember-1.1:high, runtime core) + lead (port patches,
  registry, bin, tests adaptation, fixes).
- Verify: reviewer kimi-k3.2-flash:high (3 rounds), security-reviewer
  kimi-k3.2-flash:high (2 rounds). No premium/$15-tier models used.
- Test time: baseline+runtime suites ~90–97s per full run (3 runs).

## Honest limits

- Provider transport tested only via fake transport (no network call made
  in M1; endpoint `https://opencode.ai/inference/go/v1` is the documented
  OMP default, key/model fail-closed from env).
- `chat` registers no tools by default (empty registry): loop mechanics
  proven with test-registered tools; production tool surface is M2+.
- In-process repeated `brain.main()` calls retain prior configure() state
  (fresh CLI processes unaffected) — accepted P3.
