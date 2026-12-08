"use strict";

// The sidebar: new chat, your chats by date, search, and the handover note.

/* ═══════════════════════════════════════════════════════════════════════════
   7.  Sessions sidebar
   ═══════════════════════════════════════════════════════════════════════ */

/* Chats in the sidebar, newest first, under "Today", "Yesterday" and so on.
   On a wide screen the sidebar stays pinned open, like other chat apps; on
   a narrow one it slides over the page. */
const TRASH = '<svg width="13.5" height="13.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/></svg>';

const isWide = () => window.matchMedia("(min-width: 1100px)").matches;
const sidebarPinned = () => isWide() && prefs.sidebarPinned;
const newId = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now())).replace(/-/g, "");

function dayGroup(stamp) {
  // The server stores UTC as 'YYYY-MM-DD HH:MM:SS'.
  const d = new Date(String(stamp || "").replace(" ", "T") + "Z");
  if (isNaN(d)) return "Older";
  const midnight = new Date(); midnight.setHours(0, 0, 0, 0);
  const day = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.round((midnight - day) / 86400000);
  return days <= 0 ? "Today" : days === 1 ? "Yesterday"
       : days < 7 ? "Previous 7 days" : days < 30 ? "Previous 30 days" : "Older";
}

function chatRow(id, title, hint) {
  const row = document.createElement("div");
  row.className = "chat-row" + (id === state.sessionId ? " active" : "");
  const open = document.createElement("button");
  open.className = "chat-open press";
  open.textContent = title;
  open.title = title;
  if (hint) {
    const h = document.createElement("span");
    h.className = "chat-hit"; h.textContent = hint;
    open.appendChild(h);
  }
  open.addEventListener("click", () => openSession(id));

  // Two taps to delete: the first arms it for three seconds.
  const del = document.createElement("button");
  del.className = "chat-del press";
  del.setAttribute("aria-label", "Delete chat: " + title);
  del.innerHTML = TRASH;
  let armed = null;
  del.addEventListener("click", (e) => {
    e.stopPropagation();
    if (armed) { clearTimeout(armed); deleteChat(id); return; }
    del.classList.add("armed"); del.textContent = "Delete?";
    armed = setTimeout(() => { armed = null; del.classList.remove("armed"); del.innerHTML = TRASH; }, 3000);
  });
  row.append(open, del);
  return row;
}

async function loadSessions() {
  if (lastHits) return;                        // search results are showing
  let rows;
  try {
    const res = await fetch(API + "/api/sessions");
    if (!res.ok) return;
    rows = await res.json();
  } catch (_) { return; }
  const list = $("sessionList");
  if (!rows.length) {
    list.innerHTML = '<div class="sb-empty">Your chats will appear here.</div>';
    return;
  }
  const frag = document.createDocumentFragment();
  let group = "";
  rows.forEach((r) => {
    const g = dayGroup(r.last_at || r.created_at);
    if (g !== group) {
      group = g;
      const h = document.createElement("div");
      h.className = "sb-group"; h.textContent = g;
      frag.appendChild(h);
    }
    frag.appendChild(chatRow(r.session_id, r.title || "New chat"));
  });
  list.replaceChildren(frag);
}

async function openSession(id) {
  try {
    const res = await fetch(API + "/api/sessions/" + encodeURIComponent(id));
    if (!res.ok) { toast("Could not open that chat."); return; }
    const data = await res.json();
    state.sessionId = id;
    state.pendingImage = null; state.pendingFile = null;
    Vessel.hide();
    thread.innerHTML = "";
    liveBubble = null;
    if (typeof exitVoiceMode === "function") exitVoiceMode(true);
    else ignite();
    // Restore the specialist this conversation belonged to, so its persona,
    // voice and colours match what the transcript was answered by.
    const owner = [...data.messages].reverse().find((m) => m.expert);
    if (owner && owner.expert !== state.expert) applyExpert(owner.expert, { silent: true, instant: true });
    let lastUser = "";
    data.messages.forEach((m) => {
      if (m.role === "user") {
        const shown = (m.file_name && !String(m.content || "").includes(m.file_name))
          ? ("\u{1F4C4} " + m.file_name + (m.content ? "\n" + m.content : ""))
          : m.content;
        renderUser(shown, false);
        lastUser = m.content;
      } else {
        renderAI(m.content, lastUser, { grounded: !!m.file_kind || !!m.has_image });
      }
    });
    if (!sidebarPinned()) closeSidebar();
    loadSessions();
    scrollDown();
  } catch (_) { toast("Could not open that chat."); }
}

