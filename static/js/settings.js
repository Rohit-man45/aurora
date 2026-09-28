"use strict";

// Preferences, themes and the Settings dialog.

/* ═══════════════════════════════════════════════════════════════════════════
   Settings
   ═══════════════════════════════════════════════════════════════════════ */

const PREFS_KEY = "aurora.prefs";
const prefs = (() => {
  const d = { theme: "dark", lang: "en-US", autoRoute: true, tts: true,
              reduceMotion: false, autoListen: false, voice: "",
              sidebarPinned: true, devDetails: false,
              // Off by default: with it on, nothing you say reaches Aurora
              // until you address her, which is a big change to opt into
              // rather than to discover.
              wakeWord: false };
  try { return Object.assign(d, JSON.parse(localStorage.getItem(PREFS_KEY) || "{}")); }
  catch (_) { return d; }
})();
function savePrefs() {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch (_) {}
}

let LANGS = [{ id: "en-US", label: "English (US)", voice: "en-US-AvaMultilingualNeural" }];

/* Themes: dark, light, or whatever the system says. Older saved themes
   (obsidian, graphite, midnight) were all dark. */
const systemDark = window.matchMedia("(prefers-color-scheme: dark)");
function themeInUse() {
  if (prefs.theme === "system") return systemDark.matches ? "dark" : "light";
  return prefs.theme === "light" ? "light" : "dark";
}

function applyPrefs() {
  const theme = themeInUse();
  document.documentElement.setAttribute("data-theme", theme);
  if (typeof Viz !== "undefined" && Viz.setLight) Viz.setLight(theme === "light");
  document.documentElement.classList.toggle("reduce-motion", !!prefs.reduceMotion);
  document.body.classList.toggle("dev", !!prefs.devDetails);
  document.body.classList.toggle("sb-pinned", !!prefs.sidebarPinned);
  state.ttsEnabled = !!prefs.tts;
  if (typeof paintSpeaker === "function") paintSpeaker();
  Speech.setLang(prefs.lang);
}
systemDark.addEventListener("change", () => { if (prefs.theme === "system") applyPrefs(); });

const ICONS = {
  voice: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M12 2a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v1a7 7 0 0 1-14 0v-1"/></svg>',
  globe: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18a15 15 0 0 1 0-18z"/></svg>',
  theme: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>',
  route: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 17h5a4 4 0 0 0 4-4V9a4 4 0 0 1 4-4h3"/><polyline points="17 2 20 5 17 8"/></svg>',
  spark: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M12 3v4M12 17v4M3 12h4M17 12h4M5.6 5.6l2.8 2.8M15.6 15.6l2.8 2.8M18.4 5.6l-2.8 2.8M8.4 15.6l-2.8 2.8"/></svg>',
  brain: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 4a4 4 0 0 0-4 4v8a4 4 0 0 0 8 0V8a4 4 0 0 0-4-4z"/></svg>',
  trash: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/></svg>',
  help:  '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M9.2 9a2.8 2.8 0 1 1 3.6 2.7c-.6.2-.8.7-.8 1.3v.5"/><line x1="12" y1="17" x2="12" y2="17"/></svg>',
  info:  '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><line x1="12" y1="11" x2="12" y2="16"/><line x1="12" y1="8" x2="12" y2="8"/></svg>',
};

function segRow(label, icon, options, current, onPick) {
  const wrap = document.createElement("div");
  const head = document.createElement("div");
  head.className = "set-row";
  head.style.cursor = "default";
  head.innerHTML = '<span class="ico">' + icon + '</span><span class="lbl">' + label + "</span>";
  wrap.appendChild(head);
  const seg = document.createElement("div");
  seg.className = "seg";
  options.forEach((o) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = o.label;
    b.className = o.id === current ? "on" : "";
    b.addEventListener("click", () => {
      [...seg.children].forEach((c) => c.classList.remove("on"));
      b.classList.add("on");
      onPick(o.id);
    });
    seg.appendChild(b);
  });
  wrap.appendChild(seg);
  return wrap;
}

function toggleRow(label, icon, value, onChange) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "set-row";
  b.innerHTML = '<span class="ico">' + icon + '</span><span class="lbl">' + label +
                '</span><span class="swch' + (value ? " on" : "") + '"></span>';
  b.addEventListener("click", () => {
    const sw = b.querySelector(".swch");
    const next = !sw.classList.contains("on");
    sw.classList.toggle("on", next);
    onChange(next);
  });
  return b;
}

