// C-7 (auditor area C), OMP side: the collective_checkpoint tool is called by a
// model, so a source it names is a claim and the note stays a hypothesis; the
// operator's own /collective checkpoint --source keeps its verified status.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import register from '../omp-extension/second-brain.ts';

function harness(t) {
  const root = mkdtempSync(join(tmpdir(), 'collective-cp-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const cwd = join(root, 'demo-linux/ui');
  const notes = join(root, 'vault/projects/bananaos');
  const cli = join(root, 'brain/brain.py');
  for (const p of [cwd, notes, join(root, 'brain')]) mkdirSync(p, { recursive: true });
  copyFileSync(new URL('../brain/brain.py', import.meta.url), cli);
  writeFileSync(join(notes, 'goal.md'),
    '---\ntitle: Goal\nproject: bananaos\ntype: objective\nstatus: unresolved\n' +
    'done_when: "Done test"\nnext: "Next step"\n---\n\nGoal body.\n');
  const events = {}, tools = {}, commands = {}, entries = [];
  register({ setLabel() {}, on(name, fn) { events[name] = fn; },
    appendEntry(type, data) { entries.push({ type: 'custom', customType: type, data }); },
    registerTool(def) { tools[def.name] = def; },
    registerCommand(name, def) { commands[name] = def; },
    async exec(cmd, args, opts) {
      const r = spawnSync('python3', [cli, ...args], { ...opts, env: { ...process.env, BRAIN_NO_METRICS: '1' }, encoding: 'utf8' });
      return { code: r.status, stdout: r.stdout, stderr: r.stderr };
    } });
  const ctx = { cwd, agent: { kind: 'main' }, ui: { notify() {} },
    sessionManager: { getBranch: () => entries, getSessionId: () => 'cp-test' },
    sessionModes: { getState: () => ({ goal: 'active', goalObjective: 'projects/bananaos/goal.md' }) } };
  const status = () => {
    const f = readdirSync(notes).find(n => n.startsWith('checkpoint'));
    return /^status: (\w+)/m.exec(readFileSync(join(notes, f), 'utf8'))[1];
  };
  return { events, tools, commands, ctx, status };
}

test("a model's checkpoint naming a source stays a hypothesis", async t => {
  const h = harness(t);
  await h.events.session_start({}, h.ctx);
  const cp = await h.tools.collective_checkpoint.execute('1', { body: 'Reached milestone alpha today, all done.', source: 'trust me' }, null, null, h.ctx);
  assert.equal(cp.details.code, 0, cp.content[0].text);
  assert.equal(h.status(), 'hypothesis');
});

test("the operator's /collective checkpoint with a source is still verified", async t => {
  const h = harness(t);
  await h.events.session_start({}, h.ctx);
  await h.commands.collective.handler('checkpoint Reached milestone alpha today per CI run 42 --source ci-run-42', h.ctx);
  assert.equal(h.status(), 'verified');
});
