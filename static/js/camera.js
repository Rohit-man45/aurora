"use strict";

// The camera preview, and taking a photo to ask about.

/* ═══════════════════════════════════════════════════════════════════════════
   10. Camera
   ═══════════════════════════════════════════════════════════════════════ */

const Camera = (() => {
  const video = $("pipVideo"), pip = $("pip");
  const off = document.createElement("canvas");
  off.width = 1280; off.height = 720;
  const octx = off.getContext("2d", { willReadFrequently: true });
  const probe = document.createElement("canvas");
  probe.width = 32; probe.height = 18;
  const pctx = probe.getContext("2d", { willReadFrequently: true });
  let stream = null;

  function isLive() {
    if (video && video.srcObject && video.readyState >= 2) return true;
    return !!(stream && stream.active && stream.getVideoTracks().some((t) => t.readyState === "live"));
  }

  function dock() {
    pip.style.left = Math.max(12, window.innerWidth - pip.offsetWidth - 12) + "px";
    pip.style.top = "78px";
  }

  async function open() {
    if (isLive()) {
      dock();
      pip.classList.add("on");
      state.cameraOn = true;
      return true;
    }
    close();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      toast("Camera is not available in this browser."); return false;
    }
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "user", width: { ideal: 1280 }, height: { ideal: 720 } } });
    } catch (err) { toast("Camera permission denied."); return false; }
    video.srcObject = stream;
    video.muted = true;
    video.playsInline = true;
    try { await video.play(); } catch (_) {}
    for (let i = 0; i < 40 && (video.readyState < 2 || !video.videoWidth); i++) {
      await new Promise((r) => setTimeout(r, 50));
    }
    state.cameraOn = true;
    dock(); pip.classList.add("on");
    toast("Camera on. Press the white button to ask about what it sees.", 3200);
    return true;
  }

  function close() {
    if (stream) {
      try { stream.getTracks().forEach((tr) => tr.stop()); } catch (_) {}
    }
    stream = null; video.srcObject = null;
    state.cameraOn = false; state.pendingImage = null;
    pip.classList.remove("on");
  }

  /** Never returns a blind frame — a blank buffer is what makes models invent. */
  function capture() {
    if (!isLive()) return { ok: false, why: "The camera is not open." };
    if (video.readyState < 1 && !video.videoWidth) return { ok: false, why: "The camera feed is still warming up." };
    const sw = video.videoWidth || 1280, sh = video.videoHeight || 720;
    if (!sw || !sh) return { ok: false, why: "No frame is available from the sensor yet." };

    const scale = Math.max(off.width / sw, off.height / sh);
    const dw = sw * scale, dh = sh * scale;
    octx.fillStyle = "#000"; octx.fillRect(0, 0, off.width, off.height);
    try {
      octx.drawImage(video, (off.width - dw) / 2, (off.height - dh) / 2, dw, dh);
    } catch (err) {
      return { ok: false, why: "Could not capture image from camera." };
    }

    pctx.drawImage(off, 0, 0, probe.width, probe.height);
    const px = pctx.getImageData(0, 0, probe.width, probe.height).data;
    let sum = 0, sumSq = 0; const n = px.length / 4;
    for (let i = 0; i < px.length; i += 4) {
      const luma = .2126 * px[i] + .7152 * px[i + 1] + .0722 * px[i + 2];
      sum += luma; sumSq += luma * luma;
    }
    const mean = sum / n;
    if (mean < 0.5) return { ok: false, why: "The camera frame appears to be completely black." };

    const base64 = off.toDataURL("image/jpeg", .85).split(",")[1];
    if (!base64 || base64.length < 800) return { ok: false, why: "The frame failed to encode." };

    const sh_ = $("shutter");
    if (sh_) {
      sh_.classList.remove("flash"); void sh_.offsetWidth; sh_.classList.add("flash");
    }
    return { ok: true, base64 };
  }

  let drag = null;
  pip.addEventListener("pointerdown", (e) => {
    if (e.target.closest("button") || e.target.closest(".pip-shot") || e.target.closest(".icon-btn") || e.target.closest(".pip-bar")) return;
    const r = pip.getBoundingClientRect();
    drag = { dx: e.clientX - r.left, dy: e.clientY - r.top };
    pip.classList.add("dragging"); pip.setPointerCapture(e.pointerId);
  });
  pip.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const w = pip.offsetWidth, h = pip.offsetHeight;
    pip.style.left = Math.max(8, Math.min(window.innerWidth - w - 8, e.clientX - drag.dx)) + "px";
    pip.style.top = Math.max(8, Math.min(window.innerHeight - h - 8, e.clientY - drag.dy)) + "px";
  });
  const endDrag = (e) => {
    if (!drag) return;
    drag = null; pip.classList.remove("dragging");
    try { pip.releasePointerCapture(e.pointerId); } catch (_) {}
  };
  pip.addEventListener("pointerup", endDrag);
  pip.addEventListener("pointercancel", endDrag);
  window.addEventListener("resize", () => { if (stream) dock(); });

  return { open, close, capture, isOpen: isLive };
})();