function pickRow(label, icon, value, onClick) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "set-row";
  b.innerHTML = '<span class="ico">' + icon + '</span><span class="lbl">' + label +
                '</span><span class="val">' + value + "</span>";
  b.addEventListener("click", onClick);
  return b;
}

function buildSettings() {
  const root = $("settings");
  root.innerHTML = "";

  const group = (title) => {
    const g = document.createElement("div");
    g.className = "set-group";
    const h = document.createElement("div");
    h.className = "set-head";
    h.textContent = title;
    g.appendChild(h);
    root.appendChild(g);
    return g;
  };

  // ── Voice ─────────────────────────────────────────────────────────────
  const gv = group("VOICE");
  const voices = state.voiceList || [];
  const cur = voices.find((v) => v.id === state.voice);
  gv.appendChild(pickRow("Speaking voice", ICONS.voice, cur ? cur.label : "—", () => openVoiceList()));
  gv.appendChild(toggleRow("Speak replies aloud", ICONS.spark, state.ttsEnabled, (v) => {
    prefs.tts = v; savePrefs(); state.ttsEnabled = v; paintSpeaker();
    if (!v) { try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch (_) {} VoiceQueue.reset(); }
  }));

  // ── Language ──────────────────────────────────────────────────────────
  const gl = group("LANGUAGE");
  const lang = LANGS.find((l) => l.id === prefs.lang) || LANGS[0];
  gl.appendChild(pickRow("Speech language", ICONS.globe, lang.label, () => openLangList()));

  // ── Appearance ────────────────────────────────────────────────────────
  const ga = group("APPEARANCE");
  const theme = ["dark", "light", "system"].includes(prefs.theme) ? prefs.theme : "dark";
  ga.appendChild(segRow("Theme", ICONS.theme, [
    { id: "dark", label: "Dark" }, { id: "light", label: "Light" }, { id: "system", label: "System" },
  ], theme, (id) => { prefs.theme = id; savePrefs(); applyPrefs(); }));
  ga.appendChild(toggleRow("Reduce motion", ICONS.spark, prefs.reduceMotion, (v) => {
    prefs.reduceMotion = v; savePrefs(); applyPrefs();
  }));

  // ── General ───────────────────────────────────────────────────────────
  const gg = group("GENERAL");
  gg.appendChild(toggleRow("Hand questions to specialists", ICONS.route, prefs.autoRoute, (v) => {
    prefs.autoRoute = v; savePrefs();
    toast(v ? "Questions go to the right specialist" : "Staying with the current specialist", 2400);
  }));
  gg.appendChild(toggleRow("Start listening when Aurora opens", ICONS.voice, prefs.autoListen, (v) => {
    prefs.autoListen = v; savePrefs();
  }));
  gg.appendChild(toggleRow('Wake word — "Hello Aurora"', ICONS.voice, prefs.wakeWord, (v) => {
    prefs.wakeWord = v; savePrefs();
    toast(v ? 'Say "Hello Aurora" before a request' : "Everything you say is heard", 2800);
  }));
  gg.appendChild(toggleRow("Show technical details", ICONS.info, prefs.devDetails, (v) => {
    prefs.devDetails = v; savePrefs(); applyPrefs();
  }));

  // ── Connectors ────────────────────────────────────────────────────────
  const gc = group("CONNECTORS");
  gc.appendChild(toggleRow("Web search", ICONS.globe, state.webOn, (v) => setConnector("web", v)));
  const note = document.createElement("div");
  note.className = "set-note";
  note.textContent = "Searches " + (state.webEngine || "the web") + " for every question and "
    + "cites what it finds. No account needed.";
  gc.appendChild(note);

  // ── Memory ────────────────────────────────────────────────────────────
  const gm = group("MEMORY & DATA");
  gm.appendChild(pickRow("Reminders & memory", ICONS.brain, "", () => {
    closeSettings(); openSpace("memory");
  }));
  const review = pickRow("Review learning now", ICONS.spark, "", async () => {
    review.querySelector(".val").textContent = "reviewing\u2026";
    try {
      const r = await (await fetch(API + "/api/learning/consolidate?expert=" +
                       encodeURIComponent(state.expert), { method: "POST" })).json();
      toast(r.status === "consolidated"
        ? "Rulebook updated \u2014 " + r.rules + " rule" + (r.rules === 1 ? "" : "s")
        : "Nothing new to learn yet", 2600);
      await loadRules(); buildSettings();
    } catch (_) { toast("Could not review right now.", 2400); }
  });
  gm.appendChild(review);
  gm.appendChild(confirmRow("Forget learned rules", ICONS.trash, async () => {
    await fetch(API + "/api/rules", { method: "DELETE" });
    await loadRules(); await loadExperts();
    toast("Learned rules cleared", 2200);
  }));
  gm.appendChild(confirmRow("Delete all chats", ICONS.trash, async () => {
    await fetch(API + "/api/sessions", { method: "DELETE" });
    newChat();
    toast("All chats deleted", 2200);
  }));

  // ── Help ──────────────────────────────────────────────────────────────
  const gh = group("HELP");
  gh.appendChild(pickRow("How to use Aurora", ICONS.help, "", () => showHelp()));
  gh.appendChild(pickRow("Model", ICONS.info,
    (state.modelLocked ? state.modelLabel : "Automatic") || "—", () => openModelList()));
}

