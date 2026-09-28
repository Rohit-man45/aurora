"""Goals: what Aurora follows up on by herself, and the check-ins she writes."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException

from aurora import db, scheduler
from aurora.schemas import CheckInSeen, GoalRequest
from aurora.skills.goals import goal_add, goal_list

router = APIRouter(tags=["goals"])


@router.get("/api/goals")
def list_goals() -> Dict[str, Any]:
    """Active goals, and any check-ins written but not yet shown."""
    pending = [{"goal_id": g["id"], "text": g["pending"], "expert": g["expert"],
                "written_at": g["pending_at"]} for g in db.goals.with_pending()]
    return {"goals": goal_list(), "pending": pending,
            "scheduler": {"on": scheduler.ENABLED, "every_seconds": scheduler.TICK_SECONDS}}


@router.post("/api/goals")
def add_goal(req: GoalRequest) -> Dict[str, Any]:
    made = goal_add(req.request, req.when, req.expert or "", req.session_id)
    if not made["ok"]:
        raise HTTPException(status_code=400, detail=made["note"])
    return made


@router.post("/api/goals/{goal_id}/run")
def run_goal_now(goal_id: int) -> Dict[str, Any]:
    """Write this goal's check-in now, without moving its schedule."""
    result = scheduler.run_now(goal_id)
    if result is None:
        raise HTTPException(status_code=404, detail="No active goal with that id.")
    if not result["ok"]:
        raise HTTPException(status_code=502, detail=result["error"])
    return {"status": "written", "id": goal_id, "text": result["text"]}


@router.post("/api/goals/{goal_id}/seen")
def check_in_seen(goal_id: int, req: CheckInSeen) -> Dict[str, Any]:
    """The page has shown the check-in. It goes into that conversation as
    Aurora's message, so the reply to it has the context."""
    goal = db.goals.get(goal_id)
    if goal is None or not goal["pending"]:
        raise HTTPException(status_code=404, detail="No check-in waiting for that goal.")
    session_id = req.session_id.strip() or goal["session_id"] or f"goal-{goal_id}"
    db.sessions.ensure(session_id, "Check-in")
    db.sessions.log_turn(session_id, "model", goal["pending"], False, expert=goal["expert"])
    db.goals.clear_pending(goal_id)
    return {"status": "seen", "id": goal_id, "session_id": session_id}


@router.delete("/api/goals/{goal_id}")
def stop_goal(goal_id: int) -> Dict[str, Any]:
    if db.goals.stop(goal_id) == 0:
        raise HTTPException(status_code=404, detail="No active goal with that id.")
    return {"status": "stopped", "id": goal_id}
