// Pure Borg Drone routing, quota, concurrency, wave-overlap, budget, and human-approval policy engine.
// Zero side effects, zero I/O, 100% unit-testable.
//
// Invariants:
// 1. NEVER route automatically to training-enabled free models.
// 2. When policy is "strict-go" (or active preset is "opencode-go"), fail-closed on OpenCode Go models only.
// 3. Security-reviewer (Sentinel) in Go mode uses ZDR (0-day retention) models only; in hybrid mode can use
//    configured Anthropic Claude reviewer for high-assurance security audits.
// 4. Auditor (reviewer) prefers a vendor family independent of every writer model in the current session/swarm.
// 5. Destructive, privileged, remote-repo, and merge actions require explicit human approval.

export const GO_PREFIX = "opencode-go/";

// Verified OpenCode Go non-training paid models (monthly allowance tier & retention verified 2026-12-29).
export const MODELS = {
  HY4_FLASH: "opencode-go/hy4-flash", // $100/mo, ~60,700 req/5h, ZDR — cheapest reliable gatherer
  DEEPSEEK_FLASH: "opencode-go/deepseek-v4.1-flash", // $100/mo, ZDR, efforts: low|high|max — economical reasoning
  MUSE_EMBER: "opencode-go/muse-ember-1.1", // $60/mo, 30d no-train — strongest Go coding worker
  SUBQ_SAVANT: "opencode-go/subq-savant-1.5", // $30/mo, 4.2M ctx, 30d no-train — huge-context analyst
  KIMI_FLASH: "opencode-go/kimi-k3.2-flash", // $15/mo, ZDR, efforts: low|high|max — strong independent reasoning/audit
  DEEPSEEK_PRO: "opencode-go/deepseek-v4-pro", // $15/mo, ZDR — deep independent reasoning/audit
  MINIMAX_M4: "opencode-go/minimax-m4", // $15/mo, ZDR — coding & independent audit
  CLAUDE_SONNET: "anthropic/claude-sonnet-5-6", // Premium hybrid security/escalation
  CLAUDE_OPUS: "anthropic/claude-opus-5-6", // Premium escalation
} as const;

export const TRAINING_MODELS: Record<string, true> = {
  "opencode-go/beam-contributor": true,
  "opencode-go/iceman-contributor-free": true,
};

export const ZDR_MODELS: Record<string, true> = {
  [MODELS.HY4_FLASH]: true,
  [MODELS.DEEPSEEK_FLASH]: true,
  [MODELS.KIMI_FLASH]: true,
  [MODELS.DEEPSEEK_PRO]: true,
  [MODELS.MINIMAX_M4]: true,
  "opencode-go/glm-5.3-flash": true,
  "opencode-go/glm-5.4": true,
  "opencode-go/mimo-v2.6-flash": true,
  "opencode-go/qwen3.8-flash": true,
  "opencode-go/qwen4-max": true,
  "opencode-go/step-5": true,
};

export type DroneRole =
  | "gatherer"
  | "mechanic"
  | "analyst"
  | "builder"
  | "auditor"
  | "sentinel"
  | "queen";

export type SwarmPolicy = "go-first" | "strict-go" | "hybrid";

export const AGENT_TO_ROLE: Record<string, DroneRole> = {
  scout: "gatherer",
  gatherer: "gatherer",
  sonic: "mechanic",
  mechanic: "mechanic",
  analyst: "analyst",
  task: "builder",
  builder: "builder",
  reviewer: "auditor",
  auditor: "auditor",
  "security-reviewer": "sentinel",
  sentinel: "sentinel",
  "second-opinion": "queen",
  queen: "queen",
};

export const WRITER_ROLES: Record<DroneRole, boolean> = {
  gatherer: false,
  mechanic: true,
  analyst: false,
  builder: true,
  auditor: false,
  sentinel: false,
  queen: false,
};

export const CONSERVE_AT = 0.80;
export const FULL_AT = 0.98;
export const DEFAULT_MAX_CONCURRENCY = 3;
export const HOST_MAX_CONCURRENCY = 4;
export const DEFAULT_MAX_DISPATCHES = 12;
export const DEFAULT_MAX_FAILURES = 4;
export const DEFAULT_MAX_WAVES = 6;

