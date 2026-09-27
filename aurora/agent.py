"""The agent loop.

Everything else in this package is a capability. This is the thing that
decides what to do with them, and it is the same five phases every turn:

    perceive   what came in: text, a camera frame, a document
    route      which specialist answers, and which model it gets
    retrieve   memory, the person's documents, the live web, references
    act        call the model (or answer without one), streaming or buffered
    learn      log the turn, mine memories, record what was committed to

Two things are worth saying out loud about this design.

**Not every turn needs a model.** `shortcut()` runs first, and a reminder or
a "play X" is answered deterministically — a regex and a lookup, no tokens
spent, no chance of a hallucinated date. An agent that reaches for the model
on every turn is slower, more expensive and less reliable than one that
knows when not to.

**Every turn is explained.** `Trace` records each phase with its timing and
its decision, and the trace travels in the response and is kept in a small
ring buffer (see /api/trace). It is how you debug a system whose behaviour
is not a pure function of its code.
"""

from __future__ import annotations

import concurrent.futures as cf
import os
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, Iterator, List, Optional, Tuple

from aurora.config import HISTORY_WINDOW
from aurora.db import ensure_session, fetch_history, log_turn
from aurora.experts import EXPERTS
from aurora.learning import (detect_signal, fetch_rules, mark_used,
                             record_signal, reinforce)
from aurora.llm import (_types, bump_quota, candidate_models, friendly_error,
                        generate, is_retryable, pretty_model, quota_snapshot,
                        resolve_model, stream_model)
from aurora.memory import extract_memories, maybe_consolidate, recall, touch_memories
from aurora.planner import plan, plan_iter
from aurora.prompt import build_system_instruction
from aurora.router import consult_depth, expert_or_default, route_expert
from aurora.skills.library import library_search, ordered_sources
from aurora.skills.media import resolve_view, view_payload
from aurora.skills.references import (_last_topic, reference_subject,
                                      references_for, wants_references)
from aurora.skills.reminders import parse_reminder, reminder_add, say_when
from aurora.skills.standing import (mine_standing_async, reexamine_standing,
                                    standing_alert, wants_reexamine)
from aurora.skills.imaging import remember_image
from aurora.skills.vision import decode_image
from aurora.skills.web import gather_sources, wants_web
from aurora.voice import spoken_text


# --------------------------------------------------------------------------- #
# What a turn is, and what happened during it
# --------------------------------------------------------------------------- #

@dataclass
class Turn:
    """One thing the person did. Built by `perceive`, never mutated after."""
    text: str = ""
    session_id: str = ""
    image_b64: Optional[str] = None
    document: Optional[Dict[str, Any]] = None
    doc_name: Optional[str] = None
    expert_req: Optional[str] = None
    model_req: Optional[str] = None
    auto_route: bool = True

    @property
    def has_image(self) -> bool:
        return bool(self.image_b64)

    @property
    def grounded(self) -> bool:
        """Grounded turns run cooler — creative sampling is what invents
        content that is not in the picture or the document."""
        return self.has_image or self.document is not None

    @property
    def label(self) -> str:
        """What this turn is called in the transcript."""
        if self.text:
            return self.text
        if self.document:
            return f"[{self.document['kind']}] {self.doc_name}"
        return "[camera frame]"


@dataclass
class Plan:
    """Who answers, with what, and where they came from."""
    expert: str
    came_from: str
    model: str

    @property
    def handoff(self) -> Optional[str]:
        return self.expert if self.expert != self.came_from else None


@dataclass
class Context:
    """Everything retrieved for this turn, before a single token is generated."""
    rules: List[Any] = field(default_factory=list)
    memories: List[Any] = field(default_factory=list)
    sources: List[Dict[str, Any]] = field(default_factory=list)
    withdrawn: List[Dict[str, Any]] = field(default_factory=list)
    references: Optional[cf.Future] = None
    # Filled when the model planned this turn rather than the guards.
    observations: List[Dict[str, Any]] = field(default_factory=list)
    view: Optional[Dict[str, Any]] = None
    files: List[Dict[str, Any]] = field(default_factory=list)
    reminder: Optional[Dict[str, Any]] = None
    planned: Optional[Dict[str, Any]] = None


