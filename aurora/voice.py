"""Speech: the sanitiser that makes a reply sayable, and the TTS engines.

Everything Aurora says is read aloud, so markdown never reaches the voice —
it is stripped server-side rather than asked of the model."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import os
import re
import threading
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from aurora.config import EDGE_PITCH, EDGE_RATE, TTS_MAX_CHARS

_TTS_CACHE: OrderedDict[Tuple[str, str, str, str, str], bytes] = OrderedDict()
_TTS_CACHE_MAX = 128
_TTS_CACHE_CHARS = 800
_TTS_CACHE_LOCK = threading.Lock()
_TTS_INFLIGHT: Dict[Tuple[str, str, str, str, str], asyncio.Future] = {}


# --------------------------------------------------------------------------- #
# Neural text to speech
# --------------------------------------------------------------------------- #

SPEAKABLE = re.compile(r"[*_`#>\[\]()]|https?://\S+")

# Markdown stripped from every reply, because models only mostly obey
# "no markdown", and "**" would be read aloud as "asterisk".
_MD_FENCE   = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_MD_BULLET  = re.compile(r"(?m)^[ \t]*(?:[-*+\u2022\u2023\u25e6]|\d{1,2}[.)])[ \t]+")
_MD_HEADING = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]*")
_MD_QUOTE   = re.compile(r"(?m)^[ \t]*>[ \t]?")
_MD_EMPH    = re.compile(r"\*\*|\*|`|~~")
# Tables: a separator row is noise; a cell row reads as its cells, in order.
_MD_TABLE_SEP = re.compile(r"(?m)^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(?:\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*$\n?")
_MD_TABLE_ROW = re.compile(r"(?m)^[ \t]*\|(.+)\|[ \t]*$")
# Underscores only count as emphasis at a word edge, or snake_case identifiers
# and lab names like HbA1c_fasting get silently welded together.
_MD_USCORE  = re.compile(r"(?<!\w)_{1,2}(?=\S)|(?<=\S)_{1,2}(?!\w)")
_MD_LINK    = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def spoken_text(text: str) -> str:
    """Reduce a reply to something a voice can read and a person can read back.

    Structure is flattened rather than deleted: a bullet becomes its own
    sentence, so a stripped plan still reads as prose instead of fragments
    jammed together."""
    if not text:
        return ""
    out = _MD_FENCE.sub(" ", text)
    out = _MD_LINK.sub(r"\1", out)
    out = _MD_HEADING.sub("", out)
    out = _MD_QUOTE.sub("", out)
    out = _MD_TABLE_SEP.sub("", out)
    out = _MD_TABLE_ROW.sub(lambda m: ", ".join(c.strip() for c in m.group(1).split("|") if c.strip()) + ".", out)
    lines = []
    for line in out.split("\n"):
        stripped = _MD_BULLET.sub("", line)
        was_item = stripped != line
        stripped = stripped.rstrip()
        if was_item and stripped and stripped[-1] not in ".!?:;,":
            stripped += "."
        lines.append(stripped)
    out = "\n".join(lines)
    out = _MD_EMPH.sub("", out)
    out = _MD_USCORE.sub("", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def speakable(text: str) -> str:
    # Drop inline citation markers like [1] or [1, 2] before stripping brackets,
    # otherwise TTS reads stray numbers ("1") mid-sentence.
    no_cites = re.sub(r"\[\s*\d+(?:\s*,\s*\d+)*\s*\]", "", spoken_text(text))
    cleaned = SPEAKABLE.sub(" ", no_cites)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()[:TTS_MAX_CHARS]


def tts_engine() -> str:
    return "openai" if os.getenv("OPENAI_API_KEY", "").strip() else "edge"


async def synth_edge(text: str, voice: str) -> bytes:
    import socket
    import aiohttp
    import edge_tts

    conn = aiohttp.TCPConnector(family=socket.AF_INET)
    try:
        communicate = edge_tts.Communicate(
            text, voice, rate=EDGE_RATE, pitch=EDGE_PITCH, connector=conn
        )
        chunks: List[bytes] = []
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                chunks.append(chunk["data"])
        return b"".join(chunks)
    finally:
        await conn.close()


_OPENAI_TTS_CLIENTS: Dict[str, Any] = {}


async def synth_openai(text: str, voice: str) -> bytes:
    from openai import AsyncOpenAI

    key = os.environ["OPENAI_API_KEY"]
    with _TTS_CACHE_LOCK:
        client = _OPENAI_TTS_CLIENTS.get(key)
        if client is None:
            client = AsyncOpenAI(api_key=key)
            _OPENAI_TTS_CLIENTS[key] = client
    result = await client.audio.speech.create(
        model="tts-1", voice=voice, input=text, response_format="mp3"
    )
    return await result.aread()


async def cached_synth(
    text: str,
    voice: str,
    engine: str,
    synth_fn: Callable[[str, str], Awaitable[bytes]],
    *,
    use_cache: bool = True,
) -> bytes:
    """Singleflight + bounded LRU TTS synthesis so duplicate browser fetches or
    replays share one upstream neural synthesis call."""
    if not use_cache or len(text) > _TTS_CACHE_CHARS:
        return await synth_fn(text, voice)

    key = (engine, voice, EDGE_RATE, EDGE_PITCH, text)
    with _TTS_CACHE_LOCK:
        hit = _TTS_CACHE.get(key)
        if hit is not None:
            _TTS_CACHE.move_to_end(key)
            return hit

    loop = asyncio.get_running_loop()
    inflight = _TTS_INFLIGHT.get(key)
    if inflight is not None and not inflight.done():
        return await asyncio.shield(inflight)

    task = asyncio.create_task(synth_fn(text, voice))
    _TTS_INFLIGHT[key] = task
    task.add_done_callback(
        lambda done_t: _TTS_INFLIGHT.pop(key, None) if _TTS_INFLIGHT.get(key) is done_t else None
    )
    try:
        audio = await asyncio.shield(task)
        if audio:
            with _TTS_CACHE_LOCK:
                _TTS_CACHE[key] = audio
                _TTS_CACHE.move_to_end(key)
                while len(_TTS_CACHE) > _TTS_CACHE_MAX:
                    _TTS_CACHE.popitem(last=False)
        return audio
    except asyncio.CancelledError:
        raise


async def stream_edge(text: str, voice: str):
    """Yield MP3 chunks as Edge produces them, for very long unbuffered clips."""
    import socket
    import aiohttp
    import edge_tts

    key = ("edge", voice, EDGE_RATE, EDGE_PITCH, text)
    if len(text) <= _TTS_CACHE_CHARS:
        with _TTS_CACHE_LOCK:
            cached = _TTS_CACHE.get(key)
            if cached is not None:
                _TTS_CACHE.move_to_end(key)
                yield cached
                return

    conn = aiohttp.TCPConnector(family=socket.AF_INET)
    buf: List[bytes] = []
    try:
        communicate = edge_tts.Communicate(
            text, voice, rate=EDGE_RATE, pitch=EDGE_PITCH, connector=conn
        )
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                data = chunk["data"]
                if len(text) <= _TTS_CACHE_CHARS:
                    buf.append(data)
                yield data
        if buf and len(text) <= _TTS_CACHE_CHARS:
            with _TTS_CACHE_LOCK:
                _TTS_CACHE[key] = b"".join(buf)
                _TTS_CACHE.move_to_end(key)
                while len(_TTS_CACHE) > _TTS_CACHE_MAX:
                    _TTS_CACHE.popitem(last=False)
    finally:
        await conn.close()
