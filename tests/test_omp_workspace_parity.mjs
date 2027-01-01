// OMP side of A-2 (brain.py: 8f5b707, tests/test_queen_lifecycle_fixes.py).
// A-2: one workspace has one spelling in the shared mission store, the real
// path, whichever interface wrote the record; `ws/`, `ws/../ws` or a link to
// ws name the same missions (older records compared by real path too).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdtempSync, mkdirSync, readFileSync, readdirSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import register from '../omp-extension/second-brain.ts';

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
  return { root, ws, link, swarmDir, commands, notices, entries, makeCtx, files, records, record, writeRecord,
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
      await t.commands.drones.handler('deploy --new replacement', t.makeCtx(t.ws));
      const engagedHere = t.records().filter(s => s.active || s.halted);
      assert.deepEqual(engagedHere.map(s => s.goal), ['replacement'], stored);
    } finally {
      t.cleanup();
    }
  }
});
