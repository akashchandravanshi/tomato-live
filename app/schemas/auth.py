"""Validated request and response schemas for authentication APIs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, field_validator

from app.models.enums import UserRole


MAX_PASSWORD_LENGTH = 1024


class _CredentialsRequest(BaseModel):
    """Common validated credentials accepted by register and login requests."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    email: EmailStr
    password: SecretStr

    @field_validator("password")
    @classmethod
    def validate_password(cls, password: SecretStr) -> SecretStr:
        """Reject blank or oversized passwords without changing valid input."""
        value = password.get_secret_value()
        if not value or not value.strip():
            raise ValueError("Password must not be empty or whitespace-only.")
        if len(value) > MAX_PASSWORD_LENGTH:
            raise ValueError(
                f"Password must not exceed {MAX_PASSWORD_LENGTH} characters."
            )
        return password


class UserRegistrationRequest(_CredentialsRequest):
    """Public user registration input; new users receive CUSTOMER role later."""


class UserLoginRequest(_CredentialsRequest):
    """Email and password credentials for a login request."""


class UserResponse(BaseModel):
    """Safe user fields suitable for API responses."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    role: UserRole
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    """Bearer access token returned after successful authentication."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
