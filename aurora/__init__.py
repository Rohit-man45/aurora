"""Aurora — a multimodal voice agent.

The package is layered, and the layers only ever point downwards:

    config                      settings
    db            <- config     one SQLite file, one guarded connection
    llm           <- db         providers, catalogue, failover
    experts / router            who answers this turn
    memory / learning           what it knows, what it has been taught
    skills/*                    what it can do
    tools / planner             the model choosing which skills to use
    prompt                      how the system instruction is assembled
    agent         <- all        the loop: perceive, route, retrieve, act, learn
    api/*         <- agent      the HTTP surface
    app           <- api        the FastAPI application

`aurora.app:app` is the ASGI entry point.
"""

from __future__ import annotations

__version__ = "4.0.0"
