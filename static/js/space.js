"use strict";

// Reminders & memory: reminders, follow-ups, library, standing advice, memories.

/* ═══════════════════════════════════════════════════════════════════════════
   Reminders & memory — one sheet for everything Aurora keeps for you
   ═══════════════════════════════════════════════════════════════════════ */
function openSpace(tab) {
  showSpaceTab(tab || "reminders");
  document.body.classList.add("space-open");
  $("space").setAttribute("aria-hidden", "false");
}
function closeSpace() {
  document.body.classList.remove("space-open");
  $("space").setAttribute("aria-hidden", "true");
}
function showSpaceTab(tab) {
  document.querySelectorAll(".space-tabs button").forEach((b) =>
    b.classList.toggle("on", b.dataset.tab === tab));
  document.querySelectorAll("#space .pane").forEach((p) =>
    p.classList.toggle("on", p.dataset.pane === tab));
  if (tab === "reminders") { loadReminders(false); loadGoals(false); }
  if (tab === "library") loadLibrary();
  if (tab === "advice") loadStanding();
  if (tab === "memory") { loadMemories(); loadRules(); }
}
document.querySelector(".space-tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-tab]");
  if (b) showSpaceTab(b.dataset.tab);
});
$("spaceClose").addEventListener("click", closeSpace);
$("spaceScrim").addEventListener("click", closeSpace);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeSpace(); });

/* The sidebar badge: reminders due plus check-ins waiting. */
const waiting = { due: 0, checkIns: 0 };
function paintSpaceBadge() {
  const n = waiting.due + waiting.checkIns;
  $("spaceBadge").hidden = !n;
  $("spaceBadge").textContent = String(n);
}

/* What Aurora remembers, with a way to make her forget each thing. */
async function loadMemories() {
  const host = $("memList");
  let data;
  try {
    data = await (await fetch(API + "/api/memory?expert=" + encodeURIComponent(state.expert))).json();
  } catch (_) { host.textContent = "Could not load memories."; return; }
  host.innerHTML = "";
  const live = (data.memories || []).filter((m) => m.active);
  if (!live.length) {
    host.innerHTML = '<p class="pane-empty" style="display:block">Nothing yet. Mention something ' +
      "lasting (a preference, your routine) and Aurora will remember it.</p>";
    return;
  }
  live.forEach((m) => {
    const row = document.createElement("div");
    row.className = "mem-row";
    const body = document.createElement("div");
    body.className = "mem-text";
    body.textContent = m.text;
    const meta = document.createElement("div");
    meta.className = "mem-meta";
    meta.textContent = Math.round((m.confidence || 0) * 100) + "% sure · recalled " + (m.uses || 0) + "×";
    body.appendChild(meta);
    const del = document.createElement("button");
    del.className = "mem-del press";
    del.setAttribute("aria-label", "Forget this");
    del.innerHTML = TRASH;
    del.addEventListener("click", async () => {
      try { await fetch(API + "/api/memory/" + m.id, { method: "DELETE", headers: csrfHeaders() }); } catch (_) {}
      loadMemories();
    });
    row.append(body, del);
    host.appendChild(row);
  });
}

/* ═══════════════════════════════════════════════════════════════════════════
   Standing advice — the ledger, and what has been withdrawn from it.
   An open item is something Aurora has committed you to and is still watching.
   A struck-through one is advice she has taken back, with the reason.
   ═══════════════════════════════════════════════════════════════════════ */
async function loadStanding() {
  const wrap = $("stdWrap"), host = $("stdList"), badge = $("stdCount");
  if (!wrap) return;
  let data;
  try { data = await (await fetch(API + "/api/standing")).json(); }
  catch (_) { return; }

  const items = (data.items || []).filter(
    (i) => i.status !== "completed").slice(0, 14);
  wrap.hidden = !items.length;
  badge.hidden = !data.open;
  badge.textContent = data.open + " WATCHED";
  host.innerHTML = "";

  items.forEach((it) => {
    const row = document.createElement("div");
    row.className = "std-row"
      + (it.status === "unsafe" ? " unsafe" : it.status === "obsolete" ? " obsolete" : "");
    const top = document.createElement("div");
    top.className = "std-top";
    const tag = document.createElement("span");
    tag.className = "std-tag";
    tag.textContent = it.status === "open" ? it.kind : it.status;
    const text = document.createElement("div");
    text.className = "std-text";
    text.textContent = it.statement;
    top.append(tag, text);
    if (it.status === "open") {
      const tick = document.createElement("button");
      tick.className = "std-tick press"; tick.innerHTML = "&#10003;";
      tick.title = "Done — stop watching this";
      tick.addEventListener("click", async (e) => {
        e.stopPropagation();
        try { await fetch(API + "/api/standing/" + it.id + "/close", { method: "POST", headers: csrfHeaders() }); }
        catch (_) {}
        loadStanding();
      });
      top.appendChild(tick);
    }
    row.appendChild(top);
    if (it.because) {
      const why = document.createElement("div");
      why.className = "std-why";
      why.textContent = "Withdrawn: " + it.because
        + (it.instead ? " → " + it.instead : "");
      row.appendChild(why);
    }
    host.appendChild(row);
  });
}

