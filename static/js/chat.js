"use strict";

// The conversation: drawing messages, sending a turn, reading the streamed reply.

/* ═══════════════════════════════════════════════════════════════════════════
   4.  Conversation rendering
   ═══════════════════════════════════════════════════════════════════════ */

function scrollDown() {
  requestAnimationFrame(() => { scroller.scrollTop = scroller.scrollHeight; });
}

let liveBubble = null;

function renderUser(text, live, image) {
  const wrap = document.createElement("div");
  wrap.className = "msg-row msg-row-user msg-in";
  const b = document.createElement("div");
  b.className = "lg-tint user-bubble";
  if (image) {
    const src = image.startsWith("data:") ? image : ("data:image/jpeg;base64," + image);
    const img = document.createElement("img");
    img.className = "user-thumb";
    img.src = src;
    img.alt = "Captured photo";
    img.addEventListener("click", () => {
      if (typeof Dock !== "undefined" && Dock.lightbox) {
        Dock.lightbox({ title: "Photo", url: src, thumb: src, source: "Attached" });
      }
    });
    b.appendChild(img);
  }
  if (text) {
    const span = document.createElement("span");
    span.textContent = text;
    b.appendChild(span);
  }
  if (live) b.style.opacity = ".62";
  wrap.appendChild(b);
  thread.appendChild(wrap);
  scrollDown();
  return { wrap, bubble: b };
}

function renderThinking() {
  const wrap = document.createElement("div");
  wrap.className = "msg-row msg-row-ai msg-in";
  wrap.innerHTML = '<div class="dot-typing"><span></span><span></span><span></span></div>';
  thread.appendChild(wrap);
  scrollDown();
  return wrap;
}

const ICON_UP = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M7 22V11l5-9a2.5 2.5 0 0 1 2.4 3.2L13.5 9H19a2.5 2.5 0 0 1 2.4 3.2l-2 7A3 3 0 0 1 16.5 22z"/><path d="M7 11H4a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h3"/></svg>';
const ICON_DOWN = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M17 2v11l-5 9a2.5 2.5 0 0 1-2.4-3.2L10.5 15H5a2.5 2.5 0 0 1-2.4-3.2l2-7A3 3 0 0 1 7.5 2z"/><path d="M17 13h3a1 1 0 0 0 1-1V3a1 1 0 0 0-1-1h-3"/></svg>';
const ICON_COPY = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
const ICON_CHECK = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#7dd3fc" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
const ICON_SPEAK = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/></svg>';

/** Attach the reaction row and correction editor to an existing message. */
const FILE_ICONS = {
  pdf: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><path d="M8 15h1.5a1.5 1.5 0 0 0 0-3H8v6"/><path d="M14 18v-6h1.5a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2z"/></svg>',
  docx: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><path d="M8 13l1.5 5L11 14l1.5 4L14 13"/></svg>',
  gif: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M11 10.5A2.5 2.5 0 1 0 11 14h1v-2"/><path d="M14.5 9.5v5M17 9.5h3M17 12h2"/></svg>',
  file: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>',
};

function prettyBytes(n) {
  if (!n) return "";
  return n < 1024 ? n + " B"
       : n < 1048576 ? (n / 1024).toFixed(0) + " KB"
       : (n / 1048576).toFixed(1) + " MB";
}

/** A thing an agent made, as something you can actually open. */
function fileCard(f) {
  const image = ["jpg", "png", "gif"].includes(f.kind);
  const card = document.createElement("div");
  card.className = "file-card" + (image ? " is-image" : "");
  if (image) {
    const img = document.createElement("img");
    img.className = "file-preview";
    img.src = API + f.url + "?download=0";
    img.alt = f.name;
    img.addEventListener("click", () => Dock.lightbox({
      title: f.name, url: API + f.url + "?download=0",
      thumb: API + f.url + "?download=0", source: "Made here" }));
    card.appendChild(img);
  }
  const row = document.createElement("div");
  row.className = "file-row";
  row.innerHTML =
    '<span class="file-ico">' + (FILE_ICONS[f.kind] || FILE_ICONS.file) + "</span>"
    + '<span class="file-meta"><span class="file-name">' + escapeHtml(f.name) + "</span>"
    + '<span class="file-sub">' + f.kind.toUpperCase()
    + (f.bytes ? " · " + prettyBytes(f.bytes) : "") + "</span></span>";
  const get = document.createElement("a");
  get.className = "file-get press";
  get.href = API + f.url;
  get.setAttribute("download", f.name);
  get.textContent = image ? "Save" : "Download";
  row.appendChild(get);
  card.appendChild(row);
  return card;
}

