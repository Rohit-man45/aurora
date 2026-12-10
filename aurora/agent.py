"""The agent loop. Every turn goes through the same steps:

    1 perceive   what came in: text, a camera frame, a document
    2 shortcut   reminders and "play X" answered without a model
    3 route      which expert answers, and with which model
    4 retrieve   rules, memories, then the planner's tools (or library/web search)
    5 compose    the system instruction and the messages
    6 act        call the model, streaming or all at once
    7 learn      log the turn, read feedback, mine memories and advice

A grounded reply is checked against its evidence before it is finished
(aurora/critic.py). Each step writes to a Trace, which comes back with the
reply and is kept for /api/trace, so any answer can be explained afterwards.

A turn runs one of three ways: respond() and stream() answer a message, and
check_in() is started by the scheduler for a goal, with nobody talking.
"""

from __future__ import annotations

import concurrent.futures as cf
import os
import re
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, Iterator, List, Optional, Tuple

from aurora.config import HISTORY_WINDOW
from aurora import connectors, critic, db
from aurora.experts import EXPERTS
from aurora.learning import (detect_signal, fetch_rules, mark_used,
                             record_signal, reinforce)
from aurora import llm
from aurora.llm import (bump_quota, candidate_models, friendly_error,
                        generate, is_retryable, pretty_model, quota_snapshot,
                        resolve_model, stream_model)
