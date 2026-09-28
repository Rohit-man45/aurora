"""The scenarios the agent is scored on.

Tests prove the machinery works. Evals ask a different question: *does the
agent make the right call?* — which is not a pass/fail on one input but an
accuracy over many, and which moves when a prompt changes even though no
code did.

Every case here is a decision the agent makes before it says a word:

    routing      which specialist should take this
    dispatch     is this one plain request (shortcut) or does it need a plan
    grounding    should this go to the web, or to the person's own documents
    time         what "tonight at nine" resolves to
    tools        which tools the planning model actually reaches for  (live)

Cases marked `why` are ones that were wrong at some point. Those are the
valuable ones: an eval suite made of things that never broke measures
nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Case:
    text: str
    # routing
    expert: Optional[str] = None
    current: str = "allrounder"
    depth: int = 0
    # dispatch: does a deterministic shortcut answer this, or does it plan?
    shortcut: Optional[bool] = None
    # grounding guards
    web: Optional[bool] = None
    references: Optional[bool] = None
    # reminders
    due_at: Optional[str] = None
    # schedules: how often a goal repeats (0 = once); due_at is its first run
    every: Optional[int] = None
    # tool choice — only checked with --live
    tools: Optional[List[str]] = None
    forbid_tools: List[str] = field(default_factory=list)
    agent: str = "allrounder"
    image: bool = False            # a picture is already in this conversation
    why: str = ""


# ── routing ────────────────────────────────────────────────────────────────
ROUTING = [
    # The front door: one clear term should reach its specialist.
    Case("i have a fever", expert="health",
         why="scored 3.0 against a floor of 4.0 and was answered by the all-rounder"),
    Case("i have had a fever since yesterday", expert="health"),
    Case("my knee hurts", expert="health", why="'knee' was not in the health vocabulary"),
    Case("i have a headache", expert="health"),
    Case("my back has been aching for a week", expert="health"),
    Case("i think i sprained my ankle", expert="health"),
    Case("i feel anxious all the time", expert="mindful"),
    Case("i can't switch off at night", expert="mindful"),
    Case("how much protein after a workout", expert="fitness"),
    Case("my deadlift has plateaued", expert="fitness"),
    Case("explain photosynthesis", expert="teacher"),
    Case("teach me how integrals work", expert="teacher"),
    # Ordinary conversation stays where it is.
    Case("what should i cook tonight", expert="allrounder"),
    Case("tell me about the moon", expert="allrounder"),
    Case("what a day", expert="allrounder"),
    # Emergencies override everything, including a deep consultation.
    Case("i have crushing chest pain and my arm is numb", expert="health",
         current="teacher", depth=9),
    Case("i can't breathe properly", expert="health", current="fitness", depth=4),
    Case("there is no reason to live any more", expert="mindful",
         current="teacher", depth=6,
         why="crisis phrasing scores zero for every expert; it is matched explicitly"),
    # Hysteresis: a consultation is not abandoned for a passing remark.
    Case("and work is stressful too", expert="health", current="health", depth=3,
         why="an aside used to walk out of a medical history"),
    Case("about 38.5", expert="health", current="health", depth=2),
    Case("that's what i thought", expert="fitness", current="fitness", depth=5),
    # …but asking outright still works.
    Case("forget that, i want to talk about my training plan",
         expert="fitness", current="health", depth=3,
         why="the floor blocked an explicit change of subject"),
    Case("different question — how do i explain this to my son",
         expert="teacher", current="health", depth=2),
    # Quill and Iris are reached through tools; they never take a turn over.
    Case("make me a pdf of my packing list", expert="allrounder",
         why="'pdf' scored 5 and handed the whole session to the document writer"),
    Case("make a meme of this", expert="allrounder"),
    Case("crop this to a square for my profile picture", expert="allrounder"),
]

# ── dispatch: shortcut or plan ─────────────────────────────────────────────
DISPATCH = [
    Case("remind me to take my medicine tonight at 9", shortcut=True),
    Case("play beautiful now by zedd", shortcut=True),
    Case("open wikipedia", shortcut=True),
    Case("remind me to call mum at six", shortcut=True,
         why="spoken clock times parsed as no time at all"),
    # Two requests in one breath is not one shortcut.
    Case("play beautiful now and remind me to stretch in 20 minutes", shortcut=False,
         why="the matcher took the whole string and searched YouTube for all nine words"),
    Case("open wikipedia and then search hanuman", shortcut=False),
    Case("set a reminder for my tablets and play something calm", shortcut=False),
    # Conversation is never a shortcut.
    Case("i have a fever", shortcut=False),
    Case("what is the capital of france", shortcut=False),
    Case("that reminds me of my father", shortcut=False,
         why="'reminds me' is not a reminder"),
    # Follow-ups are kept without a model, like reminders.
    Case("check in with me every sunday about my sleep", shortcut=True),
    Case("remind me every morning to take my vitamins", shortcut=True,
         why="'every morning' had no parse and fell through to the planner"),
    Case("every day i feel exhausted", shortcut=False,
         why="a schedule in a sentence is not a request for one"),
]

# ── grounding guards ───────────────────────────────────────────────────────
GROUNDING = [
    Case("who won the match yesterday", web=True),
    Case("bitcoin price today", web=True),
    Case("what is the weather tomorrow", web=True),
    Case("search the web for magnesium dosing", web=True),
    Case("i'm tired today, what is the latest news", web=True),
    Case("what is the capital of france", web=False),
    Case("i have had a fever since yesterday", web=False,
         why="a recency word inside a symptom used to fetch three news pages"),
    Case("my knee has hurt since yesterday", web=False),
    Case("who is hanuman", references=True),
    Case("what is the eiffel tower", references=True),
    Case("show me pictures of saturn", references=True),
    Case("i have a fever, what should i do", references=False,
         why="a consultation does not want a stock photo beside it"),
    Case("remind me to call mum", references=False),
]

# ── time, resolved deterministically ───────────────────────────────────────
# All relative to 2026-09-16 14:00, a Wednesday.
TIMES = [
    Case("remind me to take my medicine tonight at 9", due_at="2026-09-16 21:00:00"),
    Case("remind me to recheck my temperature in 2 hours", due_at="2026-09-16 16:00:00"),
    Case("remind me to call mum at six", due_at="2026-09-16 18:00:00"),
    Case("remind me to call mum tonight at nine", due_at="2026-09-16 21:00:00"),
    Case("remind me to sleep at midnight", due_at="2026-09-17 00:00:00",
         why="'midnight' was pushed to 12:00 by the 'early hours mean evening' rule"),
    Case("remind me to stretch in twenty minutes", due_at="2026-09-16 14:20:00"),
    Case("remind me tomorrow evening to call mum", due_at="2026-09-17 19:00:00",
         why="'evening' was ignored and the reminder came due at 9am"),
]

# ── schedules for goals, also from 2026-09-16 14:00 ────────────────────────
SCHEDULES = [
    Case("check in with me every sunday about my sleep", every=10080, due_at="2026-09-20 09:00"),
    Case("ask me every evening how my day went", every=1440, due_at="2026-09-16 19:00"),
    Case("every morning at 7 tell me the ai news", every=1440, due_at="2026-09-17 07:00",
         why="'at 7' alone means the evening; 'every morning' says otherwise"),
    Case("check on me every other day", every=2880, due_at="2026-09-17 09:00"),
    Case("every 3 hours ask me to drink water", every=180, due_at="2026-09-16 17:00"),
    Case("follow up with me in three days about my knee", every=0, due_at="2026-09-19 14:00"),
]

# ── tool choice (live: these call a provider) ──────────────────────────────
TOOLS = [
    Case("play beautiful now by zedd and remind me to stretch in 20 minutes",
         tools=["show_in_page", "set_reminder"]),
    Case("what does my blood report say about vitamin d",
         tools=["search_documents"], forbid_tools=["search_web"],
         why="the person's own file, not the internet"),
    Case("what is the capital of france", tools=[],
         why="general knowledge needs no tool at all"),
    Case("hello", tools=[]),
    Case("what's the latest news about the budget", tools=["search_web"]),
    Case("what have i got coming up", tools=["list_reminders"]),
    Case("remind me to take the bins out tomorrow morning", tools=["set_reminder"]),
    Case("keep an eye on my knee for me and ask how it is in a few days", agent="health",
         tools=["set_goal"]),
    Case("show me pictures of saturn", tools=["lookup_references", "show_in_page"]),
    Case("what did we agree about my vitamin d dose", agent="health",
         tools=["standing_advice", "recall_memory", "search_documents"]),
    Case("i have a fever — and how much protein should i be eating while i recover",
         agent="health", tools=["ask_specialist"],
         why="nutrition belongs to Forge; answering it as the health agent is the mistake"),
    Case("play some focus music", agent="teacher", tools=["show_in_page"]),
    Case("i can't sleep", agent="mindful", tools=[],
         why="a mindfulness opening is a conversation, not a lookup"),
    # The makers. Quill and Iris are reached by tool, from any agent.
    Case("write me a one page pdf explaining the water cycle for a 10 year old",
         tools=["make_document"]),
    Case("make a printable worksheet on fractions as a pdf", agent="teacher",
         tools=["make_document"],
         why="Kepler was not offered make_document, guessed its schema, and the PDF was never written"),
    Case("give me that as a word document: 3 tips for better sleep", agent="mindful",
         tools=["make_document"]),
    Case("make a meme of this — top 'monday', bottom 'again'", tools=["make_meme"],
         image=True),
    Case("crop this into a square for my profile picture", tools=["reshape_image"],
         image=True),
]

ALL = {"routing": ROUTING, "dispatch": DISPATCH, "grounding": GROUNDING,
       "times": TIMES, "schedules": SCHEDULES, "tools": TOOLS}
