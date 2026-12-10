"""Tools the model can call: a JSON schema the model sees, and a Python
function it does not. This is the only place the model's choices turn into
actions, and three rules keep that safe:

1. The schema is the whole interface. Session and expert ids come from the
   server, never from the model, so it cannot reach another session's data.
2. A tool never raises. A failure comes back as a result the model can read
   ("no documents matched") and react to.
3. Nothing leaves the machine from here. A message or calendar entry is only
   prepared; the person confirms it on the page.
"""

from __future__ import annotations

import datetime as dt
import json
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from aurora.experts import EXPERTS
from aurora.llm import candidate_models, run_model
from aurora.memory import recall
from aurora.skills.authoring import edit_pdf as _edit_pdf, last_pdf, make_document as _make_document
from aurora.skills.imaging import last_image, make_meme as _make_meme, reshape as _reshape
from aurora.skills.goals import goal_add
from aurora.skills.library import library_search, library_list
from aurora.skills.media import resolve_view, view_payload
from aurora.skills.references import references_for
from aurora.skills.reminders import (parse_reminder, reminder_add,
                                     reminder_list, say_when)
from aurora.skills.standing import standing_open
from aurora.skills.web import gather_sources

# How much of a tool result is worth showing the model. Whole documents in
# the loop crowd out the conversation and buy nothing: the model is deciding
# what to do next, not writing the final answer from these bytes.
RESULT_CHARS = 1200


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: Dict[str, Any]
    run: Callable[..., Any]
    # Results that are really retrieved context are merged into the turn's
    # sources so the existing citation machinery numbers and cites them.
    produces: str = "observation"      # observation | sources | references | view | file
    # What the page says while this runs, and whose badge it shows. A person
    # watching a three-second pause deserves to know what it is waiting for.
    doing: str = "Working"
    by: Optional[str] = None           # expert id, when another agent does it

    def schema(self) -> Dict[str, Any]:
        return {"type": "function",
                "function": {"name": self.name,
                             "description": self.description,
                             "parameters": self.parameters}}


def _obj(**props: Any) -> Dict[str, Any]:
    required = [k for k, v in props.items() if v.pop("required", False)]
    return {"type": "object", "properties": props, "required": required}


def _str(desc: str, required: bool = False) -> Dict[str, Any]:
    return {"type": "string", "description": desc, "required": required}


# --------------------------------------------------------------------------- #
# The tools
# --------------------------------------------------------------------------- #

# Per-call authenticated user id, set in dispatch() so multi-tenant DB queries
# isolate each user while keeping parameterless test stubs compatible.
_TOOL_USER_ID: ContextVar[Optional[int]] = ContextVar("aurora_tool_uid", default=None)


def _search_documents(query: str, *, expert: str, session_id: str) -> Dict[str, Any]:
    uid = _TOOL_USER_ID.get()
    hits = library_search(query, user_id=uid) if uid is not None else library_search(query)
    if not hits:
        docs = library_list(user_id=uid) if uid is not None else library_list()
        names = [d["name"] for d in docs][:8]
        return {"found": 0,
                "note": ("Nothing in the library matched. Documents available: "
                         + (", ".join(names) if names else "none uploaded yet."))}
    return {"found": len(hits), "passages": hits}


def _search_web(query: str, *, expert: str, session_id: str) -> Dict[str, Any]:
    found = gather_sources(query)
    if not found:
        return {"found": 0, "note": "No usable results — say so rather than guessing."}
    return {"found": len(found), "sources": found}


def _recall_memory(query: str, *, expert: str, session_id: str) -> Dict[str, Any]:
    uid = _TOOL_USER_ID.get()
    rows = recall(expert, query, user_id=uid) if uid is not None else recall(expert, query)
    return {"found": len(rows),
            "memories": [r["text"] for r in rows],
            "note": ("These are notes from EARLIER conversations. Never present one "
                     "as something said today.")}


def _set_reminder(subject: str, when: str, *, expert: str, session_id: str) -> Dict[str, Any]:
    """The model supplies the words; the deterministic parser resolves the
    time. A model that computes "in two hours" itself gets it wrong often
    enough to matter, and this way the hard part stays testable."""
    parsed = parse_reminder(f"remind me to {subject} {when}")
    if not parsed:
        return {"ok": False,
                "note": f"Could not work out a time from {when!r}. Ask for a clearer time."}
    uid = _TOOL_USER_ID.get()
    saved = (reminder_add(parsed["subject"], parsed["due_at"], expert, session_id, user_id=uid)
             if uid is not None
             else reminder_add(parsed["subject"], parsed["due_at"], expert, session_id))
    return {"ok": True, "subject": saved["subject"], "due_at": saved["due_at"],
            "spoken": say_when(saved["due_at"]), "id": saved.get("id")}