from aurora.memory import extract_memories, maybe_consolidate, recall, touch_memories
from aurora.planner import MAX_STEPS as PLANNER_MAX_STEPS, plan_iter
from aurora.prompt import build_system_instruction
from aurora.router import consult_depth, expert_or_default, route_expert
from aurora.security import session_scope_key
from aurora.skills.documents import remember_session_doc, search_session_docs
from aurora.skills.goals import goal_add, wants_goal
from aurora.skills.library import library_search, ordered_sources
from aurora.skills.media import resolve_view, view_payload
from aurora.skills.references import (last_topic, reference_subject,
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
    think: bool = False
    effort: str = "fast"
    user_id: Optional[int] = None
    user_name: str = ""
    user_focus: str = ""
    scheduled: bool = False          # started by the scheduler, not by the person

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
    checked: Optional[Dict[str, Any]] = None     # the critic's verdict


@dataclass
class Trace:
    """What the agent decided at each step, with timings."""
    session_id: str = ""
    user_id: Optional[int] = None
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


# The last 40 traces, for /api/trace. In memory only.
_traces: Deque[Tuple[Optional[int], Dict[str, Any]]] = deque(maxlen=40)
_trace_lock = threading.Lock()


def remember_trace(trace: Trace) -> None:
    with _trace_lock:
        _traces.append((trace.user_id, trace.as_dict()))


def recent_traces(limit: int = 10, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    with _trace_lock:
        items = [data for uid, data in _traces if user_id is None or uid == user_id]
        return items[-max(1, limit):][::-1]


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
    raw_think = str(body.get("think", False)).lower() in ("true", "1", "yes")
    raw_effort = str(body.get("effort") or "").strip().lower()
    if raw_effort not in ("fast", "medium", "deep"):
        raw_effort = "deep" if raw_think else "fast"
    turn = Turn(
        text=str(body.get("text") or "").strip(),
        session_id=str(body.get("session_id") or "").strip() or uuid.uuid4().hex,
        image_b64=body.get("image_base64") or None,
        document=document,
        doc_name=doc_name,
        expert_req=_str("expert"),
        model_req=_str("model"),
        auto_route=str(auto).lower() not in ("false", "0", "no"),
        think=raw_think or (raw_effort == "deep"),
        effort=raw_effort,
        user_id=int(body["user_id"]) if body.get("user_id") else None,
        user_name=str(body.get("user_name") or "").strip(),
        user_focus=str(body.get("user_focus") or "").strip(),
    )
    # Kept, so "make a meme of this" has a picture to work on.
    if turn.image_b64:
        try:
            remember_image(turn.session_id, decode_image(str(turn.image_b64)), user_id=turn.user_id)
        except Exception:
            pass
    # Keep extracted document chunks per session so follow-up questions remember uploaded files.
    if turn.document and (turn.document.get("text") or "").strip():
        try:
            remember_session_doc(turn.session_id, turn.doc_name or "document", turn.document, user_id=turn.user_id)
        except Exception:
            pass
    return turn


# --------------------------------------------------------------------------- #
# 2. Shortcuts — the turns that need no model at all
# --------------------------------------------------------------------------- #

# Two requests in one sentence ("play X and remind me to Y") go to the planner.
_COMPOUND = re.compile(
    r"\b(?:and|then|also|after that|plus)\b[ ,]*(?:can you |could you |please )?"
    r"\b(remind|set|add|schedule|play|put on|open|show|search|look up|find|tell)\b", re.I)


def shortcut(turn: Turn, trace: Trace) -> Optional[Dict[str, Any]]:
    """A follow-up, a reminder or a viewer action ("play X"), answered with a
    pattern and a lookup instead of a model: instant, free, no invented dates."""
    if not turn.text or turn.has_image or turn.document is not None:
        return None
    if should_plan(turn) and _COMPOUND.search(turn.text):
        trace.step("shortcut", skipped="compound request — planning instead")
        return None
    eid = expert_or_default(turn.expert_req)

    # Before reminders: "remind me every morning" is a goal, not one reminder.
    if wants_goal(turn.text):
        made = goal_add(turn.text, "", eid, turn.session_id, user_id=turn.user_id)
        if not made["ok"]:
            line = made["note"]
        elif made["schedule"].startswith("once"):
            line = f"Done. I will check in with you {made['first']}."
        else:
            line = f"Done. I will check in with you {made['schedule']}, the first time {made['first']}."
        trace.step("shortcut", skill="goals", kind="deterministic",
                   schedule=made.get("schedule"), model_calls=0)
        _log(turn, eid, line)
        return _skill_reply(turn, eid, line, trace, "Follow-up", goal=made)

    wanted = parse_reminder(turn.text)
    if wanted:
        saved = reminder_add(wanted["subject"], wanted["due_at"], eid, turn.session_id, user_id=turn.user_id)
        when = say_when(saved["due_at"])
        line = f"I will remind you {when} to {saved['subject']}."
        trace.step("shortcut", skill="reminders", kind="deterministic",
                   due_at=saved["due_at"], model_calls=0)
        _log(turn, eid, line)
        return _skill_reply(turn, eid, line, trace, "Reminder", reminder=dict(saved, when=when))

    wants = resolve_view(turn.text)
    if wants:
        view = view_payload(wants, turn.session_id, user_id=turn.user_id)
        line = view.get("say") or "Here you go."
        trace.step("shortcut", skill="viewer", kind="deterministic",
                   intent=wants.get("kind"), ok=bool(view.get("ok")), model_calls=0)
        _log(turn, eid, line)
        return _skill_reply(turn, eid, line, trace, "Viewer", view=view)
    return None


def _log(turn: Turn, expert: str, reply: str) -> None:
    db.sessions.ensure(turn.session_id, turn.text, user_id=turn.user_id)
    db.sessions.log_turn(turn.session_id, "user", turn.text, False, expert=expert, user_id=turn.user_id)
    db.sessions.log_turn(turn.session_id, "model", reply, False, expert=expert, user_id=turn.user_id)


def expert_card(eid: str) -> Dict[str, Any]:
    """Who is answering, as the page shows it."""
    ex = EXPERTS[eid]
    return {"expert": eid, "expert_name": ex["name"], "expert_title": ex["title"],
            "palette": ex["palette"], "accent": ex["accent"]}


def _skill_reply(turn: Turn, eid: str, line: str, trace: Trace, label: str,
                 **extra: Any) -> Dict[str, Any]:
    """A shortcut's answer, in the same shape as a model's."""
    remember_trace(trace)
    return {
        "reply": line, "session_id": turn.session_id, "model": "local",
        "model_label": label,
        "latency_ms": 0, "prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0,
        "rules_applied_count": 0, "grounded": False,
        **expert_card(eid), "handoff": None, "signal": None, "sources": [], "memories_used": [],
        "withdrawn": [], "trace": trace.as_dict(),
        "quota": quota_snapshot(resolve_model(None, expert=eid)),
        **extra,
    }


# --------------------------------------------------------------------------- #
# 3. Route
# --------------------------------------------------------------------------- #

def route(turn: Turn, trace: Trace) -> Plan:
    """Pick the expert and the model. A turn with a picture or a document
    stays with the expert the person chose."""
    came_from = expert_or_default(turn.expert_req)
    pinned = turn.grounded or not turn.auto_route
    if pinned:
        expert, why = came_from, "pinned"
        scores: Dict[str, float] = {}
    else:
        depth = consult_depth(turn.session_id, came_from, user_id=turn.user_id)
        expert, margin, scores = route_expert(turn.text, came_from, depth=depth)
        why = f"scored (depth {depth}, margin {margin:.2f})"
    model = resolve_model(turn.model_req, expert=expert, think=turn.think, effort=turn.effort)
    trace.step("route", expert=expert, from_expert=came_from, why=why,
               model=model, effort=turn.effort,
               scores={k: round(v, 2) for k, v in sorted(
                   scores.items(), key=lambda kv: -kv[1])[:3]} or None)
    return Plan(expert=expert, came_from=came_from, model=model)


# --------------------------------------------------------------------------- #
# 4. Retrieve — by the planner, or by the guards
# --------------------------------------------------------------------------- #

# The planner is the default. It is skipped only where it cannot help and
# would cost a spoken turn a round trip.
PLANNER = os.getenv("AURORA_PLANNER", "1").strip().lower() not in ("0", "false", "no")
_CHATTY = re.compile(
    r"^(?:hi|hey|hello|hiya|yo|yes|no|yeah|nope|ok|okay|thanks|thank you|"
    r"sure|got it|cool|nice|bye|goodbye|good morning|good afternoon|good evening|good night)"
    r"(?:\s+(?:aurora|how are you(?:\s+doing)?(?:\s+today)?|how's it going|what's up))?[.!?]*$"
    r"|^(?:hey|hi|hello)\s*,?\s*(?:how\s+(?:are|r)\s+you(?:\s+doing)?(?:\s+today)?|how's it going|what's up)[.!?]*$",
    re.I,
)

# Turns that genuinely benefit from the planner's tool-selection loop in fast mode;
# plain conversation & knowledge questions skip the extra 1s planner round-trip.
_NEEDS_PLAN = re.compile(
    r"\b(report|document|pdf|file|uploaded|library|summary|write up|export|"
    r"meme|caption|crop|resize|avatar|profile pic|wallpaper|thumbnail|banner|"
    r"remind\w*|alarm|ping|nudge|alert|every (?:day|morning|evening|week|sunday|monday|tuesday|wednesday|thursday|friday|saturday)|"
    r"check in|schedule|follow up|play|put on|open|watch|music|song|video|youtube|"
    r"search|look up|google|remember|forget|advice|recommendation|"
    r"calorie|protein|macro|workout|symptom|medication|blood test|diagnosis)\b"
    r"|\b\d{1,2}:\d{2}\b",
    re.I,
)

# "Make a meme of this" arrives WITH the picture, and it is a job for a tool,
# not for the vision model that would otherwise answer an image turn.
_MAKE = re.compile(
    r"\b(meme|caption|gif|sticker|crop|resize|avatar|profile pic(?:ture)?|wallpaper|"
    r"thumbnail|banner|pdf|document|report|write (?:it |this )?up|export)\b", re.I)

# How much of an attached document the planner sees.
PLAN_DOC_CHARS = 8000

# Slow lookups (reference pictures) run here, beside the reply.
_background = cf.ThreadPoolExecutor(max_workers=4, thread_name_prefix="aurora-bg")


def should_plan(turn: Turn) -> bool:
    """Whether to let the model choose tools for this turn.

    Skipped for greetings/chitchat, plain image questions, and (in fast mode)
    pure conversation where a 1s planner LLM round-trip would only add lag."""
    if not PLANNER or not turn.text:
        return False
    if turn.has_image or turn.document is not None:
        return bool(_MAKE.search(turn.text))
    txt = turn.text.strip()
    if _CHATTY.match(txt):
        return False
    if turn.effort == "fast" and not _COMPOUND.search(txt) and not _NEEDS_PLAN.search(txt):
        return False
    return True


def _plan_request(turn: Turn) -> str:
    """The words, plus the start of any attached document: "summarise this"
    means nothing to a model that has not seen "this"."""
    body = ((turn.document or {}).get("text") or "").strip()
    if not body:
        return turn.text
    more = "" if len(body) <= PLAN_DOC_CHARS else f"\n[… {len(body) - PLAN_DOC_CHARS} more characters]"
    return (f"{turn.text}\n\n--- ATTACHED: {turn.doc_name} ---\n"
            f"{body[:PLAN_DOC_CHARS]}{more}\n--- END ---")


def _plan_history(turn: Turn) -> List[Dict[str, str]]:
    return [{"role": "user" if r["role"] == "user" else "assistant",
             "content": (r["content"] or "")[:400]}
            for r in db.sessions.history(turn.session_id, 4, user_id=turn.user_id)]


EFFORT_PLAN_STEPS: Dict[str, int] = {"fast": 2, "medium": 3, "deep": PLANNER_MAX_STEPS}
EFFORT_MEMORY_K: Dict[str, int] = {"fast": 3, "medium": 5, "deep": 8}
EFFORT_TEMP: Dict[str, Tuple[float, float]] = {
    "fast": (0.35, 0.80),
    "medium": (0.28, 0.65),
    "deep": (0.20, 0.50),
}


def plan_steps(turn: Turn, plan_: Plan, trace: Trace):
    """Let the model plan the turn and call its tools.

    A generator: yields a ("tool", record) event as each call starts and
    finishes, so the page can say "Calling Quill…", and returns the
    PlanResult. (A for-loop would drop that return value, hence next().)"""
    steps = plan_iter(_plan_request(turn), expert=plan_.expert,
                      session_id=turn.session_id, history=_plan_history(turn),
                      allowed=CHECK_IN_TOOLS if turn.scheduled else None,
                      max_steps=EFFORT_PLAN_STEPS.get(turn.effort, PLANNER_MAX_STEPS),
                      user_id=turn.user_id)
    while True:
        try:
            record = next(steps)
        except StopIteration as stop:
            return stop.value
        if record.get("stage") == "done":
            trace.step("tool", **{k: v for k, v in record.items() if k != "stage"})
        yield "tool", record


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
    """A Future that is already finished, so references the planner fetched
    and references fetched in the background are read the same way."""
    fut: cf.Future = cf.Future()
    fut.set_result(value)
    return fut


_FILE_FOLLOWUP = re.compile(
    r"\b(doc|document|file|pdf|uploaded|attached|attachment|page|section|"
    r"summary|summarize|summarise|explain|elaborate|sure|above|that|this|it)\b",
    re.I,
)


def _need_vision(turn: Turn) -> bool:
    return turn.has_image or (turn.document is not None and turn.document.get("kind") == "image")


def _prompt_chars(system_instruction: str, messages: List[Dict[str, Any]]) -> int:
    total = len(system_instruction or "")
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            total += sum(len(str(p.get("text") or "")) for p in content if isinstance(p, dict))
    return total


def retrieve_steps(turn: Turn, plan: Plan, trace: Trace, *, with_references: bool):
    """Gather what the answer needs: rules, memories, then either the
    planner's tool results or the guards' library and web search.

    A generator, so the streaming path can show each tool call as it runs;
    returns the Context. The person's own library is searched before the
    web: "what do my results say" means the file they uploaded."""
    ctx = Context(rules=fetch_rules(plan.expert, active_only=True, user_id=turn.user_id))
    mem_k = EFFORT_MEMORY_K.get(turn.effort, 5)
    ctx.memories = recall(plan.expert, turn.text, k=mem_k, user_id=turn.user_id) if turn.text else []

    planned = None
    if should_plan(turn):
        planned = yield from plan_steps(turn, plan, trace)
        _absorb_plan(ctx, planned)
    if planned is not None and not planned.failed:
        searched = "planner"
    else:
        if planned is not None:
            # Say so, or the model may claim to have made the meme it was asked for.
            ctx.observations = [{"tool": "tools", "result": {
                "ok": False, "error": "No tool could run this turn, so nothing was made, "
                                      "set or looked up. If asked to make or do something, "
                                      "say it could not be done just now."}}]
        # No plan, or the planner is down: search the library, then the web.
        ctx.sources = (library_search(turn.text, user_id=turn.user_id) if turn.user_id is not None
                       else library_search(turn.text)) if turn.text else []
        searched = "library" if ctx.sources else None
        # A check-in's text is our own prompt, not a question to search for;
        # it can still search through the planner's search_web tool.
        if turn.text and not turn.scheduled and not ctx.sources and wants_web(turn.text):
            ctx.sources = gather_sources(turn.text)
            searched = "web"

    # Follow-up questions about a document uploaded earlier in this chat session.
    if turn.document is None and turn.text and turn.session_id and not turn.scheduled:
        recent_rows = db.sessions.history(turn.session_id, 4, user_id=turn.user_id)
        recent_had_file = any(r.get("file_name") for r in recent_rows[-2:])
        allow_overview = recent_had_file or bool(_FILE_FOLLOWUP.search(turn.text))
        session_hits = search_session_docs(
            turn.session_id,
            turn.text,
            allow_overview=allow_overview,
            user_id=turn.user_id,
        )
        if session_hits:
            seen_urls = {s.get("url") for s in ctx.sources}
            new_hits = [h for h in session_hits if h.get("url") not in seen_urls]
            if new_hits:
                ctx.sources = new_hits + ctx.sources
                searched = "session_doc" if not searched else searched

    # Safety net: if the planner stopped without searching even though the
    # question clearly asks about live news/releases, or Deep mode is tackling a
    # factual/reference topic, ground it now.
    need_deep_search = (turn.effort == "deep" and not _CHATTY.match(turn.text.strip())
                        and wants_references(turn.text))
    if (turn.text and not turn.scheduled and not ctx.sources
            and (wants_web(turn.text) or need_deep_search)):
        ctx.sources = gather_sources(turn.text)
        if ctx.sources:
            searched = (searched + " + web") if searched else "web"

    # The web search connector: while it is on, every question is searched,
    # unless this turn has searched the web already.
    planner_searched = any(c["tool"] == "search_web" for c in (ctx.planned or {}).get("calls", []))
    web_enabled = connectors.is_on("web", user_id=turn.user_id) if turn.user_id is not None else connectors.is_on("web")
    if (turn.text and not turn.scheduled and web_enabled
            and searched != "web" and not planner_searched):
        found = yield from web_connector(turn.text, trace)
        seen = {s.get("url") for s in ctx.sources}
        ctx.sources += [s for s in found if s.get("url") not in seen]
        if found:
            searched = (searched + " + web") if searched else "web"

    # Advice already given is re-checked against what was just said: nobody
    # should keep following a dose that today's news has made unsafe.
    if turn.text and wants_reexamine(turn.text):
        ctx.withdrawn = reexamine_standing(turn.text, plan.expert, user_id=turn.user_id)

    # Pictures for a question about a thing load beside the reply, so they
    # never delay its first word.
    if (with_references and ctx.references is None and turn.text
            and not turn.has_image and wants_references(turn.text)):
        ctx.references = _background.submit(
            references_for, reference_subject(turn.text) or turn.text)

    touch_memories([m["id"] for m in ctx.memories])
    trace.step("retrieve", rules=len(ctx.rules), memories=len(ctx.memories),
               searched=searched, sources=len(ctx.sources),
               withdrawn=len(ctx.withdrawn), references=ctx.references is not None,
               tools=[c["tool"] for c in (ctx.planned or {}).get("calls", [])] or None)
    return ctx


def web_connector(text: str, trace: Trace):
    """Search the web for this question, for the web search connector.
    A generator, so the page shows "Searching the web…" while it runs;
    returns the sources."""
    shown = {"tool": "web_search", "doing": "Searching the web",
             "agent": None, "agent_name": None, "agent_title": None}
    yield "tool", {"stage": "start", **shown}
    began = time.perf_counter()
    try:
        found = gather_sources(text)
    except Exception:                             # the network, a slow site
        found = []
    ms = int((time.perf_counter() - began) * 1000)
    trace.step("connector", connector="web", sources=len(found), ms=ms)
    yield "tool", {"stage": "done", **shown, "ok": bool(found), "ms": ms}
    return found


def retrieve(turn: Turn, plan: Plan, trace: Trace, *, with_references: bool) -> Context:
    """retrieve_steps, run to the end without watching the tool calls."""
    steps = retrieve_steps(turn, plan, trace, with_references=with_references)
    while True:
        try:
            next(steps)
        except StopIteration as stop:
            return stop.value


# --------------------------------------------------------------------------- #
# 5. Compose — the context-engineering step
# --------------------------------------------------------------------------- #

def compose(turn: Turn, plan: Plan, ctx: Context, trace: Trace) -> Tuple[str, List[Any], float]:
    """Build the system instruction and the message list for this turn."""
    from aurora import accounts as _accounts
    connected = _accounts.connector_map(turn.user_id) if turn.user_id else None
    try:
        system_instruction = build_system_instruction(
            ctx.rules, has_image=_need_vision(turn),
            has_doc=(turn.document is not None and turn.document.get("kind") != "image"),
            expert=plan.expert, memories=ctx.memories, sources=ctx.sources,
            withdrawn=ctx.withdrawn, observations=ctx.observations,
            think=turn.think, effort=turn.effort,
            user_name=turn.user_name, user_focus=turn.user_focus,
            connected_accounts=connected)
    except TypeError:
        system_instruction = build_system_instruction(
            ctx.rules, has_image=_need_vision(turn),
            has_doc=(turn.document is not None and turn.document.get("kind") != "image"),
            expert=plan.expert, memories=ctx.memories, sources=ctx.sources,
            withdrawn=ctx.withdrawn, observations=ctx.observations)

    messages: List[Dict[str, Any]] = []
    for row in db.sessions.history(turn.session_id, HISTORY_WINDOW, user_id=turn.user_id):
        text = (row["content"] or "").strip()
        if row["role"] == "user":
            prefixes = []
            if row.get("file_name") and row["file_name"] not in text:
                fkind = str(row.get("file_kind") or "file").upper()
                prefixes.append(f"[Uploaded {fkind}: {row['file_name']}]")
            if row.get("has_image") and "[camera frame]" not in text:
                prefixes.append("[Attached camera photo]")
            if prefixes:
                text = " ".join(prefixes) + (f" {text}" if text else "")
        if text:
            messages.append(llm.user(text) if row["role"] == "user" else llm.assistant(text))
    history = len(messages)

    prompt = turn.text
    doc = turn.document
    if doc is not None and doc["kind"] in ("text", "docx"):
        # Text-like documents are prepended as structured context.
        prompt = (f"--- BEGIN DOCUMENT: {turn.doc_name} ---\n{doc['text']}\n"
                  f"--- END DOCUMENT ---\n\n{turn.text or 'Summarise this document.'}")
    elif not turn.text:
        prompt = ("Describe only what is visible in this camera snapshot."
                  if turn.has_image else f"Summarise the attached file {turn.doc_name}.")

    image = decode_image(str(turn.image_b64)) if turn.has_image else None
    attachment = (doc["inline"], doc["mime"]) if doc is not None and doc["inline"] is not None else None
    messages.append(llm.user(prompt, image=image, attachment=attachment))

    g_temp, u_temp = EFFORT_TEMP.get(turn.effort, (0.35, 0.80))
    temperature = g_temp if turn.grounded else u_temp
    trace.step("compose", history_turns=history, system_chars=len(system_instruction),
               temperature=temperature, effort=turn.effort,
               parts=1 + (image is not None) + (attachment is not None))
    return system_instruction, messages, temperature


# --------------------------------------------------------------------------- #
# 6. Act — stream the reply, failing over between models
# --------------------------------------------------------------------------- #

class ModelFailed(Exception):
    """No model could finish the reply."""

    def __init__(self, detail: str, attempts: List[str]):
        super().__init__(detail)
        self.detail = detail
        self.attempts = attempts


def stream_reply(chain: List[str], messages: List[Any], system: str, temperature: float,
                 effort: Optional[str] = None):
    """Stream the reply from the first model in `chain` that answers.

    A generator: yields ("delta", {"t": text}) events and returns
    {"model", "text", "usage", "attempts"}. A model that fails before writing
    anything is swapped for the next one, invisibly; one that fails halfway
    cannot be, without repeating itself, so that raises ModelFailed."""
    attempts: List[str] = []
    error = "Every model is busy right now — try again in a moment."
    for model in chain:
        attempts.append(model)
        pieces: List[str] = []
        usage = {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        try:
            kw = {"system": system, "temperature": temperature}
            if effort is not None:
                kw["effort"] = effort
            for piece, used in stream_model(model, messages, **kw):
                if piece:
                    pieces.append(piece)
                    yield "delta", {"t": piece}
                if used and used["total_tokens"]:
                    usage = used
        except Exception as exc:                      # network dependent
            error = friendly_error(exc, model)
            if pieces or not is_retryable(exc):
                raise ModelFailed(error, attempts)
            continue
        if pieces:
            return {"model": model, "text": "".join(pieces), "usage": usage,
                    "attempts": attempts}
    raise ModelFailed(error, attempts)


def references_now(ctx: Context, session_id: str) -> Tuple[Optional[Dict[str, Any]], Optional[cf.Future]]:
    """Reference pictures, if they are ready within 1.5s. If not, the
    still-running lookup is returned to be sent after the reply."""
    if ctx.references is None:
        return None, None
    try:
        found = ctx.references.result(timeout=1.5)
    except cf.TimeoutError:
        return None, ctx.references
    except Exception:
        return None, None
    if found:
        last_topic[session_id] = found["subject"]
    return found, None


def self_check(reply: str, ctx: Context, trace: Trace, effort: str = "medium") -> str:
    """The critic's correction for a grounded reply, or "" when the reply is
    fine, has nothing to be checked against, or the check ran out of time."""
    if not reply or not critic.needs_check(ctx.sources, ctx.observations):
        return ""
    # Fast mode stays snappy on open-web answers without tool claims or docs;
    # library files, tool actions, Medium, and Deep always get critic review.
    if (effort == "fast" and not ctx.observations
            and not any(s.get("via") == "library" for s in ctx.sources)):
        return ""
    started = time.perf_counter()
    try:
        verdict = _background.submit(critic.check_reply, reply, ctx.sources,
                                     ctx.observations).result(timeout=critic.CHECK_SECONDS)
    except Exception:                                 # timed out, or no model answered
        verdict = None
    ms = int((time.perf_counter() - started) * 1000)
    if verdict is None:
        trace.step("check", verdict=None, ms=ms)
        return ""
    ctx.checked = verdict
    trace.step("check", ok=verdict["ok"], problems=verdict["problems"], ms=ms)
    return "" if verdict["ok"] else spoken_text(verdict["correction"])


# --------------------------------------------------------------------------- #
# 7. Learn
# --------------------------------------------------------------------------- #

_mined_at: "OrderedDict[str, int]" = OrderedDict()
_mined_lock = threading.Lock()
_MINED_MAX = 512
MINE_EVERY = 2          # exchanges between extraction passes


def mine_memories_async(session_id: str, expert: str, user_id: Optional[int] = None) -> None:
    """Look for lasting facts about the person, in the background, at most
    every few turns."""
    def run():
        try:
            rows = db.sessions.history(session_id, 8, user_id=user_id)
            if len(rows) < 2:
                return
            seen = len(rows)
            mine_key = session_scope_key(session_id, user_id) or session_id
            with _mined_lock:
                if seen - _mined_at.get(mine_key, -99) < MINE_EVERY * 2:
                    return
                _mined_at[mine_key] = seen
                _mined_at.move_to_end(mine_key)
                while len(_mined_at) > _MINED_MAX:
                    _mined_at.popitem(last=False)
            extract_memories(expert, [(r["role"], r["content"] or "") for r in rows], user_id=user_id)
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


def learn_from_turn(session_id: str, expert: str, text: str,
                    rule_ids: List[int], user_id: Optional[int] = None) -> Optional[str]:
    """Read this message as feedback on the previous answer ("that's wrong",
    "thanks"), and adjust the rules that were active for it."""
    prev = db.sessions.history(session_id, 4, user_id=user_id)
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
    record_signal(session_id, expert, kind, weight, text, prev_ai, user_id=user_id)
    # Rules active on the previous turn are the ones being judged.
    reinforce(expert, rule_ids, positive=(kind == "positive"), weight=weight)
    mark_used(rule_ids)
    if kind != "positive":
        maybe_consolidate(expert, user_id=user_id)
    return kind


def learn(turn: Turn, plan: Plan, ctx: Context, reply: str, trace: Trace,
          *, signal: Optional[str]) -> None:
    """Write the turn down, then mine it — in that order, so the miner sees
    the exchange it is mining."""
    db.sessions.ensure(turn.session_id, turn.label, user_id=turn.user_id)
    db.sessions.log_turn(turn.session_id, "user", turn.label, turn.has_image,
                         file_name=turn.doc_name,
                         file_kind=turn.document["kind"] if turn.document else None,
                         expert=plan.expert, user_id=turn.user_id)
    db.sessions.log_turn(turn.session_id, "model", reply, False, expert=plan.expert,
                         user_id=turn.user_id)
    mine_memories_async(turn.session_id, plan.expert, user_id=turn.user_id)
    mine_standing_async(turn.session_id, plan.expert, user_id=turn.user_id)
    trace.step("learn", signal=signal, logged=True)


# --------------------------------------------------------------------------- #
# The two ways to run a turn
# --------------------------------------------------------------------------- #

def start_event(session_id: str, expert: str, model: str, model_label: str,
                handoff: Optional[str]) -> Dict[str, Any]:
    """The first streamed event: who is answering, so the page can show it."""
    return {"session_id": session_id, "model": model, "model_label": model_label,
            **expert_card(expert), "handoff": handoff}


def answer_payload(turn: Turn, plan: Plan, ctx: Context, trace: Trace, *,
                   reply: str, model: str, usage: Dict[str, Any], latency_ms: int,
                   signal: Optional[str], quota: Dict[str, Any],
                   references: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Everything the page gets with a finished reply, on either path."""
    doc = turn.document
    return {
        "reply": reply,
        "session_id": turn.session_id,
        "model": model,
        "model_label": pretty_model(model),
        "effort": turn.effort,
        "latency_ms": latency_ms,
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "total_tokens": usage.get("total_tokens", 0),
        "grounded": turn.grounded,
        "expert": plan.expert,
        "expert_name": EXPERTS[plan.expert]["name"],
        "handoff": plan.handoff,
        "signal": signal,
        "rules_applied_count": len(ctx.rules),
        "rules_active": [r["rule_text"] for r in ctx.rules],
        "memories_used": [m["text"] for m in ctx.memories],
        "withdrawn": ctx.withdrawn,
        "references": references,
        "sources": [{"n": i, "title": s.get("title"), "url": s.get("url"), "via": s.get("via")}
                    for i, s in enumerate(ordered_sources(ctx.sources), 1)],
        "view": ctx.view,
        "files": ctx.files or None,
        "reminder": ctx.reminder,
        "planned": ctx.planned,
        "checked": ctx.checked,
        "document": ({"name": turn.doc_name, "kind": doc["kind"], "pages": doc["pages"],
                      "chars": doc["chars"], "summary": doc["summary"]} if doc else None),
        "trace": trace.as_dict(),
        "quota": quota,
    }


def respond(turn: Turn) -> Dict[str, Any]:
    """The whole reply at once (/api/chat). Used for uploads and by the
    image studio."""
    trace = Trace(session_id=turn.session_id, user_id=turn.user_id)
    trace.step("perceive", chars=len(turn.text), image=turn.has_image,
               document=turn.document["kind"] if turn.document else None)

    done = shortcut(turn, trace)
    if done is not None:
        return done

    plan = route(turn, trace)
    ctx = retrieve(turn, plan, trace, with_references=False)
    system, messages, temperature = compose(turn, plan, ctx, trace)

    pchars = _prompt_chars(system, messages)
    need_vis = _need_vision(turn)
    use_native_doc = bool(turn.document and turn.document["inline"])
    try:
        result = generate(messages, plan.model, system=system, temperature=temperature,
                          expert=plan.expert, need_vision=need_vis,
                          native_doc=use_native_doc,
                          think=turn.think, effort=turn.effort,
                          prompt_chars=pchars)
    except Exception:
        doc = turn.document
        extracted = (doc or {}).get("text") or ""
        if not (use_native_doc and doc and doc.get("kind") == "pdf" and extracted.strip()):
            raise
        fallback_prompt = (
            f"--- BEGIN DOCUMENT: {turn.doc_name} ---\n{extracted}\n"
            f"--- END DOCUMENT ---\n\n{turn.text or 'Summarise this document.'}"
        )
        fallback_msgs = list(messages[:-1]) + [llm.user(fallback_prompt)]
        result = generate(fallback_msgs, plan.model, system=system, temperature=temperature,
                          expert=plan.expert, need_vision=False,
                          native_doc=False,
                          think=turn.think, effort=turn.effort,
                          prompt_chars=_prompt_chars(system, fallback_msgs))
    model = result.get("model_used", plan.model)
    trace.step("act", model=model, fell_back=model != plan.model,
               latency_ms=result["latency_ms"], tokens=result["total_tokens"])

    signal = learn_from_turn(turn.session_id, plan.expert, turn.text,
                             [r["id"] for r in ctx.rules], user_id=turn.user_id)
    reply = spoken_text(result["text"])
    correction = self_check(reply, ctx, trace, effort=turn.effort)
    if correction:
        reply += "\n\n" + correction
    learn(turn, plan, ctx, reply, trace, signal=signal)
    quota = bump_quota(model, result["total_tokens"])
    remember_trace(trace)

    alert = standing_alert(ctx.withdrawn)
    return answer_payload(turn, plan, ctx, trace,
                          reply=(alert + "\n\n" + reply) if alert else reply,
                          model=model, usage=result, latency_ms=result["latency_ms"],
                          signal=signal, quota=quota)


def stream(turn: Turn) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """The reply as it is written (/api/chat/stream), as (event, payload)
    pairs: start, tool..., delta..., done, and sometimes references.

    Streaming is for the voice: the page starts speaking the first sentence
    while the model is still writing the rest."""
    trace = Trace(session_id=turn.session_id, user_id=turn.user_id)
    trace.step("perceive", chars=len(turn.text), image=turn.has_image)

    done = shortcut(turn, trace)
    if done is not None:
        yield "start", start_event(turn.session_id, done["expert"], "local",
                                   done["model_label"], handoff=None)
        yield "delta", {"t": done["reply"]}
        yield "done", done
        return

    plan = route(turn, trace)
    # Sent before retrieval, so the page shows who is answering while tools run.
    yield "start", start_event(turn.session_id, plan.expert, plan.model,
                               pretty_model(plan.model), plan.handoff)

    ctx = yield from retrieve_steps(turn, plan, trace, with_references=True)
    system, messages, temperature = compose(turn, plan, ctx, trace)
    signal = learn_from_turn(turn.session_id, plan.expert, turn.text,
                             [r["id"] for r in ctx.rules], user_id=turn.user_id)
    mine_memories_async(turn.session_id, plan.expert, user_id=turn.user_id)

    # Withdrawn advice goes first, word for word, never paraphrased by a model.
    alert = standing_alert(ctx.withdrawn)
    alert = alert + "\n\n" if alert else ""
    if alert:
        yield "delta", {"t": alert}

    started = time.perf_counter()
    chain = candidate_models(plan.model, expert=plan.expert, need_vision=_need_vision(turn),
                             think=turn.think, effort=turn.effort,
                             prompt_chars=_prompt_chars(system, messages))
    try:
        answer = yield from stream_reply(chain, messages, system, temperature,
                                         effort=turn.effort)
    except ModelFailed as failed:
        trace.step("act", failed=failed.detail, attempts=failed.attempts)
        remember_trace(trace)
        yield "error", {"detail": failed.detail}
        return
    latency_ms = int((time.perf_counter() - started) * 1000)
    trace.step("act", model=answer["model"], attempts=answer["attempts"],
               fell_back=len(answer["attempts"]) > 1, latency_ms=latency_ms,
               tokens=answer["usage"]["total_tokens"])

    # Every reply is spoken, so markdown is stripped here rather than trusting
    # the model to leave it out.
    reply = spoken_text(alert + answer["text"]) or "I could not generate a response for that."
    # The critic's correction is said out loud, after the reply it corrects.
    correction = self_check(reply, ctx, trace, effort=turn.effort)
    if correction:
        yield "delta", {"t": "\n\n" + correction}
        reply += "\n\n" + correction
    learn(turn, plan, ctx, reply, trace, signal=signal)
    quota = bump_quota(answer["model"], answer["usage"]["total_tokens"])
    references, late = references_now(ctx, turn.session_id)
    remember_trace(trace)
    yield "done", answer_payload(turn, plan, ctx, trace, reply=reply, model=answer["model"],
                                 usage=answer["usage"], latency_ms=latency_ms,
                                 signal=signal, quota=quota, references=references)

    # Pictures still loading when the reply finished follow as their own event.
    if late is not None:
        try:
            found = late.result(timeout=8)
        except Exception:
            found = None
        if found:
            last_topic[turn.session_id] = found["subject"]
            yield "references", found


# --------------------------------------------------------------------------- #
# A turn started by the clock
# --------------------------------------------------------------------------- #

# A check-in may look things up, but not schedule more work or make files
# that nobody is there to download.
CHECK_IN_TOOLS = ("search_web", "search_documents", "recall_memory", "standing_advice",
                  "ask_specialist", "current_time", "list_reminders")

CHECK_IN_PROMPT = (
    "SCHEDULED CHECK-IN, {now}. The person is not talking to you right now: you "
    "are writing first, because they asked you to: \"{task}\". What they told you "
    "before: {said}. Write the message you send them: two or three short "
    "sentences that pick up something specific from that, and end with one "
    "question they can answer. Do not mention schedules, goals, or that this "
    "message was sent automatically.")


def check_in(goal: Dict[str, Any]) -> Dict[str, Any]:
    """Write the check-in for a goal whose time has come.

    The same route, retrieve, compose and check steps as a reply, so a
    check-in can use tools, memories and the conversation it came from. Only
    the start and the end differ: nobody said anything, so nothing is read
    as feedback, and the message waits in the goal until the page shows it."""
    session_id = goal["session_id"] or f"goal-{goal['id']}"
    uid = goal.get("user_id")
    # Their own recent words, quoted: a fast model picks up what it is shown.
    said = [r["content"][:200] for r in db.sessions.history(session_id, 12, user_id=uid)
            if r["role"] == "user" and r["content"] and r["content"] != goal["task"]][-3:]
    lt = time.localtime()
    now_str = f"{time.strftime('%A', lt)} {lt.tm_mday} {time.strftime('%B', lt)}, {time.strftime('%I:%M %p', lt).lstrip('0')}"
    prompt = CHECK_IN_PROMPT.format(task=goal["task"], now=now_str,
                                    said="; ".join(f'"{t}"' for t in said) or "nothing yet")
    turn = Turn(text=prompt, session_id=session_id,
                expert_req=goal["expert"], auto_route=False, user_id=uid, scheduled=True)
    trace = Trace(session_id=turn.session_id, user_id=uid)
    trace.step("perceive", scheduled_goal=goal["id"])

    plan = route(turn, trace)
    ctx = retrieve(turn, plan, trace, with_references=False)
    system, messages, temperature = compose(turn, plan, ctx, trace)
    result = generate(messages, plan.model, system=system, temperature=temperature,
                      expert=plan.expert)
    model = result.get("model_used", plan.model)
    trace.step("act", model=model, latency_ms=result["latency_ms"],
               tokens=result["total_tokens"])

    text = spoken_text(result["text"])
    correction = self_check(text, ctx, trace)
    if correction:
        text += " " + correction
    bump_quota(model, result["total_tokens"])
    remember_trace(trace)
    return {"text": text, "expert": plan.expert, "model": model}
