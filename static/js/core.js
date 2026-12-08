"use strict";

// Shared state and small helpers every other file uses.

/* ═══════════════════════════════════════════════════════════════════════════
   0.  State
   ═══════════════════════════════════════════════════════════════════════ */

const API = "";
const STAGE = { LAUNCH: "launch", TRANSITION: "transition", DOCKED: "docked" };

const state = {
  status: "IDLE",
  stage: STAGE.LAUNCH,
  ttsEnabled: true,
  cameraOn: false,
  pendingImage: null,
  pendingFile: null,
  lastUser: "", lastAI: "",
  busy: false,
  model: "",
  modelLocked: false,
  voice: "",
  voiceLocked: false,
  expert: "allrounder",
  experts: [],
  thinkMode: false,
  effort: "fast",
  user: null,
  activeUserId: null,
  csrfToken: "",
  mediaConnectors: {},
  sessionId: (crypto.randomUUID ? crypto.randomUUID() : String(Date.now())).replace(/-/g, ""),
  burned: 0,
  preloadedUserId: null,
  audioUnlocked: false
};

function isAuthenticated() {
  return !!(state.user && state.user.id)
    && !document.body.classList.contains("intro-running")
    && !document.body.classList.contains("auth-gate")
    && !document.body.classList.contains("onboarding-open");
}

function resetWorkspaceForAccount() {
  try { if (typeof Speech !== "undefined" && Speech.stop) Speech.stop(); } catch (_) {}
  try { if (typeof Audio !== "undefined" && Audio.stopMic) Audio.stopMic(); } catch (_) {}
  try { if (typeof VoiceQueue !== "undefined" && VoiceQueue.reset) VoiceQueue.reset(); } catch (_) {}
  try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch (_) {}
  try { if (typeof Camera !== "undefined" && Camera.close) Camera.close(); } catch (_) {}
  try { if (typeof Dock !== "undefined" && Dock.close) Dock.close(); } catch (_) {}
  state.sessionId = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now())).replace(/-/g, "");
  state.burned = 0;
  state.preloadedUserId = null;
  state.busy = false;
  state.pendingImage = null;
  state.pendingFile = null;
  state.lastUser = "";
  state.lastAI = "";
  if (typeof Vessel !== "undefined" && Vessel.hide) Vessel.hide();
  if (typeof thread !== "undefined" && thread) thread.innerHTML = "";
  if (typeof liveBubble !== "undefined") {
    try { if (liveBubble && liveBubble.wrap) liveBubble.wrap.remove(); } catch (_) {}
    liveBubble = null;
  }
  ["sessionList", "remList", "goalList", "libList", "stdList", "memList", "rulesList"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) node.innerHTML = "";
  });
  const searchBox = document.getElementById("histSearch");
  if (searchBox) searchBox.value = "";
  if (typeof setStatus === "function") setStatus("IDLE");
  document.body.classList.remove("voice-mode", "voice-has-text", "stage-live");
  document.body.classList.add("stage-launch");
  const vs = document.getElementById("voiceStage"), vb = document.getElementById("voiceCornerBar");
  if (vs) vs.hidden = true;
  if (vb) vb.hidden = true;
  if (typeof setVoiceDisplay === "function") setVoiceDisplay({ user: "", reply: "" });
  if (typeof paintMic === "function") paintMic();
}

function readCookie(name) {
  const m = document.cookie.match(new RegExp("(?:^|; )" + name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "=([^;]*)"));
  return m ? decodeURIComponent(m[1]) : "";
}

function csrfHeaders(extra) {
  const h = Object.assign({}, extra || {});
  const tok = state.csrfToken || readCookie("aurora_csrf");
  if (tok) h["X-Aurora-CSRF"] = tok;
  return h;
}

