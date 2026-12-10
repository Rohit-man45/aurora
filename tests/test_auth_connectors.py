"""Authentication, onboarding, owner identity, and media connector security tests."""

from __future__ import annotations

import urllib.parse
import uuid

import pytest

from aurora import accounts, db, oauth, otp, prompt, security


def _unique_email(tag: str) -> str:
    return f"{tag}-{uuid.uuid4().hex[:8]}@aurora.local"


def _csrf(client, payload: dict | None = None) -> dict[str, str]:
    tok = (payload or {}).get("csrf_token") or client.cookies.get(accounts.CSRF_COOKIE, "")
    return {"X-Aurora-CSRF": tok}


@pytest.fixture(autouse=True)
def _clean_cookies_and_users(client):
    client.cookies.clear()
    yield
    client.cookies.clear()
    # Keep the test database free of registered accounts so earlier/later
    # anonymous endpoint tests continue exercising open local mode cleanly.
    from aurora.db.core import run
    for tbl in (
        "oauth_states",
        "media_connectors",
        "auth_sessions",
        "email_verifications",
        "authorized_emails",
        "authorized_phones",
        "user_connectors",
        "users",
        "chat_sessions",
        "conversation_history",
        "memories",
        "reminders",
        "goals",
        "documents",
        "standing_advice",
        "agent_rules",
        "learning_signals",
    ):
        if tbl in (
            "oauth_states",
            "media_connectors",
            "auth_sessions",
            "email_verifications",
            "authorized_emails",
            "authorized_phones",
            "user_connectors",
            "users",
        ):
            run(f"DELETE FROM {tbl}")
        else:
            run(f"DELETE FROM {tbl} WHERE user_id IS NOT NULL")


def test_scrypt_fernet_and_pkce_primitives():
    pw_hash = security.hash_password("aurora-secret-pass")
    assert pw_hash.startswith("scrypt$")
    assert security.verify_password("aurora-secret-pass", pw_hash)
    assert not security.verify_password("wrong-pass", pw_hash)
    assert not security.verify_password("aurora-secret-pass", "bad$hash")

    secret = "ya29.super-secret-oauth-token"
    enc = security.encrypt_secret(secret)
    assert enc and secret not in enc
    assert security.decrypt_secret(enc) == secret
    assert security.decrypt_secret("not-valid-fernet") == ""

    challenge = security.pkce_challenge("verifier-example-token")
    assert "=" not in challenge and len(challenge) == 43


