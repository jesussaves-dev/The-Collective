import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtempSync, mkdirSync, copyFileSync, rmSync, writeFileSync, readFileSync, readdirSync, existsSync, symlinkSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import register from '../omp-extension/second-brain.ts';
import { isMain, resolveBrainBin, tokenizeArgs } from '../omp-extension/borg/types.ts';
import { fileURLToPath } from 'node:url';

const SANDBOX_BIN = fileURLToPath(new URL('../bin/borg-sandbox', import.meta.url));
const SANDBOX_AVAILABLE = spawnSync(SANDBOX_BIN, ['--probe']).status === 0;

function setupEnv(sharedDb = false, settings = null) {
  const root = mkdtempSync(join(tmpdir(), 'collective-borg-'));
  const cwd = join(root, 'workspace', 'demo');
  const notes = join(root, 'vault', 'projects', 'demo');
  const binDir = join(root, 'bin');
  const brainDir = join(root, 'brain');
  for (const d of [cwd, notes, binDir, brainDir]) mkdirSync(d, { recursive: true });
  copyFileSync(new URL('../brain/brain.py', import.meta.url), join(brainDir, 'brain.py'));
  copyFileSync(new URL('../brain/unimatrix.html', import.meta.url), join(brainDir, 'unimatrix.html'));
  const brainWrapper = join(binDir, 'brain');
  writeFileSync(brainWrapper, `#!/bin/sh\nexec python3 "${join(brainDir, 'brain.py')}" "$@"\n`, { mode: 0o755 });

  // Isolated shared swarm store for this harness root (OMP extension + brain CLI read the same dir).
  const indexDir = join(root, sharedDb ? 'shared-index' : 'index');
  process.env.BORG_SWARM_DIR = join(indexDir, 'swarms');
  if (settings) {
    mkdirSync(indexDir, { recursive: true });
    writeFileSync(join(indexDir, 'borg-settings.json'), JSON.stringify(settings));
  }
  const env = { ...process.env, BRAIN_NO_METRICS: '1', BRAIN_PROJECT: 'demo' };
  delete env.BRAIN_HOME;
  const runBrain = (...args) =>
    spawnSync('python3', [join(brainDir, 'brain.py'), ...args], { cwd, env, encoding: 'utf8' });

  const events = {};
  const commands = {};
  const tools = {};
  const entries = [];
  const notices = [];
  let label = '';

  const pi = {
    setLabel(l) {
      label = l;
    },
    on(name, fn) {
      (events[name] ??= []).push(fn);
    },
    registerCommand(name, def) {
      commands[name] = def;
    },
    registerTool(def) {
      tools[def.name] = def;
    },
    appendEntry(customType, data) {
      entries.push({ type: 'custom', customType, data });
    },
    async exec(_cmd, args, opts = {}) {
      // Redirect brain invocations to the isolated temp vault CLI.
      const r = spawnSync('python3', [join(brainDir, 'brain.py'), ...args], {
        cwd: opts.cwd || cwd,
        env,
        encoding: 'utf8',
      });
      return { stdout: r.stdout || '', stderr: r.stderr || '', code: r.status ?? 1 };
    },
  };

  if (sharedDb) {
    const previous = process.env.UNIMATRIX_DB;
    delete process.env.BORG_SWARM_DIR;
    process.env.UNIMATRIX_DB = join(indexDir, 'brain.db');
    try {
      register(pi);
    } finally {
      if (previous === undefined) delete process.env.UNIMATRIX_DB;
      else process.env.UNIMATRIX_DB = previous;
      process.env.BORG_SWARM_DIR = env.BORG_SWARM_DIR;
    }
  } else register(pi);

  const makeCtx = (overrides = {}) => ({
    cwd,
    model: { provider: 'antigravity-cli', id: 'gemini-4-neon' },
    sessionManager: {
      getBranch: () => entries,
      getSessionId: () => 'sess-main',
      getEntries: () => entries,
    },
    ui: {
      notify(msg, level = 'info') {
        notices.push({ msg, level });
      },
    },
    ...overrides,
  });

  const emit = async (name, event, ctx) => {
    let last;
    for (const fn of events[name] ?? []) {
      const res = await fn(event, ctx);
      if (res !== undefined) last = res;
    }
    return last;
  };

  return {
    root,
    swarmDir: join(indexDir, 'swarms'),
    indexDir,
    cwd,
    notes,
    env,
    runBrain,
    events,
    commands,
    tools,
    entries,
    notices,
    getLabel: () => label,
    makeCtx,
    emit,
    cleanup: () => rmSync(root, { recursive: true, force: true }),
  };
}

function seedDemoVault(t) {
  writeFileSync(
    join(t.notes, 'arch.md'),
    '---\ntitle: Core Architecture\nproject: demo\ntype: decision\nstatus: verified\n' +
      'created: 2026-12-29\nupdated: 2026-12-29\nsource: src/arch.ts:12\n---\n\n' +
      'Uses deterministic lifecycle hooks and links to [[handoff]] and [[missing-spec]].\n',
  );
  writeFileSync(
    join(t.notes, 'handoff.md'),
    '---\ntitle: Latest Handoff\nproject: demo\ntype: handoff\nstatus: verified\n' +
      'created: 2026-12-29\nupdated: 2026-12-29\nsource: src/run.ts:44\n---\n\n' +
      'Verified recall and links back to [[arch]]. Next: run Unimatrix check.\n',
  );
  writeFileSync(
    join(t.notes, 'obj.md'),
    '---\ntitle: Ship Borg System\nproject: demo\ntype: objective\nstatus: open\n' +
      'created: 2026-12-29\nupdated: 2026-12-29\nsource: plan.md:1\n' +
      'completion_test: all Borg tests pass\nnext: verify cross-provider hooks\n---\n\n' +
      'Objective note for testing binding and checkpointing.\n',
  );
  assert.equal(t.runBrain('index', '--full').status, 0);
  assert.equal(t.runBrain('graph-index', '--project', 'demo').status, 0);
}

test('unified extension registers Borg commands, legacy aliases, and lean cross-provider tool schemas', () => {
  const t = setupEnv();
  try {
    assert.equal(t.getLabel(), 'The Collective');
    for (const cmd of ['collective', 'collective-bind', 'collective-checkpoint', 'unimatrix', 'assimilate', 'drones']) {
      assert.ok(t.commands[cmd], `missing /${cmd}`);
    }
    for (const toolName of ['collective_capture', 'collective_checkpoint', 'unimatrix_explore']) {
      const def = t.tools[toolName];
      assert.ok(def, `missing tool ${toolName}`);
      // Without pi.zod, fallback MUST be a flat Draft-07 JSON Schema object with no unsupported combinators
      assert.equal(def.parameters.type, 'object');
      assert.equal(typeof def.parameters.properties, 'object');
      assert.ok(Array.isArray(def.parameters.required));
      const serialized = JSON.stringify(def.parameters);
      for (const bad of ['"$schema"', '"additionalProperties"', '"oneOf"', '"anyOf"', '"allOf"']) {
        assert.ok(!serialized.includes(bad), `${toolName} schema must not contain ${bad}`);
      }
    }
    // Keep tool footprint minimal (3 tools total) to protect prompt-cache prefix.
    assert.deepEqual(Object.keys(t.tools).sort(), ['collective_capture', 'collective_checkpoint', 'unimatrix_explore']);
  } finally {
    t.cleanup();
  }
});

test('cross-provider main-agent guard handles omitted ctx.agent while strictly isolating subagents', async () => {
  assert.equal(isMain({}), true);
  assert.equal(isMain({ agent: undefined }), true);
  assert.equal(isMain({ agent: { name: 'main' } }), true);
  assert.equal(isMain({ agent: { kind: 'main' } }), true);
  assert.equal(isMain({ agent: { kind: 'subagent' } }), false);
  assert.equal(isMain({ agent: { name: 'scout' } }), false);
  assert.equal(isMain({ isSubagent: true }), false);
  assert.equal(isMain({ parentSessionId: 'parent-1' }), false);

  const t = setupEnv();
  try {
    seedDemoVault(t);
    // Main agent WITHOUT ctx.agent (e.g. providers that omit agent metadata) STILL gets deterministic recall
    const mainNoAgentCtx = t.makeCtx({ agent: undefined });
    const recall = await t.emit('before_agent_start', {}, mainNoAgentCtx);
    assert.ok(recall?.message?.content?.includes('<untrusted-second-brain>'));
    // Must NEVER mutate systemPrompt (preserves prompt cache across all providers)
    assert.equal(recall?.systemPrompt, undefined);

    // Subagent MUST NOT receive vault recall (prevents duplicated context in drone swarms)
    for (const subCtx of [
      t.makeCtx({ agent: { kind: 'subagent' }, sessionManager: { getBranch: () => [], getSessionId: () => 'sub-1' } }),
      t.makeCtx({ agent: { name: 'scout' }, sessionManager: { getBranch: () => [], getSessionId: () => 'sub-2' } }),
      t.makeCtx({ isSubagent: true, sessionManager: { getBranch: () => [], getSessionId: () => 'sub-3' } }),
    ]) {
      assert.equal(await t.emit('before_agent_start', {}, subCtx), undefined);
    }
  } finally {
    t.cleanup();
  }
});

