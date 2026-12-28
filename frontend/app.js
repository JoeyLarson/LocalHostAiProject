// app.js — talks to the FastAPI backend.
//   POST /chat                run the pipeline, persist, return answer
//   GET  /sessions            list past chats (for the drawer)
//   GET  /history/{id}        stored turns for one chat
//   GET  /health              backend liveness
//
// The backend is published on host port BACKEND_PORT (default 3000), which nginx
// passes to the page through /config.js. We derive the URL from the current
// hostname so the page works via localhost or a LAN IP. Override by setting
// window.API_BASE before this script.
const API_BASE = window.API_BASE ||
  `${location.protocol}//${location.hostname}:${window.BACKEND_PORT || 3000}`;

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
const sidebar = document.getElementById("sidebar");
const scrim = document.getElementById("scrim");
const inspector = document.getElementById("inspector");
const inspectorBody = document.getElementById("inspector-body");
const inspectorClose = document.getElementById("inspector-close");
const themeBtn = document.getElementById("theme-btn");
const themeMenu = document.getElementById("theme-menu");
const jumpBtn = document.getElementById("jump-latest");
const confirmModal = document.getElementById("confirm-modal");
const confirmTitle = document.getElementById("confirm-title");
const confirmMsg = document.getElementById("confirm-msg");
const confirmOk = document.getElementById("confirm-ok");
const confirmCancel = document.getElementById("confirm-cancel");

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

// --- modal focus management ------------------------------------------------
// Keep keyboard focus inside an open modal (Tab wraps at the edges) and return
// focus to whatever triggered it when it closes — WCAG 2.4.3 / 2.1.2. Only one
// modal is ever open at a time, so a single active-trap slot is enough.
const FOCUSABLE_SEL =
  'a[href], button:not([disabled]), textarea, input:not([disabled]), select, [tabindex]:not([tabindex="-1"])';
let activeTrap = null;

