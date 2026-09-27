"""SQLite: the schema, one guarded connection, and the small helpers that
read and write turns, sessions and quota.

Everything the agent remembers lives here — conversations, memories, rules,
reminders, documents, standing advice — in one file you can open with any
SQLite browser."""

from __future__ import annotations

import sqlite3
import threading
from typing import List, Optional

from aurora.config import DB_PATH


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #

_db_lock = threading.Lock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
_conn.row_factory = sqlite3.Row


def _columns(table: str) -> List[str]:
    return [r["name"] for r in _conn.execute(f"PRAGMA table_info({table})").fetchall()]


def init_db() -> None:
    with _db_lock:
        _conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                session_id  TEXT PRIMARY KEY,
                title       TEXT,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS conversation_history (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id  TEXT,
                role        TEXT,
                content     TEXT,
                has_image   BOOLEAN,
                file_name   TEXT,
                file_kind   TEXT,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS agent_rules (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                category    TEXT,
                rule_text   TEXT,
                expert      TEXT DEFAULT 'allrounder',
                confidence  REAL DEFAULT 0.55,
                hits        INTEGER DEFAULT 0,
                misses      INTEGER DEFAULT 0,
                uses        INTEGER DEFAULT 0,
                source      TEXT DEFAULT 'correction',
                last_used   TIMESTAMP,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            /* Every turn leaves evidence. Signals are cheap, local and
               unconsumed until a consolidation pass turns them into rules. */
            CREATE TABLE IF NOT EXISTS learning_signals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id  TEXT,
                expert      TEXT,
                kind        TEXT,       -- positive | negative | repeat | correction
                weight      REAL DEFAULT 1.0,
                user_text   TEXT,
                ai_text     TEXT,
                consumed    INTEGER DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            /* What is true about this person, as opposed to how to behave. */
            CREATE TABLE IF NOT EXISTS standing_advice (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id    TEXT,
                expert        TEXT,
                kind          TEXT,
                statement     TEXT NOT NULL,
                assumptions   TEXT,
                invalidators  TEXT,
                review_at     TEXT,
                status        TEXT DEFAULT 'open',
                because       TEXT,
                instead       TEXT,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                closed_at     TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_standing_open
                ON standing_advice(status, expert);

            CREATE TABLE IF NOT EXISTS reminders (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                subject     TEXT NOT NULL,
                due_at      TEXT NOT NULL,
                expert      TEXT,
                session_id  TEXT,
                done        INTEGER DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_rem_due ON reminders(done, due_at);

            CREATE TABLE IF NOT EXISTS documents (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL,
                kind        TEXT,
                pages       INTEGER DEFAULT 0,
                chars       INTEGER DEFAULT 0,
                chunks      INTEGER DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS doc_chunks (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id      INTEGER NOT NULL,
                ord         INTEGER NOT NULL,
                text        TEXT NOT NULL,
                chars       INTEGER DEFAULT 0,
                embedding   BLOB
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_doc ON doc_chunks(doc_id);

            CREATE TABLE IF NOT EXISTS memories (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                expert        TEXT,
                kind          TEXT,          -- fact | preference | context
                text          TEXT,
                embedding     BLOB,
                confidence    REAL DEFAULT 0.62,
                reinforced    INTEGER DEFAULT 0,
                uses          INTEGER DEFAULT 0,
                source        TEXT DEFAULT 'auto',
                superseded_by INTEGER,
                needs_review  INTEGER DEFAULT 0,
                last_used     TIMESTAMP,
                created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_mem_live
                ON memories(expert, superseded_by, confidence);

            CREATE INDEX IF NOT EXISTS idx_signals_open
                ON learning_signals(expert, consumed, id);

            CREATE TABLE IF NOT EXISTS quota_usage (
                model       TEXT,
                day         TEXT,
                requests    INTEGER DEFAULT 0,
                tokens      INTEGER DEFAULT 0,
                PRIMARY KEY (model, day)
            );

            CREATE INDEX IF NOT EXISTS idx_history_session
                ON conversation_history(session_id, id);
            """
        )
        # Databases created by earlier versions predate these columns.
        existing = _columns("conversation_history")
        for col, decl in (
            ("session_id", "TEXT"), ("file_name", "TEXT"), ("file_kind", "TEXT"),
            ("expert", "TEXT"),
        ):
            if col not in existing:
                _conn.execute(
                    f"ALTER TABLE conversation_history ADD COLUMN {col} {decl}"
                )
        rule_cols = _columns("agent_rules")
        for col, decl in (
            ("expert", "TEXT DEFAULT 'allrounder'"), ("confidence", "REAL DEFAULT 0.55"),
            ("hits", "INTEGER DEFAULT 0"), ("misses", "INTEGER DEFAULT 0"),
            ("uses", "INTEGER DEFAULT 0"), ("source", "TEXT DEFAULT 'correction'"),
            ("last_used", "TIMESTAMP"),
        ):
            if col not in rule_cols:
                _conn.execute(f"ALTER TABLE agent_rules ADD COLUMN {col} {decl}")
        _conn.commit()


def ensure_session(session_id: str, first_message: str) -> None:
    """Create the session row on its first turn, titled from that message."""
    title = (first_message or "New session").strip().replace("\n", " ")
    title = (title[:57] + "…") if len(title) > 58 else (title or "New session")
    with _db_lock:
        _conn.execute(
            "INSERT OR IGNORE INTO chat_sessions (session_id, title) VALUES (?, ?)",
            (session_id, title),
        )
        _conn.commit()


def log_turn(
    session_id: str, role: str, content: str, has_image: bool,
    file_name: Optional[str] = None, file_kind: Optional[str] = None,
    expert: Optional[str] = None,
) -> None:
    with _db_lock:
        _conn.execute(
            "INSERT INTO conversation_history "
            "(session_id, role, content, has_image, file_name, file_kind, expert) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (session_id, role, content, 1 if has_image else 0, file_name, file_kind, expert),
        )
        _conn.commit()


def fetch_history(session_id: str, limit: int) -> List[sqlite3.Row]:
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, session_id, role, content, has_image, file_name, file_kind, "
            "created_at FROM conversation_history WHERE session_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    return list(reversed(rows))
