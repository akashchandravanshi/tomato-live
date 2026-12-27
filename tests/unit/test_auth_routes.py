"""Registration and login route tests using an in-memory session double."""

from datetime import datetime, timezone
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core.security import hash_password, verify_password
from app.database.session import get_db
from app.main import app
from app.models.enums import UserRole
from app.models.user import User
from app.modules.auth import service as auth_service


TEST_PASSWORD = "test-only-registration-password"


class FakeSession:
    def __init__(
        self,
        scalar_result: Any = None,
        flush_error: Exception | None = None,
        scalar_error: Exception | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.scalar_result = scalar_result
        self.flush_error = flush_error
        self.scalar_error = scalar_error
        self.events = events if events is not None else []
        self.added_user: User | None = None
        self.rollback_count = 0

    def scalar(self, statement: Any) -> Any:
        self.events.append("scalar")
        if self.scalar_error is not None:
            raise self.scalar_error
        return self.scalar_result

    def add(self, user: User) -> None:
        self.events.append("add")
        self.added_user = user

    def flush(self) -> None:
        self.events.append("flush")
        if self.flush_error is not None:
            raise self.flush_error

    def refresh(self, user: User) -> None:
        self.events.append("refresh")
        user.id = 42
        user.created_at = datetime.now(timezone.utc)
        user.is_active = True

    def commit(self) -> None:
        self.events.append("commit")

    def rollback(self) -> None:
        self.events.append("rollback")
        self.rollback_count += 1


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides.pop(get_db, None)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.pop(get_db, None)


def use_session(db: FakeSession) -> None:
    app.dependency_overrides[get_db] = lambda: db


def test_registration_creates_customer_and_stores_only_password_hash(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    db = FakeSession(events=events)
    use_session(db)
    real_hash_password = auth_service.hash_password

    def recording_hash_password(password: str) -> str:
        events.append("hash")
        return real_hash_password(password)

    monkeypatch.setattr(auth_service, "hash_password", recording_hash_password)

    response = client.post(
        "/api/auth/register",
        json={
            "email": "Customer.Example@example.com",
            "password": TEST_PASSWORD,
        },
    )

    assert response.status_code == 201
    assert response.json()["role"] == UserRole.CUSTOMER.value
    assert response.json()["email"] == "customer.example@example.com"
    assert "password" not in response.json()
    assert "password_hash" not in response.json()
    assert db.added_user is not None
    assert db.added_user.password_hash != TEST_PASSWORD
    assert verify_password(TEST_PASSWORD, db.added_user.password_hash)
    assert db.added_user.role == UserRole.CUSTOMER.value
    assert events.index("hash") < events.index("scalar")


def test_registration_handles_existing_email(client: TestClient) -> None:
    db = FakeSession(scalar_result=42)
    use_session(db)

    response = client.post(
        "/api/auth/register",
        json={"email": "customer@example.com", "password": TEST_PASSWORD},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Unable to register with the supplied credentials."
    assert db.added_user is None


def test_registration_handles_unique_constraint_race_and_rolls_back(
    client: TestClient,
) -> None:
    db = FakeSession(
        flush_error=IntegrityError("insert", {}, Exception("duplicate"))
    )
    use_session(db)

    response = client.post(
        "/api/auth/register",
        json={"email": "customer@example.com", "password": TEST_PASSWORD},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Unable to register with the supplied credentials."
    assert db.rollback_count == 1


def test_database_error_is_redacted_and_transaction_is_rolled_back(
    client: TestClient,
) -> None:
    internal_marker = "fake-database-detail-must-not-escape"
    db = FakeSession(
        scalar_error=OperationalError(
            "select user",
            {},
            Exception(internal_marker),
        )
    )
    use_session(db)

    response = client.post(
        "/api/auth/register",
        json={"email": "customer@example.com", "password": TEST_PASSWORD},
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "Database temporarily unavailable."}
    assert internal_marker not in response.text
    assert db.rollback_count == 1

    db.scalar_error = None
    retry_response = client.post(
        "/api/auth/register",
        json={"email": "retry@example.com", "password": TEST_PASSWORD},
    )
    assert retry_response.status_code == 201


def test_login_returns_bearer_token_for_active_user(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = User(
        id=42,
        email="customer@example.com",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    db = FakeSession(scalar_result=user)
    use_session(db)
    monkeypatch.setattr(
        auth_service,
        "create_access_token",
        lambda subject: "test-only-access-token",
    )
    monkeypatch.setattr(
        auth_service,
        "get_settings",
        lambda: SimpleNamespace(access_token_expiration_minutes=20),
    )

    response = client.post(
        "/api/auth/login",
        json={"email": "customer@example.com", "password": TEST_PASSWORD},
    )

    assert response.status_code == 200
    assert response.json() == {
        "access_token": "test-only-access-token",
        "token_type": "bearer",
        "expires_in": 1200,
    }


def test_unknown_user_login_verifies_against_reused_dummy_hash(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verification_calls: list[tuple[str, str]] = []

    def record_verification(password: str, hashed_password: str) -> bool:
        verification_calls.append((password, hashed_password))
        return False

    monkeypatch.setattr(auth_service, "verify_password", record_verification)
    use_session(FakeSession(scalar_result=None))

    responses = [
        client.post(
            "/api/auth/login",
            json={"email": "missing@example.com", "password": TEST_PASSWORD},
        )
        for _ in range(2)
    ]

    assert all(response.status_code == 401 for response in responses)
    assert [call[0] for call in verification_calls] == [TEST_PASSWORD, TEST_PASSWORD]
    assert verification_calls[0][1] == auth_service._DUMMY_PASSWORD_HASH
    assert verification_calls[1][1] == verification_calls[0][1]


def test_inactive_user_password_is_verified_before_active_check(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class InactiveUser:
        id = 42
        password_hash = "stored-test-hash"

        @property
        def is_active(self) -> bool:
            events.append("active-check")
            return False

    def record_verification(password: str, hashed_password: str) -> bool:
        events.append("password-verification")
        return True

    monkeypatch.setattr(auth_service, "verify_password", record_verification)
    use_session(FakeSession(scalar_result=InactiveUser()))

    response = client.post(
        "/api/auth/login",
        json={"email": "customer@example.com", "password": TEST_PASSWORD},
    )

    assert response.status_code == 401
    assert events == ["password-verification", "active-check"]


@pytest.mark.parametrize(
    "user,password",
    (
        (None, TEST_PASSWORD),
        (
            User(
                id=42,
                email="customer@example.com",
                password_hash=hash_password(TEST_PASSWORD),
                role=UserRole.CUSTOMER.value,
                is_active=True,
            ),
            "incorrect-test-password",
        ),
    ),
)
def test_login_uses_same_generic_error_for_unknown_or_wrong_password(
    client: TestClient,
    user: User | None,
    password: str,
) -> None:
    use_session(FakeSession(scalar_result=user))

    response = client.post(
        "/api/auth/login",
        json={"email": "customer@example.com", "password": password},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid email or password."}


def test_login_rejects_inactive_user_with_generic_error(client: TestClient) -> None:
    user = User(
        id=42,
        email="customer@example.com",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=False,
    )
    use_session(FakeSession(scalar_result=user))

    response = client.post(
        "/api/auth/login",
        json={"email": "customer@example.com", "password": TEST_PASSWORD},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid email or password."}


def test_unknown_wrong_and_inactive_login_responses_are_identical(
    client: TestClient,
) -> None:
    wrong_password_user = User(
        id=42,
        email="customer@example.com",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=True,
    )
    inactive_user = User(
        id=43,
        email="inactive@example.com",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.CUSTOMER.value,
        is_active=False,
    )
    cases = (
        (None, "customer@example.com", TEST_PASSWORD),
        (wrong_password_user, "customer@example.com", "incorrect-test-password"),
        (inactive_user, "inactive@example.com", TEST_PASSWORD),
    )

    responses = []
    for user, email, password in cases:
        use_session(FakeSession(scalar_result=user))
        responses.append(
            client.post(
                "/api/auth/login",
                json={"email": email, "password": password},
            )
        )

    assert [(response.status_code, response.json()) for response in responses] == [
        (401, {"detail": "Invalid email or password."}),
        (401, {"detail": "Invalid email or password."}),
        (401, {"detail": "Invalid email or password."}),
    ]


def test_registration_rejects_role_escalation_without_echoing_password(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/auth/register",
        json={
            "email": "customer@example.com",
            "password": TEST_PASSWORD,
            "role": "RIDER",
        },
    )

    assert response.status_code == 422
    assert TEST_PASSWORD not in response.text
    assert '"input"' not in response.text


def test_auth_validation_error_redacts_invalid_password_input(
    client: TestClient,
) -> None:
    password_marker = "secret-marker-" + "x" * 1024
    response = client.post(
        "/api/auth/register",
        json={
            "email": "customer@example.com",
            "password": password_marker,
        },
    )

    assert response.status_code == 422
    assert password_marker not in response.text
    assert '"input"' not in response.text
