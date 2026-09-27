"""How many requests each model has served today, counted locally."""

from __future__ import annotations

import datetime as dt
from typing import Tuple

from aurora.db.core import row, run


def today() -> str:
    return dt.date.today().isoformat()


def add_request(model: str, tokens: int) -> None:
    run("INSERT INTO quota_usage (model, day, requests, tokens) VALUES (?, ?, 1, ?) "
        "ON CONFLICT(model, day) DO UPDATE SET requests = requests + 1, "
        "tokens = tokens + excluded.tokens", (model, today(), tokens))


def used_today(model: str) -> Tuple[int, int]:
    """(requests, tokens) for this model today."""
    found = row("SELECT requests, tokens FROM quota_usage WHERE model = ? AND day = ?",
                (model, today()))
    return (int(found["requests"]), int(found["tokens"])) if found else (0, 0)