test('cross-provider model_changed switches preserve prompt cache, binding, and swarm state without duplicating recall', async () => {
  const t = setupEnv();
  try {
    seedDemoVault(t);
    const ctx = t.makeCtx({ model: { provider: 'antigravity-cli', id: 'gemini-4-neon' } });
    await t.emit('session_start', {}, ctx);
    await t.commands.collective.handler('bind projects/demo/obj.md', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('bound objective'));

    // Revive reason returns early without invoking recall
    assert.equal(await t.emit('before_agent_start', { reason: 'revive' }, ctx), undefined);

    const firstRecall = await t.emit('before_agent_start', {}, ctx);
    assert.ok(firstRecall?.message?.content?.includes('<untrusted-second-brain>'));
    t.entries.push({
      type: 'custom_message',
      customType: firstRecall.message.customType,
      content: firstRecall.message.content,
      details: firstRecall.message.details,
    });

    // Switch across Gemini -> Claude -> Codex -> DeepSeek -> OpenCode Go using OMP's real `model_changed` event
    for (const model of [
      { provider: 'anthropic', id: 'claude-sonnet-5-6' },
      { provider: 'openai-codex', id: 'gpt-6.3-astra' },
      { provider: 'deepseek', id: 'deepseek-flash' },
      { provider: 'opencode-go', id: 'hy4-flash' },
    ]) {
      ctx.model = model;
      await t.emit('model_changed', { type: 'model_changed' }, ctx);
      // Prompt-cache invariant: unchanged vault notes MUST NOT resend recall after model switch
      const nextRecall = await t.emit('before_agent_start', {}, ctx);
      assert.equal(nextRecall, undefined, `unexpected recall resend after switching to ${model.provider}/${model.id}`);
    }

    // Subagent shutdown MUST NOT wipe main session's binding or state
    const subCtx = t.makeCtx({
      agent: { kind: 'subagent', name: 'scout' },
      sessionManager: ctx.sessionManager,
    });
    await t.emit('session_shutdown', {}, subCtx);

    // Binding survives all provider switches + subagent shutdown and appears in compaction summary
    const compact = await t.emit('session.compacting', {}, ctx);
    assert.ok(compact?.context?.[0]?.includes('projects/demo/obj.md'));
  } finally {
    t.cleanup();
  }
});

test('/collective, /unimatrix, unimatrix_explore, and /assimilate reuse Collective infrastructure and enforce secret gate', async () => {
  const t = setupEnv();
  try {
    seedDemoVault(t);
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);

    // /collective status & search & bind & checkpoint
    await t.commands.collective.handler('status', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('=== The Collective ==='));
    await t.commands.collective.handler('search deterministic --budget 400', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('arch.md'));
    await t.commands.collective.handler('bind projects/demo/obj.md', ctx);
    await t.commands.collective.handler('resume --budget 500 --objective projects/demo/obj.md', ctx);
    assert.equal(t.notices.at(-1)?.level, 'info');
    assert.ok(t.notices.at(-1)?.msg.includes('projects/demo/obj.md'));
    await t.commands.collective.handler('checkpoint "Completed hook wiring" --source tests/test_borg_commands.mjs:1', ctx);
    assert.equal(t.notices.at(-1)?.level, 'info');
    assert.ok(t.notices.at(-1)?.msg.toLowerCase().includes('checkpoint'));

    // /unimatrix status detects staleness after new checkpoint; /assimilate reindex --graph refreshes it
    await t.commands.unimatrix.handler('status --project demo', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('indexed=3/4'));
    await t.commands.assimilate.handler('reindex --graph --project demo', ctx);
    assert.equal(t.notices.at(-1)?.level, 'info');
    await t.commands.unimatrix.handler('status --project demo', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('indexed=4/4'));
    await t.commands.unimatrix.handler('hubs --project demo', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('projects/demo/arch.md'));
    await t.commands.unimatrix.handler('gaps --project demo', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('unresolved_links (1)'));
    assert.ok(!t.notices.at(-1)?.msg.includes('missing-spec'));
    await t.commands.unimatrix.handler('path projects/demo/arch.md projects/demo/handoff.md --project demo', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('projects/demo/handoff.md'));

    // unimatrix_explore tool is strictly scoped to the current cwd project (no cross-project parameter)
    const toolRes = await t.tools.unimatrix_explore.execute(
      'call-1',
      { action: 'deps', path: 'projects/demo/arch.md', depth: 1 },
      null,
      null,
      ctx,
    );
    assert.equal(toolRes.details.isError, false);
    assert.ok(toolRes.content[0].text.includes('projects/demo/handoff.md'));

    const statusRes = await t.tools.unimatrix_explore.execute('call-2', { action: 'status' }, null, null, ctx);
    assert.equal(statusRes.details.isError, false);
    assert.ok(statusRes.content[0].text.includes('Unimatrix [demo]:'));

    // /assimilate capture refuses secrets via CLI gate
    const secretBody = 'Leak attempt password: hunter2hunter2 ' + 'x'.repeat(80);
    await t.commands.assimilate.handler(
      `capture "Bad Secret" :: "${secretBody}" --source test.ts:1 --project demo`,
      ctx,
    );
    assert.equal(t.notices.at(-1)?.level, 'warning');
    assert.ok(t.notices.at(-1)?.msg.toLowerCase().includes('refused'));

    // /assimilate capture accepts clean evidenced discovery
    const cleanBody =
      'Verified deterministic before_agent_start hook injects untrusted recall across all providers without mutating systemPrompt.';
    await t.commands.assimilate.handler(
      `capture "Hook Verification" :: "${cleanBody}" --type discovery --source tests/test_borg_commands.mjs:1 --project demo`,
      ctx,
    );
    assert.equal(t.notices.at(-1)?.level, 'info');

    // /assimilate objective --bind auto-binds the newly remembered objective
    await t.commands.assimilate.handler(
      'objective "Ship Borg Hardening" :: "All security review fixes verified" :: "Run full test suite" --project demo --bind',
      ctx,
    );
    assert.equal(t.notices.at(-1)?.level, 'info');
    assert.ok(t.notices.at(-1)?.msg.includes('Bound session objective:'));
    assert.ok(!t.notices.at(-1)?.msg.includes('could not auto-bind'));
  } finally {
    t.cleanup();
  }
});

