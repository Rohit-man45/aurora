"""Memories: facts about the person, each with an embedding and a confidence.

A memory that is contradicted by a newer one is not deleted; it is marked
`superseded_by` the newer one, so the history of what changed survives.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora.db.core import placeholders, row, rows, run, transaction

LIVE = "superseded_by IS NULL"


def live(expert: str, min_confidence: float = 0.0) -> List[Dict[str, Any]]:
    """Current memories for an expert, most confident first."""
    return rows("SELECT id, kind, text, embedding, confidence, reinforced, uses FROM memories "
                f"WHERE expert = ? AND {LIVE} AND confidence >= ? ORDER BY confidence DESC",
                (expert, min_confidence))


def top_texts(expert: str, limit: int = 12) -> List[str]:
    found = rows(f"SELECT text FROM memories WHERE expert = ? AND {LIVE} "
                 "ORDER BY confidence DESC LIMIT ?", (expert, limit))
    return [r["text"] for r in found]


def needing_review(expert: str, limit: int = 8) -> List[Dict[str, Any]]:
    return rows(f"SELECT id, text, embedding FROM memories WHERE expert = ? AND needs_review = 1 "
                f"AND {LIVE} ORDER BY id ASC LIMIT ?", (expert, limit))


def add(expert: str, kind: str, text: str, embedding: Optional[bytes],
        source: str, needs_review: bool) -> int:
    return run("INSERT INTO memories (expert, kind, text, embedding, confidence, source, "
               "needs_review) VALUES (?, ?, ?, ?, 0.62, ?, ?)",
               (expert, kind, text, embedding, source, 1 if needs_review else 0)).lastrowid


def reinforce(memory_id: int) -> None:
    """Seen again: a little more confident."""
    run("UPDATE memories SET confidence = MIN(1.0, confidence + 0.08), "
        "reinforced = reinforced + 1, last_used = CURRENT_TIMESTAMP WHERE id = ?", (memory_id,))


def mark_used(ids: List[int]) -> None:
    if ids:
        run("UPDATE memories SET uses = uses + 1, last_used = CURRENT_TIMESTAMP "
            f"WHERE id IN ({placeholders(ids)})", ids)


def apply_review(expert: str, same: List[tuple], contradicts: List[tuple]) -> None:
    """Record a review's verdicts, as (new_id, old_id) pairs.

    same:        the new memory is folded into the old one and deleted
    contradicts: the old memory is superseded by the new one"""
    with transaction() as conn:
        for new_id, old_id in same:
            conn.execute("UPDATE memories SET confidence = MIN(1.0, confidence + 0.08), "
                         "reinforced = reinforced + 1 WHERE id = ?", (old_id,))
            conn.execute("DELETE FROM memories WHERE id = ?", (new_id,))
        for new_id, old_id in contradicts:
            conn.execute("UPDATE memories SET superseded_by = ? WHERE id = ?", (new_id, old_id))
        conn.execute("UPDATE memories SET needs_review = 0 WHERE expert = ?", (expert,))


def clear_review(expert: str) -> None:
    run("UPDATE memories SET needs_review = 0 WHERE expert = ?", (expert,))


def decay(expert: str, drop_below: float) -> None:
    """Memories unused for two weeks lose a little confidence; very weak
    ones are deleted."""
    with transaction() as conn:
        conn.execute("UPDATE memories SET confidence = MAX(0.0, confidence - 0.015) "
                     f"WHERE expert = ? AND {LIVE} "
                     "AND (last_used IS NULL OR last_used < datetime('now', '-14 days'))",
                     (expert,))
        conn.execute("DELETE FROM memories WHERE confidence < ?", (drop_below,))


def list_for(expert: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
    """For the memory panel: live ones first, then by confidence."""
    where, params = ("WHERE expert = ?", (expert,)) if expert else ("", ())
    return rows("SELECT id, expert, kind, text, confidence, reinforced, uses, source, "
                f"superseded_by, last_used, created_at FROM memories {where} "
                "ORDER BY superseded_by IS NOT NULL, confidence DESC, id DESC LIMIT ?",
                (*params, limit))


def get(memory_id: int) -> Optional[Dict[str, Any]]:
    return row("SELECT id, expert, text FROM memories WHERE id = ?", (memory_id,))


def delete(memory_id: int) -> int:
    return run("DELETE FROM memories WHERE id = ?", (memory_id,)).rowcount


def delete_all(expert: Optional[str] = None) -> int:
    if expert:
        return run("DELETE FROM memories WHERE expert = ?", (expert,)).rowcount
    return run("DELETE FROM memories").rowcount
