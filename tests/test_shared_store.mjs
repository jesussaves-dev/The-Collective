// OMP side of the one mission store: fields written by the standalone Queen
// (brain swarm / unimatrix) survive OMP reads/writes, and OMP honours the
// operator stop and spending limits recorded there.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtempSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import register from '../omp-extension/second-brain.ts';
import { hydrateSwarm, mergeMonotonicFacts, sharedStoreRefusal } from '../omp-extension/borg/drones.ts';

const base = {
  id: 's', goal: 'g', cwd: '/x', active: true, policy: 'go-first', maxConcurrency: 3, maxDispatches: 12,
  maxFailures: 4, autonomy: true, reserveReview: 1, dispatchesUsed: 0, failures: 0, currentWave: 1, waves: [],
  objective: null, lastCheckpoint: null, updatedAt: '',
};

test('OMP honours stop requests and spending limits from the shared store', () => {
  const allow = { allowUnmeteredDrones: true };
  assert.equal(sharedStoreRefusal(base), null);
  assert.match(sharedStoreRefusal({ ...base, stopRequested: true }), /stop requested/);
  assert.match(sharedStoreRefusal({ ...base, rehearsal: true }, allow), /rehearsal/);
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

test('an offline session starts no OMP drones', async () => {
  const { offline } = await import('../omp-extension/borg/drones.ts');
  assert.equal(offline({}), false);
  assert.equal(offline({ UNIMATRIX_BASE_URL: 'https://live.example/v1' }), false);
  assert.equal(offline({ UNIMATRIX_BASE_URL: 'http://127.0.0.1.live.example/v1' }), false);
  for (const url of ['http://localhost:1/v1', 'http://127.0.0.1:1', 'http://[::1]:1/v1']) assert.equal(offline({ UNIMATRIX_BASE_URL: url }), true);
  process.env.UNIMATRIX_OFFLINE = '1';
  try {
    assert.match(sharedStoreRefusal(base, { allowUnmeteredDrones: true }), /rehearsal/);
  } finally {
    delete process.env.UNIMATRIX_OFFLINE;
  }
});

test('hydrateSwarm keeps standalone-Queen fields so OMP writes never drop them', async () => {
  const { hydrateSwarm } = await import('../omp-extension/borg/drones.ts');
  const raw = { ...base, stopRequested: true, rehearsal: true, maxCostUsd: 2, maxTokens: 9000, taskRetries: 1, origin: 'unimatrix-web', replaces: 'swarm-a',
    usage: { promptTokens: 10, completionTokens: 5, costUsd: 0.01, reported: 1 }, bogus: 'dropped',
    waves: [{ index: 1, name: 'W1', tasks: [{ id: 't', role: 'builder', title: 'x', status: 'pending', held: true, result: 'r' }] }] };
  const sw = hydrateSwarm(JSON.parse(JSON.stringify(raw)), '/x');
  assert.equal(sw.stopRequested, true);
  assert.equal(sw.maxCostUsd, 2);
  assert.equal(sw.maxTokens, 9000);
  assert.equal(sw.origin, 'unimatrix-web');
  assert.equal(sw.replaces, 'swarm-a');
  assert.equal(sw.usage.costUsd, 0.01);
  assert.equal(sw.waves[0].tasks[0].held, true);
  assert.equal(sw.bogus, undefined);
  assert.equal(hydrateSwarm({ ...raw, maxCostUsd: -1 }, '/x').maxCostUsd, undefined);
  // Recovery state: who drives the mission, and a parked checkpoint.
  const runner = { pid: 4242, boot: 'b-1', start: '99', at: '2026-12-30T00:00:00Z' };
  const kept = hydrateSwarm({ ...raw, runner, parked: { at: '2026-12-30T00:00:01Z', reason: 'interface shut down' } }, '/x');
  assert.deepEqual(kept.runner, runner);
  assert.equal(kept.parked.reason, 'interface shut down');
  // A record nobody can check, and a bare marker, still hold the mission.
  const bad = hydrateSwarm({ ...raw, runner: { pid: 'x' } }, '/x');
  assert.equal(bad.runner, undefined);
  assert.ok(bad.parked);
  assert.ok(hydrateSwarm({ ...raw, parked: true }, '/x').parked);
});

test('a stale OMP copy neither clears nor restores the interrupted marker', async () => {
  const { mergeMonotonicFacts } = await import('../omp-extension/borg/drones.ts');
  const parked = { at: '2027-01-01T00:00:00Z', reason: 'x' };
  const runner = { pid: 4242, boot: 'b' };
  const stale = { ...base, waves: [] };
  mergeMonotonicFacts(stale, { ...base, parked, runner, waves: [] });
  assert.deepEqual([stale.parked, stale.runner], [parked, runner]);
  mergeMonotonicFacts(stale, { ...base, waves: [] });
  assert.equal('parked' in stale || 'runner' in stale, false);
  const resumed = { ...base, waves: [] }; // a person's /drones recover
  mergeMonotonicFacts(resumed, { ...base, parked, runner, waves: [] }, true);
  assert.equal(resumed.parked, undefined);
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

test('hydrateSwarm preserves halt/review/verification/sources and new usage fields', async () => {
  const { hydrateSwarm, mergeMonotonicFacts } = await import('../omp-extension/borg/drones.ts');
  const taskUsage = { promptTokens: 3, estimatedCostUsd: 0.01, costBasis: 'estimated' };
  const raw = {
    ...base, haltKind: 'wave-failed', haltedAt: '2026-12-30T04:05:06Z', checkpoint: { note: 'runner cp', wave: 1 },
    reviewRequired: true, verification: { status: 'unverified', reason: 'pending review', by: ['queen'] },
    sources: ['brain', 'web-ui'], halted: true,
    usage: { promptTokens: 10, completionTokens: 5, costUsd: 0.1, costKnown: true, estimatedCostUsd: 0.25, subscriptionTokens: 100, unknownCostTokens: 5, unreported: 1 },
    waves: [{ index: 1, name: 'W1', tasks: [{ id: 't', role: 'builder', title: 'x', status: 'failed', usage: taskUsage }] }],
  };
  const sw = hydrateSwarm(JSON.parse(JSON.stringify(raw)), '/x');
  assert.equal(sw.haltKind, 'wave-failed');
  assert.equal(sw.haltedAt, '2026-12-30T04:05:06Z');
  assert.deepEqual(sw.checkpoint, { note: 'runner cp', wave: 1 });
  assert.equal(sw.reviewRequired, true);
  assert.deepEqual(sw.verification, { status: 'unverified', reason: 'pending review', by: ['queen'] });
  assert.deepEqual(sw.sources, ['brain', 'web-ui']);
  assert.equal(sw.usage.estimatedCostUsd, 0.25);
  assert.equal(sw.usage.subscriptionTokens, 100);
  assert.equal(sw.usage.unknownCostTokens, 5);
  assert.equal(sw.usage.unreported, 1);
  assert.equal(sw.usage.costKnown, false);
  assert.deepEqual(sw.waves[0].tasks[0].usage, taskUsage);
  assert.equal(hydrateSwarm({ ...raw, haltKind: 'bogus' }, '/x').haltKind, undefined);
  assert.equal(hydrateSwarm({ ...raw, checkpoint: { blob: 'x'.repeat(17000) } }, '/x').checkpoint, undefined);
  assert.equal(hydrateSwarm({ ...raw, checkpoint: [1, 2] }, '/x').checkpoint, undefined);
  assert.equal(hydrateSwarm({ ...raw, verification: { status: 'bogus', reason: 'r', by: [] } }, '/x').verification, undefined);
  assert.deepEqual(hydrateSwarm({ ...raw, sources: ['ok', 7, null] }, '/x').sources, ['ok']);
  const ours = { ...base, halted: true, waves: [{ index: 1, name: 'W', tasks: [{ id: 't', role: 'builder', title: 'x', status: 'failed', usage: { estimatedCostUsd: 0.01, costBasis: 'estimated' } }] }] };
  const disk = { ...base, halted: true, haltKind: 'tokens', haltedAt: '2026-12-30T01:00:00Z', verification: { status: 'unverified', reason: 'disk', by: [] }, waves: [{ index: 1, name: 'W', tasks: [{ id: 't', role: 'builder', title: 'x', status: 'failed', usage: { estimatedCostUsd: 0.02, costBasis: 'subscription' } }] }] };
  mergeMonotonicFacts(ours, disk);
  assert.equal(ours.haltKind, 'tokens');
  assert.equal(ours.verification.reason, 'disk');
  assert.equal(ours.waves[0].tasks[0].usage.costBasis, 'subscription');
  assert.equal(ours.waves[0].tasks[0].usage.estimatedCostUsd, 0.02);
});

test('ledgerToday counts outstanding reservations only, skips queen rows and bad numbers', async () => {
  const { ledgerToday } = await import('../omp-extension/borg/drones.ts');
  const now = new Date('2026-12-30T15:00:00Z');
  const at = '2026-12-30T02:00:00';
  const rows = [
    JSON.stringify({ kind: 'reserve', id: 'old', at: '2026-12-29T23:00:00', reservedTokens: 999 }),
    JSON.stringify({ kind: 'call', id: 'c1', at, promptTokens: 10, completionTokens: 5, costUsd: 0.1 }),
    JSON.stringify({ kind: 'reserve', id: 'out', at, reservedTokens: 40 }),
    JSON.stringify({ kind: 'reserve', id: 'settled-call', at, reservedTokens: 30 }),
    JSON.stringify({ kind: 'call', id: 'settled-call', at, promptTokens: 7, completionTokens: 3, costUsd: 0.02 }),
    JSON.stringify({ kind: 'reserve', id: 'settled-release', at, reservedTokens: 20 }),
    JSON.stringify({ kind: 'release', id: 'settled-release', at }),
    JSON.stringify({ kind: 'call', id: 'dup', at, promptTokens: 1, completionTokens: 0, costUsd: 0 }),
    JSON.stringify({ kind: 'reserve', id: 'dup', at, reservedTokens: 15 }),
    JSON.stringify({ kind: 'queen', at, queenPromptTokens: 500, queenCompletionTokens: 500, promptTokens: 500 }),
    '{"kind":"call","id":"neg","at":"2026-12-30T02:00:00","promptTokens":-9,"completionTokens":2,"costUsd":-1}',
    '{"kind":"call","id":"inf","at":"2026-12-30T02:00:00","promptTokens":1e999,"completionTokens":0,"costUsd":0}',
    JSON.stringify({ kind: 'reserve', id: 'neg-res', at, reservedTokens: -50 }),
  ].join('\n');
  assert.deepEqual(ledgerToday(rows, now), { costUsd: 0.1 + 0.02, promptTokens: 73, completionTokens: 10 });
});

test('refusal halt kinds and contract status labels', async () => {
  const { haltKindForRefusal, swarmStatusLabel } = await import('../omp-extension/borg/drones.ts');
  assert.equal(haltKindForRefusal(sharedStoreRefusal({ ...base, maxCostUsd: 1 })), null); // unmetered: block only, never halt
  assert.equal(haltKindForRefusal(sharedStoreRefusal({ ...base, maxTokens: 10, usage: { promptTokens: 10, completionTokens: 0, costUsd: 0 } }, { allowUnmeteredDrones: true })), 'tokens');
  assert.equal(haltKindForRefusal(sharedStoreRefusal({ ...base, maxCostUsd: 0.5, usage: { promptTokens: 0, completionTokens: 0, costUsd: 0.5 } }, { allowUnmeteredDrones: true })), 'cost');
  assert.equal(haltKindForRefusal(sharedStoreRefusal({ ...base, stopRequested: true })), null);
  const done = [{ index: 1, name: 'W', tasks: [{ id: 't', role: 'builder', title: 'x', status: 'done' }] }];
  const open = [{ index: 1, name: 'W', tasks: [{ id: 't', role: 'builder', title: 'x', status: 'pending' }] }];
  const mk = (over) => ({ ...base, waves: done, ...over });
  assert.equal(swarmStatusLabel(mk({ active: true, reviewRequired: true })), 'ACTIVE');
  assert.equal(swarmStatusLabel(mk({ active: false, halted: true, reviewRequired: true })), 'HALTED');
  assert.equal(swarmStatusLabel(mk({ active: false })), 'COMPLETE');
  assert.equal(swarmStatusLabel(mk({ active: false, reviewRequired: true, verification: { status: 'verified', reason: '', by: [] } })), 'COMPLETE');
  assert.equal(swarmStatusLabel(mk({ active: false, reviewRequired: true, verification: { status: 'rejected', reason: 'no', by: ['qa'] } })), 'REJECTED');
  assert.equal(swarmStatusLabel(mk({ active: false, reviewRequired: true, verification: { status: 'unverified', reason: '', by: [] } })), 'UNVERIFIED');
  assert.equal(swarmStatusLabel(mk({ active: false, reviewRequired: true })), 'UNVERIFIED');
  assert.equal(swarmStatusLabel({ ...base, active: false, waves: open, reviewRequired: true }), 'STAGED');
});

function setupHarness() {
  const root = mkdtempSync(join(tmpdir(), 'collective-shared-'));
  const cwd = join(root, 'ws');
  const swarmDir = join(root, 'index', 'swarms');
  mkdirSync(cwd, { recursive: true });
  mkdirSync(swarmDir, { recursive: true });
  process.env.BORG_SWARM_DIR = swarmDir;
  const events = {}, commands = {}, entries = [], notices = [];
  const pi = {
    setLabel() {}, registerTool() {},
    on(name, fn) { (events[name] ??= []).push(fn); },
    registerCommand(name, def) { commands[name] = def; },
    appendEntry(customType, data) { entries.push({ type: 'custom', customType, data }); },
    async exec() { return { stdout: '', stderr: '', code: 1 }; },
  };
  register(pi);
  const makeCtx = () => ({
    cwd,
    model: { provider: 'antigravity-cli', id: 'gemini-4-neon' },
    sessionManager: { getBranch: () => entries, getSessionId: () => 'sess-1', getEntries: () => entries },
    ui: { notify(msg, level = 'info') { notices.push({ msg, level }); } },
  });
  const emit = async (name, event, ctx) => {
    let last;
    for (const fn of events[name] ?? []) { const r = await fn(event, ctx); if (r !== undefined) last = r; }
    return last;
  };
  const diskFile = () => join(swarmDir, readdirSync(swarmDir).find(x => x.endsWith('.json')));
  const disk = () => JSON.parse(readFileSync(diskFile(), 'utf8'));
  const writeDisk = (sw) => writeFileSync(diskFile(), JSON.stringify(sw, null, 2));
  const spawn = async (ctx, tc, agent = 'scout') => {
    await emit('tool_call', { toolCallId: tc, toolName: 'task', input: { tasks: [{ agent, task: 'do work' }] } }, ctx);
    return emit('before_subagent_spawn', { agent, patterns: ['antigravity-cli/gemini-4-hydrogen:low'], parentToolCallId: tc, itemIndex: 0 }, ctx);
  };
  return { root, cwd, swarmDir, commands, notices, makeCtx, emit, disk, writeDisk, spawn, cleanup: () => rmSync(root, { recursive: true, force: true }) };
}

test('a wave finishing with failures halts the mission; status shows it and recover clears the halt', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 --failures 3 failure wave goal', ctx);
    const sp = await t.spawn(ctx, 'wf-tc-1');
    assert.equal(sp?.block, undefined);
    await t.emit('tool_execution_end', { toolCallId: 'wf-tc-1', toolName: 'task', isError: false, result: { details: { results: [{ index: 0, status: 'failed' }] } } }, ctx);
    await new Promise(r => setTimeout(r, 60));
    const sw = t.disk();
    assert.equal(sw.currentWave, 1);
    assert.equal(sw.active, false);
    assert.equal(sw.halted, true);
    assert.equal(sw.haltKind, 'wave-failed');
    assert.equal(typeof sw.haltedAt, 'string');
    assert.match(sw.haltReason, /Wave 1 finished with failed tasks \(w1-gather\)/);
    assert.match(sw.lastCheckpoint, /Wave 1 finished with failed tasks \(w1-gather\)/);
    assert.deepEqual({ status: sw.verification.status, by: sw.verification.by }, { status: 'unverified', by: [] });
    await t.commands.drones.handler('status', ctx);
    const status = t.notices.at(-1).msg;
    assert.match(status, /\[HALTED\]/);
    assert.match(status, /haltKind: wave-failed/);
    assert.match(status, /verification: unverified/);
    t.writeDisk({ ...t.disk(), checkpoint: { note: 'runner cp' } });
    await t.commands.drones.handler('recover', ctx);
    const rec = t.disk();
    assert.equal(rec.active, true);
    assert.equal(rec.halted, false);
    assert.equal(rec.haltKind ?? null, null);
    assert.equal(rec.haltedAt ?? null, null);
    assert.equal(rec.verification, undefined);
    assert.equal(rec.checkpoint ?? null, null);
  } finally {
    t.cleanup();
  }
});

test('quoted evidence of an OMP drone is compared with its source, and a false quotation stays on record', async () => {
  const t = setupHarness();
  try {
    writeFileSync(join(t.cwd, 'a.txt'), 'first line here\nsecond line here\n');
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 --failures 3 evidence goal', ctx);
    await t.spawn(ctx, 'ev-tc-1');
    const output = 'Two lines.\nEVIDENCE: a.txt:2 "second line here"\nEVIDENCE: a.txt:1 "a line nobody wrote"\nOUTCOME: ANSWERED';
    await t.emit('tool_execution_end', { toolCallId: 'ev-tc-1', toolName: 'task', isError: false, result: { details: { results: [{ index: 0, status: 'completed', output }] } } }, ctx);
    await new Promise(r => setTimeout(r, 60));
    const task = t.disk().waves[0].tasks[0];
    assert.equal(task.status, 'done');
    assert.deepEqual(task.receipts.map(r => [r.v, r.kind, r.file, r.line, r.authentic]),
      [[1, 'file', 'a.txt', 2, true], [1, 'file', 'a.txt', undefined, false]]);
    assert.ok(!JSON.stringify(t.disk()).includes('OUTCOME: ANSWERED'));
  } finally {
    t.cleanup();
  }
});

test('spending refusal at spawn halts only when no drone of the mission is running', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 2 --budget 9 --failures 3 refusal goal', ctx);
    const sp1 = await t.spawn(ctx, 'rf-tc-1');
    assert.equal(sp1?.block, undefined);
    writeFileSync(join(t.root, 'index', 'borg-settings.json'), JSON.stringify({ allowUnmeteredDrones: true }));
    t.writeDisk({ ...t.disk(), maxTokens: 10, usage: { promptTokens: 10, completionTokens: 0, costUsd: 0 } });
    const blocked = await t.spawn(ctx, 'rf-tc-2');
    assert.equal(blocked?.block, true);
    assert.match(blocked.reason, /token limit/);
    let sw = t.disk();
    assert.equal(sw.active, true);
    assert.equal(sw.halted ?? false, false);
    assert.equal(sw.haltKind ?? null, null);
    await t.emit('tool_execution_end', { toolCallId: 'rf-tc-1', toolName: 'task', isError: false, result: { details: { results: [{ index: 0, status: 'completed' }] } } }, ctx);
    await new Promise(r => setTimeout(r, 30));
    const blocked2 = await t.spawn(ctx, 'rf-tc-3');
    assert.equal(blocked2?.block, true);
    sw = t.disk();
    assert.equal(sw.active, false);
    assert.equal(sw.halted, true);
    assert.equal(sw.haltKind, 'tokens');
    assert.equal(typeof sw.haltedAt, 'string');
    assert.equal(sw.verification.status, 'unverified');
  } finally {
    t.cleanup();
  }
});