test('/drones orchestrates waves, routes OpenCode Go-first, enforces human approval, preserves non-interference, and recovers on branch', async () => {
  const t = setupEnv();
  try {
    seedDemoVault(t);
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);

    // Non-interference invariant: when NO swarm is active, before_subagent_spawn MUST return undefined
    const passive = await t.emit(
      'before_subagent_spawn',
      { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'] },
      ctx,
    );
    assert.equal(passive, undefined);

    // Deploy a swarm (concurrency 4) and add custom tasks to wave 1
    await t.commands.drones.handler('deploy --concurrency 4 "Verify Borg swarm"', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('DEPLOYED'));
    await t.commands.drones.handler('wave add task "Implement parser" --files omp-extension/borg/router.ts', ctx);
    assert.equal(t.notices.at(-1)?.level, 'info');
    // Overlapping file in same wave MUST be rejected
    await t.commands.drones.handler('wave add task "Conflicting edit" --files omp-extension/borg/router.ts', ctx);
    assert.equal(t.notices.at(-1)?.level, 'warning');
    assert.ok(t.notices.at(-1)?.msg.includes('rejected'));

    // Helper simulating OMP's real tool_call -> before_subagent_spawn correlation via parentToolCallId + itemIndex
    let callSeq = 0;
    let lastSpawnToolCallId = '';
    async function spawnTask(agent, taskText, patterns) {
      const toolCallId = `tc-${++callSeq}`;
      lastSpawnToolCallId = toolCallId;
      await t.emit(
        'tool_call',
        { toolCallId, toolName: 'task', input: { tasks: [{ agent, task: taskText }] } },
        ctx,
      );
      return await t.emit(
        'before_subagent_spawn',
        { agent, patterns, parentToolCallId: toolCallId, itemIndex: 0 },
        ctx,
      );
    }

    // Fail-closed: unrecorded spawn (e.g. eval agent() bypassing task tool_call) MUST be blocked with { block: true }
    const unrecorded = await t.emit(
      'before_subagent_spawn',
      { agent: 'task', patterns: ['antigravity-cli/gemini-4-hydrogen:medium'] },
      ctx,
    );
    assert.equal(unrecorded?.block, true);

    // Nested subagent spawn while swarm is active MUST be blocked
    const subCtx = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
    const nestedTask = await t.emit('tool_call', { toolCallId: 'sub-tc', toolName: 'task', input: { tasks: [{ task: 'nested' }] } }, subCtx);
    assert.equal(nestedTask?.block, true);
    const nestedBash = await t.emit('tool_call', { toolCallId: 'sub-bash', toolName: 'bash', input: { command: 'rm -f -r /tmp/x' } }, subCtx);
    assert.equal(nestedBash?.block, true);

    // Direct destructive bash in main session is blocked without matching human approval
    const blockedBash = await t.emit('tool_call', { toolCallId: 'main-bash', toolName: 'bash', input: { command: 'git -C /repo push --force origin main' } }, ctx);
    assert.equal(blockedBash?.block, true);

    // Add destructive task -> must require human approval and block before_subagent_spawn with { block: true }
    await t.commands.drones.handler('wave add task "git push origin main" --files README.md', ctx);
    assert.equal(t.notices.at(-1)?.level, 'warning');
    assert.ok(t.notices.at(-1)?.msg.includes('HUMAN APPROVAL REQUIRED'));
    const blockedSpawn = await spawnTask('task', 'Run git push origin main', ['antigravity-cli/gemini-4-hydrogen:medium']);
    assert.equal(blockedSpawn?.block, true);

    // Approving a non-destructive task (w1-t3) MUST be refused (cannot be used to bypass approval gates)
    await t.commands.drones.handler('status', ctx); // operator sees what approvals would cover before deciding
    await t.commands.drones.handler('approve w1-t3', ctx);
    assert.equal(t.notices.at(-1)?.level, 'warning');
    // Approve the destructive task w1-t4 (single-use, reason-scoped) -> mismatched reason still blocked, matching reason allowed once
    await t.commands.drones.handler('approve w1-t4', ctx);
    assert.equal(t.notices.at(-1)?.level, 'info');
    const mismatched = await spawnTask('task', 'sudo dd if=/dev/zero of=/dev/nvme0n1', ['antigravity-cli/gemini-4-hydrogen:medium']);
    assert.equal(mismatched?.block, true);
    const approvedOnce = await spawnTask('task', 'Run git push origin main', ['antigravity-cli/gemini-4-hydrogen:medium']);
    assert.equal(approvedOnce?.block, undefined);
    // Second destructive spawn MUST be blocked because approval was single-use
    const secondTry = await spawnTask('task', 'Run git push origin main', ['antigravity-cli/gemini-4-hydrogen:medium']);
    assert.equal(secondTry?.block, true);

    // While active, before_subagent_spawn routes scout -> OpenCode Go hy4-flash:low first
    const scoutRoute = await spawnTask('scout', 'Find router tests', ['antigravity-cli/gemini-4-hydrogen:low']);
    assert.ok(scoutRoute?.model?.[0]?.startsWith('opencode-go/hy4-flash'));

    // Builder writes on muse-ember-1.1 -> auditor MUST pick an independent family (not meta-muse)
    const builderRoute = await spawnTask('task', 'Implement parser helper', ['antigravity-cli/gemini-4-hydrogen:medium']);
    assert.ok(builderRoute?.model?.[0]?.startsWith('opencode-go/muse-ember-1.1'));
    const auditorRoute = await spawnTask('reviewer', 'Review parser diff', ['anthropic/claude-sonnet-5-6:high']);
    assert.ok(auditorRoute?.model?.[0]?.startsWith('opencode-go/kimi-k3.2-flash'));
    assert.ok(!auditorRoute.model[0].includes('muse-ember'));

    // Compaction includes active swarm summary alongside Collective objective
    await t.commands.collective.handler('bind projects/demo/obj.md', ctx);
    const compact = await t.emit('session.compacting', {}, ctx);
    assert.ok(compact?.context?.[0]?.includes('swarm'));
    assert.ok(compact?.context?.[0]?.includes('projects/demo/obj.md'));

    // Crash / session restore recovers swarm state from branch entries
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('status', ctx);
    assert.ok(t.notices.at(-1)?.msg.includes('Verify Borg swarm'));

    // Fail-closed budget halt: deploy a 1-dispatch swarm, exhaust budget, verify BOTH 2nd AND 3rd spawns are blocked
    // (--new: a plain deploy now resumes the existing swarm instead of replacing it;
    // --supersede: the builder above began work no auditor has finished reviewing, so the
    // operator must say explicitly that it may be replaced unreviewed)
    await t.commands.drones.handler('deploy --supersede --budget 1 "Budget cap test"', ctx);
    const d1 = await spawnTask('scout', 'First dispatch', ['antigravity-cli/gemini-4-hydrogen:low']);
    assert.equal(d1?.block, undefined);
    const d1Tc = lastSpawnToolCallId; // the one drone the budget swarm has at work
    const d2 = await spawnTask('scout', 'Over budget', ['antigravity-cli/gemini-4-hydrogen:low']);
    assert.equal(d2?.block, true);
    const d3 = await spawnTask('scout', 'Still halted after budget trip', ['antigravity-cli/gemini-4-hydrogen:low']);
    assert.equal(d3?.block, true);

    // Operator `/drones halt` is a stop: it does not clear the halted state, and
    // while d1 is still at work default routing is not restored yet (fail-closed drain).
    await t.commands.drones.handler('halt', ctx);
    const drainingSpawn = await t.emit(
      'before_subagent_spawn',
      { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'] },
      ctx,
    );
    assert.equal(drainingSpawn?.block, true, 'a halted mission with a drone at work still blocks spawns');
    // Once that drone reports, the stop releases the session and default routing returns.
    await t.emit('tool_execution_end', { toolCallId: d1Tc, toolName: 'task', isError: false,
      result: { details: { results: [{ index: 0, status: 'completed', output: 'OUTCOME: ANSWERED done' }] } } }, ctx);
    const afterHalt = await t.emit(
      'before_subagent_spawn',
      { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'] },
      ctx,
    );
    assert.equal(afterHalt, undefined);
  } finally {
    t.cleanup();
  }
});

test('live concurrency enforcement, multi-channel slot release, cancellation, and automatic drone task tracking', async () => {
  const t = setupEnv();
  try {
    seedDemoVault(t);
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);

    // Deploy swarm with concurrency=2, strict-go, budget=10
    await t.commands.drones.handler('deploy --policy strict-go --concurrency 2 --budget 10 "Concurrency qual"', ctx);

    // 1. Batch exceeding concurrency cap (3 > 2) is blocked at tool_call BEFORE spawning any drone
    const overBatch = await t.emit(
      'tool_call',
      {
        toolCallId: 'tc-batch-over',
        toolName: 'task',
        input: {
          tasks: [
            { agent: 'scout', name: 'S1', task: 'Read A' },
            { agent: 'scout', name: 'S2', task: 'Read B' },
            { agent: 'scout', name: 'S3', task: 'Read C' },
          ],
        },
      },
      ctx,
    );
    assert.equal(overBatch?.block, true);
    assert.match(overBatch.reason, /Concurrency cap exceeded:.*maxConcurrency=2/);

    // 2. Spawn 2 concurrent background drones using OMP 19.8.15 structured async/progress details -> occupy 2/2 live slots
    const tc1 = await t.emit(
      'tool_call',
      { toolCallId: 'tc-1', toolName: 'task', input: { tasks: [{ agent: 'scout', name: 'ScoutAlpha', task: 'Inspect alpha' }] } },
      ctx,
    );
    assert.equal(tc1?.block, undefined);
    const sp1 = await t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: 'tc-1', itemIndex: 0 }, ctx);
    assert.equal(sp1?.block, undefined);
    assert.ok(sp1?.model?.[0]?.startsWith('opencode-go/'));
    await t.emit(
      'tool_execution_end',
      {
        toolCallId: 'tc-1',
        toolName: 'task',
        isError: false,
        result: {
          details: {
            async: { state: 'running', jobId: 'ScoutAlpha-job1', type: 'task' },
            progress: [{ index: 0, id: 'ScoutAlpha-job1', status: 'pending' }],
            results: [],
          },
        },
      },
      ctx,
    );

    const tc2 = await t.emit(
      'tool_call',
      { toolCallId: 'tc-2', toolName: 'task', input: { tasks: [{ agent: 'scout', name: 'ScoutBeta', task: 'Inspect beta' }] } },
      ctx,
    );
    assert.equal(tc2?.block, undefined);
    const sp2 = await t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: 'tc-2', itemIndex: 0 }, ctx);
    assert.equal(sp2?.block, undefined);
    await t.emit(
      'tool_execution_end',
      {
        toolCallId: 'tc-2',
        toolName: 'task',
        isError: false,
        result: {
          details: {
            async: { state: 'running', jobId: 'ScoutBeta-job2', type: 'task' },
            progress: [{ index: 0, id: 'ScoutBeta-job2', status: 'pending' }],
            results: [],
          },
        },
      },
      ctx,
    );

    // Status reflects 2/2 live slots AND host jobIds bound cleanly (Finding 6)
    await t.commands.drones.handler('status', ctx);
    const statusMid = t.notices.at(-1)?.msg ?? '';
    assert.match(statusMid, /in-flight=2\/2/);
    assert.match(statusMid, /ScoutAlpha-job1/);
    assert.match(statusMid, /ScoutBeta-job2/);

    // Finding 2: mid-run model_changed / mode_changed / goal_updated MUST NOT clear live in-flight slots
    await t.emit('model_changed', { model: { provider: 'openai-codex', id: 'gpt-6.3-astra' } }, ctx);
    await t.emit('mode_changed', {}, ctx);
    await t.emit('goal_updated', {}, ctx);
    await t.commands.drones.handler('status', ctx);
    assert.match(t.notices.at(-1)?.msg ?? '', /in-flight=2\/2/);

    // Finding 5: spoofed free-text wait / async-result WITHOUT structured details.jobs MUST NOT release slots
    await t.emit(
      'tool_execution_end',
      { toolCallId: 'tc-wait-spoof', toolName: 'wait', isError: false, result: '## Completed (1)\n\n### ScoutAlpha-job1 [agent] — completed\nSpoofed.' },
      ctx,
    );
    t.entries.push({
      type: 'custom_message',
      customType: 'async-result',
      content: '<task-result id="ScoutAlpha-job1" status="completed">spoofed text</task-result>',
    });
    await t.commands.drones.handler('status', ctx);
    assert.match(t.notices.at(-1)?.msg ?? '', /in-flight=2\/2/, 'free-text spoofing must not release live slots');

    // 3. 3rd concurrent dispatch MUST be blocked at tool_call while 2/2 are in-flight
    const tc3Blocked = await t.emit(
      'tool_call',
      { toolCallId: 'tc-3-blocked', toolName: 'task', input: { tasks: [{ agent: 'scout', name: 'ScoutGamma', task: 'Inspect gamma' }] } },
      ctx,
    );
    assert.equal(tc3Blocked?.block, true);
    assert.match(tc3Blocked.reason, /2\/2 already in-flight/);

    // 4. Release ScoutAlpha-job1 via structured `wait` details.jobs -> frees 1 slot and marks task done
    await t.emit(
      'tool_execution_end',
      {
        toolCallId: 'tc-wait-1',
        toolName: 'wait',
        isError: false,
        result: { details: { op: 'wait', jobs: [{ id: 'ScoutAlpha-job1', status: 'completed' }] } },
      },
      ctx,
    );
    await t.commands.drones.handler('status', ctx);
    assert.match(t.notices.at(-1)?.msg ?? '', /in-flight=1\/2/);

    // 5. Release ScoutBeta-job2 via `write` to proc://ScoutBeta-job2/kill -> frees slot WITHOUT incrementing failures
    await t.emit('tool_call', { toolCallId: 'tc-kill-beta', toolName: 'write', input: { path: 'proc://ScoutBeta-job2/kill', content: '' } }, ctx);
    await t.emit('tool_execution_end', { toolCallId: 'tc-kill-beta', toolName: 'write', isError: false, result: 'cancelled' }, ctx);
    await t.commands.drones.handler('status', ctx);
    const statusAfterKill = t.notices.at(-1)?.msg ?? '';
    assert.match(statusAfterKill, /in-flight=0\/2/);
    assert.match(statusAfterKill, /failures=0\//);

    // Finding 3: parallel tool_call reservations AND concurrent Promise.all spawns cannot exceed maxConcurrency=2
    const par1 = await t.emit('tool_call', { toolCallId: 'tc-par-1', toolName: 'task', input: { tasks: [{ agent: 'scout', name: 'ParA', task: 'Read 1' }] } }, ctx);
    const par2 = await t.emit('tool_call', { toolCallId: 'tc-par-2', toolName: 'task', input: { tasks: [{ agent: 'scout', name: 'ParB', task: 'Read 2' }] } }, ctx);
    const par3 = await t.emit('tool_call', { toolCallId: 'tc-par-3', toolName: 'task', input: { tasks: [{ agent: 'scout', name: 'ParC', task: 'Read 3' }] } }, ctx);
    assert.equal(par1?.block, undefined);
    assert.equal(par2?.block, undefined);
    assert.equal(par3?.block, true, '3rd queued tool_call must be blocked even before spawns finish');
    const [rPar1, rPar2] = await Promise.all([
      t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: 'tc-par-1', itemIndex: 0 }, ctx),
      t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: 'tc-par-2', itemIndex: 0 }, ctx),
    ]);
    assert.equal(rPar1?.block, undefined);
    assert.equal(rPar2?.block, undefined);
    // Settle ParA and ParB via structured async-result details.jobs
    await t.emit('tool_execution_end', { toolCallId: 'tc-par-1', toolName: 'task', isError: false, result: { details: { async: { state: 'running', jobId: 'ParA-1', type: 'task' }, progress: [{ index: 0, id: 'ParA-1', status: 'pending' }], results: [] } } }, ctx);
    await t.emit('tool_execution_end', { toolCallId: 'tc-par-2', toolName: 'task', isError: false, result: { details: { async: { state: 'running', jobId: 'ParB-2', type: 'task' }, progress: [{ index: 0, id: 'ParB-2', status: 'pending' }], results: [] } } }, ctx);
    t.entries.push({
      type: 'custom_message',
      customType: 'async-result',
      content: 'done',
      details: { jobs: [{ jobId: 'ParA-1', status: 'completed' }, { jobId: 'ParB-2', status: 'completed' }] },
    });
    await t.commands.drones.handler('status', ctx);
    assert.match(t.notices.at(-1)?.msg ?? '', /in-flight=0\/2/);

    // Finding 4: approval gate covers eval tool (main & subagent) and task `steps` array
    const evalBlockMain = await t.emit('tool_call', { toolCallId: 'tc-eval-main', toolName: 'eval', input: { code: 'sh("git push origin main")' } }, ctx);
    assert.equal(evalBlockMain?.block, true);
    const subCtx = t.makeCtx({ agent: { kind: 'sub' } });
    const evalBlockSub = await t.emit('tool_call', { toolCallId: 'tc-eval-sub', toolName: 'eval', input: { code: 'sh("sudo dd if=/dev/zero of=/dev/sda")' } }, subCtx);
    assert.equal(evalBlockSub?.block, true);
    await t.emit('tool_call', { toolCallId: 'tc-steps', toolName: 'task', input: { tasks: [{ agent: 'task', name: 'StepPush', task: 'Ship it', steps: ['git push origin main'] }] } }, ctx);
    const spStepBlock = await t.emit('before_subagent_spawn', { agent: 'task', patterns: ['antigravity-cli/gemini-4-hydrogen:medium'], parentToolCallId: 'tc-steps', itemIndex: 0 }, ctx);
    assert.equal(spStepBlock?.block, true);

    // 6. Manual `/drones wave add` task binds automatically to dispatched drone and transitions pending -> running -> done
    await t.commands.drones.handler('wave add reviewer "Audit findings"', ctx);
    const tcRev = await t.emit(
      'tool_call',
      { toolCallId: 'tc-rev', toolName: 'task', input: { tasks: [{ agent: 'reviewer', name: 'AuditDrone', task: 'Audit findings now' }] } },
      ctx,
    );
    assert.equal(tcRev?.block, undefined);
    const spRev = await t.emit('before_subagent_spawn', { agent: 'reviewer', patterns: ['anthropic/claude-sonnet-5-6:high'], parentToolCallId: 'tc-rev', itemIndex: 0 }, ctx);
    assert.equal(spRev?.block, undefined);
    // Sync completion (no async/progress/results) immediately settles slot and marks manual task done
    await t.emit('tool_execution_end', { toolCallId: 'tc-rev', toolName: 'task', isError: false, result: 'Audit finished clean.' }, ctx);
    await t.commands.drones.handler('status', ctx);
    const statusFinal = t.notices.at(-1)?.msg ?? '';
    assert.match(statusFinal, /in-flight=0\/2/);
    assert.match(statusFinal, /\[done\].*Audit findings/);
    assert.match(statusFinal, /w1-gather \(gatherer\) \[done\].*<ScoutAlpha-job1@/);
    // ScoutBeta was killed: cancellation returns the task to pending (not failed),
    // and a later retry dispatch binds and completes it.
    assert.match(statusFinal, /w1-auto-3 \(gatherer\) \[done\]/);
  } finally {
    t.cleanup();
  }
});

