"""Which connectors are switched on. A connector with no row is off."""

from __future__ import annotations

from typing import Dict, Optional

from aurora.db.core import row, rows, run


def enabled(connector_id: str, user_id: Optional[int] = None) -> bool:
    if user_id is not None:
        found = row(
            "SELECT enabled FROM user_connectors WHERE user_id = ? AND id = ?",
            (int(user_id), connector_id),
        )
        return bool(found and found["enabled"])
    found = row("SELECT enabled FROM connectors WHERE id = ?", (connector_id,))
    return bool(found and found["enabled"])


def all_states(user_id: Optional[int] = None) -> Dict[str, bool]:
    if user_id is not None:
        return {
            r["id"]: bool(r["enabled"])
            for r in rows("SELECT id, enabled FROM user_connectors WHERE user_id = ?", (int(user_id),))
        }
    return {r["id"]: bool(r["enabled"]) for r in rows("SELECT id, enabled FROM connectors")}


def set_enabled(connector_id: str, on: bool, user_id: Optional[int] = None) -> None:
    if user_id is not None:
        run(
            "INSERT INTO user_connectors (user_id, id, enabled, updated_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(user_id, id) DO UPDATE SET enabled = excluded.enabled, updated_at = CURRENT_TIMESTAMP",
            (int(user_id), connector_id, 1 if on else 0),
        )
        return
    run("INSERT INTO connectors (id, enabled, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(id) DO UPDATE SET enabled = excluded.enabled, updated_at = CURRENT_TIMESTAMP",
        (connector_id, 1 if on else 0))
