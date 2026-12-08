"use strict";

// The composer, the + menu, the mic, menus and keyboard shortcuts.

/* ═══════════════════════════════════════════════════════════════════════════
   11. Controls
   ═══════════════════════════════════════════════════════════════════════ */

// ── Voice replies on or off (Settings, and the chat menu) ──────────────
function paintSpeaker() {
  const v = $("voiceState");
  if (v) v.textContent = state.ttsEnabled ? "On" : "Off";
}

function setVoiceReplies(on) {
  state.ttsEnabled = on;
  prefs.tts = on; savePrefs();
  paintSpeaker();
  if (!on) {
    try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch (_) {}
    try { ttsAudio.pause(); ttsAudio.currentTime = 0; } catch (_) {}
    VoiceQueue.reset();
    if (state.status === "SPEAKING") afterSpeaking();
  }
  toast(on ? "Replies will be read aloud" : "Replies will not be read aloud", 1600);
}

// ── Camera: "+" → Take a photo opens it; clicking again or shutter snaps ─
async function takePhoto() {
  await unlock();
  if (!Camera.isOpen()) {
    await Camera.open();
  } else {
    sendCameraFrame();
  }
}

let lastShotAt = 0;
function sendCameraFrame() {
  const now = Date.now();
  if (now - lastShotAt < 800) return;
  lastShotAt = now;
  const shot = Camera.capture();
  if (!shot.ok) { toast(shot.why, 3200); return; }
  const typed = $("typeInput").value.trim();
  if (typed) {
    state.pendingImage = shot.base64;
    $("typeInput").value = "";
    resizeComposer();
    sendMessage(typed);
  } else {
    attachImage(shot.base64, "Camera photo");
    toast("Photo attached — ask Aurora about it or press Send.", 2400);
  }
}

function attachImage(base64OrUrl, name) {
  if (!base64OrUrl) return;
  exitVoiceMode(true);
  state.pendingImage = base64OrUrl;
  const src = base64OrUrl.startsWith("data:") ? base64OrUrl : ("data:image/jpeg;base64," + base64OrUrl);
  Vessel.show(name || "Photo", "Image attached", src);
  $("typeInput").placeholder = "Ask about this photo…";
  $("typeInput").focus();
  updateSend();
}

// ── Files: "+" → Upload a file, or drop one anywhere ─────────────────────
function attachFile(file) {
  if (!file) return;
  exitVoiceMode(true);
  state.pendingFile = file;
  const kb = file.size < 1024 * 1024
    ? Math.max(1, Math.round(file.size / 1024)) + " KB"
    : (file.size / 1048576).toFixed(1) + " MB";
  Vessel.show(file.name, kb);
  $("typeInput").placeholder = "Ask about " + file.name;
  $("typeInput").focus();
  updateSend();
}

function clearAttachment() {
  state.pendingFile = null;
  state.pendingImage = null;
  Vessel.hide();
  $("typeInput").placeholder = "Message Aurora";
  updateSend();
}
$("vesselX").addEventListener("click", clearAttachment);

$("fileInput").addEventListener("change", (e) => {
  const f = e.target.files && e.target.files[0];
  if (f) attachFile(f);
  e.target.value = "";
});

let dragDepth = 0;
window.addEventListener("dragenter", (e) => {
  e.preventDefault(); dragDepth++; $("dropVeil").classList.add("on");
});
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("dragleave", (e) => {
  e.preventDefault(); dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) $("dropVeil").classList.remove("on");
});
window.addEventListener("drop", (e) => {
  e.preventDefault(); dragDepth = 0; $("dropVeil").classList.remove("on");
  const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
  if (f) attachFile(f);
});

// ── The composer: Enter sends, Shift+Enter is a new line, it grows ──────
function resizeComposer() {
  const t = $("typeInput");
  t.style.height = "auto";
  t.style.height = Math.min(t.scrollHeight, 200) + "px";
}