def test_register_login_hashed_sessions_csrf_and_rate_limit(client, monkeypatch):
    monkeypatch.setenv("AURORA_AUTHORIZED_EMAILS", "*@aurora.local")
    bad = client.post("/api/auth/register", json={"email": "bad-email", "password": "password123", "name": "Test"})
    assert bad.status_code == 400

    # Unauthorized external email must be blocked even on password routes.
    blocked_email = client.post("/api/auth/register", json={"email": "stranger@gmail.com", "password": "StrongPassword99!", "name": "Stranger"})
    assert blocked_email.status_code == 403

    short_pw = client.post("/api/auth/register", json={"email": _unique_email("short"), "password": "123", "name": "Test"})
    assert short_pw.status_code == 400

    email = _unique_email("owner")
    reg = client.post("/api/auth/register", json={"email": email, "password": "StrongPassword99!", "name": "Riya"})
    assert reg.status_code == 200
    body = reg.json()
    assert body["authenticated"] is True
    assert body["user"]["email"] == email
    assert body["user"]["name"] == "Riya"
    assert body["user"]["onboarded"] is False

    # Cookies must include HttpOnly session + CSRF token, never storing raw session token in SQLite.
    set_cookies = reg.headers.get_list("set-cookie")
    sess_cookie_hdr = next(h for h in set_cookies if h.startswith(accounts.SESSION_COOKIE + "="))
    assert "httponly" in sess_cookie_hdr.lower()
    assert "samesite=lax" in sess_cookie_hdr.lower()

    raw_session_tok = client.cookies.get(accounts.SESSION_COOKIE)
    assert raw_session_tok
    assert db.users.get_session(raw_session_tok) is None
    stored_sess = db.users.get_session(security.token_digest(raw_session_tok))
    assert stored_sess and stored_sess["user_id"] == body["user"]["id"]

    # Duplicate registration fails cleanly.
    dup = client.post("/api/auth/register", json={"email": email, "password": "StrongPassword99!", "name": "Riya"})
    assert dup.status_code == 409

    # Mutating endpoints reject missing or forged CSRF tokens with 403.
    assert client.post("/api/auth/onboarding", json={"name": "Riya"}).status_code == 403
    assert client.patch(
        "/api/auth/profile",
        json={"name": "Riya Updated"},
        headers={"X-Aurora-CSRF": "wrong-token"},
    ).status_code == 403
    assert client.post("/api/accounts/connectors/youtube/connect", json={"email": email}).status_code == 403
    assert client.post("/api/auth/logout").status_code == 403

    # Logout invalidates session row.
    out = client.post("/api/auth/logout", headers=_csrf(client, body))
    assert out.status_code == 200
    assert db.users.get_session(security.token_digest(raw_session_tok)) is None
    assert client.get("/api/auth/me").json()["authenticated"] is False

    # Unauthenticated protected calls fail with 401.
    assert client.post("/api/auth/onboarding", json={"name": "X"}).status_code == 401
    assert client.post("/api/accounts/connectors/spotify/connect", json={"email": email}).status_code == 401

    # Brute-force limiter kicks in after 12 failures.
    for _ in range(12):
        fail = client.post("/api/auth/login", json={"email": email, "password": "WrongPassword!"})
        assert fail.status_code == 401
    blocked = client.post("/api/auth/login", json={"email": email, "password": "StrongPassword99!"})
    assert blocked.status_code == 429

    # Clear limiter bucket and verify fresh sign-in rotates session token.
    security.clear_auth_failures(f"login:testclient:{email}")
    ok = client.post("/api/auth/login", json={"email": email, "password": "StrongPassword99!"})
    assert ok.status_code == 200
    new_raw = client.cookies.get(accounts.SESSION_COOKIE)
    assert new_raw and new_raw != raw_session_tok


def test_onboarding_persists_owner_identity_across_sessions(client, monkeypatch):
    monkeypatch.setenv("AURORA_AUTHORIZED_EMAILS", "*@aurora.local")
    email = _unique_email("onb")
    reg = client.post("/api/auth/register", json={"email": email, "password": "AuroraPassword1!", "name": "Temp"})
    assert reg.status_code == 200
    csrf = _csrf(client, reg.json())

    onb = client.post(
        "/api/auth/onboarding",
        headers=csrf,
        json={
            "name": "Aarav",
            "focus": "Music & Deep Work",
            "theme": "light",
            "effort": "deep",
            "tts": True,
            "link_youtube_email": "aarav.yt@gmail.com",
            "link_spotify_email": "aarav.music@gmail.com",
        },
    )
    assert onb.status_code == 200
    data = onb.json()
    assert data["user"]["name"] == "Aarav"
    assert data["user"]["onboarded"] is True
    assert data["user"]["focus"] == "Music & Deep Work"
    assert data["user"]["preferences"]["theme"] == "light"
    assert data["user"]["preferences"]["effort"] == "deep"

    by_id = {x["provider"]: x for x in data["media_connectors"]}
    assert by_id["youtube"]["connected"] is True
    assert by_id["youtube"]["account_email"] == "aarav.yt@gmail.com"
    assert by_id["spotify"]["connected"] is True
    assert by_id["spotify"]["account_email"] == "aarav.music@gmail.com"

    # Verify owner name saved as profile memory for that user and included in prompt instruction.
    mem_texts = [m["text"] for m in db.memories.live("allrounder", user_id=data["user"]["id"])]
    assert "Owner's name is Aarav." in mem_texts

    sys_prompt = prompt.build_system_instruction(
        rules=[],
        user_name="Aarav",
        user_focus="Music & Deep Work",
        connected_accounts=accounts.connector_map(data["user"]["id"]),
    )
    assert "OWNER IDENTITY: You are speaking with your owner, Aarav." in sys_prompt
    assert "LINKED MEDIA ACCOUNTS:" in sys_prompt
    assert "aarav.yt@gmail.com" in sys_prompt
    assert "aarav.music@gmail.com" in sys_prompt

    # Sign out, clear cookies (simulating fresh session), and sign back in.
    assert client.post("/api/auth/logout", headers=csrf).status_code == 200
    client.cookies.clear()

    again = client.post("/api/auth/login", json={"email": email, "password": "AuroraPassword1!"})
    assert again.status_code == 200
    me = client.get("/api/auth/me").json()
    assert me["authenticated"] is True
    assert me["user"]["name"] == "Aarav"
    assert me["user"]["onboarded"] is True
    conns = {x["provider"]: x for x in me["media_connectors"]}
    assert conns["youtube"]["connected"] is True
    assert conns["spotify"]["connected"] is True

    # Updating profile preferences (including avatar_hue and tts) persists cleanly.
    upd = client.patch(
        "/api/auth/profile",
        headers=_csrf(client, again.json()),
        json={"name": "Aarav V", "focus": "Research & coding", "effort": "medium", "tts": False, "avatar_hue": "ocean"},
    )
    assert upd.status_code == 200
    u2 = upd.json()["user"]
    assert u2["name"] == "Aarav V"
    assert u2["focus"] == "Research & coding"
    assert u2["preferences"]["effort"] == "medium"
    assert u2["preferences"]["tts"] is False
    assert u2["preferences"]["avatar_hue"] == "ocean"


