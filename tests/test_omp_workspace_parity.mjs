// OMP side of A-1 and A-2 (brain.py: 8f5b707, tests/test_queen_lifecycle_fixes.py).
// A-2: one workspace has one spelling in the shared mission store, the real
// path, whichever interface wrote the record; `ws/`, `ws/../ws` or a link to
// ws name the same missions (older records compared by real path too).
// A-1: a person's `/drones deploy --new` does not silently displace a mission
// whose drones are at work or whose finished work no auditor has reviewed;
// when the operator insists (--supersede), drones in flight are stopped.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdtempSync, mkdirSync, readFileSync, readdirSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { missionStoreDir } from '../omp-extension/borg/drones.ts';
import register from '../omp-extension/second-brain.ts';

// Two stores would mean that a person's stop in one interface does not reach the other.
test('a linked root, vault, index or brain command names the same mission store as brain.py', t => {
  const dir = realpathSync(mkdtempSync(join(tmpdir(), 'collective-store-')));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  for (const d of ['notes/vault', 'notes/index', 'links']) mkdirSync(join(dir, d), { recursive: true });
  writeFileSync(join(dir, 'notes/index/brain.db'), '');
  symlinkSync(join(dir, 'notes'), join(dir, 'links/root'));
  symlinkSync(join(dir, 'notes/vault'), join(dir, 'links/vault'));
  symlinkSync(join(dir, 'notes/index/brain.db'), join(dir, 'links/brain.db'));
  const brain = fileURLToPath(new URL('../bin/brain', import.meta.url));
  symlinkSync(brain, join(dir, 'links/brain'));
  const engine = fileURLToPath(new URL('../brain', import.meta.url));
  const script = `import os, sys; sys.path.insert(0, ${JSON.stringify(engine)}); import brain
e = lambda n: os.environ.get("UNIMATRIX_" + n)
brain.configure(root=e("ROOT"), vault=e("VAULT"), db=e("DB")); print(brain.swarm_store_dir())`;
  for (const over of [
    {}, { UNIMATRIX_ROOT: join(dir, 'links/root') }, { UNIMATRIX_VAULT: join(dir, 'links/vault') },
    { UNIMATRIX_DB: join(dir, 'links/brain.db') },
    { UNIMATRIX_ROOT: join(dir, 'links/root'), UNIMATRIX_VAULT: join(dir, 'links') },
    { UNIMATRIX_VAULT: join(dir, 'links/vault'), UNIMATRIX_DB: join(dir, 'later/brain.db') },
  ]) {
    const r = spawnSync('python3', ['-B', '-c', script], { encoding: 'utf8', env: { PATH: process.env.PATH, ...over } });
    assert.equal(r.status, 0, r.stderr);
    assert.equal(missionStoreDir(over, join(dir, 'links/brain')), r.stdout.trim(), JSON.stringify(over));
  }
});

// Mission ids are minted per millisecond: two deploys in one would share one.
const tick = () => new Promise(r => setTimeout(r, 3));

function setupHarness() {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'collective-wsparity-')));
  const ws = join(root, 'ws');
  const link = join(root, 'link');
  const swarmDir = join(root, 'index', 'swarms');
  mkdirSync(ws, { recursive: true });
  mkdirSync(swarmDir, { recursive: true });
  symlinkSync(ws, link);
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
  const emit = async (name, event, ctx) => {
    let last;
    for (const fn of events[name] ?? []) { const r = await fn(event, ctx); if (r !== undefined) last = r; }
    return last;
  };
  let session = 0;
  // A fresh session (no branch entries of its own) opened at `cwd`.
  const makeCtx = (cwd = ws) => {
    const own = [];
    const id = `sess-${++session}`;
    return {
      cwd,
      model: { provider: 'antigravity-cli', id: 'gemini-4-neon' },
      sessionManager: { getBranch: () => own, getSessionId: () => id, getEntries: () => own },
      ui: { notify(msg, level = 'info') { notices.push({ msg, level }); } },
    };
  };
  const files = () => readdirSync(swarmDir).filter(x => x.endsWith('.json')).sort();
  const records = () => files().map(f => JSON.parse(readFileSync(join(swarmDir, f), 'utf8')));
  const record = (id) => JSON.parse(readFileSync(join(swarmDir, `${id}.json`), 'utf8'));
  const writeRecord = (sw) => writeFileSync(join(swarmDir, `${sw.id}.json`), JSON.stringify(sw, null, 2));
  return { root, ws, link, swarmDir, commands, notices, entries, emit, makeCtx, files, records, record, writeRecord,
    cleanup: () => { delete process.env.BORG_SWARM_DIR; rmSync(root, { recursive: true, force: true }); } };
}

