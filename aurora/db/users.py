"""Users, hashed auth sessions, OAuth nonces, and encrypted media connectors."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any, Dict, List, Optional

from aurora.db.core import row, rows, run


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def create_user(email: str, pw_hash: str, *, name: str = "", phone: str = "") -> Dict[str, Any]:
    clean_email = email.strip().lower()
    clean_phone = phone.strip()
    cur = run(
        "INSERT INTO users (email, phone, name, pw_hash) VALUES (?, ?, ?, ?)",
        (clean_email, clean_phone, name.strip(), pw_hash),
    )
    return get_by_id(int(cur.lastrowid))  # type: ignore[return-value]


def get_by_email(email: str) -> Optional[Dict[str, Any]]:
    return row("SELECT * FROM users WHERE email = ?", (email.strip().lower(),))


def get_by_phone(phone: str) -> Optional[Dict[str, Any]]:
    clean = phone.strip()
    if not clean:
        return None
    return row("SELECT * FROM users WHERE phone != '' AND phone = ?", (clean,))


def get_by_id(user_id: int) -> Optional[Dict[str, Any]]:
    return row("SELECT * FROM users WHERE id = ?", (user_id,))


def count_users() -> int:
    found = row("SELECT COUNT(*) AS n FROM users")
    return int(found["n"]) if found else 0


def update_profile(
    user_id: int,
    *,
    name: Optional[str] = None,
    onboarded: Optional[bool] = None,
    focus: Optional[str] = None,
    prefs: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    cur = get_by_id(user_id)
    if not cur:
        return None
    merged_prefs: Dict[str, Any] = {}
    try:
        merged_prefs = json.loads(cur.get("prefs_json") or "{}")
    except Exception:
        merged_prefs = {}
    if isinstance(prefs, dict):
        merged_prefs.update(prefs)
    run(
        "UPDATE users SET name = ?, onboarded = ?, focus = ?, prefs_json = ?, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (
            cur["name"] if name is None else name.strip(),
            cur["onboarded"] if onboarded is None else (1 if onboarded else 0),
            cur["focus"] if focus is None else focus.strip(),
            json.dumps(merged_prefs),
            user_id,
        ),
    )
    return get_by_id(user_id)


def create_session(token_hash: str, user_id: int, csrf_token: str, *, days: int = 30) -> None:
    expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=days)).isoformat()
    run(
        "INSERT INTO auth_sessions (token_hash, user_id, csrf_token, expires_at) VALUES (?, ?, ?, ?)",
        (token_hash, user_id, csrf_token, expires),
    )


def get_session(token_hash: str) -> Optional[Dict[str, Any]]:
    found = row("SELECT * FROM auth_sessions WHERE token_hash = ?", (token_hash,))
    if not found:
        return None
    if found["expires_at"] <= _now_iso():
        delete_session(token_hash)
        return None
    return found


def delete_session(token_hash: str) -> None:
    run("DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,))


def delete_user_sessions(user_id: int) -> None:
    run("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))


def upsert_media_connector(
    user_id: int,
    provider: str,
    *,
    account_email: str,
    account_name: str,
    mode: str,
    enc_token: str,
    enc_refresh: str = "",
    scopes: str = "",
) -> Dict[str, Any]:
    run(
        "INSERT INTO media_connectors "
        "(user_id, provider, status, account_email, account_name, mode, enc_token, enc_refresh, scopes, connected_at) "
        "VALUES (?, ?, 'connected', ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(user_id, provider) DO UPDATE SET "
        "status = 'connected', account_email = excluded.account_email, "
        "account_name = excluded.account_name, mode = excluded.mode, "
        "enc_token = excluded.enc_token, enc_refresh = excluded.enc_refresh, "
        "scopes = excluded.scopes, connected_at = CURRENT_TIMESTAMP",
        (user_id, provider, account_email.strip(), account_name.strip(),
         mode, enc_token, enc_refresh, scopes),
    )
    return get_media_connector(user_id, provider)  # type: ignore[return-value]


def get_media_connector(user_id: int, provider: str) -> Optional[Dict[str, Any]]:
    return row(
        "SELECT * FROM media_connectors WHERE user_id = ? AND provider = ?",
        (user_id, provider),
    )


def list_media_connectors(user_id: int) -> List[Dict[str, Any]]:
    return rows(
        "SELECT * FROM media_connectors WHERE user_id = ? ORDER BY provider",
        (user_id,),
    )


def delete_media_connector(user_id: int, provider: str) -> bool:
    cur = run(
        "DELETE FROM media_connectors WHERE user_id = ? AND provider = ?",
        (user_id, provider),
    )
    return cur.rowcount > 0


def save_oauth_state(state: str, user_id: int, provider: str, verifier: str, *, ttl_minutes: int = 10) -> None:
    expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=ttl_minutes)).isoformat()
    run(
        "INSERT INTO oauth_states (state, user_id, provider, verifier, expires_at) VALUES (?, ?, ?, ?, ?)",
        (state, user_id, provider, verifier, expires),
    )


def pop_oauth_state(state: str, provider: str) -> Optional[Dict[str, Any]]:
    found = row(
        "SELECT * FROM oauth_states WHERE state = ? AND provider = ?",
        (state, provider),
    )
    if not found:
        return None
    run("DELETE FROM oauth_states WHERE state = ?", (state,))
    if found["expires_at"] <= _now_iso():
        return None
    return found


def add_authorized_email(email: str, added_by: str = "") -> None:
    clean = email.strip().lower()
    if not clean:
        return
    run(
        "INSERT OR IGNORE INTO authorized_emails (email, added_by) VALUES (?, ?)",
        (clean, added_by.strip()),
    )


def remove_authorized_email(email: str) -> bool:
    return run("DELETE FROM authorized_emails WHERE email = ?", (email.strip().lower(),)).rowcount > 0


def list_authorized_emails() -> List[str]:
    return [r["email"] for r in rows("SELECT email FROM authorized_emails ORDER BY created_at ASC")]


def add_authorized_phone(phone: str, added_by: str = "") -> None:
    clean = phone.strip()
    if not clean:
        return
    run(
        "INSERT OR IGNORE INTO authorized_phones (phone, added_by) VALUES (?, ?)",
        (clean, added_by.strip()),
    )


def remove_authorized_phone(phone: str) -> bool:
    return run("DELETE FROM authorized_phones WHERE phone = ?", (phone.strip(),)).rowcount > 0


def list_authorized_phones() -> List[str]:
    return [r["phone"] for r in rows("SELECT phone FROM authorized_phones ORDER BY created_at ASC")]


def save_email_code(email: str, code_hash: str, *, ttl_minutes: int = 10) -> None:
    clean = email.strip().lower()
    expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=ttl_minutes)).isoformat()
    run(
        "INSERT INTO email_verifications (email, code_hash, attempts, expires_at) "
        "VALUES (?, ?, 0, ?) "
        "ON CONFLICT(email) DO UPDATE SET "
        "code_hash = excluded.code_hash, attempts = 0, expires_at = excluded.expires_at, "
        "created_at = CURRENT_TIMESTAMP",
        (clean, code_hash, expires),
    )


def get_email_code(email: str) -> Optional[Dict[str, Any]]:
    clean = email.strip().lower()
    found = row("SELECT * FROM email_verifications WHERE email = ?", (clean,))
    if not found:
        return None
    if found["expires_at"] <= _now_iso():
        delete_email_code(clean)
        return None
    return found


def increment_email_code_attempt(email: str) -> int:
    clean = email.strip().lower()
    run("UPDATE email_verifications SET attempts = attempts + 1 WHERE email = ?", (clean,))
    found = row("SELECT attempts FROM email_verifications WHERE email = ?", (clean,))
    return int(found["attempts"]) if found else 99


def delete_email_code(email: str) -> None:
    run("DELETE FROM email_verifications WHERE email = ?", (email.strip().lower(),))


def purge_expired_auth_rows() -> None:
    now = _now_iso()
    run("DELETE FROM auth_sessions WHERE expires_at <= ?", (now,))
    run("DELETE FROM email_verifications WHERE expires_at <= ?", (now,))
    run("DELETE FROM oauth_states WHERE expires_at <= ?", (now,))
