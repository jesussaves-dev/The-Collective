// Assimilate (/assimilate) — selective ingestion and organization workflow into The Collective & Unimatrix.
// Reuses brain triage, brain capture, brain remember, brain index, and brain graph-index.
// Safety invariants: secrets refused by CLI gate, conflicts preserved as unresolved, never deletes notes.
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { cwdOf, notify, optionalApi, sanitizeSingleLine, tokenizeArgs } from "./types.ts";

export type AssimilateDeps = {
  brainBin: string;
  bindObjective: (ctx: unknown, raw: string) => Promise<boolean>;
};

const MILESTONE_TYPES: Record<string, true> = {
  handoff: true, decision: true, failure: true, experiment: true, lesson: true, task: true, discovery: true,
};
const OUTCOMES: Record<string, true> = { supported: true, refuted: true, inconclusive: true };

function splitDoubleColon(text: string): string[] {
  return text.split("::").map(part => part.trim());
}

function extractTrailingFlags(raw: string): { text: string; flags: Record<string, string> } {
  const flags: Record<string, string> = {};
  const tokens = tokenizeArgs(raw);
  const kept: string[] = [];
  const valueFlags: Record<string, true> = {
    "--type": true, "--source": true, "--tags": true, "--project": true, "--objective": true,
    "--outcome": true, "--status": true, "--claim": true, "--value": true, "--basis": true,
    "--revision": true, "--artifacts": true, "--fixes": true, "--resolves": true, "--causes": true, "--relates": true,
  };
  for (let i = 0; i < tokens.length; i++) {
    const tok = tokens[i];
    if (Object.hasOwn(valueFlags, tok) && i + 1 < tokens.length) {
      flags[tok.slice(2)] = tokens[++i];
    } else if (tok === "--bind") {
      flags.bind = "true";
    } else {
      kept.push(tok);
    }
  }
  return { text: kept.join(" "), flags };
}

