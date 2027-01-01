// Round 3 of the Sentinel execution-boundary classifier (fix/round3-classifier):
// the self-grant check and find -exec were superlinear (the host's event
// loop blocked for seconds to minutes on one command), options that make git
// run a command went ungated, global options hid gh/docker verbs, inline
// interpreter code that runs commands went ungated, and commit messages that
// only mention mission control were refused. The Python side is
// tests/test_sentinel_round3.py; both are pinned to
// tests/fixtures/approval-corpus.json and classifier-boundary.json (round3).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import * as R from '../omp-extension/borg/router.ts';

const { authorizeCommand, authorizeEval, SELF_GRANT_LABEL, LABEL_UNCLASSIFIABLE } = R;
const MAX_CLASSIFIED_BYTES = R.MAX_CLASSIFIED_BYTES ?? 65536; // (so the tests also run on a tree without the cap)

const ROUTER = new URL('../omp-extension/borg/router.ts', import.meta.url).href;
const ROUND3 = JSON.parse(readFileSync(new URL('./fixtures/classifier-boundary.json', import.meta.url), 'utf8')).round3;

/** authorizeCommand(unit repeated to n characters) in a child process with a
 * deadline: a superlinear classifier fails here instead of hanging the suite. */
function timed(unit, n, fn = 'authorizeCommand') {
  const code = `const m = await import(${JSON.stringify(ROUTER)}); const u = ${JSON.stringify(unit)};
    const s = u.repeat(Math.ceil(${n} / u.length)).slice(0, ${n}); const t = performance.now();
    const r = m.${fn}(s).reasons; console.log(JSON.stringify({ ms: performance.now() - t, r }));`;
  const p = spawnSync(process.execPath, ['--input-type=module', '-e', code], { encoding: 'utf8', timeout: 30000 });
  assert.notEqual(p.error?.code, 'ETIMEDOUT', `${JSON.stringify(unit)} x${n}: no verdict within 30 s`);
  assert.equal(p.status, 0, p.stderr);
  return JSON.parse(p.stdout);
}

test('round 3: the self-grant check is linear (1 MB and 260 KB of `brain swarm ;`)', () => {
  for (const n of [1_000_000, 260_000, 65_000]) {
    const { ms } = timed('brain swarm ;', n);
    assert.ok(ms < 2000, `brain swarm ; x${n}: ${ms.toFixed(0)} ms`);
  }
});

test('round 3: find -exec chains are linear, not one nested call per -exec', () => {
  for (const n of [2_000, 65_000]) {
    const { ms, r } = timed('find . -exec ', n);
    assert.ok(ms < 2000, `find . -exec x${n}: ${ms.toFixed(0)} ms`);
    assert.ok(r.length > 0);
  }
});

test('round 3: no input under the cap takes long', () => {
  for (const unit of ['eval ', 'watch ', 'x\n', '$(', 'echo $(echo ', 'python3 <<X\n', "python3 -c '", 'git grep -O',
    'git clone -u ', 'gh -R a ', 'git commit -m ', 'node -e ']) {
    const { ms } = timed(unit, MAX_CLASSIFIED_BYTES - 1);
    assert.ok(ms < 2000, `${JSON.stringify(unit)}: ${ms.toFixed(0)} ms`);
  }
});

test('round 3: past 64 KiB a command is unclassifiable without further analysis', () => {
  assert.equal(R.MAX_CLASSIFIED_BYTES, 65536);
  assert.deepEqual(authorizeCommand('a'.repeat(MAX_CLASSIFIED_BYTES)).reasons, []);
  assert.deepEqual(authorizeCommand('a'.repeat(MAX_CLASSIFIED_BYTES + 1)).reasons, [LABEL_UNCLASSIFIABLE]);
  // Measured in UTF-8 bytes (the Python port counts the same): 32769 x 2 bytes.
  assert.deepEqual(authorizeCommand('\u00e9'.repeat(32769)).reasons, [LABEL_UNCLASSIFIABLE]);
  assert.deepEqual(authorizeCommand('\u00e9'.repeat(32768)).reasons, []);
  assert.deepEqual(authorizeCommand('\u{1F600}'.repeat(16385)).reasons, [LABEL_UNCLASSIFIABLE]);
  assert.deepEqual(authorizeEval('x'.repeat(70000)).reasons, [LABEL_UNCLASSIFIABLE]);
  // Length never hides mission control: it is still refused as a self-grant.
  const pad = ' '.repeat(MAX_CLASSIFIED_BYTES);
  assert.deepEqual(authorizeCommand(`brain swarm deploy --new x${pad}`).reasons, [LABEL_UNCLASSIFIABLE, SELF_GRANT_LABEL]);
  assert.deepEqual(authorizeEval(`sh("brain swarm approve")${pad}`).reasons, [LABEL_UNCLASSIFIABLE, SELF_GRANT_LABEL]);
  // A heredoc that writes a big file is no longer read, but never allowed blind.
  const big = `cat > notes.md <<'EOF'\n${'text\n'.repeat(14000)}EOF`;
  assert.deepEqual(authorizeCommand(big).reasons, [LABEL_UNCLASSIFIABLE]);
});
