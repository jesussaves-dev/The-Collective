/* Unimatrix 03 — Collective Command Center client (vanilla JS, zero deps).
 * Security invariant: all backend text and vault Markdown are constructed via
 * DOM APIs (textContent / createElement / createElementNS), NEVER innerHTML.
 */
"use strict";

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

const SVG_NS = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs, text) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    node.setAttribute(k, String(v));
  }
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

/* ---------- auth token (fragment -> sessionStorage, stripped from URL) ---------- */
let TOKEN = sessionStorage.getItem("unimatrix-token") || "";
(function captureToken() {
  const m = location.hash.match(/t=([^&]+)/);
  if (m) {
    TOKEN = decodeURIComponent(m[1]);
    sessionStorage.setItem("unimatrix-token", TOKEN);
    history.replaceState(null, "", location.pathname + location.search);
  }
})();

/* ---------- API helpers ---------- */
async function api(path, options) {
  const opts = options || {};
  const res = await fetch(path, {
    method: opts.method || "GET",
    headers: Object.assign(
      { "X-Unimatrix-Token": TOKEN, "Content-Type": "application/json" },
      opts.headers || {}
    ),
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    signal: opts.signal,
  });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { text };
  }
  if (!res.ok) {
    throw new Error((data && data.error) || ("HTTP " + res.status));
  }
  return data;
}

function toast(message, kind) {
  const rack = $("#toast-rack");
  if (!rack) return;
  const item = el("div", "toast" + (kind ? " toast-" + kind : ""));
  item.appendChild(el("i", "led" + (kind === "amber" ? " led-amber" : kind === "rose" ? " led-rose" : "")));
  item.appendChild(el("span", null, message));
  rack.appendChild(item);
  setTimeout(() => {
    item.remove();
  }, 3600);
}

/* ---------- global app state ---------- */
const STATE = {
  view: "chat",
  status: null,
  projects: [],
  sessions: [],
  currentSession: null,
  chatBusy: false,
  chatAbort: null,
  swarm: null,
  approvals: [],
  missions: [],
  missionProjectFilter: "",
  selectedMissionPath: null,
  memoryLoaded: false,
  selectedMemoryPath: null,
  graphInitialized: false,
  graphProject: "",
  graphZoom: 1,
  graphLastData: null,
  aliases: {},
  settingsCache: null,
};

const BORG_ROLES = ["gatherer", "builder", "mechanic", "analyst", "auditor", "sentinel", "queen"];

const SLASH_CATALOG = [
  { cmd: "/new", desc: "Start a fresh Queen chat channel", run: () => createNewSession() },
  { cmd: "/drones", desc: "Open Command Center (swarm & drones)", run: () => showView("command") },
  { cmd: "/swarm", desc: "Open Command Center (swarm & drones)", run: () => showView("command") },
  { cmd: "/command", desc: "Open Command Center (swarm & drones)", run: () => showView("command") },
  { cmd: "/approvals", desc: "Open Approval gate queue", run: () => showView("approvals") },
  { cmd: "/missions", desc: "Open Missions (shared objectives)", run: () => showView("missions") },
  { cmd: "/objectives", desc: "Open Missions (shared objectives)", run: () => showView("missions") },
  { cmd: "/memory", desc: "Search Collective memory (/memory <query>)", arg: "<query>", run: (arg) => jumpToMemorySearch(arg) },
  { cmd: "/assimilate", desc: "Open Collective memory note capture drawer", run: () => { showView("memory"); openDrawer("drawer-capture"); } },
  { cmd: "/graph", desc: "Explore Unimatrix graph (/graph [path|project])", arg: "[path|project]", run: (arg) => jumpToGraph(arg) },
  { cmd: "/unimatrix", desc: "Explore Unimatrix relationship circuits", run: (arg) => jumpToGraph(arg) },
  { cmd: "/resume", desc: "Inspect OP02 shared-consciousness resume brief", run: () => openResumeModal() },
  { cmd: "/settings", desc: "Open Settings (models, roles & allocation)", run: () => showView("settings") },
  { cmd: "/providers", desc: "Open provider & model settings", run: () => showView("settings") },
  { cmd: "/models", desc: "Open provider & model settings", run: () => showView("settings") },
  { cmd: "/motion", desc: "Toggle reduced motion", run: () => toggleMotion() },
  { cmd: "/help", desc: "Show unified command reference", run: () => openHelp() },
];

/* ---------- safe DOM Markdown renderer (zero innerHTML) ---------- */
function appendInlineMarkdown(parent, text, onVaultPath) {
  const tokenRe = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*|projects\/[a-zA-Z0-9._/-]+\.md)/g;
  let last = 0;
  let match;
  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > last) {
      parent.appendChild(document.createTextNode(text.slice(last, match.index)));
    }
    const tok = match[0];
    if (tok.startsWith("`") && tok.endsWith("`")) {
      parent.appendChild(el("code", null, tok.slice(1, -1)));
    } else if (tok.startsWith("**") && tok.endsWith("**")) {
      parent.appendChild(el("strong", null, tok.slice(2, -2)));
    } else if (tok.startsWith("*") && tok.endsWith("*")) {
      parent.appendChild(el("em", null, tok.slice(1, -1)));
    } else if (tok.startsWith("projects/") && tok.endsWith(".md")) {
      const btn = el("button", "vault-link-btn", tok);
      btn.type = "button";
      btn.addEventListener("click", () => {
        if (onVaultPath) onVaultPath(tok);
        else openNoteInMemory(tok);
      });
      parent.appendChild(btn);
    }
    last = tokenRe.lastIndex;
  }
  if (last < text.length) {
    parent.appendChild(document.createTextNode(text.slice(last)));
  }
}

function renderMarkdown(rawText, onVaultPath) {
  const root = el("div", "md-content");
  let src = String(rawText || "").replace(/\r\n/g, "\n");

  // Strip engine reference header into a structured trust pill
  if (src.startsWith(">>> REFERENCE ONLY")) {
    const nl = src.indexOf("\n");
    const header = nl >= 0 ? src.slice(0, nl) : src;
    root.appendChild(el("div", "trust-pill", header.replace(/^>>>\s*/, "")));
    src = nl >= 0 ? src.slice(nl + 1).replace(/^\n+/, "") : "";
  }

  // Parse YAML frontmatter block if present
  if (src.startsWith("---\n")) {
    const endIdx = src.indexOf("\n---\n", 4);
    if (endIdx > 0) {
      const fmBlock = src.slice(4, endIdx);
      const grid = el("div", "fm-grid");
      for (const line of fmBlock.split("\n")) {
        const sep = line.indexOf(":");
        if (sep <= 0) continue;
        const k = line.slice(0, sep).trim();
        const rawVal = line.slice(sep + 1).trim().replace(/^["']|["']$/g, "");
        const v = rawVal.replace(/\\u([0-9a-fA-F]{4})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
        if (!v) continue;
        const chip = el("span", "fm-chip");
        chip.appendChild(el("strong", null, k + ": "));
        chip.appendChild(document.createTextNode(v));
        grid.appendChild(chip);
      }
      if (grid.childNodes.length) root.appendChild(grid);
      src = src.slice(endIdx + 5).replace(/^\n+/, "");
    }
  }

  const lines = src.split("\n");
  let i = 0;
  let para = [];
  const flushPara = () => {
    if (!para.length) return;
    const p = el("p");
    appendInlineMarkdown(p, para.join("\n"), onVaultPath);
    root.appendChild(p);
    para = [];
  };

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block
    if (line.trimStart().startsWith("```")) {
      flushPara();
      const lang = line.trim().slice(3).trim() || "code";
      const codeLines = [];
      i++;
      while (i < lines.length && !lines[i].trimStart().startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      const codeText = codeLines.join("\n");
      const wrap = el("div", "md-code-wrap");
      const head = el("div", "md-code-head");
      head.appendChild(el("span", null, lang));
      const copyBtn = el("button", "ghost tiny-btn", "Copy");
      copyBtn.type = "button";
      copyBtn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(codeText);
          copyBtn.textContent = "Copied";
          setTimeout(() => { copyBtn.textContent = "Copy"; }, 1400);
        } catch {
          toast("Clipboard unavailable", "amber");
        }
      });
      head.appendChild(copyBtn);
      wrap.appendChild(head);
      wrap.appendChild(el("pre", null, codeText));
      root.appendChild(wrap);
      continue;
    }

    // Blank line
    if (!line.trim()) {
      flushPara();
      i++;
      continue;
    }

    // Horizontal rule
    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      flushPara();
      root.appendChild(el("hr"));
      i++;
      continue;
    }

    // Headings
    const hm = line.match(/^(#{1,3})\s+(.*)$/);
    if (hm) {
      flushPara();
      const h = el("h" + hm[1].length);
      appendInlineMarkdown(h, hm[2], onVaultPath);
      root.appendChild(h);
      i++;
      continue;
    }

    // Blockquote
    if (line.startsWith("> ")) {
      flushPara();
      const bqLines = [];
      while (i < lines.length && lines[i].startsWith("> ")) {
        bqLines.push(lines[i].slice(2));
        i++;
      }
      const bq = el("blockquote");
      appendInlineMarkdown(bq, bqLines.join("\n"), onVaultPath);
      root.appendChild(bq);
      continue;
    }

    // Unordered list
    if (/^\s*[-*]\s+/.test(line)) {
      flushPara();
      const ul = el("ul");
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const li = el("li");
        appendInlineMarkdown(li, lines[i].replace(/^\s*[-*]\s+/, ""), onVaultPath);
        ul.appendChild(li);
        i++;
      }
      root.appendChild(ul);
      continue;
    }

    // Ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      flushPara();
      const ol = el("ol");
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const li = el("li");
        appendInlineMarkdown(li, lines[i].replace(/^\s*\d+\.\s+/, ""), onVaultPath);
        ol.appendChild(li);
        i++;
      }
      root.appendChild(ol);
      continue;
    }

    para.push(line);
    i++;
  }
  flushPara();
  return root;
}

/* ---------- drawers ---------- */
function closeAllDrawers(scope) {
  $$(scope ? scope + " [data-drawer]" : "[data-drawer]").forEach((d) => { d.hidden = true; });
}

function openDrawer(name) {
  const target = $(`[data-drawer="${name}"]`);
  if (!target) return;
  const wasHidden = target.hidden;
  const section = target.closest(".view");
  if (section) $$("[data-drawer]", section).forEach((d) => { d.hidden = true; });
  target.hidden = !wasHidden;
  if (!target.hidden) {
    const firstInput = $("input:not([type=hidden]), select, textarea", target);
    if (firstInput) firstInput.focus();
  }
}

$$("[data-drawer-toggle]").forEach((btn) => {
  btn.addEventListener("click", () => openDrawer(btn.dataset.drawerToggle));
});
$$("[data-drawer-close]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const target = $(`[data-drawer="${btn.dataset.drawerClose}"]`);
    if (target) target.hidden = true;
  });
});

/* ---------- view routing & navigation ---------- */
function showView(name) {
  STATE.view = name;
  $$(".nav-btn[data-view]").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
  $("#nav-rail").classList.remove("open");
  const backdrop = $("#rail-backdrop");
  if (backdrop) backdrop.hidden = true;
  $("#rail-toggle").setAttribute("aria-expanded", "false");

  if (name === "command") refreshCommand();
  if (name === "approvals") refreshApprovals();
  if (name === "missions") refreshMissions();
  if (name === "memory") ensureMemoryLoaded();
  if (name === "graph") ensureGraphLoaded();
  if (name === "settings") { refreshSettings(); refreshCommand(); }
}

$$(".nav-btn[data-view]").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));
$$("[data-view-jump]").forEach((b) => b.addEventListener("click", () => showView(b.dataset.viewJump)));

function setRailOpen(open) {
  const rail = $("#nav-rail");
  rail.classList.toggle("open", open);
  const backdrop = $("#rail-backdrop");
  if (backdrop) backdrop.hidden = !open;
  $("#rail-toggle").setAttribute("aria-expanded", String(open));
}
$("#rail-toggle").addEventListener("click", () => {
  setRailOpen(!$("#nav-rail").classList.contains("open"));
});
const railBackdrop = $("#rail-backdrop");
if (railBackdrop) railBackdrop.addEventListener("click", () => setRailOpen(false));