function updateSend() {
  const ready = !!(
    $("typeInput").value.trim() ||
    state.pendingFile ||
    state.pendingImage ||
    (typeof Speech !== "undefined" && Speech.hasUtterance && Speech.hasUtterance())
  );
  $("sendBtn").disabled = !ready;
}

$("typeInput").addEventListener("input", () => { resizeComposer(); updateSend(); });
new ResizeObserver(() => document.documentElement.style.setProperty(
  "--composer-h", $("composer").offsetHeight + "px")).observe($("composer"));
$("typeInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("typeForm").requestSubmit();
  }
});

$("typeForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (typeof isAuthenticated === "function" && !isAuthenticated()) return;
  await unlock();
  if (typeof Speech !== "undefined" && Speech.hasUtterance && Speech.hasUtterance()) {
    Speech.commitNow();
    return;
  }
  const input = $("typeInput");
  const text = input.value.trim();
  if (!text && !state.pendingImage && !state.pendingFile) return;
  exitVoiceMode(true);
  input.value = "";
  input.placeholder = "Message Aurora";
  resizeComposer();
  sendMessage(text);
  updateSend();
});

// ── Menus: "+" and the chat options. One open at a time. ────────────────
function closeMenus() {
  ["plusMenu", "chatMenu"].forEach((id) => { $(id).hidden = true; });
  ["plusBtn", "chatMenuBtn"].forEach((id) => $(id).setAttribute("aria-expanded", "false"));
}

function toggleMenu(menuId, btnId) {
  const opening = $(menuId).hidden;
  closeMenus();
  $(menuId).hidden = !opening;
  $(btnId).setAttribute("aria-expanded", String(opening));
}

$("plusBtn").addEventListener("click", (e) => { e.stopPropagation(); toggleMenu("plusMenu", "plusBtn"); });
$("chatMenuBtn").addEventListener("click", (e) => { e.stopPropagation(); toggleMenu("chatMenu", "chatMenuBtn"); });
document.addEventListener("click", closeMenus);

function triggerMediaPrompt(kind) {
  exitVoiceMode(true);
  const isMusic = kind === "music";
  // Hint via Aurora's glowing palette wave
  if (typeof Viz !== "undefined" && Viz.setPalette) {
    Viz.setPalette(isMusic
      ? ["95,230,192", "125,211,252", "196,181,253", "250,190,115"]
      : ["245,108,124", "196,181,253", "125,211,252", "95,230,192"]);
  }
  const msg = isMusic
    ? "Which song or artist would you like to play, or what would you like to know about music?"
    : "What video would you like to watch on YouTube, or what would you like to know about it?";
  if (typeof renderAI === "function") renderAI(msg, "", null);
  if (state.ttsEnabled && typeof speak === "function") speak(msg);
  const input = $("typeInput");
  if (input) {
    input.placeholder = isMusic ? "Play a song or ask about music…" : "Watch or ask about a YouTube video…";
    input.focus();
  }
}

const PLUS_ACTIONS = {
  file:    async () => { await unlock(); $("fileInput").click(); },
  camera:  takePhoto,
  studio:  () => Studio.open(),
  music:   () => triggerMediaPrompt("music"),
  video:   () => triggerMediaPrompt("video"),
  library: () => $("libFile").click(),
  web:     () => setConnector("web", !state.webOn),
};
$("plusMenu").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-act]");
  if (b) { closeMenus(); PLUS_ACTIONS[b.dataset.act](); }
});

const CHAT_ACTIONS = {
  note:   () => openNote(),
  voice:  () => setVoiceReplies(!state.ttsEnabled),
  delete: () => deleteChat(state.sessionId),
};
$("chatMenu").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  // Deleting takes a second click, like deleting from the sidebar.
  if (b.dataset.act === "delete" && !b.classList.contains("armed")) {
    e.stopPropagation();
    b.classList.add("armed"); b.textContent = "Click again to delete";
    setTimeout(() => { b.classList.remove("armed"); b.textContent = "Delete chat"; }, 3000);
    return;
  }
  closeMenus();
  CHAT_ACTIONS[b.dataset.act]();
});

