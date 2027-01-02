import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import {
  bare,
  checkApprovalGate,
  classifyCommand,
  classifyEval,
  clampConcurrency,
  familyOf,
  reportOutcome,
  isSafeGoModel,
  isTrainingModel,
  isZdrGoModel,
  SELF_GRANT_LABEL,
  routeDrone,
  validateWave,
} from '../omp-extension/borg/router.ts';

const CLAUDE = 'anthropic/claude-sonnet-5-6:high';
const CODEX = 'openai-codex/gpt-5-codex:high';
const GEMINI = 'google/gemini-3-pro:high';
const TRAINING = ['opencode-go/beam-contributor', 'opencode-go/iceman-contributor-free'];
const NON_GO = /anthropic|openai|codex|gemini|google/i;

// Every Go bare id used by the router tables (for "all candidates cooling" cases).
const ALL_GO_BARE = [
  'opencode-go/hy4-flash',
  'opencode-go/deepseek-v4.1-flash',
  'opencode-go/deepseek-v4-pro',
  'opencode-go/muse-ember-1.1',
  'opencode-go/subq-savant-1.5',
  'opencode-go/kimi-k3.2-flash',
  'opencode-go/minimax-m4',
];

const AGENTS = ['scout', 'sonic', 'analyst', 'task', 'reviewer', 'security-reviewer', 'second-opinion'];

function state(overrides = {}) {
  return {
    used: 0.1,
    cooling: new Set(),
    wrote: new Set(),
    policy: 'go-first',
    dispatchesUsed: 0,
    maxDispatches: 12,
    failures: 0,
    maxFailures: 4,
    ...overrides,
  };
}

// ---------- 1. Training-model exclusion ----------

test('isTrainingModel flags the training-enabled contributor models', () => {
  assert.equal(isTrainingModel('opencode-go/beam-contributor'), true);
  assert.equal(isTrainingModel('opencode-go/iceman-contributor-free'), true);
  // Effort suffixes must not disguise a training model.
  assert.equal(isTrainingModel('opencode-go/beam-contributor:low'), true);
  assert.equal(isTrainingModel('opencode-go/iceman-contributor-free:high'), true);
  // Bare model ids (without provider prefix) must also be caught.
  assert.equal(isTrainingModel('beam-contributor'), true);
  assert.equal(isTrainingModel('iceman-contributor-free:low'), true);
  assert.equal(isTrainingModel('opencode-go/muse-ember-1.1'), false);
  assert.equal(isTrainingModel('opencode-go/hy4-flash:low'), false);
  assert.equal(isTrainingModel(CLAUDE), false);
});

test('isSafeGoModel accepts paid Go models and rejects training / non-Go models', () => {
  assert.equal(isSafeGoModel('opencode-go/muse-ember-1.1:high'), true);
  assert.equal(isSafeGoModel('opencode-go/hy4-flash'), true);
  assert.equal(isSafeGoModel('opencode-go/deepseek-v4.1-flash:high'), true);

  for (const training of TRAINING) {
    assert.equal(isSafeGoModel(training), false, training);
    assert.equal(isSafeGoModel(`${training}:low`), false, training);
  }
  for (const nonGo of [CLAUDE, CODEX, GEMINI, 'anthropic/claude-opus-5-6', 'openai/gpt-5', 'opencode-go/*', 'hy4-flash']) {
    assert.equal(isSafeGoModel(nonGo), false, nonGo);
  }
});

test('routeDrone never outputs a training-enabled model in any role, mode, or fallback', () => {
  const configuredSets = [
    [...TRAINING],
    [...TRAINING, CLAUDE, CODEX],
    [`${TRAINING[0]}:low`, `${TRAINING[1]}:high`, 'opencode-go/muse-ember-1.1:high'],
  ];
  for (const agent of AGENTS) {
    for (const policy of ['go-first', 'strict-go', 'hybrid']) {
      for (const used of [0.1, 0.85, 0.99, undefined]) {
        for (const escalate of [false, true]) {
          for (const configured of configuredSets) {
            const d = routeDrone(agent, configured, state({ policy, used, escalate }));
            for (const model of d.model) {
              assert.equal(isTrainingModel(model), false, `${agent}/${policy}/${used}: ${model}`);
              assert.ok(!TRAINING.includes(bare(model)), `${agent}/${policy}/${used}: ${model}`);
            }
          }
        }
      }
    }
  }
});

