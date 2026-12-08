"use strict";

// Preferences, themes and the Settings dialog.

/* ═══════════════════════════════════════════════════════════════════════════
   Settings
   ═══════════════════════════════════════════════════════════════════════ */

const DEFAULT_PREFS = () => ({
  theme: "dark", lang: "en-US", autoRoute: true, tts: true,
  reduceMotion: false, autoListen: false, voice: "",
  sidebarPinned: true, devDetails: false,
  model: "", modelLocked: false,
  effort: "fast",
  // Off by default: with it on, nothing you say reaches Aurora
  // until you address her, which is a big change to opt into
  // rather than to discover.
  wakeWord: false
});
function prefsStorageKey(uid = state.activeUserId) {
  return uid ? ("aurora.prefs.u" + uid) : "aurora.prefs";
}
function voiceStorageKey(uid = state.activeUserId) {
  return uid ? ("aurora.voice.u" + uid) : "aurora.voice";
}
const prefs = DEFAULT_PREFS();
function loadPrefsForUser(uid = null) {
  const base = DEFAULT_PREFS();
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(prefsStorageKey(uid)) || "{}"); } catch (_) {}
  Object.assign(prefs, base, saved);
  state.modelLocked = !!(prefs.modelLocked && prefs.model);
  state.model = prefs.model || "";
  state.voice = prefs.voice || "";
  state.voiceLocked = !!prefs.voice;
}
loadPrefsForUser(null);
function savePrefs() {
  try { localStorage.setItem(prefsStorageKey(), JSON.stringify(prefs)); } catch (_) {}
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
  if (typeof setEffort === "function") setEffort(prefs.effort || "fast", true);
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

const PROFILE_FOCUSES = [
  "Everyday companion",
  "Research & coding",
  "Health & wellness",
  "Music & media",
];

const AVATAR_HUES = [
  { id: "aurora", label: "Aurora" },
  { id: "ocean",  label: "Ocean" },
  { id: "violet", label: "Violet" },
  { id: "emerald", label: "Emerald" },
  { id: "amber",  label: "Amber" },
  { id: "rose",   label: "Rose" },
];

async function syncServerProfilePref(patch) {
  if (!state.user || !state.csrfToken) return;
  try {
    const r = await fetch(API + "/api/auth/profile", {
      method: "PATCH",
      headers: csrfHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(patch),
    });
    const d = await r.json().catch(() => ({}));
    if (r.ok && d.user) setAuthSession(d);
  } catch (_) {}
}

function hydrateProfileStats(card) {
  if (!state.user) return;
  const setTxt = (sel, v) => { const n = card.querySelector(sel); if (n) n.textContent = String(v); };
  Promise.allSettled([
    fetch(API + "/api/sessions").then((r) => (r.ok ? r.json() : [])),
    fetch(API + "/api/memory?expert=" + encodeURIComponent(state.expert || "allrounder")).then((r) => (r.ok ? r.json() : {})),
    fetch(API + "/api/rules?expert=" + encodeURIComponent(state.expert || "allrounder")).then((r) => (r.ok ? r.json() : [])),
    fetch(API + "/api/reminders").then((r) => (r.ok ? r.json() : {})),
  ]).then(([sRes, mRes, rRes, remRes]) => {
    const chats = sRes.status === "fulfilled" && Array.isArray(sRes.value) ? sRes.value.length : "—";
    const mems = mRes.status === "fulfilled" && Array.isArray(mRes.value.memories) ? mRes.value.memories.length : "—";
    const rules = rRes.status === "fulfilled" && Array.isArray(rRes.value) ? rRes.value.length : "—";
    const rems = remRes.status === "fulfilled" && Array.isArray(remRes.value.reminders)
      ? remRes.value.reminders.filter((x) => !x.done).length
      : "—";
    setTxt("#statChats", chats);
    setTxt("#statMems", mems);
    setTxt("#statRules", rules);
    setTxt("#statRems", rems);
  }).catch(() => {});
}

function renderSettingsHeader(root, title, sub, onBack) {
  const bar = document.createElement("div");
  bar.className = "set-topbar";
  bar.innerHTML =
    (onBack
      ? '<button type="button" class="set-top-btn press" id="setBackBtn" aria-label="Back to Settings">'
        + '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg></button>'
      : "")
    + '<div class="set-top-meta"><div class="set-top-title">' + escapeHtml(title) + "</div>"
    + (sub ? '<div class="set-top-sub">' + escapeHtml(sub) + "</div>" : "") + "</div>"
    + '<button type="button" class="set-top-btn press" id="setCloseBtn" aria-label="Close Settings">'
    + '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>';
  root.appendChild(bar);
  if (onBack) bar.querySelector("#setBackBtn").addEventListener("click", onBack);
  bar.querySelector("#setCloseBtn").addEventListener("click", closeSettings);
}

function buildSettings() {
  const root = $("settings");
  root.innerHTML = "";
  renderSettingsHeader(root, "Settings", "Profile, voice, appearance & privacy");

  const body = document.createElement("div");
  body.className = "set-body";
  root.appendChild(body);

  const group = (title) => {
    const g = document.createElement("div");
    g.className = "set-group";
    const h = document.createElement("div");
    h.className = "set-head";
    h.textContent = title;
    g.appendChild(h);
    const card = document.createElement("div");
    card.className = "set-card";
    g.appendChild(card);
    body.appendChild(g);
    return card;
  };

  // ── Profile & Session Hero ────────────────────────────────────────────
  const gac = group("PROFILE");
  if (state.user) {
    const u = state.user;
    const up = u.preferences || {};
    let draftHue = up.avatar_hue || "aurora";
    let draftFocus = u.focus || "Everyday companion";
    let draftEffort = up.effort || prefs.effort || "fast";

    const prof = document.createElement("div");
    prof.className = "set-profile-hero";
    prof.dataset.hue = draftHue;
    const contactLabel = u.contact || u.phone || u.email || "";
    const initial = ((u.name || contactLabel || "A").trim()[0] || "A").toUpperCase();
    const effLabel = draftEffort.charAt(0).toUpperCase() + draftEffort.slice(1);

    prof.innerHTML =
      '<div class="set-prof-banner" aria-hidden="true"></div>'
      + '<div class="set-prof-main">'
      + '  <div class="set-acct-top">'
      + '    <span class="set-acct-avatar lg" data-hue="' + escapeHtml(draftHue) + '">' + escapeHtml(initial) + '<i class="set-live-dot" title="Verified session"></i></span>'
      + '    <div class="set-acct-meta">'
      + '      <div class="set-acct-name">' + escapeHtml(u.name || "Owner") + "</div>"
      + '      <div class="set-acct-email">' + escapeHtml(contactLabel) + "</div>"
      + '      <div class="set-prof-badges">'
      + '        <span class="set-prof-pill">' + escapeHtml(draftFocus) + "</span>"
      + '        <span class="set-prof-pill subtle">' + escapeHtml(effLabel) + " pace</span>"
      + "      </div>"
      + "    </div>"
      + '    <button type="button" class="st-chip press" id="setEditProfBtn">Edit</button>'
      + "  </div>"
      + '  <div class="set-stats-row">'
      + '    <div class="set-stat"><strong id="statChats">—</strong><span>Chats</span></div>'
      + '    <div class="set-stat"><strong id="statMems">—</strong><span>Memories</span></div>'
      + '    <div class="set-stat"><strong id="statRules">—</strong><span>Rules</span></div>'
      + '    <div class="set-stat"><strong id="statRems">—</strong><span>Reminders</span></div>'
      + "  </div>"
      + '  <form class="set-edit-panel" id="setProfForm" hidden>'
      + '    <div class="set-edit-lbl">Display name</div>'
      + '    <input id="setNameInput" class="set-edit-in" type="text" maxlength="80" placeholder="What should Aurora call you?" value="' + escapeHtml(u.name || "") + '">'
      + '    <div class="set-edit-lbl">Profile aura</div>'
      + '    <div class="set-hue-row">'
      + AVATAR_HUES.map((h) => '<button type="button" class="set-hue-swatch' + (h.id === draftHue ? " on" : "") + '" data-hue="' + h.id + '" title="' + h.label + '" aria-label="' + h.label + ' aura"></button>').join("")
      + "    </div>"
      + '    <div class="set-edit-lbl">Primary focus</div>'
      + '    <div class="set-chip-grid" id="setFocusChips">'
      + PROFILE_FOCUSES.map((f) => '<button type="button" class="set-mini-chip' + (f === draftFocus ? " on" : "") + '" data-focus="' + escapeHtml(f) + '">' + escapeHtml(f) + "</button>").join("")
      + "    </div>"
      + '    <div class="set-edit-lbl">Default pace</div>'
      + '    <div class="set-chip-grid" id="setPaceChips">'
      + ["fast", "medium", "deep"].map((p) => '<button type="button" class="set-mini-chip' + (p === draftEffort ? " on" : "") + '" data-effort="' + p + '">' + p.charAt(0).toUpperCase() + p.slice(1) + "</button>").join("")
      + "    </div>"
      + '    <div class="set-edit-actions">'
      + '      <button type="button" class="st-chip press" id="setCancelProfBtn">Cancel</button>'
      + '      <button type="submit" class="st-go press" id="setSaveProfBtn">Save profile</button>'
      + "    </div>"
      + "  </form>"
      + "</div>";
    gac.appendChild(prof);
    hydrateProfileStats(prof);

    const editBtn = prof.querySelector("#setEditProfBtn");
    const cancelBtn = prof.querySelector("#setCancelProfBtn");
    const profForm = prof.querySelector("#setProfForm");
    const nameInput = prof.querySelector("#setNameInput");
    const avatarEl = prof.querySelector(".set-acct-avatar");

    const toggleEdit = (open) => {
      if (!profForm) return;
      profForm.hidden = !open;
      if (editBtn) editBtn.textContent = open ? "Done" : "Edit";
      if (open && nameInput) { nameInput.focus(); nameInput.select(); }
    };
    if (editBtn) editBtn.addEventListener("click", () => toggleEdit(profForm.hidden));
    if (cancelBtn) cancelBtn.addEventListener("click", () => {
      draftHue = up.avatar_hue || "aurora";
      prof.dataset.hue = draftHue;
      if (avatarEl) avatarEl.dataset.hue = draftHue;
      toggleEdit(false);
    });

    prof.querySelectorAll(".set-hue-swatch").forEach((sw) => {
      sw.addEventListener("click", () => {
        draftHue = sw.dataset.hue;
        prof.dataset.hue = draftHue;
        if (avatarEl) avatarEl.dataset.hue = draftHue;
        prof.querySelectorAll(".set-hue-swatch").forEach((x) => x.classList.toggle("on", x === sw));
      });
    });
    prof.querySelectorAll("#setFocusChips button").forEach((btn) => {
      btn.addEventListener("click", () => {
        draftFocus = btn.dataset.focus;
        prof.querySelectorAll("#setFocusChips button").forEach((x) => x.classList.toggle("on", x === btn));
      });
    });
    prof.querySelectorAll("#setPaceChips button").forEach((btn) => {
      btn.addEventListener("click", () => {
        draftEffort = btn.dataset.effort;
        prof.querySelectorAll("#setPaceChips button").forEach((x) => x.classList.toggle("on", x === btn));
      });
    });

    if (profForm) {
      profForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const nextName = ((nameInput && nameInput.value) || "").trim();
        if (!nextName) { toast("Tell Aurora your preferred name.", 2000); return; }
        const saveBtn = prof.querySelector("#setSaveProfBtn");
        if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = "Saving…"; }
        try {
          const r = await fetch(API + "/api/auth/profile", {
            method: "PATCH",
            headers: csrfHeaders({ "Content-Type": "application/json" }),
            body: JSON.stringify({
              name: nextName,
              focus: draftFocus,
              effort: draftEffort,
              avatar_hue: draftHue,
            }),
          });
          const data = await r.json().catch(() => ({}));
          if (r.ok && data.user) {
            prefs.effort = draftEffort; savePrefs();
            if (typeof setEffort === "function") setEffort(draftEffort, true);
            setAuthSession(data);
            if (typeof paintGreeting === "function") paintGreeting();
            toast("Profile updated.", 1800);
            buildSettings();
          } else {
            toast(data.detail || "Could not update profile.", 2200);
          }
        } catch (_) {
          toast("Could not reach server.", 2200);
        } finally {
          if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = "Save profile"; }
        }
      });
    }

    const secRow = document.createElement("div");
    secRow.className = "set-row set-sec-row";
    secRow.style.cursor = "default";
    secRow.innerHTML =
      '<span class="ico"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg></span>'
      + '<span class="lbl">Session security</span>'
      + '<span class="val set-ok-val">HttpOnly + CSRF</span>';
    gac.appendChild(secRow);

    gac.appendChild(confirmRow("Sign out", ICONS.route, async () => {
      if (typeof AuthFlow !== "undefined" && AuthFlow.signOut) await AuthFlow.signOut();
    }));
  } else {
    gac.appendChild(pickRow("Sign in / Create account", ICONS.brain, "Off", () => {
      closeSettings();
      if (typeof AuthFlow !== "undefined" && AuthFlow.showAuthGate) AuthFlow.showAuthGate(true);
    }));
  }

  // ── Voice & Language ──────────────────────────────────────────────────
  const gv = group("VOICE & LANGUAGE");
  const voices = state.voiceList || [];
  const cur = voices.find((v) => v.id === state.voice);
  const lang = LANGS.find((l) => l.id === prefs.lang) || LANGS[0];
  gv.appendChild(pickRow("Speaking voice", ICONS.voice, cur ? cur.label : "—", () => openVoiceList()));
  gv.appendChild(pickRow("Speech language", ICONS.globe, lang.label, () => openLangList()));
  gv.appendChild(toggleRow("Speak replies aloud", ICONS.spark, state.ttsEnabled, (v) => {
    prefs.tts = v; savePrefs(); state.ttsEnabled = v; paintSpeaker();
    syncServerProfilePref({ tts: v });
    if (!v) { try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch (_) {} VoiceQueue.reset(); }
  }));

  // ── Appearance & Pace ─────────────────────────────────────────────────
  const ga = group("APPEARANCE & PACE");
  const theme = ["dark", "light", "system"].includes(prefs.theme) ? prefs.theme : "dark";
  ga.appendChild(segRow("Theme", ICONS.theme, [
    { id: "dark", label: "Dark" }, { id: "light", label: "Light" }, { id: "system", label: "System" },
  ], theme, (id) => { prefs.theme = id; savePrefs(); applyPrefs(); syncServerProfilePref({ theme: id }); }));
  ga.appendChild(toggleRow("Reduce motion", ICONS.spark, prefs.reduceMotion, (v) => {
    prefs.reduceMotion = v; savePrefs(); applyPrefs();
  }));

  // ── Assistant Behavior ────────────────────────────────────────────────
  const gg = group("ASSISTANT BEHAVIOR");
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

  const mediaDefs = [
    { id: "youtube", title: "YouTube", sub: "Personalized video search & account continuity" },
    { id: "spotify", title: "Spotify / Music", sub: "Synced playlists, music identity & quick launch" },
  ];
  let renderedMedia = 0;
  mediaDefs.forEach((def) => {
    const mc = (state.mediaConnectors && state.mediaConnectors[def.id]) || { connected: false, account_email: "", oauth_configured: false };
    if (!mc.connected && !mc.oauth_configured) return;
    renderedMedia++;
    const card = document.createElement("div");
    card.className = "set-conn-card" + (mc.connected ? " is-on" : "");
    card.innerHTML =
      '<div class="set-conn-row">'
      + '<div class="set-conn-info">'
      + '<div class="set-conn-title">' + escapeHtml(def.title)
      + (mc.connected ? '<span class="set-conn-pill">Connected</span>' : "") + "</div>"
      + '<div class="set-conn-sub">'
      + escapeHtml(mc.connected ? mc.account_email : def.sub) + "</div>"
      + "</div>"
      + '<button type="button" class="press ' + (mc.connected ? "st-chip danger-chip" : "st-go") + '">'
      + (mc.connected ? "Disconnect" : "Connect") + "</button>"
      + "</div>";
    const actBtn = card.querySelector(".set-conn-row > button");
    if (mc.connected) {
      actBtn.addEventListener("click", () => disconnectMediaAccount(def.id));
    } else {
      actBtn.addEventListener("click", async () => {
        if (!state.user) {
          closeSettings();
          if (typeof AuthFlow !== "undefined" && AuthFlow.showAuthGate) AuthFlow.showAuthGate(true);
          return;
        }
        await startMediaOAuth(def.id);
      });
    }
    gc.appendChild(card);
  });
  if (!renderedMedia) {
    const mNote = document.createElement("div");
    mNote.className = "set-note";
    mNote.textContent = "YouTube & music search work automatically without an account. Add Google or Spotify OAuth keys in .env to link personal accounts.";
    gc.appendChild(mNote);
  }

  // ── Memory ────────────────────────────────────────────────────────────
  const gm = group("MEMORY & DATA");
  gm.appendChild(pickRow("Reminders & memory", ICONS.brain, "", () => {
    closeSettings(); openSpace("memory");
  }));
  const review = pickRow("Review learning now", ICONS.spark, "", async () => {
    review.querySelector(".val").textContent = "reviewing\u2026";
    try {
      const r = await (await fetch(API + "/api/learning/consolidate?expert=" +
                       encodeURIComponent(state.expert), { method: "POST", headers: csrfHeaders() })).json();
      toast(r.status === "consolidated"
        ? "Rulebook updated \u2014 " + r.rules + " rule" + (r.rules === 1 ? "" : "s")
        : "Nothing new to learn yet", 2600);
      await loadRules(); buildSettings();
    } catch (_) { toast("Could not review right now.", 2400); }
  });
  gm.appendChild(review);
  gm.appendChild(confirmRow("Forget learned rules", ICONS.trash, async () => {
    await fetch(API + "/api/rules", { method: "DELETE", headers: csrfHeaders() });
    await loadRules(); await loadExperts();
    toast("Learned rules cleared", 2200);
  }));
  gm.appendChild(confirmRow("Delete all chats", ICONS.trash, async () => {
    await fetch(API + "/api/sessions", { method: "DELETE", headers: csrfHeaders() });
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
  renderSettingsHeader(root, "Speaking Voice", "Tap any voice for a live sample", buildSettings);
  const body = document.createElement("div"); body.className = "set-body";
  const card = document.createElement("div"); card.className = "set-card";
  (state.voiceList || []).forEach((v) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "set-row";
    b.innerHTML = '<span class="ico">' + (v.id === state.voice ? "&#10003;" : "") +
      '</span><span class="lbl">' + v.label + '</span><span class="val">' + (v.note || "") + "</span>";
    b.addEventListener("click", () => {
      state.voice = v.id; state.voiceLocked = true;
      prefs.voice = v.id; savePrefs();
      try { localStorage.setItem(voiceStorageKey(), v.id); } catch (_) {}
      VoiceQueue.reset();
      const p = VoiceQueue.open();
      VoiceQueue.push("Hi, this is " + v.label + ".");
      VoiceQueue.close();
      p.then(() => { if (state.status === "SPEAKING") afterSpeaking(); });
      openVoiceList();
    });
    card.appendChild(b);
  });
  body.appendChild(card);
  root.appendChild(body);
}

/** Everything the assistant has inferred about you, with provenance. */
function openModelList() {
  const root = $("settings");
  root.innerHTML = "";
  renderSettingsHeader(root, "Model", "Choose automatic routing or lock a model", buildSettings);
  const body = document.createElement("div"); body.className = "set-body";
  const card = document.createElement("div"); card.className = "set-card";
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
      prefs.modelLocked = state.modelLocked;
      prefs.model = m.id;
      savePrefs();
      if (m.id) {
        state.model = m.id;
        state.modelLabel = m.label;
      } else {
        await loadModels();
      }
      toast("Model: " + (m.id ? m.label : "automatic"), 1800);
      buildSettings();
    });
    card.appendChild(row);
  });
  body.appendChild(card);
  root.appendChild(body);
}