test('unmetered refusal at spawn only blocks the spawn; it never halts the mission', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 --failures 3 unmetered goal', ctx);
    t.writeDisk({ ...t.disk(), maxCostUsd: 1 });
    const blocked = await t.spawn(ctx, 'um-tc-1');
    assert.equal(blocked?.block, true);
    assert.match(blocked.reason, /do not report usage/);
    const sw = t.disk();
    assert.equal(sw.active, true);
    assert.equal(sw.halted ?? false, false);
    assert.equal(sw.haltKind ?? null, null);
    assert.equal(sw.verification, undefined);
  } finally {
    t.cleanup();
  }
});

test('a retried task does not keep the report of the attempt before', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 --failures 3 retry goal', ctx);
    const sw = t.disk();
    Object.assign(sw.waves[0].tasks[0], { status: 'pending', result: 'refused report', reportChecked: true });
    t.writeDisk(sw);
    assert.equal((await t.spawn(ctx, 'rt-tc-1'))?.block, undefined);
    const task = t.disk().waves[0].tasks[0];
    assert.equal(task.status, 'running');
    assert.equal(task.result, undefined);
    assert.equal(task.reportChecked, undefined);
  } finally {
    t.cleanup();
  }
});

test('an OMP write keeps the newer metering of a Python drone, and estimates count as spending', async () => {
  const { mergeMonotonicFacts, ledgerToday } = await import('../omp-extension/borg/drones.ts');
  const sw = (task) => ({ waves: [{ index: 1, name: 'w', tasks: [{ id: 'a', role: 'builder', title: 't', status: 'running', ...task }] }] });
  const ours = sw({ meter: { calls: 1, promptTokens: 10 }, tokenBudget: 100 });
  mergeMonotonicFacts(ours, sw({ meter: { calls: 3, promptTokens: 30 }, tokenBudget: 200 }));
  assert.deepEqual(ours.waves[0].tasks[0].meter, { calls: 3, promptTokens: 30 });
  assert.equal(ours.waves[0].tasks[0].tokenBudget, 200);
  const row = JSON.stringify({ kind: 'call', id: 'x', at: '2026-12-30T12:00:00Z', estimatedCostUsd: 0.5 });
  assert.equal(ledgerToday(row, new Date('2026-12-30T13:00:00Z')).costUsd, 0.5);
});