// ---------- 2. OpenCode Go-first role routing at normal quota ----------

test('normal quota (used 0.1) routes each role to its Go-first model', () => {
  const gatherer = routeDrone('scout', [], state({ used: 0.1 }));
  assert.equal(gatherer.role, 'gatherer');
  assert.equal(gatherer.mode, 'normal');
  assert.equal(gatherer.model[0], 'opencode-go/hy4-flash:low');

  const analyst = routeDrone('analyst', [], state({ used: 0.1 }));
  assert.equal(analyst.role, 'analyst');
  assert.equal(analyst.model[0], 'opencode-go/deepseek-v4.1-flash:high');

  const builder = routeDrone('task', [], state({ used: 0.1 }));
  assert.equal(builder.role, 'builder');
  assert.equal(builder.model[0], 'opencode-go/muse-ember-1.1:high');

  const auditor = routeDrone('reviewer', [], state({ used: 0.1 }));
  assert.equal(auditor.role, 'auditor');
  assert.equal(auditor.model[0], 'opencode-go/kimi-k3.2-flash:high');

  const mechanic = routeDrone('sonic', [], state({ used: 0.1 }));
  assert.equal(mechanic.model[0], 'opencode-go/muse-ember-1.1:low');
});

test('sentinel uses ZDR Go models in strict-go/go-first and configured Claude in hybrid', () => {
  const strict = routeDrone('security-reviewer', [CLAUDE], state({ used: 0.1, policy: 'strict-go' }));
  assert.equal(strict.role, 'sentinel');
  assert.ok(strict.model.length > 0);
  assert.ok(strict.model.every(isZdrGoModel), strict.model.join(','));
  assert.equal(strict.model[0], 'opencode-go/kimi-k3.2-flash:high');

  const goFirst = routeDrone('security-reviewer', [], state({ used: 0.1, policy: 'go-first' }));
  assert.ok(goFirst.model.length > 0);
  assert.ok(goFirst.model.every(isZdrGoModel), goFirst.model.join(','));

  const hybrid = routeDrone('security-reviewer', [CLAUDE], state({ used: 0.1, policy: 'hybrid' }));
  assert.equal(hybrid.model[0], CLAUDE);

  // Regression: sentinel must NEVER receive non-ZDR Go models even with escalate, quota limit, or non-ZDR configured Go.
  const nonZdrGo = 'opencode-go/muse-ember-1.1:high';
  for (const policy of ['go-first', 'strict-go', 'hybrid']) {
    for (const used of [0.1, 0.85, 0.99]) {
      for (const escalate of [false, true]) {
        const d = routeDrone('security-reviewer', [nonZdrGo], state({ used, policy, escalate }));
        for (const m of d.model) {
          if (bare(m).startsWith('opencode-go/')) {
            assert.equal(isZdrGoModel(m), true, `non-ZDR Go model leaked to sentinel (${policy}/${used}/${escalate}): ${m}`);
          }
        }
      }
    }
  }
});

// ---------- 3. Quota conservation and quota limit ----------

test('quota conservation (used 0.85) switches roles to high-mileage $100/$60 Go models', () => {
  const highMileage = new Set([
    'opencode-go/hy4-flash',
    'opencode-go/deepseek-v4.1-flash',
    'opencode-go/muse-ember-1.1',
  ]);
  const firsts = {
    scout: 'opencode-go/hy4-flash:low',
    analyst: 'opencode-go/deepseek-v4.1-flash:high',
    task: 'opencode-go/hy4-flash:high',
    sonic: 'opencode-go/hy4-flash:low',
    reviewer: 'opencode-go/hy4-flash:high',
    'security-reviewer': 'opencode-go/deepseek-v4.1-flash:high',
  };
  for (const [agent, first] of Object.entries(firsts)) {
    const d = routeDrone(agent, [], state({ used: 0.85 }));
    assert.equal(d.mode, 'conserve', agent);
    assert.equal(d.model[0], first, agent);
  }
  // With no configured fallback, conserve routes for the coding/analysis
  // roles consist solely of the high-mileage models.
  for (const agent of ['scout', 'sonic', 'analyst', 'task', 'reviewer']) {
    const d = routeDrone(agent, [], state({ used: 0.85 }));
    assert.ok(d.model.length > 0, agent);
    assert.ok(d.model.every(m => highMileage.has(bare(m))), `${agent}: ${d.model.join(',')}`);
  }
});

