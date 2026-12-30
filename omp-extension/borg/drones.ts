// Drones (/drones) — Borg swarm orchestration, OpenCode Go-first routing, concurrency, budgets,
// incremental waves, Collective checkpoint recovery, independent review gates, and human approval barriers.
//
// Non-interference invariant:
//   `before_subagent_spawn` returns `undefined` unless a `/drones` swarm is explicitly active on this
//   branch, so existing qualified `omp-hybrid` and `omp-go` routers remain untouched during normal sessions.
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import {
  DEFAULT_MAX_CONCURRENCY,
  DEFAULT_MAX_DISPATCHES,
  DEFAULT_MAX_FAILURES,
  DEFAULT_MAX_WAVES,
  bare,
  checkApprovalGate,
  clampConcurrency,
  effectivePolicy,
  noteWriterModel,
  quotaMode,
  resolveRole,
  routeDrone,
  validateWave,
  type DroneRole,
  type SwarmPolicy,
  type WaveTask,
} from "./router.ts";
import {
  SWARM_TYPE,
  branchOf,
  cwdOf,
  isMain,
  modelOf,
  notify,
  optionalApi,
  presetOf,
  rec,
  sanitizeSingleLine,
  sessionKey,
  tokenizeArgs,
  type SessionState,
} from "./types.ts";

const USAGE_MAX_AGE_MS = 2 * 60_000;
const COOLDOWN_MS = 15 * 60_000;
const TASK_TEXT_TTL_MS = 10 * 60_000;
const MAX_PENDING_TASKS = 200;
const EDIT_TOOLS: Record<string, true> = { edit: true, write: true, ast_edit: true };
const VALID_POLICIES: Record<string, true> = { "go-first": true, "strict-go": true, hybrid: true };
const TERMINAL_OK: Record<string, true> = { completed: true, done: true, success: true, succeeded: true };
const TERMINAL_FAIL: Record<string, true> = { failed: true, error: true, errored: true, aborted: true, cancelled: true, canceled: true, killed: true, timed_out: true, timeout: true };
const PROC_KILL_RE = /^proc:\/\/([^/]+)\/kill$/;

type PendingTaskMeta = {
  sessionKey: string;
  text: string;
  name: string;
  agent: string;
  at: number;
};

type InFlightDrone = {
  slotId: string;
  parentToolCallId: string;
  itemIndex: number;
  agent: string;
  role: DroneRole;
  requestedName: string;
  jobId: string;
  waveTaskId: string | null;
  model: string;
  startedAt: number;
};

export type SwarmWave = {
  index: number;
  name: string;
  tasks: WaveTask[];
};

export type SwarmState = {
  id: string;
  goal: string;
  cwd: string;
  active: boolean;
  halted?: boolean;
  haltReason?: string | null;
  policy: SwarmPolicy;
  maxConcurrency: number;
  maxDispatches: number;
  maxFailures: number;
  dispatchesUsed: number;
  failures: number;
  currentWave: number;
  waves: SwarmWave[];
  objective: string | null;
  lastCheckpoint: string | null;
  updatedAt: string;
};

export type DronesDeps = {
  stateFor: (ctx: unknown) => SessionState;
  checkpointViaCli: (ctx: unknown, objective: string, summary: string, source?: string) => Promise<{ ok: boolean; detail: string }>;
};

export type DronesController = {
  restoreSwarm: (ctx: unknown) => SwarmState | null;
  rebindSwarm: (ctx: unknown) => SwarmState | null;
  reconcile: (ctx: unknown) => void;
  compactionSummary: (ctx: unknown) => string | null;
  clearSession: (key: string) => void;
};

type UsagePayload = {
  reports?: {
    limits?: {
      id?: string;
      status?: string;
      amount?: { usedFraction?: number };
      window?: { resetsAt?: number | string };
    }[];
  }[];
};

function defaultWaves(goal: string, maxConcurrency = DEFAULT_MAX_CONCURRENCY): SwarmWave[] {
  const cap = clampConcurrency(maxConcurrency);
  const gate = checkApprovalGate(goal, { kind: "goal" });
  const buildTask: WaveTask = {
    id: "w2-build",
    role: "builder",
    title: `Implement scoped changes for: ${sanitizeSingleLine(goal, 100)}`,
    status: gate.requiresApproval ? "blocked-approval" : "pending",
    requiresApproval: gate.requiresApproval,
    approvalReasons: gate.reasons,
    approved: false,
  };
  const verifyTask: WaveTask = {
    id: "w3-verify",
    role: "builder",
    title: "Run narrowest targeted checks/tests for modified scope",
    heavy: true,
    status: "pending",
  };
  const auditTask: WaveTask = {
    id: "w3-audit",
    role: "auditor",
    title: "Independent cross-family code review of diff and regressions",
    status: "pending",
  };
  const sentinelTask: WaveTask = {
    id: "w3-sentinel",
    role: "sentinel",
    title: "Security & privacy review (ZDR / untrusted input / approval gates)",
    status: "pending",
  };
  if (cap >= 3) {
    return [
      {
        index: 1,
        name: "Recon & Analysis",
        tasks: [
          { id: "w1-gather", role: "gatherer", title: "Locate target files, citations, and existing tests", status: "pending" },
          { id: "w1-analyze", role: "analyst", title: "Synthesize minimal design, disjoint file map, and acceptance checks", status: "pending" },
        ],
      },
      { index: 2, name: "Implementation", tasks: [buildTask] },
      { index: 3, name: "Verification & Independent Audit", tasks: [verifyTask, auditTask, sentinelTask] },
    ];
  }
  if (cap === 2) {
    return [
      {
        index: 1,
        name: "Recon & Analysis",
        tasks: [
          { id: "w1-gather", role: "gatherer", title: "Locate target files, citations, and existing tests", status: "pending" },
          { id: "w1-analyze", role: "analyst", title: "Synthesize minimal design, disjoint file map, and acceptance checks", status: "pending" },
        ],
      },
      { index: 2, name: "Implementation", tasks: [buildTask] },
      { index: 3, name: "Verification", tasks: [verifyTask] },
      { index: 4, name: "Independent Audit", tasks: [auditTask, sentinelTask] },
    ];
  }
  return [
    {
      index: 1,
      name: "Recon & Analysis",
      tasks: [{ id: "w1-gather", role: "gatherer", title: "Locate target files, citations, and existing tests", status: "pending" }],
    },
    { index: 2, name: "Implementation", tasks: [buildTask] },
    { index: 3, name: "Verification", tasks: [verifyTask] },
    { index: 4, name: "Independent Audit", tasks: [auditTask] },
  ];
}

function flattenSteps(raw: unknown): string {
  if (typeof raw === "string") return raw;
  if (Array.isArray(raw)) {
    return raw
      .map(s => (typeof s === "string" ? s : typeof rec(s).text === "string" ? String(rec(s).text) : typeof rec(s).command === "string" ? String(rec(s).command) : ""))
      .filter(Boolean)
      .join("\n");
  }
  return "";
}