/* ---------- motion preference ---------- */
function applyMotion(reduced, explicit) {
  document.body.dataset.motion = reduced ? "reduced" : (explicit ? "full" : "auto");
  const box = $("#reduce-motion");
  if (box) box.checked = reduced;
  const quick = $("#motion-quick-btn");
  if (quick) quick.textContent = reduced ? "Motion: Off" : "Motion: On";
  if (explicit) {
    localStorage.setItem("unimatrix-reduce-motion", reduced ? "1" : "0");
  }
}
function toggleMotion() {
  const next = document.body.dataset.motion !== "reduced";
  applyMotion(next, true);
  toast(next ? "Motion reduced" : "Conduit motion enabled");
}
$("#reduce-motion").addEventListener("change", (e) => applyMotion(e.target.checked, true));
$("#motion-quick-btn").addEventListener("click", toggleMotion);
{
  const savedMotion = localStorage.getItem("unimatrix-reduce-motion");
  if (savedMotion === "1") applyMotion(true, true);
  else if (savedMotion === "0") applyMotion(false, true);
  else applyMotion(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches, false);
}

/* ---------- status & shared consciousness HUD ---------- */
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    STATE.status = s;
    STATE.projects = Array.isArray(s.projects) ? s.projects : [];

    const vaultName = s.vault_name || s.root_name || "vault";
    const vb = $("#vault-badge");
    vb.textContent = s.is_production_vault ? ("PROD VAULT · " + vaultName) : vaultName;
    const pill = $("#resume-pill");
    pill.classList.toggle("pill-amber", Boolean(s.is_production_vault));

    const ver = (s.version && s.version.protocol_version) || "2.0";
    const schema = (s.version && s.version.schema_version) || 3;
    const notes = s.doctor && typeof s.doctor.notes === "number" ? s.doctor.notes : null;
    const edges = s.doctor && s.doctor.relationships && typeof s.doctor.relationships.edges === "number"
      ? s.doctor.relationships.edges : null;

    $("#status-line").textContent = [
      "OP02 v" + ver,
      notes !== null ? (notes + " notes") : null,
      edges !== null ? (edges + " edges") : null,
    ].filter(Boolean).join(" · ");

    $("#cc-protocol").textContent = `OP02 v${ver} · schema v${schema} · loopback`;
    if (notes !== null) $("#memory-count").textContent = String(notes);

    populateProjectSelectors();
  } catch (e) {
    $("#status-line").textContent = "offline: " + e.message;
    $("#resume-pill").classList.add("pill-rose");
  }
}

function populateProjectSelectors() {
  const datalist = $("#projects-datalist");
  if (datalist) {
    datalist.textContent = "";
    for (const p of STATE.projects) {
      const opt = el("option");
      opt.value = p.name;
      datalist.appendChild(opt);
    }
  }
  const memSel = $("#memory-project");
  if (memSel) {
    const prev = memSel.value;
    memSel.textContent = "";
    memSel.appendChild(el("option", null, "All projects")).value = "";
    for (const p of STATE.projects) {
      const opt = el("option", null, `${p.name} (${p.notes})`);
      opt.value = p.name;
      memSel.appendChild(opt);
    }
    memSel.value = prev;
  }
  const resSel = $("#resume-project-select");
  if (resSel) {
    const prev = resSel.value;
    resSel.textContent = "";
    resSel.appendChild(el("option", null, "All / default scope")).value = "";
    for (const p of STATE.projects) {
      const opt = el("option", null, `${p.name} (${p.notes})`);
      opt.value = p.name;
      resSel.appendChild(opt);
    }
    resSel.value = prev;
  }
  renderGraphProjectBank();
}

/* ---------- Queen / Chat ---------- */
function setQueenState(state) {
  const nexus = $("#queen-nexus");
  if (nexus) nexus.dataset.state = state || "idle";
}

function clearEmptyState() {
  const empty = $(".chat-empty-card", $("#messages"));
  if (empty) empty.remove();
}

function renderChatEmptyState() {
  const box = $("#messages");
  box.textContent = "";
  const card = el("div", "chat-empty-card");
  card.appendChild(el("h2", null, "QUEEN NEURAL CHANNEL READY"));
  card.appendChild(el("p", "muted small",
    "Converse directly with the harness, run unified slash commands (/drones, /memory, /graph, /missions, /resume), or launch a tactical workspace below."));
  const chips = el("div", "quick-chips");
  const starters = [
    { label: "Open Command Center", fn: () => showView("command") },
    { label: "Browse Collective Memory", fn: () => showView("memory") },
    { label: "Explore Unimatrix Graph", fn: () => showView("graph") },
    { label: "View Missions", fn: () => showView("missions") },
  ];
  for (const s of starters) {
    const b = el("button", "quick-chip", s.label);
    b.type = "button";
    b.addEventListener("click", s.fn);
    chips.appendChild(b);
  }
  card.appendChild(chips);
  box.appendChild(card);
}

function addMessage(kind, label, text, opts) {
  clearEmptyState();
  const box = $("#messages");
  const wrap = el("div", "msg msg-" + kind);
  const head = el("div", "msg-head");
  head.appendChild(el("span", null, label));
  if (opts && opts.meta) head.appendChild(el("span", "muted tiny", opts.meta));
  wrap.appendChild(head);

  const body = el("div", "msg-body");
  if (kind === "assistant") {
    body.appendChild(renderMarkdown(text || "", (path) => openNoteInMemory(path)));
  } else if (kind === "tool") {
    const det = el("details", "tool-details");
    const summary = el("summary", null, (opts && opts.summary) || "Inspect tool output");
    det.appendChild(summary);
    det.appendChild(el("pre", null, text || ""));
    body.appendChild(det);
  } else {
    body.textContent = text || "";
  }
  wrap.appendChild(body);
  box.appendChild(wrap);
  box.scrollTop = box.scrollHeight;
  return { wrap, body };
}

async function refreshSessions() {
  const data = await api("/api/sessions");
  STATE.sessions = data.sessions || [];
  const sel = $("#session-select");
  sel.textContent = "";
  for (const s of STATE.sessions) {
    const snippet = s.preview ? (" · " + s.preview.slice(0, 34)) : "";
    const opt = el("option", null, `${s.id} (${s.events})${snippet}`);
    opt.value = s.id;
    sel.appendChild(opt);
  }
  if (!STATE.currentSession && STATE.sessions.length) {
    STATE.currentSession = STATE.sessions[0].id;
  }
  if (STATE.currentSession) {
    if (!STATE.sessions.some((s) => s.id === STATE.currentSession)) {
      const opt = el("option", null, STATE.currentSession + " (new)");
      opt.value = STATE.currentSession;
      sel.prepend(opt);
    }
    sel.value = STATE.currentSession;
  } else {
    const placeholder = el("option", null, "New session (auto on send)");
    placeholder.value = "";
    sel.appendChild(placeholder);
    sel.value = "";
  }
}

async function openSession(id) {
  if (STATE.chatBusy) {
    toast("Wait for or stop the active Queen turn before switching channels.", "amber");
    const sel = $("#session-select");
    if (sel) sel.value = STATE.inflightSession || STATE.currentSession || "";
    return;
  }
  STATE.currentSession = id;
  const data = await api("/api/sessions/" + encodeURIComponent(id));
  const box = $("#messages");
  box.textContent = "";
  const visible = (data.events || []).filter((e) =>
    ["user", "assistant", "tool_result", "tool_error", "compaction", "error", "checkpoint"].includes(e.type)
  );
  if (!visible.length) {
    renderChatEmptyState();
    return;
  }
  for (const e of visible) {
    if (e.type === "user") {
      addMessage("user", "Operator", e.text);
    } else if (e.type === "assistant") {
      addMessage("assistant", "Queen", e.text);
    } else if (e.type === "tool_result" || e.type === "tool_error") {
      const label = "Tool · " + (e.name || e.tool || e.type);
      addMessage("tool", label, e.text, { summary: `${label} (${(e.text || "").length} chars)` });
    } else if (e.type === "compaction") {
      addMessage("system", "Compaction", e.summary || e.text || "Session compacted");
    } else if (e.type === "checkpoint") {
      addMessage("system", "Checkpoint", e.text || "Step budget checkpoint");
    } else if (e.type === "error") {
      addMessage("error", "Queen Error", e.text || "turn failed");
    }
  }
}

async function createNewSession() {
  if (STATE.chatBusy) {
    toast("Wait for or stop the active Queen turn before starting a new channel.", "amber");
    return;
  }
  const created = await api("/api/sessions", { method: "POST", body: {} });
  STATE.currentSession = created.id;
  await refreshSessions();
  $("#session-select").value = STATE.currentSession;
  renderChatEmptyState();
  showView("chat");
  toast("New Queen channel: " + created.id);
}

async function refreshModels() {
  const sel = $("#model-select");
  sel.textContent = "";
  sel.appendChild(el("option", null, "Active default")).value = "";
  try {
    const s = await api("/api/settings");
    STATE.settingsCache = s;
    for (const [name, p] of Object.entries(s.profiles || {})) {
      const models = (p.models && p.models.length) ? p.models : (p.model ? [p.model] : []);
      for (const m of models) {
        const opt = el("option", null, `${name}/${m}`);
        opt.value = `${name}/${m}`;
        sel.appendChild(opt);
      }
    }
    if (s.env_configured) {
      const opt = el("option", null, "env" + (s.env_model ? (" (" + s.env_model + ")") : ""));
      opt.value = "env";
      sel.appendChild(opt);
    }
  } catch {
    /* keep default option */
  }
}

$("#session-select").addEventListener("change", (e) => openSession(e.target.value));
$("#session-new").addEventListener("click", createNewSession);

/* ---------- Slash command dispatch & inline autocomplete ---------- */
let slashSelectedIdx = 0;

function getSlashMatches(raw) {
  if (!raw.startsWith("/") || raw.includes("\n")) return [];
  const head = raw.split(/\s+/)[0].toLowerCase();
  return SLASH_CATALOG.filter((item) => item.cmd.startsWith(head));
}

function renderSlashMenu() {
  const menu = $("#slash-menu");
  const val = $("#composer-text").value;
  if (!val.startsWith("/") || val.includes(" ")) {
    menu.hidden = true;
    return;
  }
  const matches = getSlashMatches(val);
  if (!matches.length) {
    menu.hidden = true;
    return;
  }
  slashSelectedIdx = Math.max(0, Math.min(slashSelectedIdx, matches.length - 1));
  menu.textContent = "";
  matches.forEach((item, idx) => {
    const btn = el("button", "slash-item" + (idx === slashSelectedIdx ? " selected" : ""));
    btn.type = "button";
    btn.setAttribute("role", "option");
    btn.appendChild(el("span", "slash-cmd", item.cmd + (item.arg ? " " + item.arg : "")));
    btn.appendChild(el("span", "slash-desc", item.desc));
    btn.addEventListener("mousedown", (e) => {
      e.preventDefault();
      applySlashItem(item);
    });
    menu.appendChild(btn);
  });
  menu.hidden = false;
}

function applySlashItem(item) {
  const input = $("#composer-text");
  $("#slash-menu").hidden = true;
  if (item.arg) {
    input.value = item.cmd + " ";
    input.focus();
  } else {
    input.value = "";
    item.run("");
  }
}

async function handleSlash(raw) {
  const trimmed = raw.trim();
  const space = trimmed.indexOf(" ");
  const cmd = (space >= 0 ? trimmed.slice(0, space) : trimmed).toLowerCase();
  const arg = space >= 0 ? trimmed.slice(space + 1).trim() : "";

  const found = SLASH_CATALOG.find((x) => x.cmd === cmd);
  if (!found) {
    addMessage("system", "Alias", `Unknown command ${cmd} · type /help or press Ctrl+K`);
    return true;
  }
  await found.run(arg);
  return true;
}

function jumpToMemorySearch(query) {
  showView("memory");
  if (query) {
    $("#memory-q").value = query;
    runMemorySearch();
  } else {
    $("#memory-q").focus();
  }
}

function jumpToGraph(arg) {
  showView("graph");
  if (!arg) return;
  if (arg.includes("/") || arg.endsWith(".md")) {
    setGraphMode("neighbors");
    $("#graph-path").value = arg;
    const parts = arg.split("/");
    if (parts[0] === "projects" && parts[1]) {
      setGraphProject(parts[1], false);
    }
    runGraphExplore();
  } else {
    setGraphProject(arg, true);
  }
}

$("#composer-text").addEventListener("input", () => {
  slashSelectedIdx = 0;
  renderSlashMenu();
});

