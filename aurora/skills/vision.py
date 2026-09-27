"""The vision engine: describe, read, detect, and locate.

Locating is the interesting one — a grid pass, a refine pass on the crop, and
a verify pass, because a single "where is it?" prompt answers confidently and
wrongly."""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from fastapi import HTTPException

from aurora import llm
from aurora.llm import (
    CATALOG,
    is_dead,
    friendly_error,
    is_exhausted,
    list_models,
    provider_ready,
    run_model,
    split_ref,
)


# --------------------------------------------------------------------------- #
# Vision engine
#
# Ordinary chat picks models by speed, which for images meant every request
# landed on a "-lite" model — the weakest tier at fine-grained localisation.
# That is why "find the mouse hidden among the cats" came back with the wrong
# position. Deliberate image work ranks by capability instead, and small-object
# searches get a second pass over tiles so the target is not a handful of
# pixels by the time the model sees it.
# --------------------------------------------------------------------------- #

VISION_MODES = ("describe", "locate", "read", "analyze", "detect")

# Ordering is from measurement, not assumption. I expected the Pro tier to win
# and "-lite" to be the weak link; on a ground-truth localisation test the
# opposite held — flash-lite returned the tightest box, while every Pro model
# answered 429 because the free tier's Pro quota is tiny. What actually fixed
# bad positions was the structured prompt below (systematic sweep, normalised
# box, honest miss) rather than a bigger model, so the chain is ordered by what
# is reliably available and the accuracy comes from the prompt and the tiles.
def vision_rank(mid: str) -> int:
    n = mid.lower()
    score = 0
    if "flash" in n:    score -= 20
    if "lite" in n:     score -= 8      # measured tightest, and always available
    if "pro" in n:      score += 40     # free-tier Pro quota is exhausted daily
    if "preview" in n:  score += 6
    if n.endswith("-latest"): score -= 4
    return score


def vision_models(preferred: Optional[str] = None) -> List[str]:
    """Vision chain ordered by capability rather than latency."""
    chain: List[str] = []

    def add(ref: Optional[str]) -> None:
        if not ref or ref in chain or is_dead(ref) or is_exhausted(ref):
            return
        provider, _ = split_ref(ref)
        if not provider_ready(provider):
            return
        caps = CATALOG.get(ref)
        if caps is not None and not caps["vision"]:
            return
        chain.append(ref)

    add(preferred)
    try:
        gemini = [m["id"] for m in list_models()]
    except Exception:
        gemini = []
    for ref in sorted(gemini, key=lambda m: (vision_rank(m), m)):
        add(ref)
    for ref in sorted(CATALOG, key=lambda r: CATALOG[r]["rank"]):
        add(ref)
    return chain[:5]


DESCRIBE_PROMPT = (
    "Describe this image the way a careful photographer would read it. Work "
    "through it in order: first what kind of scene it is as a whole, then the "
    "main subject and where it sits in the frame, then every distinct object "
    "or person you can actually make out and roughly where each one is, then "
    "colours, lighting and mood, then any text that appears. Be specific about "
    "counts — say how many of a thing there are when you can count them. If "
    "part of the image is blurred, cropped or too dark to read, say so plainly "
    "rather than guessing. Never invent anything that is not visible."
)

READ_PROMPT = (
    "Read every piece of text visible in this image, in reading order. "
    "Reproduce it exactly, including numbers, units and punctuation. If some "
    "text is too small, blurred or cut off to read with confidence, say which "
    "part and do not guess at it. If there is no text at all, say so."
)

