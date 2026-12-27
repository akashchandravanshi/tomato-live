"""Unit tests for the current-user authentication dependency."""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy.exc import OperationalError

from app.core import security
from app.core.config import Settings
from app.database.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.modules.auth.dependencies import get_current_user, require_roles


TEST_SECRET = "isolated-current-user-test-key-with-more-than-32-bytes"


class FakeSession:
    def __init__(self, user: User | None = None, error: Exception | None = None):
        self.user = user
        self.error = error
        self.requested_user_id: int | None = None

    def get(self, model: type[User], user_id: int) -> User | None:
        self.requested_user_id = user_id
        if self.error is not None:
            raise self.error
        return self.user


@pytest.fixture(autouse=True)
def isolated_jwt_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        _env_file=None,
        jwt_secret_key=TEST_SECRET,
        jwt_algorithm="HS256",
        access_token_expiration_minutes=20,
    )
    monkeypatch.setattr(security, "get_settings", lambda: settings)


@pytest.fixture
def protected_client() -> Iterator[tuple[TestClient, FakeSession]]:
    app = FastAPI()
    db = FakeSession()

    @app.get("/protected")
    def protected(user: User = Depends(get_current_user)) -> dict[str, object]:
        return {"id": user.id, "role": user.role}

    @app.get("/roles/customer")
    def customer_only(
        user: User = Depends(require_roles(UserRole.CUSTOMER)),
    ) -> dict[str, object]:
        return {"id": user.id, "role": user.role}

    @app.get("/roles/rider")
    def rider_only(
        user: User = Depends(require_roles(UserRole.RIDER)),
    ) -> dict[str, object]:
        return {"id": user.id, "role": user.role}

    @app.get("/roles/restaurant")
    def restaurant_only(
        user: User = Depends(require_roles(UserRole.RESTAURANT)),
    ) -> dict[str, object]:
        return {"id": user.id, "role": user.role}

    @app.get("/roles/customer-or-rider")
    def customer_or_rider(
        user: User = Depends(
            require_roles(UserRole.CUSTOMER, UserRole.RIDER)
        ),
    ) -> dict[str, object]:
        return {"id": user.id, "role": user.role}

    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as client:
        yield client, db


def signed_token(claims: dict[str, object], *, key: str = TEST_SECRET) -> str:
    return jwt.encode(claims, key, algorithm="HS256")


def future_claims(subject: str) -> dict[str, object]:
    now = datetime.now(timezone.utc)
    return {
        "sub": subject,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
    }


def test_valid_token_returns_database_user(
    protected_client: tuple[TestClient, FakeSession],
) -> None:
    client, db = protected_client
    db.user = User(id=17, email="active@example.com", role="CUSTOMER", is_active=True)
    token = security.create_access_token("17")

    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"id": 17, "role": "CUSTOMER"}
    assert db.requested_user_id == 17


def test_missing_bearer_token_returns_401_with_challenge(
    protected_client: tuple[TestClient, FakeSession],
) -> None:
    client, db = protected_client

    response = client.get("/protected")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "Invalid authentication credentials."}
    assert db.requested_user_id is None


@pytest.mark.parametrize("token", ("not-a-jwt", "Bearer", "a.b.c"))
def test_malformed_jwt_returns_401(
    protected_client: tuple[TestClient, FakeSession],
    token: str,
) -> None:
    client, db = protected_client

    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert db.requested_user_id is None


def test_expired_jwt_returns_401(
    protected_client: tuple[TestClient, FakeSession],
) -> None:
    client, db = protected_client
    now = datetime.now(timezone.utc)
    token = signed_token(
        {
            "sub": "17",
            "iat": int((now - timedelta(minutes=2)).timestamp()),
            "exp": int((now - timedelta(minutes=1)).timestamp()),
        }
    )

    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert db.requested_user_id is None


@pytest.mark.parametrize("subject", ("abc", "0", "-1", "2147483648", "١٧", ""))
def test_invalid_subject_returns_401(
    protected_client: tuple[TestClient, FakeSession],
    subject: str,
) -> None:
    client, db = protected_client
    token = signed_token(future_claims(subject))

    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert db.requested_user_id is None