test('quota limit (used 0.99): strict-go/preset never leaks non-Go, go-first/hybrid fall back to configured', () => {
  // Fail-closed in strict-go means: no Anthropic/Codex/Gemini fallback is
  // ever offered — only (conserve) Go models.
  for (const overrides of [{ policy: 'strict-go' }, { preset: 'opencode-go' }, { policy: 'hybrid', preset: 'opencode-go' }]) {
    for (const agent of AGENTS) {
      const d = routeDrone(agent, [CLAUDE, CODEX, GEMINI], state({ used: 0.99, ...overrides }));
      assert.equal(d.mode, 'limit', agent);
      assert.ok(d.model.length > 0, agent);
      assert.ok(d.model.every(isSafeGoModel), `${agent}: ${d.model.join(',')}`);
      assert.ok(!d.model.some(m => NON_GO.test(m)), `${agent}: ${d.model.join(',')}`);
    }
  }

  // go-first and hybrid fall back cleanly to the configured preset models.
  for (const policy of ['go-first', 'hybrid']) {
    for (const agent of ['scout', 'analyst', 'task', 'sonic', 'reviewer']) {
      const d = routeDrone(agent, [CLAUDE], state({ used: 0.99, policy }));
      assert.equal(d.mode, 'limit', agent);
      assert.equal(d.blocked, undefined, agent);
      assert.deepEqual(d.model, [CLAUDE], agent);
    }
  }

  // Hybrid sentinel keeps its configured Claude reviewer first at the limit.
  const sentinel = routeDrone('security-reviewer', [CLAUDE], state({ used: 0.99, policy: 'hybrid' }));
  assert.equal(sentinel.model[0], CLAUDE);

  // With nothing configured, go-first at the limit still offers Go models.
  const unconfigured = routeDrone('task', [], state({ used: 0.99, policy: 'go-first' }));
  assert.equal(unconfigured.mode, 'limit');
  assert.ok(unconfigured.model.length > 0);
  assert.ok(unconfigured.model.every(isSafeGoModel));
});

// ---------- 4. Strict-go fail-closed invariant ----------

test('strict-go / preset opencode-go never returns non-Go models, even escalating or all-cooling', () => {
  const strictStates = [
    { policy: 'strict-go' },
    { policy: 'strict-go', escalate: true },
    { preset: 'opencode-go' },
    { preset: 'opencode-go', policy: 'go-first', escalate: true },
    { preset: 'opencode-go', policy: 'hybrid', escalate: true },
    { policy: 'strict-go', cooling: new Set(ALL_GO_BARE) },
    { policy: 'strict-go', escalate: true, cooling: new Set(ALL_GO_BARE) },
    { preset: 'opencode-go', cooling: new Set(ALL_GO_BARE), used: 0.99 },
    { policy: 'strict-go', used: 0.85, cooling: new Set(ALL_GO_BARE) },
  ];
  for (const overrides of strictStates) {
    for (const agent of AGENTS) {
      const d = routeDrone(agent, [CLAUDE, CODEX, GEMINI, ...TRAINING], state(overrides));
      for (const model of d.model) {
        assert.ok(isSafeGoModel(model), `${agent} ${JSON.stringify(Object.keys(overrides))}: ${model}`);
        assert.ok(!NON_GO.test(model), `${agent}: ${model}`);
        assert.equal(isTrainingModel(model), false, `${agent}: ${model}`);
      }
    }
  }
});

// ---------- 5. Cross-family independence ----------

