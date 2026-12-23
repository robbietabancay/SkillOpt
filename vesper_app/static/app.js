"use strict";
/* Vesper App — unified front end: chat & prompt, 3D studio, video editor,
   and prompt-to-video. One shell, one session, one serving mode. */

const $ = (id) => document.getElementById(id);

function toast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.style.display = "block";
  setTimeout(() => { el.style.display = "none"; }, 2600);
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

function shade(hex, factor) {
  const n = parseInt(hex.slice(1), 16);
  const r = Math.min(255, Math.round(((n >> 16) & 255) * factor));
  const g = Math.min(255, Math.round(((n >> 8) & 255) * factor));
  const b = Math.min(255, Math.round((n & 255) * factor));
  return `rgb(${r},${g},${b})`;
}

let currentView = "chat";
const VIEW_META = {
  chat: ["Chat & Prompt", "Prompt Vesper, preview the prompts, follow up in one session."],
  "3d": ["3D Studio", "Build, orbit, and light scenes in the browser."],
  editor: ["Video Editor", "Trim, overlay, filter, and export local video."],
  generate: ["Prompt to Video", "Describe a scene and watch it animate."],
};
document.querySelectorAll("#nav button").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#nav button").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    btn.classList.add("active");
    currentView = btn.dataset.view;
    $("view-" + currentView).classList.add("active");
    $("view-title").textContent = VIEW_META[currentView][0];
    $("view-sub").textContent = VIEW_META[currentView][1];
    try { localStorage.setItem("vesper.view", currentView); } catch (_) {}
  });
});
try {
  const savedView = localStorage.getItem("vesper.view");
  if (savedView && document.querySelector(`#nav button[data-view="${savedView}"]`)) {
    document.querySelector(`#nav button[data-view="${savedView}"]`).click();
  }
} catch (_) {}

/* ════════════════════════════════════════════════════════════════════════
   CHAT & PROMPT
   ════════════════════════════════════════════════════════════════════════ */

"use strict";
const thread = $("thread"), taskEl = $("task"), contextEl = $("context");
let sessionId = localStorage.getItem("vesper.session") || "";
let busy = false;
let abortController = null;
let lastResult = null, lastPreview = null, lastHistory = null;
let lastProfile = null, lastSummary = null;
let activeTab = "answer";

function setStatus(state, text) {
  const pill = $("status-pill");
  pill.className = "status-pill" + (state ? " " + state : "");
  $("status-text").textContent = text;
}

function saveSettings() {
  try {
    localStorage.setItem("vesper.settings", JSON.stringify({
      role: $("role").value, effort: $("effort").value,
      max_output_tokens: $("max-output").value, max_turns: $("max-turns").value,
      structured: $("structured").checked, verify: $("verify").checked,
    }));
  } catch (_) {}
}

function restoreSettings() {
  try {
    const saved = JSON.parse(localStorage.getItem("vesper.settings") || "null");
    if (!saved) return;
    if (saved.role) $("role").value = saved.role;
    if (saved.effort !== undefined) $("effort").value = saved.effort;
    if (saved.max_output_tokens) $("max-output").value = saved.max_output_tokens;
    if (saved.max_turns) $("max-turns").value = saved.max_turns;
    $("structured").checked = !!saved.structured;
    $("verify").checked = !!saved.verify;
  } catch (_) {}
}

function updateEstimate() {
  const chars = taskEl.value.length + contextEl.value.length;
  $("task-estimate").textContent = `Estimated input: ~${Math.max(1, Math.round(chars / 4))} tokens · ${chars.toLocaleString()} chars`;
}

const EXAMPLES = [
  ["Arithmetic", "What is 6 × 7? Answer in <answer> tags."],
  ["Explain", "Explain adaptive thinking in three bullet points."],
  ["Conversion", "Convert 100 km to miles."],
  ["Code", "Write a Python function that reverses a linked list, with a docstring."],
  ["Opus facts", "What is the context window, output limit, and default effort of Claude Opus 5.6?"],
  ["Text tool", "How many words are in 'the quick brown fox jumps over the lazy dog'?"],
];

async function api(path, body, options = {}) {
  const res = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
    signal: options.signal,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function collect() {
  return {
    task: taskEl.value.trim(),
    context: contextEl.value.trim() || undefined,
    role: $("role").value,
    effort: $("effort").value || undefined,
    max_output_tokens: Number($("max-output").value) || 32768,
    max_turns: Number($("max-turns").value) || 10,
    structured: $("structured").checked,
    verify: $("verify").checked,
  };
}


/* Safe Markdown-lite: builds DOM nodes only, never innerHTML from raw text. */
function appendInline(parent, text) {
  const pattern = /(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > last) parent.append(document.createTextNode(text.slice(last, match.index)));
    const token = match[0];
    if (token.startsWith("**")) {
      const b = document.createElement("strong"); b.textContent = token.slice(2, -2); parent.append(b);
    } else if (token.startsWith("`")) {
      const c = document.createElement("code"); c.textContent = token.slice(1, -1); parent.append(c);
    } else {
      const em = document.createElement("em"); em.textContent = token.slice(1, -1); parent.append(em);
    }
    last = match.index + token.length;
  }
  if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
}

