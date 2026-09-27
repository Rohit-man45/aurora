"""The document library: chunking, retrieval and the context block.

Retrieval-augmented generation over the person's own uploads — searched
BEFORE the web, because "my results" means the file they gave us."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple
from fastapi import HTTPException

from aurora import db
from aurora.memory import cosine, embed_texts, lexical_score, pack_vec, unpack_vec


# --------------------------------------------------------------------------- #
# Document library
#
# A document attached to one turn is read once and then gone, which is not how
# people use documents. You upload a lab report, a lease, a syllabus, a manual
# — and then ask about it for weeks. The library keeps an uploaded file,
# chunks it, embeds the chunks, and retrieves only the passages that bear on
# the current question, cited back to the file and page they came from.
# --------------------------------------------------------------------------- #

CHUNK_CHARS = 900           # roughly a long paragraph: one idea per chunk
CHUNK_OVERLAP = 140         # so a sentence spanning a boundary is not lost
LIB_TOP_K = 4               # passages injected per question
# Two thresholds, not one. Measured against a lab report: on-topic questions
# scored 0.62-0.64 and "what should I cook for dinner" still scored 0.48 —
# so a single low floor injects the report into unrelated turns. The gate
# decides whether the question is about the documents at all; the floor then
# decides how many passages come along.
LIB_GATE = 0.56
LIB_FLOOR = 0.46
LIB_MAX_CHUNKS = 400        # per document, so one huge upload cannot swamp storage


def chunk_text(text: str, size: int = CHUNK_CHARS,
               overlap: int = CHUNK_OVERLAP) -> List[str]:
    """Split on paragraph then sentence boundaries, never mid-word.

    Fixed-width slicing cuts sentences in half and the retrieved passage then
    reads as nonsense, so boundaries are preferred wherever one is close to
    the target size."""
    body = re.sub(r"[ \t]+", " ", (text or "").strip())
    if not body:
        return []
    out: List[str] = []
    i = 0
    n = len(body)
    while i < n and len(out) < LIB_MAX_CHUNKS:
        end = min(n, i + size)
        if end < n:
            window = body[i:end]
            cut = max(window.rfind("\n\n"), window.rfind(". "), window.rfind("? "),
                      window.rfind("! "), window.rfind("\n"))
            if cut > size * 0.45:
                end = i + cut + 1
            else:
                sp = window.rfind(" ")
                if sp > size * 0.6:
                    end = i + sp
        piece = body[i:end].strip()
        if piece:
            out.append(piece)
        if end >= n:
            break
        i = max(end - overlap, i + 1)
    return out


def library_add(name: str, doc: Dict[str, Any]) -> Dict[str, Any]:
    """Store a processed document and embed its chunks."""
    text = (doc.get("text") or "").strip()
    if not text:
        raise HTTPException(
            status_code=400,
            detail=f"'{name}' has no readable text to keep. Images can be asked "
                   "about directly, but only text can go in the library.")
    chunks = chunk_text(text)
    if not chunks:
        raise HTTPException(status_code=400, detail=f"'{name}' produced no passages.")

    # Embedding is the slow part. A failure is tolerated: the passages are
    # still stored, and still searchable by their words.
    vectors = embed_texts(chunks)
    doc_id = db.documents.add(name[:200], doc.get("kind") or "text", int(doc.get("pages") or 0),
                              len(text), chunks, [pack_vec(v) for v in vectors])

    embedded = sum(1 for v in vectors if v)
    return {"id": doc_id, "name": name[:200], "kind": doc.get("kind") or "text",
            "pages": int(doc.get("pages") or 0), "chars": len(text),
            "chunks": len(chunks), "embedded": embedded}


def library_list() -> List[Dict[str, Any]]:
    return db.documents.list_all()


def library_remove(doc_id: Optional[int] = None) -> int:
    """Delete one document, or all of them. Returns how many were removed."""
    if doc_id is None:
        return db.documents.delete_all()
    return db.documents.delete(doc_id)


def library_search(question: str, top_k: int = LIB_TOP_K,
                   doc_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """The passages that actually bear on this question.

    Semantic first, with a lexical fallback for the case the embedding model is
    unavailable or the wording is too literal for cosine to separate."""
    query = (question or "").strip()
    if not query:
        return []
    rows = db.documents.passages(doc_id)
    if not rows:
        return []

    qvec = (embed_texts([query]) or [None])[0]
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for row in rows:
        if qvec:
            score = cosine(qvec, unpack_vec(row["embedding"]))
        else:
            score = lexical_score(query, row["text"])
        scored.append((score, row))
    scored.sort(key=lambda pair: -pair[0])

    # Is this question about the documents at all? If the best passage is only
    # loosely related, inject nothing — a stray lab report in an unrelated turn
    # is worse than no retrieval.
    if not scored or (scored[0][0] < LIB_GATE and doc_id is None):
        return []

    picked: List[Dict[str, Any]] = []
    for score, row in scored:
        if score < LIB_FLOOR:
            break
        if len(picked) >= top_k:
            break
        total = row["chunks"] or 1
        where = f"part {row['ord'] + 1} of {total}"
        picked.append({
            "title": f"{row['name']} — {where}",
            "url": f"doc://{row['doc_id']}#{row['ord']}",
            "snippet": row["text"],
            "via": "library",
            "score": round(float(score), 3),
            "doc_id": row["doc_id"], "doc_name": row["name"], "ord": row["ord"],
        })
    return picked


def ordered_sources(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The one canonical order: documents first, then the web. Both the prompt
    numbering and the citation chips read from this, so chip [2] is always the
    same source the model called [2]."""
    return ([x for x in (sources or []) if x.get("via") == "library"]
            + [x for x in (sources or []) if x.get("via") != "library"])


def library_block(passages: List[Dict[str, Any]], start: int = 1) -> str:
    """Grounding text for retrieved passages, numbered so they can be cited."""
    if not passages:
        return ""
    parts = [
        "FROM THE USER'S OWN DOCUMENTS. These passages were retrieved from "
        "files this person uploaded, because they look relevant to what was "
        "just asked. Answer from them where they apply, and say which file "
        "the answer came from in WORDS — 'your lab report says', 'the lease "
        "says in section four' — never with bracket numbers like [1], because "
        "every word here is spoken aloud and '[1]' is read as 'one'. "
        "These are extracts, not whole files: if the answer is plainly in a "
        "part you were not given, say which document seems to hold it rather "
        "than guessing. Never contradict a document to agree with your own "
        "memory — if they conflict, the document is what this person actually "
        "has, and you say so.",
    ]
    for i, p in enumerate(passages, start):
        parts.append(f"[{i}] {p['title']}\n{p['snippet'].strip()}")
    return "\n\n".join(parts)
