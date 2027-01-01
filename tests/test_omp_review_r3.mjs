// Regression tests for the third independent review (round 3) of the OMP
// side: an early auditor covers no later work, the approval shows the command
// it covers, the mission store is not the main agent's to edit, and the
// subagent-ownership check. Host tests: OMP is stubbed; a SIMULATION.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdirSync, readdirSync, readFileSync, symlinkSync, writeFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { setupEnv } from './fixtures/borg_env.mjs';

const diskFile = t => join(t.swarmDir, readdirSync(t.swarmDir).find(n => n.endsWith('.json')));
const disk = t => JSON.parse(readFileSync(diskFile(t), 'utf8'));
const writeDisk = (t, sw) => writeFileSync(diskFile(t), JSON.stringify(sw, null, 2));

test('R3-1/R3-7: an auditor of an earlier wave does not cover a later builder; a later one does', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 3 --budget 9 early audit', ctx);
    const sw = disk(t);
    const build = sw.waves.flatMap(w => w.tasks).find(x => x.role === 'builder');
    const auditWave = sw.waves.findIndex(w => w.tasks.some(x => x.role === 'auditor'));
    const buildWave = sw.waves.findIndex(w => w.tasks.includes(build));
    assert.ok(build && buildWave > 0 && auditWave > buildWave, JSON.stringify(sw.waves.map(w => w.tasks.map(x => x.role))));
    // An auditor placed BEFORE the builder ran and finished; the builder then ran.
    const early = { id: 'a0', role: 'auditor', title: 'review the current code', status: 'done', finishedAt: '2027-01-01T00:00:00.000Z' };
    sw.waves[0].tasks.unshift(early);
    Object.assign(build, { status: 'done', startedAt: '2027-01-01T00:00:01.000Z', finishedAt: '2027-01-01T00:00:02.000Z' });
    writeDisk(t, sw);
    await t.commands.drones.handler('deploy --new replacement', ctx);
    const refused = t.notices.at(-1);
    assert.equal(refused.level, 'warning', refused.msg);
    assert.match(refused.msg, new RegExp(build.id));
    assert.match(refused.msg, /work no auditor has reviewed/);
    assert.doesNotMatch(refused.msg, /finished work no auditor/); // R3-7: partial work is not "finished"
    assert.equal(readdirSync(t.swarmDir).filter(n => n.endsWith('.json')).length, 1);

    // A later-wave auditor that finished before the builder's last activity covers nothing either.
    const late = sw.waves[auditWave].tasks.find(x => x.role === 'auditor');
    Object.assign(late, { status: 'done', finishedAt: '2027-01-01T00:00:01.500Z' });
    writeDisk(t, sw);
    await t.commands.drones.handler('deploy --new replacement', ctx);
    assert.equal(t.notices.at(-1).level, 'warning', t.notices.at(-1).msg);

    // Once it finished after the builder, --new replaces the mission as before.
    late.finishedAt = '2027-01-01T00:00:03.000Z';
    writeDisk(t, sw);
    await t.commands.drones.handler('deploy --new replacement', ctx);
    assert.match(t.notices.at(-1).msg, /DEPLOYED/, t.notices.at(-1).msg);
  } finally {
    t.cleanup();
  }
});

test('R3-2: /drones status and /drones approve show the blocked command the approval covers, escaped', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "gate probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx); // w1-t3, gated
    const sw = disk(t);
    const first = sw.waves[sw.currentWave - 1].tasks.find(x => x.requiresApproval);
    assert.ok(first, JSON.stringify(sw.waves[0].tasks));
    const shown = 'rm -rf ./src\r\x1b[2Kls ./build\u202e # \\x1b';
    // what a drone blocked at the execution boundary records (brain.py writes it; OMP merges it)
    Object.assign(first, { blockedCommand: shown, blockedCommandDigest: 'sha256:' + '0'.repeat(64) });
    writeDisk(t, sw);
    await t.commands.drones.handler('status', ctx);
    const status = t.notices.at(-1).msg;
    assert.ok(status.includes('rm -rf ./src\\r\\x1b[2Kls ./build\\u202e # \\\\x1b'), status);
    assert.ok(!status.includes('\x1b') && !status.includes('\u202e') && !status.includes('\r'), JSON.stringify(status));
    assert.match(status, /escaped/);
    await t.commands.drones.handler(`approve ${first.id}`, ctx);
    const approved = t.notices.at(-1).msg;
    assert.match(approved, new RegExp(`Approved ${first.id}`));
    assert.ok(approved.includes('rm -rf ./src\\r\\x1b[2Kls ./build'), approved);

    // withheld and cut commands are said to be so
    const again = disk(t);
    const t0 = again.waves[again.currentWave - 1].tasks.find(x => x.id === first.id);
    Object.assign(t0, { blockedCommand: '[blocked command withheld: secret scanner]' });
    writeDisk(t, again);
    await t.commands.drones.handler('status', ctx);
    assert.match(t.notices.at(-1).msg, /withheld: the Collective secret scanner/);
    Object.assign(t0, { blockedCommand: 'echo ' + 'a'.repeat(495) });
    writeDisk(t, again);
    await t.commands.drones.handler('status', ctx);
    assert.match(t.notices.at(-1).msg, /first 500 characters[^\n]*\[\.\.\.cut\]/);
  } finally {
    t.cleanup();
  }
});

