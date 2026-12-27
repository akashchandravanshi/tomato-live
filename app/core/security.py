"""Password hashing utilities for application authentication."""

from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from jose import JWTError, jwt

from app.core.config import get_settings


# PasswordHasher uses Argon2id and its recommended default work parameters.
_password_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """Return a salted Argon2id hash containing its own parameters."""
    return _password_hasher.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    """Verify a password, returning False for mismatches or malformed hashes."""
    try:
        return _password_hasher.verify(hashed_password, password)
    except (InvalidHashError, VerificationError, TypeError, ValueError):
        return False


def check_needs_rehash(hashed_password: str) -> bool:
    """Return whether a valid hash uses parameters older than the current ones."""
    try:
        return _password_hasher.check_needs_rehash(hashed_password)
    except (InvalidHashError, VerificationError, TypeError, ValueError):
        return False


def create_access_token(subject: str) -> str:
    """Create a signed access token for a non-empty string subject."""
    if not subject.strip():
        raise ValueError("Token subject must not be empty or whitespace-only.")

    settings = get_settings()
    if settings.access_token_expiration_minutes <= 0:
        raise ValueError("Access-token expiration must be greater than zero.")

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=settings.access_token_expiration_minutes)
    claims = {
        "sub": subject,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return jwt.encode(
        claims,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def verify_access_token(token: str) -> dict[str, Any] | None:
    """Return validated claims, or None for invalid or expired access tokens."""
    settings = get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            options={
                "require_sub": True,
                "require_iat": True,
                "require_exp": True,
            },
        )

        subject = claims.get("sub")
        issued_at = claims.get("iat")
        expires_at = claims.get("exp")
        if not isinstance(subject, str) or not subject.strip():
            return None
        if not _is_numeric_date(issued_at) or not _is_numeric_date(expires_at):
            return None
        if expires_at <= issued_at:
            return None
        return claims
    except (JWTError, TypeError, ValueError, OverflowError):
        return None


def _is_numeric_date(value: object) -> bool:
    """Check a JWT NumericDate without accepting booleans or non-finite values."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
    )