async function deleteChat(id) {
  if (!id) return;
  try { await fetch(API + "/api/sessions/" + encodeURIComponent(id), { method: "DELETE", headers: csrfHeaders() }); }
  catch (_) { toast("Could not delete that chat.", 2200); return; }
  toast("Chat deleted", 1500);
  if (id === state.sessionId) newChat(); else loadSessions();
}

function openSidebar() {
  if (isWide()) {
    prefs.sidebarPinned = true; savePrefs();
    document.body.classList.add("sb-pinned");
  } else {
    $("sidebar").classList.add("open"); $("scrim").classList.add("on");
  }
  loadSessions();
}
function closeSidebar() { $("sidebar").classList.remove("open"); $("scrim").classList.remove("on"); }
function hideSidebar() {
  if (isWide()) {
    prefs.sidebarPinned = false; savePrefs();
    document.body.classList.remove("sb-pinned");
  }
  closeSidebar();
}

$("menuBtn").addEventListener("click", openSidebar);
$("sbHide").addEventListener("click", hideSidebar);
$("scrim").addEventListener("click", closeSidebar);
$("newSession").addEventListener("click", () => newChat());
$("newChatTop").addEventListener("click", () => newChat());
$("sbSettings").addEventListener("click", () => { if (!sidebarPinned()) closeSidebar(); openSettings(); });
$("sbSpace").addEventListener("click", () => { if (!sidebarPinned()) closeSidebar(); openSpace("reminders"); });

function newChat() {
  Dock.close();          // a new conversation should not inherit a playing video
  state.sessionId = newId();
  state.burned = 0;
  state.pendingImage = null; state.pendingFile = null;
  thread.innerHTML = "";
  if (liveBubble) { try { liveBubble.wrap.remove(); } catch (_) {} }
  liveBubble = null;
  if (typeof Speech !== "undefined") Speech.pause();
  Vessel.hide();
  VoiceQueue.reset();
  const input = $("typeInput");
  input.value = ""; input.placeholder = "Message Aurora";
  resizeComposer(); updateSend();
  closeSettings(); closeSpace(); closeMenus();
  state.lastUser = ""; state.lastAI = "";
  try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch (_) {}
  try { ttsAudio.pause(); } catch (_) {}
  Telemetry.tokens(0, 0, 0);
  $("mLatency").textContent = "● — ms";
  setStatus("IDLE");
  if (!sidebarPinned()) closeSidebar();
  paintGreeting();
  if (typeof exitVoiceMode === "function") exitVoiceMode(false);
  if (typeof setVoiceDisplay === "function") setVoiceDisplay({ user: "", reply: "" });
  Viz.recentre();               // the wave returns to the centred launch lens
  loadSessions();
  if (isWide()) input.focus();
}

/* ═══════════════════════════════════════════════════════════════════════════
   History search + handover note
   ═══════════════════════════════════════════════════════════════════════ */
let searchTimer = 0, lastHits = null;

function wireHistorySearch() {
  const box = $("histSearch");
  if (!box) return;
  box.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = box.value.trim();
    // Typing is faster than the round trip; only the last keystroke matters.
    searchTimer = setTimeout(async () => {
      if (q.length < 2) { lastHits = null; loadSessions(); return; }
      try {
        const data = await (await fetch(API + "/api/search?q=" + encodeURIComponent(q))).json();
        lastHits = data.hits || [];
        renderSearchHits(lastHits, q);
      } catch (_) { /* leave the list alone */ }
    }, 220);
  });
  box.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { box.value = ""; lastHits = null; loadSessions(); box.blur(); }
  });
}

function renderSearchHits(hits, q) {
  const host = $("sessionList");
  host.innerHTML = "";
  if (!hits.length) {
    const none = document.createElement("div");
    none.className = "sb-empty";
    none.textContent = 'No chats mention "' + q + '".';
    host.appendChild(none);
    return;
  }
  const frag = document.createDocumentFragment();
  hits.forEach((hit) => {
    const ex = (state.experts || []).find((e) => e.id === hit.expert);
    const hint = (ex ? ex.name : "Aurora") + " · " + hit.turns + " messages"
      + (hit.matches > 1 ? " · " + hit.matches + " matches" : "");
    frag.appendChild(chatRow(hit.session_id, hit.snippet.slice(0, 84) || "Chat", hint));
  });
  host.appendChild(frag);
}

