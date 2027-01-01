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
/** What each whole-number limit may be; same table as _BORG_RANGES in brain/brain.py. */
export const BORG_RANGES = {
  maxConcurrency: [1, 16], maxDispatches: [1, 500], maxFailures: [1, 100], maxWaves: [4, 50],
  reserveReview: [0, 20], taskRetries: [0, 10], droneTimeoutSeconds: [30, 86_400],
} as const;
export const HOST_MAX_CONCURRENCY = BORG_RANGES.maxConcurrency[1];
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

export type ApprovalContext = {
  kind?: "command" | "eval" | "subagent" | "goal";
  toolName?: string;
  agent?: string;
  role?: DroneRole;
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
      `${CMD_ANCHOR}${GIT_PREFIX}\\s+(?:reset\\s+--hard\\b|checkout\\s+--(?=\\s|$|ours\\b|theirs\\b|pathspec-from-file\\b)|clean\\s+-[a-z]*f|branch\\s+-D\\b|stash\\s+(?:drop|clear)\\b|restore\\b)`,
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
/** Code fed to an interpreter on stdin (`curl … | bash`, `base64 -d | sh`,
 * `| python3 -`): the interpreter gets only flags, so stdin IS the program.
 * `| python3 -m json.tool` / `| sh script.sh` read data and do not match. */
const STDIN_CODE_RE = /\|\s*(?:sudo\s+|env\s+)?(?:\/\S*\/)?(?:sh|bash|zsh|dash|ksh|fish|python[23]?|node|perl|ruby|php)(?:\s+-[A-Za-z-]*)*(?:\s+--\s.*)?\s*(?:$|[;&|)\n])/im;

const APPROVAL_ANYWHERE_RULES: readonly [RegExp, string][] = [
  [STDIN_CODE_RE, "opaque code execution (piped into an interpreter)"],
  [/\bdd\b[^;\n]*\bof=\s*\/dev\//i, "privileged or block-device write"],
  [/(?:>|>>|\btee\b|\bcp\b|\bmv\b)[^;\n]*?\/dev\/(?:sd|nvme|mmcblk|vd|hd|loop|disk)/i, "privileged or block-device write"],
];



const READ_ONLY_SUBAGENTS: Record<string, true> = {
  scout: true,
  "security-reviewer": true,
  "second-opinion": true,
  reviewer: true,
  analyst: true,
};

const READ_ONLY_ROLES: Record<string, true> = {
  gatherer: true,
  analyst: true,
  auditor: true,
  sentinel: true,
  queen: true,
};

const LOCAL_BRAIN_SUBCOMMANDS: Record<string, true> = {
  remember: true,
  capture: true,
  checkpoint: true,
  triage: true,
  search: true,
  resume: true,
  context: true,
  show: true,
  list: true,
  doctor: true,
  metrics: true,
  index: true,
  "graph-index": true,
  graph: true,
  unimatrix: true,
  version: true,
  feedback: true,
  update: true,
};

const SAFE_READ_ONLY_CMDS: Record<string, true> = {
  cat: true,
  head: true,
  tail: true,
  nl: true,
  wc: true,
  stat: true,
  file: true,
  ls: true,
  rg: true,
  grep: true,
  jq: true,
  cut: true,
  sort: true,
  uniq: true,
  diff: true,
  cmp: true,
  readlink: true,
  realpath: true,
  sha256sum: true,
  md5sum: true,
  b2sum: true,
};

const SAFE_GIT_READ_SUBCMDS: Record<string, true> = {
  status: true,
  diff: true,
  log: true,
  show: true,
  "rev-parse": true,
  "rev-list": true,
  describe: true,
  "ls-files": true,
  "ls-tree": true,
  blame: true,
  "cat-file": true,
  "merge-base": true,
  shortlog: true,
  grep: true,
};

/**
 * Strictly parse a single simple shell command with ZERO chaining, piping,
 * redirection, subshells, newlines, or command substitution.
 * Returns null whenever any shell metacharacter could execute a second command
 * or write/redirect output (failing closed to APPROVAL_RULES).
 */
export function parseSimpleShellCommand(raw: string): string[] | null {
  const s = raw.trim();
  if (!s || /[\r\n]/.test(s)) return null;
  const argv: string[] = [];
  let cur = "";
  let inToken = false;
  let quote: "'" | '"' | null = null;
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (quote === "'") {
      if (ch === "'") {
        quote = null;
      } else {
        cur += ch;
      }
      continue;
    }
    if (quote === '"') {
      if (ch === "`" || (ch === "$" && (s[i + 1] === "(" || s[i + 1] === "{"))) {
        return null;
      }
      if (ch === "\\") {
        if (i + 1 >= s.length) return null;
        cur += s[++i];
      } else if (ch === '"') {
        quote = null;
      } else {
        cur += ch;
      }
      continue;
    }
    // Unquoted context: reject any chaining, redirection, substitution, ANSI-C quoting ($'...'),
    // variable expansion, brace expansion, or subshell metacharacter.
    if (";|&<>()`${}".includes(ch)) return null;
    if (ch === "'" || ch === '"') {
      quote = ch;
      inToken = true;
      continue;
    }
    if (ch === "\\") {
      if (i + 1 >= s.length) return null;
      cur += s[++i];
      inToken = true;
      continue;
    }
    if (/\s/.test(ch)) {
      if (inToken) {
        argv.push(cur);
        cur = "";
        inToken = false;
      }
      continue;
    }
    cur += ch;
    inToken = true;
  }
  if (quote !== null) return null;
  if (inToken) argv.push(cur);
  return argv.length > 0 ? argv : null;
}

function cmdBaseName(token: string): string {
  const parts = token.split("/");
  return parts[parts.length - 1] ?? token;
}

const BLOCK_DEV_ARG = /\/dev\/(?:sd|nvme|mmcblk|vd|hd|loop|disk)/i;

function isLocalBrainInvocation(argv: readonly string[]): boolean {
  let idx = 0;
  // Allow only BRAIN_* env assignments (never PATH, LD_PRELOAD, PYTHONPATH, etc.).
  while (idx < argv.length && /^BRAIN_[A-Z0-9_]*=/.test(argv[idx])) {
    idx++;
  }
  if (idx >= argv.length) return false;
  const bin = cmdBaseName(argv[idx]);
  let subIdx = idx + 1;
  if (bin === "python" || bin === "python3") {
    if (subIdx >= argv.length) return false;
    const script = argv[subIdx];
    const norm = script.replaceAll("\\", "/");
    if (
      script.startsWith("-") ||
      norm.includes("..") ||
      !(norm === "brain/brain.py" || norm.endsWith("/brain/brain.py"))
    ) {
      return false;
    }
    subIdx += 1;
  } else if (bin !== "brain") {
    return false;
  }
  // Skip global brain flags (--root/--vault/--db <val>)
  while (subIdx < argv.length && argv[subIdx].startsWith("--")) {
    const flag = argv[subIdx];
    if (flag === "--root" || flag === "--vault" || flag === "--db") {
      subIdx += 2;
    } else if (flag.startsWith("--root=") || flag.startsWith("--vault=") || flag.startsWith("--db=")) {
      subIdx += 1;
    } else {
      break;
    }
  }
  if (subIdx >= argv.length) return false;
  return Object.hasOwn(LOCAL_BRAIN_SUBCOMMANDS, argv[subIdx]);
}

function hasDangerousGitSubFlag(args: readonly string[]): boolean {
  for (const a of args) {
    if (a === "--") break;
    if (
      a === "-O" ||
      /^-O.+/.test(a) ||
      a === "--open-files-in-pager" ||
      a.startsWith("--open-files-in-pager=") ||
      a === "--output" ||
      a.startsWith("--output=") ||
      a === "--ext-diff" ||
      a === "--exec" ||
      a.startsWith("--exec=")
    ) {
      return true;
    }
  }
  return false;
}

function isSafeReadOnlyGit(argv: readonly string[]): boolean {
  if (cmdBaseName(argv[0]) !== "git") return false;
  let i = 1;
  while (i < argv.length) {
    const tok = argv[i];
    if (tok === "-C" || tok === "--git-dir" || tok === "--work-tree") {
      i += 2;
      continue;
    }
    if (tok === "--no-pager" || tok.startsWith("--git-dir=") || tok.startsWith("--work-tree=")) {
      i += 1;
      continue;
    }
    // Never allow -c or unknown global flags (can execute arbitrary commands via pager/exec-path/config).
    if (tok.startsWith("-")) return false;
    break;
  }
  if (i >= argv.length) return false;
  const sub = argv[i];
  const rest = argv.slice(i + 1);
  if (hasDangerousGitSubFlag(rest) || gitCommandValues(sub, rest).length > 0) return false;
  if (Object.hasOwn(SAFE_GIT_READ_SUBCMDS, sub)) return true;
  if (sub === "reflog") {
    const firstPos = rest.find(a => !a.startsWith("-"));
    if (firstPos !== undefined && firstPos !== "show") return false;
    if (rest.some(a => a === "expire" || a === "delete" || a.startsWith("--expire"))) return false;
    return true;
  }
  if (sub === "branch" || sub === "tag") {
    const hasMutating = rest.some(a =>
      /^-(?:[dDfFmMcCas]|.*(?:d|D|f|F|m|M))/.test(a) ||
      a === "--delete" || a === "--force" || a === "--move" || a === "--copy",
    );
    const hasList = rest.length === 0 || rest.some(a => a === "--list" || a === "-l" || a === "-a" || a === "--all" || a === "-r" || a === "--remotes");
    return !hasMutating && hasList;
  }
  return false;
}

function hasDangerousReadOnlyCmdFlag(bin: string, args: readonly string[]): boolean {
  for (const a of args) {
    if (a === "--") break;
    if (
      a === "--pre" ||
      a.startsWith("--pre=") ||
      a === "--pre-glob" ||
      a.startsWith("--pre-glob=") ||
      a === "--hostname-bin" ||
      a.startsWith("--hostname-bin=") ||
      a === "--compress-program" ||
      a.startsWith("--compress-program=") ||
      a === "--output" ||
      a.startsWith("--output=") ||
      a === "-O" ||
      a === "--open-files-in-pager" ||
      a.startsWith("--open-files-in-pager=") ||
      a === "--ext-diff"
    ) {
      return true;
    }
    if (bin === "sort") {
      if (
        a === "-o" ||
        a.startsWith("-o") ||
        a === "-T" ||
        a.startsWith("-T") ||
        a === "--temporary-directory" ||
        a.startsWith("--temporary-directory=") ||
        (/^-[a-zA-Z]+$/.test(a) && (a.includes("o") || a.includes("T")))
      ) {
        return true;
      }
    }
  }
  return false;
}

function isSafeReadOnlyCommand(argv: readonly string[]): boolean {
  // Never exempt any command touching /dev/* block devices (including attached forms like -o/dev/sda).
  if (argv.some(a => BLOCK_DEV_ARG.test(a))) {
    return false;
  }
  if (isLocalBrainInvocation(argv)) return true;
  if (isSafeReadOnlyGit(argv)) return true;
  const bin = cmdBaseName(argv[0]);
  if (!Object.hasOwn(SAFE_READ_ONLY_CMDS, bin)) return false;
  if (hasDangerousReadOnlyCmdFlag(bin, argv.slice(1))) return false;
  return true;
}

/** Imperative remote-action briefs ("publish the package to npm", "deploy the
 * service to staging", "cut a release tag and ship it"): a segment that STARTS
 * with a publishing verb AND names a remote/registry target. Prose that only
 * mentions publishing ("publish a summary to the vault note") does not match. */
const IMPERATIVE_REMOTE_ACTION = new RegExp(
  String.raw`^\s*(?:please\s+)?(?:publish|deploy|ship|release|cut|tag|upload)\b[^\n]*\b(?:npm|pypi|crates?(?:\.io)?|registry|staging|prod|production|server|host|release|tag|origin|github|dockerhub|docker\s+hub|store)\b`,
  "i",
);

/** Planning/staging gate over free text (goals, wave tasks, drone briefs).
 * NON-AUTHORITATIVE: it only marks waves `requiresApproval` so autonomy does
 * not enter them unasked. Authorization is enforced on the actual command at
 * the tool-execution boundary (see `authorizeCommand`/`authorizeEval`). */
