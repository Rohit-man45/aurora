"""Semantic memory: what Aurora knows about this person, and how it decides
what is relevant to the message in front of it.

Embeddings with a cosine gate, a lexical fallback when embeddings are
unavailable, reconciliation so a new fact supersedes an old one rather than
piling up beside it, and decay so stale notes fade."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Tuple

from aurora.db import _conn, _db_lock
from aurora.experts import EXPERTS
from aurora.learning import (
    ACTIVE_RULE_LIMIT,
    CONSOLIDATE_AFTER,
    _norm,
    consume_signals,
    fetch_rules,
    open_signals,
    replace_rules,
)
from aurora.llm import (
    _types,
    candidate_models,
    friendly_error,
    generate_json,
    get_client,
    is_retryable,
    response_text,
)
from aurora.router import expert_or_default


# --------------------------------------------------------------------------- #
# Semantic memory
# --------------------------------------------------------------------------- #
#
# Two kinds of learning sit side by side:
#   * agent_rules  — HOW to behave  (style, format, tone)
#   * memories     — WHAT is true about this person (facts, preferences)
#
# Memories carry embeddings so duplicates and contradictions are detected by
# meaning rather than string matching, and so retrieval can pull only what is
# relevant to the message at hand instead of pasting the whole book into every
# prompt. Embedding runs on a different quota from generation, so this costs
# nothing against the daily request budget.

EMBED_MODELS = ("gemini-embedding-001", "gemini-embedding-2", "text-embedding-004")
EMBED_DIM_TARGET = 768          # smaller vectors: less to store, faster to score
# Measured on this embedding model: contradictions score HIGHER than
# paraphrases ("prefers metric"/"prefers imperial" = 0.924, but
# "prefers metric"/"uses kg and cm" = 0.722). Cosine measures topical
# relatedness, not entailment, so it cannot decide same-vs-opposite. It is used
# only to retrieve candidates; a model adjudicates the relationship, batched in
# the background so it costs one call for many pairs rather than one per write.
MEM_RELATED = 0.66              # above this two memories are about the same thing
MEM_UNRELATED = 0.60            # below this they are certainly independent
MEM_INJECT = 6                  # how many memories may enter one prompt
# A memory has to actually bear on the message. Without a floor, ranking
# top-k always returns six facts however irrelevant they are: a sore-throat
# consultation pulled in a lipid panel, a TSH result and an HbA1c, and the
# model duly folded thyroid replacement into the plan.
# Measured, not guessed. Gemini embeddings compress this corpus into a narrow
# band: a cholesterol question scores 0.68-0.70 against the cholesterol facts,
# while an unrelated fever question still scores 0.53-0.55 against them. 0.60
# is where the two populations actually separate.
MEM_RELEVANT = 0.60
MEM_KEEP_ALL_BELOW = 4         # a store this small is cheaper to inject whole
MEM_FLOOR = 0.20

_embed_model: Optional[str] = None
_query_vec_cache: Dict[str, List[float]] = {}


def embed_texts(texts: List[str]) -> List[Optional[List[float]]]:
    """Embed a batch, tolerating an unavailable embedding model."""
    global _embed_model
    if not texts:
        return []
    try:
        client = get_client()
    except Exception:
        return [None] * len(texts)
    types = _types()
    order = ([_embed_model] if _embed_model else []) + [m for m in EMBED_MODELS
                                                        if m != _embed_model]
    for model in order:
        try:
            cfg = types.EmbedContentConfig(output_dimensionality=EMBED_DIM_TARGET)
            resp = client.models.embed_content(model=model, contents=texts, config=cfg)
            _embed_model = model
            return [list(e.values) for e in resp.embeddings]
        except Exception:
            continue
    return [None] * len(texts)


def pack_vec(v: Optional[List[float]]) -> Optional[bytes]:
    if not v:
        return None
    import struct
    return struct.pack(f"<{len(v)}f", *v)


def unpack_vec(b: Optional[bytes]) -> Optional[List[float]]:
    if not b:
        return None
    import struct
    n = len(b) // 4
    return list(struct.unpack(f"<{n}f", b))


def cosine(a: Optional[List[float]], b: Optional[List[float]]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y; na += x * x; nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / math.sqrt(na * nb)


def lexical_score(query: str, text: str) -> float:
    """Instant fallback when no vector is available, so retrieval never blocks
    a reply on a network round trip."""
    q = set(w for w in _norm(query).split() if len(w) > 2)
    t = set(w for w in _norm(text).split() if len(w) > 2)
    if not q or not t:
        return 0.0
    return len(q & t) / math.sqrt(len(q) * len(t))


def neighbours(expert: str, vec: Optional[List[float]], text: str,
               limit: int = 4) -> List[Tuple[float, sqlite3.Row]]:
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, text, embedding, confidence FROM memories "
            "WHERE expert = ? AND superseded_by IS NULL", (expert,)).fetchall()
    scored = []
    for r in rows:
        sim = cosine(vec, unpack_vec(r["embedding"])) if vec else \
              lexical_score(text, r["text"])
        if sim >= MEM_RELATED:
            scored.append((sim, r))
    scored.sort(key=lambda t: -t[0])
    return scored[:limit]


def remember(expert: str, kind: str, text: str, source: str = "auto") -> Optional[int]:
    """Store a memory. Exact repeats are folded in immediately; anything merely
    related is flagged for adjudication rather than guessed at."""
    text = (text or "").strip()
    if len(text) < 4:
        return None
    vec = embed_texts([text])[0]
    near = neighbours(expert, vec, text)

    # Only a literal repeat can be resolved without judgement.
    for sim, r in near:
        if _norm(r["text"]) == _norm(text):
            with _db_lock:
                _conn.execute(
                    "UPDATE memories SET confidence = MIN(1.0, confidence + 0.08), "
                    "reinforced = reinforced + 1, last_used = CURRENT_TIMESTAMP "
                    "WHERE id = ?", (r["id"],))
                _conn.commit()
            return int(r["id"])

    with _db_lock:
        cur = _conn.execute(
            "INSERT INTO memories (expert, kind, text, embedding, confidence, source, "
            "needs_review) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (expert, kind, text, pack_vec(vec), 0.62, source, 1 if near else 0))
        _conn.commit()
        new_id = int(cur.lastrowid)
    if near:
        threading.Thread(target=lambda: reconcile_memories(expert), daemon=True).start()
    return new_id


RECONCILE_PROMPT = """For each pair below decide the relationship between the NEW
statement and the EXISTING one about the same person.

