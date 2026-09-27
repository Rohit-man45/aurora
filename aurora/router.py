"""Which specialist answers this turn.

Keyword scoring with hysteresis: a challenger has to beat the expert already
consulting by a margin that grows with the depth of the consultation, so
"and work is stressful too" does not abandon a medical history mid-way. An
emergency (self-harm, chest pain, breathing) overrides all of it."""

from __future__ import annotations

import re
from typing import Dict, Optional, Tuple

from aurora.db import _conn, _db_lock
from aurora.experts import MAKERS, DEFAULT_EXPERT, EXPERTS


# A challenger must beat the incumbent by this margin to take over, which stops
# the router flip-flopping on messages that touch two domains.
ROUTE_MARGIN = 3.0
ROUTE_FLOOR = 4.0
# Nothing is being interrupted on the first turn, so one clear term is enough.
ROUTE_FLOOR_FRESH = 2.0
# Switching cost rises with engagement. Six turns into taking a history, an
# aside like "I've been stressed at work too" is a remark, not a new subject —
# and throwing the consultation away to answer it is the worst thing the router
# can do. Each turn already spent with an expert makes it harder to leave.
ROUTE_STICK = 1.0
ROUTE_STICK_MAX = 4.0
# Below this many words a message is an answer to what was just asked, never a
# change of subject. "yes", "about 38.9", "three weeks now".
ROUTE_MIN_WORDS = 5

# Keyword scores cannot separate an aside from a new subject on magnitude alone
# — "I've been stressed at work too" scores higher than "teach me recursion".
# What separates them is how the person framed it, so the router reads that.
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


# Chest symptoms defeat an ordered pattern: "pressure in my chest" reverses the
# order, and "chest feels like there's pressure" puts an apostrophe in the gap.
# Co-occurrence in one message is the reliable test, and erring toward Vita on
# a chest complaint is the right direction to err.
_CHEST = re.compile(r"\bchest\b", re.I)
_CHEST_SYMPTOM = re.compile(
    r"\b(pain|painful|pressure|tight|tightness|hurts?|hurting|"
    r"heavy|heaviness|crushing|squeez\w*|burning)\b", re.I)


def urgent_target(text: str) -> Optional[str]:
    """The expert an emergency must reach, or None.

    Kept as one function over two patterns because the earlier version listed
    the crisis phrases separately inside the medical pattern as well, and the
    two copies drifted — phrases reached one and not the other, so a person in
    crisis stayed with whichever expert they happened to be talking to."""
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
    # Drop apostrophes before splitting on punctuation, or "can't breathe"
    # becomes "can t breathe" and matches no term at all — which scored a
    # respiratory emergency as zero for every expert.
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

    # Emergencies are checked BEFORE anything else. They are routed explicitly
    # rather than through the keyword table, because crisis phrasing often
    # carries no scoring term at all — "there's no reason to live" scores zero
    # for every expert, and the score floor below would have returned early and
    # stranded the person wherever they happened to be.
    target = urgent_target(raw)
    if target:
        return target, scores.get(target, 0.0), scores

    best = max(scores, key=lambda k: scores[k])
    # The floor protects a consultation in progress from a weak match. At the
    # front door there is nothing to protect: "I have a fever" is one strong
    # term, scores below the floor, and used to be answered by the
    # all-rounder while the health expert sat there unused.
    # Asking outright to change the subject lowers the floor as well as the
    # margin below — the floor exists to protect a consultation from a weak
    # match, not to argue with someone who just said "forget that".
    fresh = (depth == 0 and current == DEFAULT_EXPERT) or bool(NEW_TOPIC.search(raw))
    floor = ROUTE_FLOOR_FRESH if fresh else ROUTE_FLOOR
    if best == current or scores[best] < floor:
        return current, mine, scores

    if depth > 0:
        # A short message is answering the question that was just asked.
        if len(raw.split()) < ROUTE_MIN_WORDS:
            return current, mine, scores
        # "...too", "also...", "by the way..." mark a remark appended to the
        # current subject. Abandoning a consultation to chase one is the single
        # worst thing the router can do.
        if ASIDE_MARKER.search(raw) and not NEW_TOPIC.search(raw):
            return current, mine, scores

    margin = ROUTE_MARGIN + min(ROUTE_STICK * depth, ROUTE_STICK_MAX)
    # Asking outright for something else resets the cost of leaving.
    if NEW_TOPIC.search(raw):
        margin = ROUTE_MARGIN
    if fresh:
        # Nothing is being left behind, so there is nothing to charge for it.
        # "my back has been aching for a week" scores 2.0 against an incumbent
        # on 0.0 and was still kept by the all-rounder.
        margin = 0.0
    if scores[best] - mine < margin:
        return current, mine, scores
    return best, scores[best], scores


def consult_depth(session_id: str, expert: str) -> int:
    """Turns this session has already spent with this expert, most recent
    first — the run stops at the first turn handled by someone else, so a
    handover starts the new expert's investment from zero."""
    if not session_id:
        return 0
    with _db_lock:
        rows = _conn.execute(
            "SELECT expert FROM conversation_history WHERE session_id = ? AND role = 'user' "
            "ORDER BY id DESC LIMIT 12", (session_id,)).fetchall()
    depth = 0
    for r in rows:
        if r["expert"] != expert:
            break
        depth += 1
    return depth