def test_media_connectors_encrypted_oauth_pkce_and_clean_disconnect_fallback(client, monkeypatch):
    monkeypatch.setenv("AURORA_AUTHORIZED_EMAILS", "*@aurora.local")
    from aurora.skills import media

    monkeypatch.setattr(
        media,
        "itunes_lookup",
        lambda query: {
            "id": 101,
            "title": "Midnight Rain",
            "artist": "Aurora Artist",
            "album": "Night Drive",
            "art": "https://example.com/art.jpg",
            "preview_url": "https://example.com/preview.m4a",
            "source_url": "https://music.apple.com/track/101",
            "source": "itunes",
            "duration_ms": 210000,
        },
    )
    monkeypatch.setattr(
        media,
        "youtube_search",
        lambda query, limit=5: [{
            "id": "dQw4w9WgXcQ",
            "title": "Sample Video",
            "channel": "Sample Channel",
            "thumb": "https://example.com/thumb.jpg",
            "duration": "3:32",
            "source": "youtube",
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        }],
    )

    email = _unique_email("media")
    reg = client.post("/api/auth/register", json={"email": email, "password": "AuroraPassword2!", "name": "Mira"})
    assert reg.status_code == 200
    uid = reg.json()["user"]["id"]
    csrf = _csrf(client, reg.json())

    # Without OAuth env keys, oauth/start prompts inline account linking safely.
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    start_prompt = client.get("/api/accounts/connectors/youtube/oauth/start")
    assert start_prompt.status_code == 200
    assert start_prompt.json()["mode"] == "link_prompt"

    # With OAuth env keys configured, oauth/start generates PKCE S256 redirect URL & saves state nonce.
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-google-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-google-client-secret")
    start_redirect = client.get("/api/accounts/connectors/youtube/oauth/start").json()
    assert start_redirect["mode"] == "redirect"
    parsed = urllib.parse.urlparse(start_redirect["auth_url"])
    qs = urllib.parse.parse_qs(parsed.query)
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["client_id"] == ["test-google-client-id"]
    assert db.users.pop_oauth_state(qs["state"][0], "youtube") is not None

    # Connect both Spotify & YouTube using authenticated encrypted token storage.
    conn_sp = client.post(
        "/api/accounts/connectors/spotify/connect",
        headers=csrf,
        json={"email": "mira.spotify@example.com", "account_name": "Mira Spotify"},
    )
    conn_yt = client.post(
        "/api/accounts/connectors/youtube/connect",
        headers=csrf,
        json={"email": "mira.yt@example.com", "account_name": "Mira YouTube"},
    )
    assert conn_sp.status_code == 200 and conn_yt.status_code == 200

    # Ensure DB rows encrypt tokens cleanly & API payloads never leak tokens.
    raw_rows = {r["provider"]: r for r in db.users.list_media_connectors(uid)}
    assert "aurora-linked:" not in raw_rows["spotify"]["enc_token"]
    assert security.decrypt_secret(raw_rows["spotify"]["enc_token"]).startswith("aurora-linked:spotify:")
    assert "enc_token" not in conn_sp.json()["connector"]

    # Connected views attach linked account badge metadata.
    m_view = client.get("/api/view/music", params={"q": "midnight rain"})
    y_view = client.get("/api/view/youtube", params={"q": "sample video"})
    y_payload = media.view_payload({"kind": "youtube", "query": "sample video"}, user_id=uid)
    assert m_view.status_code == 200 and m_view.json()["account"]["email"] == "mira.spotify@example.com"
    assert y_view.status_code == 200 and y_payload["account"]["email"] == "mira.yt@example.com"

    # Existing /api/connectors web search endpoint must stay intact.
    assert [x["id"] for x in client.get("/api/connectors").json()] == ["web"]

    # Disconnecting immediately revokes token rows and falls back cleanly to standalone players.
    disc_sp = client.post("/api/accounts/connectors/spotify/disconnect", headers=csrf)
    disc_yt = client.delete("/api/accounts/connectors/youtube", headers=csrf)
    assert disc_sp.status_code == 200 and disc_sp.json()["connector"]["connected"] is False
    assert disc_yt.status_code == 200 and disc_yt.json()["connector"]["connected"] is False
    assert db.users.list_media_connectors(uid) == []

    m_fallback = client.get("/api/view/music", params={"q": "midnight rain"})
    y_fallback = media.view_payload({"kind": "youtube", "query": "sample video"}, user_id=uid)
    assert m_fallback.status_code == 200
    assert m_fallback.json()["kind"] == "music"
    assert m_fallback.json().get("account") is None
    assert y_fallback["kind"] == "youtube"
    assert y_fallback.get("account") is None


