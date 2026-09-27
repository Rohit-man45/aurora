"""Making pictures out of pictures: captions, memes, GIFs, crops.

What this is *not*: an image generator. Nothing here invents a photograph
from a description — that needs a model this project does not have, and
promising it would be the kind of lie a person finds out about in one turn.
Iris works from an image the person already has, and says so plainly when
there is none.

The image it works on comes from `last_image()` — whatever this session most
recently uploaded, captured from the camera, or edited in the Studio. That
is what "make a meme of this" means in a conversation.
"""

from __future__ import annotations

import io
import os
import threading
import uuid
from typing import Any, Dict, List, Optional

from aurora.skills.authoring import _filename, _store_dir, keep

# The last image each session touched. Bounded and in memory: it is context
# for the next turn, not storage.
_recent: Dict[str, bytes] = {}
_order: List[str] = []
_lock = threading.Lock()
MAX_SESSIONS = 24


def remember_image(session_id: str, raw: bytes) -> None:
    if not session_id or not raw:
        return
    with _lock:
        if session_id in _recent:
            _order.remove(session_id)
        _recent[session_id] = raw
        _order.append(session_id)
        while len(_order) > MAX_SESSIONS:
            _recent.pop(_order.pop(0), None)


def last_image(session_id: str) -> Optional[bytes]:
    with _lock:
        return _recent.get(session_id)


def _open(raw: bytes):
    from PIL import Image
    img = Image.open(io.BytesIO(raw))
    return img.convert("RGB") if img.mode not in ("RGB", "RGBA") else img


def _save(img, kind: str = "png", name: str = "image") -> Dict[str, Any]:
    path = os.path.join(_store_dir(), f"{uuid.uuid4().hex[:8]}-{_filename(name, kind)}")
    if kind == "jpg":
        img.convert("RGB").save(path, "JPEG", quality=92)
    else:
        img.save(path, kind.upper())
    return keep(path, os.path.basename(path).split("-", 1)[-1], kind)


# --------------------------------------------------------------------------- #
# Captions and memes
# --------------------------------------------------------------------------- #

def _fit_font(draw, text: str, width: int, start: int):
    """Largest font size at which the caption still fits the width.

    Impact is the meme face and is not installed anywhere reliably, so this
    walks a list of what actually ships on macOS, Windows and Linux and
    falls back to Pillow's own bitmap font rather than failing."""
    from PIL import ImageFont

    candidates = [
        "/System/Library/Fonts/Supplemental/Impact.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "C:/Windows/Fonts/impact.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    path = next((p for p in candidates if os.path.exists(p)), None)
    size = start
    while size > 12:
        try:
            font = ImageFont.truetype(path, size) if path else ImageFont.load_default(size)
        except Exception:
            font = ImageFont.load_default()
            return font
        if draw.textlength(text, font=font) <= width:
            return font
        size -= 2
    try:
        return ImageFont.truetype(path, 14) if path else ImageFont.load_default(14)
    except Exception:
        return ImageFont.load_default()


def _wrap(draw, text: str, font, width: int) -> List[str]:
    words, lines, line = text.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def _band(draw, img, text: str, where: str) -> None:
    """Meme text: white, heavy, black-outlined, centred — the convention,
    because a caption that needs explaining is not a meme."""
    if not text:
        return
    text = text.upper()
    pad = max(8, img.width // 60)
    usable = img.width - pad * 2
    font = _fit_font(draw, text, usable, max(20, img.width // 9))
    lines = _wrap(draw, text, font, usable)
    try:
        line_h = font.getbbox("Ag")[3] + 6
    except Exception:
        line_h = 24
    block = line_h * len(lines)
    y = pad if where == "top" else img.height - block - pad
    stroke = max(2, img.width // 260)
    for line in lines:
        w = draw.textlength(line, font=font)
        draw.text(((img.width - w) / 2, y), line, font=font, fill="white",
                  stroke_width=stroke, stroke_fill="black")
        y += line_h


def make_meme(raw: bytes, top: str = "", bottom: str = "") -> Dict[str, Any]:
    from PIL import ImageDraw

    img = _open(raw).convert("RGB")
    # Small source images make unreadable captions; scale up to a sane width.
    if img.width < 600:
        ratio = 600 / img.width
        img = img.resize((600, int(img.height * ratio)))
    draw = ImageDraw.Draw(img)
    _band(draw, img, top, "top")
    _band(draw, img, bottom, "bottom")
    out = _save(img, "jpg", "meme")
    out["top"], out["bottom"] = top, bottom
    return out


# --------------------------------------------------------------------------- #
# Animation and shaping
# --------------------------------------------------------------------------- #

def make_gif(frames: List[bytes], *, ms_per_frame: int = 250,
             loop: bool = True, width: int = 480) -> Dict[str, Any]:
    """An animated GIF from frames the person already has."""
    if len(frames) < 2:
        return {"error": "A GIF needs at least two frames."}
    images = []
    for raw in frames[:40]:
        img = _open(raw).convert("RGB")
        if img.width != width:
            img = img.resize((width, max(1, int(img.height * width / img.width))))
        images.append(img)
    size = images[0].size
    images = [im if im.size == size else im.resize(size) for im in images]
    path = os.path.join(_store_dir(), f"{uuid.uuid4().hex[:8]}-animation.gif")
    images[0].save(path, "GIF", save_all=True, append_images=images[1:],
                   duration=max(40, ms_per_frame), loop=0 if loop else 1,
                   optimize=True)
    out = keep(path, "animation.gif", "gif")
    out["frames"] = len(images)
    return out


def reshape(raw: bytes, *, preset: str = "square", width: int = 0,
            height: int = 0) -> Dict[str, Any]:
    """Crop or resize to something with a name: a square avatar, a story, a
    wallpaper. People ask for the use, not the pixels."""
    presets = {"square": (1, 1), "avatar": (1, 1), "profile picture": (1, 1),
               "story": (9, 16), "portrait": (4, 5), "post": (4, 5),
               "wide": (16, 9), "wallpaper": (16, 9), "banner": (3, 1),
               "thumbnail": (16, 9)}
    img = _open(raw)
    if width and height:
        img = img.resize((int(width), int(height)))
        label = f"{int(width)}x{int(height)}"
    else:
        ratio = presets.get((preset or "square").lower().strip())
        if not ratio:
            return {"error": f"Unknown shape {preset!r}. Try: "
                             + ", ".join(sorted(set(presets)))}
        target = ratio[0] / ratio[1]
        w, h = img.size
        if w / h > target:                     # too wide: trim the sides
            new_w = int(h * target)
            left = (w - new_w) // 2
            img = img.crop((left, 0, left + new_w, h))
        else:                                  # too tall: trim top and bottom
            new_h = int(w / target)
            top = (h - new_h) // 2
            img = img.crop((0, top, w, top + new_h))
        label = preset
    out = _save(img, "jpg", label.replace(" ", "-"))
    out["size"] = list(img.size)
    return out