LOCATE_PROMPT = (
    "Find this in the image: {target}\n\n"
    "Search the image systematically rather than reporting a first impression "
    "— sweep it left to right, top to bottom, and check partly hidden, "
    "overlapping and out-of-focus regions, because the thing you are looking "
    "for may be small, camouflaged, or behind something else.\n\n"
    "Answer with JSON only, no prose, in exactly this shape:\n"
    '{{"found": true or false, "confidence": 0.0 to 1.0, '
    '"box": [x0, y0, x1, y1], "where": "short plain-English position", '
    '"what": "what you actually see there", "count": how many you found}}\n\n'
    "The box is the tight bounding box around it, as fractions of the image "
    "width and height from the top-left corner, so [0, 0, 1, 1] would be the "
    "whole image and [0.5, 0, 1, 0.5] the top-right quarter. Be tight: the box "
    "should contain the thing and very little else. 'where' is how a person "
    "would say it out loud, like 'lower left, behind the ginger cat's tail'. "
    "If you genuinely cannot find it, return found false with confidence 0 and "
    "say so in 'what' — a wrong location is far worse than an honest miss."
)


DETECT_PROMPT = (
    "Inventory this image. List every distinct kind of thing you can actually "
    "make out, grouped by what it is rather than one entry per instance.\n\n"
    'Answer with JSON only: {"objects": [{"label": "what it is", '
    '"count": how many, "kind": "person|animal|plant|food|vehicle|furniture|'
    'device|clothing|text|building|nature|shape|other", '
    '"box": [x0, y0, x1, y1], "note": "anything worth saying about it"}]}\n\n'
    "The box is around one clear example of that thing, as fractions of the "
    "image width and height from the top-left. Sort the list by how prominent "
    "the thing is. Count honestly — say 'many' as the count only if they are "
    "genuinely too numerous to count. Do not list anything you cannot see."
)


def detect_objects(raw_image: bytes) -> Dict[str, Any]:
    """What is in this picture, classified and counted."""
    img = _img_open(raw_image)
    chain = vision_models()
    got = _ask_json(_img_bytes(img), DETECT_PROMPT, chain)
    items: List[Dict[str, Any]] = []
    for raw in ((got or {}).get("objects") or [])[:24]:
        if not isinstance(raw, dict):
            continue
        label = str(raw.get("label") or "").strip()
        if not label:
            continue
        items.append({
            "label": label[:60],
            "count": raw.get("count"),
            "kind": str(raw.get("kind") or "other")[:20],
            "box": _norm_box(raw.get("box")),
            "note": str(raw.get("note") or "")[:140],
        })
    return {"objects": items, "model": (got or {}).get("_model")}


def _img_open(data: bytes) -> Any:
    from PIL import Image, ImageOps
    import io as _io

    img = Image.open(_io.BytesIO(data))
    img = ImageOps.exif_transpose(img)          # honour camera rotation
    return img.convert("RGB")


def _img_bytes(img: Any, quality: int = 92) -> bytes:
    import io as _io

    buf = _io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _tiles(img: Any, overlap: float = 0.25) -> List[Tuple[Tuple[float, float, float, float], Any]]:
    """Overlapping quadrants. A small object that occupied 30 pixels in the
    full frame occupies twice that inside a quadrant, which is the difference
    between the model seeing it and guessing."""
    w, h = img.size
    spans = [
        (0.0, 0.0, 0.5 + overlap / 2, 0.5 + overlap / 2),
        (0.5 - overlap / 2, 0.0, 1.0, 0.5 + overlap / 2),
        (0.0, 0.5 - overlap / 2, 0.5 + overlap / 2, 1.0),
        (0.5 - overlap / 2, 0.5 - overlap / 2, 1.0, 1.0),
        (0.25, 0.25, 0.75, 0.75),                       # centre, often the subject
    ]
    out = []
    for (a, b, cc, d) in spans:
        box = (int(a * w), int(b * h), int(cc * w), int(d * h))
        if box[2] - box[0] < 32 or box[3] - box[1] < 32:
            continue
        out.append(((a, b, cc, d), img.crop(box)))
    return out


GRID_PROMPT = (
    "The image has a labelled grid drawn over it. Which grid cells contain "
    "this: {target}\n\n"
    "Look at every cell in turn before answering. The thing may be small, "
    "drawn in the same style as everything around it, or tucked behind "
    "another object.\n\n"
    'Answer with JSON only: {{"cells": ["B3"], "confidence": 0.0 to 1.0, '
    '"what": "what makes you say those cells"}}\n\n'
    "List at most three cells, best first. If you truly cannot see it "
    "anywhere, return an empty list — a confident wrong cell is much worse "
    "than admitting it is not visible."
)