function renderMarkdown(container, text) {
  const parts = String(text || "").split(/(```[\s\S]*?```)/g);
  for (const part of parts) {
    if (!part) continue;
    if (part.startsWith("```")) {
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      code.textContent = part.replace(/^```[^\n]*\n?/, "").replace(/```$/, "");
      pre.append(code); container.append(pre);
      continue;
    }
    const lines = part.split("\n");
    let listEl = null;
    for (const line of lines) {
      const heading = line.match(/^(#{1,4})\s+(.*)$/);
      const bullet = line.match(/^\s*[-*]\s+(.*)$/);
      const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (heading) {
        if (listEl) { container.append(listEl); listEl = null; }
        const h = document.createElement("h" + Math.min(4, heading[1].length + 2));
        appendInline(h, heading[2]); container.append(h);
      } else if (bullet || numbered) {
        if (!listEl) listEl = document.createElement(bullet ? "ul" : "ol");
        const li = document.createElement("li");
        appendInline(li, (bullet || numbered)[1]); listEl.append(li);
      } else if (line.trim() === "") {
        if (listEl) { container.append(listEl); listEl = null; }
      } else {
        if (listEl) { container.append(listEl); listEl = null; }
        const para = document.createElement("p"); appendInline(para, line); container.append(para);
      }
    }
    if (listEl) container.append(listEl);
  }
}

function addMessage(who, text, meta, actions) {
  $("empty")?.remove();
  const wrap = document.createElement("div");
  wrap.className = "msg " + who;
  const whoEl = document.createElement("div");
  whoEl.className = "who";
  whoEl.textContent = who === "user" ? "You" : "✦ Vesper";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  if (who === "agent") renderMarkdown(bubble, text);
  else bubble.textContent = text;
  wrap.append(whoEl, bubble);
  if (meta) {
    const m = document.createElement("div");
    m.className = "meta"; m.textContent = meta;
    wrap.append(m);
  }
  if (actions && actions.length) {
    const bar = document.createElement("div");
    bar.className = "msg-actions";
    for (const [label, fn] of actions) {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = label;
      b.addEventListener("click", fn);
      bar.append(b);
    }
    wrap.append(bar);
  }
  thread.append(wrap);
  thread.scrollTop = thread.scrollHeight;
  return wrap;
}

function renderPanel() {
  const panel = $("panel");
  const heads = { answer: "Answer", json: "Raw JSON", history: "History", preview: "Prompt preview", profile: "Agent profile", summary: "Session summary" };
  let body = "";
  if (activeTab === "answer") {
    body = lastResult
      ? (lastResult.answer || lastResult.text)
      : "Send a prompt to see the answer here.";
  } else if (activeTab === "json") {
    body = lastResult ? JSON.stringify(lastResult, null, 2) : "No result yet.";
  } else if (activeTab === "history") {
    body = lastHistory ? JSON.stringify(lastHistory, null, 2) : "No session history loaded yet.";
  } else if (activeTab === "preview") {
    body = lastPreview
      ? `=== SYSTEM PROMPT ===\n${lastPreview.system_prompt}\n\n=== USER PROMPT ===\n${lastPreview.user_prompt}`
      : "Hit Preview prompts to see the exact system/user prompts.";
  } else if (activeTab === "profile") {
    body = lastProfile ? JSON.stringify(lastProfile, null, 2) : "Send a prompt to load the agent profile.";
  } else if (activeTab === "summary") {
    body = lastSummary ? JSON.stringify(lastSummary, null, 2) : "Send a prompt to load the session summary.";
  }
  panel.innerHTML = "";
  const head = document.createElement("div");
  head.className = "head";
  const title = document.createElement("b"); title.textContent = heads[activeTab];
  head.append(title);
  const pre = document.createElement("div");
  pre.textContent = body;
  panel.append(head, pre);
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    activeTab = tab.dataset.tab;
    renderPanel();
  });
});

async function refreshHistory() {
  if (!sessionId) { lastHistory = null; return; }
  try {
    const res = await fetch(`/api/history?session_id=${encodeURIComponent(sessionId)}`);
    if (res.ok) {
      lastHistory = await res.json();
      lastProfile = lastHistory.profile || lastProfile;
      lastSummary = lastHistory.summary || lastSummary;
      if (lastSummary) {
        $("side-remaining").textContent = lastSummary.remaining_turns ?? "—";
        $("side-session-cost").textContent = "$" + (lastSummary.session_cost_usd ?? 0).toFixed(4);
      }
    }
  } catch (_) { /* history is best-effort */ }
  if (["history", "profile", "summary"].includes(activeTab)) renderPanel();
}

async function send() {
  const payload = collect();
  if (!payload.task) { toast("Write a prompt first."); taskEl.focus(); return; }
  if (busy) return;
  busy = true;
  setStatus("busy", "Thinking…");
  const sendBtn = $("send"); sendBtn.disabled = true;
  $("stop").hidden = false;
  abortController = new AbortController();
  const startedAt = performance.now();
  const timer = setInterval(() => {
    const secs = ((performance.now() - startedAt) / 1000).toFixed(1);
    const bubble = document.querySelector(".msg.agent:last-of-type .bubble");
    if (bubble) bubble.textContent = `✦ thinking… ${secs}s`;
  }, 200);
  addMessage("user", payload.task, "", [["Resend", () => { taskEl.value = payload.task; taskEl.focus(); }]]);
  const typing = addMessage("agent", "✦ thinking…");
  typing.querySelector(".bubble").classList.add("typing");
  try {
    const data = await api("/api/prompt", { ...payload, session_id: sessionId || undefined }, { signal: abortController.signal });
    clearInterval(timer);
    sessionId = data.session_id || sessionId;
    localStorage.setItem("vesper.session", sessionId);
    lastResult = data;
    typing.remove();
    addMessage("agent", data.answer || data.text,
      `${data.model} · effort ${data.effort} · turn ${data.turn} · ${data.usage?.total_tokens ?? 0} tokens · ~$${(data.estimated_cost_usd ?? 0).toFixed(4)}${data.free ? " · free" : ""}${data.demo ? " · demo" : ""}${data.verified ? " · verified" : ""}`,
      [["Copy", async () => {
        try { await navigator.clipboard.writeText(data.answer || data.text); toast("Copied."); }
        catch (_) { toast("Clipboard unavailable."); }
      }]]);
    activeTab = "answer";
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === "answer"));
    renderPanel();
    await refreshHistory();
    $("side-turns").textContent = data.turn;
    $("side-tokens").textContent = data.session_usage?.total_tokens ?? data.usage?.total_tokens ?? 0;
    $("side-cost").textContent = "$" + (data.estimated_cost_usd ?? 0).toFixed(4);
    $("side-session-cost").textContent = "$" + (data.session_cost_usd ?? 0).toFixed(4);
    $("side-effort").textContent = data.effort;
    $("side-latency").textContent = data.elapsed_ms ? `${Math.round(data.elapsed_ms)} ms` : "—";
    if (lastSummary) $("side-remaining").textContent = lastSummary.remaining_turns ?? "—";
    setStatus("", "Ready");
    taskEl.value = ""; updateEstimate();
  } catch (err) {
    clearInterval(timer);
    typing.remove();
    if (err.name === "AbortError") {
      setStatus("", "Ready");
      toast("Stopped.");
    } else {
      setStatus("error", "Error");
      const errEl = addMessage("agent", "⚠ " + err.message);
      errEl.classList.add("error");
    }
  } finally {
    busy = false; sendBtn.disabled = false; $("stop").hidden = true;
    abortController = null; taskEl.focus();
  }
}

$("send").addEventListener("click", send);
$("preview").addEventListener("click", async () => {
  const payload = collect();
  if (!payload.task) { toast("Write a prompt first."); return; }
  try {
    lastPreview = await api("/api/preview", payload);
    activeTab = "preview";
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === "preview"));
    renderPanel();
    toast("Preview built — no model call made.");
  } catch (err) { toast(err.message); }
});

async function resetSession() {
  if (sessionId) {
    try { await api("/api/reset", { session_id: sessionId }); } catch (_) {}
  }
  sessionId = "";
  lastProfile = null; lastSummary = null;
  localStorage.removeItem("vesper.session");
  lastResult = null; lastPreview = null; lastHistory = null;
  thread.innerHTML = `<div class="empty" id="empty"><div class="big">✦ Fresh session.</div>
    <p>The skill is the same; the history is empty.</p></div>`;
  renderPanel();
  $("side-turns").textContent = "0";
  $("side-tokens").textContent = "0";
  $("side-cost").textContent = "$0.0000";
  $("side-effort").textContent = "—";
  $("side-latency").textContent = "—";
  $("side-remaining").textContent = "—";
  $("side-session-cost").textContent = "$0.0000";
  setStatus("", "Ready");
}