$("#composer-text").addEventListener("keydown", (e) => {
  const menu = $("#slash-menu");
  if (!menu.hidden) {
    const matches = getSlashMatches($("#composer-text").value);
    if (e.key === "ArrowDown") {
      e.preventDefault();
      slashSelectedIdx = (slashSelectedIdx + 1) % matches.length;
      renderSlashMenu();
      return;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      slashSelectedIdx = (slashSelectedIdx - 1 + matches.length) % matches.length;
      renderSlashMenu();
      return;
    }
    if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) {
      if (matches[slashSelectedIdx]) {
        e.preventDefault();
        applySlashItem(matches[slashSelectedIdx]);
        return;
      }
    }
    if (e.key === "Escape") {
      menu.hidden = true;
      return;
    }
  }
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("#composer").requestSubmit();
  }
});

$("#composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#slash-menu").hidden = true;
  if (STATE.chatBusy) return;
  const input = $("#composer-text");
  const text = input.value.trim();
  if (!text) return;

  if (text.startsWith("/")) {
    input.value = "";
    await handleSlash(text);
    return;
  }

  if (!STATE.currentSession) {
    const created = await api("/api/sessions", { method: "POST", body: {} });
    STATE.currentSession = created.id;
    await refreshSessions();
  }

  input.value = "";
  addMessage("user", "Operator", text);
  await runChatTurn(STATE.currentSession, text, {});
});

async function runChatTurn(sessionId, text, opts) {
  opts = opts || {};
  if (STATE.chatBusy) return;
  const statusMsg = addMessage("system", "Conduit", "Transmitting to Queen…");
  STATE.chatBusy = true;
  STATE.inflightSession = sessionId;
  STATE.chatAbort = new AbortController();
  $("#chat-send").disabled = true;
  $("#chat-cancel").hidden = false;
  setQueenState("transmitting");
  $("#chat-telemetry").textContent = "Transmitting…";

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "X-Unimatrix-Token": TOKEN, "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: sessionId,
        text,
        retry: !!opts.retry,
        continue: !!opts.continueTurn,
        max_steps: opts.maxSteps || null,
        model: $("#model-select").value || null,
      }),
      signal: STATE.chatAbort.signal,
    });
    if (!res.ok) {
      let msg = "HTTP " + res.status;
      try { const errObj = await res.json(); msg = errObj.error || msg; } catch {}
      statusMsg.wrap.remove();
      addMessage("error", "Transmission Error", msg);
      return;
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    const statusLines = [];
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line); } catch { continue; }
        if (ev.type === "started") {
          statusLines.push("Channel locked · model: " + (ev.model || "default"));
          statusMsg.body.textContent = statusLines.join("\n");
        } else if (ev.type === "status") {
          statusLines.push(ev.text);
          statusMsg.body.textContent = statusLines.slice(-4).join("\n");
        } else if (ev.type === "event" && ev.event) {
          const label = "Tool · " + (ev.event.name || ev.event.tool || ev.event.type);
          addMessage("tool", label, ev.event.text || "", {
            summary: `${label} (${(ev.event.text || "").length} chars)`,
          });
        } else if (ev.type === "progress") {
          const label = `Step ${ev.step}/${ev.max_steps} · ${ev.remaining} remaining`
            + (ev.phase === "reserve" ? " · final-report reserve" : "");
          $("#chat-telemetry").textContent = label;
          statusLines.push(label);
          statusMsg.body.textContent = statusLines.slice(-4).join("\n");
        } else if (ev.type === "budget") {
          statusMsg.wrap.remove();
          const msg = addMessage("system", "Step Budget",
            (ev.message || "Step budget exhausted.")
            + " Progress is checkpointed in the session.");
          msg.wrap.appendChild(el("div", "muted tiny",
            "Continue grants a fresh step budget and resumes without "
            + "repeating completed tool operations."));
          const btn = el("button", "ghost small-btn", "Continue");
          btn.type = "button";
          btn.addEventListener("click", () => {
            btn.disabled = true;
            runChatTurn(sessionId, "", { continueTurn: true });
          });
          msg.wrap.appendChild(btn);
          $("#chat-telemetry").textContent =
            `Budget ${ev.steps_used}/${ev.max_steps} · continuable`;
        } else if (ev.type === "done") {
          statusMsg.wrap.remove();
          const metaParts = [];
          if (ev.steps_used) metaParts.push(`steps ${ev.steps_used}/${ev.max_steps}`);
          if (ev.usage) {
            const inp = ev.usage.input_tokens || ev.usage.prompt_tokens || 0;
            const out = ev.usage.output_tokens || ev.usage.completion_tokens || 0;
            if (inp || out) metaParts.push(`${inp} in / ${out} out tok`);
          }
          addMessage("assistant", "Queen", ev.final || "(no text)", { meta: metaParts.join(" · ") });
          $("#chat-telemetry").textContent = metaParts.length ? ("Last turn: " + metaParts.join(" · ")) : "Turn complete";
        } else if (ev.type === "error") {
          statusMsg.wrap.remove();
          const errMsg = addMessage("error", "Queen Error", ev.message || "turn failed",
            ev.timeout_seconds ? { meta: "timeout " + ev.timeout_seconds + "s" } : null);
          if (ev.retryable_manual) {
            errMsg.wrap.appendChild(el("div", "muted tiny", ev.kind === "timeout"
              ? "No complete response was received — the provider may still have "
                + "processed this request. Retry resends it once, without "
                + "duplicating the message in history. Cancel takes effect after "
                + "the in-flight request returns or times out."
              : "Retry resends the interrupted message once, without duplicating "
                + "it in history."));
            const btn = el("button", "ghost small-btn", "Retry");
            btn.type = "button";
            btn.addEventListener("click", () => {
              btn.disabled = true;
              runChatTurn(sessionId, text, { retry: true });
            });
            errMsg.wrap.appendChild(btn);
          }
        }
      }
    }
    await refreshSessions();
  } catch (err) {
    statusMsg.wrap.remove();
    if (err.name === "AbortError") {
      addMessage("system", "Cancelled", "Turn cancelled by operator.");
    } else {
      addMessage("error", "Network Error", err.message);
    }
  } finally {
    STATE.chatBusy = false;
    STATE.inflightSession = null;
    STATE.chatAbort = null;
    $("#chat-send").disabled = false;
    $("#chat-cancel").hidden = true;
    updateSwarmChrome(STATE.swarm, STATE.approvals);
  }
}

$("#chat-cancel").addEventListener("click", async () => {
  const sid = STATE.inflightSession || STATE.currentSession;
  if (!sid) return;
  try {
    await api("/api/chat/cancel", { method: "POST", body: { id: sid } });
  } catch {}
  if (STATE.chatAbort) STATE.chatAbort.abort();
});

/* ---------- Command Center & Swarm ---------- */
function chipClassForStatus(status) {
  const s = String(status || "").toLowerCase();
  if (["done", "verified", "approved", "active"].includes(s)) return "chip chip-ok";
  if (["running", "hypothesis"].includes(s)) return "chip chip-cyan";
  if (["blocked-approval", "unresolved", "conflict", "gated"].includes(s)) return "chip chip-warn";
  if (["failed", "rejected", "halted"].includes(s)) return "chip chip-err";
  return "chip";
}

function updateSwarmChrome(snap, approvals) {
  const pendingCount = Array.isArray(approvals) ? approvals.length : 0;
  const badge = $("#approval-count");
  badge.textContent = String(pendingCount);
  badge.hidden = pendingCount === 0;

  const appPill = $("#approval-pill");
  appPill.hidden = pendingCount === 0;
  $("#approval-pill-text").textContent = `${pendingCount} GATE${pendingCount === 1 ? "" : "S"}`;

  const swarmPill = $("#swarm-pill");
  const swarmLed = $("#swarm-led");
  const swarmText = $("#swarm-pill-text");
  const navDot = $("#nav-swarm-dot");

  if (!snap || (!snap.active && !(snap.waves && snap.waves.length))) {
    swarmText.textContent = "SWARM IDLE";
    swarmLed.className = "led led-idle";
    swarmPill.className = "hud-pill";
    navDot.hidden = true;
    $("#swarm-line").textContent = "No active swarm in this root";
    if (!STATE.chatBusy) setQueenState(pendingCount > 0 ? "gated" : "idle");
    return;
  }

  const stateLabel = snap.halted ? "HALTED" : (snap.active ? "ACTIVE" : "IDLE");
  swarmText.textContent = `SWARM ${stateLabel} · ${snap.dispatches_used}/${snap.max_dispatches}`;
  navDot.hidden = !snap.active;

  if (snap.halted) {
    swarmLed.className = "led led-rose";
    swarmPill.className = "hud-pill pill-rose";
    if (!STATE.chatBusy) setQueenState("halted");
  } else if (pendingCount > 0) {
    swarmLed.className = "led led-amber";
    swarmPill.className = "hud-pill pill-amber";
    if (!STATE.chatBusy) setQueenState("gated");
  } else if (snap.active) {
    swarmLed.className = "led";
    swarmPill.className = "hud-pill pill-active";
    if (!STATE.chatBusy) setQueenState("active");
  } else {
    swarmLed.className = "led led-idle";
    swarmPill.className = "hud-pill";
    if (!STATE.chatBusy) setQueenState("idle");
  }

  $("#swarm-line").textContent =
    `${snap.swarm_id} · wave ${snap.current_wave} · ${snap.dispatches_used}/${snap.max_dispatches} dispatches · ${snap.in_flight.length} in-flight` +
    (snap.goal ? ` · "${snap.goal.slice(0, 44)}"` : "");
}