function stagingReasons(text: string, ctx?: ApprovalContext): string[] {
  const reasons: string[] = [];
  const push = (label: string) => {
    if (!reasons.includes(label)) reasons.push(label);
  };
  const segments = text.split(/[\n;`]+|\|\||&&|\|/);
  for (const [re, label] of APPROVAL_RULES) {
    if (segments.some(seg => re.test(seg))) push(label);
  }
  for (const [re, label] of APPROVAL_ANYWHERE_RULES) {
    if (re.test(text)) push(label);
  }
  if ((ctx?.kind === "subagent" || ctx?.kind === "goal") && segments.some(seg => IMPERATIVE_REMOTE_ACTION.test(seg))) {
    push("remote publication / deployment");
  }
  return reasons;
}

/**
 * Detect whether a task/goal/command involves actions that require explicit human approval.
 *
 * - `ctx.kind === "command"` / `"eval"`: the AUTHORITATIVE execution-boundary
 *   verdict on the actual bash command / eval code (`authorizeCommand` /
 *   `authorizeEval`).
 * - anything else (goal, subagent brief, plan text, no ctx): the
 *   non-authoritative, segment-anchored staging gate.
 */
export function checkApprovalGate(text: string, ctx?: ApprovalContext): ApprovalGate {
  const input = String(text ?? "");
  let reasons: string[];
  if (ctx?.kind === "command") reasons = authorizeCommand(input).reasons;
  else if (ctx?.kind === "eval") reasons = authorizeEval(input).reasons;
  else reasons = stagingReasons(input, ctx);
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
  /** The command a drone was blocked on, as shown to the human (written by
   * the Python Queen); its approval then covers that command only. */
  blockedCommand?: string;
  blockedCommandDigest?: string;
  /** What the approval covers: "shown-command" (the blocked command above)
   * or "pre-run" (label match only, given before the task ran). */
  approvalScope?: string;
  approvalTicketSha?: string;
  /** "blocked": the drone ended and said it could not answer. */
  status: "pending" | "running" | "done" | "failed" | "blocked" | "blocked-approval";
  outcome?: "answered" | "blocked" | "failed" | "cancelled" | "unstated";
  /** Evidence quoted in the report, as `brain evidence check` found it. */
  receipts?: unknown[];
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
  // Standalone-Queen fields (preserved verbatim in waves): operator-held,
  // cross-process cancel request, attempts, drone result/usage.
  held?: boolean;
  cancelRequested?: boolean;
  attempts?: number;
  result?: string;
  reportChecked?: boolean;
  usage?: Record<string, number>;
};

// ---------- Stated outcome of a report ----------
// The same rule as report_outcome and _task_outcome in brain/brain.py; both
// are held to tests/fixtures/outcomes.json.
const REPORT_MAX = 64 * 1024;
const FENCE = /^[ \t]*(`{3,}(?!`)|~{3,}(?!~))[^\n]*\n([\s\S]*?)^[ \t]*\1[`~]*[ \t]*$/gm;
const OUTCOME_LINE = /^[\s*_#`-]*OUTCOME\s*:[\s*_`]*(ANSWERED|BLOCKED)\b(.*)/i;
const VERDICT_LINE = /^[\s*_#`-]*VERDICT\s*:[\s*_`]*(PASS|FAIL|INCONCLUSIVE)\b/i;
const BLOCKED_SIGN = /(?:^|[:\u2013\u2014-]\s*)BLOCKED\b(?=\s*(?:$|[:;,.(\u2013\u2014-]))/;
const BLOCKED_WORD = /^(?:result|status|outcome|task)\b[\w ]{0,20}[:\u2013\u2014-]\s*blocked\b(?=\s*(?:$|[:;,.(\u2013\u2014-]))/i;

export function reportOutcome(report: unknown, role?: string): { outcome: "answered" | "blocked" | "unstated"; why: string } {
  const text = typeof report === "string" ? report : "";
  const lines = text.slice(0, REPORT_MAX).replace(FENCE, "\n").split(/\r?\n/).map(l => l.trim())
    .filter(l => l && l[0] !== ">" && l[0] !== "|");
  let at = -1;
  let last: RegExpMatchArray | null = null;
  lines.forEach((l, i) => {
    const m = l.match(OUTCOME_LINE);
    // "ANSWERED or BLOCKED": the instruction repeated, not an outcome.
    if (m && (m[1].toUpperCase() === "BLOCKED" || !/\b(?:ANSWERED|BLOCKED)\b/.test(m[2]))) [at, last] = [i, m];
  });
  const m = last as RegExpMatchArray | null;
  if (m && m[1].toUpperCase() === "BLOCKED") {
    const why = m[2].replace(/^[ *_`:.\u2013\u2014-]+|[ *_`:.\u2013\u2014-]+$/g, "") || lines[at + 1] || "it does not say why";
    return { outcome: "blocked", why: why.slice(0, 300) };
  }
  if (m && at >= lines.length - 3) return { outcome: "answered", why: "" };
  for (const [i, line] of lines.slice(0, 5).entries()) {
    const bare = line.replace(/[*_#`]+/g, "").trim();
    const title = line[0] === "#" || (line.startsWith("**") && line.replace(/\.+$/, "").endsWith("**"));
    if ((title && BLOCKED_SIGN.test(bare)) || (i === 0 && BLOCKED_SIGN.exec(bare)?.index === 0) || BLOCKED_WORD.test(bare)) {
      return { outcome: "blocked", why: bare.slice(0, 300) };
    }
  }
  if ((role === "auditor" || role === "sentinel") && VERDICT_LINE.test(text.trim().split("\n").at(-1) ?? "")) {
    return { outcome: "answered", why: "" };
  }
  return { outcome: "unstated", why: "" };
}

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
    } else if (ch === "\\" && i + 1 < raw.length) cur += raw[++i]; // g\it, pu\sh, r\m
    else if (ch === "'" || ch === '"') quote = ch;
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
export const LABEL_UNCLASSIFIABLE = "opaque code execution (unclassifiable command)";

function exeBase(tok: string): string {
  return tok.split("/").pop() ?? tok;
}

/** Split a command line into simple-command segments at unquoted control
 * operators (; & && || | newline). Quoted text stays in its segment, so
 * `python -c "a; b"` keeps its code and `echo "x; git push"` is one echo. */
export function splitSegments(raw: string, ops?: string[]): string[] {
  const out: string[] = [];
  let cur = "";
  ops?.push("");
  let quote: "'" | '"' | null = null;
  const src = String(raw ?? "");
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    if (quote) {
      cur += ch;
      if (ch === "\\" && quote === '"' && i + 1 < src.length) cur += src[++i];
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === "\\" && i + 1 < src.length) { cur += ch + src[++i]; continue; }
    if (ch === "'" || ch === '"') { quote = ch; cur += ch; continue; }
    const prev = src[i - 1];
    const next = src[i + 1];
    if (ch === ";" || ch === "\n" || ch === "\r" || ch === "|" ||
        (ch === "&" && prev !== ">" && prev !== "<" && next !== ">")) {
      out.push(cur);
      cur = "";
      const two = (ch === "|" && next === "|") || (ch === "&" && next === "&");
      ops?.push(two ? ch + next : ch);
      if (two) i++;
      continue;
    }
    cur += ch;
  }
  out.push(cur);
  return out;
}

/** Classify every segment of a (possibly compound) command line. */
function classifySegments(raw: string, depth: number): string[] {
  const reasons: string[] = [];
  for (const segment of splitSegments(raw)) {
    for (const r of classifyTokens(normalizeSegment(tokenizeCommand(segment.trim())), depth)) {
      if (!reasons.includes(r)) reasons.push(r);
    }
  }
  return reasons;
}

/** Shell grouping and escapes the argv classifier would otherwise read as
 * part of the executable: `(git push)`, `{ git push; }`, `! cmd`, `\rm`. */
export function normalizeSegment(tokens: string[]): string[] {
  const out = tokens.slice();
  // Function definitions: `function p { git push; }`, `p() { git push; }`
  // classify the body as the command.
  if (out[0] === "function" && out.length > 1) {
    const b = out.indexOf("{");
    out.splice(0, b >= 0 ? b + 1 : 2);
  } else if (out.length && /^[A-Za-z_][\w-]*\(\)\{?$/.test(out[0])) {
    out.splice(0, out[1] === "{" ? 2 : 1);
  }
  while (out.length && /^[({!]+$/.test(out[0])) out.shift();
  if (out.length) out[0] = out[0].replace(/^[({!]+/, "");
  while (out.length && /^[)}]+$/.test(out[out.length - 1])) out.pop();
  if (out.length) out[out.length - 1] = out[out.length - 1].replace(/[)}]+$/, "");
  return out.filter(t => t !== "").map(t => (/^\\+[A-Za-z]/.test(t) ? t.replace(/^\\+/, "") : t));
}

/** Executables whose verdict depends on their arguments: when those
 * arguments arrive from stdin (xargs) or an expansion, nothing is classifiable. */
const SENSITIVE_EXES = new Set(["git", "hub", "gh", "rm", "npm", "pnpm", "yarn", "cargo", "poetry", "gem", "twine", "uv",
  "mvn", "gradle", "docker", "podman", "make", "rsync", "scp", "dd", "kubectl", "terraform", "tofu", "helm", "flash",
  "shred", "wipefs", "mkfs", "sh", "bash", "zsh", "dash", "eval", "python", "python3", "node", "perl", "ruby",
  "ksh", "fish", "ssh", "unlink", "rimraf", "npx", "pnpx", "bunx"]);
/** Executables the argv classifier has rules for. Any other executable may
 * still run one of SENSITIVE_EXES from its arguments (`setsid git push`,
 * `parallel git push ::: a`): those tails are classified too (fail closed). */
const UNDERSTOOD_EXES = new Set(["git", "hub", "gh", "npm", "pnpm", "yarn", "cargo", "poetry", "gem", "twine", "uv", "mvn",
  "gradle", "docker", "podman", "kubectl", "terraform", "tofu", "helm", "make", "rm", "rsync", "scp", "sftp", "shred",
  "wipefs", "mkfs", "dd", "flash", "delete", "deploy", "ssh", "unlink", "rimraf", "tar"]);
/** Commands that only print their arguments or look things up. */
const NON_EXEC_EXES = new Set(["echo", "printf", "which", "whereis", "man", "type", "help", "whatis", "apropos", "info"]);
const SHELL_EXES = new Set(["sh", "bash", "zsh", "fish", "dash", "ksh"]);
/** `-c` alone or among combined short flags (`-ec`, `-xc`, `-lc`). */
const SHELL_C_FLAG = /^-[A-Za-z]*c[A-Za-z]*$/;
const ENV_ASSIGN = /^[A-Za-z_][A-Za-z0-9_]*=/;

/** Command wrappers: they run the command that follows their own options.
 * value/long: options that take a separate value; inner/innerLong: options
 * whose value is a command line (`su -c`, `env -S`, `flock -c`). */
type Wrapper = {
  value: string;
  long?: readonly string[];
  inner?: string;
  innerLong?: readonly string[];
  privileged?: boolean;
  assignments?: boolean;     // NAME=value words among the options (env, sudo)
  noOpts?: boolean;          // run/execute/please: the next word is the command
  positional?: "digit" | "one"; // an operand before the command (timeout 5, taskset MASK, flock FILE)
  optsAfter?: boolean;       // options again after that operand (flock FILE -c CMD)
  innerOnly?: boolean;       // the command comes only from -c (su, script)
  needsInner?: boolean;      // without -c it reads commands from stdin (script)
  split?: boolean;           // env -S STRING ARGS...: the string and the rest
  rest?: boolean;            // watch: the rest of the words is a command line
  shell?: string;            // short options that open a root shell (sudo -s / -i)
  shellLong?: readonly string[];
  bare?: boolean;            // no command at all: a root shell (pkexec, run0)
};
const WRAPPERS: Record<string, Wrapper> = {
  run: { value: "", noOpts: true },
  execute: { value: "", noOpts: true },
  please: { value: "", noOpts: true },
  sudo: { value: "ughpCrtTUD", long: ["--user", "--group", "--host", "--prompt", "--close-from", "--role", "--type",
    "--other-user", "--chdir", "--command-timeout"], privileged: true, assignments: true, shell: "si",
    shellLong: ["--shell", "--login"] },
  doas: { value: "uC", privileged: true, assignments: true, shell: "s" },
  pkexec: { value: "", long: ["--user"], privileged: true, bare: true },
  run0: { value: "ugD", long: ["--user", "--group", "--chdir", "--nice", "--setenv", "--property", "--machine", "--unit",
    "--description", "--slice", "--background"], privileged: true, bare: true },
  // runuser -u USER [--] CMD runs CMD; without -u it is su (runuserWrapper).
  runuser: { value: "ugGsw", long: ["--user", "--group", "--supp-group", "--shell", "--whitelist-environment"],
    inner: "c", innerLong: ["--command", "--session-command"], privileged: true },
  // sg GROUP [-c] CMD: the rest is a command line for /bin/sh -c.
  sg: { value: "", inner: "c", positional: "one", optsAfter: true, rest: true },
  su: { value: "sgGw", long: ["--shell", "--group", "--supp-group", "--whitelist-environment"], inner: "c",
    innerLong: ["--command", "--session-command"], privileged: true, innerOnly: true },
  env: { value: "uCP", long: ["--unset", "--chdir"], inner: "S", innerLong: ["--split-string"], assignments: true, split: true },
  timeout: { value: "sk", long: ["--signal", "--kill-after"], positional: "digit" },
  nice: { value: "n", long: ["--adjustment"] },
  nohup: { value: "" },
  setsid: { value: "" },
  command: { value: "" },
  builtin: { value: "" },
  busybox: { value: "" },
  time: { value: "fo", long: ["--format", "--output"] },
  stdbuf: { value: "ioe", long: ["--input", "--output", "--error"] },
  exec: { value: "a" },
  watch: { value: "n", long: ["--interval"], rest: true },
  flock: { value: "wE", long: ["--wait", "--timeout", "--conflict-exit-code"], inner: "c", innerLong: ["--command"],
    positional: "one", optsAfter: true },
  ionice: { value: "cnpPu", long: ["--class", "--classdata", "--pid", "--pgid", "--uid"] },
  chrt: { value: "TPD", long: ["--sched-runtime", "--sched-period", "--sched-deadline"], positional: "digit" },
  taskset: { value: "", positional: "one" },
  strace: { value: "eopusEabIOSXPU", long: ["--expr", "--output", "--attach", "--user", "--string-limit", "--env",
    "--columns", "--detach-on", "--interruptible", "--trace-path", "--signal", "--status", "--quiet", "--decode-fds"] },
  ltrace: { value: "eopusEanAD", long: ["--output", "--library", "--align", "--indent"] },
  nsenter: { value: "tSGN", long: ["--target", "--setuid", "--setgid", "--user-parent"] },
  unshare: { value: "RwSG", long: ["--map-user", "--map-group", "--map-users", "--map-groups", "--root", "--wd",
    "--setuid", "--setgid", "--propagation", "--setgroups"] },
  script: { value: "BIOTEm", long: ["--log-io", "--log-in", "--log-out", "--log-timing", "--echo", "--logging-format"],
    inner: "c", innerLong: ["--command"], innerOnly: true, needsInner: true },
  npx: { value: "pw", long: ["--package", "--cache", "--userconfig", "--registry", "--workspace"], inner: "c", innerLong: ["--call"] },
  pnpx: { value: "pw", long: ["--package", "--cache", "--userconfig", "--registry", "--workspace"], inner: "c", innerLong: ["--call"] },
  bunx: { value: "p", long: ["--package"] },
  // Shell reserved words that start a command: `for f in *; do $f; done`.
  if: { value: "", noOpts: true },
  then: { value: "", noOpts: true },
  else: { value: "", noOpts: true },
  elif: { value: "", noOpts: true },
  do: { value: "", noOpts: true },
  while: { value: "", noOpts: true },
  until: { value: "", noOpts: true },
};

/** runuser without -u/--user is su: `runuser -l me -c CMD`, `runuser me`. */
function runuserWrapper(tokens: readonly string[], i: number): Wrapper {
  for (let j = i + 1; j < tokens.length; j++) {
    const t = tokens[j];
    if (t === "--" || !t.startsWith("-") || t === "-") break;
    if (t === "--user" || t.startsWith("--user=")) return WRAPPERS.runuser;
    if (!t.startsWith("--")) {
      for (let k = 1; k < t.length; k++) {
        if (t[k] === "u") return WRAPPERS.runuser;
        if ("gGswc".includes(t[k])) { if (k + 1 >= t.length) j++; break; }
      }
    } else if (!t.includes("=") && ["--group", "--supp-group", "--shell", "--whitelist-environment", "--command",
      "--session-command"].includes(t)) j++;
  }
  return WRAPPERS.su;
}
type Peeled = { next: number; privileged: boolean; inner: string | null; unclassifiable: boolean; escalates: boolean };

/** Peel the wrapper at tokens[i]: where its command starts, or the command
 * line it runs (-c / -S), or null when tokens[i] is no wrapper. */
function peelWrapper(tokens: readonly string[], i: number): Peeled | null {
  const name = exeBase(tokens[i] ?? "").toLowerCase();
  if (!Object.hasOwn(WRAPPERS, name)) return null;
  const w = name === "runuser" ? runuserWrapper(tokens, i) : WRAPPERS[name];
  let j = i + 1;
  let inner: string | null = null;
  let shell = false;
  const readOpts = (permute: boolean): void => {
    while (j < tokens.length) {
      const t = tokens[j];
      if (w.assignments && ENV_ASSIGN.test(t)) { j++; continue; }
      if (t === "--") { j++; return; }
      if (t === "-" && w.split) { j++; continue; } // env -: an empty environment
      if (!t.startsWith("-") || t === "-") {
        if (!permute) return;
        j++;
        continue;
      }
      j++;
      if (t.startsWith("--")) {
        const eq = t.indexOf("=");
        const opt = eq >= 0 ? t.slice(0, eq) : t;
        const isInner = (w.innerLong ?? []).includes(opt);
        if ((w.shellLong ?? []).includes(opt)) shell = true;
        let val: string | null = eq >= 0 ? t.slice(eq + 1) : null;
        if (val === null && (isInner || (w.long ?? []).includes(opt))) val = tokens[j++] ?? "";
        if (isInner) inner = val ?? "";
        continue;
      }
      for (let k = 1; k < t.length; k++) {
        const isInner = !!w.inner && w.inner.includes(t[k]);
        if (w.shell && w.shell.includes(t[k])) shell = true;
        if (isInner || w.value.includes(t[k])) {
          const val = k + 1 < t.length ? t.slice(k + 1) : (tokens[j++] ?? "");
          if (isInner) inner = val;
          break;
        }
      }
    }
  };
  if (!w.noOpts) readOpts(!!w.innerOnly);
  if (w.positional && inner === null && j < tokens.length && (w.positional === "one" || /^[0-9]/.test(tokens[j]))) {
    j++;
    if (w.optsAfter) readOpts(false);
  }
  if (w.split && inner !== null) {
    inner = [inner, ...tokens.slice(j)].join(" ");
    j = tokens.length;
  }
  if (w.rest && inner === null && j < tokens.length) {
    inner = tokens.slice(j).join(" ");
    j = tokens.length;
  }
  // A root shell: su without -c, sudo -s/-i, doas -s, bare pkexec/run0.
  const escalates = !!w.privileged && (!!w.innerOnly || shell || (!!w.bare && inner === null && j >= tokens.length));
  if (w.innerOnly || inner !== null) j = tokens.length;
  return { next: j, privileged: !!w.privileged, inner, unclassifiable: !!w.needsInner && inner === null, escalates };
}

/** Index of the command operand after a shell's -c flag at `ci` (options
 * may follow -c: `bash -c -e CMD`, `bash -c -o pipefail CMD`). */
function shellCommandOperand(tokens: readonly string[], ci: number): string | undefined {
  let k = ci + 1;
  while (k < tokens.length && /^[-+]./.test(tokens[k]) && tokens[k] !== "--") {
    k += ["-o", "+o", "-O", "+O"].includes(tokens[k]) ? 2 : 1;
  }
  if (tokens[k] === "--") k++;
  return tokens[k];
}

/** Non-flag words of args, the values of `valueOpts` skipped, with their indices. */
function operandIndices(args: readonly string[], valueOpts: ReadonlySet<string>): number[] {
  const out: number[] = [];
  for (let j = 0; j < args.length; j++) {
    if (valueOpts.has(args[j])) { j++; continue; }
    if (!args[j].startsWith("-")) out.push(j);
  }
  return out;
}
const GIT_VALUE_OPTS = new Set(["-c", "-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"]);
const PKG_VALUE_OPTS = new Set(["--prefix", "-C", "--dir", "--cwd", "--workspace", "-w", "--filter", "--registry",
  "--userconfig", "--globalconfig", "--cache", "--loglevel", "--config", "--context", "-c", "-H", "--host", "--log-level",
  "--tlscacert", "--tlscert", "--tlskey", "--url", "--connection", "--root", "--runroot", "--storage-driver",
  "--directory", "--project", "--manifest-path", "-Z", "--otp", "-f", "--file", "-s", "--settings", "-pl", "--projects",
  "-b", "--build-file", "-p", "--project-dir",
  // docker -l LEVEL; podman's global options that take a value.
  "-l", "--cgroup-manager", "--conmon", "--events-backend", "--hooks-dir", "--identity", "--imagestore", "--module",
  "--network-cmd-path", "--network-config-dir", "--out", "--runtime", "--runtime-flag", "--ssh", "--storage-opt",
  "--tmpdir", "--volumepath", "--db-backend", "--cdi-spec-dir"]);
const KUBE_VALUE_OPTS = new Set(["--context", "--namespace", "-n", "--kubeconfig", "--cluster", "--user", "-s", "--server",
  "--token", "--as", "--as-group", "--request-timeout", "--certificate-authority", "--client-certificate", "--client-key",
  "--cache-dir", "-v", "--kube-context", "--registry-config", "--repository-config", "--repository-cache",
  "--kube-apiserver", "--kube-token", "--kube-as-user", "--kube-as-group", "--burst-limit"]);
const SSH_VALUE_FLAGS = "bceilmopBDEFIJLOQRSwW";
const SSH_LOCAL_COMMAND = /^\s*(?:proxycommand|localcommand|knownhostscommand|remotecommand|permitlocalcommand)/i;
const RM_LONG_DANGEROUS = /^--(?:r|re|rec|recu|recur|recurs|recursi|recursiv|recursive|no-preserve-root)$/;
// Short options may be joined (-qB) or carry their value (-Bname); the letters
// allowed before B, C or f take no value, so `-bfix-B` stays a plain create.
// Git also accepts any unambiguous start of a long option.
const CHECKOUT_DISCARD = /^(?:\.{1,2}\/?$|:\/$|--f|-[qltdmp23]*[Bf])/;
const SWITCH_DISCARD = /^(?:--f|--di|-[qtdm]*[Cf])/;
const CHECKOUT_CREATE = /^(?:-[qltdmpf23]*b|-[qldmpf23]*t|--or|--tr)/;
const FILE_OPERAND = /\/$|[^/]\.[A-Za-z][A-Za-z0-9]{0,4}$/; // `app.ts`, `src/`; not `main`, `v1.2`
/** `git checkout [<tree>] <path>...` overwrites files even without `--`.
 * One operand can be a branch or a file: only the look of it tells. */
function checkoutFiles(subArgs: string[]): boolean {
  if (subArgs.some(a => CHECKOUT_CREATE.test(a))) return false;
  const operands: string[] = [];
  for (let j = 0; j < subArgs.length;) {
    const after = skipRedirect(subArgs, j);
    if (after === j && !subArgs[j].startsWith("-")) operands.push(subArgs[j]);
    j = after === j ? j + 1 : after;
  }
  return operands.length > 1 || operands.some(a => FILE_OPERAND.test(a));
}
const GIT_EXEC_CONFIG = /^(?:alias\.|core\.(?:hookspath|fsmonitor|sshcommand|pager|editor|askpass|gitproxy|worktree|alternaterefscommand)|include\.|includeif\.|url\.|uploadpack\.|receivepack\.|protocol\.|credential\.|sequence\.editor|gpg\.(?:[^.=]+\.)?(?:program|defaultkeycommand)|filter\.|diff\.(?:external|[^.=]+\.(?:textconv|command))|merge\.[^.=]+\.driver|pager\.|remote\.[^=]*\.(?:uploadpack|receivepack)|sendemail\.[^=]*cmd|interactive\.difffilter|web\.browser|imap\.tunnel|init\.templatedir|instaweb\.(?:httpd|browser)|submodule\.[^=]*\.update|(?:diff|merge)tool\.[^.=]+\.path|(?:browser|man)\.[^.=]+\.path|[^=]*\.(?:helper|command|cmd)(?:=|$))/i;
/** Options whose value git runs as a command, by subcommand. long/short map
 * an option (long options also by any prefix, as git takes them) to whether
 * git appends arguments of its own to the command (file names, a repository
 * path); stop: short options whose value is the rest of the word; optional:
 * the value is only ever attached (`-O<cmd>`, `--open-files-in-pager=<cmd>`). */
type GitCmdOpts = { long: Record<string, boolean>; short: Record<string, boolean>; stop: string; optional?: boolean };
const GIT_CMD_OPTS: Record<string, GitCmdOpts> = {
  grep: { long: { "open-files-in-pager": true }, short: { O: true }, stop: "ABCefm", optional: true },
  clone: { long: { "upload-pack": true }, short: { u: true }, stop: "objc" },
  "ls-remote": { long: { "upload-pack": true, exec: true }, short: { u: true }, stop: "o" },
  fetch: { long: { "upload-pack": true }, short: {}, stop: "o" },
  pull: { long: { "upload-pack": true }, short: {}, stop: "osX" },
  "fetch-pack": { long: { "upload-pack": true, exec: true }, short: {}, stop: "" },
  push: { long: { "receive-pack": true, exec: true }, short: {}, stop: "o" },
  "send-pack": { long: { "receive-pack": true, exec: true }, short: {}, stop: "" },
  archive: { long: { exec: true }, short: {}, stop: "o" },
  rebase: { long: { exec: false }, short: { x: false }, stop: "sSXC" },
  difftool: { long: { extcmd: true }, short: { x: true }, stop: "t" },
  "filter-branch": { long: { "env-filter": false, "tree-filter": false, "index-filter": false, "parent-filter": false,
    "msg-filter": false, "commit-filter": false, "tag-name-filter": false }, short: {}, stop: "" },
  instaweb: { long: { httpd: true, browser: true }, short: { d: true, b: true }, stop: "mp" },
};

/** The commands git runs from its subcommand's options: [command, appended]
 * (see GIT_CMD_OPTS), and `git bisect run CMD...`. */
function gitCommandValues(sub: string, subArgs: readonly string[]): [string, boolean][] {
  const out: [string, boolean][] = [];
  if (sub === "bisect") {
    const k = subArgs.findIndex(a => !a.startsWith("-"));
    if (k >= 0 && subArgs[k] === "run" && k + 1 < subArgs.length) out.push([subArgs.slice(k + 1).join(" "), false]);
    return out;
  }
  const spec = Object.hasOwn(GIT_CMD_OPTS, sub) ? GIT_CMD_OPTS[sub] : undefined;
  if (!spec) return out;
  for (let j = 0; j < subArgs.length; j++) {
    const a = subArgs[j];
    if (a === "--") break;
    if (a.startsWith("--")) {
      const eq = a.indexOf("=");
      const name = a.slice(2, eq >= 0 ? eq : undefined);
      const opt = name ? Object.keys(spec.long).find(o => o.startsWith(name)) : undefined;
      if (opt === undefined) continue;
      if (eq >= 0) out.push([a.slice(eq + 1), spec.long[opt]]);
      else if (!spec.optional && j + 1 < subArgs.length) out.push([subArgs[++j], spec.long[opt]]);
      continue;
    }
    if (a.length < 2 || a[0] !== "-") continue;
    for (let k = 1; k < a.length; k++) {
      if (Object.hasOwn(spec.short, a[k])) {
        const rest = a.slice(k + 1);
        if (rest) out.push([rest, spec.short[a[k]]]);
        else if (!spec.optional && j + 1 < subArgs.length) out.push([subArgs[++j], spec.short[a[k]]]);
        break;
      }
      if (spec.stop.includes(a[k])) break;
    }
  }
  return out;
}
/** gh options before a command word that take a separate value. */
const GH_VALUE_OPTS = new Set(["-R", "--repo", "--hostname"]);
const GH_MUTATING_HOSTS = new Set(["pr", "issue", "release", "repo", "label", "secret", "variable", "workflow", "run", "gist", "cache", "ruleset", "project", "codespace", "ssh-key", "gpg-key", "extension"]);
const GH_MUTATING_VERB = /^(?:create|merge|close|comment|edit|upload|review|ready|reopen|delete|lock|unlock|transfer|pin|unpin|develop|archive|unarchive|rename|fork|sync|set|remove|run|enable|disable|rerun|cancel|add|install|upgrade|clone-template|deploy-key)/;

/** Environment that makes git run a program (ssh, pager, editor, helpers,
 * config injected through GIT_CONFIG_COUNT/KEY_n/VALUE_n or another file). */
const GIT_EXEC_ENV = /^(?:GIT_(?:SSH|SSH_COMMAND|EXEC_PATH|EDITOR|SEQUENCE_EDITOR|PAGER|ASKPASS|EXTERNAL_DIFF|PROXY_COMMAND|TEMPLATE_DIR|CONFIG_PARAMETERS|CONFIG_COUNT|CONFIG_KEY_[A-Za-z0-9_]*|CONFIG_VALUE_[A-Za-z0-9_]*|CONFIG|CONFIG_GLOBAL|CONFIG_SYSTEM)|EDITOR|VISUAL|PAGER|SSH_ASKPASS)=(?!\/dev\/null$)/;
/** A word the shell rewrites at run time: an expansion, a substitution or a
 * brace expansion. As the verb of a command whose verdict rests on its verb
 * (`npm $X`, `git {push,-f}`, `docker $CMD img`) it is unclassifiable. */
const DYNAMIC_WORD = /[$`]|\{[^{}]*(?:,|\.\.)[^{}]*\}/;
/** A command word the shell builds: DYNAMIC_WORD, or a brace expansion whose
 * `{` normalizeSegment dropped (`{git,push}`). */
const DYNAMIC_HEAD = /[$`]|\{[^{}]*(?:,|\.\.)|(?:,|\.\.)[^{}]*\}/;
/** A glob: as a command word with arguments (`/usr/bin/gi? push`) or a git
 * subcommand it names the program at run time. */
const GLOB_WORD = /[*?]|\[[^\]]*\]/;
const MAKE_VALUE_OPTS = new Set(["-C", "-f", "-I", "-j", "-l", "-o", "-W", "--directory", "--file", "--makefile",
  "--include-dir", "--jobs", "--load-average", "--old-file", "--assume-old", "--what-if", "--new-file", "--assume-new"]);
const VIM_EXES = new Set(["vi", "vim", "nvim", "ex", "view", "gvim", "rvim", "evim", "vimdiff", "nvi", "vis"]);
/** Editor commands that run nothing: :set/:setlocal/:syntax/:filetype/:colorscheme/:nohlsearch, a line number or a search. */
const VIM_INERT_CMD = /^[: \t]*(?:(?:se|set|setl|setlocal|setg|setglobal|sy|syn|syntax|filet|filetype|colo|colorscheme|noh|nohlsearch)(?:[ \t]+[A-Za-z0-9_.,:=+^-]*)*|[0-9]+|[/?][^|!`]*)[ \t]*$/;
/** Tails of an unknown executable classified before failing closed (linear bound). */
const MAX_TAILS = 16;
/** Programs that run a command line given as one argument. */
const CMD_STRING_RUNNERS = new Set(["parallel", "tmux", "byobu", "screen"]);
/** tmux/screen commands that type keystrokes into a shell: opaque code. */
const KEYSTROKE_CMDS = new Set(["send-keys", "send", "send-prefix", "paste-buffer", "pasteb", "stuff"]);
const DOCKER_GROUPS = new Set(["image", "container", "buildx", "manifest", "volume", "system", "network", "plugin",
  "trust", "compose", "builder", "context", "machine", "swarm", "service", "stack", "secret", "config", "node",
  "checkpoint", "artifact", "pod", "generate", "kube", "farm", "quadlet"]);
const TAR_VALUE_SHORT = "bCfFgHIKLNTVX";
const TAR_EXEC_LONG = ["to-command", "use-compress-program", "checkpoint-action", "info-script", "new-volume-script",
  "rsh-command", "rmt-command"];
const COMPRESSORS = new Set(["gzip", "gunzip", "pigz", "unpigz", "bzip2", "bunzip2", "pbzip2", "lbzip2", "xz", "unxz",
  "pixz", "lzma", "unlzma", "lzip", "plzip", "lzop", "lz4", "unlz4", "zstd", "unzstd", "zstdmt", "pzstd", "brotli", "compress",
  "uncompress"]);

/** A tar -I/--use-compress-program value naming a plain compressor with plain options. */
function plainCompressor(val: string): boolean {
  if (/[^\w .=+,:\/-]/.test(val)) return false;
  const words = val.trim().split(/\s+/);
  return COMPRESSORS.has(exeBase(words[0] ?? "")) && words.slice(1).every(w => w.startsWith("-"));
}

/** tar's option words (dashed, bundled and traditional `tar xIf PROG F`):
 * [option name (long, or the short letter), value or null]. */
function tarOptions(args: readonly string[]): [string, string | null][] {
  const out: [string, string | null][] = [];
  let j = 0;
  const take = () => (j < args.length ? args[j++] : "");
  if (args.length && !args[0].startsWith("-")) {
    const first = take();
    for (const ch of first) out.push([ch, TAR_VALUE_SHORT.includes(ch) ? take() : null]);
  }
  while (j < args.length) {
    const a = take();
    if (a === "--") break;
    if (a.startsWith("--")) {
      const eq = a.indexOf("=");
      const name = a.slice(2, eq >= 0 ? eq : undefined);
      const full = TAR_EXEC_LONG.find(o => name.length >= 2 && o.startsWith(name)) ?? name;
      if (eq >= 0) out.push([full, a.slice(eq + 1)]);
      else if (TAR_EXEC_LONG.includes(full)) out.push([full, take()]);
      else out.push([full, null]);
    } else if (a.startsWith("-") && a.length > 1) {
      for (let k = 1; k < a.length; k++) {
        if (TAR_VALUE_SHORT.includes(a[k])) {
          out.push([a[k], k + 1 < a.length ? a.slice(k + 1) : take()]);
          break;
        }
        out.push([a[k], null]);
      }
    }
  }
  return out;
}

/** GNU sed scripts that execute: the `e` command or the `s///e` flag. An
 * unparseable script counts as executing (fail closed). */
export function sedScriptExecutes(src: string): boolean {
  const n = src.length;
  let i = 0;
  const skipRe = (d: string): boolean => {
    for (; i < n; i++) {
      if (src[i] === "\\") i++;
      else if (src[i] === d) { i++; return true; }
      else if (src[i] === "\n") return false;
    }
    return false;
  };
  const toEol = () => { while (i < n && src[i] !== "\n") i++; };
  const addr = (): boolean => {
    if (/[0-9]/.test(src[i] ?? "")) { while (/[0-9~]/.test(src[i] ?? "")) i++; return true; }
    if (src[i] === "$") { i++; return true; }
    if (src[i] === "/" || src[i] === "\\") {
      if (src[i] === "\\") i++;
      const d = src[i++];
      if (d === undefined || !skipRe(d)) return false;
      while (src[i] === "I" || src[i] === "M") i++;
      return true;
    }
    return true;
  };
  while (i < n) {
    while (i < n && " \t\n\r\f\v;".includes(src[i])) i++;
    if (i >= n) break;
    if (!addr()) return true;
    if (src[i] === ",") {
      i++;
      if (src[i] === "+" || src[i] === "~") i++;
      if (!addr()) return true;
    }
    while (i < n && " \t\r\f\v!".includes(src[i])) i++;
    const c = src[i++];
    if (c === undefined) break;
    if ("{}=dDgGhHnNpPxzF".includes(c)) continue;
    if (c === "#" || "aicrRwW".includes(c)) { toEol(); continue; }
    if (":btTv".includes(c)) { while (i < n && !/[;\n}]/.test(src[i])) i++; continue; }
    if ("lLqQ".includes(c)) { while (i < n && " \t\r\f\v0123456789".includes(src[i])) i++; continue; }
    if (c === "e") return true;
    if (c === "s" || c === "y") {
      const d = src[i++];
      if (d === undefined || d === "\n" || d === "\\" || !skipRe(d) || !skipRe(d)) return true;
      if (c === "y") continue;
      while (i < n && !";}\n \t\r\f\v".includes(src[i])) {
        const f = src[i++];
        if (f === "e") return true;
        if (f === "w") { toEol(); break; }
        if (!/[gpiImM0-9]/.test(f)) return true;
      }
      continue;
    }
    return true;
  }
  return false;
}

/** sed's script arguments (-e/--expression, else the first operand). */
function sedScripts(args: readonly string[]): string[] {
  const out: string[] = [];
  let explicit = false;
  let first: string | null = null;
  for (let j = 0; j < args.length; j++) {
    const a = args[j];
    if (a === "--") { if (first === null && j + 1 < args.length) first = args[j + 1]; break; }
    if (a.startsWith("--")) {
      const m = /^--(expression|file|line-length)(?:=([\s\S]*))?$/.exec(a) ??
        /^--(e|ex|exp|expr|expre|expres|express|expressi|expressio)(?:=([\s\S]*))?$/.exec(a);
      if (!m) continue;
      const val = m[2] ?? args[++j] ?? "";
      if (m[1] !== "file" && m[1] !== "line-length") { out.push(val); explicit = true; }
      else if (m[1] === "file") explicit = true;
      continue;
    }
    if (a.startsWith("-") && a.length > 1) {
      for (let k = 1; k < a.length; k++) {
        if (a[k] === "i") break; // -i[SUFFIX]
        if (a[k] === "e" || a[k] === "f" || a[k] === "l") {
          const val = k + 1 < a.length ? a.slice(k + 1) : (args[++j] ?? "");
          if (a[k] === "e") out.push(val);
          if (a[k] !== "l") explicit = true;
          break;
        }
      }
      continue;
    }
    if (first === null) first = a;
  }
  if (!explicit && first !== null) out.push(first);
  return out;
}

function classifyTokens(tokens: string[], depth: number, tail = false): string[] {
  const reasons: string[] = [];
  const push = (r: string) => {
    if (!reasons.includes(r)) reasons.push(r);
  };
  if (tokens.length === 0 || depth > 3) return reasons;
  let i = 0;
  // Leading env assignments and $ prompt marker are not the executable.
  while (i < tokens.length && (tokens[i] === "$" || ENV_ASSIGN.test(tokens[i]))) i++;
  const assigns = tokens.slice(0, i).filter(t => ENV_ASSIGN.test(t));
  let privileged = false;
  let escalates = false;
  let appended = false;
  let wrappedAppended = false;
  for (;;) {
    const tok = tokens[i];
    if (!tok) break;
    const base = exeBase(tok).toLowerCase();
    if (base === "xargs") {
      // xargs appends stdin to the command: a sensitive command's arguments
      // are then invisible. Classify what is visible and mark the rest.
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
      if (tokens[i] && (SENSITIVE_EXES.has(exeBase(tokens[i]).toLowerCase()) || DYNAMIC_HEAD.test(tokens[i]) || GLOB_WORD.test(tokens[i]))) push(LABEL_UNCLASSIFIABLE);
      appended = true;
      continue;
    }
    if (SHELL_EXES.has(base)) {
      const ci = tokens.findIndex((t, k) => k > i && SHELL_C_FLAG.test(t));
      const inner = ci >= 0 ? shellCommandOperand(tokens, ci) : undefined;
      if (inner) {
        // The code is classified as a command line of its own; what it builds
        // at run time (a variable or substitution as a command word, eval of
        // a non-literal) is judged there (authorizeCommand / segmentOpacity).
        for (const r of classifySegments(inner, depth + 1)) push(r);
        if (privileged) push(LABEL_PRIVILEGED);
        return reasons;
      }
      break;
    }
    if (base === "eval") {
      const rest = tokens.slice(i + 1);
      for (const r of classifySegments(rest.join(" "), depth + 1)) push(r);
      if (rest.some(t => /[$`]/.test(t))) push(LABEL_UNCLASSIFIABLE);
      if (privileged) push(LABEL_PRIVILEGED);
      return reasons;
    }
    const p = peelWrapper(tokens, i);
    if (!p) break;
    if (appended) wrappedAppended = true;
    if (p.privileged) privileged = true;
    if (p.escalates) escalates = true;
    if (p.unclassifiable) push(LABEL_UNCLASSIFIABLE);
    for (let k = i + 1; k < Math.min(p.next, tokens.length); k++) if (ENV_ASSIGN.test(tokens[k])) assigns.push(tokens[k]);
    if (p.inner !== null) {
      for (const r of classifySegments(p.inner, depth + 1)) push(r);
      if (privileged) push(LABEL_PRIVILEGED);
      return reasons;
    }
    i = p.next;
  }
  if (privileged && (tokens[i] || escalates)) push(LABEL_PRIVILEGED);
  const exe = exeBase(tokens[i] ?? "").toLowerCase();
  const args = tokens.slice(i + 1);
  // `xargs env`, `xargs nohup`: the program itself is an appended word.
  if (!exe && wrappedAppended) push(LABEL_UNCLASSIFIABLE);
  if (!exe) return reasons;
  if (appended && SENSITIVE_EXES.has(exe)) push(LABEL_UNCLASSIFIABLE);
  // The command word is built at run time (`$X args`, "$CMD", `{git,push}`,
  // `/usr/bin/gi? push`), here and in every shell's -c code nested below.
  const head = tokens[i];
  if (DYNAMIC_HEAD.test(head) || (GLOB_WORD.test(head) && args.length > 0)) push(LABEL_UNCLASSIFIABLE);

  // An executable without rules of its own may still run a sensitive one
  // from its arguments (setsid, strace, parallel, an unknown wrapper):
  // classify every such tail and apply the conservative keyword rules.
  // A tail is classified without scanning its own tails again: the scan at
  // this level already visits every sensitive word, so the work stays linear.
  if (!tail && !UNDERSTOOD_EXES.has(exe) && !exe.startsWith("mkfs.") && !exe.endsWith("deploy.sh") &&
      !NON_EXEC_EXES.has(exe) && !Object.hasOwn(SAFE_READ_ONLY_CMDS, exe)) {
    let hits = 0;
    for (let j = i + 1; j < tokens.length; j++) {
      if (!SENSITIVE_EXES.has(exeBase(tokens[j]).toLowerCase())) continue;
      if (++hits > MAX_TAILS) { push(LABEL_UNCLASSIFIABLE); break; }
      for (const r of classifyTokens(tokens.slice(j), depth + 1, true)) push(r);
    }
    if (hits) {
      const text = tokens.join(" ");
      for (const [re, label] of OPAQUE_FALLBACK_RULES) if (re.test(text)) push(label);
      if (exe === "parallel") push(LABEL_UNCLASSIFIABLE); // its ::: arguments complete the command
    }
    if (CMD_STRING_RUNNERS.has(exe)) {
      let n = 0;
      for (const a of args) {
        if (exe !== "parallel" && KEYSTROKE_CMDS.has(a)) push(LABEL_UNCLASSIFIABLE);
        if (!/[ \t\n\r\f\v]/.test(a)) continue;
        if (++n > MAX_TAILS) { push(LABEL_UNCLASSIFIABLE); break; }
        for (const r of classifySegments(a, depth + 1)) push(r);
      }
      const word = args.find(a => !a.startsWith("-"));
      if (exe === "parallel" && word !== undefined && (DYNAMIC_HEAD.test(word) || GLOB_WORD.test(word))) push(LABEL_UNCLASSIFIABLE);
    }
  }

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

  if (exe === "git" || exe === "hub") {
    // Global options that take a separate value (`git --git-dir .git push`).
    const subIdx = operandIndices(args, GIT_VALUE_OPTS)[0] ?? -1;
    const sub = subIdx >= 0 ? args[subIdx] : "";
    if (DYNAMIC_HEAD.test(sub) || GLOB_WORD.test(sub)) push(LABEL_UNCLASSIFIABLE);
    const subArgs = args.slice(subIdx + 1);
    // Config that makes git run programs (aliases, hooks, ssh, pagers,
    // helpers), given as -c, --config-env, the environment or --exec-path.
    for (let j = 0; j < args.length && j !== subIdx; j++) {
      const a = args[j];
      if ((a === "-c" || a === "--config-env") && args[j + 1] && GIT_EXEC_CONFIG.test(args[j + 1])) push(LABEL_UNCLASSIFIABLE);
      if (a.startsWith("--config-env=") && GIT_EXEC_CONFIG.test(a.slice(13))) push(LABEL_UNCLASSIFIABLE);
      if (a.startsWith("--exec-path=")) push(LABEL_UNCLASSIFIABLE);
    }
    if (assigns.some(a => GIT_EXEC_ENV.test(a))) push(LABEL_UNCLASSIFIABLE);
    // A command git runs from an option is judged as a command line of its
    // own (as `sh -c` code is). Where git appends arguments to it, they are
    // not visible: judged as xargs' command is (a sensitive program, or one
    // the arguments name, is unclassifiable).
    for (const [cmd, appended] of gitCommandValues(sub, subArgs)) {
      if (!appended) for (const r of classifySegments(cmd, depth + 1)) push(r);
      else for (const seg of splitSegments(cmd)) {
        for (const r of classifyTokens(["xargs", ...normalizeSegment(tokenizeCommand(seg.trim()))], depth + 1)) push(r);
      }
    }
    // clone's own -c/--config, and the hooks of a --template directory (clone, init).
    if (sub === "clone") for (const v of optionValues(subArgs, ["-c", "--config"], ["-c"])) if (GIT_EXEC_CONFIG.test(v)) push(LABEL_UNCLASSIFIABLE);
    if ((sub === "clone" || sub === "init") && subArgs.some(a => a === "--template" || a.startsWith("--template="))) push(LABEL_UNCLASSIFIABLE);
    if (sub === "config" && !subArgs.some(a => /^(?:--get|--get-all|--get-regexp|--list|-l|--show-origin)$/.test(a)) &&
        subArgs.some(a => GIT_EXEC_CONFIG.test(a))) push(LABEL_UNCLASSIFIABLE);
    if (sub === "push") {
      push("remote git push");
      if (hasFlag(/^--force($|-)/) || hasFlag(/^-f($|[^a-zA-Z])/) || hasFlag(/^--(?:mirror|delete|prune)$/) ||
          hasFlag(/^-d$/) || subArgs.some(a => !a.startsWith("-") && (a.startsWith("+") || a.startsWith(":")))) push(LABEL_FORCE);
    } else if ((sub === "subtree" && subArgs.includes("push")) || sub === "send-pack") push("remote git push");
    else if (sub === "filter-branch" || sub === "filter-repo") push(LABEL_FORCE);
    else if (sub === "rm" && !subArgs.includes("--cached")) push(LABEL_REMOVAL); // deletes the working-tree files
    else if (sub === "checkout" && (subArgs.some(a => CHECKOUT_DISCARD.test(a)) || checkoutFiles(subArgs))) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "switch" && subArgs.some(a => SWITCH_DISCARD.test(a))) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "update-ref" && subArgs.some(a => a === "-d" || a === "--stdin")) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "reflog" && subArgs.some(a => a === "expire" || a === "delete")) push(LABEL_DESTRUCTIVE_GIT);
    else if ((sub === "gc" && subArgs.some(a => a.startsWith("--prune"))) || sub === "prune") push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "branch" && subArgs.some(a => /^(?:-[arvqlidmc]*[DMCf]|--forc)/.test(a))) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "worktree" && subArgs.includes("remove") && subArgs.some(a => a === "-f" || a === "--force")) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "merge") push("branch merge");
    else if (sub === "reset" && hasFlag(/^--(?:ha|me)/)) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "checkout" && args.some(a => a === "--" || a === "--ours" || a === "--theirs" || a.startsWith("--pathspec-from-file"))) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "tag" && hasFlag(/^(?:-[as]*[df]|--de|--forc)/)) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "clean" && hasFlag(/^-.*f/)) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "stash" && (args[args.indexOf("stash") + 1] === "drop" || args.includes("clear"))) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "restore" && !(subArgs.some(a => a === "--staged" || a === "-S") && !subArgs.some(a => /^(?:--w|-[a-zA-Z]*W)/.test(a)))) push(LABEL_DESTRUCTIVE_GIT);
    else if (sub === "send-email") push(LABEL_PUBLICATION);
    else if (sub === "submodule" && subArgs.includes("foreach")) {
      const rest = subArgs.slice(subArgs.indexOf("foreach") + 1).filter((a, k, arr) => k >= arr.findIndex(x => !x.startsWith("-")));
      for (const r of classifySegments(rest.join(" "), depth + 1)) push(r);
    }
    return reasons;
  }
  if (exe === "gh") {
    // The command words read both ways: every non-flag word, and with the
    // values of options that take one skipped (`gh -R a/b release create`,
    // `gh pr -R a/b merge 1`); either reading gates.
    for (const idx of [operandIndices(args, new Set()), operandIndices(args, GH_VALUE_OPTS)]) {
      const words = idx.map(k => args[k]);
      const host = words[0] ?? "";
      const verb = words.slice(1).join(" ");
      if (DYNAMIC_WORD.test(host) || (host !== "api" && DYNAMIC_WORD.test(verb.split(" ")[0]))) push(LABEL_UNCLASSIFIABLE);
      if (GH_MUTATING_HOSTS.has(host) && GH_MUTATING_VERB.test(verb)) push(LABEL_PUBLICATION);
      // An alias runs whatever it was set to (`gh alias set m 'pr merge'`, --shell).
      if (host === "alias" && /^(?:set|import)$/.test(words[1] ?? "")) push(LABEL_UNCLASSIFIABLE);
      if (host !== "api") continue;
      const mi = args.findIndex(a => a === "-X" || a === "--method");
      const method = (mi >= 0 ? args[mi + 1] ?? "" : (args.find(a => /^(?:-X|--method=)/.test(a) && a !== "-X") ?? "").replace(/^(?:-X|--method=)/, "")).toUpperCase();
      const hasBody = args.some(a => /^(?:-f|-F|--field|--raw-field|--input)(?:=|$)/.test(a) || /^-[fF].+/.test(a));
      if ((method && method !== "GET" && method !== "HEAD") || (!method && hasBody)) push(LABEL_PUBLICATION);
    }
    return reasons;
  }
  if ((exe === "bun" || exe === "deno") && args.find(a => !a.startsWith("-")) === "publish") push(LABEL_PUBLICATION);
  if (exe === "alias") {
    // alias NAME=VALUE: VALUE runs wherever NAME is used (sh expands aliases).
    for (const a of args) if (/^[^=\s-][^=\s]*=[\s\S]/.test(a)) for (const r of classifySegments(a.slice(a.indexOf("=") + 1), depth + 1)) push(r);
    return reasons;
  }
  if (exe === "at" || exe === "batch") {
    // Reads a command line from stdin or -f FILE and runs it later.
    if (!args.some(a => /^-[lcdrV]+$/.test(a))) push(LABEL_UNCLASSIFIABLE);
    return reasons;
  }
  if (exe === "crontab") {
    if (args.some(a => /^-[a-zA-Z]*r/.test(a))) push(LABEL_DELETE);
    else if (!args.some(a => /^-[a-zA-Z]*l/.test(a))) push(LABEL_UNCLASSIFIABLE); // installs jobs
    return reasons;
  }
  if (exe === "sed" || exe === "gsed") {
    if (sedScripts(args).some(sedScriptExecutes)) push(LABEL_UNCLASSIFIABLE);
    return reasons;
  }
  const compose = exe === "docker-compose" || exe === "podman-compose";
  if (compose || ["npm", "pnpm", "yarn", "cargo", "poetry", "gem", "twine", "uv", "mvn", "gradle", "docker", "podman"].includes(exe)) {
    const pkgArgs = compose ? ["compose", ...args] : args;
    const docker = compose || exe === "docker" || exe === "podman";
    // The verb read both ways: every non-flag word, and with the values of
    // global options skipped (`npm --prefix . publish`); either one gates.
    for (const [reading, idx] of [operandIndices(pkgArgs, new Set()), operandIndices(pkgArgs, PKG_VALUE_OPTS)].entries()) {
      const words = idx.map(k => pkgArgs[k]);
      let v = 0;
      if ((words[0] ?? "").startsWith("+")) v++; // cargo +nightly publish
      if (exe === "yarn" && words[v] === "workspace") v += 2; // yarn workspace NAME CMD
      // The verb, or an npm-style script name, named at run time.
      if (reading === 1 && (DYNAMIC_WORD.test(words[v] ?? "") || (!docker && ["run", "run-script", "npm", "exec"].includes(words[v] ?? "") &&
          DYNAMIC_WORD.test(words[v + 1] ?? "")))) push(LABEL_UNCLASSIFIABLE);
      if (["run", "run-script", "npm", "exec"].includes(words[v] ?? "") && words[v + 1]) v++;
      if (docker && DOCKER_GROUPS.has(words[v] ?? "") && words[v + 1]) v++;
      const verb = words[v] ?? "";
      if (reading === 1 && docker && DYNAMIC_WORD.test(verb) && words[v - 1] !== "run" && words[v - 1] !== "exec") push(LABEL_UNCLASSIFIABLE);
      const group = v > 0 ? words[v - 1] : "";
      const obj = words[v + 1] ?? "";
      if (/^(?:publish|push|deploy|upload|release|unpublish|deprecate)(?:$|[:-])/.test(verb)) push(LABEL_PUBLICATION);
      if (exe === "yarn" && words[0] === "workspaces" && words.slice(1).some(w => /^(?:publish|push|deploy|upload|release|unpublish)(?:$|[:-])/.test(w))) push(LABEL_PUBLICATION);
      if (["npm", "pnpm", "yarn"].includes(exe)) {
        if (["dist-tag", "dist-tags", "tag", "owner", "author"].includes(verb) && /^(?:add|rm|remove)$/.test(obj)) push(LABEL_PUBLICATION);
        if (verb === "access" && !/^(?:ls|list|get|ls-packages|ls-collaborators)?$/.test(obj)) push(LABEL_PUBLICATION);
      }
      if (docker) {
        if ((group === "volume" && /^(?:rm|remove|prune)$/.test(verb)) || (group === "system" && verb === "reset") ||
            (group === "system" && verb === "prune" && pkgArgs.some(a => a === "--volumes" || a.startsWith("--volumes=true"))) ||
            (group === "compose" && (verb === "down" || verb === "rm") && pkgArgs.some(a => a === "--volumes" || /^-[a-zA-Z]*v/.test(a)))) push(LABEL_DELETE);
      }
      if (["npm", "pnpm", "yarn"].includes(exe) && ["exec", "x", "dlx"].includes(words[0] ?? "")) {
        for (const r of classifyTokens(["npx", ...pkgArgs.slice(idx[0] + 1)], depth + 1)) push(r);
      }
      if (exe === "yarn" && words[0] === "workspace" && idx.length > 2) {
        for (const r of classifyTokens(["yarn", ...pkgArgs.slice(idx[2])], depth + 1)) push(r);
      }
    }
    // buildx/build --push, --output type=registry: the image goes to a registry.
    if (docker && pkgArgs.some((a, k) => /^--push(?:=true)?$/.test(a) ||
        ((a === "--output" || a === "-o") && /type=registry|push=true/.test(pkgArgs[k + 1] ?? "")) ||
        /^(?:--output=|-o)[\s\S]*(?:type=registry|push=true)/.test(a))) push(LABEL_PUBLICATION);
    return reasons;
  }
  if (exe === "kubectl" || exe === "terraform" || exe === "tofu" || exe === "helm") {
    for (const [reading, idx] of [operandIndices(args, new Set()), operandIndices(args, KUBE_VALUE_OPTS)].entries()) {
      const verb = idx.length ? args[idx[0]] : "";
      if (reading === 1 && DYNAMIC_WORD.test(verb)) push(LABEL_UNCLASSIFIABLE);
      if (/^(?:apply|create|delete|replace|patch|rollout|scale|edit|annotate|label|drain|cordon|destroy|import|taint|install|upgrade|uninstall|rollback)$/.test(verb)) push(LABEL_PUBLICATION);
    }
    return reasons;
  }
  if (exe === "ssh") {
    // A command for the remote shell is never classifiable here; neither is
    // a local command an -o option makes ssh run.
    let host = -1;
    for (let j = 0; j < args.length && host < 0;) {
      const a = args[j];
      if (a === "--") { host = j + 1; break; }
      if (!a.startsWith("-") || a === "-") { host = j; break; }
      j++;
      for (let k = 1; k < a.length; k++) {
        if (SSH_VALUE_FLAGS.includes(a[k])) {
          const val = k + 1 < a.length ? a.slice(k + 1) : (args[j++] ?? "");
          if (a[k] === "o" && SSH_LOCAL_COMMAND.test(val)) push(LABEL_UNCLASSIFIABLE);
          break;
        }
      }
    }
    if (host >= 0 && host + 1 < args.length) {
      push(LABEL_UNCLASSIFIABLE);
      for (const r of classifySegments(args.slice(host + 1).join(" "), depth + 1)) push(r);
    } else if (host >= 0 && host < args.length) {
      // No command: a remote login shell, fed whatever stdin carries. Only
      // -N/-V/-G/-Q/-O run nothing remotely; a git@ account is git-shell
      // (ssh -T git@github.com) unless stdin is redirected into it.
      let noSession = false;
      for (const a of args.slice(0, host)) {
        if (!/^-[^-]/.test(a)) continue;
        for (let k = 1; k < a.length; k++) {
          if ("NVGQO".includes(a[k])) noSession = true;
          if (SSH_VALUE_FLAGS.includes(a[k])) break;
        }
      }
      const gitShell = /^git@/.test(args[host]) && !tokens.some(t => t.startsWith("<"));
      if (!noSession && !gitShell) push(LABEL_UNCLASSIFIABLE);
    }
    return reasons;
  }
  if (exe === "unlink" || exe === "rimraf") {
    if (args.some(a => !a.startsWith("-"))) push(LABEL_REMOVAL);
    return reasons;
  }
  if (exe === "tar") {
    if (args.some(a => (a.length >= 5 && "--remove-files".startsWith(a)) || (a.length >= 10 && "--recursive-unlink".startsWith(a)))) push(LABEL_REMOVAL);
    const opts = tarOptions(args);
    if (args.length && DYNAMIC_WORD.test(args[0])) push(LABEL_UNCLASSIFIABLE); // options named at run time
    // Options whose value tar runs: a compressor named outright is fine.
    for (const [o, val] of opts) {
      if (o === "I" || o === "use-compress-program") { if (!plainCompressor(val ?? "")) push(LABEL_UNCLASSIFIABLE); }
      else if (o === "F" || TAR_EXEC_LONG.includes(o)) push(LABEL_UNCLASSIFIABLE);
    }
    return reasons;
  }
  if (exe === "make") {
    if (args.some(a => /^(release|deploy|publish|upload)(-|\b|$)/.test(a))) push(LABEL_PUBLICATION);
    // A target named at run time may be any of those.
    if (operandIndices(args, MAKE_VALUE_OPTS).some(k => !ENV_ASSIGN.test(args[k]) && DYNAMIC_WORD.test(args[k]))) push(LABEL_UNCLASSIFIABLE);
    // A makefile read from stdin or a substitution: its recipes are not visible.
    if (args.some((a, k) => (["-f", "--file", "--makefile"].includes(a) && /^(?:-|\/dev\/stdin|\/dev\/fd\/\d+|<\([\s\S]*)$/.test(args[k + 1] ?? "")) ||
        /^(?:-f|--file=|--makefile=)(?:-|\/dev\/stdin|\/dev\/fd\/\d+|<\([\s\S]*)$/.test(a))) push(LABEL_UNCLASSIFIABLE);
    return reasons;
  }
  if (VIM_EXES.has(exe)) {
    // Editor commands given on the command line (-c/--cmd CMD, +CMD, -S
    // FILE) may run a shell (:!cmd, system(), :terminal): unclassifiable,
    // and what follows a ! is judged as a command line too.
    for (let j = 0; j < args.length; j++) {
      const a = args[j];
      const sourced = a === "-S";
      const cmd = a === "-c" || a === "--cmd" || sourced ? (args[++j] ?? "") : a.startsWith("+") && !/^\+\d*$/.test(a) ? a.slice(1) : null;
      if (cmd === null) continue;
      // Only option, syntax, search and line commands with nothing after them
      // (no |, !, backquote or expression) are known not to run a program.
      if (!sourced && VIM_INERT_CMD.test(cmd)) continue;
      push(LABEL_UNCLASSIFIABLE);
      const bang = cmd.indexOf("!");
      if (bang >= 0) for (const r of classifySegments(cmd.slice(bang + 1), depth + 1)) push(r);
    }
    return reasons;
  }
  if (exe === "rm") {
    const flaggy = args.filter(a => a.startsWith("-"));
    if (flaggy.some(a => /^--recursive/.test(a) || RM_LONG_DANGEROUS.test(a) || /^-[a-zA-Z]*[rR]/.test(a))) push(LABEL_REMOVAL);
    if (args.some(a => a.includes("$") || a.includes("`"))) push(LABEL_UNCLASSIFIABLE);
    return reasons;
  }
  if (exe === "rsync" || exe === "scp" || exe === "sftp") {
    if (args.some(a => !a.startsWith("-") && (/^[\w.-]+(?:@[\w.-]+)?:/.test(a) || /^rsync:\/\//.test(a)))) push(LABEL_PUBLICATION);
    // sftp HOST: an interactive session whose commands (put, rm…) come from stdin or -b.
    if (exe === "sftp" && operandIndices(args, new Set(["-b", "-B", "-c", "-D", "-F", "-i", "-J", "-l", "-o", "-P", "-R", "-S", "-s", "-X"])).length) push(LABEL_PUBLICATION);
    if (exe === "rsync" && hasFlag(/^--(?:delete|remove-source-files)/)) push(LABEL_REMOVAL);
    return reasons;
  }
  if (exe === "shred" || exe === "wipefs" || exe === "mkfs" || exe.startsWith("mkfs.")) push(LABEL_REMOVAL);
  if (exe === "dd") {
    const of = args.find(a => a.startsWith("of="));
    if (of && BLOCK_DEV_RE.test(of.slice(3))) push(LABEL_PRIVILEGED);
    if (of && DYNAMIC_WORD.test(of)) push(LABEL_UNCLASSIFIABLE); // a device named at run time
    return reasons;
  }
  if (exe === "flash" || exe === "sudoedit") push(LABEL_PRIVILEGED); // sudoedit: a file edited as root
  // A shell in a machine, the host's own by default (root@.host).
  if (exe === "machinectl" && args.some(a => a === "shell" || a === "login")) push(LABEL_PRIVILEGED);
  if (exe === "delete" && args[0] && ["branch", "vault", "backup", "repo"].includes(args[0])) push(LABEL_DELETE);
  if (exe.endsWith("deploy.sh") || exe === "deploy") push(LABEL_PUBLICATION);
  if (exe === "deploy" && args[0]) push(LABEL_PUBLICATION);
  return reasons;
}

/** The command with backslash-newline continuations joined, as the shell
 * reads them (`git pu\<newline>sh`); null when there is none. An escaped
 * backslash before a newline (`a\\<newline>`) is no continuation. */
export function joinContinuations(raw: string): string | null {
  if (!raw.includes("\\\n")) return null;
  let out = "";
  for (let i = 0; i < raw.length; i++) {
    if (raw[i] === "\\" && i + 1 < raw.length) {
      if (raw[i + 1] !== "\n") out += raw[i] + raw[i + 1];
      i++;
    } else out += raw[i];
  }
  return out === raw ? null : out;
}

/** Classify a shell command string at the execution boundary (compound-aware). */
export function classifyCommand(raw: string): CommandVerdict {
  const s = String(raw ?? "");
  const reasons = classifySegments(s, 0);
  const joined = joinContinuations(s);
  if (joined !== null) for (const r of classifySegments(joined, 0)) if (!reasons.includes(r)) reasons.push(r);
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

// ---------- Authoritative execution-boundary policy ----------
// Reconciliation of the autonomy-repair argv classifier (precise: no prose
// false positives) with the OP02 precision classifier (strict read-only
// allowlist; fail-closed on opaque forms). Order:
//   1. a provably simple read-only command (no chaining/redirection/
//      substitution, allowlisted binary and flags) is allowed outright;
//   2. the argv classifier flags consequential actions it can see;
//   3. command substitutions and interpreter one-liners are opened and
//      classified recursively;
//   4. OPAQUE forms the classifier cannot see into (variable expansion,
//      loader-env injection, git -c config injection, tool flags that run
//      programs, pipes into interpreters, non-literal exec in eval) fall back
//      to the conservative legacy keyword rules over the raw text.

const LEGACY_GIT_PREFIX = String.raw`\bgit(?:\s+(?:-[Cc]\s+\S+|--(?:git-dir|work-tree|namespace|super-prefix|config-env)(?:=\S+|\s+\S+)|--[a-z][a-z-]*(?:=\S+)?|-[pP]))*`;
const OPAQUE_FALLBACK_RULES: readonly [RegExp, string][] = [
  [new RegExp(`${LEGACY_GIT_PREFIX}\\s+push\\b`, "i"), "remote git push"],
  [new RegExp(`${LEGACY_GIT_PREFIX}\\s+merge\\b`, "i"), "branch merge"],
  [
    new RegExp(
      `${LEGACY_GIT_PREFIX}\\s+(?:reset\\s+--hard\\b|checkout\\s+--(?=\\s|$|ours\\b|theirs\\b|pathspec-from-file\\b)|clean\\s+-[a-z]*f|branch\\s+-D\\b|stash\\s+(?:drop|clear)\\b|restore\\b)`,
      "i",
    ),
    LABEL_DESTRUCTIVE_GIT,
  ],
  [/\bforce[- ]push\b|(?<!\S)--force(?:-with-lease)?(?!\S)|(?<!\S)-f(?!\S)(?=.*\bpush\b)/i, LABEL_FORCE],
  [/\bgh\s+(?:pr|issue|release)\s+(?:create|merge|close|comment|delete|upload|edit)\b|\bpublish\b|\bdeploy\b|\brelease\b/i, LABEL_PUBLICATION],
  [
    /\brm\b[^;|&]*(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|(?<!\S)-r(?!\S)[^;|&]*(?<!\S)-f(?!\S)|(?<!\S)-f(?!\S)[^;|&]*(?<!\S)-r(?!\S))|\bshred\b|\bwipefs\b|\bmkfs\b/i,
    LABEL_REMOVAL,
  ],
  [/\bsudo\b|\bdoas\b|\bpkexec\b|\brun0\b|\bdd\b[^;|&]*\b(?:if|of)=|\bflash(?:ing)?\b/i, LABEL_PRIVILEGED],
  [/\bdelete\s+(?:branch|vault|backup|repo)\b|\bdrop\s+(?:table|database)\b/i, LABEL_DELETE],
];

/** A verdict carrying this label can never be satisfied by an approval:
 * approving is a human act (web UI token, interactive TTY, OMP command). */
export const SELF_GRANT_LABEL = "approval self-grant (human only)";
// Approving is a human act; mission control (deploy/run/dispatch/stop/
// resume/reject/cancel) from inside a session shell would let a drone steer
// its own mission or start a competing Queen, so it is human-only too.
/** Reference form of the self-grant rule; selfGrantOnce matches it in linear time.
 * The last two forms: brain/unimatrix in command position whose subcommand
 * is built at run time (`brain \`echo swarm\` run`, `brain $S stop`), or
 * xargs supplying it (`printf 'swarm\\0deploy' | xargs -0 brain`). */
export const SELF_GRANT_RE = /\bswarm\s+(?:approve|reject|resume|recover|deploy|run|dispatch|stop|cancel|extend|set-limits)\b|\bdev\s+decide\b|\bbudget-grants\b|\bborg-settings\b|\bunimatrix\b[^|;&\n]*\b(?:internet|claude)\b[^|;&\n]*(?:\bon\b|--s)|\bdrones?\s+approve\b|\/drones\s+(?:approve|reject|resume|recover|stop|cancel|retry)\b|\bswarm\s+\$|\bbrain\b[^|;&\n]*\bswarm\s+[^\s|;&]*[`$*?[{]|\bxargs\b[^|;&\n]*\bswarm\b|(?:^|[|;&\n])[ \t]*(?:python[0-9.]*[ \t]+)?(?:[\w.\/-]*\/)?(?:brain(?:\.py)?|unimatrix)(?:[ \t]+--(?:root|vault|db)(?:=[^ \t\n\r\f\v|;&]*|[ \t]+[^ \t\n\r\f\v|;&]+))*[ \t]+(?!-)[^ \t\n\r\f\v|;&]*[`$]|(?:^|[|;&\n])[ \t]*xargs(?:[ \t]+-[^ \t\n\r\f\v|;&]*)*[ \t]+(?:python[0-9.]*[ \t]+)?(?:[\w.\/-]*\/)?(?:brain(?:\.py)?|unimatrix)[ \t]*(?:<[^|;&\n]*)?(?=$|[|;&\n])/i;
const SELF_GRANT_SIMPLE = /\bswarm\s+(?:approve|reject|resume|recover|deploy|run|dispatch|stop|cancel|extend|set-limits)\b|\bdev\s+decide\b|\bbudget-grants\b|\bborg-settings\b|\bdrones?\s+approve\b|\/drones\s+(?:approve|reject|resume|recover|stop|cancel|retry)\b|\bswarm\s+\$|(?:^|[|;&\n])[ \t]*(?:python[0-9.]*[ \t]+)?(?:[\w.\/-]*\/)?(?:brain(?:\.py)?|unimatrix)(?:[ \t]+--(?:root|vault|db)(?:=[^ \t\n\r\f\v|;&]*|[ \t]+[^ \t\n\r\f\v|;&]+))*[ \t]+(?!-)[^ \t\n\r\f\v|;&]*[`$]|(?:^|[|;&\n])[ \t]*xargs(?:[ \t]+-[^ \t\n\r\f\v|;&]*)*[ \t]+(?:python[0-9.]*[ \t]+)?(?:[\w.\/-]*\/)?(?:brain(?:\.py)?|unimatrix)[ \t]*(?:<[^|;&\n]*)?(?=$|[|;&\n])/i;
/** The rest of `text` after the first match of `re`, or null. */
function restAfter(text: string, re: RegExp): string | null {
  const m = re.exec(text);
  return m ? text.slice(m.index + m[0].length) : null;
}
/** SELF_GRANT_RE in linear time: its segment-scoped forms (a word, then
 * later in the same | ; & newline segment another) are matched from the
 * first occurrence of each word, which leaves the longest rest. */
function selfGrantOnce(text: string): boolean {
  if (SELF_GRANT_SIMPLE.test(text)) return true;
  let start = 0;
  for (const seg of text.split(/[|;&\n]/)) {
    const end = start + seg.length;
    const u = restAfter(seg, /\bunimatrix\b/i);
    const v = u === null ? null : restAfter(u, /\b(?:internet|claude)\b/i);
    if (v !== null && /\bon\b|--s/i.test(v)) return true;
    const x = restAfter(seg, /\bxargs\b/i);
    if (x !== null && /\bswarm\b/i.test(x)) return true;
    // brain … swarm VERB: the verb after swarm may follow a newline. Each
    // `swarm` of this segment is tried in place (sticky), so a search never
    // runs on into the rest of the text: linear overall.
    const b = /\bbrain\b/i.exec(seg);
    if (b) {
      const sw = /\bswarm/gi;
      sw.lastIndex = b.index + b[0].length;
      for (let m = sw.exec(seg); m; m = sw.exec(seg)) {
        const verb = /swarm\s+[^\s|;&]*[`$*?[{]/iy;
        verb.lastIndex = start + m.index;
        if (verb.test(text)) return true;
      }
    }
    start = end + 1;
  }
  return false;
}
/** git subcommands whose -m/--message value is only a message. */
const GIT_MESSAGE_SUBS = new Set(["commit", "tag", "notes", "stash", "merge"]);
/** gh option values that are only text for a person (titles, bodies, notes, descriptions). */
const GH_TEXT_OPTS = new Set(["-t", "--title", "-b", "--body", "-n", "--notes", "-d", "--description"]);

/** The command with the words that are only text for a person taken out of
 * each simple `git commit/tag/notes/stash/merge -m MSG` and `gh … --title/
 * --body/--notes TEXT` segment, for the self-grant check: a message that
 * mentions `swarm run` or `/drones approve` starts nothing. A segment with
 * `$` or a backquote is kept whole (its substitutions run). Mirrors brain.py
 * _s_without_messages. */
function withoutMessages(s: string): string {
  const ops: string[] = [];
  const segs = splitSegments(s, ops);
  let changed = false;
  const out = segs.map(seg => {
    if (/[$`]/.test(seg) || !(seg.includes("git") || seg.includes("gh"))) return seg;
    const tokens = tokenizeCommand(seg.trim());
    let i = 0;
    while (i < tokens.length && ENV_ASSIGN.test(tokens[i])) i++;
    // Only git and gh found on PATH: `./git commit -m …` runs a program of
    // the caller's, which may read its "message" as a command.
    const exe = tokens[i] ?? "";
    const args = tokens.slice(i + 1);
    const drop = new Set<number>();
    if (exe === "git") {
      const subIdx = operandIndices(args, GIT_VALUE_OPTS)[0] ?? -1;
      if (subIdx < 0 || !GIT_MESSAGE_SUBS.has(args[subIdx])) return seg;
      for (let j = subIdx + 1; j < args.length; j++) {
        const a = args[j];
        if (a === "--") break;
        if (a === "--message" || /^-[a-zA-Z]*m$/.test(a)) { drop.add(j + 1); j++; }
        else if (a.startsWith("--message=") || /^-m[\s\S]/.test(a)) drop.add(j);
      }
    } else if (exe === "gh") {
      for (let j = 0; j < args.length; j++) {
        const a = args[j];
        if (a === "--") break;
        if (GH_TEXT_OPTS.has(a)) { drop.add(j + 1); j++; }
        else if (/^--(?:title|body|notes|description)=/.test(a)) drop.add(j);
      }
    }
    if (drop.size === 0) return seg;
    changed = true;
    return [...tokens.slice(0, i + 1), ...args.filter((_, k) => !drop.has(k))].join(" ");
  });
  return changed ? out.map((x, k) => ops[k] + x).join("") : s;
}

/** Mission control in a command, also when quoting hides the verb. Mirrors brain.py _s_self_grant. */
function selfGrant(text: string): boolean {
  return selfGrantOnce(text) || selfGrantOnce(text.replace(/["'\\]/g, ""));
}

/** The brain CLI, its script and the standalone harness, by basename. */
const BRAIN_EXES = new Set(["brain", "brain.py", "unimatrix"]);
/** brain swarm verbs that only read; every other verb is mission control. */
const SWARM_READ_VERBS = new Set(["list", "show", "limits", "status"]);
/** A word the shell (or xargs, find, parallel) fills in at run time. */
const NONLITERAL_WORD = /[$`*?[{]/;
/** brain, brain.py or unimatrix named anywhere in a command line. */
const BRAIN_WORD = /(?:^|[ \t\n\r\f\v/'"`(;&|=:,])(?:[Bb][Rr][Aa][Ii][Nn](?:\.[Pp][Yy])?|[Uu][Nn][Ii][Mm][Aa][Tt][Rr][Ii][Xx])(?=$|[ \t\n\r\f\v'"`);&|,])/;
/** Programs that run their command on a terminal of their own: brain's
 * "interactive stdin and stdout" test then passes with no person there. */
const PTY_SPAWNERS = new Set(["script", "unbuffer", "expect", "empty", "ptyget", "pty", "socat", "dtach", "abduco",
  "tmux", "screen", "byobu", "zpty", "ttyrec", "asciinema"]);
const XARGS_VALUE_OPTS = new Set(["-n", "-I", "-L", "-P", "-s", "-a", "-d", "-E", "-e", "--max-args", "--replace",
  "--max-procs", "--max-chars", "--arg-file", "--delimiter", "--eof", "--max-lines", "--process-slot-var"]);
const PARALLEL_VALUE_OPTS = new Set(["-a", "-j", "-P", "-S", "-I", "-C", "-d", "-E", "-n", "-N", "-L", "-s",
  "--arg-file", "--jobs", "--sshlogin", "--sshloginfile", "--colsep", "--delimiter", "--max-args",
  "--max-replace-args", "--max-lines", "--max-chars", "--delay", "--timeout", "--joblog", "--results", "--tmpdir",
  "--workdir", "--wd", "--env", "--basefile", "--bf", "--return", "--transfer-file", "--tf", "--replace"]);

/** Skip a redirection at tokens[j] (`<f`, `< f`, `2>`, `>>f`): the index after it, or j when it is none. */
function skipRedirect(tokens: readonly string[], j: number): number {
  const m = /^[0-9]*(?:<<<|<<|<>|<&|>&|>>|<|>)(.*)$/s.exec(tokens[j] ?? "");
  if (!m) return j;
  return m[1] === "" ? j + 2 : j + 1;
}

/** Where the command of `xargs`/`parallel` at tokens[i] starts; the words
 * they replace with their input (-I R, -i, {}) are added to `holes`. */
function feederCommandStart(tokens: readonly string[], i: number, holes: string[]): number {
  const xargs = exeBase(tokens[i]).toLowerCase() === "xargs";
  const valueOpts = xargs ? XARGS_VALUE_OPTS : PARALLEL_VALUE_OPTS;
  let j = i + 1;
  while (j < tokens.length && tokens[j].startsWith("-") && tokens[j] !== "-") {
    const f = tokens[j++];
    if (f === "--") break;
    const eq = f.indexOf("=");
    const opt = f.startsWith("--") && eq >= 0 ? f.slice(0, eq) : f;
    let val: string | null = null;
    if (valueOpts.has(opt)) val = f.startsWith("--") && eq >= 0 ? f.slice(eq + 1) : (tokens[j++] ?? "");
    else if (!f.startsWith("--") && /^-[IiE]./s.test(f)) val = f.slice(2);
    else if (f === "-i" || f === "--replace") val = "{}";
    if (val !== null && (opt === "-I" || opt === "--replace" || /^-[Ii]/.test(f))) holes.push(val || "{}");
  }
  if (!xargs) holes.push("{}");
  return j;
}

/** The command at tokens[start..] runs brain, brain.py or unimatrix (by
 * basename, after the wrappers, xargs, parallel and `python3 [opts]` that
 * precede it) with a mission-control subcommand, or with one the shell or
 * a feeder fills in at run time; or runs one on a pty of its own. `fed`:
 * xargs/parallel append words to it. Mirrors brain.py _s_invocation_self_grant. */
function invocationSelfGrant(tokens: readonly string[], start: number, fed = false, holes: string[] = [],
  depth = 0): boolean {
  let i = start;
  let ptySeen = false;
  while (i < tokens.length) {
    if (tokens[i] === "$" || ENV_ASSIGN.test(tokens[i])) { i++; continue; }
    const r = skipRedirect(tokens, i); // `<f brain …`, `2>/dev/null brain …`
    if (r !== i) { i = r; continue; }
    const base = exeBase(tokens[i]).toLowerCase();
    if (PTY_SPAWNERS.has(base) && !ptySeen) {
      // Judged once: a spawner further on lies inside the text tested here.
      if (BRAIN_WORD.test(tokens.slice(i + 1).join(" "))) return true;
      ptySeen = true;
    }
    if (base === "xargs" || base === "parallel") {
      i = feederCommandStart(tokens, i, holes);
      fed = true;
      // parallel 'brain $S approve' ::: x: the command line is one word.
      const w = tokens[i];
      if (w !== undefined && /[ \t\n\r\f\v]/.test(w) && depth < 4) {
        if (invocationSelfGrant(tokenizeCommand(w), 0, true, holes, depth + 1)) return true;
      }
      continue;
    }
    if (base === "unbuffer") {
      i++;
      while (i < tokens.length && /^-/.test(tokens[i])) i++;
      continue;
    }
    const p = peelWrapper(tokens, i);
    if (!p || p.inner !== null) break; // a command line it runs is judged by authorizeCommand
    i = p.next;
  }
  if (i >= tokens.length) return false;
  let base = exeBase(tokens[i]).toLowerCase();
  let j = i + 1;
  if (/^python[0-9.]*$/.test(base)) {
    while (j < tokens.length && tokens[j].startsWith("-") && tokens[j] !== "-") {
      const t = tokens[j++];
      if (t === "--") break;
      if (t.startsWith("--")) {
        if (t === "--check-hash-based-pycs") j++;
        continue;
      }
      for (let k = 1; k < t.length; k++) {
        if (t[k] === "c" || t[k] === "m") return false; // -c code / -m module: judged elsewhere
        if (t[k] === "W" || t[k] === "X") {
          if (k + 1 === t.length) j++;
          break;
        }
      }
    }
    base = exeBase(tokens[j] ?? "").toLowerCase();
    if (base !== "brain.py" && base !== "brain") return false;
    j++;
  } else if (!BRAIN_EXES.has(base)) return false;
  // Past MAX_TAILS replaced words nothing is literal (fail closed, linear).
  const lit = (t: string) => holes.length <= MAX_TAILS && !NONLITERAL_WORD.test(t) && !holes.some(h => h !== "" && t.includes(h));
  // The next word that is no option or redirection: [word, index after it].
  const nextWord = (k: number): [string | undefined, number] | null => {
    while (k < tokens.length) {
      const r = skipRedirect(tokens, k);
      if (r !== k) { k = r; continue; }
      const t = tokens[k];
      if (!t.startsWith("-") || t === "-") return [t, k + 1];
      if (!lit(t)) return null; // an option built at run time: anything
      k++;
      if (t === "--") break;
      if (/^--(?:root|vault|db)$/.test(t)) {
        if (k < tokens.length && !lit(tokens[k])) return null;
        k++;
      }
    }
    return [tokens[k], k + 1];
  };
  let w = nextWord(j);
  if (w === null) return true;
  let sub = w[0];
  if (base === "unimatrix") {
    if (sub === undefined) return fed;
    if (!lit(sub)) return true;
    const s = sub.toLowerCase();
    if (s === "internet" || s === "claude") {
      for (let k = w[1]; k < tokens.length; k++) if (!lit(tokens[k])) return true;
      return fed;
    }
    if (s !== "brain" && s !== "dev") return false;
    if (s === "brain") {
      w = nextWord(w[1]);
      if (w === null) return true;
      sub = w[0];
    }
  }
  if (sub === undefined) return fed;
  if (!lit(sub)) return true;
  const s = sub.toLowerCase();
  if (s === "budget-grants" || s === "borg-settings") return true;
  if (s !== "swarm" && s !== "dev") return false;
  const v = nextWord(w[1]);
  if (v === null) return true;
  if (v[0] === undefined) return fed;
  // The human gate of a development run.
  if (s === "dev") return !lit(v[0]) || v[0].toLowerCase() === "decide";
  return !lit(v[0]) || !SWARM_READ_VERBS.has(v[0].toLowerCase());
}

const LOADER_ENV = /^(?:LD_[A-Z_]+|DYLD_[A-Z_]+|PYTHONPATH|PYTHONSTARTUP|PYTHONHOME|NODE_OPTIONS|NODE_PATH|PERL5LIB|PERL5OPT|RUBYOPT|RUBYLIB|PATH|BASH_ENV|ENV|GIT_SSH|GIT_SSH_COMMAND|GIT_EXEC_PATH|GIT_EDITOR|GIT_PAGER|EDITOR|VISUAL|PAGER)=/;
const INTERPRETERS = new Set(["python", "python3", "python2", "node", "deno", "bun", "perl", "ruby", "php", "lua", "osascript"]);
const SHELLS = new Set(["sh", "bash", "zsh", "dash", "fish", "ksh"]);
const PIPE_INTO_INTERPRETER = /\|\s*(?:sudo\s+|env\s+)?(?:\/\S*\/)?(?:sh|bash|zsh|dash|ksh|fish|python[23]?|node|perl|ruby|php|eval|xargs\s+(?:-\S+\s+)*(?:sh|bash))\b/;

/** Inner command strings of `$(...)`, `<(...)`/`>(...)` and backticks (one level; recursion in caller). */
function commandSubstitutions(raw: string): string[] {
  const out: string[] = [];
  for (let i = 0; i < raw.length; i++) {
    const two = raw.slice(i, i + 2);
    if (two === "$(" || two === "<(" || two === ">(") {
      let depth = 1;
      let j = i + 2;
      for (; j < raw.length && depth > 0; j++) {
        if (raw[j] === "(") depth++;
        else if (raw[j] === ")") depth--;
      }
      out.push(raw.slice(i + 2, depth === 0 ? j - 1 : j));
      i = j - 1;
    } else if (raw[i] === "`") {
      const j = raw.indexOf("`", i + 1);
      out.push(raw.slice(i + 1, j < 0 ? raw.length : j));
      if (j < 0) break;
      i = j;
    }
  }
  return out.filter(x => x.trim());
}

/** Letters of the short options whose value is inline program code, by
 * interpreter (python -c, node/bun -e/-p, perl -e/-E, ruby/lua/osascript -e,
 * php -r/-B/-R/-E). Bundled (`-Sc`, `-lne`) and attached (`-cCODE`) forms count. */
const CODE_FLAG_LETTERS: Record<string, string> = { python: "c", node: "ep", bun: "ep", perl: "eE", ruby: "e",
  php: "rBRE", lua: "e", osascript: "e" };

function interpreterFamily(exe: string): string {
  return exe.startsWith("python") ? "python" : exe;
}

/** The inline program code an interpreter is given on its command line:
 * code option values, --eval/--print, a here-string (`<<< CODE`) and
 * `deno eval CODE`. A script file it runs is not visible here. */
function interpreterCodes(exe: string, args: readonly string[]): string[] {
  const fam = interpreterFamily(exe);
  const letters = Object.hasOwn(CODE_FLAG_LETTERS, fam) ? CODE_FLAG_LETTERS[fam] : "";
  const out: string[] = [];
  for (let j = 0; j < args.length; j++) {
    const a = args[j];
    if (a === "<<<") { if (j + 1 < args.length) out.push(args[++j]); continue; }
    if (a.startsWith("<<<")) { out.push(a.slice(3)); continue; }
    if (/^--(?:eval|print)(?:=|$)/.test(a)) {
      const eq = a.indexOf("=");
      if (eq >= 0) out.push(a.slice(eq + 1));
      else if (j + 1 < args.length) out.push(args[++j]);
      continue;
    }
    if (fam === "deno" && a === "eval") {
      for (const b of args.slice(j + 1)) if (!b.startsWith("-")) out.push(b);
      break;
    }
    if (a.length < 2 || a[0] !== "-" || a[1] === "-") continue;
    for (let k = 1; k < a.length; k++) {
      if (!letters.includes(a[k])) continue;
      // -cCODE; -pe CODE / -e CODE: the code is the next word.
      const rest = a.slice(k + 1);
      if (rest && [...rest].some(ch => !letters.includes(ch))) out.push(rest);
      else if (j + 1 < args.length) out.push(args[++j]);
      break;
    }
  }
  return out;
}

/** The delimiter of the first here-document among a command's words, and
 * whether it is `<<-` (leading tabs stripped): `<<EOF`, `<< 'EOF'`, `<<-X`. */
function heredocDelimiter(args: readonly string[]): [string, boolean] | null {
  for (let j = 0; j < args.length; j++) {
    const a = args[j];
    if (!a.startsWith("<<") || a.startsWith("<<<")) continue;
    let rest = a.slice(2);
    const strip = rest.startsWith("-");
    if (strip) rest = rest.slice(1);
    return [rest || (args[j + 1] ?? ""), strip];
  }
  return null;
}

/** The lines of a here-document whose command ends at `from` in `s`, up to
 * its delimiter line (or the end), and where that line ends. */
function heredocBody(s: string, from: number, delim: string, strip: boolean): [string, number] {
  const nl = s.indexOf("\n", from);
  if (nl < 0) return ["", s.length];
  for (let start = nl + 1; ;) {
    const e = s.indexOf("\n", start);
    const line = s.slice(start, e < 0 ? s.length : e);
    if ((strip ? line.replace(/^\t+/, "") : line) === delim) return [s.slice(nl + 1, start), e < 0 ? s.length : e];
    if (e < 0) return [s.slice(nl + 1), s.length];
    start = e + 1;
  }
}

/** Interpreter code that names a way to run a program or delete files which
 * a text classifier cannot follow to its arguments (exec/spawn/system/popen,
 * subprocess, child_process, rmtree, unlink, rm*Sync, eval...), or a name
 * looked up at run time (getattr, __import__, require(variable)...). String
 * concatenation is joined first ("rm"+"Sync"). Code obfuscated further
 * (escapes, encodings, arithmetic on names) is not visible to this test. */
const CODE_RUNS_PROGRAM = /(?<![A-Za-z0-9])(?:exec(?!ut|_prefix)|spawn|[pP]open|(?<!import[ \t])subprocess(?!\.__file__\b)|(?<=import[ \t])subprocess(?![ \t]*(?:;|\n|$)|\.__file__\b)|child_process|ctypes|dlopen|rmtree|remove_tree|unlink|rm[A-Za-z]*Sync|rm_rf?(?![A-Za-z0-9])|remove_dir|remove_entry|removedirs|rimraf|passthru|proc_open|[oO]pen3)|(?<![A-Za-z0-9])(?<!platform\.)system(?![A-Za-z0-9])|(?<![A-Za-z0-9_])eval(?![A-Za-z0-9])|\bos\.execute\b|\bFunction[ \t]*\(|\bDeno\.(?:run|Command|remove)\b|\bBun\.\$|\bdo[ \t]+shell[ \t]+script\b|\brunIn(?:New|This)?Context\b|\bgetattr\b|__import__|\bimportlib\b(?!\.metadata\b)|\bentry_points\b|\bEntryPoint\b|__builtins__|__dict__|\bglobals[ \t]*\(|\bvars[ \t]*\(|\brequire[ \t]*\([ \t]*[^"'` \t)]|\bglobalThis\b|\bReflect\.|\bconstructor\b|\b(?:public_)?send[ \t]*\(|\bconst_get\b|\bcall_user_func/;
/** Perl/Ruby/PHP shell-outs: backticks, qx/%x, a piped open. */
const SHELL_OUT_SYNTAX = /`|(?<![A-Za-z0-9_])(?:qx|%x)[^A-Za-z0-9_ \t\n]|(?<![A-Za-z0-9_])open[ \t]*\(?[^;\n]*\|/;

export function codeRunsPrograms(code: string, exe: string): boolean {
  const src = String(code ?? "").replace(/["'`][ \t]*\+?[ \t]*["'`]/g, "");
  return CODE_RUNS_PROGRAM.test(src) || (["perl", "ruby", "php"].includes(interpreterFamily(exe)) && SHELL_OUT_SYNTAX.test(src));
}

/** Judge inline interpreter code: the eval rules, every quoted string in it
 * as a command, and unclassifiable when it can run a program (codeRunsPrograms). */
function judgeInlineCode(code: string, exe: string, push: (r: string) => void, depth: number): void {
  for (const r of authorizeEval(code, depth + 1).reasons) push(r);
  for (const r of inlineCodeReasons(code)) push(r);
  // Quoted strings inside interpreter code (os.system("..."), system '...').
  for (const m of code.matchAll(/(["'])((?:(?!\1)[^\\]|\\.)*)\1/g)) {
    for (const r of authorizeCommand(m[2], depth + 1).reasons) push(r);
  }
  if (codeRunsPrograms(code, exe)) push(LABEL_UNCLASSIFIABLE);
}

/** bodyOf(delim, strip): the here-document this segment feeds, or null when
 * the segment itself lies inside an earlier one (see authorizeCommand). */
type HeredocReader = (delim: string, strip: boolean) => string | null;

/** The value of option `names` in args (`-x V`, `--name=V`, `-name=V`, and
 * `-xV` for the names in `attach`), every occurrence. */
function optionValues(args: readonly string[], names: readonly string[], attach: readonly string[] = []): string[] {
  const out: string[] = [];
  for (let j = 0; j < args.length; j++) {
    const a = args[j];
    if (a === "--") break;
    for (const n of names) {
      if (a === n) { out.push(args[j + 1] ?? ""); j++; break; }
      if (a.startsWith(n + "=")) { out.push(a.slice(n.length + 1)); break; }
      if (attach.includes(n) && a.length > n.length && a.startsWith(n)) { out.push(a.slice(n.length)); break; }
    }
  }
  return out;
}

/** Programs whose own command language runs a shell command: sqlite3
 * .shell/.system, gdb shell/!, R system(), PowerShell -Command, Tcl from a
 * here-string, emacs --eval, ed !cmd, zip -TT, make --eval, LESSOPEN='|…'.
 * Unclassifiable; a visible shell command is judged as a command line too.
 * Mirrors brain.py _s_shelling_program_reasons. */
function shellingProgramReasons(exe: string, args: readonly string[], tokens: readonly string[], push: (r: string) => void,
  depth: number, piped: boolean, bodyOf?: HeredocReader): void {
  const judge = (cmd: string) => {
    push(LABEL_UNCLASSIFIABLE);
    for (const r of authorizeCommand(cmd, depth + 1).reasons) push(r);
  };
  if (tokens.some(t => /^(?:LESSOPEN|LESSCLOSE)=/.test(t))) push(LABEL_UNCLASSIFIABLE);
  const here = (): string[] => {
    const out: string[] = [];
    for (const [j, a] of args.entries()) {
      if (a === "<<<") out.push(args[j + 1] ?? "");
      else if (a.startsWith("<<<")) out.push(a.slice(3));
    }
    const hd = heredocDelimiter(args);
    const body = hd && bodyOf ? bodyOf(hd[0], hd[1]) : null;
    if (body !== null) out.push(body);
    return out;
  };
  const lines = (texts: readonly string[]) => texts.flatMap(t => t.split("\n"));
  if (exe === "sqlite3" || exe === "sqlite") {
    if (args.some(a => a === "-init" || a === "--init")) push(LABEL_UNCLASSIFIABLE);
    for (const l of lines([...args, ...here()])) {
      const m = /^[ \t]*\.(?:shell|system)(?![A-Za-z0-9_])[ \t]*(.*)$/s.exec(l);
      if (m) judge(m[1]);
    }
  } else if (exe === "gdb" || exe === "gdb-multiarch" || exe === "cgdb" || exe === "gdbtui") {
    if (optionValues(args, ["-x", "--x", "-command", "--command", "-ix", "--ix", "-init-command", "--init-command"]).length) push(LABEL_UNCLASSIFIABLE);
    const cmds = [...optionValues(args, ["-ex", "--ex", "-iex", "--iex", "-eval-command", "--eval-command",
      "-init-eval-command", "--init-eval-command"]), ...lines(here())];
    for (const c of cmds) {
      const m = /^[ \t]*(?:(?:shell|pipe)(?![A-Za-z0-9_-])|!|\|)[ \t]*(.*)$/s.exec(c);
      if (m) judge(m[1]);
      else if (/^[ \t]*(?:python|py|pi|python-interactive|guile|gu|source|define|eval|compile|jit-reader-load)(?![A-Za-z0-9_-])/.test(c)) push(LABEL_UNCLASSIFIABLE);
    }
  } else if (exe === "lldb") {
    if (optionValues(args, ["-s", "--source", "-S", "--source-before-file", "-x"]).length) push(LABEL_UNCLASSIFIABLE);
    for (const c of [...optionValues(args, ["-o", "--one-line", "-O", "--one-line-before-file", "-k", "--one-line-on-crash"]), ...lines(here())]) {
      if (/^[ \t]*(?:platform[ \t]+shell|shell|script|command[ \t]+script|command[ \t]+source)(?![A-Za-z0-9_-])/.test(c)) push(LABEL_UNCLASSIFIABLE);
    }
  } else if (exe === "rscript" || exe === "r") {
    for (const code of [...optionValues(args, ["-e", "--expr"], ["-e"]), ...here()]) {
      if (/\b(?:system2?|shell(?:\.exec)?|pipe|processx|callr|eval|parse|source|do\.call|match\.fun|get|dyn\.load|\.Call|\.External|Sys\.setenv)[ \t]*\(/.test(code)) push(LABEL_UNCLASSIFIABLE);
      for (const m of code.matchAll(/(["'])((?:(?!\1)[^\\]|\\.)*)\1/g)) for (const r of authorizeCommand(m[2], depth + 1).reasons) push(r);
    }
  } else if (/^(?:pwsh|powershell)(?:\.exe)?$/.test(exe)) {
    let k = args.findIndex(a => /^[-/](?:c|co|com|comm|comma|comman|command|e|ec|en|enc|enco|encod|encode|encoded|encodedc\w*)$/i.test(a) || a === "-");
    if (k >= 0 || here().length || piped) {
      push(LABEL_UNCLASSIFIABLE);
      if (k >= 0 && /^[-/]c/i.test(args[k])) for (const r of authorizeCommand(args.slice(k + 1).join(" "), depth + 1).reasons) push(r);
    }
  } else if (exe === "tclsh" || exe === "wish" || exe === "jimsh" || exe === "expect") {
    if (here().length) push(LABEL_UNCLASSIFIABLE);
  } else if (exe === "emacs" || exe === "xemacs" || exe === "emacsclient" || exe === "emacs-nox") {
    const evals = optionValues(args, ["--eval", "-eval", "--execute", "-execute", ...(exe === "emacsclient" ? ["-e"] : [])]);
    if (evals.length || optionValues(args, ["-l", "--load", "-load", "-f", "--funcall", "-funcall", "--script", "-script", "-x"]).length ||
      args.some(a => a === "-x" || a === "--script")) push(LABEL_UNCLASSIFIABLE);
    for (const code of evals) for (const m of code.matchAll(/"((?:[^"\\]|\\.)*)"/g)) for (const r of authorizeCommand(m[1], depth + 1).reasons) push(r);
  } else if (exe === "ed" || exe === "red") {
    if (piped) push(LABEL_UNCLASSIFIABLE);
    for (const l of lines(here())) {
      const m = /^(?:[0-9,.$;'a-z+-]*[ \t]*(?:w|r|e|W|E)?[ \t]*)!(.*)$/s.exec(l);
      if (m) judge(m[1]);
    }
  } else if (exe === "zip" || exe === "zipcloak" || exe === "zipnote") {
    for (const c of optionValues(args, ["-TT", "--unzip-command"], ["-TT"])) judge(c);
  } else if (exe === "make" || exe === "gmake" || exe === "remake") {
    if (optionValues(args, ["--eval", "-E"], ["-E"]).length) push(LABEL_UNCLASSIFIABLE);
  }
}

function segmentOpacity(tokens: string[], push: (r: string) => void, depth: number, piped = false,
  bodyOf?: HeredocReader): boolean {
  let opaque = false;
  let i = 0;
  while (i < tokens.length && /^[A-Za-z_][A-Za-z0-9_]*=/.test(tokens[i])) {
    if (LOADER_ENV.test(tokens[i])) opaque = true;
    i++;
  }
  // brain/unimatrix behind wrappers, xargs, parallel, python or a pty.
  if (invocationSelfGrant(tokens, i)) push(SELF_GRANT_LABEL);
  // Peel the same wrappers the argv classifier peels, to find the executable.
  for (;;) {
    if (tokens[i] === "$") { i++; continue; }
    const p = peelWrapper(tokens, i);
    if (!p) break;
    for (let k = i + 1; k < p.next; k++) if (LOADER_ENV.test(tokens[k])) opaque = true;
    // A command line the wrapper runs (su -c, env -S, flock -c…) is judged whole.
    if (p.inner !== null) for (const r of authorizeCommand(p.inner, depth + 1).reasons) push(r);
    i = p.next;
  }
  const exe = exeBase(tokens[i] ?? "").toLowerCase();
  const args = tokens.slice(i + 1);
  if (!exe) return opaque;
  if (tokens.some(t => t.includes("$"))) opaque = true; // variable / parameter expansion
  // The executable itself is a variable or substitution: nothing to classify.
  const head = tokens[i] ?? "";
  if (DYNAMIC_HEAD.test(head) || (GLOB_WORD.test(head) && i + 1 < tokens.length)) push(LABEL_UNCLASSIFIABLE);
  if (/^(?:awk|gawk|mawk|nawk)$/.test(exe) && args.some(a => /\bsystem\s*\(|\|\s*getline|\|\s*"|print[^;]*\|/.test(a))) {
    push(LABEL_UNCLASSIFIABLE);
    for (const a of args) for (const m of a.matchAll(/(["'])((?:(?!\1)[^\\]|\\.)*)\1/g)) for (const r of authorizeCommand(m[2], depth + 1).reasons) push(r);
  }
  if (exe === "source" || exe === ".") opaque = true; // runs a script file in this shell
  // stdin piped into ssh reaches the remote shell or command.
  if (exe === "ssh" && piped) push(LABEL_UNCLASSIFIABLE);
  // Tcl read from stdin (echo 'spawn …' | expect).
  if ((exe === "expect" || exe === "tclsh") && piped) push(LABEL_UNCLASSIFIABLE);
  // expect -c runs Tcl (spawn/exec/system) that is not read here.
  if (exe === "expect" && args.some(a => /^-[A-Za-z]*c/.test(a))) push(LABEL_UNCLASSIFIABLE);
  // Code read from a process substitution is built at run time.
  if ((exe === "source" || exe === "." || SHELLS.has(exe)) && args.some(a => a.startsWith("<("))) push(LABEL_UNCLASSIFIABLE);
  if (SHELLS.has(exe)) {
    const ci = args.findIndex(a => SHELL_C_FLAG.test(a));
    const inner = ci >= 0 ? shellCommandOperand(args, ci) : undefined;
    if (inner) for (const r of authorizeCommand(inner, depth + 1).reasons) push(r);
  }
  if (exe === "eval") for (const r of authorizeCommand(args.join(" "), depth + 1).reasons) push(r);
  shellingProgramReasons(exe, args, tokens, push, depth, piped, bodyOf);
  if (exe === "find") {
    if (args.includes("-delete")) push(LABEL_REMOVAL);
    for (let j = 0; j < args.length; j++) {
      if (["-exec", "-execdir", "-ok", "-okdir"].includes(args[j])) {
        const rest: string[] = [];
        let k = j + 1;
        for (; k < args.length && args[k] !== ";" && args[k] !== "\\;" && args[k] !== "+"; k++) rest.push(args[k]);
        if (rest.length && ["rm", "unlink", "rimraf"].includes(exeBase(rest[0]).toLowerCase())) push(LABEL_REMOVAL);
        for (const r of authorizeCommand(rest.join(" "), depth + 1).reasons) push(r);
        opaque = true;
        // An -exec among those words belongs to that command (judged in the
        // call above), not to this find: linear, not one call per -exec.
        j = k;
      }
    }
  }
  if (exe === "git" && args.some((a, j) => (a === "-c" && args[j + 1]) || a.startsWith("--config-env") || a.startsWith("--exec-path"))) opaque = true;
  if (exe === "git" || exe === "hub") {
    const subIdx = operandIndices(args, GIT_VALUE_OPTS)[0] ?? -1;
    if (subIdx >= 0) for (const [cmd] of gitCommandValues(args[subIdx], args.slice(subIdx + 1))) {
      for (const r of authorizeCommand(cmd, depth + 1).reasons) push(r);
    }
  }
  if (INTERPRETERS.has(exe) || /^python3\.\d+$/.test(exe)) {
    // Inline code: -c/-e/-r…, a here-string, or a here-document (its lines
    // are the program: `python3 - <<'X'`, `node <<EOF`).
    const codes = interpreterCodes(exe, args);
    const hd = heredocDelimiter(args);
    const body = hd && bodyOf ? bodyOf(hd[0], hd[1]) : null;
    if (body !== null) codes.push(body);
    for (const code of codes) {
      judgeInlineCode(code, exe, push, depth);
      opaque = true;
    }
  }
  // A shell's here-string is a command line (`bash <<< 'git push'`).
  if (SHELLS.has(exe)) for (const [j, a] of args.entries()) {
    const code = a === "<<<" ? args[j + 1] : a.startsWith("<<<") ? a.slice(3) : undefined;
    if (code !== undefined) for (const r of authorizeCommand(code, depth + 1).reasons) push(r);
  }
  if (SHELLS.has(exe) && !args.some(a => SHELL_C_FLAG.test(a)) && args.some(a => !a.startsWith("-"))) opaque = true; // runs a script file
  if (Object.hasOwn(SAFE_READ_ONLY_CMDS, exe) && hasDangerousReadOnlyCmdFlag(exe, args)) opaque = true;
  return opaque;
}

const RECURSIVE_DELETE_API = /(?<![\w.$:>])unlink\b|\bshutil\.rmtree\b|\brmtree\s*\(|\b(?:rm|rmdir)(?:Sync)?\s*\([^)]*recursive|\brimraf\b|\bremove_tree\b|\bFileUtils\.(?:rm_r|rm_rf|remove_dir|remove_entry)\b|\bDeno\.remove\s*\([^)]*recursive/;
const SPAWN_API = /\bos\.(?:system|popen|exec\w*|spawn\w*|posix_spawn\w*)\s*\(|\bsubprocess\b|\bpty\.spawn\b|\bchild_process\b|\bBun\.(?:spawn|spawnSync|\$)|\bDeno\.(?:run|Command)\b|\b(?:system|exec|qx|popen|spawn|execSync|spawnSync|execFile|execFileSync)\s*\(|`/;
const NONLITERAL_ARG = /(?:\bos\.(?:system|popen|exec\w*|spawn\w*)|\bsubprocess\.\w+|\bpty\.spawn|\bBun\.spawn(?:Sync)?|\bDeno\.run|\bDeno\.Command|\bsystem|\bexec(?:Sync|File(?:Sync)?)?|\bspawn(?:Sync)?|\bpopen)\s*\(\s*\[?\s*(?![\s"'`\]{]|f["'])|["']\s*\+|\+\s*["']|\bf["']|%\s*[(\w]|\.format\s*\(|\$\{|\bjoin\s*\(|\bchr\s*\(|\bbase64\b|\bdecode\s*\(|\bfromCharCode\b|\batob\s*\(|\breversed?\s*\(|\[\s*::\s*-1\s*\]/;

/** Interpreter one-liners: recursive-deletion APIs are removals; a process
 * spawn whose command is built at run time cannot be classified. */
export function inlineCodeReasons(code: string): string[] {
  const out: string[] = [];
  const src = String(code ?? "");
  if (RECURSIVE_DELETE_API.test(src)) out.push(LABEL_REMOVAL);
  if (SPAWN_API.test(src) && NONLITERAL_ARG.test(src)) out.push(LABEL_UNCLASSIFIABLE);
  return out;
}

/** Longest command (UTF-8 bytes) the classifier reads. A longer one is
 * unclassifiable outright: its verdict is never empty, the linear self-grant
 * check still runs on it (so length cannot hide mission control) and nothing
 * else does, so no input blocks the host for long. Mirrors brain.py. */
export const MAX_CLASSIFIED_BYTES = 64 * 1024;

/** The UTF-8 length of `s` exceeds MAX_CLASSIFIED_BYTES. */
function overClassifierCap(s: string): boolean {
  if (s.length > MAX_CLASSIFIED_BYTES) return true; // UTF-8 bytes >= UTF-16 units
  if (s.length * 3 <= MAX_CLASSIFIED_BYTES) return false; // <= 3 bytes a unit
  return new TextEncoder().encode(s).length > MAX_CLASSIFIED_BYTES;
}

/** The verdict on a command or code too long to read. */
function overCapVerdict(s: string): CommandVerdict {
  const reasons = [LABEL_UNCLASSIFIABLE];
  if (selfGrant(s)) reasons.push(SELF_GRANT_LABEL);
  return { reasons };
}

/** AUTHORITATIVE verdict for a bash command at the tool-execution boundary. */
export function authorizeCommand(raw: string, depth = 0): CommandVerdict {
  const s = String(raw ?? "");
  if (overClassifierCap(s)) return overCapVerdict(s);
  const simple = parseSimpleShellCommand(s);
  if (simple && isSafeReadOnlyCommand(simple)) return { reasons: [] };
  const reasons = [...classifyCommand(s).reasons];
  const push = (r: string) => {
    if (!reasons.includes(r)) reasons.push(r);
  };
  if (selfGrant(withoutMessages(s))) push(SELF_GRANT_LABEL);
  // Judged both as written and as the shell joins its continuation lines.
  const joined = joinContinuations(s);
  if (joined !== null) for (const r of authorizeCommand(joined, depth).reasons) push(r);
  if (depth > 3) {
    for (const [re, label] of OPAQUE_FALLBACK_RULES) if (re.test(s)) push(label);
    // Code nested deeper than is read here (shells in shells in
    // substitutions…): what it builds at run time is not seen (fail closed).
    if (s.trim()) push(LABEL_UNCLASSIFIABLE);
    return { reasons };
  }
  if (BLOCK_DEV_ARG.test(s)) push(LABEL_PRIVILEGED); // reads of raw disks are privileged too
  let opaque = PIPE_INTO_INTERPRETER.test(s);
  // Code piped into an interpreter (curl ... | bash, base64 -d | sh) is never
  // classifiable: it always needs a human, regardless of keywords.
  if (STDIN_CODE_RE.test(s)) push("opaque code execution (piped into an interpreter)");
  const subs = commandSubstitutions(s);
  if (subs.length > 0) opaque = true;
  for (const inner of subs) for (const r of authorizeCommand(inner, depth + 1).reasons) push(r);
  const ops: string[] = [];
  const segments = splitSegments(s, ops);
  let gitEnv = false;
  // Where each segment ends in s (segments and operators spell s exactly),
  // and how far here-documents already read reach: a segment inside one is
  // data, not the start of another (so the work stays linear).
  let pos = 0;
  let consumed = 0;
  segments.forEach((segment, k) => {
    pos += ops[k].length;
    const start = pos;
    pos += segment.length;
    const end = pos;
    const bodyOf: HeredocReader = (delim, strip) => {
      if (start < consumed) return null;
      const [text, stop] = heredocBody(s, end, delim, strip);
      consumed = stop;
      return text;
    };
    const tokens = normalizeSegment(tokenizeCommand(segment.trim()));
    if (segmentOpacity(tokens, push, depth, ops[k] === "|", bodyOf)) opaque = true;
    // export GIT_SSH_COMMAND=… / GIT_CONFIG_COUNT=1; git fetch: config set
    // in one command for the git of another.
    if (tokens.some(t => GIT_EXEC_ENV.test(t))) gitEnv = true;
  });
  if (gitEnv && segments.length > 1 && /(?:^|[^\w.-])git(?![\w.-])/.test(s)) push(LABEL_UNCLASSIFIABLE);
  if (opaque) for (const [re, label] of OPAQUE_FALLBACK_RULES) if (re.test(s)) push(label);
  return { reasons };
}

/** A command as compared with the one a human approved: line endings made
 * \n, runs of spaces and tabs collapsed. Mirrors brain.py
 * sentinel_normalize_command. */
export function normalizeApprovedCommand(command: string): string {
  // Quote-aware, mirroring brain.py sentinel_normalize_command exactly:
  // whitespace runs collapse only OUTSIDE single/double quotes; inside
  // quotes it is part of the argument and preserved verbatim. Digests
  // recorded before this change used global collapsing and will no
  // longer match (fail-closed: the human approves again).
  const s = String(command ?? "").replace(/\r\n?/g, "\n");
  let out = "", inSingle = false, inDouble = false, pending = false;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (inSingle) {
      out += c;
      if (c === "'") inSingle = false;
      continue;
    }
    if (inDouble) {
      out += c;
      if (c === "\\" && i + 1 < s.length) { out += s[++i]; continue; }
      if (c === '"') inDouble = false;
      continue;
    }
    if (c === " " || c === "\t") { pending = true; continue; }
    if (c === "\n") { pending = false; out += "\n"; continue; }
    if (pending && out && out[out.length - 1] !== "\n") out += " ";
    pending = false;
    out += c;
    if (c === "'") inSingle = true;
    else if (c === '"') inDouble = true;
    else if (c === "\\" && i + 1 < s.length) out += s[++i];
  }
  return out.replace(/^[ \n]+|[ \n]+$/g, "");
}

/** AUTHORITATIVE verdict for eval JS at the tool-execution boundary. */
export function authorizeEval(code: string, depth = 0): CommandVerdict {
  const src = String(code ?? "");
  if (overClassifierCap(src)) return overCapVerdict(src);
  const reasons = [...classifyEval(src).reasons];
  const push = (r: string) => {
    if (!reasons.includes(r)) reasons.push(r);
  };
  if (selfGrant(src)) push(SELF_GRANT_LABEL);
  if (depth <= 3) for (const cmd of extractEvalCommands(src)) for (const r of authorizeCommand(cmd, depth + 1).reasons) push(r);
  // Exec primitives fed a non-literal command (variable, interpolated
  // template) cannot be classified: fall back to the conservative rules.
  const nonLiteralExec =
    /\b(?:execSync|exec|execFile|execFileSync|spawn|spawnSync|sh|system|popen|Bun\.spawn|Bun\.spawnSync|Deno\.run|Deno\.Command)\s*\(\s*(?![\s"'`])/.test(src) ||
    /(?:\bsh|\$)`[^`]*\$\{/.test(src) ||
    /\b(?:new\s+Function|Function\s*\(|eval\s*\(|require\s*\(\s*["']child_process["']\s*\)\s*\[)/.test(src);
  if (nonLiteralExec) for (const [re, label] of OPAQUE_FALLBACK_RULES) if (re.test(src)) push(label);
  for (const r of inlineCodeReasons(src)) push(r);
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

// ---------- One contained executor for drone commands ----------
// Every drone shell command, in every interface, runs through
// `bin/borg-sandbox` (harness/sandbox.py): `unimatrix drone` calls it in
// process; OMP drones must send their bash as exactly
// `<borg-sandbox> -c '<command>'`, which the extension checks before the
// command runs. The single-quoted form makes the whole command one argument
// to the sandbox (a single-quoted shell word cannot contain a quote), so
// nothing can run outside it, and the inner command is what Sentinel
// authorizes.

function shellQuote(s: string): string {
  return /^[A-Za-z0-9_./:@%+=-]+$/.test(s) ? s : `'${s.replace(/'/g, `'\\''`)}'`;
}

/** The exact form an OMP drone must use for a shell command. */
export function containedForm(sandboxBin: string, inner = "<command>"): string {
  return `${shellQuote(sandboxBin)} -c '${inner}'`;
}

/** The inner command when `command` is exactly the contained form, else null. */
export function containedInner(command: string, sandboxBin: string): string | null {
  const s = String(command ?? "").trim();
  for (const head of new Set([shellQuote(sandboxBin), sandboxBin])) {
    const prefix = `${head} -c '`;
    if (!s.startsWith(prefix) || !s.endsWith("'") || s.length < prefix.length + 1) continue;
    const inner = s.slice(prefix.length, -1);
    if (inner.includes("'")) return null; // the quote would end the argument early
    return inner;
  }
  return null;
}

export const LABEL_UNCONTAINED = "uncontained execution (drone command outside the sandbox)";

/** How the drone boundary treats an OMP tool call. Names are compared
 * lower-cased; anything that can run code and is not `bash` is refused,
 * whatever it is called, so a new or renamed host tool fails closed. */
export type DroneToolClass = "bash" | "eval" | "exec" | "write" | "other";

const DRONE_WRITE_TOOLS = new Set(["write", "edit", "multiedit", "multi_edit", "apply_patch", "notebook_edit",
  "notebookedit", "ast_edit", "notebook", "create_file", "str_replace", "str_replace_editor"]);
const DRONE_EXEC_TOOLS = new Set(["python", "ipython", "ssh", "shell", "sh", "exec", "terminal", "repl", "js",
  "javascript", "node", "run", "run_command", "jupyter", "kernel"]);
const EXEC_NAME = /(^|[_-])(exec|execute|shell|bash|python|ssh|eval|repl|terminal|script|cmd|command|spawn|process|run|kernel)([_-]|$)/;
const WRITE_NAME = /(write|edit|patch|rename|move|delete|remove|mkdir|create|save|replace|apply|upload|download|copy)|(^|[_-])(mv|rm|cp)([_-]|$)/;
const WRITE_FLAG = /^(rewrite|replace|replacement|apply|write|fix|in_?place)$/i;
const ACTION_RUN = /^(eval|evaluate|execute|exec|run|script|javascript|js)/i;
const PATH_KEY = /^(path|paths|file|files|file_?path|filepath|filename|notebook_?path|target|target_?path|destination|dest|dir|directory|cwd|workdir|working_?dir(ectory)?|uri|old_?path|new_?path|rename|source|src|output|output_?path|out_?file|out)$/i;
const CODE_KEY = /^(command|commands|cmd|code|script|source_?code|cell|cells|program|argv|args|exec|shell)$/i;
const URL_KEY = /^(url|uri|href|link)$/i;
/** Keys that name where a tool puts its output: always checked as writes. */
const WRITE_KEY = /^(output|output_?path|out_?file|out|destination|dest|to|target|target_?path|target_?file|new_?path|rename)$/i;
const GLOB_KEY = /^(glob|globs|include|exclude|pattern)$/i;
const NOTEBOOK_RUN = /exec|run|kernel|evaluate/i;

export function classifyDroneTool(toolName: string, input: Record<string, unknown>): DroneToolClass {
  const n = String(toolName ?? "").toLowerCase();
  if (n === "bash") return "bash";
  if (n === "eval") return "eval";
  if (DRONE_EXEC_TOOLS.has(n) || EXEC_NAME.test(n)) return "exec";
  // Language servers and their diagnostics run the project's own code (build
  // scripts, node_modules/.bin) on the host, outside the sandbox.
  if (n === "lsp") return "exec";
  const action = [input.action, input.op, input.operation, input.mode, input.method].find(v => typeof v === "string") as string | undefined;
  if (action && ACTION_RUN.test(action)) return "exec";
  if (n.startsWith("notebook") || n === "jupyter") {
    const action = [input.action, input.op, input.mode, input.operation].find(v => typeof v === "string") as string | undefined;
    if ((action && NOTEBOOK_RUN.test(action)) || input.execute === true || input.run === true) return "exec";
  }
  // Task lists and plans are the agent's own notes, not files.
  if (/^todo/.test(n) || n === "plan" || n === "update_plan") return "other";
  if (DRONE_WRITE_TOOLS.has(n) || WRITE_NAME.test(n)) return "write";
  for (const [k, v] of Object.entries(input ?? {})) if (WRITE_FLAG.test(k) && v !== undefined && v !== null && v !== false && v !== "") return "write";
  // A tool we do not know that carries code or a program to run is a command runner.
  const carriesCode = (o: unknown, depth: number): boolean => {
    if (depth > 8 || !o || typeof o !== "object") return false;
    for (const [k, v] of Object.entries(o as Record<string, unknown>)) {
      if (CODE_KEY.test(k) && ((typeof v === "string" && v.trim()) || (Array.isArray(v) && v.length > 0))) return true;
      if (v && typeof v === "object" && carriesCode(v, depth + 1)) return true;
    }
    return false;
  };
  if (carriesCode(input, 0)) return "exec";
  return "other";
}

/** Every path-like string in a tool's input (nested edits included). */
export function dronePathArgs(input: unknown, depth = 0): string[] {
  const out: string[] = [];
  if (depth > 8 || input === null || typeof input !== "object") return out;
  for (const [k, v] of Object.entries(input as Record<string, unknown>)) {
    if (PATH_KEY.test(k)) {
      if (typeof v === "string") out.push(v);
      else if (Array.isArray(v)) for (const x of v) if (typeof x === "string") out.push(x);
    } else if (URL_KEY.test(k) && typeof v === "string" && /^file:/i.test(v)) {
      out.push(v); // a file: URL in a fetch-like tool is a local path
    } else if (GLOB_KEY.test(k) && typeof v === "string" && /^[\/~]|^(\.\.\/)/.test(v)) {
      out.push(v.split(/[*?[{]/)[0] || "/"); // such a glob reads from its fixed prefix
    } else if (WRITE_KEY.test(k) && typeof v === "string") {
      out.push(v);
    }
    if (v && typeof v === "object") {
      if (Array.isArray(v)) for (const x of v) out.push(...dronePathArgs(x, depth + 1));
      else out.push(...dronePathArgs(v, depth + 1));
    }
  }
  return out;
}

/** Paths a tool will write to whatever its class: its output keys. */
export function droneWritePathArgs(input: unknown, depth = 0): string[] {
  const out: string[] = [];
  if (depth > 8 || input === null || typeof input !== "object") return out;
  for (const [k, v] of Object.entries(input as Record<string, unknown>)) {
    if (WRITE_KEY.test(k) && typeof v === "string") out.push(v);
    if (v && typeof v === "object") {
      if (Array.isArray(v)) for (const x of v) out.push(...droneWritePathArgs(x, depth + 1));
      else out.push(...droneWritePathArgs(v, depth + 1));
    }
  }
  return out;
}

const PATH_BREAK = /[;,\s:?!#@|=<>()[\]{}"'`]/;

/** Every fragment of a path argument the host could take for a path of its
 * own: tools split lists, unwrap `[path#TAG]`, strip selectors (`a.db:table`,
 * `x:10-20`), expand braces. Rather than follow each syntax, whatever lies
 * between two such characters is a candidate. Null: too many to check. */
export function dronePathCandidates(path: string): string[] | null {
  let forms = [path];
  for (let i = 0; forms.some(f => /\{[^{}]*\}/.test(f)); i++) {
    if (i > 8) return null;
    forms = forms.flatMap(f => {
      const m = /\{([^{}]*)\}/.exec(f);
      return m ? m[1].split(",").map(x => f.slice(0, m.index) + x + f.slice(m.index + m[0].length)) : [f];
    });
    if (forms.length > 64) return null;
  }
  const out = new Set<string>([path]);
  // The unexpanded form too: a host may split on the comma without expanding.
  for (const f of new Set([path, ...forms])) {
    const cuts = [-1];
    for (let i = 0; i < f.length; i++) if (PATH_BREAK.test(f[i])) cuts.push(i);
    cuts.push(f.length);
    if (cuts.length > 40) return null;
    for (let i = 0; i < cuts.length; i++) for (let j = i + 1; j < cuts.length; j++) {
      const piece = f.slice(cuts[i] + 1, cuts[j]);
      // What follows a closing bracket continues that name: `[slug]/page.tsx`,
      // `(auth)/page.tsx`, `{a,b}/x.ts` (its expansions are checked whole).
      if (!piece || (piece.startsWith("/") && /[\])}]/.test(f[cuts[i]] ?? ""))) continue;
      if (piece === ".." && f[cuts[i]] === "(" && f[cuts[j]] === ")") continue; // `(..)photo`, a route name
      out.add(piece);
    }
  }
  return [...out];
}

/** The directory a glob starts from; the path itself when it is none. */
export function droneGlobBase(path: string): string {
  const at = path.search(/[*?[{]/);
  return at < 0 ? path : path.slice(0, path.lastIndexOf("/", at) + 1) || ".";
}

/** A path the host may expand in ways the boundary cannot see. */
export function droneOpaquePath(p: string): string | null {
  if (p.startsWith("~")) return "use a plain path, not ~";
  // One slash is enough: hosts take `vault:/x` for `vault://x`.
  if (/[a-z][a-z0-9+.-]*:\//i.test(p) || /^file:/i.test(p)) return "use a plain path, not a URL";
  // Hosts may read these as a plain space, which is another name.
  if (/[\u0085\u00a0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u3000\ufeff]/.test(p)) return "use plain spaces in paths";
  if (/\\|\$\{|\$[A-Z_]{2,}/.test(p)) return "use a plain path without escapes or variables";
  if (p.includes("\0")) return "path must not contain NUL";
  return null;
}

/** Does this parsed policy require the approval broker? Only a literal false
 * (or, in the operator's settings, leaving it out) switches it off: a
 * misspelt value must not disable it silently. Mirrors brain.py
 * _approval_broker_required. */
export function brokerPolicyRequires(raw: unknown, source: "root" | "settings"): boolean {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return true;
  const v = (raw as Record<string, unknown>).requireApprovalBroker;
  return v === undefined ? source === "root" : v !== false;
}

/** Workspaces that would open everything the operator has to a drone's file
 * tools; the sandboxed shell refuses them too (install_refusal in
 * harness/sandbox.py). Both paths already resolved. */
export function droneWorkspaceRefusal(cwd: string, home: string): string | null {
  return cwd === "/" || home === cwd || home.startsWith(`${cwd}/`)
    ? `the workspace ${cwd} is or contains your home directory; give drones a project directory`
    : null;
}

/** UTF-8 or an exception, never replacement characters; a byte order mark
 * stays and fails to parse, as in brain.py _read_policy_json. */
export function strictUtf8(bytes: Uint8Array): string {
  return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
}

/** Why a drone may not read `path` (null when it may): the operator's home
 * outside the workspace, process environments, and the Collective's own
 * store, index and vault are as invisible to the file tools as they are to
 * the sandboxed shell, inside the workspace too. `search`: the tool walks
 * down from `path`. */
export function droneReadRefusal(path: string, cwd: string, hiddenRoots: readonly string[], search = false): string | null {
  const norm = (p: string) => {
    const parts: string[] = [];
    for (const seg of p.split("/")) {
      if (!seg || seg === ".") continue;
      if (seg === "..") parts.pop();
      else parts.push(seg);
    }
    return "/" + parts.join("/");
  };
  const root = norm(cwd);
  const abs = norm(path.startsWith("/") ? path : `${root}/${path}`);
  if (abs === root || abs.startsWith(root === "/" ? "/" : `${root}/`)) {
    for (const h of hiddenRoots.map(norm)) {
      if (h === root || !h.startsWith(root === "/" ? "/" : `${root}/`)) continue; // only those below the workspace
      if (abs === h || abs.startsWith(`${h}/`)) return `drones cannot read ${h}`;
      if (search && h.startsWith(abs === "/" ? "/" : `${abs}/`)) return `a search from ${abs} would enter ${h}: name the directories to search`;
    }
    return null;
  }
  const under = (p: string) => abs === p || abs.startsWith(`${p}/`);
  if (under("/proc") || under("/sys") || under("/dev")) return "process and device information is not readable by drones";
  // What the sandboxed shell cannot see either: shared temp and runtime
  // directories (other missions' prompt files, agent sockets) and every
  // user's home directory.
  for (const p of ["/tmp", "/var/tmp", "/dev/shm", "/run/user", "/home", "/root", "/Users"]) {
    if (under(p)) return `drones cannot read ${p} outside the workspace`;
  }
  // A search from a directory above those would walk into them.
  if (["/", "/var", "/run"].includes(abs) || hiddenRoots.some(h => norm(h).startsWith(`${abs}/`))) {
    return `drones cannot search all of ${abs}`;
  }
  for (const h of hiddenRoots) {
    const p = norm(h);
    if (abs === p || abs.startsWith(`${p}/`)) return `drones cannot read ${p} outside the workspace`;
  }
  return null;
}

/** Why a drone may not write `path` (null when it may). Writes stay inside
 * the drone's workspace and never touch git control files or the
 * Collective's own store, index or vault. */
export function droneWriteRefusal(path: string, cwd: string, protectedRoots: readonly string[]): string | null {
  const norm = (p: string) => {
    const parts: string[] = [];
    for (const seg of p.split("/")) {
      if (!seg || seg === ".") continue;
      if (seg === "..") parts.pop();
      else parts.push(seg);
    }
    return "/" + parts.join("/");
  };
  if (typeof path !== "string" || !path || path.includes("\0")) return "path must be a non-empty string";
  const root = norm(cwd);
  const abs = norm(path.startsWith("/") ? path : `${root}/${path}`);
  if (abs !== root && !abs.startsWith(`${root}/`)) return `drone writes stay inside the workspace (${path})`;
  const rel = abs.slice(root.length + 1).toLowerCase();
  if (/(^|\/)\.git(\/|$)/.test(rel)) return "git control files are changed only through git";
  for (const pr of protectedRoots) {
    const p = norm(pr);
    if (abs === p || abs.startsWith(`${p}/`)) return "the Collective's store, index and vault are changed only through brain";
  }
  return null;
}