function decorateAI(wrap, text, userMsg, meta) {
  const row = document.createElement("div");
  row.className = "react-row";

  const up = document.createElement("button");
  up.className = "react-btn"; up.innerHTML = ICON_UP; up.title = "Good response";
  const down = document.createElement("button");
  down.className = "react-btn"; down.innerHTML = ICON_DOWN; down.title = "Teach a correction";
  const copy = document.createElement("button");
  copy.className = "react-btn"; copy.innerHTML = ICON_COPY; copy.title = "Copy response";
  const listen = document.createElement("button");
  listen.className = "react-btn"; listen.innerHTML = ICON_SPEAK; listen.title = "Read aloud";
  row.append(up, down, copy, listen);

  // Something an agent made this turn: a PDF, a meme, a GIF. An image is
  // shown; anything else is a card you can open or save. A file that only
  // exists as a sentence saying it exists is not a deliverable.
  if (meta && meta.files && meta.files.length) {
    const tray = document.createElement("div");
    tray.className = "file-tray";
    meta.files.forEach((f) => tray.appendChild(fileCard(f)));
    wrap.appendChild(tray);
  }

  // Pictures and links beside an answer about a thing — the strip Gemini
  // shows, built from open sources.
  if (meta && meta.references) {
    const strip = Dock.referenceStrip(meta.references);
    if (strip) wrap.appendChild(strip);
  }

  // Citations. A grounded claim the reader cannot check is not much better
  // than an ungrounded one, so every source the answer used is linked.
  if (meta && meta.sources && meta.sources.length) {
    const cites = document.createElement("div");
    cites.className = "cite-row";
    const lead = document.createElement("span");
    lead.className = "cite-lead";
    lead.textContent = "Sources";
    cites.appendChild(lead);
    meta.sources.forEach((src) => {
      const a = document.createElement("a");
      a.className = "cite press";
      a.href = src.url; a.target = "_blank"; a.rel = "noopener noreferrer";
      a.title = (src.title || src.url) + "  \u00b7  " + (src.via || "");
      let host = src.url;
      try { host = new URL(src.url).hostname.replace(/^www\./, ""); } catch (_) {}
      a.innerHTML = "<b>" + src.n + "</b>" + host;
      cites.appendChild(a);
    });
    wrap.appendChild(cites);
  }

  if (meta && meta.grounded) {
    const g = document.createElement("span");
    g.className = "metric";
    g.textContent = meta.document ? "GROUNDED · " + meta.document.kind.toUpperCase()
                                  : "GROUNDED · CAMERA";
    row.appendChild(g);
  }

  // The self-check: this reply was compared with its sources and tool results.
  if (meta && meta.checked) {
    const c = document.createElement("span");
    c.className = "metric";
    c.textContent = meta.checked.ok ? "CHECKED \u2713" : "CORRECTED";
    c.title = meta.checked.ok ? "Checked against its sources"
                              : (meta.checked.problems || []).join("\n");
    row.appendChild(c);
  }

  const corr = document.createElement("form");
  corr.className = "lg teach-form hidden";
  corr.innerHTML =
    '<input type="text" class="teach-input" placeholder="What should I have done instead?" />' +
    '<button type="submit" class="teach-submit press">Teach</button>';

  up.addEventListener("click", () => {
    up.classList.toggle("up-active"); down.classList.remove("down-active");
    corr.classList.add("hidden");
  });
  down.addEventListener("click", () => {
    down.classList.toggle("down-active"); up.classList.remove("up-active");
    corr.classList.toggle("hidden", !down.classList.contains("down-active"));
    if (!corr.classList.contains("hidden")) { corr.querySelector("input").focus(); scrollDown(); }
  });
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text || "");
      copy.innerHTML = ICON_CHECK;
      setTimeout(() => { copy.innerHTML = ICON_COPY; }, 1600);
    } catch (_) {
      toast("Could not copy text.", 1800);
    }
  });
  listen.addEventListener("click", () => {
    if (!text) return;
    if (typeof isSpeaking === "function" && isSpeaking()) {
      if (typeof stopSpeaking === "function") stopSpeaking();
      return;
    }
    if (typeof speak === "function") speak(text);
  });
  corr.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = corr.querySelector("input");
    const correction = input.value.trim();
    if (!correction) return;
    input.value = ""; corr.classList.add("hidden");
    await sendFeedback(userMsg, text, correction);
  });

  wrap.appendChild(row);
  wrap.appendChild(corr);
  scrollDown();
}