def test_multi_account_history_isolation_and_preauth_api_gate(client, monkeypatch):
    monkeypatch.setenv("AURORA_AUTHORIZED_EMAILS", "*@aurora.local")
    # Account A registers and creates private chat, reminder, memory, and rule data.
    email_a = _unique_email("alice")
    reg_a = client.post("/api/auth/register", json={"email": email_a, "password": "AlicePassword1!", "name": "Alice"})
    assert reg_a.status_code == 200
    csrf_a = _csrf(client, reg_a.json())

    # Mutating workspace endpoints must enforce CSRF for authenticated sessions.
    assert client.post("/api/chat/stream", json={"text": "hi"}).status_code == 403
    assert client.put("/api/connectors/web", json={"enabled": True}).status_code == 403

    chat_a = client.post("/api/chat/stream", headers=csrf_a, json={"text": "remind me to drink water in 10 minutes", "session_id": "sess-alice-1"})
    assert chat_a.status_code == 200
    mem_a = client.post("/api/memory", headers=csrf_a, json={"text": "Alice prefers morning runs."})
    assert mem_a.status_code == 200
    rule_a = client.post("/api/feedback", headers=csrf_a, json={"last_user_message": "hi", "last_ai_response": "hello", "user_correction": "Keep answers concise."})
    assert rule_a.status_code == 200
    assert client.put("/api/connectors/web", headers=csrf_a, json={"enabled": True}).status_code == 200

    assert len(client.get("/api/sessions").json()) == 1
    assert len(client.get("/api/reminders").json()["reminders"]) == 1
    assert any("morning runs" in m["text"] for m in client.get("/api/memory").json()["memories"])
    assert len(client.get("/api/rules").json()) >= 1
    assert client.get("/api/connectors").json()[0]["enabled"] is True

    # Logout: while unauthenticated and accounts exist, private endpoints reject with 401.
    assert client.post("/api/auth/logout", headers=csrf_a).status_code == 200
    client.cookies.clear()
    for method, path in (
        ("GET", "/api/sessions"),
        ("GET", "/api/memory"),
        ("GET", "/api/reminders"),
        ("GET", "/api/tts?text=hello"),
        ("POST", "/api/chat"),
        ("POST", "/api/chat/stream"),
    ):
        resp = client.get(path) if method == "GET" else client.post(path, json={"text": "hi"})
        assert resp.status_code == 401, (method, path, resp.status_code)

    # Account B signs up fresh and must start with completely empty history, reminders, memories, connectors, and rules.
    email_b = _unique_email("bob")
    reg_b = client.post("/api/auth/register", json={"email": email_b, "password": "BobPassword1!", "name": "Bob"})
    assert reg_b.status_code == 200
    assert client.get("/api/sessions").json() == []
    assert client.get("/api/history").json() == []
    assert client.get("/api/search", params={"q": "water"}).json()["hits"] == []
    assert client.get("/api/reminders").json()["reminders"] == []
    assert client.get("/api/rules").json() == []
    assert client.get("/api/standing").json()["items"] == []
    assert client.get("/api/library").json()["documents"] == []
    assert client.get("/api/connectors").json()[0]["enabled"] is False
    b_mems = [m["text"] for m in client.get("/api/memory").json()["memories"]]
    assert all("Alice" not in t for t in b_mems)
    assert client.get("/api/sessions/sess-alice-1").status_code == 404