function hydrateSwarm(raw: unknown, cwd: string): SwarmState | null {
  const d = rec(raw);
  if (d.cwd !== cwd || typeof d.id !== "string" || typeof d.goal !== "string") return null;
  if (!Array.isArray(d.waves)) return null;
  const pol = typeof d.policy === "string" && Object.hasOwn(VALID_POLICIES, d.policy) ? (d.policy as SwarmPolicy) : "go-first";
  return {
    id: d.id,
    goal: d.goal,
    cwd,
    active: d.active === true,
    halted: d.halted === true,
    haltReason: typeof d.haltReason === "string" ? d.haltReason : null,
    policy: pol,
    maxConcurrency: clampConcurrency(typeof d.maxConcurrency === "number" ? d.maxConcurrency : DEFAULT_MAX_CONCURRENCY),
    maxDispatches: typeof d.maxDispatches === "number" && d.maxDispatches > 0 ? Math.floor(d.maxDispatches) : DEFAULT_MAX_DISPATCHES,
    maxFailures: typeof d.maxFailures === "number" && d.maxFailures > 0 ? Math.floor(d.maxFailures) : DEFAULT_MAX_FAILURES,
    dispatchesUsed: typeof d.dispatchesUsed === "number" && d.dispatchesUsed >= 0 ? Math.floor(d.dispatchesUsed) : 0,
    failures: typeof d.failures === "number" && d.failures >= 0 ? Math.floor(d.failures) : 0,
    currentWave: typeof d.currentWave === "number" && d.currentWave >= 1 ? Math.floor(d.currentWave) : 1,
    waves: d.waves as SwarmWave[],
    objective: typeof d.objective === "string" ? d.objective : null,
    lastCheckpoint: typeof d.lastCheckpoint === "string" ? d.lastCheckpoint : null,
    updatedAt: typeof d.updatedAt === "string" ? d.updatedAt : new Date().toISOString(),
  };
}