def _set_goal(request: str, when: str = "", *, expert: str, session_id: str) -> Dict[str, Any]:
    """Something to follow up on by itself, later or on a schedule. Like a
    reminder, the model passes the person's words and the code parses them."""
    uid = _TOOL_USER_ID.get()
    made = (goal_add(request, when, expert, session_id, user_id=uid)
            if uid is not None
            else goal_add(request, when, expert, session_id))
    if not made["ok"]:
        return {"ok": False, "note": made["note"]}
    return {"ok": True, "schedule": made["schedule"], "first": made["first"], "id": made["id"],
            "note": "Saved. You will write the check-in yourself when the time comes."}


def _list_reminders(*, expert: str, session_id: str) -> Dict[str, Any]:
    uid = _TOOL_USER_ID.get()
    items = reminder_list(user_id=uid) if uid is not None else reminder_list()
    return {"count": len(items),
            "reminders": [{"subject": r["subject"], "due_at": r["due_at"]} for r in items[:12]]}


def _show_in_page(request: str, *, expert: str, session_id: str) -> Dict[str, Any]:
    """Play, open, search — resolved to a payload the page renders itself.

    The model passes the request in the person's own words; the deterministic
    resolver decides what it means. That keeps every URL this can reach
    inside code the model cannot influence."""
    wants = resolve_view(request)
    if not wants:
        return {"ok": False, "note": f"Nothing playable or openable in {request!r}."}
    uid = _TOOL_USER_ID.get()
    view = view_payload(wants, session_id, user_id=uid) if uid is not None else view_payload(wants, session_id)
    if not view.get("ok"):
        return {"ok": False, "note": view.get("say") or "That could not be opened."}
    return {"ok": True, "kind": view.get("kind"), "say": view.get("say"), "_view": view}


def _lookup_references(subject: str, *, expert: str, session_id: str) -> Dict[str, Any]:
    got = references_for(subject)
    if not got:
        return {"found": 0, "note": "No open-licensed pictures found for that."}
    return {"found": len(got.get("images") or []), "subject": got.get("subject"),
            "extract": (got.get("extract") or "")[:600], "_references": got}


def _standing_advice(*, expert: str, session_id: str) -> Dict[str, Any]:
    uid = _TOOL_USER_ID.get()
    items = standing_open(expert, user_id=uid) if uid is not None else standing_open(expert)
    return {"count": len(items),
            "advice": [{"statement": i["statement"], "kind": i["kind"],
                        "invalidators": i.get("invalidators")} for i in items[:10]],
            "note": "What you have already committed this person to. Do not contradict it silently."}


# A consulted specialist answers with its own persona but no tools, so one
# agent can never call another that calls another.
CONSULT_FRAME_FOR_PEER = (
    " RIGHT NOW you are not in a consultation. A colleague — another specialist "
    "in the same practice — has sent you one question about someone they are "
    "with. Answer the colleague, not the person. Two or three sentences, the "
    "specific thing they asked for. You may NOT ask anything back: they cannot "
    "reply, and an unanswered question is worth nothing to them. Where a detail "
    "would change your answer, give the general guidance and name the "
    "assumption you made — 'for an average adult, roughly X; less if they are "
    "small or unwell'. If the question is outside your field, say so in a line.")


def _ask_specialist(specialist: str, question: str, *,
                    expert: str, session_id: str) -> Dict[str, Any]:
    """Hand one question to another specialist and bring back their answer.

    This is the delegation that makes the five personas five *agents*: each
    has its own protocol, its own model chain and its own tools, and a
    question outside one's field can be answered by the one whose field it
    is — inside a single turn, without the person being handed around."""
    target = (specialist or "").strip().lower()
    if target not in EXPERTS:
        return {"error": f"No specialist called {specialist!r}. "
                         f"Available: {', '.join(k for k in EXPERTS if k not in ('allrounder', 'scribe', 'studio'))}."}
    if target == expert:
        return {"error": "That is you. Answer it yourself."}
    # Persona, not protocol: PROTOCOLS is a script for consulting a person —
    # gather first, one question at a time — and it makes a peer answer with
    # "what is your height and weight?", which helps nobody.
    system = EXPERTS[target]["persona"] + CONSULT_FRAME_FOR_PEER
    chain = candidate_models(None, expert=target)
    last = ""
    for ref in chain[:2]:
        try:
            text, _usage = run_model(ref, question, system=system,
                                     temperature=0.4)
            if text.strip():
                return {"specialist": EXPERTS[target]["name"], "field": EXPERTS[target]["title"],
                        "answer": text.strip()[:900], "model": ref}
        except Exception as exc:
            last = f"{type(exc).__name__}: {str(exc)[:90]}"
    return {"error": f"{EXPERTS[target]['name']} could not be reached. {last}"}


