// app.js — talks to the FastAPI backend.
//   POST /chat                run the pipeline, persist, return answer
//   GET  /sessions            list past chats (for the drawer)
//   GET  /history/{id}        stored turns for one chat
//   GET  /health              backend liveness
//
// The backend is published on host port 3000 (BACKEND_PORT). We derive the URL
// from the current hostname so the page works via localhost or a LAN IP. Override
// by setting window.API_BASE before this script.
const API_BASE = window.API_BASE || `${location.protocol}//${location.hostname}:3000`;

const SESSION_KEY = "localai.session_id";

const log = document.getElementById("log");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");
const statusEl = document.getElementById("status");
const statusText = document.getElementById("status-text");
const sidebarBtn = document.getElementById("open-chats");
const newChatBtn = document.getElementById("new-chat");
const sessionListEl = document.getElementById("session-list");
const deleteAllBtn = document.getElementById("delete-all");
const scrim = document.getElementById("scrim");
const inspector = document.getElementById("inspector");
const inspectorBody = document.getElementById("inspector-body");
const inspectorClose = document.getElementById("inspector-close");

// Null-safe event wiring: if a browser extension (e.g. an ad/cosmetic blocker)
// strips an element from the DOM, a missing element must NOT crash the whole
// script and take the rest of the UI (and the health check) down with it.
function on(elem, event, handler) {
  if (elem) elem.addEventListener(event, handler);
}

// Null-safe status update (the #status nodes could also be stripped).
function setStatus(cls, text) {
  if (statusEl) statusEl.className = cls;
  if (statusText) statusText.textContent = text;
}

let currentSessionId = localStorage.getItem(SESSION_KEY) || null;

// --- session helpers -------------------------------------------------------
function setSessionId(id) {
  if (!id) return;
  currentSessionId = id;
  localStorage.setItem(SESSION_KEY, id);
}
function clearSessionId() {
  currentSessionId = null;
  localStorage.removeItem(SESSION_KEY);
}

// --- rendering -------------------------------------------------------------
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text; // textContent escapes safely
  return node;
}

// Render Markdown (XSS-safe via markdown.js) into a node, falling back to text.
function mdInto(node, text) {
  node.classList.add("md");
  node.innerHTML = window.renderMarkdown ? window.renderMarkdown(text || "") : "";
  if (!window.renderMarkdown) node.textContent = text || "";
}

function clearLog() {
  log.innerHTML = "";
}

function showEmptyHint() {
  clearLog();
  log.appendChild(
    el("div", "empty-hint", "Start a new conversation — ask anything below.")
  );
}

function addUser(text) {
  removeEmptyHint();
  log.appendChild(el("div", "msg user", text));
  scroll();
}
function addAssistant(text) {
  removeEmptyHint();
  const node = el("div", "msg assistant");
  mdInto(node, text || "");
  log.appendChild(node);
  scroll();
  return node;
}

// --- run inspector ---------------------------------------------------------
function attachInspect(containerEl, run) {
  const io = run.subtask_io || [];
  const plan = run.plan || [];
  const n = io.length || plan.length;
  if (!n) return;
  const dur = run.duration_ms != null ? `${(run.duration_ms / 1000).toFixed(1)}s · ` : "";
  const footer = el("div", "inspect-footer", `⚙ ${dur}${n} subtask${n === 1 ? "" : "s"} · inspect`);
  footer.addEventListener("click", () => openInspector(run));
  containerEl.appendChild(footer);
}

function openInspector(run) {
  const io = run.subtask_io || [];
  const plan = run.plan || [];
  const n = Math.max(io.length, plan.length);
  const dur = run.duration_ms != null ? `${(run.duration_ms / 1000).toFixed(2)}s` : "—";
  inspectorBody.innerHTML = "";
  inspectorBody.appendChild(
    el("div", "insp-meta", `Total: ${dur} · ${n} subtask${n === 1 ? "" : "s"} · plan → fan-out → write`)
  );
  for (let k = 0; k < n; k++) {
    const task = (io[k] && io[k].task) || (plan[k] && plan[k].task) || `Subtask ${k + 1}`;
    const result = (io[k] && io[k].result) || "(no result)";
    const card = el("div", "insp-subtask");
    card.appendChild(el("div", "insp-task", `${k + 1}. ${task}`));
    const res = el("div", "insp-result");
    mdInto(res, result);
    card.appendChild(res);
    inspectorBody.appendChild(card);
  }
  inspector.hidden = false;
}

