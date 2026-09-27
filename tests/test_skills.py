"""The skills that answer without a model, and the guards that decide when a
skill runs at all.

Every case here is cheap: no network, no model, no database.
"""

from __future__ import annotations

import datetime as dt

import pytest

from aurora.skills.media import resolve_view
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
    ("open wikipedia", "site"),
    ("search hanuman in wikipedia", "references"),
    ("pause", "player"),
    ("volume up", "volume"),
    ("show me pictures of saturn", "references"),
])
def test_view_intents(text, kind):
    got = resolve_view(text)
    assert got and got["kind"] == kind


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
