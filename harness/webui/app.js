/* THE COLLECTIVE // UNIMATRIX — local web UI client (vanilla JS, zero deps).
 *
 * Security invariants (enforced by tests/test_webui_static.py):
 *   - every piece of backend text (notes, drone results, goals, tool output)
 *     is UNTRUSTED and reaches the DOM only through textContent /
 *     createElement / createElementNS — never an HTML string sink;
 *   - no inline styles: JS only sets CSS custom properties for geometry;
 *   - no remote requests: every call is same-origin /api/* with the
 *     per-launch token from the URL fragment, kept in sessionStorage only;
 *   - no persistent browser storage of memory content.
 *
 * Honesty invariant: every number shown comes from the backend API. When a
 * value is absent the UI says so ("no usage reported", "cost n/a").
 */
"use strict";

/* =====================================================================
 * 1. Core helpers
 * ===================================================================== */
const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function button(label, cls, onClick, aria) {
  const b = el("button", cls || "action-btn", label);
  b.type = "button";
  if (aria) b.setAttribute("aria-label", aria);
  if (onClick) b.addEventListener("click", onClick);
  return b;
}

// SVG namespace taken from the inline brand mark (keeps this file free of URLs).
const SVG_NS = document.getElementById("brand-mark").namespaceURI;
function svgEl(tag, attrs, text) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, String(v));
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function clear(node) { node.textContent = ""; return node; }
function empty(text) { return el("p", "blank-note", text); }

function toneClass(tone) {
  if (typeof tone === "string" && tone.startsWith("tone-")) return tone;
  if (tone === "emerald" || tone === "sv-emerald" || tone === "fresh") return "tone-fresh";
  if (tone === "cyan" || tone === "sv-cyan" || tone === "sky") return "tone-sky";
  if (tone === "amber" || tone === "sv-amber" || tone === "warm") return "tone-warm";
  if (tone === "crimson" || tone === "sv-crimson" || tone === "alarm") return "tone-alarm";
  if (tone === "dim" || tone === "muted-val") return "tone-dim";
  return "";
}

function meter(pct, tone) {
  const track = el("div", "meter");
  const fillTone = toneClass(tone);
  const fill = el("div", "meter-fill" + (fillTone ? " " + fillTone : ""));
  const v = Math.max(0, Math.min(100, Number(pct) || 0));
  fill.style.setProperty("--pct", v + "%"); // CSSOM custom property: CSP-safe geometry
  track.appendChild(fill);
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", "100");
  track.setAttribute("aria-valuenow", String(Math.round(v)));
  return track;
}

function kv(k, v, cls, sub) {
  const tone = toneClass(cls);
  const box = el("div", "fact-box");
  box.appendChild(el("div", "fact-name", k));
  box.appendChild(el("div", "fact-value" + (tone ? " " + tone : ""), v));
  if (sub) box.appendChild(el("div", "fact-sub", sub));
  return box;
}

function tag(text, tone) { const tc = toneClass(tone); return el("span", "chip" + (tc ? " " + tc : ""), text); }

/* ---------- formatting (never invents values) ---------- */
function fmtNum(n) {
  const v = Number(n) || 0;
  if (v >= 1e6) return (v / 1e6).toFixed(v >= 1e7 ? 0 : 1) + "M";
  if (v >= 1e4) return (v / 1e3).toFixed(v >= 1e5 ? 0 : 1) + "k";
  return String(Math.round(v));
}
function fmtUsd(v) {
  const n = Number(v) || 0;
  return "$" + (n > 0 && n < 1 ? n.toFixed(4) : n.toFixed(2));
}
/** Mission/aggregate usage {promptTokens, completionTokens, costUsd, estimatedCostUsd,
 * subscriptionTokens, unknownCostTokens, unreported, costKnown, reported}. */
function costText(u) {
  if (!u) return { text: "—", tone: "dim" };
  const tokens = (Number(u.promptTokens) || 0) + (Number(u.completionTokens) || 0);
  const cost = Number(u.costUsd) || 0;
  const estimated = Number(u.estimatedCostUsd) || 0;
  const subscriptionTokens = Number(u.subscriptionTokens) || 0;
  const unknownCostTokens = Number(u.unknownCostTokens) || 0;
  const unreported = Number(u.unreported) || 0;
  if (!Number(u.reported) && !tokens && !cost && !estimated && !subscriptionTokens && !unknownCostTokens && !unreported) {
    return { text: "no usage reported", tone: "dim" };
  }
  const parts = [];
  if (cost > 0) parts.push(fmtUsd(cost));
  if (estimated > 0) parts.push("~" + fmtUsd(estimated) + " est.");
  if (subscriptionTokens > 0) parts.push("subscription");
  if (unknownCostTokens > 0) parts.push("cost unknown for " + fmtNum(unknownCostTokens) + " tok");
  if (!parts.length) {
    if (u.costKnown === false) return { text: "cost n/a", tone: "dim" };
    parts.push(fmtUsd(cost));
  }
  const incomplete = u.costKnown === false || unknownCostTokens > 0 || unreported > 0;
  let text = parts.join(" · ");
  if (incomplete && (cost > 0 || estimated > 0)) {
    text = "≥ " + text;
    if (cost > 0 && !estimated && !subscriptionTokens && !unknownCostTokens && !unreported) text += " (partial)";
  }
  return { text, tone: incomplete ? "amber" : "" };
}
function tokenText(u) {
  if (!u) return "—";
  const p = Number(u.promptTokens) || 0;
  const c = Number(u.completionTokens) || 0;
  if (!p && !c) return "none reported";
  return fmtNum(p) + " in / " + fmtNum(c) + " out";
}
/** Per-task usage {promptTokens, completionTokens, steps, toolCalls, costUsd?,
 * costBasis?: "actual"|"subscription"|"estimated"|"unknown", estimatedCostUsd?}. */
function taskUsageText(u) {
  if (!u || typeof u !== "object" || !Object.keys(u).length) return "no usage reported";
  const parts = [];
  if (u.promptTokens || u.completionTokens) parts.push(fmtNum(u.promptTokens) + "/" + fmtNum(u.completionTokens) + " tok");
  if (u.steps) parts.push(u.steps + " steps");
  if (u.toolCalls) parts.push(u.toolCalls + " tools");
  const tokens = (Number(u.promptTokens) || 0) + (Number(u.completionTokens) || 0);
  let costPart;
  if (u.costBasis === "subscription") {
    costPart = "subscription";
  } else if (u.costBasis === "estimated") {
    const est = typeof u.estimatedCostUsd === "number" ? u.estimatedCostUsd
      : (typeof u.costUsd === "number" ? u.costUsd : null);
    costPart = est === null ? (tokens ? "cost unknown for " + fmtNum(tokens) + " tok" : "cost unknown")
      : "~" + fmtUsd(est) + " est.";
  } else if (u.costBasis === "unknown") {
    costPart = tokens ? "cost unknown for " + fmtNum(tokens) + " tok" : "cost unknown";
  } else if (typeof u.costUsd === "number") {
    costPart = fmtUsd(u.costUsd);
  } else if (typeof u.estimatedCostUsd === "number") {
    costPart = "~" + fmtUsd(u.estimatedCostUsd) + " est.";
  } else {
    costPart = "cost not reported by provider";
  }
  parts.push(costPart);
  return parts.join(" · ");
}
function fmtTime(iso) {
  if (!iso) return "";
  const t = typeof iso === "number" ? (iso < 1e12 ? iso * 1000 : iso) : Date.parse(iso);
  if (!Number.isFinite(t)) return String(iso);
  const d = new Date(t);
  const sameDay = d.toDateString() === new Date().toDateString();
  return sameDay ? d.toLocaleTimeString() : d.toLocaleString();
}
function fmtAgo(iso) {
  const t = Date.parse(iso || "");
  if (!Number.isFinite(t)) return "";
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return s + "s";
  if (s < 3600) return Math.floor(s / 60) + "m " + (s % 60) + "s";
  return Math.floor(s / 3600) + "h " + Math.floor((s % 3600) / 60) + "m";
}
function fmtDuration(sec) {
  const s = Math.round(Number(sec) || 0);
  if (s < 120) return s + "s";
  if (s < 7200) return Math.floor(s / 60) + "m";
  return (s / 3600).toFixed(1) + "h";
}
function ratio(str) {
  // "3/12" -> [3, 12]; tolerant of "None/12"
  const m = String(str || "").split("/");
  const a = parseInt(m[0], 10);
  const b = parseInt(m[1], 10);
  return [Number.isFinite(a) ? a : 0, Number.isFinite(b) ? b : 0];
}
function truncate(s, n) {
  const t = String(s || "");
  return t.length > n ? t.slice(0, n - 1) + "…" : t;
}

/* =====================================================================
 * 2. Auth token + API
 * ===================================================================== */
let TOKEN = sessionStorage.getItem("unimatrix-token") || "";
(function captureToken() {
  const m = location.hash.match(/t=([^&]+)/);
  if (m) {
    TOKEN = decodeURIComponent(m[1]);
    sessionStorage.setItem("unimatrix-token", TOKEN);
    history.replaceState(null, "", location.pathname + location.search);
  }
})();

async function api(path, options) {
  const opts = options || {};
  const res = await fetch(path, {
    method: opts.method || "GET",
    headers: { "X-Unimatrix-Token": TOKEN, "Content-Type": "application/json" },
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    signal: opts.signal,
    cache: "no-store",
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { text }; }
  if (res.status === 401) setLink("err", "TOKEN REJECTED");
  if (!res.ok) throw new Error((data && data.error) || ("HTTP " + res.status));
  return data;
}

function post(path, body) { return api(path, { method: "POST", body: body || {} }); }
function qs(params) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  const s = q.toString();
  return s ? "?" + s : "";
}

function toast(message, tone) {
  const rack = $("#toast-rack");
  const tc = toneClass(tone);
  const item = el("div", "notice-box" + (tc ? " " + tc : ""), message);
  rack.appendChild(item);
  setTimeout(() => item.remove(), 4200);
}

function setLink(state, label) {
  const pill = $("#link-pill");
  pill.className = "conn-pill" + (state === "ok" ? " is-ok" : state === "err" ? " is-bad" : "");
  pill.textContent = label;
}

/** Run an async action from a form, surfacing backend refusals in [data-error]. */
async function guarded(form, fn) {
  const errEl = form ? $("[data-error]", form) : null;
  if (errEl) errEl.textContent = "";
  try {
    return await fn();
  } catch (e) {
    if (errEl) errEl.textContent = e.message;
    toast(e.message, "crimson");
    return null;
  }
}

/** Two-step confirm for consequential buttons: first press arms, second acts. */
function armed(btn, confirmLabel, action) {
  const original = btn.textContent;
  let timer = null;
  btn.addEventListener("click", async () => {
    if (!btn.classList.contains("armed")) {
      btn.classList.add("armed");
      btn.textContent = confirmLabel;
      timer = setTimeout(() => { btn.classList.remove("armed"); btn.textContent = original; }, 5000);
      return;
    }
    clearTimeout(timer);
    btn.classList.remove("armed");
    btn.textContent = original;
    btn.disabled = true;
    try { await action(); } finally { btn.disabled = false; }
  });
  return btn;
}

/* =====================================================================
 * 3. Global state
 * ===================================================================== */
const PAGE_OPENED = Date.now() / 1000;
const ROLES = ["gatherer", "analyst", "builder", "mechanic", "auditor", "sentinel"];
const SETTINGS_ROLES = ["gatherer", "analyst", "builder", "mechanic", "auditor", "sentinel", "queen"];
const ROLE_GLYPH = { gatherer: "⇣", analyst: "◬", builder: "⬢", mechanic: "⚙", auditor: "◉", sentinel: "⛨", queen: "◈" };

const STATE = {
  view: "queen",
  status: null,
  projects: [],
  fleet: null,            // GET /api/missions
  approvals: [],          // GET /api/approvals
  telemetry: null,        // GET /api/telemetry
  details: new Map(),     // mission id -> GET /api/missions/{id}
  selectedMission: null,
  feedSeq: 0,
  feedStamp: 0,
  feedPrimed: false,
  feedEvents: [],
  sessions: [],
  currentSession: null,
  inflightSession: null,
  chatBusy: false,
  chatAbort: null,
  settings: null,
  graphLoaded: false,
  graphSeed: "",
  memoryLoaded: false,
  selectedNote: null,
  triagedKey: null,
};

/* =====================================================================
 * 4. Safe Markdown renderer (DOM only, zero HTML parsing)
 * ===================================================================== */
function appendInline(parent, text, onVaultPath) {
  const re = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*\s][^*]*\*|projects\/[A-Za-z0-9._/-]+\.md)/g;
  let last = 0;
  let m;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
    const tok = m[0];
    if (tok[0] === "`") parent.appendChild(el("code", null, tok.slice(1, -1)));
    else if (tok.startsWith("**")) parent.appendChild(el("strong", null, tok.slice(2, -2)));
    else if (tok[0] === "*") parent.appendChild(el("em", null, tok.slice(1, -1)));
    else {
      const b = button(tok, "note-link", () => (onVaultPath || openNoteInMemory)(tok));
      b.title = "Open " + tok;
      parent.appendChild(b);
    }
    last = re.lastIndex;
  }
  if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
}