taskEl.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    send();
  }
});
taskEl.addEventListener("input", () => { $("task-count").textContent = taskEl.value.length; updateEstimate(); });
contextEl.addEventListener("input", () => { $("context-count").textContent = contextEl.value.length; updateEstimate(); });
["role", "effort", "max-output", "max-turns", "structured", "verify"].forEach((id) => {
  $(id).addEventListener("change", saveSettings);
});

const PRESETS = {
  quick: { role: "target", effort: "medium", max_output_tokens: 8192, max_turns: 5 },
  deep: { role: "coding", effort: "high", max_output_tokens: 64000, max_turns: 15 },
  high_end: { role: "high_end", effort: "xhigh", max_output_tokens: 128000, max_turns: 25 },
};
document.querySelectorAll("[data-preset]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const preset = PRESETS[btn.dataset.preset];
    $("role").value = preset.role;
    $("effort").value = preset.effort;
    $("max-output").value = preset.max_output_tokens;
    $("max-turns").value = preset.max_turns;
    saveSettings();
    document.querySelectorAll("[data-preset]").forEach((b) => b.classList.toggle("active", b === btn));
    toast(`${btn.textContent.trim().split("\n")[0]} preset — send to start a fresh session.`);
  });
});
document.querySelectorAll("[data-suggestion]").forEach((btn) => {
  btn.addEventListener("click", () => {
    taskEl.value = btn.dataset.suggestion;
    updateEstimate();
    taskEl.focus();
  });
});

for (const [label, prompt] of EXAMPLES) {
  const chip = document.createElement("button");
  chip.className = "chip"; chip.type = "button"; chip.textContent = label;
  chip.addEventListener("click", () => { taskEl.value = prompt; taskEl.focus(); });
  $("examples").append(chip);
}

/* Saved prompts: browser-local only. */
function loadSaved() {
  try { return JSON.parse(localStorage.getItem("vesper.saved") || "[]"); }
  catch (_) { return []; }
}
function renderSaved() {
  const box = $("saved");
  box.querySelectorAll(".chip").forEach((el) => el.remove());
  $("saved-empty").style.display = loadSaved().length ? "none" : "";
  for (const entry of loadSaved()) {
    const chip = document.createElement("button");
    chip.className = "chip"; chip.type = "button";
    chip.textContent = entry.name;
    chip.title = "Load this prompt";
    chip.addEventListener("click", () => {
      taskEl.value = entry.task; contextEl.value = entry.context || "";
      taskEl.focus();
    });
    const del = document.createElement("span");
    del.className = "del"; del.textContent = "×"; del.title = "Delete";
    del.addEventListener("click", (event) => {
      event.stopPropagation();
      localStorage.setItem("vesper.saved",
        JSON.stringify(loadSaved().filter((e) => e.name !== entry.name)));
      renderSaved();
    });
    chip.append(del);
    box.append(chip);
  }
}
$("save-btn").addEventListener("click", () => {
  const name = $("save-name").value.trim();
  if (!name || !taskEl.value.trim()) { toast("Give the prompt a name and some text first."); return; }
  const saved = loadSaved().filter((e) => e.name !== name);
  saved.push({ name, task: taskEl.value.trim(), context: contextEl.value.trim() });
  localStorage.setItem("vesper.saved", JSON.stringify(saved));
  $("save-name").value = "";
  renderSaved();
  toast(`Saved “${name}”.`);
});
renderSaved();

async function init() {
  restoreSettings();
  updateEstimate();
  try {
    const health = await api("/api/health");
    const badge = $("mode-badge");
    if (health.mode === "free") {
      badge.textContent = "free · $0.00"; badge.className = "badge free";
      $("mode-note").textContent = "Free local engine — no API key needed.";
    } else if (health.demo) {
      badge.textContent = "demo mode"; badge.className = "badge demo";
      $("mode-note").textContent = "Canned answers — for exercising the UI.";
    } else {
      badge.textContent = "live — claude CLI"; badge.className = "badge live";
      $("mode-note").textContent = "Real Claude Opus 5.6 via the Claude Code transport.";
    }
    $("model-badge").textContent = health.model;
    try {
      const skill = await api("/api/skill");
      $("skill-panel").textContent = skill.skill;
    } catch (_) { /* skill card is a convenience */ }
    if (sessionId) refreshHistory();
  } catch (_) {
    $("mode-badge").textContent = "offline";
  }
  renderPanel();
}
init();

/* Topbar actions mirror the chat composer. */
$("top-new").addEventListener("click", resetSession);
$("top-copy").addEventListener("click", async () => {
  const text = lastResult ? (lastResult.answer || lastResult.text) : "";
  if (!text) { toast("No answer to copy yet."); return; }
  try { await navigator.clipboard.writeText(text); toast("Answer copied."); }
  catch (_) { toast("Clipboard unavailable in this browser."); }
});

$("stop").addEventListener("click", () => { if (abortController) abortController.abort(); });

async function exportHistory() {
  if (!sessionId) { toast("No session to export yet."); return; }
  try {
    const data = await api(`/api/profile?session_id=${encodeURIComponent(sessionId)}`);
    downloadBlob(
      new Blob([JSON.stringify(data.export || data, null, 2)], { type: "application/json" }),
      `vesper-session-${sessionId.slice(0, 8)}.json`,
    );
    toast("Session exported.");
  } catch (err) { toast(err.message); }
}
$("export-btn").addEventListener("click", exportHistory);

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $("theme-btn").textContent = theme === "light" ? "☾ Dark" : "☀ Light";
  try { localStorage.setItem("vesper.theme", theme); } catch (_) {}
}
$("theme-btn").addEventListener("click", () => {
  applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
});
try { applyTheme(localStorage.getItem("vesper.theme") || "dark"); } catch (_) { applyTheme("dark"); }