function focusablesIn(container) {
  // Visible focusables only (a 0×0 / display:none control can't take focus).
  return [...container.querySelectorAll(FOCUSABLE_SEL)].filter(
    (n) => n.offsetWidth > 0 || n.offsetHeight > 0 || n === document.activeElement
  );
}
function trapFocus(container, initial) {
  const prevFocus = document.activeElement;
  const onKey = (e) => {
    if (e.key !== "Tab") return;
    const items = focusablesIn(container);
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  container.addEventListener("keydown", onKey);
  activeTrap = { container, prevFocus, onKey };
  const target = initial || focusablesIn(container)[0];
  if (target) target.focus();
}
function releaseFocus() {
  if (!activeTrap) return;
  const { container, prevFocus, onKey } = activeTrap;
  container.removeEventListener("keydown", onKey);
  activeTrap = null;
  if (prevFocus && typeof prevFocus.focus === "function") prevFocus.focus();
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

// --- loading skeletons -----------------------------------------------------
// Render a shimmer placeholder, but only if the load is slow enough to notice —
// a fast local fetch shouldn't flash a skeleton. deferSkeleton schedules the
// render and returns a canceller to call once data arrives (or the load fails).
function deferSkeleton(render, delay = 160) {
  const t = setTimeout(render, delay);
  return () => clearTimeout(t);
}
function renderSessionSkeleton(n = 5) {
  sessionListEl.innerHTML = "";
  for (let i = 0; i < n; i++) {
    const row = el("div", "skel-row");
    row.setAttribute("aria-hidden", "true"); // decorative — nothing for SR users
    row.appendChild(el("div", "skeleton skel-line lg"));
    row.appendChild(el("div", "skeleton skel-line sm"));
    sessionListEl.appendChild(row);
  }
}
function renderChatSkeleton() {
  clearLog();
  // A short, plausible transcript shape: assistant / user / assistant.
  const bubbles = [["assistant", [92, 84, 66]], ["user", [55]], ["assistant", [88, 96, 72, 48]]];
  for (const [who, widths] of bubbles) {
    const msg = el("div", `skel-msg ${who}`);
    msg.setAttribute("aria-hidden", "true");
    for (const w of widths) {
      const line = el("div", "skeleton skel-line");
      line.style.width = w + "%";
      msg.appendChild(line);
    }
    log.appendChild(msg);
  }
}

// Curated starter prompts shown on a fresh chat. Static (not model-generated)
// so the empty state is instant — pick one to fire it off immediately. They
// lean multi-part to show off the plan → generate → write pipeline.
const STARTER_PROMPTS = [
  { icon: "🗺️", title: "Plan a trip",
    prompt: "Plan a 3-day trip to Tokyo with food, sights, and a rough daily budget." },
  { icon: "🧠", title: "Explain a concept",
    prompt: "Explain how vector databases work and when you'd want to use one." },
  { icon: "⚖️", title: "Compare options",
    prompt: "Compare PostgreSQL and MongoDB for the backend of a chat application." },
  { icon: "✍️", title: "Draft a message",
    prompt: "Draft a friendly launch announcement email for a new local-first AI app." },
];

function showEmptyHint() {
  clearLog();
  const wrap = el("div", "empty-state");
  const logoBox = el("div", "empty-logo");
  const logoImg = el("img");
  logoImg.src = "logo-64.png";
  logoImg.alt = "";
  logoImg.width = 40;
  logoImg.height = 40;
  logoBox.appendChild(logoImg);
  wrap.appendChild(logoBox);
  wrap.appendChild(el("h2", null, "What can I help you with?"));
  wrap.appendChild(el("p", "empty-sub",
    "Fully local · plan → generate → write. Pick a starter below or type your own."));

  const grid = el("div", "starter-grid");
  for (const s of STARTER_PROMPTS) {
    const card = el("button", "starter-card");
    card.type = "button";
    card.appendChild(el("span", "starter-icon", s.icon));
    const txt = el("div", "starter-text");
    txt.appendChild(el("div", "starter-title", s.title));
    txt.appendChild(el("div", "starter-prompt", s.prompt));
    card.appendChild(txt);
    card.addEventListener("click", () => useStarter(s.prompt));
    grid.appendChild(card);
  }
  wrap.appendChild(grid);
  log.appendChild(wrap);
}

// Fill the input with a starter and send it (ignored if a turn is in flight).
function useStarter(prompt) {
  if (sendBtn.disabled) return;
  input.value = prompt;
  autoGrow();
  sendMessage();
}

function addUser(text) {
  removeEmptyHint();
  const node = el("div", "msg user", text);
  if ((text || "").trim()) addCopyAction(node, () => text); // copy sits inside the bubble
  log.appendChild(node);
  scroll();
}
function addAssistant(text) {
  removeEmptyHint();
  const node = el("div", "msg assistant");
  mdInto(node, text || "");
  decorateCodeBlocks(node);
  if ((text || "").trim()) addCopyAction(node, () => text);
  log.appendChild(node);
  scroll();
  return node;
}

// --- copy + message actions ------------------------------------------------
// A clean, theme-aware copy icon (uses currentColor so it follows the button).
const COPY_SVG =
  '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<rect x="9" y="9" width="11" height="11" rx="2"></rect>' +
  '<path d="M5 15V5a2 2 0 0 1 2-2h10"></path></svg>';

function copyIcon() {
  const s = el("span", "ma-icon");
  s.innerHTML = COPY_SVG; // static, app-owned markup — not user content
  return s;
}

// Clipboard with a fallback for non-secure contexts (e.g. reaching the app via
// a bare LAN IP over http, where navigator.clipboard is unavailable).
async function copyText(text, btn) {
  let ok = false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      ok = true;
    } else {
      ok = legacyCopy(text);
    }
  } catch (_) {
    ok = legacyCopy(text);
  }
  flashCopied(btn, ok);
}
function legacyCopy(text) {
  try {
    const ta = el("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch (_) {
    return false;
  }
}
// Briefly swap the button label to confirm, then restore it.
function flashCopied(btn, ok) {
  const labelEl = btn.querySelector(".ma-label") || btn;
  if (labelEl.dataset.restoring) return; // ignore rapid re-clicks mid-flash
  const prev = labelEl.textContent;
  labelEl.dataset.restoring = "1";
  labelEl.textContent = ok ? "Copied!" : "Press Ctrl+C";
  btn.classList.toggle("copied", ok);
  setTimeout(() => {
    labelEl.textContent = prev;
    btn.classList.remove("copied");
    delete labelEl.dataset.restoring;
  }, 1200);
}

// Add a "Copy" button to every code block in a rendered-markdown container.
function decorateCodeBlocks(container) {
  container.querySelectorAll("pre").forEach((pre) => {
    if (pre.querySelector(":scope > .code-copy")) return; // already decorated
    const code = pre.querySelector("code") || pre;
    const btn = el("button", "code-copy");
    btn.type = "button";
    btn.appendChild(copyIcon());
    btn.appendChild(el("span", "ma-label", "Copy"));
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      copyText(code.innerText, btn);
    });
    pre.appendChild(btn);
  });
}