function renderTopologySvg(snap) {
  const stage = $("#topology-stage");
  stage.textContent = "";
  const waves = (snap && snap.waves) || [];
  const allTasks = [];
  for (const w of waves) {
    for (const t of w.tasks || []) {
      allTasks.push({ wave: w, task: t });
    }
  }
  $("#topology-meta").textContent =
    `${waves.length} wave${waves.length === 1 ? "" : "s"} · ${allTasks.length} drone task${allTasks.length === 1 ? "" : "s"}`;

  const W = 680;
  const rows = Math.max(2, allTasks.length);
  const H = Math.max(230, 56 + rows * 56);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}` });
  const midY = H / 2;

  // Queen hub on left
  const qg = svgEl("g", { transform: `translate(88 ${midY})` });
  svgEl("path", { d: "M0 -42 38 -20 0 2 -38 -20Z", fill: "#154e34", stroke: "#7bffc1", "stroke-width": 1.5 });
  qg.appendChild(svgEl("path", { d: "M0 -40 36 -19 0 2 -36 -19Z", fill: "#154e34", stroke: "#7bffc1", "stroke-width": 1.5 }));
  qg.appendChild(svgEl("path", { d: "M-36 -19 0 2v40L-36 21Z", fill: "#0a2a1e", stroke: "#4af2a1", "stroke-width": 1.3 }));
  qg.appendChild(svgEl("path", { d: "M36 -19 0 2v40L36 21Z", fill: "#061b14", stroke: "#26a874", "stroke-width": 1.3 }));
  qg.appendChild(svgEl("text", { x: 0, y: 60, "text-anchor": "middle", fill: "#7bffc1", "font-family": "monospace", "font-size": 11, "font-weight": 700 },
    (snap && snap.swarm_id) ? snap.swarm_id.toUpperCase() : "QUEEN NEXUS"));
  svg.appendChild(qg);

  if (!allTasks.length) {
    // Idle conduit skeleton
    for (let i = 0; i < 3; i++) {
      const y = midY + (i - 1) * 56;
      svg.appendChild(svgEl("path", { d: `M126 ${midY} H230 L268 ${y} H420`, class: "topo-wire" }));
      svg.appendChild(svgEl("rect", { x: 420, y: y - 16, width: 210, height: 32, rx: 3, class: "topo-chip" }));
      svg.appendChild(svgEl("text", { x: 434, y: y + 4, fill: "#7aa192", "font-family": "monospace", "font-size": 11 },
        i === 1 ? "STANDBY · DEPLOY DRONE" : "CONDUIT SLOT AVAILABLE"));
    }
    stage.appendChild(svg);
    return;
  }

  // Wave rail column + Drone chips column
  const waveYMap = new Map();
  waves.forEach((w, wi) => {
    const wy = waves.length === 1 ? midY : 44 + (wi * (H - 88)) / (waves.length - 1);
    waveYMap.set(w.index, wy);
    svg.appendChild(svgEl("path", {
      d: `M126 ${midY} H180 V${wy} H216`,
      class: "topo-wire " + (snap.active ? "topo-wire-active" : ""),
    }));
    const wg = svgEl("g", { transform: `translate(216 ${wy - 18})` });
    wg.appendChild(svgEl("rect", { width: 120, height: 36, rx: 3, class: "topo-chip topo-chip-cyan" }));
    wg.appendChild(svgEl("text", { x: 10, y: 15, fill: "#5ce1e6", "font-family": "monospace", "font-size": 10 },
      `WAVE ${w.index}`));
    wg.appendChild(svgEl("text", { x: 10, y: 29, fill: "#d9ebe2", "font-family": "sans-serif", "font-size": 11 },
      (w.name || "wave").slice(0, 14)));
    svg.appendChild(wg);
  });

  allTasks.forEach((entry, idx) => {
    const ty = allTasks.length === 1 ? midY : 38 + (idx * (H - 76)) / (allTasks.length - 1);
    const wy = waveYMap.get(entry.wave.index) || midY;
    const t = entry.task;
    let wireCls = "topo-wire";
    let chipCls = "topo-chip";
    let pinFill = "#7aa192";
    if (t.status === "done" || t.status === "running") {
      wireCls += " topo-wire-active"; chipCls += " topo-chip-emerald"; pinFill = "#4af2a1";
    } else if (t.status === "blocked-approval") {
      wireCls += " topo-wire-amber"; chipCls += " topo-chip-amber"; pinFill = "#f5b95b";
    } else if (t.status === "failed") {
      wireCls += " topo-wire-rose"; chipCls += " topo-chip-rose"; pinFill = "#f26d7d";
    } else {
      chipCls += " topo-chip-cyan"; pinFill = "#5ce1e6";
    }

    svg.appendChild(svgEl("path", { d: `M336 ${wy} H374 V${ty} H404`, class: wireCls }));
    const tg = svgEl("g", { transform: `translate(404 ${ty - 20})`, class: "topo-task-node" });
    tg.appendChild(svgEl("rect", { width: 258, height: 40, rx: 3, class: chipCls }));
    tg.appendChild(svgEl("rect", { x: 8, y: 8, width: 6, height: 6, fill: pinFill }));
    tg.appendChild(svgEl("text", { x: 20, y: 15, fill: "#9bbdb0", "font-family": "monospace", "font-size": 10 },
      `${t.id} · ${t.role} · ${t.status}`));
    tg.appendChild(svgEl("text", { x: 10, y: 31, fill: "#f2fcf7", "font-family": "sans-serif", "font-size": 12 },
      (t.title || "").slice(0, 32) + ((t.title || "").length > 32 ? "…" : "")));
    tg.addEventListener("click", () => {
      if (t.status === "blocked-approval") {
        showView("approvals");
      } else {
        toast(`Drone ${t.id} (${t.role}): ${t.status}`);
      }
    });
    svg.appendChild(tg);
  });

  stage.appendChild(svg);
}

async function refreshCommand() {
  try {
    const [snap, apps] = await Promise.all([api("/api/swarm"), api("/api/approvals")]);
    STATE.swarm = snap;
    STATE.approvals = apps.approvals || [];
    updateSwarmChrome(snap, STATE.approvals);
    renderCommand(snap, STATE.approvals);
  } catch (e) {
    toast("Command center refresh failed: " + e.message, "rose");
  }
}

function renderCommand(snap, approvals) {
  const empty = !snap.active && !(snap.waves && snap.waves.length);
  $("#swarm-empty").hidden = !empty;

  // KPI strip
  const stats = $("#swarm-stats");
  stats.textContent = "";
  const dispPct = snap.max_dispatches ? Math.min(100, Math.round((snap.dispatches_used / snap.max_dispatches) * 100)) : 0;
  const failPct = snap.max_failures ? Math.min(100, Math.round((snap.failures / snap.max_failures) * 100)) : 0;
  const pendingCount = (approvals || []).length;

  const cards = [
    {
      label: "Swarm State",
      val: snap.halted ? "HALTED" : (snap.active ? "ACTIVE" : "IDLE"),
      sub: snap.halted ? (snap.halt_reason || "circuit halted") : `${snap.policy || "strict-go"} · ${snap.preset || "opencode-go"}`,
      tone: snap.halted ? "stat-rose" : (snap.active ? "stat-emerald" : ""),
    },
    {
      label: "Dispatch Budget",
      val: `${snap.dispatches_used} / ${snap.max_dispatches}`,
      sub: `${Math.max(0, snap.max_dispatches - snap.dispatches_used)} remaining`,
      tone: dispPct >= 85 ? "stat-amber" : "stat-emerald",
      pct: dispPct,
      meterTone: dispPct >= 85 ? "meter-amber" : "",
    },
    {
      label: "Concurrency",
      val: `${(snap.in_flight || []).length} / ${snap.max_concurrency}`,
      sub: `Wave ${snap.current_wave} of max ${snap.max_waves}`,
      tone: "stat-cyan",
    },
    {
      label: "Failure Breaker",
      val: `${snap.failures} / ${snap.max_failures}`,
      sub: snap.last_checkpoint ? "Checkpoint saved" : "No checkpoint yet",
      tone: failPct >= 75 ? "stat-rose" : "",
      pct: failPct,
      meterTone: failPct >= 75 ? "meter-rose" : "meter-amber",
    },
    {
      label: "Approval Gates",
      val: String(pendingCount),
      sub: pendingCount ? "Action required" : "All clear",
      tone: pendingCount ? "stat-amber" : "stat-emerald",
      onClick: pendingCount ? () => showView("approvals") : null,
    },
  ];

  function buildMeter(pct, meterTone) {
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    const track = el("div", "meter-track");
    const svg = svgEl("svg", {
      class: "meter-svg",
      viewBox: "0 0 100 5",
      preserveAspectRatio: "none",
      "aria-hidden": "true",
    });
    svg.appendChild(svgEl("rect", {
      class: "meter-bar" + (meterTone ? " " + meterTone : ""),
      x: 0, y: 0, width: clamped, height: 5,
    }));
    track.appendChild(svg);
    return track;
  }

  for (const c of cards) {
    const card = el("div", "stat-card " + (c.tone || ""));
    if (c.onClick) {
      card.classList.add("stat-card-clickable");
      card.addEventListener("click", c.onClick);
    }
    card.appendChild(el("div", "stat-label", c.label));
    card.appendChild(el("div", "stat-val", c.val));
    card.appendChild(el("div", "stat-sub", c.sub));
    if (typeof c.pct === "number") {
      card.appendChild(buildMeter(c.pct, c.meterTone));
    }
    stats.appendChild(card);
  }

  // Topology SVG
  renderTopologySvg(snap);

  // Budget pools
  const poolsBox = $("#pools");
  poolsBox.textContent = "";
  const alloc = snap.allocation || {};
  const rem = snap.pools || {};
  const totalAlloc = Object.values(alloc).reduce((a, b) => a + Number(b || 0), 0);
  const totalRem = Object.values(rem).reduce((a, b) => a + Number(b || 0), 0);
  $("#pool-total-label").textContent = `${totalRem} / ${totalAlloc} available`;

  for (const name of ["gather", "build", "verification", "corrections"]) {
    const cap = Number(alloc[name] || 0);
    const left = Number(rem[name] || 0);
    const pct = cap ? Math.round((left / cap) * 100) : 0;
    const row = el("div", "pool-row");
    const head = el("div", "pool-row-head");
    head.appendChild(el("span", "pool-name", name));
    head.appendChild(el("span", "pool-val", `${left} / ${cap}`));
    row.appendChild(head);
    row.appendChild(buildMeter(pct, left === 0 && cap > 0 ? "meter-amber" : ""));
    poolsBox.appendChild(row);
  }

  // In flight with inline Cancel button
  const inFlight = $("#in-flight");
  inFlight.textContent = "";
  const activeList = snap.in_flight || [];
  $("#inflight-count").textContent = `${activeList.length} active`;
  if (!activeList.length) {
    inFlight.appendChild(el("p", "muted small", "Nothing in flight."));
  } else {
    for (const f of activeList) {
      const row = el("div", "inflight-item");
      row.appendChild(el("span", null,
        `${f.reservation_id} · ${f.role || f.kind} · ${f.agent || ""} (${f.pool})`));
      const cancelBtn = el("button", "danger-outline tiny-btn", "Cancel");
      cancelBtn.type = "button";
      cancelBtn.addEventListener("click", async () => {
        try {
          await api("/api/swarm/cancel", { method: "POST", body: { reservation_id: f.reservation_id } });
          toast("Cancelled reservation " + f.reservation_id, "amber");
          refreshCommand();
        } catch (err) {
          toast(err.message, "rose");
        }
      });
      row.appendChild(cancelBtn);
      inFlight.appendChild(row);
    }
  }

  // Waves & tasks (preserve #task-wave selection without wiping user input!)
  const wavesBox = $("#waves");
  wavesBox.textContent = "";
  const waveSelect = $("#task-wave");
  const prevWaveVal = waveSelect.value;
  waveSelect.textContent = "";

  const waves = snap.waves || [];
  const totalTasks = waves.reduce((sum, w) => sum + (w.tasks ? w.tasks.length : 0), 0);
  $("#waves-summary").textContent = `${waves.length} wave${waves.length === 1 ? "" : "s"} · ${totalTasks} task${totalTasks === 1 ? "" : "s"}`;

  if (!waves.length) {
    wavesBox.appendChild(el("p", "muted small", "No waves yet. Use '+ Add Wave' to stage drone waves."));
  }

  for (const w of waves) {
    const opt = el("option", null, `Wave ${w.index} · ${w.name || "wave"}`);
    opt.value = String(w.index);
    waveSelect.appendChild(opt);

    const block = el("div", "wave-block");
    const wh = el("div", "wave-header");
    wh.appendChild(el("span", "wave-title", `WAVE ${w.index} // ${(w.name || "unnamed").toUpperCase()}`));
    wh.appendChild(el("span", "muted tiny", `${(w.tasks || []).length} tasks`));
    block.appendChild(wh);

    const tasks = w.tasks || [];
    if (!tasks.length) {
      const emptyP = el("p", "muted small table-empty-note", "No drone tasks in this wave yet.");
      block.appendChild(emptyP);
    } else {
      const table = el("table");
      const thead = el("thead");
      const hr = el("tr");
      for (const h of ["Drone Task", "Role / Model", "Status", "Gate / Action"]) {
        hr.appendChild(el("th", null, h));
      }
      thead.appendChild(hr);
      table.appendChild(thead);
      const tbody = el("tbody");

      for (const t of tasks) {
        const tr = el("tr");

        const tdTitle = el("td");
        tdTitle.appendChild(el("div", null, t.title || t.id));
        const subParts = [t.id];
        if (t.files && t.files.length) subParts.push("files: " + t.files.join(", "));
        if (t.note) subParts.push(t.note);
        tdTitle.appendChild(el("div", "muted tiny mono", subParts.join(" · ")));
        tr.appendChild(tdTitle);

        const tdRole = el("td");
        tdRole.appendChild(el("span", "chip chip-role", t.role || "builder"));
        if (t.agent_name || t.model) {
          tdRole.appendChild(el("div", "muted tiny mono", [t.agent_name, t.model].filter(Boolean).join(" · ")));
        }
        tr.appendChild(tdRole);

        const tdStatus = el("td");
        tdStatus.appendChild(el("span", chipClassForStatus(t.status), t.status || "pending"));
        tr.appendChild(tdStatus);

        const tdGate = el("td");
        if (t.requires_approval && !t.approved && t.status !== "failed" && t.status !== "done") {
          const row = el("div", "btn-row wrap");
          const appBtn = el("button", "btn-primary tiny-btn", "Approve");
          appBtn.type = "button";
          appBtn.addEventListener("click", () => approveTaskById(t.id));
          const rejBtn = el("button", "danger-outline tiny-btn", "Reject");
          rejBtn.type = "button";
          rejBtn.addEventListener("click", () => rejectTaskById(t.id, ""));
          row.appendChild(appBtn);
          row.appendChild(rejBtn);
          tdGate.appendChild(row);
          if (t.approval_reasons && t.approval_reasons.length) {
            tdGate.appendChild(el("div", "muted tiny", t.approval_reasons.join("; ")));
          }
        } else if (t.requires_approval && t.approved) {
          tdGate.appendChild(el("span", "chip chip-ok", "approved"));
        } else if (t.status === "failed" && t.note && t.note.startsWith("rejected")) {
          tdGate.appendChild(el("span", "chip chip-err", "rejected"));
        } else {
          tdGate.appendChild(el("span", "muted tiny", "—"));
        }
        tr.appendChild(tdGate);
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
      block.appendChild(table);
    }
    wavesBox.appendChild(block);
  }

  if (prevWaveVal && Array.from(waveSelect.options).some((o) => o.value === prevWaveVal)) {
    waveSelect.value = prevWaveVal;
  } else if (waveSelect.options.length) {
    waveSelect.value = waveSelect.options[waveSelect.options.length - 1].value;
  }

  // Decisions audit trail
  const dec = $("#decisions");
  dec.textContent = "";
  const recent = (snap.decisions || []).slice(-20).reverse();
  if (!recent.length) {
    dec.appendChild(el("span", "muted small", "No decisions recorded yet."));
  } else {
    for (const d of recent) {
      const row = el("div", "decision-row");
      row.appendChild(el("span", "decision-ts", new Date(d.at_ms || d.ts || Date.now()).toLocaleTimeString()));
      row.appendChild(el("span", "decision-type", d.type || d.kind || "event"));
      const detail = [d.task_id, d.swarm_id, d.name, d.reason, d.note, d.message, d.agent].filter(Boolean).join(" · ");
      row.appendChild(el("span", null, detail || "recorded"));
      dec.appendChild(row);
    }
  }

  // Settings budget panel + allocation (only rebuild allocation inputs if not currently focused!)
  const budgetBox = $("#budget-body");
  if (budgetBox) {
    budgetBox.textContent = "";
    const meta = [
      ["Swarm ID", snap.swarm_id],
      ["Policy / Preset", `${snap.policy} / ${snap.preset}`],
      ["Dispatches Used", `${snap.dispatches_used} / ${snap.max_dispatches}`],
      ["Concurrency Cap", String(snap.max_concurrency)],
      ["Failure Breaker", `${snap.failures} / ${snap.max_failures}`],
      ["Status", snap.halted ? ("HALTED: " + (snap.halt_reason || "")) : (snap.active ? "Active" : "Idle")],
    ];
    for (const [k, v] of meta) {
      const row = el("div", "alias-row");
      row.appendChild(el("span", "muted", k));
      row.appendChild(el("span", null, String(v)));
      budgetBox.appendChild(row);
    }
  }
  const allocForm = $("#allocation-form");
  if (allocForm && !allocForm.contains(document.activeElement)) {
    renderAllocationFields(snap.allocation || {});
  }
}

