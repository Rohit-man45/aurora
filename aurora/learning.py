"""Self-learning: turning corrections into rules.

A turn is scanned for approval or complaint; a complaint becomes a reflection
that is synthesised into a rule, and rules that keep being useful are
reinforced while the rest decay out of the active set."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from aurora import db
from aurora.experts import DEFAULT_EXPERT


REFLECTION_PROMPT = (
    "Analyze this conversation and user correction. Synthesize an explicit, "
    "permanent 1-sentence behavioral rule that prevents this mistake in the "
    "future. Return ONLY the rule text, nothing else."
)


# Only the strongest rules are injected. An unbounded rulebook grows the prompt
# on every turn, slows the reply and buries the rules that actually matter.
ACTIVE_RULE_LIMIT = 8
CONSOLIDATE_AFTER = 3          # unconsumed signals before a review is triggered
RULE_FLOOR = 0.18              # below this a rule is retired


def fetch_rules(expert: Optional[str] = None, active_only: bool = False,
                user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Rules for one expert (or every rule when expert is None). With
    active_only, just the strongest few that go into the prompt.

    Each specialist keeps its own rules: a correction taught to the fitness
    coach should not change how the health expert talks."""
    if expert is None:
        return db.rules.all_rules(user_id=user_id)
    if active_only:
        return db.rules.strongest(expert, RULE_FLOOR, ACTIVE_RULE_LIMIT, user_id=user_id)
    return db.rules.for_expert(expert, user_id=user_id)


# --------------------------------------------------------------------------- #
# Self-learning
# --------------------------------------------------------------------------- #

# Natural-language dissatisfaction. Users rarely press a thumbs-down; they just
# say what is wrong. Catching that is what makes the learning feel automatic.
NEGATIVE_MARKERS = (
    "that's wrong", "thats wrong", "not what i", "not what im", "incorrect",
    "you're wrong", "youre wrong", "no, ", "nope", "that's not", "thats not",
    "too long", "too short", "too much", "shorter", "briefer", "be brief",
    "simpler", "too complex", "too technical", "i already", "you already",
    "stop saying", "don't ", "dont ", "again,", "wrong answer", "makes no sense",
    "not helpful", "useless", "missed the point", "i asked",
)
POSITIVE_MARKERS = (
    "thanks", "thank you", "perfect", "exactly", "that helps", "helpful",
    "great answer", "nice", "brilliant", "spot on", "makes sense", "got it",
)


def normalise(t: str) -> str:
    """Lower case, punctuation turned to spaces: for comparing phrases."""
    return re.sub(r"[^a-z0-9 ]", " ", (t or "").lower())


def similarity(a: str, b: str) -> float:
    import difflib
    return difflib.SequenceMatcher(None, normalise(a), normalise(b)).ratio()


def detect_signal(user_text: str, prev_user: str, prev_ai: str) -> Optional[Tuple[str, float]]:
    """Classify this turn against the previous one. Local, free and instant —
    an extra model call per turn would burn the daily quota just to observe."""
    t = " " + normalise(user_text).strip() + " "
    if len(t.strip()) < 2:
        return None

    for m in NEGATIVE_MARKERS:
        if normalise(m).strip() in t:
            return ("negative", 1.0)

    # Re-asking the same thing means the previous answer did not land.
    if prev_user and similarity(user_text, prev_user) > 0.72:
        return ("repeat", 0.8)

    for m in POSITIVE_MARKERS:
        if normalise(m).strip() in t:
            return ("positive", 0.6)
    return None


def record_signal(session_id: str, expert: str, kind: str, weight: float,
                  user_text: str, ai_text: str, user_id: Optional[int] = None) -> None:
    db.rules.add_signal(session_id, expert, kind, weight, user_text, ai_text, user_id=user_id)


def reinforce(expert: str, rule_ids: List[int], positive: bool, weight: float = 1.0) -> None:
    """The rules that were in the prompt when the person reacted move towards
    or away from confidence. Rules that sink below the floor are retired."""
    delta = (0.06 if positive else -0.11) * weight
    db.rules.adjust(rule_ids, delta, helped=positive, floor=RULE_FLOOR)


def mark_used(rule_ids: List[int]) -> None:
    db.rules.mark_used(rule_ids)


def open_signals(expert: str, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    return db.rules.open_signals(expert, user_id=user_id)


def consume_signals(ids: List[int]) -> None:
    db.rules.consume_signals(ids)


def replace_rules(expert: str, rules: List[Dict[str, Any]], user_id: Optional[int] = None) -> int:
    """Swap in a reviewed rulebook (at most a few more than the active limit)."""
    return db.rules.replace_for_expert(expert, rules, limit=ACTIVE_RULE_LIMIT + 4, user_id=user_id)


def insert_rule(category: str, rule_text: str, expert: str = DEFAULT_EXPERT,
                user_id: Optional[int] = None) -> int:
    return db.rules.add(category, rule_text, expert, user_id=user_id)


def delete_rule(rule_id: int, user_id: Optional[int] = None) -> int:
    return db.rules.delete(rule_id, user_id=user_id)
