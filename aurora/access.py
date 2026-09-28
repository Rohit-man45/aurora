"""An optional access key, for running Aurora where other people can reach it.

Set AURORA_ACCESS_KEY and every /api/ route needs the key: the page asks for
it once, the server checks it and sets a cookie, and that cookie is what is
checked from then on. Unset (the default, for running on your own machine),
nothing changes. The page's own files stay public; they hold no data.
"""

from __future__ import annotations

import hashlib
import hmac

from fastapi import Request

from aurora import config

COOKIE = "aurora_access"
COOKIE_DAYS = 30
OPEN_PATHS = ("/api/health", "/api/login")     # needed before you have signed in


def required() -> bool:
    return bool(config.ACCESS_KEY)


def token() -> str:
    """What the cookie holds: derived from the key, so the key itself is
    never stored in the browser."""
    return hashlib.sha256(("aurora-access:" + config.ACCESS_KEY).encode()).hexdigest()


def key_matches(key: str) -> bool:
    return required() and hmac.compare_digest(key.strip().encode(), config.ACCESS_KEY.encode())


def signed_in(request: Request) -> bool:
    if not required():
        return True
    return hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), token().encode())


def allowed(request: Request) -> bool:
    """Whether this request may go through."""
    path = request.url.path
    return not path.startswith("/api/") or path in OPEN_PATHS or signed_in(request)