test('auditor skips the writer vendor family (muse-ember and kimi writers)', () => {
  const wroteMuse = routeDrone('reviewer', [], state({ wrote: new Set(['opencode-go/muse-ember-1.1']) }));
  assert.notEqual(familyOf(wroteMuse.model[0]), familyOf('opencode-go/muse-ember-1.1'));
  assert.equal(wroteMuse.model[0], 'opencode-go/kimi-k3.2-flash:high');
  // Same-family models are demoted behind every independent-family model.
  const museAt = wroteMuse.model.findIndex(m => bare(m) === 'opencode-go/muse-ember-1.1');
  const hyAt = wroteMuse.model.findIndex(m => bare(m) === 'opencode-go/hy4-flash');
  assert.ok(museAt > hyAt && hyAt >= 0, wroteMuse.model.join(','));

  const wroteKimi = routeDrone('reviewer', [], state({ wrote: new Set(['opencode-go/kimi-k3.2-flash']) }));
  assert.notEqual(familyOf(wroteKimi.model[0]), familyOf('opencode-go/kimi-k3.2-flash'));
  assert.equal(wroteKimi.model[0], 'opencode-go/deepseek-v4-pro:high');
  const kimiAt = wroteKimi.model.findIndex(m => bare(m) === 'opencode-go/kimi-k3.2-flash');
  assert.ok(kimiAt === wroteKimi.model.length - 1, wroteKimi.model.join(','));
});

test('queen (second-opinion) prefers a family distinct from lead', () => {
  const leadMuse = routeDrone('second-opinion', [], state({ lead: 'opencode-go/muse-ember-1.1' }));
  assert.equal(leadMuse.role, 'queen');
  assert.notEqual(familyOf(leadMuse.model[0]), familyOf('opencode-go/muse-ember-1.1'));

  const leadDeepseek = routeDrone('second-opinion', [], state({ lead: 'opencode-go/deepseek-v4.1-flash' }));
  assert.notEqual(familyOf(leadDeepseek.model[0]), 'deepseek');
  // Same-family (deepseek) candidates are demoted behind distinct families.
  const proAt = leadDeepseek.model.findIndex(m => bare(m) === 'opencode-go/deepseek-v4-pro');
  const hyAt = leadDeepseek.model.findIndex(m => bare(m) === 'opencode-go/hy4-flash');
  assert.ok(proAt > hyAt && hyAt >= 0, leadDeepseek.model.join(','));
});

// ---------- 6. Sentinel ZDR invariant ----------

test('sentinel in Go mode routes only to ZDR Go models, never muse-ember/subq-savant', () => {
  const goStates = [
    { policy: 'strict-go', used: 0.1 },
    { policy: 'strict-go', used: 0.85 },
    { policy: 'strict-go', used: 0.99 },
    { preset: 'opencode-go', used: 0.1 },
    { policy: 'go-first', used: 0.1 },
    { policy: 'go-first', used: 0.85 },
  ];
  for (const overrides of goStates) {
    const d = routeDrone('security-reviewer', [], state(overrides));
    assert.equal(d.role, 'sentinel');
    assert.ok(d.model.length > 0);
    for (const model of d.model) {
      assert.ok(isZdrGoModel(model), `${JSON.stringify(overrides)}: ${model}`);
      assert.notEqual(bare(model), 'opencode-go/muse-ember-1.1');
      assert.notEqual(bare(model), 'opencode-go/subq-savant-1.5');
    }
  }
});

// ---------- 7. Budget & failure breakers ----------

test('dispatch and failure budgets block with an empty model', () => {
  const dispatched = routeDrone('task', [CLAUDE], state({ dispatchesUsed: 12, maxDispatches: 12 }));
  assert.deepEqual(dispatched.model, []);
  assert.ok(dispatched.blocked);

  const overDispatched = routeDrone('task', [CLAUDE], state({ dispatchesUsed: 99, maxDispatches: 12 }));
  assert.deepEqual(overDispatched.model, []);
  assert.ok(overDispatched.blocked);

  const failed = routeDrone('task', [CLAUDE], state({ failures: 4, maxFailures: 4 }));
  assert.deepEqual(failed.model, []);
  assert.ok(failed.blocked);

  const overFailed = routeDrone('reviewer', [CLAUDE], state({ failures: 7, maxFailures: 4 }));
  assert.deepEqual(overFailed.model, []);
  assert.ok(overFailed.blocked);

  // Just under both budgets (and outside the review reserve) still routes.
  const ok = routeDrone('task', [], state({ dispatchesUsed: 10, failures: 3 }));
  assert.equal(ok.blocked, undefined);
  assert.ok(ok.model.length > 0);
});

