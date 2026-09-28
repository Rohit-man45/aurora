"""Which connectors are switched on. A connector with no row is off."""

from __future__ import annotations

from typing import Dict

from aurora.db.core import row, rows, run


def enabled(connector_id: str) -> bool:
    found = row("SELECT enabled FROM connectors WHERE id = ?", (connector_id,))
    return bool(found and found["enabled"])


def all_states() -> Dict[str, bool]:
    return {r["id"]: bool(r["enabled"]) for r in rows("SELECT id, enabled FROM connectors")}


def set_enabled(connector_id: str, on: bool) -> None:
    run("INSERT INTO connectors (id, enabled, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(id) DO UPDATE SET enabled = excluded.enabled, updated_at = CURRENT_TIMESTAMP",
        (connector_id, 1 if on else 0))