REFINE_PROMPT = (
    "This is a close crop of a larger picture. Find this in the crop: "
    "{target}\n\n"
    'Answer with JSON only: {{"found": true or false, "confidence": 0.0 to 1.0, '
    '"box": [x0, y0, x1, y1], "what": "what you actually see there"}}\n\n'
    "The box is as fractions of THIS CROP's width and height from its "
    "top-left. Be tight around the thing itself. If it is not in this crop, "
    "return found false — you are looking at one piece of a bigger image and "
    "it is entirely normal for it not to be here."
)

VERIFY_PROMPT = (
    "Look only at this small crop. Is this present in it: {target}\n\n"
    'Answer with JSON only: {{"present": true or false, '
    '"confidence": 0.0 to 1.0, "what": "what is actually in this crop"}}\n\n'
    "Describe what you genuinely see. If the crop shows something else — a "
    "similar-looking object, part of the background, a different animal — say "
    "so and answer present false. This is a check on an earlier guess, and "
    "catching a wrong guess here is exactly the point."
)

GRID_COLS, GRID_ROWS = 4, 4


def _grid_overlay(img: Any) -> bytes:
    """The same image with a labelled grid burnt in. Cell letters are far more
    reliable than free-form coordinates: the model only has to read a label it
    can see rather than estimate a fraction it cannot."""
    from PIL import Image, ImageDraw

    over = img.copy()
    draw = ImageDraw.Draw(over, "RGBA")
    w, h = over.size
    cw, ch = w / GRID_COLS, h / GRID_ROWS
    line = max(2, int(min(w, h) * 0.0035))
    for c in range(1, GRID_COLS):
        draw.line([(c * cw, 0), (c * cw, h)], fill=(255, 40, 120, 200), width=line)
    for r in range(1, GRID_ROWS):
        draw.line([(0, r * ch), (w, r * ch)], fill=(255, 40, 120, 200), width=line)
    pad = max(3, int(min(w, h) * 0.006))
    box = max(16, int(min(w, h) * 0.052))
    for r in range(GRID_ROWS):
        for c in range(GRID_COLS):
            x, y = c * cw + pad, r * ch + pad
            draw.rectangle([x, y, x + box * 1.35, y + box], fill=(255, 40, 120, 225))
            draw.text((x + box * 0.30, y + box * 0.22),
                      f"{chr(65 + c)}{r + 1}", fill=(255, 255, 255, 255))
    return _img_bytes(over, 92)


def _cell_box(label: str) -> Optional[Tuple[float, float, float, float]]:
    m = re.fullmatch(r"([A-Za-z])\s*([0-9]+)", (label or "").strip())
    if not m:
        return None
    c = ord(m.group(1).upper()) - 65
    r = int(m.group(2)) - 1
    if not (0 <= c < GRID_COLS and 0 <= r < GRID_ROWS):
        return None
    return (c / GRID_COLS, r / GRID_ROWS, (c + 1) / GRID_COLS, (r + 1) / GRID_ROWS)


def _crop_norm(img: Any, box: Sequence[float], pad: float = 0.0,
               min_side: int = 640) -> Tuple[Any, Tuple[float, float, float, float]]:
    """Crop a normalised region, padded, and upscaled so a small target is not
    a dozen pixels by the time the model sees it."""
    w, h = img.size
    bw, bh = box[2] - box[0], box[3] - box[1]
    x0 = max(0.0, box[0] - bw * pad); y0 = max(0.0, box[1] - bh * pad)
    x1 = min(1.0, box[2] + bw * pad); y1 = min(1.0, box[3] + bh * pad)
    px = (int(x0 * w), int(y0 * h), max(int(x0 * w) + 8, int(x1 * w)),
          max(int(y0 * h) + 8, int(y1 * h)))
    crop = img.crop(px)
    if min(crop.size) < min_side:
        from PIL import Image
        k = min_side / max(1, min(crop.size))
        k = min(k, 4.0)
        crop = crop.resize((max(1, int(crop.width * k)), max(1, int(crop.height * k))),
                           Image.LANCZOS)
    return crop, (x0, y0, x1, y1)


