"""The skills that answer without a model, and the guards that decide when a
skill runs at all.

Every case here is cheap: no network, no model, no database.
"""

from __future__ import annotations

import datetime as dt

import pytest

from aurora.skills.media import _is_live_renderer, resolve_view
from aurora.skills.references import reference_subject, wants_references
from aurora.skills.reminders import parse_reminder
from aurora.skills.web import wants_web
from aurora.voice import spoken_text

NOW = dt.datetime(2026, 9, 16, 14, 0)


# ── reminders: parsed, never predicted ──────────────────────────────────────

def test_evening_means_pm_today():
    got = parse_reminder("remind me to take my medicine tonight at 9", NOW)
    assert got["due_at"] == "2026-09-16 21:00:00"
    assert got["subject"] == "take your medicine"


def test_relative_delay():
    got = parse_reminder("remind me to recheck my temperature in 2 hours", NOW)
    assert got["due_at"] == "2026-09-16 16:00:00"


@pytest.mark.parametrize("text,due", [
    # Spoken times are as often words as digits.
    ("remind me to call mum at six", "2026-09-16 18:00:00"),
    ("remind me to call mum tonight at nine", "2026-09-16 21:00:00"),
    ("remind me to sleep at midnight", "2026-09-17 00:00:00"),
])
def test_spoken_clock_times(text, due):
    assert parse_reminder(text, NOW)["due_at"] == due


def test_not_every_sentence_is_a_reminder():
    assert parse_reminder("that reminds me of my father", NOW) is None


# ── the viewer: what the page shows itself ──────────────────────────────────

@pytest.mark.parametrize("text,kind", [
    ("play beautiful now by zedd", "music"),
    ("play some music", "music"),
    ("play a video about black holes", "youtube"),
    ("play youtube video cats", "youtube"),
    ("play video on youtube of space", "youtube"),
    ("play spiderman youtube video", "youtube"),
    ("play a youtube video", "youtube"),
    ("open wikipedia", "site"),
    ("search hanuman in wikipedia", "references"),
    ("pause", "player"),
    ("volume up", "volume"),
    ("show me pictures of saturn", "references"),
])
def test_view_intents(text, kind):
    got = resolve_view(text)
    assert got and got["kind"] == kind


def test_youtube_query_extraction_and_live_detection():
    assert resolve_view("play video on youtube of space")["query"] == "space"
    assert resolve_view("play youtube video cats")["query"] == "cats"
    assert resolve_view("play spiderman youtube video")["query"] == "spiderman"
    assert _is_live_renderer('"style":"LIVE"', "") is True
    assert _is_live_renderer('BADGE_STYLE_TYPE_LIVE_NOW', "12:00") is True
    assert _is_live_renderer('"upcomingEventData":{}', "5:00") is True
    assert _is_live_renderer('"publishedTimeText":{"simpleText":"2d ago"}', "4:20") is False


@pytest.mark.parametrize("text", [
    # "play" that is not about playing anything.
    "play it safe with my knee",
    "what should i play with my kids",
    "can my son play football with a sprained ankle",
    "i want to learn to play guitar",
    # ordinary conversation
    "i feel a bit down today",
    "what is the sound of one hand clapping",
])
def test_view_does_not_fire_on_conversation(text):
    assert resolve_view(text) is None


# ── grounding: only when the question needs it ──────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("who won the match yesterday", True),
    ("bitcoin price today", True),
    ("search the web for magnesium dosing", True),
    ("what is the weather tomorrow", True),
    ("i'm tired today, what is the latest news", True),
    # A recency word inside a symptom is not a request for the news.
    ("i have had a fever since yesterday", False),
    ("my knee has hurt since yesterday", False),
    ("what is the capital of france", False),
    ("what is tomorrow", False),
    ("what day is today", False),
    ("which is the latest song", True),
    ("which is the latest movie", True),
])
def test_wants_web(text, expected):
    assert wants_web(text) is expected


@pytest.mark.parametrize("text,expected", [
    ("who is hanuman", True),
    ("what is the eiffel tower", True),
    ("i have a fever, what should i do", False),
    ("remind me to call mum", False),
])
def test_wants_references(text, expected):
    assert wants_references(text) is expected


def test_reference_subject_strips_the_question():
    assert reference_subject("tell me about the eiffel tower").lower().strip("?") in (
        "the eiffel tower", "eiffel tower")


# ── the voice never reads markup aloud ──────────────────────────────────────

def test_markdown_never_reaches_the_voice():
    said = spoken_text("**Bold** and `code` and [link](http://x) and ~~gone~~\n"
                       "# Heading\n- item one\n| a | b |\n|---|---|\n| 1 | 2 |")
    assert not any(ch in said for ch in ("**", "`", "#", "](", "~~", "|"))
    assert "a, b." in said                 # a table row reads as its cells
    assert "item one." in said             # a bullet becomes its own sentence


def test_system_instruction_includes_clock_and_think():
    from aurora.prompt import build_system_instruction
    from aurora.llm import candidate_models

    plain = build_system_instruction([], expert="allrounder", think=False)
    fast = build_system_instruction([], expert="allrounder", think=False, effort="fast")
    med = build_system_instruction([], expert="allrounder", think=False, effort="medium")
    deep = build_system_instruction([], expert="allrounder", think=True)
    assert "CURRENT CLOCK:" in plain and "Tomorrow is " in plain
    assert "DEEP THINK MODE IS ON." not in plain
    assert "FAST CONVERSATIONAL MODE:" in fast
    assert "MEDIUM BALANCED MODE:" in med
    assert "DEEP THINK MODE IS ON." in deep
    if candidate_models(effort="fast")[0].startswith("groq:"):
        assert candidate_models(effort="fast")[0] == "groq:qwen/qwen3.8-27b"
        assert candidate_models(effort="medium")[0] == "groq:openai/gpt-oss-20b"
        assert candidate_models(effort="deep")[0] == "groq:openai/gpt-oss-120b"


def test_fast_greeting_skips_web_and_speakable_drops_citation_numbers():
    assert wants_web("hey how are you doing today?") is False
    assert spoken_text("Paris is the capital [1].") == "Paris is the capital [1]."
    from aurora.voice import speakable
    assert speakable("Paris is the capital [1].") == "Paris is the capital."


def test_cross_platform_time_formatting():
    from aurora.skills.media import _spoken_when
    from aurora.skills.reminders import say_when
    from aurora.tools import _current_time

    assert say_when("2026-09-16 21:00:00", NOW) == "at 9:00 pm"
    assert say_when("2026-09-17 09:05:00", NOW) == "tomorrow at 9:05 am"
    assert say_when("2026-09-25 08:30:00", NOW) == "25 September at 8:30 am"
    assert _spoken_when(dt.datetime(2026, 9, 5, 9, 5)) == "Saturday 5 September at 9:05 am"
    now_info = _current_time(expert="allrounder", session_id="t-time")
    assert "iso" in now_info and "spoken" in now_info