@dataclass
class Trace:
    """What the agent decided, phase by phase.

    Cheap on purpose: a list of small dicts, a few microseconds per step. It
    is the difference between "the agent said something odd" and "the router
    scored health 2.1 against mindful 1.8, recalled three memories, searched
    nothing, and fell back to the second model after a 429"."""
    session_id: str = ""
    started: float = field(default_factory=time.perf_counter)
    steps: List[Dict[str, Any]] = field(default_factory=list)

    def step(self, phase: str, **info: Any) -> None:
        self.steps.append({
            "phase": phase,
            "at_ms": int((time.perf_counter() - self.started) * 1000),
            **info,
        })

    def as_dict(self) -> Dict[str, Any]:
        return {"session_id": self.session_id,
                "total_ms": int((time.perf_counter() - self.started) * 1000),
                "steps": self.steps}


# The last few turns, for /api/trace. Bounded, in memory, never written to
# disk: a debugging aid, not a record.
_traces: Deque[Dict[str, Any]] = deque(maxlen=40)
_trace_lock = threading.Lock()


def remember_trace(trace: Trace) -> None:
    with _trace_lock:
        _traces.append(trace.as_dict())


def recent_traces(limit: int = 10) -> List[Dict[str, Any]]:
    with _trace_lock:
        return list(_traces)[-limit:][::-1]


# --------------------------------------------------------------------------- #
# 1. Perceive
# --------------------------------------------------------------------------- #

def perceive(body: Dict[str, Any], *, document: Optional[Dict[str, Any]] = None,
             doc_name: Optional[str] = None) -> Turn:
    """Normalise a request body (JSON or form) into a Turn."""
    def _str(key: str) -> Optional[str]:
        val = body.get(key)
        return val if isinstance(val, str) else None

    auto = body.get("auto_route", True)
    turn = Turn(
        text=str(body.get("text") or "").strip(),
        session_id=str(body.get("session_id") or "").strip() or uuid.uuid4().hex,
        image_b64=body.get("image_base64") or None,
        document=document,
        doc_name=doc_name,
        expert_req=_str("expert"),
        model_req=_str("model"),
        auto_route=str(auto).lower() not in ("false", "0", "no"),
    )
    # A picture that arrives is what "make a meme of this" will mean on the
    # next turn — or on this one. Remembered here so the tools never need
    # the image passed through the model.
    if turn.image_b64:
        try:
            remember_image(turn.session_id, decode_image(str(turn.image_b64)))
        except Exception:
            pass
    return turn


# --------------------------------------------------------------------------- #
# 2. Shortcuts — the turns that need no model at all
# --------------------------------------------------------------------------- #

# Two requests in one sentence. The pattern matchers take the whole string,
# so "play beautiful now and remind me to stretch" used to search YouTube for
# all nine words. One intent is a shortcut; two is a plan.
_COMPOUND = re.compile(
    r"\b(?:and|then|also|after that|plus)\b[ ,]*(?:can you |could you |please )?"
    r"\b(remind|set|add|schedule|play|put on|open|show|search|look up|find|tell)\b", re.I)