function renderMarkdown(rawText, onVaultPath) {
  const root = el("div", "rendered-text");
  let src = String(rawText || "").replace(/\r\n/g, "\n");

  if (src.startsWith(">>> REFERENCE ONLY")) {
    const nl = src.indexOf("\n");
    root.appendChild(el("div", "source-tag", (nl >= 0 ? src.slice(0, nl) : src).replace(/^>>>\s*/, "")));
    src = nl >= 0 ? src.slice(nl + 1).replace(/^\n+/, "") : "";
  }
  if (src.startsWith("---\n")) {
    const end = src.indexOf("\n---\n", 4);
    if (end > 0) {
      const grid = el("div", "meta-chip-row");
      for (const line of src.slice(4, end).split("\n")) {
        const sep = line.indexOf(":");
        if (sep <= 0) continue;
        const v = line.slice(sep + 1).trim().replace(/^["']|["']$/g, "");
        if (!v) continue;
        const chip = el("span", "meta-chip");
        chip.appendChild(el("strong", null, line.slice(0, sep).trim() + ": "));
        chip.appendChild(document.createTextNode(v));
        grid.appendChild(chip);
      }
      if (grid.childNodes.length) root.appendChild(grid);
      src = src.slice(end + 5).replace(/^\n+/, "");
    }
  }

  // First pass: classify lines into blocks. Second pass: build DOM for each block.
  const lines = src.split("\n");
  const isFence = (l) => l.trimStart().startsWith("```");
  const headingAt = (l) => l.match(/^(#{1,3})\s+(.*)$/);
  const isRule = (l) => /^\s*([-*_])\1{2,}\s*$/.test(l);
  const ulAt = (l) => /^\s*[-*]\s+/.test(l);
  const olAt = (l) => /^\s*\d+\.\s+/.test(l);
  const blocks = [];
  let i = 0;
  const takeWhile = (pred) => {
    const out = [];
    while (i < lines.length && pred(lines[i])) out.push(lines[i++]);
    return out;
  };
  while (i < lines.length) {
    const line = lines[i];
    if (isFence(line)) {
      const lang = line.trim().slice(3).trim() || "code";
      i++;
      const codeLines = takeWhile((l) => !isFence(l));
      if (i < lines.length) i++;
      blocks.push({ kind: "code", lang, text: codeLines.join("\n") });
    } else if (!line.trim()) {
      i++;
    } else if (isRule(line)) {
      blocks.push({ kind: "rule" });
      i++;
    } else if (headingAt(line)) {
      const hm = headingAt(line);
      blocks.push({ kind: "heading", level: hm[1].length, text: hm[2] });
      i++;
    } else if (line.startsWith("> ")) {
      blocks.push({ kind: "quote", lines: takeWhile((l) => l.startsWith("> ")).map((l) => l.slice(2)) });
    } else if (ulAt(line)) {
      blocks.push({ kind: "list", tag: "ul", strip: /^\s*[-*]\s+/, lines: takeWhile(ulAt) });
    } else if (olAt(line)) {
      blocks.push({ kind: "list", tag: "ol", strip: /^\s*\d+\.\s+/, lines: takeWhile(olAt) });
    } else {
      blocks.push({
        kind: "para",
        lines: takeWhile((l) => l.trim() !== "" && !isFence(l) && !isRule(l) && !headingAt(l) && !l.startsWith("> ") && !ulAt(l) && !olAt(l)),
      });
    }
  }

  for (const b of blocks) {
    if (b.kind === "code") {
      const codeText = b.text;
      const wrap = el("div", "code-frame");
      const head = el("div", "code-frame-head");
      head.appendChild(el("span", null, b.lang));
      const copy = button("Copy", "action-btn action-quiet action-mini", async () => {
        try {
          await navigator.clipboard.writeText(codeText);
          copy.textContent = "Copied";
          setTimeout(() => { copy.textContent = "Copy"; }, 1400);
        } catch { toast("Clipboard unavailable", "amber"); }
      }, "Copy code block");
      head.appendChild(copy);
      wrap.appendChild(head);
      wrap.appendChild(el("pre", null, codeText));
      root.appendChild(wrap);
    } else if (b.kind === "rule") {
      root.appendChild(el("hr"));
    } else if (b.kind === "heading") {
      const h = el("h" + b.level);
      appendInline(h, b.text, onVaultPath);
      root.appendChild(h);
    } else if (b.kind === "quote") {
      const q = el("blockquote");
      appendInline(q, b.lines.join("\n"), onVaultPath);
      root.appendChild(q);
    } else if (b.kind === "list") {
      const list = el(b.tag);
      for (const item of b.lines) {
        const li = el("li");
        appendInline(li, item.replace(b.strip, ""), onVaultPath);
        list.appendChild(li);
      }
      root.appendChild(list);
    } else {
      const p = el("p");
      appendInline(p, b.lines.join("\n"), onVaultPath);
      root.appendChild(p);
    }
  }
  return root;
}

/** Untrusted drone/tool output: always plain text in a marked box. */
function untrustedBlock(text, label) {
  const wrap = el("div");
  wrap.appendChild(el("div", "raw-output-label", label || "UNTRUSTED DRONE OUTPUT · reference only"));
  wrap.appendChild(el("pre", "raw-output", text));
  return wrap;
}

/* =====================================================================
 * 5. Shell: navigation, sidebar, drawer, motion
 * ===================================================================== */
const VIEW_LOADERS = {
  command: () => { renderCommand(); refreshSelectedDetail(); },
  unimatrix: () => ensureGraph(),
  memory: () => ensureMemory(),
  sentinel: () => renderSentinel(),
  settings: () => { refreshSettings(); refreshAliases(); },
};

function showView(name) {
  if (!$("#view-" + name)) return;
  STATE.view = name;
  $$(".stage-view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
  $$(".rail-link[data-view]").forEach((b) => {
    const on = b.dataset.view === name;
    b.classList.toggle("active", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  $$(".view-toggle-btn[data-view]").forEach((b) => {
    const on = b.dataset.view === name;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", String(on));
  });
  setSidebar(false);
  if (VIEW_LOADERS[name]) VIEW_LOADERS[name]();
}

$$("[data-view]").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));

const narrow = () => window.matchMedia("(max-width: 760px)").matches;
const overlayDrawer = () => window.matchMedia("(max-width: 1100px)").matches;

function syncScrim() {
  const sidebarOpen = $("#sidebar").classList.contains("open");
  const drawerOpen = !$("#drone-drawer").classList.contains("collapsed") && overlayDrawer();
  $("#scrim").hidden = !(sidebarOpen || drawerOpen);
}
function setSidebar(open) {
  $("#sidebar").classList.toggle("open", open && narrow());
  $("#nav-toggle").setAttribute("aria-expanded", String(open && narrow()));
  syncScrim();
}
function setDrawer(open) {
  $("#drone-drawer").classList.toggle("collapsed", !open);
  $("#drawer-toggle").setAttribute("aria-expanded", String(open));
  $("#drawer-toggle").classList.toggle("active", open);
  syncScrim();
}
$("#nav-toggle").addEventListener("click", () => {
  const open = !$("#sidebar").classList.contains("open");
  setSidebar(open);
  if (open) $(".rail-link.active", $("#sidebar")).focus();
});
$("#drawer-toggle").addEventListener("click", () => setDrawer($("#drone-drawer").classList.contains("collapsed")));
$("#drawer-close").addEventListener("click", () => { setDrawer(false); $("#drawer-toggle").focus(); });
$("#scrim").addEventListener("click", () => { setSidebar(false); if (overlayDrawer()) setDrawer(false); });
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if ($("#sidebar").classList.contains("open")) { setSidebar(false); $("#nav-toggle").focus(); }
  else if (overlayDrawer() && !$("#drone-drawer").classList.contains("collapsed")) { setDrawer(false); $("#drawer-toggle").focus(); }
});
window.addEventListener("resize", () => { if (!narrow()) setSidebar(false); syncScrim(); });

/* ---------- motion: system preference unless the operator chooses (tab-scoped) ---------- */
const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
function effectiveReduced() {
  const m = document.body.dataset.motion;
  return m === "reduced" || (m === "auto" && motionQuery.matches);
}
function applyMotion(mode) {
  document.body.dataset.motion = mode;
  const reduced = effectiveReduced();
  $("#motion-label").textContent = reduced ? "MOTION: OFF" : "MOTION: ON";
  $("#motion-toggle").setAttribute("aria-pressed", String(reduced));
  $("#motion-check").checked = reduced;
}
function setMotion(reduced) {
  const mode = reduced ? "reduced" : "full";
  sessionStorage.setItem("unimatrix-motion", mode);
  applyMotion(mode);
}
$("#motion-toggle").addEventListener("click", () => setMotion(!effectiveReduced()));
$("#motion-check").addEventListener("change", (e) => setMotion(e.target.checked));
motionQuery.addEventListener("change", () => applyMotion(document.body.dataset.motion));
applyMotion(sessionStorage.getItem("unimatrix-motion") || "auto");

/* =====================================================================
 * 6. Status, telemetry strip, sidebar footer
 * ===================================================================== */
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    STATE.status = s;
    STATE.projects = Array.isArray(s.projects) ? s.projects : [];
    setLink("ok", "LINKED · LOOPBACK");
    const vp = $("#vault-pill");
    vp.hidden = false;
    vp.textContent = (s.is_production_vault ? "PROD VAULT · " : "VAULT · ") + (s.vault_name || s.root_name || "?");
    vp.classList.toggle("is-prod", !!s.is_production_vault);
    $("#sf-vault").textContent = s.vault_name || s.root_name || "—";
    const v = s.version || {};
    $("#sf-protocol").textContent = v.protocol_version ? ("v" + v.protocol_version + (v.schema_version ? " · s" + v.schema_version : "")) : "unknown";
    $("#sf-version").textContent = v.version ? v.version : "—";
    const notes = s.doctor && typeof s.doctor.notes === "number" ? s.doctor.notes : null;
    setBadge("#badge-notes", notes !== null ? fmtNum(notes) : "");
    setBadge("#badge-projects", STATE.projects.length ? String(STATE.projects.length) : "");
    populateProjects();
  } catch (e) {
    setLink("err", "OFFLINE");
    toast("Status unavailable: " + e.message, "crimson");
  }
}

function setBadge(sel, text, extraCls) {
  const b = $(sel);
  b.hidden = !text;
  b.textContent = text || "";
  if (extraCls !== undefined) b.className = "rail-count" + (extraCls ? " " + extraCls : "");
}

function populateProjects() {
  const dl = clear($("#projects-datalist"));
  for (const p of STATE.projects) { const o = el("option"); o.value = p.name; dl.appendChild(o); }

  const mem = $("#memory-project");
  const prevMem = mem.value;
  clear(mem).appendChild(el("option", null, "All projects")).value = "";
  for (const p of STATE.projects) { const o = el("option", null, p.name + " (" + p.notes + ")"); o.value = p.name; mem.appendChild(o); }
  mem.value = prevMem;

  const g = $("#graph-project");
  const prevG = g.value;
  clear(g);
  if (!STATE.projects.length) g.appendChild(el("option", null, "no projects in vault")).value = "";
  for (const p of STATE.projects) { const o = el("option", null, p.name + " (" + p.notes + ")"); o.value = p.name; g.appendChild(o); }
  if (prevG && STATE.projects.some((p) => p.name === prevG)) g.value = prevG;
}

async function refreshTelemetry() {
  try {
    STATE.telemetry = await api("/api/telemetry");
  } catch {
    STATE.telemetry = null;
  }
  renderTopbar();
  if (STATE.fleet && STATE.fleet.settings) renderLimits();
}

function fleetUsage() {
  const missions = (STATE.fleet && STATE.fleet.missions) || null;
  if (!missions) return STATE.telemetry ? Object.assign({ reported: null }, STATE.telemetry.mission_usage) : null;
  const tot = { promptTokens: 0, completionTokens: 0, costUsd: 0, estimatedCostUsd: 0, subscriptionTokens: 0, unknownCostTokens: 0, unreported: 0, costKnown: true, reported: 0 };
  for (const m of missions) {
    const u = m.usage || {};
    tot.promptTokens += Number(u.promptTokens) || 0;
    tot.completionTokens += Number(u.completionTokens) || 0;
    tot.costUsd += Number(u.costUsd) || 0;
    tot.estimatedCostUsd += Number(u.estimatedCostUsd) || 0;
    tot.subscriptionTokens += Number(u.subscriptionTokens) || 0;
    tot.unknownCostTokens += Number(u.unknownCostTokens) || 0;
    tot.unreported += Number(u.unreported) || 0;
    tot.reported += Number(u.reported) || 0;
    if (u.costKnown === false || Number(u.unknownCostTokens) > 0 || Number(u.unreported) > 0) tot.costKnown = false;
  }
  return tot;
}

function renderTopbar() {
  const t = STATE.telemetry;
  const f = STATE.fleet;
  const live = f ? (f.live_drones || []).length : (t ? t.drones_live : null);
  const missions = f ? f.missions || [] : null;
  const active = missions ? missions.filter((m) => m.state === "ACTIVE").length : null;

  $("#tm-drones").textContent = live === null ? "—" : live + " live";
  $("#tm-dot").className = "heartbeat-dot" + (live ? "" : " idle");
  $("#tm-missions").textContent = missions === null ? (t ? t.missions + " total" : "—") : active + " active / " + missions.length;
  const u = fleetUsage();
  $("#tm-tokens").textContent = u ? tokenText(u) : "—";
  const c = costText(u);
  const costEl = $("#tm-cost");
  costEl.textContent = c.text;
  costEl.className = "live-stat-val " + toneClass(c.tone === "dim" ? "dim" : "amber");
  costEl.title = "Provider-reported mission spend; tokens without a reported price are not converted to cost.";
  const gu = t && t.global_usage;
  if (gu && ("reservedTokens" in gu || "queenPromptTokens" in gu || "queenCompletionTokens" in gu)) {
    const daily = [];
    if ("reservedTokens" in gu) daily.push("Daily reserved: " + fmtNum(gu.reservedTokens) + " tok reserved");
    if ("queenPromptTokens" in gu || "queenCompletionTokens" in gu) {
      daily.push("Queen: " + fmtNum(gu.queenPromptTokens) + " in" + cachedText(gu.queenCachedTokens, gu.queenPromptTokens) +
        " / " + fmtNum(gu.queenCompletionTokens) + " out · " + queenPoolText(t.global_limits));
    }
    if ("totalTokens" in gu) daily.push("Drones and Queen together: " + fmtNum(gu.totalTokens) + " tok today");
    costEl.title += " " + daily.join(" · ") + ".";
  }
  const rss = t && t.process ? t.process.rss_mb : null;
  $("#tm-rss").textContent = rss ? rss + " MB" : (t && t.process && t.process.max_rss_mb ? "peak " + t.process.max_rss_mb + " MB" : "n/a");
  if (t && t.process) {
    $("#tm-rss").title = "threads " + t.process.threads + " · cpu " + t.process.cpu_user_s + "s user / " +
      t.process.cpu_sys_s + "s sys · up " + fmtDuration(t.process.uptime_s);
  }
  $("#drawer-count").textContent = live === null ? "0" : String(live);
  setBadge("#badge-missions", active ? active + " live" : (missions && missions.length ? String(missions.length) : ""), active ? "is-live" : "");

  const st = f && f.settings;
  $("#sf-autonomy").textContent = st ? (st.autonomy ? "AUTONOMOUS" : "MANUAL") : "—";
  $("#sf-executor").textContent = st && st.droneExecutor ? String(st.droneExecutor) : "—";
  const pending = STATE.approvals.length;
  const sf = $("#sf-sentinel");
  sf.textContent = pending ? pending + " PENDING" : "CLEAR";
  sf.className = pending ? "val-warm" : "val-fresh";
  setBadge("#badge-sentinel", pending ? String(pending) : "", "is-warn");
  if (!STATE.chatBusy) $("#queen-orb").dataset.state = pending ? "gated" : "idle";
}

function setFeedState(text, tone) {
  const f = $("#sf-feed");
  f.textContent = text;
  f.className = tone || "";
}

/* =====================================================================
 * 7. Mission feed (long-poll watch) + fleet refresh
 * ===================================================================== */
let fleetBusy = false;
let fleetAgain = false;

async function refreshFleet() {
  if (fleetBusy) { fleetAgain = true; return; }
  fleetBusy = true;
  try {
    do {
      fleetAgain = false;
      const [fleet, apps] = await Promise.all([api("/api/missions"), api("/api/approvals")]);
      STATE.fleet = fleet;
      STATE.approvals = (apps && apps.approvals) || [];
      if (!STATE.feedStamp && fleet.stamp) STATE.feedStamp = fleet.stamp;
      // Keep detail for the selected mission and any ACTIVE ones (drawer results).
      const ids = new Set();
      if (STATE.selectedMission) ids.add(STATE.selectedMission);
      for (const m of fleet.missions || []) if (m.state === "ACTIVE" && ids.size < 4) ids.add(m.id);
      await Promise.all(Array.from(ids).map(loadDetail));
      renderTopbar();
      renderDrawer();
      if (STATE.view === "command") renderCommand();
      if (STATE.view === "sentinel") renderSentinel();
    } while (fleetAgain);
  } catch (e) {
    setFeedState("ERROR", "val-alarm");
    toast("Mission store unavailable: " + e.message, "crimson");
  } finally {
    fleetBusy = false;
  }
}

async function loadDetail(id) {
  try {
    STATE.details.set(id, await api("/api/missions/" + encodeURIComponent(id)));
  } catch (e) {
    STATE.details.delete(id);
    if (id === STATE.selectedMission) toast("Mission " + id + ": " + e.message, "amber");
  }
}

async function refreshSelectedDetail() {
  if (!STATE.selectedMission) return;
  await loadDetail(STATE.selectedMission);
  renderDrawer();
  if (STATE.view === "command") renderMissionDetail();
}

async function watchLoop() {
  let backoff = 1000;
  for (;;) {
    if (document.hidden) { await sleep(1500); continue; }
    try {
      const r = await api("/api/missions/watch" + qs({ seq: STATE.feedSeq, stamp: STATE.feedStamp }));
      backoff = 1000;
      setFeedState("LIVE", "val-fresh");
      const changed = (r.events && r.events.length) || r.stamp !== STATE.feedStamp;
      STATE.feedSeq = r.seq || 0;
      STATE.feedStamp = r.stamp || 0;
      ingestEvents(r.events || []);
      if (changed) await refreshFleet();
    } catch (e) {
      setFeedState("RETRY " + Math.round(backoff / 1000) + "s", "val-warm");
      await sleep(backoff);
      backoff = Math.min(backoff * 2, 30000);
    }
  }
}

function ingestEvents(events) {
  for (const ev of events) {
    // The first watch may replay older in-process events; show only this page's.
    if (!STATE.feedPrimed && Number(ev.at) < PAGE_OPENED - 2) continue;
    STATE.feedEvents.unshift(ev);
  }
  STATE.feedPrimed = true;
  STATE.feedEvents = STATE.feedEvents.slice(0, 60);
  renderFeed();
}

function eventText(ev) {
  const type = String(ev.type || "event");
  if (type === "dispatch") return "dispatched " + (ev.tasks || []).join(", ");
  if (type === "settled") return (ev.taskId || "task") + " → " + (ev.outcome || "?") + (ev.reason ? " · " + ev.reason : "");
  if (ev.taskId) return type + " " + ev.taskId;
  return type;
}

/* =====================================================================
 * 8. Drone drawer
 * ===================================================================== */
/** Two judgments per quotation: is it in its source, and does it prove the claim. */
function evidenceList(receipts) {
  const det = el("details", "task-entry-result");
  const absent = receipts.filter((r) => r.authentic === false).length;
  det.appendChild(el("summary", absent ? "val-warm" : null,
    "Evidence (" + receipts.length + " quoted" + (absent ? ", " + absent + " not in its source" : "") + ")"));
  for (const r of receipts) {
    const where = r.kind === "command" ? "$ " + (r.command || "") : (r.path || r.file || "") + (r.line ? ":" + r.line : "");
    const found = r.authentic === true ? "in its source" : r.authentic === false ? "NOT in its source" : "not checked";
    const support = r.support ? "claim " + r.support.verdict + " (" + r.support.by + ")" : "claim not judged";
    det.appendChild(el("div", "task-entry-note" + (r.authentic === false ? " val-warm" : ""),
      "#" + r.n + " " + where + " · " + found + (r.why ? ": " + r.why : "") + " · " + support));
    if (r.quote) det.appendChild(untrustedBlock(r.quote));
  }
  return det;
}

function renderDrawer() {
  const liveBox = clear($("#drawer-live"));
  const live = (STATE.fleet && STATE.fleet.live_drones) || [];
  if (!live.length) liveBox.appendChild(empty("No drones running."));
  for (const d of live) {
    const card = el("button", "worker-card live");
    card.type = "button";
    const head = el("div", "worker-card-head");
    head.appendChild(el("span", "val-sky", (ROLE_GLYPH[d.role] || "•") + " " + String(d.role || "drone").toUpperCase()));
    head.appendChild(tag("running", "cyan"));
    card.appendChild(head);
    card.appendChild(el("div", "worker-card-title", d.title || d.taskId));
    card.appendChild(el("div", "worker-card-sub", d.mission + " · " + d.taskId + (d.startedAt ? " · up " + fmtAgo(d.startedAt) : "")));
    card.addEventListener("click", () => openMission(d.mission, d.taskId));
    liveBox.appendChild(card);
  }

  const resBox = clear($("#drawer-results"));
  const results = [];
  for (const [mid, det] of STATE.details) {
    for (const w of det.waves || []) {
      for (const t of w.tasks || []) {
        if (t.status === "done" || t.status === "failed" || t.status === "blocked" || t.result) results.push({ mid, t });
      }
    }
  }
  results.sort((a, b) => String(b.t.finishedAt || "").localeCompare(String(a.t.finishedAt || "")));
  if (!results.length) resBox.appendChild(empty("No finished drone tasks in loaded missions."));
  for (const { mid, t } of results.slice(0, 8)) {
    const card = el("button", "worker-card");
    card.type = "button";
    const head = el("div", "worker-card-head");
    head.appendChild(el("span", null, (ROLE_GLYPH[t.role] || "•") + " " + String(t.role || "").toUpperCase()));
    head.appendChild(statusTag(t));
    card.appendChild(head);
    card.appendChild(el("div", "worker-card-title", t.title || t.id));
    card.appendChild(el("div", "worker-card-sub", mid + " · " + (t.finishedAt ? fmtTime(t.finishedAt) : "unfinished") + " · " + taskUsageText(t.usage)));
    if (t.result) card.appendChild(el("div", "worker-card-excerpt", truncate(t.result, 280)));
    card.addEventListener("click", () => openMission(mid, t.id));
    resBox.appendChild(card);
  }
}

function renderFeed() {
  const list = clear($("#drawer-events"));
  if (!STATE.feedEvents.length) {
    list.appendChild(el("li", null, "Waiting for mission activity…"));
    return;
  }
  for (const ev of STATE.feedEvents.slice(0, 30)) {
    const bad = ev.type === "settled" && ev.outcome && ev.outcome !== "done";
    const li = el("li", bad ? "is-bad" : (ev.type === "stopped" || ev.type === "rejected" ? "is-warn" : ""));
    li.appendChild(el("span", "event-when", fmtTime(ev.at)));
    li.appendChild(document.createTextNode((ev.mission ? ev.mission + " · " : "") + eventText(ev)));
    list.appendChild(li);
  }
}

/* =====================================================================
 * 9. Command Center
 * ===================================================================== */
function stateTag(state, m) {
  // ACTIVE in the store but with no drone running anywhere and no runner
  // here: deployed without starting, or waiting for another interface.
  if (state === "ACTIVE" && m && m.engaged === false) return tag("STANDBY", "amber");
  return tag(state || "?", state === "ACTIVE" || state === "COMPLETE" ? "emerald"
    : state === "HALTED" || state === "REJECTED" ? "crimson"
    : state === "UNVERIFIED" ? "amber" : "");
}
/* "blocked" is the colour of a task that waits for approval. One that ended
   blocked was not answered, and counts with the failed ones. */
function taskTone(t) {
  if (t.rejected || t.status === "cancelled" || t.status === "blocked") return "failed";
  if (t.requiresApproval && !t.approved && t.status !== "done" && t.status !== "failed") return "blocked";
  if (t.status === "blocked-approval") return "blocked";
  if (t.status === "running" || t.status === "done" || t.status === "failed") return t.status;
  return "pending";
}
function statusTag(t) {
  const tone = taskTone(t);
  const label = tone === "blocked" ? "awaiting approval" : (t.held ? "held" : (t.status || "pending"));
  return tag(label, { running: "cyan", done: "emerald", failed: "crimson", blocked: "amber" }[tone] || "");
}

function openMission(id, taskId) {
  STATE.selectedMission = id;
  showView("command");
  refreshSelectedDetail().then(() => {
    if (taskId) flashTask(taskId);
  });
}

function flashTask(taskId) {
  const row = document.getElementById("task-" + taskId);
  if (!row) return;
  row.scrollIntoView({ block: "center", behavior: effectiveReduced() ? "auto" : "smooth" });
  row.classList.add("flash");
  setTimeout(() => row.classList.remove("flash"), 1600);
  const focusable = $("button, summary", row);
  if (focusable) focusable.focus({ preventScroll: true });
}

function missionEntryCard(m) {
  const card = el("button", "mission-entry" + (m.id === STATE.selectedMission ? " selected" : ""));
  card.type = "button";
  card.setAttribute("aria-pressed", String(m.id === STATE.selectedMission));
  const top = el("div", "mission-entry-top");
  top.appendChild(el("span", "mission-code", m.id));
  const tags = el("span", "action-row");
  if (m.approvals && m.approvals.length) tags.appendChild(tag(m.approvals.length + " gate" + (m.approvals.length > 1 ? "s" : ""), "amber"));
  if (m.running_here) tags.appendChild(tag("runner here", "cyan"));
  tags.appendChild(stateTag(m.state, m));
  top.appendChild(tags);
  card.appendChild(top);
  card.appendChild(el("div", "mission-entry-goal", truncate(m.goal || "(no goal)", 140)));
  const sub = el("div", "mission-entry-sub");
  sub.appendChild(el("span", null, "wave " + m.wave));
  sub.appendChild(el("span", null, "disp " + m.dispatches));
  sub.appendChild(el("span", null, "fail " + m.failures));
  sub.appendChild(el("span", null, costText(m.usage).text));
  card.appendChild(sub);
  const [used, max] = ratio(m.dispatches);
  if (max) card.appendChild(meter((used / max) * 100, used / max >= 0.85 ? "amber" : ""));
  card.addEventListener("click", () => {
    STATE.selectedMission = m.id;
    renderCommand();
    refreshSelectedDetail();
  });
  return card;
}

function renderCommand() {
  const f = STATE.fleet;
  const list = clear($("#mission-list"));
  if (!f) { list.appendChild(empty("Loading missions…")); return; }
  $("#store-meta").textContent = "store · " + (f.store || "?");
  const missions = f.missions || [];
  $("#mission-count").textContent = missions.length + " in store";
  if (!missions.length) list.appendChild(empty("No missions yet. Deploy one, or ask the Queen to plan one."));
  if (!STATE.selectedMission && missions.length) {
    STATE.selectedMission = (missions.find((m) => m.state === "ACTIVE") || missions[0]).id;
    refreshSelectedDetail();
  }
  for (const m of missions) list.appendChild(missionEntryCard(m));
  renderMissionDetail();
  renderLimits();
}

function renderLimits() {
  const box = clear($("#limits"));
  const st = STATE.fleet && STATE.fleet.settings;
  if (!st) { box.appendChild(empty("Limits unavailable.")); return; }
  const rows = [
    ["Autonomy", st.autonomy ? "on" : "off (manual)", st.autonomy ? "" : "amber"],
    ["Max concurrency", st.maxConcurrency],
    ["Max dispatches", st.maxDispatches],
    ["Max failures", st.maxFailures],
    ["Max waves", st.maxWaves],
    ["Reserve review", st.reserveReview],
    ["Task retries", st.taskRetries],
    ["Max cost", st.maxCostUsd === null || st.maxCostUsd === undefined ? "no ceiling set" : fmtUsd(st.maxCostUsd), st.maxCostUsd == null ? "dim" : "amber"],
    ["Max tokens", st.maxTokens == null ? "no ceiling set" : fmtNum(st.maxTokens), st.maxTokens == null ? "dim" : ""],
    ["Drone executor", st.droneExecutor || "default", "cyan"],
    ["Drone timeout", st.droneTimeoutSeconds ? fmtDuration(st.droneTimeoutSeconds) : "—"],
  ];
  const gu = STATE.telemetry && STATE.telemetry.global_usage;
  if (gu) {
    if ("reservedTokens" in gu) {
      rows.push(["Daily reserved", fmtNum(gu.reservedTokens) + " tok reserved", Number(gu.reservedTokens) > 0 ? "amber" : "dim"]);
    }
    if ("queenPromptTokens" in gu || "queenCompletionTokens" in gu) {
      rows.push(["Queen", fmtNum(gu.queenPromptTokens) + " in" + cachedText(gu.queenCachedTokens, gu.queenPromptTokens) +
        " / " + fmtNum(gu.queenCompletionTokens) + " out",
        (gu.queenWarnings || []).length ? "amber" : "dim",
        queenPoolText(STATE.telemetry.global_limits)]);
    }
    const day = STATE.telemetry.global_limits || {};
    const drones = [];
    if (day.globalMaxTokensPerDay != null) drones.push(fmtNum(day.globalMaxTokensPerDay) + " tok");
    if (day.globalMaxCostUsdPerDay != null) drones.push(fmtUsd(day.globalMaxCostUsdPerDay));
    rows.push(["Drones, daily limit", drones.join(" / ") || "off", drones.length ? "" : "amber"]);
    if ("totalTokens" in gu) rows.push(["Drones + Queen today", fmtNum(gu.totalTokens) + " tok", "dim"]);
    if (gu.claudeRuns) {
      rows.push(["Claude plan today", fmtNum(gu.claudePromptTokens) + " in" + cachedText(gu.claudeCachedTokens, gu.claudePromptTokens) +
        " / " + fmtNum(gu.claudeCompletionTokens) + " out", "dim", gu.claudeRuns + " runs, not billed"]);
    }
    for (const g of gu.grants || []) {
      rows.push(["Budget extension " + g.id,
        [g.tokens != null ? "+" + fmtNum(g.tokens) + " tok" : "", g.usd != null ? "+" + fmtUsd(g.usd) : ""].filter(Boolean).join(" / "),
        "amber", (g.mission || (g.pool === "queen" ? "Queen" : "all drones")) + " until " + g.until.slice(0, 16) + " UTC"]);
    }
  }
  for (const [k, v, cls, sub] of rows) box.appendChild(kv(k, v === undefined || v === null ? "—" : String(v), cls, sub));
  $("#deploy-limits").textContent = "Ceilings: ≤ " + st.maxDispatches + " dispatches, ≤ " + st.maxConcurrency +
    " concurrent" + (st.maxCostUsd != null ? ", ≤ " + fmtUsd(st.maxCostUsd) : "") + ". Larger requests are clamped by the engine.";
}

function cachedText(cached, sent) {
  return cached && sent ? " (" + Math.round(100 * cached / sent) + "% cached)" : "";
}

function queenPoolText(limits) {
  const l = limits || {};
  const own = [];
  if (l.queenMaxTokensPerDay != null) own.push(fmtNum(l.queenMaxTokensPerDay) + " tok");
  if (l.queenMaxCostUsdPerDay != null) own.push(fmtUsd(l.queenMaxCostUsdPerDay));
  const at = [];
  if (l.queenWarnTokensPerDay != null) at.push(fmtNum(l.queenWarnTokensPerDay) + " tok");
  if (l.queenWarnCostUsdPerDay != null) at.push(fmtUsd(l.queenWarnCostUsdPerDay));
  return "Queen use outside the drone limit, " + (own.length ? "own daily limit " + own.join(" / ") : "no limit of her own set") +
    (at.length ? ", notice at " + at.join(" / ") : "");
}

function renderMissionDetail() {
  const box = clear($("#mission-detail"));
  const id = STATE.selectedMission;
  if (!id) { box.appendChild(empty("Select a mission to inspect its waves and drones.")); return; }
  const m = STATE.details.get(id);
  if (!m) { box.appendChild(empty("Loading mission " + id + "…")); return; }

  // ---- header + controls
  const head = el("div", "inspector-head");
  const left = el("div");
  const idRow = el("div", "action-row");
  idRow.appendChild(el("span", "mission-code", m.id));
  idRow.appendChild(stateTag(m.state, m));
  if (m.running_here) idRow.appendChild(tag("runner in this UI", "cyan"));
  if (m.origin) idRow.appendChild(tag("origin " + m.origin));
  left.appendChild(idRow);
  left.appendChild(el("p", "inspector-goal", m.goal_full || m.goal || "(no goal)"));
  head.appendChild(left);
  head.appendChild(missionControls(m));
  box.appendChild(head);
  if (m.haltReason || m.haltKind) {
    box.appendChild(el("p", "inspector-note halt",
      "Halted" + (m.haltKind ? " (" + m.haltKind + ")" : "") + ": " + (m.haltReason || "")));
  }
  if (m.verification && typeof m.verification === "object" && m.verification.status) {
    box.appendChild(el("p", "inspector-note",
      "Verification: " + m.verification.status + (m.verification.reason ? " - " + m.verification.reason : "")));
  }
  if (m.lastCheckpoint) box.appendChild(el("p", "inspector-note", "Checkpoint: " + m.lastCheckpoint));

  // ---- stats
  const stats = el("div", "figure-row");
  const stat = (k, v, cls, sub, pct, tone) => {
    const tc = toneClass(cls);
    const s = el("div", "figure-box");
    s.appendChild(el("div", "figure-name", k));
    s.appendChild(el("div", "figure-value" + (tc ? " " + tc : ""), v));
    if (sub) s.appendChild(el("div", "figure-sub", sub));
    if (pct !== undefined) s.appendChild(meter(pct, tone));
    stats.appendChild(s);
  };
  const [du, dm] = ratio(m.dispatches);
  const [fu, fm] = ratio(m.failures);
  stat("Wave", m.wave || "—");
  stat("Dispatches", m.dispatches, du / (dm || 1) >= 0.85 ? "amber" : "", null, dm ? (du / dm) * 100 : 0, du / (dm || 1) >= 0.85 ? "amber" : "");
  stat("Failures", m.failures, fu ? "crimson" : "", null, fm ? (fu / fm) * 100 : 0, "crimson");
  stat("Concurrency", m.concurrency == null ? "—" : String(m.concurrency));
  stat("Tokens", tokenText(m.usage), "dim", m.usage && m.usage.reported ? m.usage.reported + " drone reports" : "");
  const c = costText(m.usage);
  const lim = m.limits || {};
  stat("Cost", c.text, c.tone, lim.maxCostUsd != null ? "ceiling " + fmtUsd(lim.maxCostUsd) : "no cost ceiling",
    lim.maxCostUsd ? (Number(m.usage && m.usage.costUsd) / lim.maxCostUsd) * 100 : undefined, "amber");
  if (lim.maxTokens) {
    const used = (Number(m.usage && m.usage.promptTokens) || 0) + (Number(m.usage && m.usage.completionTokens) || 0);
    stat("Token ceiling", fmtNum(used) + " / " + fmtNum(lim.maxTokens), "dim", null, (used / lim.maxTokens) * 100);
  }
  stat("Updated", m.updatedAt ? fmtTime(m.updatedAt) : "—", "dim");
  box.appendChild(stats);

  // ---- topology + waves list (the list is the text fallback of the visual)
  box.appendChild(renderTopology(m));
  const waves = m.waves || [];
  if (!waves.length) box.appendChild(empty("No waves staged yet — the Queen plans them when the mission starts."));
  const [curWave] = ratio(m.wave);
  for (const w of waves) {
    const block = el("section", "wave-group");
    const wh = el("div", "wave-group-head" + (w.index === curWave ? " current" : ""));
    wh.appendChild(el("span", null, "WAVE " + w.index + " // " + String(w.name || "unnamed").toUpperCase()));
    const counts = {};
    for (const t of w.tasks || []) counts[taskTone(t)] = (counts[taskTone(t)] || 0) + 1;
    wh.appendChild(el("span", "muted", Object.entries(counts).map(([k, v]) => v + " " + k).join(" · ") || "no tasks"));
    block.appendChild(wh);
    for (const t of w.tasks || []) block.appendChild(taskRow(m, t));
    box.appendChild(block);
  }
}

function missionControls(m) {
  const row = el("div", "action-row");
  if ((m.state === "STAGED" || m.state === "ACTIVE") && !m.running_here) {
    const label = m.state === "STAGED" ? "▸ START" : m.interrupted ? "▸ RESTART" : "▸ START RUNNER";
    const b = button(label, "action-btn", async () => {
      b.disabled = true;
      await guarded(null, async () => { await post("/api/missions/" + encodeURIComponent(m.id) + "/start"); toast("Mission " + m.id + " started"); });
      b.disabled = false;
      refreshFleet();
    });
    if (m.interrupted) b.title = "Its runner ended before the mission did. It continues only when you start it.";
    else if (m.state === "ACTIVE") b.title = "Active in the store with no runner in this UI process: it was deployed without starting, or another interface is driving it.";
    row.appendChild(b);
  }
  if (m.state === "ACTIVE" || m.running_here) {
    const reason = el("input");
    reason.type = "text";
    reason.placeholder = "stop reason (optional)";
    reason.setAttribute("aria-label", "Stop reason");
    row.appendChild(reason);
    row.appendChild(armed(button("■ STOP", "action-btn action-alarm"), "CONFIRM STOP", async () => {
      await guarded(null, async () => {
        await post("/api/missions/" + encodeURIComponent(m.id) + "/stop", { reason: reason.value.trim() || undefined });
        toast("Mission " + m.id + " stopped", "amber");
      });
      refreshFleet();
    }));
  }
  if (m.state === "HALTED") {
    const lbl = el("label", "check-row");
    const cb = el("input");
    cb.type = "checkbox";
    lbl.appendChild(cb);
    lbl.appendChild(document.createTextNode("reset failure count"));
    row.appendChild(lbl);
    row.appendChild(button("↻ RESUME", "action-btn action-lagoon", async () => {
      await guarded(null, async () => {
        await post("/api/missions/" + encodeURIComponent(m.id) + "/resume", { reset_failures: cb.checked });
        toast("Mission " + m.id + " resumed");
      });
      refreshFleet();
    }));
  }
  return row;
}

function taskRow(m, t) {
  const row = el("div", "task-entry");
  row.id = "task-" + t.id;
  row.appendChild(el("div", "role-mark", ROLE_GLYPH[t.role] || "•")).title = t.role || "";
  const mid = el("div");
  mid.appendChild(el("div", "task-entry-title", t.title || t.id));
  const meta = el("div", "task-entry-meta");
  meta.appendChild(el("span", null, t.id));
  meta.appendChild(el("span", null, t.role || "role?"));
  meta.appendChild(el("span", null, "attempts " + (t.attempts || 0)));
  meta.appendChild(el("span", null, "model " + (t.model || "unreported")));
  if (t.executor) meta.appendChild(el("span", null, "exec " + t.executor));
  meta.appendChild(el("span", null, taskUsageText(t.usage)));
  if (t.startedAt && t.status === "running") meta.appendChild(el("span", null, "up " + fmtAgo(t.startedAt)));
  if (t.approvedBy) meta.appendChild(el("span", null, "approved by " + t.approvedBy));
  mid.appendChild(meta);
  if (t.note) mid.appendChild(el("div", "task-entry-note", t.note));
  if (t.approvalReasons && t.approvalReasons.length && !t.approved) {
    mid.appendChild(el("div", "task-entry-note val-warm", "Gated: " + t.approvalReasons.join("; ")));
  }
  if (t.result) {
    const det = el("details", "task-entry-result");
    det.appendChild(el("summary", null, "Drone result (" + String(t.result).length + " chars)"));
    det.appendChild(untrustedBlock(t.result));
    mid.appendChild(det);
  }
  if (t.receipts && t.receipts.length) mid.appendChild(evidenceList(t.receipts));
  row.appendChild(mid);

  const side = el("div", "task-entry-side");
  side.appendChild(statusTag(t));
  if (taskTone(t) === "blocked") side.appendChild(button("⛨ SENTINEL", "action-btn action-ember action-mini", () => showView("sentinel")));
  if ((t.status === "running" || t.status === "pending") && !t.held) {
    side.appendChild(armed(button("CANCEL", "action-btn action-quiet action-mini", null, "Cancel task " + t.id), "CONFIRM", async () => {
      await guarded(null, async () => {
        await post("/api/missions/" + encodeURIComponent(m.id) + "/tasks/" + encodeURIComponent(t.id) + "/cancel");
        toast("Cancelled " + t.id + " (held until resume)", "amber");
      });
      refreshFleet();
    }));
  }
  row.appendChild(side);
  return row;
}

/* ---------- orbit visual: a hexagonal mission seal with wave rings of drone nodes ---------- */
function renderTopology(m) {
  const waves = m.waves || [];
  const tasks = [];
  waves.forEach((w, wi) => (w.tasks || []).forEach((t, ti) => tasks.push({ w, wi, t, ti, n: (w.tasks || []).length })));
  const wrap = el("div", "orbit-wrap");
  const stage = el("div", "orbit-stage " + String(m.state || "").toLowerCase());
  const W = 640;
  const H = 340;
  const cx = W / 2;
  const cy = H / 2;
  const counts = { pending: 0, running: 0, done: 0, failed: 0, blocked: 0 };
  for (const x of tasks) counts[taskTone(x.t)]++;
  const summary = tasks.length
    ? tasks.length + " drone tasks: " + Object.entries(counts).filter(([, v]) => v).map(([k, v]) => v + " " + k).join(", ")
    : "no drone tasks staged";
  const svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "group", "aria-label": "Mission topology · " + summary });

  const rings = Math.max(1, waves.length);
  const rMin = 78;
  const rMax = 150;
  const radius = (wi) => (rings === 1 ? (rMin + rMax) / 2 : rMin + (wi * (rMax - rMin)) / (rings - 1));
  for (let i = 0; i < waves.length; i++) svg.appendChild(svgEl("circle", { cx, cy, r: radius(i), class: "orbit-ring" }));

  const pos = (x) => {
    const a = -Math.PI / 2 + (2 * Math.PI * x.ti) / Math.max(1, x.n) + x.wi * 0.35;
    const r = radius(x.wi);
    return [cx + r * Math.cos(a), cy + r * Math.sin(a) * 0.92];
  };
  const tetherLayer = svgEl("g");
  const nodeLayer = svgEl("g");
  for (const x of tasks) {
    const [x1, y1] = pos(x);
    const tone = taskTone(x.t);
    tetherLayer.appendChild(svgEl("line", { x1: cx, y1: cy, x2: x1, y2: y1, class: "orbit-tether " + tone }));
    const g = svgEl("g", { class: "orbit-node node-" + tone, tabindex: 0, role: "button", transform: "translate(" + x1.toFixed(1) + " " + y1.toFixed(1) + ")",
      "aria-label": x.t.id + " · " + (x.t.role || "") + " · " + (tone === "blocked" ? "awaiting approval" : x.t.status) + " · " + (x.t.title || "") });
    g.appendChild(svgEl("title", null, x.t.id + " · " + (x.t.title || "")));
    g.appendChild(svgEl("circle", { r: 10 }));
    g.appendChild(svgEl("text", { x: 0, y: 3.5, "text-anchor": "middle" }, ROLE_GLYPH[x.t.role] || "•"));
    g.appendChild(svgEl("text", { x: 0, y: 23, "text-anchor": "middle" }, truncate(x.t.id, 12)));
    const go = () => flashTask(x.t.id);
    g.addEventListener("click", go);
    g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
    nodeLayer.appendChild(g);
  }
  svg.appendChild(tetherLayer);

  // flat hexagonal seal = the mission core: six points joined in a loop, with an inner ring echo
  const sealPts = [];
  for (let k = 0; k < 6; k++) {
    const a = (Math.PI / 3) * k - Math.PI / 2;
    sealPts.push([cx + 34 * Math.cos(a), cy + 34 * Math.sin(a)]);
  }
  const pts = (arr) => arr.map(([a, b]) => a.toFixed(1) + "," + b.toFixed(1)).join(" ");
  svg.appendChild(svgEl("polygon", { points: pts(sealPts), class: "orbit-seal-face f1" }));
  const innerPts = sealPts.map(([a, b]) => [cx + (a - cx) * 0.55, cy + (b - cy) * 0.55]);
  svg.appendChild(svgEl("polygon", { points: pts(innerPts), class: "orbit-seal-face f2" }));
  svg.appendChild(svgEl("circle", { cx, cy, r: 3, class: "orbit-core" }));
  svg.appendChild(svgEl("text", { x: cx, y: cy + 52, "text-anchor": "middle", class: "orbit-caption" }, String(m.state || "") + " · WAVE " + (m.wave || "?")));
  svg.appendChild(nodeLayer);
  stage.appendChild(svg);
  wrap.appendChild(stage);

  const legend = el("div", "orbit-legend");
  for (const [k, label] of [["pending", "pending"], ["running", "running"], ["done", "done"], ["failed", "failed"], ["blocked", "awaiting approval"]]) {
    const item = el("span");
    item.appendChild(el("i", "legend-dot node-" + k));
    item.appendChild(document.createTextNode(label + " " + counts[k]));
    legend.appendChild(item);
  }
  wrap.appendChild(legend);
  return wrap;
}

