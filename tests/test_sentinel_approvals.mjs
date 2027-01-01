// Regression tests for human approvals at the execution boundary
// (fix/sentinel-approvals): an approval is spent only by the drone bound to
// its task (B-4), not at spawn (B-5), and only on the command the human was
// shown when the task recorded one (A-5).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { setupEnv, SANDBOX_BIN, SANDBOX_AVAILABLE } from './fixtures/borg_env.mjs';
import { brokerPolicyRequires, droneReadRefusal, droneWorkspaceRefusal, strictUtf8 } from '../omp-extension/borg/router.ts';

test('broker policy: the shared vectors give the same answer as brain.py', () => {
  const vectors = JSON.parse(readFileSync(new URL('./fixtures/broker-policy.json', import.meta.url), 'utf8'));
  for (const v of vectors) {
    assert.equal(brokerPolicyRequires(v.policy, 'root'), v.root, `root ${JSON.stringify(v.policy)}`);
    assert.equal(brokerPolicyRequires(v.policy, 'settings'), v.settings, `settings ${JSON.stringify(v.policy)}`);
  }
});

test('broker policy text that Python refuses is refused here too', () => {
  for (const bytes of [[0x7b, 0x22, 0xff, 0x22, 0x3a, 0x31, 0x7d], [0xef, 0xbb, 0xbf, 0x7b, 0x7d]]) {
    assert.throws(() => JSON.parse(strictUtf8(Uint8Array.from(bytes))));
  }
  assert.deepEqual(JSON.parse(strictUtf8(new TextEncoder().encode('{"ä":1}'))), { ä: 1 });
});

test('a broker settings link that leads nowhere requires the broker', async () => {
  const t = setupEnv();
  const settings = join(dirname(t.swarmDir), 'borg-settings.json');
  const ctx = t.makeCtx();
  await t.emit('session_start', {}, ctx);
  await t.commands.drones.handler('deploy --concurrency 4 "approval policy"', ctx);
  await t.commands.drones.handler('wave add task "npm publish" --files package.json', ctx);
  rmSync(settings, { force: true });
  symlinkSync(join(dirname(t.swarmDir), 'nowhere.json'), settings);
  await t.commands.drones.handler('approve w1-t3', ctx);
  const sw = disk(t);
  assert.ok(sw.waves[0].tasks.every(task => !task.approved), 'nothing was approved without the broker');
});

test('a workspace that is or contains the home directory is no workspace for drones', () => {
  for (const ws of ['/', '/home', '/home/u']) assert.ok(droneWorkspaceRefusal(ws, '/home/u'), ws);
  for (const ws of ['/home/u/project', '/home/user2', '/srv/x']) assert.equal(droneWorkspaceRefusal(ws, '/home/u'), null, ws);
});

test('a drone reads nothing in a temp root outside its workspace, at any depth', () => {
  const ws = '/tmp/a/b/collective-borg-1/workspace/demo';
  assert.equal(droneReadRefusal(`${ws}/src/ok.txt`, ws, []), null);
  for (const p of ['/tmp', '/tmp/a', '/tmp/a/b/other/prompt.txt', '/tmp/x', 'src/../../y']) {
    assert.ok(droneReadRefusal(p, ws, []), p);
  }
  assert.ok(droneReadRefusal('/scratch/t/other/prompt.txt', '/scratch/t/ws', ['/scratch/t']));
  assert.equal(droneReadRefusal('/scratch/t/ws/a', '/scratch/t/ws', ['/scratch/t']), null);
});

const disk = t => JSON.parse(readFileSync(join(t.swarmDir, readdirSync(t.swarmDir).find(n => n.endsWith('.json'))), 'utf8'));
const writeDisk = (t, sw) => writeFileSync(join(t.swarmDir, `${sw.id}.json`), JSON.stringify(sw));
const spawnFactory = (t, ctx) => {
  let n = 0;
  return async (agent, name, text) => {
    const id = `tc-${++n}`;
    await t.emit('tool_call', { toolCallId: id, toolName: 'task', input: { tasks: [{ agent, name, task: text }] } }, ctx);
    const r = await t.emit('before_subagent_spawn', { agent, patterns: ['antigravity-cli/gemini-4-hydrogen:medium'], parentToolCallId: id, itemIndex: 0 }, ctx);
    return { id, r };
  };
};
const contained = c => `${SANDBOX_BIN} -c '${c}'`;

