// The Collective (/collective) — persistent memory and shared knowledge command interface.
// Wraps the canonical `brain` CLI without duplicating storage, indexing, or privacy gates.
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import {
  BIND_TYPE,
  cwdOf,
  modelOf,
  normalizeVaultPath,
  notify,
  optionalApi,
  presetOf,
  sanitizeSingleLine,
  tokenizeArgs,
  type SessionState,
} from "./types.ts";

export type CollectiveDeps = {
  brainBin: string;
  stateFor: (ctx: unknown) => SessionState;
  bindObjective: (ctx: unknown, raw: string) => Promise<boolean>;
  unbindObjective: (ctx: unknown) => void;
  checkpointViaCli: (ctx: unknown, objective: string, summary: string, source?: string) => Promise<{ ok: boolean; detail: string }>;
};

const FEEDBACK_KINDS: Record<string, true> = { miss: true, irrelevant: true, duplicate: true, stale: true, useful: true };

function formatOutput(stdout?: string, stderr?: string, maxChars = 3600): string {
  const out = `${stdout ?? ""}${stderr ? (stdout ? "\n" : "") + stderr : ""}`.trim();
  if (!out) return "(no output)";
  return out.length > maxChars ? `${out.slice(0, maxChars - 16)}\n… (truncated)` : out;
}

