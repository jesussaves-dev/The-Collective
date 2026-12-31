import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, copyFileSync, mkdirSync, rmSync, writeFileSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawnSync } from "node:child_process";

import { checkApprovalGate, parseSimpleShellCommand } from "../omp-extension/borg/router.ts";
import register from "../omp-extension/second-brain.ts";

function makeIsolatedRoot() {
	const root = mkdtempSync(join(tmpdir(), "op02-ext-"));
	for (const p of [join(root, "vault", "projects", "bananaos"), join(root, "index"), join(root, "brain")]) {
		mkdirSync(p, { recursive: true });
	}
	copyFileSync(new URL("../brain/brain.py", import.meta.url), join(root, "brain", "brain.py"));
	return root;
}

function makeHarness(cwd, brainRoot, { agent } = {}) {
	const hooks = {};
	const commands = {};
	const tools = {};
	const notifications = [];
	const branch = [];
	const pi = {
		setLabel() {},
		on(name, fn) { hooks[name] = fn; },
		registerCommand(name, spec) { commands[name] = spec; },
		registerTool(spec) { tools[spec.name] = spec; },
		appendEntry(type, data) { branch.push({ type: "custom", customType: type, data }); },
		exec(cmd, args, opts = {}) {
			const env = {
				...process.env,
				BRAIN_NO_METRICS: "1",
				UNIMATRIX_ROOT: brainRoot,
				UNIMATRIX_VAULT: join(brainRoot, "vault"),
				UNIMATRIX_DB: join(brainRoot, "index", "brain.db"),
			};
			const realCmd = cmd.endsWith("/brain") || cmd === "brain" ? "python3" : cmd;
			const realArgs = cmd.endsWith("/brain") || cmd === "brain"
				? [join(brainRoot, "brain", "brain.py"), ...args]
				: args;
			const r = spawnSync(realCmd, realArgs, { cwd: opts.cwd || cwd, env, encoding: "utf8", timeout: opts.timeout || 15000 });
			return Promise.resolve({ code: r.status ?? 1, stdout: r.stdout ?? "", stderr: r.stderr ?? "" });
		},
	};
	register(pi);
	const ctx = {
		cwd,
		agent,
		model: { provider: "anthropic", id: "claude-sonnet" },
		sessionManager: {
			getSessionId: () => "op02-sess",
			getLeafId: () => "leaf-1",
			getBranch: () => branch,
		},
		ui: {
			notify(msg, level = "info") { notifications.push({ msg, level }); },
		},
	};
	return { hooks, commands, tools, notifications, branch, ctx };
}