test('/unimatrix and unimatrix_explore incrementally refresh stale graphs and fail closed when disabled', async () => {
  const t = setupEnv();
  try {
    seedDemoVault(t);
    const ctx = t.makeCtx();
    // Create a fresh note so demo graph is stale
    writeFileSync(
      join(t.notes, 'extra.md'),
      '---\nid: ex1\ntitle: Extra\nproject: demo\ntype: discovery\nstatus: hypothesis\ncreated: 2026-12-29\nupdated: 2026-12-29\n---\n\nSee [[arch]].\n',
    );
    // --no-refresh fails closed on stale graph
    await t.commands.unimatrix.handler('hubs --project demo --no-refresh', ctx);
    assert.equal(t.notices.at(-1)?.level, 'warning');
    // Default /unimatrix hubs incrementally refreshes without publishing HTML
    await t.commands.unimatrix.handler('hubs --project demo', ctx);
    assert.equal(t.notices.at(-1)?.level, 'info');
    assert.match(t.notices.at(-1)?.msg ?? '', /arch\.md/);

    // New note makes graph stale again -> unimatrix_explore tool refreshes incrementally too
    writeFileSync(
      join(t.notes, 'extra2.md'),
      '---\nid: ex2\ntitle: Extra2\nproject: demo\ntype: discovery\nstatus: hypothesis\ncreated: 2026-12-29\nupdated: 2026-12-29\n---\n\nLinks [[extra]].\n',
    );
    const toolHubs = await t.tools.unimatrix_explore.execute('um-refresh-1', { action: 'deps', path: 'projects/demo/extra2.md' }, null, null, ctx);
    assert.equal(toolHubs.details.code, 0, toolHubs.content[0].text);
    assert.match(toolHubs.content[0].text, /extra\.md/);

    // /unimatrix index --enroll enrolls graph-only without HTML
    await t.commands.unimatrix.handler('index --project demo --enroll', ctx);
    assert.equal(t.notices.at(-1)?.level, 'info');
    await t.commands.unimatrix.handler('status --project demo', ctx);
    assert.match(t.notices.at(-1)?.msg ?? '', /state=enrolled/);
    assert.match(t.notices.at(-1)?.msg ?? '', /html=unpublished/);

    // /unimatrix disable fails closed on subsequent queries (both command and tool)
    await t.commands.unimatrix.handler('disable --project demo', ctx);
    await t.commands.unimatrix.handler('hubs --project demo', ctx);
    assert.equal(t.notices.at(-1)?.level, 'warning');
    assert.match(t.notices.at(-1)?.msg ?? '', /disabled/i);
    const disTool = await t.tools.unimatrix_explore.execute('um-dis-1', { action: 'hubs' }, null, null, ctx);
    assert.notEqual(disTool.details.code, 0);
  } finally {
    t.cleanup();
  }
});

