"use strict";

// Start-up: wire everything together and load what the page shows first.

/* ═══════════════════════════════════════════════════════════════════════════
   12. Boot
   ═══════════════════════════════════════════════════════════════════════ */

async function startVoice() {
  const micOk = await Audio.startMic();
  if (!micOk) { toast("The microphone is not available here. You can type instead.", 3600); return false; }
  if (!Speech.supported) { toast("Voice needs Chrome, Edge or Safari. You can type instead.", 4200); return false; }
  Speech.start();
  setStatus("LISTENING...");
  return true;
}

async function unlock() {
  if (state.audioUnlocked) return;
  state.audioUnlocked = true;
  await Audio.ensureContext();
  if (window.speechSynthesis) { try { window.speechSynthesis.getVoices(); } catch (_) {} }
  // Honour the preference: with auto-listen off the mic stays closed until the
  // status chip is tapped. Previously this setting did nothing at all.
  if (prefs.autoListen) await startVoice();
}

// First interaction of any kind leaves the hero lens and reveals the chrome.
/* Not `once`: New Session returns to the launch state, and with a one-shot
   listener there was nothing left to leave it again — the dock is hidden at
   launch, so the app became unreachable. Both calls are idempotent. */
["pointerdown", "keydown", "touchstart"].forEach((evt) => {
  window.addEventListener(evt, () => { ignite(); unlock(); }, { passive: true });
});

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch (_) {}
    try { ttsAudio.pause(); } catch (_) {}
  }
});
window.addEventListener("beforeunload", () => { Camera.close(); Audio.stopMic(); });

/* Edge opens a fresh socket to Microsoft per utterance; the first one after a
   cold start costs ~3s. Warming the path at boot means the first real reply
   speaks in ~600ms like every subsequent one. */
(function prewarmVoice() {
  setTimeout(() => {
    fetch(API + "/api/tts?text=hello")
      .then((r) => r.body && r.body.getReader().read().then((x) => x))
      .catch(() => {});
  }, 600);
})();

applyPrefs();
Studio.wire();
$("dockClose").addEventListener("click", Dock.dismiss);
wireLibrary();
wireHistorySearch();
wireNote();
loadLibrary();
// Due reminders are raised on open, then every ten minutes while the app is
// left running.
loadReminders(true);
setInterval(() => loadReminders(true), 600000);
// Check-ins are written on the server's clock; the page looks every minute.
loadGoals(true);
setInterval(() => loadGoals(true), 60000);
loadStanding();
paintSpeaker();
paintGreeting();
updateSend();
setStatus("IDLE");
Viz.start();
// The wave fills the space beside the sidebar, so it redraws when that changes.
new ResizeObserver(() => Viz.resize()).observe($("viz"));
loadExperts();
loadModels();
loadHealth();
loadRules();
loadSessions();