/* Command palette (⌘K / Ctrl+K). */
const COMMANDS = [
  { label: "Send prompt", hint: "Ctrl+Enter", run: () => send() },
  { label: "Preview prompts", hint: "", run: () => $("preview").click() },
  { label: "New session", hint: "", run: () => resetSession() },
  { label: "Copy answer", hint: "", run: () => $("top-copy").click() },
  { label: "Export history", hint: "", run: () => exportHistory() },
  { label: "Apply Quick preset", hint: "", run: () => document.querySelector('[data-preset="quick"]')?.click() },
  { label: "Apply Deep preset", hint: "", run: () => document.querySelector('[data-preset="deep"]')?.click() },
  { label: "Apply High-end preset", hint: "xhigh", run: () => document.querySelector('[data-preset="high_end"]')?.click() },
  { label: "Toggle verification", hint: "", run: () => { $("verify").checked = !$("verify").checked; saveSettings(); toast($("verify").checked ? "Verification on." : "Verification off."); } },
  { label: "Toggle structured JSON", hint: "", run: () => { $("structured").checked = !$("structured").checked; saveSettings(); } },
  { label: "Toggle theme", hint: "", run: () => $("theme-btn").click() },
  { label: "Go to Chat & Prompt", hint: "Alt+1", run: () => document.querySelector('#nav button[data-view="chat"]')?.click() },
  { label: "Go to 3D Studio", hint: "Alt+2", run: () => document.querySelector('#nav button[data-view="3d"]')?.click() },
  { label: "Go to Video Editor", hint: "Alt+3", run: () => document.querySelector('#nav button[data-view="editor"]')?.click() },
  { label: "Go to Prompt to Video", hint: "Alt+4", run: () => document.querySelector('#nav button[data-view="generate"]')?.click() },
];
let paletteIndex = 0;
function renderPalette(filter = "") {
  const list = $("palette-list");
  list.innerHTML = "";
  const matches = COMMANDS.filter((c) => c.label.toLowerCase().includes(filter.toLowerCase()));
  paletteIndex = Math.min(paletteIndex, Math.max(0, matches.length - 1));
  matches.forEach((cmd, index) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "palette-item" + (index === paletteIndex ? " active" : "");
    item.innerHTML = "";
    item.append(document.createTextNode(cmd.label));
    if (cmd.hint) {
      const hint = document.createElement("small"); hint.textContent = cmd.hint; item.append(hint);
    }
    item.addEventListener("click", () => { closePalette(); cmd.run(); });
    list.append(item);
  });
  return matches;
}
function openPalette() {
  $("palette").hidden = false;
  $("palette-input").value = "";
  paletteIndex = 0;
  renderPalette();
  $("palette-input").focus();
}
function closePalette() { $("palette").hidden = true; }
$("cmdk-btn").addEventListener("click", openPalette);
$("palette").addEventListener("click", (event) => { if (event.target === $("palette")) closePalette(); });
$("palette-input").addEventListener("input", (event) => { paletteIndex = 0; renderPalette(event.target.value); });
$("palette-input").addEventListener("keydown", (event) => {
  const matches = renderPalette($("palette-input").value);
  if (event.key === "ArrowDown") { event.preventDefault(); paletteIndex = (paletteIndex + 1) % Math.max(1, matches.length); renderPalette($("palette-input").value); }
  if (event.key === "ArrowUp") { event.preventDefault(); paletteIndex = (paletteIndex - 1 + Math.max(1, matches.length)) % Math.max(1, matches.length); renderPalette($("palette-input").value); }
  if (event.key === "Enter" && matches[paletteIndex]) { event.preventDefault(); closePalette(); matches[paletteIndex].run(); }
  if (event.key === "Escape") closePalette();
});

document.addEventListener("keydown", (event) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "");
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault(); openPalette(); return;
  }
  if (event.key === "Escape" && !$("palette").hidden) closePalette();
  if (typing) return;
  if (event.key === "/") { event.preventDefault(); taskEl.focus(); }
  if (event.altKey && ["1", "2", "3", "4"].includes(event.key)) {
    event.preventDefault();
    document.querySelector(`#nav button[data-view="${["chat", "3d", "editor", "generate"][Number(event.key) - 1]}"]`)?.click();
  }
});

/* Vesper Studio — dependency-free 3D renderer, video editor, and
   prompt-to-video generator. All rendering happens in the browser. */

/* Views are switched by the unified sidebar nav (see header). */
/* ════════════════════════════════════════════════════════════════════════
   3D STUDIO — software renderer (perspective, painter's sort, flat shading)
   ════════════════════════════════════════════════════════════════════════ */

function quadToTris(quad) {
  return [[quad[0], quad[1], quad[2]], [quad[0], quad[2], quad[3]]];
}

function buildCube(size = 1) {
  const s = size;
  const verts = [
    [-s, -s, -s], [s, -s, -s], [s, s, -s], [-s, s, -s],
    [-s, -s, s], [s, -s, s], [s, s, s], [-s, s, s],
  ];
  const quads = [
    [0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4],
    [3, 7, 6, 2], [0, 4, 7, 3], [1, 2, 6, 5],
  ];
  return { verts, faces: quads.flatMap(quadToTris) };
}

function buildPyramid(size = 1) {
  const s = size;
  const verts = [
    [-s, -s, -s], [s, -s, -s], [s, -s, s], [-s, -s, s], [0, s, 0],
  ];
  return {
    verts,
    faces: [[0, 4, 1], [1, 4, 2], [2, 4, 3], [3, 4, 0], [0, 2, 1], [0, 3, 2]],
  };
}

function buildSphere(radius = 1, latSeg = 10, lonSeg = 14) {
  const verts = [];
  for (let i = 0; i <= latSeg; i++) {
    const phi = -Math.PI / 2 + (i * Math.PI) / latSeg;
    for (let j = 0; j <= lonSeg; j++) {
      const theta = (j * 2 * Math.PI) / lonSeg;
      verts.push([
        radius * Math.cos(phi) * Math.cos(theta),
        radius * Math.sin(phi),
        radius * Math.cos(phi) * Math.sin(theta),
      ]);
    }
  }
  const faces = [];
  const idx = (i, j) => i * (lonSeg + 1) + j;
  for (let i = 0; i < latSeg; i++) {
    for (let j = 0; j < lonSeg; j++) {
      faces.push([idx(i, j), idx(i, j + 1), idx(i + 1, j + 1)]);
      faces.push([idx(i, j), idx(i + 1, j + 1), idx(i + 1, j)]);
    }
  }
  return { verts, faces };
}

function buildCone(radius = 1, height = 1.6, seg = 12) {
  const verts = [[0, height / 2, 0]];
  for (let j = 0; j < seg; j++) {
    const theta = (j * 2 * Math.PI) / seg;
    verts.push([radius * Math.cos(theta), -height / 2, radius * Math.sin(theta)]);
  }
  const faces = [];
  for (let j = 0; j < seg; j++) {
    const next = 1 + ((j + 1) % seg);
    faces.push([0, next, 1 + j]); // side triangle (apex, next ring, ring)
    faces.push([1 + j, next, 1]); // base fan (downward)
  }
  return { verts, faces };
}

const BUILDERS = {
  cube: () => buildCube(1),
  pyramid: () => buildPyramid(1),
  sphere: () => buildSphere(1),
  cone: () => buildCone(1, 1.6),
};

let objects = [];
let selected = 0;
let yaw = -0.6, pitch = 0.35, autoRotate = false;
let lightAngle = 35;
let frameCount = 0, lastFpsTime = performance.now();

function addObject(kind) {
  const palette = ["#f5b84b", "#8b7cf6", "#2dd4bf", "#fb7185", "#4ade80", "#f97316"];
  const colors = ["#f5b84b", "#8b7cf6", "#2dd4bf", "#fb7185", "#4ade80", "#f97316"];
  const index = objects.length;
  objects.push({
    kind,
    mesh: BUILDERS[kind](),
    pos: [-1.6 + (index % 3) * 1.6, 0, -1.2 + Math.floor(index / 3) * 1.6],
    rot: [0, 0, 0],
    scale: 1,
    color: palette[index % palette.length] || colors[0],
  });
  selected = objects.length - 1;
  syncObjectUI();
}

function removeSelected() {
  if (!objects.length) return;
  objects.splice(selected, 1);
  selected = Math.max(0, objects.length - 1);
  syncObjectUI();
}

