"""Tests for the opt-in evaluator actor hook."""

from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401 - register all tables
from app.core import security
from app.database.base import Base
from app.database.session import get_db
from app.modules.eval import service
from app.modules.eval.routes import router


@pytest.fixture
def eval_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(
        service,
        "hash_password",
        lambda password: "isolated-eval-password-hash",
    )
    monkeypatch.setattr(service, "store_rider_location", MagicMock())
    settings = SimpleNamespace(
        eval_hooks_enabled=True,
        jwt_secret_key=SecretStr("eval-token-secret-that-is-long-enough-32"),
        jwt_algorithm="HS256",
        access_token_expiration_minutes=30,
    )
    monkeypatch.setattr(security, "get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.modules.eval.routes.get_settings",
        lambda: settings,
    )
    try:
        with TestClient(app) as client:
            yield client
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_actor_hook_seeds_contract_fields_and_usable_tokens(
    eval_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    location = service.store_rider_location
    response = eval_client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 4,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"riders", "restaurants", "customers"}
    assert set(body["riders"][0]) == {"id", "token", "capacity"}
    assert body["riders"][0]["capacity"] == 4
    assert set(body["restaurants"][0]) == {"id", "token"}
    assert set(body["customers"][0]) == {"id", "token"}
    for actor in (
        body["riders"][0],
        body["restaurants"][0],
        body["customers"][0],
    ):
        claims = security.verify_access_token(actor["token"])
        assert claims is not None
        assert claims["sub"]
    location.assert_called_once()
    assert location.call_args.kwargs["latitude"] == pytest.approx(12.9716)
    assert location.call_args.kwargs["longitude"] == pytest.approx(77.5946)


@pytest.mark.parametrize(
    "payload",
    (
        {
            "riders": -1,
            "restaurants": 0,
            "customers": 0,
            "near": {"lat": 0, "lng": 0},
            "rider_capacity": 1,
        },
        {
            "riders": 0,
            "restaurants": 0,
            "customers": 0,
            "near": {"lat": 91, "lng": 0},
            "rider_capacity": 1,
        },
        {
            "riders": 0,
            "restaurants": 0,
            "customers": 0,
            "near": {"lat": 0, "lng": 0},
            "rider_capacity": 0,
        },
    ),
)
def test_actor_hook_rejects_invalid_contract_values(
    eval_client: TestClient,
    payload: dict[str, object],
) -> None:
    response = eval_client.post("/api/eval/actors", json=payload)
    assert response.status_code == 422


def test_actor_hook_is_hidden_when_flag_is_disabled(
    eval_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.modules.eval.routes.get_settings",
        lambda: SimpleNamespace(eval_hooks_enabled=False),
    )
    response = eval_client.post(
        "/api/eval/actors",
        json={
            "riders": 0,
            "restaurants": 0,
            "customers": 0,
            "near": {"lat": 0, "lng": 0},
            "rider_capacity": 1,
        },
    )
    assert response.status_code == 404
