"use strict";

// Aurora's voice: speaking replies sentence by sentence.

/* ═══════════════════════════════════════════════════════════════════════════
   9.  Voice output
   ═══════════════════════════════════════════════════════════════════════ */

const ttsAudio = new window.Audio();
ttsAudio.preload = "auto";

const PREMIUM_VOICES = [
  "Google US English (Natural)", "Microsoft Jenny Online (Natural)",
  "Microsoft Aria Online (Natural)", "Samantha (Enhanced)", "Ava (Premium)",
  "Google US English", "Samantha", "Ava", "Serena", "Allison", "Microsoft Aria"
];

let cachedVoice = null;
function pickVoice() {
  if (cachedVoice) return cachedVoice;
  const voices = window.speechSynthesis ? window.speechSynthesis.getVoices() : [];
  if (!voices.length) return null;
  for (const name of PREMIUM_VOICES) {
    const v = voices.find((vo) => vo.name === name) || voices.find((vo) => vo.name.indexOf(name) !== -1);
    if (v) { cachedVoice = v; return v; }
  }
  cachedVoice = voices.find((v) => v.localService === false && /^en/.test(v.lang || ""))
             || voices.find((v) => /^en/.test(v.lang || "")) || voices[0];
  return cachedVoice;
}
if (window.speechSynthesis) {
  window.speechSynthesis.onvoiceschanged = () => { cachedVoice = null; pickVoice(); };
}

function afterSpeaking() { setStatus("IDLE"); Speech.resume(); }

function speakingEngine(label) {
  const el = $("mVoice");
  if (!el) return;
  el.textContent = label;
  el.style.color = label === "neural" ? "#a1a1aa" : "#fbbf24";
}