test('budget grants: a mission allowance is its own, a day extension adds to what was used, damage grants nothing', async () => {
  const { budgetGrants, withGrants } = await import('../omp-extension/borg/drones.ts');
  const now = new Date('2026-12-31T05:00:00Z');
  const row = (at, swarm, n) => JSON.stringify({ at, swarm, promptTokens: n, completionTokens: 0 });
  const ledger = [row('2026-12-31T01:00:00.000000+00:00', 'other', 200), row('2026-12-31T04:00:00.000000+00:00', 'm', 30)].join('\n');
  const grant = o => JSON.stringify({ kind: 'grant', id: 'a', pool: 'global', at: '2026-12-31T03:00:00.000000+00:00',
    until: '2027-01-01T03:00:00.000000+00:00', tokens: 100, usedTokens: 200, ...o });
  const limits = { globalMaxTokensPerDay: 60 };
  const eff = (text, mission) => {
    const l = withGrants(limits, budgetGrants(text), ledger, mission, now);
    return [l.globalMaxTokensPerDay, l.today.promptTokens];
  };
  assert.deepEqual(eff('', 'm'), [60, 230]);
  assert.deepEqual(eff(grant({ mission: 'm' }), 'm'), [100, 30]);
  assert.deepEqual(eff(grant({ mission: 'm' }), 'x'), [60, 200]);
  assert.deepEqual(eff(grant({ mission: null }), 'x'), [300, 230]);
  const revoke = JSON.stringify({ kind: 'revoke', id: 'a', at: '2026-12-31T04:30:00.000000+00:00' });
  assert.deepEqual(eff(`${grant({ mission: null })}\n${revoke}`, 'x'), [60, 230]);
  // A call stays in the pool it was reserved from.
  const kind = (at, k, id, o) => JSON.stringify({ at: `2026-12-31T${at}:00.000000+00:00`, kind: k, id, swarm: 'm', ...o });
  const calls = [kind('02:00', 'reserve', 'e', { reservedTokens: 9 }), kind('03:30', 'call', 'e', { promptTokens: 8 }),
    kind('04:00', 'reserve', 'l', { reservedTokens: 5 }), kind('04:40', 'call', 'l', { promptTokens: 5 })].join('\n');
  assert.equal(withGrants(limits, budgetGrants(`${grant({ mission: 'm' })}\n${revoke}`), calls, 'x', now).today.promptTokens, 8);
  for (const bad of [{ tokens: -1 }, { tokens: 1.5 }, { tokens: 1e9 }, { tokens: '9' }, { at: 'x' }, { pool: 'queen' }, { mission: 5 },
    { until: '2026-12-31T04:00:00.000000+00:00' }]) assert.deepEqual(eff(grant({ mission: null, ...bad }), 'x'), [60, 230], JSON.stringify(bad));
});