function setAuthSession(data) {
  const nextUser = (data && data.user) ? data.user : null;
  const nextId = nextUser && nextUser.id ? nextUser.id : null;
  if (state.activeUserId !== nextId) {
    if (state.activeUserId !== null) resetWorkspaceForAccount();
    if (typeof loadPrefsForUser === "function") loadPrefsForUser(nextId);
  }
  state.activeUserId = nextId;
  state.user = nextUser;
  if (data && data.csrf_token) state.csrfToken = data.csrf_token;
  const map = {};
  ((data && data.media_connectors) || []).forEach((c) => { map[c.provider] = c; });
  state.mediaConnectors = map;
  if (typeof renderAccountBadge === "function") renderAccountBadge();
  if (typeof paintGreeting === "function") paintGreeting();
}

function setEffort(mode, silent = false) {
  const m = (mode === "medium" || mode === "deep") ? mode : "fast";
  state.effort = m;
  state.thinkMode = m === "deep";
  if (!silent) {
    // Switching Fast / Medium / Deep overrides any stale locked model so each tier works genuinely.
    state.modelLocked = false;
    if (typeof prefs !== "undefined") {
      prefs.modelLocked = false;
      prefs.model = "";
    }
  }
  if (typeof prefs !== "undefined") {
    prefs.effort = m;
    if (typeof savePrefs === "function") savePrefs();
  }
  document.body.dataset.effort = m;
  const dot = document.getElementById("auroraDot");
  if (dot) {
    dot.classList.remove("dot-fast", "dot-medium", "dot-deep");
    dot.classList.add("liquid-dot", "dot-" + m);
    dot.style.background = "";
    dot.style.color = "";
  }
  document.querySelectorAll("#effortSwitch .effort-seg").forEach((btn) => {
    const on = btn.dataset.effort === m;
    btn.classList.toggle("on", on);
    btn.setAttribute("aria-pressed", String(on));
  });
  if (!silent && typeof syncServerProfilePref === "function") {
    syncServerProfilePref({ effort: m });
  }
  if (!silent && typeof toast === "function") {
    const msg = m === "fast" ? "Fast · Instant blue"
              : m === "medium" ? "Medium · Balanced violet"
              : "Deep · Think Extra silver";
    toast(msg, 1400);
  }
}

const $ = (id) => document.getElementById(id);
const thread = $("thread");
const scroller = $("scroller");

/* What Aurora is doing, shown as a small pill above the message box.
   `s` is one of IDLE, LISTENING..., REFLECTING, SPEAKING. */
const STATUS_TEXT = { "LISTENING...": ["Listening…", "listening"],
                      "REFLECTING": ["Thinking…", "thinking"],
                      "SPEAKING": ["Speaking · tap to stop", "speaking"] };

function setStatus(s) {
  const was = state.status;
  state.status = s;
  // A song playing under Aurora's voice drops to a murmur while she speaks.
  if ((s === "SPEAKING") !== (was === "SPEAKING")) {
    try { Dock.duck(s === "SPEAKING"); } catch (_) {}
  }
  const chip = $("statusChip");
  const shown = STATUS_TEXT[s];
  chip.hidden = !shown;
  chip.className = "status-pill press" + (shown ? " " + shown[1] : "");
  chip.textContent = shown ? shown[0] : "";
  paintMic();
}

/* The mic button is lit while Aurora is listening. */
function paintMic() {
  let on = false;
  try { on = Speech.isListening(); } catch (_) { /* not ready yet */ }
  ["micBtn", "voiceMicBtn"].forEach((id) => {
    const b = $(id);
    if (!b) return;
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", String(on));
  });
}

/* Voice-first mode keeps Aurora centered in hero position, collapses the
   composer into a round corner chat bubble, and surfaces replies right below
   the wave. Clicking the chat bubble (or sending typed text) exits to the
   docked text chat view. */
function enterVoiceMode() {
  document.body.classList.add("voice-mode");
  if (typeof Viz !== "undefined" && Viz.hero) Viz.hero();
  const vs = $("voiceStage"), vb = $("voiceCornerBar"), mp = $("miniPlayer");
  if (vs) vs.hidden = false;
  if (vb) {
    vb.hidden = false;
    if (mp && $("voiceMicBtn")) vb.insertBefore(mp, $("voiceMicBtn"));
  }
}

