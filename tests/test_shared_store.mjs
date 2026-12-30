// OMP side of the one mission store: fields written by the standalone Queen
// (brain swarm / unimatrix) survive OMP reads/writes, and OMP honours the
// operator stop and spending limits recorded there.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { sharedStoreRefusal } from '../omp-extension/borg/drones.ts';

const base = {
  id: 's', goal: 'g', cwd: '/x', active: true, policy: 'go-first', maxConcurrency: 3, maxDispatches: 12,
  maxFailures: 4, autonomy: true, reserveReview: 1, dispatchesUsed: 0, failures: 0, currentWave: 1, waves: [],
  objective: null, lastCheckpoint: null, updatedAt: '',
};

test('OMP honours stop requests and spending limits from the shared store', () => {
  const allow = { allowUnmeteredDrones: true };
  assert.equal(sharedStoreRefusal(base), null);
  assert.match(sharedStoreRefusal({ ...base, stopRequested: true }), /stop requested/);
  assert.match(
    sharedStoreRefusal({ ...base, maxCostUsd: 0.5, usage: { promptTokens: 1, completionTokens: 1, costUsd: 0.5 } }, allow),
    /spending limit/,
  );
  assert.match(
    sharedStoreRefusal({ ...base, maxTokens: 10, usage: { promptTokens: 6, completionTokens: 4, costUsd: 0 } }, allow),
    /token limit/,
  );
  assert.equal(
    sharedStoreRefusal({ ...base, maxCostUsd: 1, usage: { promptTokens: 6, completionTokens: 4, costUsd: 0.2 } }, allow),
    null,
  );
});

test('limits OMP cannot meter are refused, and daily limits hold across missions', async () => {
  const { ledgerToday } = await import('../omp-extension/borg/drones.ts');
  // An OMP drone reports no usage: with any limit set and no opt-in, refuse.
  assert.match(sharedStoreRefusal({ ...base, maxCostUsd: 1 }), /do not report usage/);
  assert.match(sharedStoreRefusal(base, { globalMaxTokensPerDay: 100 }), /do not report usage/);
  const now = new Date('2026-12-30T15:00:00Z');
  const ledger = [
    JSON.stringify({ at: '2026-12-29T23:59:00', swarm: 'old', costUsd: 9, promptTokens: 900 }),
    JSON.stringify({ at: '2026-12-30T01:00:00', swarm: 'a', costUsd: 0.6, promptTokens: 40, completionTokens: 10 }),
    JSON.stringify({ at: '2026-12-30T02:00:00', swarm: 'b', costUsd: 0.5, promptTokens: 30, completionTokens: 20 }),
    '{"at": "2026-12-30T03:00', // torn concurrent append
  ].join('\n');
  const today = ledgerToday(ledger, now);
  assert.deepEqual(today, { costUsd: 1.1, promptTokens: 70, completionTokens: 30 });
  const allow = { allowUnmeteredDrones: true, today };
  assert.match(sharedStoreRefusal(base, { ...allow, globalMaxCostUsdPerDay: 1 }), /Daily spending limit/);
  assert.match(sharedStoreRefusal(base, { ...allow, globalMaxTokensPerDay: 100 }), /Daily token limit/);
  assert.equal(sharedStoreRefusal(base, { ...allow, globalMaxCostUsdPerDay: 2, globalMaxTokensPerDay: 101 }), null);
});

