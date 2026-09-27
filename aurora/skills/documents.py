"""Ingesting an uploaded file: PDF, Word, text or image, to whatever the
model can actually read."""

from __future__ import annotations

import io
from typing import Any, Dict, List, Tuple
from fastapi import HTTPException

from aurora.config import MAX_DOC_CHARS, MAX_UPLOAD_BYTES


INLINE_IMAGE_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "webp": "image/webp", "gif": "image/gif", "heic": "image/heic",
    "heif": "image/heif", "bmp": "image/bmp",
}
TEXT_TYPES = {
    "txt", "csv", "tsv", "md", "markdown", "json", "yaml", "yml", "xml", "html",
    "py", "js", "ts", "tsx", "jsx", "java", "c", "h", "cpp", "go", "rs", "rb",
    "sh", "sql", "toml", "ini", "log",
}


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