/* ═══════════════════════════════════════════════════════════════════════════
   Reminders. Parsed and stored server-side; this surfaces them, and raises
   the ones that have come due — which is the whole point of the feature:
   advice nobody follows up on is decoration.
   ═══════════════════════════════════════════════════════════════════════ */
let remRaised = new Set();
let remDueTimer = null;

async function loadReminders(announce) {
  const wrap = $("remWrap"), host = $("remList"), badge = $("remDue");
  if (!wrap) return;
  let data;
  try {
    data = await (await fetch(API + "/api/reminders")).json();
  } catch (_) { return; }

  const items = data.reminders || [];
  wrap.hidden = !items.length;
  badge.hidden = !data.due_count;
  badge.textContent = data.due_count + " DUE";
  waiting.due = data.due_count || 0;
  paintSpaceBadge();
  host.innerHTML = "";
  const due = new Set(data.due || []);

  if (remDueTimer) { clearTimeout(remDueTimer); remDueTimer = null; }
  let soonestMs = Infinity;
  const nowMs = Date.now();

  items.forEach((r) => {
    if (!due.has(r.id) && r.due_at) {
      const dueMs = new Date(String(r.due_at).replace(" ", "T")).getTime();
      if (isFinite(dueMs) && dueMs > nowMs) {
        soonestMs = Math.min(soonestMs, dueMs - nowMs + 600);
      }
    }
    const row = document.createElement("div");
    row.className = "rem-row" + (due.has(r.id) ? " due" : "");
    const main = document.createElement("div");
    main.className = "rem-main";
    const sub = document.createElement("div");
    sub.className = "rem-sub"; sub.textContent = r.subject;
    const when = document.createElement("div");
    when.className = "rem-when";
    when.textContent = (due.has(r.id) ? "Due now · " : "") + (r.when || r.due_at);
    main.append(sub, when);
    const tick = document.createElement("button");
    tick.className = "rem-tick press"; tick.innerHTML = "&#10003;";
    tick.title = "Mark done";
    tick.addEventListener("click", async (e) => {
      e.stopPropagation();
      try { await fetch(API + "/api/reminders/" + r.id + "/done", { method: "POST", headers: csrfHeaders() }); }
      catch (_) {}
      loadReminders(false);
    });
    row.append(main, tick);
    host.appendChild(row);
  });

  if (isFinite(soonestMs) && soonestMs <= 3600000) {
    remDueTimer = setTimeout(() => {
      if (typeof isAuthenticated === "function" && isAuthenticated()) loadReminders(true);
    }, Math.max(1000, soonestMs));
  }

  // Raise anything that has come due, once per session, in the conversation
  // itself — a reminder buried in a collapsed sidebar has not reminded anyone.
  if (announce !== false) {
    const fresh = items.filter((r) => due.has(r.id) && !remRaised.has(r.id));
    if (fresh.length) {
      fresh.forEach((r) => remRaised.add(r.id));
      const line = fresh.length === 1
        ? `Reminder: ${fresh[0].subject}.`
        : `You have ${fresh.length} reminders due: `
          + fresh.map((r) => r.subject).join("; ") + ".";
      ignite();
      renderAI(line, "", null);
      if (state.ttsEnabled) speak(line);
    }
  }
}

/* ═══════════════════════════════════════════════════════════════════════════
   Follow-ups — goals Aurora runs by herself. The server writes each check-in
   when its time comes; this lists the goals and brings a waiting check-in
   into the conversation, where the reply to it has the context.
   ═══════════════════════════════════════════════════════════════════════ */
function madeGoal(p) {
  return !!(p.goal || (p.planned && (p.planned.calls || []).some((c) => c.tool === "set_goal")));
}

