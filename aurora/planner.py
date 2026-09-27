"""The planning loop: the model decides which tools to call, and keeps going
until it has what it needs.

    ┌──────────────────────────────────────────────┐
    │  model sees: the request + the tool schemas  │
    │        ↓                                     │
    │  asks for tool(s)  ──→  we run them          │
    │        ↑                    ↓                │
    │        └──── observations ──┘   (up to MAX_STEPS)
    │        ↓                                     │
    │  asks for nothing more → planning is done    │
    └──────────────────────────────────────────────┘

This is the part where the *model* is the orchestrator rather than the code.
"Play something relaxing and remind me to stretch in twenty minutes" is one
sentence and two tools, in an order nobody hard-coded.

Three deliberate decisions:

**The planner gathers; the expert speaks.** The loop stops as soon as the
model wants no more tools — it never writes the final reply. The answer is
still streamed afterwards by the specialist, with the observations in
context, so the persona, the consultation protocol and the voice latency
are all unchanged by planning.

**It runs on a fast model, not the best one.** Choosing `search_documents`
over `search_web` is an easy call; a 600ms model makes it as well as a 2s
one, and the turn pays for the loop twice over if it picks wrong.

**It is bounded and observable.** A step budget, a wall clock, and every
call written to the trace. An agent that can loop is an agent that can loop
for ever, and the honest answer to "what stops it?" should be a number.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from aurora import tools as toolbox
from aurora.llm import CATALOG, split_ref
from aurora.llm import client as llm_client

# The budget. Four steps is enough for "find it, check it, act on it" and
# short enough that a confused model cannot spend a spoken turn thinking.
MAX_STEPS = 4
MAX_SECONDS = 12.0

PLANNER_BRIEF = """You are the planning step for {agent}, {field}, one of five specialists
in a voice assistant. You do NOT write the reply.

Decide which tools — if any — are needed to answer well, call them, and stop
as soon as you have enough. Another model writes the answer from what you
gather.

Rules:
- Most turns need NO tools. Conversation, opinions, advice and general
  knowledge are answered without them. Calling nothing is a good answer.
- "my results", "my report", "the file I sent" -> search_documents.
- Only search_web for things that change: today's news, prices, scores,
  a release date. Never for general knowledge you already have.
- A request to play, open or show something -> show_in_page.
- A request to be reminded -> set_reminder.
- Asked for a document, PDF, report, write-up or something to print or keep
  -> make_document. You must pass the whole body as markdown: write it, do
  not describe it. Asked to change pages of an uploaded PDF -> edit_document.
- Asked for a meme, a caption on a picture, a crop, an avatar or a wallpaper
  -> make_meme or reshape_image. They act on the picture already in this
  conversation; you do not need to be given it.
- Part of the request belonging to another field -> ask_specialist, once,
  with that part spelled out in full; they cannot see this conversation.
  You are {agent} ({field}). Nutrition, protein and training belong to
  fitness; symptoms, medication and test results to health; stress, sleep
  and anxiety to mindful; explaining a subject to teacher. Answering outside
  your own field without asking is the mistake to avoid.
