"""Authentication, onboarding, and account-linked media connector routes."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
import urllib.parse

from aurora import accounts, db
from aurora.schemas import (
    AuthLoginRequest,
    EmailCodeRequest,
    EmailVerifyRequest,
    MediaConnectRequest,
    OnboardingRequest,
    ProfileUpdateRequest,
    RegisterRequest,
)

router = APIRouter(tags=["auth"])


def _client_key(request: Request) -> str:
    return (request.client.host if request.client else "") or "local"


def _auth_payload(user: Dict[str, Any], csrf_token: str) -> Dict[str, Any]:
    return {
        "authenticated": True,
        "has_users": db.users.count_users() > 0,
        "csrf_token": csrf_token,
        "user": accounts.public_user(user),
        "media_connectors": accounts.connector_states(int(user["id"])),
    }


@router.get("/api/auth/me")
def me(request: Request) -> Dict[str, Any]:
    """Current authenticated user, CSRF token, and linked media state."""
    ctx = accounts.current_auth(request)
    if not ctx:
        return {
            "authenticated": False,
            "has_users": db.users.count_users() > 0,
            "authorized_only": True,
            "phone_enabled": True,
            "smtp_configured": accounts.smtp_configured(),
            "sms_configured": accounts.sms_configured(),
            "google_oauth_configured": accounts.login_oauth_configured("google"),
            "apple_oauth_configured": accounts.login_oauth_configured("apple"),
            "user": None,
            "media_connectors": accounts.connector_states(None),
        }
    user, sess = ctx
    return _auth_payload(user, sess["csrf_token"])


@router.post("/api/auth/request-code")
def request_code(req: EmailCodeRequest, request: Request) -> Dict[str, Any]:
    """Verify email or mobile is authorized and issue a short-lived 6-digit code."""
    return accounts.request_verification_code(req.target(), client_key=_client_key(request))


@router.post("/api/auth/verify-code")
def verify_code(req: EmailVerifyRequest, request: Request, response: Response) -> Dict[str, Any]:
    """Verify the 6-digit code and establish an authenticated HttpOnly session."""
    user = accounts.verify_verification_code(req.target(), req.code, client_key=_client_key(request))
    _, csrf_token = accounts.set_session_cookies(response, request, int(user["id"]))
    return _auth_payload(user, csrf_token)


@router.get("/api/auth/oauth/{provider}/start")
def login_oauth_start(provider: str, request: Request) -> Dict[str, Any]:
    callback = str(request.url_for("login_oauth_callback", provider=provider))
    return accounts.start_login_oauth(provider, callback)


async def _handle_login_oauth_callback(provider: str, request: Request) -> Response:
    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "")
    oauth_err = request.query_params.get("error", "")
    if request.method == "POST":
        raw_body = (await request.body()).decode("utf-8", errors="ignore")
        form = urllib.parse.parse_qs(raw_body)
        code = (form.get("code") or [code])[0]
        state = (form.get("state") or [state])[0]
        oauth_err = (form.get("error") or [oauth_err])[0]
    if oauth_err:
        return RedirectResponse(
            url="/?" + urllib.parse.urlencode({"auth_error": f"{provider.title()} sign-in cancelled ({oauth_err})."}),
            status_code=302,
        )
    if not code or not state:
        return RedirectResponse(
            url="/?" + urllib.parse.urlencode({"auth_error": "Missing OAuth code or state."}),
            status_code=302,
        )
    callback = str(request.url_for("login_oauth_callback", provider=provider))
    try:
        out = accounts.complete_login_oauth(
            provider,
            code,
            state,
            callback,
            client_key=_client_key(request),
        )
    except HTTPException as exc:
        return RedirectResponse(
            url="/?" + urllib.parse.urlencode({"auth_error": str(exc.detail)}),
            status_code=302,
        )
    return RedirectResponse(
        url="/?"
        + urllib.parse.urlencode(
            {
                "auth_verify": out["email"],
                "auth_provider": out["provider"],
                "auth_delivery": out["delivery"],
            }
        ),
        status_code=302,
    )


@router.get("/api/auth/oauth/{provider}/callback", name="login_oauth_callback")
async def login_oauth_callback_get(provider: str, request: Request) -> Response:
    return await _handle_login_oauth_callback(provider, request)


@router.post("/api/auth/oauth/{provider}/callback", name="login_oauth_callback_post")
async def login_oauth_callback_post(provider: str, request: Request) -> Response:
    return await _handle_login_oauth_callback(provider, request)


@router.post("/api/auth/register")
def register(req: RegisterRequest, request: Request, response: Response) -> Dict[str, Any]:
    user = accounts.register_user(req.email, req.password, name=req.name)
    _, csrf_token = accounts.set_session_cookies(response, request, int(user["id"]))
    return _auth_payload(user, csrf_token)


@router.post("/api/auth/login")
def login(req: AuthLoginRequest, request: Request, response: Response) -> Dict[str, Any]:
    user = accounts.login_user(req.email, req.password, client_key=_client_key(request))
    _, csrf_token = accounts.set_session_cookies(response, request, int(user["id"]))
    return _auth_payload(user, csrf_token)


@router.post("/api/auth/logout")
def logout(request: Request, response: Response) -> Dict[str, Any]:
    user, sess = accounts.require_auth(request, check_csrf=True)
    db.users.delete_session(sess["token_hash"])
    accounts.clear_session_cookies(response)
    return {"ok": True, "user_id": user["id"]}


@router.post("/api/auth/onboarding")
def onboarding(req: OnboardingRequest, request: Request) -> Dict[str, Any]:
    user, sess = accounts.require_auth(request, check_csrf=True)
    updated = accounts.save_onboarding(
        int(user["id"]),
        name=req.name,
        focus=req.focus,
        theme=req.theme,
        effort=req.effort,
        tts=req.tts,
        link_youtube_email=req.link_youtube_email,
        link_spotify_email=req.link_spotify_email,
    )
    return _auth_payload(updated, sess["csrf_token"])


@router.patch("/api/auth/profile")
def update_profile(req: ProfileUpdateRequest, request: Request) -> Dict[str, Any]:
    user, sess = accounts.require_auth(request, check_csrf=True)
    prefs: Dict[str, Any] = {}
    if req.theme:
        prefs["theme"] = req.theme
    if req.effort:
        prefs["effort"] = req.effort
    if req.tts is not None:
        prefs["tts"] = bool(req.tts)
    if req.avatar_hue:
        prefs["avatar_hue"] = req.avatar_hue
    updated = db.users.update_profile(
        int(user["id"]),
        name=req.name,
        focus=req.focus,
        prefs=prefs or None,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="User not found.")
    if req.name and req.name.strip():
        accounts._remember_owner_name(req.name.strip(), user_id=int(user["id"]))
    return _auth_payload(updated, sess["csrf_token"])


@router.get("/api/accounts/connectors")
def list_media_connectors(request: Request) -> Dict[str, Any]:
    ctx = accounts.current_auth(request)
    uid = int(ctx[0]["id"]) if ctx else None
    return {"connectors": accounts.connector_states(uid)}


@router.post("/api/accounts/connectors/{provider}/connect")
def connect_media(provider: str, req: MediaConnectRequest, request: Request) -> Dict[str, Any]:
    user, _ = accounts.require_auth(request, check_csrf=True)
    email = req.email.strip() or user["email"]
    connector = accounts.link_media_account(
        int(user["id"]), provider, email, req.account_name
    )
    return {"ok": True, "connector": connector, "connectors": accounts.connector_states(int(user["id"]))}


@router.post("/api/accounts/connectors/{provider}/disconnect")
@router.delete("/api/accounts/connectors/{provider}")
def disconnect_media(provider: str, request: Request) -> Dict[str, Any]:
    user, _ = accounts.require_auth(request, check_csrf=True)
    connector = accounts.disconnect_media_account(int(user["id"]), provider)
    return {"ok": True, "connector": connector, "connectors": accounts.connector_states(int(user["id"]))}


@router.get("/api/accounts/connectors/{provider}/oauth/start")
def oauth_start(provider: str, request: Request) -> Dict[str, Any]:
    user, _ = accounts.require_auth(request, check_csrf=False)
    callback = str(request.url_for("oauth_callback", provider=provider))
    return accounts.start_oauth(int(user["id"]), provider, callback)


@router.get("/api/accounts/connectors/{provider}/oauth/callback", name="oauth_callback")
def oauth_callback(provider: str, request: Request, code: str = "", state: str = "") -> Response:
    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing OAuth code or state.")
    callback = str(request.url_for("oauth_callback", provider=provider))
    accounts.complete_oauth(provider, code, state, callback)
    return RedirectResponse(url="/?connected=" + provider, status_code=302)
