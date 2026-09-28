"use strict";

// The aurora wave: a WebGL shader that answers the microphone.

/* ═══════════════════════════════════════════════════════════════════════════
   1.  Canvas engine — Launch → Morph → Docked
   ═══════════════════════════════════════════════════════════════════════ */

/* ═══════════════════════════════════════════════════════════════════════════
   Chromatic Siri wave — WebGL fragment shader.

   Ported from the siriWaveCore GLSL reference
   (github.com/aaaa-zhen/glsl-playground/blob/main/siri-wave.html).

   The technique that matters: this is ONE wave, sampled four times with a
   phase offset per spectral band (chromatic aberration), and lit by an
   analytic Lorentzian  intensity / (sqrt(d^2 + soft^2) + thickness).
   Because the glow is evaluated per pixel from a distance field it is smooth
   by construction — there are no polygons to show an edge, and no blur pass
   to fake softness. Audio drives the low/mid/high bands that the original
   shader synthesised with sine functions.
   ═══════════════════════════════════════════════════════════════════════ */

const VERT_SRC = "attribute vec2 aPos; void main(){ gl_Position = vec4(aPos, 0.0, 1.0); }";

const FRAG_SRC = [
"precision highp float;",
"uniform vec2  iResolution;",
"uniform float iTime;",
"uniform float uLow;      // audio energy, low band",
"uniform float uMid;",
"uniform float uHigh;",
"uniform float uResolved; // 0 = unresolved bloom, 1 = fully formed wave",
"uniform float uDock;     // 0 = centred hero, 1 = docked on the floor",
"uniform float uScale;    // horizontal spread of the form",
"uniform vec3  uPal0;     // per-expert spectrum, cross-faded on handover",
"uniform vec3  uPal1;",
"uniform vec3  uPal2;",
"uniform vec3  uPal3;",
"uniform float uFlash;    // 0..1 gather-to-white during a specialist change",
"uniform float uAmp;      // amplitude scale: compress on gather, overshoot on release",
"uniform float uLight;    // 1 = light theme: render as ink on paper",
"uniform float uIdle;     // 1 = microphone off, wave rests near-flat",
"const float PI = 3.14159265359;",
"const float AMPLITUDE  = 0.32;",
"const float FREQ       = 1.1;",
"const float ABER_FREQ  = 1.0;",
"const float SPEED      = 2.4;",
"const float ABERRATION = 2.6;",
"const float THICKNESS  = 3.0;",
"const float INTENSITY  = 2.0;",
"const float FALLOFF    = 1.7;",
"const float EDGE_MASK  = 0.4;",
"const float BAND_FILL  = 30000.0;",
"const float BAND_THICK = 0.08;",
"const float SOFTNESS   = 2.5;",
"const float LOW_AMP    = 6.0;",
"const float LOW_INT    = 1.5;",
"const float MID_ABER   = 0.8;",
"const float MID_ABAMP  = 0.05;",
"const float MID_SOFT   = 0.4;",
"const float HIGH_ABER  = 0.5;",
"const float HIGH_ABAMP = 0.06;",
"const float UNRES_SCALE= 0.14;",
"",
"vec3 spectral4(int s){",
"    if (s == 0) return uPal0;",
"    if (s == 1) return uPal1;",
"    if (s == 2) return uPal2;",
"    return uPal3;",
"}",
"",
"void main(){",
"    vec2  R = iResolution.xy;",
"    float aspect = R.x / R.y;",
"    vec2  p = (gl_FragCoord.xy + 0.5) * 2.0 / R - 1.0;",
"    p.x *= aspect;",
"    float yScreen = p.y;",
"    // Docking slides the wave down onto the viewport floor.",
"    p.y += uDock * 1.06;",
"    p /= max(uScale, 0.1);",
"",
"    float t     = iTime;",
"    float low   = uLow;",
"    float mid   = uMid;",
"    float high  = uHigh;",
"    float res   = clamp(uResolved, 0.0, 1.0);",
"    float drift = mod(t, 20.0*PI) * SPEED;",
"",
"    float xN  = p.x / max(aspect, 1.0);",
"    float env = cos(PI*0.5 * min(abs(0.9*xN), 1.0));",
"    env *= env;",
"",
"    // Resting state is visibly quieter, so an idle wave is never mistaken",
"    // for a live one responding to the microphone.",
"    float A1    = (AMPLITUDE + 0.01*low*LOW_AMP) * uAmp * mix(1.0, 0.34, uIdle);",
"    float A2    = A1 + mid*MID_ABAMP + high*HIGH_ABAMP;",
"    // Chromatic spread collapses as the light gathers, so every sample lands",
"    // on the same curve and the form reads as one white filament at the peak.",
"    float AB    = (ABERRATION + mid*MID_ABER + high*HIGH_ABER) * res * (1.0 - 0.94*uFlash);",
"    float th    = mix(0.1, 0.01*THICKNESS, res);",
"    float inten = mix(0.1, 0.01*(INTENSITY + low*LOW_INT), res) * (1.0 + 3.2*uFlash);",
"    float soft  = 0.01*res*max(0.0, SOFTNESS + mid*MID_SOFT);",
"",
"    float dUnres = max(length(p) - mix(0.14, UNRES_SCALE, res), 0.0);",
"    float yMain  = A1 * env * res * sin(p.x*FREQ + drift);",
"",
"    float bandFillTh = max(BAND_THICK, 1e-4);",
"    float bandAmt    = 1e-4 * BAND_FILL * inten;",
"    vec3  num = vec3(0.0), den = vec3(0.0);",
"    for(int s = 0; s < 4; s++){",
"        vec3  hue = mix(mix(vec3(1.0), spectral4(s), res), vec3(1.0), uFlash);",
"        // Normalise by the palette's own sum: the core stays white and the",
"        // fringes take the palette colours. Dividing by a fixed basis skews",
"        // hue instead (that basis sums to (2,3,1), which eats green).",
"        den += hue;",
"        float ab  = mix(-AB, AB, float(s)/3.0);",
"        float yL  = A2 * env * res * sin(p.x*ABER_FREQ + drift + ab);",
"        float d   = mix(dUnres, abs(p.y - yL), res);",
"        float lor = mix(1.0/(1.0 + (0.02*d)*(0.02*d)), 1.0, res);",
"        float line = inten / (sqrt(d*d + soft*soft) + th);",
"        float lo = min(yMain, yL), hi = max(yMain, yL);",
"        float dBand = max(0.0, max(p.y - hi, lo - p.y));",
"        float band  = bandAmt / (dBand + bandFillTh);",
"        num += hue * lor * (line + band);",
"    }",
"    // Per-channel division by the palette sum forces a white core and leaves",
"    // only faint fringes — right for a fully separated RGB spectrum, wrong",
"    // for a themed one. Blending toward a scalar divisor keeps the hue while",
"    // retaining some of the bright chromatic-aberration core.",
"    float dLum = max(0.001, (den.r + den.g + den.b) / 3.0);",
"    vec3 col = num / mix(den, vec3(dLum), 0.72);",
"",
"    float dM    = mix(dUnres, abs(p.y - yMain), res);",
"    float lorM  = mix(1.0/(1.0 + (0.02*dM)*(0.02*dM)), 1.0, res);",
"    float boost = (1.0 - res) * (14.0*low + 4.0);",
"    col += 0.5 * inten * (lorM + boost) / (sqrt(dM*dM + soft*soft) + th);",
"",
"    col = pow(max(col, 0.0), vec3(1.5));",
"    float emT = clamp((abs(yScreen) - 1.0) / (-max(EDGE_MASK, 1e-4)), 0.0, 1.0);",
"    float em  = emT*emT*(3.0 - 2.0*emT);",
"    float gauss = exp(-pow(xN*FALLOFF, 2.0));",
"    col *= mix(1.0, em*gauss, res);",
"    col *= res;",
"    if (uLight > 0.5) {",
"        // Emissive light cannot show on white, so invert the model: take the",
"        // wave's luminance as coverage and lay its hue down as pigment.",
"        float a  = clamp(length(col) * 0.62, 0.0, 1.0);",
"        float mx = max(max(col.r, col.g), col.b);",
"        vec3  ink = mx > 0.001 ? (col / mx) * 0.72 : vec3(0.0);",
"        gl_FragColor = vec4(mix(vec3(0.95, 0.955, 0.97), ink, a), 1.0);",
"    } else {",
"        gl_FragColor = vec4(col, 1.0);",
"    }",
"}"
].join("\n");