const NORMAL_GO_ROUTES: Record<DroneRole, string[]> = {
  // Cheapest reliable high-mileage ZDR models for gathering drones.
  gatherer: [
    `${MODELS.HY4_FLASH}:low`,
    `${MODELS.DEEPSEEK_FLASH}:low`,
    `${MODELS.MUSE_EMBER}:low`,
    `${MODELS.SUBQ_SAVANT}:low`,
  ],
  // Fast mechanical batch edits.
  mechanic: [
    `${MODELS.MUSE_EMBER}:low`,
    `${MODELS.HY4_FLASH}:low`,
    `${MODELS.DEEPSEEK_FLASH}:low`,
  ],
  // Economical reasoning models for analysis & design synthesis.
  analyst: [
    `${MODELS.DEEPSEEK_FLASH}:high`,
    `${MODELS.SUBQ_SAVANT}:medium`,
    `${MODELS.KIMI_FLASH}:high`,
    `${MODELS.HY4_FLASH}:high`,
  ],
  // Stronger coding models for development.
  builder: [
    `${MODELS.MUSE_EMBER}:high`,
    `${MODELS.DEEPSEEK_FLASH}:high`,
    `${MODELS.MINIMAX_M4}:high`,
    `${MODELS.HY4_FLASH}:high`,
    `${MODELS.SUBQ_SAVANT}:high`,
  ],
  // Capable independent reasoning models for review (filtered by writer family).
  auditor: [
    `${MODELS.KIMI_FLASH}:high`,
    `${MODELS.DEEPSEEK_PRO}:high`,
    `${MODELS.HY4_FLASH}:high`,
    `${MODELS.MUSE_EMBER}:high`,
    `${MODELS.DEEPSEEK_FLASH}:high`,
  ],
  // Security review: strictly ZDR models in OpenCode Go mode.
  sentinel: [
    `${MODELS.KIMI_FLASH}:high`,
    `${MODELS.DEEPSEEK_PRO}:high`,
    `${MODELS.MINIMAX_M4}:high`,
    `${MODELS.DEEPSEEK_FLASH}:high`,
    `${MODELS.HY4_FLASH}:high`,
  ],
  // Escalation / second opinion: distinct vendor family from lead.
  queen: [
    `${MODELS.KIMI_FLASH}:high`,
    `${MODELS.DEEPSEEK_PRO}:high`,
    `${MODELS.MINIMAX_M4}:high`,
    `${MODELS.SUBQ_SAVANT}:high`,
    `${MODELS.HY4_FLASH}:high`,
  ],
};

// High-mileage $100/mo & $60/mo Go models first when >=80% of any Go window is consumed.
const CONSERVE_GO_ROUTES: Record<DroneRole, string[]> = {
  gatherer: [`${MODELS.HY4_FLASH}:low`, `${MODELS.DEEPSEEK_FLASH}:low`, `${MODELS.MUSE_EMBER}:low`],
  mechanic: [`${MODELS.HY4_FLASH}:low`, `${MODELS.MUSE_EMBER}:low`, `${MODELS.DEEPSEEK_FLASH}:low`],
  analyst: [`${MODELS.DEEPSEEK_FLASH}:high`, `${MODELS.HY4_FLASH}:high`, `${MODELS.MUSE_EMBER}:medium`],
  builder: [`${MODELS.HY4_FLASH}:high`, `${MODELS.DEEPSEEK_FLASH}:high`, `${MODELS.MUSE_EMBER}:medium`],
  auditor: [`${MODELS.HY4_FLASH}:high`, `${MODELS.DEEPSEEK_FLASH}:high`, `${MODELS.MUSE_EMBER}:high`],
  sentinel: [`${MODELS.DEEPSEEK_FLASH}:high`, `${MODELS.HY4_FLASH}:high`, `${MODELS.KIMI_FLASH}:high`],
  queen: [`${MODELS.DEEPSEEK_FLASH}:high`, `${MODELS.HY4_FLASH}:high`, `${MODELS.SUBQ_SAVANT}:high`],
};

export type RouterState = {
  used?: number;
  cooling: Set<string>;
  wrote: Set<string>;
  lead?: string;
  preset?: string;
  policy: SwarmPolicy;
  dispatchesUsed: number;
  maxDispatches: number;
  failures: number;
  maxFailures: number;
  /** Dispatch slots protected for independent review roles (auditor/sentinel); writers cannot consume them. */
  reserveReview?: number;
  escalate?: boolean;
};

export type RouteDecision = {
  role: DroneRole;
  model: string[];
  note: string;
  blocked?: string;
  mode: "normal" | "conserve" | "limit";
};

export function bare(selector: string): string {
  return selector.replace(/:[a-z]+$/, "");
}

