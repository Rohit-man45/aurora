"""The document library: each uploaded document, split into passages with
an embedding each, so a question can be answered from the right passage."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from aurora.db.core import owner_clause, rows, transaction


def add(name: str, kind: str, pages: int, chars: int,
        passages: List[str], embeddings: List[Optional[bytes]],
        user_id: Optional[int] = None) -> int:
    """Store a document and its passages together. Returns the document id."""
    with transaction() as conn:
        doc_id = conn.execute(
            "INSERT INTO documents (name, kind, pages, chars, chunks, user_id) VALUES (?, ?, ?, ?, ?, ?)",
            (name, kind, pages, chars, len(passages), user_id)).lastrowid
        conn.executemany(
            "INSERT INTO doc_chunks (doc_id, ord, text, chars, embedding) VALUES (?, ?, ?, ?, ?)",
            [(doc_id, i, text, len(text), vec)
             for i, (text, vec) in enumerate(zip(passages, embeddings))])
    return doc_id


def list_all(user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Every document for `user_id`, newest first, with how many passages are embedded."""
    own, op = owner_clause(user_id, "d")
    return rows("SELECT d.id, d.name, d.kind, d.pages, d.chars, d.chunks, d.created_at, "
                "(SELECT COUNT(*) FROM doc_chunks c WHERE c.doc_id = d.id "
                " AND c.embedding IS NOT NULL) AS embedded "
                f"FROM documents d WHERE {own} ORDER BY d.id DESC", op)


def passages(doc_id: Optional[int] = None, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Every passage (of one document, or of all owned by `user_id`)."""
    own, op = owner_clause(user_id, "d")
    sql = ("SELECT c.id, c.doc_id, c.ord, c.text, c.embedding, d.name, d.kind, d.chunks "
           f"FROM doc_chunks c JOIN documents d ON d.id = c.doc_id WHERE {own}")
    if doc_id is None:
        return rows(sql, op)
    return rows(sql + " AND c.doc_id = ?", (*op, doc_id))


def delete(doc_id: int, user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    with transaction() as conn:
        removed = conn.execute(f"DELETE FROM documents WHERE id = ? AND {own}", (doc_id, *op)).rowcount
        if removed:
            conn.execute("DELETE FROM doc_chunks WHERE doc_id = ?", (doc_id,))
    return removed


def delete_all(user_id: Optional[int] = None) -> int:
    own, op = owner_clause(user_id)
    with transaction() as conn:
        ids = [r["id"] for r in conn.execute(f"SELECT id FROM documents WHERE {own}", op).fetchall()]
        removed = conn.execute(f"DELETE FROM documents WHERE {own}", op).rowcount
        if ids:
            marks = ", ".join("?" for _ in ids)
            conn.execute(f"DELETE FROM doc_chunks WHERE doc_id IN ({marks})", ids)
    return removed
