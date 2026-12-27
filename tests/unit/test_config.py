"""Focused validation tests for application configuration secrets."""

import secrets
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import (
    JWT_SECRET_PLACEHOLDER,
    PAYMENT_WEBHOOK_SECRET_PLACEHOLDER,
    DatabaseSettings,
    DispatchWorkerSettings,
    Settings,
    get_database_url,
)


@pytest.fixture(autouse=True)
def isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent process environment values from affecting Settings tests."""
    for variable in (
        "JWT_SECRET_KEY",
        "PAYMENT_WEBHOOK_SECRET",
        "APP_NAME",
        "ENVIRONMENT",
        "DEBUG",
        "API_PREFIX",
        "DATABASE_URL",
        "REDIS_URL",
        "JWT_ALGORITHM",
        "ACCESS_TOKEN_EXPIRATION_MINUTES",
        "EVAL_HOOKS_ENABLED",
        "DISPATCH_JOB_MAX_FAILURES",
    ):
        monkeypatch.delenv(variable, raising=False)


def make_settings(**overrides: object) -> Settings:
    """Build settings without reading a local dotenv file."""
    return Settings(_env_file=None, **overrides)


def test_missing_jwt_secret_is_rejected() -> None:
    with pytest.raises(ValidationError, match="jwt_secret_key"):
        make_settings()


def test_hs256_jwt_algorithm_is_accepted() -> None:
    settings = make_settings(
        jwt_secret_key="test-only-jwt-secret-value-at-least-32-bytes",
        jwt_algorithm="HS256",
    )

    assert settings.jwt_algorithm == "HS256"


def test_dispatch_worker_failure_limit_is_bounded_without_app_secrets() -> None:
    settings = DispatchWorkerSettings(_env_file=None)
    assert settings.dispatch_job_max_failures == 5

    with pytest.raises(ValidationError):
        DispatchWorkerSettings(_env_file=None, dispatch_job_max_failures=0)


def test_evaluation_hooks_require_an_explicit_environment_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVAL_HOOKS_ENABLED", "true")

    settings = make_settings(
        jwt_secret_key="test-only-jwt-secret-value-at-least-32-bytes",
    )

    assert settings.eval_hooks_enabled is True


@pytest.mark.parametrize("algorithm", ("HS384", "HS512", "RS256", "none", ""))
def test_unsupported_jwt_algorithms_are_rejected(algorithm: str) -> None:
    with pytest.raises(ValidationError, match="jwt_algorithm"):
        make_settings(
            jwt_secret_key="test-only-jwt-secret-value-at-least-32-bytes",
            jwt_algorithm=algorithm,
        )


def test_empty_jwt_secret_is_rejected() -> None:
    with pytest.raises(ValidationError, match="JWT secret must not be empty"):
        make_settings(jwt_secret_key="")


def test_whitespace_only_jwt_secret_is_rejected() -> None:
    with pytest.raises(ValidationError, match="JWT secret must not be empty"):
        make_settings(jwt_secret_key="   ")


@pytest.mark.parametrize(
    "placeholder",
    (
        JWT_SECRET_PLACEHOLDER,
        f" {JWT_SECRET_PLACEHOLDER} ",
        JWT_SECRET_PLACEHOLDER.lower(),
        f"  {JWT_SECRET_PLACEHOLDER.swapcase()}  ",
    ),
)
def test_known_jwt_placeholder_variants_are_rejected(placeholder: str) -> None:
    with pytest.raises(ValidationError, match="documented placeholder"):
        make_settings(jwt_secret_key=placeholder)


def test_jwt_secret_shorter_than_32_utf8_bytes_is_rejected() -> None:
    with pytest.raises(ValidationError, match="at least 32 UTF-8 bytes"):
        make_settings(jwt_secret_key="x" * 31)


def test_jwt_secret_of_exactly_32_utf8_bytes_is_accepted() -> None:
    secret = "a" * 32

    settings = make_settings(jwt_secret_key=secret)

    assert len(secret.encode("utf-8")) == 32
    assert settings.jwt_secret_key.get_secret_value() == secret


def test_jwt_secret_longer_than_32_utf8_bytes_is_accepted() -> None:
    secret = "a" * 33

    settings = make_settings(jwt_secret_key=secret)

    assert len(secret.encode("utf-8")) > 32
    assert settings.jwt_secret_key.get_secret_value() == secret


def test_multibyte_unicode_jwt_secret_uses_utf8_byte_count() -> None:
    exact_boundary_secret = chr(0x00E9) * 16
    below_boundary_secret = chr(0x00E9) * 15

    assert len(exact_boundary_secret) == 16
    assert len(exact_boundary_secret.encode("utf-8")) == 32
    assert len(below_boundary_secret) == 15
    assert len(below_boundary_secret.encode("utf-8")) == 30
    assert make_settings(jwt_secret_key=exact_boundary_secret)

    with pytest.raises(ValidationError, match="at least 32 UTF-8 bytes"):
        make_settings(jwt_secret_key=below_boundary_secret)


def test_valid_random_test_jwt_secret_is_accepted_as_secret_str() -> None:
    secret = secrets.token_urlsafe(32)

    settings = make_settings(jwt_secret_key=secret)

    assert isinstance(settings.jwt_secret_key, SecretStr)
    assert settings.jwt_secret_key.get_secret_value() == secret


def test_empty_payment_webhook_secret_is_rejected() -> None:
    with pytest.raises(
        ValidationError, match="Payment webhook secret must not be empty"
    ):
        make_settings(
            jwt_secret_key=secrets.token_urlsafe(32),
            payment_webhook_secret="",
        )


def test_whitespace_only_payment_webhook_secret_is_rejected() -> None:
    with pytest.raises(
        ValidationError, match="Payment webhook secret must not be empty"
    ):
        make_settings(
            jwt_secret_key=secrets.token_urlsafe(32),
            payment_webhook_secret="   ",
        )


def test_public_payment_webhook_placeholder_is_rejected() -> None:
    with pytest.raises(ValidationError, match="documented placeholder"):
        make_settings(
            jwt_secret_key=secrets.token_urlsafe(32),
            payment_webhook_secret=PAYMENT_WEBHOOK_SECRET_PLACEHOLDER,
        )


def test_valid_optional_payment_webhook_secret_is_accepted() -> None:
    jwt_secret = secrets.token_urlsafe(32)
    payment_secret = secrets.token_urlsafe(32)

    settings_without_payment_secret = make_settings(jwt_secret_key=jwt_secret)
    settings_with_payment_secret = make_settings(
        jwt_secret_key=jwt_secret,
        payment_webhook_secret=payment_secret,
    )

    assert settings_without_payment_secret.payment_webhook_secret is None
    assert isinstance(settings_with_payment_secret.payment_webhook_secret, SecretStr)
    assert (
        settings_with_payment_secret.payment_webhook_secret.get_secret_value()
        == payment_secret
    )


def test_validation_error_representations_do_not_expose_secret_values() -> None:
    secret = "distinctive-short-test-secret"

    with pytest.raises(ValidationError) as captured:
        make_settings(jwt_secret_key=secret)

    error = captured.value
    assert secret not in str(error)
    assert secret not in repr(error.errors())
    assert error.errors()[0]["input"] == "[REDACTED]"
    assert "at least 32 UTF-8 bytes" in str(error)



def test_database_url_loads_without_jwt_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    database_url = "postgresql+psycopg://fake:fake@localhost/tomato_test"
    monkeypatch.setenv("DATABASE_URL", database_url)

    assert get_database_url() == database_url


def test_database_settings_read_example_env_file_without_jwt_secret() -> None:
    project_root = Path(__file__).resolve().parents[2]
    settings = DatabaseSettings(_env_file=project_root / ".env.example")

    assert settings.database_url == "postgresql+psycopg://localhost:5432/tomato_live"