export function familyOf(selector: string): string {
  const full = bare(selector);
  if (full.startsWith("anthropic/")) return "anthropic";
  if (full.startsWith("openai-codex/") || full.startsWith("openai/")) return "openai";
  if (full.startsWith("antigravity-cli/") || full.startsWith("google/")) {
    return full.includes("claude") ? "anthropic" : "google-gemini";
  }
  const id = full.replace(/^opencode-go\//, "");
  if (id.startsWith("muse-")) return "meta-muse";
  if (id.startsWith("deepseek-")) return "deepseek";
  if (id.startsWith("hy4")) return "tencent-hy";
  if (id.startsWith("kimi-")) return "moonshot-kimi";
  if (id.startsWith("subq-")) return "subquadratic";
  if (id.startsWith("minimax-")) return "minimax";
  if (id.startsWith("glm-")) return "zhipu-glm";
  if (id.startsWith("qwen")) return "alibaba-qwen";
  if (id.startsWith("mimo-")) return "xiaomi-mimo";
  if (id.startsWith("step-")) return "stepfun";
  if (id.startsWith("longcat-")) return "meituan-longcat";
  return id;
}

function modelIdPart(selector: string): string {
  const b = bare(selector).trim().toLowerCase();
  const slash = b.indexOf("/");
  return slash >= 0 ? b.slice(slash + 1) : b;
}

const TRAINING_MODEL_IDS: Record<string, true> = {
  "beam-contributor": true,
  "iceman-contributor-free": true,
};

export function isTrainingModel(selector: string): boolean {
  const b = bare(selector).trim().toLowerCase();
  return Object.hasOwn(TRAINING_MODELS, b) || Object.hasOwn(TRAINING_MODEL_IDS, modelIdPart(b));
}

function isUnsafePattern(selector: string): boolean {
  const s = selector.trim();
  if (!s) return true;
  if (s.includes("*") || s.includes("?")) return true;
  // Reject unqualified patterns without provider/model (except UI display placeholders).
  if (!s.includes("/") && !s.startsWith("<")) return true;
  return false;
}

export function isSafeGoModel(selector: string): boolean {
  if (isUnsafePattern(selector)) return false;
  const id = bare(selector);
  return id.startsWith(GO_PREFIX) && !isTrainingModel(id);
}

export function isZdrGoModel(selector: string): boolean {
  return Object.hasOwn(ZDR_MODELS, bare(selector));
}

export function quotaMode(used?: number): "normal" | "conserve" | "limit" {
  if (used === undefined) return "normal";
  if (used >= FULL_AT) return "limit";
  if (used >= CONSERVE_AT) return "conserve";
  return "normal";
}

export function resolveRole(agent: string): DroneRole {
  return Object.hasOwn(AGENT_TO_ROLE, agent) ? AGENT_TO_ROLE[agent] : "builder";
}

export function effectivePolicy(policy: SwarmPolicy, preset?: string): SwarmPolicy {
  // Preset "opencode-go" ALWAYS enforces fail-closed strict-go (never leaks to non-Go providers).
  if (preset === "opencode-go") return "strict-go";
  return policy;
}

function dedupeModels(models: string[], strictGo: boolean): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const m of models) {
    if (!m || isUnsafePattern(m) || isTrainingModel(m)) continue;
    if (strictGo && !isSafeGoModel(m)) continue;
    if (seen.has(m)) continue;
    seen.add(m);
    out.push(m);
  }
  return out;
}

/**
 * Compute model routing for a Borg drone dispatch.
 * Enforces budget circuit breakers, OpenCode Go quota conservation, no-training, ZDR, and family independence.
 */