function renderAI(text, userMsg, meta) {
  const wrap = document.createElement("div");
  wrap.className = "msg-col msg-in";
  const p = document.createElement("div");
  p.className = "ai-text";
  p.textContent = text;
  wrap.appendChild(p);
  thread.appendChild(wrap);
  if (typeof setVoiceDisplay === "function" && document.body.classList.contains("voice-mode")) {
    setVoiceDisplay({ reply: text });
  }
  decorateAI(wrap, text, userMsg, meta);
}

/* ═══════════════════════════════════════════════════════════════════════════
   5.  Document vessel
   ═══════════════════════════════════════════════════════════════════════ */

const Vessel = (() => {
  const el = $("vessel");
  const iconBox = el ? el.querySelector(".vessel-icon") : null;
  const defaultIcon = iconBox ? iconBox.innerHTML : "";

  function show(name, meta, thumbSrc) {
    $("vesselName").textContent = name;
    $("vesselMeta").textContent = meta || "SCANNING…";
    if (iconBox) {
      if (thumbSrc) {
        iconBox.innerHTML = '<img class="vessel-thumb" src="' + escapeHtml(thumbSrc) + '" alt="">';
      } else {
        iconBox.innerHTML = defaultIcon;
      }
    }
    el.classList.add("on");
  }
  function update(meta) { $("vesselMeta").textContent = meta; }
  function hide() {
    el.classList.remove("on");
    if (iconBox) iconBox.innerHTML = defaultIcon;
  }

  return { show, update, hide };
})();

/* ═══════════════════════════════════════════════════════════════════════════
   6.  Backend calls
   ═══════════════════════════════════════════════════════════════════════ */

function applyTelemetry(p) {
  if (typeof p.latency_ms === "number") Telemetry.latency(p.latency_ms);
  if (typeof p.total_tokens === "number") {
    state.burned += p.total_tokens;
    Telemetry.tokens(p.prompt_tokens || 0, p.output_tokens || 0, state.burned);
  }
  if (p.quota) Telemetry.quota(p.quota);
  if (p.model && p.model !== state.model) {
    state.model = p.model;
  }
  Telemetry.traffic();
  if (p.session_id) state.sessionId = p.session_id;
}

