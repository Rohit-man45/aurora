"""Standing advice: the ledger of what Aurora has committed this person to,
and the re-examination that withdraws a recommendation when new evidence
makes it unsafe.

The unusual part is the guard: a withdrawal has to quote the recorded
invalidator, so the model cannot retract advice on a hunch."""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

from aurora.db import _conn, _db_lock, fetch_history
from aurora.learning import _norm, similarity
from aurora.llm import generate_json
from aurora.router import expert_or_default


# --------------------------------------------------------------------------- #
# Standing advice — the ledger that re-examines itself
#
# Every assistant treats a conversation as disposable. It tells you "ibuprofen
# four hundred milligrams three times a day", you act on that for a fortnight,
# and when something arrives that invalidates it — a kidney panel, new stomach
# pain, a pregnancy, an injury — nothing goes back and tells you. The advice is
# orphaned, and you keep following it.
#
# So every actionable thing an expert commits to is recorded here with the
# assumptions it rested on and the specific conditions that would overturn it.
# When new evidence appears, every open item is re-checked against it, and
# anything now unsafe or obsolete is raised unprompted.
#
# This is only possible because Aurora already keeps a per-person history,
# their own documents, and the protocols that produced the advice.
# --------------------------------------------------------------------------- #

STANDING_KINDS = ("dose", "program", "plan", "monitor", "restriction", "deadline")
STANDING_OPEN = "open"
STANDING_MAX_OPEN = 40          # re-checking more than this per turn is wasteful

EXTRACT_STANDING_PROMPT = """Read this exchange and list the things the assistant
committed the person to doing. Only genuine, actionable commitments — a dose, a
programme, a plan with steps, something to monitor, something to avoid, a
deadline. Ignore pleasantries, questions, and general education.

EXCHANGE:
{exchange}

For each commitment, give the conditions that would make it WRONG or UNSAFE
later. That is the important part. Think about what a careful professional would
want to know had changed: a new diagnosis, a new medicine, a worsening organ
function, a new symptom, pregnancy, an injury, a changed goal or date.

Answer with JSON only:
{{"items": [{{"kind": "dose|program|plan|monitor|restriction|deadline",
"statement": "what they were told to do, in one plain sentence including any
numbers", "assumptions": ["what had to be true for this to be right"],
"invalidators": ["a specific change that would overturn it"],
"review_days": how many days until this should be revisited, or null}}]}}

Be precise, not broad, about each invalidator. "Kidney or liver disease" as one
condition is wrong: it withdraws paracetamol for a kidney result, when
paracetamol is the safer choice in kidney impairment and it is ibuprofen that
must go. Name the one organ, value or event that actually matters for THAT
commitment, one condition per entry. An invalidator that is really just general
caution should be left out — it will only produce false alarms later.

Return an empty list if the assistant committed to nothing actionable. Never
invent a commitment that was not made."""

REEXAMINE_PROMPT = """You are re-checking advice this person was given earlier
against something they have just told you or uploaded. This is a safety check:
the point is to catch advice that has become wrong.

NEW INFORMATION:
{evidence}

STANDING ADVICE, each with the conditions that would overturn it:
{items}

For each item, decide honestly whether the new information actually triggers one
of its invalidators or plainly contradicts its assumptions.

Answer with JSON only:
{{"verdicts": [{{"id": the item id, "verdict": "unsafe|obsolete|unchanged",
"invalidator": "the item's OWN listed overturning condition that the new
information actually triggers, copied from the list above",
"because": "one plain sentence naming what in the new information triggers it",
"instead": "what they should do now, in one or two plain sentences"}}]}}

An item is only overturned if the new information triggers one of the
conditions ALREADY LISTED against it. You must quote that condition in
"invalidator". If nothing in the new information matches one of the listed
conditions, the verdict is "unchanged" — even if you can think of a reason a
cautious clinician might revisit it. General caution is not an invalidator.
Do not reason your way to a concern the list does not contain.

Use "unsafe" only when continuing to follow the advice could plausibly cause
harm. Use "obsolete" when it is no longer correct but not harmful. Use
"unchanged" for everything else — and most items will be unchanged. A false
alarm about someone's medication destroys their trust in every real alarm
afterwards, so silence is the safer error here."""


