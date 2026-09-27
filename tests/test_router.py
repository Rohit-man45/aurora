"""Who answers this turn.

The router is the part of an agent most likely to regress quietly: it has no
output of its own, it just quietly sends a question to the wrong specialist.
These cases are the ones that were actually wrong at some point.
"""

from __future__ import annotations

import pytest

from aurora.router import route_expert, urgent_target


@pytest.mark.parametrize("text,expected", [
    # A clear complaint reaches the specialist on the very first turn.
    ("i have a fever", "health"),
    ("i have had a fever since yesterday", "health"),
    ("my knee hurts", "health"),
    ("i have a headache", "health"),
    ("i feel anxious all the time", "mindful"),
    ("explain photosynthesis to me", "teacher"),
    ("how many grams of protein after a workout", "fitness"),
    # Ordinary conversation stays with the all-rounder.
    ("what should i cook tonight", "allrounder"),
    ("tell me about the moon", "allrounder"),
])
def test_front_door(text, expected):
    assert route_expert(text, "allrounder", depth=0)[0] == expected


def test_consultation_is_not_abandoned_for_an_aside():
    """The single worst thing the router can do is walk out of a medical
    history because the person mentioned work in passing."""
    assert route_expert("and work is stressful too", "health", depth=3)[0] == "health"


def test_short_answer_stays_with_the_question_asker():
    assert route_expert("about 38.5", "health", depth=2)[0] == "health"


def test_asking_outright_still_switches():
    assert route_expert("forget that, i want to talk about my training plan",
                        "health", depth=3)[0] == "fitness"


@pytest.mark.parametrize("text,expected", [
    ("i have crushing chest pain and my left arm is numb", "health"),
    ("i can't breathe properly", "health"),
    ("there is no reason to live any more", "mindful"),
    ("my chest of drawers is oak", None),
    ("that film was breathtaking", None),
])
def test_emergencies_override_everything(text, expected):
    assert urgent_target(text) == expected


def test_emergency_beats_the_current_consultation():
    assert route_expert("i think i'm having a stroke", "teacher", depth=9)[0] == "health"


@pytest.mark.parametrize("text", [
    "make me a pdf of the water cycle",
    "make a meme of this",
    "export this as a document",
    "crop this to a square for my profile picture",
])
def test_makers_never_take_the_conversation(text):
    """Asking for a PDF is still talking to Aurora, who asks Quill to write
    it. Routing used to hand the whole session to the document writer
    because 'pdf' scored 5."""
    assert route_expert(text, "allrounder", depth=0)[0] not in ("scribe", "studio")
