"""Request and response models for the endpoints that take typed bodies."""

from __future__ import annotations

from typing import Optional
from pydantic import BaseModel


# --------------------------------------------------------------------------- #
# Schemas
# --------------------------------------------------------------------------- #

class TTSRequest(BaseModel):
    text: str
    voice: Optional[str] = None


class FeedbackRequest(BaseModel):
    last_user_message: str
    last_ai_response: str
    user_correction: str
    expert: Optional[str] = None


class FeedbackResponse(BaseModel):
    status: str
    new_rule: str
    expert: Optional[str] = None


class RuleModel(BaseModel):
    id: int
    category: Optional[str] = None
    rule_text: str
    expert: Optional[str] = None
    confidence: Optional[float] = None
    hits: Optional[int] = None
    misses: Optional[int] = None
    uses: Optional[int] = None
    source: Optional[str] = None
    last_used: Optional[str] = None
    created_at: Optional[str] = None
