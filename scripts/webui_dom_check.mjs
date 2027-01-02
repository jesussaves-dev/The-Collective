// DOM-level qualification of the Unimatrix web UI against a live backend.
//   node scripts/webui_dom_check.mjs <url-with-#t=token> [--dom <path to node_modules>]
// Started by scripts/qualify_webui.py, which brings up `unimatrix web` on a
// synthetic root with a synthetic loopback provider. Loads the real
// index.html and app.js in jsdom (scripts executed, fetch going to the real
// server), drives every view and prints a JSON report. jsdom runs the app's
// JavaScript and DOM but does no CSS layout or painting: this checks that
// every view loads and shows live backend data without script errors, and
// the JS side of the responsive layout (media-query-driven drawers). It is
// NOT a substitute for a real browser; screenshots come from
// scripts/screenshot_views.py.
import { createRequire } from 'node:module';
import { TextDecoder, TextEncoder } from 'node:util';

const args = process.argv.slice(2);
const url = args.find(a => a.startsWith('http'));
const domIdx = args.indexOf('--dom');
const require = createRequire(domIdx >= 0 ? `${args[domIdx + 1].replace(/\/$/, '')}/` : import.meta.url);
const { JSDOM, VirtualConsole } = require('jsdom');

const report = { checks: [], errors: [] };
const check = (name, ok, detail = '') => report.checks.push({ name, ok: Boolean(ok), detail: String(detail).slice(0, 300) });
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function waitFor(fn, ms = 8000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    try {
      const v = fn();
      if (v) return v;
    } catch { /* not yet */ }
    await sleep(50);
  }
  return null;
}

function stubMedia(win, width) {
  // A width-aware matchMedia so the app's narrow/drawer logic is exercised.
  win.innerWidth = width;
  win.matchMedia = q => {
    const max = /max-width:\s*(\d+)px/.exec(q);
    const min = /min-width:\s*(\d+)px/.exec(q);
    const matches = (max ? width <= Number(max[1]) : true) && (min ? width >= Number(min[1]) : true) && !/reduce/.test(q);
    return { matches, media: q, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} };
  };
}

async function load(width) {
  const base = new URL(url);
  const html = await (await fetch(new URL('/', base))).text();
  const vc = new VirtualConsole();
  vc.on('jsdomError', e => report.errors.push(`jsdom: ${e.message}`));
  vc.on('error', (...a) => report.errors.push(`console.error: ${a.join(' ')}`));
  const dom = new JSDOM(html, {
    url: url, runScripts: 'outside-only', pretendToBeVisual: true, virtualConsole: vc,
  });
  const win = dom.window;
  stubMedia(win, width);
  // Node's fetch validates the signal against its own realm.
  win.AbortController = globalThis.AbortController;
  win.AbortSignal = globalThis.AbortSignal;
  win.fetch = (input, init) => fetch(new URL(String(input), base), init);
  win.TextDecoder = TextDecoder;
  win.TextEncoder = TextEncoder;
  win.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: () => () => ({}) });
  win.HTMLElement.prototype.scrollIntoView = () => {};
  win.HTMLFormElement.prototype.requestSubmit = function () { this.dispatchEvent(new win.Event('submit', { cancelable: true, bubbles: true })); };
  win.addEventListener('error', e => report.errors.push(`window.error: ${e.message}`));
  win.addEventListener('unhandledrejection', e => report.errors.push(`unhandledrejection: ${e.reason?.message ?? e.reason}`));
  const js = await (await fetch(new URL('/app.js', base))).text();
  win.eval(js);
  return dom;
}

