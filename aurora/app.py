"""The FastAPI application: lifespan, middleware, routers, static files."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import os
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from aurora import __version__, access
from aurora.api import mount
from aurora.config import DB_PATH, DEFAULT_MODEL, STATIC_DIR
from aurora import db, scheduler
from aurora.llm import PROVIDERS, ready_providers
from aurora.llm import client as llm_client
from aurora.voice import tts_engine


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #

@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    def masked(env: str) -> str:
        val = os.getenv(env, "").strip()
        if not val:
            return "—"
        return (val[:6] + "…" + val[-4:]) if len(val) > 12 else "(short)"

    live = ready_providers()
    # Build the HTTP clients now rather than inside the first turn: cold TLS
    # handshakes to two providers turned a 2.8s request into a 12s one.
    for pid in live:
        if PROVIDERS[pid]["base_url"]:
            try:
                llm_client(pid)
            except Exception:
                pass
    print(f"[aurora] model={DEFAULT_MODEL}  tts={tts_engine()}  db={DB_PATH}", flush=True)
    for pid, spec in PROVIDERS.items():
        mark = "on " if pid in live else "off"
        print(f"[aurora]   {mark} {spec['label']:<18} {spec['env']}={masked(spec['env'])}",
              flush=True)
    if len(live) < 2:
        missing = [PROVIDERS[p]["keys_url"] for p in PROVIDERS if p not in live]
        print("[aurora]   only one provider configured — add a free key to raise the "
              "daily ceiling: " + ", ".join(missing), flush=True)
    # Aurora's own clock: runs the goals she follows up on by herself.
    clock = asyncio.create_task(scheduler.run_forever()) if scheduler.ENABLED else None
    print(f"[aurora] scheduler {'on' if clock else 'off'}"
          f"  access key {'required' if access.required() else 'off'}", flush=True)
    yield
    if clock:
        clock.cancel()
    db.close()


def create_app() -> FastAPI:
    """Assemble the application: routers first, static files last — the static
    mount is greedy, so anything registered below it would never be reached."""
    app = FastAPI(title="Aurora Multimodal Companion",
                  version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """The access key (when one is set), and a few safe-by-default headers."""
        if not access.allowed(request):
            return JSONResponse({"detail": "Aurora is private. Enter the access key."}, status_code=401)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    mount(app)
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


app = create_app()
