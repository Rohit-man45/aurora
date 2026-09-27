"""Endpoints over what the agent remembers: memories, rules, signals,
sessions and history."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException

from aurora import db
from aurora.learning import (
    ACTIVE_RULE_LIMIT,
    CONSOLIDATE_AFTER,
    delete_rule,
    fetch_rules,
    insert_rule,
    record_signal,
)
from aurora.llm import EMBED_MODEL
from aurora.memory import consolidate_expert, remember
from aurora.router import expert_or_default
from aurora.schemas import FeedbackRequest, FeedbackResponse, RuleModel

router = APIRouter()


@router.get("/api/search")
def search_history(q: str = "", limit: int = 20) -> Dict[str, Any]:
    """Search every past conversation.

    Lexical, not semantic: embedding every turn would cost a call per search
    and people looking for an old conversation usually remember a word from
    it. SQLite's LIKE over a few thousand rows is instant."""
    query = (q or "").strip()
    if len(query) < 2:
        return {"query": query, "hits": [], "count": 0}
    limit = max(1, min(limit, 60))
    rows = db.sessions.search(query, limit * 3)

    seen: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        sid = r["session_id"]
        if sid in seen:
            seen[sid]["matches"] += 1
            continue
        body = (r["content"] or "").strip()
        low = body.lower()
        at = low.find(query.lower())
        start = max(0, at - 60)
        snippet = ("…" if start else "") + body[start:at + len(query) + 90].strip()
        seen[sid] = {"session_id": sid, "role": r["role"], "expert": r["expert"],
                     "created_at": r["created_at"], "turns": r["turns"],
                     "snippet": snippet, "matches": 1}
        if len(seen) >= limit:
            break
    hits = list(seen.values())
    return {"query": query, "hits": hits, "count": len(hits)}


@router.post("/api/feedback", response_model=FeedbackResponse)
def feedback(req: FeedbackRequest) -> FeedbackResponse:
    correction = (req.user_correction or "").strip()
    if not correction:
        raise HTTPException(status_code=400, detail="user_correction must not be empty.")

    transcript = (
        f"USER SAID: {req.last_user_message}\n"
        f"ASSISTANT REPLIED: {req.last_ai_response}\n"
        f"USER CORRECTION: {correction}"
    )
    expert = expert_or_default(req.expert)
    # An explicit correction is the strongest evidence there is: bank it and
    # review immediately rather than waiting for the batch threshold.
    record_signal("", expert, "correction", 1.6, correction, req.last_ai_response)
    result_state = consolidate_expert(expert)
    if result_state.get("status") == "consolidated":
        top = fetch_rules(expert, active_only=True)
        return FeedbackResponse(
            status="learned",
            new_rule=(top[0]["rule_text"] if top else correction),
            expert=expert,
        )

    # Consolidation held off (too few signals yet); bank the correction itself
    # so the feedback is never silently dropped.
    insert_rule("correction", correction, expert=expert)
    return FeedbackResponse(status="learned", new_rule=correction, expert=expert)


@router.get("/api/memory")
def memory_list(expert: Optional[str] = None) -> Dict[str, Any]:
    eid = expert_or_default(expert) if expert else None
    rows = db.memories.list_for(eid)
    return {
        "expert": eid,
        "embedding_model": EMBED_MODEL,
        "memories": [
            {**r, "confidence": round(float(r["confidence"] or 0), 3),
             "active": r["superseded_by"] is None}
            for r in rows
        ],
    }


@router.post("/api/memory")
def memory_add(payload: Dict[str, Any]) -> Dict[str, Any]:
    text = str(payload.get("text", "")).strip()
    if not text:
        raise HTTPException(status_code=400, detail="text must not be empty.")
    eid = expert_or_default(payload.get("expert"))
    mid = remember(eid, str(payload.get("kind", "fact")), text, source="user")
    return {"status": "stored", "id": mid, "expert": eid}


@router.delete("/api/memory/{memory_id}")
def memory_delete(memory_id: int) -> Dict[str, Any]:
    if db.memories.delete(memory_id) == 0:
        raise HTTPException(status_code=404, detail=f"No memory with id {memory_id}.")
    return {"status": "deleted", "id": memory_id}


@router.delete("/api/memory")
def memory_clear(expert: Optional[str] = None) -> Dict[str, Any]:
    removed = db.memories.delete_all(expert_or_default(expert) if expert else None)
    return {"status": "cleared", "removed": removed}


@router.get("/api/learning")
def learning_state(expert: Optional[str] = None) -> Dict[str, Any]:
    eid = expert_or_default(expert) if expert else None
    rules = fetch_rules(eid) if eid else fetch_rules()
    return {
        "expert": eid,
        "pending_signals": db.rules.pending_counts(eid),
        "consolidate_after": CONSOLIDATE_AFTER,
        "active_limit": ACTIVE_RULE_LIMIT,
        "rules": [
            {"text": r["rule_text"], "confidence": round(float(r["confidence"] or .55), 2),
             "hits": r["hits"], "misses": r["misses"], "uses": r["uses"],
             "source": r["source"], "expert": r["expert"]}
            for r in rules
        ],
        "recent_signals": db.rules.recent_signals(eid),
    }


@router.post("/api/learning/consolidate")
def learning_consolidate(expert: Optional[str] = None) -> Dict[str, Any]:
    return consolidate_expert(expert_or_default(expert))


@router.get("/api/rules", response_model=List[RuleModel])
def get_rules(expert: Optional[str] = None) -> List[RuleModel]:
    rows = fetch_rules(expert_or_default(expert) if expert else None)
    return [RuleModel(**row) for row in rows]


@router.delete("/api/rules/{rule_id}")
def remove_rule(rule_id: int) -> Dict[str, Any]:
    if delete_rule(rule_id) == 0:
        raise HTTPException(status_code=404, detail=f"No rule with id {rule_id}.")
    return {"status": "deleted", "id": rule_id}


@router.get("/api/sessions")
def get_sessions(limit: int = 100) -> List[Dict[str, Any]]:
    return db.sessions.list_all(max(1, min(limit, 500)))


@router.get("/api/sessions/{session_id}")
def get_session(session_id: str) -> Dict[str, Any]:
    meta = db.sessions.get(session_id)
    rows = db.sessions.turns(session_id)
    if meta is None and not rows:
        raise HTTPException(status_code=404, detail="No such session.")
    return {
        "session": meta or {"session_id": session_id, "title": "Session"},
        "messages": rows,
        "rules": fetch_rules(),
    }


@router.delete("/api/sessions/{session_id}")
def delete_session(session_id: str) -> Dict[str, Any]:
    if db.sessions.delete(session_id) == 0:
        raise HTTPException(status_code=404, detail="No such session.")
    return {"status": "deleted", "session_id": session_id}


@router.delete("/api/rules")
def clear_rules(expert: Optional[str] = None) -> Dict[str, Any]:
    """Forget learned rules — every specialist's, or just one's."""
    removed = db.rules.delete_all(expert_or_default(expert) if expert else None)
    return {"status": "cleared", "removed": removed}


@router.delete("/api/sessions")
def clear_sessions() -> Dict[str, Any]:
    """Delete every conversation and its messages."""
    return {"status": "cleared", "removed": db.sessions.delete_all()}


@router.get("/api/history")
def get_history(session_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    """Recent turns, for one session or across all of them."""
    limit = max(1, min(limit, 500))
    if session_id:
        return db.sessions.history(session_id, limit)
    return db.sessions.recent_turns(limit)
