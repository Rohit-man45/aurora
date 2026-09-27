"""Reminders. Most are made by saying "remind me to..."; these endpoints are
for the reminders panel."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException

from aurora.experts import DEFAULT_EXPERT
from aurora.schemas import ReminderRequest
from aurora.skills.reminders import reminder_add, reminder_done, reminder_list, reminders_due, say_when

router = APIRouter(tags=["reminders"])


@router.get("/api/reminders")
def list_reminders(include_done: bool = False) -> Dict[str, Any]:
    items = reminder_list(include_done=include_done)
    for item in items:
        item["when"] = say_when(item["due_at"])
    due = reminders_due()
    return {"reminders": items, "due": [d["id"] for d in due], "due_count": len(due)}


@router.post("/api/reminders")
def add_reminder(req: ReminderRequest) -> Dict[str, Any]:
    subject, due_at = req.subject.strip(), req.due_at.strip()
    if not subject or not due_at:
        raise HTTPException(status_code=400, detail="subject and due_at are required.")
    reminder = reminder_add(subject, due_at, req.expert or DEFAULT_EXPERT, req.session_id)
    reminder["when"] = say_when(reminder["due_at"])
    return reminder


@router.post("/api/reminders/{reminder_id}/done")
def complete_reminder(reminder_id: int) -> Dict[str, Any]:
    if not reminder_done(reminder_id):
        raise HTTPException(status_code=404, detail="No open reminder with that id.")
    return {"status": "done", "id": reminder_id}


@router.delete("/api/reminders")
def clear_reminders() -> Dict[str, Any]:
    """Marks every open reminder done."""
    return {"status": "cleared", "closed": reminder_done()}
