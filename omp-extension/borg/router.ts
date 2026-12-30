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

const GIT_PREFIX = String.raw`\bgit(?:\s+(?:-[Cc]\s+\S+|--git-dir(?:=\S+|\s+\S+)|--work-tree(?:=\S+|\s+\S+)|--no-pager))*`;

const APPROVAL_RULES: readonly [RegExp, string][] = [
  [new RegExp(`${GIT_PREFIX}\\s+push\\b`, "i"), "remote git push"],
  [new RegExp(`${GIT_PREFIX}\\s+merge\\b|\\bmerge\\s+(?:pr|branch|to\\s+main|into\\s+main)\\b`, "i"), "branch merge"],
  [
    new RegExp(
      `${GIT_PREFIX}\\s+(?:reset\\s+--hard\\b|checkout\\s+--(?=\\s|$|ours\\b|theirs\\b|pathspec-from-file\\b)|clean\\s+-[a-z]*f|branch\\s+-D\\b|stash\\s+(?:drop|clear)\\b|restore\\b)`,
      "i",
    ),
    "destructive git reset/clean/discard",
  ],
  [/\bforce[- ]push\b|(?<!\S)--force(?:-with-lease)?(?!\S)|(?<!\S)-f(?!\S)(?=.*\bpush\b)/i, "force push / history rewrite"],
  [/\bgh\s+(?:pr|issue|release)\s+(?:create|merge|close|comment|delete|upload|edit)\b|\bpublish\b|\bdeploy\b|\brelease\b/i, "remote publication / deployment"],
  [
    /\brm\b[^;|&]*(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|(?<!\S)-r(?!\S)[^;|&]*(?<!\S)-f(?!\S)|(?<!\S)-f(?!\S)[^;|&]*(?<!\S)-r(?!\S))|\bshred\b|\bwipefs\b|\bmkfs\b/i,
    "destructive file/disk removal",
  ],
  [
    /\bsudo\b|\bdd\b[^;|&]*\b(?:if|of)=|\bflash(?:ing)?\b|(?:(?<!\S)|-[a-zA-Z]+)\/dev\/(?:sd|nvme|mmcblk|vd|hd|loop|disk)/i,
    "privileged or block-device write",
  ],
  [/\bdelete\s+(?:branch|vault|backup|repo)\b|\bdrop\s+(?:table|database)\b/i, "destructive delete/drop"],
];

const READ_RELEASE_PROSE =
  /^(?:please +)?(?:read|review|summari[sz]e|inspect|explain|check|list|search(?: +the +vault +for)?) +(?:the +)?(?:upstream +)?release +(?:notes|metadata|history)\b(?: +at +https:\/\/[\w.-]+\/release-notes\/[\w./-]+)?/i;

const EXPLICIT_REMOTE_ACTION =
  /\bgh\s+(?:pr|issue|release)\s+(?:create|merge|close|comment|delete|upload|edit)\b|\bpublish\b|\bdeploy\b|\b(?:cut|create|ship|push|tag|draft|delete|remove|upload|edit)\s+(?:(?:a|the|new|this|that|our|next|final)\s+)*release\b/i;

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
  if (hasDangerousGitSubFlag(rest)) return false;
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

/**
 * Detect whether a task/goal/command involves actions that require explicit human approval.
 * When `ctx` specifies the actual operation (bash command, read-only subagent brief, etc.),
 * classifies by operation + target + effect rather than bare prose keywords, without weakening
 * genuine safeguards for external writes, destructive git/disk actions, or chained shell commands.
 */
export function checkApprovalGate(text: string, ctx?: ApprovalContext): ApprovalGate {
  const input = String(text ?? "");

  // 1. Single simple read-only or local Collective vault CLI bash commands:
  //    provably free of chaining, redirection, pipes, and command substitution.
  if (ctx?.kind === "command") {
    const argv = parseSimpleShellCommand(input);
    if (argv && isSafeReadOnlyCommand(argv)) {
      return { requiresApproval: false, reasons: [] };
    }
  }

  let reasons: string[] = [];
  for (const [re, label] of APPROVAL_RULES) {
    if (re.test(input)) reasons.push(label);
  }

  if (reasons.length === 0) {
    return { requiresApproval: false, reasons: [] };
  }

  // 2. Narrow read-only release-prose disambiguation (for non-eval prose/goals/subagents).
  if (
    ctx?.kind !== "eval" &&
    reasons.length === 1 &&
    reasons[0] === "remote publication / deployment" &&
    !/[;|&$`<>\\\n\r]/.test(input)
  ) {
    const m = READ_RELEASE_PROSE.exec(input);
    if (m) {
      const rest = input.slice(m[0].length);
      if (!APPROVAL_RULES.some(([re]) => re.test(rest))) {
        reasons = [];
      }
    }
  }

  // 3. Read-only subagent briefs (scout/reviewer/security-reviewer/second-opinion/analyst):
  //    descriptive mentions of upstream release metadata/notes/URLs/checksums do not trigger
  //    remote-publication gates unless an explicit publish/deploy/release mutation is requested.
  //    All destructive/git/privileged rules and subagent bash/eval tool_call gates stay intact.
  if (
    ctx?.kind === "subagent" &&
    reasons.length === 1 &&
    reasons[0] === "remote publication / deployment"
  ) {
    const isReadOnlyAgent =
      (ctx.agent !== undefined && Object.hasOwn(READ_ONLY_SUBAGENTS, ctx.agent.toLowerCase())) ||
      (ctx.role !== undefined && Object.hasOwn(READ_ONLY_ROLES, ctx.role));
    if (isReadOnlyAgent && !EXPLICIT_REMOTE_ACTION.test(input)) {
      reasons = [];
    }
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
};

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