function syncObjectUI() {
  const list = $("obj-list");
  list.innerHTML = "";
  objects.forEach((obj, i) => {
    const row = document.createElement("div");
    row.className = "obj" + (i === selected ? " selected" : "");
    row.innerHTML = `<span class="dot" style="background:${obj.color}"></span><b>${obj.kind}</b><span>${obj.pos.map((v) => v.toFixed(1)).join(", ")}</span>`;
    row.addEventListener("click", () => { selected = i; syncObjectUI(); });
    const del = document.createElement("button");
    del.className = "del"; del.type = "button"; del.textContent = "×";
    del.addEventListener("click", (e) => { e.stopPropagation(); selected = i; removeSelected(); });
    row.append(del);
    list.append(row);
  });
  const obj = objects[selected];
  $("stat-objs").textContent = objects.length;
  if (!obj) {
    $("selected-name").textContent = "No objects yet — add one above.";
    return;
  }
  $("selected-name").textContent = `${obj.kind} #${selected + 1}`;
  $("obj-color").value = obj.color;
  $("obj-scale").value = obj.scale;
  $("scale-val").textContent = Number(obj.scale).toFixed(2);
  $("rot-x").value = obj.rot[0];
  $("rot-y").value = obj.rot[1];
  $("rot-z").value = obj.rot[2];
  $("obj-height").value = obj.pos[1];
}

document.querySelectorAll("[data-add]").forEach((btn) => {
  btn.addEventListener("click", () => addObject(btn.dataset.add));
});
$("autorotate").addEventListener("change", (e) => { autoRotate = e.target.checked; });
$("wireframe").addEventListener("change", () => {});
$("light-angle").addEventListener("input", (e) => {
  lightAngle = Number(e.target.value);
  $("light-val").textContent = lightAngle + "°";
});
$("obj-color").addEventListener("input", (e) => {
  const obj = objects[selected];
  if (obj) { obj.color = e.target.value; syncObjectUI(); }
});
$("obj-scale").addEventListener("input", (e) => {
  const obj = objects[selected];
  if (obj) { obj.scale = Number(e.target.value); $("scale-val").textContent = obj.scale.toFixed(2); }
});
[["rot-x", 0], ["rot-y", 1], ["rot-z", 2]].forEach(([id, axis]) => {
  $(id).addEventListener("input", (e) => {
    const obj = objects[selected];
    if (obj) obj.rot[axis] = Number(e.target.value) || 0;
  });
});
$("obj-height").addEventListener("input", (e) => {
  const obj = objects[selected];
  if (obj) obj.pos[1] = Number(e.target.value) || 0;
});

const glCanvas = $("gl");
const glCtx = glCanvas.getContext("2d");
let dragging = false, lastX = 0, lastY = 0;
glCanvas.addEventListener("pointerdown", (e) => {
  dragging = true; lastX = e.clientX; lastY = e.clientY;
  glCanvas.setPointerCapture(e.pointerId);
});
glCanvas.addEventListener("pointermove", (e) => {
  if (!dragging) return;
  yaw += (e.clientX - lastX) * 0.008;
  pitch = Math.max(-1.2, Math.min(1.2, pitch + (e.clientY - lastY) * 0.006));
  lastX = e.clientX; lastY = e.clientY;
});
glCanvas.addEventListener("pointerup", () => { dragging = false; });

function rotatePoint(p, rx, ry, rz) {
  let [x, y, z] = p;
  let c = Math.cos(rx), s = Math.sin(rx);
  [y, z] = [y * c - z * s, y * s + z * c];
  c = Math.cos(ry); s = Math.sin(ry);
  [x, z] = [x * c + z * s, -x * s + z * c];
  c = Math.cos(rz); s = Math.sin(rz);
  [x, y] = [x * c - y * s, x * s + y * c];
  return [x, y, z];
}

function draw3D() {
  const W = glCanvas.width, H = glCanvas.height;
  glCtx.fillStyle = "#0d1324";
  glCtx.fillRect(0, 0, W, H);
  // Ground grid
  glCtx.strokeStyle = "rgba(139,124,246,0.18)";
  glCtx.beginPath();
  for (let i = -4; i <= 4; i++) {
    glCtx.moveTo(W / 2 + i * 60, H - 120);
    glCtx.lineTo(W / 2 + i * 60 * 1.6, H + 40);
    glCtx.moveTo(W / 2 - 260, H - 120 + i * 28);
    glCtx.lineTo(W / 2 + 260, H - 120 + i * 28);
  }
  glCtx.stroke();

  const light = [Math.cos((lightAngle * Math.PI) / 180), 0.85, 0.45];
  const lightLen = Math.hypot(...light);
  const lightDir = light.map((v) => v / lightLen);
  const focal = 520, camDist = 6.5;
  const drawn = [];
  for (const obj of objects) {
    const [rrx, rry, rrz] = obj.rot.map((d) => (d * Math.PI) / 180);
    const transformed = obj.mesh.verts.map((v) => {
      const scaled = v.map((c) => c * obj.scale);
      const rotated = rotatePoint(scaled, rrx, rry, rrz);
      return [rotated[0] + obj.pos[0], rotated[1] + obj.pos[1], rotated[2] + obj.pos[2]];
    });
    for (const face of obj.mesh.faces) {
      const pts = face.map((i) => transformed[i]);
      // Camera orbit (world rotation)
      const camPts = pts.map((p) => rotatePoint(p, pitch, yaw, 0));
      if (camPts.some((p) => p[2] + camDist < 0.6)) continue;
      const projected = camPts.map((p) => ({
        x: W / 2 + (p[0] * focal) / (p[2] + camDist),
        y: H / 2 - (p[1] * focal) / (p[2] + camDist),
        depth: p[2] + camDist,
      }));
      const a = pts[0], b = pts[1], c = pts[2];
      const ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2];
      const vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2];
      const n = [uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx];
      const nLen = Math.hypot(...n) || 1;
      const dot = Math.abs(
        (n[0] / nLen) * lightDir[0] + (n[1] / nLen) * lightDir[1] + (n[2] / nLen) * lightDir[2]
      );
      drawn.push({
        projected,
        depth: projected.reduce((sum, p) => sum + p.depth, 0) / projected.length,
        color: shade(obj.color, 0.35 + 0.65 * dot),
      });
    }
  }
  drawn.sort((a, b) => b.depth - a.depth);
  const wireframe = $("wireframe").checked;
  for (const face of drawn) {
    glCtx.beginPath();
    face.projected.forEach((p, i) => (i === 0 ? glCtx.moveTo(p.x, p.y) : glCtx.lineTo(p.x, p.y)));
    glCtx.closePath();
    if (!wireframe) {
      glCtx.fillStyle = face.color;
      glCtx.fill();
    }
    glCtx.strokeStyle = "rgba(0,0,0,0.35)";
    glCtx.stroke();
  }
  $("stat-tris").textContent = drawn.length;
}

function loop3D(now) {
  if (autoRotate) yaw += 0.008;
  if (currentView === "3d") {
    draw3D();
    frameCount++;
    if (now - lastFpsTime > 1000) {
      $("stat-fps").textContent = frameCount;
      frameCount = 0;
      lastFpsTime = now;
    }
  }
  requestAnimationFrame(loop3D);
}
addObject("cube");
addObject("sphere");
requestAnimationFrame(loop3D);

