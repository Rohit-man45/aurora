"""The document library: chunking, retrieval and the context block.

Retrieval-augmented generation over the person's own uploads — searched
BEFORE the web, because "my results" means the file they gave us."""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Tuple
from fastapi import HTTPException

from aurora import db
from aurora.memory import (cached_query_embedding, cosine, embed_texts,
                           lexical_score, normalise, pack_vec, unpack_vec)


# --------------------------------------------------------------------------- #
# Document library
#
# Kept documents: split into passages, embedded, and searched on every
# question, with answers cited back to the file and page.
# --------------------------------------------------------------------------- #

CHUNK_CHARS = 900           # roughly a long paragraph: one idea per chunk
CHUNK_OVERLAP = 140         # so a sentence spanning a boundary is not lost
LIB_TOP_K = 4               # passages injected per question
# Two thresholds. The gate decides if a question is about the documents at
# all (measured: on-topic 0.62-0.64, "what should I cook" 0.48); the floor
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


def library_add(name: str, doc: Dict[str, Any], user_id: Optional[int] = None) -> Dict[str, Any]:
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
    try:
        vectors = list(embed_texts(chunks))
    except Exception:
        vectors = []
    if len(vectors) < len(chunks):
        vectors.extend([None] * (len(chunks) - len(vectors)))
    doc_id = db.documents.add(name[:200], doc.get("kind") or "text", int(doc.get("pages") or 0),
                              len(text), chunks, [pack_vec(v) for v in vectors], user_id=user_id)

    embedded = sum(1 for v in vectors if v)
    return {"id": doc_id, "name": name[:200], "kind": doc.get("kind") or "text",
            "pages": int(doc.get("pages") or 0), "chars": len(text),
            "chunks": len(chunks), "embedded": embedded}


def library_list(user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    return db.documents.list_all(user_id=user_id)


def library_remove(doc_id: Optional[int] = None, user_id: Optional[int] = None) -> int:
    """Delete one document, or all of them. Returns how many were removed."""
    if doc_id is None:
        return db.documents.delete_all(user_id=user_id)
    return db.documents.delete(doc_id, user_id=user_id)


_RAG_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "what", "when", "where",
    "how", "why", "are", "was", "were", "have", "has", "had", "about", "into",
    "your", "does", "did", "can", "could", "should", "would", "will", "tell",
    "give", "show", "find", "please", "says", "said",
})


def _query_terms(query: str) -> Tuple[List[str], set[str], set[str]]:
    raw_q = [w for w in normalise(query).split() if len(w) > 2]
    q_tokens = [w for w in raw_q if w not in _RAG_STOPWORDS] or raw_q
    return q_tokens, set(q_tokens), set(raw_q)


def _lexical_relevance(query: str, text: str,
                       *, terms: Optional[Tuple[List[str], set[str]]] = None) -> float:
    """Query-coverage + symmetric lexical score so multi-hundred-char chunks still match exact terms."""
    if terms is None:
        q_tokens, q_set, _ = _query_terms(query)
    else:
        q_tokens, q_set = terms
    if not q_tokens:
        return lexical_score(query, text)
    t_set = {w for w in normalise(text).split() if len(w) > 2}
    if not t_set:
        return 0.0
    hits = len(q_set & t_set)
    if hits == 0:
        return 0.0
    cov = hits / len(q_tokens)
    sym = hits / math.sqrt(len(q_set) * len(t_set))
    return min(0.95, 0.54 * cov + 0.46 * sym + (0.08 if hits >= 2 else 0.0))


def library_search(question: str, top_k: int = LIB_TOP_K,
                   doc_id: Optional[int] = None, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Hybrid semantic + lexical + filename RAG search across uploaded docs.

    Uses cached query embeddings so memory recall and document retrieval never
    double-embed the same message, combines cosine similarity with exact
    keyword/title matching, and balances passages across matching documents."""
    query = (question or "").strip()
    if not query:
        return []
    rows = db.documents.passages(doc_id, user_id=user_id)
    if not rows:
        return []

    qvec = cached_query_embedding(query, allow_sync=True)
    q_tokens, q_set, raw_q_set = _query_terms(query)
    lex_terms = (q_tokens, q_set)
    title_scores: Dict[int, float] = {}
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for row in rows:
        did = int(row["doc_id"])
        title_lex = title_scores.get(did)
        if title_lex is None:
            t_name = {w for w in normalise(row["name"]).split() if len(w) > 2}
            title_lex = (len(raw_q_set & t_name) / math.sqrt(len(raw_q_set) * len(t_name))) if (raw_q_set and t_name) else 0.0
            title_scores[did] = title_lex
        sem = cosine(qvec, unpack_vec(row["embedding"])) if (qvec and row["embedding"]) else 0.0
        lex = _lexical_relevance(query, row["text"], terms=lex_terms)
        if sem > 0.0:
            base = max(sem, sem * 0.78 + lex * 0.34, lex * 0.90)
            score = base + (min(0.10, title_lex * 0.25) if base >= 0.36 else 0.0)
        else:
            score = lex + min(0.12, title_lex * 0.28)
        scored.append((score, row))
    scored.sort(key=lambda pair: -pair[0])

    if not scored or (scored[0][0] < LIB_GATE and doc_id is None):
        return []

    qualified = [(s, r) for s, r in scored if s >= LIB_FLOOR]
    picked_rows: List[Tuple[float, Dict[str, Any]]] = []
    seen_keys = set()
    per_doc: Dict[int, int] = {}
    max_per_doc = 2 if (doc_id is None and len({r["doc_id"] for _, r in qualified}) > 1) else top_k

    for score, row in qualified:
        if len(picked_rows) >= top_k:
            break
        did = int(row["doc_id"])
        if per_doc.get(did, 0) < max_per_doc:
            picked_rows.append((score, row))
            seen_keys.add((did, int(row["ord"])))
            per_doc[did] = per_doc.get(did, 0) + 1

    # Backfill remaining slots if diverse cap left fewer than top_k relevant chunks
    if len(picked_rows) < top_k:
        for score, row in qualified:
            if len(picked_rows) >= top_k:
                break
            key = (int(row["doc_id"]), int(row["ord"]))
            if key not in seen_keys:
                picked_rows.append((score, row))
                seen_keys.add(key)

    picked: List[Dict[str, Any]] = []
    for score, row in picked_rows:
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
