"""The document library: each uploaded document, split into passages with
an embedding each, so a question can be answered from the right passage."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora.db.core import rows, transaction


def add(name: str, kind: str, pages: int, chars: int,
        passages: List[str], embeddings: List[Optional[bytes]]) -> int:
    """Store a document and its passages together. Returns the document id."""
    with transaction() as conn:
        doc_id = conn.execute(
            "INSERT INTO documents (name, kind, pages, chars, chunks) VALUES (?, ?, ?, ?, ?)",
            (name, kind, pages, chars, len(passages))).lastrowid
        conn.executemany(
            "INSERT INTO doc_chunks (doc_id, ord, text, chars, embedding) VALUES (?, ?, ?, ?, ?)",
            [(doc_id, i, text, len(text), vec)
             for i, (text, vec) in enumerate(zip(passages, embeddings))])
    return doc_id


def list_all() -> List[Dict[str, Any]]:
    """Every document, newest first, with how many passages are embedded."""
    return rows("SELECT d.id, d.name, d.kind, d.pages, d.chars, d.chunks, d.created_at, "
                "(SELECT COUNT(*) FROM doc_chunks c WHERE c.doc_id = d.id "
                " AND c.embedding IS NOT NULL) AS embedded "
                "FROM documents d ORDER BY d.id DESC")


def passages(doc_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Every passage (of one document, or of all), with its document's name."""
    sql = ("SELECT c.id, c.doc_id, c.ord, c.text, c.embedding, d.name, d.kind, d.chunks "
           "FROM doc_chunks c JOIN documents d ON d.id = c.doc_id")
    if doc_id is None:
        return rows(sql)
    return rows(sql + " WHERE c.doc_id = ?", (doc_id,))


def delete(doc_id: int) -> int:
    with transaction() as conn:
        removed = conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,)).rowcount
        conn.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (doc_id,))
    return removed


def delete_all() -> int:
    with transaction() as conn:
        removed = conn.execute("DELETE FROM documents").rowcount
        conn.execute("DELETE FROM doc_chunks")
    return removed