export function registerCollectiveCommands(pi: ExtensionAPI, deps: CollectiveDeps): void {
  const reg = optionalApi(pi).registerCommand;
  if (!reg) return;

  const execBrain = async (ctx: unknown, args: string[], timeout = 5000) => {
    try {
      return await pi.exec(deps.brainBin, args, { cwd: cwdOf(ctx), timeout });
    } catch {
      return { code: 1, stdout: "", stderr: "Collective CLI unavailable" };
    }
  };

  // Preserve backward-compatible slash aliases.
  reg.call(pi, "collective-bind", {
    description: "Bind this session to a Collective objective note (vault-relative .md path)",
    handler: async (args: string, ctx: unknown) => {
      const ok = await deps.bindObjective(ctx, String(args ?? ""));
      notify(ctx, ok ? "Collective: objective bound" : "Collective: not a vault objective path", ok ? "info" : "warning");
    },
  });

  reg.call(pi, "collective-checkpoint", {
    description: "Persist a progress checkpoint handoff for the bound objective",
    handler: async (args: string, ctx: unknown) => {
      const state = deps.stateFor(ctx);
      const summary = String(args ?? "").trim();
      if (!state.objective || !summary) {
        notify(ctx, "Collective: bind an objective and give a summary", "warning");
        return;
      }
      try {
        const res = await deps.checkpointViaCli(ctx, state.objective, summary);
        if (!res.ok) {
          void pi.exec(deps.brainBin, ["feedback", "checkpoint-failed"], { cwd: cwdOf(ctx), timeout: 1500 }).catch(() => undefined);
          notify(ctx, `Collective: checkpoint not saved (${sanitizeSingleLine(res.detail || "last good checkpoint kept")})`, "warning");
          return;
        }
        notify(ctx, `Collective: checkpoint saved for ${state.objective}`, "info");
      } catch {
        state.pending = summary;
        void pi.exec(deps.brainBin, ["feedback", "checkpoint-failed"], { cwd: cwdOf(ctx), timeout: 1500 }).catch(() => undefined);
        notify(ctx, "Collective: checkpoint not saved; queued pending flush, last good checkpoint kept", "warning");
      }
    },
  });

  reg.call(pi, "collective", {
    description: "Access The Collective persistent memory: status | recall | context | search | show | list | bind | unbind | checkpoint | doctor | metrics | version | feedback",
    handler: async (rawArgs: string, ctx: unknown) => {
      const tokens = tokenizeArgs(String(rawArgs ?? ""));
      const sub = (tokens[0] ?? "status").toLowerCase();
      const rest = tokens.slice(1);
      const state = deps.stateFor(ctx);

      if (sub === "help" || sub === "-h" || sub === "--help") {
        notify(ctx, [
          "The Collective (/collective) — persistent memory & shared knowledge:",
          "  /collective status",
          "  /collective version        (shared memory protocol & schema version)",
          "  /collective recall [budget]",
          "  /collective context <query> [--budget N] [--project P] [--no-expand]",
          "  /collective refresh        (drop earlier warm recall & context blocks on next turn)",
          "  /collective search <query> [--brief] [--expand] [--budget N] [--project P]",
          "  /collective show <path> [--section Heading]",
          "  /collective list [--project P] [--type T] [--status S]",
          "  /collective bind <projects/<slug>/<objective>.md>",
          "  /collective unbind",
          "  /collective checkpoint <summary>",
          "  /collective doctor",
          "  /collective metrics [days]",
          "  /collective limits   (daily budgets of the Queen and the drones)",
          "  /collective feedback <miss|irrelevant|duplicate|stale|useful> [note]",
        ].join("\n"), "info");
        return;
      }

      if (sub === "version") {
        const r = await execBrain(ctx, ["version"], 4000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "limits") {
        const r = await execBrain(ctx, ["swarm", "limits"], 5000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "status") {
        const doc = await execBrain(ctx, ["doctor"], 5000);
        const lines = [
          "=== The Collective ===",
          `cwd: ${cwdOf(ctx)}`,
          `preset/model: ${presetOf(ctx) ?? "default"} / ${modelOf(ctx) ?? state.model ?? "unknown"}`,
          `bound objective: ${state.objective ?? "none"}`,
          `last checkpoint: ${state.checkpoint ? sanitizeSingleLine(state.checkpoint, 120) : "none"}`,
          `recall slot: ${state.suppressed ? "suppressed (unmapped or empty scope)" : `active (cache-friendly, ${state.warmRecalls.length} warm recall, ${state.warmContexts.length} warm context)`}`,
        ];
        if (doc.code === 0 && doc.stdout) {
          try {
            const parsed = JSON.parse(doc.stdout) as {
              version?: string;
              protocol_version?: string;
              schema_version?: number;
              notes?: number;
              conflicts?: string[];
              inbox?: string[];
              relationships?: { claims?: number; artifacts?: number; edges?: number };
              health?: { objectives?: { open?: number }; checkpoints?: { missing?: string[]; outdated?: string[] } };
            };
            lines.push(
              `interface: version=${parsed.version ?? "unknown"} protocol=${parsed.protocol_version ?? "1.0"} schema=v${parsed.schema_version ?? 1}`,
              `vault: ${parsed.notes ?? 0} notes | conflicts=${parsed.conflicts?.length ?? 0} | inbox=${parsed.inbox?.length ?? 0}`,
              `relationships: claims=${parsed.relationships?.claims ?? 0} | artifacts=${parsed.relationships?.artifacts ?? 0} | edges=${parsed.relationships?.edges ?? 0}`,
              `objectives: open=${parsed.health?.objectives?.open ?? 0} | missing_checkpoints=${parsed.health?.checkpoints?.missing?.length ?? 0} | outdated=${parsed.health?.checkpoints?.outdated?.length ?? 0}`,
            );
          } catch {
            lines.push("doctor: unreadable JSON output");
          }
        } else {
          lines.push(`doctor: unavailable (${sanitizeSingleLine(doc.stderr || "CLI error")})`);
        }
        notify(ctx, lines.join("\n"), "info");
        return;
      }

      if (sub === "refresh") {
        state.warmRecalls = state.content ? [state.content] : [];
        state.warmContexts = [];
        state.contextContent = null;
        state.lastContextSha = null;
        notify(ctx, "Collective: cleared earlier warm recall & context history (latest recall kept).", "info");
        return;
      }

      if (sub === "context") {
        if (rest.length === 0) {
          notify(ctx, "Usage: /collective context <query> [--budget N] [--project P] [--no-expand]", "warning");
          return;
        }
        const queryTerms: string[] = [];
        const flags: string[] = [];
        for (let i = 0; i < rest.length; i++) {
          const tok = rest[i];
          if ((tok === "--budget" || tok === "--project" || tok === "--objective") && i + 1 < rest.length) {
            flags.push(tok, rest[++i]);
          } else if (tok === "--no-expand" || tok === "--json") {
            flags.push(tok);
          } else if (!tok.startsWith("-")) {
            queryTerms.push(tok);
          }
        }
        if (queryTerms.length === 0) {
          notify(ctx, "Usage: /collective context <query> [--budget N] [--project P] [--no-expand]", "warning");
          return;
        }
        if (state.objective && !flags.includes("--objective")) {
          flags.push("--objective", state.objective);
        }
        const r = await execBrain(ctx, ["context", ...queryTerms, ...flags], 6000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "recall" || sub === "resume") {
        let budget = "900";
        let objective = state.objective ?? "";
        for (let i = 0; i < rest.length; i++) {
          const tok = rest[i];
          if (tok === "--budget" && i + 1 < rest.length && /^\d+$/.test(rest[i + 1])) {
            budget = rest[++i];
          } else if (tok === "--objective" && i + 1 < rest.length) {
            objective = rest[++i];
          } else if (i === 0 && /^\d+$/.test(tok)) {
            budget = tok;
          }
        }
        const cliArgs = ["resume", "--budget", budget];
        if (objective) cliArgs.push("--objective", objective);
        const r = await execBrain(ctx, cliArgs, 5000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "search") {
        if (rest.length === 0) {
          notify(ctx, "Usage: /collective search <query> [--brief] [--expand] [--budget N] [--project P]", "warning");
          return;
        }
        const queryTerms: string[] = [];
        const flags: string[] = [];
        for (let i = 0; i < rest.length; i++) {
          const tok = rest[i];
          if ((tok === "--budget" || tok === "--project") && i + 1 < rest.length) {
            flags.push(tok, rest[++i]);
          } else if (tok === "--brief" || tok === "--expand" || tok === "--stale" || tok === "--json") {
            flags.push(tok);
          } else if (!tok.startsWith("-")) {
            queryTerms.push(tok);
          }
        }
        if (queryTerms.length === 0) {
          notify(ctx, "Usage: /collective search <query> [--brief] [--expand] [--budget N] [--project P]", "warning");
          return;
        }
        const r = await execBrain(ctx, ["search", ...queryTerms, ...flags], 6000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "show") {
        const target = rest[0];
        if (!target) {
          notify(ctx, "Usage: /collective show <vault-relative-path> [--section Heading]", "warning");
          return;
        }
        const cliArgs = ["show", target];
        const secIdx = rest.indexOf("--section");
        if (secIdx > 0 && rest[secIdx + 1]) cliArgs.push("--section", rest[secIdx + 1]);
        const r = await execBrain(ctx, cliArgs, 5000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "list") {
        const cliArgs = ["list"];
        for (let i = 0; i < rest.length; i++) {
          if ((rest[i] === "--project" || rest[i] === "--type" || rest[i] === "--status") && i + 1 < rest.length) {
            cliArgs.push(rest[i], rest[++i]);
          }
        }
        const r = await execBrain(ctx, cliArgs, 5000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "bind") {
        const raw = rest.join(" ").trim();
        const ok = await deps.bindObjective(ctx, raw);
        notify(
          ctx,
          ok ? `Collective: bound objective ${normalizeVaultPath(raw) ?? raw}` : "Collective: not a valid open vault objective path",
          ok ? "info" : "warning",
        );
        return;
      }

      if (sub === "unbind") {
        deps.unbindObjective(ctx);
        notify(ctx, `Collective: cleared bound objective for this branch (${BIND_TYPE})`, "info");
        return;
      }

      if (sub === "checkpoint") {
        let source: string | undefined;
        const summaryParts: string[] = [];
        for (let i = 0; i < rest.length; i++) {
          if (rest[i] === "--source" && i + 1 < rest.length) {
            source = rest[++i];
          } else {
            summaryParts.push(rest[i]);
          }
        }
        const summary = summaryParts.join(" ").trim();
        if (!state.objective || !summary) {
          notify(ctx, "Usage: bind an objective first (/collective bind <path>), then /collective checkpoint <summary> [--source S]", "warning");
          return;
        }
        try {
          const res = await deps.checkpointViaCli(ctx, state.objective, summary, source);
          if (!res.ok) {
            void pi.exec(deps.brainBin, ["feedback", "checkpoint-failed"], { cwd: cwdOf(ctx), timeout: 1500 }).catch(() => undefined);
            notify(ctx, `Collective: checkpoint failed (${sanitizeSingleLine(res.detail || "last good checkpoint kept")})`, "warning");
            return;
          }
          notify(ctx, `Collective: checkpoint persisted for ${state.objective}`, "info");
        } catch {
          state.pending = summary;
          notify(ctx, "Collective: CLI unavailable; checkpoint queued for flush, last good checkpoint kept", "warning");
        }
        return;
      }

      if (sub === "doctor") {
        const r = await execBrain(ctx, ["doctor"], 6000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "metrics") {
        const cliArgs = ["metrics"];
        if (rest[0] && /^\d+$/.test(rest[0])) cliArgs.push("--days", rest[0]);
        const r = await execBrain(ctx, cliArgs, 5000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "feedback") {
        const kind = rest[0]?.toLowerCase() ?? "";
        if (!Object.hasOwn(FEEDBACK_KINDS, kind)) {
          notify(ctx, "Usage: /collective feedback <miss|irrelevant|duplicate|stale|useful> [note-path]", "warning");
          return;
        }
        const cliArgs = ["feedback", kind];
        if (rest[1]) cliArgs.push("--note", rest[1]);
        const r = await execBrain(ctx, cliArgs, 3000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      notify(ctx, `Unknown /collective subcommand '${sub}'. Run /collective help.`, "warning");
    },
  });
}
