"""Text to speech: Aurora's voice.

GET streams the audio so an <audio> tag can start playing within a few
hundred milliseconds; POST returns the whole clip in one response.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import StreamingResponse

from aurora.config import EDGE_VOICE, OPENAI_VOICE
from aurora.schemas import TTSRequest
from aurora.voice import speakable, stream_edge, synth_edge, synth_openai, tts_engine

router = APIRouter(tags=["speech"])


def pick_voice(engine: str, requested: str) -> str:
    return requested.strip() or (OPENAI_VOICE if engine == "openai" else EDGE_VOICE)


def audio_headers(engine: str, voice: str) -> dict:
    return {"X-TTS-Engine": engine, "X-TTS-Voice": voice, "Cache-Control": "no-store"}


@router.get("/api/tts")
async def tts_stream(text: str = "", voice: str = "") -> Response:
    """Progressive audio for <audio src="...">."""
    clean = speakable(text)
    if not clean:
        raise HTTPException(status_code=400, detail="Nothing to speak.")
    engine = tts_engine()
    voice = pick_voice(engine, voice)

    if engine == "openai":
        # OpenAI returns the finished clip, so there is nothing to stream.
        try:
            audio = await synth_openai(clean, voice)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Neural voice unavailable: {str(exc)[:200]}")
        return Response(content=audio, media_type="audio/mpeg", headers=audio_headers(engine, voice))

    headers = {**audio_headers(engine, voice), "X-Accel-Buffering": "no"}
    return StreamingResponse(stream_edge(clean, voice), media_type="audio/mpeg", headers=headers)


@router.post("/api/tts")
async def tts(req: TTSRequest) -> Response:
    """The whole clip at once."""
    clean = speakable(req.text)
    if not clean:
        raise HTTPException(status_code=400, detail="Nothing to speak.")
    engine = tts_engine()
    voice = pick_voice(engine, req.voice or "")

    try:
        if engine == "openai":
            audio = await synth_openai(clean, voice)
        else:
            audio = await asyncio.wait_for(synth_edge(clean, voice), timeout=25)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="The voice engine timed out.")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Neural voice unavailable: {str(exc)[:200]}")

    if not audio:
        raise HTTPException(status_code=502, detail="The voice engine returned no audio.")
    return Response(content=audio, media_type="audio/mpeg", headers=audio_headers(engine, voice))
