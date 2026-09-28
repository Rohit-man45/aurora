"use strict";

// Technical details: tokens, latency, requests left.

/* ═══════════════════════════════════════════════════════════════════════════
   3.  Telemetry HUD
   ═══════════════════════════════════════════════════════════════════════ */

const Telemetry = (() => {

  /* Counts `from` up to `to`, calling render() each frame. rAF is starved in a
     backgrounded or non-rendering tab, so a timer guarantees the final value
     lands regardless — otherwise the readout freezes on its first frame. */
  function animate(from, to, dur, render) {
    render(from);
    if (document.hidden) { render(to); return; }
    let settled = false;
    const finish = () => { if (!settled) { settled = true; render(to); } };
    const guard = setTimeout(finish, dur + 150);
    const t0 = performance.now();
    (function step(now) {
      if (settled) return;
      const k = Math.min(1, (now - t0) / dur);
      const e = 1 - Math.pow(1 - k, 3);
      if (k < 1) { render(Math.round(from + (to - from) * e)); requestAnimationFrame(step); }
      else { clearTimeout(guard); finish(); }
    })(performance.now());
  }

  function odometer(el, to, prefix) {
    const from = Number(el.dataset.v || 0);
    el.dataset.v = String(to);
    animate(from, to, 650, (v) => { el.textContent = prefix + v.toLocaleString(); });
  }

  function tokens(prompt, completion, burned) {
    const el = $("mTokens");
    const from = Number(el.dataset.v || 0);
    el.dataset.v = String(burned);
    animate(from, burned, 650, (b) => {
      el.textContent = "P " + prompt.toLocaleString() + " · C " + completion.toLocaleString() +
                       " · Σ " + b.toLocaleString();
    });
  }

  function latency(ms) {
    const el = $("mLatency");
    el.textContent = "● " + ms + "ms";
    // Emerald under 800ms, amber past 2s, blended between.
    const k = Math.max(0, Math.min(1, (ms - 800) / 1400));
    const r = Math.round(52 + (251 - 52) * k);
    const g = Math.round(211 + (191 - 211) * k);
    const b = Math.round(153 + (36 - 153) * k);
    el.style.color = "rgb(" + r + "," + g + "," + b + ")";
    el.style.borderColor = "rgba(" + r + "," + g + "," + b + ",0.35)";
  }

  /* Requests observed in the trailing 60s — the live traffic figure. */
  const hits = [];
  function traffic() {
    const now = Date.now();
    hits.push(now);
    while (hits.length && now - hits[0] > 60000) hits.shift();
    const rpm = hits.length;
    const el = $("mTraffic");
    const bars = Math.max(1, Math.min(5, Math.ceil(rpm / 2)));
    el.textContent = "\u25A7".repeat(bars) + " " + rpm + " rpm";
    el.style.color = rpm >= 9 ? "#fb7185" : rpm >= 5 ? "#fbbf24" : "#a1a1aa";
  }

  function quota(q) {
    if (!q || !q.requests_limit) return;
    const mq = $("mQuota");
    if (mq) {
      mq.textContent = q.requests_remaining + "/" + q.requests_limit + " left";
      mq.style.color = q.requests_remaining <= 2 ? "#fb7185"
                     : q.requests_remaining <= 6 ? "#fbbf24" : "#a1a1aa";
    }
  }

  return { tokens, latency, quota, odometer, traffic };
})();
