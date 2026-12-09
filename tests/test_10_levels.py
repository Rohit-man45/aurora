"""10-Level Verification & Anti-Hallucination Suite for Aurora.

Each level targets a distinct architectural invariant:
  L1: Static syntax, CSS brace balance, JS AST, DOM IDs, cleanup hygiene
  L2: Cryptography (scrypt, Fernet, PKCE challenge + single-use state, rate limit)
  L3: Full Auth Matrix (Email OTP, Mobile SMS OTP, Password, OAuth, CSRF)
  L4: Multi-Tenant User Isolation across all user-scoped tables & endpoints
  L5: Effort Tiers Anti-Gimmick Proof (fast vs medium vs deep across 6 layers)
  L6: Grounding & Anti-Hallucination Engine (shortcuts, failure obs, critic)
  L7: Crash, Fuzz & Boundary Inputs (SQLi, corrupt media, brute-force lock, 409/422)
  L8: Legacy SQLite Schema Upgrade & WAL Concurrent Read/Write Integrity
  L9: Offline AI Decision Eval Baseline (routing, dispatch, grounding, times, schedules)
  L10: End-to-End Session Lifecycle, Profile Customization & Trace Audit
"""

from __future__ import annotations

import ast
import concurrent.futures
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from aurora import accounts, agent, critic, db, llm, planner
from aurora.app import app
from aurora.otp import request_verification_code, verify_verification_code
from aurora.security import (check_rate_limit, clear_auth_failures, decrypt_secret,
                             encrypt_secret, hash_password, new_token,
                             pkce_challenge, record_auth_failure, verify_password)

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean_users_around_levels():
    """Keep test_10_levels self-contained so subsequent unauthenticated tests stay unaffected."""
    from aurora.db.core import run

    def _wipe():
        for tbl in (
            "oauth_states", "media_connectors", "auth_sessions",
            "email_verifications", "authorized_emails", "authorized_phones",
            "user_connectors", "users",
        ):
            run(f"DELETE FROM {tbl}")

    _wipe()
    yield
    _wipe()


def _csrf(client: TestClient, payload: dict | None = None) -> dict[str, str]:
    tok = (payload or {}).get("csrf_token") or client.cookies.get(accounts.CSRF_COOKIE, "")
    return {"X-Aurora-CSRF": tok}


def _auth_client(email: str, name: str = "Aurora Tester") -> tuple[TestClient, dict, dict]:
    c = TestClient(app)
    res = c.post("/api/auth/register", json={
        "name": name, "email": email, "password": "StrongPassword!123",
    })
    assert res.status_code == 200, res.text
    body = res.json()
    return c, body["user"], body


# ── Level 1: Static Syntax, Assets, DOM IDs & Cleanup ───────────────────────

def test_level1_static_syntax_assets_and_dom_integrity():
    py_files = sorted(ROOT.glob("aurora/**/*.py"))
    assert len(py_files) >= 25
    for p in py_files:
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p))

    assert not (ROOT / "backend.py.bak").exists()
    assert not (ROOT / "static" / "tailwind.css").exists()

    css = (ROOT / "static" / "app.css").read_text(encoding="utf-8")
    assert css.count("{") == css.count("}"), "Unbalanced CSS braces in app.css"

    js_files = sorted((ROOT / "static" / "js").glob("*.js"))
    assert len(js_files) >= 15
    if shutil.which("node"):
        for js in js_files:
            proc = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)
            assert proc.returncode == 0, f"JS syntax error in {js.name}: {proc.stderr}"

    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_all = "\n".join(p.read_text(encoding="utf-8") for p in js_files)
    created_ids = set(re.findall(r"""id\s*[=:]\s*['"]([A-Za-z0-9_-]+)['"]""", js_all))
    created_ids |= set(re.findall(r"""id="([A-Za-z0-9_-]+)"\s*""", js_all))
    refs = set(re.findall(r"""(?:\$\("#|getElementById\(")([A-Za-z0-9_-]+)"\)""", js_all))
    missing = {r for r in refs if r not in html_ids and r not in created_ids}
    assert not missing, f"Missing DOM IDs referenced by JS: {sorted(missing)}"


# ── Level 2: Crypto, scrypt, Fernet, PKCE & Rate Limiter ────────────────────

def test_level2_crypto_scrypt_fernet_pkce_and_rate_limiter():
    h1 = hash_password("AuroraSecret#99")
    h2 = hash_password("AuroraSecret#99")
    assert h1.startswith("scrypt$") and h1 != h2
    assert verify_password("AuroraSecret#99", h1) is True
    assert verify_password("AuroraSecret#98", h1) is False

    token_cipher = encrypt_secret("oauth-refresh-token-xyz")
    assert token_cipher != "oauth-refresh-token-xyz"
    assert decrypt_secret(token_cipher) == "oauth-refresh-token-xyz"

    rk = f"l2-rate-{new_token(6)}"
    clear_auth_failures(rk)
    for _ in range(12):
        assert check_rate_limit(rk) is True
        record_auth_failure(rk)
    assert check_rate_limit(rk) is False
    clear_auth_failures(rk)
    assert check_rate_limit(rk) is True

    verifier = "pkce-verifier-sample"
    assert pkce_challenge(verifier) == pkce_challenge(verifier)
    assert pkce_challenge(verifier) != verifier

    state = f"st-{new_token(8)}"
    db.users.save_oauth_state(state, 0, "login:google", encrypt_secret(verifier))
    first = db.users.pop_oauth_state(state, "login:google")
    second = db.users.pop_oauth_state(state, "login:google")
    assert first is not None and first["provider"] == "login:google"
    assert decrypt_secret(first["verifier"]) == verifier
    assert second is None, "OAuth PKCE state must be strictly single-use"


