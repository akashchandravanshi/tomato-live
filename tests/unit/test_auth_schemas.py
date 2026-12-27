"""Focused validation tests for authentication schemas and roles."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.models.enums import UserRole
from app.schemas.auth import (
    MAX_PASSWORD_LENGTH,
    TokenResponse,
    UserLoginRequest,
    UserRegistrationRequest,
    UserResponse,
)


def test_valid_registration_preserves_password_exactly() -> None:
    password = "  test-only-passphrase with spaces  "

    request = UserRegistrationRequest(
        email="customer@example.com",
        password=password,
    )

    assert str(request.email) == "customer@example.com"
    assert request.password.get_secret_value() == password
    assert "role" not in UserRegistrationRequest.model_fields


def test_registration_rejects_invalid_email() -> None:
    with pytest.raises(ValidationError):
        UserRegistrationRequest(email="not-an-email", password="valid test passphrase")


@pytest.mark.parametrize("password", ("", "   ", "\t\n"))
def test_registration_rejects_empty_or_whitespace_password(password: str) -> None:
    with pytest.raises(ValidationError, match="Password must not be empty"):
        UserRegistrationRequest(email="customer@example.com", password=password)


def test_registration_rejects_excessively_long_password() -> None:
    with pytest.raises(ValidationError, match="must not exceed"):
        UserRegistrationRequest(
            email="customer@example.com",
            password="x" * (MAX_PASSWORD_LENGTH + 1),
        )


def test_registration_rejects_unexpected_role_field() -> None:
    with pytest.raises(ValidationError, match="role"):
        UserRegistrationRequest(
            email="customer@example.com",
            password="valid test passphrase",
            role="RIDER",
        )


def test_user_response_contains_no_password_or_password_hash() -> None:
    response = UserResponse(
        id=7,
        email="customer@example.com",
        role=UserRole.CUSTOMER,
        is_active=True,
        created_at=datetime(2026, 12, 25, tzinfo=timezone.utc),
    )

    response_fields = set(UserResponse.model_fields)
    serialized = response.model_dump_json()

    assert "password" not in response_fields
    assert "password_hash" not in response_fields
    assert "password" not in serialized
    assert "password_hash" not in serialized


@pytest.mark.parametrize(
    "role",
    (UserRole.CUSTOMER, UserRole.RESTAURANT, UserRole.RIDER),
)
def test_supported_roles_are_valid(role: UserRole) -> None:
    assert UserRole(role.value) is role


def test_unsupported_role_is_rejected() -> None:
    with pytest.raises(ValueError):
        UserRole("ADMIN")


def test_login_and_token_response_schemas_validate() -> None:
    login = UserLoginRequest(
        email="customer@example.com",
        password="valid test passphrase",
    )
    token = TokenResponse(access_token="test-only-token", expires_in=1800)

    assert login.email == "customer@example.com"
    assert token.token_type == "bearer"
    assert token.expires_in == 1800
