"""Semantic memory: what Aurora knows about this person, and how it decides
what is relevant to the message in front of it.

Embeddings with a cosine gate, a lexical fallback when embeddings are
unavailable, reconciliation so a new fact supersedes an old one rather than
piling up beside it, and decay so stale notes fade."""

from __future__ import annotations

from collections import OrderedDict
import json
import math
import struct
import threading
from typing import Any, Dict, List, Optional, Tuple

from aurora import db
from aurora.experts import EXPERTS
from aurora.learning import (
    ACTIVE_RULE_LIMIT,
    CONSOLIDATE_AFTER,
    normalise,
    consume_signals,
    fetch_rules,
    open_signals,
    replace_rules,
)
from aurora import llm
from aurora.llm import generate_json
from aurora.router import expert_or_default


# --------------------------------------------------------------------------- #
# Semantic memory
# --------------------------------------------------------------------------- #
#
# Two kinds of learning sit side by side:
#   * agent_rules  — HOW to behave  (style, format, tone)
#   * memories     — WHAT is true about this person (facts, preferences)
#
# Memories carry embeddings, so duplicates are found by meaning and only the
# relevant ones go into a prompt.

# Similarity finds related memories but cannot tell "same" from "opposite":
# "prefers metric" vs "prefers imperial" scores 0.92, vs "uses kg and cm" 0.72.
# So it only picks candidates, and a model decides, in one background batch.
MEM_RELATED = 0.66              # above this two memories are about the same thing
MEM_UNRELATED = 0.60            # below this they are certainly independent
MEM_INJECT = 6                  # how many memories may enter one prompt
# Only memories this relevant are recalled. Measured: a cholesterol question
# scores 0.68-0.70 against cholesterol facts, a fever question 0.53-0.55.
MEM_RELEVANT = 0.60
MEM_KEEP_ALL_BELOW = 4         # a store this small is cheaper to inject whole
MEM_FLOOR = 0.20

_VEC_CACHE_MAX = 256
_vec_cache_lock = threading.Lock()
_query_vec_cache: OrderedDict[str, List[float]] = OrderedDict()


def cached_query_embedding(query: str, *, allow_sync: bool = True) -> Optional[List[float]]:
    """Thread-safe bounded LRU embedding lookup shared by memory and library RAG."""
    qkey = normalise(query)[:200]
    if not qkey:
        return None
    with _vec_cache_lock:
        hit = _query_vec_cache.get(qkey)
        if hit is not None:
            _query_vec_cache.move_to_end(qkey)
            return hit
    if not allow_sync:
        return None
    try:
        vec = (embed_texts([query]) or [None])[0]
    except Exception:
        return None
    if vec:
        with _vec_cache_lock:
            _query_vec_cache[qkey] = vec
            _query_vec_cache.move_to_end(qkey)
            while len(_query_vec_cache) > _VEC_CACHE_MAX:
                _query_vec_cache.popitem(last=False)
    return vec


def embed_texts(texts: List[str]) -> List[Optional[List[float]]]:
    """Embedding vectors for a batch (Nones if embeddings are unavailable)."""
    return llm.embed(texts)


def pack_vec(v: Optional[List[float]]) -> Optional[bytes]:
    if not v:
        return None
    return struct.pack(f"<{len(v)}f", *v)


def unpack_vec(b: Optional[bytes]) -> Optional[List[float]]:
    if not b:
        return None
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


def _lexical_with_q(q_words: set[str], text: str) -> float:
    if not q_words:
        return 0.0
    t = {w for w in normalise(text).split() if len(w) > 2}
    if not t:
        return 0.0
    return len(q_words & t) / math.sqrt(len(q_words) * len(t))


def lexical_score(query: str, text: str) -> float:
    """Instant fallback when no vector is available, so retrieval never blocks
    a reply on a network round trip."""
    q = {w for w in normalise(query).split() if len(w) > 2}
    return _lexical_with_q(q, text)


def neighbours(expert: str, vec: Optional[List[float]], text: str,
               limit: int = 4, user_id: Optional[int] = None) -> List[Tuple[float, Dict[str, Any]]]:
    scored = []
    q_words = None if vec else {w for w in normalise(text).split() if len(w) > 2}
    for r in db.memories.live(expert, user_id=user_id):
        sim = cosine(vec, unpack_vec(r["embedding"])) if vec else \
              _lexical_with_q(q_words or set(), r["text"])
        if sim >= MEM_RELATED:
            scored.append((sim, r))
    scored.sort(key=lambda t: -t[0])
    return scored[:limit]


def remember(expert: str, kind: str, text: str, source: str = "auto",
             user_id: Optional[int] = None) -> Optional[int]:
    """Store a memory. Exact repeats are folded in immediately; anything merely
    related is flagged for adjudication rather than guessed at."""
    text = (text or "").strip()
    if len(text) < 4:
        return None
    vec = embed_texts([text])[0]
    near = neighbours(expert, vec, text, user_id=user_id)

    # Only a literal repeat can be resolved without judgement.
    for sim, r in near:
        if normalise(r["text"]) == normalise(text):
            db.memories.reinforce(r["id"])
            return int(r["id"])

    new_id = db.memories.add(expert, kind, text, pack_vec(vec), source,
                             needs_review=bool(near), user_id=user_id)
    if near:
        threading.Thread(target=lambda: reconcile_memories(expert, user_id=user_id), daemon=True).start()
    return new_id


RECONCILE_PROMPT = """For each pair below decide the relationship between the NEW
statement and the EXISTING one about the same person.

{pairs}

For each pair id answer exactly one of:
  "same"        - they assert the same thing; the new one adds nothing
  "contradicts" - they cannot both be true now; the new one is current
  "distinct"    - both can be true at once

Return only JSON: {{"verdicts": [{{"pair": 1, "verdict": "same|contradicts|distinct"}}]}}"""


