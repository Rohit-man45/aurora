"""The clock that lets Aurora act without being asked.

Once a minute, any goal whose time has come is run through agent.check_in(),
and the check-in it writes waits in the goal until the page shows it. It runs
inside the server, as an asyncio task started in the app's lifespan, so there
is nothing to install and nothing runs while Aurora is closed. On the next
start, a goal that was missed runs once, not once per missed day.

Bounded like the planner: one goal at a time, a failed run is retried in
RETRY_MINUTES, and a goal that fails MAX_FAILURES times in a row stops.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import threading
from typing import Any, Dict, Optional

from aurora import agent, db
from aurora.skills.goals import stamp

ENABLED = os.getenv("AURORA_SCHEDULER", "1").strip().lower() not in ("0", "false", "no")
TICK_SECONDS = 60
RETRY_MINUTES = 30

_one_at_a_time = threading.Lock()


def next_run_after(goal: Dict[str, Any], now: dt.datetime) -> Optional[dt.datetime]:
    """When a goal runs next, or None for a one-off. Runs missed while the
    app was closed are skipped, so the schedule keeps its time of day."""
    if not goal["every_minutes"]:
        return None
    step = dt.timedelta(minutes=goal["every_minutes"])
    nxt = dt.datetime.fromisoformat(goal["next_run_at"]) + step
    while nxt <= now:
        nxt += step
    return nxt


def run_goal(goal: Dict[str, Any], now: Optional[dt.datetime] = None,
             keep_schedule: bool = False) -> Dict[str, Any]:
    """Write one check-in now. `keep_schedule` is for "run it now" from the
    page: the check-in is written, and the next scheduled run stays put."""
    now = now or dt.datetime.now()
    try:
        out = agent.check_in(goal)
    except Exception as exc:                      # no model answered, and the like
        error = f"{type(exc).__name__}: {str(exc)[:160]}"
        db.goals.record_failure(goal["id"], error,
                                stamp(now + dt.timedelta(minutes=RETRY_MINUTES)))
        return {"ok": False, "error": error}

    if keep_schedule:
        next_run, status = goal["next_run_at"], goal["status"]
    else:
        nxt = next_run_after(goal, now)
        next_run, status = (stamp(nxt), "active") if nxt else (None, "done")
    db.goals.record_run(goal["id"], out["text"], stamp(now), next_run, status)
    return {"ok": True, "text": out["text"]}


def run_due(now: Optional[dt.datetime] = None) -> int:
    """Run every goal whose time has come. Returns how many ran."""
    now = now or dt.datetime.now()
    with _one_at_a_time:
        due = db.goals.due(stamp(now))
        for goal in due:
            run_goal(goal, now)
    return len(due)


def run_now(goal_id: int) -> Optional[Dict[str, Any]]:
    """Run one goal straight away. None if there is no such active goal."""
    goal = db.goals.get(goal_id)
    if goal is None or goal["status"] != "active":
        return None
    with _one_at_a_time:
        return run_goal(goal, keep_schedule=True)


async def run_forever() -> None:
    """The tick. Goal runs call models, so they happen in a worker thread and
    never block the server."""
    ticks = 0
    while True:
        try:
            ran = await asyncio.to_thread(run_due)
            if ran:
                print(f"[aurora] scheduler ran {ran} goal{'s' if ran != 1 else ''}", flush=True)
            ticks += 1
            if ticks % 60 == 0:
                await asyncio.to_thread(db.users.purge_expired_auth_rows)
        except Exception as exc:
            print(f"[aurora] scheduler: {type(exc).__name__}: {exc}", flush=True)
        await asyncio.sleep(TICK_SECONDS)
