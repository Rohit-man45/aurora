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
    const list = await (await fetch(API + "/api/connectors")).json();
    const web = list.find((c) => c.id === "web");
    state.webOn = !!(web && web.enabled);
    state.webEngine = (web && web.engine) || "";
  } catch (_) { /* leave it off */ }
  paintConnectors();
}

async function setConnector(id, on) {
  try {
    const res = await fetch(API + "/api/connectors/" + id, {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: on }),
    });
    if (!res.ok) throw new Error(String(res.status));
    state.webOn = (await res.json()).enabled;
  } catch (_) { toast("Could not change that just now.", 2200); return; }
  paintConnectors();
  toast(state.webOn ? "Web search is on: every question will be searched"
                    : "Web search is off", 2200);
}

$("webChip").addEventListener("click", () => setConnector("web", false));
