"""Conversations: the session list and every turn in them."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora.db.core import row, rows, run, transaction

TURN_FIELDS = ("id, session_id, role, content, has_image, file_name, file_kind, "
               "expert, created_at")


def _title(text: str) -> str:
    title = (text or "New session").strip().replace("\n", " ") or "New session"
    return title[:57] + "…" if len(title) > 58 else title


def ensure(session_id: str, first_message: str) -> None:
    """Create the session on its first turn, titled from that message."""
    run("INSERT OR IGNORE INTO chat_sessions (session_id, title) VALUES (?, ?)",
        (session_id, _title(first_message)))


def log_turn(session_id: str, role: str, content: str, has_image: bool = False,
             file_name: Optional[str] = None, file_kind: Optional[str] = None,
             expert: Optional[str] = None) -> None:
    run("INSERT INTO conversation_history "
        "(session_id, role, content, has_image, file_name, file_kind, expert) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (session_id, role, content, 1 if has_image else 0, file_name, file_kind, expert))


def history(session_id: str, limit: int) -> List[Dict[str, Any]]:
    """The last `limit` turns of one session, oldest first."""
    recent = rows(f"SELECT {TURN_FIELDS} FROM conversation_history "
                  "WHERE session_id = ? ORDER BY id DESC LIMIT ?", (session_id, limit))
    return list(reversed(recent))


def recent_turns(limit: int) -> List[Dict[str, Any]]:
    """The last `limit` turns across every session, oldest first."""
    recent = rows(f"SELECT {TURN_FIELDS} FROM conversation_history ORDER BY id DESC LIMIT ?",
                  (limit,))
    return list(reversed(recent))


def list_all(limit: int = 100) -> List[Dict[str, Any]]:
    """Every session, most recently active first.

    Built from the message log, so a conversation is never lost just because
    its session row is missing."""
    found = rows(
        "SELECT h.session_id AS session_id, "
        "       COALESCE(s.title, MIN(h.content)) AS title, "
        "       COALESCE(s.created_at, MIN(h.created_at)) AS created_at, "
        "       COUNT(h.id) AS messages, MAX(h.created_at) AS last_at "
        "FROM conversation_history h "
        "LEFT JOIN chat_sessions s ON s.session_id = h.session_id "
        "WHERE h.session_id IS NOT NULL AND h.session_id != '' "
        "GROUP BY h.session_id ORDER BY MAX(h.created_at) DESC LIMIT ?", (limit,))
    for session in found:
        session["title"] = _title(session["title"] or "Session")
    return found


def get(session_id: str) -> Optional[Dict[str, Any]]:
    return row("SELECT session_id, title, created_at FROM chat_sessions WHERE session_id = ?",
               (session_id,))


def turns(session_id: str) -> List[Dict[str, Any]]:
    """Every turn of one session, oldest first."""
    return rows(f"SELECT {TURN_FIELDS} FROM conversation_history "
                "WHERE session_id = ? ORDER BY id ASC", (session_id,))


def delete(session_id: str) -> int:
    """Delete a session and its turns. Returns how many sessions were removed."""
    with transaction() as conn:
        conn.execute("DELETE FROM conversation_history WHERE session_id = ?", (session_id,))
        return conn.execute("DELETE FROM chat_sessions WHERE session_id = ?",
                            (session_id,)).rowcount


def delete_all() -> int:
    with transaction() as conn:
        removed = conn.execute("DELETE FROM conversation_history").rowcount
        conn.execute("DELETE FROM chat_sessions")
    return removed


def search(text: str, limit: int) -> List[Dict[str, Any]]:
    """Turns containing `text` (case-insensitive), newest first, each with
    the number of turns in its session."""
    return rows(
        "SELECT h.session_id, h.role, h.content, h.expert, h.created_at, "
        "(SELECT COUNT(*) FROM conversation_history x WHERE x.session_id = h.session_id) AS turns "
        "FROM conversation_history h WHERE LOWER(h.content) LIKE ? "
        "ORDER BY h.id DESC LIMIT ?", (f"%{text.lower()}%", limit))


def recent_experts(session_id: str, limit: int = 12) -> List[str]:
    """Who handled this session's last few user turns, newest first."""
    found = rows("SELECT expert FROM conversation_history WHERE session_id = ? AND role = 'user' "
                 "ORDER BY id DESC LIMIT ?", (session_id, limit))
    return [r["expert"] for r in found]


def main_expert(session_id: str) -> Optional[str]:
    """The expert who handled most of this session."""
    found = row("SELECT expert, COUNT(*) AS n FROM conversation_history "
                "WHERE session_id = ? AND expert IS NOT NULL AND expert != '' "
                "GROUP BY expert ORDER BY n DESC LIMIT 1", (session_id,))
    return found["expert"] if found else None
