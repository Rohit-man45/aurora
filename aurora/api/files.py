"""Files the agents made (PDFs, Word files, memes, GIFs), and the two image
requests the page sends straight to Iris."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from aurora.schemas import GifRequest, ImageNote
from aurora.skills.authoring import fetch, made_files
from aurora.skills.imaging import make_gif, remember_image
from aurora.skills.vision import decode_image

router = APIRouter(tags=["files"])

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "png": "image/png",
    "jpg": "image/jpeg",
    "gif": "image/gif",
    "md": "text/markdown",
    "txt": "text/plain",
}


@router.get("/api/files")
def list_files() -> Dict[str, Any]:
    """Everything made since the server started, newest first."""
    return {"files": made_files()}


@router.get("/api/files/{file_id}")
def get_file(file_id: str, download: int = 1) -> FileResponse:
    """One made file. The id is random, and no path is ever read from the
    request, so this can only serve files the agents made."""
    meta = fetch(file_id)
    if not meta:
        raise HTTPException(status_code=404, detail="That file has expired or never existed.")
    return FileResponse(meta["path"],
                        media_type=MEDIA_TYPES.get(meta["kind"], "application/octet-stream"),
                        filename=meta["name"] if download else None,
                        headers={"Cache-Control": "no-store"})


@router.post("/api/media/gif")
def gif_from_frames(req: GifRequest) -> Dict[str, Any]:
    """Camera frames in, animated GIF out."""
    if len(req.frames) < 2:
        raise HTTPException(status_code=400, detail="A GIF needs at least two frames.")
    frames = [decode_image(frame) for frame in req.frames[:40]]
    made = make_gif(frames, ms_per_frame=req.ms)
    if made.get("error"):
        raise HTTPException(status_code=400, detail=made["error"])
    return made


@router.post("/api/media/remember")
def remember_picture(req: ImageNote) -> Dict[str, Any]:
    """Tell the server which picture the conversation is about, so
    "make a meme of this" has something to work on."""
    raw = decode_image(req.image_base64)
    remember_image(req.session_id.strip(), raw)
    return {"ok": True, "bytes": len(raw)}
