"""Which specialist answers this turn.

Keyword scoring with hysteresis: a challenger has to beat the expert already
consulting by a margin that grows with the depth of the consultation, so
"and work is stressful too" does not abandon a medical history mid-way. An
emergency (self-harm, chest pain, breathing) overrides all of it."""

from __future__ import annotations

import re
from typing import Dict, Optional, Tuple

from aurora import db
from aurora.experts import MAKERS, DEFAULT_EXPERT, EXPERTS


ROUTE_MARGIN = 3.0          # a challenger must win by this much to take over
ROUTE_FLOOR = 4.0           # ...and score at least this
ROUTE_FLOOR_FRESH = 2.0     # on a first turn, one clear term is enough
ROUTE_STICK = 1.0           # each turn spent with an expert adds this to the margin
ROUTE_STICK_MAX = 4.0
ROUTE_MIN_WORDS = 5         # shorter than this is an answer ("yes", "about 38.9")

# Scores alone cannot tell an aside ("work is stressful too") from a new
# subject ("teach me recursion"); the wording can.
ASIDE_MARKER = re.compile(
    r"\b(too|also|as well|by the way|btw|on top of that|another thing|"
    r"plus|and i(?:'m| am)? also)\b", re.I)
NEW_TOPIC = re.compile(
    r"\b(teach me|explain|show me|help me (?:with|to)|walk me through|"
    r"can you (?:build|make|write|create|design|plan)|forget (?:that|it)|"
    r"instead|different (?:question|topic|subject)|new (?:question|topic)|"
    r"chang(?:e|ing) (?:the |of )?subject|let'?s talk about|what about|switch to|"
    r"i want to (?:learn|train|start))\b", re.I)
# Crisis of intent goes to Sol; everything physical goes to Vita.
SELF_HARM = re.compile(
    r"\b(suicid\w*|kill(?:ing)? myself|end(?:ing)? (?:my life|it all)|"
    r"hurt(?:ing)? myself|harm(?:ing)? myself|self[- ]harm|"
    r"(?:don'?t|do not|dont) want to (?:be here|live|wake up|go on)|"
    r"better off without me|no (?:reason|point) (?:to|in) (?:living|live|go on|going on)|"
    r"want to die|wish i (?:was|were) dead)\b", re.I)

# Physical emergencies. Chest symptoms are handled separately below, by
# co-occurrence rather than word order.
MEDICAL_URGENT = re.compile(
    r"\b(can'?t breathe|cannot breathe|trouble breathing|"
    r"short(?:ness)? of breath|struggling to breathe|"
    r"stroke|seizure|unconscious|passed out|overdose|anaphyla\w*|"
    r"coughing up blood|vomiting blood|"
    r"bleeding (?:heavily|badly|a lot|won'?t stop))\b", re.I)

# "chest" plus a symptom word anywhere in the message, in either order.
_CHEST = re.compile(r"\bchest\b", re.I)
_CHEST_SYMPTOM = re.compile(
    r"\b(pain|painful|pressure|tight|tightness|hurts?|hurting|"
    r"heavy|heaviness|crushing|squeez\w*|burning)\b", re.I)


def urgent_target(text: str) -> Optional[str]:
    """The expert an emergency must reach, or None."""
    if SELF_HARM.search(text or ""):
        return "mindful"
    raw = text or ""
    if MEDICAL_URGENT.search(raw):
        return "health"
    if _CHEST.search(raw) and _CHEST_SYMPTOM.search(raw):
        return "health"
    return None


def expert_or_default(eid: Optional[str]) -> str:
    return eid if eid in EXPERTS else DEFAULT_EXPERT


def score_experts(text: str) -> Dict[str, float]:
    """Weighted term scoring. Deliberately local and free: an extra model call
    per turn would burn the daily quota just to decide who answers."""
    # Drop apostrophes first, or "can't breathe" becomes "can t breathe".
    flat = re.sub(r"['\u2019\u02bc]", "", (text or "").lower())
    low = " " + re.sub(r"[^a-z0-9\s-]", " ", flat) + " "
    words = max(1, len(low.split()))
    scores: Dict[str, float] = {}
    for eid, ex in EXPERTS.items():
        if eid in MAKERS:
            continue                  # reached through tools, never by routing
        total = 0.0
        for term, weight in ex["terms"].items():
            if term in low:
                total += float(weight)
        # Long messages get a mild discount so keyword pile-up cannot dominate.
        scores[eid] = total / (1.0 + max(0, words - 25) / 60.0)
    return scores


def route_expert(text: str, current: str,
                 depth: int = 0) -> Tuple[str, float, Dict[str, float]]:
    """Pick the expert best suited to this message.

    `depth` is how many turns this session has already spent with `current`.
    The deeper a consultation runs, the more decisively a challenger has to win
    before it is worth abandoning."""
    current = expert_or_default(current)
    raw = text or ""
    scores = score_experts(text)
    mine = scores.get(current, 0.0)

    # Emergencies first: crisis phrasing often scores zero on every keyword.
    target = urgent_target(raw)
    if target:
        return target, scores.get(target, 0.0), scores

    best = max(scores, key=lambda k: scores[k])
    # "Fresh": nothing to protect yet, or the person asked to change subject.
    fresh = (depth == 0 and current == DEFAULT_EXPERT) or bool(NEW_TOPIC.search(raw))
    floor = ROUTE_FLOOR_FRESH if fresh else ROUTE_FLOOR
    if best == current or scores[best] < floor:
        return current, mine, scores

    if depth > 0:
        # A short message is answering the question that was just asked.
        if len(raw.split()) < ROUTE_MIN_WORDS:
            return current, mine, scores
        # "...too", "by the way..." is a remark, not a new subject.
        if ASIDE_MARKER.search(raw) and not NEW_TOPIC.search(raw):
            return current, mine, scores

    margin = ROUTE_MARGIN + min(ROUTE_STICK * depth, ROUTE_STICK_MAX)
    # Asking outright for something else resets the cost of leaving.
    if NEW_TOPIC.search(raw):
        margin = ROUTE_MARGIN
    if fresh:
        margin = 0.0                # nothing is being left behind
    if scores[best] - mine < margin:
        return current, mine, scores
    return best, scores[best], scores


def consult_depth(session_id: str, expert: str, user_id: Optional[int] = None) -> int:
    """How many of this session's latest turns were handled by `expert`."""
    if not session_id:
        return 0
    depth = 0
    for who in db.sessions.recent_experts(session_id, user_id=user_id):
        if who != expert:
            break
        depth += 1
    return depth