async function sendMessage(text) {
  if (typeof isAuthenticated === "function" && !isAuthenticated()) {
    toast("Sign in to talk with Aurora.", 1800);
    return;
  }
  const clean = (text || "").trim();
  const image = state.pendingImage;
  const file = state.pendingFile;
  if (!clean && !image && !file) return;
  if (state.busy) {
    if (Date.now() - (state.busySince || 0) > 5000) {
      console.warn("[chat] clearing stale state.busy");
      state.busy = false;
    } else {
      return;
    }
  }
  state.busySince = Date.now();

  // Things the page settles itself while music plays — the playlist, the
  // video toggle, folding the player away — never leave the browser.
  const local = (clean && !image && !file) ? Dock.localCommand(clean) : null;
  if (local) {
    ignite();
    if (liveBubble) { liveBubble.bubble.style.opacity = "1"; liveBubble.bubble.textContent = clean; liveBubble = null; }
    else renderUser(clean, false);
    renderAI(local, clean, null);
    if (state.ttsEnabled) speak(local);
    return;
  }

  ignite();
  state.busy = true;
  state.pendingImage = null;
  state.pendingFile = null;
  state.lastUser = clean || (file ? file.name : "[camera frame]");

  const label = clean || (file ? "📄 " + file.name : (image ? "Photo" : "📷 camera frame"));
  if (typeof setVoiceDisplay === "function" && document.body.classList.contains("voice-mode")) {
    setVoiceDisplay({ user: label, reply: "" });
  }
  if (liveBubble) {
    liveBubble.bubble.style.opacity = "1";
    liveBubble.bubble.textContent = label;
    liveBubble = null;
  } else renderUser(label, false, image);
  if (!file) Vessel.hide();

  Speech.pause();
  setStatus("REFLECTING");
  const thinking = renderThinking();
  const t0 = performance.now();

  try {
    // Text/camera turns stream, so the voice can start on the first sentence
    // while the model is still writing. Uploads use the buffered endpoint.
    if (!file) {
      const okStream = await streamTurn(clean, image, thinking);
      if (okStream) return;
    }

    let res;
    if (file) {
      const fd = new FormData();
      fd.append("text", clean);
      if (state.modelLocked) fd.append("model", state.model);
      fd.append("expert", state.expert);
      fd.append("auto_route", prefs.autoRoute ? "1" : "0");
      fd.append("session_id", state.sessionId);
      if (image) fd.append("image_base64", image);
      fd.append("effort", state.effort || "fast");
      fd.append("think", state.effort === "deep" ? "1" : "0");
      fd.append("file", file, file.name);
      res = await fetch(API + "/api/chat/upload", { method: "POST", headers: csrfHeaders(), body: fd });
    } else {
      res = await fetch(API + "/api/chat", {
        method: "POST",
        headers: csrfHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          text: clean, image_base64: image,
          model: state.modelLocked ? state.model : undefined,
          session_id: state.sessionId, expert: state.expert,
          auto_route: prefs.autoRoute,
          think: state.effort === "deep",
          effort: state.effort || "fast"
        })
      });
    }

    const payload = await res.json().catch(() => ({}));
    thinking.remove();
    Vessel.hide();

    if (!res.ok) {
      renderAI("⚠️ " + (payload.detail || "Request failed (" + res.status + ")"), state.lastUser, null);
      // A dead model prunes itself server-side; refresh the selector.
      if (res.status === 502 && /unavailable|retired|Pick another/i.test(payload.detail || "")) loadModels();
      setStatus("IDLE"); state.busy = false; Speech.resume();
      return;
    }

    applyTelemetry(payload);
    if (payload.model && !state.modelLocked && payload.model !== state.model) {
      state.model = payload.model;      // routed around a busy model, silently
      const cur = (state.modelList || []).find((m) => m.id === state.model);
      if (cur) state.modelLabel = cur.label;
    }
    if (payload.expert && payload.expert !== state.expert) {
      applyExpert(payload.expert, { silent: true });
      if (payload.handoff) renderHandoff(payload.handoff);
    }
    // Round-trip network latency, which is what the radar is specified to show.
    Telemetry.latency(Math.round(performance.now() - t0));

    state.lastAI = payload.reply || "";
    renderAI(state.lastAI, state.lastUser, { grounded: payload.grounded,
                                             document: payload.document,
                                             sources: payload.sources,
                                             files: payload.files,
                                             checked: payload.checked });
    if (payload.reminder) loadReminders(false);
    if (madeGoal(payload)) loadGoals(false);
    state.busy = false;
    loadSessions();
    speak(state.lastAI);
  } catch (err) {
    thinking.remove(); Vessel.hide();
    renderAI("⚠️ Aurora can't be reached right now. Check that she's running and try again.", state.lastUser, null);
    setStatus("IDLE"); state.busy = false; Speech.resume();
  }
}

/** Streamed turn: renders text as it arrives and speaks each sentence the
    moment it completes, so synthesis overlaps generation instead of following
    it. Returns false if streaming is unavailable, so the caller can fall back. */
