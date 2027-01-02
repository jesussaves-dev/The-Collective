// Regression tests for the second independent review of the OMP fixes
// (R2-1 .. R2-4; PoCs of the reviewer adapted). Host tests: OMP is stubbed;
// the events are the ones second-brain.ts and drones.ts listen to.
import assert from 'node:assert/strict';
import { test, mock } from 'node:test';
import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { setupEnv, SANDBOX_BIN, SANDBOX_AVAILABLE } from './fixtures/borg_env.mjs';

const disk = t => JSON.parse(readFileSync(join(t.swarmDir, readdirSync(t.swarmDir).find(n => n.endsWith('.json'))), 'utf8'));
const diskFile = t => join(t.swarmDir, readdirSync(t.swarmDir).find(n => n.endsWith('.json')));
const writeDisk = (t, sw) => writeFileSync(diskFile(t), JSON.stringify(sw, null, 2));
const task = (t, id) => disk(t).waves.flatMap(w => w.tasks).find(x => x.id === id);
const contained = c => `${SANDBOX_BIN} -c '${c}'`;
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function spawnDrone(t, ctx, tc, name, text) {
  await t.emit('tool_call', { toolCallId: tc, toolName: 'task', input: { tasks: [{ agent: 'task', name, task: text }] } }, ctx);
  return t.emit('before_subagent_spawn', { agent: 'task', patterns: ['antigravity-cli/gemini-4-hydrogen:medium'], parentToolCallId: tc, itemIndex: 0 }, ctx);
}

test('R2-1: a subagent the host does not name as the drone cannot spend the lone drone\'s approval', { skip: !SANDBOX_AVAILABLE }, async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "anon probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t3 gated
    await t.commands.drones.handler('status', ctx); // seen-required: approve only after status showed the task
    await t.commands.drones.handler('approve w1-t3', ctx);
    assert.equal((await spawnDrone(t, ctx, 'tc-1', 'w1-t3', 'rm -rf build'))?.block, undefined);
    // Another spawning tool call and another name: not that drone.
    const stranger = t.makeCtx({ agent: { kind: 'subagent', name: 'someone-else' }, parentToolCallId: 'tc-unrelated', itemIndex: 0 });
    const res = await t.emit('tool_call', { toolCallId: 'x1', toolName: 'bash', input: { command: contained('rm -rf build') } }, stranger);
    assert.equal(res?.block, true, 'a stranger spends no approval');
    assert.notEqual(task(t, 'w1-t3').approvedConsumed, true);
    // Matching the shared agent type only ("task") is no identity either.
    const sameType = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
    assert.equal((await t.emit('tool_call', { toolCallId: 'x2', toolName: 'bash', input: { command: contained('rm -rf build') } }, sameType))?.block, true);
    assert.notEqual(task(t, 'w1-t3').approvedConsumed, true);
    // The drone the host names by its spawning call spends it, once.
    const drone = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: 'tc-1', itemIndex: 0 });
    assert.equal(await t.emit('tool_call', { toolCallId: 'x3', toolName: 'bash', input: { command: contained('rm -rf build') } }, drone), undefined);
    assert.equal(task(t, 'w1-t3').approvedConsumed, true);
  } finally {
    t.cleanup();
  }
});

test('R2-1: a drone named by its host job id spends its own approval', { skip: !SANDBOX_AVAILABLE }, async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "job id probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t3 gated
    await t.commands.drones.handler('status', ctx); // seen-required: approve only after status showed the task
    await t.commands.drones.handler('approve w1-t3', ctx);
    assert.equal((await spawnDrone(t, ctx, 'tc-1', 'w1-t3', 'rm -rf build'))?.block, undefined);
    await t.emit('tool_execution_end', { toolCallId: 'tc-1', toolName: 'task', isError: false, result: { details: { async: { state: 'running', jobId: 'job-1' } } } }, ctx);
    const byJob = t.makeCtx({ agent: { kind: 'subagent', name: 'task', jobId: 'job-1' } });
    assert.equal(await t.emit('tool_call', { toolCallId: 'x1', toolName: 'bash', input: { command: contained('rm -rf build') } }, byJob), undefined);
    assert.equal(task(t, 'w1-t3').approvedConsumed, true);
  } finally {
    t.cleanup();
  }
});