export function registerDrones(pi: ExtensionAPI, deps: DronesDeps): DronesController {
  const swarms = new Map<string, SwarmState | null>();
  const enforcedSessions = new Set<string>();
  const pendingTaskTexts = new Map<string, PendingTaskMeta>();
  const pendingJobIds = new Map<string, string>();
  const spawningKeys = new Set<string>();
  const pendingKills = new Map<string, string>();
  const inFlightBySession = new Map<string, Map<string, InFlightDrone>>();
  const branchCursorBySession = new Map<string, number>();
  const failedAt = new Map<string, number>();
  const wrote = new Set<string>();
  const dispatches = new Map<string, number>();
  let spawnSeq = 0;

  function syncEnforced(key: string, swarm: SwarmState | null): void {
    if (swarm && (swarm.active || swarm.halted)) enforcedSessions.add(key);
    else enforcedSessions.delete(key);
  }

  function inFlightFor(key: string): Map<string, InFlightDrone> {
    let m = inFlightBySession.get(key);
    if (!m) {
      m = new Map();
      inFlightBySession.set(key, m);
    }
    return m;
  }

  function clearPendingForSession(key: string): void {
    for (const [k, v] of pendingTaskTexts) {
      if (v.sessionKey === key) {
        pendingTaskTexts.delete(k);
        pendingJobIds.delete(k);
      }
    }
  }

  function clearPendingForCall(callId: string): void {
    if (!callId) return;
    const prefix = `${callId}:`;
    for (const k of [...pendingTaskTexts.keys()]) {
      if (k.startsWith(prefix)) pendingTaskTexts.delete(k);
    }
    for (const k of [...pendingJobIds.keys()]) {
      if (k.startsWith(prefix)) pendingJobIds.delete(k);
    }
  }

  function pendingCountForSession(key: string): number {
    prunePendingTasks();
    let count = 0;
    for (const v of pendingTaskTexts.values()) {
      if (v.sessionKey === key) count += 1;
    }
    return count;
  }

  function clearInFlight(key: string, branchLen = 0): void {
    inFlightBySession.delete(key);
    clearPendingForSession(key);
    branchCursorBySession.set(key, branchLen);
  }

  function releaseSlotsForWaveTask(key: string, waveTaskId: string): void {
    const map = inFlightBySession.get(key);
    if (!map) return;
    for (const [slotId, slot] of [...map.entries()]) {
      if (slot.waveTaskId === waveTaskId) map.delete(slotId);
    }
  }

  function findWaveTask(sw: SwarmState, taskId: string | null): WaveTask | null {
    if (!taskId) return null;
    const cur = sw.waves[sw.currentWave - 1];
    if (cur) {
      const hit = cur.tasks.find(t => t.id === taskId);
      if (hit) return hit;
    }
    for (const w of sw.waves) {
      const hit = w.tasks.find(t => t.id === taskId);
      if (hit) return hit;
    }
    return null;
  }

  function bindSpawnToWaveTask(
    sw: SwarmState,
    role: DroneRole,
    agent: string,
    requestedName: string,
    hostJobId: string,
    taskText: string,
    model: string,
    preferredTaskId?: string | null,
  ): WaveTask | null {
    const wave = sw.waves[sw.currentWave - 1];
    if (!wave) return null;
    const nowIso = new Date().toISOString();
    let target: WaveTask | undefined;
    if (preferredTaskId) {
      target = wave.tasks.find(t => t.id === preferredTaskId && t.status === "pending");
    }
    if (!target && requestedName) {
      const lname = requestedName.toLowerCase();
      target = wave.tasks.find(
        t =>
          t.status === "pending" &&
          (t.id.toLowerCase() === lname || (t.jobId && t.jobId.toLowerCase() === lname)),
      );
    }
    if (!target) {
      target = wave.tasks.find(t => t.status === "pending" && t.role === role);
    }
    if (!target) {
      const label = sanitizeSingleLine(requestedName || taskText || `${agent} task`, 100);
      target = {
        id: `w${wave.index}-auto-${wave.tasks.length + 1}`,
        role,
        title: label,
        status: "running",
        agentName: agent,
        jobId: hostJobId || undefined,
        model,
        startedAt: nowIso,
        auto: true,
      };
      wave.tasks.push(target);
      return target;
    }
    target.status = "running";
    target.agentName = agent;
    target.model = model;
    target.startedAt = nowIso;
    if (hostJobId) target.jobId = hostJobId;
    return target;
  }

  function settleSlot(
    ctx: unknown,
    key: string,
    slotId: string,
    outcome: "done" | "failed" | "cancelled",
    reason?: string,
  ): boolean {
    const map = inFlightBySession.get(key);
    const slot = map?.get(slotId);
    if (!slot || !map) return false;
    map.delete(slotId);
    const sw = swarms.get(key);
    if (!sw) return true;
    const task = findWaveTask(sw, slot.waveTaskId);
    if (task && task.status === "running") {
      task.status = outcome === "done" ? "done" : "failed";
      task.finishedAt = new Date().toISOString();
      if (outcome !== "done" && reason) task.note = sanitizeSingleLine(reason, 160);
    }
    if (outcome === "failed" && sw.active) {
      sw.failures += 1;
      if (sw.failures >= sw.maxFailures) {
        sw.active = false;
        sw.halted = true;
        sw.haltReason = `Swarm circuit breaker tripped after ${sw.failures}/${sw.maxFailures} failures. Run /drones recover or /drones stop.`;
      }
    }
    persistSwarm(ctx, sw);
    return true;
  }

  function settleByJobId(
    ctx: unknown,
    key: string,
    jobId: string,
    outcome: "done" | "failed" | "cancelled",
    reason?: string,
  ): boolean {
    if (!jobId) return false;
    const map = inFlightBySession.get(key);
    if (!map || map.size === 0) return false;
    for (const [slotId, slot] of map) {
      if (slot.jobId === jobId) {
        return settleSlot(ctx, key, slotId, outcome, reason);
      }
    }
    // Fallback only for unbound slots (jobId not yet received from task progress) with unique requestedName match.
    const unboundMatches = [...map.entries()].filter(([, s]) => !s.jobId && s.requestedName === jobId);
    if (unboundMatches.length === 1) {
      return settleSlot(ctx, key, unboundMatches[0][0], outcome, reason);
    }
    return false;
  }

  function classifyStatus(status: string): "done" | "failed" | "cancelled" | null {
    const s = status.trim().toLowerCase();
    if (!s) return null;
    if (Object.hasOwn(TERMINAL_OK, s)) return "done";
    if (s === "cancelled" || s === "canceled" || s === "killed" || s === "aborted") return "cancelled";
    if (Object.hasOwn(TERMINAL_FAIL, s)) return "failed";
    return null;
  }

  function bindHostJobId(
    sw: SwarmState | null | undefined,
    map: Map<string, InFlightDrone> | undefined,
    slotKey: string,
    hostJobId: string,
  ): boolean {
    if (!hostJobId) return false;
    const slot = slotKey ? map?.get(slotKey) : undefined;
    if (!slot) {
      // Background task result may arrive before before_subagent_spawn creates the slot; stash for late binding.
      if (slotKey) pendingJobIds.set(slotKey, hostJobId);
      return false;
    }
    if (slot.jobId === hostJobId) return false;
    slot.jobId = hostJobId;
    if (sw) {
      const t = findWaveTask(sw, slot.waveTaskId);
      if (t && t.jobId !== hostJobId) {
        t.jobId = hostJobId;
        return true;
      }
    }
    return false;
  }

  function applyTaskDetails(ctx: unknown, key: string, parentToolCallId: string, detailsRaw: unknown): void {
    const details = rec(detailsRaw);
    const map = inFlightBySession.get(key);
    const sw = swarms.get(key);
    let mutated = false;
    let sawRunning = false;

    const asyncVal = details.async;
    const asyncObj = asyncVal && typeof asyncVal === "object" ? rec(asyncVal) : null;
    const isAsync = asyncVal === true || Boolean(asyncObj);
    if (asyncObj && typeof asyncObj.jobId === "string" && asyncObj.jobId && parentToolCallId) {
      if (bindHostJobId(sw, map, `${parentToolCallId}:0`, asyncObj.jobId)) mutated = true;
      const asyncState = typeof asyncObj.state === "string" ? asyncObj.state : "";
      const asyncOutcome = classifyStatus(asyncState);
      if (asyncOutcome) {
        settleByJobId(ctx, key, asyncObj.jobId, asyncOutcome, asyncState);
      } else {
        sawRunning = true;
      }
    }

    const progress = Array.isArray(details.progress) ? details.progress : [];
    for (let i = 0; i < progress.length; i++) {
      const item = rec(progress[i]);
      const idx = typeof item.index === "number" && Number.isFinite(item.index) ? Math.floor(item.index) : i;
      const id = typeof item.id === "string" ? item.id : "";
      const status = typeof item.status === "string" ? item.status : "";
      const slotKey = parentToolCallId ? `${parentToolCallId}:${idx}` : "";
      if (id && bindHostJobId(sw, map, slotKey, id)) mutated = true;
      const slot = (slotKey ? map?.get(slotKey) : undefined) ?? (id && map ? [...map.values()].find(s => s.jobId === id) : undefined);
      const outcome = classifyStatus(status);
      if (outcome) {
        if (slot) settleSlot(ctx, key, slot.slotId, outcome, status);
        else if (id) settleByJobId(ctx, key, id, outcome, status);
      } else if (status) {
        sawRunning = true;
      }
    }

    const results = Array.isArray(details.results) ? details.results : [];
    for (let i = 0; i < results.length; i++) {
      const item = rec(results[i]);
      const idx = typeof item.index === "number" && Number.isFinite(item.index) ? Math.floor(item.index) : i;
      const id = typeof item.id === "string" ? item.id : "";
      const status = typeof item.status === "string" ? item.status : "";
      const aborted = item.aborted === true;
      const exitCode = typeof item.exitCode === "number" ? item.exitCode : undefined;
      const outcome = aborted
        ? "cancelled"
        : classifyStatus(status) ?? (exitCode !== undefined ? (exitCode === 0 ? "done" : "failed") : (!status ? "done" : null));
      if (!outcome) continue;
      const slotKey = parentToolCallId ? `${parentToolCallId}:${idx}` : "";
      if (id && bindHostJobId(sw, map, slotKey, id)) mutated = true;
      if (slotKey && map?.has(slotKey)) {
        settleSlot(ctx, key, slotKey, outcome, status || (exitCode ? `exit ${exitCode}` : undefined));
      } else if (id) {
        settleByJobId(ctx, key, id, outcome, status);
      }
    }

    // Synchronous completion on hosts that emit no structured progress/results/async metadata.
    if (!isAsync && !sawRunning && progress.length === 0 && results.length === 0 && parentToolCallId) {
      if (map) {
        for (const [slotId, slot] of [...map.entries()]) {
          if (slot.parentToolCallId === parentToolCallId) {
            settleSlot(ctx, key, slotId, "done");
          }
        }
      }
      clearPendingForCall(parentToolCallId);
    }

    if (mutated && sw) persistSwarm(ctx, sw);
  }

  function applyStructuredJobs(ctx: unknown, key: string, jobsRaw: unknown): void {
    const jobs = Array.isArray(jobsRaw) ? jobsRaw : [];
    for (const j of jobs) {
      const jr = rec(j);
      const jid = (typeof jr.jobId === "string" && jr.jobId) || (typeof jr.id === "string" ? jr.id : "");
      if (!jid) continue;
      const status = typeof jr.status === "string" ? jr.status : "";
      const exitCode = typeof jr.exitCode === "number" ? jr.exitCode : undefined;
      const outcome = classifyStatus(status) ?? (!status && exitCode !== undefined ? (exitCode === 0 ? "done" : "failed") : null);
      if (outcome) settleByJobId(ctx, key, jid, outcome, status || (exitCode ? `exit ${exitCode}` : undefined));
    }
  }

  function reconcileInFlight(ctx: unknown): void {
    const key = sessionKey(ctx);
    const branch = branchOf(ctx);
    let cursor = branchCursorBySession.get(key) ?? 0;
    if (cursor > branch.length) cursor = 0;
    for (let i = cursor; i < branch.length; i++) {
      const entry = branch[i];
      if (entry.type === "custom" && entry.customType === "job_result") {
        const data = rec(entry.data);
        const callId = typeof data.toolCallId === "string" ? data.toolCallId : "";
        const result = rec(data.result);
        applyTaskDetails(ctx, key, callId, result.details);
      } else if (entry.type === "custom_message" && entry.customType === "async-result") {
        // Settle strictly from structured host `details.jobs` — never parse free-text output.
        const details = rec(entry.details);
        applyStructuredJobs(ctx, key, details.jobs);
      }
    }
    branchCursorBySession.set(key, branch.length);
  }

  function prunePendingTasks(): void {
    const now = Date.now();
    for (const [k, v] of pendingTaskTexts) {
      if (now - v.at > TASK_TEXT_TTL_MS) pendingTaskTexts.delete(k);
    }
    while (pendingTaskTexts.size > MAX_PENDING_TASKS) {
      const oldest = pendingTaskTexts.keys().next().value;
      if (oldest === undefined) break;
      pendingTaskTexts.delete(oldest);
    }
  }

  function consumeMatchingApproval(sw: SwarmState, reasons: readonly string[]): WaveTask | null {
    const wave = sw.waves[sw.currentWave - 1];
    if (!wave) return null;
    for (const t of wave.tasks) {
      if (!t.requiresApproval || !t.approved || t.approvedConsumed) continue;
      const allowed = t.approvalReasons ?? [];
      if (reasons.every(r => allowed.includes(r))) {
        t.approvedConsumed = true;
        return t;
      }
    }
    return null;
  }

  let goUsed: number | undefined;
  let goResets = "";
  let usageReadAt = 0;
  let usageInFlight: Promise<void> | undefined;

  async function readGoUsage(): Promise<void> {
    const r = await pi.exec("omp", ["usage", "--json", "-p", "opencode-go"], { timeout: 6000 });
    usageReadAt = Date.now();
    goUsed = undefined;
    goResets = "";
    if (r.code !== 0 || !r.stdout) return;
    const payload = JSON.parse(r.stdout) as UsagePayload;
    for (const report of payload.reports ?? []) {
      for (const limit of report.limits ?? []) {
        const u = limit.status === "exhausted" ? 1 : limit.amount?.usedFraction;
        if (typeof u !== "number" || (goUsed !== undefined && u <= goUsed)) continue;
        goUsed = u;
        const at = limit.window?.resetsAt;
        goResets = `${limit.id ?? "window"}${at ? `, resets ${new Date(at).toISOString()}` : ""}`;
      }
    }
  }

  function refreshGoUsage(): Promise<void> {
    if (Date.now() - usageReadAt < USAGE_MAX_AGE_MS) return Promise.resolve();
    usageInFlight ??= readGoUsage()
      .catch(() => {
        goUsed = undefined;
        usageReadAt = Date.now();
      })
      .finally(() => {
        usageInFlight = undefined;
      });
    return usageInFlight;
  }

  function coolingSet(): Set<string> {
    const now = Date.now();
    for (const [m, at] of failedAt) {
      if (now - at > COOLDOWN_MS) failedAt.delete(m);
    }
    return new Set(failedAt.keys());
  }

  function persistSwarm(ctx: unknown, swarm: SwarmState | null): void {
    const key = sessionKey(ctx);
    swarms.set(key, swarm);
    syncEnforced(key, swarm);
    try {
      pi.appendEntry(SWARM_TYPE, swarm ? { ...swarm, updatedAt: new Date().toISOString() } : { cwd: cwdOf(ctx), cleared: true });
    } catch {
      // Minimal hosts may omit appendEntry.
    }
  }

  function loadSwarmFromBranch(ctx: unknown, resetInFlight: boolean): SwarmState | null {
    const key = sessionKey(ctx);
    const cwd = cwdOf(ctx);
    const branch = branchOf(ctx);
    const prev = swarms.get(key) ?? null;
    let found: SwarmState | null = null;
    for (let i = branch.length - 1; i >= 0; i--) {
      const entry = branch[i];
      if (entry.type === "reset_boundary") break;
      if (entry.type !== "custom" || entry.customType !== SWARM_TYPE) continue;
      const data = rec(entry.data);
      if (data.cleared === true && data.cwd === cwd) {
        found = null;
        break;
      }
      found = hydrateSwarm(data, cwd);
      break;
    }
    swarms.set(key, found);
    syncEnforced(key, found);
    const swarmChanged = !prev || !found || prev.id !== found.id || prev.cwd !== found.cwd;
    if (resetInFlight || swarmChanged) {
      clearInFlight(key, branch.length);
    }
    return found;
  }

  function restoreSwarm(ctx: unknown): SwarmState | null {
    return loadSwarmFromBranch(ctx, true);
  }

  function rebindSwarm(ctx: unknown): SwarmState | null {
    return loadSwarmFromBranch(ctx, false);
  }

  function currentSwarm(ctx: unknown): SwarmState | null {
    const key = sessionKey(ctx);
    const cached = swarms.get(key);
    if (cached && cached.cwd === cwdOf(ctx)) return cached;
    return restoreSwarm(ctx);
  }

  async function checkpointSwarm(ctx: unknown, swarm: SwarmState, note: string): Promise<string> {
    const summary = `[Swarm ${swarm.id} wave ${swarm.currentWave}/${swarm.waves.length}] ${sanitizeSingleLine(note, 220)}`;
    swarm.lastCheckpoint = summary;
    persistSwarm(ctx, swarm);
    const obj = swarm.objective ?? deps.stateFor(ctx).objective;
    if (!obj) return "branch checkpoint saved (no Collective objective bound)";
    try {
      const res = await deps.checkpointViaCli(ctx, obj, summary, `swarm:${swarm.id}`);
      return res.ok ? `checkpointed to Collective (${obj})` : `branch checkpoint saved (Collective CLI: ${sanitizeSingleLine(res.detail, 80)})`;
    } catch {
      return "branch checkpoint saved (Collective CLI unavailable)";
    }
  }

  function makeRouterState(ctx: unknown, swarm: SwarmState | null) {
    const preset = presetOf(ctx);
    const lead = modelOf(ctx) ?? deps.stateFor(ctx).model ?? undefined;
    return {
      used: goUsed,
      cooling: coolingSet(),
      wrote,
      lead,
      preset,
      policy: swarm?.policy ?? (preset === "opencode-go" ? "strict-go" : preset?.endsWith("-hybrid") ? "hybrid" : "go-first"),
      dispatchesUsed: swarm?.dispatchesUsed ?? 0,
      maxDispatches: swarm?.maxDispatches ?? DEFAULT_MAX_DISPATCHES,
      failures: swarm?.failures ?? 0,
      maxFailures: swarm?.maxFailures ?? DEFAULT_MAX_FAILURES,
    };
  }

  // Passive observers keep cross-family independence, failure cooldowns, and live drone occupancy accurate.
  pi.on("tool_execution_end", (event, ctx) => {
    const ev = rec(event);
    const toolName = String(ev.toolName ?? "");
    if (Object.hasOwn(EDIT_TOOLS, toolName)) {
      const m = modelOf(ctx);
      if (m) wrote.add(bare(m));
    }
    if (!isMain(ctx)) return;
    const key = sessionKey(ctx);
    const callId = typeof ev.toolCallId === "string" ? ev.toolCallId : "";
    const isError = ev.isError === true;

    if (callId && pendingKills.has(callId)) {
      const killedJob = pendingKills.get(callId) ?? "";
      pendingKills.delete(callId);
      if (!isError && killedJob) settleByJobId(ctx, key, killedJob, "cancelled", "killed by operator");
    }

    if (toolName === "task") {
      const details = rec(ev.result).details;
      if (isError && callId) {
        clearPendingForCall(callId);
        if (details && typeof details === "object") {
          applyTaskDetails(ctx, key, callId, details);
        }
        // Only settle slots that never bound a live host jobId; spawned background drones remain tracked.
        const map = inFlightBySession.get(key);
        if (map) {
          for (const [slotId, slot] of [...map.entries()]) {
            if (slot.parentToolCallId === callId && !slot.jobId) {
              settleSlot(ctx, key, slotId, "failed", "task tool error");
            }
          }
        }
        return;
      }
      applyTaskDetails(ctx, key, callId, details);
      return;
    }

    if (toolName === "wait") {
      const details = rec(rec(ev.result).details);
      applyStructuredJobs(ctx, key, details.jobs);
    }
  });

  pi.on("retry_fallback_applied", (event, ctx) => {
    const ev = rec(event);
    const from = String(ev.from ?? "");
    const to = String(ev.to ?? "");
    const role = String(ev.role ?? "");
    if (from.startsWith("opencode-go/")) failedAt.set(bare(from), Date.now());
    if (from && wrote.has(bare(from)) && to) wrote.add(bare(to));
    // Only count drone/subagent role retries against swarm failure budget, not lead-model retries.
    if (!role || role === "default") return;
    const sw = currentSwarm(ctx);
    if (sw?.active) {
      sw.failures += 1;
      if (sw.failures >= sw.maxFailures) {
        sw.active = false;
        sw.halted = true;
        sw.haltReason = `Swarm circuit breaker tripped after ${sw.failures}/${sw.maxFailures} failures. Run /drones recover or /drones stop.`;
      }
      persistSwarm(ctx, sw);
    }
  });

  // Record real `task` tool payloads (matched in `before_subagent_spawn` via parentToolCallId + itemIndex),
  // block nested drone spawns, and gate destructive bash commands while a Borg swarm is enforced.
  pi.on("tool_call", (event, ctx) => {
    const ev = rec(event);
    const toolName = String(ev.toolName ?? "");
    const input = rec(ev.input);

    if (!isMain(ctx)) {
      if (enforcedSessions.size > 0 && toolName === "task") {
        return { block: true, reason: "Nested subagent spawns are blocked while a Borg swarm is active." };
      }
      if (enforcedSessions.size > 0 && (toolName === "bash" || toolName === "eval")) {
        const payload = toolName === "bash"
          ? (typeof input.command === "string" ? input.command : "")
          : (typeof input.code === "string" ? input.code : "");
        const gate = checkApprovalGate(payload, { kind: toolName === "eval" ? "eval" : "command", toolName });
        if (gate.requiresApproval) {
          return { block: true, reason: `Drone ${toolName} blocked pending human approval: ${gate.reasons.join(", ")}` };
        }
      }
      return undefined;
    }

    const sw = currentSwarm(ctx);
    if (!sw || (!sw.active && !sw.halted)) return undefined;

    if (toolName === "write") {
      const p = typeof input.path === "string" ? input.path : "";
      const m = PROC_KILL_RE.exec(p);
      const callId = typeof ev.toolCallId === "string" ? ev.toolCallId : "";
      if (m && callId) pendingKills.set(callId, m[1]);
      return undefined;
    }

    if (toolName === "manage_task") {
      const callId = typeof ev.toolCallId === "string" ? ev.toolCallId : "";
      if (input.Action === "kill" && typeof input.TaskId === "string" && callId) {
        pendingKills.set(callId, input.TaskId);
      }
      return undefined;
    }

    if (toolName === "task") {
      const key = sessionKey(ctx);
      reconcileInFlight(ctx);
      const tasks = Array.isArray(input.tasks) ? input.tasks : null;
      const batchCount = tasks ? tasks.length : 1;
      if (sw.active && batchCount > 0) {
        const activeCount = inFlightFor(key).size + pendingCountForSession(key);
        if (activeCount + batchCount > sw.maxConcurrency) {
          const reason = `Concurrency cap exceeded: requested ${batchCount} drone(s) with ${activeCount}/${sw.maxConcurrency} already in-flight (maxConcurrency=${sw.maxConcurrency}). Wait for active drones to finish or reduce batch size.`;
          notify(ctx, `Drones BLOCKED task batch: ${reason}`, "warning");
          return { block: true, reason };
        }
      }
      const callId = typeof ev.toolCallId === "string" ? ev.toolCallId : "";
      if (!callId) return undefined;
      prunePendingTasks();
      const sharedCtx = typeof input.context === "string" ? input.context : "";
      const now = Date.now();
      if (tasks) {
        for (let i = 0; i < tasks.length; i++) {
          const item = rec(tasks[i]);
          const name = typeof item.name === "string" ? item.name.trim() : "";
          const itemAgent = typeof item.agent === "string" ? item.agent.trim() : "";
          const pieces = [
            sharedCtx,
            typeof item.task === "string" ? item.task : "",
            flattenSteps(item.steps),
            name,
          ].filter(Boolean);
          pendingTaskTexts.set(`${callId}:${i}`, { sessionKey: key, text: pieces.join("\n"), name, agent: itemAgent, at: now });
        }
      } else {
        const name = typeof input.name === "string" ? input.name.trim() : "";
        const flat = [sharedCtx, typeof input.task === "string" ? input.task : "", flattenSteps(input.steps), name].filter(Boolean).join("\n");
        pendingTaskTexts.set(`${callId}:0`, { sessionKey: key, text: flat, name, agent: typeof input.agent === "string" ? input.agent.trim() : "", at: now });
      }
      return undefined;
    }

    if (toolName === "bash" || toolName === "eval") {
      const payload = toolName === "bash"
        ? (typeof input.command === "string" ? input.command : "")
        : (typeof input.code === "string" ? input.code : "");
      const gate = checkApprovalGate(payload, { kind: toolName === "eval" ? "eval" : "command", toolName });
      if (gate.requiresApproval) {
        const matched = consumeMatchingApproval(sw, gate.reasons);
        if (!matched) {
          notify(ctx, `Drones BLOCKED ${toolName}: human approval required for ${gate.reasons.join(", ")}.`, "warning");
          return { block: true, reason: `Human approval required: ${gate.reasons.join(", ")}` };
        }
        persistSwarm(ctx, sw);
      }
    }
    return undefined;
  });

  // Only intercept subagent routing when a `/drones` swarm is explicitly active or halted on this branch.
  pi.on("before_subagent_spawn", async (event, ctx) => {
    const ev = rec(event);
    const agent = String(ev.agent ?? "task");

    if (!isMain(ctx)) {
      if (enforcedSessions.size > 0) {
        return { block: true, reason: "Nested subagent spawns are blocked while a Borg swarm is active." };
      }
      return undefined;
    }

    const sw = currentSwarm(ctx);
    if (!sw || (!sw.active && !sw.halted)) return undefined;

    if (sw.halted) {
      const reason = sw.haltReason ?? "Swarm halted (budget/circuit-breaker). Run /drones recover or /drones stop.";
      notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
      return { block: true, reason };
    }

    const rawPatterns = ev.patterns;
    const configured = Array.isArray(rawPatterns) ? rawPatterns.filter((x): x is string => typeof x === "string") : [];

    // Match real task text captured in `tool_call` via parentToolCallId + itemIndex.
    // Fail closed on unrecorded spawns (e.g., eval agent()/workpool bypassing task tool_call) while swarm is active.
    const parentId = typeof ev.parentToolCallId === "string" ? ev.parentToolCallId : "";
    const itemIdx = typeof ev.itemIndex === "number" && Number.isFinite(ev.itemIndex) ? Math.floor(ev.itemIndex) : 0;
    const taskKey = parentId ? `${parentId}:${itemIdx}` : "";
    if (!taskKey || !pendingTaskTexts.has(taskKey) || spawningKeys.has(taskKey)) {
      const reason = "Borg swarm active: unverified spawn without recorded task payload blocked (use task tool or /drones stop).";
      notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
      return { block: true, reason };
    }

    // Refresh async quota BEFORE the synchronous check-and-reserve critical section (prevents parallel spawn race).
    spawningKeys.add(taskKey);
    try {
      await refreshGoUsage();

      const recorded = pendingTaskTexts.get(taskKey);
      pendingTaskTexts.delete(taskKey);
      if (!recorded) {
        const reason = "Borg swarm active: task payload expired or already consumed.";
        notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
        return { block: true, reason };
      }

      const curSw = currentSwarm(ctx);
      if (!curSw || (!curSw.active && !curSw.halted)) return undefined;
      if (curSw.halted) {
        const reason = curSw.haltReason ?? "Swarm halted (budget/circuit-breaker). Run /drones recover or /drones stop.";
        notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
        return { block: true, reason };
      }

      // Synchronous check-and-reserve critical section (no awaits until slot is reserved).
      const sKey = sessionKey(ctx);
      reconcileInFlight(ctx);
      const liveMap = inFlightFor(sKey);
      if (liveMap.size >= curSw.maxConcurrency) {
        const reason = `Concurrency cap reached (${liveMap.size}/${curSw.maxConcurrency} drones in-flight). Wait for running drones to finish.`;
        notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
        return { block: true, reason };
      }

      // Hard single-use task-bound human-approval gate on destructive / remote / merge / privileged tasks.
      let approvedTaskId: string | null = null;
      const gate = checkApprovalGate(recorded.text, {
        kind: "subagent",
        toolName: "task",
        agent,
        role: resolveRole(agent),
      });
      if (gate.requiresApproval) {
        const matched = consumeMatchingApproval(curSw, gate.reasons);
        if (!matched) {
          notify(ctx, `Drones BLOCKED spawn (${agent}): human approval required for ${gate.reasons.join(", ")}.`, "warning");
          return { block: true, reason: `Human approval required: ${gate.reasons.join(", ")}` };
        }
        approvedTaskId = matched.id;
        persistSwarm(ctx, curSw);
      }

      const rs = makeRouterState(ctx, curSw);
      const decision = routeDrone(agent, configured, rs);
      if (decision.blocked || decision.model.length === 0) {
        const reason = decision.blocked ?? `Drones halted: no safe model available for ${agent}`;
        curSw.active = false;
        curSw.halted = true;
        curSw.haltReason = reason;
        persistSwarm(ctx, curSw);
        notify(ctx, reason, "warning");
        return { block: true, reason };
      }

      const lateJobId = pendingJobIds.get(taskKey) ?? "";
      if (lateJobId) pendingJobIds.delete(taskKey);

      curSw.dispatchesUsed += 1;
      noteWriterModel(agent, decision.model[0], wrote);
      const trackedTask = bindSpawnToWaveTask(
        curSw,
        decision.role,
        agent,
        recorded.name,
        lateJobId,
        recorded.text,
        decision.model[0],
        approvedTaskId,
      );
      const slotId = taskKey || `spawn:${++spawnSeq}`;
      liveMap.set(slotId, {
        slotId,
        parentToolCallId: parentId,
        itemIndex: itemIdx,
        agent,
        role: decision.role,
        requestedName: recorded.name,
        jobId: lateJobId,
        waveTaskId: trackedTask?.id ?? null,
        model: decision.model[0],
        startedAt: Date.now(),
      });
      const dKey = `${decision.role} (${agent}) -> ${decision.model[0]}`;
      dispatches.set(dKey, (dispatches.get(dKey) ?? 0) + 1);
      persistSwarm(ctx, curSw);
      return { model: decision.model, note: `Borg ${decision.role}: ${decision.note}` };
    } finally {
      spawningKeys.delete(taskKey);
    }
  });

  const reg = optionalApi(pi).registerCommand;
  reg?.call(pi, "drones", {
    description: "Manage Borg drone swarms: status | roles | plan | deploy | wave | approve | recover | stop",
    handler: async (rawArgs: string, ctx: unknown) => {
      if (!isMain(ctx)) return;
      const tokens = tokenizeArgs(String(rawArgs ?? ""));
      const sub = (tokens[0] ?? "status").toLowerCase();
      const rest = tokens.slice(1);

      if (sub === "help" || sub === "-h" || sub === "--help") {
        notify(ctx, [
          "Drones (/drones) — OpenCode Go-first swarm orchestration & guardrails:",
          "  /drones status",
          "  /drones roles [agent]      (inspect role -> model routing & Go quota)",
          "  /drones plan <goal>        (stage 3-wave plan + approval/overlap checks)",
          "  /drones deploy [--policy go-first|strict-go|hybrid] [--concurrency 1-4] [--budget N] <goal>",
          "  /drones wave [status | add <role> <title> [--files a,b] [--heavy] | next | done <id> [note] | fail <id> [reason]]",
          "  /drones approve <task-id>  (explicit human approval for gated task)",
          "  /drones checkpoint [note]  (persist swarm state to branch + Collective checkpoint)",
          "  /drones recover            (restore swarm & checkpoint after crash/compaction/model switch)",
          "  /drones stop               (halt active swarm & flush checkpoint)",
        ].join("\n"), "info");
        return;
      }

      if (sub === "status") {
        await refreshGoUsage();
        reconcileInFlight(ctx);
        const sKey = sessionKey(ctx);
        const liveSlots = [...inFlightFor(sKey).values()];
        const sw = currentSwarm(ctx);
        const preset = presetOf(ctx) ?? "default";
        const mode = quotaMode(goUsed);
        const cool = coolingSet();
        const lines = [
          "=== Borg Drones ===",
          `preset: ${preset} | Go quota: ${goUsed === undefined ? "unknown" : `${Math.round(goUsed * 100)}% (${goResets || mode})`} | mode: ${mode}`,
          `cooling models: ${cool.size ? [...cool].join(", ") : "none"} | writers: ${wrote.size ? [...wrote].join(", ") : "none"}`,
        ];
        if (!sw) {
          lines.push("swarm: idle (default OMP / omp-hybrid / omp-go routing undisturbed)");
        } else {
          const wave = sw.waves[sw.currentWave - 1];
          lines.push(
            `swarm: ${sw.id} [${sw.active ? "ACTIVE" : sw.halted ? "HALTED (blocking)" : "STAGED"}] policy=${effectivePolicy(sw.policy, presetOf(ctx))}`,
            ...(sw.halted && sw.haltReason ? [`halt reason: ${sw.haltReason}`] : []),
            `goal: ${sw.goal}`,
            `limits: in-flight=${liveSlots.length}/${sw.maxConcurrency}${liveSlots.length ? ` (${liveSlots.map(s => s.jobId || s.requestedName || s.agent).join(", ")})` : ""} | dispatches=${sw.dispatchesUsed}/${sw.maxDispatches} | failures=${sw.failures}/${sw.maxFailures}`,
            `wave ${sw.currentWave}/${sw.waves.length}: ${wave?.name ?? "?"}`,
          );
          for (const t of wave?.tasks ?? []) {
            const gateTag = t.requiresApproval ? (t.approved ? " [APPROVED]" : ` [NEEDS APPROVAL: ${(t.approvalReasons ?? []).join(", ")}]`) : "";
            const runTag = t.model ? ` <${t.jobId ? `${t.jobId}@` : ""}${t.model}>` : "";
            lines.push(`  - ${t.id} (${t.role}) [${t.status}] ${t.title}${runTag}${gateTag}`);
          }
          if (sw.lastCheckpoint) lines.push(`last checkpoint: ${sw.lastCheckpoint}`);
        }
        if (dispatches.size > 0) {
          lines.push("dispatches this session:");
          for (const [k, n] of dispatches) lines.push(`  ${n}x ${k}`);
        }
        notify(ctx, lines.join("\n"), "info");
        return;
      }

      if (sub === "roles" || sub === "route") {
        await refreshGoUsage();
        const sw = currentSwarm(ctx);
        const rs = makeRouterState(ctx, sw);
        const agents = rest[0] ? [rest[0]] : ["scout", "sonic", "analyst", "task", "reviewer", "security-reviewer", "second-opinion"];
        const lines = [
          `Borg Routing Table (policy=${effectivePolicy(rs.policy, rs.preset)}, mode=${quotaMode(rs.used)}):`,
        ];
        for (const a of agents) {
          const d = routeDrone(a, ["<preset-fallback>"], rs);
          lines.push(`  ${d.role.padEnd(9)} (${a}): ${d.model.join(" > ") || "(blocked)"}  [${d.note}]`);
        }
        notify(ctx, lines.join("\n"), "info");
        return;
      }

      if (sub === "plan" || sub === "deploy") {
        let policy: SwarmPolicy = presetOf(ctx) === "opencode-go" ? "strict-go" : presetOf(ctx)?.endsWith("-hybrid") ? "hybrid" : "go-first";
        let maxConcurrency = DEFAULT_MAX_CONCURRENCY;
        let maxDispatches = DEFAULT_MAX_DISPATCHES;
        const goalParts: string[] = [];
        for (let i = 0; i < rest.length; i++) {
          const tok = rest[i];
          if (tok === "--policy" && i + 1 < rest.length) {
            const p = rest[++i];
            if (Object.hasOwn(VALID_POLICIES, p)) policy = p as SwarmPolicy;
          } else if (tok === "--concurrency" && i + 1 < rest.length) {
            maxConcurrency = clampConcurrency(Number(rest[++i]));
          } else if (tok === "--budget" && i + 1 < rest.length) {
            const n = Number(rest[++i]);
            if (Number.isFinite(n) && n >= 1 && n <= 40) maxDispatches = Math.floor(n);
          } else {
            goalParts.push(tok);
          }
        }
        const goal = goalParts.join(" ").trim();
        if (!goal) {
          notify(ctx, `Usage: /drones ${sub} [--policy go-first|strict-go|hybrid] [--concurrency 1-4] [--budget N] <goal>`, "warning");
          return;
        }
        const waves = defaultWaves(goal, maxConcurrency);
        if (waves.length > DEFAULT_MAX_WAVES) {
          notify(ctx, `Swarm plan exceeds max waves (${DEFAULT_MAX_WAVES})`, "warning");
          return;
        }
        for (const w of waves) {
          const v = validateWave(w.tasks, maxConcurrency);
          if (!v.ok) {
            notify(ctx, `Wave ${w.index} validation failed: ${v.errors.join("; ")}`, "warning");
            return;
          }
        }
        const effPolicy = effectivePolicy(policy, presetOf(ctx));
        const sw: SwarmState = {
          id: `swarm-${Date.now().toString(36)}`,
          goal,
          cwd: cwdOf(ctx),
          active: sub === "deploy",
          halted: false,
          haltReason: null,
          policy: effPolicy,
          maxConcurrency,
          maxDispatches,
          maxFailures: DEFAULT_MAX_FAILURES,
          dispatchesUsed: 0,
          failures: 0,
          currentWave: 1,
          waves,
          objective: deps.stateFor(ctx).objective,
          lastCheckpoint: null,
          updatedAt: new Date().toISOString(),
        };
        clearInFlight(sessionKey(ctx), branchOf(ctx).length);
        const cpNote = await checkpointSwarm(ctx, sw, `${sub === "deploy" ? "Deployed" : "Planned"}: ${goal}`);
        const gate = checkApprovalGate(goal, { kind: "goal" });
        const lines = [
          `Swarm ${sw.id} ${sub === "deploy" ? "DEPLOYED" : "PLANNED"} (policy=${effPolicy}, concurrency=${maxConcurrency}, budget=${maxDispatches})`,
          `Wave 1/${sw.waves.length} (${sw.waves[0].name}): ${sw.waves[0].tasks.map(t => `${t.id}:${t.role}`).join(", ")}`,
          `Checkpoint: ${cpNote}`,
        ];
        if (gate.requiresApproval) {
          lines.push(`HUMAN APPROVAL REQUIRED before Wave 2: ${gate.reasons.join(", ")} (use /drones approve w2-build)`);
        }
        notify(ctx, lines.join("\n"), gate.requiresApproval ? "warning" : "info");
        return;
      }

      if (sub === "approve") {
        const sw = currentSwarm(ctx);
        const taskId = rest[0];
        if (!sw || !taskId) {
          notify(ctx, "Usage: /drones approve <task-id> (with an active/planned swarm)", "warning");
          return;
        }
        let target: WaveTask | null = null;
        for (const w of sw.waves) {
          for (const t of w.tasks) {
            if (t.id === taskId) {
              target = t;
              break;
            }
          }
          if (target) break;
        }
        if (!target) {
          notify(ctx, `Task '${taskId}' not found in swarm ${sw.id}`, "warning");
          return;
        }
        if (!target.requiresApproval) {
          notify(ctx, `Task '${taskId}' does not require human approval.`, "warning");
          return;
        }
        target.approved = true;
        target.approvedConsumed = false;
        if (target.status === "blocked-approval") target.status = "pending";
        const cpNote = await checkpointSwarm(ctx, sw, `Human approved task ${taskId} (${(target.approvalReasons ?? []).join(", ")})`);
        notify(ctx, `Approved ${taskId} (single-use) in ${sw.id}. ${cpNote}`, "info");
        return;
      }

      if (sub === "wave") {
        reconcileInFlight(ctx);
        const sw = currentSwarm(ctx);
        if (!sw) {
          notify(ctx, "No active swarm. Run /drones plan or /drones deploy first.", "warning");
          return;
        }
        const action = (rest[0] ?? "status").toLowerCase();
        const wave = sw.waves[sw.currentWave - 1];
        if (action === "add" && wave) {
          const roleArg = rest[1];
          if (!roleArg) {
            notify(ctx, "Usage: /drones wave add <role|agent> <title> [--files a,b] [--heavy]", "warning");
            return;
          }
          const role = resolveRole(roleArg);
          let files: string[] = [];
          let heavy = false;
          const titleParts: string[] = [];
          for (let i = 2; i < rest.length; i++) {
            const tok = rest[i];
            if (tok === "--files" && i + 1 < rest.length) {
              files = rest[++i].split(",").map(s => s.trim()).filter(Boolean);
            } else if (tok === "--heavy") {
              heavy = true;
            } else {
              titleParts.push(tok);
            }
          }
          const title = titleParts.join(" ").trim();
          if (!title) {
            notify(ctx, "Usage: /drones wave add <role|agent> <title> [--files a,b] [--heavy]", "warning");
            return;
          }
          const gate = checkApprovalGate(title, { kind: "subagent", role });
          const candidate: WaveTask = {
            id: `w${wave.index}-t${wave.tasks.length + 1}`,
            role,
            title,
            files: files.length > 0 ? files : undefined,
            heavy: heavy || undefined,
            requiresApproval: gate.requiresApproval || undefined,
            approvalReasons: gate.requiresApproval ? gate.reasons : undefined,
            approved: false,
            status: gate.requiresApproval ? "blocked-approval" : "pending",
          };
          const check = validateWave([...wave.tasks.filter(t => t.status !== "done" && t.status !== "failed"), candidate], sw.maxConcurrency);
          if (!check.ok) {
            notify(ctx, `Wave ${wave.index} task rejected: ${check.errors.join("; ")}`, "warning");
            return;
          }
          wave.tasks.push(candidate);
          const cp = await checkpointSwarm(ctx, sw, `Added ${candidate.id} (${role}): ${title}`);
          const msg = gate.requiresApproval
            ? `Added ${candidate.id} (${role}) to wave ${wave.index}. HUMAN APPROVAL REQUIRED: ${gate.reasons.join(", ")} (run /drones approve ${candidate.id}). ${cp}`
            : `Added ${candidate.id} (${role}) to wave ${wave.index}. ${cp}`;
          notify(ctx, msg, gate.requiresApproval ? "warning" : "info");
          return;
        }
        if (action === "done" && rest[1]) {
          const t = wave?.tasks.find(x => x.id === rest[1]);
          if (!t) {
            notify(ctx, `Task '${rest[1]}' not in current wave ${sw.currentWave}`, "warning");
            return;
          }
          t.status = "done";
          t.note = rest.slice(2).join(" ").trim() || undefined;
          releaseSlotsForWaveTask(sessionKey(ctx), t.id);
          const cp = await checkpointSwarm(ctx, sw, `Completed ${t.id}${t.note ? `: ${t.note}` : ""}`);
          notify(ctx, `Marked ${t.id} done. ${cp}`, "info");
          return;
        }
        if (action === "fail" && rest[1]) {
          const t = wave?.tasks.find(x => x.id === rest[1]);
          if (!t) {
            notify(ctx, `Task '${rest[1]}' not in current wave ${sw.currentWave}`, "warning");
            return;
          }
          t.status = "failed";
          t.note = rest.slice(2).join(" ").trim() || "failed";
          releaseSlotsForWaveTask(sessionKey(ctx), t.id);
          sw.failures += 1;
          if (sw.failures >= sw.maxFailures) {
            sw.active = false;
            sw.halted = true;
            sw.haltReason = `Swarm circuit breaker tripped after ${sw.failures}/${sw.maxFailures} failures. Run /drones recover or /drones stop.`;
          }
          const cp = await checkpointSwarm(ctx, sw, `Failed ${t.id}: ${t.note}`);
          notify(ctx, `Marked ${t.id} failed (${sw.failures}/${sw.maxFailures}). ${cp}`, "warning");
          return;
        }
        if (action === "next") {
          const unfinished = (wave?.tasks ?? []).filter(t => t.status !== "done");
          if (unfinished.length > 0) {
            notify(ctx, `Cannot advance wave ${sw.currentWave}: unfinished tasks (${unfinished.map(t => `${t.id}:${t.status}`).join(", ")})`, "warning");
            return;
          }
          if (sw.currentWave >= sw.waves.length) {
            sw.active = false;
            const cp = await checkpointSwarm(ctx, sw, "All waves complete (verified + independently audited)");
            notify(ctx, `Swarm ${sw.id} complete. ${cp}`, "info");
            return;
          }
          const nextWave = sw.waves[sw.currentWave];
          const blocked = nextWave.tasks.filter(t => t.requiresApproval && !t.approved);
          if (blocked.length > 0) {
            notify(ctx, `Wave ${nextWave.index} blocked pending human approval: ${blocked.map(t => `${t.id} (${(t.approvalReasons ?? []).join(", ")})`).join("; ")}`, "warning");
            return;
          }
          sw.currentWave += 1;
          const cp = await checkpointSwarm(ctx, sw, `Advanced to wave ${sw.currentWave}: ${nextWave.name}`);
          notify(ctx, `Advanced to wave ${sw.currentWave}/${sw.waves.length} (${nextWave.name}). ${cp}`, "info");
          return;
        }
        notify(ctx, `Wave ${sw.currentWave}/${sw.waves.length} (${wave?.name ?? "?"}): ${(wave?.tasks ?? []).map(t => `${t.id}[${t.status}]`).join(", ")}`, "info");
        return;
      }

      if (sub === "checkpoint") {
        reconcileInFlight(ctx);
        const sw = currentSwarm(ctx);
        if (!sw) {
          notify(ctx, "No active swarm to checkpoint.", "warning");
          return;
        }
        const summary = rest.join(" ").trim() || `Wave ${sw.currentWave}/${sw.waves.length} progress`;
        const cp = await checkpointSwarm(ctx, sw, summary);
        notify(ctx, `Swarm ${sw.id} checkpointed. ${cp}`, "info");
        return;
      }

      if (sub === "recover") {
        const sw = rebindSwarm(ctx);
        if (!sw) {
          notify(ctx, "No swarm state found on this branch to recover.", "info");
          return;
        }
        reconcileInFlight(ctx);
        const liveTaskIds = new Set(
          [...inFlightFor(sessionKey(ctx)).values()].map(s => s.waveTaskId).filter((id): id is string => Boolean(id)),
        );
        if (sw.dispatchesUsed < sw.maxDispatches) {
          sw.failures = 0;
          sw.halted = false;
          sw.haltReason = null;
          sw.active = true;
          // Reopen only orphaned "running" tasks from a prior process; keep live in-flight tasks running.
          for (const w of sw.waves) {
            for (const t of w.tasks) {
              if (t.status === "running" && !liveTaskIds.has(t.id)) t.status = "pending";
            }
          }
          persistSwarm(ctx, sw);
        } else {
          sw.active = false;
          sw.halted = true;
          sw.haltReason = `Swarm dispatch budget exhausted (${sw.dispatchesUsed}/${sw.maxDispatches}). Run /drones stop or start a new swarm.`;
          persistSwarm(ctx, sw);
        }
        notify(ctx, `Recovered swarm ${sw.id} at wave ${sw.currentWave}/${sw.waves.length} [${sw.active ? "ACTIVE" : "HALTED"}] (dispatches ${sw.dispatchesUsed}/${sw.maxDispatches}).`, "info");
        return;
      }

      if (sub === "stop" || sub === "halt") {
        const sw = currentSwarm(ctx);
        if (!sw) {
          notify(ctx, "No active swarm to halt.", "info");
          return;
        }
        sw.active = false;
        sw.halted = false;
        sw.haltReason = null;
        clearInFlight(sessionKey(ctx), branchOf(ctx).length);
        const cp = await checkpointSwarm(ctx, sw, "Swarm halted by operator");
        notify(ctx, `Halted swarm ${sw.id}. Default OMP routing restored. ${cp}`, "info");
        return;
      }

      notify(ctx, `Unknown /drones subcommand '${sub}'. Run /drones help.`, "warning");
    },
  });

  return {
    restoreSwarm,
    rebindSwarm,
    reconcile: reconcileInFlight,
    compactionSummary(ctx: unknown): string | null {
      reconcileInFlight(ctx);
      const sw = currentSwarm(ctx);
      if (!sw) return null;
      const wave = sw.waves[sw.currentWave - 1];
      const openTasks = (wave?.tasks ?? []).filter(t => t.status !== "done").map(t => `${t.id}:${t.status}`);
      return `swarm ${sw.id} (${sw.active ? "active" : "paused"}, wave ${sw.currentWave}/${sw.waves.length}: ${openTasks.join(",") || "done"})`;
    },
    clearSession(key: string): void {
      swarms.delete(key);
      enforcedSessions.delete(key);
      clearInFlight(key, 0);
    },
  };
}