// Deploy a mission, put `settings` in index/borg-settings.json (or a directory
// there when `dir`, or a usage ledger), then try to spawn one drone.
async function spawnAttempt(label, { settings = null, ledger = null, dir = false } = {}) {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 --failures 3 limits goal', ctx);
    const settingsPath = join(t.root, 'index', 'borg-settings.json');
    if (dir) mkdirSync(settingsPath);
    else if (settings !== null) writeFileSync(settingsPath, settings);
    if (ledger !== null) writeFileSync(join(t.swarmDir, 'usage-ledger.jsonl'), ledger);
    const sp = await t.spawn(ctx, `lim-${label}`);
    return { sp, sw: t.disk() };
  } finally {
    t.cleanup();
  }
}

test('daily drone limits fail closed on unreadable or invalid borg-settings.json, and valid/no-limit values still work', async () => {
  // Missing settings: the normal defaults (no global limits) — spawn allowed.
  assert.equal((await spawnAttempt('missing')).sp?.block, undefined);
  // The documented no-limit value is null (brain.py's None) for both limits.
  assert.equal((await spawnAttempt('nulls', {
    settings: JSON.stringify({ globalMaxTokensPerDay: null, globalMaxCostUsdPerDay: null }),
  })).sp?.block, undefined);
  // Explicit valid values under today's usage still allow the spawn.
  assert.equal((await spawnAttempt('valid', {
    settings: JSON.stringify({ globalMaxTokensPerDay: 60000, globalMaxCostUsdPerDay: 2, allowUnmeteredDrones: true }),
  })).sp?.block, undefined);

  // Settings that are there but cannot be read, or a limit that is not a
  // valid number, collapse to the refusing limits ($0/day, 1 token/day)
  // instead of lifting the limit: the spawn is refused as unmetered and
  // the mission is not halted (nothing was spent).
  const broken = [
    ['torn', '{"globalMaxTokensPerDay": 60000,'],
    ['array', '[]'],
    ['negcost', JSON.stringify({ globalMaxCostUsdPerDay: -1 })],
    ['strcost', JSON.stringify({ globalMaxCostUsdPerDay: '1' })],
    ['strtok', JSON.stringify({ globalMaxTokensPerDay: '60000' })],
    ['inf', '{"globalMaxTokensPerDay": 1e999}'], // JSON number overflow: not finite
    ['nan', '{"globalMaxCostUsdPerDay": NaN}'], // not JSON at all
    ['frac', JSON.stringify({ globalMaxTokensPerDay: 1.5 })],
    ['zero', JSON.stringify({ globalMaxTokensPerDay: 0 })],
    ['bool', JSON.stringify({ globalMaxTokensPerDay: true })],
    // One bad limit poisons both, even beside a valid limit and the opt-in.
    ['mixed', JSON.stringify({ globalMaxTokensPerDay: '60000', globalMaxCostUsdPerDay: 5, allowUnmeteredDrones: true })],
  ];
  for (const [label, settings] of broken) {
    const { sp, sw } = await spawnAttempt(label, { settings });
    assert.equal(sp?.block, true, label);
    assert.match(sp.reason, /do not report usage/, label);
    assert.equal(sw.active, true, label);
    assert.equal(sw.halted ?? false, false, label);
  }
  // Unreadable: a directory where the settings file should be.
  assert.equal((await spawnAttempt('dir', { dir: true })).sp?.block, true);

  // Explicit valid values are honoured exactly, against today's ledger.
  const today = new Date().toISOString().slice(0, 10);
  const row = (o) => JSON.stringify({ at: `${today}T01:00:00Z`, swarm: 'other', promptTokens: 0, completionTokens: 0, costUsd: 0, ...o }) + '\n';
  const overTokens = await spawnAttempt('overtok', {
    settings: JSON.stringify({ globalMaxTokensPerDay: 60000, allowUnmeteredDrones: true }),
    ledger: row({ promptTokens: 70000 }),
  });
  assert.match(overTokens.sp.reason, /Daily token limit reached across all missions \(70000\/60000\)/);
  const overCost = await spawnAttempt('overcost', {
    settings: JSON.stringify({ globalMaxCostUsdPerDay: 2, allowUnmeteredDrones: true }),
    ledger: row({ costUsd: 3 }),
  });
  assert.match(overCost.sp.reason, /Daily spending limit reached across all missions \(\$3\.0000 of \$2\.0000\)/);

  // The refusing values broken settings collapse to: $0/day refuses even at
  // $0 used; 1 token/day refuses at 1 used and allows 0.
  const zeroToday = { costUsd: 0, promptTokens: 0, completionTokens: 0 };
  assert.match(
    sharedStoreRefusal(base, { allowUnmeteredDrones: true, globalMaxCostUsdPerDay: 0, today: zeroToday }),
    /Daily spending limit/,
  );
  assert.match(
    sharedStoreRefusal(base, { allowUnmeteredDrones: true, globalMaxCostUsdPerDay: 5, globalMaxTokensPerDay: 1, today: { ...zeroToday, promptTokens: 1 } }),
    /Daily token limit/,
  );
  assert.equal(
    sharedStoreRefusal(base, { allowUnmeteredDrones: true, globalMaxCostUsdPerDay: 5, globalMaxTokensPerDay: 1, today: zeroToday }),
    null,
  );
});

