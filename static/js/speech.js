"use strict";

// Speech recognition, and the "Hello Aurora" wake word.

/* ═══════════════════════════════════════════════════════════════════════════
   8.  Speech recognition
   ═══════════════════════════════════════════════════════════════════════ */

const Speech = (() => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  let rec = null, finalText = "", silenceTimer = null, recLang = "";
  let wantListening = false, paused = false;
  let lastInterim = "";
  let lastSent = "", lastSentAt = 0;
  const supported = !!SR;

  /* How long to wait after the last word before treating a turn as finished.
     A flat second cuts people off constantly: an ordinary pause while choosing
     a word runs well past it, and the half-sentence gets answered. The wait
     stretches when the phrase is plainly unfinished — a trailing conjunction,
     preposition or comma — and when only a word or two has been heard. */
  const HANG_BASE = 1800, HANG_UNFINISHED = 3200, HANG_SHORT = 2600;
  const TRAILING = new RegExp("\\b(a|an|and|or|but|so|if|is|are|was|were|the|to|of|for|" +
    "with|my|our|your|his|her|their|its|i|it|that|this|these|those|about|like|from|" +
    "then|than|as|at|in|on|by|do|does|did|can|could|should|would|will|shall|may|" +
    "might|have|has|had|because|when|while|who|whom|whose|which|what|how|why|" +
    "very|really|just|some|any|no|not)$", "i");

  function endpointDelay(text) {
    const t = (text || "").trim();
    if (!t) return HANG_BASE;
    if (/[,;:\u2014\u2013-]$/.test(t) || TRAILING.test(t)) return HANG_UNFINISHED;
    if (t.split(/\s+/).length <= 2) return HANG_SHORT;
    return HANG_BASE;
  }

  /* Commit whatever has been heard. Chrome delivers the final version of
     whatever was still interim a moment AFTER the turn is submitted; letting
     those land would append the same words to a freshly cleared buffer and
     send — and have Aurora answer — the identical question twice. abort()
     throws that tail away, and the dedupe window catches whatever slips past
     a recogniser restart. */
  // Voice entry to the studio: "open the image studio", "find the mouse in
  // this photo". The find phrasings carry their own target, so they open the
  // panel AND run the search rather than becoming a chat message.
  const STUDIO_OPEN = /\b(open|show|launch|start)\b.{0,12}\b(image studio|photo studio|studio|image editor|photo editor)\b/i;
  const STUDIO_FIND = /\b(find|locate|spot|point out|highlight|where is|where'?s)\b\s+(.+?)\s*\b(in|on)\b\s+(this|the)\s+(image|photo|picture|pic|frame)\b/i;

  function commit() {
    const utterance = (finalText + " " + lastInterim).replace(/\s+/g, " ").trim();
    finalText = ""; lastInterim = "";
    if (utterance.length < 2) return;

    // A pending device confirmation owns the next yes or no.
    if (Dock.answersPending(utterance)) {
      if (rec) { try { rec.abort(); } catch (_) {} }
      if (liveBubble) { try { liveBubble.wrap.remove(); } catch (_) {} liveBubble = null; }
      return;
    }

    // Wake mode: nothing leaves this function until the phrase is heard.
    let spoken = utterance;
    if (prefs.wakeWord) {
      const rest = afterWake(utterance);
      if (rest === null) {
        if (liveBubble) { try { liveBubble.wrap.remove(); } catch (_) {} liveBubble = null; }
        finalText = ""; lastInterim = "";
        return;                       // not addressed to Aurora
      }
      if (!rest) {
        // "Hello Aurora" on its own: acknowledge and wait for the request.
        if (liveBubble) { try { liveBubble.wrap.remove(); } catch (_) {} liveBubble = null; }
        setStatus("LISTENING...");
        if (state.ttsEnabled) speak("I am listening.");
        else toast("Listening…", 1600);
        return;
      }
      spoken = rest;
      utterance = rest;
    }

    const findHit = STUDIO_FIND.exec(utterance);
    if (findHit || STUDIO_OPEN.test(utterance)) {
      if (rec) { try { rec.abort(); } catch (_) {} }
      if (liveBubble) { try { liveBubble.wrap.remove(); } catch (_) {} liveBubble = null; }
      Studio.open();
      if (findHit) {
        const target = findHit[2].trim();
        setTimeout(() => Studio.find(target), 260);
      }
      return;
    }

    // With the studio open, speech drives the panel. Anything that is not a
    // command falls through untouched and becomes a normal question, so you
    // can still just talk to Aurora about the picture.
    if (Studio.isOpen()) {
      let reply = null;
      try { reply = Studio.command(utterance); } catch (_) { reply = null; }
      // A question about the open photo is answered in the studio, by the
      // vision model, rather than in a chat hidden behind it.
      if (reply === null && Studio.hasImage() && /\b(what|which|who|where|how|why|is|are|does|do|can|any)\b/i.test(utterance)) {
        Studio.askAbout(utterance); reply = true;
      }
      if (reply !== null) {                       // null means "not a command"
        if (rec) { try { rec.abort(); } catch (_) {} }
        if (liveBubble) { try { liveBubble.wrap.remove(); } catch (_) {} liveBubble = null; }
        if (typeof reply === "string") {
          if (state.ttsEnabled) speak(reply); else toast(reply, 2000);
        }
        return;
      }
    }

    if (rec) { try { rec.abort(); } catch (_) {} }

    // With a song or a video audible, the microphone hears the lyrics too.
    // While media plays, only player words or "Aurora …" get through; the
    // rest is the speaker, not the person.
    if (!prefs.wakeWord && Dock.mediaPlaying() && !MEDIA_WORDS.test(utterance)) {
      if (liveBubble) { try { liveBubble.wrap.remove(); } catch (_) {} liveBubble = null; }
      if (Date.now() - mediaHintAt > 60000) {
        toast("Music is playing — say \"Aurora\" first, or pause it.", 3000);
        mediaHintAt = Date.now();
      }
      return;
    }

    const now = Date.now();
    if (state.busy || state.status === "SPEAKING"
        || (utterance === lastSent && now - lastSentAt < 4000)) {
      // Discarded: drop the interim bubble so it cannot be mistaken for a
      // question that was actually asked.
      if (liveBubble) { try { liveBubble.wrap.remove(); } catch (_) {} liveBubble = null; }
      return;
    }
    lastSent = utterance; lastSentAt = now;
    sendMessage(utterance);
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
      // Never transcribe Aurora's own voice coming back through the speakers,
      // and never start a second turn on top of one already in flight.
      if (state.busy || state.status === "SPEAKING") { finalText = ""; lastInterim = ""; return; }

      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const chunk = ev.results[i][0].transcript;
        if (ev.results[i].isFinal) finalText += chunk + " "; else interim += chunk;
      }
      lastInterim = interim;
      const shown = (finalText + interim).trim();
      if (shown) {
        ignite();                       // speech detected: leave the launch lens
        if (!liveBubble) liveBubble = renderUser(shown, true);
        else { liveBubble.bubble.textContent = shown; scrollDown(); }
      }
      clearTimeout(silenceTimer);
      silenceTimer = setTimeout(commit, endpointDelay(shown));
    };

    r.onerror = (ev) => {
      if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
        wantListening = false; setStatus("IDLE");
        toast("Microphone blocked — use the keyboard button to type.", 4200);
      }
    };

    r.onend = () => {
      if (wantListening && !paused) {
        try { r.start(); } catch (_) { setTimeout(() => { try { r.start(); } catch (_) {} }, 320); }
      } else if (state.status === "LISTENING...") setStatus("IDLE");
    };
    return r;
  }

  function start() {
    if (!supported) return false;
    if (!rec) rec = build();
    wantListening = true; paused = false;
    try { rec.start(); } catch (_) {}
    return true;
  }
  function stop() {
    wantListening = false; clearTimeout(silenceTimer); finalText = ""; lastInterim = "";
    if (rec) { try { rec.stop(); } catch (_) {} }
    if (state.status === "LISTENING...") setStatus("IDLE");
  }
  function pause() {
    paused = true; clearTimeout(silenceTimer);
    finalText = ""; lastInterim = "";
    // abort(), not stop(): stop() flushes the audio still in the recogniser as
    // final results, which arrive while Aurora is answering and queue up a
    // duplicate turn the moment listening resumes.
    if (rec) { try { rec.abort(); } catch (_) {} }
  }
  function resume() {
    if (!wantListening) { if (state.status !== "SPEAKING") setStatus("IDLE"); return; }
    paused = false; finalText = ""; lastInterim = "";
    clearTimeout(silenceTimer);
    if (!rec) rec = build();
    try { rec.start(); } catch (_) { setTimeout(() => { try { rec.start(); } catch (_) {} }, 300); }
  }

  /** Switching language needs a fresh recogniser; the old one keeps its lang. */
  function setLang(lang) {
    if (!lang || lang === recLang) return;
    recLang = lang;
    const was = wantListening;
    if (rec) { try { rec.abort(); } catch (_) {} }
    rec = null;
    if (was) start();
  }

  return { start, stop, pause, resume, setLang, supported, isListening: () => wantListening };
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