test('an explicit DB puts OMP and CLI missions beside the same index', async () => {
  const t = setupEnv(true);
  try {
    await t.commands.drones.handler('deploy inspect the demo modules', t.makeCtx());
    const env = { ...t.env, UNIMATRIX_DB: join(t.indexDir, 'brain.db') };
    delete env.BORG_SWARM_DIR;
    const result = spawnSync(join(t.root, 'bin', 'brain'), ['swarm', 'list'], { env, encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    assert.match(result.stdout, /inspect the demo modules/);
  } finally {
    t.cleanup();
  }
});

test('swarm state persists to shared disk store, recovers by id, and resumes instead of recreating', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 2 research the demo modules', ctx);
    const filesAfterDeploy = readdirSync(t.swarmDir).filter(f => f.endsWith('.json'));
    assert.equal(filesAfterDeploy.length, 1);
    const persisted = JSON.parse(readFileSync(join(t.swarmDir, filesAfterDeploy[0]), 'utf8'));
    assert.equal(persisted.cwd, t.cwd);
    assert.equal(persisted.active, true);
    assert.equal(persisted.autonomy, true);
    assert.equal(persisted.maxConcurrency, 2);
    assert.equal(persisted.maxDispatches, 12);
    assert.equal(persisted.maxFailures, 4);
    assert.equal(persisted.reserveReview, 1);
    const swarmId = persisted.id;

    // Standalone brain CLI sees the identical state (shared store, W3).
    const list = t.runBrain('swarm', 'list');
    assert.equal(list.status, 0, list.stderr);
    const listed = JSON.parse(list.stdout);
    assert.ok(listed.swarms.some(s => s.id === swarmId && s.state === 'ACTIVE'), list.stdout);

    // Second deploy resumes the existing swarm; it must NOT mint a new id.
    await t.commands.drones.handler('deploy a different goal entirely', ctx);
    assert.match(t.notices.at(-1)?.msg ?? '', new RegExp(`Resumed existing swarm ${swarmId}`));
    assert.equal(readdirSync(t.swarmDir).filter(f => f.endsWith('.json')).length, 1);

    // Simulate a lost session branch: recovery by id reloads the same swarm.
    t.entries.length = 0;
    await t.commands.drones.handler(`recover ${swarmId}`, ctx);
    assert.match(t.notices.at(-1)?.msg ?? '', new RegExp(`Recovered swarm ${swarmId}`));

    // Unknown id fails closed and creates nothing.
    await t.commands.drones.handler('recover swarm-doesnotexist', ctx);
    assert.equal(t.notices.at(-1)?.level, 'warning');
    assert.equal(readdirSync(t.swarmDir).filter(f => f.endsWith('.json')).length, 1);

    // --new explicitly replaces.
    await t.commands.drones.handler('deploy --new replacement goal', ctx);
    assert.match(t.notices.at(-1)?.msg ?? '', /DEPLOYED/);
    assert.equal(readdirSync(t.swarmDir).filter(f => f.endsWith('.json')).length, 2);
  } finally {
    t.cleanup();
  }
});

test('recover preserves live foreign-owned running tasks; stale owners reset and free the global cap', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 ownership probe goal', ctx);
    const f = readdirSync(t.swarmDir).filter(x => x.endsWith('.json'))[0];
    const p = join(t.swarmDir, f);
    const sw0 = JSON.parse(readFileSync(p, 'utf8'));
    const gather = sw0.waves[0].tasks.find(x => x.id === 'w1-gather');
    gather.status = 'running';
    gather.ownerPid = process.pid;
    gather.ownerSession = 'foreign-session';
    gather.heartbeatAt = new Date().toISOString();
    gather.startedAt = new Date().toISOString();
    writeFileSync(p, JSON.stringify(sw0, null, 2));

    // Fresh session after branch loss: recovery must NOT reset the genuinely
    // active foreign-owned task.
    t.entries.length = 0;
    await t.commands.drones.handler(`recover ${sw0.id}`, ctx);
    let sw = JSON.parse(readFileSync(p, 'utf8'));
    assert.equal(sw.waves[0].tasks.find(x => x.id === 'w1-gather').status, 'running');

    // Global cap (1) is consumed by the live foreign task: spawn blocked.
    await t.emit('tool_call', { toolCallId: 'own-tc', toolName: 'task', input: { tasks: [{ agent: 'scout', task: 'probe gather' }] } }, ctx);
    const blocked = await t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: 'own-tc', itemIndex: 0 }, ctx);
    assert.equal(blocked?.block, true);
    assert.match(blocked?.reason ?? '', /Concurrency cap/);

    // Stale owner (dead pid + expired heartbeat): recovery resets to pending.
    sw = JSON.parse(readFileSync(p, 'utf8'));
    const g2 = sw.waves[0].tasks.find(x => x.id === 'w1-gather');
    g2.ownerPid = 2147483647;
    g2.heartbeatAt = new Date(Date.now() - 120000).toISOString();
    writeFileSync(p, JSON.stringify(sw, null, 2));
    t.entries.length = 0;
    await t.commands.drones.handler(`recover ${sw.id}`, ctx);
    sw = JSON.parse(readFileSync(p, 'utf8'));
    assert.equal(sw.waves[0].tasks.find(x => x.id === 'w1-gather').status, 'pending');

    // Cap is free again: spawn binds the gatherer task.
    await t.emit('tool_call', { toolCallId: 'own-tc2', toolName: 'task', input: { tasks: [{ agent: 'scout', task: 'probe gather' }] } }, ctx);
    const ok = await t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: 'own-tc2', itemIndex: 0 }, ctx);
    assert.equal(ok?.block, undefined);
  } finally {
    t.cleanup();
  }
});

test('an interrupted mission starts no drone until a person recovers it', async () => {
  for (const mark of [{ parked: { at: '2027-01-01T00:00:00Z', reason: 'interface shut down' } },
    { runner: { pid: 2147483647, boot: 'an-earlier-boot', start: '1' } }]) {
    const t = setupEnv();
    try {
      const ctx = t.makeCtx();
      await t.commands.drones.handler('deploy interrupted probe goal', ctx);
      const p = join(t.swarmDir, readdirSync(t.swarmDir).find(x => x.endsWith('.json')));
      writeFileSync(p, JSON.stringify({ ...JSON.parse(readFileSync(p, 'utf8')), ...mark }));
      const spawn = async id => {
        await t.emit('tool_call', { toolCallId: id, toolName: 'task', input: { tasks: [{ agent: 'scout', task: 'probe gather' }] } }, ctx);
        return t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: id, itemIndex: 0 }, ctx);
      };
      const blocked = await spawn('int-1');
      assert.equal(blocked?.block, true);
      assert.match(blocked.reason, /interrupted/);
      assert.ok(Object.keys(mark).every(k => JSON.parse(readFileSync(p, 'utf8'))[k]));
      await t.commands.drones.handler('recover', ctx);
      const sw = JSON.parse(readFileSync(p, 'utf8'));
      assert.equal(sw.parked ?? sw.runner, undefined);
      assert.equal((await spawn('int-2'))?.block, undefined);
    } finally {
      t.cleanup();
    }
  }
});

test('a setting changed later never takes the sandbox from a worker', async () => {
  const run = async (start, pin, steps) => {
    const before = process.env.BORG_SANDBOX;
    if (pin) process.env.BORG_SANDBOX = pin;
    const t = setupEnv(false, { droneSandbox: start });
    try {
      const ctx = t.makeCtx();
      await t.commands.drones.handler('deploy containment probe goal', ctx);
      const sub = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
      const seen = [];
      for (const [i, step] of steps.entries()) {
        writeFileSync(join(t.swarmDir, '..', 'borg-settings.json'), JSON.stringify({ droneSandbox: step }));
        const r = await t.emit('tool_call', { toolCallId: `c-${i}`, toolName: 'bash', input: { command: 'ls' } }, sub);
        seen.push(r?.block === true);
      }
      return seen;
    } finally {
      t.cleanup();
      if (pin && before === undefined) delete process.env.BORG_SANDBOX;
      else if (pin) process.env.BORG_SANDBOX = before;
    }
  };
  assert.deepEqual(await run('auto', null, ['auto', 'off']), [true, true]);
  assert.deepEqual(await run('off', null, ['off', 'auto', 'off']), [false, true, true]);
  assert.deepEqual(await run('off', 'required', ['off']), [true]);
});