test('broker mode directs approval and recovery to the ticketed CLI', async () => {
  const t = setupEnv();
  const previous = process.env.BORG_REQUIRE_APPROVAL_BROKER;
  try {
    process.env.BORG_REQUIRE_APPROVAL_BROKER = '1';
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "approval policy"', ctx);
    await t.commands.drones.handler('wave add task "npm publish" --files package.json', ctx);
    await t.commands.drones.handler('status', ctx);
    await t.commands.drones.handler('approve w1-t3', ctx);
    assert.match(t.notices.at(-1).msg, /broker-issued ticket.*brain swarm approve/);
    const task = disk(t).waves[0].tasks.find(x => x.id === 'w1-t3');
    assert.ok(task.requiresApproval && !task.approved);
    await t.commands.drones.handler('recover', ctx);
    assert.match(t.notices.at(-1).msg, /broker-issued ticket.*brain swarm resume/);
  } finally {
    if (previous === undefined) delete process.env.BORG_REQUIRE_APPROVAL_BROKER;
    else process.env.BORG_REQUIRE_APPROVAL_BROKER = previous;
    t.cleanup();
  }
});

test('B-4 a drone working on task A cannot spend the approval a human gave task B', { skip: !SANDBOX_AVAILABLE }, async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "approval binding probe"', ctx);
    await t.commands.drones.handler('wave add task "Write docs" --files docs.md', ctx); // w1-t3, ungated
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t4, gated
    await t.commands.drones.handler('status', ctx); // seen-required: approve only after status showed the task
    await t.commands.drones.handler('approve w1-t4', ctx);
    const a = await spawnFactory(t, ctx)('task', 'w1-t3', 'Write docs');
    assert.equal(a.r?.block, undefined);
    const sub = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: a.id, itemIndex: 0 });
    const res = await t.emit('tool_call', { toolCallId: 'x1', toolName: 'bash', input: { command: contained('rm -rf build') } }, sub);
    assert.equal(res?.block, true, "only the drone of w1-t4 may spend w1-t4's approval");
    assert.notEqual(disk(t).waves[0].tasks.find(x => x.id === 'w1-t4').approvedConsumed, true);
    // A drone that cannot be told apart spends nothing either.
    const anon = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
    const res2 = await t.emit('tool_call', { toolCallId: 'x2', toolName: 'bash', input: { command: contained('rm -rf build') } }, anon);
    assert.equal(res2?.block, true);
  } finally {
    t.cleanup();
  }
});

test('B-4 the operator session cannot spend the approval of a task a drone works on', { skip: !SANDBOX_AVAILABLE }, async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "operator binding probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t3 gated
    await t.commands.drones.handler('status', ctx); // seen-required: approve only after status showed the task
    await t.commands.drones.handler('approve w1-t3', ctx);
    const a = await spawnFactory(t, ctx)('task', 'w1-t3', 'rm -rf build');
    assert.equal(a.r?.block, undefined);
    const main = await t.emit('tool_call', { toolCallId: 'm1', toolName: 'bash', input: { command: 'rm -rf build' } }, ctx);
    assert.equal(main?.block, true, 'the approval belongs to the drone bound to w1-t3');
    const sub = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: a.id, itemIndex: 0 });
    const own = await t.emit('tool_call', { toolCallId: 'x1', toolName: 'bash', input: { command: contained('rm -rf build') } }, sub);
    assert.equal(own?.block, undefined);
  } finally {
    t.cleanup();
  }
});

