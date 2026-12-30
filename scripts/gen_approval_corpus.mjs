// Regenerate tests/fixtures/approval-corpus.json verdicts from router.ts (the
// source of truth for the approval policy). Review every changed verdict in
// the diff before committing: the corpus pins both the TS policy and the
// Python port in brain/brain.py (tests/test_sentinel_parity.py).
//   node scripts/gen_approval_corpus.mjs
import { readFileSync, writeFileSync } from 'node:fs';
import { checkApprovalGate } from '../omp-extension/borg/router.ts';
const path = new URL('../tests/fixtures/approval-corpus.json', import.meta.url);
const doc = JSON.parse(readFileSync(path, 'utf8'));
for (const c of doc.cases) {
  const ctx = c.kind ? { kind: c.kind, agent: c.agent, role: c.role } : undefined;
  c.expect = checkApprovalGate(c.text, ctx).reasons.slice().sort();
}
writeFileSync(path, JSON.stringify(doc, null, 1) + '\n');
console.log(`${doc.cases.length} cases`);
