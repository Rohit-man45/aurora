"use strict";

// Aurora Startup Choreography, Split-Theme Glassmorphic Auth & New User Onboarding.

const AuthFlow = (() => {
  const el = (id) => document.getElementById(id);
  let introFinished = false;
  let introSkipped = false;
  let booted = false;

  // ── 1. Flagship Startup Choreography backed by Real Readiness Milestones ─
  function runIntro(progressRef) {
    const curtain = el("introCurtain");
    introSkipped = false;
    if (!curtain) { introFinished = true; return Promise.resolve(); }
    const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced) {
      curtain.classList.add("curtain-out");
      setTimeout(() => { curtain.hidden = true; }, 240);
      introFinished = true;
      introSkipped = true;
      return Promise.resolve();
    }

    document.body.classList.add("intro-running");
    document.documentElement.setAttribute("data-theme", "dark");
    if (typeof Viz !== "undefined") {
      if (Viz.setLight) Viz.setLight(false);
      if (Viz.setSplit) Viz.setSplit(false);
      if (Viz.setFlex) Viz.setFlex(true);
    }
    const pctEl = el("introPct");
    const start = performance.now();
    const MIN_MS = 1650;
    let shownPct = 0;

    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        introFinished = true;
        curtain.classList.add("curtain-split");
        setTimeout(() => {
          curtain.hidden = true;
          resolve();
        }, 820);
      };

      const skipBtn = el("introSkip");
      if (skipBtn) {
        setTimeout(() => { if (!done) skipBtn.classList.add("visible"); }, 320);
        skipBtn.addEventListener("click", () => { introSkipped = true; finish(); }, { once: true });
      }
      const onKey = (e) => {
        if (e.key === "Escape" && !done) { introSkipped = true; document.removeEventListener("keydown", onKey); finish(); }
      };
      document.addEventListener("keydown", onKey);

      const tick = (now) => {
        if (done || introSkipped) return;
        const elapsed = now - start;
        const p = Math.min(1, elapsed / MIN_MS);
        const realDone = !!(progressRef && progressRef.done);
        const rawTarget = progressRef ? Math.max(0, Math.min(100, progressRef.pct)) : (p * 100);
        // Never race past 96% until real backend/shader preloading finishes.
        const cappedTarget = realDone ? 100 : Math.min(96, rawTarget);
        shownPct += (cappedTarget - shownPct) * (realDone ? 0.22 : 0.14);
        if (realDone && elapsed >= MIN_MS && shownPct >= 99.2) shownPct = 100;
        if (pctEl) pctEl.textContent = String(Math.round(shownPct)).padStart(2, "0") + "%";

        if (p >= 0.06) curtain.classList.add("beat-cols");
        if (p >= 0.52) curtain.classList.add("beat-cols-out");
        if (p >= 0.64) curtain.classList.add("beat-whole");
        if (realDone && elapsed >= MIN_MS && shownPct >= 99.8) {
          if (pctEl) pctEl.textContent = "100%";
          document.removeEventListener("keydown", onKey);
          finish();
          return;
        }
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    });
  }

  // ── 2. Complete Honest Multi-Option Auth (OTP Code, Password, Google, Apple)
  let authMethod = "code";   // "code" | "password"
  let pwAction = "login";    // "login" | "register"
  let authStep = "email";    // "email" | "code"
  let pendingTarget = "";
  let pendingKind = "email";
  let resendTimer = 0;
  let hasServerUsers = false;
  let authCaps = { google: false, apple: false, sms: false, smtp: false };

  function isLocalOrigin() {
    const h = (window.location && window.location.hostname) || "";
    return !h || h === "localhost" || h === "127.0.0.1" || h === "::1";
  }

  function canDeliverCode() {
    return !!(authCaps.smtp || authCaps.sms || isLocalOrigin());
  }

  function clearAuthFeedback() {
    const err = el("authError");
    if (err) { err.hidden = true; err.textContent = ""; }
    const sc = el("authSetupCard");
    if (sc) sc.hidden = true;
  }

  function showAuthError(msg, opts = {}) {
    const sc = el("authSetupCard");
    if (sc) sc.hidden = true;
    const err = el("authError");
    if (!err) return;
    err.textContent = "";
    const span = document.createElement("span");
    span.textContent = msg;
    err.appendChild(span);
    if (opts.offerRegister || opts.offerLogin) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "auth-err-action press";
      btn.textContent = opts.offerRegister ? "Switch to Create account →" : "Switch to Sign in →";
      btn.addEventListener("click", () => {
        authMethod = "password";
        pwAction = opts.offerRegister ? "register" : "login";
        paintAuthView();
      });
      err.appendChild(btn);
    }
    err.hidden = false;
  }

  function applyAuthCaps(me) {
    if (!me) return;
    hasServerUsers = !!me.has_users;
    authCaps = {
      google: !!me.google_oauth_configured,
      apple: !!me.apple_oauth_configured,
      sms: !!me.sms_configured,
      smtp: !!me.smtp_configured,
    };
    const gBtn = el("authGoogleBtn");
    const aBtn = el("authAppleBtn");
    const gTag = el("authGoogleStatus");
    const aTag = el("authAppleStatus");
    const wrap = el("authOAuthWrap");
    if (wrap) wrap.hidden = false;
    if (gBtn) { gBtn.hidden = false; gBtn.classList.toggle("is-setup", !authCaps.google); }
    if (aBtn) { aBtn.hidden = false; aBtn.classList.toggle("is-setup", !authCaps.apple); }
    if (gTag) gTag.hidden = authCaps.google;
    if (aTag) aTag.hidden = authCaps.apple;

    const status = el("authDeliveryStatus");
    if (status) {
      if (authCaps.smtp && authCaps.sms) {
        status.textContent = "Verification codes send directly to your inbox or mobile.";
      } else if (authCaps.smtp) {
        status.textContent = isLocalOrigin()
          ? "Email codes send to your inbox · Local/mobile codes save to otp_codes.txt (30s)."
          : "Email codes send directly to your inbox.";
      } else if (isLocalOrigin()) {
        status.textContent = "Local mode: codes save to otp_codes.txt and auto-delete after 30s.";
      } else {
        status.textContent = "Email/SMS codes aren't enabled on this server — use the Password tab instead.";
      }
    }
  }

  function paintAuthView(delivery = "", provider = "") {
    const ov = el("authOverlay");
    if (ov) { ov.dataset.mode = authMethod; ov.dataset.step = authStep; }

    const seg = el("authModeSeg");
    const tabC = el("authTabCode");
    const tabP = el("authTabPassword");
    const showSeg = !(authMethod === "code" && authStep === "code");
    if (seg) seg.hidden = !showSeg;
    if (tabC) { tabC.classList.toggle("on", authMethod === "code"); tabC.setAttribute("aria-selected", String(authMethod === "code")); }
    if (tabP) { tabP.classList.toggle("on", authMethod === "password"); tabP.setAttribute("aria-selected", String(authMethod === "password")); }

    const fEmail = el("authEmailForm");
    const fCode = el("authCodeForm");
    const fPw = el("authPasswordForm");
    const wrap = el("authOAuthWrap");
    if (fEmail) fEmail.hidden = !(authMethod === "code" && authStep === "email");
    if (fCode) fCode.hidden = !(authMethod === "code" && authStep === "code");
    if (fPw) fPw.hidden = authMethod !== "password";
    if (wrap) wrap.hidden = !showSeg;

    const heading = el("authHeading");
    const sub = el("authFormSub");
    const note = el("authDeliveryNote");

    if (authMethod === "code" && authStep === "code") {
      if (heading) heading.textContent = pendingKind === "phone" ? "Check your phone" : "Check your email";
      if (sub) {
        sub.textContent = provider
          ? ("Verified with " + provider.charAt(0).toUpperCase() + provider.slice(1) + ". Enter your 6-digit security code.")
          : "Enter the 6-digit verification code to continue.";
      }
      const tgt = el("authCodeTarget");
      if (tgt) tgt.textContent = pendingTarget;
      if (note) {
        note.hidden = false;
        if (delivery === "smtp") note.textContent = "Verification code sent to your inbox (expires in 10m).";
        else if (delivery === "sms") note.textContent = "Verification code sent via SMS (expires in 10m).";
        else note.textContent = "Local code saved to otp_codes.txt — auto-deletes after 30s.";
      }
      setTimeout(() => { const c = el("authCodeInput"); if (c) { c.value = ""; c.focus(); } }, 60);
    } else if (authMethod === "password") {
      const isReg = pwAction === "register";
      if (heading) heading.textContent = isReg ? "Create your account" : "Welcome back";
      if (sub) sub.textContent = isReg ? "Set a password protected with scrypt." : "Sign in with your email and password.";
      if (note) { note.hidden = true; note.textContent = ""; }
      const titleEl = el("authPwModeTitle");
      const togBtn = el("authPwToggleAction");
      const nameField = el("authNameField");
      const pwHint = el("authPwHint");
      const pwIn = el("authPwInput");
      const pwSub = el("authPwSubmit");
      if (titleEl) titleEl.textContent = isReg ? "New account" : "Existing account";
      if (togBtn) togBtn.textContent = isReg ? "Sign in instead" : "Create account";
      if (nameField) nameField.hidden = !isReg;
      if (pwHint) pwHint.hidden = !isReg;
      if (pwIn) {
        pwIn.autocomplete = isReg ? "new-password" : "current-password";
        pwIn.placeholder = isReg ? "Create password (min 8 chars)" : "Enter your password";
      }
      if (pwSub) pwSub.textContent = isReg ? "Create account" : "Sign in";
      setTimeout(() => {
        const tgt = el(isReg ? "authName" : "authPwEmail");
        if (tgt) tgt.focus();
      }, 60);
    } else {
      if (heading) heading.textContent = "Welcome to Aurora";
      if (sub) sub.textContent = "Sign in or create an account to continue.";
      if (note) { note.hidden = true; note.textContent = ""; }
      setTimeout(() => { const em = el("authEmail"); if (em) em.focus(); }, 60);
    }
    clearAuthFeedback();
  }

  function setAuthStep(step, delivery = "", provider = "") {
    authMethod = "code";
    authStep = step === "code" ? "code" : "email";
    paintAuthView(delivery, provider);
  }

  function showAuthGate(hasUsers) {
    if (typeof hasUsers === "boolean") hasServerUsers = hasUsers;
    document.body.classList.add("auth-gate");
    document.body.classList.remove("onboarding-open");
    document.documentElement.setAttribute("data-theme", "dark");
    if (typeof Viz !== "undefined") {
      if (Viz.setLight) Viz.setLight(false);
      if (Viz.setSplit) Viz.setSplit(false);
      if (Viz.setFlex) Viz.setFlex(true);
    }
    const ov = el("authOverlay");
    if (ov) {
      ov.classList.remove("auth-leaving");
      ov.classList.add("auth-entering");
      ov.hidden = false;
      requestAnimationFrame(() => requestAnimationFrame(() => ov.classList.remove("auth-entering")));
    }
    const onb = el("onboardOverlay");
    if (onb) onb.hidden = true;
    authStep = "email";
    authMethod = canDeliverCode() ? "code" : "password";
    pwAction = hasServerUsers ? "login" : "register";
    paintAuthView();
  }

  function hideAuthGate(opts = {}) {
    const keepVizDark = !!opts.keepVizDark;
    const ov = el("authOverlay");
    if (ov && !ov.hidden) {
      ov.classList.add("auth-leaving");
      setTimeout(() => {
        ov.hidden = true;
        ov.classList.remove("auth-leaving");
      }, 680);
    } else if (ov) {
      ov.hidden = true;
      ov.classList.remove("auth-leaving");
    }
    document.body.classList.remove("auth-gate");
    if (!keepVizDark && typeof Viz !== "undefined") {
      if (Viz.setSplit) Viz.setSplit(false);
      if (Viz.setFlex) Viz.setFlex(false);
    }
    if (!keepVizDark && typeof applyPrefs === "function") applyPrefs();
  }

  function startResendCooldown() {
    const btn = el("authResendBtn");
    if (!btn) return;
    clearInterval(resendTimer);
    let secs = 20;
    btn.disabled = true;
    btn.textContent = "Resend in " + secs + "s";
    resendTimer = setInterval(() => {
      secs--;
      if (secs <= 0) {
        clearInterval(resendTimer);
        btn.disabled = false;
        btn.textContent = "Resend code";
      } else {
        btn.textContent = "Resend in " + secs + "s";
      }
    }, 1000);
  }

  function looksLikeTarget(raw) {
    if (!raw) return false;
    if (raw.includes("@")) return raw.includes(".");
    return raw.replace(/[^0-9]/g, "").length >= 8;
  }

  async function completeLoginPayload(data) {
    clearInterval(resendTimer);
    const firstSetup = !data.user.onboarded;
    if (typeof resetWorkspaceForAccount === "function") resetWorkspaceForAccount();
    setAuthSession(data);
    document.documentElement.setAttribute("data-theme", "dark");
    hideAuthGate({ keepVizDark: true });
    if (typeof Viz !== "undefined" && Viz.setFlex) Viz.setFlex(false);
    const warmWorkspace = (!firstSetup && typeof preloadWorkspace === "function")
      ? preloadWorkspace()
      : Promise.resolve();
    await Promise.all([runSignupEmergence(data.user), warmWorkspace]);
    if (firstSetup) {
      showOnboarding(data.user);
    } else {
      enterWorkspace(data.user);
    }
  }

  async function requestVerificationCode(identifier, btn) {
    clearAuthFeedback();
    if (!looksLikeTarget(identifier)) {
      showAuthError("Enter a valid email address or mobile number (+country code).");
      return false;
    }
    if (btn) { btn.disabled = true; btn.dataset.idle = btn.textContent; btn.textContent = "Sending…"; }
    try {
      const res = await fetch(API + "/api/auth/request-code", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ identifier }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showAuthError(data.detail || "Could not send verification code.");
        return false;
      }
      pendingTarget = data.identifier || data.email || data.phone || identifier;
      pendingKind = data.kind || (pendingTarget.includes("@") ? "email" : "phone");
      setAuthStep("code", data.delivery || "");
      startResendCooldown();
      return true;
    } catch (_) {
      showAuthError("Could not reach Aurora right now.");
      return false;
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = btn.dataset.idle || "Send verification code"; }
    }
  }

  function openOAuthSetupGuide(provider) {
    const err = el("authError");
    if (err) err.hidden = true;
    const card = el("authSetupCard");
    const title = el("authSetupTitle");
    const body = el("authSetupBody");
    const copyRow = el("authSetupCopyRow");
    const uriEl = el("authSetupUri");
    if (!card || !title || !body) return;
    const origin = window.location.origin || "http://127.0.0.1:8000";
    if (provider === "google") {
      title.textContent = "Google Sign-In Setup";
      body.textContent = "Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to .env, and add this Redirect URI in Google Cloud Console:";
      if (uriEl) uriEl.textContent = origin + "/api/auth/oauth/google/callback";
      if (copyRow) copyRow.hidden = false;
    } else {
      title.textContent = "Apple Sign-In Setup";
      body.textContent = "Requires an Apple Developer Service ID over HTTPS with APPLE_CLIENT_ID, APPLE_TEAM_ID, APPLE_KEY_ID, and APPLE_PRIVATE_KEY in .env.";
      if (uriEl) uriEl.textContent = origin + "/api/auth/oauth/apple/callback";
      if (copyRow) copyRow.hidden = false;
    }
    card.hidden = false;
  }

  async function startOAuthLogin(provider, btn) {
    clearAuthFeedback();
    if (btn) btn.disabled = true;
    try {
      const res = await fetch(API + "/api/auth/oauth/" + encodeURIComponent(provider) + "/start");
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.auth_url) {
        openOAuthSetupGuide(provider);
        return;
      }
      window.location.assign(data.auth_url);
    } catch (_) {
      showAuthError("Could not reach Aurora right now.");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function wireAuth() {
    const tabC = el("authTabCode");
    const tabP = el("authTabPassword");
    if (tabC) {
      tabC.addEventListener("click", () => {
        const emIn = el("authEmail");
        const pwEm = el("authPwEmail");
        if (emIn && !emIn.value.trim() && pwEm && pwEm.value.trim()) emIn.value = pwEm.value.trim();
        authMethod = "code"; authStep = "email"; paintAuthView();
      });
    }
    if (tabP) {
      tabP.addEventListener("click", () => {
        const emIn = el("authEmail");
        const pwEm = el("authPwEmail");
        if (pwEm && !pwEm.value.trim() && emIn && emIn.value.includes("@")) pwEm.value = emIn.value.trim();
        authMethod = "password"; paintAuthView();
      });
    }

    const togPw = el("authPwToggleAction");
    if (togPw) {
      togPw.addEventListener("click", () => {
        pwAction = pwAction === "login" ? "register" : "login";
        paintAuthView();
      });
    }

    const eyeBtn = el("authPwEye");
    const pwInput = el("authPwInput");
    if (eyeBtn && pwInput) {
      eyeBtn.addEventListener("click", () => {
        const show = pwInput.type === "password";
        pwInput.type = show ? "text" : "password";
        eyeBtn.setAttribute("aria-pressed", String(show));
        eyeBtn.setAttribute("aria-label", show ? "Hide password" : "Show password");
      });
    }

    const fEmail = el("authEmailForm");
    if (fEmail) {
      fEmail.addEventListener("submit", async (e) => {
        e.preventDefault();
        const identifier = ((el("authEmail") && el("authEmail").value) || "").trim();
        await requestVerificationCode(identifier, el("authEmailSubmit"));
      });
    }

    const fPw = el("authPasswordForm");
    if (fPw) {
      fPw.addEventListener("submit", async (e) => {
        e.preventDefault();
        clearAuthFeedback();
        const email = ((el("authPwEmail") && el("authPwEmail").value) || "").trim();
        const password = (pwInput && pwInput.value) || "";
        const name = ((el("authName") && el("authName").value) || "").trim();
        const btn = el("authPwSubmit");
        if (!email || !email.includes("@")) {
          showAuthError("Enter a valid email address.");
          return;
        }
        if (password.length < 8 && pwAction === "register") {
          showAuthError("Password must be at least 8 characters.");
          return;
        }
        if (!password) {
          showAuthError("Enter your password.");
          return;
        }
        if (btn) { btn.disabled = true; btn.dataset.idle = btn.textContent; btn.textContent = pwAction === "register" ? "Creating…" : "Signing in…"; }
        try {
          const endpoint = pwAction === "register" ? "/api/auth/register" : "/api/auth/login";
          const payload = pwAction === "register" ? { email, password, name } : { email, password };
          const res = await fetch(API + endpoint, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            const msg = data.detail || "Authentication failed.";
            if (pwAction === "login" && res.status === 401) {
              showAuthError(msg, { offerRegister: true });
            } else if (pwAction === "register" && res.status === 409) {
              showAuthError(msg, { offerLogin: true });
            } else {
              showAuthError(msg);
            }
            return;
          }
          await completeLoginPayload(data);
        } catch (_) {
          showAuthError("Could not reach Aurora right now.");
        } finally {
          if (btn) { btn.disabled = false; btn.textContent = btn.dataset.idle || (pwAction === "register" ? "Create account" : "Sign in"); }
        }
      });
    }

    const gBtn = el("authGoogleBtn");
    if (gBtn) gBtn.addEventListener("click", () => startOAuthLogin("google", gBtn));
    const aBtn = el("authAppleBtn");
    if (aBtn) aBtn.addEventListener("click", () => startOAuthLogin("apple", aBtn));

    const setupClose = el("authSetupClose");
    if (setupClose) setupClose.addEventListener("click", () => { const sc = el("authSetupCard"); if (sc) sc.hidden = true; });
    const setupCopy = el("authSetupCopyBtn");
    if (setupCopy) {
      setupCopy.addEventListener("click", async () => {
        const uri = (el("authSetupUri") && el("authSetupUri").textContent) || "";
        try { await navigator.clipboard.writeText(uri); setupCopy.textContent = "Copied!"; setTimeout(() => { setupCopy.textContent = "Copy URL"; }, 1800); } catch (_) {}
      });
    }

    const changeBtn = el("authChangeEmail");
    if (changeBtn) {
      changeBtn.addEventListener("click", () => {
        clearInterval(resendTimer);
        const r = el("authResendBtn");
        if (r) { r.disabled = false; r.textContent = "Resend code"; }
        setAuthStep("email");
      });
    }

    const resendBtn = el("authResendBtn");
    if (resendBtn) {
      resendBtn.addEventListener("click", async () => {
        if (!pendingTarget) return;
        await requestVerificationCode(pendingTarget, resendBtn);
      });
    }

    const codeInput = el("authCodeInput");
    if (codeInput) {
      codeInput.addEventListener("input", () => {
        codeInput.value = codeInput.value.replace(/[^0-9]/g, "").slice(0, 6);
      });
    }

    const fCode = el("authCodeForm");
    if (fCode) {
      fCode.addEventListener("submit", async (e) => {
        e.preventDefault();
        clearAuthFeedback();
        const btn = el("authCodeSubmit");
        const code = ((codeInput && codeInput.value) || "").replace(/[^0-9]/g, "");
        if (code.length !== 6) {
          showAuthError("Enter the 6-digit verification code.");
          if (codeInput) codeInput.focus();
          return;
        }
        if (btn) { btn.disabled = true; btn.dataset.idle = btn.textContent; btn.textContent = "Verifying…"; }
        try {
          const res = await fetch(API + "/api/auth/verify-code", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ identifier: pendingTarget, code }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            showAuthError(data.detail || "Invalid verification code.");
            if (codeInput) codeInput.select();
            return;
          }
          await completeLoginPayload(data);
        } catch (_) {
          showAuthError("Could not reach Aurora right now.");
        } finally {
          if (btn) { btn.disabled = false; btn.textContent = btn.dataset.idle || "Verify & Enter"; }
        }
      });
    }
  }

  // ── 3. Fast 2-Step Onboarding (Name & Focus → Theme & Pace) ─────────────
  let onbStep = 1;
  let onbState = { name: "", focus: "Everyday companion", theme: "dark", effort: "fast" };

  function paintOnbStep() {
    const card = el("onboardOverlay");
    if (!card) return;
    document.querySelectorAll(".onb-step").forEach((s) => {
      s.hidden = Number(s.dataset.step) !== onbStep;
    });
    document.querySelectorAll(".onb-dot").forEach((d) => {
      const n = Number(d.dataset.step);
      d.classList.toggle("on", n === onbStep);
      d.classList.toggle("done", n < onbStep);
    });
    const back = el("onbBack");
    const next = el("onbNext");
    if (back) back.hidden = onbStep <= 1;
    if (next) next.textContent = onbStep >= 2 ? "Enter Aurora" : "Continue";
    const lbl = el("onbStepLabel");
    if (lbl) lbl.textContent = "Step " + onbStep + " of 2";
  }

  function showOnboarding(user) {
    document.body.classList.add("onboarding-open");
    document.body.classList.remove("auth-gate");
    if (typeof Viz !== "undefined") {
      if (Viz.setSplit) Viz.setSplit(false);
      if (Viz.setFlex) Viz.setFlex(false);
    }
    const ov = el("onboardOverlay");
    if (ov) ov.hidden = false;

    const savedTheme = (user && user.preferences && user.preferences.theme) || "dark";
    if (typeof prefs !== "undefined") {
      prefs.theme = savedTheme;
      savePrefs();
      applyPrefs();
    }

    onbStep = 1;
    onbState = {
      name: (user && user.name) || "",
      focus: (user && user.focus) || "Everyday companion",
      theme: savedTheme,
      effort: (user && user.preferences && user.preferences.effort) || prefs.effort || "fast",
    };

    const nameIn = el("onbName");
    const greetPreview = el("onbGreetPreview");
    if (nameIn) {
      nameIn.value = onbState.name;
      const syncPreview = () => {
        onbState.name = nameIn.value.trim();
        if (greetPreview) {
          greetPreview.textContent = onbState.name
            ? ("“Good to meet you, " + onbState.name + ". I'll remember that.”")
            : "“What should I call you?”";
        }
      };
      nameIn.oninput = syncPreview;
      syncPreview();
    }

    document.querySelectorAll("#onbFocusChips button").forEach((b) => {
      b.classList.toggle("on", b.dataset.focus === onbState.focus);
      b.onclick = () => {
        onbState.focus = b.dataset.focus;
        document.querySelectorAll("#onbFocusChips button").forEach((x) => x.classList.toggle("on", x === b));
      };
    });
    document.querySelectorAll("#onbThemeChips button").forEach((b) => {
      b.classList.toggle("on", b.dataset.theme === onbState.theme);
      b.onclick = () => {
        onbState.theme = b.dataset.theme;
        prefs.theme = onbState.theme; savePrefs(); applyPrefs();
        document.querySelectorAll("#onbThemeChips button").forEach((x) => x.classList.toggle("on", x === b));
      };
    });
    document.querySelectorAll("#onbEffortChips button").forEach((b) => {
      b.classList.toggle("on", b.dataset.effort === onbState.effort);
      b.onclick = () => {
        onbState.effort = b.dataset.effort;
        if (typeof setEffort === "function") setEffort(onbState.effort, true);
        document.querySelectorAll("#onbEffortChips button").forEach((x) => x.classList.toggle("on", x === b));
      };
    });

    paintOnbStep();
  }

  async function finishOnboarding() {
    const err = el("onbError");
    const nextBtn = el("onbNext");
    if (err) { err.hidden = true; err.textContent = ""; }
    const name = (el("onbName") && el("onbName").value || "").trim();
    if (!name) {
      onbStep = 1; paintOnbStep();
      if (err) { err.textContent = "Enter a name so Aurora can address you."; err.hidden = false; }
      return;
    }
    if (nextBtn) { nextBtn.disabled = true; nextBtn.textContent = "Saving…"; }
    try {
      const res = await fetch(API + "/api/auth/onboarding", {
        method: "POST",
        headers: csrfHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          name,
          focus: onbState.focus,
          theme: onbState.theme,
          effort: onbState.effort,
          tts: !!state.ttsEnabled,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (err) { err.textContent = data.detail || "Could not save onboarding."; err.hidden = false; }
        return;
      }
      setAuthSession(data);
      const ov = el("onboardOverlay");
      if (ov && !ov.hidden) {
        ov.classList.add("onb-leaving");
        await new Promise((r) => setTimeout(r, 560));
        ov.hidden = true;
        ov.classList.remove("onb-leaving");
      } else if (ov) {
        ov.hidden = true;
      }
      document.body.classList.remove("onboarding-open");
      enterWorkspace(data.user);
      toast("Welcome, " + name + ". Aurora is ready.", 2800);
    } catch (_) {
      if (err) { err.textContent = "Could not reach Aurora right now."; err.hidden = false; }
    } finally {
      if (nextBtn) { nextBtn.disabled = false; paintOnbStep(); }
    }
  }

  function resolveUserThemeIsLight(user) {
    const raw = (user && user.preferences && user.preferences.theme) || prefs.theme || "dark";
    if (raw === "light") return true;
    if (raw === "system" && window.matchMedia) {
      return !window.matchMedia("(prefers-color-scheme: dark)").matches;
    }
    return false;
  }

  function runSignupEmergence(user) {
    const layer = el("signupEmergence");
    const greet = el("emergeGreet");
    const reduced = (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)
      || document.documentElement.classList.contains("reduce-motion");
    const targetLight = resolveUserThemeIsLight(user);
    document.body.classList.add("emerging-aurora");
    if (typeof Viz !== "undefined" && Viz.emerge) Viz.emerge(reduced ? 240 : 3000);
    if (greet) {
      const who = (user && user.name) ? user.name.trim() : "";
      greet.textContent = (user && user.onboarded && who)
        ? ("Welcome back, " + who)
        : (who ? ("Welcome, " + who) : "Welcome to Aurora");
    }
    if (!layer || reduced) {
      if (targetLight) {
        document.documentElement.setAttribute("data-theme", "light");
        if (typeof Viz !== "undefined" && Viz.setLight) Viz.setLight(true, !!reduced);
      }
      return new Promise((resolve) => {
        setTimeout(() => {
          document.body.classList.remove("emerging-aurora");
          resolve();
        }, reduced ? 240 : 3000);
      });
    }
    layer.classList.remove("phase-spot", "phase-fade", "emerge-dawn");
    layer.hidden = false;
    return new Promise((resolve) => {
      requestAnimationFrame(() => {
        layer.classList.add("phase-spot");
      });
      // For Light-mode accounts, dawn gracefully from obsidian pearl into porcelain silk in Act III
      if (targetLight) {
        setTimeout(() => {
          if (introSkipped) return;
          document.documentElement.setAttribute("data-theme", "light");
          layer.classList.add("emerge-dawn");
          if (typeof Viz !== "undefined" && Viz.setLight) Viz.setLight(true);
        }, 1280);
      }
      setTimeout(() => layer.classList.add("phase-fade"), 2380);
      setTimeout(() => {
        layer.hidden = true;
        layer.classList.remove("phase-spot", "phase-fade", "emerge-dawn");
        document.body.classList.remove("emerging-aurora");
        resolve();
      }, 3150);
    });
  }

  function wireOnboarding() {
    const back = el("onbBack");
    const next = el("onbNext");
    const nameIn = el("onbName");
    if (nameIn && next) {
      nameIn.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); next.click(); }
      });
    }
    if (back) back.addEventListener("click", () => { if (onbStep > 1) { onbStep--; paintOnbStep(); } });
    if (next) next.addEventListener("click", () => {
      if (onbStep === 1) {
        const n = (el("onbName") && el("onbName").value || "").trim();
        const err = el("onbError");
        if (!n) { if (err) { err.textContent = "Tell Aurora what to call you first."; err.hidden = false; } return; }
        if (err) err.hidden = true;
      }
      if (onbStep < 2) { onbStep++; paintOnbStep(); }
      else finishOnboarding();
    });
  }

  function applyUserPrefs(user) {
    if (!user) return;
    const up = user.preferences || {};
    const targetTheme = up.theme || "dark";
    let changed = false;
    if (targetTheme !== prefs.theme) {
      prefs.theme = targetTheme;
      changed = true;
    }
    if (up.effort && up.effort !== prefs.effort) {
      prefs.effort = up.effort;
      changed = true;
    }
    if (changed) savePrefs();
    applyPrefs();
  }

  function enterWorkspace(user) {
    document.body.classList.remove("auth-gate", "onboarding-open");
    if (typeof Viz !== "undefined") {
      if (Viz.setSplit) Viz.setSplit(false);
      if (Viz.setFlex) Viz.setFlex(false);
    }
    applyUserPrefs(user);
    if (typeof paintGreeting === "function") paintGreeting();
    booted = true;
    if (typeof loadEverything === "function") loadEverything();
    if (typeof buildSettings === "function" && settingsOpen) buildSettings();
  }

  async function signOut() {
    try {
      await fetch(API + "/api/auth/logout", {
        method: "POST",
        headers: csrfHeaders(),
      });
    } catch (_) {}
    if (typeof resetWorkspaceForAccount === "function") resetWorkspaceForAccount();
    state.user = null;
    state.activeUserId = null;
    state.csrfToken = "";
    state.mediaConnectors = {};
    if (typeof closeSettings === "function") closeSettings();
    if (typeof renderAccountBadge === "function") renderAccountBadge();
    let nextHasUsers = true;
    try {
      const me = await fetch(API + "/api/auth/me").then((r) => r.json());
      applyAuthCaps(me);
      nextHasUsers = !!(me && me.has_users);
    } catch (_) {}
    showAuthGate(nextHasUsers);
    toast("Signed out securely.", 1800);
  }

  async function boot() {
    wireAuth();
    wireOnboarding();
    const qs = new URLSearchParams(window.location.search || "");
    const oauthVerify = (qs.get("auth_verify") || "").trim();
    const oauthProvider = (qs.get("auth_provider") || "").trim();
    const oauthDelivery = (qs.get("auth_delivery") || "").trim();
    const oauthError = (qs.get("auth_error") || "").trim();
    if (oauthVerify || oauthError) {
      try {
        window.history.replaceState({}, document.title, window.location.pathname || "/");
      } catch (_) {}
    }

    // Real parallel preloading behind the curtain: WebGL/fonts -> auth -> health -> workspace caches.
    const progressRef = { pct: 6, done: false };
    const fontsAndGpu = Promise.all([
      (document.fonts && document.fonts.ready) ? document.fonts.ready.catch(() => {}) : Promise.resolve(),
      new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))),
    ]).then(() => { progressRef.pct = Math.max(progressRef.pct, 20); });

    const authPromise = fetch(API + "/api/auth/me")
      .then((r) => r.json())
      .catch(() => ({ authenticated: false, has_users: false }))
      .then((m) => { progressRef.pct += 22; return m; });

    const healthPromise = fetch(API + "/api/health")
      .then((r) => r.json())
      .catch(() => ({}))
      .then((h) => {
        if (typeof applyHealthPayload === "function") applyHealthPayload(h);
        progressRef.pct += 18;
        return h;
      });

    const preloadChain = Promise.all([fontsAndGpu, authPromise, healthPromise]).then(async ([_, me, health]) => {
      if (!health.locked && me && me.authenticated && me.user) {
        setAuthSession(me);
        if (typeof preloadWorkspace === "function") {
          const base = progressRef.pct;
          await preloadWorkspace((done, total) => {
            progressRef.pct = Math.max(progressRef.pct, base + (40 * done) / Math.max(1, total));
          });
        }
      }
      progressRef.pct = 100;
      progressRef.done = true;
      return [me, health];
    });

    await runIntro(progressRef);
    const [me, health] = await preloadChain;
    if (health.locked) {
      document.body.classList.remove("intro-running");
      if (typeof showLock === "function") showLock();
      return;
    }
    if (me && me.authenticated && me.user) {
      setAuthSession(me);
      document.documentElement.setAttribute("data-theme", "dark");
      if (typeof Viz !== "undefined" && Viz.setFlex) Viz.setFlex(false);
      if (!introSkipped) {
        document.body.classList.add("emerging-aurora");
        document.body.classList.remove("intro-running");
        await runSignupEmergence(me.user);
      } else {
        document.body.classList.remove("intro-running");
      }
      if (!me.user.onboarded) {
        showOnboarding(me.user);
      } else {
        enterWorkspace(me.user);
      }
    } else {
      applyAuthCaps(me);
      showAuthGate(!!(me && me.has_users));
      document.body.classList.remove("intro-running");
      if (oauthVerify) {
        pendingTarget = oauthVerify;
        pendingKind = oauthVerify.includes("@") ? "email" : "phone";
        setAuthStep("code", oauthDelivery, oauthProvider);
        startResendCooldown();
      } else if (oauthError) {
        const err = el("authError");
        if (err) { err.textContent = oauthError; err.hidden = false; }
      }
    }
  }

  return { boot, showAuthGate, showOnboarding, enterWorkspace, signOut, isIntroDone: () => introFinished };
})();