/* ════════════════════════════════════════════════════════════════════════
   VIDEO EDITOR — canvas compositing + MediaRecorder WebM export
   ════════════════════════════════════════════════════════════════════════ */

const editorCanvas = $("editor");
const editorCtx = editorCanvas.getContext("2d");
const sourceVideo = $("source-video");
let videoReady = false;

const FILTERS = {
  none: "none",
  warm: "sepia(0.45) saturate(1.35)",
  vivid: "saturate(1.7) contrast(1.15)",
  mono: "grayscale(1)",
  bright: "brightness(1.28)",
  cool: "hue-rotate(-22deg) saturate(1.1)",
};

$("video-file").addEventListener("change", (e) => {
  const file = e.target.files[0];
  if (!file) return;
  sourceVideo.src = URL.createObjectURL(file);
  sourceVideo.load();
});
sourceVideo.addEventListener("loadedmetadata", () => {
  videoReady = true;
  $("source-info").textContent =
    `${sourceVideo.videoWidth}×${sourceVideo.videoHeight} · ${sourceVideo.duration.toFixed(1)}s · local only`;
  $("stat-duration").textContent = sourceVideo.duration.toFixed(1) + "s";
  $("trim-end").value = 100;
  updateTrimStats();
});
sourceVideo.addEventListener("error", () => toast("Could not load that video file."));

$("play-btn").addEventListener("click", () => {
  if (!videoReady) { toast("Load a video file first."); return; }
  sourceVideo.play().catch(() => toast("Playback failed."));
  $("play-btn").textContent = "⏸ Pause";
});
$("stop-btn").addEventListener("click", () => {
  sourceVideo.pause();
  sourceVideo.currentTime = trimStartSec();
  $("play-btn").textContent = "▶ Play";
});
sourceVideo.addEventListener("pause", () => { $("play-btn").textContent = "▶ Play"; });

$("speed").addEventListener("change", (e) => {
  sourceVideo.playbackRate = Number(e.target.value);
});
$("seek").addEventListener("input", (e) => {
  if (videoReady) sourceVideo.currentTime = (Number(e.target.value) / 100) * sourceVideo.duration;
});

function trimStartSec() {
  return videoReady ? (Number($("trim-start").value) / 100) * sourceVideo.duration : 0;
}
function trimEndSec() {
  return videoReady ? (Number($("trim-end").value) / 100) * sourceVideo.duration : 0;
}
function updateTrimStats() {
  const d = videoReady ? sourceVideo.duration : 0;
  $("trim-start-val").textContent = trimStartSec().toFixed(1) + "s";
  $("trim-end-val").textContent = d ? trimEndSec().toFixed(1) + "s" : "—";
  $("stat-selected").textContent = d ? (trimEndSec() - trimStartSec()).toFixed(1) + "s" : "—";
}
["trim-start", "trim-end"].forEach((id) => $(id).addEventListener("input", updateTrimStats));
$("overlay-text").addEventListener("input", () => {
  $("stat-overlay").textContent = $("overlay-text").value.trim() ? "on" : "off";
});
$("overlay-size").addEventListener("input", (e) => {
  $("overlay-size-val").textContent = e.target.value + "px";
});

function drawEditor() {
  const W = editorCanvas.width, H = editorCanvas.height;
  editorCtx.filter = "none";
  if (videoReady && sourceVideo.readyState >= 2) {
    editorCtx.filter = FILTERS[$("filter").value] || "none";
    editorCtx.drawImage(sourceVideo, 0, 0, W, H);
  } else {
    const grad = editorCtx.createLinearGradient(0, 0, 0, H);
    grad.addColorStop(0, "#2b1055");
    grad.addColorStop(1, "#ff7e5f");
    editorCtx.fillStyle = grad;
    editorCtx.fillRect(0, 0, W, H);
    editorCtx.fillStyle = "rgba(255,255,255,0.9)";
    editorCtx.font = "600 28px system-ui, sans-serif";
    editorCtx.textAlign = "center";
    editorCtx.fillText("Vesper Studio — load a video to edit it", W / 2, H / 2);
    editorCtx.font = "16px system-ui, sans-serif";
    editorCtx.fillStyle = "rgba(255,255,255,0.7)";
    editorCtx.fillText("Files never leave your device.", W / 2, H / 2 + 34);
  }
  editorCtx.filter = "none";
  const text = $("overlay-text").value.trim();
  if (text) {
    const size = Number($("overlay-size").value);
    editorCtx.font = `800 ${size}px system-ui, sans-serif`;
    editorCtx.textAlign = "center";
    editorCtx.shadowColor = "rgba(0,0,0,0.55)";
    editorCtx.shadowBlur = 10;
    editorCtx.fillStyle = $("overlay-color").value;
    const y = { bottom: H - size, top: size * 1.4, center: H / 2 }[$("overlay-pos").value];
    editorCtx.fillText(text, W / 2, y);
    editorCtx.shadowBlur = 0;
  }
  if (videoReady && document.activeElement !== $("seek")) {
    $("seek").value = String((sourceVideo.currentTime / sourceVideo.duration) * 100);
    $("seek-val").textContent = sourceVideo.currentTime.toFixed(1) + "s";
  }
}

function editorLoop() {
  if (currentView === "editor") drawEditor();
  requestAnimationFrame(editorLoop);
}
requestAnimationFrame(editorLoop);

$("export-btn").addEventListener("click", async () => {
  if (!videoReady) { toast("Load a video file first."); return; }
  if (typeof MediaRecorder === "undefined") {
    toast("MediaRecorder is not supported in this browser.");
    return;
  }
  const start = trimStartSec(), end = trimEndSec();
  if (end <= start) { toast("Trim range is empty — check start/end."); return; }
  const btn = $("export-btn");
  btn.disabled = true;
  btn.textContent = "● Recording…";
  const stream = editorCanvas.captureStream(30);
  const mimeType = MediaRecorder.isTypeSupported("video/webm;codecs=vp9")
    ? "video/webm;codecs=vp9" : "video/webm";
  const recorder = new MediaRecorder(stream, { mimeType, videoBitsPerSecond: 5_000_000 });
  const chunks = [];
  recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
  const done = new Promise((resolve) => { recorder.onstop = resolve; });
  sourceVideo.currentTime = start;
  sourceVideo.playbackRate = Number($("speed").value);
  recorder.start();
  try { await sourceVideo.play(); } catch (_) {}
  const check = setInterval(() => {
    if (sourceVideo.currentTime >= end || sourceVideo.paused && sourceVideo.currentTime >= end) {
      clearInterval(check);
      sourceVideo.pause();
      recorder.stop();
    }
  }, 100);
  await done;
  downloadBlob(new Blob(chunks, { type: "video/webm" }), "vesper-edit.webm");
  btn.disabled = false;
  btn.textContent = "⬇ Export trimmed WebM";
  toast("Exported vesper-edit.webm");
});