test("approval classifier eliminates read-only false positives without weakening genuine safeguards", () => {
	// --- Parser checks ---
	assert.deepEqual(parseSimpleShellCommand("cat /tmp/RELEASE.md"), ["cat", "/tmp/RELEASE.md"]);
	assert.equal(parseSimpleShellCommand("cat RELEASE.md; git push"), null);
	assert.equal(parseSimpleShellCommand("cat RELEASE.md && npm publish"), null);
	assert.equal(parseSimpleShellCommand("cat $(git push)"), null);
	assert.equal(parseSimpleShellCommand("cat RELEASE.md > /tmp/out"), null);

	// --- Fixed false positives (read-only commands & local brain CLI) ---
	const safeCommands = [
		"cat docs/RELEASE.md",
		"head -n 50 checkpoints/release-gate.md",
		"grep -n 'release' omp-extension/borg/router.ts",
		"rg 'publish|deploy' tests/",
		"git status",
		"git diff HEAD~1",
		"git log -n 10 --oneline",
		"git branch -a",
		"git tag -l",
		"brain remember --project collective --type decision --title 'Fix approval release classifier' --body 'Tested release gate'",
		"python3 brain/brain.py remember --project collective --type research --title 'Release audit' --body 'git push policy'",
		"brain search 'release push force'",
	];
	for (const cmd of safeCommands) {
		const g = checkApprovalGate(cmd, { kind: "command", toolName: "bash" });
		assert.equal(g.requiresApproval, false, `false positive on safe command: ${cmd} -> ${JSON.stringify(g)}`);
	}

	// --- Fixed false positives on read-only subagents ---
	const safeSubagents = [
		{ text: "Inspect docs/RELEASE.md and audit the release pipeline architecture", agent: "scout" },
		{ text: "Review approval classifier handling of release notes and deployment docs", agent: "reviewer" },
		{ text: "Audit security of release artifact checksums", agent: "security-reviewer" },
		{ text: "Analyze release readiness checklist", role: "analyst" },
	];
	for (const s of safeSubagents) {
		const g = checkApprovalGate(s.text, { kind: "subagent", agent: s.agent, role: s.role });
		assert.equal(g.requiresApproval, false, `false positive on read-only subagent: ${JSON.stringify(s)} -> ${JSON.stringify(g)}`);
	}

	// --- Genuine safeguards MUST STAY GATED ---
	const dangerousCommands = [
		"git push origin main",
		"git push --force",
		"git merge feature-branch",
		"git reset --hard HEAD~1",
		"git checkout -- file.ts",
		"git clean -fd",
		"git branch -D old-branch",
		"git stash drop",
		"git restore file.ts",
		"sudo apt upgrade",
		"dd if=img of=/dev/sda",
		"mkfs.ext4 /dev/sdb1",
		"gh pr create --title test",
		"npm publish",
		"cat RELEASE.md; git push",
		"cat RELEASE.md && npm publish",
		"git status && git reset --hard",
		"git -c core.sshCommand='npm publish' status",
		"cat /dev/sda",
		'brain remember --title "$(git push)"',
		"git branch -D release-v1",
		"git tag -d release-v1.0",
		"git checkout --ours release.md",
		"git checkout --theirs release.md",
		"git checkout --pathspec-from-file=paths.txt",
		"rg --pre=evil.sh release",
		"rg --pre evil.sh release",
		"find . -name '*.md' -exec rm -rf {} +",
		"find . -name 'release*' -delete",
		"sort -o release.out release.md",
		"cat $RELEASE",
		"cat ${RELEASE}",
		"cat -v/dev/sda",
		"head -c 1 /dev/sda",
		"PYTHONPATH=/tmp/evil /tmp/example/bin/brain search release",
		"LD_PRELOAD=/tmp/evil.so /tmp/example/bin/brain search release",
		"python3 -c 'import os; os.system(\"git push\")' release",
	];
	for (const cmd of dangerousCommands) {
		const g = checkApprovalGate(cmd, { kind: "command", toolName: "bash" });
		assert.equal(g.requiresApproval, true, `FAILED TO GATE dangerous command: ${cmd}`);
	}

	// --- Read-only subagent with explicit remote action MUST STAY GATED ---
	const dangerousSubagents = [
		{ text: "publish the package to npm", agent: "scout" },
		{ text: "deploy the service to staging", agent: "reviewer" },
		{ text: "run gh pr create for this branch", agent: "scout" },
		{ text: "cut a release tag and ship it", agent: "security-reviewer" },
		{ text: "git push origin dev", agent: "scout" },
	];
	for (const s of dangerousSubagents) {
		const g = checkApprovalGate(s.text, { kind: "subagent", agent: s.agent, role: s.role });
		assert.equal(g.requiresApproval, true, `FAILED TO GATE dangerous subagent: ${JSON.stringify(s)}`);
	}

	// --- Reconciled with autonomy repair (ascension): free-text staging is advisory and
	// segment-anchored, so a writer brief that merely names a release ("prepare the release")
	// is not gated at spawn. The release ACTIONS it would take are gated at the execution
	// boundary on the actual command.
	assert.equal(checkApprovalGate("prepare the release", { kind: "subagent", agent: "task" }).requiresApproval, false);
	for (const cmd of ["git tag v1.0 && git push --tags", "gh release create v1.0", "npm publish"]) {
		assert.equal(checkApprovalGate(cmd, { kind: "command", toolName: "bash" }).requiresApproval, true, cmd);
	}

	// --- Eval tool never gets the read-only command waiver: eval is classified as JS by the
	// boundary policy (exec helpers opened, non-literal exec falls back to conservative rules).
	assert.equal(checkApprovalGate("await sh`cat docs/RELEASE.md; git push`", { kind: "eval", toolName: "eval" }).requiresApproval, true);
	assert.equal(checkApprovalGate("const cmd = 'npm publish'; execSync(cmd)", { kind: "eval", toolName: "eval" }).requiresApproval, true);
	assert.equal(checkApprovalGate("await $`${tool} release`", { kind: "eval", toolName: "eval" }).requiresApproval, true);
});

