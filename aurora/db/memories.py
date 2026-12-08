"""Memories: facts about the person, each with an embedding and a confidence.

A memory that is contradicted by a newer one is not deleted; it is marked
`superseded_by` the newer one, so the history of what changed survives.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora.db.core import owner_clause, placeholders, row, rows, run, transaction

LIVE = "superseded_by IS NULL"


def live(expert: str, min_confidence: float = 0.0, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Current memories for an expert, most confident first."""
    own, op = owner_clause(user_id)
    return rows("SELECT id, kind, text, embedding, confidence, reinforced, uses FROM memories "
                f"WHERE expert = ? AND {own} AND {LIVE} AND confidence >= ? ORDER BY confidence DESC",
                (expert, *op, min_confidence))


def top_texts(expert: str, limit: int = 12, user_id: Optional[int] = None) -> List[str]:
    own, op = owner_clause(user_id)
    found = rows(f"SELECT text FROM memories WHERE expert = ? AND {own} AND {LIVE} "
                 "ORDER BY confidence DESC LIMIT ?", (expert, *op, limit))
    return [r["text"] for r in found]


def needing_review(expert: str, limit: int = 8, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    own, op = owner_clause(user_id)
    return rows(f"SELECT id, text, embedding FROM memories WHERE expert = ? AND {own} AND needs_review = 1 "
                f"AND {LIVE} ORDER BY id ASC LIMIT ?", (expert, *op, limit))


def add(expert: str, kind: str, text: str, embedding: Optional[bytes],
        source: str, needs_review: bool, user_id: Optional[int] = None) -> int:
    return run("INSERT INTO memories (expert, kind, text, embedding, confidence, source, "
               "needs_review, user_id) VALUES (?, ?, ?, ?, 0.62, ?, ?, ?)",
               (expert, kind, text, embedding, source, 1 if needs_review else 0, user_id)).lastrowid


def reinforce(memory_id: int) -> None:
    """Seen again: a little more confident."""
    run("UPDATE memories SET confidence = MIN(1.0, confidence + 0.08), "
        "reinforced = reinforced + 1, last_used = CURRENT_TIMESTAMP WHERE id = ?", (memory_id,))


def mark_used(ids: List[int]) -> None:
    if ids:
        run("UPDATE memories SET uses = uses + 1, last_used = CURRENT_TIMESTAMP "
            f"WHERE id IN ({placeholders(ids)})", ids)


def apply_review(expert: str, same: List[tuple], contradicts: List[tuple], user_id: Optional[int] = None) -> None:
    """Record a review's verdicts, as (new_id, old_id) pairs.

    same:        the new memory is folded into the old one and deleted
    contradicts: the old memory is superseded by the new one"""
    own, op = owner_clause(user_id)
    with transaction() as conn:
        for new_id, old_id in same:
            conn.execute("UPDATE memories SET confidence = MIN(1.0, confidence + 0.08), "
                         "reinforced = reinforced + 1 WHERE id = ?", (old_id,))
            conn.execute("DELETE FROM memories WHERE id = ?", (new_id,))
        for new_id, old_id in contradicts:
            conn.execute("UPDATE memories SET superseded_by = ? WHERE id = ?", (new_id, old_id))
        conn.execute(f"UPDATE memories SET needs_review = 0 WHERE expert = ? AND {own}", (expert, *op))


def clear_review(expert: str, user_id: Optional[int] = None) -> None:
    own, op = owner_clause(user_id)
    run(f"UPDATE memories SET needs_review = 0 WHERE expert = ? AND {own}", (expert, *op))


def decay(expert: str, drop_below: float, user_id: Optional[int] = None) -> None:
    """Memories unused for two weeks lose a little confidence; very weak
    ones are deleted."""
    own, op = owner_clause(user_id)
    with transaction() as conn:
        conn.execute("UPDATE memories SET confidence = MAX(0.0, confidence - 0.015) "
                     f"WHERE expert = ? AND {own} AND {LIVE} "
                     "AND (last_used IS NULL OR last_used < datetime('now', '-14 days'))",
                     (expert, *op))
        conn.execute(f"DELETE FROM memories WHERE {own} AND confidence < ?", (*op, drop_below))


def list_for(expert: Optional[str] = None, limit: int = 200, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """For the memory panel: live ones first, then by confidence."""
    own, op = owner_clause(user_id)
    where = f"WHERE {own} AND expert = ?" if expert else f"WHERE {own}"
    params: tuple[Any, ...] = (*op, expert) if expert else op
    return rows("SELECT id, expert, kind, text, confidence, reinforced, uses, source, "
                f"superseded_by, last_used, created_at FROM memories {where} "
                "ORDER BY superseded_by IS NOT NULL, confidence DESC, id DESC LIMIT ?",
                (*params, limit))


def get(memory_id: int, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    own, op = owner_clause(user_id)
    return row(f"SELECT id, expert, text FROM memories WHERE id = ? AND {own}", (memory_id, *op))


def delete(memory_id: int, user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    return run(f"DELETE FROM memories WHERE id = ? AND {own}", (memory_id, *op)).rowcount


def delete_all(expert: Optional[str] = None, user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    if expert:
        return run(f"DELETE FROM memories WHERE {own} AND expert = ?", (*op, expert)).rowcount
    return run(f"DELETE FROM memories WHERE {own}", op).rowcount