async function postForm(form, path, build) {
  const errEl = $("[data-error]", form);
  if (errEl) errEl.textContent = "";
  try {
    const out = await api(path, { method: "POST", body: build(form) });
    return out;
  } catch (e) {
    if (errEl) errEl.textContent = e.message;
    toast(e.message, "rose");
    return null;
  }
}

$("#swarm-init-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = await postForm(e.target, "/api/swarm/init", (f) => {
    const v = (n) => f.elements[n].value.trim();
    const num = (n) => (v(n) ? Number(v(n)) : null);
    return {
      goal: v("goal"),
      swarm_id: v("swarm_id") || "swarm-1",
      policy: v("policy") || "strict-go",
      preset: v("preset") || "opencode-go",
      max_concurrency: num("max_concurrency"),
      max_dispatches: num("max_dispatches"),
      max_failures: num("max_failures"),
      max_waves: num("max_waves"),
      objective: v("objective") || null,
    };
  });
  if (out) {
    toast("Swarm initialized: " + out.swarm_id);
    closeAllDrawers("#view-command");
    refreshCommand();
  }
});

$("#swarm-wave-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = await postForm(e.target, "/api/swarm/waves", (f) => ({ name: f.elements.name.value.trim() }));
  if (out) {
    e.target.reset();
    toast("Created Wave " + out.wave_index);
    closeAllDrawers("#view-command");
    refreshCommand();
  }
});

$("#swarm-task-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = await postForm(e.target, "/api/swarm/tasks", (f) => {
    const v = (n) => f.elements[n].value.trim();
    const files = v("files") ? v("files").split(",").map((s) => s.trim()).filter(Boolean) : [];
    return {
      wave_index: Number(f.elements.wave_index.value),
      task: {
        id: v("id"),
        title: v("title"),
        role: v("role") || "builder",
        agent_name: v("agent_name") || null,
        model: v("model") || null,
        files,
        heavy: f.elements.heavy.checked,
      },
    };
  });
  if (out) {
    e.target.elements.id.value = "";
    e.target.elements.title.value = "";
    e.target.elements.files.value = "";
    if (out.requires_approval) {
      toast(`Task ${out.id} held by approval gate`, "amber");
    } else {
      toast(`Admitted drone task ${out.id}`);
    }
    closeAllDrawers("#view-command");
    refreshCommand();
    refreshApprovals();
  }
});

$("#swarm-checkpoint-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = await postForm(e.target, "/api/swarm/checkpoint", (f) => ({
    note: f.elements.note.value.trim(),
  }));
  if (out) {
    e.target.reset();
    toast("Swarm checkpoint recorded");
    refreshCommand();
  }
});

$("#swarm-cancel-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = await postForm(e.target, "/api/swarm/cancel", (f) => ({
    reservation_id: f.elements.reservation_id.value.trim(),
  }));
  if (out) {
    e.target.reset();
    toast("Cancelled reservation " + out.reservation_id, "amber");
    refreshCommand();
  }
});

$("#swarm-recover-btn").addEventListener("click", async () => {
  try {
    await api("/api/swarm/recover", { method: "POST", body: {} });
    toast("Swarm halt/failure state recovered");
    refreshCommand();
  } catch (err) {
    toast(err.message, "rose");
  }
});

/* ---------- Approvals Queue ---------- */
async function approveTaskById(taskId) {
  try {
    await api(`/api/swarm/tasks/${encodeURIComponent(taskId)}/approve`, { method: "POST", body: {} });
    toast(`Approved task ${taskId}`);
    await Promise.all([refreshApprovals(), refreshCommand()]);
  } catch (e) {
    toast(e.message, "rose");
  }
}

async function rejectTaskById(taskId, reason) {
  try {
    await api(`/api/swarm/tasks/${encodeURIComponent(taskId)}/reject`, {
      method: "POST",
      body: { reason: reason || "" },
    });
    toast(`Rejected task ${taskId}`, "amber");
    await Promise.all([refreshApprovals(), refreshCommand()]);
  } catch (e) {
    toast(e.message, "rose");
  }
}

async function refreshApprovals() {
  try {
    const data = await api("/api/approvals");
    const items = data.approvals || [];
    STATE.approvals = items;
    updateSwarmChrome(STATE.swarm, items);

    const list = $("#approvals-list");
    list.textContent = "";
    if (!items.length) {
      const card = el("div", "empty-callout");
      const copy = el("div");
      copy.appendChild(el("h3", null, "Approval Queue Clear"));
      copy.appendChild(el("p", "muted small",
        "No drone tasks are currently held by the approval gate. Destructive, privileged, or external-publish tasks automatically route here before execution."));
      card.appendChild(copy);
      const btn = el("button", "ghost", "Inspect Command Center");
      btn.type = "button";
      btn.addEventListener("click", () => showView("command"));
      card.appendChild(btn);
      list.appendChild(card);
      return;
    }

    for (const item of items) {
      const card = el("div", "approval-card");
      const head = el("div", "approval-head");
      const titleBox = el("div");
      titleBox.appendChild(el("div", "approval-title", item.title || item.task_id));
      titleBox.appendChild(el("div", "muted tiny mono",
        `task: ${item.task_id} · wave ${item.wave_index || ""}: ${item.wave || "?"} · role: ${item.role || "?"}` +
        (item.heavy ? " · HEAVY" : "")));
      head.appendChild(titleBox);
      head.appendChild(el("span", "chip chip-warn", "GATED"));
      card.appendChild(head);

      if (item.files && item.files.length) {
        const filesRow = el("div", "muted tiny mono", "Files: " + item.files.join(", "));
        card.appendChild(filesRow);
      }

      const reasons = el("div", "approval-reasons");
      for (const r of item.reasons || ["approval required"]) {
        reasons.appendChild(el("span", "chip chip-warn", r));
      }
      card.appendChild(reasons);

      const actions = el("div", "approval-actions");
      const reasonInput = el("input");
      reasonInput.placeholder = "Optional rejection reason…";
      reasonInput.setAttribute("aria-label", "Rejection reason for " + item.task_id);
      const approveBtn = el("button", "btn-primary", "Approve Admission");
      approveBtn.type = "button";
      approveBtn.addEventListener("click", () => approveTaskById(item.task_id));
      const rejectBtn = el("button", "danger-outline", "Reject Task");
      rejectBtn.type = "button";
      rejectBtn.addEventListener("click", () => rejectTaskById(item.task_id, reasonInput.value));
      actions.appendChild(reasonInput);
      actions.appendChild(approveBtn);
      actions.appendChild(rejectBtn);
      card.appendChild(actions);

      list.appendChild(card);
    }
  } catch (e) {
    toast("Approvals refresh failed: " + e.message, "rose");
  }
}

$("#approvals-refresh").addEventListener("click", refreshApprovals);

/* ---------- Missions ---------- */
async function refreshMissions() {
  try {
    const data = await api("/api/missions");
    const raw = data.missions;
    STATE.missions = Array.isArray(raw) ? raw : [];
    $("#missions-count").textContent = String(STATE.missions.length);
    renderMissionFilters();
    renderMissionsList();
  } catch (e) {
    toast("Missions load failed: " + e.message, "rose");
  }
}

function renderMissionFilters() {
  const pills = $("#missions-project-pills");
  pills.textContent = "";
  const counts = {};
  for (const m of STATE.missions) {
    const p = m.project || "shared";
    counts[p] = (counts[p] || 0) + 1;
  }
  const makePill = (label, value) => {
    const b = el("button", "filter-pill" + (STATE.missionProjectFilter === value ? " active" : ""), label);
    b.type = "button";
    b.addEventListener("click", () => {
      STATE.missionProjectFilter = value;
      renderMissionFilters();
      renderMissionsList();
    });
    pills.appendChild(b);
  };
  makePill(`All (${STATE.missions.length})`, "");
  for (const [proj, count] of Object.entries(counts).sort((a, b) => b[1] - a[1])) {
    makePill(`${proj} (${count})`, proj);
  }
}

function renderMissionsList() {
  const list = $("#missions-list");
  const select = $("#checkpoint-objective");
  const prevObj = select.value;
  list.textContent = "";
  select.textContent = "";

  const statusFilter = $("#missions-status-filter").value;
  const filtered = STATE.missions.filter((m) => {
    if (STATE.missionProjectFilter && (m.project || "shared") !== STATE.missionProjectFilter) return false;
    const eff = String(m.effective || m.status || "").toLowerCase();
    if (statusFilter && eff !== statusFilter) return false;
    return true;
  });

  for (const m of STATE.missions) {
    if (!m.path) continue;
    const opt = el("option", null, `${m.title || m.path} (${m.project || "shared"})`);
    opt.value = m.path;
    select.appendChild(opt);
  }
  if (prevObj && Array.from(select.options).some((o) => o.value === prevObj)) {
    select.value = prevObj;
  }

  if (!filtered.length) {
    list.appendChild(el("div", "panel muted small", "No matching missions. Create one with '+ New Mission'."));
    return;
  }

  for (const m of filtered) {
    const card = el("button", "item-card" + (STATE.selectedMissionPath === m.path ? " selected" : ""));
    card.type = "button";
    const head = el("div", "item-card-head");
    head.appendChild(el("span", "item-card-title", m.title || m.path));
    head.appendChild(el("span", chipClassForStatus(m.effective || m.status), m.effective || m.status || "objective"));
    card.appendChild(head);

    const meta = el("div", "item-card-meta");
    meta.appendChild(el("span", "chip", m.project || "shared"));
    if (m.updated) meta.appendChild(el("span", "muted tiny mono", "updated " + m.updated));
    if (m.path) meta.appendChild(el("span", "muted tiny mono", m.path));
    card.appendChild(meta);

    card.addEventListener("click", () => inspectMission(m));
    list.appendChild(card);
  }

  if (!STATE.selectedMissionPath && filtered[0] && filtered[0].path) {
    inspectMission(filtered[0]);
  }
}