test('B-4b a Queen-started drone process spends only its own task approval', { skip: !SANDBOX_AVAILABLE }, async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 4 "drone process binding probe"', ctx);
    await t.commands.drones.handler('wave add task "Write docs" --files docs.md', ctx); // w1-t3
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t4 gated
    await t.commands.drones.handler('status', ctx); // seen-required: approve only after status showed the task
    await t.commands.drones.handler('approve w1-t4', ctx);
    Object.assign(process.env, { BORG_DRONE: '1', BORG_SWARM_ID: disk(t).id, BORG_TASK_ID: 'w1-t3' });
    const droneMain = t.makeCtx({ sessionManager: { getBranch: () => [], getSessionId: () => 'drone-sess', getEntries: () => [] } });
    await t.emit('session_start', {}, droneMain);
    const r = await t.emit('tool_call', { toolCallId: 'd1', toolName: 'bash', input: { command: contained('rm -rf build') } }, droneMain);
    assert.equal(r?.block, true);
    assert.notEqual(disk(t).waves[0].tasks.find(x => x.id === 'w1-t4').approvedConsumed, true);
  } finally {
    for (const k of ['BORG_DRONE', 'BORG_SWARM_ID', 'BORG_TASK_ID']) delete process.env[k];
    t.cleanup();
  }
});

test('B-5 the spawn does not spend the approval: the approved drone runs its approved command once', { skip: !SANDBOX_AVAILABLE }, async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "approval spend probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t3 gated
    await t.commands.drones.handler('status', ctx); // seen-required: approve only after status showed the task
    await t.commands.drones.handler('approve w1-t3', ctx);
    const spawn = spawnFactory(t, ctx);
    const a = await spawn('task', 'w1-t3', 'rm -rf build');
    assert.equal(a.r?.block, undefined);
    assert.notEqual(disk(t).waves[0].tasks.find(x => x.id === 'w1-t3').approvedConsumed, true);
    // The approval is now bound to that drone: a second spawn finds none to bind.
    const b = await spawn('task', 'again', 'rm -rf build');
    assert.equal(b.r?.block, true);
    const sub = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: a.id, itemIndex: 0 });
    const res = await t.emit('tool_call', { toolCallId: 'x1', toolName: 'bash', input: { command: contained('rm -rf build') } }, sub);
    assert.equal(res?.block, undefined, 'the approved drone runs the approved command');
    assert.equal(disk(t).waves[0].tasks.find(x => x.id === 'w1-t3').approvedConsumed, true);
    const again = await t.emit('tool_call', { toolCallId: 'x2', toolName: 'bash', input: { command: contained('rm -rf build') } }, sub);
    assert.equal(again?.block, true, 'single use');
  } finally {
    t.cleanup();
  }
});

test('A-5 an approval for a blocked command is spent only on that command (drone process)', { skip: !SANDBOX_AVAILABLE }, async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 4 "command binding probe"', ctx);
    await t.commands.drones.handler('wave add task "tidy" --files build', ctx); // w1-t3
    const sw = disk(t);
    const task = sw.waves[0].tasks.find(x => x.id === 'w1-t3');
    // What the Python Queen records when the drone was blocked and a human approved it.
    Object.assign(task, { requiresApproval: true, approved: true, approvedAt: new Date().toISOString(),
      approvalReasons: ['destructive file/disk removal'], approvalScope: 'shown-command', blockedCommand: 'rm -rf build', status: 'running' });
    writeDisk(t, sw);
    Object.assign(process.env, { BORG_DRONE: '1', BORG_SWARM_ID: sw.id, BORG_TASK_ID: 'w1-t3' });
    const droneMain = t.makeCtx({ sessionManager: { getBranch: () => [], getSessionId: () => 'drone-sess', getEntries: () => [] } });
    await t.emit('session_start', {}, droneMain);
    const other = await t.emit('tool_call', { toolCallId: 'd1', toolName: 'bash', input: { command: contained('rm -rf src') } }, droneMain);
    assert.equal(other?.block, true, 'rm -rf src was never shown to the human');
    assert.notEqual(disk(t).waves[0].tasks.find(x => x.id === 'w1-t3').approvedConsumed, true);
    const same = await t.emit('tool_call', { toolCallId: 'd2', toolName: 'bash', input: { command: contained('rm  -rf   build') } }, droneMain);
    assert.equal(same?.block, undefined, 'the approved command, whitespace aside');
  } finally {
    for (const k of ['BORG_DRONE', 'BORG_SWARM_ID', 'BORG_TASK_ID']) delete process.env[k];
    t.cleanup();
  }
});