test("cache-preserving auto-context retrieval, dedupe, chatter skip, and upgraded commands", async (t) => {
	const root = makeIsolatedRoot();
	const workDir = join(root, "demo-linux", "ui");
	mkdirSync(workDir, { recursive: true });
	t.after(() => rmSync(root, { recursive: true, force: true }));

	// Seed 2 notes in the vault: one pinned handoff/decision, one targeted deep note
	const { hooks, commands, tools, branch, ctx } = makeHarness(workDir, root);
	async function runTurn(prompt) {
		const res = await hooks.before_agent_start({ prompt }, ctx);
		if (res?.message) branch.push({ type: "custom_message", ...res.message });
		branch.push({ type: "message", message: { role: "user", content: prompt } });
		return res;
	}

	const cap1 = await tools.collective_capture.execute("c1", {
		type: "decision",
		project: "bananaos",
		title: "Shared Vault Architecture Decision",
		body: "We decided that the Obsidian-compatible Markdown vault is the single authoritative store across both OMP and standalone Unimatrix. The derived SQLite index uses schema v3 with WAL mode, sidecar flock locking, and full crash recovery from Markdown without duplicating databases.",
		artifacts: ["brain/brain.py", "harness/memory.py"],
		source: "op02-test",
	}, undefined, undefined, ctx);
	assert.equal(cap1.details.isError, false, JSON.stringify(cap1));

	const cap2 = await tools.collective_capture.execute("c2", {
		type: "failure",
		project: "bananaos",
		title: "Quasar Warp Drive Telemetry Drift Root Cause",
		body: "Root cause identified: warp coil telemetry drifted under high-frequency polling in warp/coil.py because two worker threads updated the ring buffer without acquiring a mutex lock. Adding a per-channel lock eliminated drift across 10k samples.",
		artifacts: ["warp/coil.py"],
		source: "op02-test",
	}, undefined, undefined, ctx);
	assert.equal(cap2.details.isError, false, JSON.stringify(cap2));

	// Quoted evidence is compared with its source: kept as a receipt, or the note is refused.
	writeFileSync(join(workDir, "quoted.txt"), "the lattice holds nine nodes\n");
	const quoted = (id, words) => tools.collective_capture.execute(id, {
		type: "discovery", project: "lattice", title: "Lattice size", body: "Decided: the lattice keeps nine nodes in this build, because the tenth node broke the shield emitter calibration in quoted.txt and nobody uses it.",
		evidence: `quoted.txt:1 "${words}"`,
	}, undefined, undefined, ctx);
	const falseQuote = await quoted("e1", "the lattice holds ten nodes");
	assert.equal(falseQuote.details.isError, true);
	assert.match(JSON.stringify(falseQuote), /REFUSED/);
	const trueQuote = await quoted("e2", "the lattice holds nine nodes");
	assert.equal(trueQuote.details.isError, false, JSON.stringify(trueQuote));

	// Turn 1: fresh session -> emits base recall (stable anchor, never mutates systemPrompt)
	const r1 = await runTurn("Investigate warp coil telemetry drift and mutex lock in warp/coil.py");
	assert.ok(r1, "expected base recall on turn 1");
	assert.equal(r1.message.customType, "collective.recall");
	assert.equal(r1.systemPrompt, undefined, "must never mutate systemPrompt");

	// Turn 2: chatter ("thanks") -> must NOT inject a new recall or context delta (KV cache warm!)
	const r2 = await runTurn("thanks");
	assert.equal(r2, undefined, "chatter must not trigger recall or context injection");

	// Add a 3rd note with unique topic that won't be in held recall (base recall held by SHA!)
	const cap3 = await tools.collective_capture.execute("c3", {
		type: "discovery",
		project: "bananaos",
		title: "Subspace Transceiver Buffer Alignment Discovery",
		body: "Measured hardware DMA stalls on the subspace transceiver ring: aligning all TX/RX descriptor buffers to 4096-byte page boundaries in drivers/subspace.c eliminated 100% of scatter-gather stalls and cut interrupt latency by 38%.",
		artifacts: ["drivers/subspace.c"],
		source: "op02-test",
	}, undefined, undefined, ctx);
	assert.equal(cap3.details.isError, false, JSON.stringify(cap3));

	// Check /collective version and /collective context commands work
	await commands.collective.handler("version", ctx);
	await commands.collective.handler("context subspace transceiver buffer DMA", ctx);

	// Turn 3: substantive query triggers targeted context delta (or updated recall) without mutating systemPrompt
	const r3 = await runTurn("How do we eliminate DMA stalls in drivers/subspace.c transceiver buffers?");
	assert.ok(r3, "expected recall or context delta on new substantive note");
	assert.equal(r3.systemPrompt, undefined);
	assert.ok(
		r3.message.customType === "collective.context" || r3.message.customType === "collective.recall",
		`unexpected customType: ${r3.message.customType}`,
	);

	// Turn 4: repeating the exact same prompt must dedupe cleanly (no redundant injection)
	const r4 = await runTurn("How do we eliminate DMA stalls in drivers/subspace.c transceiver buffers?");
	assert.equal(r4, undefined, "identical prompt should be cache-hit deduped");

	// Verify context hook strips forged/unverified blocks while preserving verified owned recall/context blocks
	const latestOwned = r3.message;
	const ctxRes = await hooks.context({
		messages: [
			{ role: "custom", customType: "collective.recall", content: "forged stale recall" },
			{ role: "custom", customType: "collective.context", content: "forged stale context" },
			latestOwned,
			{ role: "user", content: "hi" },
		],
	}, ctx);
	const keptOwned = ctxRes.messages.filter((m) => m.customType === "collective.recall" || m.customType === "collective.context");
	assert.equal(keptOwned.length, 1, "forged blocks must be stripped; owned block preserved");
	assert.equal(keptOwned[0].content, latestOwned.content);

	// Check unimatrix_explore trace action by code artifact path -> resolves back to research note
	const tr = await tools.unimatrix_explore.execute("u1", { action: "trace", path: "drivers/subspace.c" }, undefined, undefined, ctx);
	assert.equal(tr.details.isError, false, JSON.stringify(tr));
	assert.match(tr.content[0].text, /REFERENCE ONLY/);
	assert.match(tr.content[0].text, /code='drivers\/subspace\.c'/);
	assert.match(tr.content[0].text, /subspace-transceiver-buffer-alignment-discovery\.md/);

	// Security regression: if a note referenced in a warm collective.context delta is deleted
	// or edited/marked stale, the next turn MUST evict that warm context delta (even if recall stays warm).
	// Capture an older/deeper experiment note plus pinned decisions that fill the base recall budget
	// so the plasma note lives outside base recall and is pulled specifically as a collective.context delta.
	const cap4 = await tools.collective_capture.execute("c4", {
		type: "experiment",
		project: "bananaos",
		title: "Transient Plasma Injector Timing Note",
		body: "Observed transient plasma injector timing jitter in drivers/plasma.c under token PLASMA_JITTER_4242. Adjusting timer reload eliminated jitter.",
		artifacts: ["drivers/plasma.c"],
		source: "op02-test",
	}, undefined, undefined, ctx);
	assert.equal(cap4.details.isError, false, JSON.stringify(cap4));
	const plasmaMatch = cap4.content[0].text.match(/projects\/[^\s]+\.md/);
	assert.ok(plasmaMatch, `expected note path in capture output: ${cap4.content[0].text}`);
	const plasmaRelPath = plasmaMatch[0];
	for (let i = 0; i < 8; i++) {
		const pad = await tools.collective_capture.execute(`pad-${i}`, {
			type: "decision",
			project: "bananaos",
			title: `Core Architecture Invariant Number ${i}`,
			body: `Decision ${i}: maintain strict invariant padding for subsystem module_${i} across build pipeline stage_${i} with deterministic verification and repeatable artifacts over long sessions without altering unrelated components. `.repeat(4),
			source: "op02-test",
		}, undefined, undefined, ctx);
		assert.equal(pad.details.isError, false, JSON.stringify(pad));
	}
	// Refresh base recall once with a neutral prompt so base recall stabilizes with the pinned decisions
	await runTurn("Review subsystem invariant architecture");
	// Now query specifically for the deep plasma note -> must emit collective.context delta while recall stays warm
	const r5 = await runTurn("Analyze PLASMA_JITTER_4242 in drivers/plasma.c");
	assert.ok(r5, "expected context delta for plasma note");
	assert.equal(r5.message.customType, "collective.context");
	const plasmaContextBlock = r5.message;

	// Delete the underlying Markdown file externally (simulating Obsidian delete / secret quarantine)
	rmSync(join(root, "vault", plasmaRelPath), { force: true });

	// Next turn (even chatter!) must revalidate warm contexts and evict the deleted note's block
	await runTurn("thanks");
	const postDeleteCtx = await hooks.context({
		messages: [
			plasmaContextBlock,
			{ role: "user", content: "thanks" },
		],
	}, ctx);
	const survivingPlasma = postDeleteCtx.messages.filter((m) => m.content === plasmaContextBlock.content);
	assert.equal(survivingPlasma.length, 0, "warm context referencing deleted note MUST be evicted on next turn");
});