export function registerAssimilate(pi: ExtensionAPI, deps: AssimilateDeps): void {
  const reg = optionalApi(pi).registerCommand;
  if (!reg) return;

  const execBrain = async (ctx: unknown, args: string[], timeout = 8000) => {
    try {
      return await pi.exec(deps.brainBin, args, { cwd: cwdOf(ctx), timeout });
    } catch {
      return { code: 1, stdout: "", stderr: "Collective CLI unavailable" };
    }
  };

  reg.call(pi, "assimilate", {
    description: "Selectively ingest & organize knowledge: status | check | note | objective | inbox | reindex",
    handler: async (rawArgs: string, ctx: unknown) => {
      const trimmed = String(rawArgs ?? "").trim();
      const firstSpace = trimmed.search(/\s/);
      const sub = (firstSpace === -1 ? trimmed || "status" : trimmed.slice(0, firstSpace)).toLowerCase();
      const tail = firstSpace === -1 ? "" : trimmed.slice(firstSpace + 1).trim();

      if (sub === "help" || sub === "-h" || sub === "--help") {
        notify(ctx, [
          "Assimilate (/assimilate) — selective ingestion & organization:",
          "  /assimilate status",
          "  /assimilate inbox",
          "  /assimilate check <title> :: <body> [--project P] [--outcome supported|refuted|inconclusive]",
          "  /assimilate note <title> :: <body> --source <ref> [--type discovery|decision|...] [--tags a,b] [--objective path] [--claim K --value V] [--artifacts f1,f2] [--fixes note.md]",
          "  /assimilate objective <title> :: <done_when> :: <next> [:: <body>] [--project P] [--bind]",
          "  /assimilate reindex [--full] [--graph] [--project P]",
        ].join("\n"), "info");
        return;
      }

      if (sub === "status") {
        const doc = await execBrain(ctx, ["doctor"]);
        if (doc.code !== 0 || !doc.stdout) {
          notify(ctx, `Assimilate status unavailable: ${sanitizeSingleLine(doc.stderr || "CLI error")}`, "warning");
          return;
        }
        try {
          const d = JSON.parse(doc.stdout) as {
            inbox?: string[];
            conflicts?: string[];
            incomplete_provenance?: string[];
            unsourced_verified?: string[];
            relationships?: { claims?: number; artifacts?: number; edges?: number };
            human_layer?: { stale_overviews?: string[]; broken_links?: number };
            health?: { graphs?: Record<string, { state?: string; stale_notes?: number }> };
          };
          const staleGraphs = Object.entries(d.health?.graphs ?? {})
            .filter(([, g]) => (g.stale_notes ?? 0) > 0)
            .map(([p, g]) => `${p}(${g.stale_notes})`);
          notify(ctx, [
            "=== Assimilation Queue ===",
            `inbox notes: ${d.inbox?.length ?? 0}${d.inbox?.length ? ` (${d.inbox.slice(0, 5).join(", ")})` : ""}`,
            `conflicts needing review: ${d.conflicts?.length ?? 0}${d.conflicts?.length ? ` (${d.conflicts.slice(0, 5).join(", ")})` : ""}`,
            `relationships indexed: claims=${d.relationships?.claims ?? 0} | artifacts=${d.relationships?.artifacts ?? 0} | edges=${d.relationships?.edges ?? 0}`,
            `stale human overviews: ${d.human_layer?.stale_overviews?.length ?? 0} | broken links: ${d.human_layer?.broken_links ?? 0}`,
            `incomplete provenance: ${d.incomplete_provenance?.length ?? 0} | unsourced verified: ${d.unsourced_verified?.length ?? 0}`,
            `stale enrolled graphs: ${staleGraphs.length ? staleGraphs.join(", ") : "none"}`,
          ].join("\n"), "info");
        } catch {
          notify(ctx, "Assimilate status: unreadable doctor JSON", "warning");
        }
        return;
      }

      if (sub === "inbox") {
        const r = await execBrain(ctx, ["list", "--project", "inbox"]);
        const out = (r.stdout ?? "").trim() || "(00-inbox is empty)";
        notify(ctx, r.code === 0 ? out : `Assimilate inbox error: ${sanitizeSingleLine(r.stderr || out)}`, r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "check" || sub === "triage") {
        const { text, flags } = extractTrailingFlags(tail);
        const parts = splitDoubleColon(text);
        if (parts.length < 2 || !parts[0] || !parts[1]) {
          notify(ctx, "Usage: /assimilate check <title> :: <body> [--project P] [--outcome O]", "warning");
          return;
        }
        const args = ["triage", "--title", parts[0], "--body", parts.slice(1).join(" :: ")];
        if (flags.project) args.push("--project", flags.project);
        if (flags.outcome && Object.hasOwn(OUTCOMES, flags.outcome)) args.push("--outcome", flags.outcome);
        const r = await execBrain(ctx, args);
        notify(ctx, (r.stdout || r.stderr || "(no output)").trim(), r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "note" || sub === "capture") {
        const { text, flags } = extractTrailingFlags(tail);
        const parts = splitDoubleColon(text);
        if (parts.length < 2 || !parts[0] || !parts[1]) {
          notify(ctx, "Usage: /assimilate note <title> :: <body> --source <file:line|commit|URL> [--type discovery|decision|...]", "warning");
          return;
        }
        if (!flags.source) {
          notify(ctx, "Assimilate refused: evidence --source (file:line, commit, log, or URL) is required.", "warning");
          return;
        }
        const typ = flags.type && Object.hasOwn(MILESTONE_TYPES, flags.type) ? flags.type : "discovery";
        const args = [
          "capture",
          "--title", parts[0],
          "--body", parts.slice(1).join(" :: "),
          "--type", typ,
          "--source", flags.source,
        ];
        if (flags.project) args.push("--project", flags.project);
        if (flags.tags) args.push("--tags", flags.tags);
        if (flags.objective) args.push("--objective", flags.objective);
        if (flags.outcome && Object.hasOwn(OUTCOMES, flags.outcome)) args.push("--outcome", flags.outcome);
        if (flags.status) args.push("--status", flags.status);
        for (const key of ["claim", "value", "basis", "revision", "artifacts", "fixes", "resolves", "causes", "relates"]) {
          if (flags[key]) args.push(`--${key}`, flags[key]);
        }
        const r = await execBrain(ctx, args);
        const msg = `${r.stdout ?? ""}${r.stderr ?? ""}`.trim() || (r.code === 0 ? "assimilated" : "refused");
        notify(ctx, msg, r.code === 0 ? "info" : "warning");
        return;
      }

      if (sub === "objective") {
        const { text, flags } = extractTrailingFlags(tail);
        const parts = splitDoubleColon(text);
        if (parts.length < 3 || !parts[0] || !parts[1] || !parts[2]) {
          notify(ctx, "Usage: /assimilate objective <title> :: <done_when> :: <next> [:: <body>] [--project P] [--bind]", "warning");
          return;
        }
        const body = parts.slice(3).join(" :: ") || `Objective: ${parts[0]}. Done when: ${parts[1]}. Next: ${parts[2]}.`;
        const args = [
          "remember",
          "--type", "objective",
          "--title", parts[0],
          "--done-when", parts[1],
          "--next", parts[2],
          "--body", body,
        ];
        if (flags.project) args.push("--project", flags.project);
        if (flags.source) args.push("--source", flags.source);
        if (flags.tags) args.push("--tags", flags.tags);
        const r = await execBrain(ctx, args);
        const out = `${r.stdout ?? ""}${r.stderr ?? ""}`.trim();
        if (r.code !== 0) {
          notify(ctx, `Assimilate objective failed: ${sanitizeSingleLine(out)}`, "warning");
          return;
        }
        let bindNote = "";
        const m = out.match(/(?:remembered|saved|updated):\s+(\S+\.md)/);
        if (flags.bind === "true" && m?.[1]) {
          const bound = await deps.bindObjective(ctx, m[1]);
          bindNote = bound ? `\nBound session objective: ${m[1]}` : "\n(could not auto-bind objective)";
        }
        notify(ctx, `${out}${bindNote}`, "info");
        return;
      }

      if (sub === "reindex") {
        const tokens = tokenizeArgs(tail);
        const full = tokens.includes("--full");
        const includeGraph = tokens.includes("--graph");
        const enrollGraph = tokens.includes("--enroll");
        const projIdx = tokens.indexOf("--project");
        const project = projIdx >= 0 ? tokens[projIdx + 1] : undefined;

        const idxArgs = full ? ["index", "--full"] : ["index"];
        const r = await execBrain(ctx, idxArgs, 15000);
        const lines = [`index: ${(r.stdout || r.stderr || "").trim()}`];
        if (r.code === 0 && includeGraph) {
          const gArgs = ["unimatrix", "map"];
          if (project) gArgs.push("--project", project);
          if (full) gArgs.push("--full");
          if (enrollGraph) gArgs.push("--enroll");
          const gr = await execBrain(ctx, gArgs, 15000);
          lines.push(`unimatrix: ${(gr.stdout || gr.stderr || "").trim()}`);
        }
        notify(ctx, lines.join("\n"), r.code === 0 ? "info" : "warning");
        return;
      }

      notify(ctx, `Unknown /assimilate subcommand '${sub}'. Run /assimilate help.`, "warning");
    },
  });
}
