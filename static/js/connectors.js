"use strict";

// Connectors: outside services you switch on. For now, web search.

/* ═══════════════════════════════════════════════════════════════════════════
   Connectors. While web search is on, the server searches the web for every
   question and the answer cites what it found. The switch lives in the "+"
   menu and in Settings; a chip in the message box shows it is on.
   ═══════════════════════════════════════════════════════════════════════ */

state.webOn = false;
state.webEngine = "";

function paintConnectors() {
  const on = state.webOn;
  $("webState").textContent = on ? "On" : "Off";
  $("webToggle").setAttribute("aria-checked", String(on));
  $("webChip").hidden = !on;
}

async function loadConnectors() {
  try {
    const [list, acctData] = await Promise.all([
      fetch(API + "/api/connectors").then((r) => (r.ok ? r.json() : [])),
      fetch(API + "/api/accounts/connectors").then((r) => (r.ok ? r.json() : { connectors: [] })),
    ]);
    const web = (list || []).find((c) => c.id === "web");
    state.webOn = !!(web && web.enabled);
    state.webEngine = (web && web.engine) || "";
    const map = {};
    ((acctData && acctData.connectors) || []).forEach((c) => { map[c.provider] = c; });
    state.mediaConnectors = map;
  } catch (_) { /* leave off */ }
  paintConnectors();
  if (typeof Dock !== "undefined" && Dock.syncAccounts) Dock.syncAccounts();
  if (typeof settingsOpen !== "undefined" && settingsOpen && typeof buildSettings === "function") buildSettings();
}

async function setConnector(id, on) {
  try {
    const res = await fetch(API + "/api/connectors/" + id, {
      method: "PUT", headers: csrfHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ enabled: on }),
    });
    if (!res.ok) throw new Error(String(res.status));
    state.webOn = (await res.json()).enabled;
  } catch (_) { toast("Could not change that just now.", 2200); return; }
  paintConnectors();
  toast(state.webOn ? "Web search is on: every question will be searched"
                    : "Web search is off", 2200);
}

async function connectMediaAccount(provider, email) {
  const res = await fetch(API + "/api/accounts/connectors/" + encodeURIComponent(provider) + "/connect", {
    method: "POST",
    headers: csrfHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ email: (email || "").trim() }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    toast(data.detail || "Could not connect " + provider + ".", 2400);
    return null;
  }
  const map = {};
  (data.connectors || []).forEach((c) => { map[c.provider] = c; });
  state.mediaConnectors = map;
  if (typeof Dock !== "undefined" && Dock.syncAccounts) Dock.syncAccounts();
  if (typeof buildSettings === "function" && settingsOpen) buildSettings();
  const c = data.connector || map[provider];
  if (c) toast(c.name + " linked to " + c.account_email, 2200);
  return c;
}

async function disconnectMediaAccount(provider) {
  const res = await fetch(API + "/api/accounts/connectors/" + encodeURIComponent(provider) + "/disconnect", {
    method: "POST",
    headers: csrfHeaders(),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    toast(data.detail || "Could not disconnect.", 2200);
    return false;
  }
  const map = {};
  (data.connectors || []).forEach((c) => { map[c.provider] = c; });
  state.mediaConnectors = map;
  if (typeof Dock !== "undefined" && Dock.syncAccounts) Dock.syncAccounts();
  if (typeof buildSettings === "function" && settingsOpen) buildSettings();
  const label = (data.connector && data.connector.name) || provider;
  toast(label + " disconnected — standalone playback active.", 2400);
  return true;
}

async function startMediaOAuth(provider) {
  try {
    const res = await fetch(API + "/api/accounts/connectors/" + encodeURIComponent(provider) + "/oauth/start");
    const data = await res.json().catch(() => ({}));
    if (res.ok && data.mode === "redirect" && data.auth_url) {
      window.open(data.auth_url, "_blank", "noopener");
      return { redirected: true };
    }
    return data;
  } catch (_) {
    return { oauth_configured: false, mode: "link_prompt" };
  }
}

$("webChip").addEventListener("click", () => setConnector("web", false));
