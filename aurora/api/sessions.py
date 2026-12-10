"""Past conversations: the list, one conversation, search, and the handover
note."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request

from aurora import accounts, db
from aurora.learning import fetch_rules
from aurora.schemas import ClearedResponse, SessionDeletedResponse, SummaryRequest
from aurora.skills.handover import handover_note

router = APIRouter(tags=["sessions"])


@router.get("/api/sessions")
def list_sessions(request: Request, limit: int = 100) -> List[Dict[str, Any]]:
    uid = accounts.current_user_id(request)
    return db.sessions.list_all(max(1, min(limit, 500)), user_id=uid)


@router.get("/api/sessions/{session_id}")
def get_session(session_id: str, request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    meta = db.sessions.get(session_id, user_id=uid)
    turns = db.sessions.turns(session_id, user_id=uid)
    if meta is None and not turns:
        raise HTTPException(status_code=404, detail="No such session.")
    return {"session": meta or {"session_id": session_id, "title": "Session"},
            "messages": turns,
            "rules": fetch_rules(user_id=uid)}


@router.delete("/api/sessions/{session_id}", response_model=SessionDeletedResponse)
def delete_session(session_id: str, request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    if db.sessions.delete(session_id, user_id=uid) == 0:
        raise HTTPException(status_code=404, detail="No such session.")
    return {"status": "deleted", "session_id": session_id}


@router.delete("/api/sessions", response_model=ClearedResponse)
def clear_sessions(request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    return {"status": "cleared", "removed": db.sessions.delete_all(user_id=uid)}


@router.get("/api/history")
def get_history(request: Request, session_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    """Recent turns, for one session or across all of them, oldest first."""
    uid = accounts.current_user_id(request)
    limit = max(1, min(limit, 500))
    if session_id:
        return db.sessions.history(session_id, limit, user_id=uid)
    return db.sessions.recent_turns(limit, user_id=uid)


def snippet(text: str, query: str) -> str:
    """The part of `text` around the first match, for a search result."""
    at = text.lower().find(query.lower())
    start = max(0, at - 60)
    return ("…" if start else "") + text[start:at + len(query) + 90].strip()


@router.get("/api/search")
def search(request: Request, q: str = "", limit: int = 20) -> Dict[str, Any]:
    """Find past conversations by a word or phrase in them, one hit per
    conversation. A plain LIKE search: people remember the words they used."""
    uid = accounts.current_user_id(request)
    query = q.strip()
    if len(query) < 2:
        return {"query": query, "hits": [], "count": 0}
    limit = max(1, min(limit, 60))

    hits: Dict[str, Dict[str, Any]] = {}
    for turn in db.sessions.search(query, limit * 3, user_id=uid):
        sid = turn["session_id"]
        if sid in hits:
            hits[sid]["matches"] += 1
            continue
        if len(hits) >= limit:
            break
        hits[sid] = {"session_id": sid, "role": turn["role"], "expert": turn["expert"],
                     "created_at": turn["created_at"], "turns": turn["turns"],
                     "snippet": snippet((turn["content"] or "").strip(), query), "matches": 1}
    return {"query": query, "hits": list(hits.values()), "count": len(hits)}


@router.post("/api/summary")
def summary(req: SummaryRequest, request: Request) -> Dict[str, Any]:
    """A handover note for the session, written for a professional to read."""
    uid = accounts.current_user_id(request)
    if not req.session_id.strip():
        raise HTTPException(status_code=400, detail="session_id is required.")
    return handover_note(req.session_id.strip(), req.expert, user_id=uid)
