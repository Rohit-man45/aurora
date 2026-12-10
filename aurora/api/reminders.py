"""Reminders. Most are made by saying "remind me to..."; these endpoints are
for the reminders panel."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from aurora import accounts
from aurora.experts import DEFAULT_EXPERT
from aurora.schemas import ItemStatusResponse, ReminderRequest, RemindersClearedResponse
from aurora.skills.reminders import reminder_add, reminder_done, reminder_list, reminders_due, say_when

router = APIRouter(tags=["reminders"])


@router.get("/api/reminders")
def list_reminders(request: Request, include_done: bool = False) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    items = reminder_list(include_done=include_done, user_id=uid)
    for item in items:
        item["when"] = say_when(item["due_at"])
    due = reminders_due(user_id=uid)
    return {"reminders": items, "due": [d["id"] for d in due], "due_count": len(due)}


@router.post("/api/reminders")
def add_reminder(req: ReminderRequest, request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    subject, due_at = req.subject.strip(), req.due_at.strip()
    if not subject or not due_at:
        raise HTTPException(status_code=400, detail="subject and due_at are required.")
    reminder = reminder_add(subject, due_at, req.expert or DEFAULT_EXPERT, req.session_id, user_id=uid)
    reminder["when"] = say_when(reminder["due_at"])
    return reminder


@router.post("/api/reminders/{reminder_id}/done", response_model=ItemStatusResponse)
def complete_reminder(reminder_id: int, request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    if not reminder_done(reminder_id, user_id=uid):
        raise HTTPException(status_code=404, detail="No open reminder with that id.")
    return {"status": "done", "id": reminder_id}


@router.delete("/api/reminders", response_model=RemindersClearedResponse)
def clear_reminders(request: Request) -> Dict[str, Any]:
    """Marks every open reminder done."""
    uid = accounts.current_user_id(request)
    return {"status": "cleared", "closed": reminder_done(user_id=uid)}