function openLangList() {
  const root = $("settings");
  root.innerHTML = "";
  renderSettingsHeader(root, "Speech Language", "Voice recognition and speech output", buildSettings);
  const body = document.createElement("div"); body.className = "set-body";
  const card = document.createElement("div"); card.className = "set-card";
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
    card.appendChild(b);
  });
  body.appendChild(card);
  root.appendChild(body);
}

function showHelp() {
  const root = $("settings");
  root.innerHTML = "";
  renderSettingsHeader(root, "How to Use Aurora", "Quick guide & keyboard shortcuts", buildSettings);
  const body = document.createElement("div"); body.className = "set-body";
  const card = document.createElement("div"); card.className = "set-card";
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
    div.innerHTML = '<span class="lbl"><strong>' + t + '</strong><br><span class="set-help-desc">' + d + "</span></span>";
    card.appendChild(div);
  });
  body.appendChild(card);
  root.appendChild(body);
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
  const saved = (() => { try { return localStorage.getItem(voiceStorageKey()) || ""; } catch (_) { return ""; } })();
  const remembered = prefs.voice || saved;
  if (list.some((v) => v.id === remembered)) { state.voice = remembered; state.voiceLocked = true; }
  else state.voice = active || list[0].id;
  if (settingsOpen) buildSettings();
}

function applyHealthPayload(h) {
  if (!h || typeof h !== "object") return;
  if (h.languages && h.languages.length) LANGS = h.languages;
  if (h.quota) Telemetry.quota(h.quota);
  if (!state.modelLocked && (h.fastest || h.model)) state.model = h.fastest || h.model;
  loadVoices(h.tts_voices, h.tts_voice);
}

async function loadHealth() {
  try {
    const res = await fetch(API + "/api/health");
    if (!res.ok) return;
    applyHealthPayload(await res.json());
  } catch (_) { /* offline is fine */ }
}
