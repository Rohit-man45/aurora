"""Talking to Aurora: a turn, a streamed turn, a turn with a file, the trace.

Every endpoint here does the same three things: turn the request into a
`Turn`, hand it to the agent, and send back what the agent returns. The
thinking itself lives in aurora/agent.py.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Dict

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import StreamingResponse

from aurora import accounts, agent
from aurora.schemas import ChatRequest, ChatUpload
from aurora.skills.authoring import remember_pdf
from aurora.skills.documents import process_document, read_upload_bytes
from aurora.skills.imaging import remember_image

router = APIRouter(tags=["chat"])

SSE_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}


def sse(event: str, payload: Dict[str, Any]) -> str:
    """One server-sent event."""
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def _with_owner(body: Dict[str, Any], request: Request) -> Dict[str, Any]:
    ctx = accounts.current_auth(request)
    if ctx:
        user, _ = ctx
        body["user_id"] = int(user["id"])
        body["user_name"] = user.get("name") or ""
        body["user_focus"] = user.get("focus") or ""
    return body


@router.post("/api/chat")
def chat(req: ChatRequest, request: Request) -> Dict[str, Any]:
    """One turn, answered in full."""
    turn = agent.perceive(_with_owner(req.model_dump(), request))
    if not turn.text and not turn.has_image:
        raise HTTPException(status_code=400, detail="Provide text, an image, or a document.")
    return agent.respond(turn)


@router.post("/api/chat/upload")
def chat_upload(form: Annotated[ChatUpload, Form(media_type="multipart/form-data")],
                request: Request) -> Dict[str, Any]:
    """One turn with a file attached: a PDF, a Word file, a spreadsheet, a picture."""
    name = form.file.filename or "document"
    raw = read_upload_bytes(form.file, name)
    document = process_document(name, raw)
    turn = agent.perceive(_with_owner(form.model_dump(exclude={"file"}), request),
                          document=document, doc_name=name)

    # Kept, so a later "drop page 3" or "make a meme of it" has something to act on.
    if name.lower().endswith(".pdf"):
        remember_pdf(turn.session_id, raw, user_id=turn.user_id)
    elif document.get("kind") == "image":
        remember_image(turn.session_id, raw, user_id=turn.user_id)
    return agent.respond(turn)


@router.post("/api/chat/stream")
def chat_stream(req: ChatRequest, request: Request) -> StreamingResponse:
    """One turn, streamed as server-sent events: start, delta..., done."""
    turn = agent.perceive(_with_owner(req.model_dump(), request))
    if not turn.text and not turn.has_image:
        raise HTTPException(status_code=400, detail="Provide text, an image, or both.")
    events = (sse(event, payload) for event, payload in agent.stream(turn))
    return StreamingResponse(events, media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/api/trace")
def trace(request: Request, limit: int = 10) -> Dict[str, Any]:
    """The last few turns, step by step: how each was routed, what was
    retrieved, which model answered. Kept in memory, not in the database."""
    uid = accounts.current_user_id(request)
    return {"traces": agent.recent_traces(limit, user_id=uid)}
