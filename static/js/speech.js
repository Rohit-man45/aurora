"use strict";

// Speech recognition, and the "Hello Aurora" wake word.

/* ═══════════════════════════════════════════════════════════════════════════
   8.  Speech recognition
   ═══════════════════════════════════════════════════════════════════════ */

const Speech = (() => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  let rec = null, finalText = "", silenceTimer = null, recLang = "";
  let wantListening = false, paused = false, manualListening = false;
  let lastInterim = "";
  let lastSent = "", lastSentAt = 0;
  let isCommitting = false;
  let lastSeenText = "";
  let lastSpeechAt = 0;
  let silenceInterval = null;
  const supported = !!SR;

  /* Snappy pause before auto-answering (780ms silence, 220ms after ASR final). */
  const SILENCE_TIMEOUT_MS = 780;
  const STUDIO_OPEN = /\b(open|show|launch|start)\b.{0,12}\b(image studio|photo studio|studio|image editor|photo editor)\b/i;
  const STUDIO_FIND = /\b(find|locate|spot|point out|highlight|where is|where'?s)\b\s+(.+?)\s*\b(in|on)\b\s+(this|the)\s+(image|photo|picture|pic|frame)\b/i;

  function startWatchdog() {
    stopWatchdog();
    silenceInterval = setInterval(() => {
      if (!wantListening || paused || isCommitting) return;
      const current = (finalText + " " + lastInterim).trim() ||
                      (liveBubble && liveBubble.bubble && !liveBubble.committed ? liveBubble.bubble.textContent.trim() : "");
      if (current.length >= 2) {
        if (!lastSpeechAt) lastSpeechAt = Date.now();
        const elapsed = Date.now() - lastSpeechAt;
        if (elapsed >= SILENCE_TIMEOUT_MS) {
          commit(false);
        }
      }
    }, 100);
  }

  function stopWatchdog() {
    if (silenceInterval) { clearInterval(silenceInterval); silenceInterval = null; }
  }

  function hasUtterance() {
    if (isCommitting) return false;
    const text = (finalText + " " + lastInterim).replace(/\s+/g, " ").trim();
    if (text.length >= 2) return true;
    if (liveBubble && liveBubble.bubble && !liveBubble.committed && liveBubble.bubble.textContent.trim().length >= 2) return true;
    return false;
  }

  function commitNow() {
    commit(true);
  }

  function commit(force = false) {
    clearTimeout(silenceTimer);
    silenceTimer = null;
    stopWatchdog();

    if (isCommitting) return;

    try {
      let utterance = (finalText + " " + lastInterim).replace(/\s+/g, " ").trim();
      if (!utterance && liveBubble && liveBubble.bubble && !liveBubble.committed) {
        utterance = liveBubble.bubble.textContent.replace(/\s+/g, " ").trim();
      }
      finalText = "";
      lastInterim = "";
      lastSeenText = "";
      lastSpeechAt = 0;

      if (!utterance || utterance.length < 2) {
        if (liveBubble && !liveBubble.committed) {
          try { liveBubble.wrap.remove(); } catch (_) {}
          liveBubble = null;
        }
        if (wantListening && !paused) startWatchdog();
        return;
      }

      // A pending device confirmation owns the next yes or no.
      if (Dock.answersPending(utterance)) {
        pause();
        if (liveBubble && !liveBubble.committed) {
          try { liveBubble.wrap.remove(); } catch (_) {}
          liveBubble = null;
        }
        return;
      }

      // Wake word handling: strip prefix if user said "Hey Aurora, what is the weather?"
      const stripped = afterWake(utterance);
      if (stripped !== null && stripped.length > 0) {
        utterance = stripped;
      }
      // If user said ONLY the wake phrase (e.g. "Hey Aurora"):
      // Keep "Hey Aurora" so Aurora directly answers with a greeting!
      if (!utterance) {
        utterance = "Hey Aurora";
      }

      const findHit = STUDIO_FIND.exec(utterance);
      if (findHit || STUDIO_OPEN.test(utterance)) {
        pause();
        if (liveBubble && !liveBubble.committed) {
          try { liveBubble.wrap.remove(); } catch (_) {}
          liveBubble = null;
        }
        Studio.open();
        if (findHit) {
          const target = findHit[2].trim();
          setTimeout(() => Studio.find(target), 260);
        }
        return;
      }

      if (Studio.isOpen()) {
        let reply = null;
        try { reply = Studio.command(utterance); } catch (_) { reply = null; }
        if (reply === null && Studio.hasImage() && /\b(what|which|who|where|how|why|is|are|does|do|can|any)\b/i.test(utterance)) {
          Studio.askAbout(utterance); reply = true;
        }
        if (reply !== null) {
          pause();
          if (liveBubble && !liveBubble.committed) {
            try { liveBubble.wrap.remove(); } catch (_) {}
            liveBubble = null;
          }
          if (typeof reply === "string") {
            if (state.ttsEnabled) speak(reply); else toast(reply, 2000);
          }
          return;
        }
      }

      const now = Date.now();
      if (typeof isSpeaking === "function" && isSpeaking()) {
        if (typeof stopSpeaking === "function") stopSpeaking();
      }
      if (state.status === "SPEAKING") {
        setStatus("LISTENING...");
      }
      if (utterance === lastSent && now - lastSentAt < 1200) {
        if (wantListening && !paused) startWatchdog();
        return;
      }

      // Unblock busy state if previous turn settled
      state.busy = false;

      isCommitting = true;
      lastSent = utterance;
      lastSentAt = now;

      // Solidify user bubble
      if (liveBubble && liveBubble.bubble) {
        liveBubble.bubble.style.opacity = "1";
        liveBubble.bubble.textContent = utterance;
        liveBubble.committed = true;
      }

      // Keep Aurora in voice hero position if in voice-mode; otherwise ignite text stage
      if (!document.body.classList.contains("voice-mode")) ignite();

      // Pause recognizer while processing/speaking
      pause();

      sendMessage(utterance);
    } catch (err) {
      console.error("[speech] commit error:", err);
      if (wantListening && !paused) startWatchdog();
    } finally {
      setTimeout(() => { isCommitting = false; }, 350);
    }
  }
  const MEDIA_WORDS = /\b(aurora|pause|stop|resume|play|next|skip|previous|go back|louder|quieter|volume|mute|unmute|close|hide|show|video|playlist|open|search|find|remind|call|text|email)\b/i;
  let mediaHintAt = 0;

  function build() {
    if (!SR) return null;
    const r = new SR();
    r.continuous = true; r.interimResults = true;
    r.lang = recLang || navigator.language || "en-US"; r.maxAlternatives = 1;

    r.onstart = () => { if (!state.busy && state.status !== "SPEAKING") setStatus("LISTENING..."); };

    r.onresult = (ev) => {
      if (typeof isAuthenticated === "function" && !isAuthenticated()) {
        stop();
        return;
      }
      // If Aurora is currently speaking and user speaks, stop speaking so user can take turn
      if (typeof isSpeaking === "function" && isSpeaking()) {
        if (typeof stopSpeaking === "function") stopSpeaking();
      }
      if (isCommitting || state.busy) {
        finalText = ""; lastInterim = ""; return;
      }

      let finalStr = "";
      let interimStr = "";
      let hasFinal = false;

      for (let i = 0; i < ev.results.length; i++) {
        const item = ev.results[i];
        if (!item || !item[0]) continue;
        const chunk = item[0].transcript || "";
        if (item.isFinal) {
          finalStr += chunk + " ";
          hasFinal = true;
        } else {
          interimStr += chunk;
        }
      }
      finalText = finalStr;
      lastInterim = interimStr;
      const shown = (finalStr + interimStr).replace(/\s+/g, " ").trim();
      if (shown) {
        if (!document.body.classList.contains("stage-live") || document.body.classList.contains("voice-mode")) {
          if (typeof enterVoiceMode === "function") enterVoiceMode();
        }
        if (typeof setVoiceDisplay === "function" && document.body.classList.contains("voice-mode")) {
          setVoiceDisplay({ user: shown });
        }
        if (!liveBubble) liveBubble = renderUser(shown, true);
        else { liveBubble.bubble.textContent = shown; scrollDown(); }
        if (typeof updateSend === "function") updateSend();

        const norm = shown.replace(/[^\w]/g, "").toLowerCase();
        const prevNorm = lastSeenText.replace(/[^\w]/g, "").toLowerCase();

        if (norm !== prevNorm) {
          lastSeenText = shown;
          lastSpeechAt = Date.now();
          clearTimeout(silenceTimer);
          silenceTimer = setTimeout(() => commit(false), SILENCE_TIMEOUT_MS);
        } else {
          if (!lastSpeechAt) lastSpeechAt = Date.now();
          if (!silenceTimer) silenceTimer = setTimeout(() => commit(false), SILENCE_TIMEOUT_MS);
        }

        if (hasFinal) {
          clearTimeout(silenceTimer);
          silenceTimer = setTimeout(() => commit(false), 220);
        }
      }
    };

    r.onerror = (ev) => {
      console.warn("[speech] recognizer error:", ev.error);
      if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
        wantListening = false; setStatus("IDLE");
        toast("Microphone blocked — check browser permissions or use typing.", 4200);
      } else if (ev.error === "audio-capture") {
        wantListening = false; setStatus("IDLE");
        toast("No microphone was detected on this device.", 3500);
      } else if (ev.error === "no-speech") {
        if (hasUtterance()) {
          commit(false);
        }
      }
    };

    r.onend = () => {
      if (isCommitting || paused) return;
      if (hasUtterance()) {
        commit(false);
        return;
      }
      if (wantListening && !paused) {
        setTimeout(() => {
          if (!wantListening || paused || isCommitting) return;
          try {
            r.start();
          } catch (_) {
            try {
              rec = build();
              if (rec) rec.start();
            } catch (_) {}
          }
        }, 150);
      } else if (state.status === "LISTENING...") setStatus("IDLE");
    };
    return r;
  }

  function start(isManual = false) {
    if (!supported) return false;
    if (typeof isAuthenticated === "function" && !isAuthenticated()) {
      stop();
      return false;
    }
    isCommitting = false;
    if (isManual) {
      try { if (typeof VoiceQueue !== "undefined") VoiceQueue.reset(); } catch (_) {}
      state.busy = false;
    }
    wantListening = true; paused = false;
    manualListening = !!isManual;
    clearTimeout(silenceTimer);
    silenceTimer = null;
    finalText = ""; lastInterim = ""; lastSeenText = ""; lastSpeechAt = 0;
    startWatchdog();
    try {
      if (!rec) rec = build();
      rec.start();
    } catch (_) {
      try {
        rec = build();
        rec.start();
      } catch (err) {
        console.warn("[speech] start error:", err);
      }
    }
    return true;
  }
  function stop() {
    stopWatchdog();
    if (hasUtterance()) {
      commitNow();
      return;
    }
    wantListening = false; manualListening = false; paused = false; isCommitting = false;
    clearTimeout(silenceTimer);
    silenceTimer = null;
    finalText = ""; lastInterim = ""; lastSeenText = ""; lastSpeechAt = 0;
    if (liveBubble && !liveBubble.committed) {
      try { liveBubble.wrap.remove(); } catch (_) {}
      liveBubble = null;
    }
    if (rec) { try { rec.stop(); } catch (_) {} }
    if (state.status === "LISTENING...") setStatus("IDLE");
    if (typeof updateSend === "function") updateSend();
  }
  function pause() {
    paused = true;
    stopWatchdog();
    clearTimeout(silenceTimer);
    silenceTimer = null;
    finalText = ""; lastInterim = ""; lastSeenText = ""; lastSpeechAt = 0;
    if (rec) { try { rec.abort(); } catch (_) {} }
    if (typeof updateSend === "function") updateSend();
  }
  function resume() {
    isCommitting = false;
    if (typeof isAuthenticated === "function" && !isAuthenticated()) {
      wantListening = false;
      paused = false;
      if (rec) { try { rec.abort(); } catch (_) {} }
      setStatus("IDLE");
      return;
    }
    if (!wantListening) { if (state.status !== "SPEAKING") setStatus("IDLE"); return; }
    paused = false;
    finalText = ""; lastInterim = ""; lastSeenText = ""; lastSpeechAt = 0;
    clearTimeout(silenceTimer);
    silenceTimer = null;
    startWatchdog();
    try {
      if (!rec) rec = build();
      rec.start();
    } catch (_) {
      try {
        rec = build();
        rec.start();
      } catch (err) {
        setTimeout(() => {
          if (wantListening && !paused && !isCommitting) {
            try { rec = build(); rec.start(); } catch (_) {}
          }
        }, 200);
      }
    }
  }

  /** Switching language needs a fresh recogniser; the old one keeps its lang. */
  function setLang(lang) {
    if (!lang || lang === recLang) return;
    recLang = lang;
    const was = wantListening;
    if (rec) { try { rec.abort(); } catch (_) {} }
    rec = null;
    if (was) start(manualListening);
  }

  return { start, stop, pause, resume, setLang, supported, isListening: () => wantListening, hasUtterance, commitNow };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   Wake word — "Hello Aurora"

   Recognition already runs continuously; this adds a gate in front of it. In
   wake mode nothing is sent until the phrase is heard, and then whatever
   follows in the same breath is the request — "hello Aurora, play something"
   works in one go, and a bare "hello Aurora" just opens the floor.
   ═══════════════════════════════════════════════════════════════════════ */
const WAKE = /\b(?:hey|hi|hello|ok|okay|yo)\s*,?\s*(?:aurora|arora|aroura|ohrora|orora)\b/i;

/** Everything after the wake phrase, which is the actual request. */
function afterWake(text) {
  const m = WAKE.exec(text || "");
  if (!m) return null;
  return (text.slice(m.index + m[0].length) || "").replace(/^[\s,.:;!?-]+/, "").trim();
}

/* ── Viewer dock: the page does the doing ─────────────────────────────────
   Every "play", "open", "add to calendar" resolves to something this panel
   shows or the browser opens. Nothing on the device is touched, no
   permission is ever requested, and it behaves the same on every platform
   because it is only a web page doing web-page things.                     */
const YES = /^\s*(yes|yeah|yep|yup|sure|ok|okay|go ahead|do it|please do|confirm|correct)\b/i;
const NO = /^\s*(no|nope|don'?t|cancel|stop|never mind|nevermind|forget it)\b/i;