async function main() {
  if (!url) {
    console.error('usage: webui_dom_check.mjs <url> [--dom node_modules]');
    process.exit(2);
  }
  const dom = await load(1440);
  const win = dom.window;
  const $ = s => win.document.querySelector(s);
  const text = s => ($(s)?.textContent ?? '').replace(/\s+/g, ' ').trim();
  const view = async name => {
    $(`.rail-link[data-view="${name}"]`)?.dispatchEvent(new win.MouseEvent('click', { bubbles: true }));
    await sleep(400);
    return $(`#view-${name}`)?.classList.contains('active');
  };

  // Scripted chat turns / session payloads for the open-turn checks below,
  // fed through fetch so the app code under test (offerTurn, takeUpTurn, the
  // slash commands, the settings form) is the real thing; recorded settings
  // and chat posts are asserted on. Everything not scripted goes to the
  // live server exactly as before.
  const realFetch = win.fetch;
  const chatPosts = [], settingsPosts = [];
  let scriptedChat = null, scriptedSession = null;
  win.fetch = (input, init) => {
    const path = String(input);
    if (init?.method === 'POST' && (path === '/api/chat' || path === '/api/settings')) {
      const body = JSON.parse(init.body || '{}');
      if (path === '/api/settings') settingsPosts.push(body);
      else {
        chatPosts.push(body);
        if (scriptedChat || body.retry || body.continue || body.restart) {
          const events = scriptedChat || [{ type: 'done', final: 'SUMMARY: taken up again' }];
          scriptedChat = null;
          return Promise.resolve(new Response(events.map(e => JSON.stringify(e)).join('\n') + '\n',
            { status: 200, headers: { 'Content-Type': 'application/x-ndjson' } }));
        }
      }
    }
    if (init?.method !== 'POST' && scriptedSession && path.startsWith('/api/sessions/')) {
      return Promise.resolve(new Response(JSON.stringify(scriptedSession),
        { status: 200, headers: { 'Content-Type': 'application/json' } }));
    }
    return realFetch(input, init);
  };

  const linked = await waitFor(() => /synthetic|model/i.test(text('#app-shell')) && text('#tm-rss') && !/^—?$/.test(text('#tm-rss')));
  check('status bar shows live backend data (model, RSS)', linked, `rss=${text('#tm-rss')}`);
  check('token accepted (no TOKEN REJECTED)', !/TOKEN REJECTED/.test(text('#link-pill')), text('#link-pill'));

  check('Command Center view activates', await view('command'));
  const mission = await waitFor(() => /synthetic qualification mission/i.test(text('#mission-list')) && text('#mission-list'));
  check('Command Center lists the seeded mission from the store', mission, text('#mission-list').slice(0, 160));
  check('a deployed-but-idle mission shows STANDBY, not a fake ACTIVE', /STANDBY/.test(text('#mission-list')));

  check('Sentinel view activates', await view('sentinel'));
  const gated = await waitFor(() => /remote git push/.test(text('#approval-list')) && text('#approval-list'));
  check('Sentinel shows the gated task with the engine reason', gated, text('#approval-list').slice(0, 200));

  check('Collective Memory view activates', await view('memory'));
  $('#memory-q').value = 'unimatrix';
  $('#memory-form').dispatchEvent(new win.Event('submit', { cancelable: true, bubbles: true }));
  const hits = await waitFor(() => $('#memory-results')?.children.length > 0 && !/searching/i.test(text('#memory-results')) && text('#memory-results'));
  check('memory search returns notes from the synthetic vault', hits && /unimatrix/i.test(hits), String(hits).slice(0, 160));

  check('Unimatrix graph view activates', await view('unimatrix'));
  await sleep(800);
  check('graph view reports a status from the backend', text('#graph-status-text').length > 0, text('#graph-status-text'));

  check('Assimilation view activates', await view('assimilation'));
  check('Settings view activates', await view('settings'));
  const settings = await waitFor(() => text('#settings-body').length > 20 && text('#settings-body'));
  check('Settings renders provider configuration', settings && /provider|model/i.test(settings), String(settings).slice(0, 160));
  const save = () => $('#settings-form').dispatchEvent(new win.Event('submit', { cancelable: true, bubbles: true }));
  const field = (k) => $(`#settings-form input[name="${k}"]`);
  const formField = k => $(`#settings-form [name="${k}"]`);
  check('settings shows the loaded timeout and internet values',
    formField('timeout-default')?.value === '300' && formField('timeout-connect')?.value === '15'
    && formField('timeout-deadline')?.value === '1800' && formField('internet-access')?.value === 'off'
    && formField('internet-search-url')?.value === '',
    `default=${formField('timeout-default')?.value} connect=${formField('timeout-connect')?.value} deadline=${formField('timeout-deadline')?.value} access=${formField('internet-access')?.value} url=${formField('internet-search-url')?.value}`);
  formField('timeout-default').value = '120';
  formField('internet-access').value = 'on';
  formField('internet-search-url').value = 'http://127.0.0.1:8888';
  check('Claude mode is off until a person chooses it', formField('claude-mode')?.value === 'off');
  formField('claude-mode').value = 'all';
  let settingsBefore = settingsPosts.length;
  let savedInput = formField('timeout-default');
  save();
  const sentSettings = await waitFor(() => settingsPosts.length > settingsBefore && settingsPosts.at(-1));
  check('saving settings sends only the changed timeout and internet choice',
    sentSettings && JSON.stringify(sentSettings.timeouts) === '{"default":120}'
    && JSON.stringify(sentSettings.internet) === '{"internetAccess":true,"searxngUrl":"http://127.0.0.1:8888"}',
    JSON.stringify(sentSettings && { timeouts: sentSettings.timeouts, internet: sentSettings.internet }));
  check('saving settings sends the chosen Claude mode',
    JSON.stringify(sentSettings?.claude) === '{"claudeMode":true,"claudeSession":null}', JSON.stringify(sentSettings?.claude));
  // The form is rebuilt from the server after a save; a fresh input element
  // (not just the values we typed) marks that refresh as landed.
  const savedShown = await waitFor(() => formField('timeout-default') && formField('timeout-default') !== savedInput
    && formField('timeout-default').value === '120' && formField('internet-access').value === 'on'
    && formField('internet-search-url').value === 'http://127.0.0.1:8888');
  check('the saved Claude mode is shown again', savedShown && formField('claude-mode').value === 'all');
  check('the saved timeout and internet choice are shown again', savedShown,
    `default=${formField('timeout-default')?.value} access=${formField('internet-access')?.value} url=${formField('internet-search-url')?.value}`);
  settingsBefore = settingsPosts.length;
  savedInput = formField('timeout-default');
  save();
  const sentUnchanged = await waitFor(() => settingsPosts.length > settingsBefore && settingsPosts.at(-1));
  const unchangedShown = await waitFor(() => formField('timeout-default') && formField('timeout-default') !== savedInput);
  check('saving with nothing changed sends no timeout or internet change',
    sentUnchanged && unchangedShown && JSON.stringify(sentUnchanged.timeouts) === '{}' && JSON.stringify(sentUnchanged.internet) === '{}',
    JSON.stringify(sentUnchanged && { timeouts: sentUnchanged.timeouts, internet: sentUnchanged.internet }));

  check('daily budgets: the Queen has no hard limit and a notice level',
    field('queenMaxTokensPerDay')?.value === '' && field('queenWarnTokensPerDay')?.value === '500000');
  field('globalMaxTokensPerDay').value = '60000';
  field('queenWarnTokensPerDay').value = '';
  field('queenMaxTokensPerDay').value = '0';
  save();
  check('a budget of 0 is refused, nothing is saved', await waitFor(() => /above 0/.test(text('#settings-form [data-error]'))));
  field('queenMaxTokensPerDay').value = '';
  save();
  const kept = await waitFor(() => /60\.0k tok/.test(text('#limits')) && field('globalMaxTokensPerDay')?.value === '60000'
    && field('queenWarnTokensPerDay')?.value === '' && field('globalMaxCostUsdPerDay')?.value === '0' && 'saved');
  check('daily budgets are saved and shown again', kept, text('#settings-form [data-error]') + text('#limits').slice(-200));

  check('Queen view activates', await view('queen'));
  $('#composer-text').value = 'Hello Queen, report status in `code`.';
  $('#composer').dispatchEvent(new win.Event('submit', { cancelable: true, bubbles: true }));
  const reply = await waitFor(() => /SUMMARY/.test(text('#messages')) && text('#messages'), 15000);
  check('Queen chat streams a reply from the (synthetic) provider', reply, text('#messages').slice(-160));
  const sessions = await waitFor(() => $('#session-select')?.options.length > 0);
  check('chat created a session that the session list shows', sessions);

  // Open turns: a budget/error event offers the turn's actions, unknown calls
  // are named, reopening a session shows its open turn (or none), and the
  // /retry, /resume, /restart slash commands act on the open turn.
  const turnRow = label => [...win.document.querySelectorAll('#messages .turn-row')]
    .filter(r => (r.querySelector('.turn-meta')?.textContent || '').includes(label)).at(-1);
  const turnButtons = row => row ? [...row.querySelectorAll('.turn-actions button')].map(b => b.textContent.replace(/\s+/g, ' ').trim()) : [];
  const sendChat = t => { $('#composer-text').value = t; $('#composer').dispatchEvent(new win.Event('submit', { cancelable: true, bubbles: true })); };
  const pressTurnButton = (row, label) => [...(row?.querySelectorAll('.turn-actions button') || [])]
    .find(b => b.textContent.includes(label))?.dispatchEvent(new win.MouseEvent('click', { bubbles: true }));
  const idle = () => waitFor(() => !$('#chat-send').disabled);
  const turnView = unknowns => ({ steps_used: 3, max_steps: 5, remaining: 2, usage: { prompt_tokens: 120, completion_tokens: 30 },
    reason: 'step_budget', completed_calls: 2, unknown: unknowns, actions: ['retry', 'restart'] });

  await idle();
  const sessionId = $('#session-select').value;
  scriptedChat = [{ type: 'started', session_id: sessionId, model: 'synthetic/model-a' },
    { type: 'budget', message: 'Step budget exhausted.', steps_used: 3, max_steps: 5, turn: turnView([]) }];
  sendChat('budget probe');
  const budgetRow = await waitFor(() => turnRow('STEP BUDGET'));
  check('a budget event offers exactly retry and restart, with the steps used',
    budgetRow && JSON.stringify(turnButtons(budgetRow)) === JSON.stringify(['↻ RETRY', 'RESTART'])
    && /Steps used 3 of 5/.test(budgetRow.textContent), budgetRow && turnButtons(budgetRow).join('|') + ' ' + budgetRow.textContent.slice(0, 120));
  let postsBefore = chatPosts.length;
  pressTurnButton(budgetRow, 'RETRY');
  const retryPosted = await waitFor(() => chatPosts.length > postsBefore && chatPosts.at(-1));
  check('pressing RETRY posts only retry:true and no user text',
    retryPosted && retryPosted.text === '' && retryPosted.retry === true && !('continue' in retryPosted) && !('restart' in retryPosted)
    && retryPosted.session_id === sessionId, JSON.stringify(retryPosted));
  await idle();

  scriptedChat = [{ type: 'started', session_id: sessionId, model: 'synthetic/model-a' },
    { type: 'error', message: 'provider timed out', kind: 'timeout', timeout_seconds: 300,
      turn: { ...turnView(['write_file', 'read_file']), steps_used: 24, max_steps: 24, remaining: 0, reason: 'timeout', actions: ['resume', 'restart'] } }];
  sendChat('error probe');
  const errorRow = await waitFor(() => turnRow('QUEEN ERROR'));
  check('an error event offers exactly resume and restart, with the steps used',
    errorRow && JSON.stringify(turnButtons(errorRow)) === JSON.stringify(['CONTINUE ▸', 'RESTART'])
    && /Steps used 24 of 24/.test(errorRow.textContent), errorRow && turnButtons(errorRow).join('|') + ' ' + errorRow.textContent.slice(0, 120));
  check('the calls whose outcome is unknown are named to the operator',
    errorRow && /outcome unknown: write_file, read_file/.test(errorRow.textContent), errorRow?.textContent.slice(0, 180));
  postsBefore = chatPosts.length;
  pressTurnButton(errorRow, 'CONTINUE');
  const resumePosted = await waitFor(() => chatPosts.length > postsBefore && chatPosts.at(-1));
  check('pressing CONTINUE posts only continue:true and no user text',
    resumePosted && resumePosted.text === '' && resumePosted.continue === true && !('retry' in resumePosted) && !('restart' in resumePosted)
    && resumePosted.session_id === sessionId, JSON.stringify(resumePosted));
  await idle();

  scriptedSession = { id: sessionId, events: [{ type: 'user', text: 'open turn probe' }], turn: turnView(['read_file']) };
  $('#session-select').dispatchEvent(new win.Event('change', { bubbles: true }));
  const openRow = await waitFor(() => turnRow('OPEN TURN'));
  check('opening a session whose turn is open shows the turn with its actions',
    openRow && JSON.stringify(turnButtons(openRow)) === JSON.stringify(['↻ RETRY', 'RESTART'])
    && /Steps used 3 of 5/.test(openRow.textContent) && /outcome unknown: read_file/.test(openRow.textContent),
    openRow?.textContent.slice(0, 180));
  scriptedSession = { ...scriptedSession, turn: null };
  $('#session-select').dispatchEvent(new win.Event('change', { bubbles: true }));
  const closed = await waitFor(() => text('#messages').includes('open turn probe') && !turnRow('OPEN TURN'));
  check('opening a session whose turn is null shows no turn actions',
    closed && !win.document.querySelector('#messages .turn-actions button'), text('#messages').slice(0, 160));

  scriptedSession = { id: sessionId, events: [{ type: 'user', text: 'open turn probe' }], turn: turnView([]) };
  for (const [cmd, flag] of [['/retry', 'retry'], ['/resume', 'continue'], ['/restart', 'restart']]) {
    postsBefore = chatPosts.length;
    sendChat(cmd);
    const posted = await waitFor(() => chatPosts.length > postsBefore && chatPosts.at(-1));
    check(`typed ${cmd} acts on the open turn: posts only ${flag}:true with no user text`,
      posted && posted.text === '' && posted[flag] === true
      && ['retry', 'continue', 'restart'].filter(m => posted[m] === true).length === 1 && posted.session_id === sessionId,
      JSON.stringify(posted));
    await idle();
  }
  scriptedSession = { ...scriptedSession, turn: null };
  postsBefore = chatPosts.length;
  sendChat('/retry');
  await sleep(600);
  check('typed /retry with no open turn posts nothing',
    chatPosts.length === postsBefore && /Nothing to retry/.test(text('#toast-rack')), text('#toast-rack'));
  scriptedSession = null;

  // Responsive behaviour that JavaScript controls (CSS layout needs a browser).
  const phone = await load(390);
  const p$ = s => phone.window.document.querySelector(s);
  await sleep(600);
  p$('#nav-toggle')?.dispatchEvent(new phone.window.MouseEvent('click', { bubbles: true }));
  await sleep(100);
  check('phone width: the menu opens the sidebar as a drawer with a scrim', p$('#sidebar')?.classList.contains('open') && p$('#scrim') && !p$('#scrim').hidden);
  p$('.rail-link[data-view="command"]')?.dispatchEvent(new phone.window.MouseEvent('click', { bubbles: true }));
  await sleep(200);
  check('phone width: choosing a view closes the drawer', !p$('#sidebar')?.classList.contains('open'));

  const a11y = [...win.document.querySelectorAll('button')].filter(b => !(b.textContent.trim() || b.getAttribute('aria-label') || b.title));
  check('every button has an accessible name', a11y.length === 0, a11y.map(b => b.id || b.className).join(', '));
  check('no script errors while driving the UI', report.errors.length === 0, report.errors.join(' | '));

  report.ok = report.checks.every(c => c.ok);
  console.log(JSON.stringify(report, null, 2));
  dom.window.close();
  phone.window.close();
  process.exit(report.ok ? 0 : 1);
}

main().catch(e => {
  console.log(JSON.stringify({ ok: false, fatal: String(e?.stack ?? e), ...report }, null, 2));
  process.exit(1);
});