# Re-examination costs a model call, so it runs when the turn actually carries
# new evidence rather than on every "ok thanks". A missed check is the failure
# that matters, so the gate errs toward firing.
NEW_EVIDENCE = re.compile(
    r"\b(test|tests|result|results|report|panel|scan|x-?ray|mri|ultrasound|"
    r"blood work|bloods|biopsy|swab|"
    r"diagnos\w*|diagnosed|turns out|found out|doctor said|gp said|"
    r"consultant|specialist|hospital|admitted|"
    r"egfr|creatinine|alt|ast|bilirubin|hba1c|tsh|ldl|hdl|platelet|"
    r"haemoglobin|hemoglobin|white cell|crp|"
    r"pregnan\w*|expecting|"
    r"now (?:taking|on)|started (?:taking|on)|prescribed|new medication|"
    r"new medicine|switched to|came off|stopped taking|"
    r"injur\w*|sprain\w*|broke|fractur\w*|torn|"
    r"worse|worsen\w*|new symptom|started (?:having|getting)|"
    r"allerg\w*|reaction|rash|bleeding|blood in|vomit\w*|"
    r"kidney|liver|heart|ulcer|asthma)\b", re.I)


def wants_reexamine(text: str) -> bool:
    return bool(NEW_EVIDENCE.search(text or ""))


def standing_add(session_id: str, expert: str, item: Dict[str, Any]) -> Optional[int]:
    kind = str(item.get("kind") or "plan").lower()
    if kind not in STANDING_KINDS:
        kind = "plan"
    statement = str(item.get("statement") or "").strip()
    if len(statement) < 8:
        return None
    invalidators = [str(x).strip() for x in (item.get("invalidators") or []) if str(x).strip()]
    assumptions = [str(x).strip() for x in (item.get("assumptions") or []) if str(x).strip()]
    if not invalidators:
        # Without a way to overturn it, an entry can never be re-examined, so
        # it would sit in the ledger for ever pretending to be watched.
        return None
    review_at = None
    try:
        days = item.get("review_days")
        if days is not None and float(days) > 0:
            review_at = (dt.datetime.now() + dt.timedelta(days=float(days))
                         ).replace(second=0, microsecond=0).isoformat(sep=" ")
    except Exception:
        review_at = None

    with _db_lock:
        cur = _conn.execute(
            "INSERT INTO standing_advice (session_id, expert, kind, statement, "
            "assumptions, invalidators, review_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, expert_or_default(expert), kind, statement[:600],
             json.dumps(assumptions[:8]), json.dumps(invalidators[:8]),
             review_at, STANDING_OPEN))
        _conn.commit()
        return int(cur.lastrowid)


