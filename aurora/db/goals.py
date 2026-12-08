"""Goals: what Aurora follows up on, when it runs next, and the check-in it
has written but not yet shown.

status is 'active', 'done' (a one-off that has run), 'stopped' (by the
person) or 'failed' (MAX_FAILURES runs in a row went wrong)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora.db.core import owner_clause, row, rows, run

FIELDS = ("id, task, schedule, every_minutes, next_run_at, expert, session_id, status, "
          "runs, failures, last_run_at, last_error, pending, pending_at, user_id, created_at")
MAX_FAILURES = 5


def add(task: str, schedule: str, every_minutes: int, next_run_at: str,
        expert: str, session_id: str, user_id: Optional[int] = None) -> int:
    return run("INSERT INTO goals (task, schedule, every_minutes, next_run_at, expert, "
               "session_id, user_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (task, schedule, every_minutes, next_run_at, expert, session_id, user_id)).lastrowid


def get(goal_id: int, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if user_id is None:
        return row(f"SELECT {FIELDS} FROM goals WHERE id = ?", (goal_id,))
    return row(f"SELECT {FIELDS} FROM goals WHERE id = ? AND user_id = ?", (goal_id, int(user_id)))


def active(user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    own, op = owner_clause(user_id)
    return rows(f"SELECT {FIELDS} FROM goals WHERE status = 'active' AND {own} ORDER BY next_run_at ASC", op)


def count_active(user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    return row(f"SELECT COUNT(*) AS n FROM goals WHERE status = 'active' AND {own}", op)["n"]


def due(now: str) -> List[Dict[str, Any]]:
    """Active goals whose time has come (`now` as 'YYYY-MM-DD HH:MM:SS')."""
    return rows(f"SELECT {FIELDS} FROM goals WHERE status = 'active' AND next_run_at <= ? "
                "ORDER BY next_run_at ASC", (now,))


def with_pending(user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Check-ins written and waiting to be shown."""
    own, op = owner_clause(user_id)
    return rows(f"SELECT {FIELDS} FROM goals WHERE pending IS NOT NULL AND {own} ORDER BY pending_at ASC", op)


def record_run(goal_id: int, check_in: str, ran_at: str,
               next_run_at: Optional[str], status: str) -> None:
    """A run that worked: keep its check-in (replacing any unseen one) and move on."""
    run("UPDATE goals SET pending = ?, pending_at = ?, last_run_at = ?, next_run_at = ?, "
        "status = ?, runs = runs + 1, failures = 0, last_error = NULL WHERE id = ?",
        (check_in, ran_at, ran_at, next_run_at, status, goal_id))


def record_failure(goal_id: int, error: str, retry_at: str) -> None:
    """A run that went wrong: try again later, and give up after MAX_FAILURES."""
    run("UPDATE goals SET failures = failures + 1, last_error = ?, next_run_at = ?, "
        "status = CASE WHEN failures + 1 >= ? THEN 'failed' ELSE status END WHERE id = ?",
        (error, retry_at, MAX_FAILURES, goal_id))


def clear_pending(goal_id: int, user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    return run(f"UPDATE goals SET pending = NULL, pending_at = NULL WHERE id = ? AND {own}",
               (goal_id, *op)).rowcount


def stop(goal_id: int, user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    return run(f"UPDATE goals SET status = 'stopped', pending = NULL WHERE id = ? AND {own} "
               "AND status = 'active'", (goal_id, *op)).rowcount
