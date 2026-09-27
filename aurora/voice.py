"""Speech: the sanitiser that makes a reply sayable, and the TTS engines.

Everything Aurora says is read aloud, so markdown never reaches the voice —
it is stripped server-side rather than asked of the model."""

from __future__ import annotations

import os
import re
from typing import List

from aurora.config import EDGE_PITCH, EDGE_RATE, TTS_MAX_CHARS


# --------------------------------------------------------------------------- #
# Neural text to speech
# --------------------------------------------------------------------------- #

SPEAKABLE = re.compile(r"[*_`#>\[\]()]|https?://\S+")

# Markdown that has to go before a reply is shown OR spoken. The models are
# told plainly not to emit it and mostly obey, but "mostly" is not a guarantee,
# and a lapse reaches the user as a literal "**" on screen and the spoken word
# "asterisk" in their ear. This is the guarantee.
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
    cleaned = SPEAKABLE.sub(" ", spoken_text(text))
    return re.sub(r"\s+", " ", cleaned).strip()[:TTS_MAX_CHARS]


def tts_engine() -> str:
    return "openai" if os.getenv("OPENAI_API_KEY", "").strip() else "edge"


async def synth_edge(text: str, voice: str) -> bytes:
    import edge_tts

    communicate = edge_tts.Communicate(
        text, voice, rate=EDGE_RATE, pitch=EDGE_PITCH
    )
    chunks: List[bytes] = []
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])
    return b"".join(chunks)


async def synth_openai(text: str, voice: str) -> bytes:
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])
    result = await client.audio.speech.create(
        model="tts-1", voice=voice, input=text, response_format="mp3"
    )
    return await result.aread()


async def stream_edge(text: str, voice: str):
    """Yield MP3 chunks as Edge produces them, so playback starts immediately
    instead of after the whole clip has been synthesised."""
    import edge_tts

    communicate = edge_tts.Communicate(text, voice, rate=EDGE_RATE, pitch=EDGE_PITCH)
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            yield chunk["data"]