/* ---------- deploy form with optional waves editor ---------- */
function setDeployOpen(open) {
  $("#deploy-panel").hidden = !open;
  $("#deploy-toggle").setAttribute("aria-expanded", String(open));
  if (open) $("textarea[name=goal]", $("#deploy-form")).focus();
}
$("#deploy-toggle").addEventListener("click", () => setDeployOpen($("#deploy-panel").hidden));
$("#deploy-cancel").addEventListener("click", () => { setDeployOpen(false); $("#deploy-toggle").focus(); });
$("#command-refresh").addEventListener("click", () => { refreshFleet(); refreshTelemetry(); });

function addTaskEditor(list) {
  const row = el("div", "task-editor");
  const roleL = el("label", null, "Role");
  const role = el("select");
  role.className = "task-editor-role";
  for (const r of ROLES) { const o = el("option", null, r); o.value = r; role.appendChild(o); }
  role.value = "builder";
  roleL.appendChild(role);
  const titleL = el("label", null, "Task title");
  const title = el("input", "task-editor-title");
  title.type = "text";
  title.required = true;
  titleL.appendChild(title);
  const promptL = el("label", null, "Drone brief (optional)");
  const prompt = el("input", "task-editor-brief");
  prompt.type = "text";
  promptL.appendChild(prompt);
  row.append(roleL, titleL, promptL, button("✕", "action-btn action-quiet action-mini", () => row.remove(), "Remove task"));
  list.appendChild(row);
  title.focus();
}