def _make_doc(title: str, markdown: str, format: str = "pdf", *,
              expert: str, session_id: str) -> Dict[str, Any]:
    """Write a document and hand back something the page can download."""
    if len((markdown or "").strip()) < 40:
        return {"ok": False, "retry": True,
                "note": "The markdown argument was empty or a stub, so nothing was "
                        "written. Call make_document again with the FULL document in "
                        "`markdown`: '## Heading' lines, real paragraphs and bullets "
                        "— several hundred characters of actual content, composed by "
                        "you. Do not describe what the document would say; write it."}
    uid = _TOOL_USER_ID.get()
    try:
        made = (_make_document(title or "Document", markdown, format, user_id=uid)
                if uid is not None
                else _make_document(title or "Document", markdown, format))
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    # What is actually in it, so the reply describes the file that exists
    # rather than a nicer one — an early version called a text-only PDF
    # "illustrated".
    from aurora.skills.authoring import parse_blocks
    blocks = parse_blocks(markdown)
    headings = [v for k, v in blocks if k in ("h1", "h2", "h3")][:8]
    return {"ok": True, "name": made["name"], "kind": made["kind"],
            "bytes": made["bytes"], "_file": made,
            "contains": {"sections": headings,
                         "tables": sum(1 for k, _ in blocks if k == "table"),
                         "bullets": sum(1 for k, _ in blocks if k in ("li", "oli")),
                         "images": 0},
            "note": "Made, and the page is showing a download for it. `contains` is "
                    "for your accuracy only — it has nothing that is not listed there, "
                    "no pictures — but do not recite counts to the person."}


def _edit_document(operation: str, pages: str = "", *,
                   expert: str, session_id: str) -> Dict[str, Any]:
    """Page operations on the PDF this session last uploaded."""
    uid = _TOOL_USER_ID.get()
    raw = last_pdf(session_id, user_id=uid) if uid is not None else last_pdf(session_id)
    if not raw:
        return {"ok": False, "note": "No PDF has been uploaded in this conversation. "
                                     "Ask them to attach one."}
    try:
        made = (_edit_pdf(raw, operation=operation, pages=pages, user_id=uid)
                if uid is not None
                else _edit_pdf(raw, operation=operation, pages=pages))
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    if made.get("error"):
        return {"ok": False, "note": made["error"]}
    return {"ok": True, "name": made["name"], "pages": made.get("pages"),
            "from_pages": made.get("from_pages"), "_file": made,
            "note": "Edited copy is ready to download. The original is untouched."}


def _meme(top: str = "", bottom: str = "", *,
          expert: str, session_id: str) -> Dict[str, Any]:
    uid = _TOOL_USER_ID.get()
    raw = last_image(session_id, user_id=uid) if uid is not None else last_image(session_id)
    if not raw:
        return {"ok": False, "note": "There is no picture in this conversation yet. "
                                     "Ask them to take one with the camera or upload one."}
    if not (top or bottom):
        return {"ok": False, "note": "A meme needs a caption — pass top, bottom or both."}
    try:
        made = (_make_meme(raw, top=top, bottom=bottom, user_id=uid)
                if uid is not None
                else _make_meme(raw, top=top, bottom=bottom))
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    return {"ok": True, "name": made["name"], "_file": made, "_image": made,
            "note": "The meme is made and shown in the page."}


def _reshape_image(shape: str = "square", *,
                   expert: str, session_id: str) -> Dict[str, Any]:
    uid = _TOOL_USER_ID.get()
    raw = last_image(session_id, user_id=uid) if uid is not None else last_image(session_id)
    if not raw:
        return {"ok": False, "note": "No picture in this conversation yet."}
    try:
        made = (_reshape(raw, preset=shape, user_id=uid)
                if uid is not None
                else _reshape(raw, preset=shape))
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    if made.get("error"):
        return {"ok": False, "note": made["error"]}
    return {"ok": True, "name": made["name"], "size": made.get("size"),
            "_file": made, "_image": made, "note": "Cropped and ready in the page."}


