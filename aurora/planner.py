"""The planning loop: the model decides which tools to call, and keeps going
until it has what it needs.

    request + tool schemas  →  model asks for tool(s)  →  we run them
              ↑                                              │
              └──────────── results go back in ──────────────┘
    ...until the model asks for nothing more, or MAX_STEPS / MAX_SECONDS.

"Play something relaxing and remind me to stretch" is one sentence and two
tools, in an order no code decided.

Three design decisions:
  - The planner gathers, the expert speaks. The loop never writes the reply;
    the expert answers afterwards with the tool results in its prompt.
  - It runs on a fast model. Picking the right tool is an easy call.
  - It is bounded: a step budget, a time limit, and every call traced.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, List, Optional, Tuple

from aurora import tools as toolbox
from aurora.experts import EXPERTS
from aurora.llm import CATALOG, split_ref
from aurora.llm import client as llm_client

# Enough for "find it, check it, act on it"; too few to loop for long.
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
- ALWAYS call search_web when asked for live, recent, current, trending, or
  latest information: today's news, latest songs, latest movies, new releases,
  prices, scores, weather, or release dates. Never use search_web for simple
  calendar questions like "what is tomorrow" or "what is today's date" — use
  current_time or CURRENT CLOCK instead.
- A request to play, open or show something -> show_in_page.
- A request to be reminded once -> set_reminder.
- A request to be checked on, followed up or told something on a schedule
  ("check in every Sunday about my sleep", "ask me how my knee is in three
  days", "every morning give me the news") -> set_goal.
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
    def failed(self) -> bool:
        """No planner model answered, so the turn falls back to plain search."""
        return self.stopped == "unavailable" or self.stopped.startswith("error")


def planner_models() -> List[str]:
    """Models that can call tools (the catalogue's "tools" flag), fastest first."""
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


def _opening_messages(text: str, expert: str,
                      history: Optional[List[Dict[str, str]]]) -> List[Dict[str, Any]]:
    """The brief, the last few turns, and the request."""
    who = EXPERTS.get(expert, EXPERTS["allrounder"])
    brief = PLANNER_BRIEF.format(today=time.strftime("%A %d %B %Y, %H:%M"),
                                 agent=who["name"], field=who["title"].lower())
    return ([{"role": "system", "content": brief}]
            + (history or [])[-4:]
            + [{"role": "user", "content": text}])


def _ask(models: List[str], messages: List[Dict[str, Any]], schemas: List[Dict[str, Any]]):
    """One planning step: ask the first model in `models` that answers, and
    return (model, message). A model that fails is dropped from the list so
    later steps do not wait on it again. Raises if none answer."""
    error: Exception = RuntimeError("no planner model")
    while models:
        ref = models[0]
        provider, model_id = split_ref(ref)
        try:
            resp = llm_client(provider).chat.completions.create(
                model=model_id, messages=messages, tools=schemas,
                tool_choice="auto", temperature=0)
            return ref, (resp.choices[0].message if resp.choices else None)
        except Exception as exc:
            error = exc
            models.pop(0)
    raise error


def _call_tool(call: Any, expert: str, session_id: str,
               user_id: Optional[int] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Run one tool the model asked for. Returns (result, record for the trace)."""
    name, arguments = call.function.name, call.function.arguments
    began = time.perf_counter()
    if user_id is not None:
        result = toolbox.dispatch(name, arguments, expert=expert, session_id=session_id, user_id=user_id)
    else:
        result = toolbox.dispatch(name, arguments, expert=expert, session_id=session_id)
    record = {"stage": "done", "tool": name, "arguments": arguments[:200],
              "ms": int((time.perf_counter() - began) * 1000),
              "ok": "error" not in result and result.get("ok") is not False,
              **toolbox.presentation(name, arguments)}
    return result, record


def plan_iter(text: str, *, expert: str, session_id: str,
              history: Optional[List[Dict[str, str]]] = None,
              allowed: Optional[Collection[str]] = None,
              max_steps: Optional[int] = None,
              user_id: Optional[int] = None):
    """The loop as a generator: yields a record as each tool call starts and
    finishes, so the page can say what it is waiting on, and returns the
    PlanResult.

    `allowed` narrows the agent's tools further (a scheduled check-in may
    look things up, but not schedule more work).

    Never raises: if planning fails, the turn is simply answered without tools."""
    out = PlanResult()
    models = planner_models()
    if not models:
        out.stopped = "unavailable"
        return out

    messages = _opening_messages(text, expert, history)
    names = [n for n in toolbox.tools_for(expert) if allowed is None or n in allowed]
    schemas = toolbox.schemas(names)                         # each agent gets its own tools
    started = time.perf_counter()
    out.stopped = "budget"                                   # unless the loop ends sooner
    step_limit = max(1, min(MAX_STEPS, int(max_steps))) if max_steps is not None else MAX_STEPS
    seen_calls: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for step in range(step_limit):
        if time.perf_counter() - started > MAX_SECONDS:
            out.stopped = "timeout"
            break
        try:
            out.model, message = _ask(models, messages, schemas)
        except Exception as exc:
            out.stopped = f"error: {type(exc).__name__}"
            break
        calls = list(getattr(message, "tool_calls", None) or [])
        if not calls:
            out.stopped = "done"                # the model wants nothing more
            break

        messages.append({"role": "assistant", "content": message.content or "",
                         "tool_calls": [{"id": c.id, "type": "function",
                                         "function": {"name": c.function.name,
                                                      "arguments": c.function.arguments}}
                                        for c in calls]})
        for call in calls:
            sig = (call.function.name, re.sub(r"\s+", " ", (call.function.arguments or "").strip()))
            # Announced before it runs: "Calling Quill…" only helps while Quill is writing.
            yield {"stage": "start", "tool": call.function.name,
                   **toolbox.presentation(call.function.name, call.function.arguments)}
            if sig in seen_calls:
                result = seen_calls[sig]
                record = {"stage": "done", "tool": call.function.name,
                          "arguments": (call.function.arguments or "")[:200], "ms": 0,
                          "ok": "error" not in result and result.get("ok") is not False,
                          **toolbox.presentation(call.function.name, call.function.arguments)}
            else:
                result, record = _call_tool(call, expert, session_id, user_id=user_id)
                seen_calls[sig] = result
                _absorb(out, call.function.name, result)
            out.calls.append(record)
            yield record
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "name": call.function.name, "content": toolbox.for_model(result)})
        out.steps = step + 1

    return out


def _absorb(out: PlanResult, name: str, result: Dict[str, Any]) -> None:
    """File a tool result where the rest of the turn looks for it: passages
    become citable sources, a view is shown on the page, a file is offered
    for download, and every result is an observation for the prompt."""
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
    """What the answering model is told about the tools that ran, framed as
    done: "shall I set that reminder?" about one already set is a bad reply."""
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
        # The file is the answer: don't re-type it into the chat and read it aloud.
        text += ("\n\nA FILE WAS MADE THIS TURN and the page is already showing it with "
                 "a download button. Reply in ONE or TWO short sentences: what you made "
                 "and what it covers, in plain words. Do NOT reproduce its contents, do "
                 "not list its sections, do not count its bullets or tables, and do not "
                 "offer to make it — it exists.")
    return text


# Tools whose result is a file the page shows; see observations_block.
MADE_BY_TOOL = frozenset({"make_document", "edit_document", "make_meme", "reshape_image"})