/** `brain swarm <args>` of a private copy of brain.py (ROOT is its parent's parent), offline and unmetered. */
function brain(t, args, swarmDir = t.swarmDir) {
  const broot = join(t.root, 'brainroot');
  mkdirSync(join(broot, 'brain'), { recursive: true });
  copyFileSync(new URL('../brain/brain.py', import.meta.url), join(broot, 'brain', 'brain.py'));
  const r = spawnSync('python3', [join(broot, 'brain', 'brain.py'), 'swarm', ...args], {
    encoding: 'utf8', input: '', cwd: t.root,
    env: { ...process.env, HOME: t.root, BORG_SWARM_DIR: swarmDir, BRAIN_NO_METRICS: '1', UNIMATRIX_OFFLINE: '1' },
  });
  assert.equal(r.status, 0, `${r.stdout}\n${r.stderr}`);
  return JSON.parse(r.stdout);
}

test('OMP records a workspace by its real path, the same string brain.py records', async () => {
  const t = setupHarness();
  try {
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 spelled', t.makeCtx(`${t.link}/`));
    const [omp] = t.records();
    assert.equal(omp.cwd, t.ws);
    const other = join(t.root, 'other-store');
    mkdirSync(other);
    const py = brain(t, ['deploy', '--cwd', `${t.ws}/../ws`, '--rehearsal', 'spelled by python'], other);
    assert.equal(py.state.cwd, omp.cwd);
  } finally {
    t.cleanup();
  }
});

test("a mission brain.py deployed is stopped by the operator's /drones stop under any spelling of its workspace", async () => {
  for (const spelling of ['link', 'link/', 'ws/', 'ws/../ws', 'link/../ws']) {
    const t = setupHarness();
    try {
      const py = brain(t, ['deploy', '--cwd', `${t.link}/`, '--rehearsal', 'python mission']);
      await t.commands.drones.handler('stop', t.makeCtx(join(t.root, spelling)));
      const sw = t.record(py.id);
      assert.deepEqual([sw.active, sw.halted, sw.stopRequested], [false, true, true], spelling);
      assert.match(t.notices.at(-1).msg, new RegExp(`Halted swarm ${py.id}`), spelling);
    } finally {
      t.cleanup();
    }
  }
});

test('an older record under another spelling is still found: stop, resume and supersede reach it', async () => {
  for (const stored of ['link', 'ws/', 'ws/../ws']) {
    const t = setupHarness();
    try {
      await t.commands.drones.handler('deploy --concurrency 1 --budget 5 older', t.makeCtx());
      const [mine] = t.records();
      t.writeRecord({ ...mine, cwd: join(t.root, stored) + (stored.endsWith('/') ? '/' : '') });
      // a plain deploy in the workspace resumes it instead of opening a second active mission
      await t.commands.drones.handler('deploy another goal', t.makeCtx());
      assert.match(t.notices.at(-1).msg, new RegExp(`Resumed existing swarm ${mine.id}`), stored);
      assert.equal(t.files().length, 1, stored);
      await t.commands.drones.handler('stop', t.makeCtx(`${t.link}/`));
      assert.deepEqual([t.record(mine.id).halted, t.record(mine.id).stopRequested], [true, true], stored);
      // a replacement tombstones it: the store never holds two engaged records for one workspace
      await tick();

      await t.commands.drones.handler('deploy --new replacement', t.makeCtx(t.ws));
      const engagedHere = t.records().filter(s => s.active || s.halted);
      assert.deepEqual(engagedHere.map(s => s.goal), ['replacement'], stored);
    } finally {
      t.cleanup();
    }
  }
});

test('/drones deploy --new does not silently displace a mission whose drones are at work; --supersede stops them', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 at work elsewhere', ctx);
    const [old] = t.records();
    // a drone of another interface/process is at work on it
    const gather = old.waves[0].tasks.find(x => x.id === 'w1-gather');
    Object.assign(gather, { status: 'running', ownerPid: process.pid, ownerSession: 'foreign', heartbeatAt: new Date().toISOString() });
    t.writeRecord(old);
    await tick();

    await t.commands.drones.handler('deploy --new replacement', t.makeCtx(t.link));
    assert.equal(t.notices.at(-1).level, 'warning');
    assert.match(t.notices.at(-1).msg, /w1-gather/);
    assert.match(t.notices.at(-1).msg, /--supersede/);
    assert.deepEqual(t.files(), [`${old.id}.json`]);
    assert.deepEqual([t.record(old.id).active, t.record(old.id).stopRequested], [true, undefined]);
    // the operator insists: the old mission ends and its drones in flight are stopped
    await tick();

    await t.commands.drones.handler('deploy --new --supersede replacement', t.makeCtx(t.link));
    assert.match(t.notices.at(-1).msg, /DEPLOYED/);
    const after = t.record(old.id);
    assert.deepEqual([after.active, after.halted, after.stopRequested], [false, false, true]);
    assert.equal(t.files().length, 2);
  } finally {
    t.cleanup();
  }
});

