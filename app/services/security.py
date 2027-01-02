import base64
import hashlib
import time
from fastapi import HTTPException, Request

from app.config import get_settings

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover
    Fernet = None  # type: ignore[assignment]
    InvalidToken = Exception  # type: ignore[assignment,misc]

_ENC_PREFIX = "enc:v1:"
_RATE_BUCKETS: dict[str, list[float]] = {}
_OTP_FAILURES: dict[str, int] = {}


def get_client_ip(request: Request) -> str:
    """Extract real client IP behind Railway/reverse proxy."""
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_rate_limit(bucket: str, key: str, max_attempts: int, window_seconds: int = 60) -> None:
    """In-memory sliding-window rate limiter; raises HTTP 429 when exceeded."""
    now = time.monotonic()
    full_key = f"{bucket}:{key}"
    hits = [ts for ts in _RATE_BUCKETS.get(full_key, []) if now - ts < window_seconds]
    if len(hits) >= max_attempts:
        _RATE_BUCKETS[full_key] = hits
        raise HTTPException(
            status_code=429,
            detail="Too many attempts. Please wait a minute and try again.",
        )
    hits.append(now)
    _RATE_BUCKETS[full_key] = hits


def record_otp_failure(email: str, max_failures: int = 5) -> bool:
    """Increment failed OTP attempts for email; returns True when locked/invalidated."""
    clean = email.strip().lower()
    count = _OTP_FAILURES.get(clean, 0) + 1
    _OTP_FAILURES[clean] = count
    if count >= max_failures:
        _OTP_FAILURES.pop(clean, None)
        return True
    return False


def clear_otp_failures(email: str) -> None:
    _OTP_FAILURES.pop(email.strip().lower(), None)


def _get_fernet() -> "Fernet | None":
    if Fernet is None:
        return None
    settings = get_settings()
    raw_seed = (settings.data_encryption_key or f"{settings.admin_api_key}:{settings.webhook_secret}").encode("utf-8")
    derived = base64.urlsafe_b64encode(hashlib.sha256(raw_seed).digest())
    return Fernet(derived)


def encrypt_secret(plaintext: str) -> str:
    """Encrypt sensitive string at rest with Fernet (`enc:v1:...`)."""
    if not plaintext:
        return ""
    if plaintext.startswith(_ENC_PREFIX):
        return plaintext
    f = _get_fernet()
    if f is None:
        return plaintext
    token = f.encrypt(plaintext.encode("utf-8")).decode("utf-8")
    return f"{_ENC_PREFIX}{token}"


def decrypt_secret(stored: str) -> str:
    """Decrypt `enc:v1:...` secret; returns legacy plaintext unchanged."""
    if not stored:
        return ""
    if not stored.startswith(_ENC_PREFIX):
        return stored
    f = _get_fernet()
    if f is None:
        return stored
    raw = stored[len(_ENC_PREFIX):]
    try:
        return f.decrypt(raw.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return ""
