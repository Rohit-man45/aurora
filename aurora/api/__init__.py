"""HTTP surface, grouped by concern. Each module owns one router.

    system  readiness, models, experts
    chat    a turn, a streamed turn, speech
    skills  vision, viewer, library, reminders, standing advice
    mind    memories, rules, signals, sessions, history
"""

from __future__ import annotations

from fastapi import FastAPI

from aurora.api import chat, mind, skills, system

ROUTERS = (system.router, chat.router, skills.router, mind.router)


def mount(app: FastAPI) -> None:
    for router in ROUTERS:
        app.include_router(router)
