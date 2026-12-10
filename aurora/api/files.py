"""Files the agents made (PDFs, Word files, memes, GIFs), and the two image
requests the page sends straight to Iris."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from aurora import accounts
from aurora.schemas import FilesListResponse, GifRequest, ImageNote, RememberImageResponse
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


@router.get("/api/files", response_model=FilesListResponse)
def list_files(request: Request) -> Dict[str, Any]:
    """Everything made since the server started, newest first."""
    return {"files": made_files(user_id=accounts.current_user_id(request))}


@router.get("/api/files/{file_id}")
def get_file(file_id: str, request: Request, download: int = 1) -> FileResponse:
    """One made file. The id is random, and no path is ever read from the
    request, so this can only serve files the agents made."""
    meta = fetch(file_id, user_id=accounts.current_user_id(request))
    if not meta:
        raise HTTPException(status_code=404, detail="That file has expired or never existed.")
    return FileResponse(meta["path"],
                        media_type=MEDIA_TYPES.get(meta["kind"], "application/octet-stream"),
                        filename=meta["name"] if download else None,
                        headers={"Cache-Control": "no-store"})


@router.post("/api/media/gif")
def gif_from_frames(req: GifRequest, request: Request) -> Dict[str, Any]:
    """Camera frames in, animated GIF out."""
    if len(req.frames) < 2:
        raise HTTPException(status_code=400, detail="A GIF needs at least two frames.")
    frames = [decode_image(frame) for frame in req.frames[:40]]
    uid = accounts.current_user_id(request)
    made = make_gif(frames, ms_per_frame=req.ms, user_id=uid)
    if made.get("error"):
        raise HTTPException(status_code=400, detail=made["error"])
    return made


@router.post("/api/media/remember", response_model=RememberImageResponse)
def remember_picture(req: ImageNote, request: Request) -> Dict[str, Any]:
    """Tell the server which picture the conversation is about, so
    "make a meme of this" has something to work on."""
    raw = decode_image(req.image_base64)
    uid = accounts.current_user_id(request)
    remember_image(req.session_id.strip(), raw, user_id=uid)
    return {"ok": True, "bytes": len(raw)}
