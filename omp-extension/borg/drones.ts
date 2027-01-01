// Drones (/drones) — Borg swarm orchestration, OpenCode Go-first routing, concurrency, budgets,
// incremental waves, Collective checkpoint recovery, independent review gates, and human approval barriers.
//
// Non-interference invariant:
//   `before_subagent_spawn` returns `undefined` unless a `/drones` swarm is active on this branch
//   (or was recovered from the shared disk store for this cwd at session start — active swarms only,
//   attempted once per session; halted swarms require explicit `/drones recover`), so existing
//   qualified `omp-hybrid` and `omp-go` routers remain untouched during ordinary sessions.
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import {
  BORG_RANGES,
  WRITER_ROLES,
  DEFAULT_MAX_CONCURRENCY,
  DEFAULT_MAX_DISPATCHES,
  DEFAULT_MAX_FAILURES,
  DEFAULT_MAX_WAVES,
  bare,
  reportOutcome,
  checkApprovalGate,
  clampConcurrency,
  SELF_GRANT_LABEL,
  normalizeApprovedCommand,
  authorizeCommand,
  containedForm,
  containedInner,
  droneWriteRefusal,
  classifyDroneTool,
  droneGlobBase,
  dronePathCandidates,
  dronePathArgs,
  droneOpaquePath,
  droneReadRefusal,
  droneWritePathArgs,
  authorizeEval,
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

import { closeSync, existsSync, fstatSync, mkdirSync, openSync, readFileSync, readdirSync, renameSync, statSync, unlinkSync, utimesSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { homedir, userInfo } from "node:os";
import { dirname, join, normalize, resolve as resolvePath } from "node:path";
import { lstatSync, readlinkSync, realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

const USAGE_MAX_AGE_MS = 2 * 60_000;
const COOLDOWN_MS = 15 * 60_000;
const TASK_TEXT_TTL_MS = 10 * 60_000;
const MAX_PENDING_TASKS = 200;
/** brain.py borg_settings' default for droneTimeoutSeconds. */
const DEFAULT_DRONE_TIMEOUT_S = 1800;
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
  /** The operator settled its task by hand: it no longer counts toward the cap, but it is still at work. */
  detached?: boolean;
  /** Its session ended (/new): kept as a guard until this time (ms) unless it reports first. */
  drainUntil?: number;
};

export type SwarmWave = {
  index: number;
  name: string;
  tasks: WaveTask[];
};

export type HaltKind = "tokens" | "cost" | "dispatches" | "breaker" | "wave-failed" | "blocked" | "unmetered" | "stopped";

export type Verification = {
  status: "verified" | "rejected" | "unverified";
  reason: string;
  by: string[];
};

const HALT_KINDS: Record<string, true> = {
  tokens: true, cost: true, dispatches: true, breaker: true, "wave-failed": true, blocked: true, unmetered: true, stopped: true,
};

/** Persist a halt with the shared-store contract fields (kind, timestamp, unverified verification). */
export function markHalted(sw: SwarmState, kind: HaltKind, reason: string): void {
  sw.active = false;
  sw.halted = true;
  sw.haltKind = kind;
  sw.haltedAt = new Date().toISOString();
  sw.haltReason = reason;
  sw.verification = { status: "unverified", reason, by: [] };
}

/** Map a sharedStoreRefusal message to its halt kind; null means block-only. Only exhausted token/cost limits halt: the unmetered refusal is a settings fix (nothing spent) and stop is an operator request, so neither halts here. */
export function haltKindForRefusal(reason: string): HaltKind | null {
  if (/do not report usage/i.test(reason)) return null;
  if (/token limit/i.test(reason)) return "tokens";
  if (/spending limit/i.test(reason)) return "cost";
  return null;
}

/**
 * Where an absolute path leads, the way the kernel resolves it, one component
 * at a time: `..` applies to where a link led, and a link is followed even if
 * its target does not exist yet, since a write would create it there. null
 * for a link loop.
 */
function kernelPath(p: string): string | null {
  const todo = p.split("/");
  let at = "/";
  for (let links = 0; todo.length > 0;) {
    const seg = todo.shift() as string;
    if (!seg || seg === ".") continue;
    if (seg === "..") {
      at = dirname(at);
      continue;
    }
    const next = join(at, seg);
    let link: string | null = null;
    try {
      link = readlinkSync(next);
    } catch {
      // Not a link, or not there.
    }
    if (link === null) {
      at = next;
      continue;
    }
    if (++links > 40) return null;
    if (link.startsWith("/")) at = "/";
    todo.unshift(...link.split("/"));
  }
  return at;
}

/**
 * The one spelling of a workspace that missions are kept and compared by, in
 * both interfaces (brain.py `_workspace`: realpath(expanduser(cwd))): `ws/`,
 * `ws/../ws` and a link to ws are the same directory, so no spelling escapes
 * an operator's stop or opens a second mission beside the first.
 */
export function workspaceOf(cwd: string): string {
  let p = String(cwd);
  if (p === "~" || p.startsWith("~/")) p = homedir() + p.slice(1);
  if (!p.startsWith("/")) p = `${process.cwd()}/${p}`;
  try {
    return realpathSync.native(p);
  } catch {
    // Not there (yet), or a loop: resolve what exists, as Python's realpath does.
  }
  return kernelPath(p) ?? resolvePath(p);
}

/** Does a stored mission's cwd (older records: any spelling) name workspace `cwd`? */
export function sameWorkspace(stored: unknown, cwd: string): boolean {
  return typeof stored === "string" && stored !== "" && !stored.includes("\0") &&
    (stored === cwd || workspaceOf(stored) === workspaceOf(cwd));
}

const BLOCKED_COMMAND_MAX = 500; // brain.py _BLOCKED_COMMAND_MAX
const UNPRINTABLE = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u;
const SHOWN_ESCAPES: Record<string, string> = { "\n": "\\n", "\r": "\\r", "\t": "\\t", "\\": "\\\\" };
/** Shown as nothing or as a blank: NBSP and the other spaces (Zs, except a
 * plain space), Hangul and Braille fillers, default-ignorable code points. Mirrors brain.py _INVISIBLE. */
const INVISIBLE = /[\u00a0\u034f\u061c\u115f\u1160\u1680\u17b4\u17b5\u180b-\u180f\u2000-\u200f\u202a-\u202f\u205f-\u206f\u2800\u3000\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\u{1bca0}-\u{1bca3}\u{1d173}-\u{1d17a}\u{e0000}-\u{e0fff}]/u;
/** Combining marks that overlay the character before them (canonical class 1): always escaped. */
const OVERLAY = /[\u0334-\u0338\u1cd4\u1ce2-\u1ce8\u20d2\u20d3\u20d8-\u20da\u20e5\u20e6\u20ea\u20eb\u{10a39}\u{16af0}-\u{16af4}\u{1bc9e}\u{1d167}-\u{1d169}]/u;
const MARK = /^[\p{Mn}\p{Me}]$/u;
const SPACE_SEP = /^\p{Zs}$/u;

/** For each character (code point) of text, whether terminalSafe escapes it (brain.py _hidden_chars). */
function hiddenChars(chars: readonly string[]): boolean[] {
  let base = false; // the previous character shows, so a combining mark has one to sit on
  return chars.map(c => {
    let hide: boolean;
    if (MARK.test(c)) hide = !base || OVERLAY.test(c) || INVISIBLE.test(c);
    else {
      hide = UNPRINTABLE.test(c) || (SPACE_SEP.test(c) && c !== " ") || INVISIBLE.test(c);
      base = !hide && c !== " ";
    }
    if (hide) base = false;
    return hide;
  });
}

/** Text as it may be shown to the operator (brain.py terminal_safe): control, format (bidi), private and unassigned characters, line separators, blanks other than a plain space, fillers, default-ignorable code points, overlay marks and combining marks with nothing to sit on as escapes; when any is escaped, backslashes are doubled. */
export function terminalSafe(text: string, always = false): { text: string; escaped: boolean } {
  const chars = [...text];
  const hidden = hiddenChars(chars);
  // always: backslashes, line breaks and tabs escaped even when nothing is
  // hidden (a command shown for a decision: a backslash-n and a line break
  // must never look the same). Mirrors brain.py terminal_safe.
  if (!hidden.some(Boolean) && !(always && chars.some(c => c in SHOWN_ESCAPES))) return { text, escaped: false };
  let out = "";
  chars.forEach((c, k) => {
    if (c in SHOWN_ESCAPES) out += SHOWN_ESCAPES[c];
    else if (hidden[k]) {
      const n = c.codePointAt(0) ?? 0;
      out += n < 0x100 ? `\\x${n.toString(16).padStart(2, "0")}` : n < 0x10000 ? `\\u${n.toString(16).padStart(4, "0")}` : `\\U${n.toString(16).padStart(8, "0")}`;
    } else out += c;
  });
  return { text: out, escaped: true };
}

/** What /drones status last showed each approval would cover (swarm/task ->
 * digest and words of the blocked command): /drones approve refuses when the
 * store's blocked command changed since, so the approval is never bound to a
 * command the operator was not shown. */
const shownApprovals = new Map<string, string>();
function approvalShownAs(t: { blockedCommand?: unknown; blockedCommandDigest?: unknown }): string {
  return `${String(t.blockedCommandDigest ?? "")}\0${String(t.blockedCommand ?? "")}`;
}

/** What an approval of this task covers, for the operator deciding it (brain.py approval_scope): the exact blocked command (escaped), or why it is not shown. */
export function approvalScope(t: { blockedCommand?: unknown; blockedCommandDigest?: unknown }): string {
  const shown = typeof t.blockedCommand === "string" ? t.blockedCommand : "";
  const digest = typeof t.blockedCommandDigest === "string" && t.blockedCommandDigest !== "";
  if (!shown) {
    return digest ? "covers one command whose words were not recorded; it cannot be shown"
      : "no blocked command is recorded: covers any one command gated for these reasons";
  }
  if (shown.startsWith("[blocked command withheld")) {
    return "the blocked command is withheld: the Collective secret scanner flagged it, so it is not shown; " +
      (digest ? "the approval covers only that command (by its digest)" : "no digest was recorded, so no command will match this approval");
  }
  const safe = terminalSafe(shown, true);
  const cut = shown.length >= BLOCKED_COMMAND_MAX;
  const head = cut ? `covers one command; only its first ${BLOCKED_COMMAND_MAX} characters were recorded${digest ? " (the whole command is bound by its digest)" : ""}`
    : "covers exactly this command, character for character (the re-run drone is told to run it verbatim)";
  // eslint-disable-next-line no-control-regex
  const ascii = /^[\x00-\x7f]*$/.test(safe.text) ? "" : ` [CONTAINS NON-ASCII CHARACTERS, which may look like others; with them escaped: ${asciiEscaped(safe.text)}]`;
  return `${head}${safe.escaped ? " (shown escaped: \\n is a line break, \\t a tab, \\\\ a backslash)" : ""}: ${safe.text}${cut ? " [...cut]" : ""}${ascii}`;
}

/** Non-ASCII characters as \\x.., \\u.... or \\U........ (Python's backslashreplace). */
function asciiEscaped(text: string): string {
  let out = "";
  for (const c of text) {
    const n = c.codePointAt(0) ?? 0;
    out += n < 0x80 ? c : n < 0x100 ? `\\x${n.toString(16).padStart(2, "0")}` : n < 0x10000 ? `\\u${n.toString(16).padStart(4, "0")}` : `\\U${n.toString(16).padStart(8, "0")}`;
  }
  return out;
}

const REVIEW_ROLES = new Set(["auditor", "sentinel"]); // brain.py _QUEEN_REVIEW_ROLES

function allTasks(sw: SwarmState): Array<Record<string, unknown>> {
  return (Array.isArray(sw.waves) ? sw.waves : []).flatMap(w => (Array.isArray(w?.tasks) ? w.tasks : []) as unknown as Array<Record<string, unknown>>);
}

/** Has a drone ever worked on this task (brain.py _queen_dispatched)? A stopped or cancelled drone goes back to pending, but what it changed in the workspace stays. */
function workedOn(t: Record<string, unknown>): boolean {
  return ["running", "done", "failed", "blocked"].includes(String(t.status)) || Number(t.attempts ?? 0) > 0 ||
    ["startedAt", "finishedAt", "usage", "result", "jobId", "interrupted", "agentName"].some(k => Boolean(t[k]));
}

/** Work of a mission whose independent reviewer has not run: finished work, and any work a drone began in a role that may change files (brain.py _queen_unaudited counts a reader's too; here the operator can still --supersede). */
function unauditedWork(sw: SwarmState): string[] {
  const placed = (Array.isArray(sw.waves) ? sw.waves : []).flatMap((w, wave) =>
    ((Array.isArray(w?.tasks) ? w.tasks : []) as unknown as Array<Record<string, unknown>>).map(t => ({ t, wave })));
  const reviewers = placed.filter(p => REVIEW_ROLES.has(String(p.t.role)));
  return placed
    .filter(({ t }) => !REVIEW_ROLES.has(String(t.role)) &&
      (t.status === "done" || (workedOn(t) && (WRITER_ROLES as Record<string, boolean>)[String(t.role)] !== false)))
    .filter(p => !reviewers.some(r => reviewedAfter(r.t, r.wave, p.t, p.wave)))
    .map(({ t }) => String(t.id));
}

/** The latest time a drone is recorded working on this task, or NaN (brain.py _queen_last_activity). */
function lastActivity(t: Record<string, unknown>): number {
  const times = ["finishedAt", "startedAt", "heartbeatAt"]
    .map(k => (typeof t[k] === "string" ? Date.parse(t[k] as string) : NaN)).filter(n => !Number.isNaN(n));
  return times.length ? Math.max(...times) : NaN;
}

/** Does finished reviewer `r` (wave `rw`) cover task `t` (wave `tw`)? Only a review that came after the work: a later wave and, where both are recorded, finished after the task's last activity (brain.py _queen_reviewed). An auditor that ran before the builder reviewed none of its change. */
function reviewedAfter(r: Record<string, unknown>, rw: number, t: Record<string, unknown>, tw: number): boolean {
  if (r.status !== "done" || rw <= tw) return false;
  if (Array.isArray(r.reviews) && r.reviews.length > 0 && !r.reviews.includes(t.id)) return false;
  const done = typeof r.finishedAt === "string" ? Date.parse(r.finishedAt) : NaN;
  const last = lastActivity(t);
  return Number.isNaN(done) || Number.isNaN(last) || done > last;
}

/** Does the mission govern this session's subagents? One the operator ended with `/drones stop` stays halted in the store, which holds the Queen, but releases the session. */
function engaged(sw: SwarmState): boolean {
  return sw.active || (sw.halted === true && !(sw.routingReleased && sw.stopRequested));
}

/** Contract status label: ACTIVE / HALTED, else COMPLETE unless review is required and unverified. */
export function swarmStatusLabel(sw: SwarmState): string {
  if (sw.active) return "ACTIVE";
  if (sw.halted) return "HALTED";
  const complete = sw.waves.length > 0 && sw.waves.every(w => w.tasks.length > 0 && w.tasks.every(t => t.status === "done"));
  if (!complete) return "STAGED";
  if (sw.reviewRequired && sw.verification?.status !== "verified") {
    return sw.verification?.status === "rejected" ? "REJECTED" : "UNVERIFIED";
  }
  return "COMPLETE";
}

export type SwarmState = {
  id: string;
  goal: string;
  cwd: string;
  active: boolean;
  halted?: boolean;
  haltReason?: string | null;
  haltKind?: HaltKind | string | null;
  haltedAt?: string | null;
  checkpoint?: Record<string, unknown> | null;
  reviewRequired?: boolean;
  verification?: Verification;
  sources?: string[];
  /** Other repositories the mission asked to read; written only by brain.py. */
  repositories?: Record<string, unknown>[];
  /** Deployed to use only a provider on this machine: never run by OMP. */
  rehearsal?: boolean;
  policy: SwarmPolicy;
  maxConcurrency: number;
  maxDispatches: number;
  maxFailures: number;
  /** Automatic dispatch/wave progression without per-wave human commands. Default true. */
  autonomy: boolean;
  /** Final dispatch slots protected for auditor/sentinel roles. */
  reserveReview: number;
  dispatchesUsed: number;
  failures: number;
  currentWave: number;
  waves: SwarmWave[];
  objective: string | null;
  lastCheckpoint: string | null;
  updatedAt: string;
  // Shared-store extension fields written by the standalone Queen
  // (brain swarm / unimatrix). Preserved on every OMP write so neither
  // interface loses the other's updates; see docs/ascension/ARCHITECTURE.md.
  stopRequested?: boolean;
  /** Stopped with `/drones stop`: this session's subagents run without the mission. */
  routingReleased?: boolean;
  /** The Queen's own stop, which she may correct; gone once the operator stops or resumes it. */
  stoppedBy?: "queen";
  maxCostUsd?: number | null;
  maxTokens?: number | null;
  taskRetries?: number;
  usage?: {
    promptTokens: number; completionTokens: number; costUsd: number; costKnown?: boolean; reported?: number;
    estimatedCostUsd?: number; subscriptionTokens?: number; unknownCostTokens?: number; unreported?: number;
  };
  origin?: string;
  replaces?: string;
  droneExecutor?: string;
  droneTimeoutSeconds?: number;
  createdAt?: string;
};

/** Refusal from the standalone Queen's spending/stop fields, honoured by OMP too. */
export type GlobalLimits = {
  globalMaxCostUsdPerDay?: number;
  globalMaxTokensPerDay?: number;
  allowUnmeteredDrones?: boolean;
  /** Today's totals from the shared ledger (index/swarms/usage-ledger.jsonl). */
  today?: { costUsd: number; promptTokens: number; completionTokens: number };
};

/** Sum the shared usage ledger since UTC midnight (same file the brain Queen writes). */
export function ledgerToday(
  text: string, now = new Date(), own?: { since: string; mission: string }, apart: BudgetGrant[] = [],
): { costUsd: number; promptTokens: number; completionTokens: number } {
  const since = own?.since ?? `${now.toISOString().slice(0, 10)}T00:00:00`;
  const out = { costUsd: 0, promptTokens: 0, completionTokens: 0 };
  const count = (v: unknown): number => {
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? n : 0;
  };
  // Outstanding reservations (written before a provider call, settled by a
  // later call/release row for the same id) count as spent tokens today.
  const outstanding = new Map<string, number>();
  const granted = new Set<string>(); // reserved under a grant in `apart`
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    try {
      const e = JSON.parse(line);
      if (!e || typeof e !== "object") continue;
      if (String(e.kind ?? "").startsWith("queen")) continue; // The Queen has her own limits.
      if (own && e.swarm !== own.mission) continue;
      const id = typeof e.id === "string" && e.id ? e.id : null;
      const at = String(e.at ?? "");
      // A call belongs where it was reserved, whenever it ends.
      const known = id !== null && outstanding.has(id);
      if (e.kind === "call" || e.kind === "release") {
        if (id) outstanding.delete(id);
      }
      if (at < since || (id !== null && granted.has(id))) continue;
      if (!known && apart.some(g => g.mission === e.swarm && g.from <= at && at < g.until)) {
        if (e.kind === "reserve" && id) granted.add(id);
        continue;
      }
      if (e.kind === "reserve") {
        if (id) outstanding.set(id, (outstanding.get(id) ?? 0) + count(e.reservedTokens));
        continue;
      }
      out.promptTokens += count(e.promptTokens);
      out.completionTokens += count(e.completionTokens);
      out.costUsd += count(e.costUsd) + count(e.estimatedCostUsd);
    } catch {
      // A torn last line from a concurrent append: skip it.
    }
  }
  for (const tokens of outstanding.values()) out.promptTokens += tokens;
  return out;
}

export type BudgetGrant = {
  id: string; mission: string | null; from: string; until: string; tokens: number; usd: number; usedTokens: number; usedUsd: number;
};

/** Budget extensions for drones a human recorded (brain.py _budget_grants; this
 * side only reads them). A row that does not parse grants nothing. */
export function budgetGrants(text: string): BudgetGrant[] {
  const out = new Map<string, BudgetGrant>();
  // Python's isoformat keeps microseconds: compare in its form, UTC only.
  const time = (v: unknown): string | null =>
    typeof v === "string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{6})?\+00:00$/.test(v) ? v : null;
  const amount = (v: unknown, max: number): number | null =>
    v === undefined || v === null ? 0 : typeof v === "number" && v > 0 && v <= max ? v : null;
  for (const line of text.split("\n")) {
    let e: Record<string, unknown>;
    try {
      e = rec(JSON.parse(line));
    } catch {
      continue;
    }
    if (typeof e.id !== "string") continue;
    const from = time(e.at);
    const known = out.get(e.id);
    if (e.kind === "revoke" && known) {
      if ((from ?? known.from) < known.until) known.until = from ?? known.from;
      continue;
    }
    const until = time(e.until);
    const tokens = amount(e.tokens, 20_000_000);
    const usd = amount(e.usd, 10_000);
    const mission = e.mission ?? null;
    if (e.kind !== "grant" || known || e.pool !== "global" || !from || !until || tokens === null || usd === null) continue;
    if (!Number.isInteger(tokens) || (mission !== null && (typeof mission !== "string" || !mission))) continue;
    const nextDay = `${new Date(Date.parse(`${from.slice(0, 10)}T00:00:00Z`) + 86_400_000).toISOString().slice(0, 10)}T00:00:00+00:00`;
    out.set(e.id, { id: e.id, mission: mission as string | null, from, until: mission === null && nextDay < until ? nextDay : until,
      tokens, usd, usedTokens: Number(e.usedTokens) || 0, usedUsd: Number(e.usedUsd) || 0 });
  }
  return [...out.values()];
}

/** Daily limits as they apply now to one mission, and the usage they are
 * checked against. Mirrors brain.py _day_limits. */
export function withGrants(limits: GlobalLimits, grants: BudgetGrant[], ledger: string, mission: string, now = new Date()): GlobalLimits {
  const at = now.toISOString().replace(/\.(\d{3})Z$/, ".$1999+00:00");
  const active = grants.filter(g => g.from <= at && at < g.until);
  const out = { ...limits };
  const mine = active.filter(g => g.mission === mission);
  if (mine.length > 0) {
    if (out.globalMaxTokensPerDay !== undefined) out.globalMaxTokensPerDay = mine.reduce((n, g) => n + g.tokens, 0);
    if (out.globalMaxCostUsdPerDay !== undefined) out.globalMaxCostUsdPerDay = mine.reduce((n, g) => n + g.usd, 0);
    out.today = ledgerToday(ledger, now, { since: mine[0].from, mission });
    return out;
  }
  for (const g of active) {
    if (g.mission !== null) continue;
    if (out.globalMaxTokensPerDay !== undefined && g.tokens) {
      out.globalMaxTokensPerDay = Math.max(out.globalMaxTokensPerDay, g.usedTokens) + g.tokens;
    }
    if (out.globalMaxCostUsdPerDay !== undefined && g.usd) {
      out.globalMaxCostUsdPerDay = Math.max(out.globalMaxCostUsdPerDay, g.usedUsd) + g.usd;
    }
  }
  out.today = ledgerToday(ledger, now, undefined, grants.filter(g => g.mission !== null));
  return out;
}

/** Rehearsal (harness/provider.py `offline`): nothing may call a provider beyond this machine. */
export function offline(env: Record<string, string | undefined> = process.env): boolean {
  if ((env.UNIMATRIX_OFFLINE ?? "").trim()) return true;
  try {
    return ["localhost", "127.0.0.1", "[::1]"].includes(new URL((env.UNIMATRIX_BASE_URL ?? "").trim()).hostname);
  } catch {
    return false;
  }
}

export function sharedStoreRefusal(sw: SwarmState, limits: GlobalLimits = {}): string | null {
  if (sw.stopRequested) return "Swarm stop requested by operator. Resume it from Unimatrix or start a new swarm.";
  if (sw.repositories?.length) {
    return "This mission reads other repositories, which only Unimatrix drones can do. Decide on each request with `brain swarm approve` or in the web UI, then run it with `brain swarm run`.";
  }
  if (sw.rehearsal || offline()) return "This is a rehearsal: OMP drones would call live providers. Run it with `brain swarm run`.";
  // OMP in-process drones report no provider usage, so a cost or token
  // limit cannot be enforced for them: refuse rather than overspend.
  const limited = typeof sw.maxCostUsd === "number" || typeof sw.maxTokens === "number" ||
    typeof limits.globalMaxCostUsdPerDay === "number" || typeof limits.globalMaxTokensPerDay === "number";
  if (limited && limits.allowUnmeteredDrones !== true) {
    return "Spending or token limits are set, but OMP drones do not report usage, so the limits could not be enforced. Run the mission through the Unimatrix Queen (droneExecutor \"unimatrix\") or set allowUnmeteredDrones true.";
  }
  const g = limits.today;
  if (g && typeof limits.globalMaxCostUsdPerDay === "number" && g.costUsd >= limits.globalMaxCostUsdPerDay) {
    return `Daily spending limit reached across all missions ($${g.costUsd.toFixed(4)} of $${limits.globalMaxCostUsdPerDay.toFixed(4)}).`;
  }
  if (g && typeof limits.globalMaxTokensPerDay === "number" && g.promptTokens + g.completionTokens >= limits.globalMaxTokensPerDay) {
    return `Daily token limit reached across all missions (${g.promptTokens + g.completionTokens}/${limits.globalMaxTokensPerDay}).`;
  }
  const u = sw.usage;
  if (u && typeof sw.maxCostUsd === "number" && u.costUsd >= sw.maxCostUsd) {
    return `Swarm spending limit reached ($${u.costUsd.toFixed(4)} of $${sw.maxCostUsd.toFixed(4)}).`;
  }
  if (u && typeof sw.maxTokens === "number" && u.promptTokens + u.completionTokens >= sw.maxTokens) {
    return `Swarm token limit reached (${u.promptTokens + u.completionTokens}/${sw.maxTokens}).`;
  }
  return null;
}

export type DronesDeps = {
  stateFor: (ctx: unknown) => SessionState;
  checkpointViaCli: (ctx: unknown, objective: string, summary: string, source?: string) => Promise<{ ok: boolean; detail: string }>;
  /** Shared on-disk swarm store (OMP extension and standalone `brain swarm` read the same files). */
  swarmDir?: string;
  /** The `brain` command, which compares quoted evidence with its source. */
  brainBin?: string;
  /** The contained executor (bin/borg-sandbox); tests may point elsewhere. */
  sandboxBin?: string;
  /** Override the sandbox probe ("sandbox" | "disabled" | "off"); tests only. */
  sandboxMode?: () => "sandbox" | "disabled" | "off";
  /** The authorization config (default /etc/collective/authority.json); tests only. */
  authorityConfig?: string;
};

/** Fixed, root-owned: its presence means authorization is enforced (docs/security/AUTHORITY.md). */
export const AUTHORITY_CONFIG = "/etc/collective/authority.json";
export const AUTHORITY_NOT_ENFORCED = "authorization not enforced (single user)";

/** A drone in this process: an OMP subagent, or a whole OMP session started
 * as a drone by the Queen's omp executor (BORG_DRONE=1 in its environment). */
function isDroneContext(ctx: unknown): boolean {
  return !isMain(ctx) || process.env.BORG_DRONE === "1";
}


export type BorgSettings = {
  autonomy: boolean;
  maxConcurrency: number;
  maxDispatches: number;
  maxFailures: number;
  maxWaves: number;
  reserveReview: number;
};

export const DEFAULT_BORG_SETTINGS: BorgSettings = {
  autonomy: true,
  maxConcurrency: DEFAULT_MAX_CONCURRENCY,
  maxDispatches: DEFAULT_MAX_DISPATCHES,
  maxFailures: DEFAULT_MAX_FAILURES,
  maxWaves: DEFAULT_MAX_WAVES,
  reserveReview: 1,
};

export type DronesController = {
  restoreSwarm: (ctx: unknown) => SwarmState | null;
  rebindSwarm: (ctx: unknown) => SwarmState | null;
  reconcile: (ctx: unknown) => void;
  compactionSummary: (ctx: unknown) => string | null;
  jobsCancelled: (key: string) => void;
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

/**
 * Facts other processes (the brain Queen, the web UI, another OMP session)
 * may have recorded since this process last read the store, which a stale
 * in-memory copy must never erase: a stop request, a human approval or
 * rejection, a spent approval, a cancel request, and usage counters. Each
 * only ever moves one way, so merging them is safe without a full reload.
 * A halt is one of them (a spending limit, the circuit breaker or a blocked
 * wave recorded by another process): only an explicit resume (`resumed`, the
 * operator's recover) lifts it. Dispatch and failure counts never go back
 * either, except that a resume starts the failure count again.
 */
export function mergeMonotonicFacts(ours: SwarmState, disk: SwarmState, resumed = false): void {
  const o = ours as unknown as Record<string, unknown>;
  const d = disk as unknown as Record<string, unknown>;
  if (d.halted === true && !resumed && o.halted !== true) {
    o.active = false;
    o.halted = true;
    for (const k of ["haltReason", "haltKind", "haltedAt", "verification"]) if (d[k] !== undefined) o[k] = d[k];
  }
  const count = (v: unknown) => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0);
  o.dispatchesUsed = Math.max(count(o.dispatchesUsed), count(d.dispatchesUsed));
  if (!resumed) o.failures = Math.max(count(o.failures), count(d.failures));
  if (d.stopRequested === true) {
    o.stopRequested = true;
    if (d.halted === true) { // stopped and settled: only a resume, never a stale copy, reopens it
      o.active = false;
      for (const k of ["halted", "haltReason", "haltKind", "haltedAt"]) o[k] = d[k];
      if (d.routingReleased === true) o.routingReleased = true;
    }
  }
  if (d.stoppedBy !== "queen") delete o.stoppedBy;
  if (d.rehearsal === true) o.rehearsal = true;
  const maxUsage = (a: unknown, b: unknown): Record<string, number> | undefined => {
    const ra = (a && typeof a === "object" ? a : {}) as Record<string, unknown>;
    const rb = (b && typeof b === "object" ? b : {}) as Record<string, unknown>;
    const out: Record<string, number> = {};
    for (const k of new Set([...Object.keys(ra), ...Object.keys(rb)])) {
      const va = typeof ra[k] === "number" && Number.isFinite(ra[k]) ? (ra[k] as number) : undefined;
      const vb = typeof rb[k] === "number" && Number.isFinite(rb[k]) ? (rb[k] as number) : undefined;
      if (va !== undefined || vb !== undefined) out[k] = Math.max(va ?? -Infinity, vb ?? -Infinity);
    }
    return Object.keys(out).length ? out : undefined;
  };
  const u = maxUsage(o.usage, d.usage);
  if (u) o.usage = u;
  // Halt/review facts: fill missing details from disk only while we are
  // halted ourselves, so an explicit recover (halted=false) can clear them.
  if (o.halted === true) {
    if (o.haltKind === undefined && d.haltKind !== undefined) o.haltKind = d.haltKind;
    if (o.haltedAt === undefined && d.haltedAt !== undefined) o.haltedAt = d.haltedAt;
    if (o.verification === undefined && d.verification !== undefined) o.verification = d.verification;
    if (o.checkpoint === undefined && d.checkpoint !== undefined) o.checkpoint = d.checkpoint;
  }
  if (d.reviewRequired === true) o.reviewRequired = true;
  if (d.repositories === undefined) delete o.repositories;
  else o.repositories = d.repositories;
  if (Array.isArray(d.sources) && d.sources.length > 0) {
    const ours = Array.isArray(o.sources) ? (o.sources as string[]) : [];
    o.sources = [...ours, ...(d.sources as string[]).filter(s => !ours.includes(s))];
  }
  const diskTasks = new Map<string, Record<string, unknown>>();
  (disk.waves ?? []).forEach((w, wi) => (w.tasks ?? []).forEach(t => diskTasks.set(`${wi}:${t.id}`, t as unknown as Record<string, unknown>)));
  (ours.waves ?? []).forEach((w, wi) => (w.tasks ?? []).forEach(task => {
    const t = task as unknown as Record<string, unknown>;
    const dt = diskTasks.get(`${wi}:${task.id}`);
    if (!dt) return;
    if (dt.rejected === true) {
      t.rejected = true;
      t.approved = false;
      if (t.status !== "running" && t.status !== "done") {
        t.status = "failed";
        if (typeof dt.note === "string") t.note = dt.note;
      }
    } else if (typeof dt.approvedAt === "string" && (typeof t.approvedAt !== "string" || dt.approvedAt > t.approvedAt)) {
      // A newer human approval (re-approval clears approvedConsumed) wins whole.
      t.approved = dt.approved === true;
      t.approvedAt = dt.approvedAt;
      if (typeof dt.approvedBy === "string") t.approvedBy = dt.approvedBy;
      if (dt.approvedConsumed === true) t.approvedConsumed = true;
      else delete t.approvedConsumed;
    } else {
      if (dt.approved === true && t.rejected !== true) t.approved = true;
      if (dt.approvedConsumed === true && dt.approvedAt === t.approvedAt) t.approvedConsumed = true;
    }
    if (dt.cancelRequested === true) t.cancelRequested = true;
    // Written only by the Python metering of a running drone: a stale copy
    // here would lose calls it already counted.
    for (const k of ["meter", "tokenBudget", "blockedCommand", "blockedCommandDigest"] as const) {
      if (dt[k] === undefined) delete t[k];
      else t[k] = dt[k];
    }
    const tu = maxUsage(t.usage, dt.usage);
    if (tu) {
      // maxUsage keeps numerics only; restore the string cost basis (disk wins).
      const du = rec(dt.usage);
      const ou = rec(t.usage);
      const basis = ["actual", "subscription", "estimated", "unknown"];
      const picked = typeof du.costBasis === "string" && basis.includes(du.costBasis)
        ? du.costBasis
        : typeof ou.costBasis === "string" && basis.includes(ou.costBasis) ? ou.costBasis : undefined;
      if (picked) (tu as Record<string, unknown>).costBasis = picked;
      t.usage = tu;
    }
  }));
}

export function hydrateSwarm(raw: unknown, cwd: string): SwarmState | null {
  const d = rec(raw);
  if (!sameWorkspace(d.cwd, cwd) || typeof d.id !== "string" || typeof d.goal !== "string") return null;
  if (!Array.isArray(d.waves)) return null;
  cwd = workspaceOf(cwd); // an older record is rewritten in the one spelling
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
    autonomy: d.autonomy !== false,
    reserveReview: typeof d.reserveReview === "number" && d.reserveReview >= 0 ? Math.min(BORG_RANGES.reserveReview[1], Math.floor(d.reserveReview)) : 1,
    dispatchesUsed: typeof d.dispatchesUsed === "number" && d.dispatchesUsed >= 0 ? Math.floor(d.dispatchesUsed) : 0,
    failures: typeof d.failures === "number" && d.failures >= 0 ? Math.floor(d.failures) : 0,
    currentWave: typeof d.currentWave === "number" && d.currentWave >= 1 ? Math.floor(d.currentWave) : 1,
    waves: d.waves as SwarmWave[],
    objective: typeof d.objective === "string" ? d.objective : null,
    lastCheckpoint: typeof d.lastCheckpoint === "string" ? d.lastCheckpoint : null,
    updatedAt: typeof d.updatedAt === "string" ? d.updatedAt : new Date().toISOString(),
    ...sharedExtensionFields(d),
  };
}