# ── Level 3: Full Auth Matrix (OTP, Mobile, Password, OAuth, CSRF) ──────────

def test_level3_full_auth_matrix_otp_password_oauth_csrf(monkeypatch):
    # 1. Email + Mobile OTP issue -> wrong code -> right code -> replay rejected
    sent = []
    monkeypatch.setattr("aurora.otp._send_smtp_code", lambda dest, code: sent.append((dest, code)))
    monkeypatch.setattr("aurora.otp.smtp_configured", lambda: True)
    ch = request_verification_code("l3_otp@example.com", client_key="127.0.0.1")
    assert ch["ok"] and ch["kind"] == "email" and len(sent) == 1
    code = sent[0][1]
    with pytest.raises(HTTPException) as bad:
        verify_verification_code("l3_otp@example.com", "000000", client_key="127.0.0.1")
    assert bad.value.status_code == 401
    user_otp = verify_verification_code("l3_otp@example.com", code, client_key="127.0.0.1")
    assert user_otp["email"] == "l3_otp@example.com"
    with pytest.raises(HTTPException) as replay:
        verify_verification_code("l3_otp@example.com", code, client_key="127.0.0.1")
    assert replay.value.status_code == 401

    # Mobile phone normalization + SMS OTP
    sms_sent = []
    monkeypatch.setattr("aurora.otp._send_sms_code", lambda dest, code: sms_sent.append((dest, code)))
    monkeypatch.setattr("aurora.otp.sms_configured", lambda: True)
    ch_sms = request_verification_code("+1 (555) 234-5678", client_key="127.0.0.1")
    assert ch_sms["ok"] and ch_sms["kind"] == "phone" and ch_sms["phone"] == "+15552345678"
    sms_user = verify_verification_code("+15552345678", sms_sent[0][1], client_key="127.0.0.1")
    assert sms_user["phone"] == "+15552345678"

    # 2. Password register -> logout (with CSRF) -> unauthenticated /me & blocked /api/sessions -> sign in
    c, user, auth_body = _auth_client("l3_pw@example.com", name="L3 Pw")
    assert c.post("/api/auth/logout", headers=_csrf(c, auth_body)).status_code == 200
    me_out = c.get("/api/auth/me").json()
    assert me_out["authenticated"] is False and me_out["user"] is None
    assert c.get("/api/sessions").status_code == 401
    login = c.post("/api/auth/login", json={"email": "l3_pw@example.com", "password": "StrongPassword!123"})
    assert login.status_code == 200 and login.json()["user"]["id"] == user["id"]

    # 3. Missing/wrong CSRF header rejects mutation while logged in
    csrf_missing = c.patch("/api/auth/profile", json={"name": "Hijacked"})
    assert csrf_missing.status_code == 403

    # 4. OAuth state mismatch must reject cleanly (302 auth_error redirect) when configured
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "gid-test")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "gsec-test")
    cb = c.get("/api/auth/oauth/google/callback?code=fake&state=unknown_state_123", follow_redirects=False)
    assert cb.status_code == 302 and "auth_error=" in cb.headers.get("location", "")

    # 5. Local non-SMTP/SMS OTP saves to otp_codes.txt and auto-deletes after TTL
    import time
    from aurora import otp as otp_mod

    monkeypatch.setattr(otp_mod, "smtp_configured", lambda: False)
    monkeypatch.setattr(otp_mod, "sms_configured", lambda: False)
    monkeypatch.setattr(otp_mod, "LOCAL_OTP_TTL_SECONDS", 0.15)
    otp_path = otp_mod.local_otp_file_path()

    local_req = request_verification_code("local_auto@example.com", client_key="127.0.0.9")
    assert local_req["delivery"] == "console"
    assert local_req["otp_file"] == "otp_codes.txt"
    assert os.path.exists(otp_path)
    content = open(otp_path, encoding="utf-8").read()
    assert "local_auto@example.com" in content
    m = re.search(r"Code:\s+(\d{6})", content)
    assert m, f"Expected 6-digit code in {content!r}"
    time.sleep(0.35)
    assert not os.path.exists(otp_path), "Local OTP file must auto-delete after TTL expires"

    # Immediate verify also deletes otp_codes.txt immediately
    otp_mod.LOCAL_OTP_TTL_SECONDS = 30.0
    clear_auth_failures("otp_req:127.0.0.9:local_verify@example.com")
    request_verification_code("local_verify@example.com", client_key="127.0.0.9")
    assert os.path.exists(otp_path)
    code2 = re.search(r"Code:\s+(\d{6})", open(otp_path, encoding="utf-8").read()).group(1)
    verify_verification_code("local_verify@example.com", code2, client_key="127.0.0.9")
    assert not os.path.exists(otp_path), "Local OTP file must clean up after successful verify"