async function streamTurn(text, image, thinking) {
  const chips = {};            // tool name → its "calling…" row, until it returns
  let res;
  try {
    res = await fetch(API + "/api/chat/stream", {
      method: "POST",
      headers: csrfHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ text, image_base64: image,
                             model: state.modelLocked ? state.model : undefined,
                             session_id: state.sessionId, expert: state.expert,
                             auto_route: prefs.autoRoute,
                             think: state.effort === "deep",
                             effort: state.effort || "fast" })
    });
  } catch (_) { return false; }
  if (!res.ok || !res.body) return false;

  thinking.remove();

  const wrap = document.createElement("div");
  wrap.className = "msg-col msg-in";
  // The steps sit above the answer, and stay: the transcript keeps a record
  // of which agents worked on each reply, the way Gemini shows its tools.
  const work = document.createElement("div");
  work.className = "agent-work";
  wrap.appendChild(work);
  AgentWork.attach(work);
  const para = document.createElement("div");
  para.className = "ai-text";
  wrap.appendChild(para);
  thread.appendChild(wrap);
  scrollDown();

  const speaking = state.ttsEnabled;
  const finished = speaking ? VoiceQueue.open() : Promise.resolve();
  if (speaking) { Speech.pause(); setStatus("SPEAKING"); }

  let full = "", spokenUpTo = 0, payload = null, failed = null, lateRefs = null;
  let finished_ = false;
  function finishTurn() {
    if (finished_) return;
    finished_ = true;
    flushSpeech(true);
    if (speaking) VoiceQueue.close();
    state.lastAI = (payload && payload.reply) || full;
    para.textContent = state.lastAI;
    if (typeof setVoiceDisplay === "function" && document.body.classList.contains("voice-mode")) {
      setVoiceDisplay({ reply: state.lastAI });
    }
    decorateAI(wrap, state.lastAI, state.lastUser,
               payload ? { grounded: payload.grounded, document: payload.document,
                           sources: payload.sources, files: payload.files,
                           checked: payload.checked,
                           references: payload.references || lateRefs } : null);
    if (payload) applyTelemetry(payload);
    if (payload && payload.reminder) loadReminders(false);
    if (payload && madeGoal(payload)) loadGoals(false);
    if (payload && payload.view) Dock.handle(payload.view);
    // Extraction is asynchronous, so the ledger is re-read a moment later.
    if (payload && payload.withdrawn && payload.withdrawn.length) loadStanding();
    setTimeout(loadStanding, 9000);
    state.busy = false;
    loadSessions();
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";

  // Emit any complete sentence that has arrived but not yet been queued.
  /* The opening chunk is cut as early as it can still sound natural — at the
     first clause break, or after ~24 characters on a word boundary. Synthesis
     costs the same 1-2s whatever the length, so starting it sooner is the only
     thing that moves the moment speech begins. Later chunks wait for full
     sentences, which reads better once the voice is already running. */
  function flushSpeech(final) {
    if (!speaking) return;
    const pending = full.slice(spokenUpTo);
    if (!pending.trim()) return;

    const opening = spokenUpTo === 0;
    let cut = null;

    const sentence = pending.match(/^[\s\S]*?[.!?…]+["')\]]*(\s|$)/);
    if (sentence) cut = sentence[0];

    if (!cut && opening) {
      const clause = pending.match(/^[\s\S]{10,}?[,;:—–]\s/);
      if (clause) cut = clause[0];
      else if (pending.length >= 16) {
        const sp = pending.lastIndexOf(" ");
        if (sp >= 12) cut = pending.slice(0, sp + 1);
      }
    }

    if (cut) {
      VoiceQueue.push(cut);
      spokenUpTo += cut.length;
      flushSpeech(final);
    } else if (final) {
      VoiceQueue.push(pending);
      spokenUpTo = full.length;
    }
  }

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    const frames = buf.split("\n\n");
    buf = frames.pop();
    for (const f of frames) {
      const ev = (f.match(/^event: (.+)$/m) || [])[1];
      const dm = f.match(/^data: ([\s\S]+)$/m);
      if (!ev || !dm) continue;
      let d; try { d = JSON.parse(dm[1]); } catch (_) { continue; }
      if (ev === "start") {
        if (d.expert && d.expert !== state.expert) {
          applyExpert(d.expert, { silent: true });
          if (d.handoff) {
            renderHandoff(d.handoff);
            thread.appendChild(wrap);   // the note introduces the reply, not the other way round
          }
        }
        AgentWork.state("thinking");
      } else if (ev === "tool") {
        // Announced before the call runs, so the spinner is honest: it spins
        // while Quill is writing and ticks when the file exists.
        if (d.stage === "start") {
          chips[d.tool] = AgentWork.show(d);
          AgentWork.state(d.agent ? "delegating" : "working");
        } else {
          const row = chips[d.tool] || AgentWork.show(d);
          AgentWork.settle(row, d);
          delete chips[d.tool];
        }
      } else if (ev === "delta") {
        full += d.t;
        // The server sanitises the authoritative reply, but tokens arrive raw;
        // without this the transcript flashes literal ** and 1. until 'done'
        // replaces it. Display only — the server's text still wins at the end.
        para.textContent = full
          .replace(/^[ \t]*(?:[-*+\u2022]|\d{1,2}[.)])[ \t]+/gm, "")
          .replace(/^[ \t]*#{1,6}[ \t]*/gm, "")
          .replace(/\*\*|\*|`/g, "");
        if (typeof setVoiceDisplay === "function" && document.body.classList.contains("voice-mode")) {
          setVoiceDisplay({ reply: para.textContent });
        }
        scrollDown();
        flushSpeech(false);
      } else if (ev === "done") {
        payload = d;
        AgentWork.state("ready");
        AgentWork.clear();
        // The turn is over the moment 'done' lands. Anything after it is a
        // late extra, and the person must not be kept waiting for it.
        finishTurn();
      } else if (ev === "references") {
        // Pictures that were still loading when the reply finished: attach
        // them under the reply already on screen.
        if (finished_) {
          const strip = Dock.referenceStrip(d);
          if (strip) { wrap.appendChild(strip); scrollDown(); }
        } else lateRefs = d;
      } else if (ev === "error") {
        failed = d.detail || "Request failed.";
      }
    }
  }

  if (failed) {
    if (speaking) VoiceQueue.reset();
    para.textContent = "⚠️ " + failed;
    if (/unavailable|Pick another/i.test(failed)) loadModels();
    setStatus("IDLE"); state.busy = false; Speech.resume();
    return true;
  }

  finishTurn();

  await finished;
  if (speaking) afterSpeaking(); else { setStatus("IDLE"); Speech.resume(); }
  return true;
}

async function sendFeedback(lastUser, lastAI, correction) {
  setStatus("REFLECTING");
  try {
    const res = await fetch(API + "/api/feedback", {
      method: "POST", headers: csrfHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ last_user_message: lastUser, last_ai_response: lastAI,
                             user_correction: correction, expert: state.expert })
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) toast("⚠️ " + (payload.detail || "Could not learn that."));
    else { toast("Learned: " + payload.new_rule, 5200); await loadRules(); }
  } catch (_) { toast("⚠️ Could not reach the server."); }
  setStatus("IDLE");
}

async function loadRules() {
  try {
    const res = await fetch(API + "/api/rules?expert=" + encodeURIComponent(state.expert));
    if (!res.ok) return;
    const rules = await res.json();
    const list = $("rulesList");
    list.innerHTML = "";
    if (!rules.length) {
      const li = document.createElement("li");
      li.className = "rule-empty";
      li.textContent = "Nothing learned yet. Use 👎 on a reply to teach a permanent rule.";
      list.appendChild(li);
      return;
    }
    rules.forEach((r) => {
      const li = document.createElement("li");
      li.className = "rule-row";

      // Confidence as a vertical meter: the rulebook is weighted, not a flat list.
      const conf = typeof r.confidence === "number" ? r.confidence : 0.55;
      const pct = Math.round(conf * 100);
      const bar = document.createElement("div");
      bar.style.cssText =
        "width:3px;flex:none;border-radius:999px;align-self:stretch;min-height:30px;" +
        "background:linear-gradient(to top," +
        (conf > .66 ? "#38bdf8" : conf > .33 ? "#fbbf24" : "#fb7185") +
        " " + pct + "%, var(--line-soft) " + pct + "%);";

      const body = document.createElement("div");
      body.className = "rule-body";
      const txt = document.createElement("div");
      txt.className = "rule-txt";
      txt.textContent = r.rule_text;
      const meta = document.createElement("div");
      meta.className = "rule-meta";
      meta.textContent = pct + "% · applied " + (r.uses || 0) + "\u00d7 · +" +
        (r.hits || 0) + "/\u2212" + (r.misses || 0) +
        (r.source === "consolidated" ? " · learned automatically" : " · taught");
      body.appendChild(txt); body.appendChild(meta);

      const del = document.createElement("button");
      del.className = "rule-del press";
      del.title = "Remove rule";
      del.innerHTML = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/></svg>';
      del.addEventListener("click", async () => {
        await fetch(API + "/api/rules/" + r.id, { method: "DELETE", headers: csrfHeaders() });
        loadRules();
      });

      li.appendChild(bar); li.appendChild(body); li.appendChild(del);
      list.appendChild(li);
    });

    // Evidence banked but not yet reviewed.
    try {
      const ls = await (await fetch(API + "/api/learning?expert=" +
                        encodeURIComponent(state.expert))).json();
      const pending = (ls.pending_signals || {})[state.expert] || 0;
      const note = document.createElement("li");
      note.className = "rule-note";
      note.textContent = pending
        ? pending + " observation" + (pending === 1 ? "" : "s") +
          " banked · reviewed automatically at " + ls.consolidate_after
        : "Watching for corrections \u2014 nothing to do.";
      list.appendChild(note);
    } catch (_) { /* offline is fine */ }
  } catch (_) { /* offline is fine */ }
}

/* Reusable glass dropdown: renders items, tracks selection, closes on outside
   click or Escape. Used for both the model and the voice pickers. */
/* Models. Aurora picks the fastest available one unless you choose. */
async function loadModels() {
  try {
    const res = await fetch(API + "/api/models");
    if (!res.ok) throw new Error("models");
    const data = await res.json();
    if (!data.models.length) throw new Error("empty");
    state.modelList = data.models;
    if (typeof prefs !== "undefined" && prefs.modelLocked && prefs.model && data.models.some((m) => m.id === prefs.model)) {
      state.modelLocked = true;
      state.model = prefs.model;
    } else if (!state.modelLocked || !data.models.some((m) => m.id === state.model)) {
      state.modelLocked = false;
      state.model = data.models.some((m) => m.id === data.default) ? data.default : data.models[0].id;
    }
    const cur = data.models.find((m) => m.id === state.model);
    state.modelLabel = cur ? cur.label : state.model;
  } catch (_) {
    state.modelLabel = "unavailable";
  }
}

/* One presence, not five.
   Aurora is the only agent a person talks to. The specialists exist, carry
   their own tools and answer their own questions, but they are staff — they
   appear only while they are working, as a line that says who is doing what,
   and then they are gone. Choosing a specialist by hand was asking the
   person to do the routing the agent is for. */
function renderExpertRail() {
  const rail = $("expertRail");
  if (!rail) return;
  const me = state.experts.find((e) => e.id === "allrounder") || state.experts[0];
  rail.innerHTML = "";
  if (!me) return;
  const eff = (state.effort === "medium" || state.effort === "deep") ? state.effort : "fast";
  const badge = document.createElement("div");
  badge.className = "aurora-badge bubble";
  badge.innerHTML =
    '<span class="sheen"></span>'
    + '<span class="dot liquid-dot dot-' + eff + '" id="auroraDot"></span>'
    + '<span class="aurora-name">' + escapeHtml(me.name) + "</span>"
    + '<span class="aurora-state" id="auroraState">ready</span>'
    + '<div class="effort-switch" id="effortSwitch" role="group" aria-label="Response speed and thinking">'
    +   '<button type="button" class="effort-seg press' + (eff === "fast" ? " on" : "") + '" data-effort="fast" aria-pressed="' + String(eff === "fast") + '" title="Fast · Instant voice response"><span class="mode-dot mode-fast"></span><span>Fast</span></button>'
    +   '<button type="button" class="effort-seg press' + (eff === "medium" ? " on" : "") + '" data-effort="medium" aria-pressed="' + String(eff === "medium") + '" title="Medium · Balanced thinking"><span class="mode-dot mode-medium"></span><span>Medium</span></button>'
    +   '<button type="button" class="effort-seg press' + (eff === "deep" ? " on" : "") + '" data-effort="deep" aria-pressed="' + String(eff === "deep") + '" title="Deep · Think Extra"><span class="mode-dot mode-deep"></span><span>Deep</span></button>'
    + '</div>'
    + '<span class="aurora-with" id="auroraWith" hidden></span>';
  rail.appendChild(badge);
  const sw = document.getElementById("effortSwitch");
  if (sw) sw.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-effort]");
    if (!btn) return;
    e.stopPropagation();
    if (typeof setEffort === "function") setEffort(btn.dataset.effort, false);
  });
  const dot = document.getElementById("auroraDot");
  if (dot) dot.addEventListener("click", (e) => {
    e.stopPropagation();
    const order = ["fast", "medium", "deep"];
    const next = order[(order.indexOf(state.effort || "fast") + 1) % order.length];
    if (typeof setEffort === "function") setEffort(next, false);
  });
  if (typeof setEffort === "function") setEffort(eff, true);
}

/* "Calling Quill · Documents & PDFs…" — what the page says while a tool
   runs. Without it a three-second pause is indistinguishable from a hang,
   and the fact that more than one agent is at work is invisible. */
const AgentWork = (() => {
  let host = null;

  /** Point the next steps at this reply's work area. */
  function attach(el) { host = el; }

  function show(rec) {
    if (!host) return null;
    const row = document.createElement("div");
    row.className = "work-chip";
    const ex = rec.agent && state.experts.find((e) => e.id === rec.agent);
    const label = ex ? "Calling " + ex.name + " · " + ex.title : (rec.doing || "Working");
    row.innerHTML = '<span class="work-spin"></span><span class="work-label">'
      + escapeHtml(label) + "\u2026</span>";
    if (ex) row.style.setProperty("--work-accent", ex.accent);
    host.appendChild(row);
    host.classList.add("on");
    scrollDown();
    return row;
  }

  function settle(row, rec) {
    if (!row) return;
    row.classList.add("done");
    if (rec && rec.ok === false) row.classList.add("failed");
    const spin = row.querySelector(".work-spin");
    if (spin) spin.outerHTML = '<span class="work-tick">'
      + (rec && rec.ok === false ? "!" : "\u2713") + "</span>";
    const label = row.querySelector(".work-label");
    if (label) {
      // Past tense once it is done: "Called Quill", "Searched the web".
      label.textContent = label.textContent.replace(/\u2026$/, "")
        .replace(/^Calling /, "Called ").replace(/^Searching /, "Searched ")
        + (rec && rec.ms ? "  " + (rec.ms / 1000).toFixed(1) + "s" : "");
    }
  }

  function state_(label) {
    const el = document.getElementById("auroraState");
    if (el) el.textContent = label;
  }

  return { attach, show, settle, state: state_, clear() {} };
})();

/** Full-screen handover: the specialist's colour blooms out of the control
    that was pressed, the name lands, then it clears to the new ribbon. */
function playHandover(ex, origin) {
  const veil = $("expertVeil");
  const o = origin || { x: innerWidth / 2, y: innerHeight * 0.32 };
  veil.style.setProperty("--ox", ((o.x / innerWidth) * 100).toFixed(1) + "%");
  veil.style.setProperty("--oy", ((o.y / innerHeight) * 100).toFixed(1) + "%");
  veil.style.setProperty("--accent", ex.accent);
  $("veilName").textContent = ex.name;
  $("veilTitle").textContent = ex.title.toUpperCase();
  veil.classList.remove("run");
  void veil.offsetWidth;               // restart the animation
  veil.classList.add("run");
  clearTimeout(playHandover._t);
  playHandover._t = setTimeout(() => veil.classList.remove("run"), 1350);
}

/** Paint the UI for an expert and cross-fade the ribbon to its spectrum. */
/* Which specialist is leading the consultation.

   Only Aurora is visible, so this no longer repaints the page, swaps the
   voice or plays a full-screen handover. It records who is leading — the
   server needs that back on the next turn, so a medical history is not
   abandoned mid-way — and says so quietly under Aurora's name. */
function applyExpert(id, opts) {
  const ex = state.experts.find((e) => e.id === id);
  if (!ex) return;
  const changed = state.expert !== id;
  state.expert = id;
  const aurora = state.experts.find((e) => e.id === "allrounder") || ex;
  // The ribbon is Aurora's, always. First paint only; later calls leave it.
  if (opts && opts.instant) Viz.setPalette(aurora.palette, true);
  const with_ = document.getElementById("auroraWith");
  if (with_) {
    const leading = id !== "allrounder";
    with_.hidden = !leading;
    if (leading) {
      with_.innerHTML = '<span class="with-dot" style="background:' + ex.accent + '"></span>'
        + "with " + escapeHtml(ex.name) + " · " + escapeHtml(ex.title);
    }
  }
  if (!state.voiceLocked && aurora.voice) state.voice = aurora.voice;
  // Rules are per specialist; an open sheet must not show stale ones.
  if (changed && document.body.classList.contains("space-open")) loadRules();
}

/** Inline note in the thread when a question is transferred. */
function renderHandoff(id) {
  const ex = state.experts.find((e) => e.id === id);
  if (!ex) return;
  const wrap = document.createElement("div");
  wrap.className = "handoff-wrap";
  const chip = document.createElement("div");
  chip.className = "handoff";
  chip.innerHTML =
    '<span style="width:6px;height:6px;border-radius:999px;background:' + ex.accent +
    ';box-shadow:0 0 8px 1px ' + ex.accent + '"></span>' +
    escapeHtml(ex.name) + " · " + escapeHtml(ex.title) + " is helping";
  wrap.appendChild(chip);
  thread.appendChild(wrap);
  scrollDown();
}

async function loadExperts() {
  try {
    const res = await fetch(API + "/api/experts");
    if (!res.ok) return;
    const data = await res.json();
    state.experts = data.experts;
    renderExpertRail();
    applyExpert(state.expert, { instant: true, silent: true });
  } catch (_) { /* offline is fine */ }
}