async function inspectMission(m) {
  STATE.selectedMissionPath = m.path;
  renderMissionsList();
  if (m.path) $("#checkpoint-objective").value = m.path;
  $("#mission-detail-title").textContent = m.title || m.path;
  const actions = $("#mission-detail-actions");
  actions.textContent = "";
  if (m.path) {
    const gBtn = el("button", "ghost tiny-btn", "Explore in Graph");
    gBtn.type = "button";
    gBtn.addEventListener("click", () => jumpToGraph(m.path));
    actions.appendChild(gBtn);
  }
  const body = $("#mission-detail-body");
  body.textContent = "Loading mission note…";
  try {
    const note = await api("/api/memory/note?path=" + encodeURIComponent(m.path));
    body.textContent = "";
    body.classList.remove("muted");
    body.appendChild(renderMarkdown(note.text || "", (p) => openNoteInMemory(p)));
  } catch (e) {
    body.textContent = "Could not load mission note: " + e.message;
  }
}

$("#missions-status-filter").addEventListener("change", renderMissionsList);

$("#mission-create").addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = await postForm(e.target, "/api/missions", (f) => ({
    title: f.elements.title.value.trim(),
    project: f.elements.project.value.trim() || null,
    body: f.elements.body.value,
    done_when: f.elements.done_when.value.trim(),
    next: f.elements.next.value.trim(),
  }));
  if (out) {
    e.target.reset();
    closeAllDrawers("#view-missions");
    toast("Mission created in shared vault");
    await Promise.all([refreshMissions(), refreshStatus()]);
  }
});

$("#mission-checkpoint").addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = await postForm(e.target, "/api/missions/checkpoint", (f) => ({
    objective: f.elements.objective.value,
    summary: f.elements.summary.value.trim(),
  }));
  if (out) {
    if (out.rc === 0) {
      e.target.elements.summary.value = "";
      toast("Mission checkpoint saved");
      const current = STATE.missions.find((m) => m.path === $("#checkpoint-objective").value);
      if (current) inspectMission(current);
    } else {
      $("[data-error]", e.target).textContent = out.output || "checkpoint refused";
      toast("Checkpoint refused by engine", "amber");
    }
  }
});

/* ---------- Collective Memory ---------- */
function ensureMemoryLoaded() {
  if (!STATE.memoryLoaded) {
    STATE.memoryLoaded = true;
    runMemoryBrowse();
  }
}

async function runMemoryBrowse() {
  const proj = $("#memory-project").value;
  const typ = $("#memory-type").value;
  const qs = new URLSearchParams();
  if (proj) qs.set("project", proj);
  if (typ) qs.set("type", typ);
  const box = $("#memory-results");
  box.textContent = "";
  $("#memory-results-meta").textContent = "Loading shared vault notes…";
  try {
    const data = await api("/api/memory/list" + (qs.toString() ? "?" + qs.toString() : ""));
    const notes = data.notes || [];
    $("#memory-results-meta").textContent = `${notes.length} note${notes.length === 1 ? "" : "s"} in ${proj || "all projects"}`;
    renderMemoryList(notes, false);
  } catch (e) {
    $("#memory-results-meta").textContent = "Error: " + e.message;
  }
}

async function runMemorySearch() {
  const q = $("#memory-q").value.trim();
  if (!q) {
    return runMemoryBrowse();
  }
  const proj = $("#memory-project").value;
  const qs = new URLSearchParams({ q });
  if (proj) qs.set("project", proj);
  $("#memory-results-meta").textContent = `Searching "${q}"…`;
  try {
    const data = await api("/api/memory/search?" + qs.toString());
    const passages = data.passages || data.results || data.notes || [];
    $("#memory-results-meta").textContent =
      `${passages.length} passage${passages.length === 1 ? "" : "s"} (${data.tokens || 0} tok · ${proj || "all projects"})`;
    renderMemoryList(passages, true);
  } catch (e) {
    $("#memory-results-meta").textContent = "Search failed: " + e.message;
    toast(e.message, "rose");
  }
}

function renderMemoryList(items, isPassage) {
  const box = $("#memory-results");
  box.textContent = "";
  if (!items.length) {
    box.appendChild(el("div", "panel muted small", "No matching notes found."));
    return;
  }
  const limit = Math.min(items.length, 80);
  for (let i = 0; i < limit; i++) {
    const item = items[i];
    const path = item.path || "";
    const status = item.effective || item.status || "";
    const card = el("button", "item-card" + (STATE.selectedMemoryPath === path ? " selected" : ""));
    card.type = "button";
    const head = el("div", "item-card-head");
    head.appendChild(el("span", "item-card-title", item.title || path));
    if (status) head.appendChild(el("span", chipClassForStatus(status), status));
    card.appendChild(head);

    const meta = el("div", "item-card-meta");
    if (item.project) meta.appendChild(el("span", "chip", item.project));
    if (item.type) meta.appendChild(el("span", "chip chip-role", item.type));
    if (item.updated) meta.appendChild(el("span", "muted tiny mono", item.updated));
    card.appendChild(meta);

    if (isPassage && (item.text || item.excerpt)) {
      card.appendChild(el("div", "item-card-excerpt", item.text || item.excerpt));
    } else if (path) {
      card.appendChild(el("div", "muted tiny mono", path));
    }

    card.addEventListener("click", () => loadMemoryNote(path, item.title));
    box.appendChild(card);
  }
  if (items.length > limit) {
    box.appendChild(el("p", "muted tiny", `Showing first ${limit} of ${items.length} notes — narrow with search or project filter.`));
  }
}

async function loadMemoryNote(path, titleHint) {
  if (!path) return;
  STATE.selectedMemoryPath = path;
  $("#memory-note-title").textContent = titleHint || path.split("/").pop();
  const actions = $("#memory-note-actions");
  actions.textContent = "";
  const gBtn = el("button", "ghost tiny-btn", "Explore in Graph");
  gBtn.type = "button";
  gBtn.addEventListener("click", () => jumpToGraph(path));
  actions.appendChild(gBtn);

  const pane = $("#memory-note");
  pane.textContent = "Loading note…";
  try {
    const data = await api("/api/memory/note?path=" + encodeURIComponent(path));
    pane.textContent = "";
    pane.classList.remove("muted");
    pane.appendChild(renderMarkdown(data.text || "", (p) => loadMemoryNote(p)));
  } catch (e) {
    pane.textContent = "Failed to load note: " + e.message;
  }
}

function openNoteInMemory(path) {
  showView("memory");
  loadMemoryNote(path);
}

$("#memory-search-form").addEventListener("submit", (e) => {
  e.preventDefault();
  runMemorySearch();
});
$("#memory-project").addEventListener("change", () => {
  if ($("#memory-q").value.trim()) runMemorySearch();
  else runMemoryBrowse();
});
$("#memory-type").addEventListener("change", () => {
  if (!$("#memory-q").value.trim()) runMemoryBrowse();
});
$("#memory-clear").addEventListener("click", () => {
  $("#memory-q").value = "";
  $("#memory-project").value = "";
  $("#memory-type").value = "";
  runMemoryBrowse();
});

$("#memory-capture").addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = await postForm(e.target, "/api/memory/capture", (f) => ({
    title: f.elements.title.value.trim(),
    type: f.elements.type.value,
    project: f.elements.project.value.trim() || null,
    body: f.elements.body.value,
  }));
  if (out) {
    if (out.rc === 0) {
      e.target.reset();
      closeAllDrawers("#view-memory");
      toast("Note assimilated into shared vault");
      await Promise.all([refreshStatus(), runMemoryBrowse()]);
    } else {
      $("[data-error]", e.target).textContent = out.output || "capture refused by triage/secret gate";
      toast("Triage gate refused capture", "amber");
    }
  }
});

/* ---------- Unimatrix Graph ---------- */
function renderGraphProjectBank() {
  const bank = $("#graph-project-bank");
  if (!bank) return;
  bank.textContent = "";
  for (const p of STATE.projects) {
    const btn = el("button", "proj-switch-btn" + (STATE.graphProject === p.name ? " active" : ""));
    btn.type = "button";
    btn.appendChild(el("span", null, p.name));
    btn.appendChild(el("span", "proj-switch-count", ` · ${p.notes}`));
    btn.addEventListener("click", () => setGraphProject(p.name, true));
    bank.appendChild(btn);
  }
}

function setGraphMode(action) {
  $("#graph-action").value = action;
  $$("#graph-mode-pills .mode-pill").forEach((b) => {
    b.classList.toggle("active", b.dataset.graphAction === action);
  });
  $("#graph-target").hidden = action !== "path";
}

$$("#graph-mode-pills .mode-pill").forEach((b) => {
  b.addEventListener("click", () => {
    const act = b.dataset.graphAction;
    setGraphMode(act);
    if (["hubs", "gaps", "status"].includes(act) || $("#graph-path").value.trim()) {
      runGraphExplore();
    }
  });
});

async function setGraphProject(projectName, autoLoad) {
  STATE.graphProject = projectName;
  $("#graph-project").value = projectName;
  renderGraphProjectBank();
  if (!autoLoad) return;

  // Fetch status + hubs for this project and auto-render the top hub's circuit!
  try {
    const [st, hubs] = await Promise.all([
      api("/api/graph/explore?" + new URLSearchParams({ action: "status", project: projectName })),
      api("/api/graph/explore?" + new URLSearchParams({ action: "hubs", project: projectName })),
    ]);
    updateGraphStatusBadge(st);
    const hubList = (hubs && hubs.hubs) || [];
    if (hubList.length && hubList[0].path) {
      $("#graph-path").value = hubList[0].path;
      setGraphMode("neighbors");
      await runGraphExplore();
      await inspectGraphNode(hubList[0].path, hubList[0].title);
    } else {
      $("#graph-path").value = "";
      setGraphMode("hubs");
      renderGraphResult(hubs, "hubs");
    }
  } catch (e) {
    toast("Graph project load failed: " + e.message, "rose");
  }
}

function updateGraphStatusBadge(st) {
  if (!st || typeof st !== "object") return;
  const enrolled = (st.enrolled && st.enrolled.state) || "unenrolled";
  const nodes = st.indexed_nodes != null ? st.indexed_nodes : "?";
  const eligible = st.eligible_notes != null ? st.eligible_notes : "?";
  $("#graph-status-text").textContent = `${st.project || STATE.graphProject} · ${nodes}/${eligible} nodes · ${enrolled}`;
}

function ensureGraphLoaded() {
  if (STATE.graphInitialized) return;
  STATE.graphInitialized = true;
  if (!STATE.projects.length) return;
  const pref = STATE.projects.find((p) => p.name === "collective") || STATE.projects[0];
  if (pref) setGraphProject(pref.name, true);
}

async function runGraphExplore() {
  const errEl = $("[data-error]", $("#graph-form"));
  if (errEl) errEl.textContent = "";
  const action = $("#graph-action").value || "neighbors";
  const project = $("#graph-project").value || STATE.graphProject;
  const path = $("#graph-path").value.trim();
  const target = $("#graph-target").value.trim();
  const depth = $("#graph-depth").value || "1";

  const qs = new URLSearchParams({ action });
  if (project) qs.set("project", project);
  if (path) qs.set("path", path);
  if (target) qs.set("target", target);
  if (depth && ["neighbors", "deps", "impact"].includes(action)) qs.set("depth", depth);

  $("#graph-canvas-title").textContent = `${project || "project"} // ${action.toUpperCase()}` + (path ? ` · ${path.split("/").pop()}` : "");
  try {
    const data = await api("/api/graph/explore?" + qs.toString());
    STATE.graphLastData = { data, action };
    if (action === "status") updateGraphStatusBadge(data);
    renderGraphResult(data, action);
  } catch (e) {
    if (errEl) errEl.textContent = e.message;
    toast(e.message, "rose");
  }
}

$("#graph-form").addEventListener("submit", (e) => {
  e.preventDefault();
  runGraphExplore();
});

function setGraphZoom(z) {
  STATE.graphZoom = Math.max(0.6, Math.min(1.8, z));
  $("#graph-zoom-reset").textContent = Math.round(STATE.graphZoom * 100) + "%";
  const svg = $(".graph-svg", $("#graph-stage"));
  if (!svg) return;
  const baseW = Number(svg.dataset.baseW || 740);
  const baseH = Number(svg.dataset.baseH || 380);
  if (Math.abs(STATE.graphZoom - 1) < 0.01) {
    svg.classList.add("fit-stage");
    svg.removeAttribute("width");
    svg.removeAttribute("height");
  } else {
    svg.classList.remove("fit-stage");
    svg.setAttribute("width", String(Math.round(baseW * STATE.graphZoom)));
    svg.setAttribute("height", String(Math.round(baseH * STATE.graphZoom)));
  }
}
$("#graph-zoom-in").addEventListener("click", () => setGraphZoom(STATE.graphZoom + 0.15));
$("#graph-zoom-out").addEventListener("click", () => setGraphZoom(STATE.graphZoom - 0.15));
$("#graph-zoom-reset").addEventListener("click", () => setGraphZoom(1));

