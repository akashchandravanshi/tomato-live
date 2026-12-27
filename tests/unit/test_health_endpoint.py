"""Unit tests for the database health endpoint without database access."""

from unittest.mock import Mock

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.main import app


def request_with_database_override(db: Session) -> TestClient:
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def test_database_health_returns_healthy_and_executes_select_one() -> None:
    db = Mock(spec=Session)

    try:
        with request_with_database_override(db) as client:
            response = client.get("/health/db")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}
    db.execute.assert_called_once()
    assert str(db.execute.call_args.args[0]) == "SELECT 1"


def test_database_health_hides_sqlalchemy_error_details() -> None:
    secret_marker = "fake-connection-detail-must-not-escape"
    db = Mock(spec=Session)
    db.execute.side_effect = OperationalError(
        "SELECT 1",
        {},
        Exception(secret_marker),
    )

    try:
        with request_with_database_override(db) as client:
            response = client.get("/health/db")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable"}
    assert secret_marker not in response.text


def test_root_and_api_documentation_remain_available() -> None:
    with TestClient(app) as client:
        root_response = client.get("/")
        docs_response = client.get("/docs")

    assert root_response.status_code == 200
    assert root_response.json() == {
        "message": "Tomato Live API is running!",
        "status": "healthy",
    }
    assert docs_response.status_code == 200
