"""The document library: files kept so they can be asked about in any later
conversation."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request, UploadFile

from aurora import accounts
from aurora.schemas import ClearedResponse, ItemStatusResponse
from aurora.skills.documents import process_document, read_upload_bytes
from aurora.skills.library import library_add, library_list, library_remove, library_search

router = APIRouter(tags=["library"])


@router.post("/api/library")
def add_document(file: UploadFile, request: Request) -> Dict[str, Any]:
    """Read, split into passages, embed, and keep."""
    uid = accounts.current_user_id(request)
    name = file.filename or "document"
    doc = process_document(name, read_upload_bytes(file, name))
    if doc.get("kind") == "image":
        raise HTTPException(status_code=400,
                            detail="Images cannot be kept as text. Open the image studio to "
                                   "look at one, or upload a PDF, DOCX or text file here.")
    return library_add(name, doc, user_id=uid)


@router.get("/api/library")
def list_documents(request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    docs = library_list(user_id=uid)
    return {"documents": docs, "count": len(docs),
            "chunks": sum(d.get("chunks") or 0 for d in docs)}


@router.get("/api/library/{doc_id}/search")
def search_document(doc_id: int, request: Request, q: str = "") -> Dict[str, Any]:
    """The passages a question would pull from one document."""
    uid = accounts.current_user_id(request)
    return {"passages": library_search(q, doc_id=doc_id, user_id=uid)}


@router.delete("/api/library/{doc_id}", response_model=ItemStatusResponse)
def delete_document(doc_id: int, request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    if not library_remove(doc_id, user_id=uid):
        raise HTTPException(status_code=404, detail="No document with that id.")
    return {"status": "deleted", "id": doc_id}


@router.delete("/api/library", response_model=ClearedResponse)
def clear_library(request: Request) -> Dict[str, Any]:
    uid = accounts.current_user_id(request)
    return {"status": "cleared", "removed": library_remove(user_id=uid)}