function statusColor(status) {
  const s = String(status || "").toLowerCase();
  if (s === "verified") return "#4af2a1";
  if (s === "hypothesis") return "#5ce1e6";
  if (s === "unresolved" || s === "conflict") return "#f5b95b";
  if (s === "stale") return "#9b93ad";
  return "#4af2a1";
}

function renderGraphResult(data, action) {
  const stage = $("#graph-stage");
  stage.textContent = "";

  // 1) Node/Edge circuit graph (neighbors, deps, impact, path)
  const nodes = Array.isArray(data && data.nodes) ? data.nodes : null;
  const links = Array.isArray(data && (data.links || data.edges)) ? (data.links || data.edges) : [];

  if (nodes && nodes.length) {
    renderCircuitSvg(stage, nodes, links, (data.graph && data.graph.seed) || $("#graph-path").value.trim());
    return;
  }

  // 2) Hubs view
  if (data && Array.isArray(data.hubs)) {
    const list = el("div", "hub-list");
    if (!data.hubs.length) {
      list.appendChild(el("p", "muted small", "No indexed hubs in this project yet."));
    }
    for (const h of data.hubs) {
      const row = el("button", "hub-row");
      row.type = "button";
      const left = el("div");
      left.appendChild(el("div", "item-card-title", h.title || h.path));
      left.appendChild(el("div", "muted tiny mono", h.path));
      row.appendChild(left);
      const right = el("div", "btn-row");
      right.appendChild(el("span", chipClassForStatus(h.status), h.status || "note"));
      right.appendChild(el("span", "chip chip-cyan", `deg ${h.degree} (${h.in_degree}↓ ${h.out_degree}↑)`));
      row.appendChild(right);
      row.addEventListener("click", () => {
        $("#graph-path").value = h.path;
        setGraphMode("neighbors");
        runGraphExplore();
        inspectGraphNode(h.path, h.title);
      });
      list.appendChild(row);
    }
    stage.appendChild(list);
    return;
  }

  // 3) Gaps view
  if (data && (Array.isArray(data.isolated) || Array.isArray(data.unresolved_links))) {
    const box = el("div", "gap-list");
    const addGroup = (title, items, tone) => {
      box.appendChild(el("h3", null, `${title} (${items.length})`));
      if (!items.length) {
        box.appendChild(el("p", "muted tiny", "None detected."));
        return;
      }
      for (const it of items) {
        const p = typeof it === "string" ? it : (it.path || JSON.stringify(it));
        const row = el("button", "hub-row");
        row.type = "button";
        row.appendChild(el("span", "mono small", p));
        const badgeText = typeof it === "object" && it.unresolved_count
          ? `${it.unresolved_count} unresolved`
          : tone;
        row.appendChild(el("span", "chip chip-warn", badgeText));
        row.addEventListener("click", () => inspectGraphNode(p));
        box.appendChild(row);
      }
    };
    addGroup("Objectives Without Checkpoint", data.objectives_without_checkpoint || [], "checkpoint");
    addGroup("Unresolved Links", data.unresolved_links || [], "unresolved");
    addGroup("Conflicts", data.conflicts || [], "conflict");
    addGroup("Isolated Notes", data.isolated || [], "isolated");
    stage.appendChild(box);
    return;
  }

  // 4) Fallback structured readout (status / trace / empty)
  const pre = el("pre", "mono small pre-wrap", JSON.stringify(data, null, 2));
  stage.appendChild(pre);
}

function renderCircuitSvg(stage, nodes, links, seedId) {
  const byId = new Map(nodes.map((n) => [n.id || n.path, n]));
  const focus = byId.get(seedId) || nodes[0];
  const focusId = focus.id || focus.path;

  const incoming = [];
  const outgoing = [];
  const other = [];
  const placed = new Set([focusId]);

  for (const e of links) {
    const s = typeof e.source === "object" ? e.source.id : e.source;
    const t = typeof e.target === "object" ? e.target.id : e.target;
    if (t === focusId && byId.has(s) && !placed.has(s)) {
      incoming.push({ node: byId.get(s), edge: e });
      placed.add(s);
    } else if (s === focusId && byId.has(t) && !placed.has(t)) {
      outgoing.push({ node: byId.get(t), edge: e });
      placed.add(t);
    }
  }
  for (const n of nodes) {
    const id = n.id || n.path;
    if (!placed.has(id)) {
      other.push({ node: n, edge: null });
      placed.add(id);
    }
  }
  // Balance remaining multi-hop nodes across outgoing/incoming banks
  other.forEach((entry, idx) => {
    if (idx % 2 === 0) outgoing.push(entry);
    else incoming.push(entry);
  });

  const maxSide = Math.max(incoming.length, outgoing.length, 1);
  const W = 740;
  const H = Math.max(380, 96 + maxSide * 82);
  const topY = 82;
  const focusY = maxSide <= 4 ? H / 2 : Math.min(H / 2, 206);

  const svg = svgEl("svg", {
    class: "graph-svg fit-stage",
    viewBox: `0 0 ${W} ${H}`,
    "data-base-w": W,
    "data-base-h": H,
  });
  const wiresLayer = svgEl("g");
  svg.appendChild(wiresLayer);

  svg.appendChild(svgEl("text", { x: 118, y: 26, "text-anchor": "middle", class: "circuit-caption" },
    `INCOMING · ${incoming.length}`));
  svg.appendChild(svgEl("text", { x: 370, y: 26, "text-anchor": "middle", class: "circuit-caption" },
    "FOCUS NODE"));
  svg.appendChild(svgEl("text", { x: 622, y: 26, "text-anchor": "middle", class: "circuit-caption" },
    `OUTGOING · ${outgoing.length}`));

  function drawChip(node, cx, cy, isFocus) {
    const nid = node.id || node.path || "";
    const g = svgEl("g", {
      transform: `translate(${cx} ${cy})`,
      class: "circuit-node",
      tabindex: "0",
      role: "button",
    });
    g.appendChild(svgEl("title", null, `${node.label || nid} · ${node.status || ""}`));
    g.appendChild(svgEl("path", {
      d: "M-96 -30 H84 L96 -18 V30 H-84 L-96 18 Z",
      class: isFocus ? "circuit-chip circuit-chip-focus" : "circuit-chip",
    }));
    g.appendChild(svgEl("rect", {
      x: -85, y: -21, width: 6, height: 6, fill: statusColor(node.status),
    }));
    g.appendChild(svgEl("text", { x: -73, y: -14, class: "node-sub" },
      String(node.status || "note").toUpperCase()));

    const rawLabel = (node.label || nid.split("/").pop() || "").trim();
    const l1 = rawLabel.slice(0, 21);
    const l2 = rawLabel.length > 21 ? (rawLabel.slice(21, 40) + (rawLabel.length > 40 ? "…" : "")) : "";
    g.appendChild(svgEl("text", { x: -84, y: 4 }, l1));
    if (l2) g.appendChild(svgEl("text", { x: -84, y: 20 }, l2));

    const onSelect = () => inspectGraphNode(nid, node.label);
    g.addEventListener("click", onSelect);
    g.addEventListener("dblclick", () => {
      $("#graph-path").value = nid;
      setGraphMode("neighbors");
      runGraphExplore();
    });
    g.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelect(); }
    });
    svg.appendChild(g);
  }

  incoming.forEach(({ node, edge }, i) => {
    const y = maxSide <= 4
      ? (focusY + (i - (incoming.length - 1) / 2) * 82)
      : (topY + i * 82);
    wiresLayer.appendChild(svgEl("path", {
      d: `M214 ${y} H244 V${focusY} H274`,
      class: edge ? "circuit-wire" : "circuit-wire-edge",
    }));
    if (edge && edge.relation) {
      wiresLayer.appendChild(svgEl("text", { x: 220, y: y - 5, class: "circuit-edge-label" },
        String(edge.relation).slice(0, 12)));
    }
    drawChip(node, 118, y, false);
  });

  outgoing.forEach(({ node, edge }, i) => {
    const y = maxSide <= 4
      ? (focusY + (i - (outgoing.length - 1) / 2) * 82)
      : (topY + i * 82);
    wiresLayer.appendChild(svgEl("path", {
      d: `M466 ${focusY} H496 V${y} H526`,
      class: edge ? "circuit-wire" : "circuit-wire-edge",
    }));
    if (edge && edge.relation) {
      wiresLayer.appendChild(svgEl("text", { x: 472, y: y - 5, class: "circuit-edge-label" },
        String(edge.relation).slice(0, 12)));
    }
    drawChip(node, 622, y, false);
  });

  drawChip(focus, 370, focusY, true);
  stage.appendChild(svg);
  setGraphZoom(STATE.graphZoom);
}

async function inspectGraphNode(path, labelHint) {
  if (!path) return;
  $("#graph-inspector-title").textContent = labelHint || path.split("/").pop();
  const actions = $("#graph-inspector-actions");
  actions.textContent = "";

  const centerBtn = el("button", "btn-primary tiny-btn", "Center Circuit");
  centerBtn.type = "button";
  centerBtn.addEventListener("click", () => {
    $("#graph-path").value = path;
    setGraphMode("neighbors");
    runGraphExplore();
  });
  const depsBtn = el("button", "ghost tiny-btn", "Deps");
  depsBtn.type = "button";
  depsBtn.addEventListener("click", () => {
    $("#graph-path").value = path;
    setGraphMode("deps");
    runGraphExplore();
  });
  const impactBtn = el("button", "ghost tiny-btn", "Impact");
  impactBtn.type = "button";
  impactBtn.addEventListener("click", () => {
    $("#graph-path").value = path;
    setGraphMode("impact");
    runGraphExplore();
  });
  const memBtn = el("button", "ghost tiny-btn", "Open in Memory");
  memBtn.type = "button";
  memBtn.addEventListener("click", () => openNoteInMemory(path));

  actions.append(centerBtn, depsBtn, impactBtn, memBtn);

  const body = $("#graph-inspector-body");
  body.textContent = "Loading node note…";
  try {
    const note = await api("/api/memory/note?path=" + encodeURIComponent(path));
    body.textContent = "";
    body.classList.remove("muted");
    body.appendChild(renderMarkdown(note.text || "", (p) => inspectGraphNode(p)));
  } catch (e) {
    body.textContent = "Note unavailable: " + e.message;
  }
}

/* ---------- Settings & Allocation ---------- */
function renderAllocationFields(allocation) {
  const box = $("#allocation-fields");
  if (!box) return;
  box.textContent = "";
  const entries = Object.entries(allocation || {});
  if (!entries.length) {
    box.appendChild(el("p", "muted small", "Initialize a swarm to configure dispatch pools."));
    return;
  }
  const updateTotal = () => {
    const sum = $$("input[name^='alloc-']", box).reduce((acc, inp) => acc + Number(inp.value || 0), 0);
    $("#alloc-total-hint").textContent = `Total mission budget: ${sum} dispatches · verification ≥ 1`;
  };
  for (const [kind, count] of entries) {
    const label = el("label", null, kind.toUpperCase());
    const input = el("input");
    input.type = "number";
    input.min = kind === "verification" ? "1" : "0";
    input.name = "alloc-" + kind;
    input.value = String(count);
    input.addEventListener("input", updateTotal);
    label.appendChild(input);
    box.appendChild(label);
  }
  updateTotal();
}

$("#allocation-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const allocation = {};
  $$("input[name^='alloc-']", e.target).forEach((i) => {
    allocation[i.name.slice(6)] = Number(i.value);
  });
  const out = await postForm(e.target, "/api/swarm/allocation", () => ({ allocation }));
  if (out) {
    toast("Swarm pool allocation saved");
    refreshCommand();
  }
});