test('an agent write to index/borg-settings.json is refused however the path is spelled; ordinary project writes pass', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 --failures 3 settings guard goal', ctx);
    const write = (path, content = '{}') =>
      t.emit('tool_call', { toolCallId: `sg-${Math.random()}`, toolName: 'write', input: { path, content } }, ctx);
    for (const path of [
      join(t.root, 'index', 'borg-settings.json'), // absolute: the real settings file
      'index/borg-settings.json', // relative
      'borg-settings.json',
      '../index/borg-settings.json', // through ..
      join(t.cwd, '..', 'index', 'borg-settings.json'),
    ]) {
      const r = await write(path);
      assert.equal(r?.block, true, path);
      assert.match(r.reason, /mission settings are a human act/, path);
    }
    assert.equal((await write(join(t.cwd, 'src', 'notes.md')))?.block, undefined);
    assert.equal((await write('notes.md'))?.block, undefined);
    // Content merely mentioning the name is not a path to it.
    assert.equal((await write('notes.md', 'see borg-settings.json'))?.block, undefined);
  } finally {
    t.cleanup();
  }
});

test('/drones stop releases the session, holds the Queen in the store, and only a resume ends it', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('stop', ctx);
    assert.match(t.notices.at(-1).msg, /nothing holds the Queen/);
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 stop goal', ctx);
    const before = t.disk();
    await t.commands.drones.handler('stop', ctx);
    const sw = t.disk();
    assert.deepEqual([sw.active, sw.halted, sw.stopRequested, sw.haltKind, sw.routingReleased], [false, true, true, 'stopped', true]);
    assert.match(t.notices.at(-1).msg, /Queen starts no mission/);
    assert.equal(await t.spawn(ctx, 'st-1'), undefined); // default routing
    // a stale copy of another session cannot reopen it
    const stale = { ...before };
    mergeMonotonicFacts(stale, sw);
    assert.deepEqual([stale.active, stale.halted, stale.haltKind, stale.routingReleased], [false, true, 'stopped', true]);
    await t.commands.drones.handler('stop', ctx);
    assert.equal(t.disk().haltReason, sw.haltReason);
    await t.commands.drones.handler('recover', ctx);
    const back = t.disk();
    assert.deepEqual([back.active, back.halted, back.stopRequested, back.routingReleased], [true, false, undefined, undefined]);
    assert.equal((await t.spawn(ctx, 'st-2'))?.block, undefined);
  } finally {
    t.cleanup();
  }
});