export function routeDrone(agent: string, configured: string[], state: RouterState): RouteDecision {
  const role = resolveRole(agent);
  const mode = quotaMode(state.used);
  const policy = effectivePolicy(state.policy, state.preset);
  const strictGo = policy === "strict-go";

  if (state.dispatchesUsed >= state.maxDispatches) {
    return {
      role,
      model: [],
      mode,
      note: `dispatch budget reached (${state.dispatchesUsed}/${state.maxDispatches})`,
      blocked: `Swarm dispatch budget exhausted (${state.dispatchesUsed}/${state.maxDispatches}). Run /drones recover or /drones stop.`,
    };
  }
  if (state.failures >= state.maxFailures) {
    return {
      role,
      model: [],
      mode,
      note: `failure circuit breaker open (${state.failures}/${state.maxFailures})`,
      blocked: `Swarm circuit breaker tripped after ${state.failures} failures. Inspect failures before resuming.`,
    };
  }

  // Protected verification capacity: the last `reserveReview` dispatch slots are
  // reserved for independent-review roles so writer waves can never starve the audit.
  // Clamp to budget-1 so at least one writer dispatch is always possible.
  const reserveReview = Math.max(0, Math.min(Math.floor(state.reserveReview ?? 1), Math.max(0, state.maxDispatches - 1)));
  const isReviewRole = role === "auditor" || role === "sentinel";
  if (!isReviewRole && reserveReview > 0 && state.dispatchesUsed >= state.maxDispatches - reserveReview) {
    return {
      role,
      model: [],
      mode,
      note: `review reserve protected (${state.dispatchesUsed}/${state.maxDispatches}, reserve ${reserveReview})`,
      blocked: `Swarm dispatch budget nearly exhausted (${state.dispatchesUsed}/${state.maxDispatches}); final slot(s) reserved for independent review. Dispatch an auditor/sentinel or raise the budget.`,
    };
  }

  const safeConfigured = configured.filter(m => !isUnsafePattern(m) && !isTrainingModel(m) && (!strictGo || isSafeGoModel(m)));
  const why: string[] = [];

  if (mode === "limit") why.push(`Go ${Math.round((state.used ?? 1) * 100)}% used`);
  else if (mode === "conserve") why.push(`Go ${Math.round((state.used ?? 0) * 100)}% conserve`);
  else if (state.used === undefined) why.push("Go quota unknown");

  // Sentinel (security-reviewer) must NEVER receive non-ZDR opencode-go models under any policy/mode.
  const sentinelConfigured = safeConfigured.filter(m => !bare(m).startsWith(GO_PREFIX) || isZdrGoModel(m));

  // Hybrid Sentinel keeps premium Claude reviewer first (proven to catch defects Go missed), then ZDR Go fallbacks.
  if (role === "sentinel" && !strictGo && policy === "hybrid") {
    const prem = sentinelConfigured.length > 0 ? sentinelConfigured : [`${MODELS.CLAUDE_SONNET}:high`];
    const goZdr = NORMAL_GO_ROUTES.sentinel.filter(m => !state.cooling.has(bare(m)) && isZdrGoModel(m));
    return {
      role,
      model: dedupeModels([...prem, ...goZdr], false),
      mode,
      note: "sentinel hybrid ZDR/premium",
    };
  }

  // Hybrid Queen (escalation / second-opinion) picks a distinct vendor family from the active lead.
  if (role === "queen" && !strictGo && (policy === "hybrid" || state.escalate)) {
    const leadFam = state.lead ? familyOf(state.lead) : undefined;
    const goPool = (mode === "normal" ? NORMAL_GO_ROUTES.queen : CONSERVE_GO_ROUTES.queen)
      .filter(m => !state.cooling.has(bare(m)));
    const combined = [...safeConfigured, `${MODELS.CLAUDE_OPUS}:high`, ...goPool];
    const distinct = leadFam ? combined.filter(m => familyOf(m) !== leadFam) : combined;
    return {
      role,
      model: dedupeModels(distinct.length > 0 ? [...distinct, ...combined] : combined, false),
      mode,
      note: leadFam ? `escalation distinct from ${leadFam}` : "escalation",
    };
  }

  // When Go quota is exhausted (>=98%) and policy permits fallback, fall back to configured preset models.
  // For sentinel, never allow non-ZDR Go models in the fallback chain.
  if (mode === "limit" && !strictGo && safeConfigured.length > 0) {
    const limitPool = role === "sentinel"
      ? safeConfigured.filter(m => !bare(m).startsWith(GO_PREFIX) || isZdrGoModel(m))
      : safeConfigured;
    if (limitPool.length > 0) {
      return {
        role,
        model: dedupeModels(limitPool, false),
        mode,
        note: `Go ${Math.round((state.used ?? 1) * 100)}% used: preset fallback`,
      };
    }
  }

  const table = mode === "normal" ? NORMAL_GO_ROUTES : CONSERVE_GO_ROUTES;
  const base = table[role];
  let ready = base.filter(m => !state.cooling.has(bare(m)));
  if (ready.length === 0) {
    ready = [...base];
    why.push("all Go candidates cooling");
  } else if (ready.length < base.length) {
    why.push("skipping failed model");
  }

  const fallbackTail = strictGo ? [] : safeConfigured;

  if (role === "auditor") {
    const wroteFamilies = new Set([...state.wrote].map(familyOf));
    const diffFamily = ready.filter(m => !state.wrote.has(bare(m)) && !wroteFamilies.has(familyOf(m)));
    const diffModel = ready.filter(m => !state.wrote.has(bare(m)));
    const chosen = diffFamily.length > 0 ? diffFamily : diffModel.length > 0 ? diffModel : ready;
    if (diffFamily.length > 0) why.push("independent family from writer");
    else if (diffModel.length > 0) why.push("independent model from writer");
    return {
      role,
      model: dedupeModels([...chosen, ...ready, ...fallbackTail], strictGo),
      mode,
      note: why.join(", ") || "Go auditor",
    };
  }

  if (role === "sentinel") {
    const zdr = ready.filter(isZdrGoModel);
    const pool = zdr.length > 0 ? zdr : ready;
    const wroteFamilies = new Set([...state.wrote].map(familyOf));
    const independent = pool.filter(m => !state.wrote.has(bare(m)) && !wroteFamilies.has(familyOf(m)));
    const chosen = independent.length > 0 ? [...independent, ...pool] : pool;
    const sentinelFallback = strictGo ? [] : sentinelConfigured;
    why.push(independent.length > 0 ? "ZDR + independent" : "ZDR");
    return {
      role,
      model: dedupeModels([...chosen, ...sentinelFallback], strictGo),
      mode,
      note: why.join(", "),
    };
  }

  if (role === "queen") {
    const leadFam = state.lead ? familyOf(state.lead) : undefined;
    const distinct = leadFam ? ready.filter(m => familyOf(m) !== leadFam) : ready;
    if (leadFam && distinct.length > 0) why.push(`distinct from lead (${leadFam})`);
    return {
      role,
      model: dedupeModels([...(distinct.length > 0 ? distinct : ready), ...ready, ...fallbackTail], strictGo),
      mode,
      note: why.join(", ") || "Go escalation",
    };
  }

  return {
    role,
    model: dedupeModels([...ready, ...fallbackTail], strictGo),
    mode,
    note: why.join(", ") || `Go ${role}`,
  };
}