def test_authorized_email_only_and_6_digit_verification_flow(client, monkeypatch):
    allowed_email = "owner@aurora.local"
    monkeypatch.setenv("AURORA_AUTHORIZED_EMAILS", allowed_email)
    monkeypatch.delenv("SMTP_HOST", raising=False)

    # Unauthorized email is strictly rejected before issuing or verifying any code.
    unauth_req = client.post("/api/auth/request-code", json={"email": "outsider@gmail.com"})
    assert unauth_req.status_code == 403
    assert client.post("/api/auth/verify-code", json={"email": "outsider@gmail.com", "code": "123456"}).status_code == 403

    # Authorized email receives a hashed 6-digit verification code (never echoed in HTTP JSON).
    captured_codes = []
    orig_save = db.users.save_email_code

    def spy_save(email, code_hash, *, ttl_minutes=10):
        return orig_save(email, code_hash, ttl_minutes=ttl_minutes)

    monkeypatch.setattr(otp.secrets, "randbelow", lambda n: 234567)
    monkeypatch.setattr(db.users, "save_email_code", spy_save)

    req_ok = client.post("/api/auth/request-code", json={"email": allowed_email})
    assert req_ok.status_code == 200
    body = req_ok.json()
    assert body["ok"] is True
    assert body["email"] == allowed_email
    assert body["delivery"] == "console"
    assert "334567" not in req_ok.text

    saved_row = db.users.get_email_code(allowed_email)
    assert saved_row and saved_row["code_hash"] != "334567"

    # Wrong guesses fail and lock after 5 attempts.
    bad_ver = client.post("/api/auth/verify-code", json={"email": allowed_email, "code": "000000"})
    assert bad_ver.status_code == 401

    # Valid code verifies, provisions the user once, sets HttpOnly session + CSRF cookies, and consumes the code.
    good_ver = client.post("/api/auth/verify-code", json={"email": allowed_email, "code": "334567"})
    assert good_ver.status_code == 200
    vdata = good_ver.json()
    assert vdata["authenticated"] is True
    assert vdata["user"]["email"] == allowed_email
    assert vdata["user"]["onboarded"] is False
    assert client.cookies.get(accounts.SESSION_COOKIE)
    assert db.users.get_email_code(allowed_email) is None

    # Replay of same code fails.
    assert client.post("/api/auth/verify-code", json={"email": allowed_email, "code": "334567"}).status_code == 401


