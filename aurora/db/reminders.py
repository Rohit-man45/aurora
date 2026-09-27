"""Reminders: a subject, a due time, and whether it has been done."""

from __future__ import annotations

from typing import Any, Dict, List

from aurora.db.core import rows, run

FIELDS = "id, subject, due_at, expert, session_id, done, created_at"


def add(subject: str, due_at: str, expert: str, session_id: str) -> int:
    return run("INSERT INTO reminders (subject, due_at, expert, session_id) VALUES (?, ?, ?, ?)",
               (subject, due_at, expert, session_id)).lastrowid


def list_all(include_done: bool = False) -> List[Dict[str, Any]]:
    where = "" if include_done else "WHERE done = 0"
    return rows(f"SELECT {FIELDS} FROM reminders {where} ORDER BY due_at ASC")


def due(now: str) -> List[Dict[str, Any]]:
    """Open reminders whose time has come (`now` as 'YYYY-MM-DD HH:MM:SS')."""
    return rows(f"SELECT {FIELDS} FROM reminders WHERE done = 0 AND due_at <= ? "
                "ORDER BY due_at ASC", (now,))


def mark_done(reminder_id: int) -> int:
    return run("UPDATE reminders SET done = 1 WHERE id = ?", (reminder_id,)).rowcount


def mark_all_done() -> int:
    return run("UPDATE reminders SET done = 1 WHERE done = 0").rowcount
