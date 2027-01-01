// The OMP path of the human-only authorization channel (docs/security/AUTHORITY.md):
// /drones approve, recover, deploy, stop and the execution boundary go through
// `brain authority`, which talks to a real daemon running as its own user.
// Tests that need the daemon run as root (user creation); the level 0 and
// fail-closed tests run anywhere.
import assert from 'node:assert/strict';
import { test, after } from 'node:test';
import { chmodSync, mkdtempSync, mkdirSync, writeFileSync, rmSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { createHmac } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { registerDrones } from '../omp-extension/borg/drones.ts';

const REPO = fileURLToPath(new URL('..', import.meta.url));
const BRAIN_PY = join(REPO, 'brain', 'brain.py');
const ENV_PY = join(REPO, 'tests', 'authority_env.py');
const ROOT = process.getuid?.() === 0 && spawnSync('which', ['setpriv', 'useradd']).status === 0;
const SHOWN = 'git push origin feature';
// Test users are unique per run (tests/authority_env.py); every helper call of this run shares them.
process.env.AUTHORITY_TEST_SUFFIX ??= `n${process.pid % 100000}`;

function base32(s) {
  const abc = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  let bits = '';
  for (const ch of s.replace(/=+$/, '').toUpperCase()) bits += abc.indexOf(ch).toString(2).padStart(5, '0');
  const out = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) out.push(parseInt(bits.slice(i, i + 8), 2));
  return Buffer.from(out);
}

function totp(secret, offset = 0) {
  const step = Math.floor(Date.now() / 1000 / 30) + offset;
  const buf = Buffer.alloc(8);
  buf.writeBigUInt64BE(BigInt(step));
  const mac = createHmac('sha1', base32(secret)).update(buf).digest();
  const o = mac[19] & 15;
  return String((mac.readUInt32BE(o) & 0x7fffffff) % 1_000_000).padStart(6, '0');
}

const downs = [];
after(() => {
  for (const d of downs) d();
  if (ROOT) spawnSync('python3', [ENV_PY, 'down', '/nonexistent', '0', '--users']);
});