function closeInspector() {
  inspector.hidden = true;
}
function addError(text) {
  removeEmptyHint();
  log.appendChild(el("div", "msg error", `⚠ ${text}`));
  scroll();
}
function addPlan(plan) {
  if (!Array.isArray(plan) || plan.length === 0) return;
  const details = el("details", "plan");
  details.appendChild(el("summary", null, `Plan — ${plan.length} subtask(s)`));
  const ol = el("ol");
  for (const step of plan) ol.appendChild(el("li", null, step.task ?? JSON.stringify(step)));
  details.appendChild(ol);
  log.appendChild(details);
  scroll();
}
// Build a live assistant turn: a pipeline card (plan + parallel subtasks with
// status) above an answer that streams in. Returns handles the event loop drives.
function startAssistantTurn() {
  removeEmptyHint();
  const wrap = el("div", "msg assistant streaming");

  const pipeline = el("div", "pipeline");
  const stage = el("div", "pipeline-stage");
  stage.innerHTML = '<span class="spinner"></span> Planning…';
  const list = el("ol", "subtasks");
  pipeline.appendChild(stage);
  pipeline.appendChild(list);
  wrap.appendChild(pipeline);

  const answerEl = el("div", "answer");
  wrap.appendChild(answerEl);

  log.appendChild(wrap);
  scroll();

  const items = [];
  const run = { plan: [], subtask_io: [], duration_ms: null };
  let answerRaw = "";
  const plural = (n) => `${n} subtask${n === 1 ? "" : "s"}`;

  return {
    setPlan(plan) {
      run.plan = plan;
      stage.innerHTML = `<span class="spinner"></span> Generating · ${plural(plan.length)} in parallel`;
      list.innerHTML = "";
      plan.forEach((sub, i) => {
        const li = el("li", "subtask pending");
        li.appendChild(el("span", "st-icon"));
        li.appendChild(el("span", "st-task", sub.task ?? ""));
        list.appendChild(li);
        items[i] = li;
      });
      scroll();
    },
    markStart(i) { if (items[i]) items[i].className = "subtask running"; },
    markDone(i, result) {
      if (!items[i]) return;
      items[i].className = "subtask done";
      run.subtask_io[i] = { task: (run.plan[i] && run.plan[i].task) || "", result: result || "" };
    },
    appendAnswer(text) {
      if (!answerEl.dataset.started) {
        answerEl.dataset.started = "1";
        stage.innerHTML = '<span class="spinner"></span> Writing…';
      }
      answerRaw += text;
      mdInto(answerEl, answerRaw); // re-render markdown live as tokens arrive
      scroll();
    },
    setDuration(ms) { run.duration_ms = ms; },
    finish() {
      wrap.classList.remove("streaming");
      stage.innerHTML = `✓ ${plural(list.children.length)}`;
      pipeline.classList.add("done");
      if (!answerRaw.trim()) { answerEl.classList.remove("md"); answerEl.textContent = "(no answer)"; }
      run.subtask_io = run.subtask_io.filter(Boolean);
      attachInspect(wrap, run);
      scroll();
    },
    fail(detail) {
      wrap.remove();
      addError(detail);
    },
  };
}

function handleEvent(ev, turn) {
  switch (ev.type) {
    case "session": setSessionId(ev.session_id); break;
    case "plan": turn.setPlan(ev.plan || []); break;
    case "subtask_start": turn.markStart(ev.index); break;
    case "subtask_done": turn.markDone(ev.index, ev.result); break;
    case "answer_delta": turn.appendAnswer(ev.text || ""); break;
    case "error": turn.fail(ev.detail || "pipeline error"); break;
    case "done": turn.setDuration(ev.duration_ms); break; // stream end handled by the reader
  }
}
function removeEmptyHint() {
  const hint = log.querySelector(".empty-hint");
  if (hint) hint.remove();
}
function scroll() {
  log.scrollTop = log.scrollHeight;
}

// --- sidebar (past chats) --------------------------------------------------
function openSidebar() {
  document.body.classList.add("sidebar-open");
  loadSessions();
}
function closeSidebar() {
  document.body.classList.remove("sidebar-open");
}
function toggleSidebar() {
  if (document.body.classList.contains("sidebar-open")) closeSidebar();
  else openSidebar();
}

function relativeTime(iso) {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  const secs = Math.max(0, (Date.now() - then) / 1000);
  if (secs < 60) return "just now";
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
  return `${Math.floor(secs / 86400)}d ago`;
}

async function loadSessions() {
  try {
    const res = await fetch(`${API_BASE}/sessions`);
    const data = await res.json();
    renderSessionList(data.sessions || []);
  } catch (e) {
    sessionListEl.innerHTML = "";
    sessionListEl.appendChild(el("div", "session-empty", "Couldn't load chats."));
  }
}

function renderSessionList(sessions) {
  sessionListEl.innerHTML = "";
  if (sessions.length === 0) {
    sessionListEl.appendChild(el("div", "session-empty", "No past chats yet."));
    return;
  }
  for (const s of sessions) {
    const item = el("div", "session-item");
    if (s.id === currentSessionId) item.classList.add("active");

    const main = el("div", "session-main");
    main.appendChild(el("div", "session-title", s.title || "Untitled chat"));
    main.appendChild(el("div", "when", relativeTime(s.updated_at)));
    item.appendChild(main);

    const del = el("button", "session-del", "×");
    del.title = "Delete this chat";
    del.addEventListener("click", (e) => {
      e.stopPropagation(); // don't also trigger "load this chat"
      deleteChat(s.id, s.title || "this chat");
    });
    item.appendChild(del);

    item.addEventListener("click", () => loadChat(s.id));
    sessionListEl.appendChild(item);
  }
}

