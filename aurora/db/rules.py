"""Learned rules and the signals they are learned from.

A signal is one piece of evidence ("that's wrong", "thanks"). Signals pile
up until a review turns them into rules; each rule carries a confidence
that rises when it helps and falls when it doesn't.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora.db.core import placeholders, rows, run, transaction

RULE_FIELDS = ("id, category, rule_text, expert, confidence, hits, misses, "
               "uses, source, last_used, created_at")

# Rules are per expert; a NULL expert is an old row from before that existed.
EXPERT = "COALESCE(expert, 'allrounder')"
CONFIDENCE = "COALESCE(confidence, 0.55)"


# ── rules ─────────────────────────────────────────────────────────────────

def all_rules() -> List[Dict[str, Any]]:
    return rows(f"SELECT {RULE_FIELDS} FROM agent_rules ORDER BY {CONFIDENCE} DESC, id ASC")


def for_expert(expert: str) -> List[Dict[str, Any]]:
    return rows(f"SELECT {RULE_FIELDS} FROM agent_rules WHERE {EXPERT} = ? "
                f"ORDER BY {CONFIDENCE} DESC, id ASC", (expert,))


def strongest(expert: str, floor: float, limit: int) -> List[Dict[str, Any]]:
    """The rules confident enough to go in the prompt."""
    return rows(f"SELECT {RULE_FIELDS} FROM agent_rules "
                f"WHERE {EXPERT} = ? AND {CONFIDENCE} >= ? "
                f"ORDER BY {CONFIDENCE} DESC, id ASC LIMIT ?", (expert, floor, limit))


def count_by_expert() -> Dict[str, int]:
    found = rows(f"SELECT {EXPERT} AS expert, COUNT(*) AS n FROM agent_rules GROUP BY 1")
    return {r["expert"]: r["n"] for r in found}


def add(category: str, text: str, expert: str) -> int:
    return run("INSERT INTO agent_rules (category, rule_text, expert) VALUES (?, ?, ?)",
               (category, text, expert)).lastrowid


def delete(rule_id: int) -> int:
    return run("DELETE FROM agent_rules WHERE id = ?", (rule_id,)).rowcount


def delete_all(expert: Optional[str] = None) -> int:
    if expert:
        return run(f"DELETE FROM agent_rules WHERE {EXPERT} = ?", (expert,)).rowcount
    return run("DELETE FROM agent_rules").rowcount


def mark_used(rule_ids: List[int]) -> None:
    if rule_ids:
        run("UPDATE agent_rules SET uses = uses + 1, last_used = CURRENT_TIMESTAMP "
            f"WHERE id IN ({placeholders(rule_ids)})", rule_ids)


def adjust(rule_ids: List[int], delta: float, helped: bool, floor: float) -> None:
    """Move these rules' confidence by `delta`, count a hit or a miss, and
    delete any that fall below `floor`."""
    if not rule_ids:
        return
    marks = placeholders(rule_ids)
    with transaction() as conn:
        conn.execute(
            f"UPDATE agent_rules SET "
            f"confidence = MAX(0.0, MIN(1.0, {CONFIDENCE} + ?)), "
            f"hits = hits + ?, misses = misses + ? WHERE id IN ({marks})",
            [delta, 1 if helped else 0, 0 if helped else 1, *rule_ids])
        conn.execute(f"DELETE FROM agent_rules WHERE id IN ({marks}) AND confidence < ?",
                     [*rule_ids, floor])


def replace_for_expert(expert: str, new_rules: List[Dict[str, Any]], limit: int) -> int:
    """Swap in a reviewed rulebook. A rule that survives the review keeps
    its hit/miss history instead of starting again from zero."""
    with transaction() as conn:
        old = {r["rule_text"].strip().lower(): r for r in conn.execute(
            f"SELECT rule_text, hits, misses, uses FROM agent_rules WHERE {EXPERT} = ?", (expert,))}
        conn.execute(f"DELETE FROM agent_rules WHERE {EXPERT} = ?", (expert,))
        kept = 0
        for rule in new_rules[:limit]:
            text = str(rule.get("text", "")).strip()
            if not text:
                continue
            confidence = max(0.05, min(1.0, float(rule.get("confidence", 0.6))))
            history = old.get(text.lower())
            conn.execute(
                "INSERT INTO agent_rules (category, rule_text, expert, confidence, "
                "hits, misses, uses, source) VALUES ('learned', ?, ?, ?, ?, ?, ?, 'consolidated')",
                (text, expert, confidence,
                 history["hits"] if history else 0,
                 history["misses"] if history else 0,
                 history["uses"] if history else 0))
            kept += 1
    return kept


# ── signals ───────────────────────────────────────────────────────────────

def add_signal(session_id: str, expert: str, kind: str, weight: float,
               user_text: str, ai_text: str) -> None:
    run("INSERT INTO learning_signals (session_id, expert, kind, weight, user_text, ai_text) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, expert, kind, weight, (user_text or "")[:600], (ai_text or "")[:900]))


def open_signals(expert: str, limit: int = 40) -> List[Dict[str, Any]]:
    return rows("SELECT id, kind, weight, user_text, ai_text FROM learning_signals "
                "WHERE expert = ? AND consumed = 0 ORDER BY id ASC LIMIT ?", (expert, limit))


def consume_signals(ids: List[int]) -> None:
    if ids:
        run(f"UPDATE learning_signals SET consumed = 1 WHERE id IN ({placeholders(ids)})", ids)


def pending_counts(expert: Optional[str] = None) -> Dict[str, int]:
    where, params = ("AND expert = ?", (expert,)) if expert else ("", ())
    found = rows("SELECT expert, COUNT(*) AS n FROM learning_signals "
                 f"WHERE consumed = 0 {where} GROUP BY expert", params)
    return {r["expert"]: r["n"] for r in found}


def recent_signals(expert: Optional[str] = None, limit: int = 8) -> List[Dict[str, Any]]:
    where, params = ("WHERE expert = ?", (expert,)) if expert else ("", ())
    return rows(f"SELECT kind, user_text, created_at FROM learning_signals {where} "
                "ORDER BY id DESC LIMIT ?", (*params, limit))
