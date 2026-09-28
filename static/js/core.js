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
  sessionId: (crypto.randomUUID ? crypto.randomUUID() : String(Date.now())).replace(/-/g, ""),
  burned: 0,
  audioUnlocked: false
};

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
  $("micBtn").classList.toggle("on", on);
  $("micBtn").setAttribute("aria-pressed", String(on));
}

let toastTimer = null;
function toast(msg, ms = 2600) {
  const el = $("toast");
  el.textContent = msg;
  el.style.opacity = "1";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.style.opacity = "0"; }, ms);
}
