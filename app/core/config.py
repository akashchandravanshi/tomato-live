"""Central application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Any

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


JWT_SECRET_PLACEHOLDER = "FAKE_PLACEHOLDER_REPLACE_WITH_A_RANDOM_LOCAL_SECRET"


class DatabaseSettings(BaseSettings):
    """Database-only settings for tooling that must not load app secrets."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: str = "postgresql+psycopg://localhost:5432/tomato_live"


class Settings(BaseSettings):
    """Runtime settings for the Tomato Live application.

    Environment variables take precedence over values in the optional ``.env``
    file. Secret values are represented as ``SecretStr`` to reduce accidental
    disclosure in logs and debug output.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "Tomato Live API"
    environment: str = "development"
    debug: bool = True
    api_prefix: str = "/api"

    database_url: str = "postgresql+psycopg://localhost:5432/tomato_live"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret_key: SecretStr
    jwt_algorithm: str = "HS256"
    access_token_expiration_minutes: int = 30

    payment_webhook_secret: SecretStr | None = None

    def __init__(self, **values: Any) -> None:
        """Redact secret inputs from both rendered and structured errors."""
        try:
            super().__init__(**values)
        except ValidationError as error:
            safe_errors = error.errors()
            secret_fields = {"jwt_secret_key", "payment_webhook_secret"}
            for item in safe_errors:
                location = item.get("loc", ())
                if location and location[0] in secret_fields and "input" in item:
                    item["input"] = "[REDACTED]"
            raise ValidationError.from_exception_data(
                type(self).__name__, safe_errors
            ) from None

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_jwt_secret(cls, value: SecretStr) -> SecretStr:
        """Reject empty, known-placeholder, and undersized JWT secrets."""
        secret = value.get_secret_value()
        if not secret.strip():
            raise ValueError("JWT secret must not be empty or whitespace-only.")
        if secret.strip().casefold() == JWT_SECRET_PLACEHOLDER.casefold():
            raise ValueError("JWT secret must not use the documented placeholder value.")
        if len(secret.encode("utf-8")) < 32:
            raise ValueError("JWT secret must be at least 32 UTF-8 bytes long.")
        return value

    @field_validator("payment_webhook_secret")
    @classmethod
    def validate_payment_webhook_secret(
        cls, value: SecretStr | None
    ) -> SecretStr | None:
        """Reject an explicitly configured empty webhook secret."""
        if value is not None and not value.get_secret_value().strip():
            raise ValueError(
                "Payment webhook secret must not be empty or whitespace-only."
            )
        return value


def get_database_url() -> str:
    """Load only DATABASE_URL for tools such as Alembic."""
    return DatabaseSettings().database_url


@lru_cache
def get_settings() -> Settings:
    """Return the cached application settings instance."""
    return Settings()
