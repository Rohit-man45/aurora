"""The HTTP API: one small router per feature.

    system     health, models, experts, skills
    chat       a turn, a streamed turn, a turn with a file, the trace
    speech     text to speech
    vision     describe, read, detect, locate
    player     the music and YouTube player
    files      files the agents made, and GIFs
    library    documents kept for later
    reminders  reminders
    goals      follow-ups Aurora runs by herself, and their check-ins
    connectors outside services you switch on, like web search
    standing   the standing-advice ledger
    sessions   past conversations, search, handover notes
    memory     long-term memories
    learning   feedback and the learned rules
"""

from __future__ import annotations

from fastapi import FastAPI

from aurora.api import (
    auth,
    chat,
    connectors,
    files,
    goals,
    learning,
    library,
    memory,
    player,
    reminders,
    sessions,
    speech,
    standing,
    system,
    vision,
)

ROUTERS = [
    auth.router, system.router, chat.router, speech.router, vision.router, player.router,
    files.router, library.router, reminders.router, goals.router, connectors.router,
    standing.router,
    sessions.router, memory.router, learning.router,
]


def mount(app: FastAPI) -> None:
    for router in ROUTERS:
        app.include_router(router)