def test_nonexistent_user_returns_generic_401(
    protected_client: tuple[TestClient, FakeSession],
) -> None:
    client, db = protected_client
    token = security.create_access_token("17")

    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "Invalid authentication credentials."}
    assert db.requested_user_id == 17


def test_inactive_user_returns_generic_401(
    protected_client: tuple[TestClient, FakeSession],
) -> None:
    client, db = protected_client
    db.user = User(id=17, email="inactive@example.com", role="CUSTOMER", is_active=False)
    token = security.create_access_token("17")

    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "Invalid authentication credentials."}


def test_database_query_failure_returns_generic_503(
    protected_client: tuple[TestClient, FakeSession],
) -> None:
    client, db = protected_client
    internal_marker = "test-database-detail-must-not-escape"
    db.error = OperationalError("select user", {}, Exception(internal_marker))
    token = security.create_access_token("17")

    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Authentication service temporarily unavailable."
    }
    assert internal_marker not in response.text


def test_role_claim_is_ignored_in_favor_of_database_user(
    protected_client: tuple[TestClient, FakeSession],
) -> None:
    client, db = protected_client
    db.user = User(id=17, email="active@example.com", role="CUSTOMER", is_active=True)
    claims = future_claims("17")
    claims["role"] = "RIDER"
    token = signed_token(claims)

    response = client.get("/protected", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["role"] == "CUSTOMER"


@pytest.mark.parametrize(
    ("role", "path"),
    (
        (UserRole.CUSTOMER, "/roles/customer"),
        (UserRole.RIDER, "/roles/rider"),
        (UserRole.RESTAURANT, "/roles/restaurant"),
    ),
)
def test_each_supported_role_is_allowed_when_required(
    protected_client: tuple[TestClient, FakeSession],
    role: UserRole,
    path: str,
) -> None:
    client, db = protected_client
    db.user = User(id=17, email="active@example.com", role=role.value, is_active=True)
    token = security.create_access_token("17")

    response = client.get(path, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"id": 17, "role": role.value}


def test_wrong_role_returns_generic_403(
    protected_client: tuple[TestClient, FakeSession],
) -> None:
    client, db = protected_client
    db.user = User(id=17, email="active@example.com", role=UserRole.CUSTOMER, is_active=True)
    token = security.create_access_token("17")

    response = client.get("/roles/rider", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403
    assert response.json() == {"detail": "Insufficient permissions."}


@pytest.mark.parametrize(
    "headers",
    (
        {},
        {"Authorization": "Bearer invalid-token"},
    ),
)
def test_role_dependency_preserves_401_for_missing_or_invalid_authentication(
    protected_client: tuple[TestClient, FakeSession],
    headers: dict[str, str],
) -> None:
    client, db = protected_client

    response = client.get("/roles/customer", headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "Invalid authentication credentials."}
    assert db.requested_user_id is None


def test_database_role_overrides_jwt_role_for_authorization(
    protected_client: tuple[TestClient, FakeSession],
) -> None:
    client, db = protected_client
    db.user = User(id=17, email="active@example.com", role=UserRole.CUSTOMER, is_active=True)
    claims = future_claims("17")
    claims["role"] = UserRole.RIDER.value
    token = signed_token(claims)
    headers = {"Authorization": f"Bearer {token}"}

    customer_response = client.get("/roles/customer", headers=headers)
    rider_response = client.get("/roles/rider", headers=headers)

    assert customer_response.status_code == 200
    assert customer_response.json()["role"] == UserRole.CUSTOMER.value
    assert rider_response.status_code == 403


@pytest.mark.parametrize(
    "role",
    (UserRole.CUSTOMER, UserRole.RIDER),
)
def test_multiple_allowed_roles_authorize_each_matching_role(
    protected_client: tuple[TestClient, FakeSession],
    role: UserRole,
) -> None:
    client, db = protected_client
    db.user = User(id=17, email="active@example.com", role=role.value, is_active=True)
    token = security.create_access_token("17")

    response = client.get(
        "/roles/customer-or-rider",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["role"] == role.value
