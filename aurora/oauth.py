"""OAuth 2.0 + PKCE workflows for Google/Apple Sign-In and YouTube/Spotify media connectors."""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.parse
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from aurora import db, otp
from aurora.security import decrypt_secret, encrypt_secret, new_token, pkce_challenge

LOGIN_PROVIDERS: Dict[str, Dict[str, Any]] = {
    "google": {
        "id": "google",
        "name": "Google",
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "userinfo_url": "https://www.googleapis.com/oauth2/v2/userinfo",
        "scopes": "openid email profile",
    },
    "apple": {
        "id": "apple",
        "name": "Apple",
        "auth_url": "https://appleid.apple.com/auth/authorize",
        "token_url": "https://appleid.apple.com/auth/token",
        "jwks_url": "https://appleid.apple.com/auth/keys",
        "scopes": "name email",
    },
}

MEDIA_PROVIDERS: Dict[str, Dict[str, Any]] = {
    "youtube": {
        "id": "youtube",
        "name": "YouTube",
        "description": "Link your account so Aurora tailors YouTube playback, saves history, and shows your linked profile.",
        "oauth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "userinfo_url": "https://www.googleapis.com/oauth2/v2/userinfo",
        "client_env": "GOOGLE_CLIENT_ID",
        "secret_env": "GOOGLE_CLIENT_SECRET",
        "scopes": "openid email profile https://www.googleapis.com/auth/youtube.readonly",
        "capabilities": ["Personalized video feed", "Linked account badge", "Direct YouTube continuity"],
    },
    "spotify": {
        "id": "spotify",
        "name": "Spotify / Music",
        "description": "Connect your music account for synced playlists, direct Spotify control, and richer playback.",
        "oauth_url": "https://accounts.spotify.com/authorize",
        "token_url": "https://accounts.spotify.com/api/token",
        "userinfo_url": "https://api.spotify.com/v1/me",
        "client_env": "SPOTIFY_CLIENT_ID",
        "secret_env": "SPOTIFY_CLIENT_SECRET",
        "scopes": "user-read-email user-read-private user-read-playback-state playlist-read-private",
        "capabilities": ["Linked Spotify playback", "Synced account playlists", "Personalized music controls"],
    },
}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# ── Sign-In OAuth (Google & Apple -> allowlist + 6-digit OTP) ───────────────

def login_oauth_configured(provider: str) -> bool:
    p = (provider or "").strip().lower()
    if p == "google":
        return bool(os.getenv("GOOGLE_CLIENT_ID", "").strip() and os.getenv("GOOGLE_CLIENT_SECRET", "").strip())
    if p == "apple":
        cid = os.getenv("APPLE_CLIENT_ID", "").strip()
        if not cid:
            return False
        if os.getenv("APPLE_CLIENT_SECRET", "").strip():
            return True
        return bool(
            os.getenv("APPLE_TEAM_ID", "").strip()
            and os.getenv("APPLE_KEY_ID", "").strip()
            and os.getenv("APPLE_PRIVATE_KEY", "").strip()
        )
    return False


