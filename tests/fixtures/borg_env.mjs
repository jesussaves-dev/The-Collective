// Shared harness for Node tests that drive the OMP extension against a
// disposable vault and swarm store (same setup as tests/test_borg_commands.mjs).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtempSync, mkdirSync, copyFileSync, rmSync, writeFileSync, readFileSync, readdirSync, existsSync, symlinkSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import register from '../../omp-extension/second-brain.ts';
import { isMain, resolveBrainBin, tokenizeArgs } from '../../omp-extension/borg/types.ts';
import { fileURLToPath } from 'node:url';

const SANDBOX_BIN = fileURLToPath(new URL('../../bin/borg-sandbox', import.meta.url));
const SANDBOX_AVAILABLE = spawnSync(SANDBOX_BIN, ['--probe']).status === 0;

export function setupEnv(sharedDb = false) {
  const root = mkdtempSync(join(tmpdir(), 'collective-borg-'));
  const cwd = join(root, 'workspace', 'demo');
  const notes = join(root, 'vault', 'projects', 'demo');
  const binDir = join(root, 'bin');
  const brainDir = join(root, 'brain');
  for (const d of [cwd, notes, binDir, brainDir]) mkdirSync(d, { recursive: true });
  copyFileSync(new URL('../../brain/brain.py', import.meta.url), join(brainDir, 'brain.py'));
  copyFileSync(new URL('../../brain/unimatrix.html', import.meta.url), join(brainDir, 'unimatrix.html'));
  const brainWrapper = join(binDir, 'brain');
  writeFileSync(brainWrapper, `#!/bin/sh\nexec python3 "${join(brainDir, 'brain.py')}" "$@"\n`, { mode: 0o755 });

  // Isolated shared swarm store for this harness root (OMP extension + brain CLI read the same dir).
  const indexDir = join(root, sharedDb ? 'shared-index' : 'index');
  process.env.BORG_SWARM_DIR = join(indexDir, 'swarms');
  const env = { ...process.env, BRAIN_NO_METRICS: '1', BRAIN_PROJECT: 'demo' };
  delete env.BRAIN_HOME;
  const runBrain = (...args) =>
    spawnSync('python3', [join(brainDir, 'brain.py'), ...args], { cwd, env, encoding: 'utf8' });

  const events = {};
  const commands = {};
  const tools = {};
  const entries = [];
  const notices = [];
  let label = '';

  const pi = {
    setLabel(l) {
      label = l;
    },
    on(name, fn) {
      (events[name] ??= []).push(fn);
    },
    registerCommand(name, def) {
      commands[name] = def;
    },
    registerTool(def) {
      tools[def.name] = def;
    },
    appendEntry(customType, data) {
      entries.push({ type: 'custom', customType, data });
    },
    async exec(_cmd, args, opts = {}) {
      // Redirect brain invocations to the isolated temp vault CLI.
      const r = spawnSync('python3', [join(brainDir, 'brain.py'), ...args], {
        cwd: opts.cwd || cwd,
        env,
        encoding: 'utf8',
      });
      return { stdout: r.stdout || '', stderr: r.stderr || '', code: r.status ?? 1 };
    },
  };

  if (sharedDb) {
    const previous = process.env.UNIMATRIX_DB;
    delete process.env.BORG_SWARM_DIR;
    process.env.UNIMATRIX_DB = join(indexDir, 'brain.db');
    try {
      register(pi);
    } finally {
      if (previous === undefined) delete process.env.UNIMATRIX_DB;
      else process.env.UNIMATRIX_DB = previous;
      process.env.BORG_SWARM_DIR = env.BORG_SWARM_DIR;
    }
  } else register(pi);

  const makeCtx = (overrides = {}) => ({
    cwd,
    model: { provider: 'antigravity-cli', id: 'gemini-4-neon' },
    sessionManager: {
      getBranch: () => entries,
      getSessionId: () => 'sess-main',
      getEntries: () => entries,
    },
    ui: {
      notify(msg, level = 'info') {
        notices.push({ msg, level });
      },
    },
    ...overrides,
  });

  const emit = async (name, event, ctx) => {
    let last;
    for (const fn of events[name] ?? []) {
      const res = await fn(event, ctx);
      if (res !== undefined) last = res;
    }
    return last;
  };

  return {
    root,
    swarmDir: join(indexDir, 'swarms'),
    indexDir,
    cwd,
    notes,
    env,
    runBrain,
    events,
    commands,
    tools,
    entries,
    notices,
    getLabel: () => label,
    makeCtx,
    emit,
    cleanup: () => rmSync(root, { recursive: true, force: true }),
  };
}
export { SANDBOX_BIN, SANDBOX_AVAILABLE };