function sharedExtensionFields(d: Record<string, unknown>): Partial<SwarmState> {
  const out: Partial<SwarmState> = {};
  const num = (v: unknown) => typeof v === "number" && Number.isFinite(v) && v >= 0;
  // Shared-store contract fields written by either Queen (see ARCHITECTURE.md):
  // halt kind/timestamp, runner checkpoint object, review gate, verification, sources.
  if (typeof d.haltKind === "string" && Object.hasOwn(HALT_KINDS, d.haltKind)) out.haltKind = d.haltKind as HaltKind;
  else if (d.haltKind === null) out.haltKind = null;
  if (typeof d.haltedAt === "string") out.haltedAt = String(d.haltedAt).slice(0, 40);
  else if (d.haltedAt === null) out.haltedAt = null;
  if (d.checkpoint && typeof d.checkpoint === "object" && !Array.isArray(d.checkpoint)) {
    try {
      const json = JSON.stringify(d.checkpoint);
      if (json.length <= 16 * 1024) out.checkpoint = JSON.parse(json) as Record<string, unknown>;
    } catch {
      // Unserialisable checkpoint: drop it rather than failing hydration.
    }
  } else if (d.checkpoint === null) {
    out.checkpoint = null;
  }
  if (typeof d.reviewRequired === "boolean") out.reviewRequired = d.reviewRequired;
  if (d.verification && typeof d.verification === "object" && !Array.isArray(d.verification)) {
    const v = rec(d.verification);
    if (v.status === "verified" || v.status === "rejected" || v.status === "unverified") {
      out.verification = {
        status: v.status,
        reason: typeof v.reason === "string" ? String(v.reason).slice(0, 500) : "",
        by: Array.isArray(v.by)
          ? v.by.filter((x): x is string => typeof x === "string").map(x => x.slice(0, 120)).slice(0, 20)
          : [],
      };
    }
  }
  if (Array.isArray(d.sources)) {
    out.sources = d.sources
      .filter((x): x is string => typeof x === "string")
      .map(x => x.slice(0, 200))
      .slice(0, 50);
  }
  if (Array.isArray(d.repositories)) {
    out.repositories = d.repositories.filter((x): x is Record<string, unknown> => typeof x === "object" && x !== null);
  }
  if (d.stopRequested === true) out.stopRequested = true;
  if (d.routingReleased === true) out.routingReleased = true;
  if (d.stoppedBy === "queen") out.stoppedBy = "queen";
  if (d.rehearsal === true) out.rehearsal = true;
  if (num(d.maxCostUsd)) out.maxCostUsd = d.maxCostUsd as number;
  if (num(d.maxTokens)) out.maxTokens = Math.floor(d.maxTokens as number);
  if (num(d.taskRetries)) out.taskRetries = Math.min(BORG_RANGES.taskRetries[1], Math.floor(d.taskRetries as number));
  if (num(d.droneTimeoutSeconds)) {
    const [least, most] = BORG_RANGES.droneTimeoutSeconds;
    out.droneTimeoutSeconds = Math.min(most, Math.max(least, Math.floor(d.droneTimeoutSeconds as number)));
  }
  for (const k of ["origin", "replaces", "droneExecutor", "createdAt"] as const) {
    if (typeof d[k] === "string") (out as Record<string, unknown>)[k] = String(d[k]).slice(0, 120);
  }
  // Recovery state written by the Python Queen: who drives the mission and
  // whether it was parked. An OMP write (an approval spent by a drone) must
  // not erase it, or a later crash would go unrecovered.
  const ident = (v: unknown) => {
    const r = rec(v);
    if (typeof r.pid !== "number" || !Number.isInteger(r.pid)) return undefined;
    const o: Record<string, unknown> = { pid: r.pid };
    for (const k of ["boot", "start", "at"]) if (typeof r[k] === "string") o[k] = String(r[k]).slice(0, 80);
    return o;
  };
  const runner = ident(d.runner);
  if (runner) (out as Record<string, unknown>).runner = runner;
  if (d.parked && typeof d.parked === "object") {
    const pk = rec(d.parked);
    (out as Record<string, unknown>).parked = {
      at: typeof pk.at === "string" ? pk.at.slice(0, 40) : new Date().toISOString(),
      reason: typeof pk.reason === "string" ? pk.reason.slice(0, 160) : "parked",
    };
  }
  if (d.usage && typeof d.usage === "object") {
    const u = rec(d.usage);
    const unknownCostTokens = num(u.unknownCostTokens) ? Math.floor(u.unknownCostTokens as number) : 0;
    const unreported = num(u.unreported) ? Math.floor(u.unreported as number) : 0;
    out.usage = {
      promptTokens: num(u.promptTokens) ? Math.floor(u.promptTokens as number) : 0,
      completionTokens: num(u.completionTokens) ? Math.floor(u.completionTokens as number) : 0,
      costUsd: num(u.costUsd) ? (u.costUsd as number) : 0,
      // Cost is unknown whenever tokens were unpriced or a drone never reported.
      costKnown: u.costKnown !== false && unknownCostTokens === 0 && unreported === 0,
      reported: num(u.reported) ? Math.floor(u.reported as number) : 0,
    };
    if (num(u.estimatedCostUsd)) out.usage.estimatedCostUsd = u.estimatedCostUsd as number;
    if (num(u.subscriptionTokens)) out.usage.subscriptionTokens = Math.floor(u.subscriptionTokens as number);
    if (num(u.unknownCostTokens)) out.usage.unknownCostTokens = unknownCostTokens;
    if (num(u.unreported)) out.usage.unreported = unreported;
  }
  return out;
}