function addWaveEditor() {
  const box = $("#waves-editor");
  const wave = el("div", "wave-editor");
  const head = el("div", "wave-editor-head");
  const nameL = el("label", null, "Wave " + (box.children.length + 1) + " name");
  const name = el("input", "wave-editor-name");
  name.type = "text";
  name.placeholder = "e.g. gather";
  nameL.appendChild(name);
  head.appendChild(nameL);
  const tasks = el("div", "stack");
  head.appendChild(button("+ TASK", "action-btn action-quiet action-mini", () => addTaskEditor(tasks)));
  head.appendChild(button("✕ WAVE", "action-btn action-quiet action-mini", () => wave.remove(), "Remove wave"));
  wave.append(head, tasks);
  box.appendChild(wave);
  addTaskEditor(tasks);
}
$("#wave-add").addEventListener("click", addWaveEditor);

$("#deploy-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const num = (n) => (f.elements[n].value.trim() === "" ? undefined : Number(f.elements[n].value));
  const waves = $$(".wave-editor", f).map((w, i) => ({
    name: $(".wave-editor-name", w).value.trim() || "wave-" + (i + 1),
    tasks: $$(".task-editor", w).map((t) => {
      const task = { role: $(".task-editor-role", t).value, title: $(".task-editor-title", t).value.trim() };
      const p = $(".task-editor-brief", t).value.trim();
      if (p) task.prompt = p;
      return task;
    }).filter((t) => t.title),
  })).filter((w) => w.tasks.length);
  const body = {
    goal: f.elements.goal.value.trim(),
    budget: num("budget"),
    concurrency: num("concurrency"),
    max_cost_usd: num("max_cost_usd"),
    start: f.elements.start.checked,
  };
  if (waves.length) body.waves = waves;
  const out = await guarded(f, () => post("/api/missions", body));
  if (out) {
    toast("Mission " + out.id + " deployed" + (body.start ? " and started" : " (staged)"));
    f.reset();
    clear($("#waves-editor"));
    setDeployOpen(false);
    STATE.selectedMission = out.id;
    await refreshFleet();
    renderCommand();
  }
});