test('R2-2: /tree to a point where the branch names an earlier, ended mission keeps the engaged one and its guard', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy "first mission"', ctx);
    await t.commands.drones.handler('stop', ctx); // M1 ends (no drone at work: released)
    const mid = t.entries.length; // the branch here names M1, stopped
    await sleep(5); // no two deploys in one millisecond
    await t.commands.drones.handler('deploy --new "second mission"', ctx);
    const early = t.makeCtx({ sessionManager: { getBranch: () => t.entries.slice(0, mid), getSessionId: () => 'sess-main', getEntries: () => t.entries } });
    await t.emit('session_before_tree', {}, ctx);
    await t.emit('session_tree', {}, early);
    const push = id => ({ toolCallId: id, toolName: 'bash', input: { command: 'git push --force origin main' } });
    assert.equal((await t.emit('tool_call', push('m1'), early))?.block, true, 'the main session stays under the approval gate');
    assert.equal((await t.emit('before_subagent_spawn', { agent: 'task', patterns: ['x/y'] }, early))?.block, true, 'an unrecorded spawn is refused');
    const sub = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
    assert.equal((await t.emit('tool_call', { toolCallId: 's1', toolName: 'bash', input: { command: 'rm -rf ~/.ssh' } }, sub))?.block, true, 'subagents stay guarded');
    // Once the operator stops M2 as well, the same /tree leaves nothing engaged: no lock-out.
    await t.commands.drones.handler('stop', early);
    await t.emit('session_before_tree', {}, early);
    await t.emit('session_tree', {}, early);
    assert.equal(await t.emit('tool_call', push('m2'), early), undefined);
  } finally {
    t.cleanup();
  }
});

test('R2-3: an approval the bound drone never spent is void once it reports; the main session cannot use it', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "leftover probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t3 gated, approved at plan time
    await t.commands.drones.handler('status', ctx); // seen-required: approve only after status showed the task
    await t.commands.drones.handler('approve w1-t3', ctx);
    assert.equal((await spawnDrone(t, ctx, 'tc-1', 'w1-t3', 'rm -rf build'))?.block, undefined);
    const rm = id => ({ toolCallId: id, toolName: 'bash', input: { command: 'rm -rf /home/victim/data' } });
    assert.equal((await t.emit('tool_call', rm('m1'), ctx))?.block, true, 'a drone works on the task');
    // The drone reports without ever running the gated command.
    await t.emit('tool_execution_end', { toolCallId: 'tc-1', toolName: 'task', isError: false,
      result: { details: { results: [{ index: 0, id: 'job-1', status: 'completed', output: 'OUTCOME: ANSWERED nothing to delete' }] } } }, ctx);
    assert.equal(task(t, 'w1-t3').status, 'done');
    assert.equal(task(t, 'w1-t3').approvedConsumed, true, 'the unspent approval is void');
    assert.equal((await t.emit('tool_call', rm('m2'), ctx))?.block, true, 'the main session cannot spend it on another command');
  } finally {
    t.cleanup();
  }
});

test('R2-3: the main session spends only approvals of tasks still to do', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "ended task probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t3 gated
    await t.commands.drones.handler('status', ctx); // seen-required: approve only after status showed the task
    await t.commands.drones.handler('approve w1-t3', ctx);
    // An ended task whose approval no one spent (a record written before this fix, or by another writer).
    for (const status of ['done', 'failed', 'blocked']) {
      const sw = disk(t);
      Object.assign(sw.waves[0].tasks.find(x => x.id === 'w1-t3'), { status, approved: true, approvedConsumed: false, approvalScope: 'pre-run' });
      writeDisk(t, sw);
      const r = await t.emit('tool_call', { toolCallId: `m-${status}`, toolName: 'bash', input: { command: 'rm -rf build' } }, ctx);
      assert.equal(r?.block, true, `a ${status} task's approval is not the main session's`);
    }
    // A pending one, with no drone on it, still is (the design: the operator approved it for whoever does it).
    const sw = disk(t);
    Object.assign(sw.waves[0].tasks.find(x => x.id === 'w1-t3'), { status: 'pending', approved: true, approvedConsumed: false, approvalScope: 'pre-run' });
    writeDisk(t, sw);
    assert.equal(await t.emit('tool_call', { toolCallId: 'm-pending', toolName: 'bash', input: { command: 'rm -rf build' } }, ctx), undefined);
    assert.equal(task(t, 'w1-t3').approvedConsumed, true);
  } finally {
    t.cleanup();
  }
});

