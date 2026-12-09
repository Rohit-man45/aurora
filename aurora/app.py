"""The FastAPI application: lifespan, middleware, routers, static files."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
import os
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from aurora import __version__, access, accounts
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
    try:
        db.users.purge_expired_auth_rows()
    except Exception:
        pass
    try:
        accounts.ensure_bootstrap_user()
    except Exception:
        pass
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
    for mod_name, attr in (
        ("aurora.skills.web", "_HTTP_POOL"),
        ("aurora.skills.media", "_MEDIA_HTTP"),
        ("aurora.skills.references", "_REF_HTTP"),
    ):
        try:
            mod = __import__(mod_name, fromlist=[attr])
            pool = getattr(mod, attr, None)
            if pool is not None:
                pool.close()
                setattr(mod, attr, None)
        except Exception:
            pass
    db.close()


def create_app() -> FastAPI:
    """Assemble the application: routers first, static files last — the static
    mount is greedy, so anything registered below it would never be reached."""
    app = FastAPI(title="Aurora Multimodal Companion",
                  version=__version__, lifespan=lifespan)
    cors_origins = [
        o.strip() for o in os.getenv("AURORA_CORS_ORIGINS", "").split(",") if o.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_origin_regex=None if cors_origins else r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=bool(cors_origins),
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    OPEN_WHEN_ACCOUNTS_EXIST = {
        "/api/health",
        "/api/login",
        "/api/auth/me",
        "/api/auth/request-code",
        "/api/auth/verify-code",
        "/api/auth/register",
        "/api/auth/login",
        "/api/auth/logout",
    }
    CSRF_EXEMPT_MUTATIONS = {
        "/api/login",
        "/api/auth/request-code",
        "/api/auth/verify-code",
        "/api/auth/register",
        "/api/auth/login",
    }

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """Access key (when set), account auth gate (when accounts exist), CSRF, and safe headers."""
        if not access.allowed(request):
            return JSONResponse({"detail": "Aurora is private. Enter the access key."}, status_code=401)
        path = request.url.path
        auth_ctx = accounts.current_auth(request) if path.startswith("/api/") else None
        if (
            path.startswith("/api/")
            and path not in OPEN_WHEN_ACCOUNTS_EXIST
            and not path.startswith("/api/auth/oauth/")
            and not path.endswith("/oauth/callback")
            and db.users.count_users() > 0
            and not auth_ctx
        ):
            return JSONResponse({"detail": "Sign in to continue."}, status_code=401)
        if (
            auth_ctx
            and request.method in ("POST", "PUT", "PATCH", "DELETE")
            and path.startswith("/api/")
            and path not in CSRF_EXEMPT_MUTATIONS
            and not path.startswith("/api/auth/oauth/")
        ):
            _, sess = auth_ctx
            sent = (request.headers.get(accounts.CSRF_HEADER) or "").strip()
            if not sent or not hmac.compare_digest(sent.encode("utf-8"), sess["csrf_token"].encode("utf-8")):
                return JSONResponse({"detail": "Invalid or missing CSRF token."}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path.endswith((".js", ".css", ".html")) or request.url.path == "/":
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    mount(app)
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


app = create_app()