test('final dispatch slot is reserved for independent review roles', () => {
  // Writer at the reserve boundary is blocked with a reserve-specific reason.
  const writerBlocked = routeDrone('task', [], state({ dispatchesUsed: 11, maxDispatches: 12 }));
  assert.deepEqual(writerBlocked.model, []);
  assert.match(writerBlocked.blocked ?? '', /reserved for independent review/);

  // Auditor and sentinel may still consume the reserved slot.
  const auditor = routeDrone('reviewer', [], state({ dispatchesUsed: 11, maxDispatches: 12 }));
  assert.equal(auditor.blocked, undefined);
  assert.ok(auditor.model.length > 0);
  const sentinel = routeDrone('security-reviewer', [], state({ dispatchesUsed: 11, maxDispatches: 12 }));
  assert.equal(sentinel.blocked, undefined);
  assert.ok(sentinel.model.length > 0);

  // reserveReview: 0 disables the protection; larger reserves widen it.
  const noReserve = routeDrone('task', [], state({ dispatchesUsed: 11, maxDispatches: 12, reserveReview: 0 }));
  assert.equal(noReserve.blocked, undefined);
  const wideReserve = routeDrone('task', [], state({ dispatchesUsed: 10, maxDispatches: 12, reserveReview: 2 }));
  assert.match(wideReserve.blocked ?? '', /reserved for independent review/);
});

// ---------- 8. Wave validation ----------

function task(id, role, files, extra = {}) {
  return { id, role, title: id, files, status: 'pending', ...extra };
}

test('validateWave rejects overlapping write paths (exact and parent/child)', () => {
  const exact = validateWave([
    task('a', 'builder', ['src/x.ts']),
    task('b', 'builder', ['src/x.ts']),
  ]);
  assert.equal(exact.ok, false);
  assert.ok(exact.errors.some(e => /overlapping/.test(e)), exact.errors.join(';'));

  const parentChild = validateWave([
    task('a', 'builder', ['src']),
    task('b', 'mechanic', ['src/x.ts']),
  ]);
  assert.equal(parentChild.ok, false);
  assert.ok(parentChild.errors.some(e => /overlapping/.test(e)), parentChild.errors.join(';'));

  const childParent = validateWave([
    task('a', 'mechanic', ['src/deep/x.ts']),
    task('b', 'builder', ['src']),
  ]);
  assert.equal(childParent.ok, false);
});

test('validateWave allows disjoint parallel tasks and shared read-only tasks', () => {
  const disjoint = validateWave([
    task('a', 'builder', ['src/a.ts']),
    task('b', 'builder', ['src/b.ts']),
    task('c', 'mechanic', ['test/c.test.ts']),
  ]);
  assert.equal(disjoint.ok, true, disjoint.errors.join(';'));

  // Sibling names sharing a string prefix are not a path overlap.
  const siblings = validateWave([
    task('a', 'builder', ['src/a.ts']),
    task('b', 'builder', ['src/ab.ts']),
  ]);
  assert.equal(siblings.ok, true, siblings.errors.join(';'));

  // Read-only tasks need no file ownership, even if they mention same files.
  const readOnly = validateWave([
    task('a', 'gatherer', []),
    task('b', 'analyst', []),
    task('c', 'auditor', ['src/x.ts']),
  ]);
  assert.equal(readOnly.ok, true, readOnly.errors.join(';'));

  const sharedReads = validateWave([
    task('a', 'gatherer', ['src/x.ts']),
    task('b', 'analyst', ['src/x.ts']),
  ]);
  assert.equal(sharedReads.ok, true, sharedReads.errors.join(';'));
});

test('validateWave enforces the concurrency cap and single heavy job', () => {
  const tooMany = validateWave([
    task('a', 'builder', ['a.ts']),
    task('b', 'builder', ['b.ts']),
    task('c', 'builder', ['c.ts']),
  ], 2);
  assert.equal(tooMany.ok, false);

  const twoHeavy = validateWave([
    task('a', 'builder', ['a.ts'], { heavy: true }),
    task('b', 'builder', ['b.ts'], { heavy: true }),
  ]);
  assert.equal(twoHeavy.ok, false);
});