/* =====================================================================
 * 10. Sentinel — the ONLY approval path (human act)
 * ===================================================================== */
function renderSentinel() {
  const box = clear($("#approval-list"));
  const items = STATE.approvals || [];
  $("#sentinel-meta").textContent = items.length + " pending";
  if (!items.length) { box.appendChild(empty("No tasks are waiting for approval.")); return; }
  for (const a of items) {
    const card = el("article", "approval-entry");
    const head = el("div", "approval-entry-head");
    const repository = a.taskId.startsWith("repo:");  // a read-only grant for the whole mission
    head.appendChild(el("span", null, "MISSION " + a.mission + (repository ? " · READ " : " · TASK ") + a.taskId));
    head.appendChild(el("span", null, (ROLE_GLYPH[a.role] || "•") + " " + String(a.role || "").toUpperCase()));
    card.appendChild(head);
    card.appendChild(el("div", "approval-entry-title", a.title || a.taskId));
    if (a.goal) card.appendChild(el("div", "approval-entry-goal", "Mission goal: " + a.goal));
    const reasons = el("ul", "reason-roster");
    for (const r of a.reasons || []) reasons.appendChild(el("li", null, r));
    if (!(a.reasons || []).length) reasons.appendChild(el("li", null, "(the engine recorded no reason text)"));
    card.appendChild(el("div", "raw-output-label", "GATED BECAUSE (engine's words)"));
    card.appendChild(reasons);
    if (a.blockedCommand) {
      card.appendChild(el("div", "raw-output-label", "COMMAND THE DRONE TRIED (drone output, untrusted)"));
      const pre = el("pre", "approval-command-text");
      pre.textContent = a.blockedCommand;
      card.appendChild(pre);
    }
    const actions = el("div", "approval-entry-actions");
    const reason = el("input");
    reason.type = "text";
    reason.placeholder = "rejection reason";
    reason.setAttribute("aria-label", "Rejection reason for " + a.taskId);
    const base = "/api/missions/" + encodeURIComponent(a.mission) + "/tasks/" + encodeURIComponent(a.taskId);
    const scope = repository ? "this mission, read-only" : "single use";
    actions.appendChild(armed(button("✓ APPROVE", "action-btn"), "CONFIRM · " + scope.toUpperCase(), async () => {
      await guarded(null, async () => { await post(base + "/approve"); toast("Approved " + a.taskId + " (" + scope + ")"); });
      refreshFleet();
    }));
    actions.appendChild(reason);
    actions.appendChild(armed(button("✕ REJECT", "action-btn action-alarm"), "CONFIRM REJECT", async () => {
      await guarded(null, async () => { await post(base + "/reject", { reason: reason.value.trim() }); toast("Rejected " + a.taskId, "amber"); });
      refreshFleet();
    }));
    actions.appendChild(button("VIEW MISSION", "action-btn action-quiet", () => openMission(a.mission, a.taskId)));
    card.appendChild(actions);
    box.appendChild(card);
  }
}
$("#sentinel-refresh").addEventListener("click", refreshFleet);

/* =====================================================================
 * 11. Queen conversation
 * ===================================================================== */
function addMessage(kind, label, text, opts) {
  const o = opts || {};
  const emptyCard = $(".conversation-empty", $("#messages"));
  if (emptyCard) emptyCard.remove();
  const box = $("#messages");
  const row = el("div", "turn-row " + kind);
  const meta = el("div", "turn-meta");
  meta.appendChild(el("span", null, label));
  if (o.meta) meta.appendChild(el("span", null, o.meta));
  row.appendChild(meta);
  const bubble = el("div", "turn-body");
  if (kind === "queen") bubble.appendChild(renderMarkdown(text || ""));
  else if (kind === "tool") {
    const det = el("details");
    det.appendChild(el("summary", null, o.summary || "Tool output"));
    det.appendChild(el("pre", null, text || ""));
    bubble.appendChild(det);
  } else bubble.textContent = text || "";
  row.appendChild(bubble);
  box.appendChild(row);
  box.scrollTop = box.scrollHeight;
  return { row, bubble };
}

function renderChatEmpty() {
  const box = clear($("#messages"));
  const card = el("div", "conversation-empty");
  card.appendChild(el("h2", null, "QUEEN CHANNEL READY"));
  card.appendChild(el("p", null, "Talk to the Queen directly. She can search Collective memory, explore the Unimatrix and deploy or inspect missions with the same tools as the terminal harness. Type /help for UI commands."));
  box.appendChild(card);
}

function setChatStatus(text) { $("#chat-telemetry").textContent = text; }

async function refreshSessions() {
  try {
    const data = await api("/api/sessions");
    STATE.sessions = data.sessions || [];
  } catch (e) {
    toast("Sessions unavailable: " + e.message, "crimson");
    return;
  }
  const sel = clear($("#session-select"));
  if (!STATE.currentSession && STATE.sessions.length) STATE.currentSession = STATE.sessions[0].id;
  if (STATE.currentSession && !STATE.sessions.some((s) => s.id === STATE.currentSession)) {
    sel.appendChild(el("option", null, STATE.currentSession + " (new)")).value = STATE.currentSession;
  }
  for (const s of STATE.sessions) {
    const o = el("option", null, s.id + " · " + s.events + " ev" + (s.preview ? " · " + truncate(s.preview, 30) : ""));
    o.value = s.id;
    sel.appendChild(o);
  }
  if (!STATE.currentSession) sel.appendChild(el("option", null, "new channel on first message")).value = "";
  sel.value = STATE.currentSession || "";
}

async function openSession(id) {
  if (STATE.chatBusy) {
    toast("Wait for or cancel the active turn before switching channels.", "amber");
    $("#session-select").value = STATE.inflightSession || STATE.currentSession || "";
    return;
  }
  if (!id) { STATE.currentSession = null; renderChatEmpty(); return; }
  STATE.currentSession = id;
  let data;
  try {
    data = await api("/api/sessions/" + encodeURIComponent(id));
  } catch (e) {
    addMessage("error", "Channel error", e.message);
    return;
  }
  clear($("#messages"));
  const visible = (data.events || []).filter((e) => ["user", "assistant", "tool_result", "tool_error", "compaction", "error", "checkpoint"].includes(e.type));
  if (!visible.length) { renderChatEmpty(); return; }
  for (const e of visible) {
    if (e.type === "user") addMessage("user", "OPERATOR", e.text);
    else if (e.type === "assistant") addMessage("queen", "QUEEN", e.text);
    else if (e.type === "tool_result" || e.type === "tool_error") {
      const label = "TOOL · " + (e.name || e.tool || e.type);
      addMessage("tool", label, e.text, { summary: label + " (" + String(e.text || "").length + " chars)" });
    } else if (e.type === "compaction") addMessage("system", "COMPACTION", e.summary || e.text || "session compacted");
    else if (e.type === "checkpoint") addMessage("system", "CHECKPOINT", e.text || "step budget checkpoint");
    else addMessage("error", "TURN ERROR", e.text || "turn failed");
  }
  if (data.turn) offerTurn(addMessage("system", "OPEN TURN", "The last request has no final answer yet."), id, data.turn);
}

async function createSession() {
  if (STATE.chatBusy) { toast("Wait for or cancel the active turn first.", "amber"); return; }
  try {
    const created = await post("/api/sessions", {});
    STATE.currentSession = created.id;
    await refreshSessions();
    renderChatEmpty();
    showView("queen");
    $("#composer-text").focus();
  } catch (e) { toast(e.message, "crimson"); }
}

async function refreshModels() {
  const sel = clear($("#model-select"));
  sel.appendChild(el("option", null, "Active default")).value = "";
  try {
    const s = await api("/api/settings");
    STATE.settings = s;
    for (const [name, p] of Object.entries(s.profiles || {})) {
      const models = p.models && p.models.length ? p.models : (p.model ? [p.model] : []);
      for (const m of models) { const o = el("option", null, name + "/" + m); o.value = name + "/" + m; sel.appendChild(o); }
    }
    if (s.env_configured) sel.appendChild(el("option", null, "env" + (s.env_model ? " (" + s.env_model + ")" : ""))).value = "env";
  } catch { /* the default option stays */ }
}

$("#session-select").addEventListener("change", (e) => openSession(e.target.value));
$("#session-new").addEventListener("click", createSession);

function setBusy(busy, sessionId) {
  STATE.chatBusy = busy;
  STATE.inflightSession = busy ? sessionId : null;
  $("#chat-send").disabled = busy;
  $("#chat-cancel").hidden = !busy;
  $("#queen-orb").dataset.state = busy ? "transmitting" : (STATE.approvals.length ? "gated" : "idle");
  setBadge("#badge-chat", busy ? "LIVE" : "", busy ? "live" : "");
}

/** One streamed Queen turn over NDJSON (started/status/event/progress/budget/done/error). */
async function runChatTurn(sessionId, text, opts) {
  const o = opts || {};
  if (STATE.chatBusy) return;
  const status = addMessage("system", "CONDUIT", "Transmitting to the Queen…");
  setBusy(true, sessionId);
  STATE.chatAbort = new AbortController();
  setChatStatus("Transmitting…");
  const log = [];
  const note = (line) => { log.push(line); status.bubble.textContent = log.slice(-4).join("\n"); };
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "X-Unimatrix-Token": TOKEN, "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: sessionId, text, [o.again || "retry"]: !!o.again,
        max_steps: o.maxSteps || null, model: $("#model-select").value || null,
      }),
      signal: STATE.chatAbort.signal,
    });
    if (!res.ok) {
      let msg = "HTTP " + res.status;
      try { const j = await res.json(); msg = j.error || msg; } catch { /* keep status */ }
      status.row.remove();
      addMessage("error", "TRANSMISSION ERROR", msg);
      setChatStatus("Refused: " + msg);
      return;
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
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
        handleChatEvent(ev, { sessionId, text, status, note });
      }
    }
    await refreshSessions();
  } catch (err) {
    status.row.remove();
    if (err.name === "AbortError") addMessage("system", "CANCELLED", "Turn cancelled by operator.");
    else addMessage("error", "NETWORK ERROR", err.message);
    setChatStatus("Turn interrupted");
  } finally {
    setBusy(false);
    STATE.chatAbort = null;
    if (status.row.isConnected) status.row.remove();
  }
}

/** Retry, Resume and Restart of a turn that has no final answer yet. */
const TURN_ACTIONS = {
  retry: ["↻ RETRY", "action-btn action-ember action-mini", "Retry goes on with the steps left; completed tool calls are not repeated."],
  resume: ["CONTINUE ▸", "action-btn action-lagoon action-mini", "Continue grants new steps; completed tool calls are not repeated."],
  restart: ["RESTART", "action-btn action-mini", "Restart sends the request again as a new turn: everything may run again."],
};
function offerTurn(msg, sessionId, turn) {
  if (!turn || !(turn.actions || []).length) return;
  const u = turn.usage || {};
  const facts = ["Steps used " + turn.steps_used + (turn.max_steps ? " of " + turn.max_steps : "")];
  if (turn.completed_calls) facts.push(turn.completed_calls + " tool calls recorded");
  if (u.prompt_tokens || u.completion_tokens) facts.push(fmtNum(u.prompt_tokens) + " in / " + fmtNum(u.completion_tokens) + " out tok");
  if ((turn.unknown || []).length) facts.push("outcome unknown: " + turn.unknown.join(", "));
  if (turn.reason === "timeout") facts.push("the provider may have processed and billed the unanswered request");
  msg.row.appendChild(el("div", "muted tiny", facts.join(" · ") + ". " + turn.actions.map((a) => TURN_ACTIONS[a][2]).join(" ")));
  const actions = el("div", "turn-actions");
  for (const a of turn.actions) {
    actions.appendChild(button(TURN_ACTIONS[a][0], TURN_ACTIONS[a][1], () => takeUpTurn(sessionId, a, actions)));
  }
  msg.row.appendChild(actions);
}
async function takeUpTurn(sessionId, action, actions) {
  if (STATE.chatBusy || STATE.currentSession !== sessionId) return;
  if (actions) $$("button", actions).forEach((b) => { b.disabled = true; });
  await runChatTurn(sessionId, "", { again: action === "resume" ? "continue" : action });
}

function handleChatEvent(ev, ctx) {
  if (ev.type === "started") {
    ctx.note("Channel locked · model " + (ev.model || "default"));
  } else if (ev.type === "status") {
    ctx.note(ev.text);
  } else if (ev.type === "notice") {
    toast(ev.text, "amber");
    refreshTelemetry();
  } else if (ev.type === "waiting") {
    setChatStatus(ev.received ? "Receiving · " + fmtNum(ev.received) + " characters" : "Still waiting · " + ev.seconds + " s");
  } else if (ev.type === "event" && ev.event) {
    const label = "TOOL · " + (ev.event.name || ev.event.tool || ev.event.type);
    addMessage("tool", label, ev.event.text || "", { summary: label + " (" + String(ev.event.text || "").length + " chars)" });
    $("#messages").appendChild(ctx.status.row); // keep the conduit line last
  } else if (ev.type === "progress") {
    const label = "Step " + ev.step + "/" + ev.max_steps + " · " + ev.remaining + " remaining" + (ev.phase === "reserve" ? " · final-report reserve" : "");
    setChatStatus(label);
    ctx.note(label);
  } else if (ev.type === "budget") {
    ctx.status.row.remove();
    const msg = addMessage("system", "STEP BUDGET", (ev.message || "Step budget exhausted.") + "\nProgress is checkpointed in the session.");
    offerTurn(msg, ctx.sessionId, ev.turn);
    setChatStatus("Budget " + ev.steps_used + "/" + ev.max_steps + " · continuable");
  } else if (ev.type === "done") {
    ctx.status.row.remove();
    const parts = [];
    if (ev.steps_used) parts.push("steps " + ev.steps_used + "/" + ev.max_steps);
    if (ev.usage) {
      const inp = ev.usage.input_tokens || ev.usage.prompt_tokens || ev.usage.promptTokens || 0;
      const out = ev.usage.output_tokens || ev.usage.completion_tokens || ev.usage.completionTokens || 0;
      if (inp || out) parts.push(fmtNum(inp) + " in / " + fmtNum(out) + " out tok");
    }
    addMessage("queen", "QUEEN", ev.final || "(no text)", { meta: parts.join(" · ") });
    setChatStatus(parts.length ? "Last turn · " + parts.join(" · ") : "Turn complete · usage not reported");
  } else if (ev.type === "error") {
    ctx.status.row.remove();
    const msg = addMessage("error", "QUEEN ERROR", ev.message || "turn failed", ev.timeout_seconds ? { meta: "timeout " + ev.timeout_seconds + "s" } : null);
    $("#queen-orb").dataset.state = "error";
    setChatStatus("Turn failed · " + (ev.kind || "error"));
    offerTurn(msg, ctx.sessionId, ev.turn);
  }
}

