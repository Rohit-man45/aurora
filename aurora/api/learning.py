"""Self-learning: feedback in, rules out.

A correction becomes a signal; signals are reviewed into a small rulebook per
expert; the strongest rules go into that expert's prompt.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request

from aurora import accounts, db
from aurora.learning import (
    ACTIVE_RULE_LIMIT,
    CONSOLIDATE_AFTER,
    delete_rule,
    fetch_rules,
    insert_rule,
    record_signal,
)
from aurora.memory import consolidate_expert
from aurora.router import expert_or_default
from aurora.schemas import (
    ClearedResponse,
    FeedbackRequest,
    FeedbackResponse,
    ItemStatusResponse,
    RuleModel,
)

router = APIRouter(tags=["learning"])


@router.post("/api/feedback", response_model=FeedbackResponse)
def feedback(req: FeedbackRequest, request: Request) -> FeedbackResponse:
    """The user corrected a reply. A correction is the strongest evidence
    there is, so the rulebook is reviewed straight away."""
    uid = accounts.current_user_id(request)
    correction = req.user_correction.strip()
    if not correction:
        raise HTTPException(status_code=400, detail="user_correction must not be empty.")
    expert = expert_or_default(req.expert)

    record_signal("", expert, "correction", 1.6, correction, req.last_ai_response, user_id=uid)
    if consolidate_expert(expert, user_id=uid).get("status") == "consolidated":
        top = fetch_rules(expert, active_only=True, user_id=uid)
        new_rule = top[0]["rule_text"] if top else correction
    else:
        # Too little evidence for a review yet: keep the correction itself as
        # a rule, so feedback is never silently dropped.
        insert_rule("correction", correction, expert=expert, user_id=uid)
        new_rule = correction
    return FeedbackResponse(status="learned", new_rule=new_rule, expert=expert)


@router.get("/api/learning")
def learning_state(request: Request, expert: Optional[str] = None) -> Dict[str, Any]:
    """The rulebook, the evidence waiting to be reviewed, and recent signals."""
    uid = accounts.current_user_id(request)
    eid = expert_or_default(expert) if expert else None
    rules = [{"text": r["rule_text"], "confidence": round(float(r["confidence"] or .55), 2),
              "hits": r["hits"], "misses": r["misses"], "uses": r["uses"],
              "source": r["source"], "expert": r["expert"]}
             for r in fetch_rules(eid, user_id=uid)]
    return {"expert": eid,
            "pending_signals": db.rules.pending_counts(eid, user_id=uid),
            "consolidate_after": CONSOLIDATE_AFTER,
            "active_limit": ACTIVE_RULE_LIMIT,
            "rules": rules,
            "recent_signals": db.rules.recent_signals(eid, user_id=uid)}


@router.post("/api/learning/consolidate")
def consolidate(request: Request, expert: Optional[str] = None) -> Dict[str, Any]:
    """Review the waiting signals into rules now, instead of waiting."""
    uid = accounts.current_user_id(request)
    return consolidate_expert(expert_or_default(expert), user_id=uid)


@router.get("/api/rules", response_model=List[RuleModel])
def list_rules(request: Request, expert: Optional[str] = None) -> List[RuleModel]:
    uid = accounts.current_user_id(request)
    rules = fetch_rules(expert_or_default(expert) if expert else None, user_id=uid)
    return [RuleModel(**rule) for rule in rules]


@router.delete("/api/rules/{rule_id}", response_model=ItemStatusResponse)
def delete_one_rule(rule_id: int, request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    if delete_rule(rule_id, user_id=uid) == 0:
        raise HTTPException(status_code=404, detail=f"No rule with id {rule_id}.")
    return {"status": "deleted", "id": rule_id}


@router.delete("/api/rules", response_model=ClearedResponse)
def clear_rules(request: Request, expert: Optional[str] = None) -> Dict[str, Any]:
    """Forget learned rules: every expert's, or just one's."""
    uid = accounts.current_user_id(request)
    removed = db.rules.delete_all(expert_or_default(expert) if expert else None, user_id=uid)
    return {"status": "cleared", "removed": removed}