// The shared action row at the bottom of an assistant message (copy, inspect…).
function actionsRow(messageEl) {
  let row = messageEl.querySelector(":scope > .msg-actions");
  if (!row) {
    row = el("div", "msg-actions");
    messageEl.appendChild(row);
  }
  return row;
}
function addCopyAction(messageEl, getText) {
  const btn = el("button", "msg-action");
  btn.type = "button";
  btn.appendChild(copyIcon());
  btn.appendChild(el("span", "ma-label", "Copy"));
  btn.addEventListener("click", () => copyText(getText(), btn));
  actionsRow(messageEl).appendChild(btn);
}

// --- run inspector ---------------------------------------------------------
function attachInspect(containerEl, run) {
  const io = run.subtask_io || [];
  const plan = run.plan || [];
  const n = io.length || plan.length;
  if (!n) return;
  const dur = run.duration_ms != null ? `${(run.duration_ms / 1000).toFixed(1)}s · ` : "";
  const btn = el("button", "msg-action");
  btn.type = "button";
  btn.appendChild(el("span", "ma-icon", "⚙"));
  btn.appendChild(el("span", "ma-label", `${dur}${n} subtask${n === 1 ? "" : "s"} · inspect`));
  btn.addEventListener("click", () => openInspector(run));
  actionsRow(containerEl).appendChild(btn);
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
  decorateCodeBlocks(inspectorBody);
  inspector.hidden = false;
  trapFocus(inspector, inspectorClose); // move focus in + keep Tab inside
}