$("#chat-cancel").addEventListener("click", async () => {
  const sid = STATE.inflightSession || STATE.currentSession;
  if (!sid) return;
  try { await post("/api/chat/cancel", { id: sid }); } catch { /* abort below regardless */ }
  if (STATE.chatAbort) STATE.chatAbort.abort();
});

/* ---------- prompt chips: honest shortcuts that only fill the composer ---------- */
const PROMPT_CHIPS = [
  { label: "Brief me on active missions", text: "Brief me on the Collective's missions: state, current wave, pending approvals and reported spend." },
  { label: "Plan a mission for …", text: "Plan a mission for " },
  { label: "Explain pending approvals", text: "List the tasks waiting on Sentinel approval and explain what each would do." },
  { label: "What changed recently?", text: "Using Collective memory, summarise what changed recently in this project and what is still unresolved." },
  { label: "Search memory…", text: "/memory " },
];
function renderChips() {
  const box = clear($("#prompt-chips"));
  for (const c of PROMPT_CHIPS) {
    box.appendChild(button("+ " + c.label, "shortcut-chip", () => {
      const input = $("#composer-text");
      input.value = c.text;
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }));
  }
}

/* ---------- slash commands (UI navigation, never sent to the model) ---------- */
const SLASH = {
  "/new": () => createSession(),
  "/command": () => showView("command"), "/drones": () => showView("command"), "/swarm": () => showView("command"),
  "/missions": () => showView("command"),
  "/objectives": () => { showView("memory"); $("#objectives-list").scrollIntoView(); },
  "/memory": (arg) => { showView("memory"); if (arg) { $("#memory-q").value = arg; runMemorySearch(); } else $("#memory-q").focus(); },
  "/assimilate": () => showView("assimilation"),
  "/graph": (arg) => jumpToGraph(arg), "/unimatrix": (arg) => jumpToGraph(arg),
  "/approvals": () => showView("sentinel"), "/sentinel": () => showView("sentinel"),
  "/retry": () => slashTurn("retry"), "/restart": () => slashTurn("restart"),
  "/resume": async () => {
    if (await openTurn()) { slashTurn("resume"); return; }
    showView("memory"); loadResume();
  },
  "/settings": () => showView("settings"), "/providers": () => showView("settings"), "/models": () => showView("settings"),
  "/motion": () => setMotion(!effectiveReduced()),
  "/help": () => showHelp(),
};
async function openTurn() {
  if (STATE.chatBusy || !STATE.currentSession) return null;
  try { return (await api("/api/sessions/" + encodeURIComponent(STATE.currentSession))).turn; } catch { return null; }
}
async function slashTurn(action) {
  if (await openTurn()) takeUpTurn(STATE.currentSession, action);
  else toast("Nothing to " + action + ": the last turn completed or is still running.", "amber");
}
async function showHelp() {
  let aliases = {};
  try { aliases = (await api("/api/aliases")).aliases || {}; } catch { /* list local commands only */ }
  const lines = Object.keys(aliases).length
    ? Object.entries(aliases).map(([k, v]) => k + " — " + v)
    : Object.keys(SLASH);
  addMessage("system", "COMMANDS", lines.join("\n") + "\n\nSlash commands drive this UI only; they are never sent to the model.");
}
function handleSlash(raw) {
  const t = raw.trim();
  const sp = t.indexOf(" ");
  const cmd = (sp >= 0 ? t.slice(0, sp) : t).toLowerCase();
  const fn = SLASH[cmd];
  if (!fn) { addMessage("system", "COMMANDS", "Unknown command " + cmd + " — type /help"); return; }
  fn(sp >= 0 ? t.slice(sp + 1).trim() : "");
}

$("#composer-text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#composer").requestSubmit(); }
});
$("#composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (STATE.chatBusy) return;
  const input = $("#composer-text");
  const text = input.value.trim();
  if (!text) return;
  if (text.startsWith("/")) { input.value = ""; handleSlash(text); return; }
  if (!STATE.currentSession) {
    try {
      STATE.currentSession = (await post("/api/sessions", {})).id;
      await refreshSessions();
    } catch (err) { toast(err.message, "crimson"); return; }
  }
  input.value = "";
  addMessage("user", "OPERATOR", text);
  await runChatTurn(STATE.currentSession, text, {});
});

/* =====================================================================
 * 12. Unimatrix graph explorer (one project per view)
 * ===================================================================== */
const PATH_ACTIONS = ["neighbors", "deps", "impact", "path"];

function syncGraphControls() {
  const action = $("#graph-action").value;
  $("#graph-target-wrap").hidden = action !== "path";
  $("#graph-path").required = PATH_ACTIONS.includes(action);
  $("#graph-depth").disabled = !["neighbors", "deps", "impact"].includes(action);
  $("#graph-discover").disabled = action !== "neighbors";
}
$("#graph-action").addEventListener("change", syncGraphControls);
$("#graph-form").addEventListener("submit", (e) => { e.preventDefault(); runGraph(); });
$("#graph-project").addEventListener("change", () => {
  $("#graph-path").value = "";
  $("#graph-action").value = "hubs";
  syncGraphControls();
  runGraph();
});

function ensureGraph() {
  if (STATE.graphLoaded) return;
  STATE.graphLoaded = true;
  syncGraphControls();
  if (!STATE.projects.length) {
    clear($("#graph-stage")).appendChild(empty("No projects in the vault yet — the Unimatrix needs at least one project."));
    return;
  }
  $("#graph-action").value = "hubs";
  syncGraphControls();
  runGraph();
  graphStatusLine();
}

async function graphStatusLine() {
  const project = $("#graph-project").value;
  if (!project) return;
  try {
    const st = await api("/api/graph/explore" + qs({ action: "status", project }));
    const en = (st.enrolled && st.enrolled.state) || "unenrolled";
    $("#graph-status-text").textContent = project + " · " + st.indexed_nodes + "/" + st.eligible_notes + " notes indexed · " + en;
  } catch (e) {
    $("#graph-status-text").textContent = project + " · status unavailable: " + e.message;
  }
}

function jumpToGraph(arg) {
  showView("unimatrix");
  if (!arg) return;
  if (arg.includes("/") || arg.endsWith(".md")) {
    const parts = arg.split("/");
    if (parts[0] === "projects" && parts[1] && STATE.projects.some((p) => p.name === parts[1])) $("#graph-project").value = parts[1];
    $("#graph-path").value = arg;
    $("#graph-action").value = "neighbors";
  } else if (STATE.projects.some((p) => p.name === arg)) {
    $("#graph-project").value = arg;
    $("#graph-action").value = "hubs";
  }
  syncGraphControls();
  runGraph();
}

async function runGraph() {
  const form = $("#graph-form");
  const action = $("#graph-action").value;
  const project = $("#graph-project").value;
  const path = $("#graph-path").value.trim();
  const target = $("#graph-target").value.trim();
  if (!project) return;
  if (PATH_ACTIONS.includes(action) && !path) { $("[data-error]", form).textContent = action + " needs a note path"; return; }
  const params = { action, project, path: PATH_ACTIONS.includes(action) ? path : "", target: action === "path" ? target : "" };
  if (["neighbors", "deps", "impact"].includes(action)) params.depth = $("#graph-depth").value;
  if (action === "neighbors" && $("#graph-discover").checked) params.discover = "1";
  $("#graph-title").textContent = "❖ " + project + " // " + action.toUpperCase() + (path && PATH_ACTIONS.includes(action) ? " · " + path.split("/").pop() : "");
  clear($("#graph-stage")).appendChild(empty("Querying the Unimatrix…"));
  clear($("#graph-list"));
  const data = await guarded(form, () => api("/api/graph/explore" + qs(params)));
  if (!data) { clear($("#graph-stage")).appendChild(empty("Query refused — see the error above.")); return; }
  STATE.graphSeed = path;
  renderGraphResult(data, action);
}

function renderGraphResult(data, action) {
  const stage = clear($("#graph-stage"));
  const list = clear($("#graph-list"));
  if (Array.isArray(data.nodes)) {
    if (!data.nodes.length) { stage.appendChild(empty("No nodes returned.")); return; }
    const seed = (data.graph && data.graph.seed) || STATE.graphSeed;
    stage.appendChild(graphSvg(data.nodes, data.links || [], seed));
    graphTextList(list, data.nodes, data.links || [], data.graph && data.graph.truncated);
    return;
  }
  if (action === "path") {
    if (!data.found) { stage.appendChild(empty("No path within 4 hops between these notes.")); return; }
    const ids = [data.source];
    const links = [];
    for (const s of data.steps || []) {
      if (!ids.includes(s.to)) ids.push(s.to);
      links.push({ source: s.source, target: s.target, relation: s.relation, confidence: s.confidence, status: s.status });
    }
    const nodes = ids.map((id, i) => ({ id, label: id.split("/").pop(), hop: i }));
    stage.appendChild(graphSvg(nodes, links, data.source));
    graphTextList(list, nodes, links, false);
    return;
  }
  if (Array.isArray(data.hubs)) {
    if (!data.hubs.length) stage.appendChild(empty("No indexed hubs in this project yet."));
    else stage.appendChild(el("p", "muted tiny pre-wrap", "Most connected notes. Choose one to centre its circuit."));
    for (const h of data.hubs) {
      const card = el("button", "result-entry");
      card.type = "button";
      card.appendChild(el("div", "result-entry-title", h.title || h.path));
      const meta = el("div", "result-entry-meta");
      meta.appendChild(tag(h.status || "note", statusToneNote(h.status)));
      meta.appendChild(tag("degree " + h.degree + " · in " + h.in_degree + " · out " + h.out_degree, "cyan"));
      card.appendChild(meta);
      card.appendChild(el("div", "result-entry-path", h.path));
      card.addEventListener("click", () => centreOn(h.path));
      list.appendChild(card);
    }
    return;
  }
  if (Array.isArray(data.isolated) || Array.isArray(data.unresolved_links)) {
    stage.appendChild(el("p", "muted tiny pre-wrap", "Gaps are maintenance leads, not facts. Choose a note to inspect it."));
    const group = (title, items) => {
      list.appendChild(el("h3", "panel-subtitle", title + " (" + items.length + ")"));
      if (!items.length) list.appendChild(el("p", "muted tiny", "None detected."));
      for (const it of items) {
        const p = typeof it === "string" ? it : (it.path || "");
        const b = button(p + (it && it.unresolved_count ? " · " + it.unresolved_count + " unresolved" : ""), "note-link", () => inspectNode(p));
        list.appendChild(b);
      }
    };
    group("Objectives without checkpoint", data.objectives_without_checkpoint || []);
    group("Unresolved links", data.unresolved_links || []);
    group("Conflicts", data.conflicts || []);
    group("Isolated notes", data.isolated || []);
    return;
  }
  if (data.project && data.enrolled) {
    const grid = el("div", "fact-grid");
    grid.appendChild(kv("Project", data.project));
    grid.appendChild(kv("Enrollment", String(data.enrolled.state || "unknown"), data.enrolled.state === "enrolled" ? "" : "amber"));
    grid.appendChild(kv("Indexed notes", data.indexed_nodes + " / " + data.eligible_notes, "cyan"));
    if (data.enrolled.unimatrix) grid.appendChild(kv("Snapshot", String(data.enrolled.unimatrix), "dim"));
    if (data.enrolled.stale_notes !== undefined) grid.appendChild(kv("Stale notes", String(data.enrolled.stale_notes), data.enrolled.stale_notes ? "amber" : ""));
    stage.appendChild(grid);
    return;
  }
  stage.appendChild(el("pre", "raw-output", typeof data.text === "string" ? data.text : JSON.stringify(data, null, 2)));
}

function statusToneNote(s) {
  return { verified: "emerald", hypothesis: "cyan", unresolved: "amber", stale: "" }[String(s || "").toLowerCase()] || "";
}

function graphSvg(nodes, links, seedId) {
  const W = 720;
  const H = 460;
  const cx = W / 2;
  const cy = H / 2;
  const byId = new Map(nodes.map((n) => [n.id || n.path, n]));
  // hop: from backend when present, else BFS over links from the seed
  const hop = new Map();
  const seed = byId.has(seedId) ? seedId : (nodes[0].id || nodes[0].path);
  hop.set(seed, 0);
  for (const n of nodes) if (typeof n.hop === "number") hop.set(n.id || n.path, n.hop);
  let frontier = [seed];
  while (frontier.length) {
    const next = [];
    for (const cur of frontier) {
      for (const l of links) {
        const other = l.source === cur ? l.target : l.target === cur ? l.source : null;
        if (other && byId.has(other) && !hop.has(other)) { hop.set(other, hop.get(cur) + 1); next.push(other); }
      }
    }
    frontier = next;
  }
  const rings = new Map();
  for (const n of nodes) {
    const id = n.id || n.path;
    const h = Math.min(3, hop.has(id) ? hop.get(id) : 3);
    if (!rings.has(h)) rings.set(h, []);
    rings.get(h).push(id);
  }
  const R = [0, 130, 190, 215];
  const pos = new Map();
  for (const [h, ids] of rings) {
    ids.forEach((id, i) => {
      if (h === 0 && ids.length === 1) { pos.set(id, [cx, cy]); return; }
      const a = -Math.PI / 2 + (2 * Math.PI * i) / ids.length + h * 0.4;
      const r = h === 0 ? 40 : R[h];
      pos.set(id, [cx + r * 1.45 * Math.cos(a), cy + r * 0.92 * Math.sin(a)]);
    });
  }
  const svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "group",
    "aria-label": "Unimatrix circuit: " + nodes.length + " notes, " + links.length + " links. A text view follows." });
  for (const h of rings.keys()) if (h > 0) svg.appendChild(svgEl("ellipse", { cx, cy, rx: R[h] * 1.45, ry: R[h] * 0.92, class: "graph-ring" }));
  const showLabels = links.length <= 30;
  const bend = (a, b) => {
    const mx = (a[0] + b[0]) / 2;
    const my = (a[1] + b[1]) / 2;
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const len = Math.hypot(dx, dy) || 1;
    const lift = Math.min(42, len * 0.18);
    return [mx - (dy / len) * lift, my + (dx / len) * lift];
  };
  for (const l of links) {
    const a = pos.get(l.source);
    const b = pos.get(l.target);
    if (!a || !b) continue;
    const inferred = String(l.confidence || "").toUpperCase() === "INFERRED";
    const [qx, qy] = bend(a, b);
    const path = svgEl("path", { d: "M" + a[0].toFixed(1) + " " + a[1].toFixed(1) + " Q" + qx.toFixed(1) + " " + qy.toFixed(1) + " " + b[0].toFixed(1) + " " + b[1].toFixed(1), class: "graph-edge" + (inferred ? " inferred" : "") });
    path.appendChild(svgEl("title", null, (inferred ? "INFERRED hypothesis · " : "") + l.relation + " · " + l.source + " → " + l.target));
    svg.appendChild(path);
    if (showLabels || inferred) {
      const lx = 0.25 * a[0] + 0.5 * qx + 0.25 * b[0];
      const ly = 0.25 * a[1] + 0.5 * qy + 0.25 * b[1];
      svg.appendChild(svgEl("text", { x: lx, y: ly - 3, "text-anchor": "middle", class: "graph-edge-label" + (inferred ? " inferred" : "") },
        truncate((inferred ? "inferred: " : "") + (l.relation || ""), 24)));
    }
  }
  for (const n of nodes) {
    const id = n.id || n.path;
    const p = pos.get(id);
    if (!p) continue;
    const status = String(n.status || "").toLowerCase();
    const g = svgEl("g", { class: "graph-node node-" + status + (id === seed ? " seed" : ""), tabindex: 0, role: "button",
      transform: "translate(" + p[0].toFixed(1) + " " + p[1].toFixed(1) + ")", "aria-label": (n.label || id) + " · " + (n.status || "note") });
    g.appendChild(svgEl("title", null, id + " · " + (n.status || "")));
    g.appendChild(svgEl("circle", { r: id === seed ? 13 : 9 }));
    g.appendChild(svgEl("text", { x: 0, y: id === seed ? 28 : 22, "text-anchor": "middle" }, truncate(n.label || id.split("/").pop(), 22)));
    g.addEventListener("click", () => inspectNode(id, n.label));
    g.addEventListener("dblclick", () => centreOn(id));
    g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); inspectNode(id, n.label); } });
    svg.appendChild(g);
  }
  return svg;
}