function cleanSpeechText(text) {
  return String(text || "")
    .replace(/```[\s\S]*?```|~~~[\s\S]*?~~~/g, " ")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[\s*\d+(?:\s*,\s*\d+)*\s*\]/g, "")
    .replace(/^[ \t]*(?:[-*+\u2022\u2023\u25e6]|\d{1,2}[.)])[ \t]+/gm, "")
    .replace(/^[ \t]*#{1,6}[ \t]*/gm, "")
    .replace(/\*\*|\*|`|~~/g, "")
    .replace(/(^|\W)_{1,2}(?=\S)|(?<=\S)_{1,2}(?=$|\W)/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

function ttsUrl(text) {
  return API + "/api/tts?text=" + encodeURIComponent(text) +
         (state.voice ? "&voice=" + encodeURIComponent(state.voice) : "");
}

/* Neural synthesis costs ~1-2s of network round trip no matter how short the
   text is, so the only way to make speech feel instant is to start it before
   the reply has finished arriving. VoiceQueue accepts sentences as the model
   emits them, begins downloading each immediately (browsers fetch in
   parallel), and plays them back in order. By the time the text has finished
   rendering the first clip is usually buffered and starts with no wait. */
const VoiceQueue = (() => {
  let items = [];          // { text, audio, played }
  let playing = false;
  let closed = true;
  let idle = null;         // resolve for whoever awaits completion
  /* Every reset starts a new generation. A pump left awaiting the previous
     reply's clip resumes when reset() clears that clip's src (which fires
     onerror), and without this token it would carry on draining the NEW
     turn's queue alongside the current pump — two players, one queue, every
     sentence spoken twice. */
  let gen = 0;

  function reset() {
    gen++;
    items.forEach((it) => { try { it.audio.pause(); it.audio.src = ""; } catch (_) {} });
    items = []; playing = false; closed = true;
    if (idle) { const f = idle; idle = null; f(); }
  }

  function open() {
    reset();
    if (typeof VoiceCaption !== "undefined") VoiceCaption.reset();
    closed = false;
    return new Promise((res) => { idle = res; });
  }

  /** Queue a sentence and start fetching it right away. */
  function push(text) {
    const t = cleanSpeechText(text);
    if (!t || closed) return;
    const a = new window.Audio();
    a.preload = "auto";
    a.src = ttsUrl(t);          // download begins now, in parallel
    items.push({ text: t, audio: a, played: false });
    pump();
  }

  function close() { closed = true; pump(); }

  async function pump() {
    if (playing) return;
    const mine = gen;
    const next = items.find((it) => !it.played);
    if (!next) {
      if (closed && idle) { const f = idle; idle = null; f(); }
      return;
    }
    playing = true;
    next.played = true;
    const stale = () => mine !== gen;
    try {
      await Audio.ensureContext();
      if (stale()) return;
      Audio.attachElement(next.audio);
      // Wait for the neural MP3 stream to buffer enough to play (up to 4.5s)
      // instead of timing out in 160ms and falling back to robotic browser TTS.
      if (next.audio.readyState < 2) {
        await new Promise((res, rej) => {
          let settled = false;
          const cleanup = () => {
            clearTimeout(t);
            next.audio.removeEventListener("canplay", onReady);
            next.audio.removeEventListener("loadeddata", onReady);
            next.audio.removeEventListener("error", onErr);
          };
          const onReady = () => { if (!settled) { settled = true; cleanup(); res(); } };
          const onErr = () => { if (!settled) { settled = true; cleanup(); rej(new Error("Audio load error")); } };
          const t = setTimeout(onReady, 8500);
          next.audio.addEventListener("canplay", onReady);
          next.audio.addEventListener("loadeddata", onReady);
          next.audio.addEventListener("error", onErr);
        });
      }
      if (stale()) return;
      await next.audio.play();
      speakingEngine("neural");
      if (typeof VoiceCaption !== "undefined") VoiceCaption.onClipStart(next.audio, next.text);
      await new Promise((done, fail) => {
        if (next.audio.ended || stale()) return done();
        let timer = null;
        const cleanup = () => {
          if (timer) clearTimeout(timer);
          next.audio.removeEventListener("ended", onEnd);
          next.audio.removeEventListener("error", onErr);
        };
        const onEnd = () => { cleanup(); done(); };
        const onErr = () => { cleanup(); fail(new Error("Neural audio playback failed")); };
        next.audio.addEventListener("ended", onEnd);
        next.audio.addEventListener("error", onErr);
        const maxWait = Math.max(3000, ((next.audio.duration && isFinite(next.audio.duration)) ? next.audio.duration * 1200 : 12000));
        timer = setTimeout(() => { cleanup(); done(); }, maxWait);
      });
      if (typeof VoiceCaption !== "undefined") VoiceCaption.onClipEnd(next.text);
    } catch (err) {
      if (stale()) return;
      console.warn("[tts] clip failed:", err);
      // Even on fallback, keep captions synced and visible.
      if (typeof VoiceCaption !== "undefined") VoiceCaption.onClipStart(null, next.text);
      speakingEngine("browser");
      await new Promise((done) => {
        if (!window.speechSynthesis) return done();
        const u = new SpeechSynthesisUtterance(next.text);
        const v = pickVoice();
        if (v) { u.voice = v; u.lang = v.lang; }
        u.rate = 1.02; u.pitch = 0.98;
        u.onend = done; u.onerror = done;
        window.speechSynthesis.speak(u);
      });
      if (typeof VoiceCaption !== "undefined") VoiceCaption.onClipEnd(next.text);
    } finally {
      // Must run on every exit, or a retired generation leaves the queue
      // flagged as playing and nothing ever starts again.
      playing = false;
    }
    if (!stale()) pump();
  }

  return { open, push, close, reset, isActive: () => !closed || playing };
})();

/** Split on sentence boundaries, merging fragments too short to be worth a trip. */
function sentencesOf(text) {
  const raw = (text.match(/[^.!?…]+[.!?…]+["')\]]*\s*|[^.!?…]+$/g) || [text]);
  const out = [];
  for (const piece of raw) {
    const p = piece.trim();
    if (!p) continue;
    if (out.length && out[out.length - 1].length < 28) out[out.length - 1] += " " + p;
    else out.push(p);
  }
  // Split a long opening sentence so the first request is short and starts sooner.
  if (out.length && out[0].length > 70) {
    const m = out[0].match(/^[\s\S]{18,}?[,;:—–]\s/);
    if (m) out.splice(0, 1, m[0].trim(), out[0].slice(m[0].length).trim());
  }
  return out.filter(Boolean);
}

async function speak(text) {
  if (typeof isAuthenticated === "function" && !isAuthenticated()) return;
  if (!state.ttsEnabled || !text) {
    setStatus(Speech.isListening() ? "LISTENING..." : "IDLE"); Speech.resume(); return;
  }
  Speech.pause();
  setStatus("SPEAKING");
  const done = VoiceQueue.open();
  sentencesOf(text).forEach((sn) => VoiceQueue.push(sn));
  VoiceQueue.close();
  await done;
  afterSpeaking();
}
