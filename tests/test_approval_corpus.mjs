// The approval corpus pins the authoritative execution-boundary policy and
// the advisory staging gate (router.ts). The Python Sentinel port is pinned
// to the same file by tests/test_sentinel_parity.py.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { checkApprovalGate } from '../omp-extension/borg/router.ts';

const doc = JSON.parse(readFileSync(new URL('./fixtures/approval-corpus.json', import.meta.url), 'utf8'));

test('router.ts matches every approval-corpus verdict', () => {
  assert.ok(doc.cases.length >= 140);
  for (const c of doc.cases) {
    const ctx = c.kind ? { kind: c.kind, agent: c.agent, role: c.role } : undefined;
    assert.deepEqual(checkApprovalGate(c.text, ctx).reasons.slice().sort(), c.expect, `${c.kind}: ${c.text}`);
  }
});

test('corpus covers the security-critical classes', () => {
  const gated = l => doc.cases.some(c => c.expect.includes(l));
  for (const l of ['remote git push', 'force push / history rewrite', 'destructive file/disk removal',
    'privileged or block-device write', 'remote publication / deployment', 'branch merge',
    'destructive git reset/clean/discard', 'approval self-grant (human only)',
    'opaque code execution (piped into an interpreter)']) assert.ok(gated(l), l);
});
