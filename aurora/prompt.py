"""The system instruction for a turn: the context-engineering step.

It is built from blocks, in this order:

    persona and protocol   who the expert is and how they consult
    memories               what is known about this person
    withdrawn advice       anything just taken back
    sources                the person's documents, then the web, numbered as one list
    tool results           what the planner already did
    grounding              stick to the picture or the document
    learned rules          corrections from past sessions
    style                  speak, don't format
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

from aurora.experts import CONSULT_FRAME, DEFAULT_EXPERT, EXPERTS, PROTOCOLS
from aurora.planner import observations_block
from aurora.router import expert_or_default
from aurora.skills.library import library_block
from aurora.skills.web import sources_block

VISION_GROUNDING = (
    "You are an accurate, grounded vision assistant. Base your answers strictly "
    "on what is visible in the provided camera snapshot. If the image is blurred, "
    "dark, or not showing the target object, state clearly that you cannot see it. "
    "NEVER fabricate or assume items not visible in the frame."
)

DOC_GROUNDING = (
    "A document has been attached to this turn. Answer strictly from its actual "
    "contents. If the answer is not present in the document, say so plainly "
    "instead of guessing."
)

# Memories are background from earlier conversations. The model must not
# recite them, credit them to this conversation, or treat an old difficulty
# as something happening now.
MEMORY_FRAME = (
    "What you already know about this person, remembered from earlier "
    "conversations: {facts} "
    "These are notes from PREVIOUS conversations, not things said in "
    "this one. Let them quietly inform what you say. Never recite them "
    "back, never say you remembered, and never attribute one to the "
    "current conversation — phrases like 'you mentioned' or 'you said' "
    "belong only to what this person has actually told you in THIS "
    "conversation. "
    "They are background, never the subject. If this person has come "
    "to you about one thing, a remembered fact about something else "
    "does not become part of the plan — mention it only where it "
    "genuinely changes what you would advise for the problem in front "
    "of you. "
    "Above all, never treat a remembered difficulty as though it were "
    "happening right now. A note that someone was once in crisis, once "
    "unwell, or once struggling is history, not a live report: it must "
    "never by itself trigger an alarm, an escalation, or a claim about "
    "their present state. Act on what they tell you today."
)

WITHDRAWN_FRAME = (
    "IMPORTANT — ADVICE ALREADY WITHDRAWN THIS TURN. Before your reply, "
    "this person is being told, in these words: {lines}. Do not repeat "
    "that warning and do not contradict it. Carry on from the "
    "correction as settled fact — never re-recommend what has just "
    "been withdrawn."
)

STYLE = (
    "Speak like a warm, natural, sharp human in live conversation — use natural "
    "contractions (I'm, you'll, that's), lead directly with the answer on the "
    "very first phrase, and never write robotic filler or repeat the question back. "
    "Do not use markdown formatting (no asterisks, hashtags, bullet punctuation, "
    "bracketed [1] citations, or emoji) because every reply is read aloud. "
    "Never claim to have created, updated, or scheduled a reminder, alarm, "
    "recurring goal, or downloadable file unless a tool actually returned "
    "confirmation in this turn. "
    "Always infer the user's real intent even with typos or speech-to-text slips "
    "(for example 'gat 6' means 'GTA 6', 'tommorrw' means 'tomorrow'). "
    "Match your depth to the question: give rich, accurate, well-grounded facts, "
    "names, and context when asked for explanations, history, music, movies, or "
    "live info, and keep everyday voice chat brisk, fluid, and conversational."
)

FAST_STYLE = (
    "FAST CONVERSATIONAL MODE: answer immediately in natural spoken cadence — "
    "warm, direct, and engaging, getting straight to the point in 1-3 crisp "
    "sentences for everyday chat, or clear concise detail for info questions."
)

MEDIUM_STYLE = (
    "MEDIUM BALANCED MODE: think clearly before answering and give a "
    "well-structured, informative, well-rounded explanation in natural spoken prose."
)

DEEP_THINK = (
    "DEEP THINK MODE IS ON. Think carefully and systematically before answering. "
    "Verify dates against the CURRENT CLOCK and claims against LIVE SOURCES. "
    "Give a thorough, nuanced, authoritative, richly detailed answer covering "
    "context, causes, key specifics, and helpful follow-through — while keeping "
    "spoken-friendly prose without markdown symbols."
)

NO_RULES_YET = ("You have not learned any personalised rules yet; pay attention to the "
                "user's corrections so you can learn them.")


def memories_block(memories: List[Dict[str, Any]]) -> str:
    facts = " ".join(f"({i}) {m['text']}" for i, m in enumerate(memories, 1))
    return MEMORY_FRAME.format(facts=facts)


def withdrawn_block(withdrawn: List[Dict[str, Any]]) -> str:
    lines = "; ".join(f"you were told '{w['statement']}' and that no longer holds "
                      f"because {w['because']}" for w in withdrawn)
    return WITHDRAWN_FRAME.format(lines=lines)


def source_blocks(sources: List[Dict[str, Any]]) -> List[str]:
    """The person's documents, then the web, numbered off ONE list. Two lists
    each starting at [1] would give the model two different sources called
    [1], and every citation after that would be a guess."""
    docs = [s for s in sources if s.get("via") == "library"]
    web = [s for s in sources if s.get("via") != "library"]
    blocks = []
    if docs:
        blocks.append(library_block(docs, start=1))
    if web:
        blocks.append(sources_block(web, start=len(docs) + 1))
    return blocks


def rules_block(rules: List[Dict[str, Any]]) -> str:
    rendered = " ".join(f"({i}) {r['rule_text']}" for i, r in enumerate(rules, 1))
    return ("You MUST strictly obey these personalized rules you have learned "
            f"across past sessions: {rendered}.")


def clock_block() -> str:
    """Exact local date and time so date/day/tomorrow questions are always exact."""
    now = dt.datetime.now()
    tomorrow = now + dt.timedelta(days=1)
    yesterday = now - dt.timedelta(days=1)
    t_str = now.strftime("%I:%M %p").lstrip("0")
    return (
        f"CURRENT CLOCK: Today is {now.strftime('%A, %d %B %Y')} at {t_str}. "
        f"Yesterday was {yesterday.strftime('%A, %d %B %Y')}. "
        f"Tomorrow is {tomorrow.strftime('%A, %d %B %Y')}."
    )


def build_system_instruction(
    rules: List[Dict[str, Any]], has_image: bool = False, has_doc: bool = False,
    expert: str = DEFAULT_EXPERT, memories: Optional[List[Dict[str, Any]]] = None,
    sources: Optional[List[Dict[str, Any]]] = None,
    withdrawn: Optional[List[Dict[str, Any]]] = None,
    observations: Optional[List[Dict[str, Any]]] = None,
    think: bool = False,
    effort: Optional[str] = None,
    user_name: str = "",
    user_focus: str = "",
    connected_accounts: Optional[Dict[str, Any]] = None,
) -> str:
    eid = expert_or_default(expert)
    mode = (effort or ("deep" if think else "medium")).lower()
    # The persona is who they are; the protocol is how they actually consult.
    parts = [EXPERTS[eid]["persona"], PROTOCOLS[eid], CONSULT_FRAME, clock_block()]
    if user_name:
        focus_txt = f" Their main focus with Aurora is {user_focus}." if user_focus else ""
        parts.append(
            f"OWNER IDENTITY: You are speaking with your owner, {user_name}. "
            f"Always remember their name and address them naturally when fitting.{focus_txt}"
        )
    if connected_accounts:
        linked = [
            f"{v['name']} ({v['account_email']})"
            for v in connected_accounts.values() if v.get("connected")
        ]
        if linked:
            parts.append(
                "LINKED MEDIA ACCOUNTS: Active connected accounts: "
                + ", ".join(linked) + ". Aurora can control and personalize music/video playback seamlessly for them."
            )
    if memories:
        parts.append(memories_block(memories))
    if withdrawn:
        parts.append(withdrawn_block(withdrawn))
    if sources:
        parts += source_blocks(sources)
    if observations:
        parts.append(observations_block(observations))
    if has_image:
        parts.append(VISION_GROUNDING)
    if has_doc:
        parts.append(DOC_GROUNDING)
    if rules:
        parts.append(rules_block(rules))
    if think or mode == "deep":
        parts.append(DEEP_THINK)
    elif mode == "medium":
        parts.append(MEDIUM_STYLE)
    elif mode == "fast":
        parts.append(FAST_STYLE)
    parts.append(STYLE)
    if not rules:
        parts.append(NO_RULES_YET)
    return " ".join(parts)