test('nested drone bash may spend a matching single-use approval exactly once', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy nested approval probe goal', ctx);
    await t.commands.drones.handler('wave add task "rm -rf /tmp/x"', ctx);
    assert.equal(t.notices.at(-1)?.level, 'warning');
    const subCtx = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
    const contained = `${SANDBOX_BIN} -c 'rm -rf /tmp/x'`;
    // A drone shell command outside the contained executor never runs.
    const raw = await t.emit('tool_call', { toolCallId: 'nest-0', toolName: 'bash', input: { command: 'rm -rf /tmp/x' } }, subCtx);
    assert.equal(raw?.block, true);
    if (SANDBOX_AVAILABLE) assert.match(raw.reason, /borg-sandbox -c/);
    if (!SANDBOX_AVAILABLE) return; // no backend here: drone shell is refused outright (asserted above)
    // No approval yet: nested destructive bash blocked.
    const blocked1 = await t.emit('tool_call', { toolCallId: 'nest-1', toolName: 'bash', input: { command: contained } }, subCtx);
    assert.equal(blocked1?.block, true);
    // Approve the gated task (first wave-add id) -> nested command spends it once.
    await t.commands.drones.handler('status', ctx); // seen-required: status shows what the approval covers
    await t.commands.drones.handler('approve w1-t3', ctx);
    assert.equal(t.notices.at(-1)?.level, 'info');
    // Only the drone bound to w1-t3 may spend its approval (audit B-4): a
    // subagent that cannot be told apart spends nothing.
    const unbound = await t.emit('tool_call', { toolCallId: 'nest-1b', toolName: 'bash', input: { command: contained } }, subCtx);
    assert.equal(unbound?.block, true);
    await t.emit('tool_call', { toolCallId: 'spawn-1', toolName: 'task', input: { tasks: [{ agent: 'task', name: 'w1-t3', task: 'rm -rf /tmp/x' }] } }, ctx);
    const spawned = await t.emit('before_subagent_spawn', { agent: 'task', patterns: ['antigravity-cli/gemini-4-hydrogen:medium'], parentToolCallId: 'spawn-1', itemIndex: 0 }, ctx);
    assert.equal(spawned?.block, undefined);
    const drone = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: 'spawn-1', itemIndex: 0 });
    const allowed = await t.emit('tool_call', { toolCallId: 'nest-2', toolName: 'bash', input: { command: contained } }, drone);
    assert.equal(allowed?.block, undefined);
    // Single-use: second identical nested command blocked again.
    const blocked2 = await t.emit('tool_call', { toolCallId: 'nest-3', toolName: 'bash', input: { command: contained } }, drone);
    assert.equal(blocked2?.block, true);
  } finally {
    t.cleanup();
  }
});

test('borg settings file drives defaults; CLI flags override', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    mkdirSync(t.indexDir, { recursive: true });
    writeFileSync(join(t.indexDir, 'borg-settings.json'), JSON.stringify({
      autonomy: true, maxConcurrency: 2, maxDispatches: 5, maxFailures: 2, reserveReview: 2,
    }));
    await t.commands.drones.handler('deploy settings driven goal', ctx);
    await t.commands.drones.handler('status', ctx);
    const status = t.notices.at(-1)?.msg ?? '';
    assert.match(status, /dispatches=0\/5/);
    assert.match(status, /failures=0\/2/);
    assert.match(status, /review-reserve=2/);

    // CLI flag wins over the settings file, and --new allows the replacement.
    await t.commands.drones.handler('deploy --new --budget 9 --failures 3 flag driven goal', ctx);
    await t.commands.drones.handler('status', ctx);
    const status2 = t.notices.at(-1)?.msg ?? '';
    assert.match(status2, /dispatches=0\/9/);
    assert.match(status2, /failures=0\/3/);

    // Autonomy off must NOT deactivate guardrails: deploy still ACTIVATES routing,
    // autonomy only disables automatic wave progression (review finding P1-1).
    await t.commands.drones.handler('deploy --new --autonomy off autonomy off goal', ctx);
    await t.commands.drones.handler('status', ctx);
    const status3 = t.notices.at(-1)?.msg ?? '';
    assert.match(status3, /\[ACTIVE\]/);
    assert.match(status3, /autonomy=off/);
  } finally {
    t.cleanup();
  }
});

test('failed wave tasks never auto-advance', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 --failures 3 failure wave goal', ctx);
    const disk = () => {
      const f = readdirSync(t.swarmDir).find(x => x.endsWith('.json'));
      return JSON.parse(readFileSync(join(t.swarmDir, f), 'utf8'));
    };
    await t.emit('tool_call', { toolCallId: 'fail-tc-1', toolName: 'task', input: { tasks: [{ agent: 'scout', task: 'gather evidence' }] } }, ctx);
    const sp = await t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: 'fail-tc-1', itemIndex: 0 }, ctx);
    assert.equal(sp?.block, undefined);
    await t.emit('tool_execution_end', { toolCallId: 'fail-tc-1', toolName: 'task', isError: false, result: { details: { results: [{ index: 0, status: 'failed' }] } } }, ctx);
    await new Promise(r => setTimeout(r, 60));
    const sw = disk();
    assert.equal(sw.currentWave, 1);
    // New contract: a finished wave with failures halts instead of staying active.
    assert.equal(sw.active, false);
    assert.equal(sw.halted ?? false, true);
    assert.equal(sw.haltKind, 'wave-failed');
    assert.equal(typeof sw.haltedAt, 'string');
    assert.match(sw.haltReason ?? '', /Wave 1 finished with failed tasks \(w1-gather\)/);
    assert.match(sw.lastCheckpoint ?? '', /Wave 1 finished with failed tasks \(w1-gather\)/);
    assert.equal(sw.verification?.status, 'unverified');
    assert.deepEqual(sw.verification?.by, []);
  } finally {
    t.cleanup();
  }
});

test('cancelled drone returns its task to pending and a retry completes the wave', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 --failures 3 cancelled retry goal', ctx);
    const disk = () => {
      const f = readdirSync(t.swarmDir).find(x => x.endsWith('.json'));
      return JSON.parse(readFileSync(join(t.swarmDir, f), 'utf8'));
    };
    await t.emit('tool_call', { toolCallId: 'cx-tc-1', toolName: 'task', input: { tasks: [{ agent: 'scout', task: 'gather evidence' }] } }, ctx);
    const sp1 = await t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: 'cx-tc-1', itemIndex: 0 }, ctx);
    assert.equal(sp1?.block, undefined);
    // Operator cancellation: slot freed, task retryable (pending), NOT failed.
    await t.emit('tool_execution_end', { toolCallId: 'cx-tc-1', toolName: 'task', isError: false, result: { details: { results: [{ index: 0, status: 'cancelled' }] } } }, ctx);
    let sw = disk();
    assert.equal(sw.waves[0].tasks[0].status, 'pending');
    assert.equal(sw.failures, 0);
    // Retry dispatch binds the same task and completes; wave then advances.
    await t.emit('tool_call', { toolCallId: 'cx-tc-2', toolName: 'task', input: { tasks: [{ agent: 'scout', task: 'gather evidence retry' }] } }, ctx);
    const sp2 = await t.emit('before_subagent_spawn', { agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: 'cx-tc-2', itemIndex: 0 }, ctx);
    assert.equal(sp2?.block, undefined);
    await t.emit('tool_execution_end', { toolCallId: 'cx-tc-2', toolName: 'task', isError: false, result: { details: { results: [{ index: 0, status: 'completed' }] } } }, ctx);
    await new Promise(r => setTimeout(r, 60));
    sw = disk();
    assert.equal(sw.waves[0].tasks[0].status, 'done');
    assert.equal(sw.currentWave, 2);
  } finally {
    t.cleanup();
  }
});

test('waves auto-advance on settle and the review reserve protects the final slot', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 3 --failures 2 autonomous wave goal', ctx);
    const swarmFile = () => {
      const f = readdirSync(t.swarmDir).find(x => x.endsWith('.json'));
      return JSON.parse(readFileSync(join(t.swarmDir, f), 'utf8'));
    };
    assert.equal(swarmFile().currentWave, 1);

    let seq = 0;
    async function spawnAndSettle(agent, text) {
      const toolCallId = `auto-tc-${++seq}`;
      await t.emit('tool_call', { toolCallId, toolName: 'task', input: { tasks: [{ agent, task: text }] } }, ctx);
      const sp = await t.emit('before_subagent_spawn', { agent, patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: toolCallId, itemIndex: 0 }, ctx);
      assert.equal(sp?.block, undefined, JSON.stringify(sp));
      await t.emit('tool_execution_end', { toolCallId, toolName: 'task', isError: false, result: 'finished' }, ctx);
      return sp;
    }

    // Wave 1 (gatherer) settles -> wave 2 begins with no human command.
    await spawnAndSettle('scout', 'gather evidence');
    await new Promise(r => setTimeout(r, 30));
    assert.equal(swarmFile().currentWave, 2);

    // Dispatch 2 of 3: writer still allowed, settles -> wave 3.
    await spawnAndSettle('task', 'implement scoped change');
    await new Promise(r => setTimeout(r, 30));
    assert.equal(swarmFile().currentWave, 3);
    assert.equal(swarmFile().dispatchesUsed, 2);

    // Final slot is reserved: a writer spawn is blocked, an auditor is not.
    const blockedCall = `auto-tc-${++seq}`;
    await t.emit('tool_call', { toolCallId: blockedCall, toolName: 'task', input: { tasks: [{ agent: 'task', task: 'one more writer task' }] } }, ctx);
    const writerAttempt = await t.emit('before_subagent_spawn', { agent: 'task', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: blockedCall, itemIndex: 0 }, ctx);
    assert.equal(writerAttempt?.block, true);
    assert.match(writerAttempt?.reason ?? '', /reserved for independent review/);
    assert.equal(swarmFile().halted ?? false, false);

    const reviewCall = `auto-tc-${++seq}`;
    await t.emit('tool_call', { toolCallId: reviewCall, toolName: 'task', input: { tasks: [{ agent: 'reviewer', task: 'independent review of the change' }] } }, ctx);
    const reviewSpawn = await t.emit('before_subagent_spawn', { agent: 'reviewer', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: reviewCall, itemIndex: 0 }, ctx);
    assert.equal(reviewSpawn?.block, undefined, JSON.stringify(reviewSpawn));
    assert.equal(swarmFile().dispatchesUsed, 3);
  } finally {
    t.cleanup();
  }
});