async function refreshSettings() {
  const body = $("#settings-body");
  body.textContent = "";
  let s;
  try {
    s = await api("/api/settings");
    STATE.settingsCache = s;
  } catch (e) {
    body.appendChild(el("p", "form-error", e.message));
    return;
  }
  if (s.error) body.appendChild(el("p", "form-error", "Saved preferences unreadable: " + s.error));

  const envBox = el("div", "settings-group");
  envBox.appendChild(el("div", "small",
    "Environment provider: " + (s.env_configured
      ? ("configured" + (s.env_model ? (" (" + s.env_model + ")") : ""))
      : "not configured (UNIMATRIX_* / OPENCODE_* unset)")));

  const activeLabel = el("label", null, "Active Profile");
  const activeSel = el("select");
  activeSel.name = "active";
  activeSel.appendChild(el("option", null, "(none / environment)")).value = "";
  for (const name of Object.keys(s.profiles || {})) {
    const o = el("option", null, name);
    o.value = name;
    activeSel.appendChild(o);
  }
  activeSel.value = s.active || "";
  activeLabel.appendChild(activeSel);
  envBox.appendChild(activeLabel);
  body.appendChild(envBox);

  const profileNames = Object.keys(s.profiles || {});
  if (profileNames.length) {
    const profBox = el("div", "settings-group");
    profBox.appendChild(el("h3", null, "Saved Profiles"));
    for (const [name, p] of Object.entries(s.profiles || {})) {
      const card = el("div", "sub-panel");
      card.dataset.profile = name;
      const authNote = p.auth && p.auth.kind === "keyring"
        ? "keyring ref" : (p.auth && p.auth.set ? "stored locally (redacted)" : "unset");
      card.appendChild(el("div", "mono small", `${name} · ${p.url || ""} · auth: ${authNote}`));
      const mLabel = el("label", null, "Default Model");
      const mSel = el("select");
      mSel.name = "profile-model-" + name;
      const list = (p.models && p.models.length) ? p.models : (p.model ? [p.model] : []);
      for (const m of list) {
        const o = el("option", null, m);
        o.value = m;
        mSel.appendChild(o);
      }
      if (p.model && !list.includes(p.model)) {
        const o = el("option", null, p.model);
        o.value = p.model;
        mSel.appendChild(o);
      }
      mSel.value = p.model || "";
      mLabel.appendChild(mSel);
      card.appendChild(mLabel);
      profBox.appendChild(card);
    }
    body.appendChild(profBox);
  }

  // Borg role bindings
  const rolesBox = el("div", "settings-group");
  rolesBox.appendChild(el("h3", null, "Borg Drone Role Model Overrides"));
  const roleKeys = Array.from(new Set([...BORG_ROLES, ...Object.keys(s.roles || {})]));
  const grid = el("div", "form-grid-2");
  for (const r of roleKeys) {
    const l = el("label", null, r);
    const inp = el("input");
    inp.name = "role-" + r;
    inp.placeholder = "profile/model (optional)";
    inp.value = (s.roles && s.roles[r]) || "";
    l.appendChild(inp);
    grid.appendChild(l);
  }
  rolesBox.appendChild(grid);
  body.appendChild(rolesBox);

  // Queen turn step budget
  const budgetBox = el("div", "settings-group");
  budgetBox.appendChild(el("h3", null, "Queen Turn Step Budget"));
  const stepsLabel = el("label", null, "Max steps per turn (8–200)");
  const stepsInp = el("input");
  stepsInp.type = "number";
  stepsInp.name = "chat-max-steps";
  stepsInp.min = "8";
  stepsInp.max = "200";
  stepsInp.value = (s.chat_max_steps ?? 24);
  stepsLabel.appendChild(stepsInp);
  budgetBox.appendChild(stepsLabel);
  budgetBox.appendChild(el("div", "muted tiny",
    "Provider calls per Queen turn. The last 2 run tool-free to force a "
    + "final report; an exhausted turn checkpoints progress and can be "
    + "continued without repeating completed work."));
  body.appendChild(budgetBox);
}

$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const s = STATE.settingsCache || await api("/api/settings");
  const profiles = {};
  for (const [name, p] of Object.entries(s.profiles || {})) {
    const sel = e.target.elements["profile-model-" + name];
    profiles[name] = {
      url: p.url,
      model: sel ? sel.value : p.model,
      models: p.models || [],
    };
  }
  const roles = {};
  $$("input[name^='role-']", e.target).forEach((i) => {
    const val = i.value.trim();
    if (val) roles[i.name.slice(5)] = val;
  });
  const active = e.target.elements.active ? (e.target.elements.active.value || null) : s.active;
  const stepsParsed = parseInt(
    e.target.elements["chat-max-steps"] ? e.target.elements["chat-max-steps"].value : "", 10);
  const chatMaxSteps = Number.isFinite(stepsParsed) ? stepsParsed : (s.chat_max_steps ?? 24);
  const out = await postForm(e.target, "/api/settings",
    () => ({ active, profiles, roles, chat_max_steps: chatMaxSteps }));
  if (out) {
    toast("Provider & role settings saved");
    await Promise.all([refreshModels(), refreshSettings()]);
  }
});

/* ---------- Modals: Command Palette, Help Aliases, OP02 Resume Brief ---------- */
let paletteIdx = 0;
let paletteItems = [];

function buildPaletteItems(query) {
  const q = String(query || "").trim().toLowerCase();
  const items = [];
  for (const s of SLASH_CATALOG) {
    items.push({
      tag: "CMD",
      title: s.cmd + (s.arg ? " " + s.arg : ""),
      desc: s.desc,
      run: () => {
        if (s.arg) {
          if (s.cmd === "/memory") jumpToMemorySearch("");
          else if (s.cmd === "/graph") showView("graph");
        } else {
          s.run("");
        }
      },
    });
  }
  for (const p of STATE.projects) {
    items.push({
      tag: "GRAPH",
      title: `Explore project: ${p.name}`,
      desc: `${p.notes} notes in Unimatrix graph`,
      run: () => { showView("graph"); setGraphProject(p.name, true); },
    });
  }
  for (const sess of STATE.sessions.slice(0, 8)) {
    items.push({
      tag: "CHAT",
      title: `Session: ${sess.id}`,
      desc: sess.preview || `${sess.events} events`,
      run: () => { showView("chat"); $("#session-select").value = sess.id; openSession(sess.id); },
    });
  }
  if (!q) return items.slice(0, 14);
  // Direct slash command execution with argument
  if (q.startsWith("/")) {
    const exact = items.filter((it) => it.title.toLowerCase().includes(q.split(/\s+/)[0]));
    if (q.includes(" ")) {
      exact.unshift({
        tag: "RUN",
        title: query.trim(),
        desc: "Execute slash command",
        run: () => handleSlash(query.trim()),
      });
    }
    return exact.slice(0, 14);
  }
  const matched = items.filter((it) =>
    it.title.toLowerCase().includes(q) || it.desc.toLowerCase().includes(q)
  );
  matched.push({
    tag: "SEARCH",
    title: `Search Collective Memory for "${query.trim()}"`,
    desc: "Run OP02 vault search across all projects",
    run: () => jumpToMemorySearch(query.trim()),
  });
  return matched.slice(0, 14);
}

function renderPalette() {
  const list = $("#palette-results");
  list.textContent = "";
  paletteItems = buildPaletteItems($("#palette-input").value);
  paletteIdx = Math.max(0, Math.min(paletteIdx, paletteItems.length - 1));
  paletteItems.forEach((it, idx) => {
    const btn = el("button", "palette-item" + (idx === paletteIdx ? " selected" : ""));
    btn.type = "button";
    const left = el("div", "palette-item-left");
    left.appendChild(el("span", "palette-tag", it.tag));
    left.appendChild(el("span", null, it.title));
    btn.appendChild(left);
    btn.appendChild(el("span", "muted tiny", it.desc));
    btn.addEventListener("click", () => {
      $("#palette-dialog").close();
      it.run();
    });
    list.appendChild(btn);
  });
}

function openPalette(prefill) {
  const dlg = $("#palette-dialog");
  $("#palette-input").value = prefill || "";
  paletteIdx = 0;
  renderPalette();
  if (!dlg.open) dlg.showModal();
  $("#palette-input").focus();
}

$("#palette-trigger").addEventListener("click", () => openPalette(""));
$("#palette-input").addEventListener("input", () => { paletteIdx = 0; renderPalette(); });
$("#palette-input").addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") {
    e.preventDefault();
    paletteIdx = (paletteIdx + 1) % Math.max(1, paletteItems.length);
    renderPalette();
  } else if (e.key === "ArrowUp") {
    e.preventDefault();
    paletteIdx = (paletteIdx - 1 + paletteItems.length) % Math.max(1, paletteItems.length);
    renderPalette();
  } else if (e.key === "Enter") {
    e.preventDefault();
    if (paletteItems[paletteIdx]) {
      $("#palette-dialog").close();
      paletteItems[paletteIdx].run();
    }
  }
});
$("#palette-dialog").addEventListener("click", (e) => {
  if (e.target === $("#palette-dialog")) $("#palette-dialog").close();
});

async function openHelp() {
  const body = $("#aliases-body");
  body.textContent = "";
  try {
    const data = await api("/api/aliases");
    for (const [k, v] of Object.entries(data.aliases || {})) {
      const row = el("div", "alias-row");
      row.appendChild(el("span", null, k));
      row.appendChild(el("span", "muted", v));
      body.appendChild(row);
    }
  } catch (e) {
    body.textContent = e.message;
  }
  const dlg = $("#help-dialog");
  if (!dlg.open) dlg.showModal();
}
$("#help-btn").addEventListener("click", openHelp);
$("#help-close").addEventListener("click", () => $("#help-dialog").close());
$("#help-dialog").addEventListener("click", (e) => {
  if (e.target === $("#help-dialog")) $("#help-dialog").close();
});

async function loadResumeBrief() {
  const proj = $("#resume-project-select").value;
  const box = $("#resume-body");
  box.textContent = "Assembling OP02 shared consciousness brief…";
  try {
    const qs = proj ? ("?project=" + encodeURIComponent(proj)) : "";
    const data = await api("/api/memory/resume" + qs);
    box.textContent = "";
    box.appendChild(renderMarkdown(data.text || "No resume context recorded yet.", (p) => {
      $("#resume-dialog").close();
      openNoteInMemory(p);
    }));
  } catch (e) {
    box.textContent = "Failed to load resume brief: " + e.message;
  }
}
function openResumeModal() {
  const dlg = $("#resume-dialog");
  if (!dlg.open) dlg.showModal();
  loadResumeBrief();
}
$("#resume-pill").addEventListener("click", openResumeModal);
$("#chat-resume-btn").addEventListener("click", openResumeModal);
$("#memory-resume-btn").addEventListener("click", openResumeModal);
$("#resume-reload-btn").addEventListener("click", loadResumeBrief);
$("#resume-project-select").addEventListener("change", loadResumeBrief);
$("#resume-close").addEventListener("click", () => $("#resume-dialog").close());
$("#resume-dialog").addEventListener("click", (e) => {
  if (e.target === $("#resume-dialog")) $("#resume-dialog").close();
});

/* ---------- Global keyboard shortcuts ---------- */
const VIEW_KEYS = {
  "1": "chat",
  "2": "command",
  "3": "approvals",
  "4": "missions",
  "5": "memory",
  "6": "graph",
  "7": "settings",
};

document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    openPalette("");
    return;
  }
  const tag = (document.activeElement && document.activeElement.tagName || "").toLowerCase();
  const inInput = ["input", "textarea", "select"].includes(tag) || (document.activeElement && document.activeElement.isContentEditable);
  if (inInput) return;

  if (VIEW_KEYS[e.key] && !e.ctrlKey && !e.metaKey && !e.altKey) {
    e.preventDefault();
    showView(VIEW_KEYS[e.key]);
  } else if (e.key === "/") {
    e.preventDefault();
    openPalette("/");
  } else if (e.key === "?") {
    e.preventDefault();
    openHelp();
  }
});

/* ---------- Smart background polling (pauses when hidden or typing in forms) ---------- */
setInterval(() => {
  if (!TOKEN || document.hidden) return;
  const activeTag = (document.activeElement && document.activeElement.tagName || "").toLowerCase();
  const editingForm = ["input", "textarea", "select"].includes(activeTag) && document.activeElement.closest(".drawer-panel");
  if (editingForm) return;
  if (STATE.view === "command") refreshCommand();
  else if (STATE.view === "approvals") refreshApprovals();
}, 4000);

/* ---------- Boot ---------- */
(async function boot() {
  if (!TOKEN) {
    $("#status-line").textContent = "missing launch token";
    addMessage("error", "Authentication Required",
      "Missing launch token. Start the UI with `unimatrix web` and open the exact URL printed in the terminal.");
    return;
  }
  await Promise.all([
    refreshStatus(),
    refreshSessions(),
    refreshModels(),
    refreshCommand(),
    refreshMissions(),
  ]);
  if (STATE.currentSession) {
    $("#session-select").value = STATE.currentSession;
    await openSession(STATE.currentSession);
  } else {
    renderChatEmptyState();
  }
})();