test('/drones stop keeps a drone that is still at work contained until it has reported', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    const sub = { ...ctx, agent: { kind: 'sub' } };
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 stop at work', ctx);
    assert.equal((await t.spawn(ctx, 'aw-1'))?.block, undefined);
    await t.commands.drones.handler('stop', ctx);
    assert.match(t.notices.at(-1).msg, /1 drone\(s\) still at work/);
    assert.deepEqual([t.disk().stopRequested, t.disk().routingReleased], [true, undefined]);
    const push = { toolCallId: 'aw-push', toolName: 'bash', input: { command: 'git push' } };
    assert.match((await t.emit('tool_call', push, sub))?.reason ?? '', /the operator stopped this mission/);
    assert.equal((await t.spawn(ctx, 'aw-2'))?.block, true);
    // another session has nothing at work and releases the mission: this one still has a drone
    t.writeDisk({ ...t.disk(), routingReleased: true });
    assert.equal((await t.spawn(ctx, 'aw-4'))?.block, true);
    assert.equal((await t.emit('tool_call', { ...push, toolCallId: 'aw-push2' }, sub))?.block, true);
    await t.emit('tool_execution_end', { toolCallId: 'aw-1', toolName: 'task', isError: false, result: { details: { results: [{ index: 0, status: 'completed', output: 'x' }] } } }, ctx);
    const sw = t.disk();
    assert.deepEqual([sw.active, sw.halted, sw.stopRequested, sw.haltKind, sw.routingReleased], [false, true, true, 'stopped', true]);
    assert.notEqual(sw.waves[0].tasks[0].status, 'running');
    assert.equal(await t.spawn(ctx, 'aw-3'), undefined);
  } finally {
    t.cleanup();
  }
});

