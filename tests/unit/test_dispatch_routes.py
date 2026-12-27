"""HTTP and query tests for rider dispatch offers."""

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.models.user import User
from app.modules.auth.dependencies import get_current_user
from app.modules.dispatch import service
from app.modules.dispatch.routes import router


@pytest.fixture
def dispatch_client() -> Any:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    rider_user = User(
        id=7,
        email="rider@example.com",
        role="RIDER",
        is_active=True,
    )
    rider = Rider(
        id=22,
        user_id=rider_user.id,
        name="Test Rider",
        phone="+10000000022",
        is_available=True,
        active_orders=0,
        max_capacity=3,
    )
    db = MagicMock(spec=Session)
    db.scalar.return_value = rider
    app.dependency_overrides[get_current_user] = lambda: rider_user
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as client:
        yield client, rider_user, rider, db
    app.dependency_overrides.clear()


def make_offer(
    *,
    offer_id: int = 1,
    order_id: int = 31,
    rider_id: int = 22,
    status: str = "PENDING",
) -> RiderOffer:
    now = datetime.now(timezone.utc)
    return RiderOffer(
        id=offer_id,
        order_id=order_id,
        rider_id=rider_id,
        status=status,
        created_at=now,
        expires_at=now + timedelta(minutes=5),
        responded_at=None,
    )


def test_public_offer_creation_route_is_not_registered(
    dispatch_client: tuple[TestClient, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, rider, _ = dispatch_client
    create = MagicMock()
    monkeypatch.setattr(service, "create_rider_offer", create)

    response = client.post(
        f"/api/riders/{rider.id}/offers",
        json={
            "order_id": 31,
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        },
    )

    assert response.status_code == 405
    create.assert_not_called()


def test_customer_cannot_list_dispatch_offers(
    dispatch_client: tuple[TestClient, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, rider, _ = dispatch_client
    customer = User(
        id=8,
        email="customer@example.com",
        role="CUSTOMER",
        is_active=True,
    )
    client.app.dependency_overrides[get_current_user] = lambda: customer
    list_offers = MagicMock()
    monkeypatch.setattr(service, "list_pending_rider_offers", list_offers)

    list_response = client.get(f"/api/riders/{rider.id}/offers")

    assert list_response.status_code == 403
    list_offers.assert_not_called()


def test_accept_route_checks_url_owner_and_does_not_pass_rider_id_to_service(
    dispatch_client: tuple[TestClient, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, user, rider, db = dispatch_client
    accepted_offer = make_offer(rider_id=rider.id, status="ACCEPTED")
    accept = MagicMock(return_value=accepted_offer)
    monkeypatch.setattr(service, "accept_rider_offer", accept)

    response = client.post(
        f"/api/riders/{rider.id}/offers/{accepted_offer.id}/accept"
    )
    wrong_owner_response = client.post(
        f"/api/riders/{rider.id + 1}/offers/{accepted_offer.id}/accept"
    )

    assert response.status_code == 200
    assert response.json()["status"] == "ACCEPTED"
    accept.assert_called_once_with(
        db,
        offer_id=accepted_offer.id,
        current_user=user,
    )
    assert wrong_owner_response.status_code == 404


def test_accept_route_maps_domain_and_database_errors_safely(
    dispatch_client: tuple[TestClient, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, rider, _ = dispatch_client
    accept = MagicMock(side_effect=service.OfferExpiredError("expired"))
    monkeypatch.setattr(service, "accept_rider_offer", accept)

    conflict = client.post(f"/api/riders/{rider.id}/offers/31/accept")
    accept.side_effect = service.OfferPersistenceError("private SQL details")
    unavailable = client.post(f"/api/riders/{rider.id}/offers/31/accept")

    assert conflict.status_code == 409
    assert unavailable.status_code == 503
    assert "private SQL details" not in unavailable.text


def test_list_route_returns_only_authenticated_riders_pending_offers(
    dispatch_client: tuple[TestClient, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, rider, db = dispatch_client
    own_offer = make_offer(rider_id=rider.id)
    list_offers = MagicMock(return_value=[own_offer])
    monkeypatch.setattr(service, "list_pending_rider_offers", list_offers)

    response = client.get(f"/api/riders/{rider.id}/offers")

    assert response.status_code == 200
    assert response.json() == {
        "offers": [
            {"offer_id": str(own_offer.id), "order_id": str(own_offer.order_id)}
        ]
    }
    list_offers.assert_called_once_with(db, rider_id=rider.id)


def test_list_query_filters_by_rider_and_pending_status() -> None:
    db = MagicMock(spec=Session)
    db.scalars.return_value.all.return_value = []

    assert service.list_pending_rider_offers(db, rider_id=22) == []

    statement = db.scalars.call_args.args[0]
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "rider_offers.rider_id =" in sql
    assert "rider_offers.status =" in sql
    assert "PENDING" in compiled.params.values()


def test_unauthenticated_dispatch_request_is_rejected(
    dispatch_client: tuple[TestClient, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, rider, _ = dispatch_client
    client.app.dependency_overrides.pop(get_current_user)
    list_offers = MagicMock()
    monkeypatch.setattr(service, "list_pending_rider_offers", list_offers)

    response = client.get(f"/api/riders/{rider.id}/offers")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    list_offers.assert_not_called()
