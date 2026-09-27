"""Assembling the system instruction for a turn.

This is the whole context-engineering step in one function: persona +
protocol + what is remembered + what was just withdrawn + retrieved sources
(documents first, then web, numbered off ONE list) + learned rules."""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional

from aurora.experts import CONSULT_FRAME, DEFAULT_EXPERT, EXPERTS, PROTOCOLS
from aurora.router import expert_or_default
from aurora.skills.library import library_block
from aurora.skills.web import sources_block


BASE_PERSONA = (
    "You are a helpful, direct multimodal AI companion. Speak naturally and "
    "conversationally, as if talking out loud — no markdown, no bullet lists, no "
    "emoji. Keep answers tight (one to three sentences) unless the user asks for "
    "depth."
)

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


def build_system_instruction(
    rules: List[sqlite3.Row], has_image: bool = False, has_doc: bool = False,
    expert: str = DEFAULT_EXPERT, memories: Optional[List[sqlite3.Row]] = None,
    sources: Optional[List[Dict[str, Any]]] = None,
    withdrawn: Optional[List[Dict[str, Any]]] = None,
    observations: Optional[List[Dict[str, Any]]] = None,
) -> str:
    eid = expert_or_default(expert)
    ex = EXPERTS[eid]
    # Persona is who they are; the protocol is what they actually do. Without
    # the second, a specialist is only a tone of voice.
    parts: List[str] = [ex["persona"], PROTOCOLS[eid], CONSULT_FRAME]
    if memories:
        # Only what is relevant to this message, never the whole book.
        facts = " ".join(f"({i}) {m['text']}" for i, m in enumerate(memories, 1))
        parts.append(
            "What you already know about this person, remembered from earlier "
            f"conversations: {facts} "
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
            "their present state. Act on what they tell you today.")
    if withdrawn:
        lines = "; ".join(
            f"you were told '{r['statement']}' and that no longer holds because "
            f"{r['because']}" for r in withdrawn)
        parts.append(
            "IMPORTANT — ADVICE ALREADY WITHDRAWN THIS TURN. Before your reply, "
            f"this person is being told, in these words: {lines}. Do not repeat "
            "that warning and do not contradict it. Carry on from the "
            "correction as settled fact — never re-recommend what has just "
            "been withdrawn.")
    if sources:
        # Live sources go in before the persona's own rules: what the web — or
        # the user's own file — actually says outranks anything recalled from
        # training. The two need different framing, so they are split.
        # Numbered off ONE ordered list, documents first. Two blocks each
        # numbering from [1] would give the model two different sources called
        # [1], and every citation after that is a coin toss.
        docs = [x for x in sources if x.get("via") == "library"]
        web = [x for x in sources if x.get("via") != "library"]
        if docs:
            parts.append(library_block(docs, start=1))
        if web:
            parts.append(sources_block(web, start=len(docs) + 1))
    if observations:
        # What the planning step already did. Put after the sources so a
        # citation still points at a source, and before the rules so a rule
        # can still override the tone of how it is delivered.
        from aurora.planner import observations_block
        parts.append(observations_block(observations))
    if has_image:
        parts.append(VISION_GROUNDING)
    if has_doc:
        parts.append(DOC_GROUNDING)
    if rules:
        rendered = " ".join(f"({i}) {r['rule_text']}" for i, r in enumerate(rules, 1))
        parts.append(
            "You MUST strictly obey these personalized rules you have learned "
            f"across past sessions: {rendered}."
        )
    parts.append(
        "Speak naturally and conversationally, as if talking out loud — no "
        "markdown, no bullet lists, no emoji. Let the consultation stage set "
        "the length: brief while you are still gathering, as long as it needs "
        "to be when you are delivering an assessment or a plan."
    )
    if not rules:
        parts.append(
            "You have not learned any personalised rules yet; pay attention to the "
            "user's corrections so you can learn them."
        )
    return " ".join(parts)
