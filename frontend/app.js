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
const scrim = document.getElementById("scrim");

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
  log.appendChild(el("div", "msg assistant", text));
  scroll();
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
function addThinking() {
  removeEmptyHint();
  const node = el("div", "msg assistant thinking", "thinking…");
  log.appendChild(node);
  scroll();
  return node;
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
    item.appendChild(el("span", null, s.title || "Untitled chat"));
    item.appendChild(el("span", "when", relativeTime(s.updated_at)));
    item.addEventListener("click", () => loadChat(s.id));
    sessionListEl.appendChild(item);
  }
}

async function loadChat(sessionId) {
  try {
    const res = await fetch(`${API_BASE}/history/${sessionId}`);
    const data = await res.json();
    clearLog();
    setSessionId(sessionId);
    for (const m of data.messages || []) {
      if (m.role === "user") addUser(m.content);
      else addAssistant(m.content);
    }
    if (!data.messages || data.messages.length === 0) showEmptyHint();
    closeSidebar();
    input.focus();
  } catch (e) {
    addError("Could not load that chat.");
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
  const thinking = addThinking();

  try {
    const res = await fetch(`${API_BASE}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, session_id: currentSessionId }),
    });

    thinking.remove();

    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const err = await res.json();
        if (err.detail) detail = err.detail;
      } catch (_) {}
      addError(detail);
      return;
    }

    const data = await res.json();
    setSessionId(data.session_id);
    addPlan(data.plan);
    addAssistant(data.answer || "(empty answer)");

    // Refresh the drawer so the new chat / updated title appears.
    if (document.body.classList.contains("sidebar-open")) loadSessions();
  } catch (e) {
    thinking.remove();
    addError(`Could not reach the backend at ${API_BASE}. Is it running?`);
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
on(scrim, "click", closeSidebar);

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
