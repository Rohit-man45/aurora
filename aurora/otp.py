"""Authorized allowlist and 6-digit verification codes (email SMTP, Twilio SMS, or local console)."""

from __future__ import annotations

import hmac
import os
import re
import secrets
import smtplib
import threading
import time
from email.message import EmailMessage
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from aurora import config, db
from aurora.security import (
    check_rate_limit,
    clear_auth_failures,
    hash_password,
    new_token,
    record_auth_failure,
    token_digest,
)

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_PHONE_CLEAN_RE = re.compile(r"[\s().\-]+")

LOCAL_OTP_TTL_SECONDS = float(os.getenv("AURORA_OTP_FILE_TTL_SECONDS", "30") or "30")
_LOCAL_OTP_LOCK = threading.Lock()
_LOCAL_OTPS: Dict[Tuple[str, str], Dict[str, Any]] = {}
_LOCAL_OTP_TIMERS: Dict[Tuple[str, str], threading.Timer] = {}


def local_otp_file_path() -> str:
    """Path where local non-SMTP/SMS verification codes are saved briefly."""
    override = os.getenv("AURORA_OTP_FILE", "").strip()
    if override:
        return os.path.abspath(override)
    db_path = os.getenv("AURORA_TEST_DB", "").strip() or config.DB_PATH
    base_dir = os.path.dirname(os.path.abspath(db_path))
    return os.path.join(base_dir, "otp_codes.txt")


def _flush_local_otp_file_locked(path: str) -> None:
    """Write active local OTPs to `path`, or delete `path` once none remain."""
    now = time.monotonic()
    expired = [k for k, v in _LOCAL_OTPS.items() if k[0] == path and v["expires_mono"] <= now]
    for k in expired:
        _LOCAL_OTPS.pop(k, None)
        t = _LOCAL_OTP_TIMERS.pop(k, None)
        if t is not None:
            t.cancel()

    active = [v for (p, _), v in _LOCAL_OTPS.items() if p == path]
    if not active:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return

    ttl_secs = max(1, int(round(max(v["ttl"] for v in active))))
    lines = [
        f"Aurora Local Verification Codes (auto-deletes after {ttl_secs}s)",
        "=" * 58,
    ]
    for entry in active:
        left = max(1, int(round(entry["expires_mono"] - now)))
        lines.extend([
            f"Target: {entry['target']} ({entry['kind']})",
            f"Code:   {entry['code']}",
            f"Issued: {entry['issued']} (deletes in ~{left}s)",
            "",
        ])
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines).rstrip() + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _expire_local_otp(path: str, target: str) -> None:
    with _LOCAL_OTP_LOCK:
        _LOCAL_OTP_TIMERS.pop((path, target), None)
        _flush_local_otp_file_locked(path)


def _save_local_otp(target: str, kind: str, code: str) -> Tuple[str, int]:
    """Persist OTP to otp_codes.txt and auto-delete it after LOCAL_OTP_TTL_SECONDS."""
    path = local_otp_file_path()
    ttl = max(0.05, float(LOCAL_OTP_TTL_SECONDS))
    key = (path, target)
    with _LOCAL_OTP_LOCK:
        old = _LOCAL_OTP_TIMERS.pop(key, None)
        if old is not None:
            old.cancel()
        _LOCAL_OTPS[key] = {
            "target": target,
            "kind": kind,
            "code": code,
            "issued": time.strftime("%Y-%m-%d %H:%M:%S"),
            "expires_mono": time.monotonic() + ttl,
            "ttl": ttl,
        }
        _flush_local_otp_file_locked(path)
        timer = threading.Timer(ttl + 0.05, _expire_local_otp, args=(path, target))
        timer.daemon = True
        _LOCAL_OTP_TIMERS[key] = timer
        timer.start()
    return path, max(1, int(round(ttl)))


def _remove_local_otp(target: str) -> None:
    path = local_otp_file_path()
    key = (path, target)
    with _LOCAL_OTP_LOCK:
        old = _LOCAL_OTP_TIMERS.pop(key, None)
        if old is not None:
            old.cancel()
        _LOCAL_OTPS.pop(key, None)
        _flush_local_otp_file_locked(path)


def validate_email(email: str) -> str:
    """Normalize and validate an email address."""
    clean = (email or "").strip().lower()
    if not _EMAIL_RE.match(clean) or len(clean) > 180:
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    return clean


def normalize_phone(phone: str) -> str:
    """Normalize a mobile number into canonical E.164 (+<country><digits>)."""
    raw = _PHONE_CLEAN_RE.sub("", (phone or "").strip())
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    if raw.startswith("+"):
        digits = raw[1:]
        if not digits.isdigit() or not (8 <= len(digits) <= 15) or digits.startswith("0"):
            raise HTTPException(status_code=400, detail="Enter a valid mobile number (e.g. +919876543210).")
        return "+" + digits
    digits = re.sub(r"[^0-9]", "", raw)
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not (10 <= len(digits) <= 15):
        raise HTTPException(status_code=400, detail="Enter a valid mobile number with country code (e.g. +919876543210).")
    cc = re.sub(r"[^0-9]", "", os.getenv("AURORA_DEFAULT_COUNTRY_CODE", "1")) or "1"
    return f"+{cc}{digits}" if len(digits) == 10 else f"+{digits}"


