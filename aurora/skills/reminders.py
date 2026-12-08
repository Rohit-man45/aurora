"""Reminders, parsed locally.

Deliberately not a model call: "tonight at 9" and "in two hours" are
deterministic, and a model that mis-hears a date is worse than no reminder."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, List, Optional, Tuple

from aurora import db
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
_EXPLICIT_MERIDIEM = re.compile(
    r"\b(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|morning|afternoon|evening|night|tonight|midnight|noon|midday)\b",
    re.I,
)
_TOMORROW = re.compile(r"\b(tomorrow|tonight|this evening|next week)\b", re.I)
# "tomorrow evening" means the evening, not 9am.
PART_OF_DAY = {"morning": (9, 0), "afternoon": (14, 0), "evening": (19, 0), "night": (21, 0)}
_PART = re.compile(r"\b(morning|afternoon|evening|night)\b", re.I)
# Stripped from the subject: "tomorrow morning" is when, not what.
_WHEN_WORDS = re.compile(r"\b(?:tomorrow|tonight|this evening|next week)"
                         r"(?:\s+(?:morning|afternoon|evening|night))?\b", re.I)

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


def clock_time(text: str, part: str = "") -> Optional[Tuple[int, int]]:
    """'at 9', 'at 7:30pm', 'at six' as (hour, minute), or None. `part` is
    'morning', 'evening' or 'night' when the words say so, and settles an
    hour given without am or pm."""
    clock = _AT_CLOCK.search(text or "")
    if not clock:
        return None
    spoken = clock.group(1).lower()
    hour = _CLOCK_WORDS[spoken] if spoken in _CLOCK_WORDS else int(spoken)
    minute = int(clock.group(2) or 0)
    meridiem = (clock.group(3) or "").lower()
    if meridiem == "pm" and hour < 12:
        hour += 12
    if meridiem == "am" and hour == 12:
        hour = 0
    if not meridiem and hour < 12 and part in ("evening", "night"):
        hour += 12                  # "tonight at 9" is 21:00
    elif (not meridiem and hour < 8 and part != "morning"
          and spoken not in ("midnight", "noon")):
        hour += 12                  # "at 7" almost always means the evening
    return min(hour, 23), minute


def parse_when(text: str, now: Optional[dt.datetime] = None) -> Optional[dt.datetime]:
    """The time in 'in two days', 'tomorrow morning', 'tonight at 9', or None."""
    raw = text or ""
    now = now or dt.datetime.now()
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
        return now + dt.timedelta(seconds=count * seconds)

    due: Optional[dt.datetime] = None
    evening = False
    found = _PART.search(raw)
    part = found.group(1).lower() if found else ""
    day = _TOMORROW.search(raw)
    if day:
        which = day.group(1).lower()
        evening = which in ("tonight", "this evening") or part in ("evening", "night")
        hour, minute = PART_OF_DAY.get(part, (9, 0))
        if which == "tomorrow":
            due = (now + dt.timedelta(days=1)).replace(hour=hour, minute=minute)
        elif which == "next week":
            due = (now + dt.timedelta(days=7)).replace(hour=hour, minute=minute)
        else:                                       # tonight / this evening
            due = now.replace(hour=20, minute=0)
            if due <= now:
                due = now + dt.timedelta(hours=2)
    clock = clock_time(raw, "evening" if evening else "")
    if clock:
        base_day = due or now
        target = base_day.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        if target <= now:
            # Bare clock time like "reminder at 9:47" at 9:46 PM means 21:47 tonight,
            # not 09:47 tomorrow morning.
            if (due is None and 1 <= clock[0] <= 11
                    and not _EXPLICIT_MERIDIEM.search(raw)):
                pm_today = now.replace(hour=clock[0] + 12, minute=clock[1], second=0, microsecond=0)
                target = pm_today if pm_today > now else (target + dt.timedelta(days=1))
            else:
                target += dt.timedelta(days=1)
        due = target
    return due


def parse_reminder(text: str, now: Optional[dt.datetime] = None
                   ) -> Optional[Dict[str, Any]]:
    """Turn 'remind me in two days to recheck my temperature' into a due time
    and a subject, or None if this is not a reminder at all."""
    raw = (text or "").strip()
    intent = REMIND_INTENT.search(raw)
    if not intent:
        return None
    due = parse_when(raw, now)
    if due is None:
        return None

    # Drop conversational preamble before "remind me" (e.g. "no no automatically remind me ...").
    subject = ""
    tail = raw[intent.end():].strip()
    body = tail if tail else REMIND_INTENT.sub("", raw)
    body = _IN_DELAY.sub("", body)
    body = _AT_CLOCK.sub("", body)
    body = _WHEN_WORDS.sub("", body)
    body = re.sub(r"\b(?:with\s+)?(?:auto(?:matically)?|autmoatically)\s+", " ", body, flags=re.I)
    body = re.sub(r"\s+", " ", body).strip(" ,.!?")
    about = _ABOUT.search(body)
    if about:
        subject = about.group(1).strip(" ,.!?")
    if not subject:
        cleaned_body = re.sub(r"^(?:with|that|to|for|me)\s+", "", body, flags=re.I).strip(" ,.!?")
        subject = cleaned_body or "your reminder"
    if subject.lower() in ("me", "you", "pinging me", "pinging you"):
        subject = "check in"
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
                 session_id: str = "", user_id: Optional[int] = None) -> Dict[str, Any]:
    subject, expert = subject[:200], expert_or_default(expert)
    reminder_id = db.reminders.add(subject, due_at, expert, session_id or "", user_id=user_id)
    return {"id": reminder_id, "subject": subject, "due_at": due_at, "expert": expert}


def reminder_list(include_done: bool = False, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    return db.reminders.list_all(include_done, user_id=user_id)


def reminders_due(now: Optional[dt.datetime] = None, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    stamp = (now or dt.datetime.now()).replace(microsecond=0).isoformat(sep=" ")
    return db.reminders.due(stamp, user_id=user_id)


def reminder_done(rid: Optional[int] = None, user_id: Optional[int] = None) -> int:
    """Mark one reminder done, or every open one. Returns how many changed."""
    if rid is None:
        return db.reminders.mark_all_done(user_id=user_id)
    return db.reminders.mark_done(rid, user_id=user_id)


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