def shortcut(turn: Turn, trace: Trace) -> Optional[Dict[str, Any]]:
    """A reminder or a viewer action, answered deterministically.

    Both are patterns, not predictions: "tonight at 9" has exactly one right
    answer and "play X" is a lookup. Running them before the model keeps them
    instant, free and impossible to hallucinate.

    A sentence carrying two requests is not one of these: it goes to the
    planner, which can do both in the order it decides."""
    if not turn.text or turn.has_image or turn.document is not None:
        return None
    if should_plan(turn) and _COMPOUND.search(turn.text):
        trace.step("shortcut", skipped="compound request — planning instead")
        return None
    eid = expert_or_default(turn.expert_req)

    wanted = parse_reminder(turn.text)
    if wanted:
        saved = reminder_add(wanted["subject"], wanted["due_at"], eid, turn.session_id)
        when = say_when(saved["due_at"])
        line = f"I will remind you {when} to {saved['subject']}."
        trace.step("shortcut", skill="reminders", kind="deterministic",
                   due_at=saved["due_at"], model_calls=0)
        _log(turn, eid, line)
        return _skill_reply(turn, eid, line, trace, reminder=dict(saved, when=when))

    wants = resolve_view(turn.text)
    if wants:
        view = view_payload(wants, turn.session_id)
        line = view.get("say") or "Here you go."
        trace.step("shortcut", skill="viewer", kind="deterministic",
                   intent=wants.get("kind"), ok=bool(view.get("ok")), model_calls=0)
        _log(turn, eid, line)
        return _skill_reply(turn, eid, line, trace, view=view)
    return None


def _log(turn: Turn, expert: str, reply: str) -> None:
    ensure_session(turn.session_id, turn.text)
    log_turn(turn.session_id, "user", turn.text, False, expert=expert)
    log_turn(turn.session_id, "model", reply, False, expert=expert)


def _skill_reply(turn: Turn, eid: str, line: str, trace: Trace,
                 **extra: Any) -> Dict[str, Any]:
    """The payload shape a skill answer shares with a model answer, so the
    client renders both the same way."""
    remember_trace(trace)
    return {
        "reply": line, "session_id": turn.session_id, "model": "local",
        "model_label": "Reminder" if "reminder" in extra else "Viewer",
        "latency_ms": 0, "prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0,
        "rules_applied_count": 0, "grounded": False,
        "expert": eid, "expert_name": EXPERTS[eid]["name"],
        "expert_title": EXPERTS[eid]["title"],
        "palette": EXPERTS[eid]["palette"], "accent": EXPERTS[eid]["accent"],
        "handoff": None, "signal": None, "sources": [], "memories_used": [],
        "withdrawn": [], "trace": trace.as_dict(),
        "quota": quota_snapshot(resolve_model(None, expert=eid)),
        **extra,
    }


# --------------------------------------------------------------------------- #
# 3. Route
# --------------------------------------------------------------------------- #

def route(turn: Turn, trace: Trace) -> Plan:
    """Pick the specialist and the model.

    A document or a camera frame stays with whoever the person chose — an
    upload should never yank them to another expert mid-consultation."""
    came_from = expert_or_default(turn.expert_req)
    pinned = turn.grounded or not turn.auto_route
    if pinned:
        expert, why = came_from, "pinned"
        scores: Dict[str, float] = {}
    else:
        depth = consult_depth(turn.session_id, came_from)
        expert, margin, scores = route_expert(turn.text, came_from, depth=depth)
        why = f"scored (depth {depth}, margin {margin:.2f})"
    model = resolve_model(turn.model_req, expert=expert)
    trace.step("route", expert=expert, from_expert=came_from, why=why,
               model=model,
               scores={k: round(v, 2) for k, v in sorted(
                   scores.items(), key=lambda kv: -kv[1])[:3]} or None)
    return Plan(expert=expert, came_from=came_from, model=model)


# --------------------------------------------------------------------------- #
# 4. Retrieve — by plan, or by guard
# --------------------------------------------------------------------------- #

# The planner is the default. It is skipped only where it cannot help and
# would cost a spoken turn a round trip.
PLANNER = os.getenv("AURORA_PLANNER", "1").strip().lower() not in ("0", "false", "no")
_CHATTY = re.compile(r"^(hi|hey|hello|yes|no|yeah|nope|ok|okay|thanks|thank you|"
                     r"sure|got it|cool|nice|bye|goodbye|good morning|good night)[.!]?$", re.I)


# "Make a meme of this" arrives WITH the picture. Without this, any turn
# carrying an image went straight to the vision model, which can describe a
# cat beautifully and cannot put a caption on one.
_MAKE = re.compile(
    r"\b(meme|caption|gif|sticker|crop|resize|avatar|profile pic(?:ture)?|wallpaper|"
    r"thumbnail|banner|pdf|document|report|write (?:it |this )?up|export)\b", re.I)


