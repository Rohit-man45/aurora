"""Endpoints that drive one skill directly — vision, viewer, library,
reminders, standing advice."""

from __future__ import annotations

import time
from typing import Any, Dict
from fastapi import APIRouter, HTTPException, Request, Response

from aurora.config import DEFAULT_MODEL
from aurora.db import _conn, _db_lock
from aurora.experts import DEFAULT_EXPERT
from aurora.llm import _types, bump_quota, friendly_error, run_model
from aurora.skills.documents import process_document
from aurora.skills.handover import handover_note
from aurora.skills.library import library_add, library_list, library_remove, library_search
from aurora.skills.media import embed_check, view_payload, youtube_search
from aurora.skills.reminders import (
    reminder_add,
    reminder_done,
    reminder_list,
    reminders_due,
    say_when,
)
from aurora.skills.standing import STANDING_OPEN, standing_all, standing_close
from aurora.skills.vision import (
    DESCRIBE_PROMPT,
    READ_PROMPT,
    VISION_MODES,
    _img_bytes,
    _img_open,
    annotate_box,
    decode_image,
    detect_objects,
    locate_in_image,
    vision_models,
)
from aurora.voice import spoken_text

router = APIRouter()


@router.post("/api/vision")
async def vision(request: Request) -> Dict[str, Any]:
    """Deliberate image work, separate from a conversational camera glance.

    mode 'locate' also returns a normalised box so the client can highlight the
    find; 'describe' and 'read' return prose."""
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        mode = str(form.get("mode") or "describe").lower()
        target = str(form.get("target") or "")
        upload = form.get("file")
        raw = await upload.read() if upload is not None and hasattr(upload, "read") else b""
        want_marked = str(form.get("annotate") or "1").lower() not in ("0", "false", "no")
    else:
        body = await request.json()
        mode = str(body.get("mode") or "describe").lower()
        target = str(body.get("target") or "")
        raw = decode_image(str(body.get("image_base64") or ""))
        want_marked = body.get("annotate", True) is not False

    if not raw:
        raise HTTPException(status_code=400, detail="Provide an image.")
    if mode not in VISION_MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of {VISION_MODES}")

    started = time.perf_counter()

    if mode == "locate":
        if not target.strip():
            raise HTTPException(status_code=400, detail="locate needs a target to find.")
        result = locate_in_image(raw, target.strip())
        out: Dict[str, Any] = {
            "mode": "locate", "target": target.strip(),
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
            out["say"] = (f"Found it — {out['where']}." if out["where"]
                          else "Found it.")
            if want_marked and out["box"]:
                out["marked"] = annotate_box(raw, out["box"], target.strip()[:40])
        else:
            out["say"] = (result.get("what")
                          or f"I could not find {target.strip()} in this image.")
        out["latency_ms"] = int((time.perf_counter() - started) * 1000)
        bump_quota(out.get("model") or DEFAULT_MODEL, 0)
        return out

    if mode == "detect":
        found = detect_objects(raw)
        names = [f"{o['label']}{'' if o.get('count') in (None, 1) else f' x{o["count"]}'}"
                 for o in found["objects"][:8]]
        found["mode"] = "detect"
        found["say"] = ("I can see " + ", ".join(names) + "."
                        if names else "I could not make out anything definite in that image.")
        found["latency_ms"] = int((time.perf_counter() - started) * 1000)
        bump_quota(found.get("model") or DEFAULT_MODEL, 0)
        return found

    prompt = READ_PROMPT if mode == "read" else DESCRIBE_PROMPT
    if mode == "analyze" and target.strip():
        prompt = (DESCRIBE_PROMPT + " Then answer this specifically, using only "
                  f"what is visible: {target.strip()}")
    types = _types()
    contents = [types.Content(role="user", parts=[
        types.Part.from_text(text=prompt),
        types.Part.from_bytes(data=_img_bytes(_img_open(raw)), mime_type="image/jpeg"),
    ])]
    text, usage, used = "", {}, None
    last = None
    for ref in vision_models():
        try:
            text, usage = run_model(ref, contents, temperature=0.2)
            used = ref
            break
        except Exception as exc:
            last = friendly_error(exc, ref)
            continue
    if not text:
        raise HTTPException(status_code=502,
                            detail=last or "No vision model could read that image.")
    bump_quota(used or DEFAULT_MODEL, (usage or {}).get("total_tokens", 0))
    return {"mode": mode, "text": spoken_text(text), "say": spoken_text(text),
            "model": used, "latency_ms": int((time.perf_counter() - started) * 1000)}


@router.get("/api/view/youtube")
def view_youtube(q: str = "") -> Dict[str, Any]:
    """Next results for the panel's 'more videos' list. Keyless."""
    return {"query": q, "results": youtube_search(q, limit=8)}


@router.get("/api/view/check")
def view_check(url: str = "") -> Dict[str, Any]:
    return embed_check(url)


@router.get("/api/view/music")
def view_music(q: str = "") -> Dict[str, Any]:
    """A song chosen from the player's own lists: the same payload the
    spoken "play X" produces, so the card simply re-renders."""
    q = (q or "").strip()
    if not q:
        return {"kind": "music", "ok": False, "say": "Which song?"}
    return view_payload({"kind": "music", "query": q})


@router.get("/api/standing")
def standing_index(limit: int = 60) -> Dict[str, Any]:
    """The ledger: what Aurora has committed you to, and what it has withdrawn."""
    items = standing_all(limit)
    return {"items": items, "count": len(items),
            "open": sum(1 for i in items if i["status"] == STANDING_OPEN)}


@router.post("/api/standing/{item_id}/close")
def standing_dismiss(item_id: int) -> Dict[str, Any]:
    standing_close(item_id, "completed", "Marked done by you.")
    return {"status": "completed", "id": item_id}


@router.delete("/api/standing")
def standing_clear() -> Dict[str, Any]:
    with _db_lock:
        n = _conn.execute("DELETE FROM standing_advice").rowcount
        _conn.commit()
    return {"status": "cleared", "removed": int(n)}


@router.post("/api/summary")
async def summary(request: Request) -> Dict[str, Any]:
    """A handover note for the session, written for a professional to read."""
    body = await request.json()
    sid = str(body.get("session_id") or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="session_id is required.")
    return handover_note(sid, body.get("expert"))


@router.get("/api/reminders")
def reminders_index(include_done: bool = False) -> Dict[str, Any]:
    items = reminder_list(include_done=include_done)
    due = reminders_due()
    for item in items:
        item["when"] = say_when(item["due_at"])
    return {"reminders": items, "due": [d["id"] for d in due],
            "due_count": len(due)}


@router.post("/api/reminders")
async def reminders_create(request: Request) -> Dict[str, Any]:
    body = await request.json()
    subject = str(body.get("subject") or "").strip()
    due_at = str(body.get("due_at") or "").strip()
    if not subject or not due_at:
        raise HTTPException(status_code=400, detail="subject and due_at are required.")
    out = reminder_add(subject, due_at, str(body.get("expert") or DEFAULT_EXPERT),
                       str(body.get("session_id") or ""))
    out["when"] = say_when(out["due_at"])
    return out


@router.post("/api/reminders/{rid}/done")
def reminders_complete(rid: int) -> Dict[str, Any]:
    if not reminder_done(rid):
        raise HTTPException(status_code=404, detail="No open reminder with that id.")
    return {"status": "done", "id": rid}


@router.delete("/api/reminders")
def reminders_clear() -> Dict[str, Any]:
    return {"status": "cleared", "closed": reminder_done()}


@router.post("/api/library")
async def library_upload(request: Request) -> Dict[str, Any]:
    """Keep a document so it can be asked about in any later session."""
    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(status_code=400, detail="Attach a file to keep.")
    name = getattr(upload, "filename", None) or "document"
    doc = process_document(name, await upload.read())
    if doc.get("kind") == "image":
        raise HTTPException(
            status_code=400,
            detail="Images cannot be kept as text. Open the image studio to "
                   "look at one, or upload a PDF, DOCX or text file here.")
    return library_add(name, doc)


@router.get("/api/library")
def library_index() -> Dict[str, Any]:
    docs = library_list()
    return {"documents": docs, "count": len(docs),
            "chunks": sum(d.get("chunks") or 0 for d in docs)}


@router.get("/api/library/{doc_id}/search")
def library_query(doc_id: int, q: str = "") -> Dict[str, Any]:
    """Retrieval against one document, for checking what it would surface."""
    return {"passages": library_search(q, doc_id=doc_id)}


@router.delete("/api/library")
def library_clear() -> Dict[str, Any]:
    return {"status": "cleared", "removed": library_remove()}


@router.delete("/api/library/{doc_id}")
def library_delete(doc_id: int) -> Dict[str, Any]:
    removed = library_remove(doc_id)
    if not removed:
        raise HTTPException(status_code=404, detail="No document with that id.")
    return {"status": "deleted", "id": doc_id}


@router.get("/api/skills")
def skills_catalog() -> Dict[str, Any]:
    """What this agent can do, read from the registry the agent itself uses.

    Deliberately one source: if a skill is added to aurora/skills/__init__.py
    it appears here, and if it is not registered it does not silently exist."""
    from aurora.planner import MAX_STEPS, planner_models
    from aurora.skills import catalog
    from aurora.tools import TOOLS
    items = catalog()
    return {
        "skills": items,
        "counts": {k: sum(1 for i in items if i["kind"] == k)
                   for k in ("deterministic", "retrieval", "generative")},
        # What the planning model is actually offered, and what bounds it.
        "tools": [{"name": t.name, "description": t.description,
                   "parameters": sorted(t.parameters.get("properties", {})),
                   "produces": t.produces} for t in TOOLS.values()],
        "planner": {"models": planner_models(), "max_steps": MAX_STEPS},
    }


@router.get("/api/files/{file_id}")
def made_file(file_id: str, download: int = 1) -> Response:
    """Serve something an agent made: a PDF, a meme, a GIF.

    Files live in a bounded temp store that sweeps itself — an artefact of a
    conversation, not a filing cabinet. The id is random and unguessable, and
    nothing here reads a path from the request."""
    from fastapi.responses import FileResponse
    from aurora.skills.authoring import fetch
    meta = fetch(file_id)
    if not meta:
        raise HTTPException(status_code=404, detail="That file has expired or never existed.")
    types = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg",
             "gif": "image/gif", "md": "text/markdown", "txt": "text/plain",
             "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    return FileResponse(
        meta["path"], media_type=types.get(meta["kind"], "application/octet-stream"),
        filename=meta["name"] if download else None,
        headers={"Cache-Control": "no-store"})