async function deleteChat(sessionId, label) {
  if (!confirm(`Delete "${label}"? This cannot be undone.`)) return;
  try {
    const res = await fetch(`${API_BASE}/sessions/${sessionId}`, { method: "DELETE" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    if (sessionId === currentSessionId) newChat(); // it was open — reset to a fresh chat
    await loadSessions();
  } catch (e) {
    addError("Could not delete that chat.");
  }
}

async function deleteAllChats() {
  if (!confirm("Delete ALL chats? This permanently removes every conversation and cannot be undone.")) return;
  try {
    const res = await fetch(`${API_BASE}/sessions`, { method: "DELETE" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    newChat();
    await loadSessions();
  } catch (e) {
    addError("Could not delete chats.");
  }
}

async function loadChat(sessionId) {
  try {
    const res = await fetch(`${API_BASE}/history/${sessionId}`);
    const data = await res.json();
    clearLog();
    setSessionId(sessionId);
    const assistantEls = [];
    for (const m of data.messages || []) {
      if (m.role === "user") addUser(m.content);
      else assistantEls.push(addAssistant(m.content));
    }
    if (!data.messages || data.messages.length === 0) showEmptyHint();
    closeSidebar();
    input.focus();
    attachRunsToHistory(sessionId, assistantEls);
  } catch (e) {
    addError("Could not load that chat.");
  }
}

// Fetch the session's agent runs and add an "inspect" footer to each assistant
// message (the Nth run lines up with the Nth assistant turn).
async function attachRunsToHistory(sessionId, assistantEls) {
  try {
    const res = await fetch(`${API_BASE}/runs/${sessionId}`);
    const data = await res.json();
    const runs = data.runs || [];
    assistantEls.forEach((node, i) => {
      const r = runs[i];
      if (r) attachInspect(node, { plan: r.plan, subtask_io: r.subtask_io, duration_ms: r.duration_ms });
    });
  } catch (_) {
    /* inspector data is best-effort */
  }
}

function newChat() {
  clearSessionId();
  showEmptyHint();
  closeSidebar();
  input.focus();
}

// --- backend calls ---------------------------------------------------------
let healthTimer = null;
async function checkHealth() {
  // Abort a hung request so the indicator never sticks on "checking…".
  const ctrl = new AbortController();
  const timeout = setTimeout(() => ctrl.abort(), 4000);
  let healthy = false;
  try {
    const res = await fetch(`${API_BASE}/health`, { signal: ctrl.signal });
    const data = await res.json();
    healthy = data.status === "ok";
    setStatus(
      healthy ? "ok" : "bad",
      healthy ? "healthy" : `degraded (db:${data.checks?.db} llm:${data.checks?.llm})`
    );
  } catch (e) {
    setStatus("bad", "backend unreachable");
  } finally {
    clearTimeout(timeout);
  }
  // Poll slowly when healthy, quickly while down so it recovers fast (e.g. after
  // a backend restart) instead of waiting a full interval.
  clearTimeout(healthTimer);
  healthTimer = setTimeout(checkHealth, healthy ? 15000 : 3000);
}

async function sendMessage() {
  const message = input.value.trim();
  if (!message) return;

  input.value = "";
  autoGrow();
  sendBtn.disabled = true;
  addUser(message);
  const turn = startAssistantTurn();

  try {
    const res = await fetch(`${API_BASE}/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, session_id: currentSessionId }),
    });

    if (!res.ok || !res.body) {
      let detail = `HTTP ${res.status}`;
      try {
        const err = await res.json();
        if (err.detail) detail = err.detail;
      } catch (_) {}
      turn.fail(detail);
      return;
    }

    // Read the NDJSON event stream line-by-line.
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) !== -1) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line); } catch (_) { continue; }
        handleEvent(ev, turn);
      }
    }

    turn.finish();
    if (document.body.classList.contains("sidebar-open")) loadSessions();
  } catch (e) {
    turn.fail(`Could not reach the backend at ${API_BASE}. Is it running?`);
  } finally {
    sendBtn.disabled = false;
    input.focus();
  }
}

// --- input behavior --------------------------------------------------------
function autoGrow() {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 160) + "px";
}

on(input, "input", autoGrow);
on(input, "keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendMessage();
  }
});
on(sendBtn, "click", sendMessage);
on(sidebarBtn, "click", toggleSidebar);
on(newChatBtn, "click", newChat);
on(deleteAllBtn, "click", deleteAllChats);
on(scrim, "click", closeSidebar);
on(inspectorClose, "click", closeInspector);
on(inspector, "click", (e) => { if (e.target === inspector) closeInspector(); });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && inspector && !inspector.hidden) closeInspector();
});

// --- init ------------------------------------------------------------------
async function init() {
  checkHealth(); // self-reschedules (fast while down, slow while healthy)
  if (currentSessionId) {
    await loadChat(currentSessionId); // resume where we left off
  } else {
    showEmptyHint();
  }
  input.focus();
}
init();