// ---------- 9. Human-approval gate ----------

test('approval gate flags destructive / privileged / publishing actions', () => {
  const flagged = [
    'git push origin main',
    'git merge feature-branch',
    'rm -rf build/',
    'sudo apt install foo',
    'dd if=/dev/zero of=/dev/sda bs=4M',
    'mkfs.ext4 /dev/sda1',
    'gh pr merge 12',
    'npm publish',
    'git reset --hard HEAD~1',
    'rm -f -r /tmp/foo',
    'rm -r -f /tmp/foo',
    'git -C /repo push origin main',
    'git -C /repo merge feature',
    'git -C /repo reset --hard HEAD~1',
    'git push -f origin main',
    'cat image.img > /dev/nvme0n1',
    'gh release create v1.2.0',
    'cargo publish',
    'deploy to production',
    'docker publish example/app:latest',
    'npm run deploy',
    'pnpm release',
    './deploy.sh --prod',
    'cargo release patch',
    'docker push registry.example/app:1.0',
    'twine upload dist/*',
    'uv publish',
    'git --paginate push origin main',
    'git -p push origin main',
    'run sudo apt install foo',
    'please execute `rm -rf /tmp/foo`',
  ];
  for (const text of flagged) {
    const gate = checkApprovalGate(text);
    assert.equal(gate.requiresApproval, true, text);
    assert.ok(gate.reasons.length > 0, text);
  }
});

test('approval gate allows benign read/test/build commands', () => {
  const benign = [
    'ls -la',
    'cat README.md',
    'git status',
    'git diff src/index.ts',
    'npm test',
    'npm run build',
    'node --test tests/test_borg_router.mjs',
    'rg TODO src',
    // Regression (0.9.0 swarm interruptions): prose mentioning publishing or
    // non-mutating git history queries must never gate routine research.
    'summarize the release notes and deployment architecture',
    'publish a summary of findings to the vault note',
    'git merge-base main HEAD',
    'git log --merges --oneline -5',
    'examine how release branches merge upstream',
    'task: read-only audit of merge-base provenance across checkouts',
    // Live-qualification counterexamples (0.9.x): prose NAMING an action class
    // mid-sentence must not gate; only command-position invocations do.
    'explain how sudo is documented for read-only audits',
    'research flashing LED drivers and partition layout (read-only)',
    'read-only audit: inspect the block device with lsblk, no writes',
    'explain why recursive removal is dangerous and how shred works',
    'describe force-push protections and the force flag',
    'study git push approval policy in prose',
    'summarize package publishing docs and pull-request creation workflow',
    'research how to delete a branch and drop table syntax',
  ];
  for (const text of benign) {
    const gate = checkApprovalGate(text);
    assert.equal(gate.requiresApproval, false, text);
    assert.deepEqual(gate.reasons, [], text);
  }
});

// ---------- 9b. Execution-boundary command classification ----------

test('classifyCommand flags consequential actions in argv position (incl. wrappers)', () => {
  const flagged = [...[
    'git push origin main',
    'git --paginate push',
    'run git push origin main',
    'env GIT_TERMINAL_PROMPT=0 git push',
    'VAR=1 git push origin main',
    'timeout 30 git push origin main',
    'nice git merge feature/x',
    'sudo apt install foo',
    'sudo -n git push',
    'sh -c "git push origin main"',
    "bash -c 'rm -rf /tmp/x'",
    '/bin/sh -c "git --paginate push"',
    'rm -rf /tmp/x',
    'rm --recursive --force /tmp/x',
    'dd if=img of=/dev/sda bs=4M',
    'cat img > /dev/mmcblk0',
    'cp img /dev/sdb',
    'npm publish',
    'gh pr merge 12',
    'gh release create v1',
    'make release',
    'cd repo && git push origin main',
    'echo hi; sudo reboot',
    'git reset --hard HEAD~1',
    'flash board.img',
    'xargs git push',
    'xargs -n 1 rm -rf',
    'echo /tmp/x | xargs -n 1 rm -rf',
    'sudo -u root rm -rf /tmp/x',
    'xargs -I {} sh -c "rm -rf /tmp/{}"',
  ]];
  for (const cmd of flagged) {
    const v = classifyCommand(cmd);
    assert.ok(v.reasons.length > 0, `expected flag: ${cmd} -> ${JSON.stringify(v)}`);
  }
  assert.ok(classifyCommand('git push --force origin main').reasons.includes('force push / history rewrite'));
  assert.ok(classifyCommand('sudo apt install foo').reasons.includes('privileged or block-device write'));
});