test('hydrateSwarm keeps standalone-Queen fields so OMP writes never drop them', async () => {
  const { hydrateSwarm } = await import('../omp-extension/borg/drones.ts');
  const raw = { ...base, stopRequested: true, maxCostUsd: 2, maxTokens: 9000, taskRetries: 1, origin: 'unimatrix-web',
    usage: { promptTokens: 10, completionTokens: 5, costUsd: 0.01, reported: 1 }, bogus: 'dropped',
    waves: [{ index: 1, name: 'W1', tasks: [{ id: 't', role: 'builder', title: 'x', status: 'pending', held: true, result: 'r' }] }] };
  const sw = hydrateSwarm(JSON.parse(JSON.stringify(raw)), '/x');
  assert.equal(sw.stopRequested, true);
  assert.equal(sw.maxCostUsd, 2);
  assert.equal(sw.maxTokens, 9000);
  assert.equal(sw.origin, 'unimatrix-web');
  assert.equal(sw.usage.costUsd, 0.01);
  assert.equal(sw.waves[0].tasks[0].held, true);
  assert.equal(sw.bogus, undefined);
  assert.equal(hydrateSwarm({ ...raw, maxCostUsd: -1 }, '/x').maxCostUsd, undefined);
  // Recovery state: who drives the mission, and a parked checkpoint.
  const runner = { pid: 4242, boot: 'b-1', start: '99', at: '2026-12-30T00:00:00Z' };
  const kept = hydrateSwarm({ ...raw, runner, parked: { at: '2026-12-30T00:00:01Z', reason: 'interface shut down' } }, '/x');
  assert.deepEqual(kept.runner, runner);
  assert.equal(kept.parked.reason, 'interface shut down');
  assert.equal(hydrateSwarm({ ...raw, runner: { pid: 'x' } }, '/x').runner, undefined);
});

test('a stale OMP copy never erases facts other processes recorded', async () => {
  const { mergeMonotonicFacts } = await import('../omp-extension/borg/drones.ts');
  const task = (over) => ({ id: 't', role: 'builder', title: 'x', status: 'pending', requiresApproval: true, ...over });
  const ours = { ...base, usage: { costUsd: 0.1, promptTokens: 5 },
    waves: [{ index: 1, name: 'W1', tasks: [task({}), task({ id: 'u' }), task({ id: 'v', approved: true })] }] };
  const disk = { ...base, stopRequested: true, usage: { costUsd: 0.3, promptTokens: 2, reported: 1 },
    waves: [{ index: 1, name: 'W1', tasks: [
      task({ approved: true, approvedConsumed: true, usage: { costUsd: 0.2 } }),
      task({ id: 'u', status: 'failed', rejected: true, note: 'rejected by human' }),
      task({ id: 'v', cancelRequested: true }),
    ] }] };
  mergeMonotonicFacts(ours, disk);
  assert.equal(ours.stopRequested, true);
  assert.deepEqual(ours.usage, { costUsd: 0.3, promptTokens: 5, reported: 1 });
  const [t, u, v] = ours.waves[0].tasks;
  assert.equal(t.approved, true);
  assert.equal(t.approvedConsumed, true);
  assert.equal(t.usage.costUsd, 0.2);
  assert.equal(u.rejected, true);
  assert.equal(u.approved, false);
  assert.equal(u.status, 'failed');
  assert.equal(v.approved, true); // our own approval stays; disk adds the cancel
  assert.equal(v.cancelRequested, true);
});

test('a newer human re-approval survives a stale write-back that saw the old one spent', async () => {
  const { mergeMonotonicFacts } = await import('../omp-extension/borg/drones.ts');
  const t = (over) => ({ id: 't', role: 'builder', title: 'x', status: 'pending', requiresApproval: true, ...over });
  const ours = { ...base, waves: [{ index: 1, name: 'W', tasks: [t({ approved: true, approvedConsumed: true, approvedAt: '2026-12-30T10:00:00Z' })] }] };
  const disk = { ...base, waves: [{ index: 1, name: 'W', tasks: [t({ approved: true, approvedAt: '2026-12-30T11:00:00Z', approvedBy: 'web-ui' })] }] };
  mergeMonotonicFacts(ours, disk);
  const [x] = ours.waves[0].tasks;
  assert.equal(x.approved, true);
  assert.equal(x.approvedConsumed, undefined);
  assert.equal(x.approvedAt, '2026-12-30T11:00:00Z');
});