@router.get("/api/files")
def made_index() -> Dict[str, Any]:
    """Everything made in this run, newest first."""
    from aurora.skills.authoring import made_files
    return {"files": made_files()}


@router.post("/api/media/gif")
async def media_gif(request: Request) -> Dict[str, Any]:
    """Frames in, animated GIF out.

    The model cannot hand over a burst of camera frames, so this is the one
    media capability the page drives directly rather than a tool."""
    body = await request.json()
    frames = body.get("frames") or []
    if len(frames) < 2:
        raise HTTPException(status_code=400, detail="A GIF needs at least two frames.")
    from aurora.skills.imaging import make_gif
    raw = [decode_image(str(f)) for f in frames[:40]]
    made = make_gif(raw, ms_per_frame=int(body.get("ms") or 220))
    if made.get("error"):
        raise HTTPException(status_code=400, detail=made["error"])
    return made


@router.post("/api/media/remember")
async def media_remember(request: Request) -> Dict[str, Any]:
    """The page tells the server which picture the conversation is about, so
    'make a meme of this' has something to act on."""
    body = await request.json()
    session_id = str(body.get("session_id") or "").strip()
    raw = decode_image(str(body.get("image_base64") or ""))
    from aurora.skills.imaging import remember_image
    remember_image(session_id, raw)
    return {"ok": True, "bytes": len(raw)}
