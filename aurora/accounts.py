"""Owner accounts, secure HttpOnly cookie sessions, CSRF checks, and onboarding.

Delegates OTP/allowlist logic to `aurora.otp` and OAuth workflows to `aurora.oauth`,
re-exporting their public helpers cleanly for callers and tests.
"""

from __future__ import annotations

import hmac
import json
import os
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException, Request, Response

from aurora import db
from aurora.oauth import (  # noqa: F401
    LOGIN_PROVIDERS,
    MEDIA_PROVIDERS,
    complete_login_oauth,
    complete_oauth,
    connector_map,
    connector_states,
    disconnect_media_account,
    link_media_account,
    login_oauth_configured,
    oauth_configured,
    start_login_oauth,
    start_oauth,
)
from aurora.otp import (  # noqa: F401
    authorized_patterns,
    authorized_phone_patterns,
    is_email_authorized,
    is_phone_authorized,
    normalize_phone,
    parse_identifier,
    request_email_code,
    request_verification_code,
    require_authorized_email,
    require_authorized_target,
    sms_configured,
    smtp_configured,
    validate_email,
    verify_email_code,
    verify_verification_code,
)
from aurora.security import (
    check_rate_limit,
    clear_auth_failures,
    hash_password,
    new_token,
    record_auth_failure,
    token_digest,
    verify_password,
)

SESSION_COOKIE = "aurora_session"
CSRF_COOKIE = "aurora_csrf"
CSRF_HEADER = "x-aurora-csrf"
SESSION_DAYS = 30

# Precomputed valid scrypt hash used solely to equalize timing on unknown-email logins.
_DUMMY_HASH = hash_password("aurora-timing-equalizer-placeholder")


def public_user(row: Dict[str, Any]) -> Dict[str, Any]:
    """Serialize safe public account fields (never secrets or password hashes)."""
    try:
        prefs = json.loads(row.get("prefs_json") or "{}")
    except Exception:
        prefs = {}
    phone = row.get("phone") or ""
    email = row["email"]
    return {
        "id": row["id"],
        "email": email,
        "phone": phone,
        "contact": phone or email,
        "name": row.get("name") or "",
        "onboarded": bool(row.get("onboarded")),
        "focus": row.get("focus") or "",
        "preferences": prefs,
    }


def _remember_owner_name(name: str, user_id: Optional[int] = None) -> None:
    clean = (name or "").strip()
    if not clean:
        return
    try:
        rows = db.memories.live("allrounder", user_id=user_id)
        existing = next(
            (r for r in rows if (r.get("source") == "profile" or r["text"].startswith("Owner's name is "))),
            None,
        )
        fact = f"Owner's name is {clean}."
        if existing:
            if existing["text"] == fact:
                db.memories.reinforce(existing["id"])
                return
            nid = db.memories.add("allrounder", "fact", fact, None, "profile", needs_review=False, user_id=user_id)
            db.memories.apply_review("allrounder", [], [(nid, existing["id"])], user_id=user_id)
        else:
            db.memories.add("allrounder", "fact", fact, None, "profile", needs_review=False, user_id=user_id)
    except Exception:
        pass


def current_user_id(request: Request) -> Optional[int]:
    ctx = current_auth(request)
    return int(ctx[0]["id"]) if ctx else None


def current_auth(request: Request) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Return (user_row, session_row) for a valid HttpOnly session cookie, else None."""
    raw = request.cookies.get(SESSION_COOKIE, "")
    if not raw or len(raw) < 20:
        return None
    sess = db.users.get_session(token_digest(raw))
    if not sess:
        return None
    user = db.users.get_by_id(int(sess["user_id"]))
    if not user:
        db.users.delete_session(sess["token_hash"])
        return None
    return user, sess


def require_auth(request: Request, *, check_csrf: bool = True) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    ctx = current_auth(request)
    if not ctx:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    user, sess = ctx
    if check_csrf:
        sent = (request.headers.get(CSRF_HEADER) or "").strip()
        if not sent or not hmac.compare_digest(sent.encode("utf-8"), sess["csrf_token"].encode("utf-8")):
            raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")
    return user, sess


def request_is_https(request: Request) -> bool:
    """Detect direct HTTPS or TLS terminated at a reverse proxy (X-Forwarded-Proto)."""
    if request.url.scheme == "https":
        return True
    fwd = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return fwd == "https"


def client_ip(request: Request) -> str:
    """Resolve the caller's IP address, respecting X-Forwarded-For behind a proxy."""
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if fwd:
        return fwd[:64]
    return ((request.client.host if request.client else "") or "local")[:64]


