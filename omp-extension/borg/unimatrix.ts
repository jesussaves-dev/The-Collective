// Unimatrix (/unimatrix & unimatrix_explore) — knowledge relationships, dependencies, paths, gaps, and HTML maps.
// Reuses brain/brain.py's project-isolated SQLite graph projection without creating a second index.
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import {
  boolField,
  cwdOf,
  notify,
  numField,
  optionalApi,
  rec,
  sanitizeSingleLine,
  strField,
  tokenizeArgs,
} from "./types.ts";

const ACTIONS: Record<string, true> = {
  status: true, neighbors: true, deps: true, impact: true, path: true, gaps: true, hubs: true, trace: true,
};

function formatOutput(stdout?: string, stderr?: string, maxChars = 3600): string {
  const out = `${stdout ?? ""}${stderr ? (stdout ? "\n" : "") + stderr : ""}`.trim();
  if (!out) return "(no output)";
  return out.length > maxChars ? `${out.slice(0, maxChars - 16)}\n… (truncated)` : out;
}

export function registerUnimatrix(pi: ExtensionAPI, brainBin: string): void {
  const api = optionalApi(pi);

  const execBrain = async (ctx: unknown, args: string[], timeout = 6000) => {
    try {
      return await pi.exec(brainBin, args, { cwd: cwdOf(ctx), timeout });
    } catch {
      return { code: 1, stdout: "", stderr: "Unimatrix CLI unavailable" };
    }
  };

  // Slash command: deterministic, zero prompt-token cost.
  api.registerCommand?.call(pi, "unimatrix", {
    description: "Explore Unimatrix knowledge relationships: status | index | neighbors | deps | impact | path | trace | gaps | hubs | publish | unpublish | disable",
    handler: async (rawArgs: string, ctx: unknown) => {
      const tokens = tokenizeArgs(String(rawArgs ?? ""));
      const sub = (tokens[0] ?? "status").toLowerCase();
      const rest = tokens.slice(1);

      if (sub === "help" || sub === "-h" || sub === "--help") {
        notify(ctx, [
          "Unimatrix (/unimatrix) — project-isolated knowledge relationships & dependencies:",
          "  /unimatrix status [project]",
          "  /unimatrix index [--project P] [--full] [--enroll]  (incremental graph refresh)",
          "  /unimatrix neighbors <note.md> [--depth 1-3] [--discover] [--project P] [--budget N] [--no-refresh]",
          "  /unimatrix deps <note.md> [--depth 1-3] [--project P] [--budget N] [--no-refresh]",
          "  /unimatrix impact <note.md> [--depth 1-3] [--project P] [--budget N] [--no-refresh]",
          "  /unimatrix path <src.md> <dst.md> [--max-depth 1-4] [--project P] [--no-refresh]",
          "  /unimatrix trace <note|code-path|claim> [--kind auto|note|code|claim] [--project P] [--budget N] [--no-refresh]",
          "  /unimatrix gaps [--project P] [--limit N] [--no-refresh]",
          "  /unimatrix hubs [--project P] [--limit N] [--no-refresh]",
          "  /unimatrix publish [--project P] [--full]",
          "  /unimatrix unpublish [--project P]",
          "  /unimatrix disable [--project P]",
        ].join("\n"), "info");
        return;
      }

      if (sub === "status") {
        const cliArgs = ["unimatrix", "status"];
        if (rest[0] && !rest[0].startsWith("-")) cliArgs.push("--project", rest[0]);
        else if (rest[0] === "--project" && rest[1]) cliArgs.push("--project", rest[1]);
        const r = await execBrain(ctx, cliArgs);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "index" || sub === "publish" || sub === "map" || sub === "unpublish" || sub === "disable") {
        const cliArgs = ["unimatrix", "map"];
        if (sub === "publish") cliArgs.push("--publish");
        if (sub === "unpublish") cliArgs.push("--unpublish");
        if (sub === "disable") cliArgs.push("--disable");
        for (let i = 0; i < rest.length; i++) {
          const tok = rest[i];
          if (tok === "--project" && i + 1 < rest.length) cliArgs.push("--project", rest[++i]);
          else if (tok === "--full" || tok === "--enroll" || tok === "--publish" || tok === "--unpublish" || tok === "--disable") cliArgs.push(tok);
          else if (!tok.startsWith("-")) cliArgs.push("--project", tok);
        }
        const r = await execBrain(ctx, cliArgs, 15000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "neighbors" || sub === "deps" || sub === "impact") {
        const notePath = rest[0];
        if (!notePath || notePath.startsWith("-")) {
          notify(ctx, `Usage: /unimatrix ${sub} <vault-relative.md> [--depth 1-3] [--project P]`, "warning");
          return;
        }
        const cliArgs = ["unimatrix", sub, notePath];
        let noRefresh = false;
        for (let i = 1; i < rest.length; i++) {
          const tok = rest[i];
          if ((tok === "--depth" || tok === "--project" || tok === "--limit" || tok === "--budget") && i + 1 < rest.length) {
            cliArgs.push(tok, rest[++i]);
          } else if (tok === "--discover" || tok === "--stale" || tok === "--json") {
            cliArgs.push(tok);
          } else if (tok === "--no-refresh") {
            noRefresh = true;
          }
        }
        if (!noRefresh) cliArgs.push("--refresh");
        const r = await execBrain(ctx, cliArgs, 10000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "path") {
        if (!rest[0] || !rest[1] || rest[0].startsWith("-") || rest[1].startsWith("-")) {
          notify(ctx, "Usage: /unimatrix path <src.md> <dst.md> [--max-depth 1-4] [--project P]", "warning");
          return;
        }
        const cliArgs = ["unimatrix", "path", rest[0], rest[1]];
        let noRefresh = false;
        for (let i = 2; i < rest.length; i++) {
          const tok = rest[i];
          if ((tok === "--max-depth" || tok === "--project") && i + 1 < rest.length) cliArgs.push(tok, rest[++i]);
          else if (tok === "--stale" || tok === "--json") cliArgs.push(tok);
          else if (tok === "--no-refresh") noRefresh = true;
        }
        if (!noRefresh) cliArgs.push("--refresh");
        const r = await execBrain(ctx, cliArgs, 10000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "trace") {
        const target = rest[0];
        if (!target || target.startsWith("-")) {
          notify(ctx, "Usage: /unimatrix trace <note|code-path|claim> [--kind auto|note|code|claim] [--project P]", "warning");
          return;
        }
        const cliArgs = ["unimatrix", "trace", target];
        let noRefresh = false;
        for (let i = 1; i < rest.length; i++) {
          const tok = rest[i];
          if ((tok === "--kind" || tok === "--project" || tok === "--limit" || tok === "--budget") && i + 1 < rest.length) {
            cliArgs.push(tok, rest[++i]);
          } else if (tok === "--stale" || tok === "--json") {
            cliArgs.push(tok);
          } else if (tok === "--no-refresh") {
            noRefresh = true;
          }
        }
        if (!noRefresh) cliArgs.push("--refresh");
        const r = await execBrain(ctx, cliArgs, 10000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "gaps" || sub === "hubs") {
        const cliArgs = ["unimatrix", sub];
        let noRefresh = false;
        for (let i = 0; i < rest.length; i++) {
          const tok = rest[i];
          if ((tok === "--project" || tok === "--limit") && i + 1 < rest.length) cliArgs.push(tok, rest[++i]);
          else if (tok === "--stale" || tok === "--json") cliArgs.push(tok);
          else if (tok === "--no-refresh") noRefresh = true;
          else if (!tok.startsWith("-")) cliArgs.push("--project", tok);
        }
        if (!noRefresh) cliArgs.push("--refresh");
        const r = await execBrain(ctx, cliArgs, 10000);
        notify(ctx, formatOutput(r.stdout, r.stderr), r.code === 0 ? "info" : "warning");
        return;
      }

      notify(ctx, `Unknown /unimatrix subcommand '${sub}'. Run /unimatrix help.`, "warning");
    },
  });

  // Lean cross-provider tool so models can query Unimatrix without voluntarily reading SKILL.md.
  // Flat Draft-07 JSON Schema fallback ensures compatibility across Gemini, Claude, Codex, DeepSeek, and OpenCode Go.
  const z = api.zod;
  const exploreParams: unknown = (() => {
    try {
      if (z) {
        const schema: Record<string, unknown> = {
          action: z.string(),
          path: z.string().optional(),
          target: z.string().optional(),
          kind: z.string().optional(),
        };
        if (z.number) schema.depth = z.number().optional();
        if (z.boolean) schema.discover = z.boolean().optional();
        return z.object(schema);
      }
    } catch {
      // Fall through to strict flat JSON Schema.
    }
    return {
      type: "object",
      properties: {
        action: { type: "string", description: "One of: status, neighbors, deps, impact, path, trace, gaps, hubs" },
        path: { type: "string", description: "Vault-relative note path (or code file / claim key for trace)" },
        target: { type: "string", description: "Target vault-relative note path for path action" },
        kind: { type: "string", description: "For trace action: auto | note | code | claim" },
        depth: { type: "integer", description: "Traversal depth 1-3 (or max-depth 1-4 for path)" },
        discover: { type: "boolean", description: "Include claim/artifact discovery links for neighbors" },
      },
      required: ["action"],
    };
  })();

  api.registerTool?.call(pi, {
    name: "unimatrix_explore",
    label: "Unimatrix explore",
    description:
      "Explore project-isolated Unimatrix knowledge relationships (action: status|neighbors|deps|impact|path|trace|gaps|hubs). Links are untrusted leads, never facts.",
    parameters: exploreParams,
    async execute(_id: string, params: unknown, signal: unknown, _onUpdate: unknown, ctx: unknown) {
      if (rec(signal).aborted) throw new Error("Unimatrix query cancelled");
      const action = strField(params, "action").toLowerCase();
      if (!Object.hasOwn(ACTIONS, action)) {
        return {
          content: [{ type: "text", text: "invalid action; use status, neighbors, deps, impact, path, trace, gaps, or hubs" }],
          details: { code: 2, isError: true },
        };
      }
      const notePath = strField(params, "path");
      const target = strField(params, "target");
      const kind = strField(params, "kind").toLowerCase();
      const depth = numField(params, "depth");
      const discover = boolField(params, "discover");

      // Tool queries are strictly scoped to the current cwd's mapped project; cross-project
      // inspection stays restricted to explicit user `/unimatrix` commands.
      const args = ["unimatrix", action];
      if (action === "status") {
        args.push("--current-project");
      } else if (action === "neighbors" || action === "deps" || action === "impact") {
        if (!notePath) {
          return { content: [{ type: "text", text: `${action} requires path` }], details: { code: 2, isError: true } };
        }
        args.push(notePath, "--refresh");
        if (depth !== undefined) args.push("--depth", String(Math.max(1, Math.min(3, Math.floor(depth)))));
        if (discover && action === "neighbors") args.push("--discover");
      } else if (action === "path") {
        if (!notePath || !target) {
          return { content: [{ type: "text", text: "path requires both path and target" }], details: { code: 2, isError: true } };
        }
        args.push(notePath, target, "--refresh");
        if (depth !== undefined) args.push("--max-depth", String(Math.max(1, Math.min(4, Math.floor(depth)))));
      } else if (action === "trace") {
        const traceTarget = notePath || target;
        if (!traceTarget) {
          return { content: [{ type: "text", text: "trace requires path (note path, source code path, or claim key)" }], details: { code: 2, isError: true } };
        }
        args.push(traceTarget, "--refresh");
        if (kind === "note" || kind === "code" || kind === "claim" || kind === "auto") {
          args.push("--kind", kind);
        }
      } else {
        args.push("--refresh");
      }

      const r = await execBrain(ctx, args, 10000);
      const text = r.code === 0
        ? (r.stdout || "(no output)")
        : `unimatrix ${action} failed: ${sanitizeSingleLine(r.stderr || r.stdout || "error")}`;
      return { content: [{ type: "text", text }], details: { code: r.code ?? 1, isError: r.code !== 0 } };
    },
  });
}
