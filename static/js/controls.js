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

// ── Camera: "+" → Take a photo opens it; the shutter asks about the frame ─
async function takePhoto() {
  await unlock();
  if (!Camera.isOpen()) await Camera.open();
}

function sendCameraFrame() {
  const shot = Camera.capture();
  if (!shot.ok) { toast(shot.why, 3200); return; }
  state.pendingImage = shot.base64;
  const typed = $("typeInput").value.trim();
  $("typeInput").value = "";
  resizeComposer();
  sendMessage(typed || "What do you see in this photo?");
}

// ── Files: "+" → Upload a file, or drop one anywhere ─────────────────────
function attachFile(file) {
  if (!file) return;
  ignite();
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
  const ready = !!($("typeInput").value.trim() || state.pendingFile || state.pendingImage);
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
  await unlock();
  const input = $("typeInput");
  const text = input.value.trim();
  if (!text && !state.pendingImage && !state.pendingFile) return;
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

const PLUS_ACTIONS = {
  file:    async () => { await unlock(); $("fileInput").click(); },
  camera:  takePhoto,
  studio:  () => Studio.open(),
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

$("pipShot").addEventListener("click", (e) => { e.stopPropagation(); sendCameraFrame(); });
$("pipClose").addEventListener("click", (e) => { e.stopPropagation(); Camera.close(); });

// ── Suggestions on the empty screen ─────────────────────────────────────
$("emptyState").addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  await unlock();
  if (b.dataset.act === "file") $("fileInput").click();
  else sendMessage(b.dataset.say);
});

function paintGreeting() {
  const h = new Date().getHours();
  $("greeting").textContent = h < 5 ? "Still up? How can I help?"
    : h < 12 ? "Good morning. How can I help?"
    : h < 18 ? "Good afternoon. How can I help?" : "Good evening. How can I help?";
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
  if (stopSpeaking("Stopped")) return;
  await unlock();
  if (Speech.isListening()) { Speech.stop(); Audio.stopMic(); setStatus("IDLE"); toast("Microphone off", 1500); }
  else await startVoice();
  paintMic();
}

$("micBtn").addEventListener("click", toggleListening);
$("statusChip").addEventListener("click", () => {
  if (!stopSpeaking("Stopped") && Speech.isListening()) toggleListening();
});

document.addEventListener("keydown", (e) => {
  const typing = /^(INPUT|TEXTAREA)$/.test((e.target && e.target.tagName) || "")
    || (e.target && e.target.isContentEditable);
  if (e.key === "Escape") { closeMenus(); if (!Studio.isOpen()) stopSpeaking("Stopped"); return; }
  if (e.code === "Space" && !typing && isSpeaking()) { e.preventDefault(); stopSpeaking("Stopped"); return; }
  // ⌘/Ctrl + Shift + O: new chat. "/" jumps to the message box.
  if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === "o") { e.preventDefault(); newChat(); return; }
  if (e.key === "/" && !typing) { e.preventDefault(); $("typeInput").focus(); }
});
