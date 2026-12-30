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
  assert.equal(sharedStoreRefusal(base), null);
  assert.match(sharedStoreRefusal({ ...base, stopRequested: true }), /stop requested/);
  assert.match(
    sharedStoreRefusal({ ...base, maxCostUsd: 0.5, usage: { promptTokens: 1, completionTokens: 1, costUsd: 0.5 } }),
    /spending limit/,
  );
  assert.match(
    sharedStoreRefusal({ ...base, maxTokens: 10, usage: { promptTokens: 6, completionTokens: 4, costUsd: 0 } }),
    /token limit/,
  );
  assert.equal(
    sharedStoreRefusal({ ...base, maxCostUsd: 1, usage: { promptTokens: 6, completionTokens: 4, costUsd: 0.2 } }),
    null,
  );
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
});
