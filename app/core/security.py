"""Password hashing, JWT token generation/verification, and HMAC webhook verification."""

import hashlib
import hmac
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.bcrypt import BcryptHasher

from app.core.config import get_settings
from app.core.exceptions import UnauthorizedError

password_hash = PasswordHash((BcryptHasher(),))


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt via pwdlib."""
    return password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    return password_hash.verify(plain_password, hashed_password)


def create_access_token(
    subject: str | UUID,
    role: str,
    actor_id: str | UUID | None = None,
    email: str | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    """Create a signed JWT access token with role, subject, and optional actor_id."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    payload: dict[str, Any] = {
        "sub": str(subject),
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
        "type": "access",
    }
    if actor_id is not None:
        payload["actor_id"] = str(actor_id)
    if email is not None:
        payload["email"] = email
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and validate a JWT access token."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["sub", "role", "exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("Access token has expired", code="TOKEN_EXPIRED") from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("Invalid access token", code="INVALID_TOKEN") from exc

    if payload.get("type") not in (None, "access"):
        raise UnauthorizedError("Invalid token type", code="INVALID_TOKEN")
    return payload


def compute_webhook_signature(secret: str, timestamp: int, raw_body: bytes) -> str:
    """Compute hex HMAC-SHA256 signature for '<timestamp>.<raw_body>'."""
    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    return hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()


def parse_signature_header(header_value: str) -> tuple[int, str]:
    """Parse X-Signature header in format: t=<unix_seconds>,v1=<hex_hmac>."""
    if not header_value:
        raise UnauthorizedError("Missing X-Signature header", code="MISSING_SIGNATURE")

    parts: dict[str, str] = {}
    for item in header_value.split(","):
        if "=" not in item:
            continue
        k, v = item.strip().split("=", 1)
        parts[k.strip()] = v.strip()

    ts_raw = parts.get("t")
    sig_v1 = parts.get("v1")
    if not ts_raw or not sig_v1:
        raise UnauthorizedError(
            "Malformed X-Signature header; expected t=<unix>,v1=<hex>",
            code="INVALID_SIGNATURE_FORMAT",
        )
    try:
        timestamp = int(ts_raw)
    except ValueError as exc:
        raise UnauthorizedError(
            "Invalid timestamp in X-Signature header",
            code="INVALID_SIGNATURE_TIMESTAMP",
        ) from exc
    return timestamp, sig_v1.lower()


def verify_webhook_signature(
    header_value: str | None,
    raw_body: bytes,
    secret: str | None = None,
    tolerance_seconds: int | None = None,
    now_unix: int | None = None,
) -> int:
    """Verify HMAC-SHA256 webhook signature using constant-time comparison and replay window."""
    if not header_value:
        raise UnauthorizedError("Missing X-Signature header", code="MISSING_SIGNATURE")

    settings = get_settings()
    secret = settings.WEBHOOK_SECRET if secret is None else secret
    tolerance = settings.WEBHOOK_TOLERANCE_SECONDS if tolerance_seconds is None else tolerance_seconds
    current_ts = int(time.time()) if now_unix is None else now_unix

    timestamp, provided_sig = parse_signature_header(header_value)
    if abs(current_ts - timestamp) > tolerance:
        raise UnauthorizedError(
            "Webhook timestamp is outside the allowed tolerance window",
            code="STALE_WEBHOOK_TIMESTAMP",
        )

    expected_sig = compute_webhook_signature(secret, timestamp, raw_body).lower()
    if not hmac.compare_digest(expected_sig, provided_sig):
        raise UnauthorizedError("Invalid webhook signature", code="INVALID_WEBHOOK_SIGNATURE")

    return timestamp
