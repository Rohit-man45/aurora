"""Long-term memory: the facts Aurora keeps about you, per expert."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request

from aurora import accounts, db
from aurora.llm import EMBED_MODEL
from aurora.memory import remember
from aurora.router import expert_or_default
from aurora.schemas import ClearedResponse, ItemStatusResponse, MemoryRequest

router = APIRouter(tags=["memory"])


@router.get("/api/memory")
def list_memories(request: Request, expert: Optional[str] = None) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    eid = expert_or_default(expert) if expert else None
    memories = [{**m, "confidence": round(float(m["confidence"] or 0), 3),
                 "active": m["superseded_by"] is None}
                for m in db.memories.list_for(eid, user_id=uid)]
    return {"expert": eid, "embedding_model": EMBED_MODEL, "memories": memories}


@router.post("/api/memory")
def add_memory(req: MemoryRequest, request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="text must not be empty.")
    eid = expert_or_default(req.expert)
    memory_id = remember(eid, req.kind, text, source="user", user_id=uid)
    return {"status": "stored", "id": memory_id, "expert": eid}


@router.delete("/api/memory/{memory_id}", response_model=ItemStatusResponse)
def delete_memory(memory_id: int, request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    if db.memories.delete(memory_id, user_id=uid) == 0:
        raise HTTPException(status_code=404, detail=f"No memory with id {memory_id}.")
    return {"status": "deleted", "id": memory_id}


@router.delete("/api/memory", response_model=ClearedResponse)
def clear_memories(request: Request, expert: Optional[str] = None) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    removed = db.memories.delete_all(expert_or_default(expert) if expert else None, user_id=uid)
    return {"status": "cleared", "removed": removed}