/* ════════════════════════════════════════════════════════════════════════
   PROMPT TO VIDEO — procedural scenes, planned by the local backend
   ════════════════════════════════════════════════════════════════════════ */

const genCanvas = $("gen");
const genCtx = genCanvas.getContext("2d");
let genSpec = {
  title: "Sunset over the ocean",
  prompt: "a sunset over the ocean with waves and clouds",
  scene: "sunset",
  palette: { sky_top: "#2b1055", sky_bottom: "#ff7e5f", ground: "#7a4a2b", accent: "#ffcf7d" },
  elements: ["sun", "clouds", "waves"],
};
let genPlaying = false, genStart = 0;

function pseudo(i, seed) {
  const x = Math.sin(i * 127.1 + seed * 311.7) * 43758.5453;
  return x - Math.floor(x);
}

function drawSky(ctx, W, H, spec) {
  const grad = ctx.createLinearGradient(0, 0, 0, H);
  grad.addColorStop(0, spec.palette.sky_top);
  grad.addColorStop(1, spec.palette.sky_bottom);
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, W, H);
  if (spec.elements.includes("stars")) {
    for (let i = 0; i < 90; i++) {
      const x = pseudo(i, 1) * W, y = pseudo(i, 2) * H * 0.6;
      const twinkle = 0.5 + 0.5 * Math.sin(performance.now() / 300 + i);
      ctx.globalAlpha = 0.35 + 0.65 * twinkle;
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(x, y, 2, 2);
    }
    ctx.globalAlpha = 1;
  }
}

function drawClouds(ctx, W, t) {
  ctx.fillStyle = "rgba(255,255,255,0.85)";
  for (let i = 0; i < 4; i++) {
    const x = ((i * 280 + t * 12) % (W + 220)) - 110;
    const y = 60 + i * 38;
    ctx.beginPath();
    ctx.ellipse(x, y, 52, 18, 0, 0, Math.PI * 2);
    ctx.ellipse(x + 34, y + 4, 38, 14, 0, 0, Math.PI * 2);
    ctx.fill();
  }
}

