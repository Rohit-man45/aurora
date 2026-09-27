"""Handover notes: a summary one specialist can hand to another (or to a real
doctor), written from the session's own transcript."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Optional
from fastapi import HTTPException

from aurora.db import _conn, _db_lock, fetch_history
from aurora.llm import candidate_models, friendly_error, is_retryable, run_model
from aurora.router import expert_or_default
from aurora.voice import spoken_text


# --------------------------------------------------------------------------- #
# Handover summaries
#
# A GP appointment is seven minutes long and people forget half of what they
# meant to say. Aurora has already taken the history — the useful thing is to
# hand it over: what was reported, when it started, what has been tried, what
# the numbers were, and the questions worth asking. The same shape works for
# a trainer, a tutor or a therapist, so the framing is per expert.
# --------------------------------------------------------------------------- #

HANDOVER_TARGET = {
    "health":     ("your doctor", "clinical"),
    "fitness":    ("a coach or physiotherapist", "training"),
    "mindful":    ("a therapist or counsellor", "wellbeing"),
    "teacher":    ("a tutor or teacher", "learning"),
    "allrounder": ("whoever you are seeing next", "general"),
}

HANDOVER_PROMPT = """You are preparing a handover note the person will take to {target}.

This is the conversation you had with them:
{transcript}

Write the note so it can be read in under a minute by someone who has never
seen this person. Use these headings exactly, each on its own line, with the
content as plain sentences underneath. Omit a heading entirely if the
conversation genuinely contains nothing for it — never pad it with guesses.

WHAT THEY REPORTED
The presenting problem in their own terms, plus anything measured: numbers,
dates, durations, test values with their units.

TIMELINE
When it started and how it has changed. Be specific about dates and durations
wherever the conversation gives them.

RELEVANT BACKGROUND
Existing conditions, regular medicines, allergies, age, anything else that
bears on it. Write "not discussed" if it never came up — that absence is
itself useful to whoever reads this.

WHAT HAS BEEN TRIED
What they have already done or taken, and whether it helped.

MY ASSESSMENT
What you thought was most likely and how confident you were. Make clear this
was reasoning from a conversation, without examination or tests.

QUESTIONS TO ASK
Three to five specific questions worth putting to {target}, phrased so they
can be read aloud.

Rules. Use only what is in the conversation — do not invent a symptom, a date,
a dose or a test result. Plain text only: no markdown, no asterisks, no bullet
characters. Write it for the reader, not for the person's reassurance."""


def session_expert(session_id: str) -> Optional[str]:
    """The expert who handled most of this session."""
    with _db_lock:
        row = _conn.execute(
            "SELECT expert, COUNT(*) n FROM conversation_history "
            "WHERE session_id = ? AND expert IS NOT NULL AND expert != '' "
            "GROUP BY expert ORDER BY n DESC LIMIT 1", (session_id,)).fetchone()
    return row["expert"] if row else None


def handover_note(session_id: str, expert: Optional[str] = None) -> Dict[str, Any]:
    """A summary of one conversation, written to be handed to a professional."""
    rows = fetch_history(session_id, 80)
    if not rows:
        raise HTTPException(status_code=404,
                            detail="Nothing in that conversation to summarise yet.")

    turns = [r for r in rows if (r["content"] or "").strip()]
    if len(turns) < 2:
        raise HTTPException(
            status_code=400,
            detail="There is not enough of a conversation here to hand over. "
                   "Talk it through first, then ask for the summary.")

    # fetch_history does not select the expert column, so it is read directly
    # — and the note belongs to whoever handled most of the conversation, not
    # whoever happened to answer last.
    eid = expert_or_default(expert or session_expert(session_id))
    target, kind = HANDOVER_TARGET.get(eid, HANDOVER_TARGET["allrounder"])
    transcript = "\n".join(
        f"{'THEM' if r['role'] == 'user' else 'YOU'}: {(r['content'] or '').strip()[:900]}"
        for r in turns)[:14000]

    prompt = HANDOVER_PROMPT.format(target=target, transcript=transcript)
    text, used = "", None
    detail = None
    for ref in candidate_models(expert=eid):
        try:
            text, _ = run_model(
                ref, prompt,
                system_instruction=("You write concise, factual handover notes for "
                                    "professionals. Plain text only. Never invent "
                                    "a detail that is not in the source."),
                temperature=0.15)
            used = ref
            if text:
                break
        except Exception as exc:
            detail = friendly_error(exc, ref)
            if not is_retryable(exc):
                break
    if not text:
        raise HTTPException(status_code=502,
                            detail=detail or "Could not write the summary just now.")

    note = spoken_text(text)
    stamp = dt.datetime.now().strftime("%d %B %Y, %H:%M")
    header = (f"AURORA HANDOVER NOTE — {kind.upper()}\n"
              f"Prepared {stamp} for {target}\n"
              f"Based on a conversation, not an examination.\n"
              + "-" * 62 + "\n\n")
    return {"session_id": session_id, "expert": eid, "target": target,
            "kind": kind, "note": header + note, "body": note,
            "turns": len(turns), "model": used,
            "filename": f"aurora-{kind}-note-{dt.date.today().isoformat()}.txt"}