export function noteWriterModel(agent: string, model: string | undefined, wrote: Set<string>): void {
  if (!model || isTrainingModel(model)) return;
  const role = resolveRole(agent);
  if (WRITER_ROLES[role]) wrote.add(bare(model));
}

// ---------- Human-approval gate detector ----------
export type ApprovalGate = {
  requiresApproval: boolean;
  reasons: string[];
};

const GIT_PREFIX = String.raw`git(?:\s+(?:-[Cc]\s+\S+|--paginate|--no-pager|-p|--literal-pathspecs|--git-dir(?:=\S+|\s+\S+)|--work-tree(?:=\S+|\s+\S+)))*`;
// Command-position anchor: start of a command segment (text is split on
// newline/;/&&/||/pipe/backtick first), allowing a leading $ and filler verbs.
// Prose mentioning an action mid-sentence ("explain how sudo is documented",
// "study git push policy") must not gate routine research.
const CMD_ANCHOR = String.raw`^\s*(?:\$\s*)?(?:(?:please|run|execute|then|and\s+then)\s+)*(?:[\w$]+(?:\.[\w$]+)*\s*\(\s*["']?)?`;

const APPROVAL_RULES: readonly [RegExp, string][] = [
  [new RegExp(`${CMD_ANCHOR}${GIT_PREFIX}\\s+push\\b`, "i"), "remote git push"],
  // Mutating merge only: `git ... merge <args>` in command position. `merge-base`,
  // "merge branches", and other prose mentioning merging must not gate routine work.
  [new RegExp(`${CMD_ANCHOR}${GIT_PREFIX}\\s+merge(?:\\s|$)`, "i"), "branch merge"],
  [
    new RegExp(
      `${CMD_ANCHOR}${GIT_PREFIX}\\s+(?:reset\\s+--hard\\b|checkout\\s+--\\b|clean\\s+-[a-z]*f|branch\\s+-D\\b|stash\\s+(?:drop|clear)\\b|restore\\b)`,
      "i",
    ),
    "destructive git reset/clean/discard",
  ],
  [
    new RegExp(`${CMD_ANCHOR}(?:${GIT_PREFIX}\\s+)?force[- ]push\\b|${CMD_ANCHOR}${GIT_PREFIX}\\b[^;\\n]*\\s(?:--force(?:-with-lease)?\\b|-f\\b)`, "i"),
    "force push / history rewrite",
  ],
  // Remote publication only when an actual publishing action is invoked in command
  // position. Bare nouns ("release notes", "deployment architecture", "publish a
  // summary") and prose about publishing are not actions.
  [
    new RegExp(
      `${CMD_ANCHOR}(?:gh\\s+(?:pr|issue)\\s+(?:create|merge|close|comment|edit)\\b|gh\\s+release\\s+(?:create|upload|delete|edit)\\b|(?:npm|cargo|pnpm|yarn)\\s+(?:run\\s+)?(?:deploy|release)\\b|(?:cargo\\s+release|docker\\s+push|gem\\s+push|twine\\s+upload|uv\\s+publish|mvn\\s+deploy|gradle\\s+publish)\\b|(?:npm|cargo|pnpm|yarn|poetry|docker)\\s+publish\\b|deploy\\s+(?:to|on|the\\s+(?:server|host|device)|prod|production|staging)\\b|[\\w./-]*deploy[\\w.-]*\\.sh\\b|make\\s+release\\b)`,
      "i",
    ),
    "remote publication / deployment",
  ],
  [
    new RegExp(
      `${CMD_ANCHOR}(?:(?:sudo|doas)\\s+)?(?:rm\\b[^;|&]*?(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|(?<!\\S)-r(?!\\S)[^;|&]*?(?<!\\S)-f(?!\\S)|(?<!\\S)-f(?!\\S)[^;|&]*?(?<!\\S)-r(?!\\S))|shred\\b|wipefs\\b|mkfs\\b)`,
      "i",
    ),
    "destructive file/disk removal",
  ],
  [
    new RegExp(`${CMD_ANCHOR}(?:(?:sudo|doas)\\s+\\S|flash\\s+\\S)`, "i"),
    "privileged or block-device write",
  ],
  [
    new RegExp(`${CMD_ANCHOR}(?:delete\\s+(?:branch|vault|backup|repo)\\b|drop\\s+(?:table|database)\\b)`, "i"),
    "destructive delete/drop",
  ],
];

