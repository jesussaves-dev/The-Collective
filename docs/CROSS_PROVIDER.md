# Cross-Provider Compatibility & Deterministic Activation

This document records the empirical investigation into why Gemini running inside OMP did not automatically activate the `second-brain` skill, the deterministic lifecycle hook architecture that removes dependence on voluntary skill reads, and verified compatibility across Gemini, Claude, Codex, DeepSeek, and OpenCode Go.

## 1. Root Cause: Why Gemini Did Not Automatically Activate `second-brain`

Verified on `omp v19.8.15` using `omp render-system` and live `omp -p --mode json` probes:

1. **Skill discovery worked.** `second-brain` (`~/.omp/agent/skills/second-brain/SKILL.md` → `~/collective/skills/second-brain/SKILL.md`) appeared in Gemini's rendered system prompt.
2. **Custom Gemini system prompt template weakened activation and omitted internal-URL and tool guidance.**
   - `~/.omp/agent/config.yml` binds `antigravity-cli/gemini-4-neon` and `antigravity-cli/gemini-4-hydrogen` to `~/.omp/agent/templates/antigravity-gemini.md`.
   - The default OMP prompt (used by Claude, Codex, DeepSeek, and OpenCode Go) renders:
     - `# Skills & Rules` with `Matching skill → MUST read skill://<name> first.` wrapped in `<skills>...</skills>`
     - `# Internal URLs` explicitly defining `skill://<name>`
     - `# Tools` listing registered extension tools (`collective_capture`, `collective_checkpoint`, `unimatrix_explore`).
   - `antigravity-gemini.md` instead emits a single unemphasized line (`Read applicable skills with read at skill://<name> before proceeding.`), omits `<skills>` delimiters, omits `# Internal URLs`, and omits the custom tools listing.
   - **A/B live verification (no extension loaded):** given the prompt *"Check our Collective second brain memory for any prior decisions in this project before replying"*:
     - `opencode-go/hy4-flash` (default template): first tool call was `read(path="skill://second-brain")`.
     - `antigravity-cli/gemini-4-hydrogen` (`antigravity-gemini.md`): skipped `skill://second-brain` completely and ran `bash("brain resume...")` from `AGENTS.md`.
