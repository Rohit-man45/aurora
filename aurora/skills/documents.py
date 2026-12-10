"""Ingesting an uploaded file: PDF, Word, text or image, to whatever the
model can actually read."""

from __future__ import annotations

from collections import OrderedDict
import io
import threading
from typing import Any, Dict, List, Optional, Tuple
from fastapi import HTTPException, UploadFile

from aurora.config import MAX_DOC_CHARS, MAX_UPLOAD_BYTES
from aurora.security import session_scope_key


INLINE_IMAGE_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "webp": "image/webp", "gif": "image/gif", "heic": "image/heic",
    "heif": "image/heif", "bmp": "image/bmp",
}
TEXT_TYPES = {
    "txt", "csv", "tsv", "md", "markdown", "json", "yaml", "yml", "xml", "html",
    "css", "scss", "less", "vue", "svelte", "ipynb", "graphql", "proto", "tf",
    "py", "js", "ts", "tsx", "jsx", "java", "c", "h", "cpp", "go", "rs", "rb",
    "sh", "sql", "toml", "ini", "log",
}

_SESSION_DOCS_MAX_SESSIONS = 64
_SESSION_DOCS_PER_SESSION = 4
_session_docs: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()
_session_docs_lock = threading.Lock()


def remember_session_doc(
    session_id: str,
    name: str,
    doc: Dict[str, Any],
    user_id: Optional[int] = None,
) -> None:
    """Keep extracted text chunks of uploaded chat documents in this session so
    follow-up questions ("are you sure?", "what about section X?") stay grounded."""
    sid = session_scope_key(session_id, user_id)
    text = ((doc or {}).get("text") or "").strip()
    if not sid or not text:
        return
    from aurora.skills.library import chunk_text

    chunks = chunk_text(text[:MAX_DOC_CHARS])
    if not chunks:
        return
    clean_name = (name or "document").strip()[:200]
    entry = {
        "name": clean_name,
        "kind": str(doc.get("kind") or "text"),
        "chunks": chunks,
    }
    with _session_docs_lock:
        docs = [d for d in _session_docs.get(sid, []) if d["name"] != clean_name]
        docs.append(entry)
        if len(docs) > _SESSION_DOCS_PER_SESSION:
            docs = docs[-_SESSION_DOCS_PER_SESSION:]
        _session_docs[sid] = docs
        _session_docs.move_to_end(sid)
        while len(_session_docs) > _SESSION_DOCS_MAX_SESSIONS:
            _session_docs.popitem(last=False)


def search_session_docs(
    session_id: str,
    query: str = "",
    top_k: int = 4,
    *,
    allow_overview: bool = False,
    user_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Retrieve relevant (or leading overview) chunks from files uploaded earlier in this chat."""
    sid = session_scope_key(session_id, user_id)
    if not sid:
        return []
    with _session_docs_lock:
        docs = list(_session_docs.get(sid) or [])
    if not docs:
        return []
    from aurora.skills.library import _lexical_relevance, _query_terms

    q = (query or "").strip()
    q_tokens, q_set, _ = _query_terms(q)
    lex_terms = (q_tokens, q_set)
    scored: List[Tuple[float, Dict[str, Any], int, str]] = []
    for entry in docs:
        chunks = entry["chunks"]
        for ord_idx, chunk in enumerate(chunks):
            sc = _lexical_relevance(q, chunk, terms=lex_terms) if q_tokens else 0.0
            scored.append((sc, entry, ord_idx, chunk))
    scored.sort(key=lambda item: -item[0])

    # Keep strong lexical hits; only inject leading overview chunks when the user's
    # prompt clearly follows up on or references the uploaded file.
    top_score = scored[0][0] if scored else 0.0
    picked: List[Tuple[float, Dict[str, Any], int, str]] = []
    if top_score >= 0.28:
        picked = [it for it in scored if it[0] >= 0.28][:top_k]
    elif allow_overview:
        latest = docs[-1]
        picked = [(0.5, latest, idx, chunk) for idx, chunk in enumerate(latest["chunks"][:top_k])]
    if not picked:
        return []

    out: List[Dict[str, Any]] = []
    for sc, entry, idx, chunk in picked:
        total = len(entry["chunks"]) or 1
        out.append({
            "title": f"{entry['name']} (this chat — part {idx + 1} of {total})",
            "url": f"doc://session/{entry['name']}#{idx}",
            "snippet": chunk,
            "via": "library",
            "score": round(float(sc), 3),
            "doc_name": entry["name"],
            "ord": idx,
        })
    return out


# --------------------------------------------------------------------------- #
# Document ingestion
# --------------------------------------------------------------------------- #

def extract_pdf_text(data: bytes) -> Tuple[str, int]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = len(reader.pages)
    chunks: List[str] = []
    for page in reader.pages:
        try:
            chunks.append(page.extract_text() or "")
        except Exception:
            chunks.append("")
        if sum(len(c) for c in chunks) > MAX_DOC_CHARS:
            break
    return "\n".join(chunks).strip(), pages


def extract_docx_text(data: bytes) -> str:
    import docx

    document = docx.Document(io.BytesIO(data))
    chunks = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                chunks.append(" | ".join(cells))
    return "\n".join(chunks).strip()


def process_document(filename: str, data: bytes) -> Dict[str, Any]:
    """Return a descriptor telling the caller how to feed this file to Gemini."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"'{filename}' is larger than {MAX_UPLOAD_BYTES // (1024*1024)}MB.",
        )
    if not data:
        raise HTTPException(status_code=400, detail=f"'{filename}' is empty.")

    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()

    if ext == "pdf":
        text, pages = extract_pdf_text(data)
        return {
            "kind": "pdf", "mime": "application/pdf", "inline": data,
            "text": text, "pages": pages, "chars": len(text),
            "summary": f"{pages} page{'s' if pages != 1 else ''}",
        }

    if ext in INLINE_IMAGE_TYPES:
        return {
            "kind": "image", "mime": INLINE_IMAGE_TYPES[ext], "inline": data,
            "text": "", "pages": 0, "chars": 0,
            "summary": f"{len(data) // 1024} KB image",
        }

    if ext == "docx":
        text = extract_docx_text(data)
        if not text:
            raise HTTPException(status_code=400, detail=f"No readable text in '{filename}'.")
        return {
            "kind": "docx", "mime": None, "inline": None,
            "text": text[:MAX_DOC_CHARS], "pages": 0, "chars": len(text),
            "summary": f"{len(text):,} characters",
        }

    if ext in TEXT_TYPES or not ext:
        text = data.decode("utf-8", errors="replace").strip()
        if not text:
            raise HTTPException(status_code=400, detail=f"No readable text in '{filename}'.")
        return {
            "kind": "text", "mime": None, "inline": None,
            "text": text[:MAX_DOC_CHARS], "pages": 0, "chars": len(text),
            "summary": f"{len(text):,} characters",
        }

    raise HTTPException(
        status_code=415,
        detail=f"'{filename}' is not a supported type. Use PDF, DOCX, an image, or text.",
    )


def read_upload_bytes(upload: UploadFile, filename: str = "document") -> bytes:
    """Read up to MAX_UPLOAD_BYTES + 1 bytes so oversized uploads reject early with 413."""
    data = upload.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"'{filename}' is larger than {MAX_UPLOAD_BYTES // (1024*1024)}MB.",
        )
    return data