def _current_time(*, expert: str, session_id: str) -> Dict[str, Any]:
    now = dt.datetime.now()
    clock = now.strftime("%I:%M %p").lstrip("0").lower()
    return {"iso": now.isoformat(timespec="minutes"),
            "spoken": f"{now.strftime('%A %d %B %Y')}, {clock}"}


TOOLS: Dict[str, Tool] = {t.name: t for t in [
    Tool("search_documents",
         "Search the documents this person has uploaded (reports, results, notes). "
         "Always try this before search_web when the question mentions 'my' anything.",
         _obj(query=_str("What to look for, in plain words.", required=True)),
         _search_documents, produces="sources",
         doing="Reading your documents"),

    Tool("search_web",
         "Search the live web. Only for things that change or that you cannot know: "
         "today's news, prices, scores, a recent release. Never for general knowledge.",
         _obj(query=_str("The search query.", required=True)),
         _search_web, produces="sources", doing="Searching the web"),

    Tool("recall_memory",
         "Look up what is known about this person from earlier conversations.",
         _obj(query=_str("The subject to recall, e.g. 'medication' or 'training'.",
                         required=True)),
         _recall_memory, doing="Remembering"),

    Tool("set_reminder",
         "Set a reminder. Use the person's own words for the time; they are parsed here.",
         _obj(subject=_str("What to remind them to do, e.g. 'take the antibiotics'.",
                           required=True),
              when=_str("When, in their words: 'tonight at 9', 'in two hours', "
                        "'tomorrow morning'.", required=True)),
         _set_reminder, doing="Setting the reminder"),

    Tool("set_goal",
         "Follow up by yourself, later or on a schedule: check in, ask how something "
         "went, or send something regularly. For a one-off note at a time, use "
         "set_reminder instead.",
         _obj(request=_str("What to follow up on, in their words, e.g. 'check how my "
                           "sleep has been'.", required=True),
              when=_str("When, in their words: 'every Sunday evening', 'every morning', "
                        "'in three days'.", required=True)),
         _set_goal, doing="Scheduling the follow-up"),

    Tool("list_reminders", "Everything currently on this person's reminder list.",
         _obj(), _list_reminders, doing="Checking your reminders"),

    Tool("show_in_page",
         "Play or open something in the page beside the conversation: a song, a video, "
         "a website, a map, a calendar event. Pass the request in the person's words.",
         _obj(request=_str("The request, e.g. 'play beautiful now by zedd' or "
                           "'open wikipedia'.", required=True)),
         _show_in_page, produces="view", doing="Opening it in the page"),

    Tool("lookup_references",
         "Fetch pictures and encyclopaedia links about a thing, to show beside the answer.",
         _obj(subject=_str("The thing to illustrate, e.g. 'saturn'.", required=True)),
         _lookup_references, produces="references",
         doing="Finding pictures and links"),

    Tool("standing_advice",
         "Read back the advice you have already given this person and are still watching.",
         _obj(), _standing_advice, doing="Checking what you were told"),

    Tool("make_document",
         "Write a PDF, Word file or Markdown document from content you provide. "
         "Use for 'make a PDF', 'write this up', 'give me a report I can keep'. "
         "You must pass the full body as markdown — headings, paragraphs, bullets, "
         "tables. Write the content, do not describe it.",
         _obj(title=_str("The document's title.", required=True),
              markdown=_str("The whole body in markdown. Real content only — never "
                            "invent figures to fill a page.", required=True),
              format={"type": "string", "enum": ["pdf", "docx", "md", "txt"],
                      "description": "Default pdf."}),
         _make_doc, produces="file", doing="Writing the document", by="scribe"),

    Tool("edit_document",
         "Page operations on the PDF this conversation uploaded: keep or extract "
         "pages, drop pages, rotate, split.",
         _obj(operation={"type": "string", "enum": ["keep", "drop", "rotate", "split"],
                         "description": "What to do.", "required": True},
              pages=_str("Which pages, 1-based: '1-3', '2,5,9'. Empty means all.")),
         _edit_document, produces="file", doing="Editing the PDF", by="scribe"),

    Tool("make_meme",
         "Put meme captions on the picture in this conversation. Short, punchy, "
         "upper case — a caption that needs explaining is not a meme.",
         _obj(top=_str("Top caption. A handful of words."),
              bottom=_str("Bottom caption.")),
         _meme, produces="file", doing="Making the meme", by="studio"),

    Tool("reshape_image",
         "Crop the picture in this conversation to a named shape: square or avatar, "
         "story, portrait, wide or wallpaper, banner, thumbnail.",
         _obj(shape=_str("Which shape, e.g. 'square' or 'story'.", required=True)),
         _reshape_image, produces="file", doing="Cropping the picture", by="studio"),

    Tool("ask_specialist",
         "Put one question to another specialist and use their answer. Use this when "
         "part of what was asked is outside your field: health (Vita), fitness and "
         "nutrition (Forge), mindfulness and stress (Sol), teaching and explanation "
         "(Kepler). They answer with their own protocol; you still write the reply.",
         _obj(specialist={"type": "string",
                          "enum": [k for k in EXPERTS if k not in ("allrounder", "scribe", "studio")],
                          "description": "Which specialist to consult.", "required": True},
              question=_str("The single question to put to them, in full — they cannot "
                            "see this conversation.", required=True)),
         _ask_specialist, doing="Consulting"),

    Tool("current_time", "Today's date and the current time.", _obj(), _current_time, doing="Checking the time"),
]}