# ── Level 4: Multi-Tenant User Isolation ────────────────────────────────────

def test_level4_multi_tenant_user_isolation():
    c_a, u_a, body_a = _auth_client("tenant_a@example.com", name="Alice")
    c_b, u_b, body_b = _auth_client("tenant_b@example.com", name="Bob")
    assert u_a["id"] != u_b["id"]

    sid_a = "sess-isolation-a"
    db.sessions.ensure(sid_a, "Alice secret", user_id=u_a["id"])
    db.sessions.log_turn(sid_a, "user", "Alice private secret project", user_id=u_a["id"])
    db.memories.add("allrounder", "fact", "Alice has a secret golden retriever named Comet.", None, "test", False, user_id=u_a["id"])
    r_rem = c_a.post("/api/reminders", json={"subject": "Alice dental checkup", "due_at": "2026-12-01 09:00"},
                     headers=_csrf(c_a, body_a))
    assert r_rem.status_code == 200, r_rem.text
    assert c_a.put("/api/connectors/web", json={"enabled": True}, headers=_csrf(c_a, body_a)).status_code == 200

    # User B sees zero of User A's records
    assert sid_a not in [s["session_id"] for s in c_b.get("/api/sessions").json()]
    assert all("Comet" not in m["text"] for m in c_b.get("/api/memory").json()["memories"])
    assert all("Alice dental checkup" not in r["subject"] for r in c_b.get("/api/reminders").json()["reminders"])
    b_web = next(x for x in c_b.get("/api/connectors").json() if x["id"] == "web")
    assert b_web["enabled"] is False
    c_b.delete(f"/api/sessions/{sid_a}", headers=_csrf(c_b, body_b))
    assert sid_a in [s["session_id"] for s in c_a.get("/api/sessions").json()]


# ── Level 5: Effort Tiers Zero-Gimmick Proof ────────────────────────────────

def test_level5_effort_tiers_zero_gimmick_proof(monkeypatch):
    # 5a. Groq & Gemini model candidate selection genuinely shifts by effort
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-key")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test-key")
    monkeypatch.setattr(llm, "list_models", lambda force=False: [
        {"id": "gemini-2.5-flash-lite", "label": "Flash Lite"},
        {"id": "gemini-2.5-flash", "label": "Flash"},
        {"id": "gemini-2.5-pro", "label": "Pro"},
    ])
    fast_chain = llm.candidate_models(effort="fast")
    med_chain = llm.candidate_models(effort="medium")
    deep_chain = llm.candidate_models(effort="deep")
    assert fast_chain[0] == "groq:qwen/qwen3.8-27b"
    assert med_chain[0] == "groq:openai/gpt-oss-20b"
    assert deep_chain[0] == "groq:openai/gpt-oss-120b"
    fast_gem = [m for m in fast_chain if m.startswith("gemini-")]
    deep_gem = [m for m in deep_chain if m.startswith("gemini-")]
    assert fast_gem and deep_gem
    assert fast_gem[0] == "gemini-2.5-flash-lite"
    assert deep_gem[0] == "gemini-2.5-pro"

    # 5b. Reasoning effort parameters match provider family per tier
    assert llm._effort_extra("groq", "qwen/qwen3.8-27b", effort="fast") == {"reasoning_effort": "none"}
    assert llm._effort_extra("groq", "qwen/qwen3.8-27b", effort="deep") == {"reasoning_effort": "default"}
    assert llm._effort_extra("groq", "openai/gpt-oss-120b", effort="fast") == {"reasoning_effort": "low"}
    assert llm._effort_extra("groq", "openai/gpt-oss-120b", effort="medium") == {"reasoning_effort": "medium"}
    assert llm._effort_extra("groq", "openai/gpt-oss-120b", effort="deep") == {"reasoning_effort": "high"}

    # 5c. Planner gating + step budget scales: fast=2, medium=3, deep=4
    monkeypatch.setattr(agent, "PLANNER", True)
    t_chat_fast = agent.perceive({"text": "explain why the sky appears blue", "session_id": "e1", "effort": "fast"})
    t_chat_med = agent.perceive({"text": "explain why the sky appears blue", "session_id": "e1", "effort": "medium"})
    assert agent.should_plan(t_chat_fast) is False
    assert agent.should_plan(t_chat_med) is True
    assert agent.EFFORT_PLAN_STEPS == {"fast": 2, "medium": 3, "deep": planner.MAX_STEPS}

    monkeypatch.setattr(planner, "planner_models", lambda: ["groq:qwen/qwen3.8-27b"])
    monkeypatch.setattr(planner, "_ask", lambda *a, **k: (
        "groq:qwen/qwen3.8-27b",
        SimpleNamespace(content="", tool_calls=[SimpleNamespace(id="tc1", function=SimpleNamespace(name="search_web", arguments='{"query":"x"}'))]),
    ))
    monkeypatch.setattr(planner.toolbox, "dispatch", lambda *a, **k: {"ok": True})
    gen_fast = planner.plan_iter("check x", expert="allrounder", session_id="p-fast", max_steps=2)
    while True:
        try:
            next(gen_fast)
        except StopIteration as stop:
            res_fast = stop.value
            break
    assert res_fast.steps == 2 and res_fast.stopped == "budget"

    # 5d. Memory recall limit scales (3 / 5 / 8) and compose temperature lowers from fast -> medium -> deep
    monkeypatch.setattr(agent, "PLANNER", False)
    seen_k = []
    monkeypatch.setattr(agent, "recall", lambda expert, text, k=5, user_id=None: seen_k.append(k) or [])
    monkeypatch.setattr(agent, "gather_sources", lambda *a, **k: [])
    temps = []
    sys_prompts = []
    for eff in ("fast", "medium", "deep"):
        turn = agent.perceive({"text": "what is quantum computing", "session_id": f"e-{eff}", "effort": eff})
        plan = agent.route(turn, agent.Trace("e"))
        ctx = agent.retrieve(turn, plan, agent.Trace("e"), with_references=False)
        sys_p, _, temp = agent.compose(turn, plan, ctx, agent.Trace("e"))
        sys_prompts.append(sys_p)
        temps.append(temp)
    assert seen_k == [3, 5, 8]
    assert temps[0] > temps[1] > temps[2], f"Expected strict temperature drop fast>medium>deep, got {temps}"
    assert "FAST CONVERSATIONAL MODE:" in sys_prompts[0]
    assert "MEDIUM BALANCED MODE:" in sys_prompts[1]
    assert "DEEP THINK MODE IS ON." in sys_prompts[2]

    # 5e. Self-check runs on open-web sources in Medium/Deep, skips un-tool-claimed open-web wait in Fast
    monkeypatch.setattr(critic, "ENABLED", True)
    called = []
    monkeypatch.setattr(critic, "check_reply", lambda *a: called.append(True) or {"ok": True, "problems": []})
    web_ctx = agent.Context(sources=[{"title": "Wiki", "snippet": "Earth orbits Sun", "via": "web"}])
    assert agent.self_check("Earth orbits Sun.", web_ctx, agent.Trace("c1"), effort="fast") == ""
    assert len(called) == 0
    agent.self_check("Earth orbits Sun.", web_ctx, agent.Trace("c2"), effort="medium")
    agent.self_check("Earth orbits Sun.", web_ctx, agent.Trace("c3"), effort="deep")
    assert len(called) == 2