export function registerDrones(pi: ExtensionAPI, deps: DronesDeps): DronesController {
  const swarms = new Map<string, SwarmState | null>();
  const enforcedSessions = new Set<string>();
  const pendingTaskTexts = new Map<string, PendingTaskMeta>();
  const pendingJobIds = new Map<string, string>();
  const spawningKeys = new Set<string>();
  const pendingKills = new Map<string, string>();
  const inFlightBySession = new Map<string, Map<string, InFlightDrone>>();
  /** Stopped with drones still at work: released when the last one has reported, so that it stays contained until then. */
  const releasing = new Set<string>();
  /** Shut down while drones of it drained: dropped when the last one has gone. */
  const closedSessions = new Set<string>();
  const branchCursorBySession = new Map<string, number>();
  const failedAt = new Map<string, number>();
  const wrote = new Set<string>();
  const dispatches = new Map<string, number>();
  let spawnSeq = 0;
  const diskFallbackAttempted = new Set<string>();
  /** Which main session made a `task` tool call ("" when two sessions used one id): a subagent it spawned is that session's. */
  const taskCallSession = new Map<string, string>();
  function noteTaskCall(callId: string, key: string): void {
    if (!callId) return;
    const had = taskCallSession.get(callId);
    taskCallSession.delete(callId);
    taskCallSession.set(callId, had === undefined || had === key ? key : "");
    while (taskCallSession.size > 1000) {
      const oldest = taskCallSession.keys().next().value;
      if (oldest === undefined) break;
      taskCallSession.delete(oldest);
    }
  }

  // --- Shared on-disk swarm store -------------------------------------------
  // Branch entries alone die with the session and are invisible to standalone
  // Unimatrix (`brain swarm`). Every persist also writes `<swarmDir>/<id>.json`
  // atomically so OMP and the brain CLI share one recoverable state.
  function swarmDirOf(): string {
    return deps.swarmDir ?? process.env.BORG_SWARM_DIR ?? join(homedir(), "collective", "index", "swarms");
  }

  // --- Authority (docs/security/AUTHORITY.md) --------------------------------
  // Level 0 (no /etc/collective/authority.json): unchanged, labelled "not
  // enforced". Enforced: every human act and every consumer goes through
  // `brain authority ...` (Node has no SO_PEERCRED; brain.py checks that the
  // daemon's socket is served by its own user). Any failure fails closed.
  // The config path comes from code (deps, for tests), never the environment.
  function authorityEnforced(): boolean {
    try {
      lstatSync(deps.authorityConfig ?? AUTHORITY_CONFIG);
      return true;
    } catch (e) {
      return (e as NodeJS.ErrnoException).code !== "ENOENT"; // cannot tell: enforced, fail closed
    }
  }

  type AuthorityAnswer = { ok: boolean; reason?: string; [k: string]: unknown };

  function authorityRun(args: string[], input?: string): AuthorityAnswer {
    if (!deps.brainBin) return { ok: false, reason: "the brain command is not configured, so authorization cannot be verified" };
    const r = spawnSync(deps.brainBin, ["authority", ...args], {
      encoding: "utf8", timeout: 15_000, input: input ?? "",
      env: { ...process.env, BORG_SWARM_DIR: swarmDirOf() },
    });
    const line = String(r.stdout ?? "").trim().split("\n").pop() ?? "";
    let out: AuthorityAnswer | null = null;
    try {
      const v = JSON.parse(line) as unknown;
      if (typeof v === "object" && v !== null && typeof (v as AuthorityAnswer).ok === "boolean") out = v as AuthorityAnswer;
    } catch {
      // no answer
    }
    if (out && r.status === 0) return out;
    // Both are required: exit status 0 and the JSON answer. Anything else
    // (a crash after printing, a signal, a refusal) counts as no.
    if (out) return { ...out, ok: false, reason: String(out.reason ?? `brain authority ${args[0]} exited with ${r.status ?? r.signal}`) };
    return { ok: false, reason: `authorization cannot be verified (brain authority ${args[0]} gave no answer${r.error ? `: ${r.error.message}` : ""})` };
  }

  /** Stops the operator gave here that the daemon has not recorded yet (it
   * was busy or unreachable): sent again at every hold check; while one is
   * unconfirmed its mission and its workspace (and what lies inside or
   * around it, not at / or a home directory, as brain.py) are held (fail
   * closed). This map lives only as long as this process: `brain authority
   * stop` also keeps each unconfirmed stop in the store (authorityStopPending)
   * and in the stop queue (docs/security/AUTHORITY.md), which outlive it. */
  const unconfirmedStops = new Map<string, { workspace: string }>();
  /** Same directory, or one inside the other, except at / and home
   * directories (brain.py _authority_nested). */
  function nestedWorkspace(a: string, b: string): boolean {
    if (!a || !b) return false;
    const na = normalize(a).replace(/\/+$/, "") || "/", nb = normalize(b).replace(/\/+$/, "") || "/";
    if (na === nb) return true;
    let home = "/";
    try {
      home = normalize(userInfo().homedir).replace(/\/+$/, "") || "/";   // the password database, not HOME
    } catch {
      // no entry: only / is excluded
    }
    if ([na, nb].some(p => p === "/" || p === home || home.startsWith(`${p}/`))) return false;
    return na.startsWith(`${nb}/`) || nb.startsWith(`${na}/`);
  }
  function recordStop(id: string, workspace: string, reason: string, patience?: number): boolean {
    const ok = authorityRun(["stop", "--mission", id, "--workspace", workspace, "--reason", reason,
      ...(patience === undefined ? [] : ["--patience", String(patience)])]).ok === true;
    if (ok) unconfirmedStops.delete(id);
    else unconfirmedStops.set(id, { workspace });
    return ok;
  }

  let authorityCache: { at: number; st: AuthorityAnswer } | null = null;
  /** The daemon's status for limits and display (2 s cache); never for a decision that spends or lifts. */
  function authorityStatusCached(): AuthorityAnswer {
    if (authorityCache && Date.now() - authorityCache.at < 2000) return authorityCache.st;
    const st = authorityRun(["status"]);
    authorityCache = { at: Date.now(), st };
    return st;
  }

  function authorityLabel(): string {
    if (!authorityEnforced()) return AUTHORITY_NOT_ENFORCED;
    const st = authorityRun(["status"]);
    return terminalSafe(typeof st.label === "string" ? st.label : `authorization enforced but not verifiable (${st.reason ?? "no answer"}): everything is held`).text;
  }

  /** Why nothing may start for this workspace/mission, or null (level 0 or free). */
  function authorityHeld(workspace: string, mission?: string): string | null {
    if (!authorityEnforced()) return null;
    for (const [id, p] of [...unconfirmedStops]) {
      if (recordStop(id, p.workspace, "stopped by operator (/drones stop, sent again)", 0)) continue;
      if (id === mission || nestedWorkspace(p.workspace, workspace)) {
        return `the operator's stop of mission ${id} is not yet recorded by the authorization service (busy or unreachable); it is sent again at every check, and nothing starts until it is recorded`;
      }
    }
    const r = authorityRun(["held", "--workspace", workspace, ...(mission ? ["--mission", mission] : [])]);
    if (!r.ok || typeof r.held !== "boolean") return `${r.reason ?? "authorization cannot be verified"}; nothing starts until it can be`;
    return r.held ? String(r.reason ?? "held by the operator's stop") : null;
  }

  /** Spend the daemon's approval for this task and exact command (its very words). */
  function authorityConsume(sw: SwarmState, taskId: string, reasons: readonly string[], command: string | undefined): boolean {
    const args = ["consume", "--kind", "approve", "--mission", sw.id, "--task", taskId, "--workspace", sw.cwd];
    if (command !== undefined) args.push("--digest", approvedCommandDigest(command), `--command=${command}`);
    for (const r of reasons) args.push("--label", r);
    return authorityRun(args).ok === true;
  }

  /** Does an unspent approval at the daemon bind this task as the store
   * records it (workspace, labels, blocked command)? Spent ones do not count. */
  function authorityTaskApproved(sw: SwarmState, taskId: string): boolean {
    const t = sw.waves.flatMap(w => w.tasks).find(x => x.id === taskId);
    const args = ["grant-query", "--kind", "approve", "--mission", sw.id, "--task", taskId, "--workspace", sw.cwd];
    if (typeof t?.blockedCommandDigest === "string" && t.blockedCommandDigest) args.push("--digest", t.blockedCommandDigest);
    if (typeof t?.blockedCommand === "string" && t.blockedCommand) args.push(`--command=${t.blockedCommand}`);
    for (const r of t?.approvalReasons ?? []) args.push("--label", r);
    const r = authorityRun(args);
    return r.ok === true && r.match === true;
  }

  /** The request id each two-step human act showed the operator (key: what it
   * decides): the code given in the second step decides only that request. */
  const shownRequests = new Map<string, string>();
  /** A human act in two steps: the first files (or finds) the request and
   * shows the daemon's words; the second, with the code, files it again and
   * decides it only if it is still the request shown (`shownId`, or the one
   * this process showed for `key`). If what it would decide changed in
   * between, nothing is decided and the new request is shown. After a
   * decision, the daemon's own words of what was decided are shown. */
  function authorityDecide(fields: string[], code: string | undefined, key: string, shownId?: string): { ok: boolean; text: string; request?: string } {
    const rq = authorityRun(["request", ...fields]);
    const req = rec(rq.request);
    if (!rq.ok || typeof req.id !== "string") return { ok: false, text: `Nothing was approved: ${rq.reason ?? "the request was refused"}` };
    const what = `authorization request ${req.id}: ${terminalSafe(String(req.description ?? "")).text}`;
    const seen = shownId ?? shownRequests.get(key);
    shownRequests.set(key, req.id);
    if (shownRequests.size > 200) shownRequests.delete(shownRequests.keys().next().value as string);
    if (!code) return { ok: false, text: `Nothing was approved yet. The ${what}`, request: req.id };
    if (seen === undefined) return { ok: false, text: `Nothing was approved: a code decides only a request you were shown first. The ${what}`, request: req.id };
    if (seen !== req.id) return { ok: false, text: `Nothing was approved: what the code would decide changed after it was shown (request ${terminalSafe(seen).text} was shown; now it is ${req.id}). Read it and give a new code. The ${what}`, request: req.id };
    const d = authorityRun(["decide", req.id, "--code", "-"], `${code}\n`);
    if (!d.ok || d.decision !== "approved") return { ok: false, text: `Nothing was approved: ${d.reason ?? `request ${req.id} was ${String(d.decision)}`}. The ${what}`, request: req.id };
    shownRequests.delete(key);
    const decided = rec(d.request);
    return { ok: true, text: `The daemon approved authorization request ${req.id}: ${terminalSafe(String(decided.description ?? "")).text}`, request: req.id };
  }

  /** The daemon's ceiling on a limit (enforced), or undefined. */
  function authorityCeiling(key: string): number | null | undefined {
    if (!authorityEnforced()) return undefined;
    const st = authorityStatusCached();
    if (!st.ok) return 0; // cannot be verified: the strictest
    const c = rec(st.ceiling)[key];
    return typeof c === "number" ? c : c === null ? null : undefined;
  }
  function capped(key: string, value: number, fallback: number): number {
    const c = authorityCeiling(key);
    if (c === undefined) return value;
    const cap = c === null ? fallback : c;
    return key === "reserveReview" ? Math.max(value, cap) : Math.min(value, cap);
  }
  function cappedOptional(key: string, value: number | undefined): number | undefined {
    const c = authorityCeiling(key);
    if (c === undefined || c === null) return value;
    return value === undefined ? c : Math.min(value, c);
  }
  /** `--code NNNNNN` and `--request ID` from a command's words, only while
   * authorization is enforced; never a bare number (a goal may hold one). */
  function authorityCode(tokens: string[]): { code?: string; request?: string; rest: string[] } {
    if (!authorityEnforced()) return { rest: tokens };
    const out: { code?: string; request?: string; rest: string[] } = { rest: [] };
    for (let k = 0; k < tokens.length; k++) {
      if (tokens[k] === "--code" && k + 1 < tokens.length && /^\d{6}$/.test(tokens[k + 1])) out.code = tokens[++k];
      else if (tokens[k] === "--request" && k + 1 < tokens.length && /^[0-9a-f]{8}$/.test(tokens[k + 1])) out.request = tokens[++k];
      else out.rest.push(tokens[k]);
    }
    return out;
  }

  function persistSwarmToDisk(swarm: SwarmState): void {
    try {
      const dir = swarmDirOf();
      mkdirSync(dir, { recursive: true });
      const target = join(dir, `${swarm.id.replace(/[^A-Za-z0-9_.-]/g, "_")}.json`);
      const tmp = `${target}.tmp-${process.pid}`;
      writeFileSync(tmp, JSON.stringify(swarm, null, 2));
      renameSync(tmp, target);
    } catch {
      // Disk store is best-effort; branch persistence above remains authoritative for this session.
    }
  }

  function readDiskSwarms(): SwarmState[] {
    try {
      const dir = swarmDirOf();
      if (!existsSync(dir)) return [];
      const out: SwarmState[] = [];
      for (const name of readdirSync(dir)) {
        if (!name.endsWith(".json")) continue;
        try {
          const raw: unknown = JSON.parse(readFileSync(join(dir, name), "utf8"));
          const cwd = typeof rec(raw).cwd === "string" ? String(rec(raw).cwd) : "";
          const s = cwd ? hydrateSwarm(raw, cwd) : null;
          if (s) out.push(s);
        } catch {
          // Skip corrupt/partial store files rather than failing recovery.
        }
      }
      return out.sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt)));
    } catch {
      return [];
    }
  }

  function loadDiskSwarmForCwd(cwd: string, includeHalted = false): SwarmState | null {
    const ws = workspaceOf(cwd);
    return readDiskSwarms().find(s => s.cwd === ws && (s.active || (includeHalted && s.halted))) ?? null;
  }

  function loadDiskSwarmById(id: string): SwarmState | null {
    return readDiskSwarms().find(s => s.id === id) ?? null;
  }

  /** Take the blocked commands a drone recorded in the store (brain.py writes them) into `sw`, so that what the operator is shown is what an approval will be bound to (persistSwarm merges the same fields). */
  function refreshBlockedCommands(sw: SwarmState): void {
    const disk = loadDiskSwarmById(sw.id);
    if (!disk) return;
    sw.waves.forEach((w, wi) => w.tasks.forEach(task => {
      const dt = disk.waves[wi]?.tasks.find(x => x.id === task.id) as Record<string, unknown> | undefined;
      if (!dt) return;
      const t = task as unknown as Record<string, unknown>;
      for (const k of ["blockedCommand", "blockedCommandDigest"]) {
        if (dt[k] === undefined) delete t[k];
        else t[k] = dt[k];
      }
    }));
  }

  // --- Cross-process store lock ---------------------------------------------
  // Several OMP/brain processes may share one swarm store. Spawn reservation
  // and settle mutate+persist the whole swarm file, so those critical sections
  // are serialized by an advisory lockfile and reload disk state first;
  // otherwise concurrent processes load stale counters and lose updates
  // (over-dispatch beyond budget). Spawn reservation fails CLOSED if the
  // lock is unavailable; settle/operator paths are best-effort fail-open
  // after ~3s. Stale locks (>10s) are stolen. Reentrant per process.
  let storeLockDepth = 0;
  let storeLockFd: number | null = null;
  let storeLockIno: number | null = null;
  let lockHeartbeatTimer: NodeJS.Timeout | null = null;

  function pidAlive(pid: number): boolean {
    try {
      process.kill(pid, 0);
      return true;
    } catch (e) {
      return rec(e).code === "EPERM";
    }
  }

  function startLockHeartbeat(): void {
    if (lockHeartbeatTimer) return;
    lockHeartbeatTimer = setInterval(() => {
      if (storeLockDepth === 0) return;
      try {
        const lock = join(swarmDirOf(), ".lock");
        const owner = rec(JSON.parse(readFileSync(lock, "utf8")));
        if (owner.pid === process.pid) {
          const now = new Date();
          utimesSync(lock, now, now);
        }
      } catch {
        // Lockfile gone or foreign; release path tolerates it.
      }
    }, 1000);
    lockHeartbeatTimer.unref?.();
  }

  function stopLockHeartbeat(): void {
    if (lockHeartbeatTimer) {
      clearInterval(lockHeartbeatTimer);
      lockHeartbeatTimer = null;
    }
  }

  function acquireStoreLock(maxWaitMs = 3000): boolean {
    if (storeLockDepth > 0) {
      storeLockDepth += 1;
      return true;
    }
    try {
      const dir = swarmDirOf();
      mkdirSync(dir, { recursive: true });
      const lock = join(dir, ".lock");
      const deadline = Date.now() + maxWaitMs;
      for (;;) {
        try {
          const fd = openSync(lock, "wx");
          writeFileSync(fd, JSON.stringify({ pid: process.pid, at: new Date().toISOString() }));
          storeLockFd = fd;
          try {
            storeLockIno = fstatSync(fd).ino;
          } catch {
            storeLockIno = null;
          }
          storeLockDepth = 1;
          startLockHeartbeat();
          return true;
        } catch (e) {
          if (rec(e).code !== "EEXIST") return false;
          try {
            const owner = rec(JSON.parse(readFileSync(lock, "utf8")));
            const ownerPid = typeof owner.pid === "number" ? owner.pid : null;
            if (ownerPid !== null && ownerPid !== process.pid && !pidAlive(ownerPid)) {
              unlinkSync(lock);
              continue;
            }
            if (Date.now() - statSync(lock).mtimeMs > 10_000) {
              unlinkSync(lock);
              continue;
            }
          } catch (err) {
            // Gone: retry at once. Empty/corrupt (a writer between create and
            // write, or one that died there): steal only when stale, else wait
            // like any held lock instead of spinning past the deadline.
            if (rec(err).code === "ENOENT") continue;
            try {
              if (Date.now() - statSync(lock).mtimeMs > 10_000) {
                unlinkSync(lock);
                continue;
              }
            } catch {
              continue;
            }
          }
          if (Date.now() > deadline) return false;
          Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 5);
        }
      }
    } catch {
      return false;
    }
  }

  function releaseStoreLock(): void {
    if (storeLockDepth === 0) return;
    storeLockDepth -= 1;
    if (storeLockDepth > 0) return;
    const fd = storeLockFd;
    const ino = storeLockIno;
    storeLockFd = null;
    storeLockIno = null;
    stopLockHeartbeat();
    if (fd !== null) {
      try {
        closeSync(fd);
      } catch {
        // Lock already gone; unlink below is best-effort.
      }
    }
    try {
      // Only unlink our own lockfile: inode match proves the path is still
      // the file we created; if ours was stolen, the path is foreign now.
      const lock = join(swarmDirOf(), ".lock");
      if (ino !== null) {
        if (statSync(lock).ino === ino) unlinkSync(lock);
      } else {
        const owner = rec(JSON.parse(readFileSync(lock, "utf8")));
        if (owner.pid === process.pid) unlinkSync(lock);
      }
    } catch {
      // Stolen, already gone, or unreadable; stale-steal covers leftovers.
    }
  }

  function withStoreLock<T>(fn: () => T): T {
    const held = acquireStoreLock();
    try {
      return fn();
    } finally {
      if (held) releaseStoreLock();
    }
  }

  /** Replace cached swarm with the on-disk copy (shared truth across processes). */
  function reloadSwarmFromDisk(key: string, sw: SwarmState): SwarmState {
    const fresh = loadDiskSwarmById(sw.id);
    if (!fresh) return sw;
    swarms.set(key, fresh);
    return fresh;
  }

  // --- Persistent task ownership & liveness -----------------------------------
  // A running task records ownerPid/ownerSession/heartbeatAt at bind time.
  // The owning process refreshes heartbeatAt in-process (unref'd interval,
  // only while it owns running tasks — no daemon). Recovery and the global
  // concurrency cap treat a task as genuinely active only while ownership
  // is live: fresh heartbeat, or dead-pid/stale-heartbeat otherwise.
  function taskTtlMs(): number {
    const v = Number(process.env.BORG_TASK_TTL_MS);
    return Number.isFinite(v) && v > 0 ? v : 15_000;
  }

  function isLiveOwner(t: WaveTask): boolean {
    if (t.status !== "running") return false;
    const now = Date.now();
    const hb = t.heartbeatAt ? Date.parse(t.heartbeatAt) : NaN;
    if (Number.isFinite(hb)) {
      if (now - hb < taskTtlMs()) return true;
      return typeof t.ownerPid === "number" && pidAlive(t.ownerPid) && now - hb < 60_000;
    }
    if (typeof t.ownerPid === "number") return pidAlive(t.ownerPid);
    const started = t.startedAt ? Date.parse(t.startedAt) : NaN;
    return Number.isFinite(started) && now - started < 60_000;
  }

  function markOwned(t: WaveTask, key: string): void {
    t.ownerPid = process.pid;
    t.ownerSession = key;
    t.heartbeatAt = new Date().toISOString();
  }

  function clearOwnership(t: WaveTask): void {
    t.ownerPid = undefined;
    t.ownerSession = undefined;
    t.heartbeatAt = undefined;
  }

  function liveRunningCount(sw: SwarmState): number {
    let n = 0;
    for (const w of sw.waves) for (const t of w.tasks) if (isLiveOwner(t)) n++;
    return n;
  }

  /** Return genuinely stale running tasks (dead owner, stale heartbeat) to pending. */
  function resetStaleRunning(sw: SwarmState): void {
    for (const w of sw.waves) {
      for (const t of w.tasks) {
        if (t.status === "running" && !isLiveOwner(t)) {
          t.status = "pending";
          clearOwnership(t);
          t.startedAt = undefined;
          t.jobId = undefined;
        }
      }
    }
  }

  const heartbeatKeys = new Set<string>();
  let heartbeatTimer: NodeJS.Timeout | null = null;

  function ensureHeartbeat(key: string): void {
    heartbeatKeys.add(key);
    if (heartbeatTimer) return;
    const raw = Number(process.env.BORG_HEARTBEAT_MS);
    const hbMs = Number.isFinite(raw) ? Math.min(10_000, Math.max(250, raw)) : 2000;
    heartbeatTimer = setInterval(() => {
      for (const k of [...heartbeatKeys]) {
        const cached = swarms.get(k);
        if (!cached) {
          heartbeatKeys.delete(k);
          continue;
        }
        const held = acquireStoreLock(250);
        if (!held) continue;
        try {
          const sw = reloadSwarmFromDisk(k, cached);
          let owned = 0;
          const iso = new Date().toISOString();
          // Only a task a drone slot here still holds is alive: one that lost
          // its slot must go stale, or nothing would ever reopen it.
          const held = heldTaskIds(sw.id);
          for (const w of sw.waves) {
            for (const t of w.tasks) {
              if (t.status === "running" && t.ownerPid === process.pid && t.ownerSession === k && held.has(t.id)) {
                t.heartbeatAt = iso;
                owned++;
              }
            }
          }
          if (owned > 0) persistSwarmToDisk(sw);
          else heartbeatKeys.delete(k);
        } catch {
          // Best-effort liveness; next tick retries.
        } finally {
          releaseStoreLock();
        }
      }
      if (heartbeatKeys.size === 0 && heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
    }, hbMs);
    heartbeatTimer.unref?.();
  }

  function loadBorgSettings(): BorgSettings {
    const keys = ["maxConcurrency", "maxDispatches", "maxFailures", "maxWaves", "reserveReview"] as const;
    const defaults = (): BorgSettings => {
      const out = { ...DEFAULT_BORG_SETTINGS };
      for (const k of keys) out[k] = capped(k, out[k], DEFAULT_BORG_SETTINGS[k]);
      return out;
    };
    try {
      const p = join(dirname(swarmDirOf()), "borg-settings.json");
      if (!existsSync(p)) return defaults();
      const raw = rec(JSON.parse(readFileSync(p, "utf8")));
      const num = (key: "maxConcurrency" | "maxDispatches" | "maxFailures" | "maxWaves" | "reserveReview") => {
        const v = raw[key];
        const [lo, hi] = BORG_RANGES[key];
        return typeof v === "number" && Number.isFinite(v) ? Math.min(hi, Math.max(lo, Math.floor(v))) : DEFAULT_BORG_SETTINGS[key];
      };
      const out = { autonomy: raw.autonomy !== false } as BorgSettings;
      // Enforced: no more than a person allowed at the daemon (a raise written into the file is not honoured).
      for (const k of keys) out[k] = capped(k, num(k), DEFAULT_BORG_SETTINGS[k]);
      return out;
    } catch {
      return defaults();
    }
  }

  /** Per-mission limits borg-settings.json sets for every new mission (as brain.py swarm_create). */
  function missionLimitDefaults(): Pick<SwarmState, "maxCostUsd" | "maxTokens"> {
    const out: Pick<SwarmState, "maxCostUsd" | "maxTokens"> = {};
    try {
      const raw = rec(JSON.parse(readFileSync(join(dirname(swarmDirOf()), "borg-settings.json"), "utf8")));
      const cost = raw.maxCostUsd;
      const tok = raw.maxTokens;
      if (typeof cost === "number" && Number.isFinite(cost) && cost >= 0) out.maxCostUsd = cost;
      if (typeof tok === "number" && Number.isInteger(tok) && tok > 0) out.maxTokens = tok;
      // An invalid value is not lifted here: globalLimits turns it into a refusal.
    } catch {
      // No settings: no per-mission limit.
    }
    const c = cappedOptional("maxCostUsd", out.maxCostUsd ?? undefined);
    const t = cappedOptional("maxTokens", out.maxTokens ?? undefined);
    if (c !== undefined) out.maxCostUsd = c;
    if (t !== undefined) out.maxTokens = t;
    return out;
  }

  function globalLimits(mission: string): GlobalLimits {
    const out: GlobalLimits = {};
    try {
      const parsed: unknown = JSON.parse(readFileSync(join(dirname(swarmDirOf()), "borg-settings.json"), "utf8"));
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) throw new Error("not an object");
      const raw = rec(parsed);
      const cost = raw.globalMaxCostUsdPerDay ?? undefined;
      const tok = raw.globalMaxTokensPerDay ?? undefined;
      const costOk = cost === undefined || (typeof cost === "number" && Number.isFinite(cost) && cost >= 0);
      const tokOk = tok === undefined || (typeof tok === "number" && Number.isInteger(tok) && tok > 0);
      // A limit that is there but not a valid number stops the drones instead
      // of lifting the limit (as brain.py borg_settings).
      const perMission = [raw.maxCostUsd ?? 0, raw.maxTokens ?? 1];
      const missionOk = perMission.every(v => typeof v === "number" && Number.isFinite(v)) &&
        (perMission[0] as number) >= 0 && (perMission[1] as number) > 0 && Number.isInteger(perMission[1]);
      if (!costOk || !tokOk || !missionOk) return { globalMaxCostUsdPerDay: 0, globalMaxTokensPerDay: 1 };
      if (typeof cost === "number") out.globalMaxCostUsdPerDay = cost;
      if (typeof tok === "number") out.globalMaxTokensPerDay = tok;
      // Enforced: only while a person switched unmeteredDrones on at the daemon.
      out.allowUnmeteredDrones = raw.allowUnmeteredDrones === true &&
        (!authorityEnforced() || (authorityStatusCached().ok === true && rec(rec(authorityStatusCached().features).unmeteredDrones).on === true));
    } catch (e) {
      // No settings: no global limits. Settings that cannot be read: no drones.
      if ((e as NodeJS.ErrnoException).code !== "ENOENT") return { globalMaxCostUsdPerDay: 0, globalMaxTokensPerDay: 1 };
    }
    // Enforced: no more than a person allowed at the daemon, file or no file.
    const cc = cappedOptional("globalMaxCostUsdPerDay", out.globalMaxCostUsdPerDay);
    const ct = cappedOptional("globalMaxTokensPerDay", out.globalMaxTokensPerDay);
    if (cc !== undefined) out.globalMaxCostUsdPerDay = cc;
    if (ct !== undefined) out.globalMaxTokensPerDay = ct;
    if (out.globalMaxCostUsdPerDay !== undefined || out.globalMaxTokensPerDay !== undefined) {
      const text = (p: string): string => {
        try {
          return readFileSync(p, "utf8");
        } catch {
          return ""; // nothing used, nothing granted
        }
      };
      let grants = budgetGrants(text(join(dirname(swarmDirOf()), "budget-grants.jsonl")));
      if (authorityEnforced()) {
        // Only allowances a person approved at the daemon, as it recorded them.
        const st = authorityStatusCached();
        const allowed = new Map<string, Record<string, unknown>>();
        for (const e of Array.isArray(st.extends) ? st.extends as unknown[] : []) {
          const r = rec(e);
          if (st.ok && typeof r.id === "string" && r.revoked !== true && r.pool === "global") allowed.set(r.id, r);
        }
        grants = grants.flatMap(g => {
          const e = allowed.get(g.id);
          if (!e || (e.mission ?? null) !== g.mission) return [];
          const until = typeof e.until === "string" && e.until < g.until ? e.until : g.until;
          return [{ ...g, tokens: typeof e.tokens === "number" ? e.tokens : 0, usd: typeof e.usd === "number" ? e.usd : 0, until }];
        });
      }
      return withGrants(out, grants, text(join(swarmDirOf(), "usage-ledger.jsonl")), mission);
    }
    return out;
  }

  /** The wave tasks of mission `swarmId` that an attached drone slot of this process holds, in any session. */
  function heldTaskIds(swarmId: string): Set<string> {
    const out = new Set<string>();
    for (const [k, m] of inFlightBySession) {
      if (swarms.get(k)?.id !== swarmId) continue;
      for (const s of m.values()) if (!s.detached && s.waveTaskId) out.add(s.waveTaskId);
    }
    return out;
  }

  /** The main session the operator is in (the last one a session event or a main-session hook named). */
  let currentKey = "";

  /**
   * Persist `sw` for the session `key` whose drone slot changed. From the
   * operator's present session (or one bound to the same mission) it is an
   * ordinary persist; from anywhere else it goes to the store only, so that
   * a mission of a session the operator left is not bound to the branch of
   * the one they are in. True when it was persisted for the present session.
   */
  function persistFor(ctx: unknown, key: string, sw: SwarmState): boolean {
    const here = sessionKey(ctx);
    if (isMain(ctx) && (key === here || swarms.get(here)?.id === sw.id)) {
      persistSwarm(ctx, sw);
      if (key !== here) {
        swarms.set(key, sw);
        syncEnforced(key, sw);
      }
      return true;
    }
    swarms.set(key, sw);
    sw.updatedAt = new Date().toISOString();
    withStoreLock(() => {
      const disk = loadDiskSwarmById(sw.id);
      if (disk) mergeMonotonicFacts(sw, disk);
      persistSwarmToDisk(sw);
    });
    syncEnforced(key, sw);
    return false;
  }

  /** A session the operator left keeps its guard only while drones of it are at work. */
  function releaseIfLeft(key: string): void {
    if (currentKey && key !== currentKey && inFlightFor(key).size === 0) enforcedSessions.delete(key);
  }

  function syncEnforced(key: string, swarm: SwarmState | null): void {
    // A mission may end, or another session release it, while drones of it still run here.
    if (swarm && (engaged(swarm) || inFlightFor(key).size > 0)) enforcedSessions.add(key);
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
    // Draining slots (their session ended with them at work) keep guarding until they report or time out.
    const draining = [...inFlightFor(key).entries()].filter(([, s]) => s.drainUntil);
    inFlightBySession.delete(key);
    if (draining.length) inFlightBySession.set(key, new Map(draining));
    else releasing.delete(key);
    clearPendingForSession(key);
    branchCursorBySession.set(key, branchLen);
  }

  /** The drones of this session at work, not counting ones draining from an ended session. */
  function workingCount(key: string): number {
    let n = 0;
    for (const s of inFlightFor(key).values()) if (!s.drainUntil) n++;
    return n;
  }

  function settingsDroneTimeoutS(): number {
    try {
      const v = rec(JSON.parse(readFileSync(join(dirname(swarmDirOf()), "borg-settings.json"), "utf8"))).droneTimeoutSeconds;
      if (typeof v === "number" && Number.isFinite(v)) {
        const [least, most] = BORG_RANGES.droneTimeoutSeconds;
        return capped("droneTimeoutSeconds", Math.min(most, Math.max(least, Math.floor(v))), DEFAULT_DRONE_TIMEOUT_S);
      }
    } catch {
      // No settings: the default.
    }
    return capped("droneTimeoutSeconds", DEFAULT_DRONE_TIMEOUT_S, DEFAULT_DRONE_TIMEOUT_S);
  }

  /** Let draining slots whose time is up go: no report came, and the guard they kept ends. `dropped`: the operator lets every one go now. Returns how many went. */
  function expireDrained(ctx: unknown, dropped = false): number {
    const now = Date.now();
    let n = 0;
    for (const [k, m] of [...inFlightBySession]) {
      for (const [slotId, s] of [...m]) {
        if (!s.drainUntil || (!dropped && s.drainUntil > now)) continue;
        settleSlot(ctx, k, slotId, "cancelled", dropped
          ? "the operator dropped the hold on a drone of an ended session (/drones drop-drained)"
          : "no report came within the drone timeout after its session ended");
        if (!swarms.get(k)) syncEnforced(k, null);
        n++;
      }
    }
    if (dropped && n) haltCache.clear();
    return n;
  }

  /** Drone jobs of ended sessions not yet reported: how many, and until when they are held. */
  function drainingSummary(): { count: number; until: number } {
    let count = 0;
    let until = 0;
    for (const m of inFlightBySession.values()) for (const s of m.values()) {
      if (!s.drainUntil) continue;
      count++;
      until = Math.max(until, s.drainUntil);
    }
    return { count, until };
  }

  function drainingNote(): string {
    const { count, until } = drainingSummary();
    if (!count) return "";
    return ` ${count} drone job(s) of an ended session have not reported: a subagent this session did not spawn stays under their mission's rules ` +
      `(refused every tool after a stop) until they report or until ${new Date(until).toISOString()} (drone timeout). ` +
      "/drones drop-drained ends that hold now; the old job may still be running and would then be unguarded.";
  }

  function releaseSlotsForWaveTask(key: string, waveTaskId: string): void {
    for (const slot of inFlightFor(key).values()) {
      if (slot.waveTaskId === waveTaskId) slot.detached = true;
    }
  }

  /** The drones that count toward the cap. */
  function attachedSlots(key: string): InFlightDrone[] {
    return [...inFlightFor(key).values()].filter(s => !s.detached);
  }

  /** Another mission in this session would take the guard off drones still at work for the present one. */
  function refuseWhileAtWork(ctx: unknown, what: string): boolean {
    reconcileInFlight(ctx);
    const atWork = workingCount(sessionKey(ctx));
    if (!atWork) return false;
    notify(ctx, `${what} refused: ${atWork} drone(s) of this session are still at work and stay under their mission's rules. Wait until they have reported, or cancel their jobs (/drones stop starts no more). Nothing was changed.`, "warning");
    return true;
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
    ownerKey?: string,
  ): WaveTask | null {
    const wave = sw.waves[sw.currentWave - 1];
    if (!wave) return null;
    const nowIso = new Date().toISOString();
    let target: WaveTask | undefined;
    if (preferredTaskId) {
      target = wave.tasks.find(t => t.id === preferredTaskId && t.status === "pending" && !t.held);
    }
    if (!target && requestedName) {
      const lname = requestedName.toLowerCase();
      target = wave.tasks.find(
        t =>
          t.status === "pending" && !t.held &&
          (t.id.toLowerCase() === lname || (t.jobId && t.jobId.toLowerCase() === lname)),
      );
    }
    if (!target) {
      target = wave.tasks.find(t => t.status === "pending" && !t.held && t.role === role);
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
      if (ownerKey) markOwned(target, ownerKey);
      wave.tasks.push(target);
      return target;
    }
    target.status = "running";
    // A report of an earlier attempt must not pass for this one's.
    delete target.result;
    delete target.reportChecked;
    delete target.outcome;
    delete target.receipts;
    target.agentName = agent;
    target.model = model;
    target.startedAt = nowIso;
    if (ownerKey) markOwned(target, ownerKey);
    if (hostJobId) target.jobId = hostJobId;
    return target;
  }

  function settleSlot(
    ctx: unknown,
    key: string,
    slotId: string,
    outcome: "done" | "failed" | "cancelled",
    reason?: string,
    report?: unknown,
  ): boolean {
    const map = inFlightBySession.get(key);
    const slot = map?.get(slotId);
    if (!slot || !map) return false;
    if (isMain(ctx)) currentKey = sessionKey(ctx);
    map.delete(slotId);
    if (slot.detached) {
      // Its task is settled already; only a stop may still be waiting for it.
      outcome = "cancelled";
      slot.waveTaskId = null;
    }
    const cached = swarms.get(key);
    if (!cached) return true;
    // Before the lock: it reads the files the report quotes.
    let receipts: unknown[] = [];
    if (outcome === "done" && deps.brainBin && typeof report === "string" && /\bEVIDENCE\b/i.test(report)) {
      const r = spawnSync(deps.brainBin, ["evidence", "check", "--json", "--cwd", cached.cwd],
        { input: report, encoding: "utf8", timeout: 5_000 });
      try {
        const got = JSON.parse(r.stdout).receipts;
        if (Array.isArray(got)) receipts = got;
      } catch {
        // No answer from the checker: the evidence stays unchecked.
      }
    }
    withStoreLock(() => {
    const sw = reloadSwarmFromDisk(key, cached);
    const task = findWaveTask(sw, slot.waveTaskId);
    if (task && task.status === "running") {
      if (receipts.length) task.receipts = receipts;
      if (outcome === "cancelled") {
        // Operator/host cancellation frees the slot without failing the task:
        // return it to pending so a retry dispatch can rebind and the wave can advance.
        task.status = "pending";
        clearOwnership(task);
        task.startedAt = undefined;
        task.jobId = undefined;
        if (reason) task.note = sanitizeSingleLine(reason, 160);
      } else {
        const stated = outcome === "done" ? reportOutcome(report, task.role) : null;
        task.status = stated?.outcome === "blocked" ? "blocked" : outcome;
        // The approval was the bound drone's to spend on its command. Once it
        // has reported, spent or not, nobody else may use it (R2-3); a new
        // run of the task needs a new approval.
        if (task.requiresApproval && task.approved) task.approvedConsumed = true;
        task.outcome = stated ? stated.outcome : "failed";
        task.finishedAt = new Date().toISOString();
        // The reason is the drone's own text: this record only says where to look.
        const note = task.status === "blocked" ? "the drone reports that it is blocked; see its report" : reason;
        if (note) task.note = sanitizeSingleLine(note, 160);
        // A drone in this process does not say what it used: unknown, not zero.
        const u = sw.usage ?? { promptTokens: 0, completionTokens: 0, costUsd: 0, costKnown: false, reported: 0 };
        sw.usage = { ...u, costKnown: false, unreported: (u.unreported ?? 0) + 1 };
      }
    }
    if (outcome === "failed" && sw.active) {
      sw.failures += 1;
      if (sw.failures >= sw.maxFailures) {
        markHalted(sw, "breaker", `Swarm circuit breaker tripped after ${sw.failures}/${sw.maxFailures} failures. Run /drones recover or /drones stop.`);
      }
    }
    if (workingCount(key) === 0 && releasing.delete(key) && sw.stopRequested) sw.routingReleased = true;
    const bound = persistFor(ctx, key, sw);
    if (!bound) {
      // Seen from another session: the store has it; the mission's own session acts on it.
    } else if (sw.halted && sw.haltReason) {
      // Graceful checkpointing on budget/circuit-breaker exhaustion, not a silent halt.
      void checkpointSwarm(ctx, sw, sw.haltReason).catch(() => undefined);
    } else if (sw.active && sw.autonomy) {
      maybeAutoAdvanceWave(ctx, sw);
    }
    });
    releaseIfLeft(key);
    if (closedSessions.has(key) && inFlightFor(key).size === 0) {
      // A shut-down session's last drone is gone: so is its state.
      closedSessions.delete(key);
      inFlightBySession.delete(key);
      swarms.delete(key);
      enforcedSessions.delete(key);
    }
    return true;
  }

  /** Automatic wave progression: when every task in the current wave is terminal,
   * advance (or complete) without a human `/drones wave next` command. */
  function maybeAutoAdvanceWave(ctx: unknown, sw: SwarmState): void {
    const wave = sw.waves[sw.currentWave - 1];
    if (!wave || wave.tasks.length === 0) return;
    if (!wave.tasks.every(t => t.status === "done" || t.status === "failed" || t.status === "blocked")) return;
    const failedIds = wave.tasks.filter(t => t.status === "failed").map(t => t.id);
    const blockedIds = wave.tasks.filter(t => t.status === "blocked").map(t => t.id);
    if (failedIds.length === 0 && blockedIds.length > 0) {
      const reason = `Blocked, not answered: ${blockedIds.join(", ")}. Remove the cause, then /drones recover or /drones stop.`;
      markHalted(sw, "blocked", reason);
      persistSwarm(ctx, sw);
      void checkpointSwarm(ctx, sw, reason).catch(() => undefined);
      return;
    }
    if (failedIds.length > 0) {
      // A wave finished with failures halts the mission (never advance past
      // failures or claim verification); recover reopens it for a retry.
      const reason = `Wave ${wave.index} finished with failed tasks (${failedIds.join(", ")}); halting mission. Run /drones recover to retry or /drones stop.`;
      markHalted(sw, "wave-failed", reason);
      persistSwarm(ctx, sw);
      void checkpointSwarm(ctx, sw, reason).catch(() => undefined);
      return;
    }
    if (sw.currentWave >= sw.waves.length) {
      sw.active = false;
      persistSwarm(ctx, sw);
      void checkpointSwarm(ctx, sw, "All waves complete; their results were not verified by this session").catch(() => undefined);
      return;
    }
    const nextWave = sw.waves[sw.currentWave];
    if (nextWave.tasks.some(t => t.requiresApproval && !t.approved)) {
      void checkpointSwarm(ctx, sw, `Wave ${wave.index} finished; wave ${nextWave.index} awaits human approval`).catch(() => undefined);
      return;
    }
    sw.currentWave += 1;
    persistSwarm(ctx, sw);
    void checkpointSwarm(ctx, sw, `Auto-advanced to wave ${sw.currentWave}: ${nextWave.name}`).catch(() => undefined);
  }

  function settleByJobId(
    ctx: unknown,
    key: string,
    jobId: string,
    outcome: "done" | "failed" | "cancelled",
    reason?: string,
    report?: unknown,
  ): boolean {
    if (!jobId) return false;
    // A job id names one job of this process, whichever session started it:
    // the host delivers a background result where the operator is now.
    for (const k of [key, ...[...inFlightBySession.keys()].filter(k => k !== key)]) {
      for (const [slotId, slot] of inFlightBySession.get(k) ?? []) {
        if (slot.jobId === jobId) return settleSlot(ctx, k, slotId, outcome, reason, report);
      }
    }
    const map = inFlightBySession.get(key);
    if (!map || map.size === 0) return false;
    // Fallback only for unbound slots (jobId not yet received from task progress) with unique requestedName match.
    const unboundMatches = [...map.entries()].filter(([, s]) => !s.jobId && s.requestedName === jobId);
    if (unboundMatches.length === 1) {
      return settleSlot(ctx, key, unboundMatches[0][0], outcome, reason, report);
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

  /**
   * Bind the host's job id to the slot, and record it on the slot's task at
   * once, on a fresh copy of the store. Nothing of a copy taken before a
   * settle may be written back after it: the settle reloads and writes the
   * task as finished, and a stale copy would make it running again.
   */
  function bindHostJobId(
    ctx: unknown,
    key: string,
    map: Map<string, InFlightDrone> | undefined,
    slotKey: string,
    hostJobId: string,
  ): void {
    if (!hostJobId) return;
    const slot = slotKey ? map?.get(slotKey) : undefined;
    if (!slot) {
      // Background task result may arrive before before_subagent_spawn creates the slot; stash for late binding.
      if (slotKey) pendingJobIds.set(slotKey, hostJobId);
      return;
    }
    if (slot.jobId === hostJobId) return;
    slot.jobId = hostJobId;
    const cached = swarms.get(key);
    if (!cached || !slot.waveTaskId || slot.detached) return;
    withStoreLock(() => {
      const sw = reloadSwarmFromDisk(key, cached);
      const t = findWaveTask(sw, slot.waveTaskId);
      if (!t || t.status !== "running" || t.jobId === hostJobId) return;
      t.jobId = hostJobId;
      persistFor(ctx, key, sw);
    });
  }

  function applyTaskDetails(ctx: unknown, key: string, parentToolCallId: string, detailsRaw: unknown): void {
    const details = rec(detailsRaw);
    const map = inFlightBySession.get(key);
    let sawRunning = false;

    const asyncVal = details.async;
    const asyncObj = asyncVal && typeof asyncVal === "object" ? rec(asyncVal) : null;
    const isAsync = asyncVal === true || Boolean(asyncObj);
    if (asyncObj && typeof asyncObj.jobId === "string" && asyncObj.jobId && parentToolCallId) {
      bindHostJobId(ctx, key, map, `${parentToolCallId}:0`, asyncObj.jobId);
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
      if (id) bindHostJobId(ctx, key, map, slotKey, id);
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
      if (id) bindHostJobId(ctx, key, map, slotKey, id);
      if (slotKey && map?.has(slotKey)) {
        settleSlot(ctx, key, slotKey, outcome, status || (exitCode ? `exit ${exitCode}` : undefined), item.output);
      } else if (id) {
        settleByJobId(ctx, key, id, outcome, status, item.output);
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
    if (isMain(ctx)) currentKey = key;
    expireDrained(ctx);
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

  /** sha256 of the normalized command. Mirrors brain.py sentinel_command_digest. */
  function approvedCommandDigest(command: string): string {
    return `sha256:${createHash("sha256").update(normalizeApprovedCommand(command), "utf8").digest("hex")}`;
  }

  /** A task blocked at the execution boundary recorded the command the human
   * was shown: its approval covers exactly that command. A task approved
   * before it ran has none: label match only. Mirrors sentinel_approval_covers. */
  function approvalCovers(t: WaveTask, command: string | undefined): boolean {
    const digest = typeof t.blockedCommandDigest === "string" ? t.blockedCommandDigest : "";
    const shown = typeof t.blockedCommand === "string" ? t.blockedCommand : "";
    if (!digest && !shown) return true;
    if (command === undefined) return false;
    if (digest) return approvedCommandDigest(command) === digest;
    return normalizeApprovedCommand(command) === normalizeApprovedCommand(shown);
  }

  type ApprovalQuery = {
    /** Only this task's approval (a drone knows which task it runs). */
    taskId?: string;
    /** The command being authorized: checked against a recorded blocked command. */
    command?: string;
    /** Which tasks may have their approval used at all. */
    eligible?: (t: WaveTask) => boolean;
    /** Find without spending (a spawn: the bound drone spends it at the boundary). */
    peek?: boolean;
  };

  function consumeMatchingApproval(sw: SwarmState, reasons: readonly string[], q: ApprovalQuery = {}): WaveTask | null {
    // A self-grant verdict (a drone trying to approve its own work) can never
    // be satisfied by an approval.
    if (reasons.length === 0 || reasons.includes(SELF_GRANT_LABEL)) return null;
    const wave = sw.waves[sw.currentWave - 1];
    if (!wave) return null;
    for (const t of wave.tasks) {
      if (!t.requiresApproval || !t.approved || t.approvedConsumed) continue;
      if (q.taskId !== undefined && t.id !== q.taskId) continue;
      if (q.eligible && !q.eligible(t)) continue;
      const allowed = t.approvalReasons ?? [];
      if (!reasons.every(r => allowed.includes(r))) continue;
      if (q.peek) {
        // Enforced: the store's flag is a mirror; the daemon must hold the approval.
        if (authorityEnforced() && !authorityTaskApproved(sw, t.id)) continue;
        return t;
      }
      if (!approvalCovers(t, q.command)) continue;
      // Enforced: spent at the daemon, bound to mission, task, command digest and labels.
      if (authorityEnforced() && !authorityConsume(sw, t.id, reasons, q.command)) continue;
      t.approvedConsumed = true;
      return t;
    }
    return null;
  }

  /** A wave task some drone works on: running, or bound to an in-flight slot. */
  function taskHasDrone(t: WaveTask): boolean {
    if (t.status === "running") return true;
    for (const m of inFlightBySession.values()) for (const s of m.values()) if (s.waveTaskId === t.id) return true;
    return false;
  }

  let goUsed: number | undefined;
  let goResets = "";
  let usageReadAt = 0;
  let usageInFlight: Promise<void> | undefined;

  async function readGoUsage(): Promise<void> {
    if (offline()) {
      usageReadAt = Date.now();
      goUsed = undefined;
      goResets = "";
      return;
    }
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

  /** `resumed`: the operator reopened the mission, which ends an earlier stop. */
  function persistSwarm(ctx: unknown, swarm: SwarmState | null, resumed = false): void {
    const key = sessionKey(ctx);
    if (isMain(ctx)) currentKey = key;
    swarms.set(key, swarm);
    if (swarm) swarm.updatedAt = new Date().toISOString();
    try {
      pi.appendEntry(SWARM_TYPE, swarm ? { ...swarm } : { cwd: workspaceOf(cwdOf(ctx)), cleared: true });
    } catch {
      // Minimal hosts may omit appendEntry.
    }
    if (swarm) {
      withStoreLock(() => {
        const disk = loadDiskSwarmById(swarm.id);
        if (disk && resumed) delete disk.stopRequested;
        if (disk) mergeMonotonicFacts(swarm, disk, resumed);
        persistSwarmToDisk(swarm);
      });
    }
    syncEnforced(key, swarm); // after the merge: another session may have ended it
  }

  /**
   * `fromEvent`: a session event (start, switch, branch, tree, a mode or
   * model change) asks, not the per-tool-call hot path. A branch that names
   * no mission then always consults the store: moving to a point before the
   * deploy does not end a mission that is still engaged in this workspace,
   * nor does one to a point where the branch names an earlier mission that
   * has ended.
   */
  function loadSwarmFromBranch(ctx: unknown, resetInFlight: boolean, fromEvent = true): SwarmState | null {
    const key = sessionKey(ctx);
    if (isMain(ctx)) {
      currentKey = key;
      closedSessions.delete(key); // the session is back
    }
    const cwd = workspaceOf(cwdOf(ctx));
    const branch = branchOf(ctx);
    const prev = swarms.get(key) ?? null;
    if (prev && workingCount(key) > 0) {
      // The host does not end background drones when the user moves in the session tree: their mission stays this session's.
      if (resetInFlight) branchCursorBySession.set(key, 0); // another branch: read all of it for reports
      syncEnforced(key, prev);
      return prev;
    }
    let found: SwarmState | null = null;
    let sawReset = false;
    let sawCleared = false;
    for (let i = branch.length - 1; i >= 0; i--) {
      const entry = branch[i];
      if (entry.type === "reset_boundary") {
        sawReset = true;
        break;
      }
      if (entry.type !== "custom" || entry.customType !== SWARM_TYPE) continue;
      const data = rec(entry.data);
      if (data.cleared === true && sameWorkspace(data.cwd, cwd)) {
        found = null;
        sawCleared = true;
        break;
      }
      found = hydrateSwarm(data, cwd);
      break;
    }
    // No branch evidence: recover the shared on-disk swarm instead of
    // silently starting over. The mission this session had stays bound while
    // it is engaged (halted ones too: only the operator ends them); otherwise
    // the ACTIVE swarm for this cwd. On every session event, and once per
    // session on the hot path, so non-swarm sessions do not re-scan the store
    // on each tool call. Explicit clears/reset boundaries win.
    // A mission the branch names that is not engaged (any more, as the
    // store says) does not hide one that is: a /tree to a point after an
    // earlier, ended mission but before the current deploy keeps the current
    // one and its guard (R2-2).
    const ended = !!found && fromEvent && !engaged(loadDiskSwarmById(found.id) ?? found);
    if ((!found || ended) && !sawReset && !sawCleared && (fromEvent || !diskFallbackAttempted.has(key))) {
      diskFallbackAttempted.add(key);
      const kept = prev && prev.cwd === cwd ? loadDiskSwarmById(prev.id) : null;
      found = (kept && engaged(kept) ? kept : null) ?? loadDiskSwarmForCwd(cwd) ?? found;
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
    if (cached && cached.cwd === workspaceOf(cwdOf(ctx))) return cached;
    return loadSwarmFromBranch(ctx, true, false);
  }

  async function checkpointSwarm(ctx: unknown, swarm: SwarmState, note: string): Promise<string> {
    const summary = `[Swarm ${swarm.id} wave ${swarm.currentWave}/${swarm.waves.length}] ${sanitizeSingleLine(note, 220)}`;
    swarm.lastCheckpoint = summary;
    persistSwarm(ctx, swarm);
    const obj = swarm.objective ?? deps.stateFor(ctx).objective;
    if (!obj) return "branch checkpoint saved (no Collective objective bound)";
    // Mutating subcommands hold the store lock across this await; refresh the
    // lockfile mtime so a slow checkpoint CLI is not stale-stolen mid-flight.
    if (storeLockDepth > 0) {
      try {
        const now = new Date();
        utimesSync(join(swarmDirOf(), ".lock"), now, now);
      } catch {
        // Lock already gone/stolen; release path tolerates a foreign lockfile.
      }
    }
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
      reserveReview: swarm?.reserveReview ?? DEFAULT_BORG_SETTINGS.reserveReview,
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
    const cached = currentSwarm(ctx);
    if (!cached) return;
    // Counted on the store's copy: another process may have halted the
    // mission or counted dispatches and failures since this one was read.
    withStoreLock(() => {
      const sw = reloadSwarmFromDisk(sessionKey(ctx), cached);
      if (!sw.active) return;
      sw.failures += 1;
      if (sw.failures >= sw.maxFailures) {
        markHalted(sw, "breaker", `Swarm circuit breaker tripped after ${sw.failures}/${sw.maxFailures} failures. Run /drones recover or /drones stop.`);
      }
      persistSwarm(ctx, sw);
    });
  });

  // --- Contained execution for drones ----------------------------------------
  const sandboxBin = deps.sandboxBin ?? (() => {
    try {
      return fileURLToPath(new URL("../../bin/borg-sandbox", import.meta.url));
    } catch {
      return "borg-sandbox";
    }
  })();
  let sandboxProbe: "sandbox" | "disabled" | null = null;
  function droneSandboxMode(): "sandbox" | "disabled" | "off" {
    if (deps.sandboxMode) return deps.sandboxMode();
    // Enforced: the opt-out counts only while a person switched sandboxOff on at the daemon.
    const offAllowed = (): boolean => {
      if (!authorityEnforced()) return true;
      const st = authorityStatusCached();
      return st.ok === true && rec(rec(st.features).sandboxOff).on === true;
    };
    if (process.env.BORG_SANDBOX === "off" && offAllowed()) return "off";
    try {
      const raw = rec(JSON.parse(readFileSync(join(dirname(swarmDirOf()), "borg-settings.json"), "utf8")));
      if (raw.droneSandbox === "off" && offAllowed()) return "off";
    } catch {
      // No settings file: contained by default.
    }
    if (sandboxProbe === null) {
      try {
        const r = spawnSync(sandboxBin, ["--probe"], { encoding: "utf8", timeout: 15_000 });
        sandboxProbe = r.status === 0 ? "sandbox" : "disabled";
      } catch {
        sandboxProbe = "disabled";
      }
    }
    return sandboxProbe;
  }

  function realOrSelf(p: string): string {
    return kernelPath(p) ?? "/dev/null"; // a loop: refused for reads and writes
  }


  // Cross-interface stop/cancel for drones running in this process. OMP gives
  // an extension no handle to abort a subagent, so the boundary does it: once
  // the operator (any interface) stops the mission or cancels the task, every
  // further tool call of that drone is refused and it can only report back.
  // The drone process the Queen started (BORG_DRONE=1) is also killed by its
  // owner. The disk copy is re-read at most once a second.
  const haltCache = new Map<string, { at: number; reason: string | null }>();
  /** The wave tasks this subagent can be, from what the host tells us about
   * it: its spawning tool call, its job id, otherwise its name. One drone
   * when exactly one in-flight drone fits. When several fit (a shared agent
   * type like "task" says nothing about which drone this is), or none, it
   * may be any of them: fail closed, so a cancel of any of them reaches it.
   * Refusing a sibling its tools until the cancelled drone has reported is
   * safe; a cancelled drone that keeps working is not. */
  function droneTaskIds(ctx: unknown, ek: string): Set<string> {
    return droneBinding(ctx, ek).ids;
  }

  /**
   * `ids` as droneTaskIds. `positive`: the host names this subagent's slot
   * itself, uniquely: by the tool call that spawned it (with its item index
   * when given) or by its job id. A name is never positive (an agent type
   * like "task" is shared, and a requested name is anyone's to choose), and
   * neither is "the only drone there is": a stranger fits that too. Only a
   * positive binding may spend an approval.
   */
  function droneBinding(ctx: unknown, ek: string): { ids: Set<string>; positive: boolean } {
    const c = rec(ctx);
    const a = rec(c.agent);
    const explicitParent = [c.parentToolCallId, a.parentToolCallId].find(v => typeof v === "string" && v) as string | undefined;
    const parent = explicitParent ?? ([c.toolCallId].find(v => typeof v === "string" && v) as string | undefined);
    const idxRaw = [c.itemIndex, a.itemIndex].find(v => typeof v === "number");
    const slots = [...inFlightFor(ek).values()].filter(s => s.waveTaskId);
    const ids = (list: InFlightDrone[]) => new Set(list.map(s => s.waveTaskId as string));
    let fits: InFlightDrone[] | null = null;
    const narrow = (hit: InFlightDrone[]): boolean => {
      if (hit.length === 0) return false;
      if (fits === null || hit.length < fits.length) fits = hit;
      return hit.length === 1;
    };
    if (parent && narrow(slots.filter(s => s.parentToolCallId === parent && (idxRaw === undefined || s.itemIndex === idxRaw)))) {
      return { ids: ids(fits ?? []), positive: parent === explicitParent };
    }
    const jobId = [c.jobId, a.jobId, a.id, c.sessionId].find(v => typeof v === "string" && v) as string | undefined;
    if (jobId && narrow(slots.filter(s => s.jobId === jobId))) return { ids: ids(fits ?? []), positive: true };
    const name = String(a.name ?? "");
    if (name && narrow(slots.filter(s => s.requestedName === name || s.agent === name))) return { ids: ids(fits ?? []), positive: false };
    return { ids: ids(fits ?? slots), positive: false };
  }

  function droneIdentity(ctx: unknown): string {
    const c = rec(ctx);
    const a = rec(c.agent);
    return [c.parentToolCallId, a.parentToolCallId, c.itemIndex, a.itemIndex, c.jobId, a.jobId, a.id, c.sessionId, a.name]
      .map(v => (v === undefined || v === null ? "" : String(v))).join("|");
  }

  function droneHaltReason(ctx: unknown): string | null {
    const now = Date.now();
    const key = process.env.BORG_DRONE === "1" ? `env|${process.env.BORG_SWARM_ID}|${process.env.BORG_TASK_ID}` : droneIdentity(ctx);
    const cached = haltCache.get(key);
    if (cached && now - cached.at < 1000) return cached.reason;
    let reason: string | null = null;
    const halted = (sw: SwarmState | null, taskIds: Set<string> | null): string | null => {
      if (!sw) return null;
      if (sw.stopRequested) return "the operator stopped this mission";
      const authHeld = authorityHeld(sw.cwd, sw.id);
      if (authHeld) return authHeld;
      for (const w of sw.waves ?? []) for (const t of w.tasks ?? []) {
        if (t.cancelRequested && t.status === "running" && (taskIds === null || taskIds.has(t.id))) return `the operator cancelled task ${t.id}`;
      }
      return null;
    };
    const own = process.env.BORG_DRONE === "1" ? process.env.BORG_SWARM_ID : undefined;
    if (own) {
      const task = process.env.BORG_TASK_ID;
      reason = halted(loadDiskSwarmById(own), task ? new Set([task]) : new Set());
    } else {
      // A subagent the host says another main session's task call spawned is
      // not a drone of this one (R2-4): an ended session's stopped mission
      // does not hold the operator's subagents in the session they are in.
      const c = rec(ctx);
      const parent = [c.parentToolCallId, rec(c.agent).parentToolCallId].find(v => typeof v === "string" && v) as string | undefined;
      const owner = parent ? taskCallSession.get(parent) : undefined;
      for (const ek of enforcedSessions) {
        if (owner && owner !== ek && ![...inFlightFor(ek).values()].some(s => s.parentToolCallId === parent)) continue;
        const known = swarms.get(ek);
        if (!known) continue;
        const fresh = loadDiskSwarmById(known.id) ?? known;
        reason = halted(fresh, droneTaskIds(ctx, ek));
        if (reason) break;
      }
    }
    if (haltCache.size > 256) haltCache.clear();
    haltCache.set(key, { at: now, reason });
    return reason;
  }

  /** The command Sentinel must authorize for a drone bash call, or a refusal. */
  function containDroneBash(command: string): { inner: string } | { refuse: string } {
    const mode = droneSandboxMode();
    if (mode === "off") return { inner: command };
    if (mode === "disabled") {
      return { refuse: "Drone shell refused: no sandbox backend (bubblewrap or unprivileged user namespaces) on this host. The operator can opt out with droneSandbox \"off\" in borg-settings.json." };
    }
    const inner = containedInner(command, sandboxBin);
    if (inner === null) {
      return { refuse: `Drone shell commands run in the Collective's sandbox. Send the command as exactly: ${containedForm(sandboxBin)} (one single-quoted argument; use double quotes inside it).` };
    }
    return { inner };
  }

  /** Web addresses, this session's own spilled output and skills. */
  const DRONE_URL = /^(https?:\/\/[^\s;,]+|(local|skill):\/\/[\w-][\w.-]*(\/[\w-][\w.-]*)*(:[\w,+:-]*)?)$/i;

  /** The Collective's own data and the operator's home. */
  function droneHiddenRoots(): string[] {
    const index = dirname(swarmDirOf());
    const own = ["vault", ".unimatrix"].map(d => join(dirname(index), d));
    const vaults = [process.env.UNIMATRIX_VAULT, process.env.COLLECTIVE_VAULT].filter((v): v is string => !!v);
    return [index, ...own, ...vaults, homedir()].map(realOrSelf);
  }

  /** Does a path a main-session tool writes lead into the mission store (index/swarms) or onto its budget or settings file, however it is spelled (relative, ~, `..`, through a link)? Lexical only for a shell: `sed -i` on the store from bash is not seen here. */
  function inMissionStore(raw: string, ctx: unknown): boolean {
    let p = raw.replace(/^(?:@@:open|\*\*\* [A-Za-z ]+:|\[)\s*/, "").replace(/\]\s*$/, "").trim();
    if (/^file:\/\//i.test(p)) {
      try { p = fileURLToPath(`file://${p.slice(7)}`); } catch { return false; }
    } else if (/^file:\//i.test(p)) { // file:/abs/path
      try { p = fileURLToPath(`file://${p.slice(5)}`); } catch { return false; }
    }
    if (!p) return false;
    if (p === "~" || p.startsWith("~/")) p = homedir() + p.slice(1);
    if (!p.startsWith("/")) p = join(cwdOf(ctx), p);
    const store = resolvePath(swarmDirOf());
    const roots = [...new Set([store, realOrSelf(store)])];
    const files = roots.flatMap(r => ["budget-grants.jsonl", "borg-settings.json"].map(f => join(dirname(r), f)));
    if ([p, join(p), realOrSelf(p)].some(t => roots.some(r => t === r || t.startsWith(`${r}/`)) || files.includes(t))) return true;
    // Another name (a hard link) of a store file: the same inode.
    const st = statSync(p, { throwIfNoEntry: false });
    if (!st?.isFile() || st.nlink < 2) return false;
    const same = (f: string) => {
      const o = statSync(f, { throwIfNoEntry: false });
      return !!o && o.ino === st.ino && o.dev === st.dev;
    };
    try {
      if (files.some(same)) return true;
      return readdirSync(store).some(n => same(join(store, n)));
    } catch {
      return false;
    }
  }

  /** Paths a patch names in its headers (apply_patch `*** Update File:`,
   * `@@:open`, `[path]`, unified `--- a/x` / `+++ b/x`), in any string field
   * of a tool call's input, whatever the field is called. */
  function patchPaths(input: Record<string, unknown>): string[] {
    const out: string[] = [];
    const seen = new Set<unknown>();
    const visit = (v: unknown, depth: number) => {
      if (depth > 4 || seen.has(v)) return;
      if (typeof v === "string") {
        if (!/^(?:@@:open|\*\*\* |\[|--- |\+\+\+ )/m.test(v)) return;
        for (const l of v.split("\n")) {
          if (/^(?:@@:open|\*\*\* |\[)/.test(l)) out.push(l);
          const m = /^(?:---|\+\+\+) +([^\t\r]*)/.exec(l);
          if (m && m[1].trim() !== "/dev/null") {
            const q = m[1].trim();
            out.push(q);
            if (/^[ab]\//.test(q)) out.push(q.slice(1), q.slice(2)); // a/tmp/x: /tmp/x, or the repo path tmp/x
          }
        }
        return;
      }
      if (v && typeof v === "object") {
        seen.add(v);
        for (const x of Object.values(v as Record<string, unknown>)) visit(x, depth + 1);
      }
    };
    visit(input, 0);
    return out;
  }

  /** The rule of harness/sandbox.py `store_refusal`, for a resolved workspace. */
  function storeExposed(ws: string): boolean {
    const store = resolvePath(swarmDirOf());
    const real = realOrSelf(store);
    if ([real, dirname(real), realOrSelf(dirname(store))].includes(ws)) return true;
    for (let p = store; p !== dirname(p); p = dirname(p)) {
      const parent = realOrSelf(dirname(p));
      if ((parent === ws || parent.startsWith(ws + "/")) && lstatSync(p, { throwIfNoEntry: false })?.isSymbolicLink()) return true;
    }
    return false;
  }

  /** Every path a drone tool call names, checked: writes stay in the
   * workspace, reads stay out of home, /proc and the Collective's data. */
  function droneFileRefusal(toolName: string, cls: string, input: Record<string, unknown>, ctx: unknown): string | null {
    if (/^(collective|unimatrix)_/.test(toolName)) return null; // our own tools: `source` there is a citation
    const name = toolName.toLowerCase();
    // Text to match or to write in, not paths.
    if (name === "ast_edit") input = { ...input, ops: undefined };
    if (name === "grep" || name === "ast_grep") input = { ...input, pattern: undefined };
    const search = /grep|glob|search|find|^ast_/.test(name);
    const paths = dronePathArgs(input);
    const writes = new Set(droneWritePathArgs(input));
    if (cls === "write" && paths.length === 0) return `Drone ${toolName} refused: no target path to check`;
    const cwd = realOrSelf(cwdOf(ctx));
    if ((cls === "write" || name === "bash") && storeExposed(cwd)) {
      return `Drone ${toolName} refused: the mission store ${swarmDirOf()} lies directly in the workspace or is reached through a link in it, so drones could write the budget files beside it`;
    }
    const all = droneHiddenRoots();
    if (search && paths.length === 0) paths.push("."); // the host's default
    // Writes: roots that contain the workspace would refuse every write, so
    // they drop out (the write must be inside the workspace anyway). Reads:
    // every root applies; the workspace itself is always readable.
    const writeRoots = all.filter(p => p !== cwd && !cwd.startsWith(`${p}/`));
    for (const original of paths) {
      let raw = original;
      if (/^file:\/\//i.test(raw)) {
        raw = `file://${raw.slice(7)}`;
        try { raw = fileURLToPath(raw); } catch { return `Drone ${toolName} refused: unreadable file URL (${raw})`; }
      } else if (cls !== "write" && DRONE_URL.test(raw)) {
        continue; // a web address, this session's own spilled output or a skill is not a local path
      }
      const isWrite = cls === "write" || writes.has(original);
      const opaque = droneOpaquePath(raw);
      if (opaque) return `Drone ${toolName} refused: ${opaque} (${raw})`;
      const inside = (p: string) => (p.startsWith(`${cwd}/`) ? p.slice(cwd.length + 1) : p);
      const pieces = dronePathCandidates(inside(raw));
      if (!pieces) return `Drone ${toolName} refused: use a simpler path (${raw.slice(0, 200)})`;
      for (const piece of pieces) {
        if (piece.startsWith("~")) return `Drone ${toolName} refused: use a plain path, not ~ (${raw})`;
        const base = droneGlobBase(piece);
        // Hosts differ in whether `..` is taken off before or after links.
        for (const full of piece === base ? [piece] : [piece, base]) {
          for (const p of full.startsWith("/") ? [full, join(full)] : [`${cwd}/${full}`, join(cwd, full)]) {
            const target = realOrSelf(p);
            const why = (isWrite ? droneWriteRefusal(target, cwd, writeRoots) : null)
              ?? (!isWrite || search ? droneReadRefusal(target, cwd, all, search) : null); // ast_edit walks, too
            if (why) return `Drone ${toolName} refused: ${why}`;
          }
        }
      }
    }
    return null;
  }

  // A path that does not exist may still open: the host looks for a unique
  // file of that ending in the workspace, or for another spelling of the
  // name. What it opened is known only now.
  pi.on("tool_result", (event, ctx) => {
    if (!isDroneContext(ctx) || (enforcedSessions.size === 0 && process.env.BORG_DRONE !== "1")) return undefined;
    const ev = rec(event);
    const details = rec(ev.details);
    if (DRONE_URL.test(String(rec(ev.input).path ?? ""))) return undefined; // backed by a file of the host
    const opened = [details.resolvedPath, rec(details.suffixResolution).to].filter((p): p is string => typeof p === "string" && p !== "");
    const cwd = realOrSelf(cwdOf(ctx));
    for (const p of opened) {
      const why = droneReadRefusal(realOrSelf(p.startsWith("/") ? p : join(cwd, p)), cwd, droneHiddenRoots());
      if (why) return { content: [{ type: "text", text: `Drone ${String(ev.toolName ?? "tool")} refused: ${why}` }], details: {}, isError: true };
    }
    return undefined;
  });

  // Record real `task` tool payloads (matched in `before_subagent_spawn` via parentToolCallId + itemIndex),
  // block nested drone spawns, and gate destructive bash commands while a Borg swarm is enforced.
  pi.on("tool_call", (event, ctx) => {
    const ev = rec(event);
    const rawToolName = String(ev.toolName ?? "");
    const input = rec(ev.input);

    if (isDroneContext(ctx)) {
      expireDrained(ctx);
      const droneProcess = process.env.BORG_DRONE === "1";
      const guarded = enforcedSessions.size > 0 || droneProcess;
      // Lower-cased for every drone check: `Bash` is bash.
      const toolName = rawToolName.toLowerCase();
      const cls = classifyDroneTool(toolName, input);
      if (guarded && toolName === "task") {
        return { block: true, reason: "Nested subagent spawns are blocked while a Borg swarm is active." };
      }
      if (guarded) {
        const halt = droneHaltReason(ctx);
        if (halt) return { block: true, reason: `Drone halted: ${halt}. Stop now and report what you did; do not retry.` };
      }
      if (guarded && cls === "exec") {
        return { block: true, reason: `Drone ${rawToolName} refused: drones run commands only through bash, as ${containedForm(sandboxBin)}.` };
      }
      if (guarded) {
        const fileWhy = droneFileRefusal(rawToolName, cls, input, ctx);
        if (fileWhy) return { block: true, reason: fileWhy };
      }
      if (guarded && toolName === "eval" && droneSandboxMode() !== "off") {
        return { block: true, reason: `Drone eval refused: it runs inside the host process and cannot be contained. Use bash as ${containedForm(sandboxBin)}.` };
      }
      if (guarded && (toolName === "bash" || toolName === "eval")) {
        let payload = toolName === "bash"
          ? (typeof input.command === "string" ? input.command : "")
          : (typeof input.code === "string" ? input.code : "");
        if (toolName === "bash") {
          // The contained executor's writable root is the directory bash runs
          // in: a drone may not choose another one.
          for (const k of ["cwd", "workdir", "working_dir", "workingDirectory", "dir", "directory"]) {
            const v = input[k];
            if (v === undefined || v === null || v === "") continue;
            const want = realOrSelf(cwdOf(ctx));
            const got = typeof v === "string" ? realOrSelf(v.startsWith("/") ? v : join(want, v)) : "";
            if (got !== want) return { block: true, reason: `Drone bash refused: it runs in the workspace (${want}), not in ${String(v)}` };
          }
          const c = containDroneBash(payload);
          if ("refuse" in c) return { block: true, reason: c.refuse };
          payload = c.inner;
        }
        const gateReasons = toolName === "bash" ? authorizeCommand(payload).reasons : authorizeEval(payload).reasons;
        if (gateReasons.length > 0) {
          // A drone may spend a matching single-use approval on its actual
          // command (serialized cross-process, fail-closed), mirroring the
          // main-session boundary; otherwise block.
          if (!acquireStoreLock()) {
            return { block: true, reason: `Drone ${toolName} blocked pending human approval: approval store lock unavailable (fail-closed)` };
          }
          let matched = false;
          try {
            if (droneProcess) {
              // A drone started by the Queen's omp executor knows its mission
              // and task: it may spend only that task's approval, and nothing
              // else when it cannot say which task it runs.
              const ownSwarm = process.env.BORG_SWARM_ID;
              const ownTask = process.env.BORG_TASK_ID;
              const fresh = ownSwarm && ownTask ? loadDiskSwarmById(ownSwarm) : null;
              if (fresh && consumeMatchingApproval(fresh, gateReasons, { taskId: ownTask, command: payload })) {
                persistSwarmToDisk(fresh);
                matched = true;
              }
            } else {
              // A subagent in this process: only the approval of the one wave
              // task it is bound to, and only when the host names its slot
              // (its spawning tool call or job id). "May be any of them"
              // serves halts and cancels; it never spends an approval.
              const bound: [string, string][] = [];
              for (const ek of enforcedSessions) {
                const b = droneBinding(ctx, ek);
                if (b.positive) for (const id of b.ids) bound.push([ek, id]);
              }
              const cached = bound.length === 1 ? swarms.get(bound[0][0]) : undefined;
              if (cached) {
                const fresh = reloadSwarmFromDisk(bound[0][0], cached);
                if (consumeMatchingApproval(fresh, gateReasons, { taskId: bound[0][1], command: payload })) {
                  persistSwarmToDisk(fresh);
                  matched = true;
                }
              }
            }
          } finally {
            releaseStoreLock();
          }
          if (!matched) {
            return { block: true, reason: `Drone ${toolName} blocked pending human approval: ${gateReasons.join(", ")}` };
          }
        }
      }
      return undefined;
    }

    const toolName = rawToolName;
    if (toolName === "task" && typeof ev.toolCallId === "string") noteTaskCall(ev.toolCallId, sessionKey(ctx));
    const sw = currentSwarm(ctx);
    // Whatever the state of a mission: an agent never grants itself a budget.
    const opens = patchPaths(input);
    if (classifyDroneTool(toolName.toLowerCase(), input) === "write") {
      const named = [...dronePathArgs(input), ...opens];
      if (named.some(p => /budget-grants\.jsonl|borg-settings\.json/i.test(p))) {
        return { block: true, reason: "Budgets and mission settings are a human act: `brain swarm extend`, `brain swarm set-limits` or an editor of your own." };
      }
      if (named.some(p => inMissionStore(p, ctx))) {
        return { block: true, reason: "The mission store is the operator's: stopping, resuming, approving or clearing a mission is a human act (/drones, or `brain swarm` in a terminal of their own)." };
      }
    }
    if (!sw || !engaged(sw)) {
      // Mission control is a human act whatever the state of a mission. With
      // none engaged here (none yet, or the operator's /drones stop released
      // the session) the approval gate below does not run, and
      // `brain swarm deploy --new` from this shell would replace the stopped
      // mission: brain.py takes a deploy without a terminal as a person's.
      if (toolName === "bash" || toolName === "eval") {
        const payload = toolName === "bash"
          ? (typeof input.command === "string" ? input.command : "")
          : (typeof input.code === "string" ? input.code : "");
        const reasons = toolName === "bash" ? authorizeCommand(payload).reasons : authorizeEval(payload).reasons;
        if (reasons.includes(SELF_GRANT_LABEL)) {
          return { block: true, reason: "Mission control (deploy, run, stop, resume, approve...) is a human act: the operator types it (/drones, or `brain swarm` in a terminal of their own)." };
        }
      }
      return undefined;
    }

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
        const activeCount = attachedSlots(key).length + pendingCountForSession(key);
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
      // Execution-boundary authorization: structured argv classification of
      // the actual command (bash) or extracted shell strings (eval).
      const gateReasons = toolName === "bash" ? authorizeCommand(payload).reasons : authorizeEval(payload).reasons;
      if (gateReasons.length > 0) {
        const gate = { requiresApproval: true, reasons: gateReasons };
        // Single-use approval consumption is check-and-persist: serialize it
        // cross-process (reload under lock, fail-closed) so one approval
        // cannot be spent twice.
        if (!acquireStoreLock()) {
          notify(ctx, `Drones BLOCKED ${toolName}: approval store lock unavailable; blocked fail-closed.`, "warning");
          return { block: true, reason: "Human approval required: approval store temporarily unavailable" };
        }
        let matched: WaveTask | null;
        try {
          const fresh = reloadSwarmFromDisk(sessionKey(ctx), sw);
          // The operator's own session: only the approval of a task still to
          // do, never of one a drone works on or one that has ended (R2-3).
          matched = consumeMatchingApproval(fresh, gate.reasons, { command: payload, eligible: t => t.status === "pending" && !taskHasDrone(t) });
          if (matched) persistSwarm(ctx, fresh);
        } finally {
          releaseStoreLock();
        }
        if (!matched) {
          notify(ctx, `Drones BLOCKED ${toolName}: human approval required for ${gate.reasons.join(", ")}.`, "warning");
          return { block: true, reason: `Human approval required: ${gate.reasons.join(", ")}` };
        }
      }
    }
    return undefined;
  });

  // Only intercept subagent routing when a `/drones` swarm is explicitly active or halted on this branch.
  pi.on("before_subagent_spawn", async (event, ctx) => {
    const ev = rec(event);
    const agent = String(ev.agent ?? "task");

    if (!isMain(ctx)) {
      expireDrained(ctx);
      if (enforcedSessions.size > 0) {
        return { block: true, reason: "Nested subagent spawns are blocked while a Borg swarm is active." };
      }
      return undefined;
    }

    if (typeof ev.parentToolCallId === "string") noteTaskCall(ev.parentToolCallId, sessionKey(ctx));
    const sw = currentSwarm(ctx);
    if (!sw || !engaged(sw)) return undefined;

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

      let curSw = currentSwarm(ctx);
      if (!curSw || !engaged(curSw)) return undefined;
      if (curSw.halted) {
        const reason = curSw.haltReason ?? "Swarm halted (budget/circuit-breaker). Run /drones recover or /drones stop.";
        notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
        return { block: true, reason };
      }

      // Synchronous check-and-reserve critical section (no awaits until slot is reserved).
      // Serialized cross-process by the store lock + disk reload (see acquireStoreLock).
      const lockHeld = acquireStoreLock();
      if (!lockHeld) {
        // Fail closed: check-and-reserve (incl. single-use approval spend)
        // must never run unlocked under lock contention.
        const reason = "Borg store lock unavailable; spawn blocked fail-closed (retry shortly).";
        notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
        return { block: true, reason };
      }
      try {
      const sKey = sessionKey(ctx);
      reconcileInFlight(ctx);
      const liveMap = inFlightFor(sKey);
      // Reload AFTER reconcile: reconcile may reset this session's stale
      // slots on the cached copy; the disk copy is the cross-process truth.
      curSw = reloadSwarmFromDisk(sKey, curSw);
      syncEnforced(sKey, curSw); // may have been released since this session's copy was made
      if (!enforcedSessions.has(sKey) || !(engaged(curSw) || curSw.stopRequested)) return undefined;
      if (curSw.halted || !curSw.active) {
        const reason = curSw.haltReason ?? "Swarm halted (budget/circuit-breaker). Run /drones recover or /drones stop.";
        notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
        return { block: true, reason };
      }
      const authHeld = authorityHeld(curSw.cwd, curSw.id);
      if (authHeld) {
        notify(ctx, `Drones BLOCKED spawn (${agent}): ${authHeld}`, "warning");
        return { block: true, reason: authHeld };
      }
      const shared = sharedStoreRefusal(curSw, globalLimits(curSw.id));
      if (shared) {
        const kind = haltKindForRefusal(shared);
        // Spending refusals halt the mission only when nothing is running;
        // with drones in flight they merely block this spawn.
        if (kind && liveMap.size === 0 && liveRunningCount(curSw) === 0) {
          markHalted(curSw, kind, shared);
          persistSwarm(ctx, curSw);
          void checkpointSwarm(ctx, curSw, shared).catch(() => undefined);
        }
        notify(ctx, `Drones BLOCKED spawn (${agent}): ${shared}`, "warning");
        return { block: true, reason: shared };
      }
      // Global concurrency: live-owned running tasks of ANY process count
      // toward the cap. Genuinely stale foreign tasks (dead owner, stale heartbeat) return
      // to pending; live-owned running tasks of ANY process count globally.
      resetStaleRunning(curSw);
      const liveRunning = liveRunningCount(curSw);
      const attached = attachedSlots(sKey);
      const unboundLocal = attached.filter(s => !s.waveTaskId).length;
      const inFlightCount = Math.max(attached.length, liveRunning + unboundLocal);
      if (inFlightCount >= curSw.maxConcurrency) {
        const reason = `Concurrency cap reached (${inFlightCount}/${curSw.maxConcurrency} drones in-flight). Wait for running drones to finish.`;
        notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
        return { block: true, reason };
      }

      // Spawn preflight: structured command classification of the payload
      // (command-position only). The authoritative boundary is tool_call
      // classification of the actual bash/eval command (see below).
      let approvedTaskId: string | null = null;
      const gate = checkApprovalGate(recorded.text, {
        kind: "subagent",
        toolName: "task",
        agent,
        role: resolveRole(agent),
      });
      if (gate.requiresApproval) {
        // The approval must exist and its task must be free to bind; it is
        // spent by the bound drone on its command at the execution boundary.
        const matched = consumeMatchingApproval(curSw, gate.reasons, { peek: true, eligible: t => t.status === "pending" && !t.held });
        if (!matched) {
          notify(ctx, `Drones BLOCKED spawn (${agent}): human approval required for ${gate.reasons.join(", ")}.`, "warning");
          return { block: true, reason: `Human approval required: ${gate.reasons.join(", ")}` };
        }
        approvedTaskId = matched.id;
      }

      const rs = makeRouterState(ctx, curSw);
      const decision = routeDrone(agent, configured, rs);
      if (decision.blocked || decision.model.length === 0) {
        const reason = decision.blocked ?? `Drones halted: no safe model available for ${agent}`;
        if (reason.includes("reserved for independent review")) {
          // Soft block: writer waves cannot consume the protected review reserve,
          // but the swarm stays alive for the auditor/sentinel dispatch.
          notify(ctx, `Drones BLOCKED spawn (${agent}): ${reason}`, "warning");
          return { block: true, reason };
        }
        markHalted(curSw, /dispatch budget exhausted/i.test(reason) ? "dispatches" : "breaker", reason);
        persistSwarm(ctx, curSw);
        void checkpointSwarm(ctx, curSw, reason).catch(() => undefined);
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
        sKey,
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
      if (trackedTask) ensureHeartbeat(sKey);
      const dKey = `${decision.role} (${agent}) -> ${decision.model[0]}`;
      dispatches.set(dKey, (dispatches.get(dKey) ?? 0) + 1);
      persistSwarm(ctx, curSw);
      return { model: decision.model, note: `Borg ${decision.role}: ${decision.note}` };
      } finally {
        if (lockHeld) releaseStoreLock();
      }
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
      // Mutating subcommands run under the store lock (reentrant; fail-open
      // best-effort) with a disk reload first, so operator writes do not
      // clobber a concurrent spawn/settle from another process.
      const MUTATING: Record<string, true> = { deploy: true, wave: true, approve: true, recover: true, stop: true, checkpoint: true, plan: true, "drop-drained": true };
      const cmdLockHeld = MUTATING[sub] ? acquireStoreLock() : false;
      if (cmdLockHeld) {
        const cachedSw = swarms.get(sessionKey(ctx));
        if (cachedSw) reloadSwarmFromDisk(sessionKey(ctx), cachedSw);
      }
      try {

      if (sub === "help" || sub === "-h" || sub === "--help") {
        notify(ctx, [
          "Drones (/drones) — OpenCode Go-first swarm orchestration & guardrails:",
          "  /drones status",
          "  /drones roles [agent]      (inspect role -> model routing & Go quota)",
          "  /drones plan <goal>        (stage 3-wave plan + approval/overlap checks)",
          "  /drones deploy [--policy go-first|strict-go|hybrid] [--concurrency 1-16] [--budget N] <goal>",
          "                             (--new replaces the mission here unless its drones are at work or its work is unaudited; --supersede replaces it anyway and stops its drones)",
          "  /drones wave [status | add <role> <title> [--files a,b] [--heavy] | next | done <id> [note] | fail <id> [reason]]",
          "  /drones approve <task-id>  (explicit human approval for gated task)",
          "  /drones checkpoint [note]  (persist swarm state to branch + disk store + Collective checkpoint)",
          "  /drones recover [swarm-id] (restore swarm by id from shared disk store, or current swarm after crash/compaction/model switch)",
          "  /drones stop               (stop the swarm here; the Queen starts nothing until /drones recover or brain swarm resume)",
          "  /drones drop-drained       (end the hold on drone jobs of an ended session that never reported; they may still run, unguarded)",
        ].join("\n"), "info");
        return;
      }

      if (sub === "status") {
        await refreshGoUsage();
        reconcileInFlight(ctx);
        const sKey = sessionKey(ctx);
        const liveSlots = attachedSlots(sKey);
        const sw = currentSwarm(ctx);
        const preset = presetOf(ctx) ?? "default";
        const mode = quotaMode(goUsed);
        const cool = coolingSet();
        const lines = [
          "=== Borg Drones ===",
          `preset: ${preset} | Go quota: ${goUsed === undefined ? "unknown" : `${Math.round(goUsed * 100)}% (${goResets || mode})`} | mode: ${mode}`,
          `cooling models: ${cool.size ? [...cool].join(", ") : "none"} | writers: ${wrote.size ? [...wrote].join(", ") : "none"}`,
          `authority: ${authorityLabel()}`,
        ];
        if (!sw) {
          lines.push("swarm: idle (default OMP / omp-hybrid / omp-go routing undisturbed)");
        } else {
          refreshBlockedCommands(sw);
          const wave = sw.waves[sw.currentWave - 1];
          const status = swarmStatusLabel(sw);
          lines.push(
            `swarm: ${sw.id} [${status}] policy=${effectivePolicy(sw.policy, presetOf(ctx))}`,
            ...(sw.halted && sw.haltReason ? [`halt reason: ${terminalSafe(String(sw.haltReason)).text}`] : []),
            ...(sw.haltKind ? [`haltKind: ${sw.haltKind}`] : []),
            ...(sw.verification ? [`verification: ${sw.verification.status}${sw.verification.reason ? ` — ${terminalSafe(String(sw.verification.reason)).text}` : ""}${sw.verification.by.length ? ` (by ${sw.verification.by.join(", ")})` : ""}`] : []),
            `goal: ${terminalSafe(String(sw.goal)).text}`,
            `limits: in-flight=${liveSlots.length}/${sw.maxConcurrency}${liveSlots.length ? ` (${liveSlots.map(s => s.jobId || s.requestedName || s.agent).join(", ")})` : ""} | dispatches=${sw.dispatchesUsed}/${sw.maxDispatches} | failures=${sw.failures}/${sw.maxFailures} | autonomy=${sw.autonomy ? "on" : "off"} | review-reserve=${sw.reserveReview}`,
            `wave ${sw.currentWave}/${sw.waves.length}: ${wave?.name ?? "?"}`,
          );
          for (const t of wave?.tasks ?? []) {
            const gateTag = t.requiresApproval ? (t.approved ? " [APPROVED]" : ` [NEEDS APPROVAL: ${(t.approvalReasons ?? []).join(", ")}]`) : "";
            const runTag = t.model ? ` <${t.jobId ? `${t.jobId}@` : ""}${t.model}>` : "";
            lines.push(`  - ${t.id} (${t.role}) [${t.status}] ${terminalSafe(String(t.title)).text}${runTag}${gateTag}`);
            if (t.requiresApproval && !t.approvedConsumed) {
              lines.push(`      approval ${approvalScope(t)}`);
              shownApprovals.set(`${sw.id}/${t.id}`, approvalShownAs(t));
            }
          }
          if (sw.lastCheckpoint) lines.push(`last checkpoint: ${terminalSafe(String(sw.lastCheckpoint)).text}`);
        }
        const drainNote = drainingNote();
        if (drainNote) lines.push(`draining:${drainNote}`);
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
        // Defaults come from the supported settings interface (borg-settings.json
        // beside the swarm store); CLI flags override per-deployment.
        const settings = loadBorgSettings();
        let policy: SwarmPolicy = presetOf(ctx) === "opencode-go" ? "strict-go" : presetOf(ctx)?.endsWith("-hybrid") ? "hybrid" : "go-first";
        let maxConcurrency = settings.maxConcurrency;
        let maxDispatches = settings.maxDispatches;
        let maxFailures = settings.maxFailures;
        let reserveReview = settings.reserveReview;
        let autonomy = settings.autonomy;
        let forceNew = false;
        let supersede = false;
        const goalParts: string[] = [];
        const boundedNum = (raw: string | undefined, lo: number, hi: number): number | null => {
          const n = Number(raw);
          return Number.isFinite(n) && n >= lo && n <= hi ? Math.floor(n) : null;
        };
        for (let i = 0; i < rest.length; i++) {
          const tok = rest[i];
          if (tok === "--policy" && i + 1 < rest.length) {
            const p = rest[++i];
            if (Object.hasOwn(VALID_POLICIES, p)) policy = p as SwarmPolicy;
          } else if (tok === "--concurrency" && i + 1 < rest.length) {
            maxConcurrency = clampConcurrency(Number(rest[++i]));
          } else if ((tok === "--budget" || tok === "--max-dispatches") && i + 1 < rest.length) {
            maxDispatches = boundedNum(rest[++i], ...BORG_RANGES.maxDispatches) ?? maxDispatches;
          } else if ((tok === "--failures" || tok === "--max-failures") && i + 1 < rest.length) {
            maxFailures = boundedNum(rest[++i], ...BORG_RANGES.maxFailures) ?? maxFailures;
          } else if (tok === "--reserve" && i + 1 < rest.length) {
            reserveReview = boundedNum(rest[++i], ...BORG_RANGES.reserveReview) ?? reserveReview;
          } else if (tok === "--autonomy" && i + 1 < rest.length) {
            const v = rest[++i];
            if (v === "on" || v === "true") autonomy = true;
            else if (v === "off" || v === "false") autonomy = false;
          } else if (tok === "--new") {
            forceNew = true;
          } else if (tok === "--supersede") {
            forceNew = true;
            supersede = true;
          } else {
            goalParts.push(tok);
          }
        }
        const { code: deployCode, request: deployRequest, rest: goalWords } = authorityCode(goalParts);
        const goal = goalWords.join(" ").trim();
        if (!goal) {
          notify(ctx, `Usage: /drones ${sub} [--policy go-first|strict-go|hybrid] [--concurrency 1-16] [--budget N] [--failures N] [--reserve N] [--autonomy on|off] [--new | --supersede] <goal>`, "warning");
          return;
        }
        // Reliable recovery over silent recreation: an existing active/halted
        // swarm for this cwd is resumed, never replaced implicitly.
        if (sub === "deploy" && !forceNew) {
          const existing = currentSwarm(ctx) ?? loadDiskSwarmForCwd(cwdOf(ctx), true);
          if (existing && engaged(existing)) {
            persistSwarm(ctx, existing);
            notify(
              ctx,
              `Resumed existing swarm ${existing.id} (wave ${existing.currentWave}/${existing.waves.length}, dispatches ${existing.dispatchesUsed}/${existing.maxDispatches}) instead of creating a new one. Use --new to replace it.`,
              "info",
            );
            return;
          }
        }
        if (refuseWhileAtWork(ctx, `/drones ${sub}`)) return;
        // A-1 (brain.py queen_hold): a replacement never silently displaces a
        // mission whose drones (of any interface or process) are at work, or
        // whose work no auditor has reviewed. Only the operator's
        // explicit --supersede does, and it stops the drones in flight.
        if (sub === "deploy" && !supersede) {
          const ws = workspaceOf(cwdOf(ctx));
          for (const old of readDiskSwarms()) {
            if (old.cwd !== ws || !(old.active || old.halted)) continue;
            const running = allTasks(old).filter(t => t.status === "running").map(t => String(t.id));
            const unaudited = unauditedWork(old);
            if (!running.length && !unaudited.length) continue;
            const why = [
              running.length ? `drone(s) still at work (${running.join(", ")})` : "",
              unaudited.length ? `work no auditor has reviewed (${unaudited.join(", ")})` : "",
            ].filter(Boolean).join(" and ");
            notify(ctx, `/drones deploy refused: mission ${old.id} in this workspace has ${why}; a new mission would displace it. ` +
              `Let it finish, stop it with /drones stop, or replace it anyway with /drones deploy --supersede <goal> ` +
              `(its drones in flight are stopped${unaudited.length ? " and that work stays unreviewed" : ""}). Nothing was changed.`, "warning");
            return;
          }
        }
        if (sub === "deploy" && authorityEnforced()) {
          // Deploying over a stop or halt (or where the daemon holds a stop) is a human act.
          const ws = workspaceOf(cwdOf(ctx));
          const over = readDiskSwarms().filter(o => o.cwd === ws && (o.active || o.halted) && (o.stopRequested || o.halted));
          if (authorityHeld(ws) || (forceNew && over.length)) {
            const d = authorityDecide(["--kind", "deploy-over-stop", "--workspace", ws, "--summary",
              `deploy ${JSON.stringify(goal.slice(0, 200))} over ${over.map(o => o.id).join(", ") || "a stop"}`], deployCode,
              `deploy:${ws}`, deployRequest);
            const spent = d.ok && authorityRun(["consume", "--kind", "deploy-over-stop", "--workspace", ws]).ok === true;
            if (!spent) {
              notify(ctx, `${d.ok ? "Nothing was deployed: the approval could not be spent" : d.text}` +
                `${d.request ? `\nDeploy with: /drones deploy ${forceNew ? (supersede ? "--supersede " : "--new ") : ""}--request ${d.request} --code <one-time code> <goal>` : ""}`, "warning");
              return;
            }
            notify(ctx, d.text, "info");
          }
        }
        const waves = defaultWaves(goal, maxConcurrency);
        if (waves.length > settings.maxWaves) {
          notify(ctx, `Swarm plan exceeds max waves (${settings.maxWaves})`, "warning");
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
          cwd: workspaceOf(cwdOf(ctx)),
          // Autonomy controls auto-progression only; deploy always activates routing+guardrails.
          active: sub === "deploy",
          halted: false,
          haltReason: null,
          policy: effPolicy,
          maxConcurrency,
          maxDispatches,
          maxFailures,
          autonomy,
          reserveReview,
          dispatchesUsed: 0,
          failures: 0,
          currentWave: 1,
          waves,
          objective: deps.stateFor(ctx).objective,
          lastCheckpoint: null,
          updatedAt: new Date().toISOString(),
          ...missionLimitDefaults(),
        };
        // Tombstone any superseded on-disk swarm for this cwd so the store never
        // holds two ACTIVE records for one working directory.
        if (sub === "deploy") {
          for (const old of readDiskSwarms()) {
            if (old.id !== sw.id && old.cwd === sw.cwd && (old.active || old.halted)) {
              // its owners (any interface) end the drones in flight at their next heartbeat/tool call
              if (allTasks(old).some(t => t.status === "running")) old.stopRequested = true;
              old.active = false;
              old.halted = false;
              old.updatedAt = new Date().toISOString();
              persistSwarmToDisk(old);
            }
          }
        }
        clearInFlight(sessionKey(ctx), branchOf(ctx).length);
        const cpNote = await checkpointSwarm(ctx, sw, `${sub === "deploy" ? "Deployed" : "Planned"}: ${goal}`);
        const gate = checkApprovalGate(goal, { kind: "goal" });
        const lines = [
          `Swarm ${sw.id} ${sub === "deploy" ? "DEPLOYED" : "PLANNED"} (policy=${effPolicy}, concurrency=${maxConcurrency}, budget=${maxDispatches}, failures=${maxFailures}, reserve=${reserveReview}, autonomy=${autonomy ? "on" : "off"})`,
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
        refreshBlockedCommands(sw); // the approval is bound to the store's blocked command: name that one
        const shownKey = `${sw.id}/${target.id}`;
        const seen = shownApprovals.get(shownKey);
        if (seen !== undefined && seen !== approvalShownAs(target)) {
          shownApprovals.set(shownKey, approvalShownAs(target));
          notify(ctx, `Nothing approved: the command task '${taskId}' waits on changed since /drones status showed it. ` +
            `Its approval now ${approvalScope(target)}. Run /drones approve ${taskId} again to approve this one.`, "warning");
          return;
        }
        let authorityNote = "";
        if (authorityEnforced()) {
          // The daemon decides, with the operator's one-time code; the flag below is a mirror.
          // The daemon keeps the command's words and computes their digest
          // itself (brain.py authority_task_fields): what the operator reads
          // is what is bound. A cut or withheld command goes as its digest alone.
          const words = typeof target.blockedCommand === "string" ? target.blockedCommand : "";
          const whole = words !== "" && words.length < BLOCKED_COMMAND_MAX && !words.startsWith("[blocked command withheld");
          const fields = ["--kind", "approve", "--mission", sw.id, "--task", target.id, "--workspace", sw.cwd,
            ...(whole ? [`--command=${words}`] : ["--summary", terminalSafe(`task: ${target.title}`).text.slice(0, 500)])];
          if (target.blockedCommandDigest) fields.push("--digest", target.blockedCommandDigest);
          for (const r of target.approvalReasons ?? []) fields.push("--label", r);
          const given = authorityCode(rest.slice(1));
          const code = given.code ?? given.rest.find(x => /^\d{6}$/.test(x));
          const d = authorityDecide(fields, code, `approve:${sw.id}/${target.id}`, given.request);
          if (!d.ok) {
            notify(ctx, `${d.text}${d.request ? `\nApprove this request with: /drones approve ${taskId} <one-time code>` : ""}`, "warning");
            return;
          }
          authorityNote = ` ${d.text}.`;
        }
        target.approved = true;
        // A new approval carries its own time (as brain.py swarm approve), or
        // the store's copy of the one spent before would be merged back in
        // and the operator could never approve the task again.
        delete target.approvedConsumed;
        Object.assign(target, { approvedAt: new Date().toISOString(), approvedBy: "operator" });
        if (target.status === "blocked-approval") target.status = "pending";
        const cpNote = await checkpointSwarm(ctx, sw, `Human approved task ${taskId} (${(target.approvalReasons ?? []).join(", ")})`);
        if (sw.active && sw.autonomy) maybeAutoAdvanceWave(ctx, sw);
        notify(ctx, `Approved ${taskId} (single-use) in ${sw.id}; the approval ${approvalScope(target)}.${authorityNote} ${cpNote}`, "info");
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
          const check = validateWave([...wave.tasks.filter(t => t.status !== "done" && t.status !== "failed" && t.status !== "blocked"), candidate], sw.maxConcurrency);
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
          t.outcome = "answered"; // the operator says so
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
            markHalted(sw, "breaker", `Swarm circuit breaker tripped after ${sw.failures}/${sw.maxFailures} failures. Run /drones recover or /drones stop.`);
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
            const cp = await checkpointSwarm(ctx, sw, "All waves complete; their results were not verified by this session");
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
        let sw: SwarmState | null;
        const recoverGiven = authorityCode(rest);
        const recoverCode = recoverGiven.code ?? recoverGiven.rest.slice(1).find(x => /^\d{6}$/.test(x));
        const recoverId = recoverGiven.rest[0];
        if (recoverId) {
          sw = loadDiskSwarmById(recoverId);
          if (!sw) {
            notify(ctx, `No swarm '${recoverId}' found in the shared store (${swarmDirOf()}). Nothing was created.`, "warning");
            return;
          }
          if (sw.cwd !== workspaceOf(cwdOf(ctx))) {
            notify(ctx, `Swarm '${recoverId}' belongs to ${sw.cwd}, not ${cwdOf(ctx)}; refusing cross-directory recovery. Nothing was changed.`, "warning");
            return;
          }
          const replaced = currentSwarm(ctx);
          if (replaced?.id !== sw.id && refuseWhileAtWork(ctx, "/drones recover")) return;
          if (replaced && replaced.id !== sw.id && engaged(replaced)) {
            notify(ctx, `Recovering '${recoverId}' replaces active swarm '${replaced.id}' in this session.`, "warning");
          }
          persistSwarm(ctx, sw);
        } else {
          // The branch says which mission; what became of it since is in the store.
          const bound = rebindSwarm(ctx);
          sw = bound && (loadDiskSwarmById(bound.id) ?? bound);
        }
        if (!sw) {
          notify(ctx, `No swarm state found on this branch or in the shared store (${swarmDirOf()}) to recover. Nothing was created.`, "info");
          return;
        }
        if (authorityEnforced() && (sw.stopRequested || sw.halted || authorityHeld(sw.cwd, sw.id))) {
          // Lifting a stop or halt is a human act: the daemon decides, with the one-time code.
          const d = authorityDecide(["--kind", "resume", "--mission", sw.id, "--workspace", sw.cwd, "--summary",
            "resume (/drones recover), which also resets the failure count (circuit breaker) so failed tasks can run again"],
          recoverCode, `resume:${sw.id}`, recoverGiven.request);
          const spent = d.ok && authorityRun(["consume", "--kind", "resume", "--mission", sw.id]).ok === true;
          const still = spent ? authorityHeld(sw.cwd, sw.id) : null;
          if (!d.ok || !spent || still) {
            notify(ctx, `${d.ok ? (still ?? "Nothing was resumed: the approved resume could not be spent") : d.text}` +
              `${d.request ? `\nResume this request with: /drones recover ${sw.id} <one-time code>` : ""}`, "warning");
            return;
          }
          notify(ctx, d.text, "info");
        }
        reconcileInFlight(ctx);
        const liveTaskIds = new Set(
          attachedSlots(sessionKey(ctx)).map(s => s.waveTaskId).filter((id): id is string => Boolean(id)),
        );
        // Tasks a drone slot of this process holds, in any session. One this
        // process owns that no slot holds has no drone here to report it.
        const heldHere = heldTaskIds(sw.id);
        if (sw.dispatchesUsed < sw.maxDispatches) {
          sw.failures = 0;
          sw.halted = false;
          sw.haltReason = null;
          sw.haltKind = null;
          sw.haltedAt = null;
          sw.verification = undefined;
          sw.checkpoint = null;
          delete sw.stopRequested;
          delete sw.routingReleased;
          delete sw.stoppedBy;
          releasing.delete(sessionKey(ctx));
          sw.active = true;
          // Reopen only genuinely orphaned "running" tasks: not live in this
          // session AND ownership not live in any process (fresh heartbeat
          // or alive owner pid). Genuinely active foreign tasks stay running.
          for (const w of sw.waves) {
            for (const t of w.tasks) {
              const mySession = typeof t.ownerSession === "string" && (swarms.has(t.ownerSession) || inFlightBySession.has(t.ownerSession));
              const orphanHere = t.ownerPid === process.pid && mySession && !heldHere.has(t.id);
              if (t.status === "blocked" || (t.status === "running" && !liveTaskIds.has(t.id) && (!isLiveOwner(t) || orphanHere))) {
                t.status = "pending";
                delete t.outcome;
                clearOwnership(t);
                t.startedAt = undefined;
                t.jobId = undefined;
              }
            }
          }
          persistSwarm(ctx, sw, true);
        } else {
          markHalted(sw, "dispatches", `Swarm dispatch budget exhausted (${sw.dispatchesUsed}/${sw.maxDispatches}). Run /drones stop or start a new swarm.`);
          delete sw.stoppedBy;
          persistSwarm(ctx, sw);
        }
        notify(ctx, `Recovered swarm ${sw.id} at wave ${sw.currentWave}/${sw.waves.length} [${sw.active ? "ACTIVE" : "HALTED"}] (dispatches ${sw.dispatchesUsed}/${sw.maxDispatches}).`, "info");
        return;
      }

      if (sub === "drop-drained") {
        const n = expireDrained(ctx, true);
        notify(ctx, n
          ? `Dropped the hold on ${n} drone job(s) of an ended session that never reported. If such a job is still running, this extension no longer guards it: check the host's jobs and stop it there. Their tasks were returned to pending when the session ended.`
          : "No drone job of an ended session is held here. Nothing was changed.", n ? "warning" : "info");
        return;
      }

      if (sub === "stop" || sub === "halt") {
        const cached = currentSwarm(ctx);
        const mine = cached ? loadDiskSwarmById(cached.id) ?? cached : null;
        const ws = workspaceOf(cwdOf(ctx));
        const here = readDiskSwarms().filter(s => s.cwd === ws && (s.active || s.halted));
        const key = sessionKey(ctx);
        const atWork = workingCount(key);
        // The one whose drones run in this session; else one at work before one that has ended, and a mission before a reading job.
        const all = mine && (mine.active || mine.halted || atWork > 0) ? [mine, ...here] : here;
        const sw = (atWork > 0 && all[0] === mine ? mine : undefined) ?? all.find(s => s.active && s.origin !== "queen-drone") ?? all.find(s => s.active) ?? all[0];
        if (!sw) {
          notify(ctx, `No active swarm to halt in this workspace, so nothing holds the Queen either.${drainingNote()}`, "info");
          return;
        }
        if (!sw.stopRequested || !sw.halted) {
          markHalted(sw, "stopped", `Stopped by operator (/drones stop)${sw.haltReason ? `; before that: ${sw.haltReason}` : ""}`);
        }
        sw.stopRequested = true;
        delete sw.stoppedBy;
        if (atWork > 0) {
          releasing.add(key);
        } else {
          sw.routingReleased = true;
          clearInFlight(key, branchOf(ctx).length);
        }
        const cp = await checkpointSwarm(ctx, sw, "Swarm halted by operator");
        // Anyone may record a stop at the daemon; only a person with the code lifts it.
        const recorded = authorityEnforced()
          ? (recordStop(sw.id, sw.cwd, "stopped by operator (/drones stop)")
            ? " The stop is recorded by the authorization service."
            : " The authorization service could not record the stop (busy or unreachable): it is stopped here, sent again at every check, and held until it is recorded.")
          : "";
        const others = here.filter(s => s.active && s.id !== sw.id).map(s => s.id);
        notify(ctx, `Halted swarm ${sw.id}. ${atWork > 0
          ? `${atWork} drone(s) still at work are refused every further tool; default OMP routing returns when they have reported.`
          : "Default OMP routing restored."} The Queen starts no mission in this workspace until ` +
          `/drones recover ${sw.id} or \`brain swarm resume ${sw.id}\`.` +
          `${others.length ? ` Still running here: ${others.join(", ")}.` : ""}${drainingNote()}${recorded} ${cp}`, "info");
        return;
      }

      notify(ctx, `Unknown /drones subcommand '${sub}'. Run /drones help.`, "warning");
      } finally {
        if (cmdLockHeld) releaseStoreLock();
      }
    },
  });

  const controller: DronesController = {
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
    /**
     * /new or a new session start: the host is expected to have cancelled
     * this session's jobs, and no report of them may come. Their tasks return
     * to pending at once, as before. The slots stay, detached (they hold no
     * cap), as a draining guard: should a drone still be at work after all,
     * it stays under its mission's rules (refused after a stop) until it
     * reports or the mission's drone timeout has passed.
     */
    jobsCancelled(key: string): void {
      const map = inFlightFor(key);
      const slots = [...map.values()].filter(s => !s.drainUntil);
      if (slots.length === 0) return;
      const release = releasing.delete(key);
      clearPendingForSession(key);
      const cached = swarms.get(key);
      const timeoutS = cached?.droneTimeoutSeconds ?? settingsDroneTimeoutS();
      const until = Date.now() + timeoutS * 1000;
      for (const slot of slots) {
        if (!slot.detached) slot.detached = true;
        slot.drainUntil = until;
      }
      if (!cached) {
        syncEnforced(key, null);
        return;
      }
      withStoreLock(() => {
        const sw = reloadSwarmFromDisk(key, cached);
        for (const slot of slots) {
          const task = findWaveTask(sw, slot.waveTaskId);
          slot.waveTaskId = null; // a later report is not this task's
          if (task?.status !== "running") continue;
          task.status = "pending";
          clearOwnership(task);
          task.startedAt = undefined;
          task.jobId = undefined;
        }
        // Routing returns as before; the guard stays with the draining slots.
        if (release && sw.stopRequested) sw.routingReleased = true;
        sw.updatedAt = new Date().toISOString();
        persistSwarmToDisk(sw);
        syncEnforced(key, sw);
      });
    },
    /**
     * The session shut down. Should drones of it still be at work here, they
     * drain as after /new (their session keeps its guard until they report or
     * time out, then lets go); otherwise its state goes at once.
     */
    clearSession(key: string): void {
      controller.jobsCancelled(key);
      diskFallbackAttempted.delete(key);
      clearInFlight(key, 0); // keeps draining slots
      if (inFlightFor(key).size > 0) {
        closedSessions.add(key);
        return;
      }
      inFlightBySession.delete(key);
      swarms.delete(key);
      enforcedSessions.delete(key);
    },
  };
  return controller;
}
