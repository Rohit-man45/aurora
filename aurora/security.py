"""Cryptographic primitives for Aurora authentication and connector tokens.

Passwords use scrypt (N=16384, r=8, p=1) with random 16-byte per-user salts.
Session tokens are generated via secrets.token_urlsafe(32) and hashed with
SHA-256 before persistence so a DB read cannot impersonate active users.
Media connector tokens are encrypted at rest with Fernet (AES-128-CBC + HMAC).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import deque
from typing import Deque, Dict, Optional

from cryptography.fernet import Fernet, InvalidToken

from aurora import config

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32

_fernet_lock = threading.Lock()
_cached_fernet: Optional[Fernet] = None

# Per-key sliding-window brute-force limiter (in memory)
_RATE_LOCK = threading.Lock()
_ATTEMPTS: Dict[str, Deque[float]] = {}
_MAX_ATTEMPTS = 12
_WINDOW_SECS = 300.0
_MAX_TRACKED_KEYS = 4096


def session_scope_key(session_id: str, user_id: Optional[int] = None) -> str:
    """Namespace an in-memory session key by authenticated owner."""
    sid = (session_id or "").strip()
    if not sid:
        return ""
    prefix = f"u:{int(user_id)}" if user_id is not None else "anon"
    return f"{prefix}:{sid}"


def hash_password(password: str) -> str:
    """Hash a password with scrypt and a random 16-byte salt."""
    salt = os.urandom(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return "scrypt$%s$%s" % (
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password in constant time against a stored scrypt hash."""
    try:
        algo, salt_b64, digest_b64 = stored_hash.split("$", 2)
        if algo != "scrypt":
            return False
        salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
        expected = base64.urlsafe_b64decode(digest_b64.encode("ascii"))
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=_SCRYPT_N,
            r=_SCRYPT_R,
            p=_SCRYPT_P,
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def new_token(n_bytes: int = 32) -> str:
    return secrets.token_urlsafe(n_bytes)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _fernet() -> Fernet:
    """Resolve or persist the local symmetric encryption key for stored tokens."""
    global _cached_fernet
    with _fernet_lock:
        if _cached_fernet is not None:
            return _cached_fernet
        env_secret = os.getenv("AURORA_SECRET_KEY", "").strip()
        if env_secret:
            raw = hashlib.sha256(env_secret.encode("utf-8")).digest()
            _cached_fernet = Fernet(base64.urlsafe_b64encode(raw))
            return _cached_fernet

        if config.DB_PATH == ":memory:" or os.getenv("AURORA_TEST_DB"):
            _cached_fernet = Fernet(Fernet.generate_key())
            return _cached_fernet

        db_dir = os.path.dirname(os.path.abspath(config.DB_PATH)) or "."
        key_file = os.path.join(db_dir, ".aurora_secret")
        if os.path.exists(key_file):
            with open(key_file, "rb") as fh:
                key_bytes = fh.read().strip()
        else:
            key_bytes = Fernet.generate_key()
            try:
                fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(key_bytes)
            except OSError:
                pass
        _cached_fernet = Fernet(key_bytes)
        return _cached_fernet


def encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, Exception):
        return ""


def _prune_attempts_locked(now: float) -> None:
    stale = []
    for k, bucket in _ATTEMPTS.items():
        while bucket and now - bucket[0] > _WINDOW_SECS:
            bucket.popleft()
        if not bucket:
            stale.append(k)
    for k in stale:
        _ATTEMPTS.pop(k, None)


def check_rate_limit(key: str) -> bool:
    """True when the caller is still under the auth rate limit."""
    now = time.monotonic()
    with _RATE_LOCK:
        bucket = _ATTEMPTS.get(key)
        if not bucket:
            return True
        while bucket and now - bucket[0] > _WINDOW_SECS:
            bucket.popleft()
        if not bucket:
            _ATTEMPTS.pop(key, None)
            return True
        return len(bucket) < _MAX_ATTEMPTS


def record_auth_failure(key: str) -> None:
    now = time.monotonic()
    with _RATE_LOCK:
        if key not in _ATTEMPTS and len(_ATTEMPTS) >= _MAX_TRACKED_KEYS:
            _prune_attempts_locked(now)
            while len(_ATTEMPTS) >= _MAX_TRACKED_KEYS:
                oldest = next(iter(_ATTEMPTS))
                _ATTEMPTS.pop(oldest, None)
        bucket = _ATTEMPTS.setdefault(key, deque())
        while bucket and now - bucket[0] > _WINDOW_SECS:
            bucket.popleft()
        bucket.append(now)


def clear_auth_failures(key: str) -> None:
    with _RATE_LOCK:
        _ATTEMPTS.pop(key, None)