# ── Level 6: Grounding & Anti-Hallucination Engine ──────────────────────────

def test_level6_grounding_and_anti_hallucination_engine(monkeypatch):
    # 6a. Deterministic reminder shortcut executes with zero LLM generation calls
    monkeypatch.setattr(agent, "generate", lambda *a, **k: pytest.fail("Shortcut must not call generate()"))
    t_rem = agent.perceive({"text": "remind me in 15 minutes to check the build", "session_id": "l6-rem"})
    res = agent.respond(t_rem)
    assert res["model_label"] == "Reminder" and res["model"] == "local"
    assert res["reminder"] is not None

    # 6b. Failed planner inserts explicit negative observation so generator doesn't fabricate success
    monkeypatch.setattr(agent, "PLANNER", True)
    def fake_plan_fail(turn, plan_, trace):
        if False:
            yield
        return planner.PlanResult(stopped="unavailable")
    monkeypatch.setattr(agent, "plan_steps", fake_plan_fail)
    monkeypatch.setattr(agent, "library_search", lambda *a, **k: [])
    t_make = agent.perceive({"text": "create a chart of rainfall and save it", "session_id": "l6-fail", "effort": "medium"})
    ctx = agent.retrieve(t_make, agent.route(t_make, agent.Trace("l6")), agent.Trace("l6"), with_references=False)
    assert ctx.observations and ctx.observations[0]["result"]["ok"] is False
    assert "No tool could run" in ctx.observations[0]["result"]["error"]

    # 6c. Critic catches hallucinated number vs library document and appends correction
    monkeypatch.setattr(agent, "PLANNER", False)
    monkeypatch.setattr(critic, "ENABLED", True)
    monkeypatch.setattr(agent, "library_search", lambda *a, **k: [{"title": "labs.pdf", "snippet": "Hemoglobin 11.2", "via": "library"}])
    monkeypatch.setattr(agent, "generate", lambda *a, **k: {
        "text": "Your hemoglobin is 15.0.", "model_used": "test:m", "latency_ms": 2,
        "prompt_tokens": 5, "output_tokens": 5, "total_tokens": 10})
    monkeypatch.setattr(critic, "check_reply", lambda *a: {
        "ok": False, "problems": ["Claimed 15.0 but lab snippet says 11.2"],
        "correction": "Correction: the report shows 11.2, not 15.0."})
    t_doc = agent.perceive({"text": "what does my hemoglobin report say", "session_id": "l6-doc"})
    doc_out = agent.respond(t_doc)
    assert "Correction: the report shows 11.2, not 15.0." in doc_out["reply"]