/** Two-step destructive action — no modal, but never a single stray tap. */
function confirmRow(label, icon, run) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "set-row danger";
  const paint = (armed) => {
    b.innerHTML = '<span class="ico">' + icon + '</span><span class="lbl">' +
      (armed ? "Tap again to confirm" : label) + '</span>' +
      (armed ? '<span class="val">cancel in 4s</span>' : "");
  };
  let armed = false, t = null;
  paint(false);
  b.addEventListener("click", async () => {
    if (!armed) {
      armed = true; paint(true);
      t = setTimeout(() => { armed = false; paint(false); }, 4000);
      return;
    }
    clearTimeout(t); armed = false; paint(false);
    await run();
    buildSettings();
  });
  return b;
}

function openVoiceList() {
  const root = $("settings");
  root.innerHTML = "";
  const back = document.createElement("button");
  back.className = "set-row";
  back.innerHTML = '<span class="ico">&#8592;</span><span class="lbl">Voice</span>';
  back.addEventListener("click", buildSettings);
  root.appendChild(back);
  (state.voiceList || []).forEach((v) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "set-row";
    b.innerHTML = '<span class="ico">' + (v.id === state.voice ? "&#10003;" : "") +
      '</span><span class="lbl">' + v.label + '</span><span class="val">' + (v.note || "") + "</span>";
    b.addEventListener("click", () => {
      state.voice = v.id; state.voiceLocked = true;
      prefs.voice = v.id; savePrefs();
      try { localStorage.setItem("aurora.voice", v.id); } catch (_) {}
      VoiceQueue.reset();
      const p = VoiceQueue.open();
      VoiceQueue.push("Hi, this is " + v.label + ".");
      VoiceQueue.close();
      p.then(() => { if (state.status === "SPEAKING") afterSpeaking(); });
      openVoiceList();
    });
    root.appendChild(b);
  });
}

/** Everything the assistant has inferred about you, with provenance. */
function openModelList() {
  const root = $("settings");
  root.innerHTML = "";
  const back = document.createElement("button");
  back.className = "set-row";
  back.innerHTML = '<span class="ico">&#8592;</span><span class="lbl">Model</span>';
  back.addEventListener("click", buildSettings);
  root.appendChild(back);
  const choices = [{ id: "", label: "Automatic", note: "the fastest one available" }]
    .concat(state.modelList || []);
  choices.forEach((m) => {
    const picked = m.id ? state.modelLocked && m.id === state.model : !state.modelLocked;
    const row = document.createElement("button");
    row.type = "button";
    row.className = "set-row";
    row.innerHTML = '<span class="lbl"></span><span class="val">' + (picked ? "\u2713" : "") + "</span>";
    row.querySelector(".lbl").textContent = m.note ? m.label + " \u2014 " + m.note : m.label;
    row.addEventListener("click", async () => {
      state.modelLocked = !!m.id;
      if (m.id) { state.model = m.id; state.modelLabel = m.label; }
      else await loadModels();
      toast("Model: " + (m.id ? m.label : "automatic"), 1800);
      buildSettings();
    });
    root.appendChild(row);
  });
}

