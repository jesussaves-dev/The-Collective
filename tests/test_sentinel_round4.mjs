// Round 4 (fix/round4-final): the last cheap leftovers of the Sentinel
// execution-boundary classifier and of the OMP store guard. The Python side
// is tests/test_sentinel_round4.py; both are pinned to the round4 section of
// tests/fixtures/classifier-boundary.json and to approval-corpus.json.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync, readdirSync } from 'node:fs';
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