def should_plan(turn: Turn) -> bool:
    """Whether to let the model choose tools for this turn.

    Not a cleverness gate — a latency one. A plain image question is answered
    by a vision model that has the picture, and "thanks" needs no plan;
    paying ~600ms to be told that is the one case where a planner is pure
    cost. But an image that comes with "make a meme" is a job for Iris, and
    a document that comes with "turn this into a PDF" is one for Quill."""
    if not PLANNER or not turn.text:
        return False
    if turn.has_image or turn.document is not None:
        return bool(_MAKE.search(turn.text))
    return not _CHATTY.match(turn.text.strip())


def _absorb_plan(ctx: Context, got: Any) -> None:
    """File what the planner gathered into the turn's context."""
    ctx.observations = got.observations
    ctx.sources = got.sources
    ctx.view = got.view
    ctx.files = got.files
    ctx.planned = {"model": got.model, "steps": got.steps,
                   "calls": got.calls, "stopped": got.stopped}
    if got.references:
        ctx.references = _done_future(got.references)
    ctx.reminder = next((o["result"] for o in got.observations
                         if o["tool"] == "set_reminder" and o["result"].get("ok")), None)


def _done_future(value: Any) -> cf.Future:
    """A Future that is already finished, so a planned lookup and a
    background one are read the same way downstream."""
    fut: cf.Future = cf.Future()
    fut.set_result(value)
    return fut


# How much of an attached document the planner sees. Enough to write a
# summary or a report from; not so much that a 200-page PDF crowds out the
# instruction it came with.
PLAN_DOC_CHARS = 8000


def _plan_request(turn: Turn) -> str:
    """What the planning model is asked. An attached document travels with
    the words, because "turn this into a one-page summary" is unanswerable
    by a model that has only been shown the word "this"."""
    doc = turn.document or {}
    body = (doc.get("text") or "").strip()
    if not body:
        return turn.text
    cut = body[:PLAN_DOC_CHARS]
    more = "" if len(body) <= PLAN_DOC_CHARS else f"\n[… {len(body) - PLAN_DOC_CHARS} more characters]"
    return (f"{turn.text}\n\n--- ATTACHED: {turn.doc_name} ---\n{cut}{more}\n"
            f"--- END ---")


def plan_turn(turn: Turn, plan_: Plan, trace: Trace):
    """Run the planning loop to completion, tracing each call."""
    return plan(_plan_request(turn), expert=plan_.expert, session_id=turn.session_id,
                history=_plan_history(turn),
                on_step=lambda rec: trace.step("tool", **rec))


def plan_turn_iter(turn: Turn, plan_: Plan, trace: Trace):
    """The same loop as a generator: yields each tool call as it lands so the
    page can say what is being waited on, and returns the PlanResult."""
    steps = plan_iter(_plan_request(turn), expert=plan_.expert, session_id=turn.session_id,
                      history=_plan_history(turn))
    while True:
        try:
            record = next(steps)
        except StopIteration as stop:
            return stop.value
        if record.get("stage") == "done":
            trace.step("tool", **{k: v for k, v in record.items() if k != "stage"})
        yield record


def _plan_history(turn: Turn) -> List[Dict[str, str]]:
    return [{"role": "user" if r["role"] == "user" else "assistant",
             "content": (r["content"] or "")[:400]}
            for r in fetch_history(turn.session_id, 4)]


# --------------------------------------------------------------------------- #
# 5. Retrieve
# --------------------------------------------------------------------------- #