{pairs}

For each pair id answer exactly one of:
  "same"        - they assert the same thing; the new one adds nothing
  "contradicts" - they cannot both be true now; the new one is current
  "distinct"    - both can be true at once

Return only JSON: {{"verdicts": [{{"pair": 1, "verdict": "same|contradicts|distinct"}}]}}"""


def reconcile_memories(expert: str) -> Dict[str, Any]:
    """Adjudicate flagged memories against their nearest neighbours.

    Embeddings retrieve the candidates; a model decides same / contradicts /
    distinct, because cosine similarity provably cannot make that call."""
    with _db_lock:
        pend = _conn.execute(
            "SELECT id, text, embedding FROM memories "
            "WHERE expert = ? AND needs_review = 1 AND superseded_by IS NULL "
            "ORDER BY id ASC LIMIT 8", (expert,)).fetchall()
    if not pend:
        return {"status": "nothing_pending"}

    pairs, meta = [], []
    for m in pend:
        for sim, other in neighbours(expert, unpack_vec(m["embedding"]), m["text"]):
            if other["id"] == m["id"]:
                continue
            meta.append((m["id"], other["id"]))
            pairs.append(f'{len(pairs)+1}. NEW: "{m["text"]}"  EXISTING: "{other["text"]}"')
            break

    if not pairs:
        with _db_lock:
            _conn.execute("UPDATE memories SET needs_review = 0 WHERE expert = ?", (expert,))
            _conn.commit()
        return {"status": "no_candidates"}

    types = _types()
    try:
        client = get_client()
    except Exception:
        return {"status": "unavailable"}
    config = types.GenerateContentConfig(
        temperature=0.0,
        response_mime_type="application/json",
        system_instruction="You judge whether two statements agree, conflict, or are independent. JSON only.",
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    text = None
    for candidate in candidate_models():
        try:
            resp = client.models.generate_content(
                model=candidate,
                contents=RECONCILE_PROMPT.format(pairs="\n".join(pairs)),
                config=config)
            text = response_text(resp)
            break
        except Exception as exc:
            friendly_error(exc, candidate)
            if not is_retryable(exc):
                break
    if not text:
        return {"status": "unavailable"}
    try:
        verdicts = json.loads(text[text.index("{"):text.rindex("}") + 1]).get("verdicts", [])
    except Exception:
        return {"status": "unparsable"}

    merged = superseded = 0
    with _db_lock:
        for v in verdicts:
            try:
                idx = int(v.get("pair", 0)) - 1
                verdict = str(v.get("verdict", "")).lower()
            except Exception:
                continue
            if not (0 <= idx < len(meta)):
                continue
            new_id, old_id = meta[idx]
            if verdict == "same":
                # Fold the new statement into the established one.
                _conn.execute(
                    "UPDATE memories SET confidence = MIN(1.0, confidence + 0.08), "
                    "reinforced = reinforced + 1 WHERE id = ?", (old_id,))
                _conn.execute("DELETE FROM memories WHERE id = ?", (new_id,))
                merged += 1
            elif verdict == "contradicts":
                _conn.execute("UPDATE memories SET superseded_by = ? WHERE id = ?",
                              (new_id, old_id))
                superseded += 1
        _conn.execute("UPDATE memories SET needs_review = 0 WHERE expert = ?", (expert,))
        _conn.commit()
    return {"status": "reconciled", "merged": merged, "superseded": superseded,
            "pairs": len(pairs)}


SYNC_EMBED_ABOVE = 18      # store size at which relevance is worth ~0.5s


def recall(expert: str, query: str, k: int = MEM_INJECT) -> List[sqlite3.Row]:
    """Choose what the model should already know for this message.

    Tiered on purpose. Lexical overlap fails exactly when it matters — "what
    should I eat" shares no words with "follows a vegetarian diet" — so it is
    never the sole basis for a decision:

      * small store  -> inject everything; filtering saves nothing and risks
                        dropping the one fact that mattered. Zero latency.
      * large store  -> rank semantically, embedding the query synchronously
                        if no vector is cached, because at that size relevance
                        is worth more than half a second.
    """
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, kind, text, embedding, confidence, reinforced, uses "
            "FROM memories WHERE expert = ? AND superseded_by IS NULL "
            "AND confidence >= ? ORDER BY confidence DESC", (expert, MEM_FLOOR)).fetchall()
    if not rows:
        return []

    # A handful of facts is cheaper to pass whole than to rank, and filtering
    # a tiny store risks dropping the single fact that mattered.
    if len(rows) <= MEM_KEEP_ALL_BELOW:
        return list(rows)

    qkey = _norm(query)[:200]
    qvec = _query_vec_cache.get(qkey)
    if qvec is None:
        # Embed whenever we are actually going to filter. The old threshold of
        # 18 meant a store of 11 ranked lexically — and lexical overlap between
        # "fever and sore throat" and "total cholesterol 226" is zero for every
        # row, so top-k returned six arbitrary facts and the model used them.
        qvec = embed_texts([query])[0]
        if qvec and len(_query_vec_cache) < 400:
            _query_vec_cache[qkey] = qvec

    scored = []
    for r in rows:
        sem = cosine(qvec, unpack_vec(r["embedding"])) if qvec else 0.0
        lex = lexical_score(query, r["text"])
        rel = max(sem, lex * 0.85)
        scored.append((rel * 0.72 + float(r["confidence"] or 0.5) * 0.28, rel, r))
    scored.sort(key=lambda t: -t[0])
    # Nothing clearing the floor means no context — not the six
    # least-irrelevant things on file.
    picked = [r for _score, rel, r in scored[:k] if rel >= MEM_RELEVANT]

    # Warm the cache so the next turn on this topic ranks semantically.
    if qvec is None and len(_query_vec_cache) < 400:
        def warm():
            v = embed_texts([query])[0]
            if v:
                _query_vec_cache[qkey] = v
        threading.Thread(target=warm, daemon=True).start()
    return picked


def touch_memories(ids: List[int]) -> None:
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    with _db_lock:
        _conn.execute(
            f"UPDATE memories SET uses = uses + 1, last_used = CURRENT_TIMESTAMP "
            f"WHERE id IN ({marks})", ids)
        _conn.commit()


def decay_memories(expert: str) -> None:
    """Unused memories fade; anything that falls through the floor is dropped."""
    with _db_lock:
        _conn.execute(
            "UPDATE memories SET confidence = MAX(0.0, confidence - 0.015) "
            "WHERE expert = ? AND superseded_by IS NULL "
            "AND (last_used IS NULL OR last_used < datetime('now','-14 days'))",
            (expert,))
        _conn.execute("DELETE FROM memories WHERE confidence < ?", (MEM_FLOOR / 2,))
        _conn.commit()


CONSOLIDATION_PROMPT = """You maintain the behavioural rulebook for {name}, a specialist in {title}.

