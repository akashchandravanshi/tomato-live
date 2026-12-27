"""Focused tests for access-token creation and verification."""

from datetime import datetime, timedelta, timezone

import pytest
from jose import jwt

from app.core import security
from app.core.config import Settings


TEST_SECRET = "isolated-test-only-jwt-secret-value-at-least-32-bytes"
TEST_ALGORITHM = "HS256"
TEST_EXPIRATION_MINUTES = 20


@pytest.fixture
def token_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings = Settings(
        _env_file=None,
        jwt_secret_key=TEST_SECRET,
        jwt_algorithm=TEST_ALGORITHM,
        access_token_expiration_minutes=TEST_EXPIRATION_MINUTES,
    )
    monkeypatch.setattr(security, "get_settings", lambda: settings)
    return settings


def encode_test_token(
    claims: dict[str, object],
    *,
    key: str = TEST_SECRET,
    algorithm: str = TEST_ALGORITHM,
) -> str:
    return jwt.encode(claims, key, algorithm=algorithm)


def test_access_token_creation_and_verification(token_settings: Settings) -> None:
    token = security.create_access_token("user-123")

    claims = security.verify_access_token(token)

    assert claims is not None
    assert claims["sub"] == "user-123"
    assert isinstance(claims["iat"], int)
    assert isinstance(claims["exp"], int)
    assert claims["exp"] - claims["iat"] == TEST_EXPIRATION_MINUTES * 60


def test_expired_access_token_is_rejected(token_settings: Settings) -> None:
    now = datetime.now(timezone.utc)
    token = encode_test_token(
        {
            "sub": "user-123",
            "iat": int((now - timedelta(minutes=2)).timestamp()),
            "exp": int((now - timedelta(minutes=1)).timestamp()),
        }
    )

    assert security.verify_access_token(token) is None


def test_tampered_access_token_is_rejected(token_settings: Settings) -> None:
    token = security.create_access_token("user-123")
    header, payload, signature = token.split(".")
    replacement = "A" if signature[0] != "A" else "B"
    tampered_token = f"{header}.{payload}.{replacement}{signature[1:]}"

    assert security.verify_access_token(tampered_token) is None


def test_token_with_invalid_signature_is_rejected(token_settings: Settings) -> None:
    now = datetime.now(timezone.utc)
    token = encode_test_token(
        {
            "sub": "user-123",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        key="different-isolated-test-key-not-the-configured-key",
    )

    assert security.verify_access_token(token) is None


def test_malformed_token_is_rejected(token_settings: Settings) -> None:
    assert security.verify_access_token("not-a-jwt") is None


def test_missing_subject_is_rejected(token_settings: Settings) -> None:
    now = datetime.now(timezone.utc)
    token = encode_test_token(
        {
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        }
    )

    assert security.verify_access_token(token) is None


def test_missing_required_time_claim_is_rejected(
    token_settings: Settings,
) -> None:
    now = int(datetime.now(timezone.utc).timestamp())
    missing_exp = encode_test_token({"sub": "user-123", "iat": now})
    missing_iat = encode_test_token({"sub": "user-123", "exp": now + 300})

    assert security.verify_access_token(missing_exp) is None
    assert security.verify_access_token(missing_iat) is None


def test_token_signed_with_unconfigured_algorithm_is_rejected(
    token_settings: Settings,
) -> None:
    now = datetime.now(timezone.utc)
    token = encode_test_token(
        {
            "sub": "user-123",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        algorithm="HS384",
    )

    assert security.verify_access_token(token) is None


def test_empty_subject_cannot_be_created_or_verified(token_settings: Settings) -> None:
    with pytest.raises(ValueError, match="subject must not be empty"):
        security.create_access_token("  ")

    now = datetime.now(timezone.utc)
    token = encode_test_token(
        {
            "sub": "   ",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        }
    )
    assert security.verify_access_token(token) is None
