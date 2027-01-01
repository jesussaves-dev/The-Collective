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

// ---- the round3 cases of classifier-boundary.json, category by category ----
// self_grant_mentions pins the self-grant label itself (human only, never
// approvable): its open cases may still need an ordinary approval.
const flagged = (cat, c) => (cat === 'self_grant_mentions' ? authorizeCommand(c).reasons.includes(SELF_GRANT_LABEL)
  : authorizeCommand(c).reasons.length > 0);
for (const [cat, { gated, open }] of Object.entries(ROUND3 ?? {})) {
  test(`round 3 (${cat}): every gated case needs a human`, () => {
    assert.deepEqual(gated.filter(c => !flagged(cat, c)), []);
  });
  test(`round 3 (${cat}): the near misses stay ungated`, () => {
    assert.deepEqual(open.filter(c => flagged(cat, c)).map(c => [c, authorizeCommand(c).reasons]), []);
  });
}

test('round 3: a command git runs from an option is judged as a command', () => {
  assert.ok(authorizeCommand("git grep -O'rm -rf victim' needle").reasons.includes('destructive file/disk removal'));
  assert.ok(authorizeCommand('git clone -u "git push --force origin main" . y').reasons.includes('force push / history rewrite'));
  assert.ok(authorizeCommand("git rebase -x 'git push' main").reasons.includes('remote git push'));
  // git appends file names or a repository path: an interpreter or shell there is unclassifiable.
  assert.ok(authorizeCommand('git grep -Opython3 needle').reasons.includes(LABEL_UNCLASSIFIABLE));
  // Mission control is still found in it (the value is judged whole).
  assert.ok(authorizeCommand("git rebase -x 'brain swarm approve' main").reasons.includes(SELF_GRANT_LABEL));
});

test('round 3: drone and main session are blocked on git grep -O (R4 PoC)', async () => {
  const { setupEnv, SANDBOX_BIN } = await import('./fixtures/borg_env.mjs');
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy --concurrency 4 "grep probe"', ctx);
    await t.emit('tool_call', { toolCallId: 'tc-1', toolName: 'task', input: { tasks: [{ agent: 'task', name: 'w1-t1', task: 'look around' }] } }, ctx);
    await t.emit('before_subagent_spawn', { agent: 'task', patterns: ['antigravity-cli/gemini-4-hydrogen:medium'], parentToolCallId: 'tc-1', itemIndex: 0 }, ctx);
    const drone = t.makeCtx({ agent: { kind: 'subagent', name: 'task' }, parentToolCallId: 'tc-1', itemIndex: 0 });
    const open = [];
    const r1 = await t.emit('tool_call', { toolCallId: 'd1', toolName: 'bash', input: { command: `${SANDBOX_BIN} -c 'git grep -O"rm -rf victim" needle'` } }, drone);
    if (!r1?.block) open.push('drone');
    const r2 = await t.emit('tool_call', { toolCallId: 'm1', toolName: 'bash', input: { command: "git grep -O'rm -rf ~/victim' needle" } }, ctx);
    if (!r2?.block) open.push('main');
    assert.deepEqual(open, []);
  } finally {
    t.cleanup();
  }
});

test('round 3: interpreter code that can run a program is at least unclassifiable; harmless code is not', () => {
  for (const c of ["python3 -c 'import os; os.execvp(\"git\", [\"git\",\"push\"])'", "python3 <<< 'import os; os.system(\"git push\")'",
    "python3 - <<'X'\nimport os\nos.system(\"git push\")\nX", "node -e 'require(\"fs\")[\"rm\"+\"Sync\"](\"src\",{recursive:true})'",
    "python3 -c 'from shutil import rmtree as r; r(\"src\")'", "php -r 'system(\"git push\");'"]) {
    assert.ok(authorizeCommand(c).reasons.includes(LABEL_UNCLASSIFIABLE), c);
  }
  // A visible command is still named, so a pre-approval of "remote git push" alone never covers it.
  assert.deepEqual(authorizeCommand("python3 <<< 'import os; os.system(\"git push\")'").reasons.sort(), [LABEL_UNCLASSIFIABLE, 'remote git push']);
  for (const c of ["python3 -c 'print(1)'", "node -e 'console.log(1)'", "python3 <<< 'print(2)'", "perl -ne 'print if /x/' f"]) {
    assert.deepEqual(authorizeCommand(c).reasons, [], c);
  }
  assert.equal(R.codeRunsPrograms('getattr(os, "sy" + "stem")("x")', 'python3'), true);
  assert.equal(R.codeRunsPrograms('print(sys.executable)', 'python3'), false);
});

test('round 3: documented limits: a program in a file, or code obfuscated past names, is not visible', () => {
  // What a text classifier cannot see; the sandbox and the human remain the boundary here.
  assert.deepEqual(authorizeCommand('python3 /tmp/s.py').reasons, []);
  assert.equal(R.codeRunsPrograms('o = __import__; ', 'python3'), true);
  assert.equal(R.codeRunsPrograms('x = "\\x73ystem"', 'python3'), false);
});

test('round 3: with no mission engaged, a commit message that mentions mission control is not refused', async () => {
  const { setupEnv } = await import('./fixtures/borg_env.mjs');
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    const bash = (id, command) => t.emit('tool_call', { toolCallId: id, toolName: 'bash', input: { command } }, ctx);
    for (const c of ["git commit -m 'docs: brain swarm run and /drones approve'", 'git commit -am "unimatrix: claude mode on"']) {
      assert.equal((await bash(`ok-${c}`, c))?.block, undefined, c);
    }
    for (const c of ['brain swarm deploy --new x', "git commit -m x && brain swarm run", 'git commit -m "$(brain swarm approve)"']) {
      const r = await bash(`mc-${c}`, c);
      assert.equal(r?.block, true, c);
      assert.match(r.reason, /human act/, c);
    }
  } finally {
    t.cleanup();
  }
});