// Write-object forms are specific enough to match anywhere in the text:
// `dd ... of=/dev/...` and redirecting/copying onto a block device.
const APPROVAL_ANYWHERE_RULES: readonly [RegExp, string][] = [
  [/\bdd\b[^;\n]*\bof=\s*\/dev\//i, "privileged or block-device write"],
  [/(?:>|>>|\btee\b|\bcp\b|\bmv\b)[^;\n]*?\/dev\/(?:sd|nvme|mmcblk|vd|hd|loop|disk)/i, "privileged or block-device write"],
];

/** Detect whether a task/goal description involves actions that require explicit human approval. */
export function checkApprovalGate(text: string): ApprovalGate {
  const reasons: string[] = [];
  const push = (label: string) => {
    if (!reasons.includes(label)) reasons.push(label);
  };
  const segments = text.split(/[\n;`]+|\|\||&&|\|/);
  for (const [re, label] of APPROVAL_RULES) {
    if (segments.some(s => re.test(s))) push(label);
  }
  for (const [re, label] of APPROVAL_ANYWHERE_RULES) {
    if (re.test(text)) push(label);
  }
  return { requiresApproval: reasons.length > 0, reasons };
}

// ---------- Wave file-ownership & heavy-job validator ----------
export type WaveTask = {
  id: string;
  role: DroneRole;
  title: string;
  files?: string[];
  heavy?: boolean;
  requiresApproval?: boolean;
  approvalReasons?: string[];
  approved?: boolean;
  approvedConsumed?: boolean;
  status: "pending" | "running" | "done" | "failed" | "blocked-approval";
  note?: string;
  agentName?: string;
  model?: string;
  jobId?: string;
  startedAt?: string;
  finishedAt?: string;
  auto?: boolean;
  // Persistent cross-process ownership/liveness for running tasks. Set at
  // bind time by whichever process dispatched the drone (OMP harness or the
  // standalone brain Queen); heartbeatAt is refreshed in-process while the
  // owner lives. Recovery/concurrency decisions treat a task as genuinely
  // active only while its ownership is live (see drones.ts isLiveOwner).
  ownerPid?: number;
  ownerSession?: string;
  heartbeatAt?: string;
};

// ---------- Execution-boundary command classification ----------
// Authoritative authorization for bash/eval tool calls: parse the actual
// command (argv, wrapper peeling, sh -c recursion) instead of pattern-
// matching free mission text. Labels intentionally match the legacy
// approval-gate labels so consumeMatchingApproval() keeps working.
export type CommandVerdict = { reasons: string[] };

function tokenizeCommand(raw: string): string[] {
  const tokens: string[] = [];
  let cur = "";
  let quote: "'" | '"' | null = null;
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i];
    if (quote) {
      if (ch === "\\" && quote === '"' && i + 1 < raw.length) cur += raw[++i];
      else if (ch === quote) quote = null;
      else cur += ch;
    } else if (ch === "'" || ch === '"') quote = ch;
    else if (/\s/.test(ch)) {
      if (cur) tokens.push(cur);
      cur = "";
    } else cur += ch;
  }
  if (cur) tokens.push(cur);
  return tokens;
}

const BLOCK_DEV_RE = /^\/dev\/(sd|nvme|mmcblk|vd|hd|loop|disk)/;
const LABEL_DESTRUCTIVE_GIT = "destructive git reset/clean/discard";
const LABEL_FORCE = "force push / history rewrite";
const LABEL_PUBLICATION = "remote publication / deployment";
const LABEL_REMOVAL = "destructive file/disk removal";
const LABEL_PRIVILEGED = "privileged or block-device write";
const LABEL_DELETE = "destructive delete/drop";

function exeBase(tok: string): string {
  return tok.split("/").pop() ?? tok;
}

function classifyTokens(tokens: string[], depth: number): string[] {
  const reasons: string[] = [];
  const push = (r: string) => {
    if (!reasons.includes(r)) reasons.push(r);
  };
  if (tokens.length === 0 || depth > 3) return reasons;
  let i = 0;
  // Leading env assignments and $ prompt marker are not the executable.
  while (i < tokens.length && (tokens[i] === "$" || /^[A-Za-z_][A-Za-z0-9_]*=/.test(tokens[i]))) i++;
  let privileged = false;
  for (;;) {
    const tok = tokens[i];
    if (!tok) break;
    const base = exeBase(tok).toLowerCase();
    if (base === "run" || base === "execute" || base === "please") {
      i++;
      continue;
    }
    if (base === "sudo" || base === "doas") {
      privileged = true;
      i++;
      while (i < tokens.length && tokens[i].startsWith("-")) {
        const f = tokens[i];
        i++;
        if (f === "-u" || f === "-g" || f === "-h" || f === "-p" || f === "-C" || f === "-r" || f === "-t" || f === "-T") i++;
      }
      continue;
    }
    if (base === "env") {
      i++;
      while (i < tokens.length && (tokens[i].startsWith("-") || /^[A-Za-z_][A-Za-z0-9_]*=/.test(tokens[i]))) i++;
      continue;
    }
    if (base === "timeout" || base === "nice" || base === "nohup" || base === "command" || base === "time" || base === "stdbuf") {
      i++;
      // Skip wrapper flags and (timeout) duration / (nice) -n level operands.
      while (i < tokens.length && tokens[i].startsWith("-")) {
        if (tokens[i] === "-n" || tokens[i] === "-k") i++;
        i++;
      }
      if (base === "timeout" && i < tokens.length && /^\d/.test(tokens[i])) i++;
      continue;
    }
    if (base === "xargs") {
      i++;
      while (i < tokens.length && tokens[i].startsWith("-")) {
        const f = tokens[i];
        i++;
        if (f === "--") break;
        // Options that take a separate value operand (-n 1, -I {}, -a file…);
        // attached forms (-n1, --max-args=1) carry their value in the flag.
        if (["-n", "-I", "-L", "-P", "-s", "-a", "-d", "-E",
             "--max-args", "--replace", "--max-procs", "--max-chars", "--arg-file", "--delimiter"].includes(f)) i++;
      }
      continue;
    }
    if (base === "sh" || base === "bash" || base === "zsh" || base === "fish" || base === "dash") {
      const ci = tokens.indexOf("-c", i + 1);
      const inner = ci >= 0 ? tokens[ci + 1] : undefined;
      if (inner) {
        for (const r of classifyTokens(tokenizeCommand(inner), depth + 1)) push(r);
        if (privileged) push(LABEL_PRIVILEGED);
        return reasons;
      }
      break;
    }
    if (base === "eval") {
      const inner = tokens.slice(i + 1).join(" ");
      for (const r of classifyTokens(tokenizeCommand(inner), depth + 1)) push(r);
      if (privileged) push(LABEL_PRIVILEGED);
      return reasons;
    }
    break;
  }
  if (privileged && tokens[i]) push(LABEL_PRIVILEGED);
  const exe = exeBase(tokens[i] ?? "").toLowerCase();
  const args = tokens.slice(i + 1);
  if (!exe) return reasons;

  // Redirects / tee / cp / mv onto a block device, anywhere in argv.
  for (let j = 0; j < tokens.length; j++) {
    const t = tokens[j];
    if ((t === ">" || t === ">>") && tokens[j + 1] && BLOCK_DEV_RE.test(tokens[j + 1])) push(LABEL_PRIVILEGED);
    if (t.startsWith(">") && BLOCK_DEV_RE.test(t.slice(1))) push(LABEL_PRIVILEGED);
    if (t.startsWith(">>") && BLOCK_DEV_RE.test(t.slice(2))) push(LABEL_PRIVILEGED);
  }
  if ((exe === "tee" || exe === "cp" || exe === "mv") && args.some(a => BLOCK_DEV_RE.test(a))) push(LABEL_PRIVILEGED);

  const hasFlag = (re: RegExp) => args.some(a => re.test(a));
  const firstNonFlag = (() => {
    for (let j = 0; j < args.length; j++) {
      const a = args[j];
      if ((a === "-c" || a === "-C") && exe === "git") { j++; continue; }
      if (!a.startsWith("-")) return a;
    }
    return "";
  })();

  if (exe === "git") {
    const sub = firstNonFlag;
    if (sub === "push") {
      push("remote git push");
      if (hasFlag(/^--force($|-)/) || hasFlag(/^-f($|[^a-zA-Z])/)) push(LABEL_FORCE);
    } else if (sub === "merge") push("branch merge");
    else if (sub === "reset" && hasFlag(/^--hard($|\s)/)) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "checkout" && args.includes("--")) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "clean" && hasFlag(/^-.*f/)) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "branch" && hasFlag(/^-D($|\s)/)) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "stash" && (args[args.indexOf("stash") + 1] === "drop" || args.includes("clear"))) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "restore") push(LABEL_DESTRUCTIVE_GIT);
    return reasons;
  }
  if (exe === "gh") {
    const host = firstNonFlag;
    const verb = args.filter(a => !a.startsWith("-")).slice(1).join(" ");
    if ((host === "pr" || host === "issue" || host === "release" || host === "repo") &&
        /^(create|merge|close|comment|edit|upload)/.test(verb)) push(LABEL_PUBLICATION);
    return reasons;
  }
  if (["npm", "pnpm", "yarn", "cargo", "poetry", "gem", "twine", "uv", "mvn", "gradle", "docker"].includes(exe)) {
    const verb = firstNonFlag;
    if (["publish", "push", "deploy", "upload", "release"].includes(verb)) push(LABEL_PUBLICATION);
    return reasons;
  }
  if (exe === "make") {
    if (args.some(a => /^(release|deploy)(-|-|\b|$)/.test(a) || a === "release" || a === "deploy")) push(LABEL_PUBLICATION);
    return reasons;
  }
  if (exe === "rm") {
    const flaggy = args.filter(a => a.startsWith("-"));
    if (flaggy.some(a => /^--force|^--recursive/.test(a) || /^-[a-zA-Z]*[rf]/.test(a))) push(LABEL_REMOVAL);
    return reasons;
  }
  if (exe === "shred" || exe === "wipefs" || exe === "mkfs" || exe.startsWith("mkfs.")) push(LABEL_REMOVAL);
  if (exe === "dd") {
    const of = args.find(a => a.startsWith("of="));
    if (of && BLOCK_DEV_RE.test(of.slice(3))) push(LABEL_PRIVILEGED);
    return reasons;
  }
  if (exe === "flash") push(LABEL_PRIVILEGED);
  if (exe === "delete" && args[0] && ["branch", "vault", "backup", "repo"].includes(args[0])) push(LABEL_DELETE);
  if (exe.endsWith("deploy.sh") || exe === "deploy") push(LABEL_PUBLICATION);
  if (exe === "deploy" && args[0]) push(LABEL_PUBLICATION);
  return reasons;
}

/** Classify a shell command string at the execution boundary (compound-aware). */
export function classifyCommand(raw: string): CommandVerdict {
  const reasons: string[] = [];
  for (const segment of String(raw ?? "").split(/&&|\|\||;|\||\r?\n/)) {
    for (const r of classifyTokens(tokenizeCommand(segment.trim()), 0)) {
      if (!reasons.includes(r)) reasons.push(r);
    }
  }
  return { reasons };
}

/** Extract candidate command strings from eval JS: template literals and
 * quoted first arguments of execution helpers (sh/exec/spawn/$ …). */
export function extractEvalCommands(code: string): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  const add = (s: string) => {
    const clean = s.replace(/\$\{[^}]*\}/g, " ").trim();
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      out.push(clean);
    }
  };
  for (const m of String(code ?? "").matchAll(/`([^`]*)`/g)) add(m[1]);
  for (const m of String(code ?? "").matchAll(/\b(?:sh|exec|execSync|execFile|spawn|spawnSync|\$)\s*\(\s*(["'])((?:(?!\1)[^\\]|\\.)*)\1/g)) add(m[2]);
  // argv-array forms: spawn/execFile("rm", ["-rf", "/"]) — reconstruct the
  // argv as a command string so the classifier sees executable + arguments.
  for (const m of String(code ?? "").matchAll(/\b(?:execFile|execFileSync|spawn|spawnSync)\s*\(\s*(["'])((?:(?!\1)[^\\]|\\.)*)\1\s*,\s*\[([^\]]*)\]/g)) {
    const argv = [...m[3].matchAll(/(["'])((?:(?!\1)[^\\]|\\.)*)\1/g)].map(x => x[2]);
    add([m[2], ...argv].join(" "));
  }
  return out;
}

/** Classify eval JS by classifying each extracted candidate command. */
export function classifyEval(code: string): CommandVerdict {
  const reasons: string[] = [];
  for (const cmd of extractEvalCommands(code)) {
    for (const r of classifyCommand(cmd).reasons) {
      if (!reasons.includes(r)) reasons.push(r);
    }
  }
  return { reasons };
}

export type WaveValidation = {
  ok: boolean;
  errors: string[];
};

function pathsOverlap(a: string, b: string): boolean {
  const na = a.trim().replace(/^\.\//, "").replace(/\/+$/, "");
  const nb = b.trim().replace(/^\.\//, "").replace(/\/+$/, "");
  if (!na || !nb) return false;
  return na === nb || na.startsWith(`${nb}/`) || nb.startsWith(`${na}/`);
}

/** Validate that a wave respects disjoint file ownership, concurrency cap, and single heavy job. */
export function validateWave(tasks: readonly WaveTask[], maxConcurrency = DEFAULT_MAX_CONCURRENCY): WaveValidation {
  const errors: string[] = [];
  const cap = Math.max(1, Math.min(HOST_MAX_CONCURRENCY, maxConcurrency));
  if (tasks.length > cap) {
    errors.push(`wave has ${tasks.length} parallel tasks, exceeding maxConcurrency=${cap}`);
  }
  const heavyTasks = tasks.filter(t => t.heavy);
  if (heavyTasks.length > 1) {
    errors.push(`wave has ${heavyTasks.length} heavy jobs (${heavyTasks.map(t => t.id).join(", ")}); max 1 heavy job per wave`);
  }
  const writers = tasks.filter(t => WRITER_ROLES[t.role] && Array.isArray(t.files) && t.files.length > 0);
  for (let i = 0; i < writers.length; i++) {
    for (let j = i + 1; j < writers.length; j++) {
      for (const fa of writers[i].files ?? []) {
        for (const fb of writers[j].files ?? []) {
          if (pathsOverlap(fa, fb)) {
            errors.push(`overlapping write ownership in same wave: ${writers[i].id} (${fa}) vs ${writers[j].id} (${fb})`);
          }
        }
      }
    }
  }
  return { ok: errors.length === 0, errors };
}

/** Clamp concurrency to host-safe bounds (1..HOST_MAX_CONCURRENCY). */
export function clampConcurrency(n: number | undefined): number {
  if (typeof n !== "number" || !Number.isFinite(n)) return DEFAULT_MAX_CONCURRENCY;
  return Math.max(1, Math.min(HOST_MAX_CONCURRENCY, Math.floor(n)));
}
