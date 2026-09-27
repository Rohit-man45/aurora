"""Reminders, parsed locally.

Deliberately not a model call: "tonight at 9" and "in two hours" are
deterministic, and a model that mis-hears a date is worse than no reminder."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, List, Optional

from aurora.db import _conn, _db_lock
from aurora.experts import DEFAULT_EXPERT
from aurora.router import expert_or_default


# --------------------------------------------------------------------------- #
# Reminders
#
# Vita says "recheck your temperature in 48 hours and see someone if it has
# not come down". Nothing then happens, which makes the advice decorative.
# A companion that cannot follow up is a search box with a voice.
#
# Parsing is local and deterministic — a model call to understand "in two
# days" would be slower, cost quota, and occasionally hallucinate a date.
# --------------------------------------------------------------------------- #

REMIND_INTENT = re.compile(
    r"\b(?:remind me|set a reminder|reminder|remember to remind me|"
    r"nudge me|ping me|don'?t let me forget)\b", re.I)

_UNITS = {
    "minute": 60, "minutes": 60, "min": 60, "mins": 60,
    "hour": 3600, "hours": 3600, "hr": 3600, "hrs": 3600,
    "day": 86400, "days": 86400,
    "week": 604800, "weeks": 604800,
    "month": 2592000, "months": 2592000,
}
_WORD_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4,
             "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30,
             "forty": 40, "forty five": 45, "fortyfive": 45, "fourteen": 14,
             "sixty": 60, "ninety": 90, "half": 0}

# Built from the table above so a word can never be accepted here and then
# fail to convert — "in twenty minutes" parsed as no time at all.
_IN_DELAY = re.compile(
    r"\bin\s+(" + "|".join(sorted(_WORD_NUM, key=len, reverse=True)) +
    r"|\d{1,4})\s*(minutes?|mins?|hours?|hrs?|days?|weeks?|months?)\b", re.I)
# Spoken times are as often words as digits — "call mum at six" is a
# reminder, and used to parse as no time at all.
_CLOCK_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
                "twelve": 12, "midday": 12, "noon": 12, "midnight": 0}
_AT_CLOCK = re.compile(
    r"\bat\s+(\d{1,2}|" + "|".join(_CLOCK_WORDS) + r")(?::(\d{2}))?\s*(am|pm)?\b", re.I)
_TOMORROW = re.compile(r"\b(tomorrow|tonight|this evening|next week)\b", re.I)

_PERSON = {"my": "your", "mine": "yours", "myself": "yourself",
           "i": "you", "me": "you", "i'm": "you're", "im": "you're",
           "i've": "you've", "i'll": "you'll"}
_FLIP_PERSON = re.compile(
    r"\b(my|mine|myself|i|me|i'm|im|i've|i'll)\b", re.I)
_LEAD_IN = re.compile(
    r"^(?:you|we)\s+(?:need to|have to|should|must|ought to|want to|"
    r"" r")\s*", re.I)

# What the reminder is actually about.
_ABOUT = re.compile(
    r"\b(?:to|about|that|for)\s+(.{2,160}?)\s*$", re.I | re.S)


def parse_reminder(text: str, now: Optional[dt.datetime] = None
                   ) -> Optional[Dict[str, Any]]:
    """Turn 'remind me in two days to recheck my temperature' into a due time
    and a subject, or None if this is not a reminder at all."""
    raw = (text or "").strip()
    if not REMIND_INTENT.search(raw):
        return None
    now = now or dt.datetime.now()
    due: Optional[dt.datetime] = None

    m = _IN_DELAY.search(raw)
    if m:
        word = m.group(1).lower()
        count = _WORD_NUM.get(word, None)
        if count is None:
            try:
                count = int(word)
            except ValueError:
                count = 1
        unit = m.group(2).lower().rstrip(".")
        seconds = _UNITS.get(unit) or _UNITS.get(unit.rstrip("s")) or 3600
        due = now + dt.timedelta(seconds=count * seconds)
    else:
        day = _TOMORROW.search(raw)
        base = now
        evening = False
        if day:
            which = day.group(1).lower()
            evening = which in ("tonight", "this evening")
            if which == "tomorrow":
                base = (now + dt.timedelta(days=1)).replace(hour=9, minute=0)
            elif which == "next week":
                base = (now + dt.timedelta(days=7)).replace(hour=9, minute=0)
            else:                                   # tonight / this evening
                base = now.replace(hour=20, minute=0)
                if base <= now:
                    base = now + dt.timedelta(hours=2)
            due = base
        clock = _AT_CLOCK.search(raw)
        if clock:
            spoken = clock.group(1).lower()
            hour = _CLOCK_WORDS[spoken] if spoken in _CLOCK_WORDS else int(spoken)
            minute = int(clock.group(2) or 0)
            meridiem = (clock.group(3) or "").lower()
            if meridiem == "pm" and hour < 12:
                hour += 12
            if meridiem == "am" and hour == 12:
                hour = 0
            if not meridiem and hour < 12 and evening:
                # "tonight at 9" is 21:00. Without this the hour stayed 9,
                # fell before now, and rolled to 9am tomorrow.
                hour += 12
            elif not meridiem and hour < 8 and spoken not in ("midnight", "noon"):
                hour += 12          # "at 7" almost always means the evening
                                    # — but midnight is midnight.
            target = (due or now).replace(hour=min(hour, 23), minute=minute,
                                          second=0, microsecond=0)
            if target <= now:
                target += dt.timedelta(days=1)
            due = target

    if due is None:
        return None

    subject = ""
    body = REMIND_INTENT.sub("", raw)
    body = _IN_DELAY.sub("", body)
    body = _AT_CLOCK.sub("", body)
    body = _TOMORROW.sub("", body)
    about = _ABOUT.search(body.strip(" ,.!?"))
    if about:
        subject = about.group(1).strip(" ,.!?")
    if not subject:
        subject = body.strip(" ,.!?") or "your reminder"
    # The subject is echoed back and shown in the list, so first person has to
    # flip: "recheck my temperature" said back is "recheck your temperature".
    subject = _FLIP_PERSON.sub(lambda m: _PERSON[m.group(0).lower()], subject)
    # "remind me that I need to refill my prescription" captures "I need to
    # refill…", which after the flip reads "to you need to refill…". The
    # subject should be the action, so the lead-in comes off.
    subject = _LEAD_IN.sub("", subject).strip(" ,.!?")
    return {"subject": subject[:200],
            "due_at": due.replace(second=0, microsecond=0).isoformat(sep=" ")}


def reminder_add(subject: str, due_at: str, expert: str = DEFAULT_EXPERT,
                 session_id: str = "") -> Dict[str, Any]:
    with _db_lock:
        cur = _conn.execute(
            "INSERT INTO reminders (subject, due_at, expert, session_id) "
            "VALUES (?, ?, ?, ?)",
            (subject[:200], due_at, expert_or_default(expert), session_id or ""))
        _conn.commit()
        rid = int(cur.lastrowid)
    return {"id": rid, "subject": subject[:200], "due_at": due_at,
            "expert": expert_or_default(expert)}


def reminder_list(include_done: bool = False) -> List[Dict[str, Any]]:
    sql = ("SELECT id, subject, due_at, expert, session_id, done, created_at "
           "FROM reminders")
    if not include_done:
        sql += " WHERE done = 0"
    sql += " ORDER BY due_at ASC"
    with _db_lock:
        rows = _conn.execute(sql).fetchall()
    return [dict(r) for r in rows]


def reminders_due(now: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    stamp = (now or dt.datetime.now()).replace(microsecond=0).isoformat(sep=" ")
    with _db_lock:
        rows = _conn.execute(
            "SELECT id, subject, due_at, expert, session_id FROM reminders "
            "WHERE done = 0 AND due_at <= ? ORDER BY due_at ASC", (stamp,)
        ).fetchall()
    return [dict(r) for r in rows]


def reminder_done(rid: Optional[int] = None) -> int:
    with _db_lock:
        if rid is None:
            n = _conn.execute("UPDATE reminders SET done = 1 WHERE done = 0").rowcount
        else:
            n = _conn.execute("UPDATE reminders SET done = 1 WHERE id = ?",
                              (rid,)).rowcount
        _conn.commit()
    return int(n)


def say_when(due_at: str, now: Optional[dt.datetime] = None) -> str:
    """'in about two hours', 'tomorrow at 9am' — how a person says a time."""
    try:
        due = dt.datetime.fromisoformat(due_at)
    except Exception:
        return due_at
    now = now or dt.datetime.now()
    delta = (due - now).total_seconds()
    if delta < 0:
        return "now"
    if delta < 5400:
        mins = max(1, round(delta / 60))
        return f"in {mins} minute{'s' if mins != 1 else ''}"
    if delta < 86400 and due.date() == now.date():
        return f"at {due.strftime('%-I:%M %p').lower()}"
    if due.date() == (now + dt.timedelta(days=1)).date():
        return f"tomorrow at {due.strftime('%-I:%M %p').lower()}"
    if delta < 604800:
        return f"{due.strftime('%A')} at {due.strftime('%-I:%M %p').lower()}"
    return due.strftime("%-d %B at %-I:%M %p").lower()