test('no other mission takes the guard off a drone at work, and settling its task by hand does not either', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    const sub = { ...ctx, agent: { kind: 'sub' } };
    const push = async (id) => (await t.emit('tool_call', { toolCallId: id, toolName: 'bash', input: { command: 'git push' } }, sub))?.block;
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 guarded', ctx);
    assert.equal((await t.spawn(ctx, 'gw-1'))?.block, undefined);
    const { id, waves } = t.disk();
    // A halted mission of its own, not a second claim on this drone's task:
    // a task recorded running would (rightly) hold a later deploy --new (A-1).
    const other = { ...t.disk(), id: 'other', active: false, halted: true,
      waves: waves.map(w => ({ ...w, tasks: w.tasks.map(({ ownerPid, ownerSession, heartbeatAt, startedAt, jobId, ...x }) => ({ ...x, status: 'pending' })) })) };
    writeFileSync(join(t.swarmDir, 'other.json'), JSON.stringify(other));
    const mission = () => JSON.parse(readFileSync(join(t.swarmDir, `${id}.json`), 'utf8'));
    for (const stopped of [false, true]) {
      if (stopped) {
        await t.commands.drones.handler(`wave fail ${waves[0].tasks[0].id} given up`, ctx);
        await t.commands.drones.handler('stop', ctx);
        assert.match(t.notices.at(-1).msg, /1 drone\(s\) still at work/);
      }
      for (const cmd of ['plan next', 'deploy --new next', 'recover other']) {
        await t.commands.drones.handler(cmd, ctx);
        assert.match(t.notices.at(-1).msg, /refused: 1 drone\(s\)/, cmd);
        assert.equal(await push(`gw-${stopped}-${cmd}`), true, cmd);
      }
      assert.deepEqual([mission().active, mission().routingReleased], [!stopped, undefined]);
    }
    await t.emit('tool_execution_end', { toolCallId: 'gw-1', toolName: 'task', isError: false, result: { details: { results: [{ index: 0, status: 'failed', output: 'x' }] } } }, ctx);
    assert.deepEqual([mission().routingReleased, mission().failures], [true, 1]); // the failure counted once
    await t.commands.drones.handler('deploy --new next', ctx);
    assert.match(t.notices.at(-1).msg, /DEPLOYED/);
  } finally {
    t.cleanup();
  }
});

test('a mission that ends while a drone of it is at work keeps it guarded and can still be stopped', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    const push = { toolCallId: 'me-push', toolName: 'bash', input: { command: 'git push' } };
    const sub = { ...ctx, agent: { kind: 'sub' } };
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 ends early', ctx);
    assert.equal((await t.spawn(ctx, 'me-1'))?.block, undefined);
    while (t.disk().active) {
      const { waves, currentWave } = t.disk();
      for (const task of waves[currentWave - 1].tasks) await t.commands.drones.handler(`wave done ${task.id}`, ctx);
      await t.commands.drones.handler('wave next', ctx);
    }
    assert.equal(t.disk().halted, false);
    assert.equal((await t.emit('tool_call', push, sub))?.block, true);
    assert.equal(await t.spawn(ctx, 'me-2'), undefined); // an ended mission routes nothing, its rules hold for every drone here
    assert.equal((await t.emit('tool_call', push, sub))?.block, true);
    await t.commands.drones.handler('stop', ctx);
    assert.match(t.notices.at(-1).msg, /1 drone\(s\) still at work/);
    const asked = { ...ctx, agent: { kind: 'sub', id: 'later' } }; // a halt answer is kept for a second per drone
    assert.match((await t.emit('tool_call', push, asked))?.reason ?? '', /the operator stopped this mission/);
    await t.emit('tool_execution_end', { toolCallId: 'me-1', toolName: 'task', isError: false, result: { details: { results: [{ index: 0, status: 'completed', output: 'x' }] } } }, ctx);
    assert.equal(await t.spawn(ctx, 'me-3'), undefined);
  } finally {
    t.cleanup();
  }
});

