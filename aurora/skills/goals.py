"""Goals: things Aurora follows up on by herself.

"Check in with me every Sunday about my sleep" becomes a goal with a
schedule. When its time comes, the scheduler (aurora/scheduler.py) runs it
through the same agent loop as a reply, and the check-in waits in the page.

The schedule is parsed here, locally, like a reminder's time: "every Sunday
evening" has one right answer. The limits keep an agent that acts on its own
cheap and quiet: at most MAX_ACTIVE goals, never more often than hourly.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, List, Optional, Tuple

from aurora import db
from aurora.experts import DEFAULT_EXPERT
from aurora.router import expert_or_default
from aurora.skills.reminders import (PART_OF_DAY, REMIND_INTENT, clock_time, parse_when,
                                     say_when)

MAX_ACTIVE = 10
MIN_EVERY_MINUTES = 60
HOUR, DAY, WEEK = 60, 1440, 10080

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
NUMBERS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
           "eight": 8, "ten": 10, "twelve": 12, "other": 2}

_ON_WEEKDAY = re.compile(r"\b(?:every|each|on)\s+(" + "|".join(WEEKDAYS) + r")s?\b"
                         r"|\b(" + "|".join(WEEKDAYS) + r")s\b", re.I)
_EVERY_N = re.compile(r"\bevery\s+(other|\d{1,3}|" + "|".join(NUMBERS) + r")\s+"
                      r"(hours?|days?|weeks?)\b", re.I)
_EVERY_ONE = re.compile(r"\b(?:every|each)\s+(hour|day|week|morning|afternoon|evening|night)\b"
                        r"|\b(hourly|daily|weekly|nightly)\b", re.I)
_PART = re.compile(r"\b(morning|afternoon|evening|night|tonight)\b", re.I)

# A goal is asked for with words like these...
FOLLOW_UP = re.compile(r"\b(check in|check on|check up on|follow up|ask me|keep an eye on)\b", re.I)
# ...or, on a repeating schedule, with these ("every morning tell me the news").
TELL_ME = re.compile(r"\b(tell me|give me|send me|motivate me|update me|quiz me)\b", re.I)
# "What did I ask you to check on every Sunday?" is a question, not a goal.
QUESTION = re.compile(r"^\s*(what|which|when|why|how|did|do|does|have|has|is|are)\b", re.I)


# ── schedules ─────────────────────────────────────────────────────────────

def _clock(t: dt.datetime) -> str:
    """9am, 7:30pm."""
    hour = t.hour % 12 or 12
    ampm = t.strftime("%p").lower()
    return f"{hour}{ampm}" if t.minute == 0 else f"{hour}:{t.minute:02d}{ampm}"


def _next_at(now: dt.datetime, at: Tuple[int, int]) -> dt.datetime:
    """The next time the clock shows `at`: today if still to come, else tomorrow."""
    t = now.replace(hour=at[0], minute=at[1], second=0, microsecond=0)
    return t if t > now else t + dt.timedelta(days=1)


def _next_weekday_at(now: dt.datetime, weekday: int, at: Tuple[int, int]) -> dt.datetime:
    days = (weekday - now.weekday()) % 7
    t = (now + dt.timedelta(days=days)).replace(hour=at[0], minute=at[1], second=0, microsecond=0)
    return t if t > now else t + dt.timedelta(days=7)


def parse_schedule(text: str, now: Optional[dt.datetime] = None) -> Optional[Dict[str, Any]]:
    """'every Sunday evening' → {"every_minutes": 10080, "first_run": <Sunday
    19:00>, "spoken": "every sunday at 7pm"}. `every_minutes` is 0 for a
    one-off like 'in three days'. None if there is no time in the words."""
    raw = text or ""
    now = (now or dt.datetime.now()).replace(second=0, microsecond=0)
    found = _PART.search(raw)
    part = found.group(1).lower() if found else ""
    part = "evening" if part == "tonight" else part
    at = clock_time(raw, part) or PART_OF_DAY.get(part) or (9, 0)

    day = _ON_WEEKDAY.search(raw)
    if day:
        weekday = WEEKDAYS.index((day.group(1) or day.group(2)).lower())
        first = _next_weekday_at(now, weekday, at)
        return {"every_minutes": WEEK, "first_run": first,
                "spoken": f"every {WEEKDAYS[weekday].capitalize()} at {_clock(first)}"}

    many = _EVERY_N.search(raw)
    if many:
        word, unit = many.group(1).lower(), many.group(2).lower().rstrip("s")
        count = NUMBERS.get(word) or int(word)
        minutes = count * {"hour": HOUR, "day": DAY, "week": WEEK}[unit]
        if unit == "hour":
            return {"every_minutes": minutes, "first_run": now + dt.timedelta(minutes=minutes),
                    "spoken": f"every {count} hours"}
        first = _next_at(now, at)
        return {"every_minutes": minutes, "first_run": first,
                "spoken": f"every {count} {unit}s at {_clock(first)}"}

    one = _EVERY_ONE.search(raw)
    if one:
        word = (one.group(1) or one.group(2)).lower()
        if word in ("hour", "hourly"):
            return {"every_minutes": HOUR, "first_run": now + dt.timedelta(hours=1),
                    "spoken": "every hour"}
        if word in ("week", "weekly"):
            first = _next_at(now + dt.timedelta(days=6), at)        # about a week from now
            return {"every_minutes": WEEK, "first_run": first,
                    "spoken": f"every {first.strftime('%A')} at {_clock(first)}"}
        if word == "nightly" and not clock_time(raw, "night"):
            at = PART_OF_DAY["night"]
        first = _next_at(now, at)
        return {"every_minutes": DAY, "first_run": first, "spoken": f"every day at {_clock(first)}"}

    once = parse_when(raw, now)
    if once:
        stamp = once.replace(second=0, microsecond=0).isoformat(sep=" ")
        return {"every_minutes": 0, "first_run": once, "spoken": "once, " + say_when(stamp, now)}
    return None


def wants_goal(text: str) -> bool:
    """A follow-up ("check in with me in three days") or something repeating
    ("remind me every morning to take my vitamins"). A one-off "remind me at
    six" stays a reminder."""
    raw = text or ""
    if QUESTION.search(raw):
        return False
    schedule = parse_schedule(raw)
    if not schedule:
        return False
    if FOLLOW_UP.search(raw):
        return True
    return bool(schedule["every_minutes"]) and bool(REMIND_INTENT.search(raw) or TELL_ME.search(raw))