const Viz = (() => {
  const canvas = $("viz");
  let gl = null, prog = null, uni = {}, ok = false;
  let W = 0, H = 0, dpr = 1;

  const TRANS_MS = 1500;   // hero -> docked
  const INTRO_MS = 2600;   // unresolved -> resolved

  let start = performance.now();
  let transStart = 0, morph = 0, intro = 0;
  let low = 0.25, mid = 0.2, high = 0.15;

  // Spectrum handover: the old palette melts into the new one while a surge
  // of amplitude and chromatic spread rolls through the wave.
  /* Specialist handover.

     A straight cross-fade between two palettes passes through muddy
     in-between hues. Instead the wave gathers into a single white-hot
     filament — chromatic spread collapsing to zero, intensity climbing — the
     palette is swapped at peak brightness where the eye cannot resolve
     colour, and the new spectrum blooms back out with a slight overshoot. */
  const SPECTRAL = [[1,0,0],[1,1,0],[0,1,0],[0,0,1]];
  let palCur = SPECTRAL.map((c) => c.slice());
  let palNext = null;
  let flashT0 = 0, flashing = false;
  const FLASH_MS = 1250;
  const GATHER = 0.26;      // light gathers
  const HOLD   = 0.34;      // held white — the swap happens in here
  let flashAmt = 0, ampScale = 1;
  let lightMode = false, idleMix = 1;

  function parsePalette(list) {
    if (!Array.isArray(list) || list.length < 4) return null;
    return list.slice(0, 4).map((rgb) => {
      const p = String(rgb).split(",").map((n) => parseFloat(n.trim()) / 255);
      return [p[0] || 0, p[1] || 0, p[2] || 0];
    });
  }

  function setPalette(list, instant) {
    const next = parsePalette(list);
    if (!next) return;
    if (instant) { palCur = next; palNext = null; flashing = false; flashAmt = 0; ampScale = 1; return; }
    palNext = next;
    flashT0 = performance.now();
    flashing = true;
  }

  const easeOutCubic2 = (x) => 1 - Math.pow(1 - x, 3);
  function easeOutBack(x) {
    const c1 = 1.70158, c3 = c1 + 1;
    return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2);
  }

  function stepFlash(now) {
    if (!flashing) { flashAmt = 0; ampScale = 1; return; }
    const k = Math.min(1, (now - flashT0) / FLASH_MS);
    if (k < GATHER) {
      const u = k / GATHER;
      const e = u * u;                       // accelerate into the flash
      flashAmt = e;
      ampScale = 1 - 0.58 * e;               // draw the wave inward
    } else if (k < HOLD) {
      flashAmt = 1;
      ampScale = 0.42;
      if (palNext) { palCur = palNext; palNext = null; }   // swapped unseen
    } else {
      // Catch-up: if frames skipped the hold window (backgrounded tab, GPU
      // stall) the swap would otherwise be lost and the colour never change.
      if (palNext) { palCur = palNext; palNext = null; }
      const u = (k - HOLD) / (1 - HOLD);
      flashAmt = 1 - easeOutCubic2(u);
      ampScale = 0.42 + 0.58 * easeOutBack(u);             // bloom with overshoot
    }
    if (k >= 1) {
      if (palNext) { palCur = palNext; palNext = null; }
      flashing = false; flashAmt = 0; ampScale = 1;
    }
  }

  function compile(type, src) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      console.error("[viz] shader:", gl.getShaderInfoLog(sh));
      return null;
    }
    return sh;
  }

  function init() {
    try {
      gl = canvas.getContext("webgl", { alpha: false, antialias: false,
                                        premultipliedAlpha: false, powerPreference: "high-performance" })
        || canvas.getContext("experimental-webgl", { alpha: false });
    } catch (_) { gl = null; }
    if (!gl) return false;

    const vs = compile(gl.VERTEX_SHADER, VERT_SRC);
    const fs = compile(gl.FRAGMENT_SHADER, FRAG_SRC);
    if (!vs || !fs) return false;

    prog = gl.createProgram();
    gl.attachShader(prog, vs); gl.attachShader(prog, fs);
    gl.bindAttribLocation(prog, 0, "aPos");
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      console.error("[viz] link:", gl.getProgramInfoLog(prog));
      return false;
    }
    gl.useProgram(prog);

    // One full-screen quad.
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 3,-1, -1,3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

    ["iResolution","iTime","uLow","uMid","uHigh","uResolved","uDock","uScale",
     "uPal0","uPal1","uPal2","uPal3","uFlash","uAmp","uLight","uIdle"]
      .forEach((n) => { uni[n] = gl.getUniformLocation(prog, n); });

    canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); ok = false; });
    canvas.addEventListener("webglcontextrestored", () => { ok = init(); });
    return true;
  }

  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = canvas.clientWidth; H = canvas.clientHeight;
    canvas.width = Math.max(1, Math.floor(W * dpr));
    canvas.height = Math.max(1, Math.floor(H * dpr));
    if (gl) gl.viewport(0, 0, canvas.width, canvas.height);
  }

  const easeOutQuart = (x) => 1 - Math.pow(1 - x, 4);
  const lerp = (a, b, k) => a + (b - a) * k;

  function ignite() {
    if (state.stage !== STAGE.LAUNCH) return;
    state.stage = STAGE.TRANSITION;
    transStart = performance.now();
    document.body.classList.remove("stage-launch");
    document.body.classList.add("stage-live");
  }

  function recentre() {
    state.stage = STAGE.LAUNCH;
    morph = 0;
    start = performance.now();          // replay the resolve animation
    document.body.classList.remove("stage-live");
    document.body.classList.add("stage-launch");
  }

  function paint(now) {
    if (!ok) return;
    const secs = (now - start) / 1000;

    /* The original shader synthesised low/mid/high with sine functions; real
       spectrum energy is substituted so the wave answers the microphone. */
    const bands = Audio.bands();
    if (bands) {
      low  += (bands[0] - low)  * 0.16;
      mid  += (bands[1] - mid)  * 0.18;
      high += (bands[2] - high) * 0.20;
    } else {
      const t = now / 1000;
      low  = 0.45 + 0.45 * Math.sin(t * 0.8)  * Math.sin(t * 0.37 + 1.0);
      mid  = 0.40 + 0.40 * Math.sin(t * 1.7 + 2.0) * Math.sin(t * 0.53);
      high = 0.30 + 0.30 * Math.sin(t * 2.9 + 4.0) * Math.sin(t * 0.71 + 2.0);
    }

    intro = Math.min(1, (now - start) / INTRO_MS);
    if (state.stage === STAGE.TRANSITION) {
      const k = Math.min(1, (now - transStart) / TRANS_MS);
      morph = easeOutQuart(k);
      if (k >= 1) state.stage = STAGE.DOCKED;
    } else morph = state.stage === STAGE.DOCKED ? 1 : 0;

    gl.useProgram(prog);
    gl.uniform2f(uni.iResolution, canvas.width, canvas.height);
    gl.uniform1f(uni.iTime, secs);
    gl.uniform1f(uni.uLow,  Math.max(0, Math.min(1, low)));
    gl.uniform1f(uni.uMid,  Math.max(0, Math.min(1, mid)));
    gl.uniform1f(uni.uHigh, Math.max(0, Math.min(1, high)));
    gl.uniform1f(uni.uResolved, intro);
    gl.uniform1f(uni.uDock, morph);
    // Docked, the form spreads wider so it spans the floor of the viewport.
    gl.uniform1f(uni.uScale, lerp(0.60, 1.30, morph));

    stepFlash(now);
    gl.uniform3f(uni.uPal0, palCur[0][0], palCur[0][1], palCur[0][2]);
    gl.uniform3f(uni.uPal1, palCur[1][0], palCur[1][1], palCur[1][2]);
    gl.uniform3f(uni.uPal2, palCur[2][0], palCur[2][1], palCur[2][2]);
    gl.uniform3f(uni.uPal3, palCur[3][0], palCur[3][1], palCur[3][2]);
    gl.uniform1f(uni.uFlash, flashAmt);
    gl.uniform1f(uni.uAmp, ampScale);
    gl.uniform1f(uni.uLight, lightMode ? 1 : 0);
    idleMix += ((Audio.isMicActive() ? 0 : 1) - idleMix) * 0.06;
    gl.uniform1f(uni.uIdle, idleMix);

    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  let faults = 0;
  function frame(now) {
    try { paint(now); }
    catch (err) { if (faults++ < 3) console.error("[viz]", err); }
    requestAnimationFrame(frame);
  }

  function boot() {
    ok = init();
    if (!ok) {
      console.error("[viz] WebGL unavailable");
      canvas.style.background = "#000";
      return;
    }
    resize();
    window.addEventListener("resize", resize);
    window.addEventListener("orientationchange", () => setTimeout(resize, 220));
    start = performance.now();
    requestAnimationFrame(frame);
  }

  return {
    start: boot, resize, ignite, recentre, setPalette,
    setLight: (on) => { lightMode = !!on; },
    render: (now) => { try { paint(now || performance.now()); } catch (e) { console.error("[viz]", e); } },
    probe: () => ({ W, H, webgl: ok, intro, morph, stage: state.stage,
                    low, mid, high, flash: flashAmt, amp: ampScale,
                    flashing, light: lightMode, idle: idleMix, palette: palCur })
  };
})();

function ignite() { Viz.ignite(); }