def retrieve(turn: Turn, plan: Plan, trace: Trace, *, with_references: bool) -> Context:
    """Gather context before generating: rules, memory, documents, the web.

    Order matters. The person's own library is searched before the web,
    because "what do my results say" means the file they uploaded. The web
    is only searched when the question actually needs today."""
    ctx = Context(rules=fetch_rules(plan.expert, active_only=True))
    # Memory is recalled every turn either way: it is local, fast, and the
    # question of "what do I know about this person" is not one the model
    # should have to think to ask.
    ctx.memories = recall(plan.expert, turn.text) if turn.text else []

    if should_plan(turn):
        # The model decides what this turn needs, calls the tools itself, and
        # the results land in the same fields the guards would have filled.
        _absorb_plan(ctx, plan_turn(turn, plan, trace))
        searched = "planner"
    else:
        ctx.sources = library_search(turn.text) if turn.text else []
        searched = "library" if ctx.sources else None
        if turn.text and not ctx.sources and wants_web(turn.text):
            ctx.sources = gather_sources(turn.text)
            searched = "web"

    # Advice already given is re-checked against what was just said, before
    # anything else is answered: nobody should keep following a dose that
    # today's news has made unsafe.
    ctx.withdrawn = (reexamine_standing(turn.text, plan.expert)
                     if (turn.text and wants_reexamine(turn.text)) else [])

    # Pictures and links for a question ABOUT a thing, fetched alongside the
    # reply so the first word is never delayed by an image host.
    if (with_references and ctx.references is None and turn.text
            and not turn.has_image and wants_references(turn.text)):
        ctx.references = cf.ThreadPoolExecutor(max_workers=1).submit(
            references_for, reference_subject(turn.text) or turn.text)

    touch_memories([m["id"] for m in ctx.memories])
    trace.step("retrieve", rules=len(ctx.rules), memories=len(ctx.memories),
               searched=searched, sources=len(ctx.sources),
               withdrawn=len(ctx.withdrawn), references=ctx.references is not None,
               tools=[c["tool"] for c in (ctx.planned or {}).get("calls", [])] or None)
    return ctx


# --------------------------------------------------------------------------- #
# 6. Compose — the context-engineering step
# --------------------------------------------------------------------------- #

def compose(turn: Turn, plan: Plan, ctx: Context, trace: Trace) -> Tuple[str, List[Any], float]:
    """Build the system instruction and the message list for this turn."""
    system_instruction = build_system_instruction(
        ctx.rules, has_image=turn.has_image, has_doc=turn.document is not None,
        expert=plan.expert, memories=ctx.memories, sources=ctx.sources,
        withdrawn=ctx.withdrawn, observations=ctx.observations)

    types = _types()
    contents: List[Any] = []
    for row in fetch_history(turn.session_id, HISTORY_WINDOW):
        body_text = (row["content"] or "").strip()
        if body_text:
            contents.append(types.Content(
                role="user" if row["role"] == "user" else "model",
                parts=[types.Part.from_text(text=body_text)]))
    history = len(contents)

    prompt = turn.text
    doc = turn.document
    if doc is not None and doc["kind"] in ("text", "docx"):
        # Text-like documents are prepended as structured context.
        prompt = (f"--- BEGIN DOCUMENT: {turn.doc_name} ---\n{doc['text']}\n"
                  f"--- END DOCUMENT ---\n\n{turn.text or 'Summarise this document.'}")
    elif not turn.text:
        prompt = ("Describe only what is visible in this camera snapshot."
                  if turn.has_image else f"Summarise the attached file {turn.doc_name}.")

    parts: List[Any] = [types.Part.from_text(text=prompt)]
    if turn.has_image:
        parts.append(types.Part.from_bytes(
            data=decode_image(str(turn.image_b64)), mime_type="image/jpeg"))
    if doc is not None and doc["inline"] is not None:
        parts.append(types.Part.from_bytes(data=doc["inline"], mime_type=doc["mime"]))
    contents.append(types.Content(role="user", parts=parts))

    temperature = 0.35 if turn.grounded else 0.8
    trace.step("compose", history_turns=history, system_chars=len(system_instruction),
               temperature=temperature, parts=len(parts))
    return system_instruction, contents, temperature


# --------------------------------------------------------------------------- #
# 7. Learn
# --------------------------------------------------------------------------- #



_mined_at: Dict[str, int] = {}
MINE_EVERY = 2          # exchanges between extraction passes