def test_mobile_number_and_google_apple_oauth_with_otp_verification(client, monkeypatch):
    import base64
    import json
    import time
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

    monkeypatch.setenv("AURORA_AUTHORIZED_EMAILS", "allowed@aurora.local")
    monkeypatch.setenv("AURORA_AUTHORIZED_PHONES", "+15551234567")
    monkeypatch.setenv("AURORA_DEFAULT_COUNTRY_CODE", "1")
    monkeypatch.delenv("TWILIO_ACCOUNT_SID", raising=False)
    monkeypatch.setattr(otp.secrets, "randbelow", lambda n: 123456)

    # 1. Unauthorized mobile number is rejected with 403.
    assert client.post("/api/auth/request-code", json={"identifier": "+15559998888"}).status_code == 403

    # 2. Authorized mobile number (formatted) normalizes, sends/logs 6-digit OTP, and signs in cleanly.
    req_sms = client.post("/api/auth/request-code", json={"identifier": "(555) 123-4567"})
    assert req_sms.status_code == 200
    sdata = req_sms.json()
    assert sdata["kind"] == "phone"
    assert sdata["phone"] == "+15551234567"
    assert sdata["delivery"] == "console"

    ver_sms = client.post("/api/auth/verify-code", json={"identifier": "+15551234567", "code": "223456"})
    assert ver_sms.status_code == 200
    u_phone = ver_sms.json()["user"]
    assert u_phone["phone"] == "+15551234567"
    assert client.post("/api/auth/logout", headers=_csrf(client, ver_sms.json())).status_code == 200
    client.cookies.clear()

    # 3. Unconfigured Google / Apple login OAuth refuses with 400 (never bypassing auth).
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("APPLE_CLIENT_ID", raising=False)
    assert client.get("/api/auth/oauth/google/start").status_code == 400
    assert client.get("/api/auth/oauth/apple/start").status_code == 400

    # 4. Configured Google OAuth enforces authorized-email allowlist AND requires 6-digit OTP before session cookie.
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "g-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "g-client-secret")

    g_start = client.get("/api/auth/oauth/google/start")
    assert g_start.status_code == 200
    g_url = urllib.parse.urlparse(g_start.json()["auth_url"])
    g_state = urllib.parse.parse_qs(g_url.query)["state"][0]

    google_email = {"value": "unauthorized@gmail.com"}

    class _FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_pub = rsa_key.public_key().public_numbers()
    rsa_jwk = {
        "kty": "RSA",
        "kid": "apple-kid-1",
        "n": oauth._b64url(rsa_pub.n.to_bytes((rsa_pub.n.bit_length() + 7) // 8, "big")),
        "e": oauth._b64url(rsa_pub.e.to_bytes((rsa_pub.e.bit_length() + 7) // 8, "big")),
    }

    def _make_apple_id_token(email: str) -> str:
        hdr = oauth._b64url(json.dumps({"alg": "RS256", "kid": "apple-kid-1"}).encode())
        pld = oauth._b64url(json.dumps({
            "iss": "https://appleid.apple.com",
            "aud": "com.aurora.web",
            "exp": int(time.time()) + 300,
            "email": email,
            "email_verified": "true",
        }).encode())
        sig = rsa_key.sign(f"{hdr}.{pld}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        return f"{hdr}.{pld}.{oauth._b64url(sig)}"

    class _FakeHttpxClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, data=None, **kw):
            if "googleapis.com" in url:
                return _FakeResp({"access_token": "tok-google"})
            if "appleid.apple.com" in url:
                assert data["client_secret"].count(".") == 2
                return _FakeResp({"id_token": _make_apple_id_token(google_email["value"])})
            raise AssertionError(url)

        def get(self, url, headers=None, **kw):
            if "googleapis.com" in url:
                return _FakeResp({"email": google_email["value"], "verified_email": True})
            if "appleid.apple.com/auth/keys" in url:
                return _FakeResp({"keys": [rsa_jwk]})
            raise AssertionError(url)

    import httpx
    monkeypatch.setattr(httpx, "Client", _FakeHttpxClient)

    # Unauthorized Google email is blocked without setting a session cookie.
    g_unauth = client.get("/api/auth/oauth/google/callback", params={"code": "c1", "state": g_state}, follow_redirects=False)
    assert g_unauth.status_code == 302
    assert "auth_error=" in g_unauth.headers["location"]
    assert not client.cookies.get(accounts.SESSION_COOKIE)

    # Authorized Google email redirects to Step 2 verification code (still no session cookie yet!).
    google_email["value"] = "allowed@aurora.local"
    g_state2 = urllib.parse.parse_qs(urllib.parse.urlparse(client.get("/api/auth/oauth/google/start").json()["auth_url"]).query)["state"][0]
    g_ok = client.get("/api/auth/oauth/google/callback", params={"code": "c2", "state": g_state2}, follow_redirects=False)
    assert g_ok.status_code == 302
    assert "auth_verify=allowed%40aurora.local" in g_ok.headers["location"]
    assert not client.cookies.get(accounts.SESSION_COOKIE)

    # Completing the 6-digit OTP finalizes login.
    ver_g = client.post("/api/auth/verify-code", json={"identifier": "allowed@aurora.local", "code": "223456"})
    assert ver_g.status_code == 200
    assert ver_g.json()["authenticated"] is True
    assert client.post("/api/auth/logout", headers=_csrf(client, ver_g.json())).status_code == 200
    client.cookies.clear()

    # 5. Configured Apple OAuth (ES256 client secret + RS256 ID token + form_post POST callback) also enforces allowlist + OTP.
    ec_priv = ec.generate_private_key(ec.SECP256R1())
    ec_pem = ec_priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    monkeypatch.setenv("APPLE_CLIENT_ID", "com.aurora.web")
    monkeypatch.setenv("APPLE_TEAM_ID", "TEAM123456")
    monkeypatch.setenv("APPLE_KEY_ID", "KEY1234567")
    monkeypatch.setenv("APPLE_PRIVATE_KEY", ec_pem)

    a_start = client.get("/api/auth/oauth/apple/start")
    assert a_start.status_code == 200
    a_state = urllib.parse.parse_qs(urllib.parse.urlparse(a_start.json()["auth_url"]).query)["state"][0]
    a_ok = client.post("/api/auth/oauth/apple/callback", data={"code": "ac1", "state": a_state}, follow_redirects=False)
    assert a_ok.status_code == 302
    assert "auth_provider=apple" in a_ok.headers["location"]
    assert "auth_verify=allowed%40aurora.local" in a_ok.headers["location"]
    assert not client.cookies.get(accounts.SESSION_COOKIE)


def test_new_user_phone_and_email_signup_open_when_no_allowlist_set(client, monkeypatch):
    monkeypatch.delenv("AURORA_AUTHORIZED_EMAILS", raising=False)
    monkeypatch.delenv("AURORA_AUTHORIZED_PHONES", raising=False)
    monkeypatch.setenv("AURORA_DEFAULT_COUNTRY_CODE", "91")
    monkeypatch.setattr(otp.secrets, "randbelow", lambda n: 345678)

    # A brand new mobile user (even with leading 0 local format) can request and verify a 6-digit OTP.
    req = client.post("/api/auth/request-code", json={"identifier": "09876543210"})
    assert req.status_code == 200
    assert req.json()["phone"] == "+919876543210"
    ver = client.post("/api/auth/verify-code", json={"identifier": "+919876543210", "code": "445678"})
    assert ver.status_code == 200
    assert ver.json()["user"]["phone"] == "+919876543210"
    assert client.post("/api/auth/logout", headers=_csrf(client, ver.json())).status_code == 200
    client.cookies.clear()

    # A brand new email user can also sign up via 6-digit OTP even when other users already exist.
    req_e = client.post("/api/auth/request-code", json={"identifier": "new.person@gmail.com"})
    assert req_e.status_code == 200
    ver_e = client.post("/api/auth/verify-code", json={"identifier": "new.person@gmail.com", "code": "445678"})
    assert ver_e.status_code == 200
    assert ver_e.json()["user"]["email"] == "new.person@gmail.com"


def test_made_files_session_media_and_standing_isolation(client, monkeypatch):
    import base64
    import io
    from PIL import Image
    from aurora.skills import authoring, documents, imaging

    monkeypatch.setenv("AURORA_AUTHORIZED_EMAILS", "*@aurora.local")

    buf = io.BytesIO()
    Image.new("RGB", (80, 80), (20, 90, 180)).save(buf, "JPEG")
    img_b64 = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()

    email_a = _unique_email("file-a")
    reg_a = client.post("/api/auth/register", json={"email": email_a, "password": "StrongPassword99!", "name": "Alice"})
    assert reg_a.status_code == 200
    uid_a = reg_a.json()["user"]["id"]
    csrf_a = _csrf(client, reg_a.json())

    gif_a = client.post("/api/media/gif", json={"frames": [img_b64, img_b64], "ms": 120}, headers=csrf_a)
    assert gif_a.status_code == 200
    file_a = gif_a.json()
    assert client.get(file_a["url"]).status_code == 200
    assert any(f["id"] == file_a["id"] for f in client.get("/api/files").json()["files"])

    # Remember image + PDF + session doc under Alice with shared session id "shared-s".
    rem_a = client.post("/api/media/remember", json={"session_id": "shared-s", "image_base64": img_b64}, headers=csrf_a)
    assert rem_a.status_code == 200
    authoring.remember_pdf("shared-s", b"%PDF-alice", user_id=uid_a)
    documents.remember_session_doc("shared-s", "alice.txt", {"kind": "text", "text": "Alice private lab value 42."}, user_id=uid_a)

    # Create a standing advice item for Alice.
    advice_id = db.standing.add(
        "shared-s", "health", "dose", "Take 200mg daily.",
        ["normal kidney"], ["eGFR < 30"], None, user_id=uid_a,
    )

    assert client.post("/api/auth/logout", headers=csrf_a).status_code == 200
    client.cookies.clear()

    # Register Bob and verify complete isolation from Alice's files, session caches, and advice.
    email_b = _unique_email("file-b")
    reg_b = client.post("/api/auth/register", json={"email": email_b, "password": "StrongPassword99!", "name": "Bob"})
    assert reg_b.status_code == 200
    uid_b = reg_b.json()["user"]["id"]
    csrf_b = _csrf(client, reg_b.json())

    assert client.get("/api/files").json()["files"] == []
    assert client.get(file_a["url"]).status_code == 404
    assert imaging.last_image("shared-s", user_id=uid_b) is None
    assert authoring.last_pdf("shared-s", user_id=uid_b) is None
    assert documents.search_session_docs("shared-s", "lab value", allow_overview=True, user_id=uid_b) == []
    assert client.post(f"/api/standing/{advice_id}/close", headers=csrf_b).status_code == 404

    # Alice still owns and can close her own advice and access her own file.
    assert client.post("/api/auth/logout", headers=csrf_b).status_code == 200
    client.cookies.clear()
    login_a = client.post("/api/auth/login", json={"email": email_a, "password": "StrongPassword99!"})
    assert login_a.status_code == 200
    csrf_a2 = _csrf(client, login_a.json())
    assert client.get(file_a["url"]).status_code == 200
    assert client.post(f"/api/standing/{advice_id}/close", headers=csrf_a2).status_code == 200
    assert client.post("/api/standing/999999/close", headers=csrf_a2).status_code == 404


def test_access_login_rate_limit_proxy_ip_and_bucket_pruning(client, monkeypatch):
    from aurora import access, config

    monkeypatch.setattr(config, "ACCESS_KEY", "secret-gate-key")
    monkeypatch.setattr(access.config, "ACCESS_KEY", "secret-gate-key")

    hdrs = {"X-Forwarded-For": "203.0.113.77, 10.0.0.1"}
    for _ in range(12):
        r = client.post("/api/login", json={"key": "wrong-key"}, headers=hdrs)
        assert r.status_code == 401
    blocked = client.post("/api/login", json={"key": "secret-gate-key"}, headers=hdrs)
    assert blocked.status_code == 429

    # A different forwarded client IP is unaffected, and a valid login clears its own bucket.
    ok = client.post("/api/login", json={"key": "secret-gate-key"}, headers={"X-Forwarded-For": "198.51.100.12"})
    assert ok.status_code == 200 and ok.json() == {"ok": True}

    # Verify stale rate-limit keys are pruned when capacity is reached.
    security.clear_auth_failures("access:203.0.113.77")
    with security._RATE_LOCK:
        security._ATTEMPTS.clear()
        security._ATTEMPTS["stale-key"] = security.deque([0.0])
    assert security.check_rate_limit("stale-key") is True
    assert "stale-key" not in security._ATTEMPTS