test('/drones deploy --new does not silently leave finished work unaudited; --supersede replaces it', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 3 --budget 9 unaudited', ctx);
    const [old] = t.records();
    // The implementation wave's builder. (w3-verify, a builder-role task that runs
    // beside the auditor in wave 3, is not reviewed by it: R3-1, see test_omp_review_r3.mjs.)
    for (const w of old.waves) for (const task of w.tasks) if (task.id === 'w2-build') task.status = 'done';
    t.writeRecord(old);
    await tick();

    await t.commands.drones.handler('deploy --new replacement', ctx);
    assert.equal(t.notices.at(-1).level, 'warning');
    assert.match(t.notices.at(-1).msg, /w2-build/);
    assert.match(t.notices.at(-1).msg, /audit/i);
    assert.deepEqual(t.files(), [`${old.id}.json`]);
    assert.equal(t.record(old.id).active, true);
    // once an auditor reviewed it, --new replaces it as before
    for (const w of old.waves) for (const task of w.tasks) if (task.role === 'auditor') task.status = 'done';
    t.writeRecord(old);
    await tick();

    await t.commands.drones.handler('deploy --new second replacement', ctx);
    assert.match(t.notices.at(-1).msg, /DEPLOYED/);
    assert.equal(t.record(old.id).active, false);
    assert.equal(t.record(old.id).stopRequested, undefined); // nothing was in flight
    // and --supersede is the operator's word over unreviewed work
    const third = t.records().find(s => s.active);
    for (const w of third.waves) for (const task of w.tasks) if (task.role === 'builder') task.status = 'done';
    t.writeRecord(third);
    await tick();

    await t.commands.drones.handler('deploy --supersede third replacement', ctx);
    assert.match(t.notices.at(-1).msg, /DEPLOYED/);
    assert.equal(t.record(third.id).active, false);
  } finally {
    t.cleanup();
  }
});

test("the main agent's shell cannot deploy over a mission the operator stopped, nor with none engaged", async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    const bash = (id, command) => t.emit('tool_call', { toolCallId: id, toolName: 'bash', input: { command } }, ctx);
    const takeover = 'python3 brain/brain.py swarm deploy --new take over';
    assert.equal((await bash('mc-0', takeover))?.block, true); // no mission yet
    await t.commands.drones.handler('deploy --concurrency 1 --budget 5 stopped by a person', ctx);
    assert.equal((await bash('mc-1', takeover))?.block, true); // engaged: the approval gate (as before)
    await t.commands.drones.handler('stop', ctx);
    assert.equal(t.record(t.records()[0].id).routingReleased, true);
    for (const cmd of [takeover, 'brain swarm resume x', 'brain "swarm" run x']) {
      const r = await bash(`mc-${cmd}`, cmd);
      assert.equal(r?.block, true, cmd);
      assert.match(r.reason, /human act/, cmd);
    }
    for (const cmd of ['brain swarm list', 'git status', 'ls -la']) assert.equal(await bash(`ok-${cmd}`, cmd), undefined, cmd);
  } finally {
    t.cleanup();
  }
});

test('/drones deploy --new does not leave a stopped builder\'s partial work unaudited (R1-1, TS side)', async () => {
  const t = setupHarness();
  try {
    const ctx = t.makeCtx();
    await t.commands.drones.handler('deploy --concurrency 3 --budget 9 partial', ctx);
    const [old] = t.records();
    // what a cancelled OMP drone leaves: the task is pending again, but a drone ran on it
    for (const w of old.waves) for (const task of w.tasks) if (task.role === 'builder') { task.status = 'pending'; task.agentName = 'drone-1'; }
    // a reader that began is not a change to review (a finished one still counts, as before)
    for (const w of old.waves) for (const task of w.tasks) if (task.role === 'gatherer') { task.status = 'pending'; task.agentName = 'drone-0'; }
    t.writeRecord(old);
    await tick();

    await t.commands.drones.handler('deploy --new replacement', ctx);
    assert.equal(t.notices.at(-1).level, 'warning');
    assert.match(t.notices.at(-1).msg, /audit/i);
    assert.deepEqual(t.files(), [`${old.id}.json`]);
    assert.equal(t.record(old.id).active, true);
  } finally {
    t.cleanup();
  }
});