def mine_memories_async(session_id: str, expert: str) -> None:
    """Look for durable facts once a turn has completed. Fires at most once per
    few turns so extraction never dominates the request budget."""
    def run():
        try:
            rows = fetch_history(session_id, 8)
            if len(rows) < 2:
                return
            seen = len(rows)
            if seen - _mined_at.get(session_id, -99) < MINE_EVERY * 2:
                return
            _mined_at[session_id] = seen
            extract_memories(expert, [(r["role"], r["content"] or "") for r in rows])
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


def learn_from_turn(session_id: str, expert: str, text: str,
                    rule_ids: List[int]) -> Optional[str]:
    """Read the user's reaction to the previous answer, adjust the rules that
    were active for it, and bank the evidence. Runs on every turn, costs nothing."""
    prev = fetch_history(session_id, 4)
    prev_user = next((r["content"] for r in reversed(prev) if r["role"] == "user"), "")
    prev_ai = next((r["content"] for r in reversed(prev) if r["role"] == "model"), "")
    if not prev_ai:
        mark_used(rule_ids)
        return None

    sig = detect_signal(text, prev_user, prev_ai)
    if not sig:
        mark_used(rule_ids)
        return None

    kind, weight = sig
    record_signal(session_id, expert, kind, weight, text, prev_ai)
    # Rules active on the previous turn are the ones being judged.
    reinforce(expert, rule_ids, positive=(kind == "positive"), weight=weight)
    mark_used(rule_ids)
    if kind != "positive":
        maybe_consolidate(expert)
    return kind


def learn(turn: Turn, plan: Plan, ctx: Context, reply: str, trace: Trace,
          *, signal: Optional[str]) -> None:
    """Write the turn down, then mine it — in that order, so the miner sees
    the exchange it is mining."""
    ensure_session(turn.session_id, turn.label)
    log_turn(turn.session_id, "user", turn.label, turn.has_image,
             file_name=turn.doc_name,
             file_kind=turn.document["kind"] if turn.document else None,
             expert=plan.expert)
    log_turn(turn.session_id, "model", reply, False, expert=plan.expert)
    mine_memories_async(turn.session_id, plan.expert)
    mine_standing_async(turn.session_id, plan.expert)
    trace.step("learn", signal=signal, logged=True)


# --------------------------------------------------------------------------- #
# The two ways to run a turn
# --------------------------------------------------------------------------- #

def _sources_payload(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"n": i, "title": s.get("title"), "url": s.get("url"), "via": s.get("via")}
            for i, s in enumerate(ordered_sources(sources), 1)]


def respond(turn: Turn) -> Dict[str, Any]:
    """The buffered path (/api/chat): used for document uploads, and by any
    client that would rather have the whole reply at once."""
    trace = Trace(session_id=turn.session_id)
    trace.step("perceive", chars=len(turn.text), image=turn.has_image,
               document=turn.document["kind"] if turn.document else None)

    done = shortcut(turn, trace)
    if done is not None:
        return done

    plan = route(turn, trace)
    ctx = retrieve(turn, plan, trace, with_references=False)
    system_instruction, contents, temperature = compose(turn, plan, ctx, trace)

    result = generate(contents, plan.model, system_instruction=system_instruction,
                      temperature=temperature, expert=plan.expert,
                      need_vision=turn.has_image,
                      native_doc=bool(turn.document and turn.document["inline"]))
    used = result.get("model_used", plan.model)
    trace.step("act", model=used, fell_back=used != plan.model,
               latency_ms=result["latency_ms"], tokens=result["total_tokens"])

    signal = learn_from_turn(turn.session_id, plan.expert, turn.text,
                             [r["id"] for r in ctx.rules])
    reply = spoken_text(result["text"])
    learn(turn, plan, ctx, reply, trace, signal=signal)
    quota = bump_quota(used, result["total_tokens"])
    remember_trace(trace)

    return {
        "reply": ((standing_alert(ctx.withdrawn) + "\n\n") if ctx.withdrawn else "") + reply,
        "rules_applied_count": len(ctx.rules),
        "session_id": turn.session_id,
        "model": used,
        "model_label": pretty_model(used),
        "latency_ms": result["latency_ms"],
        "prompt_tokens": result["prompt_tokens"],
        "output_tokens": result["output_tokens"],
        "total_tokens": result["total_tokens"],
        "grounded": turn.grounded,
        "expert": plan.expert,
        "expert_name": EXPERTS[plan.expert]["name"],
        "handoff": plan.handoff,
        "signal": signal,
        "rules_active": [r["rule_text"] for r in ctx.rules],
        "memories_used": [m["text"] for m in ctx.memories],
        "withdrawn": ctx.withdrawn,
        "sources": _sources_payload(ctx.sources),
        "view": ctx.view,
        "files": ctx.files or None,
        "reminder": ctx.reminder,
        "planned": ctx.planned,
        "document": ({"name": turn.doc_name, "kind": turn.document["kind"],
                      "pages": turn.document["pages"], "chars": turn.document["chars"],
                      "summary": turn.document["summary"]} if turn.document else None),
        "trace": trace.as_dict(),
        "quota": quota,
    }