def _ask_json(data: bytes, prompt: str, chain: List[str]) -> Optional[Dict[str, Any]]:
    contents = [llm.user(prompt, image=data)]
    for ref in [m for m in chain if not is_dead(m) and not is_exhausted(m)]:
        try:
            text, _ = run_model(ref, contents, temperature=0.05, json_mode=True)
            match = re.search(r"\{[\s\S]*\}", text or "")
            if not match:
                continue
            out = json.loads(match.group(0))
            if isinstance(out, dict):
                out["_model"] = ref
                return out
        except Exception as exc:
            friendly_error(exc, ref)
            continue
    return None


def _norm_box(raw: Any) -> Optional[List[float]]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        v = [max(0.0, min(1.0, float(x))) for x in raw]
    except Exception:
        return None
    return v if v[2] > v[0] and v[3] > v[1] else None


def _to_frame(inner: Sequence[float],
              outer: Sequence[float]) -> List[float]:
    """Map a box expressed inside a crop back into the whole frame."""
    ow, oh = outer[2] - outer[0], outer[3] - outer[1]
    return [outer[0] + inner[0] * ow, outer[1] + inner[1] * oh,
            outer[0] + inner[2] * ow, outer[1] + inner[3] * oh]


def verify_find(img: Any, box: Sequence[float], target: str,
                chain: List[str]) -> Tuple[bool, float, str]:
    """Crop the candidate and ask whether the target is really there.

    This is the step that matters. A vision model will return a box with
    confidence 1.0 for something that is not the target at all — the reported
    confidence is about its own fluency, not about being right. Cropping to the
    claim and asking again, with the model told explicitly that catching a bad
    guess is the point, is what turns a confident wrong answer into an honest
    miss."""
    crop, _ = _crop_norm(img, box, pad=0.55, min_side=560)
    got = _ask_json(_img_bytes(crop), VERIFY_PROMPT.format(target=target), chain)
    if not got:
        return False, 0.0, ""
    try:
        conf = max(0.0, min(1.0, float(got.get("confidence") or 0)))
    except Exception:
        conf = 0.0
    return bool(got.get("present")), conf, str(got.get("what") or "")