def parse_identifier(identifier: str) -> Tuple[str, str]:
    """Classify an identifier as ('email', clean_email) or ('phone', clean_phone)."""
    raw = (identifier or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Enter an authorized email or mobile number.")
    if "@" in raw:
        return "email", validate_email(raw)
    return "phone", normalize_phone(raw)


def authorized_patterns() -> List[str]:
    """Allowlisted email patterns from AURORA_AUTHORIZED_EMAILS and SQLite."""
    raw = os.getenv("AURORA_AUTHORIZED_EMAILS", "")
    env_items = [p.strip().lower() for p in re.split(r"[,;\s]+", raw) if p and p.strip()]
    db_items = [e.strip().lower() for e in db.users.list_authorized_emails() if e.strip()]
    seen: List[str] = []
    for item in (*env_items, *db_items):
        if item not in seen:
            seen.append(item)
    return seen


def authorized_phone_patterns() -> List[str]:
    """Allowlisted E.164 mobile numbers from AURORA_AUTHORIZED_PHONES and SQLite."""
    raw = os.getenv("AURORA_AUTHORIZED_PHONES", "")
    items: List[str] = []
    for p in (*re.split(r"[,;\s]+", raw), *db.users.list_authorized_phones()):
        tok = (p or "").strip()
        if not tok:
            continue
        try:
            norm = normalize_phone(tok)
        except HTTPException:
            continue
        if norm not in items:
            items.append(norm)
    return items


def is_email_authorized(email: str) -> bool:
    clean = validate_email(email)
    patterns = authorized_patterns()
    phones = authorized_phone_patterns()
    if not patterns and not phones:
        return True
    if patterns:
        for pat in patterns:
            if pat == clean:
                return True
            if pat.startswith("*@") and len(pat) > 2 and clean.endswith(pat[1:]):
                return True
            if pat.startswith("@") and len(pat) > 1 and clean.endswith(pat):
                return True
    return False


def is_phone_authorized(phone: str) -> bool:
    clean = normalize_phone(phone)
    patterns = authorized_patterns()
    phones = authorized_phone_patterns()
    if not patterns and not phones:
        return True
    if phones:
        return clean in phones
    return False


def require_authorized_target(identifier: str) -> Tuple[str, str]:
    kind, clean = parse_identifier(identifier)
    if kind == "email" and not is_email_authorized(clean):
        raise HTTPException(status_code=403, detail="This email is not authorized to access Aurora.")
    if kind == "phone" and not is_phone_authorized(clean):
        raise HTTPException(status_code=403, detail="This mobile number is not authorized to access Aurora.")
    return kind, clean


def require_authorized_email(email: str) -> str:
    _, clean = require_authorized_target(validate_email(email))
    return clean


def smtp_configured() -> bool:
    return bool(os.getenv("SMTP_HOST", "").strip())


def sms_configured() -> bool:
    return bool(
        os.getenv("TWILIO_ACCOUNT_SID", "").strip()
        and os.getenv("TWILIO_AUTH_TOKEN", "").strip()
        and os.getenv("TWILIO_FROM_NUMBER", "").strip()
    )


def _send_sms_code(to_phone: str, code: str) -> None:
    import httpx

    sid = os.environ["TWILIO_ACCOUNT_SID"].strip()
    tok = os.environ["TWILIO_AUTH_TOKEN"].strip()
    sender = os.environ["TWILIO_FROM_NUMBER"].strip()
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    with httpx.Client(timeout=12) as http:
        resp = http.post(
            url,
            auth=(sid, tok),
            data={
                "To": to_phone,
                "From": sender,
                "Body": f"Your Aurora security verification code is {code}. Valid for 10 minutes.",
            },
        )
        resp.raise_for_status()


def _send_smtp_code(to_email: str, code: str) -> None:
    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "587") or "587")
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASS", "").strip()
    sender = os.getenv("SMTP_FROM", "").strip() or user or f"aurora@{host}"
    use_starttls = os.getenv("SMTP_STARTTLS", "1").strip().lower() not in ("0", "false", "no")

    msg = EmailMessage()
    msg["Subject"] = f"Your Aurora verification code: {code}"
    msg["From"] = sender
    msg["To"] = to_email
    msg.set_content(
        f"Your Aurora verification code is: {code}\n\n"
        "This code expires in 10 minutes. If you did not request it, ignore this email."
    )
    msg.add_alternative(
        "<div style='font-family:-apple-system,Segoe UI,sans-serif;padding:24px;"
        "background:#07090f;color:#f8fafc;border-radius:16px;'>"
        "<h2 style='margin:0 0 8px;font-weight:600;'>Aurora Verification</h2>"
        "<p style='color:#cbd5e1;margin:0 0 18px;'>Use this code to verify your authorized email:</p>"
        f"<div style='font-size:28px;font-weight:700;letter-spacing:6px;padding:14px 18px;"
        f"background:#111622;border:1px solid #2b3448;border-radius:12px;display:inline-block;'>{code}</div>"
        "<p style='color:#94a3b8;font-size:12px;margin:18px 0 0;'>Expires in 10 minutes.</p></div>",
        subtype="html",
    )

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=12) as srv:
            if user and password:
                srv.login(user, password)
            srv.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=12) as srv:
            if use_starttls:
                srv.starttls()
            if user and password:
                srv.login(user, password)
            srv.send_message(msg)


