"""Self-learning: turning corrections into rules.

A turn is scanned for approval or complaint; a complaint becomes a reflection
that is synthesised into a rule, and rules that keep being useful are
reinforced while the rest decay out of the active set."""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from aurora.db import _conn, _db_lock
from aurora.experts import DEFAULT_EXPERT


REFLECTION_PROMPT = (
    "Analyze this conversation and user correction. Synthesize an explicit, "
    "permanent 1-sentence behavioral rule that prevents this mistake in the "
    "future. Return ONLY the rule text, nothing else."
)


RULE_FIELDS = ("id, category, rule_text, expert, confidence, hits, misses, "
               "uses, source, last_used, created_at")

# Only the strongest rules are injected. An unbounded rulebook grows the prompt
# on every turn, slows the reply and buries the rules that actually matter.
ACTIVE_RULE_LIMIT = 8
CONSOLIDATE_AFTER = 3          # unconsumed signals before a review is triggered
RULE_FLOOR = 0.18              # below this a rule is retired


def fetch_rules(expert: Optional[str] = None, active_only: bool = False) -> List[sqlite3.Row]:
    """Rules for one expert, or every rule when expert is None.

    Each specialist keeps its own lesson book — a correction taught to the
    coach should not change how the health expert phrases a lab result."""
    with _db_lock:
        if expert is None:
            return _conn.execute(
                f"SELECT {RULE_FIELDS} FROM agent_rules "
                "ORDER BY COALESCE(confidence,0.55) DESC, id ASC"
            ).fetchall()
        if active_only:
            return _conn.execute(
                f"SELECT {RULE_FIELDS} FROM agent_rules "
                "WHERE COALESCE(expert,'allrounder') = ? AND COALESCE(confidence,0.55) >= ? "
                "ORDER BY COALESCE(confidence,0.55) DESC, id ASC LIMIT ?",
                (expert, RULE_FLOOR, ACTIVE_RULE_LIMIT),
            ).fetchall()
        return _conn.execute(
            f"SELECT {RULE_FIELDS} FROM agent_rules "
            "WHERE COALESCE(expert,'allrounder') = ? "
            "ORDER BY COALESCE(confidence,0.55) DESC, id ASC",
            (expert,),
        ).fetchall()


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


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", " ", (t or "").lower())


def similarity(a: str, b: str) -> float:
    import difflib
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def detect_signal(user_text: str, prev_user: str, prev_ai: str) -> Optional[Tuple[str, float]]:
    """Classify this turn against the previous one. Local, free and instant —
    an extra model call per turn would burn the daily quota just to observe."""
    t = " " + _norm(user_text).strip() + " "
    if len(t.strip()) < 2:
        return None

    for m in NEGATIVE_MARKERS:
        if _norm(m).strip() in t:
            return ("negative", 1.0)

    # Re-asking the same thing means the previous answer did not land.
    if prev_user and similarity(user_text, prev_user) > 0.72:
        return ("repeat", 0.8)

    for m in POSITIVE_MARKERS:
        if _norm(m).strip() in t:
            return ("positive", 0.6)
    return None


def record_signal(session_id: str, expert: str, kind: str, weight: float,
                  user_text: str, ai_text: str) -> None:
    with _db_lock:
        _conn.execute(
            "INSERT INTO learning_signals "
            "(session_id, expert, kind, weight, user_text, ai_text) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, expert, kind, weight, (user_text or "")[:600], (ai_text or "")[:900]),
        )
        _conn.commit()


def reinforce(expert: str, rule_ids: List[int], positive: bool, weight: float = 1.0) -> None:
    """Credit assignment: rules that were in the prompt when the user reacted
    move toward or away from confidence. Free, and it runs every turn."""
    if not rule_ids:
        return
    delta = (0.06 if positive else -0.11) * weight
    marks = ",".join("?" for _ in rule_ids)
    with _db_lock:
        _conn.execute(
            f"UPDATE agent_rules SET "
            f"  confidence = MAX(0.0, MIN(1.0, COALESCE(confidence,0.55) + ?)), "
            f"  hits   = hits   + ?, "
            f"  misses = misses + ? "
            f"WHERE id IN ({marks})",
            [delta, 1 if positive else 0, 0 if positive else 1, *rule_ids],
        )
        _conn.execute(
            f"DELETE FROM agent_rules WHERE id IN ({marks}) AND confidence < ?",
            [*rule_ids, RULE_FLOOR],
        )
        _conn.commit()


def mark_used(rule_ids: List[int]) -> None:
    if not rule_ids:
        return
    marks = ",".join("?" for _ in rule_ids)
    with _db_lock:
        _conn.execute(
            f"UPDATE agent_rules SET uses = uses + 1, last_used = CURRENT_TIMESTAMP "
            f"WHERE id IN ({marks})", rule_ids)
        _conn.commit()


def open_signals(expert: str) -> List[sqlite3.Row]:
    with _db_lock:
        return _conn.execute(
            "SELECT id, kind, weight, user_text, ai_text FROM learning_signals "
            "WHERE expert = ? AND consumed = 0 ORDER BY id ASC LIMIT 40",
            (expert,),
        ).fetchall()


def consume_signals(ids: List[int]) -> None:
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    with _db_lock:
        _conn.execute(
            f"UPDATE learning_signals SET consumed = 1 WHERE id IN ({marks})", ids)
        _conn.commit()


def replace_rules(expert: str, rules: List[Dict[str, Any]]) -> int:
    """Swap in a consolidated rulebook, preserving the stats of rules that
    survived the review so their history is not reset."""
    with _db_lock:
        existing = _conn.execute(
            "SELECT id, rule_text, hits, misses, uses FROM agent_rules "
            "WHERE COALESCE(expert,'allrounder') = ?", (expert,)).fetchall()
        prior = {r["rule_text"].strip().lower(): r for r in existing}
        _conn.execute("DELETE FROM agent_rules WHERE COALESCE(expert,'allrounder') = ?",
                      (expert,))
        kept = 0
        for r in rules[:ACTIVE_RULE_LIMIT + 4]:
            text = str(r.get("text", "")).strip()
            if not text:
                continue
            conf = float(r.get("confidence", 0.6))
            conf = max(0.05, min(1.0, conf))
            old = prior.get(text.lower())
            _conn.execute(
                "INSERT INTO agent_rules "
                "(category, rule_text, expert, confidence, hits, misses, uses, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("learned", text, expert, conf,
                 old["hits"] if old else 0, old["misses"] if old else 0,
                 old["uses"] if old else 0, "consolidated"),
            )
            kept += 1
        _conn.commit()
    return kept


def insert_rule(category: str, rule_text: str, expert: str = DEFAULT_EXPERT) -> int:
    with _db_lock:
        cur = _conn.execute(
            "INSERT INTO agent_rules (category, rule_text, expert) VALUES (?, ?, ?)",
            (category, rule_text, expert),
        )
        _conn.commit()
        return int(cur.lastrowid)


def delete_rule(rule_id: int) -> int:
    with _db_lock:
        cur = _conn.execute("DELETE FROM agent_rules WHERE id = ?", (rule_id,))
        _conn.commit()
        return cur.rowcount
