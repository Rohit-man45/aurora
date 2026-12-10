"""Standing advice: what Aurora has told the person to keep doing, what
would make it wrong, and whether it has since been withdrawn."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from aurora.db.core import owner_clause, rows, run

OPEN = "open"


def add(session_id: str, expert: str, kind: str, statement: str,
        assumptions: List[str], invalidators: List[str], review_at: Optional[str],
        user_id: Optional[int] = None) -> int:
    return run("INSERT INTO standing_advice (session_id, expert, kind, statement, assumptions, "
               "invalidators, review_at, status, user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (session_id, expert, kind, statement, json.dumps(assumptions),
                json.dumps(invalidators), review_at, OPEN, user_id)).lastrowid


def open_items(expert: Optional[str] = None, limit: int = 30, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Advice still in force, newest first, with its lists decoded."""
    own, op = owner_clause(user_id)
    where, params = ("AND expert = ?", (expert,)) if expert else ("", ())
    found = rows("SELECT id, session_id, expert, kind, statement, assumptions, invalidators, "
                 f"review_at, status, created_at FROM standing_advice WHERE status = ? AND {own} {where} "
                 "ORDER BY id DESC LIMIT ?", (OPEN, *op, *params, limit))
    for item in found:
        for field in ("assumptions", "invalidators"):
            try:
                item[field] = json.loads(item[field] or "[]")
            except ValueError:
                item[field] = []
    return found


def everything(limit: int = 60, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """The whole ledger for `user_id`: open items first, then withdrawn ones."""
    own, op = owner_clause(user_id)
    return rows("SELECT id, expert, kind, statement, status, because, instead, review_at, "
                f"created_at, closed_at FROM standing_advice WHERE {own} "
                "ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, id DESC LIMIT ?", (*op, limit))


def close(item_id: int, status: str, because: str = "", instead: str = "", user_id: Optional[int] = None) -> int:
    if user_id is None:
        return run("UPDATE standing_advice SET status = ?, because = ?, instead = ?, "
                   "closed_at = CURRENT_TIMESTAMP WHERE id = ?",
                   (status, because[:400], instead[:600], item_id)).rowcount
    return run("UPDATE standing_advice SET status = ?, because = ?, instead = ?, "
               "closed_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
               (status, because[:400], instead[:600], item_id, int(user_id))).rowcount


def delete_all(user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    return run(f"DELETE FROM standing_advice WHERE {own}", op).rowcount