def reconcile_memories(expert: str, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Adjudicate flagged memories against their nearest neighbours.

    Embeddings retrieve the candidates; a model decides same / contradicts /
    distinct, because cosine similarity provably cannot make that call."""
    pend = db.memories.needing_review(expert, user_id=user_id)
    if not pend:
        return {"status": "nothing_pending"}

    pairs, meta = [], []
    for m in pend:
        for sim, other in neighbours(expert, unpack_vec(m["embedding"]), m["text"], user_id=user_id):
            if other["id"] == m["id"]:
                continue
            meta.append((m["id"], other["id"]))
            pairs.append(f'{len(pairs)+1}. NEW: "{m["text"]}"  EXISTING: "{other["text"]}"')
            break

    if not pairs:
        db.memories.clear_review(expert, user_id=user_id)
        return {"status": "no_candidates"}

    text = generate_json(
        RECONCILE_PROMPT.format(pairs="\n".join(pairs)),
        "You judge whether two statements agree, conflict, or are independent. JSON only.",
        temperature=0.0)
    if not text:
        return {"status": "unavailable"}
    try:
        verdicts = json.loads(text[text.index("{"):text.rindex("}") + 1]).get("verdicts", [])
    except Exception:
        return {"status": "unparsable"}

    same, contradicts = [], []
    for v in verdicts:
        try:
            index = int(v.get("pair", 0)) - 1
            verdict = str(v.get("verdict", "")).lower()
        except (TypeError, ValueError):
            continue
        if not 0 <= index < len(meta):
            continue
        if verdict == "same":
            same.append(meta[index])            # fold the new one into the old
        elif verdict == "contradicts":
            contradicts.append(meta[index])     # the new one supersedes the old
    db.memories.apply_review(expert, same, contradicts, user_id=user_id)
    merged, superseded = len(same), len(contradicts)
    return {"status": "reconciled", "merged": merged, "superseded": superseded,
            "pairs": len(pairs)}


SYNC_EMBED_ABOVE = 18      # store size at which relevance is worth ~0.5s


def recall(expert: str, query: str, k: int = MEM_INJECT, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """The memories worth putting in the prompt for this message.

    A small store goes in whole. A larger one is ranked by meaning, not by
    shared words: "what should I eat" shares none with "is vegetarian"."""
    rows = db.memories.live(expert, min_confidence=MEM_FLOOR, user_id=user_id)
    if not rows:
        return []

    # A handful of facts is cheaper to pass whole than to rank, and filtering
    # a tiny store risks dropping the single fact that mattered.
    if len(rows) <= MEM_KEEP_ALL_BELOW:
        return list(rows)

    qvec = cached_query_embedding(query, allow_sync=len(rows) >= SYNC_EMBED_ABOVE)
    q_words = {w for w in normalise(query).split() if len(w) > 2}

    scored = []
    for r in rows:
        sem = cosine(qvec, unpack_vec(r["embedding"])) if (qvec and r["embedding"]) else 0.0
        lex = _lexical_with_q(q_words, r["text"])
        rel = max(sem, sem * 0.78 + lex * 0.30, lex * 0.88) if sem else lex * 0.88
        scored.append((rel * 0.72 + float(r["confidence"] or 0.5) * 0.28, rel, r))
    scored.sort(key=lambda t: -t[0])
    # Nothing clearing the floor means no context — not the six
    # least-irrelevant things on file.
    picked = [r for _score, rel, r in scored[:k] if rel >= MEM_RELEVANT]

    # Warm the cache so the next turn on this topic ranks semantically.
    if qvec is None:
        threading.Thread(target=lambda: cached_query_embedding(query, allow_sync=True), daemon=True).start()
    return picked


def touch_memories(ids: List[int]) -> None:
    db.memories.mark_used(ids)


def decay_memories(expert: str, user_id: Optional[int] = None) -> None:
    """Unused memories fade; anything that falls through the floor is dropped."""
    db.memories.decay(expert, drop_below=MEM_FLOOR / 2, user_id=user_id)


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


def consolidate_expert(expert: str, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Turn accumulated evidence into a merged, de-duplicated rulebook.

    Batched deliberately: one review per N signals rather than a model call per
    correction, which would exhaust the daily quota within a few turns."""
    expert = expert_or_default(expert)
    ex = EXPERTS[expert]
    signals = open_signals(expert, user_id=user_id)
    if not signals:
        return {"status": "nothing_to_learn", "rules": len(fetch_rules(expert, user_id=user_id))}

    rules = fetch_rules(expert, user_id=user_id)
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

    kept = replace_rules(expert, new_rules, user_id=user_id)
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


def extract_memories(expert: str, exchange: List[Tuple[str, str]],
                     user_id: Optional[int] = None) -> int:
    """Mine durable facts about the user from recent turns. Runs in the same
    background pass as rule consolidation, so it never delays a reply."""
    if not exchange:
        return 0
    known = "; ".join(db.memories.top_texts(expert, user_id=user_id)) or "(nothing yet)"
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
        if t and remember(expert, str(it.get("kind", "fact")), t, source="extracted", user_id=user_id):
            stored += 1
    return stored


def maybe_consolidate(expert: str, user_id: Optional[int] = None) -> None:
    """Fire a review in the background once enough evidence has accumulated,
    so learning never adds latency to the reply the user is waiting for."""
    try:
        if len(open_signals(expert, user_id=user_id)) < CONSOLIDATE_AFTER:
            return
        def review():
            consolidate_expert(expert, user_id=user_id)
            decay_memories(expert, user_id=user_id)
        threading.Thread(target=review, daemon=True).start()
    except Exception:
        pass
