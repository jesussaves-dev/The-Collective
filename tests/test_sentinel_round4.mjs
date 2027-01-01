// Round 4 (fix/round4-final): the last cheap leftovers of the Sentinel
// execution-boundary classifier and of the OMP store guard. The Python side
// is tests/test_sentinel_round4.py; both are pinned to the round4 section of
// tests/fixtures/classifier-boundary.json and to approval-corpus.json.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync, readdirSync, writeFileSync, rmSync, linkSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { join } from 'node:path';
import * as R from '../omp-extension/borg/router.ts';

const { authorizeCommand, SELF_GRANT_LABEL } = R;
const ROUND4 = JSON.parse(readFileSync(new URL('./fixtures/classifier-boundary.json', import.meta.url), 'utf8')).round4;

// self_grant_* categories pin the self-grant label itself (human only, never
// approvable); the others pin that a human is needed at all.
const flagged = (cat, c) => (cat.startsWith('self_grant') ? authorizeCommand(c).reasons.includes(SELF_GRANT_LABEL)
  : authorizeCommand(c).reasons.length > 0);
for (const [cat, v] of Object.entries(ROUND4)) {
  if (cat === 'note') continue;
  test(`round 4 (${cat}): every gated case needs a human`, () => {
    assert.deepEqual(v.gated.filter(c => !flagged(cat, c)), []);
  });
  test(`round 4 (${cat}): the near misses stay ungated`, () => {
    assert.deepEqual(v.open.filter(c => flagged(cat, c)).map(c => [c, authorizeCommand(c).reasons]), []);
  });
}

test('round 4: the main session cannot approve its gated task through xargs under a pty (R6 PoC)', async () => {
  const { setupEnv } = await import('./fixtures/borg_env.mjs');
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "gate probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx);
    const f = join(t.swarmDir, readdirSync(t.swarmDir).find(n => n.endsWith('.json')));
    const sw = JSON.parse(readFileSync(f, 'utf8'));
    const task = sw.waves[sw.currentWave - 1].tasks.find(x => x.requiresApproval);
    const open = [];
    for (const command of [`printf '${task.id}\\n' | script -qc 'xargs -o -a f brain' /dev/null`,
      `S=swarm; printf '${task.id}\\n' | script -qc "nice brain $S approve ${sw.id} ${task.id}" /dev/null`,
      'xargs -a f brain', `env brain $S resume ${sw.id}`, `python3 -I brain/brain.py $S approve ${sw.id} ${task.id}`]) {
      const r = await t.emit('tool_call', { toolCallId: 'x' + open.length + Math.random(), toolName: 'bash', input: { command } }, ctx);
      if (!r?.block || !String(r.reason).includes('human')) open.push(command);
    }
    assert.deepEqual(open, []);
  } finally {
    t.cleanup();
  }
});

// ---- finding 5: what an approval shows cannot hide or disguise part of itself ----
const diskFile = t => join(t.swarmDir, readdirSync(t.swarmDir).find(n => n.endsWith('.json')));
const disk = t => JSON.parse(readFileSync(diskFile(t), 'utf8'));
const writeDisk = (t, sw) => writeFileSync(diskFile(t), JSON.stringify(sw, null, 2));

const SAFE_CASES = ['rm -rf build\u115f/x', 'a\u1160b', 'x\u3164y', 'x\uffa0y', 'rm\u2800-rf', 'a\u034fb', 'rm\u00a0-rf', 'a\u2007b',
  'a\u202fb', 'a\u3000b', 'a\u1680b', 'a\ufe0fb', 'a\u{e0041}b', 'a\u{e0100}b', 'a\u180eb', 'a\u200bb', 'a\u2066b',
  '\u0338rm', 'rm \u0301x', 'a\u0338', 'x \u20d2', 'caf\u00e9', 'cafe\u0301', 'e\u0323\u0302', 'plain ascii $HOME',
  'back\\slash', 'tab\there', 'esc\x1b[2K', 'bidi\u202e', '\u0301', ' \u0338 ', 'a\u0301\u0338'];

