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
"uniform float uSplit;    // 1 = split login showcase: left light half, right dark half",
"uniform float uIdle;     // 1 = microphone off, wave rests near-flat",
"uniform float uFlex;     // 1 = expressive dark-mode showcase flex glow",
"uniform float uEmerge;   // >0 = pure condensed Lorentzian singularity visibility during emergence",
"const float PI = 3.14159265359;",
"const float AMPLITUDE  = 0.28;",
"const float FREQ       = 1.1;",
"const float ABER_FREQ  = 1.0;",
"const float SPEED      = 2.1;",
"const float ABERRATION = 2.4;",
"const float THICKNESS  = 3.0;",
"const float INTENSITY  = 2.0;",
"const float FALLOFF    = 1.7;",
"const float EDGE_MASK  = 0.4;",
"const float BAND_FILL  = 30000.0;",
"const float BAND_THICK = 0.08;",
"const float SOFTNESS   = 2.5;",
"const float LOW_AMP    = 1.45;",
"const float LOW_INT    = 0.85;",
"const float MID_ABER   = 0.34;",
"const float MID_ABAMP  = 0.042;",
"const float MID_SOFT   = 0.16;",
"const float HIGH_ABER  = 0.24;",
"const float HIGH_ABAMP = 0.048;",
"const float UNRES_SCALE= 0.14;",
"",
"vec3 spectral4(int s){",
"    if (s == 0) return uPal0;",
"    if (s == 1) return uPal1;",
"    if (s == 2) return uPal2;",
"    return uPal3;",
"}",
"",
"vec3 lightPrism(int s){",
"    if (s == 0) return vec3(0.97, 0.56, 0.34);",
"    if (s == 1) return vec3(0.98, 0.82, 0.40);",
"    if (s == 2) return vec3(0.28, 0.84, 0.64);",
"    if (s == 3) return vec3(0.30, 0.76, 0.98);",
"    return             vec3(0.62, 0.44, 0.96);",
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
"    float res   = clamp(mix(uResolved, 0.94 + 0.06 * smoothstep(0.0, 1.0, uResolved), uFlex * (1.0 - smoothstep(0.0, 0.08, uEmerge))), 0.0, 1.0);",
"    float drift = mod(t, 20.0*PI) * SPEED;",
"",
"    float xN  = p.x / max(aspect, 1.0);",
"    float env = cos(PI*0.5 * min(abs(0.9*xN), 1.0));",
"    env *= env;",
"",
"    float flexBreath = mix(1.0, 1.52 + 0.30 * sin(t * 1.18), uFlex);",
"    float A1    = (AMPLITUDE * flexBreath + 0.16*low*LOW_AMP*(1.0 - 0.72*uIdle)) * uAmp * mix(1.0, 0.34, uIdle);",
"    float A2    = A1 + mid*MID_ABAMP + high*HIGH_ABAMP;",
"    // Chromatic spread collapses as the light gathers, so every sample lands",
"    // on the same curve and the form reads as one white filament at the peak.",
"    float AB    = (ABERRATION * mix(1.0, 1.56 + 0.25 * cos(t * 0.85), uFlex) + mid*MID_ABER + high*HIGH_ABER) * res * (1.0 - 0.94*uFlash);",
"    float th    = mix(0.1, 0.01*THICKNESS, res);",
"    float inten = mix(0.1, 0.01*(INTENSITY * mix(1.0, 1.48 + 0.20 * sin(t * 1.45), uFlex) + low*LOW_INT), res) * (1.0 + 3.2*uFlash);",
"    float soft  = 0.01*res*max(0.0, SOFTNESS + mid*MID_SOFT);",
"",
"    float dUnres = max(length(p) - mix(0.012, UNRES_SCALE, res), 0.0);",
"    float yMain  = A1 * env * res * sin(p.x*FREQ + drift) + uFlex * 0.095 * env * res * sin(p.x * 2.15 - t * 1.85);",
"",
"    float bandFillTh = max(BAND_THICK, 1e-4);",
"    float bandAmt    = 1e-4 * BAND_FILL * inten;",
"    vec3  num = vec3(0.0), den = vec3(0.0);",
"    vec3  lCloud = vec3(0.0), lRibbon = vec3(0.0);",
"    float lCloudW = 0.0, lRibbonW = 0.0;",
"    float waveForm = smoothstep(0.18, 0.62, res);",
"    float palPresence = max(res, step(0.001, uEmerge) * 0.85);",
"    float lightK = clamp(uLight, 0.0, 1.0);",
"    for(int s = 0; s < 4; s++){",
"        vec3  pal = mix(vec3(1.0), spectral4(s), palPresence);",
"        vec3  hue = mix(pal, vec3(1.0), uFlash);",
"        // Normalise by the palette's own sum: the core stays white and the",
"        // fringes take the palette colours. Dividing by a fixed basis skews",
"        // hue instead (that basis sums to (2,3,1), which eats green).",
"        den += hue;",
"        float ab  = mix(-AB, AB, float(s)/3.0);",
"        float yL  = A2 * env * res * sin(p.x*ABER_FREQ + drift + ab) + uFlex * 0.11 * env * res * sin(p.x * 2.15 - t * 1.80 + float(s) * 0.48);",
"        float d   = mix(dUnres, abs(p.y - yL), res);",
"        float lor = mix(1.0/(1.0 + (0.02*d)*(0.02*d)), 1.0, res);",
"        float line = inten / (sqrt(d*d + soft*soft) + th);",
"        float lo = min(yMain, yL), hi = max(yMain, yL);",
"        float dBand = max(0.0, max(p.y - hi, lo - p.y));",
"        float band  = waveForm * bandAmt / (dBand + bandFillTh);",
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
"    float pearlFalloff = exp(-pow(length(p) * 2.25, 2.0));",
"    col *= mix(pearlFalloff, em*gauss, res);",
"    col *= max(res * mix(0.75, 1.0, res), uEmerge * 0.58);",
"    vec3 darkBed = mix(vec3(0.0), vec3(0.016, 0.020, 0.036) * exp(-pow(yScreen * 1.4, 2.0)) * gauss, uFlex);",
"    vec3 darkOut = clamp(col + darkBed, 0.0, 1.0);",
"    if (lightK > 0.001 || uSplit > 0.5) {",
"        // Light Mode Aurora: soft, airy, translucent 5-tone silk veil",
"        // (apricot orange, warm gold-yellow, seafoam green, arctic skyblue, lavender purple).",
"        float idleLift = mix(1.0, 0.88, uIdle);",
"        float mask     = mix(1.0, em * gauss, res) * max(res, uEmerge * 0.30) * idleLift;",
"        float hSpan    = exp(-pow(xN * 0.78, 2.0));",
"",
"        for (int k = 0; k < 5; k++) {",
"            float fk     = float(k);",
"            float abL    = mix(-AB * 0.92, AB * 0.92, fk / 4.0);",
"            float yLK    = A2 * env * res * sin(p.x * ABER_FREQ + drift + abL) + 0.015 * env * res * sin(p.x * 1.25 - t * 0.42 + fk * 1.10);",
"            float dK     = mix(dUnres, abs(p.y - yLK), res);",
"            float xCen   = mix(-0.36, 0.36, fk / 4.0) + 0.10 * sin(t * 0.20 + fk * 1.25);",
"            float xFlow  = 0.50 + 0.50 * exp(-pow((xN - xCen) / 0.72, 2.0));",
"            float tFlow  = 0.82 + 0.18 * sin(p.x * 1.05 + fk * 1.20 - t * 0.24);",
"            float flow   = xFlow * tFlow;",
"            float wCloud = 0.24 + 0.12 * low + 0.06 * mid;",
"            float wSilk  = 0.048 + 0.024 * low + 0.012 * uFlash;",
"            float gCloud = exp(-pow(dK / wCloud, 2.0)) * flow * (0.58 + 0.36 * low);",
"            float gSilk  = exp(-pow(dK / wSilk,  2.0)) * flow * (0.90 + 0.52 * low);",
"            float loB    = min(yMain, yLK), hiB = max(yMain, yLK);",
"            float dCurt  = max(0.0, max(p.y - hiB, loB - p.y));",
"            float gCurt  = exp(-pow(dCurt / 0.068, 2.0)) * 0.32 * flow;",
"            vec3  hueK   = lightPrism(k);",
"            lCloud   += hueK * (gCloud + gCurt * 0.40);",
"            lCloudW  += (gCloud + gCurt * 0.40);",
"            lRibbon  += hueK * (gSilk + gCurt * 0.60);",
"            lRibbonW += (gSilk + gCurt * 0.60);",
"        }",
"",
"        float cloudE   = lCloudW  * mask * mix(1.0, hSpan, res);",
"        float silkE    = lRibbonW * mask * mix(1.0, hSpan, res);",
"",
"        float zenith   = clamp(0.5 + 0.5 * yScreen, 0.0, 1.0);",
"        vec3  paper    = mix(vec3(0.946, 0.955, 0.976), vec3(0.968, 0.974, 0.990), zenith);",
"        vec3  hueC     = lCloudW  > 0.001 ? clamp(lCloud  / lCloudW,  0.0, 1.0) : vec3(0.40, 0.78, 0.98);",
"        vec3  hueS     = lRibbonW > 0.001 ? clamp(lRibbon / lRibbonW, 0.0, 1.0) : hueC;",
"        vec3  hueRich  = mix(hueC, hueS, 0.72);",
"        float hMx      = max(max(hueRich.r, hueRich.g), hueRich.b);",
"        float hMn      = min(min(hueRich.r, hueRich.g), hueRich.b);",
"        vec3  pureJ    = (hMx - hMn) > 0.01 ? (hueRich - hMn) / (hMx - hMn) : hueRich;",
"        vec3  jewel    = mix(hueRich, mix(pureJ, vec3(0.99, 0.995, 1.0), 0.22), 0.34);",
"",
"        // Layer 1: Wide airy frosted watercolor mist across porcelain canvas",
"        float aDiff = clamp(1.0 - exp(-cloudE * 0.46), 0.0, 0.48);",
"        vec3  mist  = mix(paper, mix(vec3(0.985, 0.990, 1.0), hueC, 0.88), aDiff);",
"",
"        // Layer 2: Whisper-soft translucent silk ribbons with balanced chroma",
"        float aSilk = clamp(1.0 - exp(-silkE * 0.88), 0.0, 0.66);",
"        vec3  body  = mix(mist, jewel, aSilk);",
"",
"        // Layer 3: Gentle pearlescent inner horizon glow",
"        float spine = exp(-pow(dM / (0.017 + 0.010 * low), 2.0)) * mask * mix(1.0, hSpan, res);",
"        float glint = exp(-pow(dM / 0.005, 2.0)) * mask * mix(1.0, hSpan, res);",
"        float aSp   = clamp(spine * (0.54 + 0.18 * low + 0.18 * uFlash), 0.0, 0.60);",
"        vec3  crest = mix(jewel, vec3(0.99, 0.995, 1.0), 0.68);",
"        vec3  lightCol = clamp(mix(body, crest, aSp) + vec3(0.24, 0.30, 0.36) * glint * 0.14, 0.0, 1.0);",
"        if (uSplit > 0.5) {",
"            float splitMix  = smoothstep(R.x * 0.5 - 1.2, R.x * 0.5 + 1.2, gl_FragCoord.x);",
"            vec3  splitDark = clamp(mix(vec3(0.031, 0.035, 0.047), vec3(1.0), 0.0) + col, 0.0, 1.0);",
"            float seamGlow  = exp(-pow((gl_FragCoord.x - R.x * 0.5) / 2.2, 2.0));",
"            vec3  blended   = mix(lightCol, splitDark, splitMix);",
"            blended += vec3(0.45, 0.72, 1.0) * seamGlow * 0.14;",
"            gl_FragColor = vec4(clamp(blended, 0.0, 1.0), 1.0);",
"        } else {",
"            float lEase = lightK * lightK * (3.0 - 2.0 * lightK);",
"            gl_FragColor = vec4(clamp(mix(darkOut, lightCol, lEase), 0.0, 1.0), 1.0);",
"        }",
"    } else {",
"        gl_FragColor = vec4(darkOut, 1.0);",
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
  const SPECTRAL = [[0.20,0.82,0.98],[0.54,0.34,1.0],[0.96,0.35,0.74],[0.48,0.90,0.96]];
  let palCur = SPECTRAL.map((c) => c.slice());
  let palNext = null;
  let flashT0 = 0, flashing = false;
  const FLASH_MS = 1250;
  const GATHER = 0.26;      // light gathers
  const HOLD   = 0.34;      // held white — the swap happens in here
  let flashAmt = 0, ampScale = 1;
  let lightMode = false, lightMix = 0, splitMode = false, flexMode = false, idleMix = 1, mediaMix = 0, flexMix = 0;
  let emergeT0 = 0, emergeDur = 0, emergeVal = 0;
  let animTime = 0, lastPaint = performance.now();

  function emerge(durationMs = 3000) {
    const now = performance.now();
    emergeT0 = now;
    emergeDur = Math.max(220, durationMs);
    // Keep hero wave already resolved underneath when emergence ends (zero drop-back glitch!)
    start = now - INTRO_MS;
    morph = 0;
    state.stage = STAGE.LAUNCH;
    document.body.classList.remove("stage-live");
    document.body.classList.add("stage-launch");
  }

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
     "uPal0","uPal1","uPal2","uPal3","uFlash","uAmp","uLight","uSplit","uIdle","uFlex","uEmerge"]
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
    if (document.body.classList.contains("voice-mode")) return;
    if (state.stage === STAGE.DOCKED) return;
    state.stage = STAGE.DOCKED;
    transStart = performance.now();
    document.body.classList.remove("stage-launch");
    document.body.classList.add("stage-live");
  }

  function hero() {
    state.stage = STAGE.LAUNCH;
    document.body.classList.remove("stage-live");
    document.body.classList.add("stage-launch");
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
    const dt = Math.min(0.05, Math.max(0, (now - lastPaint) / 1000));
    lastPaint = now;
    const bands = Audio.bands();
    const speakingNow = typeof isSpeaking === "function" && isSpeaking();
    const audioDriven = !!(bands && Math.max(bands[0], bands[1], bands[2]) > 0.03);
    const voiceActive = Audio.isMicActive() || speakingNow || audioDriven;
    const speedMul = emergeDur > 0 ? 0.62 : (voiceActive ? 1.0 : (flexMode ? 0.85 : 0.78));
    animTime += dt * speedMul;
    const secs = animTime;

    /* The original shader synthesised low/mid/high with sine functions; real
       spectrum energy is substituted so the wave answers the microphone. */
    if (bands) {
      low  += (bands[0] - low)  * 0.06;
      mid  += (bands[1] - mid)  * 0.07;
      high += (bands[2] - high) * 0.08;
    } else {
      const t = animTime;
      const f = flexMode ? 1 : 0;
      const tLow  = (0.14 + 0.16 * f) + (0.07 + 0.10 * f) * Math.sin(t * (0.7 + 0.45 * f)) * Math.sin(t * 0.31 + 1.0);
      const tMid  = (0.12 + 0.14 * f) + (0.06 + 0.10 * f) * Math.sin(t * (1.1 + 0.50 * f) + 2.0) * Math.sin(t * 0.45);
      const tHigh = (0.09 + 0.12 * f) + (0.05 + 0.09 * f) * Math.sin(t * (1.6 + 0.55 * f) + 4.0) * Math.sin(t * 0.61 + 2.0);
      low  += (tLow - low)   * 0.045;
      mid  += (tMid - mid)   * 0.045;
      high += (tHigh - high) * 0.045;
    }

    const smooth01 = (a, b, x) => {
      const t = Math.max(0, Math.min(1, (x - a) / Math.max(1e-4, b - a)));
      return t * t * (3 - 2 * t);
    };

    if (emergeDur > 0) {
      const k = (now - emergeT0) / emergeDur;
      if (k >= 1) {
        emergeDur = 0; emergeVal = 0;
        start = now - INTRO_MS;
      } else {
        emergeVal = Math.max(0.001, k);
      }
    } else {
      emergeVal = 0;
    }

    const sineEase = (x) => 0.5 - 0.5 * Math.cos(Math.PI * Math.max(0, Math.min(1, x)));
    let emSingularity = 0, emFlash = 0, emAmp = 1;
    let waveScaleOverride = null;
    if (emergeDur > 0) {
      const k = emergeVal;
      if (k < 0.35) {
        // Act I (0-1.05s): calm, unhurried inhale inward into the Lorentzian pearl
        const u = sineEase(k / 0.35);
        intro = lerp(0.92, 0.05, u);
        flexMix = lerp(flexMix, 0, Math.min(1, u * 1.4));
        emFlash = 0.12 * u;
        emAmp = lerp(0.92, 0.52, u);
        waveScaleOverride = lerp(0.96, 0.44, u);
        emSingularity = lerp(0.08, 0.80, sineEase(k / 0.35));
      } else if (k < 0.55) {
        // Act II (1.05-1.65s): serene luminous prism pearl held peacefully at center
        const u = sineEase((k - 0.35) / 0.20);
        intro = lerp(0.05, 0.09, u);
        flexMix = 0;
        emFlash = lerp(0.12, 0.16, u);
        emAmp = lerp(0.52, 0.58, u);
        waveScaleOverride = lerp(0.44, 0.42, u);
        emSingularity = lerp(0.80, 0.86, Math.sin(u * Math.PI));
      } else {
        // Act III (1.65-3.00s): slow, graceful chromatic bloom back to calm hero rest
        const u = sineEase((k - 0.55) / 0.45);
        const swell = Math.sin(Math.min(1, u) * Math.PI);
        intro = lerp(0.09, 1.0, u);
        flexMix = 0;
        emFlash = 0.16 * (1 - u);
        emAmp = lerp(0.58, 1.0, u) + 0.06 * swell * (1 - u);
        // Settles cleanly onto exact resting hero scale (0.68) with zero frame jump
        waveScaleOverride = lerp(0.42, 0.68, u);
        emSingularity = 0.80 * (1 - sineEase(Math.min(1, (k - 0.55) / 0.36)));
      }
    } else {
      intro = Math.min(1, (now - start) / INTRO_MS);
    }

    const inVoice = document.body.classList.contains("voice-mode");
    const targetMorph = (state.stage === STAGE.DOCKED && !inVoice && !splitMode && !flexMode) ? 1 : 0;
    morph += (targetMorph - morph) * 0.065;

    const mediaOpen = document.body.classList.contains("dock-media");
    mediaMix += ((mediaOpen ? 1 : 0) - mediaMix) * 0.045;
    if (emergeDur === 0) flexMix += ((flexMode ? 1 : 0) - flexMix) * 0.065;
    const dockPos = (splitMode || flexMode || emergeDur > 0) ? 0.0 : lerp(morph, 0.0, mediaMix);
    const baseScale = lerp(lerp(0.68, 1.30, morph), 1.35, mediaMix);
    const waveScale = splitMode ? 0.96 : (waveScaleOverride !== null ? waveScaleOverride : lerp(baseScale, 0.98, flexMix));
    const surgeAmp = emergeDur > 0 ? smooth01(0.55, 0.80, emergeVal) * (1 - smooth01(0.80, 1.0, emergeVal)) : 0;
    const emLow = Math.max(0, Math.min(1, low + surgeAmp * 0.16));
    const emMid = Math.max(0, Math.min(1, mid + surgeAmp * 0.12));
    const emHigh = Math.max(0, Math.min(1, high + surgeAmp * 0.10));

    gl.useProgram(prog);
    gl.uniform2f(uni.iResolution, canvas.width, canvas.height);
    gl.uniform1f(uni.iTime, secs);
    gl.uniform1f(uni.uLow,  emLow);
    gl.uniform1f(uni.uMid,  emMid);
    gl.uniform1f(uni.uHigh, emHigh);
    gl.uniform1f(uni.uResolved, intro);
    gl.uniform1f(uni.uDock, dockPos);
    // Docked, the form spreads wider so it spans the floor of the viewport.
    gl.uniform1f(uni.uScale, waveScale);

    stepFlash(now);
    gl.uniform3f(uni.uPal0, palCur[0][0], palCur[0][1], palCur[0][2]);
    gl.uniform3f(uni.uPal1, palCur[1][0], palCur[1][1], palCur[1][2]);
    gl.uniform3f(uni.uPal2, palCur[2][0], palCur[2][1], palCur[2][2]);
    gl.uniform3f(uni.uPal3, palCur[3][0], palCur[3][1], palCur[3][2]);
    gl.uniform1f(uni.uFlash, emergeDur > 0 ? Math.max(flashAmt, emFlash) : flashAmt);
    gl.uniform1f(uni.uAmp, emergeDur > 0 ? ampScale * emAmp : ampScale);
    const targetLight = lightMode ? 1 : 0;
    lightMix += (targetLight - lightMix) * Math.min(1, 1 - Math.exp(-Math.max(0.008, dt) * 3.1));
    if (Math.abs(targetLight - lightMix) < 0.0015) lightMix = targetLight;
    gl.uniform1f(uni.uLight, lightMix);
    gl.uniform1f(uni.uSplit, splitMode ? 1 : 0);
    const targetIdle = emergeDur > 0 ? 0.35 : ((voiceActive || flexMode) ? 0 : (mediaOpen ? 0.55 : 1));
    idleMix += (targetIdle - idleMix) * 0.05;
    gl.uniform1f(uni.uIdle, idleMix);
    gl.uniform1f(uni.uFlex, flexMix);
    gl.uniform1f(uni.uEmerge, emSingularity);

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
    canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); ok = false; });
    canvas.addEventListener("webglcontextrestored", () => { ok = init(); resize(); });
    resize();
    window.addEventListener("resize", resize);
    window.addEventListener("orientationchange", () => setTimeout(resize, 220));
    start = performance.now();
    requestAnimationFrame(frame);
  }

  return {
    start: boot, resize, ignite, hero, recentre, emerge, setPalette,
    setLight: (on, instant = false) => {
      lightMode = !!on;
      if (instant) lightMix = lightMode ? 1 : 0;
    },
    setSplit: (on) => { splitMode = !!on; },
    setFlex: (on) => { flexMode = !!on; },
    render: (now) => { try { paint(now || performance.now()); } catch (e) { console.error("[viz]", e); } },
    probe: () => ({ W, H, webgl: ok, intro, morph, stage: state.stage,
                    low, mid, high, flash: flashAmt, amp: ampScale,
                    flashing, light: lightMode, split: splitMode, flex: flexMode, idle: idleMix, palette: palCur })
  };
})();

function ignite() { Viz.ignite(); }