# Which tools each agent carries.
#
# Each agent is offered only its own tools (a mindfulness coach has no reason
# to read medical documents), plus the makers, which everyone may call.
_MAKERS = ["make_document", "edit_document", "make_meme", "reshape_image"]
_EVERY_AGENT = ["current_time", "show_in_page", "set_reminder", "set_goal", "list_reminders",
                "recall_memory", "ask_specialist"] + _MAKERS
AGENT_TOOLS: Dict[str, List[str]] = {
    "allrounder": list(TOOLS),                                   # the generalist keeps all of them
    "health":     _EVERY_AGENT + ["search_documents", "search_web", "standing_advice"],
    "fitness":    _EVERY_AGENT + ["search_documents", "standing_advice"],
    "mindful":    _EVERY_AGENT + ["standing_advice"],
    "teacher":    _EVERY_AGENT + ["search_web", "search_documents", "lookup_references"],
}


def tools_for(expert: str) -> List[str]:
    return AGENT_TOOLS.get(expert) or list(TOOLS)


def schemas(names: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """The tool list as the model sees it."""
    return [t.schema() for n, t in TOOLS.items() if names is None or n in names]


def dispatch(name: str, arguments: str, *, expert: str, session_id: str,
             user_id: Optional[int] = None) -> Dict[str, Any]:
    """Run one tool call. Never raises: a failure is an observation.

    `expert`, `session_id`, and `user_id` are bound here rather than accepted
    from the model — the model chooses what to do, never whose data to do it to."""
    tool = TOOLS.get(name)
    if tool is None:
        return {"error": f"No tool called {name!r}. Available: {', '.join(TOOLS)}."}
    try:
        args = json.loads(arguments) if isinstance(arguments, str) and arguments.strip() else {}
    except json.JSONDecodeError as exc:
        return {"error": f"Arguments were not valid JSON ({exc.msg}). Send a JSON object."}
    if not isinstance(args, dict):
        return {"error": "Arguments must be a JSON object."}

    wanted = set(tool.parameters.get("properties", {}))
    missing = [k for k in tool.parameters.get("required", []) if not args.get(k)]
    if missing:
        return {"error": f"Missing required argument(s): {', '.join(missing)}."}
    clean = {k: v for k, v in args.items() if k in wanted}
    token = _TOOL_USER_ID.set(user_id)
    try:
        return tool.run(**clean, expert=expert, session_id=session_id)
    except Exception as exc:                       # network, provider, parsing
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    finally:
        _TOOL_USER_ID.reset(token)


def presentation(name: str, arguments: str = "") -> Dict[str, Any]:
    """What the page shows while this call runs.

    "Calling Quill · Documents & PDFs" is a different experience from three
    silent seconds, and it is the only way a person sees that more than one
    agent is at work."""
    tool = TOOLS.get(name)
    if tool is None:
        return {"doing": "Working", "agent": None, "agent_name": None}
    agent = tool.by
    if name == "ask_specialist":
        # Whose badge to show is in the arguments, not the tool.
        try:
            asked = json.loads(arguments or "{}").get("specialist")
        except Exception:
            asked = None
        agent = asked if asked in EXPERTS else None
    who = EXPERTS.get(agent or "", None)
    return {"doing": tool.doing, "agent": agent,
            "agent_name": who["name"] if who else None,
            "agent_title": who["title"] if who else None}


def for_model(result: Dict[str, Any]) -> str:
    """What the model sees back. Private keys (prefixed _) carry payloads for
    the page, not for the model, and are stripped."""
    shown = {k: v for k, v in (result or {}).items() if not k.startswith("_")}
    text = json.dumps(shown, default=str)
    return text if len(text) <= RESULT_CHARS else text[:RESULT_CHARS] + "…(truncated)"
