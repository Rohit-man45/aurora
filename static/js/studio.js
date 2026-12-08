"use strict";

// The image studio: look at a picture, find things in it, edit it.

/* ═══════════════════════════════════════════════════════════════════════
   Image Studio — look at it, find things in it, edit it.

   Recognition runs server-side against /api/vision; editing is all local
   canvas work, so a filter is instant and costs no quota. The pipeline is
   source -> adjustments+film -> optional highlight overlay, re-run from the
   original every time so edits never compound.
   ═══════════════════════════════════════════════════════════════════════ */
const Studio = (() => {
  let source = null;          // the untouched HTMLImageElement
  let sourceB64 = "";         // what the server was given
  let sourceName = "";
  let film = "none";
  let mark = null;            // { box:[x0,y0,x1,y1], label }
  let objects = [];           // the last inventory
  const tune = { bright: 100, contrast: 100, sat: 100, warm: 0, blur: 0, vig: 0, fade: 0 };
  const xform = { rot: 0, flipH: false, flipV: false };
  const curve = { p1: [0.25, 0.25], p2: [0.75, 0.75] };     // tone curve control points
  const hidden = { look: false, adjust: false, curve: false, mark: false, transform: false };
  let zoom = "fit";           // fit | 50 | 100 | 200
  let exportW = 0, exportH = 0, lockRatio = true;
  let tool = "select";

  /* Film presets.

     CSS filter strings could not carry these looks — they have no tone curve,
     so "vintage" came out as a weak sepia wash instead of lifted, milky blacks
     with warm highlights. Each film is graded properly instead: per-channel
     levels and gamma baked into a 256-entry lookup table, then saturation,
     an S-curve, a split-tone wash and grain applied in one pixel pass. */
  const FILMS = [
    { id: "none", name: "Original" },

    { id: "clarendon", name: "Clarendon",
      lift: [0.00, 0.02, 0.08], gain: [1.02, 1.00, 0.98], gamma: [1.00, 1.00, 0.96],
      contrast: 0.34, sat: 1.42, wash: [90, 160, 255, 0.10], mode: "overlay" },

    { id: "gingham", name: "Gingham",
      lift: [0.06, 0.05, 0.08], gain: [0.97, 0.98, 1.00], gamma: [1.06, 1.04, 1.00],
      contrast: -0.10, sat: 0.82, wash: [232, 228, 255, 0.16], mode: "soft-light" },

    { id: "moon", name: "Moon",
      lift: [0.05, 0.05, 0.07], gain: [1.00, 1.00, 1.02], gamma: [1.02, 1.02, 1.02],
      contrast: 0.22, sat: 0.00, wash: [150, 160, 190, 0.14], mode: "soft-light" },

    { id: "lark", name: "Lark",
      lift: [0.02, 0.03, 0.02], gain: [1.03, 1.02, 0.99], gamma: [0.97, 0.98, 1.02],
      contrast: -0.06, sat: 1.22, wash: [255, 245, 215, 0.10], mode: "overlay" },

    { id: "juno", name: "Juno",
      lift: [0.02, 0.00, 0.02], gain: [1.06, 1.00, 0.96], gamma: [0.95, 1.00, 1.04],
      contrast: 0.26, sat: 1.55, wash: [255, 120, 80, 0.12], mode: "soft-light" },

    { id: "reyes", name: "Reyes",
      lift: [0.11, 0.10, 0.08], gain: [1.00, 0.99, 0.96], gamma: [0.98, 1.00, 1.04],
      contrast: -0.16, sat: 0.72, wash: [255, 235, 200, 0.14], mode: "soft-light" },

    { id: "mono", name: "Mono",
      lift: [0.01, 0.01, 0.01], gain: [1.00, 1.00, 1.00], gamma: [1.00, 1.00, 1.00],
      contrast: 0.30, sat: 0.00 },

    { id: "vintage", name: "Vintage",
      lift: [0.14, 0.10, 0.05], gain: [1.02, 0.97, 0.88], gamma: [0.94, 1.00, 1.10],
      contrast: 0.10, sat: 0.78, wash: [150, 95, 40, 0.16], mode: "soft-light", grain: 14 },

    { id: "noir", name: "Noir",
      lift: [0.00, 0.00, 0.00], gain: [1.00, 1.00, 1.00], gamma: [1.06, 1.06, 1.06],
      contrast: 0.62, sat: 0.00, grain: 10 },

    { id: "cold", name: "Cold",
      lift: [0.00, 0.02, 0.07], gain: [0.94, 0.99, 1.08], gamma: [1.04, 1.00, 0.94],
      contrast: 0.24, sat: 1.15, wash: [60, 130, 255, 0.12], mode: "soft-light" },

    { id: "warm", name: "Warm",
      lift: [0.07, 0.03, 0.00], gain: [1.09, 1.01, 0.92], gamma: [0.94, 0.99, 1.06],
      contrast: 0.20, sat: 1.25, wash: [255, 145, 55, 0.14], mode: "soft-light" },

    { id: "fade", name: "Fade",
      lift: [0.19, 0.19, 0.21], gain: [0.94, 0.94, 0.95], gamma: [1.00, 1.00, 1.00],
      contrast: -0.26, sat: 0.68, wash: [255, 250, 245, 0.10], mode: "screen" },

    { id: "vivid", name: "Vivid",
      lift: [0.00, 0.00, 0.00], gain: [1.04, 1.04, 1.04], gamma: [0.94, 0.94, 0.94],
      contrast: 0.46, sat: 1.85 },

    { id: "dream", name: "Dream",
      lift: [0.10, 0.06, 0.12], gain: [1.02, 0.99, 1.05], gamma: [0.97, 1.00, 0.97],
      contrast: -0.04, sat: 1.30, wash: [255, 130, 215, 0.14], mode: "soft-light", bloom: 0.35 },

    { id: "sierra", name: "Sierra",
      lift: [0.12, 0.09, 0.06], gain: [1.00, 0.98, 0.94], gamma: [0.96, 1.00, 1.06],
      contrast: 0.06, sat: 0.88, wash: [255, 200, 140, 0.13], mode: "overlay", bloom: 0.22 },

    { id: "willow", name: "Willow",
      lift: [0.06, 0.06, 0.09], gain: [0.99, 0.99, 1.03], gamma: [1.02, 1.02, 0.99],
      contrast: 0.18, sat: 0.12, wash: [190, 180, 220, 0.16], mode: "soft-light" },

    { id: "kodak", name: "Kodak",
      lift: [0.04, 0.03, 0.02], gain: [1.08, 1.02, 0.93], gamma: [0.93, 0.99, 1.05],
      contrast: 0.30, sat: 1.40, wash: [255, 170, 90, 0.09], mode: "overlay", grain: 8 },

    { id: "cyber", name: "Cyber",
      lift: [0.02, 0.00, 0.10], gain: [1.05, 0.93, 1.14], gamma: [0.94, 1.04, 0.90],
      contrast: 0.40, sat: 1.55, wash: [130, 40, 255, 0.14], mode: "overlay" },

    { id: "cinematic", name: "Cinematic",
      lift: [0.03, 0.04, 0.07], gain: [1.06, 1.00, 0.92], gamma: [0.94, 1.00, 1.08],
      contrast: 0.42, sat: 1.05, wash: [255, 170, 100, 0.10], mode: "soft-light", grain: 5 },
  ];

  /* One 256-entry table per channel, rebuilt only when the film or the
     adjustment sliders change — the pixel loop then costs one array read per
     channel instead of a pow() per pixel. */
  const lutCache = { key: "", r: null, g: null, b: null };

  function sCurve(x, amount) {
    if (!amount) return x;
    if (amount > 0) {
      const k = amount * 3.2;
      return 1 / (1 + Math.exp(-k * (x - 0.5))) * (1 + 2 / (Math.exp(k / 2) + 1))
             - 1 / (Math.exp(k / 2) + 1);
    }
    return x + (0.5 - x) * (-amount) * 0.85;
  }

  /* The tone curve: a monotone cubic through (0,0), the two handles and
     (1,1), so dragging a handle can never fold the curve back on itself. */
  const curveLinear = () => Math.abs(curve.p1[0] - curve.p1[1]) < 0.004 && Math.abs(curve.p2[0] - curve.p2[1]) < 0.004;
  function curveFn() {
    const pts = [[0, 0], curve.p1, curve.p2, [1, 1]].sort((a, b) => a[0] - b[0]);
    const n = pts.length, xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    const d = [], m = [];
    for (let i = 0; i < n - 1; i++) d.push((ys[i + 1] - ys[i]) / Math.max(1e-6, xs[i + 1] - xs[i]));
    m[0] = d[0]; m[n - 1] = d[n - 2];
    for (let i = 1; i < n - 1; i++) m[i] = d[i - 1] * d[i] <= 0 ? 0 : (d[i - 1] + d[i]) / 2;
    for (let i = 0; i < n - 1; i++) {
      if (!d[i]) { m[i] = m[i + 1] = 0; continue; }
      const a = m[i] / d[i], b = m[i + 1] / d[i], s = a * a + b * b;
      if (s > 9) { const t = 3 / Math.sqrt(s); m[i] = t * a * d[i]; m[i + 1] = t * b * d[i]; }
    }
    return (x) => {
      x = Math.min(1, Math.max(0, x));
      let i = 0; while (i < n - 2 && x > xs[i + 1]) i++;
      const h = Math.max(1e-6, xs[i + 1] - xs[i]), t = (x - xs[i]) / h, t2 = t * t, t3 = t2 * t;
      const y = (2 * t3 - 3 * t2 + 1) * ys[i] + (t3 - 2 * t2 + t) * h * m[i] + (-2 * t3 + 3 * t2) * ys[i + 1] + (t3 - t2) * h * m[i + 1];
      return Math.min(1, Math.max(0, y));
    };
  }

  function buildLUT(f) {
    const key = [f.id, tune.bright, tune.contrast, tune.sat, tune.warm, tune.fade,
                 hidden.adjust, hidden.curve, curve.p1.join(), curve.p2.join()].join("|");
    if (lutCache.key === key) return lutCache;
    const lift = f.lift || [0, 0, 0], gain = f.gain || [1, 1, 1], gamma = f.gamma || [1, 1, 1];
    const adj = !hidden.adjust;
    const userBright = adj ? tune.bright / 100 : 1;
    const userContrast = adj ? (tune.contrast - 100) / 100 : 0;
    const warm = adj ? tune.warm / 100 : 0;
    const fade = adj ? tune.fade / 100 : 0;
    const tone = (!hidden.curve && !curveLinear()) ? curveFn() : null;
    const chan = [new Uint8ClampedArray(256), new Uint8ClampedArray(256), new Uint8ClampedArray(256)];
    for (let c = 0; c < 3; c++) {
      const warmShift = c === 0 ? warm * 0.10 : c === 2 ? -warm * 0.10 : 0;
      for (let v = 0; v < 256; v++) {
        let x = v / 255;
        x = lift[c] + x * (gain[c] - lift[c]);       // levels
        x = Math.pow(Math.max(0, x), 1 / gamma[c]);  // per-channel gamma
        x = sCurve(x, (f.contrast || 0) + userContrast);
        x = x * userBright + warmShift;
        x = fade + x * (1 - fade);                    // milky blacks
        if (tone) x = tone(x);                        // the hand-drawn curve
        chan[c][v] = Math.round(Math.min(1, Math.max(0, x)) * 255);
      }
    }
    lutCache.key = key; lutCache.r = chan[0]; lutCache.g = chan[1]; lutCache.b = chan[2];
    return lutCache;
  }

  /** Grade in place. `f` is the film; the sliders ride on top of it. */
  function grade(ctx, w, h, f) {
    const adj = !hidden.adjust;
    if (f.id === "none" && (!adj || (tune.bright === 100 && tune.contrast === 100 &&
        tune.sat === 100 && !tune.warm && !tune.fade)) && (hidden.curve || curveLinear())) return;
    const lut = buildLUT(f);
    const img = ctx.getImageData(0, 0, w, h);
    const d = img.data;
    const sat = (f.sat === undefined ? 1 : f.sat) * (adj ? tune.sat / 100 : 1);
    const grain = f.grain || 0;
    for (let i = 0; i < d.length; i += 4) {
      let r = lut.r[d[i]], g = lut.g[d[i + 1]], b = lut.b[d[i + 2]];
      if (sat !== 1) {
        const l = 0.2126 * r + 0.7152 * g + 0.0722 * b;
        r = l + (r - l) * sat; g = l + (g - l) * sat; b = l + (b - l) * sat;
      }
      if (grain) {
        const n = (Math.random() - 0.5) * grain;
        r += n; g += n; b += n;
      }
      d[i] = r; d[i + 1] = g; d[i + 2] = b;
    }
    ctx.putImageData(img, 0, 0);
  }

  const el = (id) => document.getElementById(id);
  const filmOf = (id) => FILMS.find((f) => f.id === id) || FILMS[0];
  const turned = () => !hidden.transform && (xform.rot === 90 || xform.rot === 270);
  /** Output size of the picture after rotation, at the source's own scale. */
  const outSize = () => source ? (turned() ? [source.naturalHeight, source.naturalWidth] : [source.naturalWidth, source.naturalHeight]) : [0, 0];

  /** A normalised box in source space, mapped through the transform. */
  function mapBox(box) {
    if (!box || hidden.transform) return box;
    let [x0, y0, x1, y1] = box;
    if (xform.flipH) { const a = 1 - x1, b = 1 - x0; x0 = a; x1 = b; }
    if (xform.flipV) { const a = 1 - y1, b = 1 - y0; y0 = a; y1 = b; }
    const r = ((xform.rot % 360) + 360) % 360;
    // Rotation is clockwise on screen: (x, y) → (1 - y, x) per quarter turn.
    for (let k = 0; k < r / 90; k++) {
      const nx0 = 1 - y1, nx1 = 1 - y0, ny0 = x0, ny1 = x1;
      x0 = nx0; x1 = nx1; y0 = ny0; y1 = ny1;
    }
    return [x0, y0, x1, y1];
  }

  /** Paint `img` through the current look into `ctx` at w×h (output size). */
  function paint(ctx, img, w, h, f, withMark) {
    if (hidden.look) f = FILMS[0];
    const t = !hidden.transform;
    const r = t ? ((xform.rot % 360) + 360) % 360 : 0;
    const sw = (r === 90 || r === 270) ? h : w, sh = (r === 90 || r === 270) ? w : h;
    ctx.save();
    ctx.translate(w / 2, h / 2);
    ctx.rotate(r * Math.PI / 180);
    ctx.scale(t && xform.flipH ? -1 : 1, t && xform.flipV ? -1 : 1);
    ctx.filter = (!hidden.adjust && tune.blur) ? `blur(${tune.blur / 4}px)` : "none";
    ctx.drawImage(img, -sw / 2, -sh / 2, sw, sh);
    ctx.restore();

    grade(ctx, w, h, f);

    if (f.bloom) {
      // Lift the highlights into a soft glow — the "dreamy" half of the look.
      const soft = document.createElement("canvas");
      soft.width = w; soft.height = h;
      const sc = soft.getContext("2d");
      sc.filter = `blur(${Math.max(3, Math.min(w, h) * 0.02)}px) brightness(1.22)`;
      sc.drawImage(ctx.canvas, 0, 0);
      ctx.save();
      ctx.globalCompositeOperation = "screen";
      ctx.globalAlpha = f.bloom;
      ctx.drawImage(soft, 0, 0);
      ctx.restore();
    }
    if (f.wash) {
      ctx.save();
      ctx.globalCompositeOperation = f.mode || "overlay";
      ctx.fillStyle = `rgba(${f.wash[0]},${f.wash[1]},${f.wash[2]},${f.wash[3]})`;
      ctx.fillRect(0, 0, w, h);
      ctx.restore();
    }
    if (!hidden.adjust && tune.vig) {
      const g = ctx.createRadialGradient(w / 2, h / 2, Math.min(w, h) * 0.22,
                                         w / 2, h / 2, Math.max(w, h) * 0.76);
      g.addColorStop(0, "rgba(0,0,0,0)");
      g.addColorStop(1, `rgba(0,0,0,${tune.vig / 100 * 0.86})`);
      ctx.save(); ctx.fillStyle = g; ctx.fillRect(0, 0, w, h); ctx.restore();
    }
    if (withMark && mark && mark.box && !hidden.mark) {
      const [a, b, c, d] = mapBox(mark.box);
      const x = a * w, y = b * h, bw = (c - a) * w, bh = (d - b) * h;
      const pad = Math.max(3, Math.min(w, h) * 0.012);
      ctx.save();
      // Dim everything except the find, so the eye goes straight to it.
      ctx.fillStyle = "rgba(6,7,10,.58)";
      ctx.beginPath();
      ctx.rect(0, 0, w, h);
      ctx.rect(x - pad, y - pad, bw + pad * 2, bh + pad * 2);
      ctx.fill("evenodd");
      ctx.strokeStyle = "#7dd3fc";
      ctx.lineWidth = Math.max(2, Math.min(w, h) * 0.006);
      ctx.shadowColor = "rgba(125,211,252,.85)";
      ctx.shadowBlur = ctx.lineWidth * 3.2;
      ctx.strokeRect(x - pad, y - pad, bw + pad * 2, bh + pad * 2);
      ctx.restore();
      if (mark.label) {
        ctx.save();
        ctx.font = `600 ${Math.max(11, Math.min(w, h) * 0.03)}px ui-sans-serif, system-ui, sans-serif`;
        const tw = ctx.measureText(mark.label).width + 14;
        const th = Math.max(17, Math.min(w, h) * 0.045);
        const lx = Math.min(Math.max(0, x - pad), Math.max(0, w - tw));
        let ly = y - pad - th - 3;
        if (ly < 0) ly = Math.min(h - th, y + bh + pad + 3);
        ctx.fillStyle = "rgba(8,10,14,.86)";
        ctx.fillRect(lx, ly, tw, th);
        ctx.fillStyle = "#bae6fd";
        ctx.fillText(mark.label, lx + 7, ly + th * 0.72);
        ctx.restore();
      }
    }
  }

  let pendingRender = 0, renderTries = 0;

  function render() {
    const cv = el("stCanvas");
    if (!source) { cv.width = cv.height = 0; cv.style.width = cv.style.height = ""; return; }
    const stageEl = el("stStage");
    const stage = stageEl.getBoundingClientRect();
    // The panel animates in, so a render fired during the transition measures
    // a stage a couple of pixels wide and bakes the image to a thumbnail.
    // Wait for a real layout instead of guessing.
    if (stage.width < 40 || stage.height < 40) {
      // Bounded: a tab that is hidden or a pane reporting a zero viewport
      // would otherwise spin a rAF loop for ever.
      if (renderTries++ < 40) {
        cancelAnimationFrame(pendingRender);
        pendingRender = requestAnimationFrame(render);
      }
      return;
    }
    renderTries = 0;
    const [ow, oh] = outSize();
    let k;
    if (zoom === "fit") {
      const reserve = parseFloat(getComputedStyle(stageEl).paddingBottom) || 0;
      const maxW = Math.max(80, stage.width - 24), maxH = Math.max(80, stage.height - 24 - reserve);
      k = Math.min(maxW / ow, maxH / oh, 1);
      stageEl.classList.remove("zoomed");
      cv.style.width = cv.style.height = "";
    } else {
      // A zoomed view scrolls. The pixels are graded at up to 2400px on the
      // long edge — beyond that the per-pixel pass would drag the sliders.
      k = Number(zoom) / 100;
      stageEl.classList.add("zoomed");
      const cap = 2400 / Math.max(ow, oh);
      const kk = Math.min(k, cap, 1);
      cv.style.width = Math.round(ow * k) + "px"; cv.style.height = Math.round(oh * k) + "px";
      k = kk;
    }
    cv.width = Math.max(1, Math.round(ow * k));
    cv.height = Math.max(1, Math.round(oh * k));
    paint(cv.getContext("2d"), source, cv.width, cv.height, filmOf(film), true);
    renderTree();
  }

  function buildFilms() {
    const host = el("stFilms");
    host.innerHTML = "";
    FILMS.forEach((f) => {
      const wrap = document.createElement("button");
      wrap.className = "st-film press" + (f.id === film ? " on" : "");
      wrap.dataset.film = f.id;
      const c = document.createElement("canvas");
      c.width = c.height = 72;
      const label = document.createElement("span");
      label.textContent = f.name;
      wrap.append(c, label);
      host.appendChild(wrap);
      if (source) {
        // Square centre-crop so every swatch is comparable.
        const s = Math.min(source.naturalWidth, source.naturalHeight);
        const sx = (source.naturalWidth - s) / 2, sy = (source.naturalHeight - s) / 2;
        const ctx = c.getContext("2d");
        ctx.drawImage(source, sx, sy, s, s, 0, 0, 72, 72);
        // Swatches are graded with the film alone, so they compare like for
        // like no matter where the adjustment sliders happen to sit.
        const held = { ...tune }, heldHid = { ...hidden };
        Object.assign(tune, { bright: 100, contrast: 100, sat: 100, warm: 0, fade: 0 });
        hidden.curve = true; hidden.adjust = false;
        lutCache.key = "";
        grade(ctx, 72, 72, f);
        if (f.wash) {
          ctx.save(); ctx.globalCompositeOperation = f.mode || "overlay";
          ctx.fillStyle = `rgba(${f.wash[0]},${f.wash[1]},${f.wash[2]},${f.wash[3]})`;
          ctx.fillRect(0, 0, 72, 72); ctx.restore();
        }
        Object.assign(tune, held); Object.assign(hidden, heldHid); lutCache.key = "";
      }
      wrap.addEventListener("click", () => applyFilm(f.id));
    });
  }

  /* ── Layers: what has been done to the picture, as a tree ─────────── */
  const NODE_ICONS = {
    photo: '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.8" cy="9" r="1.6"/><path d="M21 15.5l-4.6-4.3L6 21"/></svg>',
    subject: '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 8V5a2 2 0 0 1 2-2h3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3"/><circle cx="12" cy="12" r="3"/></svg>',
    look: '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor" opacity=".35"/></svg>',
    adjust: '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="3.5"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1"/></svg>',
    curve: '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M3 20C8 20 10 4 21 4"/></svg>',
    transform: '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-3-6.7"/><polyline points="21 3 21 9 15 9"/></svg>',
    mark: '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="4" y="4" width="16" height="16" rx="3" stroke-dasharray="3 2"/></svg>',
    eye: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/><circle cx="12" cy="12" r="3"/></svg>',
  };
  const closedGroups = new Set();
  const SLIDER_NAMES = { bright: "Brightness", contrast: "Contrast", sat: "Saturation", warm: "Warmth", blur: "Blur", fade: "Fade", vig: "Vignette" };
  const DEFAULTS = { bright: 100, contrast: 100, sat: 100, warm: 0, blur: 0, vig: 0, fade: 0 };

  function node(kind, label, opts) {
    opts = opts || {};
    const b = document.createElement("button");
    b.className = "ed-node " + (opts.level || "group") + (opts.on ? " on" : "") + (opts.hidden ? " hiddenlayer" : "") + (opts.closed ? " closed" : "");
    b.innerHTML = (opts.level === "group" || !opts.level ? '<span class="caret">▾</span>' : "")
      + (NODE_ICONS[kind] || "") + '<span class="lbl">' + escapeHtml(label) + "</span>"
      + (opts.val != null ? '<span class="val">' + escapeHtml(String(opts.val)) + "</span>" : "")
      + (opts.eye ? '<span class="eye" title="Hide or show this layer">' + NODE_ICONS.eye + "</span>" : "");
    if (opts.onClick) b.addEventListener("click", (e) => { if (e.target.closest(".eye")) return; opts.onClick(e); });
    if (opts.eye) b.querySelector(".eye").addEventListener("click", (e) => { e.stopPropagation(); opts.eye(); });
    return b;
  }
  function group(key, kind, label, children, opts) {
    opts = opts || {};
    const wrap = document.createElement("div");
    const closed = closedGroups.has(key);
    const head = node(kind, label, { level: "group", closed, val: opts.val, hidden: opts.hidden, eye: opts.eye,
      onClick: () => { closed ? closedGroups.delete(key) : closedGroups.add(key); renderTree(); } });
    const body = document.createElement("div");
    body.className = "ed-group-body" + (closed ? " closed" : "");
    children.forEach((c) => body.appendChild(c));
    wrap.append(head, body);
    return wrap;
  }
  function renderTree() {
    const host = el("edTree");
    if (!host) return;
    host.innerHTML = "";
    if (!source) { host.innerHTML = '<div class="ed-empty">No photo yet. Drop one on the canvas, press +, or take a camera frame.</div>'; return; }
    const [ow, oh] = outSize();
    host.appendChild(node("photo", sourceName || "Photo", { level: "group", val: ow + "×" + oh }));

    // Subject: the inventory, each thing a row that highlights it.
    const subj = objects.map((o) => node("subject", o.label + (o.count && o.count > 1 ? " ×" + o.count : ""),
      { level: "child", on: !!(mark && mark.box === o.box), val: o.box ? "" : "—",
        onClick: () => { if (o.box) { mark = { box: o.box, label: o.label.slice(0, 30) }; render(); say(`${o.label} — ${o.note || o.kind || "highlighted"}.`); } } }));
    if (mark && mark.box && !objects.some((o) => o.box === mark.box))
      subj.unshift(node("mark", "Highlight: " + (mark.label || "find"), { level: "child", on: true, hidden: hidden.mark, eye: () => { hidden.mark = !hidden.mark; render(); } }));
    if (!subj.length) subj.push(node("subject", "Detect what's in it", { level: "child", onClick: () => ask("detect") }));
    host.appendChild(group("subject", "subject", "Subject", subj, { val: objects.length || "", hidden: hidden.mark, eye: mark ? () => { hidden.mark = !hidden.mark; render(); } : null }));

    // Look: the film.
    host.appendChild(group("look", "look", "Look", [
      node("look", filmOf(film).name, { level: "child", on: film !== "none", onClick: () => el("stFilms").scrollIntoView({ block: "nearest", behavior: "smooth" }) }),
    ], { hidden: hidden.look, eye: () => { hidden.look = !hidden.look; lutCache.key = ""; render(); } }));

    // Adjustments: only what has been moved.
    const adj = Object.keys(tune).filter((k) => tune[k] !== DEFAULTS[k]).map((k) =>
      node("adjust", SLIDER_NAMES[k], { level: "child", val: tune[k], onClick: () => focusSlider(k) }));
    if (!curveLinear()) adj.push(node("curve", "Tone curve", { level: "child", hidden: hidden.curve, val: "custom",
      eye: () => { hidden.curve = !hidden.curve; lutCache.key = ""; render(); },
      onClick: () => el("edCurve").scrollIntoView({ block: "nearest", behavior: "smooth" }) }));
    if (!adj.length) adj.push(node("adjust", "Nothing adjusted yet", { level: "child" }));
    host.appendChild(group("adjust", "adjust", "Adjustments", adj, { hidden: hidden.adjust, eye: () => { hidden.adjust = !hidden.adjust; lutCache.key = ""; render(); } }));

    // Transform, when there is one.
    const tf = [];
    if (xform.rot) tf.push(node("transform", "Rotate", { level: "child", val: xform.rot + "°" }));
    if (xform.flipH) tf.push(node("transform", "Flip horizontal", { level: "child" }));
    if (xform.flipV) tf.push(node("transform", "Flip vertical", { level: "child" }));
    if (tf.length) host.appendChild(group("transform", "transform", "Transform", tf, { hidden: hidden.transform, eye: () => { hidden.transform = !hidden.transform; render(); } }));
    syncProps();
  }
  function focusSlider(key) {
    const map = { bright: "sBright", contrast: "sContrast", sat: "sSat", warm: "sWarm", blur: "sBlur", fade: "sFade", vig: "sVig" };
    const s = el(map[key]);
    if (!s) return;
    if (window.innerWidth <= 960) { el("studio").dataset.pane = "image"; syncPanes(); }
    s.scrollIntoView({ block: "nearest", behavior: "smooth" });
    s.focus();
  }

  /* ── The properties panel ────────────────────────────────────────── */
  function syncProps() {
    if (!source) return;
    const [ow, oh] = outSize();
    if (!exportW || !exportH) { exportW = ow; exportH = oh; }
    const w = el("edW"), h = el("edH");
    if (w && document.activeElement !== w) w.value = exportW;
    if (h && document.activeElement !== h) h.value = exportH;
    const r = el("edRot"); if (r && document.activeElement !== r) r.value = xform.rot;
    const fh = el("edFlipH"), fv = el("edFlipV");
    if (fh) fh.classList.toggle("on", xform.flipH);
    if (fv) fv.classList.toggle("on", xform.flipV);
    const m = el("edMode");
    if (m) m.textContent = [filmOf(film).name !== "Original" ? filmOf(film).name : "", xform.rot ? xform.rot + "°" : ""].filter(Boolean).join(" · ") || "Original";
    const cv = el("edCurveVal"); if (cv) cv.textContent = curveLinear() ? "linear" : "custom";
    el("edZoomVal").textContent = zoom === "fit" ? "Fit" : zoom + "%";
    document.querySelectorAll("#edTools .ed-tool[data-tool]").forEach((b) => {
      const t = b.dataset.tool;
      b.classList.toggle("on", t === tool || (t === "flipH" && xform.flipH) || (t === "flipV" && xform.flipV));
    });
  }
  function drawCurve() {
    const line = el("edCurveLine"), p1 = el("edP1"), p2 = el("edP2");
    if (!line) return;
    const f = curveLinear() ? ((x) => x) : curveFn();
    let d = "";
    for (let i = 0; i <= 50; i++) { const x = i / 50; d += (i ? "L" : "M") + (x * 100).toFixed(1) + " " + ((1 - f(x)) * 100).toFixed(1); }
    line.setAttribute("d", d);
    p1.setAttribute("cx", curve.p1[0] * 100); p1.setAttribute("cy", (1 - curve.p1[1]) * 100);
    p2.setAttribute("cx", curve.p2[0] * 100); p2.setAttribute("cy", (1 - curve.p2[1]) * 100);
    const cv = el("edCurveVal"); if (cv) cv.textContent = curveLinear() ? "linear" : "custom";
  }
  function histogram() {
    const path = el("edHist");
    if (!path) return;
    if (!source) { path.setAttribute("d", ""); return; }
    const c = document.createElement("canvas"); c.width = c.height = 64;
    const x = c.getContext("2d"); x.drawImage(source, 0, 0, 64, 64);
    const d = x.getImageData(0, 0, 64, 64).data, bins = new Array(32).fill(0);
    for (let i = 0; i < d.length; i += 4) bins[Math.min(31, ((0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2]) / 8) | 0)]++;
    const mx = Math.max(1, ...bins);
    let p = "M0 100";
    bins.forEach((v, i) => { p += "L" + (i / 31 * 100).toFixed(1) + " " + (100 - Math.sqrt(v / mx) * 90).toFixed(1); });
    path.setAttribute("d", p + "L100 100Z");
  }
  function wireCurve() {
    const box = el("edCurve");
    if (!box) return;
    let drag = null;
    const pos = (e) => { const r = box.getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, 1 - (e.clientY - r.top) / r.height))]; };
    box.addEventListener("pointerdown", (e) => {
      const [x, y] = pos(e);
      const d1 = Math.hypot(x - curve.p1[0], y - curve.p1[1]), d2 = Math.hypot(x - curve.p2[0], y - curve.p2[1]);
      drag = d1 <= d2 ? "p1" : "p2";
      box.setPointerCapture(e.pointerId);
      el(drag === "p1" ? "edP1" : "edP2").classList.add("drag");
      move(e);
    });
    const move = (e) => {
      if (!drag) return;
      let [x, y] = pos(e);
      // Handles stay in order, so the curve never crosses itself.
      if (drag === "p1") x = Math.min(x, curve.p2[0] - 0.05); else x = Math.max(x, curve.p1[0] + 0.05);
      curve[drag] = [Math.min(0.95, Math.max(0.05, x)), y];
      lutCache.key = ""; drawCurve(); render();
    };
    box.addEventListener("pointermove", move);
    const up = () => { if (drag) { el(drag === "p1" ? "edP1" : "edP2").classList.remove("drag"); drag = null; } };
    box.addEventListener("pointerup", up); box.addEventListener("pointercancel", up);
    box.addEventListener("dblclick", () => { curve.p1 = [0.25, 0.25]; curve.p2 = [0.75, 0.75]; lutCache.key = ""; drawCurve(); render(); });
  }
  function syncPanes() {
    const pane = el("studio").dataset.pane || "canvas";
    document.querySelectorAll("#edPanes .ed-pane").forEach((b) => b.classList.toggle("on", b.dataset.pane === pane));
    if (pane === "canvas") requestAnimationFrame(render);
  }

  /** The inventory, as chips you can tap to highlight one. */
  function renderObjects(list) {
    objects = list || [];
    const host = el("stObjs");
    host.innerHTML = "";
    host.hidden = !objects.length;
    objects.forEach((o) => {
      const chip = document.createElement("button");
      chip.className = "st-obj press";
      const n = (o.count === null || o.count === undefined || o.count === 1)
        ? "" : ` ×${o.count}`;
      chip.textContent = o.label + n;
      chip.title = o.note || o.kind || "";
      if (o.box) {
        chip.addEventListener("click", () => {
          mark = { box: o.box, label: o.label.slice(0, 30) };
          render();
          say(`${o.label} — ${o.note || o.kind || "highlighted"}.`);
        });
      } else {
        chip.disabled = true;
      }
      host.appendChild(chip);
    });
    renderTree();
  }

  function say(text) {
    const box = el("stSay");
    box.hidden = !text;
    box.textContent = text || "";
  }
  function busy(on, label) {
    el("stBusy").hidden = !on;
    el("stBusyText").textContent = label || "Looking…";
  }
  function status(t) { el("stStatus").textContent = t; }

  async function load(fileOrB64, name) {
    const b64 = typeof fileOrB64 === "string" ? fileOrB64 : await new Promise((res) => {
      const fr = new FileReader(); fr.onload = () => res(fr.result); fr.readAsDataURL(fileOrB64);
    });
    await new Promise((res, rej) => {
      const img = new Image();
      img.onload = () => { source = img; res(); };
      img.onerror = rej;
      img.src = b64;
    });
    sourceB64 = b64;
    // Tell the server which picture the conversation is about, so "make a
    // meme of this" — typed here or said in the chat — has one to act on.
    fetch(API + "/api/media/remember", {
      method: "POST", headers: csrfHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ session_id: state.sessionId, image_base64: b64 }),
    }).catch(() => {});
    sourceName = name || "Photo";
    mark = null; objects = [];
    Object.assign(xform, { rot: 0, flipH: false, flipV: false });
    exportW = exportH = 0; zoom = "fit";
    Object.keys(hidden).forEach((k) => hidden[k] = false);
    el("stEmpty").hidden = true;
    el("stObjs").hidden = true;
    status(sourceName.replace(/\.[a-z0-9]{2,5}$/i, ""));
    el("edDims").textContent = `${source.naturalWidth} × ${source.naturalHeight}`;
    el("edTabName").textContent = sourceName.length > 22 ? sourceName.slice(0, 20) + "…" : sourceName;
    el("edFill").style.backgroundImage = "url(" + b64 + ")";
    say("");
    buildFilms();
    histogram();
    drawCurve();
    lutCache.key = "";
    render();
  }
  function unload() {
    source = null; sourceB64 = ""; sourceName = ""; mark = null; objects = [];
    el("stEmpty").hidden = false; el("stObjs").hidden = true; say("");
    status("Untitled"); el("edDims").textContent = "Drop a photo, or press +";
    el("edTabName").textContent = "No photo"; el("edFill").style.backgroundImage = "";
    buildFilms(); histogram(); render();
  }

  async function ask(mode, target) {
    if (!source) { say("Load a photo first."); return; }
    busy(true, mode === "locate" ? `Searching for ${target}…`
              : mode === "read" ? "Reading the text…"
              : mode === "analyze" ? "Thinking about it…" : "Looking at it…");
    try {
      const res = await fetch(API + "/api/vision", {
        method: "POST", headers: csrfHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ mode, target: target || "",
                               image_base64: sourceB64, annotate: false }),
      });
      const d = await res.json();
      if (!res.ok) { say(d.detail || "That did not work."); return; }
      if (mode === "detect") {
        renderObjects(d.objects || []);
        say(d.say || "");
      } else if (mode === "locate") {
        if (d.found && d.box) {
          mark = { box: d.box, label: (target || "").slice(0, 36) };
          hidden.mark = false;
          render();
          say(`${d.say} ${d.what ? "I can see " + d.what + "." : ""}`.trim());
        } else {
          mark = null; render();
          // An honest miss, said as a miss — the old engine pointed somewhere
          // wrong with full confidence instead.
          say(d.say || d.what || "I could not find that in this image.");
        }
      } else {
        say(d.text || d.say || "");
      }
      if (state.ttsEnabled && (d.say || d.text)) speak((d.say || d.text).slice(0, 420));
    } catch (_) {
      say("Could not reach the vision service.");
    } finally { busy(false); }
  }

  function exportCanvas() {
    if (!source) return null;
    const [ow, oh] = outSize();
    const out = document.createElement("canvas");
    out.width = Math.max(1, Math.round(exportW || ow)); out.height = Math.max(1, Math.round(exportH || oh));
    paint(out.getContext("2d"), source, out.width, out.height, filmOf(film), !!mark);
    return out.toDataURL("image/jpeg", 0.92);
  }

  function open(withImage) {
    document.body.classList.add("studio-open");
    el("studio").setAttribute("aria-hidden", "false");
    if (withImage) load(withImage).catch(() => say("That image could not be opened."));
    try { el("edMic").classList.toggle("on", Speech.isListening()); } catch (_) {}
    renderTree();
    requestAnimationFrame(render);
  }
  function close() {
    document.body.classList.remove("studio-open");
    el("studio").setAttribute("aria-hidden", "true");
  }

  /* ── Transform ─────────────────────────────────────────────────────── */
  function rotate(deg) {
    xform.rot = (((xform.rot + deg) % 360) + 360) % 360;
    hidden.transform = false;
    exportW = exportH = 0;                     // the export follows the new shape
    render();
    return xform.rot ? `Rotated to ${xform.rot} degrees.` : "Back upright.";
  }
  function flip(axis) {
    if (axis === "h") xform.flipH = !xform.flipH; else xform.flipV = !xform.flipV;
    hidden.transform = false;
    render();
    return axis === "h" ? (xform.flipH ? "Flipped horizontally." : "Unflipped.") : (xform.flipV ? "Flipped vertically." : "Unflipped.");
  }
  function setZoom(z) { zoom = z; render(); }
  function setExport(w, h, from, keepRatio) {
    const [ow, oh] = outSize();
    if (!ow) return;
    // One number alone is a width (or height); the other side follows the
    // picture's shape whatever the lock says.
    if (keepRatio === undefined) keepRatio = lockRatio || !(w && h);
    w = Math.max(16, Math.min(8000, Math.round(w || 0))); h = Math.max(16, Math.min(8000, Math.round(h || 0)));
    if (keepRatio) { if (from === "w") h = Math.round(w * oh / ow); else w = Math.round(h * ow / oh); }
    exportW = w; exportH = h;
    syncProps();
  }

  /* ── Voice control ──────────────────────────────────────────────────────
     Everything the panel can do by hand, it can do by voice. Commands are
     matched against the spoken text; anything that is not a command falls
     through and becomes an ordinary question to Aurora, so talking about a
     photo still works. */

  const NUDGE = { "a bit": 8, "a little": 8, "slightly": 6, "much": 26,
                  "a lot": 26, "way": 26, "really": 22, "very": 22 };

  function nudgeSize(text, base) {
    for (const [word, amount] of Object.entries(NUDGE)) {
      if (text.includes(word)) return amount;
    }
    return base;
  }

  function setTune(key, value, label) {
    const map = { bright: "sBright", contrast: "sContrast", sat: "sSat",
                  warm: "sWarm", blur: "sBlur", fade: "sFade", vig: "sVig" };
    const input = el(map[key]);
    const lo = Number(input.min), hi = Number(input.max);
    tune[key] = Math.max(lo, Math.min(hi, Math.round(value)));
    input.value = tune[key];
    input.parentElement.querySelector("i").textContent = String(tune[key]);
    hidden.adjust = false;
    lutCache.key = "";
    render();
    return `${label} ${tune[key]}`;
  }

  function applyFilm(id, spokenName) {
    film = id;
    hidden.look = false;
    document.querySelectorAll("#stFilms .st-film").forEach((n) =>
      n.classList.toggle("on", n.dataset.film === id));
    lutCache.key = "";
    render();
    return `${spokenName || filmOf(id).name} applied`;
  }

  function resetAll() {
    Object.assign(tune, DEFAULTS);
    const sliders = { sBright: "bright", sContrast: "contrast", sSat: "sat", sWarm: "warm", sBlur: "blur", sFade: "fade", sVig: "vig" };
    Object.entries(sliders).forEach(([id, key]) => {
      el(id).value = tune[key];
      el(id).parentElement.querySelector("i").textContent = String(tune[key]);
    });
    curve.p1 = [0.25, 0.25]; curve.p2 = [0.75, 0.75];
    Object.assign(xform, { rot: 0, flipH: false, flipV: false });
    Object.keys(hidden).forEach((k) => hidden[k] = false);
    exportW = exportH = 0;
    film = "none";
    document.querySelectorAll("#stFilms .st-film").forEach((n) => n.classList.toggle("on", n.dataset.film === "none"));
    lutCache.key = "";
    drawCurve();
    render();
  }

  /** Spoken aliases for the films — people do not say "apply willow". */
  const FILM_WORDS = [
    [/\b(black and white|greyscale|grayscale|monochrome|mono)\b/, "mono"],
    [/\b(noir|film noir|high contrast black)\b/, "noir"],
    [/\b(vintage|retro|old photo|aged|nostalgic)\b/, "vintage"],
    [/\b(cinematic|cinema|movie look|film look|teal and orange)\b/, "cinematic"],
    [/\b(warm|warmer|golden|sunset|cosy|cozy)\b/, "warm"],
    [/\b(cold|cool|cooler|blue tone|icy|winter)\b/, "cold"],
    [/\b(vivid|punchy|pop|saturated|vibrant)\b/, "vivid"],
    [/\b(fade|faded|matte|washed out|milky)\b/, "fade"],
    [/\b(dream|dreamy|soft glow|ethereal)\b/, "dream"],
    [/\b(clarendon)\b/, "clarendon"], [/\b(gingham)\b/, "gingham"],
    [/\b(moon)\b/, "moon"], [/\b(lark)\b/, "lark"], [/\b(juno)\b/, "juno"],
    [/\b(reyes)\b/, "reyes"], [/\b(sierra)\b/, "sierra"], [/\b(willow)\b/, "willow"],
    [/\b(kodak|film stock|kodachrome)\b/, "kodak"],
    [/\b(cyber|cyberpunk|neon)\b/, "cyber"],
    [/\b(original|no filter|remove the filter|clear the filter)\b/, "none"],
  ];

  /**
   * Try to run `raw` as a studio command.
   *   string -> handled; say this back
   *   true   -> handled; the action speaks its own result, stay quiet
   *   null   -> not a command; let it become an ordinary question
   */
  function command(raw) {
    const t = (raw || "").toLowerCase().trim().replace(/[.!?]+$/, "");
    if (!t) return null;

    if (/\b(close|hide|exit|dismiss)\b.*\b(studio|editor|panel|this)\b/.test(t)
        || /^(close|exit|done)$/.test(t)) { close(); return "Closed."; }

    if (/\b(upload|choose|open|pick|select|add|import|replace)\b.*\b(photo|picture|image|file|pic|media)\b/.test(t)) {
      return pickFile();
    }
    if (/\b(camera|webcam)\b/.test(t) && /\b(use|take|grab|capture|snap|from)\b/.test(t)) {
      el("stUseCam").click();
      return "Taking a frame from the camera.";
    }

    if (/\b(save|download|keep)\b|\bexport\b(?!\s+(?:at|to|size|as)\b)/.test(t) && !/\bto chat\b/.test(t)) {
      if (!source) return "Load a photo first.";
      el("stSave").click();
      return "Saved to your downloads.";
    }
    if (/\bsend\b.*\bchat\b/.test(t)) {
      if (!source) return "Load a photo first.";
      el("stSend").click();
      return "Attached to the conversation.";
    }

    if (!source && !/\b(upload|choose|camera)\b/.test(t)) return "Load a photo first.";

    // Vision
    let m = t.match(/\b(?:find|locate|spot|point out|highlight|where is|where's|show me)\s+(?:the\s+|a\s+|an\s+)?(.+?)(?:\s+(?:in|on)\s+(?:this|the)\s+(?:image|photo|picture|pic|frame))?$/);
    if (m && m[1] && !/^(it|that|this)$/.test(m[1].trim())) {
      const target = m[1].trim();
      el("stFind").value = "";
      ask("locate", target);
      return true;                      // ask() speaks its own result
    }
    if (/\b(what(?:'s| is)? in (?:it|this|the (?:image|photo|picture))|list (?:the )?objects|identify|classify|inventory|what can you see)\b/.test(t)) {
      ask("detect"); return true;
    }
    if (/\b(describe|what(?:'s| is) (?:in )?this|what do you see|tell me about)\b/.test(t)) {
      ask("describe"); return true;
    }
    if (/\b(read|ocr)\b.*\b(text|writing|words|sign|label)\b/.test(t)
        || /^read (it|this)$/.test(t)) { ask("read"); return true; }
    if (/\b(clear|remove|hide)\b.*\b(highlight|marker|box|spotlight)\b/.test(t)) {
      mark = null; render(); say(""); return "Highlight cleared.";
    }

    // Transform
    m = t.match(/\b(rotate|turn)\b(?:\s+(?:it|this|the (?:photo|image|picture)))?(?:\s+(?:by\s+)?(left|right|clockwise|anticlockwise|counter-?clockwise|around|upside down|180|90))?\s*(?:degrees)?$/);
    if (m) {
      const dir = m[2] || "";
      if (/left|anti|counter/.test(dir)) return rotate(-90);
      if (/around|upside|180/.test(dir)) return rotate(180);
      return rotate(90);
    }
    if (/\b(flip|mirror)\b/.test(t)) return flip(/\b(vertical|upside|top to bottom)/.test(t) ? "v" : "h");
    if (/\b(straighten|upright|reset (?:the )?rotation)\b/.test(t)) { xform.rot = 0; render(); return "Upright."; }
    m = t.match(/\bzoom\s*(in|out|to fit|fit|(\d{2,3})\s*(?:%|percent))/);
    if (m) {
      if (m[2]) setZoom(String(Math.min(400, Math.max(25, Number(m[2])))));
      else if (/fit/.test(m[1])) setZoom("fit");
      else if (m[1] === "in") setZoom(zoom === "fit" ? "100" : String(Math.min(400, Number(zoom) * 2)));
      else setZoom(zoom === "fit" ? "50" : Number(zoom) <= 50 ? "fit" : String(Number(zoom) / 2));
      return zoom === "fit" ? "Fit to the window." : `Zoom ${zoom} percent.`;
    }
    m = t.match(/\b(?:resize|scale|make it|export at)\s+(?:to\s+)?(\d{2,4})\s*(?:px|pixels)?(?:\s*(?:x|by|×)\s*(\d{2,4}))?/);
    if (m) { setExport(Number(m[1]), m[2] ? Number(m[2]) : 0, "w"); return `Export size ${exportW} by ${exportH}.`; }

    // Tone curve, spoken: shadows and highlights.
    if (/\b(lift|raise|open|brighten)\b.*\bshadows?\b/.test(t)) { curve.p1[1] = Math.min(0.6, curve.p1[1] + 0.08); lutCache.key = ""; drawCurve(); render(); return "Shadows lifted."; }
    if (/\b(crush|deepen|darken|lower|drop)\b.*\bshadows?\b/.test(t)) { curve.p1[1] = Math.max(0.02, curve.p1[1] - 0.08); lutCache.key = ""; drawCurve(); render(); return "Shadows deepened."; }
    if (/\b(brighten|lift|raise|boost)\b.*\bhighlights?\b/.test(t)) { curve.p2[1] = Math.min(0.98, curve.p2[1] + 0.06); lutCache.key = ""; drawCurve(); render(); return "Highlights lifted."; }
    if (/\b(soften|lower|pull|tame|darken|recover)\b.*\bhighlights?\b/.test(t)) { curve.p2[1] = Math.max(0.5, curve.p2[1] - 0.06); lutCache.key = ""; drawCurve(); render(); return "Highlights softened."; }

    // Adjustment intent is resolved BEFORE films, because several film names
    // are also the name of a slider. "make it warmer" and "add some fade" are
    // nudges; "give it a warm look" and "apply fade" are films, and the
    // difference is the more/less/add wording.
    const up = /\b(more|increase|raise|boost|add|up|higher|brighter|warmer|cooler|softer)\b/.test(t);
    const down = /\b(less|decrease|lower|reduce|drop|down|darker|remove|dull)\b/.test(t);
    const step = nudgeSize(t, 15);
    const ADJUSTABLE = /\b(bright|expos|contrast|saturat|colou?r|warm|cool|cold|blur|soft|fade|matte|vignette)/;
    const nudging = (up || down) && ADJUSTABLE.test(t);

    // Films
    if (!nudging && (/\b(filter|look|effect|style|preset|make it|apply|give it)\b/.test(t)
        || FILM_WORDS.some(([re]) => re.test(t)))) {
      for (const [re, id] of FILM_WORDS) {
        if (re.test(t)) return applyFilm(id);
      }
    }

    if (/\bbright|expos/.test(t))
      return setTune("bright", tune.bright + (down ? -step : step), "Brightness");
    if (/\bcontrast/.test(t))
      return setTune("contrast", tune.contrast + (down ? -step : step), "Contrast");
    if (/\bsaturat|colou?r(?:ful)?\b/.test(t))
      return setTune("sat", tune.sat + (down ? -step : step), "Saturation");
    if (/\bwarm|temperatur/.test(t))
      return setTune("warm", tune.warm + (down ? -step : step), "Warmth");
    if (/\bcool|cold/.test(t) && (up || down))
      return setTune("warm", tune.warm - step, "Warmth");
    if (/\bblur|soft/.test(t))
      return setTune("blur", down ? tune.blur - 3 : tune.blur + 3, "Blur");
    if (/\bfade|matte/.test(t))
      return setTune("fade", down ? tune.fade - 12 : tune.fade + 12, "Fade");
    if (/\bvignette|edges? dark|dark edges/.test(t))
      return setTune("vig", down ? tune.vig - 22 : tune.vig + 22, "Vignette");
    if (/\b(reset|start over|undo everything|clear (?:the )?(?:edits|adjustments))\b/.test(t)) {
      resetAll(); return "Back to the original.";
    }
    if (up || down) {
      // "make it brighter" with no named control still reads as brightness.
      return setTune("bright", tune.bright + (down ? -step : step), "Brightness");
    }
    return null;
  }

  /* The question bar: a command runs here; a question about the picture is
     answered here too, by the vision model, so the studio never has to be
     left to ask "what breed is this dog". */
  function askBar() {
    const box = el("stFind");
    const text = box.value.trim();
    if (!text) return;
    let reply = null;
    try { reply = command(text); } catch (_) { reply = null; }
    if (reply === true) { box.value = ""; return; }
    if (typeof reply === "string") {
      box.value = "";
      say(reply);
      if (state.ttsEnabled) speak(reply);
      return;
    }
    if (!source) { say("Load a photo first."); return; }
    box.value = "";
    if (MAKE_RX.test(text)) { makeWithIris(text); return; }
    ask("analyze", text);
  }

  /* Memes, captions, crops: Iris's work, not the vision model's. The request
     goes through the agent like any other turn — the planner chooses the
     tool — and whatever Iris makes opens straight back in the canvas, so you
     can keep editing it. */
  const MAKE_RX = /\b(meme|caption|sticker|avatar|profile pic(?:ture)?|wallpaper|banner|thumbnail)\b|\bcrop (?:it |this )?(?:to|as|into)\b/i;
  async function makeWithIris(text) {
    busy(true, "Calling Iris · Images & Memes…");
    try {
      const res = await fetch(API + "/api/chat", {
        method: "POST", headers: csrfHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ text, session_id: state.sessionId, expert: state.expert }),
      });
      const d = await res.json();
      const made = (d.files || []).find((f) => ["jpg", "png", "gif"].includes(f.kind));
      if (made) {
        const blob = await fetch(API + made.url + "?download=0").then((r) => r.blob());
        await load(blob, made.name);
      }
      say(d.reply || (made ? "Done." : "That did not work."));
      if (state.ttsEnabled && d.reply) speak(d.reply);
    } catch (_) {
      say("Could not reach Iris just now.");
    } finally { busy(false); }
  }

  /* A file picker needs a real user gesture; a spoken command is not one, so
     the call is attempted and the panel says what to do if the browser blocks
     it rather than failing silently. */
  function pickFile() {
    try {
      el("stFile").click();
      return "Pick a photo from the chooser.";
    } catch (_) {
      say("Tap + — your browser only opens the file picker on a tap.");
      return "Tap the plus to pick a file.";
    }
  }

  function wire() {
    el("stClose").addEventListener("click", close);
    el("studioScrim").addEventListener("click", close);
    ["stOpen", "edAskPlus", "edReplace"].forEach((id) => el(id).addEventListener("click", () => el("stFile").click()));
    el("edTabX").addEventListener("click", (e) => { e.stopPropagation(); if (source) unload(); });
    el("stFile").addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) load(f, f.name).catch(() => say("That file could not be read."));
      e.target.value = "";
    });
    el("stUseCam").addEventListener("click", () => {
      if (!Camera.isOpen()) { say("Turn the camera on first."); return; }
      const shot = Camera.capture();
      if (!shot.ok) { say(shot.why); return; }
      load("data:image/jpeg;base64," + shot.base64, "Camera frame");
    });

    el("stFindBtn").addEventListener("click", askBar);
    el("stFind").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); askBar(); }
    });
    document.querySelectorAll('#studio [data-act]').forEach((b) =>
      b.addEventListener("click", () => ask(b.dataset.act)));
    document.querySelectorAll('#studio [data-say]').forEach((b) =>
      b.addEventListener("click", () => { el("stFind").value = b.dataset.say; askBar(); }));
    el("edMic").addEventListener("click", async () => {
      if (typeof isAuthenticated === "function" && !isAuthenticated()) return;
      // The main microphone: with the studio open, speech is routed here.
      await unlock();
      if (Speech.isListening()) { Speech.stop(); Audio.stopMic(); el("edMic").classList.remove("on"); toast("Microphone off", 1400); }
      else { const ok = await startVoice(); el("edMic").classList.toggle("on", !!ok); if (ok) say("Listening — say what to do with the photo."); }
    });

    document.querySelectorAll("#edTools .ed-tool[data-tool]").forEach((b) => {
      b.addEventListener("click", () => {
        const t = b.dataset.tool;
        if (t === "select") { tool = "select"; el("stFind").focus(); syncProps(); }
        else if (t === "detect" || t === "describe" || t === "read") ask(t);
        else if (t === "rotate") rotate(90);
        else if (t === "flipH") flip("h");
        else if (t === "flipV") flip("v");
        else if (t === "clear") { mark = null; render(); say(""); el("stObjs").hidden = true; }
        else if (t === "reset") resetAll();
      });
    });
    el("edZoom").addEventListener("click", () => {
      const order = ["fit", "50", "100", "200"];
      setZoom(order[(order.indexOf(zoom) + 1) % order.length]);
    });
    el("edLayersCollapse").addEventListener("click", () => {
      const all = ["subject", "look", "adjust", "transform"];
      if (all.every((k) => closedGroups.has(k))) all.forEach((k) => closedGroups.delete(k)); else all.forEach((k) => closedGroups.add(k));
      renderTree();
    });
    document.querySelectorAll("#edPanes .ed-pane").forEach((b) =>
      b.addEventListener("click", () => { el("studio").dataset.pane = b.dataset.pane; syncPanes(); }));

    // Properties
    el("edW").addEventListener("change", () => setExport(Number(el("edW").value), Number(el("edH").value), "w"));
    el("edH").addEventListener("change", () => setExport(Number(el("edW").value), Number(el("edH").value), "h"));
    el("edLock").addEventListener("click", () => { lockRatio = !lockRatio; el("edLock").classList.toggle("on", lockRatio); });
    el("edRot").addEventListener("change", () => { const v = Math.round(Number(el("edRot").value) / 90) * 90; rotate(v - xform.rot); });
    el("edFlipH").addEventListener("click", () => flip("h"));
    el("edFlipV").addEventListener("click", () => flip("v"));
    wireCurve();
    drawCurve();

    const sliders = { sBright: "bright", sContrast: "contrast", sSat: "sat",
                      sWarm: "warm", sBlur: "blur", sFade: "fade", sVig: "vig" };
    Object.entries(sliders).forEach(([id, key]) => {
      const input = el(id);
      input.addEventListener("input", () => {
        tune[key] = Number(input.value);
        hidden.adjust = false;
        input.parentElement.querySelector("i").textContent = input.value;
        render();
      });
    });
    el("edAdjReset").addEventListener("click", () => {
      Object.assign(tune, DEFAULTS);
      Object.entries(sliders).forEach(([id, key]) => {
        el(id).value = tune[key];
        el(id).parentElement.querySelector("i").textContent = String(tune[key]);
      });
      render();
    });

    el("stSave").addEventListener("click", () => {
      const url = exportCanvas();
      if (!url) { toast("Nothing to save yet.", 1800); return; }
      const a = document.createElement("a");
      a.href = url; a.download = "aurora-" + Date.now() + ".jpg";
      document.body.appendChild(a); a.click(); a.remove();
    });
    el("stSend").addEventListener("click", () => {
      const url = exportCanvas();
      if (!url) { toast("Nothing to send yet.", 1800); return; }
      close();
      if (typeof attachImage === "function") attachImage(url, "Edited photo");
      else state.pendingImage = url;
      toast("Image attached — ask Aurora about it.", 2400);
    });

    const stage = el("stStage");
    ["dragenter", "dragover"].forEach((ev) => stage.addEventListener(ev, (e) => {
      e.preventDefault(); stage.classList.add("drag");
    }));
    ["dragleave", "drop"].forEach((ev) => stage.addEventListener(ev, (e) => {
      e.preventDefault(); stage.classList.remove("drag");
    }));
    stage.addEventListener("drop", (e) => {
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f && f.type.startsWith("image/")) load(f, f.name);
    });
    // Pinch or ctrl-wheel zooms the picture, as in any editor.
    stage.addEventListener("wheel", (e) => {
      if (!e.ctrlKey || !source) return;
      e.preventDefault();
      const cur = zoom === "fit" ? 100 : Number(zoom);
      const next = Math.min(400, Math.max(25, Math.round(cur * (e.deltaY < 0 ? 1.15 : 0.87))));
      setZoom(String(next));
    }, { passive: false });

    window.addEventListener("resize", () => { if (source) render(); });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && document.body.classList.contains("studio-open")) close();
    });
    buildFilms();
    renderTree();
  }

  return { wire, open, close, load, command,
           find: (target) => { if (target) ask("locate", target); },
           askAbout: (text) => { if (text && source) ask("analyze", text); },
           hasImage: () => !!source,
           isOpen: () => document.body.classList.contains("studio-open") };
})();