- Never call the same tool twice with the same arguments.
- Today is {today}."""


@dataclass
class PlanResult:
    """What the loop gathered, in the shapes the rest of the turn expects."""
    observations: List[Dict[str, Any]] = field(default_factory=list)
    sources: List[Dict[str, Any]] = field(default_factory=list)
    references: Optional[Dict[str, Any]] = None
    view: Optional[Dict[str, Any]] = None
    files: List[Dict[str, Any]] = field(default_factory=list)
    calls: List[Dict[str, Any]] = field(default_factory=list)
    steps: int = 0
    model: Optional[str] = None
    stopped: str = "done"          # done | budget | timeout | unavailable | error

    @property
    def used_tools(self) -> bool:
        return bool(self.calls)


def planner_models() -> List[str]:
    """Tool-capable models, fastest first.

    Not every free model can do this: the fastest one in the catalogue
    answers a tools request with a 400, which is exactly the kind of thing
    a capability flag exists for."""
    refs = [ref for ref, spec in CATALOG.items()
            if spec.get("tools") and split_ref(ref)[0] != "gemini"]
    ready = []
    for ref in sorted(refs, key=lambda r: CATALOG[r].get("rank", 99)):
        try:
            llm_client(split_ref(ref)[0])
        except Exception:
            continue
        ready.append(ref)
    return ready


def plan(text: str, *, expert: str, session_id: str,
         history: Optional[List[Dict[str, str]]] = None,
         on_step: Optional[Any] = None) -> PlanResult:
    """Run the loop to completion. Callers that want to *show* the steps as
    they happen use `plan_iter` instead."""
    steps = plan_iter(text, expert=expert, session_id=session_id, history=history)
    while True:
        try:
            record = next(steps)
        except StopIteration as stop:
            return stop.value
        if on_step and record.get("stage") == "done":
            on_step(record)


def plan_iter(text: str, *, expert: str, session_id: str,
              history: Optional[List[Dict[str, str]]] = None):
    """The loop as a generator: yields one record per tool call as it lands,
    and returns the PlanResult.

    A tool can take a second and a half. A person staring at a silent page
    for that long assumes it is broken, so the page is told what is being
    waited on — which it can only be if the loop reports as it goes.

    Never raises: a planner that fails is a turn answered without tools,
    which is the behaviour this project had before it existed."""
    out = PlanResult()
    chain = planner_models()
    if not chain:
        out.stopped = "unavailable"
        return out

    today = time.strftime("%A %d %B %Y, %H:%M")
    from aurora.experts import EXPERTS
    who = EXPERTS.get(expert, EXPERTS["allrounder"])
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": PLANNER_BRIEF.format(
            today=today, agent=who["name"], field=who["title"].lower())}]
    messages += (history or [])[-4:]
    messages.append({"role": "user", "content": text})

    # Each agent is offered its own tools, not the whole cupboard.
    schemas = toolbox.schemas(toolbox.tools_for(expert))
    started = time.perf_counter()
    ref = chain[0]
    out.model = ref

    for step in range(MAX_STEPS):
        if time.perf_counter() - started > MAX_SECONDS:
            out.stopped = "timeout"
            break
        try:
            provider, mid = split_ref(ref)
            resp = llm_client(provider).chat.completions.create(
                model=mid, messages=messages, tools=schemas,
                tool_choice="auto", temperature=0)
        except Exception as exc:
            # Try the next tool-capable model once, then give up quietly.
            nxt = chain[chain.index(ref) + 1] if ref in chain[:-1] else None
            if nxt:
                ref, out.model = nxt, nxt
                continue
            out.stopped = f"error: {type(exc).__name__}"
            break

        message = resp.choices[0].message if resp.choices else None
        calls = list(getattr(message, "tool_calls", None) or [])
        if not calls:
            out.stopped = "done"
            break

        messages.append({
            "role": "assistant", "content": message.content or "",
            "tool_calls": [{"id": c.id, "type": "function",
                            "function": {"name": c.function.name,
                                         "arguments": c.function.arguments}} for c in calls]})

        for call in calls:
            name = call.function.name
            shown = toolbox.presentation(name, call.function.arguments)
            # Said BEFORE the call runs: "Calling Quill…" is only useful while
            # Quill is still writing. A record that only arrives afterwards
            # can tick, but it can never spin.
            yield {"stage": "start", "tool": name, **shown}
            began = time.perf_counter()
            result = toolbox.dispatch(name, call.function.arguments,
                                      expert=expert, session_id=session_id)
            took = int((time.perf_counter() - began) * 1000)
            _absorb(out, name, result)
            record = {"stage": "done", "tool": name,
                      "arguments": call.function.arguments[:200],
                      "ms": took, "ok": "error" not in result and result.get("ok") is not False,
                      **shown}
            out.calls.append(record)
            yield record
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "name": name, "content": toolbox.for_model(result)})
        out.steps = step + 1
    else:
        out.stopped = "budget"

    return out


def _absorb(out: PlanResult, name: str, result: Dict[str, Any]) -> None:
    """File a tool result where the rest of the turn will look for it.

    Retrieved passages become sources so they are cited by the same
    machinery as a guard-driven search; a view payload becomes something the
    page plays; everything else is an observation the answer can use."""
    tool = toolbox.TOOLS.get(name)
    kind = tool.produces if tool else "observation"
    if kind == "sources":
        found = result.get("passages") or result.get("sources") or []
        out.sources.extend(found)
    elif kind == "references" and result.get("_references"):
        out.references = result["_references"]
    elif kind == "view" and result.get("_view"):
        out.view = result["_view"]
    elif kind == "file" and result.get("_file"):
        out.files.append(result["_file"])
    shown = {k: v for k, v in result.items() if not k.startswith("_")}
    out.observations.append({"tool": name, "result": shown})


def observations_block(observations: List[Dict[str, Any]]) -> str:
    """What the answering model is told about the tools that ran.

    Framed as things that have *already happened*, because they have: a
    reminder set here is in the database before the reply is written, and a
    model that says "shall I set that for you?" about a reminder it already
    set is worse than one that never had tools."""
    if not observations:
        return ""
    lines = []
    for ob in observations:
        body = toolbox.for_model(ob["result"])
        lines.append(f"- {ob['tool']}: {body}")
    text = ("TOOL RESULTS — these actions have ALREADY been carried out and these "
            "lookups have ALREADY returned. Answer from them. Do not offer to do "
            "what is already done, and do not invent detail they do not contain:\n"
            + "\n".join(lines))
    made = [ob for ob in observations
            if ob["tool"] in MADE_BY_TOOL and ob["result"].get("ok")]
    if made:
        # The file is the answer. A reply that re-types a whole PDF into the
        # chat, then reads it aloud, turns a two-second deliverable into a
        # two-minute monologue.
        text += ("\n\nA FILE WAS MADE THIS TURN and the page is already showing it with "
                 "a download button. Reply in ONE or TWO short sentences: what you made "
                 "and what it covers, in plain words. Do NOT reproduce its contents, do "
                 "not list its sections, do not count its bullets or tables, and do not "
                 "offer to make it — it exists.")
    return text


# Tools whose result is a file the page shows; see observations_block.
MADE_BY_TOOL = frozenset({"make_document", "edit_document", "make_meme", "reshape_image"})