CURRENT RULES (confidence, times reinforced / contradicted):
{rules}

NEW EVIDENCE since the last review:
{signals}

Rewrite the rulebook. Requirements:
- Merge rules that say the same thing; keep the clearer wording.
- Drop any rule the new evidence contradicts.
- Raise confidence for rules the evidence supports, lower it for rules it undermines.
- Add at most two genuinely new rules that the evidence justifies.
- Each rule is ONE imperative sentence about behaviour, never about a single fact.
- Never exceed {limit} rules. Fewer, sharper rules beat many vague ones.

Return only JSON: {{"rules": [{{"text": "...", "confidence": 0.0-1.0}}]}}"""


def consolidate_expert(expert: str) -> Dict[str, Any]:
    """Turn accumulated evidence into a merged, de-duplicated rulebook.

    Batched deliberately: one review per N signals rather than a model call per
    correction, which would exhaust the daily quota within a few turns."""
    expert = expert_or_default(expert)
    ex = EXPERTS[expert]
    signals = open_signals(expert)
    if not signals:
        return {"status": "nothing_to_learn", "rules": len(fetch_rules(expert))}

    rules = fetch_rules(expert)
    rules_txt = "\n".join(
        f"- [conf {float(r['confidence'] or .55):.2f}, +{r['hits']}/-{r['misses']}] {r['rule_text']}"
        for r in rules) or "- (none yet)"
    sig_txt = "\n".join(
        f"- {r['kind'].upper()}: user said {r['user_text'][:160]!r}"
        + (f" after the assistant replied {r['ai_text'][:160]!r}" if r["ai_text"] else "")
        for r in signals)

    prompt = CONSOLIDATION_PROMPT.format(
        name=ex["name"], title=ex["title"], rules=rules_txt,
        signals=sig_txt, limit=ACTIVE_RULE_LIMIT)

    text = generate_json(
        prompt,
        "You are a meticulous editor of behavioural rules for an AI "
        "assistant. Output JSON only, no prose.")

    if not text:
        return {"status": "unavailable", "rules": len(rules)}

    try:
        payload = json.loads(text[text.index("{"):text.rindex("}") + 1])
        new_rules = payload.get("rules") or []
    except Exception:
        return {"status": "unparsable", "rules": len(rules)}
    if not isinstance(new_rules, list) or not new_rules:
        return {"status": "empty", "rules": len(rules)}

    kept = replace_rules(expert, new_rules)
    consume_signals([r["id"] for r in signals])
    return {"status": "consolidated", "rules": kept,
            "from_signals": len(signals), "expert": expert}


MEMORY_PROMPT = """From this exchange, extract only durable facts about the user
that would still matter weeks from now — stable preferences, constraints,
circumstances, goals.

