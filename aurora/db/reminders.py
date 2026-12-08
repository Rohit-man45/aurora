"""Reminders: a subject, a due time, and whether it has been done."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora.db.core import owner_clause, rows, run

FIELDS = "id, subject, due_at, expert, session_id, done, user_id, created_at"


def add(subject: str, due_at: str, expert: str, session_id: str, user_id: Optional[int] = None) -> int:
    return run("INSERT INTO reminders (subject, due_at, expert, session_id, user_id) VALUES (?, ?, ?, ?, ?)",
               (subject, due_at, expert, session_id, user_id)).lastrowid


def list_all(include_done: bool = False, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    own, op = owner_clause(user_id)
    where = f"WHERE {own}" if include_done else f"WHERE {own} AND done = 0"
    return rows(f"SELECT {FIELDS} FROM reminders {where} ORDER BY due_at ASC", op)


def due(now: str, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Open reminders whose time has come (`now` as 'YYYY-MM-DD HH:MM:SS')."""
    own, op = owner_clause(user_id)
    return rows(f"SELECT {FIELDS} FROM reminders WHERE {own} AND done = 0 AND due_at <= ? "
                "ORDER BY due_at ASC", (*op, now))


def mark_done(reminder_id: int, user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    return run(f"UPDATE reminders SET done = 1 WHERE id = ? AND {own}", (reminder_id, *op)).rowcount


def mark_all_done(user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    return run(f"UPDATE reminders SET done = 1 WHERE done = 0 AND {own}", op).rowcount