function escapeHtml(t) {
  return String(t).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function renderAccountBadge() {
  const host = $("sbAccount");
  if (!host) return;
  const u = state.user;
  if (!u) {
    host.hidden = true;
    host.innerHTML = "";
    return;
  }
  const contactLabel = u.contact || u.phone || u.email || "";
  const hue = (u.preferences && u.preferences.avatar_hue) || "aurora";
  const initial = ((u.name || contactLabel || "A").trim()[0] || "A").toUpperCase();
  const displayName = u.name || (contactLabel.includes("@") ? contactLabel.split("@")[0] : contactLabel) || "Aurora";
  host.hidden = false;
  host.innerHTML =
    '<button type="button" class="sb-acct-info press" id="sbAcctOpen" title="Profile & settings">'
    + '<span class="sb-acct-avatar" data-hue="' + escapeHtml(hue) + '">' + escapeHtml(initial) + "</span>"
    + '<span class="sb-acct-meta"><span class="sb-acct-name">' + escapeHtml(displayName) + "</span>"
    + '<span class="sb-acct-mail">' + escapeHtml(contactLabel) + "</span></span>"
    + "</button>"
    + '<button type="button" class="sb-acct-out press" id="sbSignOut" title="Sign out" aria-label="Sign out">'
    + '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    + '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>'
    + "</button>";
  const openBtn = $("sbAcctOpen");
  if (openBtn) openBtn.addEventListener("click", () => {
    if (!sidebarPinned()) closeSidebar();
    openSettings();
  });
  const outBtn = $("sbSignOut");
  if (outBtn) outBtn.addEventListener("click", () => {
    if (typeof AuthFlow !== "undefined" && AuthFlow.signOut) AuthFlow.signOut();
  });
}

/* ── Handover note ─────────────────────────────────────────────────────── */
let noteData = null;

function closeNote() {
  document.body.classList.remove("note-open");
  $("noteSheet").setAttribute("aria-hidden", "true");
}

async function openNote() {
  if (!state.sessionId) { toast("Have a conversation first.", 2400); return; }
  document.body.classList.add("note-open");
  $("noteSheet").setAttribute("aria-hidden", "false");
  $("noteBody").textContent = "Reading back the conversation and writing the note…";
  $("noteSub").textContent = "Preparing…";
  noteData = null;
  try {
    const res = await fetch(API + "/api/summary", {
      method: "POST", headers: csrfHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ session_id: state.sessionId, expert: state.expert }),
    });
    const data = await res.json();
    if (!res.ok) { $("noteBody").textContent = data.detail || "Could not write the note."; return; }
    noteData = data;
    $("noteBody").textContent = data.note;
    $("noteSub").textContent = "For " + data.target + " · from " + data.turns + " messages";
  } catch (_) {
    $("noteBody").textContent = "Could not reach the server.";
  }
}

function wireNote() {
  $("noteClose").addEventListener("click", closeNote);
  $("noteScrim").addEventListener("click", closeNote);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && document.body.classList.contains("note-open")) closeNote();
  });
  $("noteCopy").addEventListener("click", async () => {
    if (!noteData) return;
    try { await navigator.clipboard.writeText(noteData.note); toast("Copied", 1500); }
    catch (_) { toast("Could not copy — select the text instead.", 2600); }
  });
  $("noteSave").addEventListener("click", () => {
    if (!noteData) return;
    const blob = new Blob([noteData.note], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = noteData.filename || "aurora-note.txt";
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  });
  $("notePrint").addEventListener("click", () => {
    if (!noteData) return;
    // A print window, because this is the thing people actually carry in.
    const w = window.open("", "_blank", "width=760,height=900");
    if (!w) { toast("Allow pop-ups to print.", 2600); return; }
    w.document.write(
      "<title>" + escapeHtml(noteData.filename || "Aurora note") + "</title>"
      + "<style>body{font:13px/1.65 ui-monospace,Menlo,monospace;white-space:pre-wrap;"
      + "padding:38px 42px;color:#111;max-width:70ch}</style>"
      + escapeHtml(noteData.note));
    w.document.close();
    w.focus();
    w.print();
  });
}
