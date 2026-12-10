"""The standing-advice ledger: what Aurora has told you to keep doing, and
what it has since withdrawn."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from aurora import accounts, db
from aurora.schemas import ClearedResponse, ItemStatusResponse
from aurora.skills.standing import STANDING_OPEN, standing_all, standing_close

router = APIRouter(tags=["standing advice"])


@router.get("/api/standing")
def list_advice(request: Request, limit: int = 60) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    items = standing_all(limit, user_id=uid)
    return {"items": items, "count": len(items),
            "open": sum(1 for item in items if item["status"] == STANDING_OPEN)}


@router.post("/api/standing/{item_id}/close", response_model=ItemStatusResponse)
def close_advice(item_id: int, request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    if standing_close(item_id, "completed", "Marked done by you.", user_id=uid) == 0:
        raise HTTPException(status_code=404, detail="No standing advice item with that id.")
    return {"status": "completed", "id": item_id}


@router.delete("/api/standing", response_model=ClearedResponse)
def clear_advice(request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    return {"status": "cleared", "removed": db.standing.delete_all(user_id=uid)}
