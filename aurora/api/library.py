"""The document library: files kept so they can be asked about in any later
conversation."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, UploadFile

from aurora.skills.documents import process_document
from aurora.skills.library import library_add, library_list, library_remove, library_search

router = APIRouter(tags=["library"])


@router.post("/api/library")
def add_document(file: UploadFile) -> Dict[str, Any]:
    """Read, split into passages, embed, and keep."""
    name = file.filename or "document"
    doc = process_document(name, file.file.read())
    if doc.get("kind") == "image":
        raise HTTPException(status_code=400,
                            detail="Images cannot be kept as text. Open the image studio to "
                                   "look at one, or upload a PDF, DOCX or text file here.")
    return library_add(name, doc)


@router.get("/api/library")
def list_documents() -> Dict[str, Any]:
    docs = library_list()
    return {"documents": docs, "count": len(docs),
            "chunks": sum(d.get("chunks") or 0 for d in docs)}


@router.get("/api/library/{doc_id}/search")
def search_document(doc_id: int, q: str = "") -> Dict[str, Any]:
    """The passages a question would pull from one document."""
    return {"passages": library_search(q, doc_id=doc_id)}


@router.delete("/api/library/{doc_id}")
def delete_document(doc_id: int) -> Dict[str, Any]:
    if not library_remove(doc_id):
        raise HTTPException(status_code=404, detail="No document with that id.")
    return {"status": "deleted", "id": doc_id}


@router.delete("/api/library")
def clear_library() -> Dict[str, Any]:
    return {"status": "cleared", "removed": library_remove()}