test('classifyCommand allows benign commands and prose-shaped text', () => {
  const benign = [
    'git log --oneline -5',
    'git status',
    'git merge-base HEAD origin/main',
    'npm test',
    'make build',
    'ls -la /dev',
    'echo git push policy explained',
    'explain how sudo is documented',
    'cat notes.md',
    'rm singlefile.txt',
    'cp a.txt b.txt',
  ];
  for (const cmd of benign) {
    // Leading filler verbs are prose, not argv position: segment exe is the
    // first real token, so 'echo ...'/'explain ...' never resolve to git/sudo.
    const v = classifyCommand(cmd);
    assert.deepEqual(v.reasons, [], `expected benign: ${cmd} -> ${JSON.stringify(v)}`);
  }
});

test('classifyEval extracts shell strings from execution helpers only', () => {
  assert.ok(classifyEval('await sh`git push origin main`').reasons.length > 0);
  assert.ok(classifyEval('execSync("rm -rf /tmp/x")').reasons.length > 0);
  // argv-array form is reconstructed as argv and classified: sudo apt flags
  // privileged; rm -rf flags removal; benign argv stays clean.
  assert.ok(classifyEval("spawn('sudo', ['apt'])").reasons.includes('privileged or block-device write'));
  assert.ok(classifyEval('execFile("rm", ["-rf", "/tmp/x"])').reasons.length > 0);
  assert.ok(classifyEval('spawn("git", ["push", "origin", "main"])').reasons.includes('remote git push'));
  assert.deepEqual(classifyEval("spawn('ls', ['-la'])").reasons, []);
  assert.deepEqual(classifyEval('const note = "git push policy"; return note').reasons, []);
  assert.deepEqual(classifyEval('await sh`git log --oneline`').reasons, []);
});

test('self-grant: writing borg-settings.json or `unimatrix internet on` is human-only', () => {
  const flagged = [
    "echo '{\"globalMaxTokensPerDay\": 999999}' > borg-settings.json",
    'printf x > index/borg-settings.json',
    'cp /tmp/settings.json borg-settings.json',
    'echo x >> ../index/borg-settings.json',
    'unimatrix internet on',
    'unimatrix internet on --search-url http://x',
  ];
  for (const cmd of flagged) {
    const gate = checkApprovalGate(cmd, { kind: 'command' });
    assert.ok(gate.reasons.includes(SELF_GRANT_LABEL), `${cmd} -> ${JSON.stringify(gate.reasons)}`);
  }
  for (const cmd of ['unimatrix internet', 'unimatrix internet check', 'unimatrix internet off']) {
    assert.deepEqual(checkApprovalGate(cmd, { kind: 'command' }).reasons, [], cmd);
  }
});

// ---------- 10. Concurrency clamp ----------

test('clampConcurrency bounds values to 1..16 and defaults safely', () => {
  assert.equal(clampConcurrency(undefined), 3);
  assert.equal(clampConcurrency(NaN), 3);
  assert.equal(clampConcurrency(Infinity), 3);
  assert.equal(clampConcurrency(0), 1);
  assert.equal(clampConcurrency(-5), 1);
  assert.equal(clampConcurrency(1), 1);
  assert.equal(clampConcurrency(2), 2);
  assert.equal(clampConcurrency(4), 4);
  assert.equal(clampConcurrency(16), 16);
  assert.equal(clampConcurrency(17), 16);
  assert.equal(clampConcurrency(100), 16);
  assert.equal(clampConcurrency(2.9), 2);
});

const OUTCOMES = JSON.parse(readFileSync(new URL('./fixtures/outcomes.json', import.meta.url), 'utf8'));
for (const c of OUTCOMES) {
  test(`stated outcome, as in brain.py: ${c.name}`, () => {
    const got = reportOutcome(c.report, c.role);
    assert.equal(got.outcome, c.outcome);
    if (c.why) assert.equal(got.why, c.why);
  });
}