function daemon(extra = []) {
  const r = spawnSync('python3', [ENV_PY, 'up', ...extra], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
  const info = JSON.parse(r.stdout.trim().split('\n').pop());
  downs.push(() => spawnSync('python3', [ENV_PY, 'down', info.root, String(info.pid ?? 0)]));
  return info;
}

/** A mission (made at level 0) whose task b1 waits on SHOWN, and a harness around the extension. */
function setup(config) {
  const root = mkdtempSync(join(tmpdir(), 'authority-omp-'));
  const cwd = join(root, 'ws');
  const swarmDir = join(root, 'index', 'swarms');
  mkdirSync(cwd, { recursive: true });
  mkdirSync(swarmDir, { recursive: true });
  const env = { ...process.env, BORG_SWARM_DIR: swarmDir, BRAIN_NO_METRICS: '1' };
  delete env.BORG_DRONE;
  const made = spawnSync('python3', ['-c', `
import sys, json, importlib.util
spec = importlib.util.spec_from_file_location("b", ${JSON.stringify(BRAIN_PY)})
B = importlib.util.module_from_spec(spec); spec.loader.exec_module(B)
from pathlib import Path
store = Path(${JSON.stringify(swarmDir)})
rc, out = B.queen_deploy(store, "g", cwd=${JSON.stringify(cwd)}, new=True, plan={"waves": [{"tasks": [{"id": "b1", "role": "builder", "title": "push"}]}]})
sid = out["id"]
with B._SwarmLock(store):
    sw = B._load_swarm(store, sid); _w, t = B._find_task(sw, "b1")
    t.update(requiresApproval=True, status="blocked-approval", approvalReasons=B.sentinel_authorize_command(${JSON.stringify(SHOWN)}),
             blockedCommand=${JSON.stringify(SHOWN)}, blockedCommandDigest=B.sentinel_command_digest(${JSON.stringify(SHOWN)}))
    B._save_swarm(store, sw)
print(sid)
`], { encoding: 'utf8', env });
  assert.equal(made.status, 0, made.stderr);
  const sid = made.stdout.trim();
  // The brain the extension runs: reads the test configuration (a test's own copy of the program).
  const wrapper = join(root, 'brain');
  writeFileSync(wrapper, `#!/usr/bin/env python3
import sys, importlib.util
spec = importlib.util.spec_from_file_location("brain", ${JSON.stringify(BRAIN_PY)})
m = importlib.util.module_from_spec(spec); sys.modules["brain"] = m; spec.loader.exec_module(m)
m.AUTHORITY_CONFIG = ${JSON.stringify(config)}
sys.exit(m.main())
`, { mode: 0o755 });
  const events = {};
  const commands = {};
  const entries = [];
  const notices = [];
  const pi = {
    on(name, fn) { (events[name] ??= []).push(fn); },
    registerCommand(name, def) { commands[name] = def; },
    registerTool() {},
    appendEntry(customType, data) { entries.push({ type: 'custom', customType, data }); },
    async exec() { return { stdout: '', stderr: '', code: 1 }; },
  };
  const saved = process.env.BORG_SWARM_DIR;
  process.env.BORG_SWARM_DIR = swarmDir;
  registerDrones(pi, {
    stateFor: () => ({ objective: null, cwd }),
    checkpointViaCli: async () => ({ ok: true, detail: 'checkpoint skipped (test)' }),
    brainBin: wrapper,
    swarmDir,
    authorityConfig: config,
    sandboxMode: () => 'off',
  });
  if (saved === undefined) delete process.env.BORG_SWARM_DIR; else process.env.BORG_SWARM_DIR = saved;
  const ctx = {
    cwd,
    model: { provider: 'antigravity-cli', id: 'gemini-4-neon' },
    sessionManager: { getBranch: () => entries, getSessionId: () => 'sess-main', getEntries: () => entries },
    ui: { notify(msg, level = 'info') { notices.push({ msg, level }); } },
  };
  const drones = async (args) => {
    notices.length = 0;
    await commands.drones.handler(args, ctx);
    return notices.map(n => n.msg).join('\n');
  };
  const bash = async (command) => {
    let last;
    for (const fn of events.tool_call ?? []) {
      const r = await fn({ toolName: 'bash', toolCallId: `c${Math.random()}`, input: { command } }, ctx);
      if (r !== undefined) last = r;
    }
    return last;
  };
  let seq = 0;
  const spawn = async (text) => {
    const toolCallId = `tc-${++seq}`;
    for (const fn of events.tool_call ?? []) await fn({ toolCallId, toolName: 'task', input: { tasks: [{ agent: 'scout', task: text }] } }, ctx);
    let last;
    for (const fn of events.before_subagent_spawn ?? []) {
      const r = await fn({ agent: 'scout', patterns: ['antigravity-cli/gemini-4-hydrogen:medium'], parentToolCallId: toolCallId, itemIndex: 0 }, ctx);
      if (r !== undefined) last = r;
    }
    return last;
  };
  const brain = (...args) => spawnSync(wrapper, args, { encoding: 'utf8', env });
  const store = () => JSON.parse(readFileSync(join(swarmDir, `${sid}.json`), 'utf8'));
  downs.push(() => rmSync(root, { recursive: true, force: true }));
  return { sid, cwd, swarmDir, drones, bash, spawn, brain, store };
}

test('level 0: /drones status says authorization is not enforced', async () => {
  const h = setup(join(tmpdir(), 'no-such-authority-config.json'));
  const out = await h.drones('status');
  assert.match(out, /authority: authorization not enforced \(single user\)/);
});

test('enforced but unverifiable: nothing approved, spawns held, the label says so', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'authority-broken-'));
  const cfg = join(dir, 'authority.json');
  writeFileSync(cfg, JSON.stringify({ socket: join(dir, 'none.sock'), daemonUser: 'root' }));
  chmodSync(cfg, 0o666); // writable by anyone: cannot be trusted, so enforced and fail closed
  downs.push(() => rmSync(dir, { recursive: true, force: true }));
  const h = setup(cfg);
  await h.drones(`recover ${h.sid}`);
  assert.match(await h.drones('status'), /authorization enforced but not verifiable/);
  // A forged store approval: the extension does not honour it.
  const sw = h.store();
  Object.assign(sw.waves[0].tasks[0], { approved: true, status: 'pending' });
  writeFileSync(join(h.swarmDir, `${h.sid}.json`), JSON.stringify(sw));
  const r = await h.bash(SHOWN);
  assert.equal(r?.block, true, 'a forged approval must not let the command through');
  const out = await h.drones('approve b1 123456');
  assert.match(out, /Nothing was approved/);
  const s = await h.spawn('read the README');
  assert.equal(s?.block, true);
  assert.match(s.reason, /cannot be trusted.*nothing starts/);
});

