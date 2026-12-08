"use strict";

// Start-up: wire everything together and load what the page shows first.

/* ═══════════════════════════════════════════════════════════════════════════
   12. Boot
   ═══════════════════════════════════════════════════════════════════════ */

async function startVoice(isManual = true) {
  if (typeof isAuthenticated === "function" && !isAuthenticated()) {
    try { Speech.stop(); Audio.stopMic(); } catch (_) {}
    setStatus("IDLE");
    return false;
  }
  if (!Speech.supported) {
    toast("Voice recognition needs Chrome, Edge or Safari. You can type instead.", 4200);
    return false;
  }
  try { await Audio.startMic(); } catch (_) {}
  const ok = Speech.start(isManual);
  if (ok) {
    setStatus("LISTENING...");
    const typingNow = document.activeElement && document.activeElement.id === "typeInput";
    if (isManual || !typingNow) enterVoiceMode();
  }
  return ok;
}

async function unlock() {
  // Never unlock audio or activate the microphone while on intro/login/onboarding!
  if (typeof isAuthenticated === "function" && !isAuthenticated()) return false;
  if (state.audioUnlocked) return true;
  state.audioUnlocked = true;
  await Audio.ensureContext();
  if (window.speechSynthesis) { try { window.speechSynthesis.getVoices(); } catch (_) {} }
  // Honour the preference: with auto-listen off the mic stays closed until the
  // status chip is tapped.
  if (prefs.autoListen && isAuthenticated()) await startVoice(false);
  return true;
}

// First interaction AFTER authentication unlocks audio/mic cleanly.
["pointerdown", "keydown", "touchstart"].forEach((evt) => {
  window.addEventListener(evt, () => {
    if (typeof isAuthenticated === "function" && isAuthenticated()) unlock();
  }, { passive: true });
});

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch (_) {}
    try { ttsAudio.pause(); } catch (_) {}
  }
});
window.addEventListener("beforeunload", () => { Camera.close(); Audio.stopMic(); });

/* Edge opens a fresh socket to Microsoft per utterance; warm the path ONLY
   after the user has authenticated and entered the workspace. */
let voicePrewarmed = false;
function prewarmVoice() {
  if (voicePrewarmed) return;
  if (typeof isAuthenticated === "function" && !isAuthenticated()) return;
  voicePrewarmed = true;
  setTimeout(() => {
    if (typeof isAuthenticated === "function" && !isAuthenticated()) return;
    fetch(API + "/api/tts?text=hello", { priority: "low" })
      .then((r) => (r.ok ? r.arrayBuffer() : null))
      .catch(() => {});
  }, 500);
}

// ── Wire the page ────────────────────────────────────────────────────────
applyPrefs();
Studio.wire();
$("dockClose").addEventListener("click", Dock.dismiss);
wireLibrary();
wireHistorySearch();
wireNote();
paintSpeaker();
paintGreeting();
updateSend();
setStatus("IDLE");
Viz.start();
// The wave fills the space beside the sidebar, so it redraws when that changes.
new ResizeObserver(() => Viz.resize()).observe($("viz"));

// ── Real startup preloader + workspace hydration ───────────────────────────
let bgTimersStarted = false;
async function preloadWorkspace(onStep) {
  const tasks = [
    () => loadConnectors(),
    () => loadExperts(),
    () => loadModels(),
    () => loadRules(),
    () => loadSessions(),
    () => loadLibrary(),
    () => loadStanding(),
    () => loadReminders(true),
    () => loadGoals(true),
  ];
  let done = 0;
  const total = tasks.length;
  await Promise.allSettled(tasks.map((fn) => Promise.resolve().then(fn).finally(() => {
    done++;
    if (typeof onStep === "function") onStep(done, total);
  })));
  state.preloadedUserId = state.activeUserId || "__anon__";
}

function loadEverything(force = false) {
  prewarmVoice();
  const uid = state.activeUserId || "__anon__";
  if (force || state.preloadedUserId !== uid) {
    loadConnectors();
    loadExperts();
    loadModels();
    loadHealth();
    loadRules();
    loadSessions();
    loadLibrary();
    loadStanding();
    // Due reminders are raised on open, then every ten minutes.
    loadReminders(true);
    // Check-ins are written on the server's clock; the page looks every minute.
    loadGoals(true);
    state.preloadedUserId = uid;
  }
  if (!bgTimersStarted) {
    bgTimersStarted = true;
    // Check reminders every 15s (alongside exact due_at timers in loadReminders).
    setInterval(() => { if (isAuthenticated()) loadReminders(true); }, 15000);
    setInterval(() => { if (isAuthenticated()) loadGoals(true); }, 60000);
  }
}

function showLock() {
  $("lock").hidden = false;
  $("lockKey").focus();
  $("lockForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await fetch(API + "/api/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key: $("lockKey").value }),
    }).catch(() => null);
    if (res && res.ok) { location.reload(); return; }
    $("lockError").hidden = false;
    $("lockError").textContent = res ? "That key is not right." : "Aurora can't be reached right now.";
    $("lockKey").select();
  });
}

(async function start() {
  if (typeof AuthFlow !== "undefined" && AuthFlow.boot) {
    await AuthFlow.boot();
    return;
  }
  let health = {};
  try { health = await (await fetch(API + "/api/health")).json(); } catch (_) { /* offline */ }
  if (health.locked) showLock();
  else loadEverything();
})();