def locate_in_image(raw_image: bytes, target: str) -> Dict[str, Any]:
    """Grid sweep, then refine inside the winning cells, then verify.

    The earlier one-shot version asked for coordinates straight from the full
    frame. That works on a sparse picture and fails on a dense one, and worse,
    it fails *confidently* — pointing at a ball of yarn and reporting 1.0. The
    grid pass narrows the search to a region the model can actually name, the
    refine pass looks at that region enlarged, and the verify pass throws the
    answer away if the crop does not really contain the thing."""
    img = _img_open(raw_image)
    chain = vision_models()
    tried: List[str] = []
    candidates: List[Dict[str, Any]] = []

    def note(model: Optional[str]) -> None:
        if model and model not in tried:
            tried.append(model)

    # 1. Which cells? A label the model can read beats a fraction it must guess.
    grid = _ask_json(_grid_overlay(img), GRID_PROMPT.format(target=target), chain)
    note((grid or {}).get("_model"))
    cells = [c for c in ((grid or {}).get("cells") or []) if _cell_box(str(c))][:3]

    # 2. Refine inside each named cell, enlarged.
    for label in cells:
        cell = _cell_box(str(label))
        crop, outer = _crop_norm(img, cell, pad=0.18, min_side=760)
        got = _ask_json(_img_bytes(crop), REFINE_PROMPT.format(target=target), chain)
        note((got or {}).get("_model"))
        if not got or not got.get("found"):
            continue
        inner = _norm_box(got.get("box"))
        if not inner:
            continue
        try:
            conf = max(0.0, min(1.0, float(got.get("confidence") or 0)))
        except Exception:
            conf = 0.0
        candidates.append({"box": _to_frame(inner, outer), "confidence": conf,
                           "what": str(got.get("what") or ""), "via": f"cell {label}",
                           "model": got.get("_model")})

    # 3. A whole-frame answer as one more candidate, never as the only one.
    whole = _ask_json(_img_bytes(img), LOCATE_PROMPT.format(target=target), chain)
    note((whole or {}).get("_model"))
    if whole and whole.get("found"):
        wb = _norm_box(whole.get("box"))
        if wb:
            try:
                wc = max(0.0, min(1.0, float(whole.get("confidence") or 0)))
            except Exception:
                wc = 0.0
            candidates.append({"box": wb, "confidence": wc,
                               "what": str(whole.get("what") or ""),
                               "via": "full frame", "model": whole.get("_model")})

    # 4. Verify, best-first. The first candidate that survives a close look wins.
    candidates.sort(key=lambda c: -c["confidence"])
    for cand in candidates[:4]:
        ok, vconf, saw = verify_find(img, cand["box"], target, chain)
        if ok:
            return {"found": True,
                    "confidence": round(min(1.0, (cand["confidence"] + vconf) / 2), 2),
                    "box": cand["box"],
                    "where": describe_position(cand["box"]),
                    "what": saw or cand["what"],
                    "pass": cand["via"] + " + verified",
                    "verified": True,
                    "model": cand.get("model"), "models_tried": tried}
        cand["rejected"] = saw

    # Nothing survived. Say so rather than pointing somewhere wrong.
    if not tried:
        # No model answered at all — every call in the chain failed or was
        # rate-limited. "I checked 0 likely spots" reads as "it is not there",
        # which is a different and much more misleading thing to say.
        return {"found": False, "confidence": 0.0, "box": None, "where": "",
                "what": "The vision service did not answer just now — try again in a moment.",
                "pass": "unavailable", "verified": False, "models_tried": []}
    near = candidates[0]["rejected"] if candidates and candidates[0].get("rejected") else ""
    return {"found": False, "confidence": 0.0, "box": None, "where": "",
            "what": (f"I could not find {target} — I checked "
                     f"{len(candidates)} likely spot{'s' if len(candidates) != 1 else ''}"
                     + (f" and the closest showed {near}." if near else ".")),
            "pass": "unverified", "verified": False, "models_tried": tried}


def describe_position(box: Sequence[float]) -> str:
    """Plain words for where a box sits, so the spoken answer cannot drift from
    the box that is actually drawn."""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    col = "left" if cx < 0.36 else "right" if cx > 0.64 else "centre"
    row = "top" if cy < 0.36 else "bottom" if cy > 0.64 else "middle"
    if col == "centre" and row == "middle":
        return "right in the middle"
    if col == "centre":
        return f"{row} centre"
    if row == "middle":
        return f"middle {col}"
    return f"{row} {col}"


def decode_image(image_base64: str) -> bytes:
    payload = image_base64.strip()
    if payload.startswith("data:"):
        _, _, payload = payload.partition(",")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="image_base64 is not valid base64") from exc
    if len(raw) < 512:
        raise HTTPException(
            status_code=400,
            detail="The camera frame was empty or too small to read. Try again.",
        )
    return raw


