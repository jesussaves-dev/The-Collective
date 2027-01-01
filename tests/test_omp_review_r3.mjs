// Regression tests for the third independent review (round 3) of the OMP
// side: an early auditor covers no later work, the approval shows the command
// it covers, the mission store is not the main agent's to edit, and the
// subagent-ownership check. Host tests: OMP is stubbed; a SIMULATION.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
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