def request_verification_code(identifier: str, *, client_key: str) -> Dict[str, Any]:
    """Enforce allowlist, rate-limit, and dispatch/log a hashed 6-digit verification code."""
    kind, clean = require_authorized_target(identifier)
    rate_key = f"otp_req:{client_key}:{clean}"
    if not check_rate_limit(rate_key):
        raise HTTPException(status_code=429, detail="Too many verification requests. Wait a few minutes.")
    record_auth_failure(rate_key)
    code = f"{secrets.randbelow(900000) + 100000}"
    db.users.save_email_code(clean, token_digest(f"{clean}:{code}"), ttl_minutes=10)

    delivery = "console"
    otp_file: Optional[str] = None
    otp_file_ttl: Optional[int] = None
    if kind == "email" and smtp_configured():
        try:
            _send_smtp_code(clean, code)
            delivery = "smtp"
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Could not deliver verification email: {str(exc)[:100]}") from exc
    elif kind == "phone" and sms_configured():
        try:
            _send_sms_code(clean, code)
            delivery = "sms"
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Could not send verification SMS: {str(exc)[:100]}") from exc
    else:
        path, ttl_secs = _save_local_otp(clean, kind, code)
        otp_file = os.path.basename(path)
        otp_file_ttl = ttl_secs
        print(f"[aurora-auth] Verification code for {clean}: {code} (saved in {path}, auto-deletes in {ttl_secs}s)", flush=True)

    payload: Dict[str, Any] = {
        "ok": True,
        "kind": kind,
        "identifier": clean,
        "email": clean if kind == "email" else "",
        "phone": clean if kind == "phone" else "",
        "delivery": delivery,
        "expires_seconds": 600,
    }
    if otp_file:
        payload["otp_file"] = otp_file
        payload["otp_file_ttl"] = otp_file_ttl
    return payload


def request_email_code(email: str, *, client_key: str) -> Dict[str, Any]:
    return request_verification_code(validate_email(email), client_key=client_key)


def verify_verification_code(identifier: str, code: str, *, client_key: str) -> Dict[str, Any]:
    """Verify the 6-digit OTP and load or provision the authorized user row."""
    kind, clean = require_authorized_target(identifier)
    rate_key = f"otp_verify:{client_key}:{clean}"
    if not check_rate_limit(rate_key):
        raise HTTPException(status_code=429, detail="Too many incorrect codes. Wait a few minutes.")
    digits = re.sub(r"[^0-9]", "", (code or ""))
    if len(digits) != 6:
        raise HTTPException(status_code=400, detail="Enter the 6-digit verification code.")

    saved = db.users.get_email_code(clean)
    if not saved:
        record_auth_failure(rate_key)
        raise HTTPException(status_code=401, detail="Verification code expired or not found. Request a new code.")

    expected_hash = saved["code_hash"]
    actual_hash = token_digest(f"{clean}:{digits}")
    if not hmac.compare_digest(actual_hash.encode("utf-8"), expected_hash.encode("utf-8")):
        record_auth_failure(rate_key)
        attempts = db.users.increment_email_code_attempt(clean)
        if attempts >= 5:
            db.users.delete_email_code(clean)
            _remove_local_otp(clean)
            raise HTTPException(status_code=401, detail="Too many incorrect guesses. Request a new code.")
        raise HTTPException(status_code=401, detail="Invalid verification code.")

    db.users.delete_email_code(clean)
    _remove_local_otp(clean)
    clear_auth_failures(rate_key)
    clear_auth_failures(f"otp_req:{client_key}:{clean}")
    db.users.purge_expired_auth_rows()

    if kind == "phone":
        user = db.users.get_by_phone(clean)
        if not user:
            digits_only = re.sub(r"[^0-9]", "", clean)
            user = db.users.create_user(
                f"{digits_only}@phone.aurora.local",
                hash_password(new_token(32)),
                name="",
                phone=clean,
            )
    else:
        user = db.users.get_by_email(clean)
        if not user:
            user = db.users.create_user(clean, hash_password(new_token(32)), name="")
    return user


def verify_email_code(email: str, code: str, *, client_key: str) -> Dict[str, Any]:
    return verify_verification_code(validate_email(email), code, client_key=client_key)