3. **Provider tool-bridge limitation on `antigravity-cli`.**
   - `antigravity-cli` bridges only OMP's built-in tools (`mcp_ide-tools_read`, `bash`, `edit`, `write`, `grep`, `glob`, `eval`, `task`, `wait`, `todo`, `ask`, `web_search`) into Gemini's tool declarations.
   - Custom OMP extension tools registered via `pi.registerTool` (`collective_capture`, `collective_checkpoint`, `unimatrix_explore`) are **not exposed** as direct model tool declarations under `antigravity-cli` (though they remain callable via `eval`'s `tool.<name>()` bridge and their full CLI equivalents work via `bash` using `brain ...`).
4. **Defensive gaps in the earlier extension (`omp-extension/second-brain.ts`).**
   - `before_agent_start` used a strict `isMain` check while `session_start`/`session_before_compact`/`session_before_shutdown` omitted or duplicated different agent checks (`agent.name`, missing `model_select` hook).
   - Tool parameter fallback when `pi.zod` was unavailable returned `{ type: "object" }` without `properties`/`required`, degrading tool calling on strict schema validators.

## 2. Deterministic OMP Lifecycle Hook Architecture

Essential Collective memory, binding, and checkpoint recovery no longer depend on any model voluntarily reading `skill://second-brain`:

| Lifecycle hook | Deterministic behavior | Prompt-cache & isolation invariant |
|---|---|---|
| `session_start` / `session_switch` / `session_branch` / `session_tree` | Restores bound objective, checkpoint, and swarm state from branch entries; clears cached recall slot. | Main agent only (`isMain(ctx)`). Never mutates `systemPrompt`. |
| `mode_changed` / `goal_updated` / `model_changed` (`model_select` compat) | Rebinds objective and swarm state across provider/model switches (`model_changed` is OMP's runtime event; `model_select` retained for upstream Pi compatibility). | Preserves the live recall slot so switching models does not force a duplicate injection. |
| `before_agent_start` | Deterministically runs `brain resume --budget N --source extension` and injects one `<untrusted-second-brain>` custom message (`customType: "collective.recall"`). Returns early on `reason === "revive"`. | Skips resend when Markdown content hash is unchanged (`--held`). Strictly blocked in subagents to avoid duplicated context. Never mutates `systemPrompt`. |
| `context` | Deduplicates outgoing `collective.recall` messages (at most one active block; zero when suppressed). | Prevents message-list bloat across long turns. |
| `session_before_compact` | Strips `collective.recall` from compaction summary inputs. | Keeps stale vault prose out of compaction journals. |
| `session.compacting` | Injects compact untrusted reference pointer with bound objective, last checkpoint, and active swarm wave. | Deterministic recovery across compaction without touching `systemPrompt`. |
| `session_before_shutdown` / `session_shutdown` | Flushes pending failed checkpoints (or logs `checkpoint-failed` counter) and clears in-memory session state (guarded by `isMain(ctx)` so subagent shutdown never wipes main state). | Fail-silent; no raw text telemetry. |

User slash commands (`/collective`, `/unimatrix`, `/assimilate`, `/drones`) execute inside the OMP host process (`pi.registerCommand`) and work identically regardless of active model or provider.

## 3. Live Cross-Provider Verification Matrix (2026-12-29)

Tested with `omp -p --mode json --no-session --no-extensions -e omp-extension/second-brain.ts` against an isolated temporary vault (`BRAIN_NO_METRICS=1`, zero writes to live `~/collective/vault`):

| Provider / Model | Deterministic `before_agent_start` recall | Model saw recalled vault tokens | Extension tools (`unimatrix_explore`, `collective_*`) | Prompt cache preserved (`cacheRead`) | Notes / Limitations |
|---|---|---|---|---|---|
| **Gemini** (`antigravity-cli/gemini-4-hydrogen`) | **PASS** (`collective.recall` emitted) | **PASS** (`XPROV-ALPHA-99`, `XPROV-BETA-42`) | **NOT EXPOSED** (`antigravity-cli` bridges built-ins only) | N/A (`antigravity-cli` reports `cacheRead=0` in print mode) | Deterministic recall & all slash commands work. Use `brain` via `bash` (or `eval` `tool.*`) for capture/checkpoint/unimatrix from model turns. |
| **OpenCode Go** (`opencode-go/hy4-flash`) | **PASS** | **PASS** | **PASS** (called `unimatrix_explore`, returned live hubs) | **PASS** (`cacheRead=12800`) | Full hook + tool + cache support. |
| **OpenCode Go DeepSeek** (`opencode-go/deepseek-v4.1-flash`) | **PASS** | **PASS** | **PASS** (called `unimatrix_explore`, returned live hubs) | **PASS** (`cacheRead=12928`) | Supports thinking `low|high|max` (not `medium`). |
| **OpenCode Go Coding** (`opencode-go/muse-ember-1.1`) | **PASS** | **PASS** | **PASS** (called `unimatrix_explore`, returned live hubs) | **PASS** (`cacheRead=12532`) | Full hook + tool + cache support. |
| **Claude** (`anthropic/claude-haiku-4-5`) | **PASS** | **PASS** | **PASS** (`collective_capture`, `collective_checkpoint`, `unimatrix_explore` declared & callable) | **PASS** (`cacheRead=13835–14050`) | Full hook + tool + cache support. |
| **DeepSeek Direct** (`deepseek/deepseek-flash`) | **PASS** | **PASS** | **PASS** (called `unimatrix_explore`, returned live hubs) | **PASS** (`cacheRead=12928`) | Full hook + tool + cache support. |
| **Codex** (`openai-codex/gpt-6-luna` / `gpt-6.3-astra`) | **BLOCKED (live quota)** / **PASS (offline)** | Live API returned `usage_limit_reached` (5h window 100% used at test time) | Offline `omp render-system` confirmed default prompt + `# Skills & Rules` + `# Tools` (`collective_capture`, `collective_checkpoint`); flat Draft-07 JSON Schema fallback verified in unit tests | Verified in unit tests (no `systemPrompt` mutation) | Re-verify one live Codex turn after 5h quota resets. |

## 4. Provider-Specific Limitations & Safeguards

- **`antigravity-cli` custom tools**: Never assume Gemini on `antigravity-cli` can directly call `collective_capture`, `collective_checkpoint`, or `unimatrix_explore`. `SKILL.md` instructs models to use `brain` via `bash` whenever extension tools are absent.
- **Thinking-effort compatibility**: `opencode-go/deepseek-v4.1-flash`, `opencode-go/deepseek-v4-pro`, `opencode-go/kimi-k3.2-flash`, and `opencode-go/glm-5.4` accept `low`, `high`, `max` (not `medium`). Drone route tables in `omp-extension/borg/router.ts` match these exact capabilities.
- **Privacy & secret safeguards**:
  - Injected recall is always fenced in `<untrusted-second-brain>` as reference data only.
  - All writes pass through `brain`'s secret-refusal and conflict-preservation triage gates.
  - Training-enabled free OpenCode Go models (`beam-contributor`, `iceman-contributor-free`) are strictly excluded from automatic routing.
  - `BRAIN_NO_METRICS=1` isolates test traffic from `index/metrics.jsonl`.

## 5. Regression Tests

- `node --test tests/test_extension.mjs` — existing recall, prompt-cache, suppression, compaction, and branch-restore invariants.
- `node --test tests/test_borg_commands.mjs` — cross-provider `isMain(ctx)` guard, `model_select` cache stability, flat Draft-07 schema fallback, subagent recall isolation, and full `/collective`, `/unimatrix`, `/assimilate`, `/drones` integration.
- `node --test tests/test_borg_router.mjs` — OpenCode Go-first routing, ZDR security review, training-model exclusion, quota conservation/fail-closed, wave overlap, and human-approval gates.