EXCHANGE:
{exchange}

Rules:
- A fact must be about the USER, not about the world.
- Skip anything transient ("wants a photon explained" is not durable).
- Skip anything already implied by: {known}
- At most 3. If nothing qualifies, return an empty list.
- Each item is one short third-person sentence, e.g. "Trains four times a week."

Return only JSON: {{"memories": [{{"text": "...", "kind": "fact|preference|context"}}]}}"""


def extract_memories(expert: str, exchange: List[Tuple[str, str]]) -> int:
    """Mine durable facts about the user from recent turns. Runs in the same
    background pass as rule consolidation, so it never delays a reply."""
    if not exchange:
        return 0
    with _db_lock:
        known_rows = _conn.execute(
            "SELECT text FROM memories WHERE expert = ? AND superseded_by IS NULL "
            "ORDER BY confidence DESC LIMIT 12", (expert,)).fetchall()
    known = "; ".join(r["text"] for r in known_rows) or "(nothing yet)"
    convo = "\n".join(f"{role.upper()}: {txt[:400]}" for role, txt in exchange[-6:])

    text = generate_json(
        MEMORY_PROMPT.format(exchange=convo, known=known),
        "You extract durable user facts. JSON only, no prose.",
        temperature=0.1)

    if not text:
        return 0
    try:
        payload = json.loads(text[text.index("{"):text.rindex("}") + 1])
        items = payload.get("memories") or []
    except Exception:
        return 0

    stored = 0
    for it in items[:3]:
        t = str(it.get("text", "")).strip()
        if t and remember(expert, str(it.get("kind", "fact")), t, source="extracted"):
            stored += 1
    return stored


def maybe_consolidate(expert: str) -> None:
    """Fire a review in the background once enough evidence has accumulated,
    so learning never adds latency to the reply the user is waiting for."""
    try:
        if len(open_signals(expert)) < CONSOLIDATE_AFTER:
            return
        def review():
            consolidate_expert(expert)
            decay_memories(expert)
        threading.Thread(target=review, daemon=True).start()
    except Exception:
        pass
