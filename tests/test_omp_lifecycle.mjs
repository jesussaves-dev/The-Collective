// Drone slot / session / store lifecycle of the OMP extension (findings B-2,
// B-3, B-6, B-7, B-8, B-9 of the independent audit). Host tests: OMP is
// stubbed; the events are the ones second-brain.ts and drones.ts listen to.
import assert from 'node:assert/strict';
import { test, mock } from 'node:test';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync, readFileSync, readdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import register from '../omp-extension/second-brain.ts';
import { hydrateSwarm, mergeMonotonicFacts } from '../omp-extension/borg/drones.ts';

process.env.BORG_HEARTBEAT_MS = '250';
process.env.BORG_TASK_TTL_MS = '500';

function setupEnv() {
  const root = mkdtempSync(join(tmpdir(), 'collective-lifecycle-'));
  const cwd = join(root, 'workspace', 'demo');
  mkdirSync(cwd, { recursive: true });
  const swarmDir = join(root, 'index', 'swarms');
  process.env.BORG_SWARM_DIR = swarmDir;
  const events = {};
  const commands = {};
  const entries = [];
  const notices = [];
  const pi = {
    setLabel() {},
    registerTool() {},
    on(name, fn) { (events[name] ??= []).push(fn); },
    registerCommand(name, def) { commands[name] = def; },
    appendEntry(customType, data) { entries.push({ type: 'custom', customType, data }); },
    async exec() { return { stdout: '', stderr: '', code: 1 }; },
  };
  register(pi);
  const ctxFor = (id = 'sess-A', branch) => ({
    cwd,
    model: { provider: 'antigravity-cli', id: 'gemini-4-neon' },
    sessionManager: { getBranch: () => branch ?? entries, getSessionId: () => id, getEntries: () => entries },
    ui: { notify(msg, level = 'info') { notices.push({ msg, level }); } },
  });
  const sub = (extra = {}) => ({ ...ctxFor('sub'), agent: { kind: 'subagent', name: 'task' }, ...extra });
  const emit = async (name, event, ctx) => {
    let last;
    for (const fn of events[name] ?? []) {
      const r = await fn(event, ctx);
      if (r !== undefined) last = r;
    }
    return last;
  };
  const file = () => join(swarmDir, readdirSync(swarmDir).find(n => n.endsWith('.json')));
  const disk = () => JSON.parse(readFileSync(file(), 'utf8'));
  const writeDisk = sw => writeFileSync(file(), JSON.stringify(sw, null, 2));
  const spawn = async (ctx, tc, agent = 'scout') => {
    await emit('tool_call', { toolCallId: tc, toolName: 'task', input: { tasks: [{ agent, name: tc, task: `work ${tc}` }] } }, ctx);
    return emit('before_subagent_spawn', { agent, patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: tc, itemIndex: 0 }, ctx);
  };
  const running = () => disk().waves.flatMap(w => w.tasks).filter(x => x.status === 'running');
  return {
    root, cwd, swarmDir, entries, notices, commands, ctxFor, sub, emit, disk, writeDisk, spawn, running,
    cleanup: () => rmSync(root, { recursive: true, force: true }),
  };
}

const sleep = ms => new Promise(r => setTimeout(r, ms));
const rmSsh = id => ({ toolCallId: id, toolName: 'bash', input: { command: 'rm -rf ~/.ssh' } });

test('B-2: a result that carries the host job id with its completion settles the task for good', async () => {
  const t = setupEnv();
  try {
    const ctx = t.ctxFor();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 1 "stale settle"', ctx);
    assert.equal((await t.spawn(ctx, 'tc-1'))?.block, undefined);
    const [task] = t.running();
    assert.ok(task);
    await t.emit('tool_execution_end', { toolCallId: 'tc-1', toolName: 'task', isError: false,
      result: { details: { results: [{ index: 0, id: 'job-1', status: 'completed', output: 'OUTCOME: ANSWERED done' }] } } }, ctx);
    const settled = () => t.disk().waves.flatMap(w => w.tasks).find(x => x.id === task.id);
    assert.equal(settled().status, 'done');
    await sleep(1200); // past the TTL: no heartbeat may bring it back
    assert.equal(settled().status, 'done');
    // The slot it held is free: the next drone may start under a cap of 1.
    assert.equal((await t.spawn(ctx, 'tc-2'))?.block, undefined);
  } finally {
    t.cleanup();
  }
});