async function loadGoals(announce) {
  const wrap = $("goalWrap"), host = $("goalList"), badge = $("goalCount");
  if (!wrap) return;
  let data;
  try { data = await (await fetch(API + "/api/goals")).json(); }
  catch (_) { return; }

  const goals = data.goals || [];
  wrap.hidden = !goals.length;
  badge.hidden = !goals.length;
  badge.textContent = goals.length + " ACTIVE";
  host.innerHTML = "";

  goals.forEach((g) => {
    const row = document.createElement("div");
    row.className = "rem-row";
    const main = document.createElement("div");
    main.className = "rem-main";
    const sub = document.createElement("div");
    sub.className = "rem-sub"; sub.textContent = g.task;
    const when = document.createElement("div");
    when.className = "rem-when";
    when.textContent = g.schedule.startsWith("once")
      ? "Once, " + g.next
      : g.schedule.charAt(0).toUpperCase() + g.schedule.slice(1) + " \u00b7 next " + g.next;
    main.append(sub, when);

    const now = document.createElement("button");
    now.className = "rem-tick press"; now.innerHTML = "&#9656;";
    now.title = "Check in now";
    now.addEventListener("click", async (e) => {
      e.stopPropagation();
      now.disabled = true; now.textContent = "\u2026";
      try {
        const r = await fetch(API + "/api/goals/" + g.id + "/run", { method: "POST", headers: csrfHeaders() });
        if (!r.ok) toast((await r.json()).detail || "Could not check in just now.");
      } catch (_) {}
      loadGoals(true);
    });

    const stop = document.createElement("button");
    stop.className = "rem-tick press"; stop.innerHTML = "&#10005;";
    stop.title = "Stop following up";
    stop.addEventListener("click", async (e) => {
      e.stopPropagation();
      try { await fetch(API + "/api/goals/" + g.id, { method: "DELETE", headers: csrfHeaders() }); } catch (_) {}
      loadGoals(false);
    });
    row.append(main, now, stop);
    host.appendChild(row);
  });

  // A check-in that is waiting is shown, spoken, and filed into this
  // conversation — once, because /seen clears it on the server.
  waiting.checkIns = (data.pending || []).length;
  paintSpaceBadge();
  if (announce === false) return;
  const pending = data.pending || [];
  for (const c of pending) {
    ignite();
    renderAI(c.text, "", null);
    if (state.ttsEnabled) speak(c.text);
    try {
      await fetch(API + "/api/goals/" + c.goal_id + "/seen", {
        method: "POST", headers: csrfHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ session_id: state.sessionId }),
      });
    } catch (_) {}
  }
  if (pending.length) loadSessions();
}

/* ═══════════════════════════════════════════════════════════════════════════
   Document library — keep a file once, ask about it in any later session.
   Retrieval happens server-side; this is the shelf you put things on.
   ═══════════════════════════════════════════════════════════════════════ */
async function loadLibrary() {
  const host = $("libList");
  if (!host) return;
  try {
    const res = await fetch(API + "/api/library");
    const data = await res.json();
    host.innerHTML = "";
    if (!data.documents || !data.documents.length) {
      const empty = document.createElement("div");
      empty.className = "lib-empty";
      empty.textContent = "Nothing kept yet. Add a report, lease or manual and "
        + "Aurora can answer from it in any session.";
      host.appendChild(empty);
      return;
    }
    const frag = document.createDocumentFragment();
    data.documents.forEach((doc) => {
      const row = document.createElement("div");
      row.className = "lib-row";
      const main = document.createElement("div");
      main.className = "lib-main";
      const name = document.createElement("div");
      name.className = "lib-name"; name.textContent = doc.name; name.title = doc.name;
      const meta = document.createElement("div");
      meta.className = "lib-meta";
      const bits = [doc.kind ? doc.kind.toUpperCase() : "TEXT"];
      if (doc.pages) bits.push(doc.pages + (doc.pages === 1 ? " page" : " pages"));
      bits.push(doc.chunks + (doc.chunks === 1 ? " passage" : " passages"));
      // An un-embedded passage is still searchable, just less precisely —
      // worth showing rather than pretending it indexed cleanly.
      if (doc.embedded < doc.chunks) bits.push((doc.chunks - doc.embedded) + " not indexed");
      meta.textContent = bits.join(" · ");
      main.append(name, meta);
      const kill = document.createElement("button");
      kill.className = "lib-kill press"; kill.textContent = "×";
      kill.title = "Forget this document";
      kill.addEventListener("click", async (e) => {
        e.stopPropagation();
        try {
          await fetch(API + "/api/library/" + doc.id, { method: "DELETE", headers: csrfHeaders() });
          toast("Forgot " + doc.name, 1800);
        } catch (_) { toast("Could not remove that.", 2200); }
        loadLibrary();
      });
      row.append(main, kill);
      frag.appendChild(row);
    });
    host.appendChild(frag);
  } catch (_) { /* sidebar is not worth an error toast */ }
}

function wireLibrary() {
  const add = $("libAdd"), input = $("libFile"), host = $("libList");
  if (!add || !input) return;
  add.addEventListener("click", () => input.click());
  input.addEventListener("change", async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file) return;
    const prevBusy = $("libBusy"); if (prevBusy) prevBusy.remove();
    const busyEl = document.createElement("div");
    busyEl.className = "lib-busy";
    busyEl.id = "libBusy";
    busyEl.textContent = "Reading and indexing " + file.name + "…";
    host.prepend(busyEl);
    try {
      const fd = new FormData();
      fd.append("file", file, file.name);
      const res = await fetch(API + "/api/library", { method: "POST", headers: csrfHeaders(), body: fd });
      const data = await res.json();
      if (!res.ok) toast(data.detail || "That file could not be kept.", 4000);
      else toast("Kept " + data.name + " — " + data.chunks + " passages indexed", 2600);
    } catch (_) {
      toast("Could not reach the server.", 2600);
    } finally {
      const busy = $("libBusy"); if (busy) busy.remove();
      loadLibrary();
    }
  });
}