test('a human approval given again after the first was spent holds (re-approval not merged away)', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "re-approval probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t3 gated
    await t.commands.drones.handler('status', ctx); // seen-required: approve only after status showed the task
    await t.commands.drones.handler('approve w1-t3', ctx);
    const rm = id => ({ toolCallId: id, toolName: 'bash', input: { command: 'rm -rf build' } });
    assert.equal(await t.emit('tool_call', rm('m1'), ctx), undefined);
    assert.equal((await t.emit('tool_call', rm('m2'), ctx))?.block, true, 'single use');
    await t.commands.drones.handler('status', ctx); // seen-required again before re-approving
    await t.commands.drones.handler('approve w1-t3', ctx);
    assert.notEqual(task(t, 'w1-t3').approvedConsumed, true, 'the new approval is not the spent one');
    assert.equal(await t.emit('tool_call', rm('m3'), ctx), undefined);
    assert.equal((await t.emit('tool_call', rm('m4'), ctx))?.block, true, 'and single use again');
  } finally {
    t.cleanup();
  }
});

async function stopThenNew(t) {
  const a = t.makeCtx();
  await t.emit('session_start', {}, a);
  await t.commands.drones.handler('deploy "drain probe"', a);
  assert.equal((await spawnDrone(t, a, 'tc-1', 'x', 'work'))?.block, undefined);
  await t.commands.drones.handler('stop', a);
  await t.emit('session_before_switch', { reason: 'new' }, a);
  const bEntries = [];
  const b = t.makeCtx({ sessionManager: { getBranch: () => bEntries, getSessionId: () => 'sess-B', getEntries: () => bEntries } });
  await t.emit('session_switch', { reason: 'new' }, b);
  return b;
}
const read = id => ({ toolCallId: id, toolName: 'read', input: { path: 'README.md' } });

test('R2-4: after stop + /new, a subagent the new session spawned is not held by the old session\'s draining drone', async () => {
  const t = setupEnv();
  try {
    const b = await stopThenNew(t);
    // The operator's own subagent in B, spawned by B's task call.
    await t.emit('tool_call', { toolCallId: 'b-1', toolName: 'task', input: { tasks: [{ agent: 'explore', name: 'look', task: 'read' }] } }, b);
    assert.equal(await t.emit('before_subagent_spawn', { agent: 'explore', patterns: ['x/y'], parentToolCallId: 'b-1', itemIndex: 0 }, b), undefined);
    const mine = t.makeCtx({ sessionManager: b.sessionManager, agent: { kind: 'subagent', name: 'explore' }, parentToolCallId: 'b-1', itemIndex: 0 });
    assert.equal(await t.emit('tool_call', read('r1'), mine), undefined, "B's own subagent works");
    // The old drone, and any subagent nothing places, stay held (fail closed).
    const old = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: 'tc-1', itemIndex: 0 });
    const held = await t.emit('tool_call', read('r2'), old);
    assert.equal(held?.block, true);
    assert.match(held.reason, /operator stopped this mission/);
    for (const [i, c] of [t.makeCtx({ agent: { kind: 'subagent', name: 'explore' } }),
      t.makeCtx({ agent: { kind: 'subagent', name: 'explore' }, parentToolCallId: 'tc-unrelated', itemIndex: 0 })].entries()) {
      assert.equal((await t.emit('tool_call', read(`u${i}`), c))?.block, true, 'a subagent no session placed may be the draining drone');
    }
  } finally {
    t.cleanup();
  }
});

test('R2-4: the new session reuses the old drone\'s tool call id: the old drone stays held', async () => {
  const t = setupEnv();
  try {
    const b = await stopThenNew(t);
    await t.emit('tool_call', { toolCallId: 'tc-1', toolName: 'task', input: { tasks: [{ agent: 'explore', name: 'look', task: 'read' }] } }, b);
    const old = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: 'tc-1', itemIndex: 0 });
    assert.equal((await t.emit('tool_call', read('r1'), old))?.block, true);
  } finally {
    t.cleanup();
  }
});

