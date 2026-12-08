"""Conversations: the session list and every turn in them."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora.db.core import owner_clause, row, rows, run, transaction

TURN_FIELDS = ("id, session_id, role, content, has_image, file_name, file_kind, "
               "expert, user_id, created_at")


def _title(text: str) -> str:
    title = (text or "New session").strip().replace("\n", " ") or "New session"
    return title[:57] + "…" if len(title) > 58 else title


def ensure(session_id: str, first_message: str, user_id: Optional[int] = None) -> None:
    """Create the session on its first turn, titled from that message."""
    run("INSERT OR IGNORE INTO chat_sessions (session_id, title, user_id) VALUES (?, ?, ?)",
        (session_id, _title(first_message), user_id))


def log_turn(session_id: str, role: str, content: str, has_image: bool = False,
             file_name: Optional[str] = None, file_kind: Optional[str] = None,
             expert: Optional[str] = None, user_id: Optional[int] = None) -> None:
    run("INSERT INTO conversation_history "
        "(session_id, role, content, has_image, file_name, file_kind, expert, user_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, role, content, 1 if has_image else 0, file_name, file_kind, expert, user_id))


def history(session_id: str, limit: int, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """The last `limit` turns of one session, oldest first."""
    own, op = owner_clause(user_id)
    recent = rows(f"SELECT {TURN_FIELDS} FROM conversation_history "
                  f"WHERE session_id = ? AND {own} ORDER BY id DESC LIMIT ?",
                  (session_id, *op, limit))
    return list(reversed(recent))


def recent_turns(limit: int, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """The last `limit` turns across this user's sessions, oldest first."""
    own, op = owner_clause(user_id)
    recent = rows(f"SELECT {TURN_FIELDS} FROM conversation_history WHERE {own} ORDER BY id DESC LIMIT ?",
                  (*op, limit))
    return list(reversed(recent))


def list_all(limit: int = 100, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Every session owned by `user_id`, most recently active first."""
    own_h, op_h = owner_clause(user_id, "h")
    own_s, op_s = owner_clause(user_id, "s")
    found = rows(
        "SELECT h.session_id AS session_id, "
        "       COALESCE(s.title, MIN(h.content)) AS title, "
        "       COALESCE(s.created_at, MIN(h.created_at)) AS created_at, "
        "       COUNT(h.id) AS messages, MAX(h.created_at) AS last_at "
        "FROM conversation_history h "
        f"LEFT JOIN chat_sessions s ON s.session_id = h.session_id AND {own_s} "
        f"WHERE h.session_id IS NOT NULL AND h.session_id != '' AND {own_h} "
        "GROUP BY h.session_id ORDER BY MAX(h.created_at) DESC LIMIT ?",
        (*op_s, *op_h, limit))
    for session in found:
        session["title"] = _title(session["title"] or "Session")
    return found


def get(session_id: str, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    own, op = owner_clause(user_id)
    return row(f"SELECT session_id, title, created_at FROM chat_sessions WHERE session_id = ? AND {own}",
               (session_id, *op))


def turns(session_id: str, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Every turn of one session owned by `user_id`, oldest first."""
    own, op = owner_clause(user_id)
    return rows(f"SELECT {TURN_FIELDS} FROM conversation_history "
                f"WHERE session_id = ? AND {own} ORDER BY id ASC", (session_id, *op))


def delete(session_id: str, user_id: Optional[int] = None) -> int:
    """Delete a session and its turns for `user_id`."""
    own, op = owner_clause(user_id)
    with transaction() as conn:
        conn.execute(f"DELETE FROM conversation_history WHERE session_id = ? AND {own}", (session_id, *op))
        return conn.execute(f"DELETE FROM chat_sessions WHERE session_id = ? AND {own}",
                            (session_id, *op)).rowcount


def delete_all(user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    with transaction() as conn:
        removed = conn.execute(f"DELETE FROM conversation_history WHERE {own}", op).rowcount
        conn.execute(f"DELETE FROM chat_sessions WHERE {own}", op)
    return removed


def search(text: str, limit: int, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Turns containing `text` (case-insensitive) for `user_id`, newest first."""
    own_h, op_h = owner_clause(user_id, "h")
    own_x, op_x = owner_clause(user_id, "x")
    return rows(
        "SELECT h.session_id, h.role, h.content, h.expert, h.created_at, "
        f"(SELECT COUNT(*) FROM conversation_history x WHERE x.session_id = h.session_id AND {own_x}) AS turns "
        f"FROM conversation_history h WHERE {own_h} AND LOWER(h.content) LIKE ? "
        "ORDER BY h.id DESC LIMIT ?", (*op_x, *op_h, f"%{text.lower()}%", limit))


def recent_experts(session_id: str, limit: int = 12, user_id: Optional[int] = None) -> List[str]:
    """Who handled this session's last few user turns, newest first."""
    own, op = owner_clause(user_id)
    found = rows(f"SELECT expert FROM conversation_history WHERE session_id = ? AND {own} AND role = 'user' "
                 "ORDER BY id DESC LIMIT ?", (session_id, *op, limit))
    return [r["expert"] for r in found]


def main_expert(session_id: str, user_id: Optional[int] = None) -> Optional[str]:
    """The expert who handled most of this session."""
    own, op = owner_clause(user_id)
    found = row(f"SELECT expert, COUNT(*) AS n FROM conversation_history "
                f"WHERE session_id = ? AND {own} AND expert IS NOT NULL AND expert != '' "
                "GROUP BY expert ORDER BY n DESC LIMIT 1", (session_id, *op))
    return found["expert"] if found else None