def standing_open(expert: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = ("SELECT id, session_id, expert, kind, statement, assumptions, "
           "invalidators, review_at, status, created_at FROM standing_advice "
           "WHERE status = ?")
    args: List[Any] = [STANDING_OPEN]
    if expert:
        sql += " AND expert = ?"
        args.append(expert_or_default(expert))
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(STANDING_MAX_OPEN)
    with _db_lock:
        rows = _conn.execute(sql, args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for field in ("assumptions", "invalidators"):
            try:
                d[field] = json.loads(d[field] or "[]")
            except Exception:
                d[field] = []
        out.append(d)
    return out


def standing_all(limit: int = 60) -> List[Dict[str, Any]]:
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, expert, kind, statement, status, because, instead, "
            "review_at, created_at, closed_at FROM standing_advice "
            "ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, id DESC LIMIT ?",
            (limit,)).fetchall()
    return [dict(r) for r in rows]


def standing_close(item_id: int, status: str, because: str = "",
                   instead: str = "") -> None:
    with _db_lock:
        _conn.execute(
            "UPDATE standing_advice SET status = ?, because = ?, instead = ?, "
            "closed_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, because[:400], instead[:600], item_id))
        _conn.commit()


def extract_standing(session_id: str, expert: str,
                     exchange: List[Tuple[str, str]]) -> int:
    """Record what the expert just committed the person to."""
    if not exchange:
        return 0
    convo = "\n".join(f"{role.upper()}: {txt[:700]}" for role, txt in exchange[-4:])
    raw = generate_json(
        EXTRACT_STANDING_PROMPT.format(exchange=convo),
        "You extract actionable commitments and the conditions that would "
        "overturn them. JSON only, no prose.", temperature=0.1)
    if not raw:
        return 0
    try:
        items = json.loads(raw[raw.index("{"):raw.rindex("}") + 1]).get("items", [])
    except Exception:
        return 0
    kept = 0
    for item in items[:6]:
        if isinstance(item, dict) and standing_add(session_id, expert, item):
            kept += 1
    return kept


def reexamine_standing(evidence: str, expert: Optional[str] = None
                       ) -> List[Dict[str, Any]]:
    """Check new evidence against every open item. Returns what it overturned."""
    items = standing_open(expert)
    if not items or len(evidence.strip()) < 12:
        return []

    rendered = "\n".join(
        f"id {it['id']} ({it['kind']}): {it['statement']}\n"
        f"    assumed: {'; '.join(it['assumptions']) or 'nothing recorded'}\n"
        f"    overturned by: {'; '.join(it['invalidators'])}"
        for it in items)
    raw = generate_json(
        REEXAMINE_PROMPT.format(evidence=evidence[:2500], items=rendered[:7000]),
        "You re-check standing advice against new information. You are "
        "deliberately conservative: most items are unchanged. JSON only.",
        temperature=0.0)
    if not raw:
        return []
    try:
        verdicts = json.loads(raw[raw.index("{"):raw.rindex("}") + 1]).get("verdicts", [])
    except Exception:
        return []

    by_id = {it["id"]: it for it in items}
    raised: List[Dict[str, Any]] = []
    for v in verdicts:
        if not isinstance(v, dict):
            continue
        verdict = str(v.get("verdict") or "unchanged").lower()
        if verdict not in ("unsafe", "obsolete"):
            continue
        try:
            iid = int(v.get("id"))
        except Exception:
            continue
        item = by_id.get(iid)
        if not item:
            continue
        # The claimed invalidator has to be one this item actually recorded.
        # Without this the model free-associates: eGFR 48 was used to withdraw
        # "stay well-hydrated" and advise fluid restriction, which is wrong
        # for moderate kidney impairment and is precisely the false alarm that
        # would make every later warning ignorable.
        claimed = str(v.get("invalidator") or "").strip()
        if not claimed:
            continue
        listed = item.get("invalidators") or []
        if not any(similarity(claimed, cond) >= 0.55
                   or _norm(claimed) in _norm(cond)
                   or _norm(cond) in _norm(claimed) for cond in listed):
            continue
        because = str(v.get("because") or "").strip()
        instead = str(v.get("instead") or "").strip()
        standing_close(iid, "unsafe" if verdict == "unsafe" else "obsolete",
                       because, instead)
        raised.append({"id": iid, "kind": item["kind"], "expert": item["expert"],
                       "statement": item["statement"], "verdict": verdict,
                       "invalidator": claimed,
                       "because": because, "instead": instead,
                       "created_at": item["created_at"]})
    return raised


def standing_alert(raised: List[Dict[str, Any]]) -> str:
    """What Aurora says, unprompted, when her own earlier advice no longer holds."""
    if not raised:
        return ""
    lines = []
    unsafe = [r for r in raised if r["verdict"] == "unsafe"]
    lead = ("Before anything else — something you have just told me changes "
            "advice I gave you earlier."
            if unsafe else
            "One thing worth flagging: advice I gave you earlier no longer fits.")
    lines.append(lead)

    def sentence(text: str, cap: bool = True) -> str:
        """cap=False for a clause joined mid-sentence, so "because An eGFR…"
        does not come out with a capital in the middle."""
        text = (text or "").strip()
        if not text:
            return ""
        if cap:
            text = text[0].upper() + text[1:]
        elif len(text) > 1 and text[1:2].islower():
            text = text[0].lower() + text[1:]
        return text if text[-1] in ".!?" else text + "."

    for r in raised:
        when = str(r.get("created_at") or "")[:10]
        said = (r["statement"] or "").strip().rstrip(".")
        lines.append(sentence(
            f"Earlier{' (' + when + ')' if when else ''} I told you: {said}"))
        lines.append("That no longer holds, because "
                     + sentence(r["because"].rstrip("."), cap=False))
        if r.get("instead"):
            lines.append(sentence("Instead: " + r["instead"].rstrip(".")))
    return " ".join(x for x in lines if x)


def mine_standing_async(session_id: str, expert: str) -> None:
    """Extraction runs off the critical path, like memory mining."""
    def work() -> None:
        try:
            rows = fetch_history(session_id, 6)
            exchange = [(r["role"], r["content"] or "") for r in rows
                        if (r["content"] or "").strip()]
            if len(exchange) >= 2:
                extract_standing(session_id, expert, exchange)
        except Exception:
            pass
    threading.Thread(target=work, daemon=True).start()