function drawScene(ctx, W, H, spec, t) {
  drawSky(ctx, W, H, spec);
  const horizon = H * 0.68;
  const el = new Set(spec.elements);
  if (el.has("sun")) {
    ctx.save();
    ctx.shadowColor = spec.palette.accent;
    ctx.shadowBlur = 46;
    ctx.fillStyle = spec.palette.accent;
    ctx.beginPath();
    ctx.arc(W * 0.72, H * 0.3 + Math.sin(t) * 4, 34, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }
  if (el.has("moon")) {
    ctx.fillStyle = "#f1f5f9";
    ctx.beginPath();
    ctx.arc(W * 0.24, H * 0.24, 28, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = spec.palette.sky_top;
    ctx.beginPath();
    ctx.arc(W * 0.24 + 12, H * 0.24 - 6, 24, 0, Math.PI * 2);
    ctx.fill();
  }
  if (el.has("clouds")) drawClouds(ctx, W, t);
  if (el.has("mountains")) {
    ctx.fillStyle = spec.palette.ground;
    ctx.beginPath();
    ctx.moveTo(0, horizon);
    ctx.lineTo(W * 0.18, H * 0.3);
    ctx.lineTo(W * 0.34, horizon);
    ctx.lineTo(W * 0.52, H * 0.24);
    ctx.lineTo(W * 0.7, horizon);
    ctx.lineTo(W * 0.86, H * 0.34);
    ctx.lineTo(W, horizon);
    ctx.closePath();
    ctx.fill();
  }
  if (el.has("buildings")) {
    for (let i = 0; i < 9; i++) {
      const bw = W / 9;
      const bh = H * (0.28 + pseudo(i, 3) * 0.3);
      ctx.fillStyle = "#232338";
      ctx.fillRect(i * bw + 4, horizon - bh, bw - 8, bh);
      ctx.fillStyle = spec.palette.accent;
      for (let r = 0; r < 4; r++) {
        for (let c = 0; c < 2; c++) {
          if (pseudo(i * 10 + r * 3 + c, 4) > 0.45) {
            ctx.globalAlpha = 0.7 + 0.3 * Math.sin(t * 2 + i + r);
            ctx.fillRect(i * bw + 12 + c * 14, horizon - bh + 14 + r * 22, 7, 9);
          }
        }
      }
      ctx.globalAlpha = 1;
    }
  }
  if (el.has("trees")) {
    for (let i = 0; i < 7; i++) {
      const x = (i + 0.5) * (W / 7);
      const h = 60 + pseudo(i, 5) * 40;
      ctx.fillStyle = "#4a3220";
      ctx.fillRect(x - 4, horizon - 26, 8, 26);
      ctx.fillStyle = "#2d6a4f";
      ctx.beginPath();
      ctx.moveTo(x, horizon - 26 - h);
      ctx.lineTo(x - 26, horizon - 26);
      ctx.lineTo(x + 26, horizon - 26);
      ctx.closePath();
      ctx.fill();
    }
  }
  if (el.has("waves")) {
    ctx.fillStyle = spec.palette.ground;
    ctx.fillRect(0, horizon, W, H - horizon);
    ctx.strokeStyle = "rgba(255,255,255,0.75)";
    ctx.lineWidth = 2;
    for (let layer = 0; layer < 3; layer++) {
      ctx.beginPath();
      for (let x = 0; x <= W; x += 8) {
        const y = horizon + 12 + layer * 22 + Math.sin(x / 38 + t * 2.4 + layer) * 6;
        x === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
  } else {
    ctx.fillStyle = spec.palette.ground;
    ctx.fillRect(0, horizon, W, H - horizon);
  }
  if (el.has("ship")) {
    const x = W * 0.3 + Math.sin(t * 0.6) * 8;
    const y = horizon + 14 + Math.sin(t * 1.8) * 3;
    ctx.fillStyle = "#6b3f1d";
    ctx.beginPath();
    ctx.moveTo(x - 34, y);
    ctx.lineTo(x + 34, y);
    ctx.lineTo(x + 22, y + 14);
    ctx.lineTo(x - 22, y + 14);
    ctx.closePath();
    ctx.fill();
    ctx.strokeStyle = "#e8e3d8";
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(x, y - 44);
    ctx.stroke();
    ctx.fillStyle = "#f8f6ef";
    ctx.beginPath();
    ctx.moveTo(x, y - 42);
    ctx.lineTo(x, y - 6);
    ctx.lineTo(x + 24, y - 6);
    ctx.closePath();
    ctx.fill();
  }
  if (el.has("rocket")) {
    const x = W * 0.5 + Math.sin(t * 0.7) * 30;
    const y = H * 0.45 + Math.cos(t * 0.5) * 14;
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(Math.PI / 4 + Math.sin(t) * 0.06);
    ctx.fillStyle = "#e2e8f0";
    ctx.beginPath();
    ctx.ellipse(0, 0, 16, 42, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#ef4444";
    ctx.beginPath();
    ctx.moveTo(-16, 12);
    ctx.lineTo(-30, 32);
    ctx.lineTo(-8, 24);
    ctx.closePath();
    ctx.moveTo(16, 12);
    ctx.lineTo(30, 32);
    ctx.lineTo(8, 24);
    ctx.closePath();
    ctx.fill();
    ctx.fillStyle = "#f97316";
    ctx.beginPath();
    ctx.moveTo(-7, 42);
    ctx.lineTo(0, 42 + 18 + Math.sin(t * 12) * 5);
    ctx.lineTo(7, 42);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }
  if (el.has("lighthouse")) {
    const x = W * 0.82;
    ctx.fillStyle = "#e2e8f0";
    ctx.fillRect(x - 14, horizon - 90, 28, 90);
    ctx.fillStyle = "#ef4444";
    ctx.fillRect(x - 14, horizon - 72, 28, 16);
    ctx.fillRect(x - 14, horizon - 42, 28, 16);
    ctx.fillStyle = "#fbbf24";
    ctx.fillRect(x - 18, horizon - 106, 36, 16);
    ctx.fillStyle = "rgba(251,191,36,0.18)";
    const beam = ctx.createLinearGradient(x, horizon - 98, x - 220 * Math.cos(t), horizon - 98 - 120 * Math.sin(t));
    beam.addColorStop(0, "rgba(251,191,36,0.5)");
    beam.addColorStop(1, "rgba(251,191,36,0)");
    ctx.fillStyle = beam;
    ctx.beginPath();
    ctx.moveTo(x, horizon - 98);
    ctx.lineTo(x - 220 * Math.cos(t), horizon - 98 - 120 * Math.sin(t) - 14);
    ctx.lineTo(x - 220 * Math.cos(t), horizon - 98 - 120 * Math.sin(t) + 14);
    ctx.closePath();
    ctx.fill();
  }
  if (el.has("lamp")) {
    for (let i = 0; i < 6; i++) {
      const x = (i + 0.5) * (W / 6);
      ctx.fillStyle = "#111827";
      ctx.fillRect(x - 3, horizon - 46, 6, 46);
      ctx.save();
      ctx.shadowColor = spec.palette.accent;
      ctx.shadowBlur = 18;
      ctx.fillStyle = spec.palette.accent;
      ctx.beginPath();
      ctx.arc(x, horizon - 52, 8, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
  }
  if (el.has("birds")) {
    ctx.strokeStyle = "rgba(17,24,39,0.85)";
    ctx.lineWidth = 2;
    for (let i = 0; i < 3; i++) {
      const x = ((i * 200 + t * 28) % (W + 80)) - 40;
      const y = 80 + i * 26 + Math.sin(t * 2 + i) * 5;
      ctx.beginPath();
      ctx.moveTo(x - 12, y);
      ctx.quadraticCurveTo(x - 5, y - 7, x, y);
      ctx.quadraticCurveTo(x + 5, y - 7, x + 12, y);
      ctx.stroke();
    }
  }
  // Title card
  ctx.fillStyle = "rgba(0,0,0,0.35)";
  ctx.fillRect(0, 0, W, 44);
  ctx.fillStyle = "#ffffff";
  ctx.font = "600 18px system-ui, sans-serif";
  ctx.textAlign = "left";
  ctx.fillText("✦ " + (genSpec.title || "Vesper scene"), 16, 29);
}

function drawGen(tSeconds) {
  drawScene(genCtx, genCanvas.width, genCanvas.height, genSpec, tSeconds);
}

function genLoop(now) {
  if (currentView === "generate" && genPlaying) {
    drawGen((now - genStart) / 1000);
  }
  requestAnimationFrame(genLoop);
}

async function planScene(prompt) {
  const res = await fetch("/api/scene", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prompt }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Scene planning failed");
  return data;
}

function applyResolution() {
  const [w, h] = $("gen-resolution").value.split("x").map(Number);
  genCanvas.width = w;
  genCanvas.height = h;
  $("gen-res").textContent = `${w} × ${h}`;
  $("gen-dur").textContent = $("gen-duration").value + "s";
  drawGen(0);
}

async function refreshSceneChips() {
  try {
    const res = await fetch("/api/scenes");
    const data = await res.json();
    const box = $("gen-chips");
    for (const preset of data.scenes) {
      const chip = document.createElement("button");
      chip.className = "chip"; chip.type = "button"; chip.textContent = preset.name;
      chip.addEventListener("click", async () => {
        $("gen-prompt").value = preset.prompt;
        await generate();
      });
      box.append(chip);
    }
  } catch (_) { /* presets are a convenience */ }
}

async function generate() {
  const prompt = $("gen-prompt").value.trim();
  if (!prompt) { toast("Describe the scene first."); return; }
  const planBtn = $("gen-plan");
  planBtn.disabled = true;
  try {
    genSpec = await planScene(prompt);
    $("gen-scene").textContent = genSpec.scene;
    $("gen-plan-out").textContent = JSON.stringify(genSpec, null, 2);
    applyResolution();
    toast(`Scene planned: ${genSpec.scene} (${genSpec.elements.join(", ")})`);
  } catch (err) {
    toast(err.message);
  } finally {
    planBtn.disabled = false;
  }
}

$("gen-plan").addEventListener("click", generate);
$("gen-resolution").addEventListener("change", applyResolution);
$("gen-duration").addEventListener("change", () => {
  $("gen-dur").textContent = $("gen-duration").value + "s";
});
$("gen-play").addEventListener("click", () => {
  if (genPlaying) {
    genPlaying = false;
    $("gen-play").textContent = "▶ Preview";
  } else {
    genPlaying = true;
    genStart = performance.now();
    $("gen-play").textContent = "⏸ Pause";
  }
});

$("gen-export").addEventListener("click", async () => {
  if (typeof MediaRecorder === "undefined") {
    toast("MediaRecorder is not supported in this browser.");
    return;
  }
  applyResolution();
  const durationSec = Number($("gen-duration").value);
  const btn = $("gen-export");
  btn.disabled = true;
  btn.textContent = "● Rendering…";
  const stream = genCanvas.captureStream(30);
  const mimeType = MediaRecorder.isTypeSupported("video/webm;codecs=vp9")
    ? "video/webm;codecs=vp9" : "video/webm";
  const recorder = new MediaRecorder(stream, { mimeType, videoBitsPerSecond: 6_000_000 });
  const chunks = [];
  recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
  const done = new Promise((resolve) => { recorder.onstop = resolve; });
  const wasPlaying = genPlaying;
  genPlaying = true;
  genStart = performance.now();
  recorder.start();
  setTimeout(() => {
    genPlaying = false;
    recorder.stop();
  }, durationSec * 1000);
  await done;
  genPlaying = wasPlaying;
  downloadBlob(new Blob(chunks, { type: "video/webm" }), "vesper-scene.webm");
  btn.disabled = false;
  btn.textContent = "⬇ Export WebM";
  toast("Exported vesper-scene.webm");
});

$("gen-prompt").value = "A sunset over the ocean with waves and clouds";
refreshSceneChips();
applyResolution();
requestAnimationFrame(genLoop);