function closeInspector() {
  inspector.hidden = true;
  releaseFocus(); // return focus to whatever opened the inspector
}
function addError(text, onRetry) {
  removeEmptyHint();
  const bubble = el("div", "msg error");
  bubble.appendChild(el("span", "err-text", `⚠ ${text}`));
  // Failed turns pass a retry handler so the bubble isn't a dead end; other
  // errors (delete/load) omit it and render as before.
  if (typeof onRetry === "function") {
    const retry = el("button", "err-retry", "↻ Retry");
    retry.type = "button";
    retry.addEventListener("click", () => { bubble.remove(); onRetry(); });
    bubble.appendChild(retry);
  }
  log.appendChild(bubble);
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
function startAssistantTurn(message) {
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
      stage.innerHTML = `<span class="spinner"></span> Generating · ${plural(plan.length)}`;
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
    finish(stopped) {
      wrap.classList.remove("streaming");
      stage.innerHTML = stopped ? "⏹ Stopped" : `✓ ${plural(list.children.length)}`;
      pipeline.classList.add("done");
      if (!answerRaw.trim()) { answerEl.classList.remove("md"); answerEl.textContent = "(no answer)"; }
      run.subtask_io = run.subtask_io.filter(Boolean);
      if (answerRaw.trim()) {
        decorateCodeBlocks(answerEl);
        addCopyAction(wrap, () => answerRaw);
      }
      attachInspect(wrap, run);
      scroll();
    },
    fail(detail) {
      wrap.remove();
      addError(detail, () => retryTurn(message)); // Retry re-sends the same message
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
  const hint = log.querySelector(".empty-state");
  if (hint) hint.remove();
}
// Smart auto-scroll: only follow new content when the user is already near the
// bottom. If they've scrolled up to read, we leave them be and surface a
// "jump to latest" pill instead of yanking the viewport down on every token.
let pinnedToBottom = true;
function nearBottom(px = 120) {
  return log.scrollHeight - log.scrollTop - log.clientHeight < px;
}
function updateJumpButton() {
  if (jumpBtn) jumpBtn.hidden = pinnedToBottom;
}
function scroll() {
  if (pinnedToBottom) log.scrollTop = log.scrollHeight;
}
function jumpToLatest() {
  pinnedToBottom = true;
  log.scrollTop = log.scrollHeight;
  updateJumpButton();
}

// --- sidebar (past chats) --------------------------------------------------
function openSidebar() {
  document.body.classList.add("sidebar-open");
  if (sidebar) sidebar.inert = false; // re-enable focus into the now-visible drawer
  loadSessions();
}
function closeSidebar() {
  document.body.classList.remove("sidebar-open");
  // Don't strand focus on the off-screen drawer: pull it back to the toggle,
  // then mark the drawer inert so Tab can't reach its (hidden) contents.
  if (sidebar) {
    if (sidebar.contains(document.activeElement) && sidebarBtn) sidebarBtn.focus();
    sidebar.inert = true;
  }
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
  // Skeleton only on a cold list — a background refresh that already has rows
  // shouldn't flash placeholders over them.
  const cold = !sessionListEl.querySelector(".session-item");
  const cancel = cold ? deferSkeleton(() => renderSessionSkeleton()) : () => {};
  try {
    const res = await fetch(`${API_BASE}/sessions`);
    const data = await res.json();
    cancel();
    renderSessionList(data.sessions || []);
  } catch (e) {
    cancel();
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
    const title = s.title || "Untitled chat";
    const item = el("div", "session-item");
    // The row is a custom control, so spell out the button semantics keyboard
    // and screen-reader users rely on (the CSS focus-visible ring already exists).
    item.setAttribute("role", "button");
    item.tabIndex = 0;
    item.setAttribute("aria-label", `Open chat: ${title}`);
    if (s.id === currentSessionId) item.classList.add("active");

    const main = el("div", "session-main");
    main.appendChild(el("div", "session-title", title));
    main.appendChild(el("div", "when", relativeTime(s.updated_at)));
    item.appendChild(main);

    const del = el("button", "session-del", "×");
    del.title = "Delete this chat";
    del.setAttribute("aria-label", `Delete chat: ${title}`); // "×" alone reads as nothing useful
    del.addEventListener("click", (e) => {
      e.stopPropagation(); // don't also trigger "load this chat"
      deleteChat(s.id, title);
    });
    item.appendChild(del);

    item.addEventListener("click", () => loadChat(s.id));
    item.addEventListener("keydown", (e) => {
      if (e.target !== item) return; // keys from the inner delete button are its own
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault(); // Space would otherwise scroll the list
        loadChat(s.id);
      }
    });
    sessionListEl.appendChild(item);
  }
}

// --- in-app confirm dialog (replaces the native confirm() popups) ----------
let confirmResolver = null;
function askConfirm({ title = "Are you sure?", message = "", okLabel = "Confirm" } = {}) {
  if (!confirmModal) return Promise.resolve(window.confirm(message)); // graceful fallback
  return new Promise((resolve) => {
    confirmTitle.textContent = title;
    confirmMsg.textContent = message;
    confirmOk.textContent = okLabel;
    confirmModal.hidden = false;
    confirmResolver = resolve;
    trapFocus(confirmModal, confirmOk); // focus OK, keep Tab inside; Enter confirms, Esc cancels
  });
}
function closeConfirm(result) {
  if (!confirmModal) return;
  confirmModal.hidden = true;
  releaseFocus(); // return focus to the control that triggered the dialog
  const resolve = confirmResolver;
  confirmResolver = null;
  if (resolve) resolve(result);
}

async function deleteChat(sessionId, label) {
  const ok = await askConfirm({
    title: "Delete chat?",
    message: `“${label}” will be permanently removed. This can't be undone.`,
    okLabel: "Delete",
  });
  if (!ok) return;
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
  const ok = await askConfirm({
    title: "Delete all chats?",
    message: "Every conversation will be permanently removed. This can't be undone.",
    okLabel: "Delete all",
  });
  if (!ok) return;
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
  const cancel = deferSkeleton(renderChatSkeleton); // shimmer only if /history is slow
  try {
    const res = await fetch(`${API_BASE}/history/${sessionId}`);
    const data = await res.json();
    cancel();
    clearLog();
    pinnedToBottom = true; // opening a chat lands at the latest turn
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
    cancel();
    clearLog(); // remove any skeleton before showing the error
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

// While a turn streams, the Send button becomes a Stop button that aborts the
// in-flight request (which also cancels the server-side stream on disconnect).
let isGenerating = false;
let currentAbort = null;
function setGenerating(on) {
  isGenerating = on;
  sendBtn.textContent = on ? "Stop" : "Send";
  sendBtn.classList.toggle("is-stop", on);
  sendBtn.disabled = false; // stays clickable so it can cancel
  if (!on) currentAbort = null;
}
function stopGeneration() {
  if (currentAbort) currentAbort.abort();
}

async function sendMessage() {
  if (isGenerating) return;
  const message = input.value.trim();
  if (!message) return;

  input.value = "";
  autoGrow();
  pinnedToBottom = true; // sending always follows to the latest
  addUser(message);
  runTurn(message);
}

// Re-run a turn for an already-shown user message (no new user bubble) — used
// by the Retry button on a failed turn's error bubble.
function retryTurn(message) {
  if (isGenerating || !message) return;
  pinnedToBottom = true;
  runTurn(message);
}

// Fetch + stream one assistant turn for `message`. The user bubble is already
// in the log (added by sendMessage, or left in place from the failed attempt).
async function runTurn(message) {
  const turn = startAssistantTurn(message);
  const ctrl = new AbortController();
  currentAbort = ctrl;
  setGenerating(true);

  try {
    const res = await fetch(`${API_BASE}/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, session_id: currentSessionId }),
      signal: ctrl.signal,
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
    if (document.body.classList.contains("sidebar-open")) {
      loadSessions();
      // The LLM-written title is upgraded server-side just after the response,
      // so re-fetch shortly after to pick it up while the drawer is still open.
      setTimeout(() => {
        if (document.body.classList.contains("sidebar-open")) loadSessions();
      }, 2500);
    }
  } catch (e) {
    if (e.name === "AbortError") {
      turn.finish(true); // user hit Stop — keep the partial answer, mark it stopped
    } else {
      turn.fail(`Could not reach the backend at ${API_BASE}. Is it running?`);
    }
  } finally {
    setGenerating(false);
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
    if (!isGenerating) sendMessage(); // don't queue a second turn mid-stream
  }
});
on(sendBtn, "click", () => (isGenerating ? stopGeneration() : sendMessage()));
on(sidebarBtn, "click", toggleSidebar);
on(newChatBtn, "click", newChat);
on(deleteAllBtn, "click", deleteAllChats);
on(scrim, "click", closeSidebar);

// Mobile edge-swipe: drag right from the left edge of the screen to open the
// chats drawer; swipe left while it's open to close it. Commit-on-release
// (we judge the net horizontal travel at touchend) keeps it from fighting
// native vertical scroll — all listeners stay passive, nothing is prevented.
(function () {
  const EDGE = 28;     // an opening swipe must start within this many px of the left edge
  const THRESH = 50;   // required horizontal travel (px) to commit the gesture
  let startX = 0, startY = 0, tracking = false, wasOpen = false;

  document.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1) { tracking = false; return; }
    const t = e.touches[0];
    startX = t.clientX; startY = t.clientY;
    wasOpen = document.body.classList.contains("sidebar-open");
    // Track an opening swipe only if it starts at the left edge; while the
    // drawer is open, track anywhere so a leftward swipe can close it.
    tracking = wasOpen || startX <= EDGE;
  }, { passive: true });

  document.addEventListener("touchend", (e) => {
    if (!tracking) return;
    tracking = false;
    const t = e.changedTouches[0];
    const dx = t.clientX - startX, dy = t.clientY - startY;
    // Ignore taps and anything more vertical than horizontal.
    if (Math.abs(dx) < THRESH || Math.abs(dx) <= Math.abs(dy)) return;
    if (dx > 0 && !wasOpen) openSidebar();
    else if (dx < 0 && wasOpen) closeSidebar();
  }, { passive: true });
})();

on(inspectorClose, "click", closeInspector);
on(inspector, "click", (e) => { if (e.target === inspector) closeInspector(); });

// Smart auto-scroll: track whether the user is pinned to the bottom.
on(log, "scroll", () => {
  pinnedToBottom = nearBottom();
  updateJumpButton();
});
on(jumpBtn, "click", jumpToLatest);

// In-app confirm dialog wiring.
on(confirmOk, "click", () => closeConfirm(true));
on(confirmCancel, "click", () => closeConfirm(false));
on(confirmModal, "click", (e) => { if (e.target === confirmModal) closeConfirm(false); });

document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (confirmModal && !confirmModal.hidden) closeConfirm(false);
  else if (inspector && !inspector.hidden) closeInspector();
});

// --- theme picker ----------------------------------------------------------
// The CSS in index.html defines one [data-theme] block per id below; switching
// is just swapping the attribute on <html>. The saved choice is applied before
// paint by the inline <head> script, so this only needs to build the menu and
// handle clicks. Each menu row carries its own data-theme, so its swatch dots
// (which use var(--bg)/var(--panel)/…) preview that theme's real colors.
const THEMES = [
  ["midnight", "Midnight"],
  ["ocean", "Ocean"],
  ["dusk", "Dusk"],
  ["sepia", "Sepia"],
  ["dawn", "Dawn"],
  ["daylight", "Daylight"],
];
// Color-blind safe themes — shown under their own divider in the picker. The
// CSS [data-theme] blocks remap the semantic colors onto Okabe-Ito hues for
// the most common color-vision deficiencies.
const CVD_THEMES = [
  ["deuteranopia", "Deuteranopia"],
  ["deuteranopia-light", "Deuteranopia (light)"],
  ["protanopia", "Protanopia"],
  ["protanopia-light", "Protanopia (light)"],
  ["tritanopia", "Tritanopia"],
  ["tritanopia-light", "Tritanopia (light)"],
];
const THEME_KEY = "localai.theme";

function currentTheme() {
  return document.documentElement.getAttribute("data-theme") || "midnight";
}

function applyTheme(id) {
  document.documentElement.setAttribute("data-theme", id);
  try { localStorage.setItem(THEME_KEY, id); } catch (_) {}
  // Reflect the active row in the menu.
  if (themeMenu) {
    themeMenu.querySelectorAll(".theme-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.theme === id);
    });
  }
}

function buildThemeItem(id, label, active) {
  const item = el("button", "theme-item");
  item.dataset.theme = id; // drives both selection and the swatch preview
  if (id === active) item.classList.add("active");

  // Setting data-theme on the button makes var(--bg)/… inside resolve to
  // *that* theme's values, so the swatch previews the real palette.
  const swatch = el("span", "theme-swatch");
  for (const v of ["--bg", "--panel", "--user", "--accent"]) {
    const dot = el("i");
    dot.style.background = `var(${v})`;
    swatch.appendChild(dot);
  }
  item.appendChild(swatch);
  item.appendChild(el("span", "theme-name", label));
  item.appendChild(el("span", "theme-check", "✓"));

  item.addEventListener("click", () => {
    applyTheme(id);
    closeThemeMenu();
  });
  return item;
}

function buildThemeMenu() {
  if (!themeMenu) return;
  themeMenu.innerHTML = "";
  const active = currentTheme();
  for (const [id, label] of THEMES) {
    themeMenu.appendChild(buildThemeItem(id, label, active));
  }
  themeMenu.appendChild(el("div", "theme-group", "Color-blind safe"));
  for (const [id, label] of CVD_THEMES) {
    themeMenu.appendChild(buildThemeItem(id, label, active));
  }
}

function openThemeMenu() {
  if (!themeMenu) return;
  themeMenu.hidden = false;
  if (themeBtn) themeBtn.setAttribute("aria-expanded", "true");
}
function closeThemeMenu() {
  if (!themeMenu) return;
  themeMenu.hidden = true;
  if (themeBtn) themeBtn.setAttribute("aria-expanded", "false");
}
function toggleThemeMenu() {
  if (themeMenu && themeMenu.hidden) openThemeMenu();
  else closeThemeMenu();
}

function setupThemes() {
  buildThemeMenu();
  on(themeBtn, "click", (e) => { e.stopPropagation(); toggleThemeMenu(); });
  // Close on outside click or Escape.
  document.addEventListener("click", (e) => {
    if (themeMenu && !themeMenu.hidden && !e.target.closest(".theme-wrap")) {
      closeThemeMenu();
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && themeMenu && !themeMenu.hidden) closeThemeMenu();
  });
}

// --- init ------------------------------------------------------------------
async function init() {
  setupThemes();
  checkHealth(); // self-reschedules (fast while down, slow while healthy)
  if (currentSessionId) {
    await loadChat(currentSessionId); // resume where we left off
  } else {
    showEmptyHint();
  }
  input.focus();
}
init();