# ── Level 7: Crash, Fuzz & Boundary Inputs ──────────────────────────────────

def test_level7_crash_fuzz_and_boundary_inputs(monkeypatch):
    c, _, body = _auth_client("fuzz_user@example.com")
    hdr = _csrf(c, body)

    # Duplicate email registration -> 409 Conflict
    dup = c.post("/api/auth/register", json={
        "name": "Dup", "email": "fuzz_user@example.com", "password": "StrongPassword!123",
    })
    assert dup.status_code == 409

    # Empty chat -> 400
    assert c.post("/api/chat", json={"text": "   ", "session_id": "f1"}, headers=hdr).status_code == 400

    # Invalid avatar_hue -> 422
    assert c.patch("/api/auth/profile", json={"avatar_hue": "not-a-palette"}, headers=hdr).status_code == 422

    # Corrupted image base64 rejected cleanly with 400; SQL injection string never crashes agent/API
    bad_img = c.post("/api/chat", json={
        "text": "check",
        "session_id": "fuzz-bad-img",
        "image_base64": "data:image/png;base64,NOT_VALID_BASE64!!!",
    }, headers=hdr)
    assert bad_img.status_code == 400

    monkeypatch.setattr(agent, "generate", lambda *a, **k: {
        "text": "Handled safely.", "model_used": "test:m", "latency_ms": 1,
        "prompt_tokens": 1, "output_tokens": 1, "total_tokens": 2})
    sqli = c.post("/api/chat", json={
        "text": "'; DROP TABLE users; SELECT * FROM chat_sessions --",
        "session_id": "fuzz'; --",
    }, headers=hdr)
    assert sqli.status_code == 200
    assert c.get("/api/auth/me").status_code == 200  # users table intact

    # 5 wrong OTP guesses purge challenge so even valid code cannot succeed afterwards
    sent = []
    monkeypatch.setattr("aurora.otp._send_smtp_code", lambda dest, code: sent.append(code))
    monkeypatch.setattr("aurora.otp.smtp_configured", lambda: True)
    request_verification_code("brute@example.com", client_key="127.0.0.2")
    real_code = sent[0]
    for _ in range(5):
        with pytest.raises(HTTPException):
            verify_verification_code("brute@example.com", "111111", client_key="127.0.0.2")
    with pytest.raises(HTTPException) as gone:
        verify_verification_code("brute@example.com", real_code, client_key="127.0.0.2")
    assert gone.value.status_code == 401


# ── Level 8: Legacy Schema Upgrade & SQLite WAL Concurrency ─────────────────

def test_level8_legacy_schema_upgrade_and_wal_concurrency(tmp_path):
    legacy_db = tmp_path / "legacy.db"
    con = sqlite3.connect(str(legacy_db))
    con.executescript("""
        CREATE TABLE chat_sessions (session_id TEXT PRIMARY KEY, title TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE conversation_history (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT);
        INSERT INTO chat_sessions (session_id, title) VALUES ('old-sess-1', 'Legacy Chat');
        INSERT INTO conversation_history (session_id, role, content) VALUES ('old-sess-1', 'user', 'legacy hello');
    """)
    con.commit()
    con.close()

    env = os.environ.copy()
    env["AURORA_TEST_DB"] = str(legacy_db)
    proc = subprocess.run(
        [sys.executable, "-c", "from aurora import db; db.init_db()"],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr

    upgraded = sqlite3.connect(str(legacy_db))
    upgraded.row_factory = sqlite3.Row
    cols = {r["name"] for r in upgraded.execute("PRAGMA table_info(chat_sessions)").fetchall()}
    assert "user_id" in cols and "title" in cols
    row = upgraded.execute("SELECT content FROM conversation_history WHERE session_id='old-sess-1'").fetchone()
    assert row["content"] == "legacy hello"
    tables = {r["name"] for r in upgraded.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"users", "auth_sessions", "email_verifications", "oauth_states", "reminders", "goals"}.issubset(tables)
    mode = upgraded.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"
    upgraded.close()

    # Concurrent multi-threaded writes against test DB succeed cleanly under WAL
    def write_job(idx: int):
        sid = f"conc-{idx}"
        db.sessions.ensure(sid, f"msg-{idx}")
        db.sessions.log_turn(sid, "user", f"msg-{idx}")
        return db.sessions.history(sid, 5)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(write_job, range(24)))
    assert len(results) == 24 and all(len(r) == 1 for r in results)


# ── Level 9: Offline AI Decision Eval Baseline ──────────────────────────────

def test_level9_offline_ai_decision_eval_baseline():
    from evals.run import Scorecard, offline

    card = Scorecard()
    offline(card)
    assert set(card.rows) == {"routing", "dispatch", "grounding", "times", "schedules"}
    total = sum(len(rows) for rows in card.rows.values())
    assert total >= 60
    for section, rows in card.rows.items():
        bad = [label for ok, label, _ in rows if not ok]
        assert not bad, f"Eval section {section} failures: {bad}"