# ── goals ─────────────────────────────────────────────────────────────────

def stamp(t: dt.datetime) -> str:
    return t.replace(second=0, microsecond=0).isoformat(sep=" ")


def goal_add(task: str, when: str = "", expert: str = "", session_id: str = "",
             now: Optional[dt.datetime] = None, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Keep a goal. `task` is the person's words for what to do; `when` their
    words for the schedule (the task itself is tried if `when` has none)."""
    task = (task or "").strip()
    if not task:
        return {"ok": False, "note": "What should I follow up on?"}
    schedule = parse_schedule(when, now) or parse_schedule(task, now)
    if not schedule:
        return {"ok": False, "note": "I could not work out when. Try 'every Sunday "
                                     "evening', 'every morning' or 'in three days'."}
    if 0 < schedule["every_minutes"] < MIN_EVERY_MINUTES:
        return {"ok": False, "note": "At most once an hour."}
    if db.goals.count_active(user_id=user_id) >= MAX_ACTIVE:
        return {"ok": False, "note": f"There are already {MAX_ACTIVE} follow-ups. "
                                     "Stop one in the sidebar first."}
    # Asked of the all-rounder in a conversation a specialist has been
    # handling, the follow-up is the specialist's.
    expert = expert_or_default(expert)
    if expert == DEFAULT_EXPERT and session_id:
        expert = db.sessions.main_expert(session_id, user_id=user_id) or expert
    first = stamp(schedule["first_run"])
    goal_id = db.goals.add(task[:300], schedule["spoken"], schedule["every_minutes"], first,
                           expert, session_id or "", user_id=user_id)
    return {"ok": True, "id": goal_id, "task": task[:300], "schedule": schedule["spoken"],
            "first": say_when(first, now), "next_run_at": first}


def goal_list(user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Active goals, soonest first, with when each runs next in words."""
    goals = db.goals.active(user_id=user_id)
    for goal in goals:
        goal["next"] = say_when(goal["next_run_at"])
    return goals