test('B-2: a running task this process owns but no drone slot holds is not kept alive, and recover reopens it', async () => {
  const t = setupEnv();
  try {
    const ctx = t.ctxFor();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "orphan probe"', ctx);
    assert.equal((await t.spawn(ctx, 'tc-1'))?.block, undefined); // starts the heartbeat for this session
    const sw = t.disk();
    const orphan = sw.waves[0].tasks.find(x => x.status === 'pending');
    Object.assign(orphan, { status: 'running', ownerPid: process.pid, ownerSession: 'sess-A',
      heartbeatAt: new Date().toISOString(), startedAt: new Date().toISOString() });
    t.writeDisk(sw);
    await sleep(900);
    const hb = Date.parse(t.disk().waves[0].tasks.find(x => x.id === orphan.id).heartbeatAt);
    assert.ok(Date.now() - hb >= 500, 'the heartbeat refreshed a task no slot holds');
    const held = t.running().find(x => x.id !== orphan.id);
    assert.ok(Date.now() - Date.parse(held.heartbeatAt) < 500, 'the held task stays alive');
    await t.commands.drones.handler('recover', ctx);
    const after = t.disk().waves[0].tasks;
    assert.equal(after.find(x => x.id === orphan.id).status, 'pending');
    assert.equal(after.find(x => x.id === held.id).status, 'running');
  } finally {
    t.cleanup();
  }
});

test('B-3: a drone model fallback keeps a halt and the counts another process recorded', async () => {
  const t = setupEnv();
  try {
    const ctx = t.ctxFor();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy "stale retry"', ctx);
    const sw = t.disk();
    Object.assign(sw, { active: false, halted: true, haltKind: 'cost', haltReason: 'Daily spending limit reached', dispatchesUsed: 11, failures: 3 });
    t.writeDisk(sw);
    await t.emit('retry_fallback_applied', { from: 'opencode-go/hy4-flash', to: 'opencode-go/muse-ember-1.1', role: 'scout' }, ctx);
    let now = t.disk();
    assert.deepEqual([now.active, now.halted, now.haltKind, now.dispatchesUsed, now.failures], [false, true, 'cost', 11, 3]);
    // Any persist of a stale copy keeps them too: the merge makes a halt one-way.
    const stale = hydrateSwarm({ ...now, active: true, halted: false, haltKind: null, haltReason: null, haltedAt: null, dispatchesUsed: 2, failures: 0 }, t.cwd);
    mergeMonotonicFacts(stale, hydrateSwarm(now, t.cwd));
    assert.deepEqual([stale.active, stale.halted, stale.haltKind, stale.dispatchesUsed, stale.failures], [false, true, 'cost', 11, 3]);
    const resumed = hydrateSwarm({ ...now, active: true, halted: false, haltKind: null, haltReason: null, haltedAt: null, failures: 0 }, t.cwd);
    mergeMonotonicFacts(resumed, hydrateSwarm(now, t.cwd), true);
    assert.deepEqual([resumed.active, resumed.halted, resumed.failures], [true, false, 0]);
    // Only the operator's recover lifts it.
    await t.commands.drones.handler('recover', ctx);
    now = t.disk();
    assert.deepEqual([now.active, now.halted, now.failures, now.dispatchesUsed], [true, false, 0, 11]);
  } finally {
    t.cleanup();
  }
});

test('B-6: /tree to a point before the deploy keeps an engaged mission and its guard', async () => {
  const t = setupEnv();
  try {
    const ctx = t.ctxFor();
    await t.emit('session_start', {}, ctx);
    const before = t.entries.length;
    await t.commands.drones.handler('deploy "tree detach"', ctx);
    const early = t.ctxFor('sess-A', t.entries.slice(0, before));
    await t.emit('session_before_tree', {}, ctx);
    await t.emit('session_tree', {}, early);
    const main = await t.emit('tool_call', { toolCallId: 'm1', toolName: 'bash', input: { command: 'git push --force origin main' } }, early);
    assert.equal(main?.block, true, 'the main session is still under the approval gate');
    const spawn = await t.emit('before_subagent_spawn', { agent: 'task', patterns: ['x/y'] }, early);
    assert.equal(spawn?.block, true, 'an unrecorded spawn is still refused');
    const raw = await t.emit('tool_call', rmSsh('s1'), t.sub());
    assert.equal(raw?.block, true, 'a subagent stays guarded');
    // A halted (not stopped) mission stays, too: only the operator ends it.
    const sw = t.disk();
    Object.assign(sw, { active: false, halted: true, haltKind: 'breaker', haltReason: 'breaker' });
    t.writeDisk(sw);
    await t.emit('session_tree', {}, early);
    assert.equal((await t.emit('before_subagent_spawn', { agent: 'task', patterns: ['x/y'] }, early))?.block, true);
  } finally {
    t.cleanup();
  }
});