def _apple_client_secret() -> str:
    direct = os.getenv("APPLE_CLIENT_SECRET", "").strip()
    if direct:
        return direct
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    team_id = os.environ["APPLE_TEAM_ID"].strip()
    key_id = os.environ["APPLE_KEY_ID"].strip()
    client_id = os.environ["APPLE_CLIENT_ID"].strip()
    pem = os.environ["APPLE_PRIVATE_KEY"].strip().replace("\\n", "\n")
    priv = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    if not isinstance(priv, ec.EllipticCurvePrivateKey):
        raise ValueError("APPLE_PRIVATE_KEY must be an ES256 EC private key.")
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "ES256", "kid": key_id}, separators=(",", ":")).encode("utf-8"))
    claims = _b64url(
        json.dumps(
            {"iss": team_id, "iat": now, "exp": now + 300, "aud": "https://appleid.apple.com", "sub": client_id},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    der_sig = priv.sign(f"{header}.{claims}".encode("ascii"), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    return f"{header}.{claims}.{_b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def _verify_apple_id_token(id_token: str, jwks: Dict[str, Any], expected_aud: str) -> Dict[str, Any]:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    parts = (id_token or "").split(".")
    if len(parts) != 3:
        raise ValueError("Malformed Apple ID token.")
    header = json.loads(_unb64url(parts[0]))
    claims = json.loads(_unb64url(parts[1]))
    sig = _unb64url(parts[2])
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not kid:
        raise ValueError("Unsupported Apple ID token header.")
    jwk = next((k for k in (jwks.get("keys") or []) if k.get("kid") == kid), None)
    if not jwk or jwk.get("kty") != "RSA":
        raise ValueError("Matching Apple signing key not found.")
    n = int.from_bytes(_unb64url(jwk["n"]), "big")
    e = int.from_bytes(_unb64url(jwk["e"]), "big")
    rsa.RSAPublicNumbers(e, n).public_key().verify(
        sig, f"{parts[0]}.{parts[1]}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
    )
    if claims.get("iss") != "https://appleid.apple.com" or claims.get("aud") != expected_aud:
        raise ValueError("Invalid Apple token issuer or audience.")
    if int(claims.get("exp") or 0) <= int(time.time()):
        raise ValueError("Apple ID token expired.")
    return claims


def start_login_oauth(provider: str, callback_url: str) -> Dict[str, Any]:
    p = (provider or "").strip().lower()
    spec = LOGIN_PROVIDERS.get(p)
    if not spec:
        raise HTTPException(status_code=404, detail="Unknown sign-in provider.")
    if not login_oauth_configured(p):
        needed = (
            "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET"
            if p == "google"
            else "APPLE_CLIENT_ID, APPLE_TEAM_ID, APPLE_KEY_ID, and APPLE_PRIVATE_KEY"
        )
        raise HTTPException(
            status_code=400,
            detail=f"{spec['name']} Sign-In is not configured yet ({needed} in .env). Sign in with your authorized email or mobile number above.",
        )
    state = new_token(24)
    verifier = new_token(32)
    db.users.save_oauth_state(state, 0, f"login:{p}", encrypt_secret(verifier))
    if p == "google":
        params = {
            "client_id": os.environ["GOOGLE_CLIENT_ID"].strip(),
            "redirect_uri": callback_url,
            "response_type": "code",
            "scope": spec["scopes"],
            "state": state,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
    else:
        params = {
            "client_id": os.environ["APPLE_CLIENT_ID"].strip(),
            "redirect_uri": callback_url,
            "response_type": "code",
            "response_mode": "form_post",
            "scope": spec["scopes"],
            "state": state,
        }
    return {"configured": True, "provider": p, "auth_url": spec["auth_url"] + "?" + urllib.parse.urlencode(params)}


def complete_login_oauth(provider: str, code: str, state: str, callback_url: str, *, client_key: str) -> Dict[str, Any]:
    p = (provider or "").strip().lower()
    spec = LOGIN_PROVIDERS.get(p)
    if not spec:
        raise HTTPException(status_code=404, detail="Unknown sign-in provider.")
    if not login_oauth_configured(p):
        raise HTTPException(status_code=400, detail=f"{spec['name']} Sign-In is not configured on this server.")
    saved = db.users.pop_oauth_state(state, f"login:{p}")
    if not saved:
        raise HTTPException(status_code=400, detail="Sign-in session expired or invalid. Try again.")
    verifier = decrypt_secret(saved["verifier"])
    import httpx

    try:
        with httpx.Client(timeout=12) as http:
            if p == "google":
                tok_resp = http.post(
                    spec["token_url"],
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": callback_url,
                        "client_id": os.environ["GOOGLE_CLIENT_ID"].strip(),
                        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"].strip(),
                        "code_verifier": verifier,
                    },
                )
                tok_resp.raise_for_status()
                access_tok = tok_resp.json().get("access_token") or ""
                if not access_tok:
                    raise ValueError("Missing Google access token.")
                prof = http.get(spec["userinfo_url"], headers={"Authorization": f"Bearer {access_tok}"}).json()
                email = str(prof.get("email") or "").strip().lower()
                verified = bool(prof.get("verified_email", True))
            else:
                client_id = os.environ["APPLE_CLIENT_ID"].strip()
                tok_resp = http.post(
                    spec["token_url"],
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": callback_url,
                        "client_id": client_id,
                        "client_secret": _apple_client_secret(),
                    },
                )
                tok_resp.raise_for_status()
                id_token = tok_resp.json().get("id_token") or ""
                if not id_token:
                    raise ValueError("Missing Apple ID token.")
                jwks = http.get(spec["jwks_url"]).json()
                claims = _verify_apple_id_token(id_token, jwks, client_id)
                email = str(claims.get("email") or "").strip().lower()
                verified = claims.get("email_verified", True) in (True, "true", "True", 1, "1")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"{spec['name']} sign-in failed: {str(exc)[:100]}") from exc

    if not email or not verified:
        raise HTTPException(status_code=403, detail=f"{spec['name']} account has no verified email address.")

    code_res = otp.request_verification_code(email, client_key=client_key)
    return {"ok": True, "provider": p, "email": code_res["email"], "delivery": code_res["delivery"]}


# ── Account-Linked Media Connectors (YouTube, Spotify) ──────────────────────

def oauth_configured(provider: str) -> bool:
    spec = MEDIA_PROVIDERS.get(provider)
    if not spec:
        return False
    return bool(os.getenv(spec["client_env"], "").strip() and os.getenv(spec["secret_env"], "").strip())


def connector_states(user_id: Optional[int]) -> List[Dict[str, Any]]:
    linked = {r["provider"]: r for r in db.users.list_media_connectors(user_id)} if user_id else {}
    out: List[Dict[str, Any]] = []
    for pid, spec in MEDIA_PROVIDERS.items():
        row = linked.get(pid)
        connected = bool(row and row.get("status") == "connected" and row.get("enc_token"))
        out.append({
            "provider": pid,
            "name": spec["name"],
            "description": spec["description"],
            "connected": connected,
            "account_email": row["account_email"] if connected else "",
            "account_name": row["account_name"] if connected else "",
            "mode": row["mode"] if connected else None,
            "scopes": (row["scopes"] or "").split() if connected else [],
            "connected_at": row["connected_at"] if connected else None,
            "oauth_configured": oauth_configured(pid),
            "capabilities": spec["capabilities"],
        })
    return out


def connector_map(user_id: Optional[int]) -> Dict[str, Dict[str, Any]]:
    return {c["provider"]: c for c in connector_states(user_id)}


def link_media_account(user_id: int, provider: str, email: str, account_name: str = "") -> Dict[str, Any]:
    if provider not in MEDIA_PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown media connector.")
    clean_email = otp.validate_email(email)
    user = db.users.get_by_id(user_id)
    display = account_name.strip() or (user["name"] if user and user.get("name") else clean_email.split("@", 1)[0])
    spec = MEDIA_PROVIDERS[provider]
    db.users.upsert_media_connector(
        user_id,
        provider,
        account_email=clean_email,
        account_name=display,
        mode="linked",
        enc_token=encrypt_secret(f"aurora-linked:{provider}:{new_token(24)}"),
        enc_refresh="",
        scopes=spec["scopes"],
    )
    return connector_map(user_id)[provider]


def disconnect_media_account(user_id: int, provider: str) -> Dict[str, Any]:
    if provider not in MEDIA_PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown media connector.")
    db.users.delete_media_connector(user_id, provider)
    return connector_map(user_id)[provider]


def start_oauth(user_id: int, provider: str, callback_url: str) -> Dict[str, Any]:
    if provider not in MEDIA_PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown media connector.")
    spec = MEDIA_PROVIDERS[provider]
    if not oauth_configured(provider):
        return {
            "oauth_configured": False,
            "mode": "link_prompt",
            "provider": provider,
            "name": spec["name"],
            "scopes": spec["scopes"].split(),
        }
    state = new_token(24)
    verifier = new_token(32)
    db.users.save_oauth_state(state, user_id, provider, encrypt_secret(verifier))
    params = {
        "client_id": os.environ[spec["client_env"]].strip(),
        "redirect_uri": callback_url,
        "response_type": "code",
        "scope": spec["scopes"],
        "state": state,
        "code_challenge": pkce_challenge(verifier),
        "code_challenge_method": "S256",
    }
    if provider == "youtube":
        params["access_type"] = "offline"
        params["prompt"] = "consent"
    return {
        "oauth_configured": True,
        "mode": "redirect",
        "auth_url": spec["oauth_url"] + "?" + urllib.parse.urlencode(params),
    }


def complete_oauth(provider: str, code: str, state: str, callback_url: str) -> Dict[str, Any]:
    if provider not in MEDIA_PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown media connector.")
    saved = db.users.pop_oauth_state(state, provider)
    if not saved:
        raise HTTPException(status_code=400, detail="OAuth session expired or invalid.")
    spec = MEDIA_PROVIDERS[provider]
    if not oauth_configured(provider):
        raise HTTPException(status_code=400, detail="OAuth credentials are not configured on the server.")
    verifier = decrypt_secret(saved["verifier"])
    import httpx

    try:
        with httpx.Client(timeout=12) as http:
            tok_resp = http.post(
                spec["token_url"],
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": callback_url,
                    "client_id": os.environ[spec["client_env"]].strip(),
                    "client_secret": os.environ[spec["secret_env"]].strip(),
                    "code_verifier": verifier,
                },
            )
            tok_resp.raise_for_status()
            tokens = tok_resp.json()
            access_tok = tokens.get("access_token") or ""
            refresh_tok = tokens.get("refresh_token") or ""
            if not access_tok:
                raise ValueError("Missing access token")
            prof = http.get(spec["userinfo_url"], headers={"Authorization": f"Bearer {access_tok}"}).json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"OAuth exchange failed: {str(exc)[:120]}") from exc

    email = str(prof.get("email") or "").strip()
    name = str(prof.get("name") or prof.get("display_name") or email or spec["name"]).strip()
    db.users.upsert_media_connector(
        int(saved["user_id"]),
        provider,
        account_email=email,
        account_name=name,
        mode="oauth",
        enc_token=encrypt_secret(access_tok),
        enc_refresh=encrypt_secret(refresh_tok),
        scopes=spec["scopes"],
    )
    return connector_map(int(saved["user_id"]))[provider]