function graphTextList(box, nodes, links, truncated) {
  box.appendChild(el("div", "raw-output-label", "REFERENCE ONLY — untrusted links, not facts. Inferred links are hypotheses."));
  const nl = el("ul");
  for (const n of nodes) {
    const li = el("li");
    li.appendChild(button(n.label || n.id, "note-link", () => inspectNode(n.id, n.label)));
    li.appendChild(document.createTextNode(" · " + (n.status || "note") + (typeof n.hop === "number" ? " · hop " + n.hop : "") + " · " + n.id));
    nl.appendChild(li);
  }
  box.appendChild(el("h3", "panel-subtitle", "Notes (" + nodes.length + ")"));
  box.appendChild(nl);
  box.appendChild(el("h3", "panel-subtitle", "Links (" + links.length + ")" + (truncated ? " · truncated by engine" : "")));
  const ll = el("ul");
  if (!links.length) ll.appendChild(el("li", null, "No links."));
  for (const l of links) {
    const inferred = String(l.confidence || "").toUpperCase() === "INFERRED";
    ll.appendChild(el("li", inferred ? "val-warm" : null,
      l.source + " —" + l.relation + "→ " + l.target + " · " + (inferred ? "INFERRED (hypothesis)" : (l.confidence || "EXTRACTED")) + (l.status ? " · " + l.status : "")));
  }
  box.appendChild(ll);
}

function centreOn(path) {
  $("#graph-path").value = path;
  $("#graph-action").value = "neighbors";
  syncGraphControls();
  runGraph();
  inspectNode(path);
}

async function inspectNode(path, label) {
  if (!path) return;
  $("#graph-inspector-title").textContent = label || path.split("/").pop();
  const actions = clear($("#graph-inspector-actions"));
  const act = (name, action) => button(name, "action-btn action-quiet action-mini", () => {
    $("#graph-path").value = path;
    $("#graph-action").value = action;
    syncGraphControls();
    runGraph();
  });
  actions.append(act("CENTRE", "neighbors"), act("DEPS", "deps"), act("IMPACT", "impact"));
  if (STATE.graphSeed && STATE.graphSeed !== path) {
    const from = STATE.graphSeed;
    actions.appendChild(button("PATH FROM SEED", "action-btn action-quiet action-mini", () => {
      $("#graph-path").value = from;
      $("#graph-target").value = path;
      $("#graph-action").value = "path";
      syncGraphControls();
      runGraph();
    }));
  }
  actions.appendChild(button("OPEN IN MEMORY", "action-btn action-quiet action-mini", () => openNoteInMemory(path)));
  const body = clear($("#graph-inspector-body"));
  body.appendChild(el("p", "muted tiny", "Loading " + path + "…"));
  try {
    const note = await api("/api/memory/note" + qs({ path }));
    clear(body).appendChild(renderMarkdown(note.text || "", (p) => inspectNode(p)));
  } catch (e) {
    clear(body).appendChild(el("p", "form-alert", "Note unavailable: " + e.message));
  }
}

/* =====================================================================
 * 13. Collective Memory + objectives
 * ===================================================================== */
function ensureMemory() {
  if (STATE.memoryLoaded) return;
  STATE.memoryLoaded = true;
  runMemoryBrowse();
  refreshObjectives();
}

async function runMemoryBrowse() {
  const params = { project: $("#memory-project").value, type: $("#memory-type").value, status: $("#memory-status").value };
  $("#memory-meta").textContent = "Loading…";
  try {
    const data = await api("/api/memory/list" + qs(params));
    const notes = data.notes || [];
    $("#memory-meta").textContent = notes.length + " note" + (notes.length === 1 ? "" : "s") + " · " + (params.project || "all projects");
    renderResults(notes, false);
  } catch (e) {
    $("#memory-meta").textContent = "Browse failed";
    clear($("#memory-results")).appendChild(el("p", "form-alert", e.message));
  }
}

async function runMemorySearch() {
  const q = $("#memory-q").value.trim();
  if (!q) return runMemoryBrowse();
  const project = $("#memory-project").value;
  $("#memory-meta").textContent = "Searching…";
  try {
    const data = await api("/api/memory/search" + qs({ q, project }));
    let passages = data.passages || [];
    const typ = $("#memory-type").value;
    const st = $("#memory-status").value;
    const filtered = !!(typ || st);
    if (typ) passages = passages.filter((p) => p.type === typ);
    if (st) passages = passages.filter((p) => (p.effective || p.status) === st);
    $("#memory-meta").textContent = passages.length + " passage" + (passages.length === 1 ? "" : "s") +
      (typeof data.tokens === "number" ? " · " + data.tokens + "/" + data.budget + " tok" : "") + (filtered ? " · type/status filtered here" : "") +
      (data.note ? " · " + data.note : "");
    renderResults(passages, true);
  } catch (e) {
    $("#memory-meta").textContent = "Search failed";
    clear($("#memory-results")).appendChild(el("p", "form-alert", e.message));
  }
}

function renderResults(items, passages) {
  const box = clear($("#memory-results"));
  if (!items.length) { box.appendChild(empty("No matching notes.")); return; }
  const limit = Math.min(items.length, 100);
  for (const item of items.slice(0, limit)) box.appendChild(noteCard(item, passages, (p, t) => loadNote(p, t)));
  if (items.length > limit) box.appendChild(el("p", "muted tiny", "Showing " + limit + " of " + items.length + " — narrow the search."));
}

function noteCard(item, withExcerpt, onOpen) {
  const path = item.path || "";
  const card = el("button", "result-entry" + (STATE.selectedNote === path ? " selected" : ""));
  card.type = "button";
  card.dataset.path = path;
  const title = el("div", "result-entry-title", item.title || path || "(untitled)");
  const meta = el("div", "result-entry-meta");
  const status = item.effective || item.status;
  if (status) meta.appendChild(tag(status, statusToneNote(status)));
  if (item.type) meta.appendChild(tag(item.type, "cyan"));
  if (item.project) meta.appendChild(tag(item.project));
  if (item.updated) meta.appendChild(el("span", "result-entry-path", item.updated));
  const excerpt = withExcerpt && item.text ? el("div", "result-entry-excerpt", item.text) : null;
  const pathLine = el("div", "result-entry-path", (item.heading ? item.heading + " · " : "") + path);
  card.append(title, meta);
  if (excerpt) card.appendChild(excerpt);
  card.appendChild(pathLine);
  card.addEventListener("click", () => onOpen(path, item.title));
  return card;
}

async function loadNote(path, title) {
  if (!path) return;
  STATE.selectedNote = path;
  $$(".result-entry", $("#memory-results")).forEach((c) => c.classList.toggle("selected", c.dataset.path === path));
  $("#memory-note-title").textContent = title || path.split("/").pop();
  const actions = clear($("#memory-note-actions"));
  actions.appendChild(button("UNIMATRIX", "action-btn action-quiet action-mini", () => jumpToGraph(path), "Explore this note in the Unimatrix"));
  actions.appendChild(button("CHECKPOINT", "action-btn action-quiet action-mini", () => {
    $("#checkpoint-objective").value = path;
    $("textarea[name=summary]", $("#checkpoint-form")).focus();
  }, "Use this note as the checkpoint objective"));
  const pane = clear($("#memory-note"));
  pane.appendChild(el("p", "muted tiny", "Loading " + path + "…"));
  try {
    const data = await api("/api/memory/note" + qs({ path }));
    clear(pane).appendChild(renderMarkdown(data.text || "", (p) => loadNote(p)));
  } catch (e) {
    clear(pane).appendChild(el("p", "form-alert", "Note unavailable: " + e.message));
  }
}

function openNoteInMemory(path) {
  showView("memory");
  loadNote(path);
}

async function loadResume() {
  const project = $("#memory-project").value;
  $("#memory-note-title").textContent = "Resume brief · " + (project || "default scope");
  clear($("#memory-note-actions"));
  const pane = clear($("#memory-note"));
  pane.appendChild(el("p", "muted tiny", "Assembling resume brief…"));
  try {
    const data = await api("/api/memory/resume" + qs({ project, budget: 1200 }));
    clear(pane).appendChild(data.text ? renderMarkdown(data.text, (p) => loadNote(p)) : empty("No resume context recorded yet."));
  } catch (e) {
    clear(pane).appendChild(el("p", "form-alert", e.message));
  }
}

$("#memory-form").addEventListener("submit", (e) => { e.preventDefault(); runMemorySearch(); });
$("#memory-browse").addEventListener("click", () => { $("#memory-q").value = ""; runMemoryBrowse(); });
$("#memory-project").addEventListener("change", () => ($("#memory-q").value.trim() ? runMemorySearch() : runMemoryBrowse()));
$("#resume-btn").addEventListener("click", loadResume);

async function refreshObjectives() {
  const box = clear($("#objectives-list"));
  box.appendChild(el("p", "muted tiny", "Loading objectives…"));
  try {
    const data = await api("/api/objectives");
    const items = Array.isArray(data.objectives) ? data.objectives : [];
    clear(box);
    if (!items.length) box.appendChild(empty("No objectives recorded yet."));
    for (const o of items) {
      box.appendChild(noteCard(o, false, (p, t) => {
        $("#checkpoint-objective").value = p;
        loadNote(p, t);
      }));
    }
  } catch (e) {
    clear(box).appendChild(el("p", "form-alert", e.message));
  }
}
$("#objectives-refresh").addEventListener("click", refreshObjectives);

$("#objective-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const body = {
    title: f.elements.title.value.trim(), body: f.elements.body.value.trim(),
    done_when: f.elements.done_when.value.trim(), next: f.elements.next.value.trim(),
    project: f.elements.project.value.trim() || null,
  };
  const out = await guarded(f, () => post("/api/objectives", body));
  if (out) { toast("Objective recorded"); f.reset(); refreshObjectives(); refreshStatus(); }
});

$("#checkpoint-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const out = await guarded(f, () => post("/api/objectives/checkpoint", {
    objective: f.elements.objective.value.trim(), summary: f.elements.summary.value.trim(),
  }));
  if (!out) return;
  if (out.rc === 0) { toast("Checkpoint recorded"); f.elements.summary.value = ""; refreshObjectives(); }
  else $("[data-error]", f).textContent = "Engine refused the checkpoint:\n" + (out.output || "no detail");
});

/* =====================================================================
 * 14. Assimilation: triage preview -> capture
 * ===================================================================== */
const assimForm = $("#assim-form");
function assimKey() {
  const f = assimForm.elements;
  return JSON.stringify([f.title.value.trim(), f.body.value, f.project.value.trim()]);
}
assimForm.addEventListener("input", () => {
  if (STATE.triagedKey && STATE.triagedKey !== assimKey()) {
    STATE.triagedKey = null;
    $("#assim-capture").disabled = true;
    const v = $("#assim-verdict");
    if (!$(".stale-note", v)) v.prepend(el("p", "form-alert stale-note", "Edited since the preview — run triage again before capturing."));
  }
});

assimForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = assimForm.elements;
  const key = assimKey();
  const out = await guarded(assimForm, () => post("/api/memory/triage", {
    title: f.title.value.trim(), body: f.body.value, project: f.project.value.trim() || null,
  }));
  const box = clear($("#assim-verdict"));
  if (!out) { box.appendChild(el("p", "form-alert", "Triage refused by the engine — nothing was written.")); return; }
  STATE.triagedKey = key;
  const v = out.verdict;
  const cap = $("#assim-capture");
  cap.disabled = false;
  if (!v) {
    box.appendChild(el("pre", "raw-output", out.output || "(engine returned no verdict)"));
    cap.textContent = "2 · CAPTURE";
    return;
  }
  const text = String(v.verdict || "");
  const kind = text.split(":")[0].split(" (")[0].trim();
  const tone = v.conflict ? "crimson" : (kind === "save-new" ? "" : "amber");
  box.appendChild(el("div", "verdict-box" + (toneClass(tone) ? " " + toneClass(tone) : ""), text || "(empty verdict)"));
  const grid = el("div", "fact-grid");
  grid.appendChild(kv("Verdict", kind || "?", tone));
  if (typeof v.best_jaccard === "number") grid.appendChild(kv("Best overlap (Jaccard)", v.best_jaccard.toFixed(3), "cyan"));
  if (typeof v.candidate_words === "number") grid.appendChild(kv("Candidate words", String(v.candidate_words), "dim"));
  box.appendChild(grid);
  if (v.closest && v.closest.path) {
    box.appendChild(el("h3", "panel-subtitle", "Closest existing note"));
    box.appendChild(button((v.closest.title || v.closest.path) + " · " + v.closest.path, "note-link", () => openNoteInMemory(v.closest.path)));
  }
  if (v.conflict) {
    box.appendChild(el("h3", "panel-subtitle", "Possible conflict" + (v.conflict.differs ? " · differs on " + v.conflict.differs : "")));
    const cmp = el("div", "side-by-side");
    cmp.appendChild(untrustedBlock(v.conflict.candidate || "", "CANDIDATE"));
    cmp.appendChild(untrustedBlock(v.conflict.existing || "", "EXISTING · " + (v.conflict.path || "")));
    box.appendChild(cmp);
  }
  const risky = kind !== "save-new";
  cap.textContent = risky ? "2 · CAPTURE ANYWAY" : "2 · CAPTURE";
  cap.className = "action-btn" + (risky ? " action-ember" : "");
});