function exitVoiceMode(igniteChat = true) {
  document.body.classList.remove("voice-mode");
  const vs = $("voiceStage"), vb = $("voiceCornerBar"), mp = $("miniPlayer");
  if (vs) vs.hidden = true;
  if (vb) vb.hidden = true;
  const bar = document.querySelector(".composer-bar");
  if (mp && bar && $("micBtn")) bar.insertBefore(mp, $("micBtn"));
  if (igniteChat) ignite();
}

const VoiceCaption = (() => {
  let committed = [];
  let activeWords = [];
  let shownCount = 0;
  let raf = 0;

  function renderWords(activeShown) {
    const r = $("voiceReplyText");
    if (!r) return;
    const all = committed.concat(activeWords.slice(0, activeShown));
    if (!all.length) {
      r.innerHTML = "";
      r.hidden = true;
      document.body.classList.toggle("voice-has-text", !!($("voiceUserText") && !$("voiceUserText").hidden));
      return;
    }
    r.hidden = false;
    document.body.classList.add("voice-has-text");
    const lastIdx = all.length - 1;
    const esc = (s) => (typeof escapeHtml === "function")
      ? escapeHtml(s)
      : s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    r.innerHTML = all.map((w, i) =>
      '<span class="vc-word' + (i >= lastIdx - 1 ? " vc-latest" : "") + '">' + esc(w) + "</span>"
    ).join(" ");
    r.scrollTop = r.scrollHeight;
  }

  function reset() {
    cancelAnimationFrame(raf);
    committed = [];
    activeWords = [];
    shownCount = 0;
    const r = $("voiceReplyText");
    if (r) { r.innerHTML = ""; r.hidden = true; }
  }

  function onClipStart(audioEl, sentence) {
    cancelAnimationFrame(raf);
    activeWords = (sentence || "").trim().split(/\s+/).filter(Boolean);
    shownCount = 0;
    const startedAt = performance.now();
    const step = () => {
      if (!activeWords.length) return;
      const dur = (audioEl && isFinite(audioEl.duration) && audioEl.duration > 0.2)
        ? audioEl.duration
        : Math.max(0.9, activeWords.length * 0.34);
      const cur = (audioEl && audioEl.currentTime > 0)
        ? audioEl.currentTime
        : (performance.now() - startedAt) / 1000;
      const frac = Math.max(0.05, Math.min(1, cur / dur));
      const target = Math.max(1, Math.ceil(frac * activeWords.length));
      if (target !== shownCount) {
        shownCount = target;
        renderWords(shownCount);
      }
      if (audioEl && !audioEl.paused && !audioEl.ended && shownCount < activeWords.length) {
        raf = requestAnimationFrame(step);
      }
    };
    renderWords(1);
    raf = requestAnimationFrame(step);
  }

  function onClipEnd(sentence) {
    cancelAnimationFrame(raf);
    const words = (sentence || "").trim().split(/\s+/).filter(Boolean);
    if (words.length) committed = committed.concat(words);
    activeWords = [];
    shownCount = 0;
    renderWords(0);
  }

  function setFallbackText(text) {
    cancelAnimationFrame(raf);
    const words = (text || "").trim().split(/\s+/).filter(Boolean);
    committed = words;
    activeWords = [];
    shownCount = 0;
    renderWords(0);
  }

  return { reset, onClipStart, onClipEnd, setFallbackText };
})();

function setVoiceDisplay({ user, reply } = {}) {
  const u = $("voiceUserText"), r = $("voiceReplyText");
  if (u && typeof user === "string") {
    u.textContent = user;
    u.hidden = !user.trim();
  }
  if (r && typeof reply === "string") {
    if (!reply.trim()) {
      VoiceCaption.reset();
    } else if (!state.ttsEnabled) {
      VoiceCaption.setFallbackText(reply);
    }
  }
  const hasAny = (u && !u.hidden) || (r && !r.hidden);
  document.body.classList.toggle("voice-has-text", !!hasAny);
}

let toastTimer = null;
function toast(msg, ms = 2600) {
  const el = $("toast");
  el.textContent = msg;
  el.style.opacity = "1";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.style.opacity = "0"; }, ms);
}