test('moving in the session tree keeps the guard on drones at work; after /new it drains until the drone reports', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    const sub = (id) => ({ ...ctx, agent: { kind: 'sub', id } });
    const push = { toolCallId: 'tr-push', toolName: 'bash', input: { command: 'git push' } };
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 tree move', ctx);
    assert.equal((await t.spawn(ctx, 'tr-1'))?.block, undefined);
    await t.emit('tool_execution_end', { toolCallId: 'tr-1', toolName: 'task', isError: false, result: { details: { async: { state: 'running', jobId: 'job-tr' } } } }, ctx);
    const elsewhere = { ...ctx, sessionManager: { ...ctx.sessionManager, getBranch: () => [], getSessionId: () => ctx.sessionManager.getSessionId() } };
    await t.emit('session_before_tree', {}, ctx);
    await t.emit('session_tree', {}, elsewhere); // to an entry before the deploy
    assert.equal((await t.emit('tool_call', push, sub('a')))?.block, true);
    await t.commands.drones.handler('deploy --new next', elsewhere);
    assert.match(t.notices.at(-1).msg, /refused: 1 drone\(s\)/);
    await t.commands.drones.handler('stop', elsewhere);
    assert.match(t.notices.at(-1).msg, /1 drone\(s\) still at work/);
    assert.match((await t.emit('tool_call', push, sub('b')))?.reason ?? '', /the operator stopped this mission/);
    const fresh = { ...elsewhere, sessionManager: { ...elsewhere.sessionManager, getSessionId: () => 'after-new' } };
    await t.emit('session_before_switch', { reason: 'new' }, elsewhere);
    await t.emit('session_switch', { reason: 'new' }, fresh);
    // /new is expected to cancel the job, but nothing here proves it did: a
    // subagent may be that drone, so the stopped mission still holds it (B-7).
    assert.match((await t.emit('tool_call', push, { ...fresh, agent: { kind: 'sub', id: 'c' } }))?.reason ?? '', /the operator stopped this mission/);
    const left = t.disk();
    assert.equal(left.stopRequested, true);
    assert.equal(left.routingReleased, true);
    assert.ok(left.waves.flatMap((w) => w.tasks).every((k) => k.status === 'pending'));
    // Its report, seen in the new session, ends the draining guard.
    await t.emit('tool_execution_end', { toolCallId: 'w-1', toolName: 'wait', isError: false, result: { details: { jobs: [{ jobId: 'job-tr', status: 'cancelled' }] } } }, fresh);
    assert.equal(await t.emit('tool_call', push, { ...fresh, agent: { kind: 'sub', id: 'd' } }), undefined);
    assert.ok(t.disk().waves.flatMap((w) => w.tasks).every((k) => k.status === 'pending'));
  } finally {
    t.cleanup();
  }
});

test('/drones recover takes the mission as the store has it, not as this session left it', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 stale recover', ctx);
    await t.commands.drones.handler('stop', ctx);
    const sw = t.disk();
    sw.waves[0].tasks[0].status = 'done';
    t.writeDisk({ ...sw, dispatchesUsed: 3, currentWave: 2 });
    await t.commands.drones.handler('recover', ctx);
    const back = t.disk();
    assert.deepEqual([back.active, back.currentWave, back.dispatchesUsed, back.waves[0].tasks[0].status], [true, 2, 3, 'done']);
  } finally {
    t.cleanup();
  }
});

test("the Queen's own stop survives an OMP write, and the operator's stop takes it over", async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 corrected by the Queen', ctx);
    const queens = { ...t.disk(), origin: 'queen', active: false, halted: true, stopRequested: true, haltKind: 'stopped', stoppedBy: 'queen' };
    const kept = hydrateSwarm(queens, t.cwd);
    mergeMonotonicFacts(kept, queens);
    assert.equal(kept.stoppedBy, 'queen');
    // the operator stopped it meanwhile: a stale copy cannot give it back to her
    mergeMonotonicFacts(kept, { ...queens, stoppedBy: undefined });
    assert.equal(kept.stoppedBy, undefined);
    t.writeDisk(queens);
    await t.commands.drones.handler('stop', ctx);
    assert.deepEqual([t.disk().stopRequested, t.disk().stoppedBy], [true, undefined]);
    t.writeDisk(queens);
    await t.commands.drones.handler('recover', ctx);
    assert.deepEqual([t.disk().active, t.disk().stoppedBy], [true, undefined]);
    t.writeDisk({ ...queens, dispatchesUsed: 5 });
    await t.commands.drones.handler('recover', ctx);
    assert.deepEqual([t.disk().active, t.disk().halted, t.disk().stoppedBy], [false, true, undefined]);
  } finally {
    t.cleanup();
  }
});

test('/drones stop takes the mission at work, not a reading job or an ended mission of this session', async () => {
  for (const mine of [{ origin: 'queen-drone' }, { active: false, halted: true, haltKind: 'breaker' }]) {
    const t = setupHarness();
    try {
      const ctx = t.makeCtx();
      await t.commands.drones.handler('deploy --concurrency 1 --budget 5 own', ctx);
      const own = t.disk();
      t.writeDisk({ ...own, ...mine });
      const file = join(t.swarmDir, 'queens.json');
      writeFileSync(file, JSON.stringify({ ...own, id: 'queens', origin: 'queen' }));
      await t.commands.drones.handler('stop', ctx);
      const q = JSON.parse(readFileSync(file, 'utf8'));
      assert.deepEqual([q.active, q.halted, q.stopRequested], [false, true, true]);
    } finally {
      t.cleanup();
    }
  }
});

test('/drones stop reaches a mission this session never saw, and a finished one stays finished', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 other goal', ctx);
    const own = t.disk();
    t.writeDisk({ ...own, active: false });
    await t.commands.drones.handler('stop', ctx);
    assert.ok(!t.disk().halted && !t.disk().stopRequested);
    writeFileSync(join(t.swarmDir, 'queens.json'), JSON.stringify({ ...own, id: 'queens', origin: 'queen', halted: true, active: false, haltKind: 'breaker', haltReason: 'three failures' }));
    await t.commands.drones.handler('stop', ctx);
    const q = JSON.parse(readFileSync(join(t.swarmDir, 'queens.json'), 'utf8'));
    assert.deepEqual([q.halted, q.stopRequested, q.haltKind], [true, true, 'stopped']);
    assert.match(q.haltReason, /before that: three failures/);
  } finally {
    t.cleanup();
  }
});