def stream(turn: Turn) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """The streaming path (/api/chat/stream), as (event, payload) pairs.

    Streaming exists for the voice, not the text: it lets the client start
    synthesising the first sentence while the model is still writing the
    rest, which hides the ~1-2s neural TTS round trip inside generation time
    instead of adding to it."""
    trace = Trace(session_id=turn.session_id)
    trace.step("perceive", chars=len(turn.text), image=turn.has_image)

    done = shortcut(turn, trace)
    if done is not None:
        eid = done["expert"]
        yield "start", {"session_id": turn.session_id, "model": "local",
                        "model_label": done["model_label"], "expert": eid,
                        "expert_name": EXPERTS[eid]["name"],
                        "expert_title": EXPERTS[eid]["title"],
                        "palette": EXPERTS[eid]["palette"],
                        "accent": EXPERTS[eid]["accent"], "handoff": None}
        yield "delta", {"t": done["reply"]}
        yield "done", done
        return

    plan = route(turn, trace)

    # Sent before anything is retrieved, so the page can raise the reply
    # bubble and start its colour transition while tools are still running.
    yield "start", {
        "session_id": turn.session_id, "model": plan.model,
        "model_label": pretty_model(plan.model),
        "expert": plan.expert, "expert_name": EXPERTS[plan.expert]["name"],
        "expert_title": EXPERTS[plan.expert]["title"],
        "palette": EXPERTS[plan.expert]["palette"],
        "accent": EXPERTS[plan.expert]["accent"],
        "handoff": plan.handoff,
    }

    # Retrieval, reporting each tool call as it lands: "Consulting Forge…",
    # "Writing the document…". Three silent seconds reads as a broken page.
    ctx = Context(rules=fetch_rules(plan.expert, active_only=True))
    if should_plan(turn):
        ctx.memories = recall(plan.expert, turn.text) if turn.text else []
        steps = plan_turn_iter(turn, plan, trace)
        while True:
            try:
                record = next(steps)
            except StopIteration as stop:
                got = stop.value
                break
            yield "tool", record
        _absorb_plan(ctx, got)
        # Pictures beside an answer about a thing are presentation, not a
        # decision: they keep their own guard rather than waiting for the
        # planner to think of them. When planning took over retrieval,
        # "who is hanuman" quietly stopped showing any.
        if ctx.references is None and not turn.has_image and wants_references(turn.text):
            ctx.references = cf.ThreadPoolExecutor(max_workers=1).submit(
                references_for, reference_subject(turn.text) or turn.text)
        ctx.withdrawn = (reexamine_standing(turn.text, plan.expert)
                         if (turn.text and wants_reexamine(turn.text)) else [])
        touch_memories([m["id"] for m in ctx.memories])
        trace.step("retrieve", rules=len(ctx.rules), memories=len(ctx.memories),
                   searched="planner", sources=len(ctx.sources),
                   withdrawn=len(ctx.withdrawn),
                   references=ctx.references is not None,
                   tools=[c["tool"] for c in got.calls] or None)
    else:
        ctx = retrieve(turn, plan, trace, with_references=True)

    system_instruction, contents, temperature = compose(turn, plan, ctx, trace)

    signal = learn_from_turn(turn.session_id, plan.expert, turn.text,
                             [r["id"] for r in ctx.rules])
    mine_memories_async(turn.session_id, plan.expert)

    started = time.perf_counter()
    acc: List[str] = []
    usage = {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}

    # A withdrawal is emitted as real deltas so it renders and speaks like any
    # other text — verbatim, never paraphrased by a model.
    alert = standing_alert(ctx.withdrawn)
    if alert:
        acc.append(alert + "\n\n")
        yield "delta", {"t": alert + "\n\n"}

    # Try the whole chain before conceding. A failure before any text has been
    # emitted is invisible: we move to the next model and start again.
    chain = candidate_models(plan.model, expert=plan.expert, need_vision=turn.has_image)
    active, last_detail, produced = chain[0], None, False
    attempts: List[str] = []

    for candidate in chain:
        active = candidate
        attempts.append(candidate)
        try:
            for piece, u in stream_model(candidate, contents,
                                         system_instruction=system_instruction,
                                         temperature=temperature):
                if piece:
                    produced = True
                    acc.append(piece)
                    yield "delta", {"t": piece}
                if u and u["total_tokens"]:
                    usage = u
            break
        except Exception as exc:                      # network dependent
            last_detail = friendly_error(exc, candidate)
            if produced or not is_retryable(exc):
                # Mid-reply we cannot restart without repeating text.
                trace.step("act", model=candidate, failed=last_detail)
                remember_trace(trace)
                yield "error", {"detail": last_detail}
                return
            acc.clear()
            continue

    if not produced and not acc:
        trace.step("act", failed=last_detail, attempts=attempts)
        remember_trace(trace)
        yield "error", {"detail": last_detail or
                        "Every model is busy right now — try again in a moment."}
        return

    trace.step("act", model=active, attempts=attempts, fell_back=len(attempts) > 1,
               latency_ms=int((time.perf_counter() - started) * 1000),
               tokens=usage["total_tokens"])

    # Every reply is spoken aloud, so markdown is stripped before it is shown,
    # logged or synthesised — never relying on the model to comply.
    reply = spoken_text("".join(acc)) or "I could not generate a response for that."
    learn(turn, plan, ctx, reply, trace, signal=signal)
    quota = bump_quota(active, usage["total_tokens"])

    references, late = None, None
    if ctx.references is not None:
        try:
            references = ctx.references.result(timeout=1.5)
        except cf.TimeoutError:
            late = ctx.references              # deliver after 'done' instead
        except Exception:
            references = None
        if references:
            _last_topic[turn.session_id] = references["subject"]

    remember_trace(trace)
    yield "done", {
        "reply": reply,
        "rules_applied_count": len(ctx.rules),
        "session_id": turn.session_id,
        "model": active,
        "model_label": pretty_model(active),
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "prompt_tokens": usage["prompt_tokens"],
        "output_tokens": usage["output_tokens"],
        "total_tokens": usage["total_tokens"],
        "grounded": turn.has_image,
        "expert": plan.expert,
        "expert_name": EXPERTS[plan.expert]["name"],
        "handoff": plan.handoff,
        "signal": signal,
        "memories_used": [m["text"] for m in ctx.memories],
        "withdrawn": ctx.withdrawn,
        "references": references,
        "sources": _sources_payload(ctx.sources),
        "view": ctx.view,
        "files": ctx.files or None,
        "reminder": ctx.reminder,
        "planned": ctx.planned,
        "trace": trace.as_dict(),
        "quota": quota,
    }

    # Pictures still loading when the reply finished arrive as their own
    # event; the page attaches them under the reply it already rendered.
    # Nothing about the reply ever waited for an image host.
    if late is not None:
        try:
            got = late.result(timeout=8)
        except Exception:
            got = None
        if got:
            _last_topic[turn.session_id] = got["subject"]
            yield "references", got
