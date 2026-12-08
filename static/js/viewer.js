"use strict";

// The viewer beside the conversation: music, video, sites and cards.

/* ═══════════════════════════════════════════════════════════════════════════
   The viewer: music, video, websites, calendar and reference cards, shown
   beside the conversation. Nothing here touches the operating system.
   ═══════════════════════════════════════════════════════════════════════ */

const Dock = (() => {
  let queue = [];          // alternatives for "next"
  let index = 0;
  let lastSpotify = "";    // a way out when YouTube refuses everything
  let pending = null;      // a calendar/draft awaiting "yes"
  let mode = "";           // music | video | site | refs | card
  const el = (id) => document.getElementById(id);

  const ICON_PLAY = '<svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
  const ICON_PAUSE = '<svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>';
  const ICON_PREV = '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><path d="M6 6h2v12H6zm3.5 6 8.5 6V6z"/></svg>';
  const ICON_NEXT = '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><path d="M16 6h2v12h-2zM6 18l8.5-6L6 6z"/></svg>';
  const ICON_BACK = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 5 8 12 15 19"/></svg>';
  const ICON_DOTS = '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>';
  const ICON_X = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  const ICON_FULL = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H5a2 2 0 0 0-2 2v3M21 8V5a2 2 0 0 0-2-2h-3M3 16v3a2 2 0 0 0 2 2h3M16 21h3a2 2 0 0 0 2-2v-3"/></svg>';
  const ICON_RAIL = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="3" y="4" width="18" height="16" rx="3"/><line x1="15" y1="4" x2="15" y2="20"/></svg>';
  const ICON_MUTE = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14"/></svg>';
  const ICON_MUTED = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/></svg>';
  const ICON_VIDEO = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="6" width="14" height="12" rx="2.5"/><path d="M16 10l6-3v10l-6-3z"/></svg>';
  const ICON_EXPAND = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>';
  const ICON_MINIMIZE = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>';
  const ICON_MINI_DASH = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><line x1="5" y1="12" x2="19" y2="12"/></svg>';
  const fmt = (s) => { s = Math.max(0, Math.round(s || 0)); const m = Math.floor(s / 60), h = Math.floor(m / 60);
    return h ? h + ":" + String(m % 60).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0") : m + ":" + String(s % 60).padStart(2, "0"); };
  const ytPost = (frame, func, args) => {
    if (!frame || !frame.contentWindow) return;
    try { frame.contentWindow.postMessage(JSON.stringify({ event: "command", func, args: args || [] }), "*"); } catch (_) {}
  };
  const listen = (frame) => {
    let pings = 0;
    const ping = () => {
      if (!frame || !frame.contentWindow) return;
      try { frame.contentWindow.postMessage(JSON.stringify({ event: "listening", id: "aurora" }), "*"); } catch (_) {}
    };
    frame.addEventListener("load", () => {
      ping();
      const iv = setInterval(() => {
        ping();
        if (++pings >= 6) clearInterval(iv);
      }, 500);
    });
  };

  function open(kind) {
    if (mode === "video" && kind !== "video") Cinema.stop();   // the frame is about to be cleared
    mode = kind || "card";
    const d = el("dock");
    d.dataset.mode = mode;
    d.classList.remove("theater", "mu-expanded", "dragging", "vid-mini");
    d.style.setProperty("--dock-dx", "0px");
    d.style.setProperty("--dock-dy", "0px");
    document.body.classList.remove("video-mini");
    document.body.classList.add("dock-open");
    document.body.classList.toggle("dock-media", mode === "music" || mode === "video");
    d.setAttribute("aria-hidden", "false");
    Music.syncMini();
  }
  /* Fold the panel away. Whatever is playing keeps playing: a song carries on
     in the mini player, and a video stops only when it is dismissed itself. */
  function hide() {
    const d = el("dock");
    document.body.classList.remove("dock-open", "dock-media", "video-mini");
    d.setAttribute("aria-hidden", "true");
    d.classList.remove("theater", "vid-mini");
    if (document.fullscreenElement === d) { try { document.exitFullscreen(); } catch (_) {} }
    mode = "";                 // the attribute stays until the next open, so the
    Music.syncMini();          // generic header does not flash during the fade
  }
  /* The person closed the panel: the video (if any) stops; the music does not. */
  function dismiss() {
    Cinema.stop();
    hide();
    el("dockBody").innerHTML = "";
    queue = []; index = 0;
  }
  /* Everything stops — a new conversation, or "stop". */
  function close() {
    dismiss();
    Music.stop();
  }
  function head(title, link, linkLabel) {
    el("dockTitle").textContent = title || "";
    const a = el("dockOut");
    if (link) { a.href = link; a.textContent = linkLabel || "Open"; a.hidden = false; }
    else a.hidden = true;
  }

  /* ── Cinema: the video player ─────────────────────────────────────────
     The video fills the panel; the chrome is Aurora's own, drawn over it
     and driven through the player's message channel, so it can look like a
     film player instead of an embed. The pointer resting hides the chrome.
     The other results stack down the right as episodes to jump to.        */
  const Cinema = (() => {
    let item = null, root = null, frame = null, t = { cur: 0, dur: 0, state: -1 };
    let idle = 0, railOn = window.innerWidth > 720, muted = false, dragging = false, ended = false;

    const q = (sel) => root ? root.querySelector(sel) : null;

    function show(it) {
      item = it; t = { cur: 0, dur: 0, state: -1 }; ended = false;
      open("video");
      head(it.title, it.watch || it.url, "Open in YouTube");
      const body = el("dockBody");
      body.innerHTML = "";
      root = document.createElement("div");
      root.className = "cin" + (railOn ? "" : " rail-off");
      frame = document.createElement("iframe");
      frame.id = "dockPlayer";
      // The page's origin has to travel with the embed for the player to
      // accept commands and report errors back.
      frame.src = it.embed + "&origin=" + encodeURIComponent(location.origin);
      frame.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
      frame.allowFullscreen = true;
      frame.referrerPolicy = "strict-origin-when-cross-origin";
      frame.title = it.title || "Video";
      listen(frame);
      root.appendChild(frame);

      const ui = document.createElement("div");
      ui.className = "cin-ui";
      const meta = [it.views, it.published, it.length].filter(Boolean)
        .map((x) => "<span>" + escapeHtml(x) + "</span>").join('<i style="opacity:.5">·</i>');
      const ytAcct = (it && it.account) || (state.mediaConnectors && state.mediaConnectors.youtube && state.mediaConnectors.youtube.connected ? state.mediaConnectors.youtube : null);
      const ytLabel = ytAcct ? ("YouTube · " + (ytAcct.account_email || ytAcct.email || "Connected")) : (it.channel || "YouTube");
      ui.innerHTML =
        '<div class="cin-top">'
        + '<button class="liq-btn liq-ico cin-ico press" data-cin="back" aria-label="Minimize video" title="Minimize">' + ICON_MINIMIZE + "</button>"
        + '<div class="cin-crumb" id="cinAcctCrumb">' + escapeHtml(ytLabel) + "</div>"
        + (queue.length > 1 ? '<button class="liq-btn cin-ico text press" data-cin="rail">Up next ' + (queue.length) + "</button>" : "")
        + '<button class="liq-btn liq-ico cin-ico press" data-cin="back" aria-label="Minimize video" title="Minimize">' + ICON_MINI_DASH + "</button>"
        + '<button class="liq-btn liq-ico cin-ico press" data-cin="theater" aria-label="Expand video" title="Expand">' + ICON_EXPAND + "</button>"
        + '<button class="liq-btn liq-ico cin-ico press" data-cin="close" aria-label="Close">' + ICON_X + "</button>"
        + "</div>"
        + '<div class="cin-mid">'
        + '<button class="cin-seek press" data-cin="back10" aria-label="Back 10 seconds"><svg width="46" height="46" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12a8 8 0 1 0 2.3-5.7"/><polyline points="4 3 4 8 9 8"/></svg><b>10</b></button>'
        + '<button class="cin-play press" data-cin="toggle" aria-label="Play or pause"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg></button>'
        + '<button class="cin-seek press" data-cin="fwd10" aria-label="Forward 10 seconds"><svg width="46" height="46" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a8 8 0 1 1-2.3-5.7"/><polyline points="20 3 20 8 15 8"/></svg><b>10</b></button>'
        + "</div>"
        + '<div class="cin-low">'
        + '<div class="cin-info">'
        + '<div class="cin-series">' + escapeHtml(it.channel || "") + "</div>"
        + '<div class="cin-meta">' + meta + (meta ? '<span class="hd">HD</span>' : "") + "</div>"
        + '<h2 class="cin-title">' + escapeHtml(it.title || "") + "</h2>"
        + (it.desc ? '<p class="cin-desc">' + escapeHtml(it.desc) + "</p>" : "")
        + "</div><div></div>"
        + '<div class="cin-ctl">'
        + '<span class="cin-time" data-cin-cur>0:00</span>'
        + '<div class="cin-bar" data-cin-bar><div class="cin-fill"></div><div class="cin-knob" style="left:0"></div><div class="cin-hover">0:00</div></div>'
        + '<span class="cin-time right" data-cin-left>' + escapeHtml(it.length || "") + "</span>"
        + '<div class="cin-tools">'
        + '<button class="liq-btn liq-ico cin-ico press" data-cin="mute" aria-label="Mute">' + ICON_MUTE + "</button>"
        + '<button class="liq-btn liq-ico cin-ico press" data-cin="full" aria-label="Fullscreen">' + ICON_FULL + "</button>"
        + "</div></div></div>";
      root.appendChild(ui);

      // Minimized PiP bottom bar (shown only when #dock.vid-mini is active)
      const miniBar = document.createElement("div");
      miniBar.className = "cin-mini-bar";
      miniBar.innerHTML =
        '<button class="cin-mini-pill press" data-cin="toggle">Pause</button>'
        + '<button class="cin-mini-pill press" data-cin="mute">Mute</button>'
        + '<span class="cin-mini-sp"></span>'
        + '<button class="cin-mini-ico press" data-cin="restore" aria-label="Expand video" title="Expand">' + ICON_EXPAND + "</button>"
        + '<button class="cin-mini-ico press" data-cin="close" aria-label="Close video" title="Close">' + ICON_X + "</button>";
      miniBar.addEventListener("click", (e) => {
        const b = e.target.closest("[data-cin]");
        if (b) { e.stopPropagation(); act(b.dataset.cin); }
      });
      root.appendChild(miniBar);

      if (queue.length > 1) {
        const rail = document.createElement("div");
        rail.className = "cin-rail";
        queue.forEach((alt, i) => {
          const b = document.createElement("button");
          b.className = "cin-ep press" + (i === index ? " on" : "");
          b.style.backgroundImage = "url(" + (alt.poster || alt.thumb) + ")";
          b.innerHTML = '<div class="cin-ep-t">' + (i + 1) + ". " + escapeHtml(alt.title) + "</div>"
            + '<div class="cin-ep-s">' + escapeHtml([alt.length, alt.channel].filter(Boolean).join(" · ")) + "</div>"
            + '<div class="cin-ep-bar"><i></i></div>';
          b.addEventListener("click", (e) => { e.stopPropagation(); index = i; show(queue[i]); });
          rail.appendChild(b);
        });
        ui.appendChild(rail);
        requestAnimationFrame(() => { const on = rail.querySelector(".on"); if (on) on.scrollIntoView({ block: "center" }); });
      }
      body.appendChild(root);

      let touch = false, wasIdle = false;
      ui.addEventListener("click", (e) => {
        const b = e.target.closest("[data-cin]");
        if (b) { e.stopPropagation(); act(b.dataset.cin); return; }
        if (e.target.closest(".cin-bar") || e.target.closest(".cin-rail")) return;
        // Bare surface: a tap on a phone brings the chrome back first.
        if (touch && wasIdle) { wake(); return; }
        act("toggle");
      });
      ui.addEventListener("pointermove", (e) => { if (e.pointerType !== "touch") wake(); });
      ui.addEventListener("mousemove", wake);
      ui.addEventListener("pointerdown", (e) => { touch = e.pointerType === "touch"; wasIdle = root.classList.contains("idle"); if (touch) wake(); });
      ui.addEventListener("pointerleave", () => { if (t.state === 1) rest(); });
      scrub(q("[data-cin-bar]"));
      wake();
    }

    function wake() {
      if (!root) return;
      root.classList.remove("idle");
      clearTimeout(idle);
      idle = setTimeout(() => { if (root && t.state === 1 && !dragging) root.classList.add("idle"); }, 2800);
    }
    function rest() { clearTimeout(idle); idle = setTimeout(() => { if (root && t.state === 1) root.classList.add("idle"); }, 600); }

    function scrub(bar) {
      if (!bar) return;
      const frac = (e) => { const r = bar.getBoundingClientRect(); return Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)); };
      bar.addEventListener("pointermove", (e) => {
        const h = bar.querySelector(".cin-hover");
        if (h) { h.style.left = (frac(e) * 100) + "%"; h.textContent = fmt(frac(e) * (t.dur || 0)); }
        if (dragging) paintTime(frac(e) * (t.dur || 0));
      });
      bar.addEventListener("pointerdown", (e) => { dragging = true; bar.classList.add("drag"); bar.setPointerCapture(e.pointerId); paintTime(frac(e) * (t.dur || 0)); });
      bar.addEventListener("pointerup", (e) => {
        if (!dragging) return;
        dragging = false; bar.classList.remove("drag");
        const to = frac(e) * (t.dur || 0);
        t.cur = to; ytPost(frame, "seekTo", [to, true]); ytPost(frame, "playVideo");
        wake();
      });
      bar.addEventListener("pointercancel", () => { dragging = false; bar.classList.remove("drag"); });
    }

    function paintTime(cur) {
      if (!root) return;
      const dur = t.dur || 0;
      const fill = q(".cin-fill"), knob = q(".cin-knob");
      const pct = dur ? Math.min(100, cur / dur * 100) : 0;
      if (fill) fill.style.width = pct + "%";
      if (knob) knob.style.left = pct + "%";
      const c = q("[data-cin-cur]"), l = q("[data-cin-left]");
      if (c) c.textContent = fmt(cur);
      if (l) l.textContent = dur ? fmt(Math.max(0, dur - cur)) : (item && item.length) || "";
      const ep = q(".cin-ep.on .cin-ep-bar i");
      if (ep) ep.style.width = pct + "%";
      const eps = q(".cin-ep.on .cin-ep-s");
      if (eps && dur) eps.textContent = fmt(Math.max(0, dur - cur)).replace(/^(\d+):(\d\d)$/, "$1m $2s") + " left";
    }
    function paintState() {
      if (!root) return;
      const p = q(".cin-play");
      if (p) {
        const playing = t.state === 1;
        p.classList.toggle("paused", !playing);
        p.innerHTML = playing ? '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>'
                              : '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
        const mp = q('.cin-mini-bar [data-cin="toggle"]');
        if (mp) mp.textContent = playing ? "Pause" : "Play";
      }
      if (t.state === 1) wake(); else { clearTimeout(idle); root.classList.remove("idle"); }
    }

    function act(what) {
      if (what === "toggle") ytPost(frame, t.state === 1 ? "pauseVideo" : "playVideo");
      else if (what === "back10") { t.cur = Math.max(0, t.cur - 10); ytPost(frame, "seekTo", [t.cur, true]); paintTime(t.cur); }
      else if (what === "fwd10") { t.cur = Math.min(t.dur || t.cur + 10, t.cur + 10); ytPost(frame, "seekTo", [t.cur, true]); paintTime(t.cur); }
      else if (what === "mute") {
        muted = !muted; ytPost(frame, muted ? "mute" : "unMute");
        const b = q('[data-cin="mute"]'); if (b) b.innerHTML = muted ? ICON_MUTED : ICON_MUTE;
        const mb = q('.cin-mini-bar [data-cin="mute"]'); if (mb) mb.textContent = muted ? "Unmute" : "Mute";
      }
      else if (what === "rail") { railOn = !railOn; root.classList.toggle("rail-off", !railOn); }
      else if (what === "theater") { el("dock").classList.toggle("theater"); }
      else if (what === "full") fullscreen();
      else if (what === "back") minimize();
      else if (what === "restore") restore();
      else if (what === "close") dismiss();
      wake();
    }
    function minimize() {
      const d = el("dock");
      if (document.fullscreenElement === d) { try { document.exitFullscreen(); } catch (_) {} }
      d.classList.remove("theater", "dragging");
      d.classList.add("vid-mini");
      d.style.setProperty("--dock-dx", "0px");
      d.style.setProperty("--dock-dy", "0px");
      document.body.classList.remove("dock-open", "dock-media");
      document.body.classList.add("video-mini");
    }
    function restore() {
      const d = el("dock");
      d.classList.remove("vid-mini", "dragging");
      d.style.setProperty("--dock-dx", "0px");
      d.style.setProperty("--dock-dy", "0px");
      document.body.classList.remove("video-mini");
      document.body.classList.add("dock-open", "dock-media");
      mode = "video";
    }
    function fullscreen() {
      const d = el("dock");
      if (document.fullscreenElement === d) { document.exitFullscreen().catch(() => {}); return; }
      if (d.classList.contains("theater")) { d.classList.remove("theater"); return; }
      if (d.requestFullscreen) d.requestFullscreen().catch(() => d.classList.add("theater"));
      else d.classList.add("theater");          // iOS: no element fullscreen; fill the viewport instead
    }
    function control(cmd) {
      if (cmd === "play") ytPost(frame, "playVideo");
      else if (cmd === "pause") ytPost(frame, "pauseVideo");
      else if (cmd === "toggle") act("toggle");
      else if (cmd === "next" && queue.length) { index = (index + 1) % queue.length; show(queue[index]); }
      else if (cmd === "previous" && queue.length) { index = (index - 1 + queue.length) % queue.length; show(queue[index]); }
      else if (cmd === "close") dismiss();
      else if (cmd === "fullscreen") fullscreen();
      else if (cmd === "mute") { if (!muted) act("mute"); }
      else if (cmd === "unmute") { if (muted) act("mute"); }
    }
    function volume(pct) { ytPost(frame, "setVolume", [pct]); }
    function info(msg) {
      const i = msg.info || {};
      if (typeof i.currentTime === "number" && !dragging) t.cur = i.currentTime;
      if (typeof i.duration === "number" && i.duration) t.dur = i.duration;
      if (typeof i.playerState === "number" && i.playerState !== t.state) {
        if (i.playerState === 1 && t.state !== 1 && state.voiceVolume != null) ytPost(frame, "setVolume", [Math.round(state.voiceVolume * 100)]);
        t.state = i.playerState; paintState();
      }
      if (typeof i.muted === "boolean" && i.muted !== muted) { muted = i.muted; const b = q('[data-cin="mute"]'); if (b) b.innerHTML = muted ? ICON_MUTED : ICON_MUTE; }
      if (!dragging) paintTime(t.cur);
      if (t.state === 0 && !ended) {                 // finished: roll on to the next
        ended = true;
        if (queue.length > 1) setTimeout(() => { if (ended && root) control("next"); }, 900);
      }
    }
    function state(n) { if (n !== t.state) { t.state = n; paintState(); } if (n === 0) info({ info: { playerState: 0 } }); }
    /* Every upload in the pool refused: say so, with the two ways out. */
    function dead() {
      if (!root) return;
      const it = queue[0] || item || {};
      const box = document.createElement("div");
      box.className = "cin-dead";
      box.innerHTML = "<b>Only plays on YouTube itself</b><span>The rights holder does not allow this one inside other apps.</span>";
      const row = document.createElement("div"); row.className = "row";
      const yt = document.createElement("a");
      yt.className = "liq-btn solid mu-pill press"; yt.textContent = "Open in YouTube";
      yt.href = it.watch || it.url || "#"; yt.target = "_blank"; yt.rel = "noopener";
      row.appendChild(yt);
      if (lastSpotify) {
        const sp = document.createElement("a");
        sp.className = "liq-btn mu-pill press"; sp.textContent = "Try on Spotify";
        sp.href = lastSpotify; sp.target = "_blank"; sp.rel = "noopener";
        row.appendChild(sp);
      }
      box.appendChild(row);
      root.appendChild(box);
      root.classList.remove("idle");
    }
    function stop() {
      clearTimeout(idle);
      if (frame) { try { frame.src = "about:blank"; } catch (_) {} }
      frame = null; root = null; item = null; t = { cur: 0, dur: 0, state: -1 };
    }
    function keys(e) {
      if (!root || mode !== "video") return false;
      const typing = /^(INPUT|TEXTAREA)$/.test((e.target && e.target.tagName) || "") || (e.target && e.target.isContentEditable);
      if (typing) return false;
      if (e.code === "Space" || e.key === "k") act("toggle");
      else if (e.key === "ArrowLeft" || e.key === "j") act("back10");
      else if (e.key === "ArrowRight" || e.key === "l") act("fwd10");
      else if (e.key === "f") act("full");
      else if (e.key === "m") act("mute");
      else if (e.key === "Escape") { if (document.fullscreenElement || el("dock").classList.contains("theater")) fullscreen(); else dismiss(); }
      else return false;
      e.preventDefault();
      return true;
    }
    return { show, control, volume, info, state, dead, stop, keys, active: () => !!root && mode === "video",
             playing: () => !!root && mode === "video" && t.state === 1,
             frame: () => frame };
  })();
  window.addEventListener("keydown", (e) => { if (Cinema.keys(e)) e.stopImmediatePropagation(); }, true);
  function showVideo(item) { Cinema.show(item); }
  function player(cmd) { Cinema.control(cmd); }
  function playerVolume(pct) { Cinema.volume(pct); }

  function showSite(view) {
    if (!view.embeddable) {
      // The site refuses to be framed — most do. A new tab is what the person
      // asked for anyway.
      window.open(view.url, "_blank", "noopener");
      return;
    }
    open();
    head(view.title || view.host, view.url, "Open in a new tab");
    const body = el("dockBody");
    body.innerHTML = "";
    const frame = document.createElement("iframe");
    frame.id = "dockSite";
    frame.src = view.url;
    frame.referrerPolicy = "no-referrer";
    frame.sandbox = "allow-scripts allow-same-origin allow-forms allow-popups";
    body.appendChild(frame);
  }

  /* Calendar: an .ics the person saves (opens in whatever calendar they use,
     on any platform) or a Google Calendar link. Nothing is written for them. */
  function showCalendar(view) {
    open();
    head("Calendar event", null);
    const body = el("dockBody");
    body.innerHTML = "";
    const card = document.createElement("div");
    card.className = "dock-card";
    card.innerHTML =
      '<div class="dock-card-title">' + escapeHtml(view.title) + "</div>"
      + '<div class="dock-card-sub">' + escapeHtml(view.when) + " · " + view.minutes + " min</div>";
    const acts = document.createElement("div");
    acts.className = "dock-card-acts";
    const ics = document.createElement("button");
    ics.className = "st-go press"; ics.textContent = "Save to my calendar (.ics)";
    ics.addEventListener("click", () => {
      const blob = new Blob([view.ics], { type: "text/calendar;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob); a.download = view.filename || "event.ics";
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      toast("Open the downloaded file to add it.", 2600);
    });
    const g = document.createElement("a");
    g.className = "st-chip press"; g.textContent = "Add to Google Calendar";
    g.href = view.gcal; g.target = "_blank"; g.rel = "noopener";
    acts.append(ics, g);
    card.appendChild(acts);
    body.appendChild(card);
  }

  /* ── Music: a song is only a song ─────────────────────────────────────
     Full-length audio comes from YouTube when the owner allows off-site
     playback — but the video never shows: the player lives off-screen in
     #muEngine and only the sound comes through. When YouTube refuses (most
     major-label music) the same card plays Apple's 30-second preview, a
     plain audio file that cannot be blocked. One card either way: artwork,
     title, artist, progress, the artist's top songs and similar songs to
     tap, a playlist that is yours, and a mini player that keeps the song
     going while the panel is closed. "Show the video" moves the player into
     the card for anyone who wants to see it.                              */
  const Music = (() => {
    let view = null, track = null, source = "none", ytQueue = [], ytIndex = 0;
    let audio = null, links = {}, tick = 0, yt = { cur: 0, dur: 0, state: -1 };
    let list = [], listIndex = 0;          // the preview queue: current + what follows
    let frame = null, showVideo = false, accent = "#b9c4ff", loading = "";
    let stallTimer = 0, tapTimer = 0;
    const plKey = () => (state.user && state.user.id) ? ("aurora.playlist.u" + state.user.id) : "aurora.playlist";

    const card = () => el("dockBody").querySelector(".mu");
    const q = (sel) => { const c = card(); return c ? c.querySelector(sel) : null; };
    const now = () => list[listIndex] || track || {};

    /* ── Playlist: yours, scoped per account ─────────────────────────── */
    function playlist() { try { return JSON.parse(localStorage.getItem(plKey()) || "[]"); } catch (_) { return []; } }
    function savePlaylist(items) { try { localStorage.setItem(plKey(), JSON.stringify(items.slice(0, 200))); } catch (_) {} }
    const same = (a, b) => a && b && a.title === b.title && a.artist === b.artist;
    function inPlaylist(t) { return playlist().some((x) => same(x, t)); }
    function addToPlaylist(t) {
      t = t || now();
      if (!t.title) return "Nothing is playing.";
      const items = playlist();
      if (items.some((x) => same(x, t))) return t.title + " is already in your playlist.";
      items.push({ title: t.title, artist: t.artist, art: t.art, preview: t.preview, seconds: t.seconds, album: t.album, year: t.year });
      savePlaylist(items);
      paint(); renderLists();
      return "Added " + t.title + " to your playlist.";
    }
    function removeFromPlaylist(t) {
      savePlaylist(playlist().filter((x) => !same(x, t)));
      paint(); renderLists();
    }
    function playPlaylist() {
      const items = playlist();
      if (!items.length) return "Your playlist is empty — say add this to my playlist while a song plays.";
      playRow(items[0], items);
      return "Playing your playlist.";
    }

    /* ── Painting ───────────────────────────────────────────────────── */
    function paint() {
      const cur = source === "preview" && audio ? audio.currentTime : yt.cur;
      const dur = source === "preview" && audio ? (audio.duration || 30) : (yt.dur || now().seconds || 0);
      const playing = source === "preview" ? !!(audio && !audio.paused) : yt.state === 1;
      const pct = dur ? Math.min(100, cur / dur * 100) : 0;
      const c = card();
      if (c) {
        c.classList.toggle("paused", !playing);
        const fill = q(".mu-fill"), knob = q(".mu-knob");
        if (fill) fill.style.width = pct + "%";
        if (knob) knob.style.left = pct + "%";
        const t1 = q("#muCur"), t2 = q("#muDur");
        if (t1) t1.textContent = fmt(cur);
        if (t2) t2.textContent = fmt(dur);
        const pp = q("#muPlay"); if (pp) pp.innerHTML = playing ? ICON_PAUSE : ICON_PLAY;
        const big = q("#muBig"); if (big) big.innerHTML = playing ? ICON_PAUSE : ICON_PLAY;
        const badge = q("#muSource");
        if (badge) {
          badge.textContent = loading ? loading : source === "preview" ? "30-second preview" : source === "youtube" ? "Full track" : "";
          badge.classList.toggle("live", source === "youtube");
          badge.hidden = !badge.textContent;
        }
        const pl = q("#muAdd");
        if (pl) { const has = inPlaylist(now()); pl.classList.toggle("on", has); pl.innerHTML = (has ? "✓ In playlist" : "+ Add to playlist"); }
        c.querySelectorAll(".mu-row").forEach((r) => {
          const on = same({ title: r.dataset.title, artist: r.dataset.artist }, now());
          r.classList.toggle("on", on); r.classList.toggle("playing", on && playing);
        });
        const vb = q("#muVideoBtn"); if (vb) vb.classList.toggle("on", showVideo);
        const vq = q("#muVideoQuick");
        if (vq) {
          vq.classList.toggle("on", showVideo);
          vq.hidden = source !== "youtube";
        }
      }
      const mini = el("miniPlayer");
      if (mini && !mini.hidden) {
        mini.classList.toggle("playing", playing);
        el("miniFill").style.width = pct + "%";
        el("miniPlay").innerHTML = playing ? ICON_PAUSE : ICON_PLAY;
      }
    }

    function stopAudio() {
      if (audio) { try { audio.pause(); audio.src = ""; } catch (_) {} audio = null; }
      clearInterval(tick); tick = 0;
      clearTimeout(stallTimer); clearTimeout(tapTimer);
    }

    /* The engine frame: created once, parked off-screen, moved into the
       card when the video is wanted and back out when it is not. */
    function engineFrame() {
      if (frame) return frame;
      frame = document.createElement("iframe");
      frame.id = "dockPlayer";
      frame.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
      frame.allowFullscreen = true;
      frame.referrerPolicy = "strict-origin-when-cross-origin";
      frame.title = "Music";
      listen(frame);
      el("muEngine").appendChild(frame);
      return frame;
    }
    /* "Show the video": the engine is not moved — moving an iframe reloads
       it and the song would start over. It is laid over the card's video
       slot instead and follows it while the card scrolls. */
    let slotRaf = 0;
    function placeFrame() {
      const c = card(); if (c) c.classList.toggle("show-video", showVideo);
      cancelAnimationFrame(slotRaf);
      const eng = el("muEngine");
      const slot = q(".mu-video");
      if (!showVideo || !slot || !frame) { eng.style.cssText = ""; return; }
      const follow = () => {
        const s = q(".mu-video");
        if (!s || !showVideo || mode !== "music") { eng.style.cssText = ""; return; }
        const r = s.getBoundingClientRect(), dr = el("dock").getBoundingClientRect();
        const top = Math.max(0, dr.top - r.top), bottom = Math.max(0, r.bottom - dr.bottom);
        eng.style.cssText = "left:" + r.left + "px;top:" + r.top + "px;width:" + r.width + "px;height:" + r.height + "px;"
          + "opacity:1;pointer-events:auto;z-index:58;clip-path:inset(" + top + "px 0 " + bottom + "px 0 round 18px)";
        slotRaf = requestAnimationFrame(follow);
      };
      follow();
    }

    function useYouTube(i) {
      if (!ytQueue.length) return false;
      stopAudio();
      ytIndex = Math.max(0, Math.min(i, ytQueue.length - 1));
      const item = ytQueue[ytIndex];
      source = "youtube"; yt = { cur: 0, dur: 0, state: -1 }; loading = "Finding the full track…";
      const f = engineFrame();
      placeFrame();
      f.src = item.embed + "&origin=" + encodeURIComponent(location.origin);
      clearTimeout(stallTimer);
      stallTimer = setTimeout(() => {
        // No error and no playback after this long means the browser refused
        // to start the sound on its own; the card shows paused and a tap on
        // play starts it. It is not skipped: the next upload would be
        // refused for the same reason.
        if (source === "youtube" && ytIndex === ytQueue.indexOf(item) && loading) { loading = ""; paint(); }
      }, 9000);
      paint();
      return true;
    }

    /* Apple's preview: a plain <audio>, routed through the analyser so the
       ribbon reacts to it like it does to Aurora's voice. */
    function usePreview(i) {
      stopAudio();
      const qlist = list.length ? list : (track && track.preview ? [track] : []);
      if (!qlist.length) return false;
      if (frame) { try { frame.src = "about:blank"; } catch (_) {} }
      listIndex = Math.max(0, Math.min(i, qlist.length - 1));
      const item = qlist[listIndex];
      if (!item.preview) return false;
      source = "preview"; loading = "";
      audio = new window.Audio(item.preview);
      audio.crossOrigin = "anonymous";
      audio.volume = level();
      try { Audio.attachElement(audio); } catch (_) {}
      audio.addEventListener("ended", () => { if (listIndex < qlist.length - 1) playRow(qlist[listIndex + 1], qlist); else paint(); });
      audio.play().catch(() => {});
      tick = setInterval(paint, 250);
      paint();
      return true;
    }

    /* Called when every YouTube upload in the pool refused. */
    function youtubeExhausted() {
      if (source === "preview") return true;
      if (usePreview(listIndex)) {
        toast("Full track is blocked here — playing the 30-second preview.", 3200);
        return true;
      }
      loading = "Nothing playable found — use the links in the menu.";
      source = "none"; paint();
      return false;
    }
    function youtubeInfo(msg) {
      if (source !== "youtube") return;
      const i = msg.info || {};
      if (typeof i.currentTime === "number") yt.cur = i.currentTime;
      if (typeof i.duration === "number" && i.duration) yt.dur = i.duration;
      if (typeof i.playerState === "number") {
        if (i.playerState === 1 && yt.state !== 1) {
          clearTimeout(stallTimer); clearTimeout(tapTimer);
          ytPost(frame, "setVolume", [Math.round(level() * 100)]);
        }
        yt.state = i.playerState;
      }
      if (yt.state === 1 && loading) loading = "";
      if (yt.state === 0) { yt.state = 2; const next = list[listIndex + 1]; if (next) playRow(next, list); }
      paint();
    }
    function youtubeState(n) { if (source === "youtube") { youtubeInfo({ info: { playerState: n } }); } }
    /* The player is ready but has not started: the autoplay flag is honoured
       for the first frame and ignored for later ones in some browsers, so
       the start is asked for explicitly — a scripted play the page's own
       activation allows. */
    function youtubeReady() {
      if (source === "youtube" && loading) ytPost(frame, "playVideo");
    }
    function ytSkipOrFallback() {
      if (source !== "youtube") return;
      if (ytIndex < ytQueue.length - 1) { ytQueue.splice(ytIndex, 1); useYouTube(ytIndex); }
      else youtubeExhausted();
    }

    function control(cmd) {
      if (source === "preview" && audio) {
        if (cmd === "play") audio.play().catch(() => {});
        else if (cmd === "pause") audio.pause();
        else if (cmd === "toggle") { audio.paused ? audio.play().catch(() => {}) : audio.pause(); }
        else if (cmd === "next") { const n = list[listIndex + 1]; if (n) playRow(n, list); }
        else if (cmd === "previous") { const p = list[listIndex - 1]; if (p) playRow(p, list); else audio.currentTime = 0; }
        paint(); return;
      }
      if (cmd === "play" || (cmd === "toggle" && yt.state !== 1)) {
        ytPost(frame, "playVideo");
        // A play that goes unanswered means the frame is dead: use the preview.
        clearTimeout(tapTimer);
        tapTimer = setTimeout(() => { if (source === "youtube" && yt.state !== 1 && yt.state !== 3) youtubeExhausted(); }, 4000);
      }
      else if (cmd === "pause") ytPost(frame, "pauseVideo");
      else if (cmd === "toggle") ytPost(frame, "pauseVideo");
      else if (cmd === "next") { const n = list[listIndex + 1]; if (n) playRow(n, list); else if (ytQueue.length > 1) useYouTube((ytIndex + 1) % ytQueue.length); }
      else if (cmd === "previous") { const p = list[listIndex - 1]; if (p) playRow(p, list); else ytPost(frame, "seekTo", [0, true]); }
    }
    let ducked = false;
    function level() { const v = state.voiceVolume == null ? 1 : state.voiceVolume; return ducked ? v * 0.22 : v; }
    function volume(v) {
      const k = ducked ? 0.22 : 1;
      if (audio) audio.volume = v * k;
      ytPost(frame, "setVolume", [Math.round(v * k * 100)]);
    }
    function duck(on) {
      if (ducked === !!on) return;
      ducked = !!on;
      if (source === "none" || source === "pending") return;
      volume(state.voiceVolume == null ? 1 : state.voiceVolume);
    }
    function seek(frac) {
      if (source === "preview" && audio && audio.duration) {
        audio.currentTime = frac * audio.duration;
      } else {
        const dur = yt.dur || (now() && now().seconds) || 0;
        if (dur) {
          yt.cur = frac * dur;
          ytPost(frame, "seekTo", [yt.cur, true]);
        }
      }
      paint();
    }

    /* The album's own colour, for the title accent and the progress bar. */
    function pickAccent(url) {
      accent = "#b9c4ff";
      if (!url) return;
      const img = new Image();
      img.crossOrigin = "anonymous";
      img.onload = () => {
        try {
          const c = document.createElement("canvas"); c.width = c.height = 12;
          const x = c.getContext("2d"); x.drawImage(img, 0, 0, 12, 12);
          const d = x.getImageData(0, 0, 12, 12).data;
          let best = null, bestS = -1;
          for (let i = 0; i < d.length; i += 4) {
            const r = d[i], g = d[i + 1], b = d[i + 2];
            const mx = Math.max(r, g, b), mn = Math.min(r, g, b), s = mx ? (mx - mn) / mx : 0, l = (mx + mn) / 510;
            const score = s * (1 - Math.abs(l - 0.55));
            if (score > bestS) { bestS = score; best = [r, g, b]; }
          }
          if (best && bestS > 0.22) {          // a grey sleeve keeps the default accent
            // Lift it so it reads on dark glass.
            const k = 1.25, lift = 70;
            const to = (v) => Math.min(255, Math.round(v * k + lift));
            accent = "rgb(" + to(best[0]) + "," + to(best[1]) + "," + to(best[2]) + ")";
            const c2 = card(); if (c2) c2.style.setProperty("--mu-accent", accent);
          }
        } catch (_) {}
      };
      img.src = url;
    }

    const cleanTitle = (t) => (t || "").replace(/\s*[\(\[](?:feat|ft|with|from)\b[^\)\]]*[\)\]]/ig, "").trim();
    function titleHtml(t) {
      const words = cleanTitle(t).split(/\s+/);
      if (words.length < 2) return escapeHtml(words[0] || "");
      const last = words.pop();
      return escapeHtml(words.join(" ")) + " <em>" + escapeHtml(last) + "</em>";
    }

    function row(item, listRef) {
      const b = document.createElement("button");
      b.className = "mu-row press";
      b.dataset.title = item.title; b.dataset.artist = item.artist;
      b.innerHTML = '<img loading="lazy" alt="" src="' + escapeHtml(item.art || "") + '">'
        + '<div class="mu-row-m"><div class="mu-row-t">' + escapeHtml(cleanTitle(item.title)) + "</div>"
        + '<div class="mu-row-a">' + escapeHtml(item.artist || "") + "</div></div>"
        + '<span class="eq"><i></i><i></i><i></i></span>'
        + '<span class="mu-row-d">' + (item.seconds ? fmt(item.seconds) : escapeHtml(item.year || "")) + "</span>";
      b.addEventListener("click", () => playRow(item, listRef));
      return b;
    }
    function section(title, items, listRef, extra) {
      if (!items || !items.length) return null;
      const s = document.createElement("section");
      s.className = "mu-sec liq-in";
      s.innerHTML = "<h3>" + escapeHtml(title) + "</h3>";
      const l = document.createElement("div"); l.className = "mu-list";
      items.forEach((it) => l.appendChild(row(it, listRef)));
      s.appendChild(l);
      if (extra) s.appendChild(extra);
      return s;
    }
    function renderLists() {
      const host = q("#muLists");
      if (!host) return;
      host.innerHTML = "";
      const mine = playlist();
      const top = (track && track.top) || [];
      const similar = (track && track.similar) || [];
      const s1 = section("Top Songs", top.slice(0, 5), top);
      if (s1) host.appendChild(s1);
      if (top.length > 5) {
        const more = document.createElement("div"); more.className = "mu-seeall";
        const b = document.createElement("button"); b.className = "liq-btn press"; b.textContent = "+ See all";
        b.addEventListener("click", () => { s1.querySelector(".mu-list").innerHTML = ""; top.forEach((it) => s1.querySelector(".mu-list").appendChild(row(it, top))); more.remove(); paint(); });
        more.appendChild(b); host.appendChild(more);
      }
      const s2 = section("Similar Songs", similar.slice(0, 5), similar);
      if (s2) host.appendChild(s2);
      const s3 = section("My Playlist", mine, mine);
      if (s3) {
        s3.querySelectorAll(".mu-row").forEach((r) => {
          const x = document.createElement("button");
          x.className = "mu-btn small press"; x.title = "Remove"; x.innerHTML = ICON_X;
          x.style.width = "30px"; x.style.height = "30px"; x.style.marginRight = "6px";
          x.addEventListener("click", (e) => { e.stopPropagation(); removeFromPlaylist({ title: r.dataset.title, artist: r.dataset.artist }); });
          r.appendChild(x);
        });
        host.appendChild(s3);
      }
      paint();
    }

    /* Build the card from the current state. Nothing here starts sound. */
    function render() {
      open("music");
      const t = now();
      head(t.title || (view && view.query) || "Music", null);
      const body = el("dockBody");
      body.innerHTML = "";
      const c = document.createElement("div");
      c.className = "mu" + (showVideo ? " show-video" : "");
      c.style.setProperty("--mu-accent", accent);
      const art = t.art || (ytQueue[0] && ytQueue[0].thumb) || "";
      const meta = [t.genre || (track && track.genre), t.album || (track && track.album), t.year || (track && track.year)].filter(Boolean);
      const spAcct = (view && view.account) || (state.mediaConnectors && state.mediaConnectors.spotify && state.mediaConnectors.spotify.connected ? state.mediaConnectors.spotify : null);
      const spPill = spAcct ? ('<span class="mu-acct-badge" id="muAcctBadge">Spotify · ' + escapeHtml(spAcct.account_email || spAcct.email || "Connected") + "</span>") : "";
      c.innerHTML =
        '<div class="mu-ambient" style="background-image:url(' + escapeHtml(art) + ')"></div>'
        /* Minimal chrome: close + options tucked top-right */
        + '<div class="mu-chrome">'
        + '<span id="muSource" class="mu-source" hidden></span>'
        + spPill
        + '<div class="mu-chrome-r">'
        + '<button class="liq-btn liq-ico press" id="muVideoQuick" aria-label="Toggle video" title="Show or hide video" hidden>' + ICON_VIDEO + "</button>"
        + '<button class="liq-btn liq-ico press" id="muExpandQuick" aria-label="Expand player" title="Expand">' + ICON_EXPAND + "</button>"
        + '<button class="liq-btn liq-ico press" id="muMenuBtn" aria-label="More" title="More options">' + ICON_DOTS + "</button>"
        + '<button class="liq-btn liq-ico press" id="muBack" aria-label="Hide the player" title="Minimize">' + ICON_X + "</button>"
        + "</div></div>"
        /* Overflow menu */
        + '<div class="mu-menu liquid" id="muMenu">'
        + '<button id="muAdd">+ Add to playlist</button>'
        + '<button id="muExpand"><span>Songs &amp; Similar</span></button>'
        + '<button id="muVideoBtn">' + ICON_VIDEO + "<span>" + (showVideo ? "Hide the video" : "Show the video") + "</span></button>"
        + (links.spotify ? '<a target="_blank" rel="noopener" href="' + escapeHtml(links.spotify) + '">Open in Spotify</a>' : "")
        + (links.apple ? '<a target="_blank" rel="noopener" href="' + escapeHtml(links.apple) + '">Open in Apple Music</a>' : "")
        + (links.ytmusic ? '<a target="_blank" rel="noopener" href="' + escapeHtml(links.ytmusic) + '">Open in YouTube Music</a>' : "")
        + (ytQueue[ytIndex] ? '<a target="_blank" rel="noopener" href="' + escapeHtml(ytQueue[ytIndex].watch) + '">Open in YouTube</a>' : "")
        + '<button id="muStop">' + ICON_X + "<span>Stop</span></button>"
        + "</div>"
        /* Top row: art + title/artist */
        + '<div class="mu-pill-body">'
        + '<div class="mu-hero"><div class="mu-artwrap"><div class="mu-glow" style="background-image:url(' + escapeHtml(art) + ')"></div>'
        + '<img id="muArt" class="mu-art" alt="" src="' + escapeHtml(art) + '"></div></div>'
        + '<div class="mu-head"><div>'
        + '<div id="muTitle" class="mu-title" title="' + escapeHtml(t.title || "") + '">' + titleHtml(t.title || (view && view.query) || "") + "</div>"
        + '<div id="muArtist" class="mu-artist">' + escapeHtml(t.artist || "") + "</div>"
        + "</div></div>"
        + "</div>"
        /* Middle row: centred transport controls */
        + '<div class="mu-ctl">'
        + '<button class="mu-btn press" data-mu="previous" aria-label="Previous">' + ICON_PREV + "</button>"
        + '<button class="mu-btn mu-main press" id="muPlay" data-mu="toggle" aria-label="Play or pause">' + ICON_PAUSE + "</button>"
        + '<button class="mu-btn press" data-mu="next" aria-label="Next">' + ICON_NEXT + "</button>"
        + "</div>"
        /* Bottom row: clean progress bar */
        + '<div class="mu-scrub"><div class="mu-bar" id="muBar"><div class="mu-fill"></div><div class="mu-knob" style="left:0"></div></div>'
        + '<div class="mu-times"><span id="muCur">0:00</span><span id="muDur">' + fmt(t.seconds || 0) + "</span></div></div>"
        /* Video slot (shown only when "Show video" is toggled) */
        + '<div class="mu-video"></div>'
        /* Related lists (shown only when expanded from menu) */
        + '<div id="muLists"></div>';
      body.appendChild(c);

      c.querySelectorAll("[data-mu]").forEach((b) => b.addEventListener("click", () => control(b.dataset.mu)));
      c.querySelector("#muBack").addEventListener("click", minimize);
      c.querySelector("#muStop").addEventListener("click", () => { stop(); dismiss(); });
      c.querySelector("#muAdd").addEventListener("click", () => { toast(addToPlaylist(now()), 2200); menu.classList.remove("open"); });
      const expandBtn = c.querySelector("#muExpand");
      const expandQuick = c.querySelector("#muExpandQuick");
      const toggleExpand = () => {
        const dock = el("dock");
        const expanded = dock.classList.toggle("mu-expanded");
        const sp = expandBtn && expandBtn.querySelector("span");
        if (sp) sp.textContent = expanded ? "Hide Songs & Similar" : "Songs & Similar";
        if (expandQuick) expandQuick.classList.toggle("on", expanded);
        if (expanded) renderLists();
      };
      if (expandBtn) expandBtn.addEventListener("click", () => { toggleExpand(); menu.classList.remove("open"); });
      if (expandQuick) expandQuick.addEventListener("click", toggleExpand);
      const menu = c.querySelector("#muMenu");
      c.querySelector("#muMenuBtn").addEventListener("click", (e) => { e.stopPropagation(); menu.classList.toggle("open"); });
      c.addEventListener("click", (e) => { if (!e.target.closest("#muMenu") && !e.target.closest("#muMenuBtn")) menu.classList.remove("open"); });
      c.querySelector("#muVideoBtn").addEventListener("click", () => { toggleVideo(!showVideo); menu.classList.remove("open"); });
      const vqBtn = c.querySelector("#muVideoQuick");
      if (vqBtn) vqBtn.addEventListener("click", () => toggleVideo(!showVideo));
      const bar = c.querySelector("#muBar");
      const frac = (e) => { const r = bar.getBoundingClientRect(); return Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)); };
      let drag = false;
      bar.addEventListener("pointerdown", (e) => {
        drag = true;
        bar.classList.add("drag");
        try { bar.setPointerCapture(e.pointerId); } catch (_) {}
        const f = bar.querySelector(".mu-fill"), k = bar.querySelector(".mu-knob");
        if (f) f.style.width = frac(e) * 100 + "%";
        if (k) k.style.left = frac(e) * 100 + "%";
      });
      bar.addEventListener("pointermove", (e) => { if (drag) { const f = bar.querySelector(".mu-fill"), k = bar.querySelector(".mu-knob"); f.style.width = frac(e) * 100 + "%"; k.style.left = frac(e) * 100 + "%"; } });
      bar.addEventListener("pointerup", (e) => { if (!drag) return; drag = false; bar.classList.remove("drag"); seek(frac(e)); });
      bar.addEventListener("pointercancel", () => { drag = false; bar.classList.remove("drag"); });
      placeFrame();
      if (el("dock").classList.contains("mu-expanded")) renderLists();
      paint();
    }

    /* A new song, from a spoken "play X". */
    function show(v) {
      stopAudio();
      view = v;
      track = v.track || null;
      links = v.links || {};
      ytQueue = v.results || []; ytIndex = 0;
      list = track ? [track].concat(track.similar || []) : [];
      listIndex = 0;
      source = "none"; loading = ""; showVideo = false;
      lastSpotify = links.spotify || "";
      pickAccent(track && track.art);
      render();
      if (ytQueue.length) useYouTube(0);
      else if (!usePreview(0)) { loading = "Nothing playable found — use the links in the menu."; paint(); }
    }

    /* A song chosen from a list. The preview starts at once; the full track
       follows when the server has found it. */
    let playSeq = 0;
    function playRow(item, listRef) {
      if (!item) return;
      if (same(item, now()) && source !== "none" && source !== "pending") { control("toggle"); return; }
      const seq = ++playSeq;
      stopAudio();
      if (frame) { try { frame.src = "about:blank"; } catch (_) {} }
      list = listRef && listRef.length ? listRef.slice() : [item];
      listIndex = Math.max(0, list.findIndex((x) => same(x, item)));
      track = Object.assign({}, track || {}, item, { top: (track && track.top) || [], similar: (track && track.similar) || [] });
      ytQueue = []; ytIndex = 0; source = "pending"; yt = { cur: 0, dur: 0, state: -1 }; loading = "Loading…";
      pickAccent(item.art);
      // The card opens unless the panel is busy with something else.
      if (mode === "music" || !document.body.classList.contains("dock-open")) render(); else syncMini();
      const fallback = () => { if (seq !== playSeq) return; if (!usePreview(listIndex)) { source = "none"; loading = "Nothing playable found."; paint(); syncMini(); } };
      fetch(API + "/api/view/music?q=" + encodeURIComponent(item.title + " " + (item.artist || "")))
        .then((r) => r.json()).then((v) => {
          if (seq !== playSeq) return;
          if (!v || !v.ok) { fallback(); return; }
          links = v.links || links;
          if (v.track) {
            // Keep the list the person is walking through; refresh the rest.
            track = Object.assign({}, v.track, { top: (v.track.top && v.track.top.length) ? v.track.top : track.top, similar: (v.track.similar && v.track.similar.length) ? v.track.similar : track.similar });
            list[listIndex] = Object.assign({}, list[listIndex], { preview: v.track.preview || list[listIndex].preview, art: v.track.art || list[listIndex].art, seconds: v.track.seconds || list[listIndex].seconds });
          }
          ytQueue = v.results || [];
          if (mode === "music") render();
          if (!ytQueue.length || !useYouTube(0)) fallback();
        }).catch(fallback);
    }

    function toggleVideo(on) {
      showVideo = !!on;
      if (showVideo && source !== "youtube") { toast("Only the preview is playing — there is no video for it.", 2600); showVideo = false; }
      // The engine's frame is what gets laid over the slot — make sure it exists.
      if (showVideo) engineFrame();
      placeFrame();
      const vb = q("#muVideoBtn span"); if (vb) vb.textContent = showVideo ? "Hide the video" : "Show the video";
      paint();
    }

    function syncMini() {
      const mini = el("miniPlayer");
      if (!mini) return;
      const on = source !== "none" && mode !== "music";
      if (on) {
        const t = now();
        mini.hidden = false;
        el("miniArt").src = t.art || "";
        el("miniTitle").textContent = cleanTitle(t.title) || "Music";
        el("miniArtist").textContent = t.artist || "";
        void mini.offsetWidth;                 // commit `hidden` so the fade runs
        mini.classList.add("on");
        paint();
      } else {
        mini.classList.remove("on");
        setTimeout(() => { if (!mini.classList.contains("on")) mini.hidden = true; }, 300);
      }
    }
    function minimize() { hide(); }
    function reopen() { if (source === "none") return; render(); }
    function stop() {
      stopAudio();
      if (frame) { try { frame.src = "about:blank"; } catch (_) {} }
      source = "none"; track = null; list = []; listIndex = 0; ytQueue = []; loading = ""; showVideo = false;
      syncMini();
    }

    /* Spoken or typed, while a song is playing. */
    function command(text) {
      const t = (text || "").toLowerCase().trim();
      if (!t) return null;
      if (/\b(add|save|put)\b.*\b(playlist|favou?rites?)\b/.test(t)) return addToPlaylist(now());
      if (/\b(remove|delete|take)\b.*\b(playlist|favou?rites?)\b/.test(t)) { removeFromPlaylist(now()); return "Removed from your playlist."; }
      if (/\b(play|start|shuffle)\b.*\bmy (playlist|favou?rites?)\b/.test(t)) return playPlaylist();
      if (source === "none") return null;
      if (/\b(show|see|watch|open|display)\b.*\b(video|visuals?|clip)\b/.test(t)) {
        if (source !== "youtube") return "There is no video for this one — only the preview is playing.";
        if (mode !== "music") render();
        toggleVideo(true);
        return "Here is the video.";
      }
      if (/\b(hide|close|remove|no)\b.*\b(video|visuals?|clip)\b/.test(t)) { toggleVideo(false); return "Video hidden."; }
      if (/\b(show|open|bring back|expand)\b.*\b(player|music|song)\b/.test(t) && mode !== "music") { reopen(); return "Here it is."; }
      if (/\b(hide|minimi[sz]e|fold|collapse)\b.*\b(player|music|panel|this)\b/.test(t) && mode === "music") { minimize(); return "Folded away — still playing."; }
      return null;
    }

    function wireMini() {
      const mini = el("miniPlayer");
      if (!mini) return;
      el("miniPlay").innerHTML = ICON_PLAY;
      el("miniPlay").addEventListener("click", (e) => { e.stopPropagation(); control("toggle"); });
      el("miniStop").addEventListener("click", (e) => { e.stopPropagation(); stop(); });
      el("miniArt").addEventListener("click", reopen);
      el("miniMeta").addEventListener("click", reopen);
    }
    wireMini();

    return { show, control, volume, duck, youtubeInfo, youtubeState, youtubeReady, ytSkipOrFallback, syncMini, reopen, stop, command, toggleVideo,
             addToPlaylist, playPlaylist,
             active: () => source !== "none",
             playing: () => source === "preview" ? !!(audio && !audio.paused) : source === "youtube" && yt.state === 1,
             close: stop };
  })();

  /* ── References: pictures and links beside an answer ──────────────────
     The compact strip sits under a reply (the automatic case). The full
     view fills the dock (the "show me pictures of…" case). Both open a
     lightbox with the credit and a link to the source page.              */
  function refImage(img, big) {
    const b = document.createElement("button");
    b.className = "ref-img press" + (big ? " big" : "");
    b.title = img.title + (img.credit ? " · " + img.credit : "") + (img.license ? " · " + img.license : "");
    b.innerHTML = '<img loading="lazy" alt="' + escapeHtml(img.title) + '" src="' + escapeHtml(img.thumb) + '">'
      + (big ? '<span class="ref-cap">' + escapeHtml(img.source) + "</span>" : "");
    b.addEventListener("click", () => lightbox(img));
    return b;
  }
  function refLink(l) {
    const a = document.createElement("a");
    a.className = "cite press"; a.href = l.url; a.target = "_blank"; a.rel = "noopener noreferrer";
    a.title = l.url;
    a.innerHTML = '<b>' + (l.kind === "article" ? "W" : "→") + '</b>' + escapeHtml(l.title);
    return a;
  }

  /** Under a reply: a few pictures and the links, in one quiet row. */
  function referenceStrip(refs) {
    if (!refs || (!refs.images?.length && !refs.links?.length)) return null;
    const wrap = document.createElement("div");
    wrap.className = "ref-strip";
    if (refs.images?.length) {
      const row = document.createElement("div");
      row.className = "ref-row";
      refs.images.slice(0, 4).forEach((img) => row.appendChild(refImage(img, false)));
      if (refs.images.length > 4 || refs.extract) {
        const more = document.createElement("button");
        more.className = "ref-more press";
        more.textContent = "See all";
        more.addEventListener("click", () => showReferences(refs));
        row.appendChild(more);
      }
      wrap.appendChild(row);
    }
    if (refs.links?.length) {
      const links = document.createElement("div");
      links.className = "cite-row";
      const lead = document.createElement("span");
      lead.className = "cite-lead"; lead.textContent = "Read more";
      links.appendChild(lead);
      refs.links.slice(0, 4).forEach((l) => links.appendChild(refLink(l)));
      wrap.appendChild(links);
    }
    return wrap;
  }

  /** The dock: every picture, the summary, and the links. */
  function showReferences(refs) {
    open();
    head(refs.subject || "References", refs.links?.[0]?.url || null, "Open the article");
    const body = el("dockBody");
    body.innerHTML = "";
    if (refs.extract) {
      const p = document.createElement("div");
      p.className = "ref-extract";
      p.innerHTML = (refs.description ? '<div class="ref-desc">' + escapeHtml(refs.description) + "</div>" : "")
        + escapeHtml(refs.extract);
      body.appendChild(p);
    }
    if (refs.images?.length) {
      const grid = document.createElement("div");
      grid.className = "ref-grid";
      refs.images.forEach((img) => grid.appendChild(refImage(img, true)));
      body.appendChild(grid);
    }
    if (refs.links?.length) {
      const links = document.createElement("div");
      links.className = "cite-row ref-links";
      refs.links.forEach((l) => links.appendChild(refLink(l)));
      body.appendChild(links);
    }
  }

  function lightbox(img) {
    const old = el("lightbox"); if (old) old.remove();
    const box = document.createElement("div");
    box.id = "lightbox";
    box.innerHTML =
      '<div class="lb-frame"><img alt="' + escapeHtml(img.title) + '" src="' + escapeHtml(img.url || img.thumb) + '">'
      + '<div class="lb-meta"><div class="lb-title">' + escapeHtml(img.title) + "</div>"
      + '<div class="lb-credit">' + escapeHtml([img.source, img.credit, img.license].filter(Boolean).join(" · ")) + "</div>"
      + (img.page ? '<a class="st-chip press" target="_blank" rel="noopener" href="' + escapeHtml(img.page) + '">Source page</a>' : "")
      + '</div><button class="bubble press st-x lb-x" aria-label="Close">'
      + '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button></div>';
    box.addEventListener("click", (e) => { if (e.target === box || e.target.closest(".lb-x")) box.remove(); });
    document.addEventListener("keydown", function esc(e) { if (e.key === "Escape") { box.remove(); document.removeEventListener("keydown", esc); } });
    document.body.appendChild(box);
  }

  /* The confirmation for anything outward-facing. Tap, or say yes. */
  function confirm(view, onYes) {
    pending = { view, onYes };
    const bar = document.createElement("div");
    bar.id = "dockConfirm";
    bar.className = "act-confirm";
    const text = document.createElement("div");
    text.className = "act-text";
    text.textContent = view.say || "Go ahead?";
    const no = document.createElement("button");
    no.className = "st-chip press"; no.textContent = "No";
    no.addEventListener("click", () => { pending = null; bar.remove(); });
    const yes = document.createElement("button");
    yes.className = "st-go press"; yes.textContent = "Yes";
    yes.addEventListener("click", () => { bar.remove(); answer(true); });
    bar.append(text, no, yes);
    thread.appendChild(bar);
    scrollDown();
  }
  function answer(yes) {
    const p = pending; pending = null;
    const bar = el("dockConfirm"); if (bar) bar.remove();
    if (!p) return false;
    if (yes) p.onYes(p.view);
    else { renderAI("Left it.", "", null); if (state.ttsEnabled) speak("Left it."); }
    return true;
  }
  function answersPending(text) {
    if (!pending) return false;
    if (YES.test(text)) return answer(true);
    if (NO.test(text)) return answer(false);
    return false;
  }

  /* Entry point from the stream's done payload. */
  function handle(view) {
    if (!view || !view.ok) return;
    const run = (v) => {
      if (v.kind === "music") {
        queue = []; index = 0;
        Cinema.stop();
        Music.show(v);
      } else if (v.kind === "youtube") {
        queue = v.results || [v.current]; index = 0;
        lastSpotify = "";
        Music.stop();
        showVideo(v.current);
      } else if (v.kind === "references") {
        showReferences(v);
        // "search X in wikipedia" also opens the article itself.
        if (v.open_url) window.open(v.open_url, "_blank", "noopener");
      } else if (v.kind === "site") showSite(v);
      else if (v.kind === "open") window.open(v.url, "_blank", "noopener");
      else if (v.kind === "calendar") showCalendar(v);
      else if (v.kind === "player") {
        if (v.command === "close") { close(); return; }
        if (Cinema.active()) Cinema.control(v.command);
        else if (Music.active()) Music.control(v.command);
      }
      else if (v.kind === "volume") {
        const cur = Math.round((state.voiceVolume == null ? 1 : state.voiceVolume) * 100);
        const lvl = v.level != null ? v.level : Math.max(0, Math.min(100, cur + (v.delta || 0)));
        state.voiceVolume = lvl / 100;
        try { Audio.setVolume && Audio.setVolume(lvl / 100); } catch (_) {}
        playerVolume(lvl);
        Music.volume(lvl / 100);
      }
    };
    if (view.confirm) confirm(view, run); else run(view);
  }

  /* Things the page can settle on its own while something is playing —
     the playlist, the video toggle, folding the player away. Returns what
     to say, or null when the words are for Aurora. */
  function localCommand(text) {
    try { return Music.command(text); } catch (_) { return null; }
  }

  /* When the owner has disabled playback off-site (error 101 / 150), or the
     video is gone (100), move to the next result rather than showing a dead
     player. A small delay, because YouTube sometimes reports 150 then plays. */
  let skipTimer = 0, skipToastAt = 0;
  window.addEventListener("message", (e) => {
    if (!/youtube/.test(e.origin || "")) return;
    let msg = e.data;
    if (typeof msg === "string") {
      try { msg = JSON.parse(msg); } catch (_) { return; }
    }
    if (!msg || typeof msg !== "object") return;
    // Two players can exist — the off-screen music engine and the cinema —
    // so each message is routed by which frame sent it.
    const fromCinema = Cinema.frame() && e.source === Cinema.frame().contentWindow;
    if (msg.event === "onReady" && !fromCinema) Music.youtubeReady();
    if (msg.event === "infoDelivery") { if (fromCinema) Cinema.info(msg); else Music.youtubeInfo(msg); }
    if (msg.event === "onStateChange") { if (fromCinema) Cinema.state(Number(msg.info)); else Music.youtubeState(Number(msg.info)); }
    if (msg.event === "onError" && [100, 101, 150].includes(Number(msg.info))) {
      if (!fromCinema) { Music.ytSkipOrFallback(); return; }
      clearTimeout(skipTimer);
      skipTimer = setTimeout(() => {
        if (!Cinema.active()) return;
        if (queue.length > 1) {
          queue.splice(index, 1);
          index = index % queue.length;
          // One notice per burst — ten skips in a row used to mean ten toasts.
          if (Date.now() - skipToastAt > 4000) {
            toast("Some uploads do not allow playback here — finding one that does.", 2400);
            skipToastAt = Date.now();
          }
          showVideo(queue[index]);
        } else Cinema.dead();
      }, 600);
    }
    if (msg.event === "onStateChange" && Number(msg.info) === 1) clearTimeout(skipTimer);
  });
  document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) el("dock").classList.remove("theater"); });

  /* Draggable media dock (music pill & video card) */
  (() => {
    const dock = el("dock");
    if (!dock) return;
    let drag = null;
    const readPx = (v) => parseFloat(v) || 0;
    dock.addEventListener("pointerdown", (e) => {
      const canDrag = document.body.classList.contains("dock-media") || document.body.classList.contains("video-mini");
      if (e.button !== 0 || !canDrag) return;
      if (dock.classList.contains("theater") || document.fullscreenElement === dock) return;
      if (e.target.closest("button, a, input, [data-mu], [data-cin], .mu-bar, .cin-bar, .cin-rail, .mu-menu, #muLists, iframe")) return;
      drag = {
        sx: e.clientX, sy: e.clientY,
        ox: readPx(dock.style.getPropertyValue("--dock-dx")),
        oy: readPx(dock.style.getPropertyValue("--dock-dy")),
        rect: dock.getBoundingClientRect(),
      };
      dock.classList.add("dragging");
      try { dock.setPointerCapture(e.pointerId); } catch (_) {}
    });
    dock.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
      const minX = 12 - (drag.rect.left - drag.ox), maxX = (window.innerWidth - 12) - (drag.rect.right - drag.ox);
      const minY = 12 - (drag.rect.top - drag.oy), maxY = (window.innerHeight - 12) - (drag.rect.bottom - drag.oy);
      dock.style.setProperty("--dock-dx", Math.max(minX, Math.min(maxX, drag.ox + dx)) + "px");
      dock.style.setProperty("--dock-dy", Math.max(minY, Math.min(maxY, drag.oy + dy)) + "px");
    });
    const end = (e) => {
      if (!drag) return;
      drag = null;
      dock.classList.remove("dragging");
      try { dock.releasePointerCapture(e.pointerId); } catch (_) {}
    };
    dock.addEventListener("pointerup", end);
    dock.addEventListener("pointercancel", end);
    dock.addEventListener("dblclick", (e) => {
      if (dock.classList.contains("vid-mini")) { Cinema.restore(); return; }
      if (!document.body.classList.contains("dock-media")) return;
      if (e.target.closest("button, a, input, .mu-bar, .cin-bar, .mu-menu, #muLists")) return;
      dock.style.setProperty("--dock-dx", "0px");
      dock.style.setProperty("--dock-dy", "0px");
    });
  })();

  function syncAccounts() {
    const badge = document.getElementById("muAcctBadge");
    const sp = state.mediaConnectors && state.mediaConnectors.spotify;
    if (badge && (!sp || !sp.connected)) badge.remove();
    const crumb = document.getElementById("cinAcctCrumb");
    const yt = state.mediaConnectors && state.mediaConnectors.youtube;
    if (crumb) {
      crumb.textContent = (yt && yt.connected) ? ("YouTube · " + (yt.account_email || "Connected")) : "YouTube";
    }
  }

  return { handle, close, dismiss, player, answersPending, referenceStrip, showReferences, localCommand, lightbox, syncAccounts,
           mediaPlaying: () => Music.playing() || Cinema.playing(),
           duck: (on) => Music.duck(on),
           isOpen: () => document.body.classList.contains("dock-open") };
})();
