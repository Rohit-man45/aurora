"""One SQLite connection, one lock, and four small helpers.

Every other file in aurora/db/ is built on these:

    rows(sql, params)   -> list of dicts
    row(sql, params)    -> one dict, or None
    run(sql, params)    -> the cursor, after committing (lastrowid, rowcount)
    with transaction() as conn: ...   several statements that must all happen

SQLite is enough for a single-user agent, and it means everything Aurora
remembers is in one file you can open with any SQLite browser.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Sequence

from aurora.config import DB_PATH

_lock = threading.Lock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
_conn.row_factory = sqlite3.Row


def rows(sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    with _lock:
        return [dict(r) for r in _conn.execute(sql, params).fetchall()]


def row(sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
    with _lock:
        found = _conn.execute(sql, params).fetchone()
    return dict(found) if found else None


def run(sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
    with _lock:
        cursor = _conn.execute(sql, params)
        _conn.commit()
    return cursor


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """Several statements that succeed or fail together."""
    with _lock:
        try:
            yield _conn
            _conn.commit()
        except Exception:
            _conn.rollback()
            raise


def placeholders(values: Sequence[Any]) -> str:
    """'?, ?, ?' for an IN (...) clause."""
    return ", ".join("?" for _ in values)


def close() -> None:
    with _lock:
        _conn.close()
