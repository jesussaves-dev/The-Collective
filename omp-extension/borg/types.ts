// Shared types and safe boundary helpers for The Collective / Unimatrix / Assimilate / Drones.
// Pure Node/Bun compatible TypeScript (erasable types only, no Bun-only globals).
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";

export const RECALL_TYPE = "collective.recall";
export const CONTEXT_TYPE = "collective.context";
export const BIND_TYPE = "collective.objective";
export const SWARM_TYPE = "borg.swarm";
export const BRAIN_PROTOCOL_VERSION = "2.0";
// No machine-specific default: sibling ../bin/brain wins (resolveBrainBin),
// otherwise the `brain` command on PATH (or $BRAIN_BIN at the call site).
export const DEFAULT_BRAIN_BIN = "brain";

export type Entry = {
  type: string;
  customType?: string;
  content?: unknown;
  data?: unknown;
  details?: unknown;
  preset?: unknown;
};

export type SessionState = {
  content: string | null;
  warmRecalls: string[];
  contextContent: string | null;
  warmContexts: string[];
  warmContextHashes: Record<string, Record<string, string>>;
  lastContextSha: string | null;
  suppressed: boolean;
  cwd: string;
  objective: string | null;
  checkpoint: string | null;
  pending: string | null;
  model: string | null;
};

export type CtxLike = {
  cwd?: unknown;
  isSubagent?: unknown;
  parentSessionId?: unknown;
  agent?: { kind?: unknown; name?: unknown };
  model?: { provider?: unknown; id?: unknown };
  sessionManager?: {
    getBranch?: () => readonly Entry[];
    getSessionId?: () => string;
  };
  sessionModes?: { getState?: () => unknown };
  ui?: { notify?: (msg: string, level?: string) => void };
};

export type ExecResult = {
  code?: number;
  stdout?: string;
  stderr?: string;
};

export type OptionalPi = {
  registerCommand?: ExtensionAPI["registerCommand"];
  registerTool?: ExtensionAPI["registerTool"];
  zod?: {
    object: (s: Record<string, unknown>) => unknown;
    string: () => { optional: () => unknown; describe?: (d: string) => unknown };
    number?: () => { optional: () => unknown; int?: () => { optional: () => unknown } };
    boolean?: () => { optional: () => unknown };
  };
};

export function cx(ctx: unknown): CtxLike {
  if (ctx !== null && typeof ctx === "object") {
    const typed: CtxLike = ctx;
    return typed;
  }
  return {};
}

export function rec(v: unknown): Record<string, unknown> {
  if (v !== null && typeof v === "object") {
    const typed: Record<string, unknown> = v;
    return typed;
  }
  return {};
}

export function strField(v: unknown, key: string): string {
  const x = rec(v)[key];
  return typeof x === "string" ? x : "";
}

export function numField(v: unknown, key: string): number | undefined {
  const x = rec(v)[key];
  return typeof x === "number" && Number.isFinite(x) ? x : undefined;
}

export function boolField(v: unknown, key: string): boolean {
  return rec(v)[key] === true;
}

export function cwdOf(ctx: unknown): string {
  const c = cx(ctx).cwd;
  return typeof c === "string" && c ? c : process.cwd();
}

export function sessionKey(ctx: unknown): string {
  try {
    return String(cx(ctx).sessionManager?.getSessionId?.() ?? "default");
  } catch {
    return "default";
  }
}

export function branchOf(ctx: unknown): readonly Entry[] {
  try {
    return cx(ctx).sessionManager?.getBranch?.() ?? [];
  } catch {
    return [];
  }
}

/** Main-agent guard unified across all hooks: excludes subagents across providers while tolerating omitted ctx.agent. */
export function isMain(ctx: unknown): boolean {
  const c = cx(ctx);
  if (c.isSubagent === true) return false;
  if (typeof c.parentSessionId === "string" && c.parentSessionId.length > 0) return false;
  const k = c.agent?.kind;
  if (k !== undefined && k !== "main") return false;
  const name = c.agent?.name;
  if (typeof name === "string" && name.length > 0 && name !== "main") return false;
  return true;
}

/** Active session preset from branch history (e.g. "gemini-hybrid", "opencode-go", "claude"). */
export function presetOf(ctx: unknown): string | undefined {
  let name: string | undefined;
  for (const e of branchOf(ctx)) {
    if (e.type === "model_preset" && typeof e.preset === "string" && e.preset) {
      name = e.preset;
    }
  }
  return name;
}

/** Active model identifier formatted as provider/id when exposed on ctx. */
export function modelOf(ctx: unknown): string | undefined {
  const m = cx(ctx).model;
  if (!m) return undefined;
  const prov = typeof m.provider === "string" ? m.provider : "";
  const id = typeof m.id === "string" ? m.id : "";
  if (prov && id) return `${prov}/${id}`;
  return id || undefined;
}

/** Resolve sibling bin/brain relative to this checkout, falling back to the default path. */
export function resolveBrainBin(metaUrl: string): string {
  try {
    const localBin = fileURLToPath(new URL("../bin/brain", metaUrl));
    if (existsSync(localBin)) return localBin;
  } catch {
    // Fall back when running in unusual module loaders.
  }
  return DEFAULT_BRAIN_BIN;
}

export function optionalApi(pi: ExtensionAPI): OptionalPi {
  return pi as unknown as OptionalPi;
}

export function notify(ctx: unknown, msg: string, level: "info" | "warning" | "error" = "info"): void {
  cx(ctx).ui?.notify?.(msg, level);
}

/** Minimal shell-like tokenizer supporting single/double quotes (no shell execution). */
export function tokenizeArgs(raw: string): string[] {
  const tokens: string[] = [];
  let cur = "";
  let quote: "'" | '"' | null = null;
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i];
    if (quote) {
      if (ch === "\\" && quote === '"' && i + 1 < raw.length) {
        cur += raw[++i];
      } else if (ch === quote) {
        quote = null;
      } else {
        cur += ch;
      }
    } else if (ch === "'" || ch === '"') {
      quote = ch;
    } else if (/\s/.test(ch)) {
      if (cur) {
        tokens.push(cur);
        cur = "";
      }
    } else {
      cur += ch;
    }
  }
  if (cur) tokens.push(cur);
  return tokens;
}

export function sanitizeSingleLine(text: string, maxLen = 180): string {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length > maxLen ? `${flat.slice(0, maxLen - 1)}…` : flat;
}

export function normalizeVaultPath(v: string): string | null {
  const t = v.trim().replace(/^\[\[/, "").replace(/\]\]$/, "");
  if (!t || /\s/.test(t) || !t.includes("/") || t.startsWith("/") || t.includes("..")) return null;
  return t.endsWith(".md") ? t : `${t}.md`;
}