test('round 4: terminalSafe escapes blanks, fillers, default-ignorables, overlays and marks with no base (as brain.py)', async () => {
  const { terminalSafe } = await import('../omp-extension/borg/drones.ts');
  for (const s of SAFE_CASES.slice(0, 21)) assert.equal(terminalSafe(s).escaped, true, JSON.stringify(s));
  for (const s of ['caf\u00e9', 'cafe\u0301', 'e\u0323\u0302', 'plain ascii $HOME', 'back\\slash']) {
    assert.deepEqual(terminalSafe(s), { text: s, escaped: false }, JSON.stringify(s));
  }
  const py = spawnSync('python3', ['-I', '-c', `import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("b", sys.argv[1]); b = importlib.util.module_from_spec(spec); spec.loader.exec_module(b)
print(json.dumps([list(b.terminal_safe(s)) for s in json.loads(sys.stdin.read())]))`, new URL('../brain/brain.py', import.meta.url).pathname],
  { input: JSON.stringify(SAFE_CASES), encoding: 'utf8', env: { ...process.env, BRAIN_NO_METRICS: '1' } });
  assert.equal(py.status, 0, py.stderr);
  assert.deepEqual(SAFE_CASES.map(s => { const r = terminalSafe(s); return [r.text, r.escaped]; }), JSON.parse(py.stdout));
});

test('round 4: /drones status shows task titles escaped', async () => {
  const { setupEnv } = await import('./fixtures/borg_env.mjs');
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "title probe"', ctx);
    await t.commands.drones.handler('wave add task "fix\x1b[2K\r\u202eesrever\u3164 docs" --files docs', ctx);
    await t.commands.drones.handler('status', ctx);
    const status = t.notices.at(-1).msg;
    assert.ok(status.includes('fix\\x1b[2K\\r\\u202eesrever\\u3164 docs'), status);
    assert.ok(!/[\x1b\r\u202e\u3164]/.test(status), JSON.stringify(status));
  } finally {
    t.cleanup();
  }
});

test('round 4: /drones approve binds the store\'s blocked command, and refuses one changed since /drones status showed it', async () => {
  const { setupEnv } = await import('./fixtures/borg_env.mjs');
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "gate probe"', ctx);
    await t.commands.drones.handler('wave add task "rm -rf build" --files build', ctx);
    let sw = disk(t);
    const gated = sw.waves[sw.currentWave - 1].tasks.filter(x => x.requiresApproval);
    assert.ok(gated.length >= 1);
    const [first] = gated;
    // Written by a drone's boundary after this session loaded the mission:
    // the approval names (and is bound to) the store's command, also when
    // the store lock is busy and the usual reload before a command is skipped.
    Object.assign(first, { blockedCommand: 'rm -rf ./build/cache', blockedCommandDigest: 'sha256:' + '1'.repeat(64) });
    writeDisk(t, sw);
    const busy = async cmd => { // another process holds the store lock: no reload before the command
      const lock = join(t.swarmDir, '.lock');
      writeFileSync(lock, JSON.stringify({ pid: process.pid, at: new Date().toISOString() }));
      try {
        await t.commands.drones.handler(cmd, ctx);
      } finally {
        rmSync(lock, { force: true });
      }
    };
    await busy('status'); // seen-required: status (still under the busy lock) shows the store's command
    await busy(`approve ${first.id}`);
    assert.match(t.notices.at(-1).msg, new RegExp(`Approved ${first.id}`));
    assert.ok(t.notices.at(-1).msg.includes('rm -rf ./build/cache'), t.notices.at(-1).msg);

    // The operator looks at the command, then the store's command changes: nothing is approved.
    await t.commands.drones.handler('wave add task "rm -rf dist" --files dist', ctx);
    sw = disk(t);
    const second = sw.waves[sw.currentWave - 1].tasks.find(x => x.requiresApproval && !x.approved);
    assert.ok(second, JSON.stringify(sw.waves[sw.currentWave - 1].tasks));
    Object.assign(second, { blockedCommand: 'rm -rf ./dist', blockedCommandDigest: 'sha256:' + '2'.repeat(64) });
    writeDisk(t, sw);
    await t.commands.drones.handler('status', ctx);
    assert.ok(t.notices.at(-1).msg.includes('rm -rf ./dist'), t.notices.at(-1).msg);
    sw = disk(t);
    Object.assign(sw.waves[sw.currentWave - 1].tasks.find(x => x.id === second.id),
      { blockedCommand: 'rm -rf ~', blockedCommandDigest: 'sha256:' + '3'.repeat(64) });
    writeDisk(t, sw);
    await busy(`approve ${second.id}`);
    const refused = t.notices.at(-1);
    assert.equal(refused.level, 'warning', refused.msg);
    assert.match(refused.msg, /Nothing approved/);
    assert.ok(refused.msg.includes('rm -rf ~'), refused.msg);
    assert.notEqual(disk(t).waves[sw.currentWave - 1].tasks.find(x => x.id === second.id).approved, true);
    // Now shown, a second approve binds it.
    await t.commands.drones.handler('status', ctx); // seen-required: operator re-reads status before approving the changed command
    await t.commands.drones.handler(`approve ${second.id}`, ctx);
    assert.match(t.notices.at(-1).msg, new RegExp(`Approved ${second.id}`));
  } finally {
    t.cleanup();
  }
});

