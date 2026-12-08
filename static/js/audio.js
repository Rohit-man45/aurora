"use strict";

// Microphone input and level metering (Web Audio).

/* ═══════════════════════════════════════════════════════════════════════════
   2.  Web Audio
   ═══════════════════════════════════════════════════════════════════════ */

const Audio_ = (() => {
  let actx = null, analyser = null, micSource = null, data = null, stream = null;
  let micActive = false;

  async function ensureContext() {
    if (!actx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      actx = new AC();
      analyser = actx.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = .72;
      data = new Uint8Array(analyser.frequencyBinCount);
    }
    if (actx.state === "suspended") { try { await actx.resume(); } catch (_) {} }
    return actx;
  }

  async function startMic() {
    if (typeof isAuthenticated === "function" && !isAuthenticated()) return false;
    if (micActive) return true;
    const c = await ensureContext();
    if (!c || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return false;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (err) { return false; }
    micSource = c.createMediaStreamSource(stream);
    micSource.connect(analyser);          // analyser only — never routed to output
    micActive = true;
    return true;
  }

  function stopMic() {
    if (stream) stream.getTracks().forEach((tr) => tr.stop());
    stream = null; micSource = null; micActive = false;
  }

  let voiceGain = 1;
  /** Aurora's own volume: the page's audio elements, never the device. */
  function setVolume(v) {
    voiceGain = Math.max(0, Math.min(1, Number(v)));
    document.querySelectorAll("audio").forEach((a) => { a.volume = voiceGain; });
  }
  function attachElement(el) {
    el.volume = voiceGain;
    if (!actx || !analyser || el._wired) return;
    try {
      const src = actx.createMediaElementSource(el);
      src.connect(analyser); src.connect(actx.destination);
      el._wired = true;
    } catch (_) { /* already wired, or unsupported */ }
  }

  /** Low / mid / high band energy for the shader, or null when idle. */
  function bands() {
    if (!analyser || !data) return null;
    analyser.getByteFrequencyData(data);
    const n = data.length;
    const cut1 = Math.floor(n * 0.12), cut2 = Math.floor(n * 0.42);
    let a = 0, b = 0, c = 0;
    for (let i = 0; i < cut1; i++) a += data[i];
    for (let i = cut1; i < cut2; i++) b += data[i];
    for (let i = cut2; i < n; i++) c += data[i];
    a /= (cut1 * 255) || 1;
    b /= ((cut2 - cut1) * 255) || 1;
    c /= ((n - cut2) * 255) || 1;
    // Nothing audible and no live mic: let the shader run its own gentle idle motion.
    if (Math.max(a, b, c) < 0.02 && !micActive) return null;
    // Soft compressed scaling so the ribbon reacts gracefully to both mic and voice.
    return [
      Math.min(1, Math.pow(a * 1.45, 1.18)),
      Math.min(1, Math.pow(b * 1.55, 1.18)),
      Math.min(1, Math.pow(c * 1.65, 1.18))
    ];
  }

  function energy() {
    if (!analyser || !data) return -1;
    analyser.getByteFrequencyData(data);
    let sum = 0, peak = 0;
    for (let i = 0; i < data.length; i++) { sum += data[i]; if (data[i] > peak) peak = data[i]; }
    const avg = sum / data.length / 255, pk = peak / 255;
    const v = Math.pow(Math.min(1, avg * 2.6 + pk * .45), .85);
    if (v < .05 && !micActive) return -1;      // silence with no mic: breathe
    return Math.max(.06, Math.min(1, v));
  }

  return { ensureContext, startMic, stopMic, attachElement, setVolume, energy, bands,
           isMicActive: () => micActive };
})();
const Audio = Audio_;