test('enforced: /drones approve needs the code; the approval is spent once, on that command', { skip: !ROOT }, async () => {
  const d = daemon();
  const h = setup(d.config);
  await h.drones(`recover ${h.sid}`);
  let out = await h.drones('approve b1');
  assert.match(out, /Nothing was approved yet\. The authorization request \w+: APPROVE task b1/);
  out = await h.drones('approve b1 000000');
  assert.match(out, /Nothing was approved: wrong or expired code/);
  assert.notEqual(h.store().waves[0].tasks[0].approved, true);
  assert.equal((await h.bash(SHOWN))?.block, true);
  out = await h.drones(`approve b1 ${totp(d.secret, 1)}`);
  assert.match(out, /Approved b1 .*The daemon approved authorization request/s);
  assert.equal((await h.bash('git push origin HEAD:main'))?.block, true, 'another command');
  assert.equal(await h.bash(SHOWN), undefined, 'the approved command, once');
  assert.equal((await h.bash(SHOWN))?.block, true, 'single use');
  const audit = JSON.parse(h.brain('authority', 'audit').stdout);
  assert.ok(audit.lines.some(l => l.event === 'consume'));
});

test('enforced: /drones stop is recorded; recover and deploy over it need the code', { skip: !ROOT }, async () => {
  const d = daemon();
  const h = setup(d.config);
  await h.drones(`recover ${h.sid}`);
  let out = await h.drones('stop');
  assert.match(out, /recorded by the authorization service/);
  const st = JSON.parse(h.brain('authority', 'status').stdout);
  assert.equal(st.stops[0].mission, h.sid);
  out = await h.drones(`recover ${h.sid}`);
  assert.match(out, /Nothing was approved yet.*RESUME mission/s);
  assert.equal(h.store().stopRequested, true);
  // The agent clears the stop in the store and rebinds: every spawn is still held by the daemon's stop.
  const sw = h.store();
  Object.assign(sw, { active: true, halted: false, haltReason: null });
  delete sw.stopRequested;
  delete sw.routingReleased;
  writeFileSync(join(h.swarmDir, `${h.sid}.json`), JSON.stringify(sw));
  await h.drones(`recover ${h.sid}`);
  const s = await h.spawn('read the README');
  assert.equal(s?.block, true);
  assert.match(s.reason, /stopped by the operator/);
  out = await h.drones('deploy --supersede another goal');
  assert.match(out, /Nothing was approved yet.*DEPLOY OVER A STOP/s);
  out = await h.drones(`recover ${h.sid} 111111`);
  assert.match(out, /Nothing was approved: wrong or expired code/);
  out = await h.drones(`recover ${h.sid} ${totp(d.secret, 1)}`);
  assert.match(out, /Recovered swarm .*ACTIVE/);
  assert.equal(JSON.parse(h.brain('authority', 'status').stdout).stops.length, 0);
});
