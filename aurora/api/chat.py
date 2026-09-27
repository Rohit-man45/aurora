"""The conversation endpoints.

These are deliberately thin. An endpoint's job is to turn an HTTP request
into a `Turn`, hand it to the agent, and turn what comes back into a
response — the thinking lives in aurora/agent.py, where it can be read in
one sitting and tested without a web server.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from aurora import agent
from aurora.config import EDGE_VOICE, OPENAI_VOICE
from aurora.schemas import TTSRequest
from aurora.skills.authoring import remember_pdf
from aurora.skills.documents import process_document
from aurora.skills.imaging import remember_image
from aurora.voice import (speakable, stream_edge, synth_edge, synth_openai,
                          tts_engine)

router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}


def sse(event: str, payload: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


async def _read_turn(request: Request) -> agent.Turn:
    """Accepts JSON (voice and typed turns) or multipart/form-data (uploads)."""
    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        form = await request.form()
        body = {k: form.get(k) for k in
                ("text", "model", "expert", "session_id", "image_base64", "auto_route")}
        body = {k: v for k, v in body.items() if v is not None}
        upload = form.get("file")
        document = doc_name = None
        if upload is not None and hasattr(upload, "read"):
            doc_name = getattr(upload, "filename", None) or "document"
            raw = await upload.read()
            document = process_document(doc_name, raw)
            # Kept so "drop page 3" or "rotate it" has something to act on.
            if doc_name.lower().endswith(".pdf") and body.get("session_id"):
                remember_pdf(str(body["session_id"]), raw)
            elif (document or {}).get("kind") == "image" and body.get("session_id"):
                remember_image(str(body["session_id"]), raw)
        return agent.perceive(body, document=document, doc_name=doc_name)

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400,
                            detail="Body must be JSON or multipart form data.")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object.")
    return agent.perceive(body)


@router.post("/api/chat")
async def chat(request: Request) -> Dict[str, Any]:
    """One turn, answered in full. Used for document uploads."""
    turn = await _read_turn(request)
    if not turn.text and not turn.has_image and turn.document is None:
        raise HTTPException(status_code=400,
                            detail="Provide text, an image, or a document.")
    return agent.respond(turn)


@router.post("/api/chat/stream")
async def chat_stream(request: Request) -> Response:
    """One turn, streamed as server-sent events."""
    turn = await _read_turn(request)
    if not turn.text and not turn.has_image:
        raise HTTPException(status_code=400, detail="Provide text, an image, or both.")

    def events():
        for event, payload in agent.stream(turn):
            yield sse(event, payload)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers=SSE_HEADERS)


@router.get("/api/tts")
async def tts_stream(text: str = "", voice: str = "") -> Response:
    """Progressive audio for <audio src>. First bytes leave in ~200-400ms."""
    clean = speakable(text)
    if not clean:
        raise HTTPException(status_code=400, detail="Nothing to speak.")

    engine = tts_engine()
    chosen = voice.strip() or (OPENAI_VOICE if engine == "openai" else EDGE_VOICE)

    if engine == "openai":
        # The OpenAI SDK returns a complete buffer; send it in one shot.
        try:
            audio = await synth_openai(clean, chosen)
        except Exception as exc:  # pragma: no cover - network dependent
            raise HTTPException(status_code=502,
                                detail=f"Neural voice unavailable: {str(exc)[:200]}") from exc
        return Response(content=audio, media_type="audio/mpeg",
                        headers={"X-TTS-Engine": engine, "X-TTS-Voice": chosen,
                                 "Cache-Control": "no-store"})

    return StreamingResponse(
        stream_edge(clean, chosen),
        media_type="audio/mpeg",
        headers={"X-TTS-Engine": engine, "X-TTS-Voice": chosen, **SSE_HEADERS},
    )


@router.post("/api/tts")
async def tts(req: TTSRequest) -> Response:
    text = speakable(req.text or "")
    if not text:
        raise HTTPException(status_code=400, detail="Nothing to speak.")

    engine = tts_engine()
    voice = (req.voice or "").strip() or (OPENAI_VOICE if engine == "openai" else EDGE_VOICE)
    try:
        if engine == "openai":
            audio = await synth_openai(text, voice)
        else:
            audio = await asyncio.wait_for(synth_edge(text, voice), timeout=25)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="The voice engine timed out.") from exc
    except Exception as exc:  # pragma: no cover - network dependent
        raise HTTPException(
            status_code=502, detail=f"Neural voice unavailable: {str(exc)[:200]}"
        ) from exc

    if not audio:
        raise HTTPException(status_code=502, detail="The voice engine returned no audio.")

    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={"X-TTS-Engine": engine, "X-TTS-Voice": voice, "Cache-Control": "no-store"},
    )


@router.get("/api/trace")
def trace(limit: int = 10) -> Dict[str, Any]:
    """The last few turns, phase by phase: what the router decided, what was
    retrieved, which model answered and whether it had to fall back.

    In-memory and bounded — a window onto the agent's reasoning, not a log."""
    return {"traces": agent.recent_traces(limit)}