["pointerdown", "mousedown", "touchstart"].forEach((evt) => {
  $("pipShot").addEventListener(evt, (e) => { e.stopPropagation(); }, { passive: false });
  $("pipClose").addEventListener(evt, (e) => { e.stopPropagation(); }, { passive: false });
});
$("pipShot").addEventListener("click", (e) => { e.stopPropagation(); sendCameraFrame(); });
$("pipClose").addEventListener("click", (e) => { e.stopPropagation(); Camera.close(); });

// ── Suggestions on the empty screen ─────────────────────────────────────
$("emptyState").addEventListener("click", async (e) => {
  if (typeof isAuthenticated === "function" && !isAuthenticated()) return;
  const b = e.target.closest("button");
  if (!b) return;
  await unlock();
  exitVoiceMode(true);
  if (b.dataset.act === "file") $("fileInput").click();
  else sendMessage(b.dataset.say);
});

function paintGreeting() {
  const h = new Date().getHours();
  const base = h < 5 ? "Still up?" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  const who = state.user && state.user.name ? state.user.name.trim() : "";
  const lead = h < 5
    ? (who ? ("Still up, " + who + "? How can I help?") : "Still up? How can I help?")
    : (who ? (base + ", " + who + ". How can I help?") : (base + ". How can I help?"));
  $("greeting").textContent = lead;
}

/* Cut Aurora off mid-sentence: the status pill, the mic, Escape, or the
   spacebar when you are not typing. The mic is not left open while she
   speaks (that is the echo loop), so stopping is a deliberate gesture. */
function stopSpeaking(why) {
  if (!isSpeaking()) return false;
  VoiceQueue.reset();
  try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch (_) {}
  setStatus("IDLE");
  Speech.resume();
  if (why) toast(why, 1400);
  return true;
}

function isSpeaking() {
  if (state.status === "SPEAKING") return true;
  try { return !!(window.speechSynthesis && window.speechSynthesis.speaking); }
  catch (_) { return false; }
}

async function toggleListening() {
  if (typeof isAuthenticated === "function" && !isAuthenticated()) {
    try { Speech.stop(); Audio.stopMic(); } catch (_) {}
    toast("Sign in first to use voice.", 1800);
    return;
  }
  const wasSpeaking = isSpeaking();
  if (wasSpeaking) stopSpeaking();
  await unlock();
  if (Speech.isListening() && !wasSpeaking) {
    if (typeof Speech.hasUtterance === "function" && Speech.hasUtterance()) {
      Speech.commitNow();
    } else {
      Speech.stop();
      Audio.stopMic();
      setStatus("IDLE");
      toast("Microphone off", 1500);
    }
  } else {
    enterVoiceMode();
    await startVoice(true);
  }
  paintMic();
}

$("micBtn").addEventListener("click", toggleListening);
if ($("voiceMicBtn")) $("voiceMicBtn").addEventListener("click", toggleListening);
if ($("chatCornerBtn")) $("chatCornerBtn").addEventListener("click", () => {
  exitVoiceMode(true);
  const input = $("typeInput");
  if (input) input.focus();
});
$("statusChip").addEventListener("click", () => {
  if (!stopSpeaking("Stopped") && Speech.isListening()) toggleListening();
});

document.addEventListener("keydown", (e) => {
  if (typeof isAuthenticated === "function" && !isAuthenticated()) return;
  const typing = /^(INPUT|TEXTAREA)$/.test((e.target && e.target.tagName) || "")
    || (e.target && e.target.isContentEditable);
  if (e.key === "Escape") { closeMenus(); if (!Studio.isOpen()) stopSpeaking("Stopped"); return; }
  if (e.code === "Space" && !typing && isSpeaking()) { e.preventDefault(); stopSpeaking("Stopped"); return; }
  // ⌘/Ctrl + Shift + O: new chat. "/" jumps to the message box.
  if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === "o") { e.preventDefault(); newChat(); return; }
  if (e.key === "/" && !typing) { e.preventDefault(); $("typeInput").focus(); }
});