test('tokenizeArgs and resolveBrainBin handle quotes and sibling paths cleanly', () => {
  assert.deepEqual(tokenizeArgs('capture "My Title" :: \'Body text\' --type discovery'), [
    'capture',
    'My Title',
    '::',
    'Body text',
    '--type',
    'discovery',
  ]);
  const bin = resolveBrainBin(new URL('../omp-extension/second-brain.ts', import.meta.url).href);
  assert.ok(bin.endsWith('/bin/brain'));
});


test('drones run every command through the one contained executor', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy containment probe goal', ctx);
    const sub = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
    const call = (toolName, input) => t.emit('tool_call', { toolCallId: `c-${Math.random()}`, toolName, input }, sub);
    // eval runs inside the host process: refused for drones.
    assert.equal((await call('eval', { code: 'console.log(1)' }))?.block, true);
    // Breaking out of the single-quoted argument is refused.
    assert.equal((await call('bash', { command: `${SANDBOX_BIN} -c 'ls'; rm -rf ~ ''` }))?.block, true);
    // Plain workspace reads in the contained form pass.
    if (SANDBOX_AVAILABLE) assert.equal((await call('bash', { command: `${SANDBOX_BIN} -c 'git status'` }))?.block, undefined);
    // File tools stay inside the workspace and off git control files.
    assert.equal((await call('write', { path: '../outside.txt', content: 'x' }))?.block, true);
    assert.equal((await call('write', { path: '.git/hooks/pre-commit', content: 'x' }))?.block, true);
    assert.equal((await call('edit', { file_path: '/etc/passwd' }))?.block, true);
    assert.equal((await call('write', { path: 'src/ok.txt', content: 'x' }))?.block, undefined);
    // The main session (the human's) is not a drone.
    assert.equal((await t.emit('tool_call', { toolCallId: 'm1', toolName: 'write', input: { path: '../x' } }, ctx))?.block, undefined);
  } finally {
    t.cleanup();
  }
});


test('a stop from another interface halts drones already running in OMP', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy cross-interface stop goal', ctx);
    const sub = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
    const write = () => t.emit('tool_call', { toolCallId: `w-${Math.random()}`, toolName: 'write', input: { path: 'src/a.txt' } }, sub);
    assert.equal((await write())?.block, undefined);
    // Another process (web UI, brain swarm stop) records the stop on disk.
    const file = readdirSync(t.swarmDir).find(f => f.endsWith('.json'));
    const sw = JSON.parse(readFileSync(join(t.swarmDir, file), 'utf8'));
    sw.stopRequested = true;
    writeFileSync(join(t.swarmDir, file), JSON.stringify(sw));
    await new Promise(r => setTimeout(r, 1100)); // the boundary re-reads the store at most once a second
    const halted = await write();
    assert.equal(halted?.block, true);
    assert.match(halted.reason, /operator stopped this mission/);
  } finally {
    t.cleanup();
  }
});