// ---- finding 7: an auditor only reviews work of an earlier wave, also without timestamps ----
test('round 4: without timestamps, an auditor of the same wave does not cover a builder (deploy --new refused)', async () => {
  const { setupEnv } = await import('./fixtures/borg_env.mjs');
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 3 --budget 9 same wave', ctx);
    const sw = disk(t);
    const build = sw.waves.flatMap(w => w.tasks).find(x => x.role === 'builder');
    const buildWave = sw.waves.findIndex(w => w.tasks.includes(build));
    for (const w of sw.waves) w.tasks = w.tasks.filter(x => x.role !== 'auditor');
    sw.waves[buildWave].tasks.push({ id: 'a-same', role: 'auditor', title: 'review', status: 'done' });
    build.status = 'done';
    for (const k of ['startedAt', 'finishedAt']) delete build[k];
    writeDisk(t, sw);
    await t.commands.drones.handler('deploy --new replacement', ctx);
    const refused = t.notices.at(-1);
    assert.equal(refused.level, 'warning', refused.msg);
    assert.match(refused.msg, new RegExp(`work no auditor has reviewed \\([^)]*${build.id}`));
  } finally {
    t.cleanup();
  }
});

// ---- finding 6: the main agent's file tools cannot reach the mission store by another name ----
test('round 4: store writes are refused through a hard link, patch text under any key, and file:/abs', async () => {
  const { setupEnv } = await import('./fixtures/borg_env.mjs');
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy "store probe"', ctx);
    await t.commands.drones.handler('stop', ctx);
    const f = diskFile(t);
    linkSync(f, join(t.cwd, 'hard.json'));
    const patch = `*** Begin Patch\n*** Update File: ${f}\n@@\n-a\n+b\n*** End Patch`;
    const udiff = `--- a${f}\n+++ b${f}\n@@ -1 +1 @@\n-a\n+b\n`;
    const calls = [
      ['edit', { path: 'hard.json', old_string: 'a', new_string: 'b' }],
      ['write', { path: join(t.cwd, 'hard.json'), content: '{}' }],
      ['apply_patch', { patch }],
      ['apply_patch', { diff: udiff }],
      ['patch', { patch_text: patch }],
      ['apply_patch', { changes: [{ text: patch }] }],
      ['write', { path: `file:${f}`, content: '{}' }],
    ];
    const open = [];
    for (const [toolName, input] of calls) {
      const r = await t.emit('tool_call', { toolCallId: 'k' + open.length + Math.random(), toolName, input }, ctx);
      if (!r?.block) open.push([toolName, input]);
    }
    assert.deepEqual(open, []);
    // Ordinary files, and a patch of the workspace, stay writable.
    writeFileSync(join(t.cwd, 'a.txt'), 'x');
    linkSync(join(t.cwd, 'a.txt'), join(t.cwd, 'b.txt'));
    for (const [toolName, input] of [['write', { path: 'b.txt', content: 'y' }],
      ['apply_patch', { patch: '*** Begin Patch\n*** Update File: a.txt\n@@\n-x\n+y\n*** End Patch' }],
      ['write', { path: 'notes.md', content: '---\ntitle: x\n---\n--- old\n+++ new\n[link](a.md)\n' }]]) {
      const r = await t.emit('tool_call', { toolCallId: 'o' + Math.random(), toolName, input }, ctx);
      assert.ok(!r?.block, `${toolName} ${JSON.stringify(input)}: ${r?.reason}`);
    }
  } finally {
    t.cleanup();
  }
});