def annotate_box(raw_image: bytes, box: List[float], label: str = "",
                 style: str = "spotlight") -> str:
    """Return the image as a data URL with the find marked on it."""
    from PIL import Image, ImageDraw, ImageFilter

    img = _img_open(raw_image)
    w, h = img.size
    x0, y0, x1, y1 = (int(box[0] * w), int(box[1] * h),
                      int(box[2] * w), int(box[3] * h))
    pad = max(4, int(min(w, h) * 0.012))
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(w, x1 + pad), min(h, y1 + pad)

    if style == "spotlight":
        # Everything outside the find is dimmed and softened, so the eye goes
        # straight to it — clearer than a box on a busy photo.
        dim = img.filter(ImageFilter.GaussianBlur(max(2, min(w, h) // 260)))
        dim = Image.blend(dim, Image.new("RGB", img.size, (12, 12, 16)), 0.55)
        dim.paste(img.crop((x0, y0, x1, y1)), (x0, y0))
        img = dim

    draw = ImageDraw.Draw(img, "RGBA")
    line = max(3, int(min(w, h) * 0.006))
    for i, alpha in enumerate((70, 130, 255)):
        off = line * (2 - i)
        draw.rectangle([x0 - off, y0 - off, x1 + off, y1 + off],
                       outline=(64, 220, 180, alpha), width=line)
    if label:
        text = label[:48]
        bh = int(min(w, h) * 0.04)
        bw = int(len(text) * min(w, h) * 0.017) + 16
        # Keep the caption inside the frame — anchored at x0 it ran off the
        # right edge whenever the find sat near the border, which is exactly
        # where a hidden object tends to be.
        lx = min(max(0, x0), max(0, w - bw))
        ly = y0 - bh - 4
        if ly < 0:
            ly = min(h - bh, y1 + 4)        # no room above: caption below
        draw.rectangle([lx, ly, lx + bw, ly + bh], fill=(10, 12, 16, 205))
        draw.text((lx + 8, ly + bh // 5), text, fill=(150, 255, 225, 255))

    return "data:image/jpeg;base64," + base64.b64encode(_img_bytes(img, 90)).decode()


# ── the three kinds of answer /api/vision gives ───────────────────────────

def locate_reply(raw_image: bytes, target: str, annotate: bool = True) -> Dict[str, Any]:
    """Find `target`, and say where it is in words the box agrees with."""
    result = locate_in_image(raw_image, target)
    out: Dict[str, Any] = {
        "mode": "locate", "target": target,
        "found": bool(result.get("found")),
        "confidence": result.get("confidence", 0.0),
        "box": result.get("box"),
        "where": result.get("where") or "",
        "what": result.get("what") or "",
        "count": result.get("count"),
        "pass": result.get("pass"),
        "verified": bool(result.get("verified")),
        "model": result.get("model"),
    }
    if out["found"]:
        out["say"] = f"Found it — {out['where']}." if out["where"] else "Found it."
        if annotate and out["box"]:
            out["marked"] = annotate_box(raw_image, out["box"], target[:40])
    else:
        out["say"] = out["what"] or f"I could not find {target} in this image."
    return out


def detect_reply(raw_image: bytes) -> Dict[str, Any]:
    """Everything in the picture, plus one sentence listing it."""
    found = detect_objects(raw_image)
    names = []
    for item in found["objects"][:8]:
        count = item.get("count")
        names.append(item["label"] if count in (None, 1) else f"{item['label']} x{count}")
    found["mode"] = "detect"
    found["say"] = ("I can see " + ", ".join(names) + "." if names
                    else "I could not make out anything definite in that image.")
    return found


def describe_reply(raw_image: bytes, mode: str, question: str = "") -> Dict[str, Any]:
    """Prose about the picture: 'describe', 'read' its text, or 'analyze' it
    to answer a question. Raises RuntimeError if no vision model answers."""
    prompt = READ_PROMPT if mode == "read" else DESCRIBE_PROMPT
    if mode == "analyze" and question:
        prompt += f" Then answer this specifically, using only what is visible: {question}"
    messages = [llm.user(prompt, image=_img_bytes(_img_open(raw_image)))]

    error = "No vision model could read that image."
    for ref in vision_models():
        try:
            text, usage = run_model(ref, messages, temperature=0.2)
        except Exception as exc:
            error = friendly_error(exc, ref)
            continue
        if text:
            return {"mode": mode, "text": text, "model": ref,
                    "tokens": (usage or {}).get("total_tokens", 0)}
    raise RuntimeError(error)