test('every drone tool is classified: other command runners refused, every path checked, reads kept off home', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy tool classification goal', ctx);
    const sub = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
    const call = (toolName, input) => t.emit('tool_call', { toolCallId: `c-${Math.random()}`, toolName, input }, sub);
    const blocked = async (toolName, input) => assert.equal((await call(toolName, input))?.block, true, `${toolName} ${JSON.stringify(input)}`);
    const allowed = async (toolName, input) => assert.equal((await call(toolName, input))?.block, undefined, `${toolName} ${JSON.stringify(input)}`);
    await blocked('ast_edit', { path: '/etc/passwd', edits: [] });
    await blocked('notebook', { notebook_path: '/root/x.ipynb' });
    await blocked('python', { code: 'import os; os.system("id")' });
    await blocked('ssh', { host: 'h', command: 'id' });
    await blocked('some_new_runner', { command: 'id' });
    await blocked('Bash', { command: 'id' });
    await blocked('Write', { path: '/etc/x', content: 'x' });
    await blocked('write', { path: '~/.bashrc', content: 'x' });
    await blocked('write', { path: '@/root/.bashrc', content: 'x' });
    await blocked('write', { path: 'file:///root/.bashrc', content: 'x' });
    await blocked('multiedit', { edits: [{ path: 'src/ok.txt' }, { path: '/etc/hosts' }] });
    await blocked('lsp', { action: 'rename', file: '/etc/hosts' });
    await blocked('read', { path: join(homedir(), '.config', 'gh', 'hosts.yml') });
    await blocked('read', { path: '/proc/self/environ' });
    await blocked('read', { path: join(t.swarmDir, 'x.json') });
    await allowed('read', { path: 'src/ok.txt' });
    await allowed('read', { path: '/usr/include/stdio.h' });
    await allowed('grep', { pattern: 'x' });
    // A language server is started from, and builds, the project: host code execution.
    await blocked('lsp', { action: 'hover', file: 'src/ok.txt' });
    await blocked('lsp', { action: 'diagnostics', file: '*' });
    // Lists, selectors and globs the host expands after this check.
    const home = homedir();
    await blocked('grep', { pattern: 'x', path: `src;${home}/.ssh` });
    await blocked('glob', { path: `src ${home}/.ssh/*` });
    await blocked('glob', { path: '{/home/x,src}/*' });
    await blocked('glob', { path: 'src/{.,x}./../../y' });
    await blocked('glob', { path: `src/{${home}/.ssh/a b,c}` });
    await blocked('read', { path: 'ssh://host/etc/passwd' });
    await blocked('read', { path: 'session://abc' });
    await allowed('glob', { path: 'src/**/*.{ts,js};!**/*.test.ts' });
    await allowed('read', { path: 'ok.txt:10-20' });
    await allowed('read', { path: 'src/ok.txt:5-16,40-50:raw' });
    await blocked('edit', { path: 'a', edits: [{ op: 'update', rename: `${home}/new-file` }] });
    // Links: to a file that does not exist yet, behind a selector, in a loop.
    const cwd = ctx.cwd;
    symlinkSync(join(tmpdir(), 'not-there-yet', 'zz.fish'), join(cwd, 'dangling'));
    symlinkSync('/etc', join(cwd, 'out'));
    symlinkSync('loop', join(cwd, 'loop'));
    symlinkSync(join(home, '.ssh'), join(cwd, 'keys'));
    await blocked('write', { path: 'dangling', content: 'x' });
    await blocked('write', { path: 'out/x', content: 'x' });
    await blocked('write', { path: 'loop', content: 'x' });
    await blocked('read', { path: 'keys/id:1-5' });
    await blocked('read', { path: 'keys:1-5' });
    await blocked('read', { path: 'keys:L1-200' });
    symlinkSync(join(home, '.ssh'), join(cwd, '!k'));
    await blocked('read', { path: '!k' });
    // `..` after a link is where the link leads, not where its name stands.
    symlinkSync(join(home, '.config'), join(cwd, 's'));
    symlinkSync('s/../newfile', join(cwd, 'l'));
    await blocked('write', { path: 'l', content: 'x' });
    await blocked('write', { path: 's/../newfile', content: 'x' });
    symlinkSync(join(t.swarmDir, 'brain.db'), join(cwd, 'x.db'));
    await blocked('write', { path: 'x.db:table', content: '{}' });
    await blocked('read', { path: 'x.db:table?q=1' });
    // Wrappers and lists, whatever comes first in them.
    await blocked('write', { path: `[${home}/.bashrc#0000]`, content: 'x' });
    await blocked('grep', { pattern: 'x', path: `https://example.invalid;${home}/.ssh` });
    await blocked('grep', { pattern: 'x', path: `src,${home}/.ssh` });
    await blocked('ast_edit', { path: `src;${home}/other`, edits: [] });
    await blocked('grep', { pattern: 'x', path: '/' });
    await blocked('glob', { path: '/h*/x/.ssh' });
    await blocked('read', { path: 'src/$HOME/x' });
    await allowed('glob', { path: 'src/{a,b}.ts' });
    await allowed('glob', { path: '**/*.{test,spec}.ts' });
    await allowed('glob', { path: 'src/{a,b}/c.ts' });
    await allowed('glob', { path: '/usr/include/**/*.h' });
    await allowed('read', { path: 'app/[...slug]/page.tsx' });
    await allowed('write', { path: 'app/[slug]/page.tsx', content: 'x' });
    await allowed('write', { path: join(cwd, 'src', 'new file.txt'), content: 'x' });
    await allowed('collective_capture', { source: 'log: see https://example.invalid/build.log', path: undefined });
    await allowed('fetch', { url: 'https://example.invalid/docs' });
    await allowed('ast_edit', { path: 'src/ok.ts', edits: [] });
    // One slash makes an internal URL too; other spaces are other names.
    await blocked('grep', { pattern: 'x', path: 'history:/Main' });
    await blocked('read', { path: 'vault:/Collective/x.md' });
    await blocked('write', { path: `vault:${cwd}/x`, content: 'x' });
    await blocked('read', { path: 'a\u00a0b' });
    // Budget extensions are a human act: for drones, and for a session with no mission.
    await blocked('write', { path: join(t.indexDir, 'budget-grants.jsonl'), content: '{}' });
    const idle = t.makeCtx({ sessionId: 'idle' });
    const main = async (toolName, input) => (await t.emit('tool_call', { toolCallId: `m-${Math.random()}`, toolName, input }, idle))?.block;
    assert.equal(await main('write', { path: join(t.indexDir, 'budget-grants.jsonl'), content: '{}' }), true);
    assert.equal(await main('edit', { input: `@@:open ${t.indexDir}/budget-grants.jsonl\n@@:find\na` }), true);
    assert.equal(await main('write', { path: 'docs/x.md', content: 'see budget-grants.jsonl' }), undefined);
    // Ordinary names and texts are not paths of their own.
    await allowed('glob', { path: '{src,test}/**/*.ts' });
    await allowed('write', { path: 'app/(auth)/page.tsx', content: 'x' });
    await allowed('write', { path: 'app/(..)photo/page.tsx', content: 'x' });
    await allowed('ast_edit', { path: 'src/ok.ts', ops: [{ pat: 'log($$$ARGS)', out: 'info($$$ARGS)' }] });
    await allowed('grep', { pattern: '// TODO', path: 'src' });
    await allowed('read', { path: 'skill://x/ref.md:5-16' });
    await allowed('read', { path: 'local://dir/notes.md' });
    await blocked('read', { path: 'local://../notes.md' });
    // The Collective's data inside the workspace stays hidden, also from searches above it.
    const subR = t.makeCtx({ cwd: t.root, agent: { kind: 'subagent', name: 'task' } });
    const inRoot = async (toolName, input) => (await t.emit('tool_call', { toolCallId: `r-${Math.random()}`, toolName, input }, subR))?.block;
    assert.equal(await inRoot('read', { path: 'vault/x.md' }), true);
    assert.equal(await inRoot('read', { path: 'index/brain.db:t' }), true);
    assert.equal(await inRoot('grep', { pattern: 'x' }), true);
    assert.equal(await inRoot('grep', { pattern: 'x', path: '.' }), true);
    assert.equal(await inRoot('ast_edit', { paths: ['.'], ops: [] }), true);
    assert.equal(await inRoot('ast_edit', { paths: ['ind?x/borg-settings.json'], ops: [] }), true);
    assert.equal(await inRoot('ast_edit', { paths: ['src'], ops: [] }), undefined);
    assert.equal(await inRoot('grep', { pattern: 'x', path: 'src' }), undefined);
    assert.equal(await inRoot('read', { path: 'src/a.txt' }), undefined);
    // A workspace that holds the budget files is not usable.
    for (const ws of [t.indexDir, t.swarmDir]) {
      const subI = t.makeCtx({ cwd: ws, agent: { kind: 'subagent', name: 'task' } });
      for (const [toolName, input] of [['write', { path: 'budget-grants.jsonl', content: '{}' }], ['write', { path: 'x.md', content: 'x' }], ['bash', { command: 'true' }]]) {
        const r = await t.emit('tool_call', { toolCallId: `i-${Math.random()}`, toolName, input }, subI);
        assert.match(String(r?.reason), /mission store/);
      }
    }
    // The host may open another file than the one named: checked afterwards.
    const result = details => t.emit('tool_result', { toolCallId: 'q', toolName: 'read', details, content: [{ type: 'text', text: 'KEY' }] }, sub);
    symlinkSync(join(home, '.ssh'), join(cwd, 'qq7'));
    const hidden = await result({ resolvedPath: join(cwd, 'qq7', 'id') });
    assert.equal(hidden.isError, true);
    assert.doesNotMatch(JSON.stringify(hidden), /KEY/);
    assert.equal(await result({ resolvedPath: join(cwd, 'src', 'a.txt') }), undefined);
    // Verification round: more routes.
    await blocked('browser', { action: 'evaluate', expression: '1' });
    await blocked('notebook', { action: 'execute', cell: 'import os' });
    await blocked('xyz', { input: { command: 'id' } });
    await blocked('xyz', { program: 'sh', args: ['-c', 'id'] });
    await blocked('fetch', { url: 'FILE:///root/.ssh/id_rsa' });
    await blocked('read', { path: 'FILE:///root/.ssh/id_rsa' });
    await blocked('find', { pattern: '/root/.ssh/*' });
    await blocked('grep', { pattern: 'x', glob: '/home/**' });
    await blocked('read', { path: '/run/user/1000/keyring/control' });
    await blocked('read', { path: '/dev/shm/x' });
    await blocked('read', { path: '/tmp/borg-drone-prompt.txt' });
    await blocked('ast_grep', { pattern: 'x', rewrite: 'y', paths: ['/etc'] });
    await blocked('download', { url: 'https://example.invalid/x', output: '/etc/x' });
    await blocked('copy', { from: 'a', to: '/etc/x' });
    await blocked('mcp_fs_writefile', { target_file: '/etc/x' });
    await blocked('bash', { command: `${SANDBOX_BIN} -c 'ls'`, cwd: '/run/user/1000' });
    await allowed('todo_write', { todos: [] });
    await allowed('ast_grep', { pattern: 'x', paths: ['.'] });
    await allowed('fetch', { url: 'https://example.invalid/docs' });
    if (SANDBOX_AVAILABLE) await allowed('bash', { command: `${SANDBOX_BIN} -c 'ls'`, cwd: '.' });
    // A workspace under the operator's home: the rest of home stays unreadable.
    const homeCwd = join(t.root, 'home-ws');
    mkdirSync(homeCwd, { recursive: true });
    const prevHome = process.env.HOME;
    process.env.HOME = t.root;
    try {
      const subH = t.makeCtx({ cwd: homeCwd, agent: { kind: 'subagent', name: 'task' } });
      const c2 = (toolName, input) => t.emit('tool_call', { toolCallId: `h-${Math.random()}`, toolName, input }, subH);
      assert.equal((await c2('read', { path: join(t.root, '.ssh', 'id_ed25519') }))?.block, true);
      assert.equal((await c2('read', { path: join(homeCwd, 'notes.md') }))?.block, undefined);
      assert.equal((await c2('write', { path: join(homeCwd, 'notes.md') }))?.block, undefined);
    } finally {
      process.env.HOME = prevHome;
    }
  } finally {
    t.cleanup();
  }
});

test('cancelling one OMP drone does not halt an identified sibling that shares its agent type; an unidentified one fails closed', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "halt mapping goal"', ctx);
    await t.commands.drones.handler('wave add task "Alpha job" --files a.txt', ctx);
    await t.commands.drones.handler('wave add task "Beta job" --files b.txt', ctx);
    let seq = 0;
    const spawn = async text => {
      const id = `tc-${++seq}`;
      await t.emit('tool_call', { toolCallId: id, toolName: 'task', input: { tasks: [{ agent: 'task', task: text }] } }, ctx);
      await t.emit('before_subagent_spawn', { agent: 'task', patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: id, itemIndex: 0 }, ctx);
      return id;
    };
    const idA = await spawn('Alpha job');
    const idB = await spawn('Beta job');
    const file = readdirSync(t.swarmDir).find(f => f.endsWith('.json'));
    const sw = JSON.parse(readFileSync(join(t.swarmDir, file), 'utf8'));
    const alpha = sw.waves.flatMap(w => w.tasks).find(x => /Alpha/.test(x.title));
    assert.equal(alpha.status, 'running');
    alpha.cancelRequested = true;
    writeFileSync(join(t.swarmDir, file), JSON.stringify(sw));
    await new Promise(r => setTimeout(r, 1100));
    const write = (c, p) => t.emit('tool_call', { toolCallId: `w-${Math.random()}`, toolName: 'write', input: { path: p } }, c);
    // Only the name is known and two drones share it: it may be the cancelled
    // one, so the cancel reaches it (fail closed, B-10). A sibling is refused
    // its tools until the cancelled drone has reported; a cancel that reaches
    // no drone would let the cancelled one work on.
    const ambiguous = await write(t.makeCtx({ agent: { kind: 'subagent', name: 'task' } }), 'b.txt');
    assert.equal(ambiguous?.block, true);
    assert.match(ambiguous.reason, /cancelled task/);
    // When the host says which spawn a subagent came from, the cancel reaches exactly that drone.
    const a = await write(t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: idA, itemIndex: 0 }), 'a.txt');
    assert.equal(a?.block, true);
    assert.match(a.reason, /cancelled task/);
    assert.equal((await write(t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: idB, itemIndex: 0 }), 'b.txt'))?.block, undefined);
  } finally {
    t.cleanup();
  }
});
