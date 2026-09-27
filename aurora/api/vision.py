"""Deliberate image work: describe a picture, read its text, list what is in
it, answer a question about it, or find one thing in it."""

from __future__ import annotations

import time
from typing import Any, Dict

from fastapi import APIRouter, HTTPException

from aurora.config import DEFAULT_MODEL
from aurora.llm import bump_quota
from aurora.schemas import VisionRequest
from aurora.skills.vision import decode_image, describe_reply, detect_reply, locate_reply
from aurora.voice import spoken_text

router = APIRouter(tags=["vision"])


@router.post("/api/vision")
def vision(req: VisionRequest) -> Dict[str, Any]:
    image = decode_image(req.image_base64)
    target = req.target.strip()
    started = time.perf_counter()

    if req.mode == "locate":
        if not target:
            raise HTTPException(status_code=400, detail="locate needs a target to find.")
        out = locate_reply(image, target, annotate=req.annotate)
    elif req.mode == "detect":
        out = detect_reply(image)
    else:
        try:
            out = describe_reply(image, req.mode, question=target)
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        out["text"] = out["say"] = spoken_text(out["text"])

    out["latency_ms"] = int((time.perf_counter() - started) * 1000)
    bump_quota(out.get("model") or DEFAULT_MODEL, out.pop("tokens", 0))
    return out