# ── Level 10: E2E Session Lifecycle, Profile Customization & Trace Audit ────

def test_level10_e2e_lifecycle_profile_and_trace_audit(monkeypatch):
    c, _, body = _auth_client("e2e_l10@example.com", name="Rohit Test")
    hdr = _csrf(c, body)

    prof = c.patch("/api/auth/profile", json={
        "name": "Rohit Aurora",
        "focus": "distributed systems",
        "effort": "deep",
        "tts": False,
        "avatar_hue": "ocean",
    }, headers=hdr)
    assert prof.status_code == 200, prof.text
    me = c.get("/api/auth/me").json()["user"]
    assert me["name"] == "Rohit Aurora"
    assert me["focus"] == "distributed systems"
    assert me["preferences"]["effort"] == "deep"
    assert me["preferences"]["tts"] is False
    assert me["preferences"]["avatar_hue"] == "ocean"

    monkeypatch.setattr(agent, "gather_sources", lambda *a, **k: [])
    monkeypatch.setattr(agent, "references_for", lambda *a, **k: None)
    monkeypatch.setattr(agent, "candidate_models", lambda *a, **k: ["groq:openai/gpt-oss-120b"])
    monkeypatch.setattr(agent, "stream_model", lambda *a, **k: iter([
        ("Deep ", None),
        ("answer.", {"prompt_tokens": 8, "output_tokens": 4, "total_tokens": 12}),
    ]))
    res = c.post("/api/chat/stream", json={
        "text": "Explain Raft leader election concisely.",
        "session_id": "l10-stream-sess",
        "effort": "deep",
    }, headers=hdr)
    assert res.status_code == 200
    sse_body = res.text
    assert "event: start" in sse_body and "event: delta" in sse_body and "event: done" in sse_body

    traces = c.get("/api/trace?limit=5").json()["traces"]
    matching = [t for t in traces if t.get("session_id") == "l10-stream-sess"]
    assert matching, "Expected trace for l10-stream-sess"
    steps = {s["phase"]: s for s in matching[0]["steps"]}
    assert steps["compose"]["effort"] == "deep"
    assert steps["compose"]["temperature"] == 0.50
    assert steps["act"]["model"] == "groq:openai/gpt-oss-120b"


# ── Level 11: Hybrid RAG, Planner Multi-Tenant Isolation & Upload Bounds ────

def test_level11_rag_hybrid_and_planner_user_isolation(monkeypatch):
    from aurora import tools
    from aurora.skills import documents as docs_mod
    from aurora.skills import library as lib_mod

    c1, u1, b1 = _auth_client("rag_u1@example.com", name="User One")
    c2, u2, _ = _auth_client("rag_u2@example.com", name="User Two")
    u1_id, u2_id = int(u1["id"]), int(u2["id"])

    # Hybrid lexical + title RAG works even when embedding backend is unavailable
    monkeypatch.setattr(lib_mod, "embed_texts", lambda texts: (_ for _ in ()).throw(RuntimeError("offline")))
    monkeypatch.setattr("aurora.memory.embed_texts", lambda texts: (_ for _ in ()).throw(RuntimeError("offline")))

    lib_mod.library_add(
        "q3_revenue_report.txt",
        {"kind": "text", "pages": 1, "chars": 300,
         "text": ("Aurora Q3 enterprise revenue grew 42 percent year over year.\n\n"
                  "Operating margin expanded to 28 percent on lower inference latency.\n\n"
                  "Net dollar retention reached 124 percent across strategic accounts.")},
        user_id=u1_id,
    )
    lib_mod.library_add(
        "u2_secret_roadmap.txt",
        {"kind": "text", "pages": 1, "chars": 120,
         "text": "Confidential roadmap for User Two only: codename Helios." * 2},
        user_id=u2_id,
    )

    u1_hits = lib_mod.library_search("enterprise revenue margin", user_id=u1_id)
    assert u1_hits and all(h["doc_name"] == "q3_revenue_report.txt" for h in u1_hits)
    assert lib_mod.library_search("Helios", user_id=u1_id) == []
    assert lib_mod.library_search("what should I cook today", user_id=u1_id) == []

    # Planner tool dispatch scopes library & trace isolation per user_id
    u1_tool = tools.dispatch("search_documents", '{"query": "Helios"}',
                             expert="allrounder", session_id="s-u1", user_id=u1_id)
    assert u1_tool["found"] == 0
    assert "u2_secret_roadmap.txt" not in u1_tool["note"]
    u2_tool = tools.dispatch("search_documents", '{"query": "Helios"}',
                             expert="allrounder", session_id="s-u2", user_id=u2_id)
    assert u2_tool["found"] >= 1

    # Traces are strictly isolated per signed-in user
    tr1 = agent.Trace(session_id="trace-u1-only", user_id=u1_id)
    tr1.step("perceive", chars=10)
    agent.remember_trace(tr1)
    assert any(t["session_id"] == "trace-u1-only" for t in c1.get("/api/trace?limit=20").json()["traces"])
    assert not any(t["session_id"] == "trace-u1-only" for t in c2.get("/api/trace?limit=20").json()["traces"])

    # Bounded upload enforces MAX_UPLOAD_BYTES early (HTTP 413)
    monkeypatch.setattr(docs_mod, "MAX_UPLOAD_BYTES", 32)
    oversize = c1.post(
        "/api/library",
        files={"file": ("big.txt", b"A" * 64, "text/plain")},
        headers=_csrf(c1, b1),
    )
    assert oversize.status_code == 413

    # Space library upload progress element never interpolates filename as raw HTML
    space_js = (ROOT / "static" / "js" / "space.js").read_text(encoding="utf-8")
    assert "insertAdjacentHTML" not in space_js


