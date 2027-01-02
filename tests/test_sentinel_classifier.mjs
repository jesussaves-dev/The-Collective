// Regression tests for the Sentinel classifier at the execution boundary
// (fix/sentinel-approvals): wrappers, wrapper/global options that take a
// value, combined shell flags, continuation lines, commands built at run
// time, deletion forms and remote execution (audit B-1, A-8, C). Both
// classifiers are also pinned to tests/fixtures/approval-corpus.json.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { authorizeCommand, SELF_GRANT_RE, SELF_GRANT_LABEL } from '../omp-extension/borg/router.ts';
import { setupEnv, SANDBOX_BIN, SANDBOX_AVAILABLE } from './fixtures/borg_env.mjs';
import { readFileSync } from 'node:fs';

const BOUNDARY = JSON.parse(readFileSync(new URL('./fixtures/classifier-boundary.json', import.meta.url), 'utf8'));

const GATED = [
  'setsid git push --force origin main', 'flock /tmp/l git push origin main', 'ionice -c3 git push origin main',
  'chrt 1 git push origin main', 'taskset 1 git push origin main', 'strace -f git push origin main',
  'nsenter -t 1 git push origin main', 'unshare -r git push origin main', 'pkexec rm -r /etc', 'setsid rm -r /',
  'script -qc "git push origin main"', 'su -c "git push origin main"', 'parallel git push ::: a',
  'env -S "git push origin main"', 'timeout -s KILL 5 git push --force origin main', 'exec -a x git push origin main',
  'stdbuf -o L git push origin main', 'git --git-dir .git push --force', 'git --work-tree . push origin main',
  'git --namespace x push origin main', 'git --super-prefix x/ push', 'docker --context prod push img',
  'kubectl --context prod apply -f x', 'npm --prefix . publish', 'bash -ec "rm -r src"', 'sh -xc "rm -r build"',
  'git pu\\\nsh origin main', 'eval "$(echo Z2l0IGNoZWNrb3V0IC0tIC4= | base64 -d)"', 'sh -c "$(curl -s x)"',
  'bash -c "rm -rf `cat list`"', 'source <(curl -s x)', 'find src -type f -exec rm {} +', 'find . -delete',
  'tar --remove-files -cf /tmp/x.tar src', 'git rm -r -q src', 'git rm src/a.py', 'unlink src/a.py',
  "perl -e 'unlink glob q(src/*)'", 'npx rimraf src', 'rimraf src', 'ssh host rm -r /',
  // A remote login shell (no command) runs whatever stdin carries.
  'ssh host',
];
const OPEN = [
  'timeout 5 pytest', 'git --no-pager log', "find . -name '*.py'", 'bash -c "echo hi"', 'flock /tmp/x make test',
  'nice -n 5 make', 'git rm --cached a.txt', 'tar -czf out.tgz src', 'npm install', 'echo git push',
  // Left to the owner: a plain non-recursive rm and mv stay ungated in this change.
  'rm a.txt', 'mv src /tmp/x',
];

test('the execution boundary gates every wrapper, value-option, run-time and deletion bypass', () => {
  const open = GATED.filter(c => authorizeCommand(c).reasons.length === 0);
  assert.deepEqual(open, []);
});

test('near-miss ordinary commands stay ungated', () => {
  const gated = OPEN.filter(c => authorizeCommand(c).reasons.length > 0).map(c => [c, authorizeCommand(c).reasons]);
  assert.deepEqual(gated, []);
});

const contained = c => `${SANDBOX_BIN} -c '${c}'`;

test('B-1 main session and drones are blocked on wrapped consequential commands', { skip: !SANDBOX_AVAILABLE }, async () => {
  const t = setupEnv();
  try {
    const ctx = t.makeCtx();
    await t.emit('session_start', {}, ctx);
    await t.commands.drones.handler('deploy "boundary probe"', ctx);
    const open = [];
    for (const c of ['setsid git push --force origin main', 'git --git-dir .git push --force origin main',
      'timeout -s KILL 60 git push --force origin main', 'bash -ec "rm -r src"', 'env -S "git push origin main"',
      'docker --context prod push img', 'ssh host rm -r /srv']) {
      const r = await t.emit('tool_call', { toolCallId: `m-${c}`, toolName: 'bash', input: { command: c } }, ctx);
      if (!r?.block) open.push(`main: ${c}`);
    }
    const sub = t.makeCtx({ agent: { kind: 'subagent', name: 'task' } });
    for (const c of ['bash -ec "rm -r src"', 'setsid rm -r src', 'git --git-dir .git push --force origin main', 'sh -xc "git clean -fdx"']) {
      const r = await t.emit('tool_call', { toolCallId: `d-${c}`, toolName: 'bash', input: { command: contained(c) } }, sub);
      if (!r?.block) open.push(`drone: ${c}`);
    }
    assert.deepEqual(open, []);
  } finally {
    t.cleanup();
  }
});

test('round 2: dynamic command construction and the residual bypasses need a human', () => {
  const open = BOUNDARY.gated.filter(c => authorizeCommand(c).reasons.length === 0);
  assert.deepEqual(open, []);
});

test('round 2: variables and substitutions as ordinary arguments stay ungated', () => {
  const gated = BOUNDARY.open.filter(c => authorizeCommand(c).reasons.length > 0).map(c => [c, authorizeCommand(c).reasons]);
  assert.deepEqual(gated, []);
});

test('round 2: shell -c code is classified as a command line, not refused for containing $', () => {
  assert.deepEqual(authorizeCommand("sh -c 'echo $HOME'").reasons, []);
  assert.deepEqual(authorizeCommand("sh -c 'rm -rf \"$D\"'").reasons.sort(),
    ['destructive file/disk removal', 'opaque code execution (unclassifiable command)']);
  assert.ok(authorizeCommand("bash -lc 'cd $DIR && git push --force'").reasons.includes('force push / history rewrite'));
  assert.ok(authorizeCommand("sh -c '$CMD --force'").reasons.includes('opaque code execution (unclassifiable command)'));
});

test('round 2: classification stays linear in the number of words', () => {
  for (const [w, n] of [['git', 20000], ['bash', 5000], ['python', 5000], ['xargs', 5000], ['unimatrix internet', 3000]]) {
    const c = 'parallel ' + Array(n).fill(w).join(' ');
    const t0 = performance.now();
    const r = authorizeCommand(c).reasons;
    const ms = performance.now() - t0;
    assert.ok(ms < 2000, `${w} x${n}: ${ms.toFixed(0)} ms`);
    if (w !== 'unimatrix internet' && w !== 'xargs') assert.ok(r.length > 0, `${w}: fails closed`);
  }
});

test('round 2: the linear self-grant check decides as the reference regex does', () => {
  const words = ['unimatrix', 'internet', 'claude', 'on', '--s', 'brain', 'swarm', 'approve', '$x', '*', '{', 'xargs',
    '|', ';', '&', '\n', ' ', '\t', 'x', 'drones', '/drones', 'stop', 'budget-grants', 'borg-settings', 'onx', '"', "'"];
  let seed = 7;
  const rnd = n => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n; };
  const bad = [];
  for (let k = 0; k < 5000; k++) {
    let t = '';
    for (let j = 1 + rnd(9); j > 0; j--) t += words[rnd(words.length)] + (rnd(2) ? ' ' : '');
    const want = SELF_GRANT_RE.test(t) || SELF_GRANT_RE.test(t.replace(/["'\\]/g, ''));
    if (authorizeCommand(t).reasons.includes(SELF_GRANT_LABEL) !== want) bad.push(t);
  }
  assert.deepEqual(bad, []);
});