def set_session_cookies(response: Response, request: Request, user_id: int) -> Tuple[str, str]:
    raw_token = new_token(32)
    csrf_token = new_token(24)
    db.users.create_session(token_digest(raw_token), user_id, csrf_token, days=SESSION_DAYS)
    is_https = request_is_https(request)
    response.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        max_age=SESSION_DAYS * 86400,
        httponly=False,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return raw_token, csrf_token


def clear_session_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


def register_user(email: str, password: str, *, name: str = "") -> Dict[str, Any]:
    clean_email = require_authorized_email(email)
    if len(password or "") < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters.")
    if db.users.get_by_email(clean_email):
        raise HTTPException(status_code=409, detail="An account with that email already exists.")
    user = db.users.create_user(clean_email, hash_password(password), name=name[:80])
    if name.strip():
        _remember_owner_name(name.strip(), user_id=int(user["id"]))
    return user


def login_user(email: str, password: str, *, client_key: str) -> Dict[str, Any]:
    clean_email = require_authorized_email(email)
    rate_key = f"login:{client_key}:{clean_email}"
    if not check_rate_limit(rate_key):
        raise HTTPException(status_code=429, detail="Too many sign-in attempts. Wait a few minutes and try again.")
    user = db.users.get_by_email(clean_email)
    stored = user["pw_hash"] if user else _DUMMY_HASH
    ok = verify_password(password or "", stored)
    if not user or not ok:
        record_auth_failure(rate_key)
        if not user and db.users.count_users() == 0:
            raise HTTPException(
                status_code=401,
                detail="No account exists on this server yet — click Create account to set one up.",
            )
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    clear_auth_failures(rate_key)
    return user


def ensure_bootstrap_user() -> Optional[Dict[str, Any]]:
    """Optionally seed an owner/demo account from env vars on ephemeral hosts (e.g., Render Free)."""
    raw_email = os.getenv("AURORA_DEFAULT_EMAIL", "").strip()
    raw_pw = os.getenv("AURORA_DEFAULT_PASSWORD", "")
    if not raw_email or len(raw_pw) < 8:
        return None
    clean_email = validate_email(raw_email)
    existing = db.users.get_by_email(clean_email)
    if existing:
        return existing
    name = os.getenv("AURORA_DEFAULT_NAME", "").strip()[:80]
    focus = os.getenv("AURORA_DEFAULT_FOCUS", "").strip()[:200]
    user = db.users.create_user(clean_email, hash_password(raw_pw), name=name)
    if name:
        db.users.update_profile(int(user["id"]), name=name, onboarded=True, focus=focus or "Everyday companion")
        _remember_owner_name(name, user_id=int(user["id"]))
        user = db.users.get_by_id(int(user["id"])) or user
    print(f"[aurora-auth] Bootstrapped default account: {clean_email}", flush=True)
    return user


def save_onboarding(
    user_id: int,
    *,
    name: str,
    focus: str = "",
    theme: Optional[str] = None,
    effort: Optional[str] = None,
    tts: Optional[bool] = None,
    link_youtube_email: str = "",
    link_spotify_email: str = "",
) -> Dict[str, Any]:
    clean_name = (name or "").strip()[:80]
    if not clean_name:
        raise HTTPException(status_code=400, detail="Please tell Aurora your name.")
    prefs: Dict[str, Any] = {}
    if theme:
        prefs["theme"] = theme
    if effort:
        prefs["effort"] = effort
    if tts is not None:
        prefs["tts"] = bool(tts)
    updated = db.users.update_profile(
        user_id,
        name=clean_name,
        onboarded=True,
        focus=focus[:200],
        prefs=prefs,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="User not found.")
    _remember_owner_name(clean_name, user_id=user_id)
    if link_youtube_email.strip():
        link_media_account(user_id, "youtube", link_youtube_email.strip(), clean_name)
    if link_spotify_email.strip():
        link_media_account(user_id, "spotify", link_spotify_email.strip(), clean_name)
    return updated