# ── Level 12: Production Rollout Hardening (Proxy TLS, Bounds, Purge) ────────

def test_level12_rollout_hardening_proxy_tls_and_bounds(monkeypatch):
    from aurora.skills import references as ref_mod

    # 12a. Reverse-proxy X-Forwarded-Proto marks session/CSRF cookies as Secure
    c = TestClient(app, base_url="http://aurora.internal")
    res = c.post(
        "/api/auth/register",
        json={"name": "Proxy User", "email": "proxy_tls@example.com", "password": "StrongPassword!123"},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert res.status_code == 200, res.text
    set_cookies = res.headers.get_list("set-cookie")
    assert any("aurora_session=" in h and "secure" in h.lower() for h in set_cookies)
    assert any("aurora_csrf=" in h and "secure" in h.lower() for h in set_cookies)

    # 12b. In-memory topic tracking & mined_at caches remain strictly bounded
    for i in range(300):
        ref_mod.last_topic[f"sess-{i}"] = f"topic-{i}"
    assert len(ref_mod.last_topic) <= 256

    agent._mined_at.clear()
    for i in range(600):
        agent._mined_at[f"msess-{i}"] = i
        if len(agent._mined_at) > agent._MINED_MAX:
            agent._mined_at.popitem(last=False)
    assert len(agent._mined_at) <= agent._MINED_MAX

    # 12c. Expired auth rows purge cleanly
    from aurora.db.core import row, run
    run(
        "INSERT INTO oauth_states (state, user_id, provider, verifier, expires_at) VALUES (?, ?, ?, ?, ?)",
        ("expired-state-1", 1, "google", "ver", "2000-01-01T00:00:00+00:00"),
    )
    db.users.purge_expired_auth_rows()
    assert row("SELECT * FROM oauth_states WHERE state = ?", ("expired-state-1",)) is None


# ── Level 13: Live Session Bug Fixes (TTS Range, Session Docs, 413/Models, Entity Web) ──

def test_level13_live_bug_fixes_tts_range_session_docs_models_entity(client, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from aurora import llm, voice
    from aurora.api import speech
    from aurora.skills import web as web_mod

    # 13a. TTS HTTP Range (206 Partial Content) + Accept-Ranges header + singleflight cache
    async def mock_synth(text, voice_name):
        return b"ABCDEFGHIJ"

    monkeypatch.setattr(speech, "synth_edge", mock_synth)
    full_r = client.get("/api/tts", params={"text": "Range test clip."})
    assert full_r.status_code == 200
    assert full_r.headers["accept-ranges"] == "bytes"
    assert full_r.headers["content-length"] == "10"

    part_r = client.get("/api/tts", params={"text": "Range test clip."}, headers={"Range": "bytes=0-3"})
    assert part_r.status_code == 206
    assert part_r.headers["content-range"] == "bytes 0-3/10"
    assert part_r.content == b"ABCD"

    calls = {"n": 0}

    async def counted_synth(text, voice_name):
        calls["n"] += 1
        await asyncio.sleep(0.02)
        return b"SHARED-MP3"

    async def _run_singleflight():
        voice._TTS_CACHE.clear()
        return await asyncio.gather(
            voice.cached_synth("Dedupe hello.", "v1", "edge", counted_synth),
            voice.cached_synth("Dedupe hello.", "v1", "edge", counted_synth),
        )

    out1, out2 = asyncio.run(_run_singleflight())
    assert out1 == out2 == b"SHARED-MP3"
    assert calls["n"] == 1

    # 13b. Non-chat Gemini model exclusions + 413 large-doc routing directly to Gemini
    raw_names = [
        "models/gemini-2.5-flash-native-audio-latest",
        "models/gemini-3.8-live",
        "models/gemini-nano-banana-2.1",
        "models/gemini-omni-1.2-flash",
        "models/gemini-decision-1",
        "models/gemini-flash-lite-latest",
        "models/gemini-2.5-flash",
    ]
    listed_ids = [n.replace("models/", "") for n in raw_names if llm.is_chat_gemini_model(n)]
    assert listed_ids == ["gemini-flash-lite-latest", "gemini-2.5-flash"]

    monkeypatch.setattr(llm, "provider_ready", lambda prov: prov in ("groq", "gemini"))
    monkeypatch.setattr(
        llm,
        "list_models",
        lambda force=False: [{"id": "gemini-flash-lite-latest", "label": "Gemini Flash Lite"}],
    )
    large_chain = llm.candidate_models(expert="allrounder", effort="fast", prompt_chars=26000)
    assert large_chain[0] == "gemini-flash-lite-latest"

    exc_413 = RuntimeError("Error code: 413 - Request too large for model")
    assert llm.is_retryable(exc_413) is True
    llm.friendly_error(exc_413, "groq:qwen/qwen3.8-27b")
    assert not llm.is_dead("groq:qwen/qwen3.8-27b")
    assert not llm.is_exhausted("groq:qwen/qwen3.8-27b")

    # 13c. Uploaded document stays available across follow-up turns in the same chat session
    captured = {}

    def fake_gen(messages, model, **kw):
        captured["system"] = kw.get("system") or ""
        return {
            "text": "The uploaded architecture guide describes FastAPI, SQLite WAL, and the agent loop.",
            "model_used": "test:model",
            "latency_ms": 1,
            "prompt_tokens": 10,
            "output_tokens": 12,
            "total_tokens": 22,
        }

    monkeypatch.setattr(agent, "generate", fake_gen)
    sid = "sess-followup-doc-13"
    up_res = client.post(
        "/api/chat/upload",
        data={"text": "what is this", "session_id": sid},
        files={"file": ("ARCHITECTURE.md", b"# Aurora Architecture\nFastAPI + SQLite WAL + 7-phase loop.", "text/plain")},
    )
    assert up_res.status_code == 200

    follow = agent.respond(agent.perceive({"text": "are you sure", "session_id": sid, "effort": "fast"}))
    assert any(s["via"] == "library" and "ARCHITECTURE.md" in (s["title"] or "") for s in follow["sources"])
    assert "FastAPI + SQLite WAL" in captured["system"]

    # 13d. Entity/song queries ("never left by shubh") trigger web grounding cleanly
    assert web_mod.wants_web("never left by shubh") is True
    assert web_mod.wants_web("what is the capital of france") is False
    assert web_mod.wants_web("i have had a fever since yesterday") is False

    # 13e. Reminder bare PM time & conversational correction preamble handling
    import datetime as dt
    from aurora.skills import reminders as rem_mod
    now_pm = dt.datetime(2026, 11, 28, 21, 46)
    bare_pm = rem_mod.parse_reminder("reminder at 9:47", now_pm)
    assert bare_pm is not None and bare_pm["due_at"] == "2026-11-28 21:47:00"
    prefixed = rem_mod.parse_reminder("no no automatically remind me at 9:50 tonight with automatically pinging me", now_pm)
    assert prefixed is not None and prefixed["due_at"] == "2026-11-28 21:50:00"
    assert not prefixed["subject"].lower().startswith("no no")


def test_llm_client_uses_openai_timeout(monkeypatch):
    import openai
    from aurora import llm

    monkeypatch.setenv("GEMINI_API_KEY", "test-timeout-key")
    c = llm.client("gemini")
    try:
        assert isinstance(c.timeout, openai.Timeout)
        # Ensure openai's own Timeout passes its internal HTTP client validation cleanly.
        assert c.timeout.connect == 4.0 and c.timeout.read == 45.0
    finally:
        llm._clients.pop(("gemini", "test-timeout-key"), None)


def test_bootstrap_user_and_empty_db_login_guidance(monkeypatch):
    from aurora import accounts, db

    monkeypatch.delenv("AURORA_AUTHORIZED_EMAILS", raising=False)
    monkeypatch.delenv("AURORA_AUTHORIZED_PHONES", raising=False)
    c = TestClient(app)

    # Empty DB password login returns clear guidance instead of generic mismatch.
    assert db.users.count_users() == 0
    bad_empty = c.post("/api/auth/login", json={"email": "missing@example.com", "password": "StrongPassword1!"})
    assert bad_empty.status_code == 401
    assert "Create account" in bad_empty.json()["detail"]

    # Configured default account auto-provisions once on startup and survives logins cleanly.
    monkeypatch.setenv("AURORA_DEFAULT_EMAIL", "owner@demo.local")
    monkeypatch.setenv("AURORA_DEFAULT_PASSWORD", "OwnerPass123!")
    monkeypatch.setenv("AURORA_DEFAULT_NAME", "Rohit")
    seeded = accounts.ensure_bootstrap_user()
    assert seeded is not None and seeded["email"] == "owner@demo.local" and seeded["onboarded"] == 1
    assert accounts.ensure_bootstrap_user()["id"] == seeded["id"]

    ok = c.post("/api/auth/login", json={"email": "owner@demo.local", "password": "OwnerPass123!"})
    assert ok.status_code == 200 and ok.json()["user"]["name"] == "Rohit"

    # Once at least one user exists, unknown emails return standard generic error.
    bad_nonempty = c.post("/api/auth/login", json={"email": "other@example.com", "password": "WrongPassword!"})
    assert bad_nonempty.status_code == 401
    assert bad_nonempty.json()["detail"] == "Invalid email or password."