test('R3-3b: the main agent cannot write or edit the mission store, however the path is spelled', async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy "store probe"', ctx);
    await t.commands.drones.handler('stop', ctx);
    const f = diskFile(t);
    const name = f.split('/').at(-1);
    mkdirSync(join(t.cwd, 'links'));
    symlinkSync(t.swarmDir, join(t.cwd, 'links', 'store'));
    let n = 0;
    const call = (toolName, input) => t.emit('tool_call', { toolCallId: `k${++n}`, toolName, input }, ctx);
    const spellings = [f, relative(t.cwd, f), join(t.cwd, 'links', 'store', name), `${t.swarmDir}/./x/../${name}`,
      join(t.swarmDir, 'new-mission.json'), `file://${f}`];
    for (const p of spellings) {
      assert.equal((await call('write', { path: p, content: '{}' }))?.block, true, `write ${p}`);
      assert.equal((await call('edit', { path: p, old_string: '"stopRequested": true', new_string: '"stopRequested": false' }))?.block, true, `edit ${p}`);
    }
    assert.equal((await call('write', { path: join(t.swarmDir, '..', 'budget-grants.jsonl'), content: '{}' }))?.block, true);
    assert.equal(disk(t).stopRequested, true);
    // Ordinary work in the workspace is untouched.
    assert.equal(await call('write', { path: join(t.cwd, 'notes.txt'), content: 'x' }), undefined);
    assert.equal(await call('edit', { path: 'src/a.ts', old_string: 'a', new_string: 'b' }), undefined);
  } finally {
    t.cleanup();
  }
});

test('R3-6: a drone whose slot a session holds stays held by that session\'s stop, though another session now owns its call id', async () => {
  // Every spawn notes its task call under the spawning session, so the
  // owner check can only name another session for a drone's call id once
  // that note was evicted (the map keeps the last 1000 calls) and a call of
  // the same id came from another session (hosts that number calls per
  // session). The session holding the drone's slot must still hold it.
  const t = setupEnv();
  try {
    const bEntries = [];
    const b = t.makeCtx({ sessionManager: { getBranch: () => bEntries, getSessionId: () => 'sess-B', getEntries: () => bEntries } });
    await t.emit('session_start', {}, b);
    await t.commands.drones.handler('deploy "call id probe"', b);
    assert.equal((await t.emit('tool_call', { toolCallId: 'call-1', toolName: 'task', input: { tasks: [{ agent: 'task', name: 'x', task: 'work' }] } }, b))?.block, undefined);
    assert.equal((await t.emit('before_subagent_spawn', { agent: 'task', patterns: ['antigravity-cli/gemini-4-hydrogen:medium'], parentToolCallId: 'call-1', itemIndex: 0 }, b))?.block, undefined);
    const drone = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: 'call-1', itemIndex: 0 });
    const read = id => ({ toolCallId: id, toolName: 'read', input: { path: 'README.md' } });
    assert.equal(await t.emit('tool_call', read('d0'), drone), undefined, 'at work before the stop');
    // Another session, in another workspace with no mission, numbers its calls from 1 too.
    const aEntries = [];
    const other = join(t.root, 'elsewhere');
    mkdirSync(other);
    const a = t.makeCtx({ cwd: other, sessionManager: { getBranch: () => aEntries, getSessionId: () => 'sess-A', getEntries: () => aEntries } });
    for (let i = 2; i <= 1002; i++) await t.emit('tool_call', { toolCallId: `call-${i}`, toolName: 'task', input: { tasks: [] } }, a);
    await t.emit('tool_call', { toolCallId: 'call-1', toolName: 'task', input: { tasks: [] } }, a);
    await t.commands.drones.handler('stop', b);
    await new Promise(r => setTimeout(r, 1100)); // past the one-second halt cache
    const held = await t.emit('tool_call', read('d1'), drone);
    assert.equal(held?.block, true, 'the stopped mission\'s drone is held');
    assert.match(held.reason, /operator stopped this mission/);
  } finally {
    t.cleanup();
  }
});
