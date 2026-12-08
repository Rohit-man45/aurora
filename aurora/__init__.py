"""Aurora — a multimodal voice agent.

The package is layered, and the layers only ever point downwards:

    config                      settings
    db            <- config     one SQLite file, guarded connections, per-user isolation
    security                    scrypt hashes, Fernet secrets, PKCE, token digests, rate limits
    otp / oauth   <- security   allowlists, 6-digit SMTP/SMS/console OTP, Google/Apple/media OAuth
    accounts      <- otp/oauth  HttpOnly sessions, CSRF checks, onboarding, profile façade
    llm           <- db         providers, catalogue, failover
    experts / router            who answers this turn
    memory / learning           what it knows, what it has been taught
    skills/*                    what it can do
    tools / planner             the model choosing which skills to use
    prompt                      how the system instruction is assembled
    agent         <- all        the loop: perceive, shortcut, route, retrieve, compose, act, learn
    api/*         <- agent      thin HTTP routers (auth, chat, speech, vision, sessions, ...)
    app           <- api        FastAPI app, auth/CSRF middleware, static mount
"""

from __future__ import annotations

__version__ = "4.0.0"
