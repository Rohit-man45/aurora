"""Endpoints over what the agent remembers: memories, rules, signals,
sessions and history."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException

from aurora.db import _conn, _db_lock, fetch_history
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
    like = f"%{query.lower()}%"
    limit = max(1, min(limit, 60))
    with _db_lock:
        rows = _conn.execute(
            "SELECT h.session_id, h.role, h.content, h.expert, h.created_at, "
            "(SELECT COUNT(*) FROM conversation_history x "
            " WHERE x.session_id = h.session_id) AS turns "
            "FROM conversation_history h "
            "WHERE LOWER(h.content) LIKE ? "
            "ORDER BY h.id DESC LIMIT ?", (like, limit * 3)).fetchall()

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
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, expert, kind, text, confidence, reinforced, uses, source, "
            "superseded_by, last_used, created_at FROM memories "
            + ("WHERE expert = ? " if eid else "") +
            "ORDER BY superseded_by IS NOT NULL, confidence DESC, id DESC LIMIT 200",
            (eid,) if eid else (),
        ).fetchall()
    return {
        "expert": eid,
        "embedding_model": EMBED_MODEL,
        "memories": [
            {**dict(r), "confidence": round(float(r["confidence"] or 0), 3),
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
    with _db_lock:
        cur = _conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        _conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail=f"No memory with id {memory_id}.")
    return {"status": "deleted", "id": memory_id}


@router.delete("/api/memory")
def memory_clear(expert: Optional[str] = None) -> Dict[str, Any]:
    with _db_lock:
        if expert:
            cur = _conn.execute("DELETE FROM memories WHERE expert = ?",
                                (expert_or_default(expert),))
        else:
            cur = _conn.execute("DELETE FROM memories")
        _conn.commit()
    return {"status": "cleared", "removed": cur.rowcount}


@router.get("/api/learning")
def learning_state(expert: Optional[str] = None) -> Dict[str, Any]:
    eid = expert_or_default(expert) if expert else None
    with _db_lock:
        pending = _conn.execute(
            "SELECT expert, COUNT(*) c FROM learning_signals WHERE consumed = 0 "
            + ("AND expert = ? " if eid else "") + "GROUP BY expert",
            (eid,) if eid else (),
        ).fetchall()
        recent = _conn.execute(
            "SELECT kind, user_text, created_at FROM learning_signals "
            + ("WHERE expert = ? " if eid else "") +
            "ORDER BY id DESC LIMIT 8", (eid,) if eid else (),
        ).fetchall()
    rules = fetch_rules(eid) if eid else fetch_rules()
    return {
        "expert": eid,
        "pending_signals": {r["expert"]: r["c"] for r in pending},
        "consolidate_after": CONSOLIDATE_AFTER,
        "active_limit": ACTIVE_RULE_LIMIT,
        "rules": [
            {"text": r["rule_text"], "confidence": round(float(r["confidence"] or .55), 2),
             "hits": r["hits"], "misses": r["misses"], "uses": r["uses"],
             "source": r["source"], "expert": r["expert"]}
            for r in rules
        ],
        "recent_signals": [dict(r) for r in recent],
    }


@router.post("/api/learning/consolidate")
def learning_consolidate(expert: Optional[str] = None) -> Dict[str, Any]:
    return consolidate_expert(expert_or_default(expert))


@router.get("/api/rules", response_model=List[RuleModel])
def get_rules(expert: Optional[str] = None) -> List[RuleModel]:
    rows = fetch_rules(expert_or_default(expert) if expert else None)
    return [RuleModel(**dict(row)) for row in rows]


@router.delete("/api/rules/{rule_id}")
def remove_rule(rule_id: int) -> Dict[str, Any]:
    if delete_rule(rule_id) == 0:
        raise HTTPException(status_code=404, detail=f"No rule with id {rule_id}.")
    return {"status": "deleted", "id": rule_id}


@router.get("/api/sessions")
def get_sessions(limit: int = 100) -> List[Dict[str, Any]]:
    limit = max(1, min(limit, 500))
    with _db_lock:
        # Driven from the message log so a conversation is never lost just
        # because its header row is missing; the title falls back to the first
        # thing the user said.
        rows = _conn.execute(
            "SELECT h.session_id AS session_id, "
            "       COALESCE(s.title, MIN(h.content)) AS title, "
            "       COALESCE(s.created_at, MIN(h.created_at)) AS created_at, "
            "       COUNT(h.id) AS messages, MAX(h.created_at) AS last_at "
            "FROM conversation_history h "
            "LEFT JOIN chat_sessions s ON s.session_id = h.session_id "
            "WHERE h.session_id IS NOT NULL AND h.session_id != '' "
            "GROUP BY h.session_id "
            "ORDER BY MAX(h.created_at) DESC LIMIT ?",
            (limit,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        t = (d.get("title") or "Session").strip().replace("\n", " ")
        d["title"] = (t[:57] + "…") if len(t) > 58 else t
        out.append(d)
    return out


@router.get("/api/sessions/{session_id}")
def get_session(session_id: str) -> Dict[str, Any]:
    with _db_lock:
        meta = _conn.execute(
            "SELECT session_id, title, created_at FROM chat_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        rows = _conn.execute(
            "SELECT id, role, content, has_image, file_name, file_kind, expert, "
            "created_at FROM conversation_history WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    if meta is None and not rows:
        raise HTTPException(status_code=404, detail="No such session.")
    return {
        "session": dict(meta) if meta else {"session_id": session_id, "title": "Session"},
        "messages": [dict(r) for r in rows],
        "rules": [dict(r) for r in fetch_rules()],
    }


@router.delete("/api/sessions/{session_id}")
def delete_session(session_id: str) -> Dict[str, Any]:
    with _db_lock:
        _conn.execute("DELETE FROM conversation_history WHERE session_id = ?", (session_id,))
        cur = _conn.execute("DELETE FROM chat_sessions WHERE session_id = ?", (session_id,))
        _conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="No such session.")
    return {"status": "deleted", "session_id": session_id}


@router.delete("/api/rules")
def clear_rules(expert: Optional[str] = None) -> Dict[str, Any]:
    """Forget learned rules — every specialist's, or just one's."""
    with _db_lock:
        if expert:
            cur = _conn.execute(
                "DELETE FROM agent_rules WHERE COALESCE(expert,'allrounder') = ?",
                (expert_or_default(expert),),
            )
        else:
            cur = _conn.execute("DELETE FROM agent_rules")
        _conn.commit()
    return {"status": "cleared", "removed": cur.rowcount}


@router.delete("/api/sessions")
def clear_sessions() -> Dict[str, Any]:
    """Delete every conversation and its messages."""
    with _db_lock:
        cur = _conn.execute("DELETE FROM conversation_history")
        _conn.execute("DELETE FROM chat_sessions")
        _conn.commit()
    return {"status": "cleared", "removed": cur.rowcount}


@router.get("/api/history")
def get_history(session_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    """Recent turns, for one session or across all of them."""
    limit = max(1, min(limit, 500))
    if session_id:
        return [dict(r) for r in fetch_history(session_id, limit)]
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, session_id, role, content, has_image, file_name, file_kind, "
            "expert, created_at FROM conversation_history ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]
