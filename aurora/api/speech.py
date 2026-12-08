"""Text to speech: Aurora's voice.

GET streams the audio so an <audio> tag can start playing within a few
hundred milliseconds; POST returns the whole clip in one response.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional, Tuple

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from aurora.config import EDGE_VOICE, OPENAI_VOICE
from aurora.schemas import TTSRequest
from aurora.voice import (
    cached_synth,
    speakable,
    stream_edge,
    synth_edge,
    synth_openai,
    tts_engine,
)

router = APIRouter(tags=["speech"])
logger = logging.getLogger(__name__)
_DEFAULT_SYNTH_EDGE = synth_edge
_DEFAULT_SYNTH_OPENAI = synth_openai
_BUFFERED_TTS_CHARS = 1200
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.I)


def pick_voice(engine: str, requested: str) -> str:
    return requested.strip() or (OPENAI_VOICE if engine == "openai" else EDGE_VOICE)


def audio_headers(engine: str, voice: str, *, accept_ranges: str = "bytes") -> dict:
    return {
        "X-TTS-Engine": engine,
        "X-TTS-Voice": voice,
        "Accept-Ranges": accept_ranges,
        "Cache-Control": "no-store",
    }


def _parse_range(header: str, total: int) -> Optional[Tuple[int, int]]:
    m = _RANGE_RE.match((header or "").strip())
    if not m or total <= 0:
        return None
    raw_start, raw_end = m.group(1), m.group(2)
    if not raw_start and not raw_end:
        return None
    if not raw_start:
        suffix = int(raw_end)
        if suffix <= 0:
            return None
        start = max(0, total - suffix)
        end = total - 1
    else:
        start = int(raw_start)
        end = int(raw_end) if raw_end else total - 1
    if start >= total or end < start:
        return None
    return start, min(end, total - 1)


def _audio_response(audio: bytes, engine: str, voice: str, range_header: str = "") -> Response:
    base = audio_headers(engine, voice, accept_ranges="bytes")
    if range_header:
        span = _parse_range(range_header, len(audio))
        if span is None:
            return Response(
                status_code=416,
                headers={**base, "Content-Range": f"bytes */{len(audio)}"},
            )
        start, end = span
        chunk = audio[start:end + 1]
        return Response(
            content=chunk,
            status_code=206,
            media_type="audio/mpeg",
            headers={
                **base,
                "Content-Range": f"bytes {start}-{end}/{len(audio)}",
                "Content-Length": str(len(chunk)),
            },
        )
    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={**base, "Content-Length": str(len(audio))},
    )


async def _synth_once(clean: str, voice: str, engine: str) -> bytes:
    if engine == "openai":
        use_cache = synth_openai is _DEFAULT_SYNTH_OPENAI
        return await asyncio.wait_for(
            cached_synth(clean, voice, engine, synth_openai, use_cache=use_cache),
            timeout=25,
        )
    use_cache = synth_edge is _DEFAULT_SYNTH_EDGE
    return await asyncio.wait_for(
        cached_synth(clean, voice, engine, synth_edge, use_cache=use_cache),
        timeout=25,
    )


@router.get("/api/tts")
async def tts_stream(request: Request, text: str = "", voice: str = "") -> Response:
    """Progressive / range-ready MP3 audio for <audio src="...">."""
    clean = speakable(text)
    if not clean:
        raise HTTPException(status_code=400, detail="Nothing to speak.")
    engine = tts_engine()
    voice = pick_voice(engine, voice)
    range_header = request.headers.get("range", "")

    if engine == "edge" and synth_edge is _DEFAULT_SYNTH_EDGE and len(clean) > _BUFFERED_TTS_CHARS:
        gen = stream_edge(clean, voice)
        try:
            first = await asyncio.wait_for(gen.__anext__(), timeout=20)
        except StopAsyncIteration:
            await gen.aclose()
            raise HTTPException(status_code=502, detail="The voice engine returned no audio.")
        except asyncio.TimeoutError:
            await gen.aclose()
            raise HTTPException(status_code=504, detail="The voice engine timed out.")
        except Exception:
            await gen.aclose()
            logger.exception("Neural TTS stream failed")
            raise HTTPException(status_code=502, detail="Neural voice unavailable.")

        async def body():
            try:
                if first:
                    yield first
                async for chunk in gen:
                    if chunk:
                        yield chunk
            finally:
                try:
                    await gen.aclose()
                except RuntimeError:
                    pass

        return StreamingResponse(
            body(),
            media_type="audio/mpeg",
            headers=audio_headers(engine, voice, accept_ranges="none"),
        )

    try:
        audio = await _synth_once(clean, voice, engine)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="The voice engine timed out.")
    except Exception:
        logger.exception("Neural TTS request failed")
        raise HTTPException(status_code=502, detail="Neural voice unavailable.")

    if not audio:
        raise HTTPException(status_code=502, detail="The voice engine returned no audio.")
    return _audio_response(audio, engine, voice, range_header=range_header)


@router.post("/api/tts")
async def tts(req: TTSRequest) -> Response:
    """The whole clip at once."""
    clean = speakable(req.text)
    if not clean:
        raise HTTPException(status_code=400, detail="Nothing to speak.")
    engine = tts_engine()
    voice = pick_voice(engine, req.voice or "")

    try:
        audio = await _synth_once(clean, voice, engine)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="The voice engine timed out.")
    except Exception:
        logger.exception("Neural TTS request failed")
        raise HTTPException(status_code=502, detail="Neural voice unavailable.")

    if not audio:
        raise HTTPException(status_code=502, detail="The voice engine returned no audio.")
    return _audio_response(audio, engine, voice)