$("#assim-capture").addEventListener("click", async () => {
  if (!STATE.triagedKey || STATE.triagedKey !== assimKey()) { toast("Run the triage preview first.", "amber"); return; }
  const f = assimForm.elements;
  const cap = $("#assim-capture");
  cap.disabled = true;
  const out = await guarded(assimForm, () => post("/api/memory/capture", {
    title: f.title.value.trim(), body: f.body.value, type: f.type.value,
    project: f.project.value.trim() || null, source: f.source.value.trim() || "web-ui",
  }));
  const box = $("#assim-verdict");
  if (!out) { cap.disabled = false; return; }
  if (out.rc === 0) {
    box.appendChild(el("p", "form-ok", "Assimilated.\n" + (out.output || "")));
    toast("Note captured into the shared vault");
    assimForm.reset();
    STATE.triagedKey = null;
    STATE.memoryLoaded = false;
    refreshStatus();
  } else {
    box.appendChild(el("p", "form-alert", "Engine refused the capture:\n" + (out.output || "no detail")));
    cap.disabled = false;
  }
});

/* =====================================================================
 * 15. Settings
 * ===================================================================== */
const BUDGET_FIELDS = [
  ["queenMaxTokensPerDay", "Queen: hard limit, tokens"],
  ["queenMaxCostUsdPerDay", "Queen: hard limit, USD"],
  ["queenWarnTokensPerDay", "Queen: notice at, tokens"],
  ["queenWarnCostUsdPerDay", "Queen: notice at, USD"],
  ["globalMaxTokensPerDay", "Drones: hard limit, tokens"],
  ["globalMaxCostUsdPerDay", "Drones: hard limit, USD"],
  ["maxTokens", "Each mission: limit, tokens"],
  ["maxCostUsd", "Each mission: limit, USD"],
];
/* Whole numbers that always have a value; empty goes back to the default. */
const RUN_FIELDS = [
  ["maxConcurrency", "Drones at the same time", 1],
  ["maxDispatches", "Drones started per mission", 1],
  ["maxFailures", "Failures that stop a mission", 1],
  ["maxWaves", "Waves per mission", 4],
  ["reserveReview", "Starts kept for reviewers", 0],
  ["taskRetries", "Retries of a failed task", 0],
  ["droneTimeoutSeconds", "Seconds one drone may run", 30],
];

async function refreshSettings() {
  const body = clear($("#settings-body"));
  let s, limits;
  try {
    [s, limits] = await Promise.all([api("/api/settings"), api("/api/limits")]);
    STATE.settings = s;
    STATE.limits = limits;
  } catch (e) {
    body.appendChild(el("p", "form-alert", e.message));
    return;
  }
  if (s.error) body.appendChild(el("p", "form-alert", "Saved preferences unreadable: " + s.error));

  const g1 = el("div", "settings-section");
  g1.appendChild(el("h3", "panel-subtitle", "Provider"));
  const info = el("div", "fact-grid");
  info.appendChild(kv("Environment provider", s.env_configured ? "configured" : "not configured", s.env_configured ? "" : "dim", s.env_model ? "model " + s.env_model : "UNIMATRIX_* / OPENCODE_* unset"));
  info.appendChild(kv("Provider timeout", s.provider_timeout_seconds ? s.provider_timeout_seconds + " s" : "unresolved", "cyan",
    s.timeouts_env ? "from UNIMATRIX_PROVIDER_TIMEOUT, which wins over the setting below" : "longest silence"));
  g1.appendChild(info);
  if (s.timeouts) {
    const tGrid = el("div", "role-picker-grid");
    const known = new Set(Object.keys(s.timeouts.models));
    for (const [name, p] of Object.entries(s.profiles || {})) for (const m of p.models || []) known.add(name + "/" + m);
    for (const [key, label, low, high] of [...TIMEOUT_FIELDS, ...Array.from(known, (m) => [m, m + ": silence", 5, 600])]) {
      const l = el("label", null, label + " (s)");
      const inp = el("input");
      const saved = key.includes("/") ? s.timeouts.models[key] : s.timeouts[key];
      inp.type = "number";
      inp.name = "timeout-" + key;
      inp.min = String(low);
      inp.max = String(high);
      inp.step = "any";
      inp.placeholder = "default";
      inp.value = saved == null ? "" : String(saved);
      inp.dataset.saved = inp.value;
      l.appendChild(inp);
      tGrid.appendChild(l);
    }
    g1.appendChild(tGrid);
    g1.appendChild(el("p", "muted tiny", "Silence is the longest wait before or between parts of an answer; an answer that keeps " +
      "coming is only ended by the total limit. Unanswered requests are never sent again by themselves. Empty means default."));
  }
  const activeL = el("label", null, "Active profile");
  const active = el("select");
  active.name = "active";
  active.appendChild(el("option", null, "(none — use environment)")).value = "";
  for (const name of Object.keys(s.profiles || {})) active.appendChild(el("option", null, name)).value = name;
  active.value = s.active || "";
  activeL.appendChild(active);
  g1.appendChild(activeL);
  body.appendChild(g1);

  const g2 = el("div", "settings-section");
  g2.appendChild(el("h3", "panel-subtitle", "Saved profiles"));
  const names = Object.keys(s.profiles || {});
  if (!names.length) g2.appendChild(empty("No saved profiles. Add one with `unimatrix providers` in a terminal."));
  for (const [name, p] of Object.entries(s.profiles || {})) {
    const card = el("div", "profile-entry");
    const head = el("div", "profile-entry-head");
    head.appendChild(el("strong", "val-fresh", name));
    head.appendChild(el("span", "muted", p.url || "(no url)"));
    const auth = p.auth || {};
    head.appendChild(auth.kind === "keyring" ? tag("key: keyring", "cyan") : auth.set ? tag("key: set", "emerald") : tag("key: not set", "amber"));
    card.appendChild(head);
    const mL = el("label", null, "Default model");
    const mSel = el("select");
    mSel.name = "profile-model-" + name;
    const models = p.models && p.models.length ? p.models.slice() : [];
    if (p.model && !models.includes(p.model)) models.push(p.model);
    if (!models.length) mSel.appendChild(el("option", null, "(none listed)")).value = "";
    for (const m of models) mSel.appendChild(el("option", null, m)).value = m;
    mSel.value = p.model || "";
    mL.appendChild(mSel);
    card.appendChild(mL);
    g2.appendChild(card);
  }
  body.appendChild(g2);

  const g3 = el("div", "settings-section");
  g3.appendChild(el("h3", "panel-subtitle", "Role → model"));
  g3.appendChild(el("p", "muted tiny", "Optional per-role bindings as profile/model; empty means the active default."));
  const grid = el("div", "role-picker-grid");
  for (const r of Array.from(new Set([...SETTINGS_ROLES, ...Object.keys(s.roles || {})]))) {
    const l = el("label", null, (ROLE_GLYPH[r] || "•") + " " + r);
    const inp = el("input");
    inp.type = "text";
    inp.name = "role-" + r;
    inp.placeholder = "profile/model";
    inp.value = (s.roles && s.roles[r]) || "";
    inp.setAttribute("list", "role-models-datalist");
    l.appendChild(inp);
    grid.appendChild(l);
  }
  const dl = el("datalist");
  dl.id = "role-models-datalist";
  for (const [name, p] of Object.entries(s.profiles || {})) {
    for (const m of p.models && p.models.length ? p.models : (p.model ? [p.model] : [])) dl.appendChild(el("option")).value = name + "/" + m;
  }
  g3.append(grid, dl);
  body.appendChild(g3);

  const g4 = el("div", "settings-section");
  g4.appendChild(el("h3", "panel-subtitle", "Queen turn step budget"));
  const sL = el("label", null, "Max steps per turn (8–200)");
  const steps = el("input");
  steps.type = "number";
  steps.name = "chat-max-steps";
  steps.min = "8";
  steps.max = "200";
  steps.value = String(s.chat_max_steps == null ? 24 : s.chat_max_steps);
  sL.appendChild(steps);
  g4.appendChild(sL);
  g4.appendChild(el("p", "muted tiny", "Provider calls per Queen turn. The last two are kept for the final report; an exhausted turn checkpoints and can be continued."));
  body.appendChild(g4);

  const g6 = el("div", "settings-section");
  g6.appendChild(el("h3", "panel-subtitle", "Internet access (read-only)"));
  const nL = el("label", null, "Queen and read-only drones");
  const net = el("select");
  net.name = "internet-access";
  net.appendChild(el("option", null, "off")).value = "off";
  net.appendChild(el("option", null, "on")).value = "on";
  net.value = s.internet && s.internet.internetAccess ? "on" : "off";
  nL.appendChild(net);
  const uL = el("label", null, "Search service (SearXNG address, optional)");
  const searx = el("input");
  searx.type = "url";
  searx.name = "internet-search-url";
  searx.placeholder = "SearXNG address";
  searx.value = (s.internet && s.internet.searxngUrl) || "";
  uL.appendChild(searx);
  g6.append(nL, uL);
  g6.appendChild(el("p", "muted tiny", "Pages, GitHub, arXiv and Wikipedia work without a search service. Web content is " +
    "treated as untrusted; no credential is ever sent."));
  body.appendChild(g6);

  const g7 = el("div", "settings-section");
  g7.appendChild(el("h3", "panel-subtitle", "Claude mode"));
  const cL = el("label", null, "Claude plans, writes hard changes and reviews");
  const claude = el("select");
  claude.name = "claude-mode";
  for (const [value, text] of claudeChoices(s.claude)) claude.appendChild(el("option", null, text)).value = value;
  claude.value = claudeChoice(s.claude);
  cL.appendChild(claude);
  g7.appendChild(cL);
  g7.appendChild(el("p", "muted tiny", "Runs the installed claude program with your own sign-in and your Claude plan. An API key is never " +
    "used; when the plan's limit is reached the drones do the work and the report says so. `unimatrix claude status` checks the sign-in."));
  body.appendChild(g7);

  const g5 = el("div", "settings-section");
  g5.appendChild(el("h3", "panel-subtitle", "Limits"));
  g5.appendChild(el("p", "muted tiny", "Spending: empty means off. A notice only informs; a hard limit refuses calls. " +
    "Days are UTC days. Work: empty means the default. Use is counted either way. Shared with OMP and the terminal; " +
    "spending per day is in force from the next call, the limits of a mission from the next mission."));
  const bGrid = el("div", "role-picker-grid");
  for (const [key, label, min] of [...BUDGET_FIELDS, ...RUN_FIELDS]) {
    const l = el("label", null, label);
    const inp = el("input");
    inp.type = "number";
    inp.name = key;
    inp.min = String(min ?? 0);
    inp.step = min !== undefined || key.includes("Tokens") ? "1" : "any";
    inp.placeholder = min === undefined ? "off" : "default";
    inp.value = limits[key] == null ? "" : String(limits[key]);
    l.appendChild(inp);
    bGrid.appendChild(l);
  }
  g5.appendChild(bGrid);
  body.appendChild(g5);
}

const TIMEOUT_FIELDS = [["default", "Silence", 5, 600], ["connect", "Connection", 1, 60], ["deadline", "Total per request", 60, 3600]];
function changedTimeouts(f) {
  const out = {}, models = {};
  for (const inp of $$("input[name^='timeout-']", f)) {
    const text = inp.value.trim();
    if (text === inp.dataset.saved && inp.checkValidity()) continue;
    const key = inp.name.slice(8);
    if (!inp.checkValidity()) throw new Error("Timeout " + key + ": " + inp.min + " to " + inp.max + " seconds, or empty for the default");
    (key.includes("/") ? models : out)[key] = text === "" ? null : Number(text);
  }
  if (Object.keys(models).length) out.models = models;
  return out;
}

/** Only what the operator changed here, so another interface's change survives. */
function changedBudgets(f) {
  const out = {};
  for (const [key, label, min] of [...BUDGET_FIELDS, ...RUN_FIELDS]) {
    const text = f.elements[key].value.trim();
    const value = text === "" ? null : Number(text);
    if (value === (STATE.limits[key] == null ? null : STATE.limits[key]) && f.elements[key].checkValidity()) continue;
    // JSON would turn Infinity into null, which means "off".
    if (!f.elements[key].checkValidity() || (value !== null && !(Number.isFinite(value) && (min === undefined ? value > 0 : value >= min)))) {
      throw new Error(label + (min === undefined ? ": a number above 0, or empty for off"
        : ": a whole number from " + min + ", or empty for the default"));
    }
    out[key] = value;
  }
  return out;
}

// "off", "all", or the id of the one conversation Claude mode is on for.
function claudeChoice(c) {
  return !c || !c.claudeMode ? "off" : c.claudeSession || "all";
}

function claudeChoices(c) {
  const now = claudeChoice(c), here = STATE.currentSession;
  const out = [["off", "off"]];
  if (here) out.push([here, "on in this conversation"]);
  if (now !== "off" && now !== "all" && now !== here) out.push([now, "on in conversation " + now]);
  out.push(["all", "on in all conversations"]);
  return out;
}

$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const s = STATE.settings || await api("/api/settings");
  const profiles = {};
  for (const [name, p] of Object.entries(s.profiles || {})) {
    const sel = f.elements["profile-model-" + name];
    profiles[name] = { url: p.url, model: sel && sel.value ? sel.value : p.model, models: p.models || [] };
  }
  const roles = {};
  $$("input[name^='role-']", f).forEach((i) => { if (i.value.trim()) roles[i.name.slice(5)] = i.value.trim(); });
  const parsed = parseInt(f.elements["chat-max-steps"] ? f.elements["chat-max-steps"].value : "", 10);
  const out = await guarded(f, async () => {
    const budgets = changedBudgets(f);
    const timeouts = changedTimeouts(f);
    const net = s.internet || {}, internet = {};
    const access = f.elements["internet-access"].value === "on", url = f.elements["internet-search-url"].value.trim() || null;
    if (access !== !!net.internetAccess) internet.internetAccess = access;
    if (url !== (net.searxngUrl || null)) internet.searxngUrl = url;
    const mode = f.elements["claude-mode"].value;
    const claude = mode === claudeChoice(s.claude) ? {}
      : { claudeMode: mode !== "off", claudeSession: mode === "off" || mode === "all" ? null : mode };
    if (Object.keys(budgets).length) STATE.limits = await post("/api/limits", budgets);
    return post("/api/settings", {
      active: f.elements.active ? (f.elements.active.value || null) : s.active,
      profiles, roles, timeouts, internet, claude,
      chat_max_steps: Number.isFinite(parsed) ? parsed : (s.chat_max_steps == null ? 24 : s.chat_max_steps),
    });
  });
  if (out) {
    toast("Settings saved");
    await Promise.all([refreshModels(), refreshSettings(), refreshTelemetry()]);
  }
});

async function refreshAliases() {
  const box = clear($("#aliases"));
  try {
    const data = await api("/api/aliases");
    for (const [k, v] of Object.entries(data.aliases || {})) box.appendChild(kv(k, v, "dim"));
  } catch (e) {
    box.appendChild(el("p", "form-alert", e.message));
  }
}

/* =====================================================================
 * 16. Boot
 * ===================================================================== */
(async function boot() {
  renderChips();
  renderFeed();
  setDrawer(!overlayDrawer());
  if (!TOKEN) {
    setLink("err", "NO TOKEN");
    addMessage("error", "AUTHENTICATION REQUIRED",
      "Missing launch token. Start the UI with `unimatrix web` and open the exact URL printed in the terminal.");
    return;
  }
  await Promise.all([refreshStatus(), refreshSessions(), refreshModels(), refreshFleet(), refreshTelemetry()]);
  if (STATE.currentSession) await openSession(STATE.currentSession);
  else renderChatEmpty();
  watchLoop();
  setInterval(() => { if (!document.hidden) refreshTelemetry(); }, 10000);
  setInterval(() => { if (!document.hidden) renderDrawer(); }, 15000); // keeps "up 3m" ages current
})();