test('R2-4: /drones stop in the new session says what still holds; /drones drop-drained ends the hold', async () => {
  const t = setupEnv();
  try {
    const b = await stopThenNew(t);
    const anon = t.makeCtx({ agent: { kind: 'subagent', name: 'explore' } });
    assert.equal((await t.emit('tool_call', read('r0'), anon))?.block, true);
    await t.commands.drones.handler('stop', b);
    const said = t.notices.at(-1)?.msg ?? '';
    assert.match(said, /1 drone job\(s\) of an ended session have not reported/);
    assert.match(said, /\/drones drop-drained/);
    await sleep(1100); // past the halt cache
    assert.equal((await t.emit('tool_call', read('r1'), anon))?.block, true, '/drones stop alone drops no guard');
    await t.commands.drones.handler('status', b);
    assert.match(t.notices.at(-1)?.msg ?? '', /draining: 1 drone job/);
    await t.commands.drones.handler('drop-drained', b);
    assert.equal(t.notices.at(-1)?.level, 'warning');
    assert.match(t.notices.at(-1)?.msg ?? '', /no longer guards it/);
    assert.equal(await t.emit('tool_call', read('r2'), anon), undefined, 'the operator is not locked out');
    await t.commands.drones.handler('drop-drained', b);
    assert.match(t.notices.at(-1)?.msg ?? '', /Nothing was changed/);
  } finally {
    t.cleanup();
  }
});

test('session_shutdown with a drone at work: it stays guarded until it reports, then the session lets go', async () => {
  const t = setupEnv();
  try {
    const a = t.makeCtx();
    await t.emit('session_start', {}, a);
    await t.commands.drones.handler('deploy "shutdown probe"', a);
    assert.equal((await spawnDrone(t, a, 'tc-1', 'x', 'work'))?.block, undefined);
    await t.emit('tool_execution_end', { toolCallId: 'tc-1', toolName: 'task', isError: false, result: { details: { async: { state: 'running', jobId: 'job-1' } } } }, a);
    const drone = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: 'tc-1', itemIndex: 0 });
    const rm = id => ({ toolCallId: id, toolName: 'bash', input: { command: 'rm -rf ~/.ssh' } });
    await t.commands.drones.handler('stop', a);
    await t.emit('session_shutdown', {}, a);
    const held = await t.emit('tool_call', rm('s1'), drone);
    assert.equal(held?.block, true, 'a drone still at work keeps its guard');
    assert.match(held.reason, /operator stopped this mission/);
    // Its report, seen by another session of this process, ends the hold.
    const bEntries = [];
    const b = t.makeCtx({ sessionManager: { getBranch: () => bEntries, getSessionId: () => 'sess-B', getEntries: () => bEntries } });
    await t.emit('session_start', {}, b);
    await t.emit('tool_execution_end', { toolCallId: 'w1', toolName: 'wait', isError: false, result: { details: { jobs: [{ jobId: 'job-1', status: 'completed' }] } } }, b);
    await sleep(1100); // past the halt cache
    const other = t.makeCtx({ agent: { kind: 'subagent', name: 'other' } });
    assert.equal(await t.emit('tool_call', { toolCallId: 's2', toolName: 'bash', input: { command: 'git push' } }, other), undefined, 'default OMP behaviour returns');
  } finally {
    t.cleanup();
  }
});

test('session_shutdown with a drone at work that never reports: the hold ends at the drone timeout', async () => {
  const t = setupEnv();
  try {
    const a = t.makeCtx();
    await t.emit('session_start', {}, a);
    await t.commands.drones.handler('deploy "shutdown drains"', a);
    assert.equal((await spawnDrone(t, a, 'tc-1', 'x', 'work'))?.block, undefined);
    await t.emit('session_shutdown', {}, a);
    const push = id => ({ toolCallId: id, toolName: 'bash', input: { command: 'git push' } });
    const other = () => t.makeCtx({ agent: { kind: 'subagent', name: 'other' } });
    assert.equal((await t.emit('tool_call', push('p0'), other()))?.block, true);
    mock.timers.enable({ apis: ['Date'], now: Date.now() });
    try {
      mock.timers.tick(1801 * 1000);
      assert.equal(await t.emit('tool_call', push('p1'), other()), undefined, 'no lock-out after the timeout');
    } finally {
      mock.timers.reset();
    }
  } finally {
    t.cleanup();
  }
});