function openLangList() {
  const root = $("settings");
  root.innerHTML = "";
  const back = document.createElement("button");
  back.className = "set-row";
  back.innerHTML = '<span class="ico">&#8592;</span><span class="lbl">Speech language</span>';
  back.addEventListener("click", buildSettings);
  root.appendChild(back);
  LANGS.forEach((l) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "set-row";
    b.innerHTML = '<span class="ico">' + (l.id === prefs.lang ? "&#10003;" : "") +
      '</span><span class="lbl">' + l.label + '</span><span class="val">' + l.id + "</span>";
    b.addEventListener("click", () => {
      prefs.lang = l.id; savePrefs(); applyPrefs();
      // A language is useless without a voice that speaks it.
      if (l.voice) {
        state.voice = l.voice; state.voiceLocked = true;
        prefs.voice = l.voice; savePrefs();
      }
      toast("Speech language: " + l.label, 2000);
      openLangList();
    });
    root.appendChild(b);
  });
}

function showHelp() {
  const root = $("settings");
  root.innerHTML = "";
  const back = document.createElement("button");
  back.className = "set-row";
  back.innerHTML = '<span class="ico">&#8592;</span><span class="lbl">How to use Aurora</span>';
  back.addEventListener("click", buildSettings);
  root.appendChild(back);
  const lines = [
    ["Talk or type", "Type in the box, or tap the microphone and speak. Aurora answers out loud; tap the status above the box, or press Esc, to stop her."],
    ["Add things", "The + button uploads a file, takes a photo, opens the image studio, or saves a document to your library. You can also drop a file anywhere."],
    ["Follow-ups", "Say \u201ccheck in with me every Sunday about my sleep\u201d or \u201cremind me every morning to take my vitamins\u201d. They live in Reminders & memory."],
    ["Specialists", "Health, fitness, mindfulness and teaching specialists join in when a question is theirs. You always talk to Aurora."],
    ["Teaching her", "Thumbs-down a reply and say what it should have done. She turns that into a rule for next time."],
    ["Shortcuts", "\u2318/Ctrl + Shift + O starts a new chat. / jumps to the message box. Enter sends; Shift + Enter adds a line."],
  ];
  lines.forEach(([t, d]) => {
    const div = document.createElement("div");
    div.className = "set-row";
    div.style.cursor = "default";
    div.style.alignItems = "flex-start";
    div.innerHTML = '<span class="lbl"><span style="color:#e7e7ea;font-weight:600">' + t +
      '</span><br><span style="color:#8b8b95;font-size:12px;line-height:1.5">' + d + "</span></span>";
    root.appendChild(div);
  });
}

let settingsOpen = false;
function openSettings() {
  buildSettings();
  const el = $("settings");
  el.classList.remove("off");
  el.classList.add("on");
  $("settingsScrim").classList.add("on");
  settingsOpen = true;
}
function closeSettings() {
  if (!settingsOpen) return;
  const el = $("settings");
  el.classList.remove("on");
  el.classList.add("off");
  $("settingsScrim").classList.remove("on");
  settingsOpen = false;
  setTimeout(() => el.classList.remove("off"), 320);
}
$("settingsScrim").addEventListener("click", closeSettings);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeSettings(); });

function loadVoices(list, active) {
  if (!list || !list.length) return;
  state.voiceList = list;
  const saved = (() => { try { return localStorage.getItem("aurora.voice") || ""; } catch (_) { return ""; } })();
  const remembered = prefs.voice || saved;
  if (list.some((v) => v.id === remembered)) { state.voice = remembered; state.voiceLocked = true; }
  else state.voice = active || list[0].id;
  if (settingsOpen) buildSettings();
}

async function loadHealth() {
  try {
    const res = await fetch(API + "/api/health");
    if (!res.ok) return;
    const h = await res.json();
    if (h.languages && h.languages.length) LANGS = h.languages;
    if (h.quota) Telemetry.quota(h.quota);
    if (!state.modelLocked) state.model = h.fastest || h.model;
    loadVoices(h.tts_voices, h.tts_voice);
  } catch (_) { /* offline is fine */ }
}
