"""Pydantic models for every request body the API accepts.

FastAPI validates each body against its model before the endpoint runs, so
a missing or wrongly typed field is a 422 with a clear message, and the
endpoint itself only ever sees clean, typed values.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import UploadFile
from pydantic import BaseModel


# ── conversation ──────────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    """One turn. Everything but the text is optional."""
    text: str = ""
    session_id: str = ""
    expert: Optional[str] = None
    model: Optional[str] = None           # only sent when the user locks a model
    image_base64: Optional[str] = None    # a camera frame or a pasted picture
    auto_route: bool = True
    think: bool = False
    effort: Optional[Literal["fast", "medium", "deep"]] = None


class ChatUpload(ChatRequest):
    """The same turn sent as a form, with a file attached."""
    file: UploadFile


class ConnectorUpdate(BaseModel):
    enabled: bool


class RegisterRequest(BaseModel):
    email: str
    password: str
    name: str = ""


class AuthLoginRequest(BaseModel):
    email: str
    password: str


class EmailCodeRequest(BaseModel):
    identifier: str = ""
    email: str = ""

    def target(self) -> str:
        return (self.identifier or self.email or "").strip()


class EmailVerifyRequest(BaseModel):
    identifier: str = ""
    email: str = ""
    code: str

    def target(self) -> str:
        return (self.identifier or self.email or "").strip()


class OnboardingRequest(BaseModel):
    name: str
    focus: str = ""
    theme: Optional[Literal["dark", "light", "system"]] = None
    effort: Optional[Literal["fast", "medium", "deep"]] = None
    tts: Optional[bool] = None
    link_youtube_email: str = ""
    link_spotify_email: str = ""


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    focus: Optional[str] = None
    theme: Optional[Literal["dark", "light", "system"]] = None
    effort: Optional[Literal["fast", "medium", "deep"]] = None
    tts: Optional[bool] = None
    avatar_hue: Optional[Literal["aurora", "ocean", "violet", "emerald", "amber", "rose"]] = None


class MediaConnectRequest(BaseModel):
    email: str = ""
    account_name: str = ""


class LoginRequest(BaseModel):
    key: str


class TTSRequest(BaseModel):
    text: str
    voice: Optional[str] = None


# ── skills ────────────────────────────────────────────────────────────────

class VisionRequest(BaseModel):
    image_base64: str
    mode: Literal["describe", "read", "analyze", "detect", "locate"] = "describe"
    target: str = ""          # what to find (locate) or the question (analyze)
    annotate: bool = True     # locate: also return the picture with the find marked


class ReminderRequest(BaseModel):
    subject: str
    due_at: str               # "YYYY-MM-DD HH:MM:SS", local time
    expert: Optional[str] = None
    session_id: str = ""


class GoalRequest(BaseModel):
    request: str              # what to follow up on, in the person's words
    when: str = ""            # "every Sunday evening"; the request is tried if empty
    expert: Optional[str] = None
    session_id: str = ""


class CheckInSeen(BaseModel):
    session_id: str           # the conversation the check-in was shown in


class SummaryRequest(BaseModel):
    session_id: str
    expert: Optional[str] = None


class GifRequest(BaseModel):
    frames: List[str]         # base64 images, in order
    ms: int = 220             # how long each frame shows


class ImageNote(BaseModel):
    """Which picture the conversation is about, for "make a meme of this"."""
    session_id: str = ""
    image_base64: str = ""


# ── memory and learning ───────────────────────────────────────────────────

class MemoryRequest(BaseModel):
    text: str
    expert: Optional[str] = None
    kind: str = "fact"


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


# ── fixed-shape response models ───────────────────────────────────────────

class OkResponse(BaseModel):
    ok: bool


class ItemStatusResponse(BaseModel):
    status: str
    id: int


class ClearedResponse(BaseModel):
    status: str
    removed: int


class RemindersClearedResponse(BaseModel):
    status: str
    closed: int


class SessionDeletedResponse(BaseModel):
    status: str
    session_id: str


class RememberImageResponse(BaseModel):
    ok: bool
    bytes: int


class FileEntry(BaseModel):
    id: str
    name: str
    kind: str
    bytes: int
    url: str


class FilesListResponse(BaseModel):
    files: List[FileEntry]
