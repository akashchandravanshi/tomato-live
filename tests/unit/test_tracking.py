"""Unit tests for Redis GEO-backed rider tracking and ETA behavior."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.enums import OrderStatus, UserRole
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.modules.auth.dependencies import get_current_user
from app.modules.tracking import routes, service
from app.modules.tracking.routes import router
from app.schemas.tracking import RiderLocationUpdateRequest


class FakeRedis:
    def __init__(self) -> None:
        self.geo: dict[str, tuple[float, float]] = {}
        self.last_seen: dict[str, float] = {}
        self.last_geoadd: tuple[str, float, float, str] | None = None
        self.unavailable = False

    def pipeline(self, *, transaction: bool = True) -> FakeRedisPipeline:
        if self.unavailable:
            raise RedisConnectionError("private redis connection details")
        return FakeRedisPipeline(self)

    def geoadd(self, key: str, values: list[float | str]) -> int:
        if self.unavailable:
            raise RedisConnectionError("private redis connection details")
        longitude, latitude, member = values
        self.geo[str(member)] = (float(longitude), float(latitude))
        self.last_geoadd = (key, float(longitude), float(latitude), str(member))
        return 1

    def zadd(self, key: str, values: dict[str, float]) -> int:
        if self.unavailable:
            raise RedisConnectionError("private redis connection details")
        self.last_seen.update(values)
        return len(values)

    def geopos(self, key: str, member: str) -> list[tuple[float, float] | None]:
        if self.unavailable:
            raise RedisConnectionError("private redis connection details")
        return [self.geo.get(member)]

    def zscore(self, key: str, member: str) -> float | None:
        if self.unavailable:
            raise RedisConnectionError("private redis connection details")
        return self.last_seen.get(member)

    def geosearch(
        self,
        key: str,
        *,
        longitude: float,
        latitude: float,
        radius: float,
        unit: str,
        sort: str,
        withdist: bool,
    ) -> list[tuple[str, float]]:
        if self.unavailable:
            raise RedisConnectionError("private redis connection details")
        results = []
        for member, (rider_longitude, rider_latitude) in self.geo.items():
            distance = math.hypot(
                rider_latitude - latitude,
                (rider_longitude - longitude) * math.cos(math.radians(latitude)),
            ) * 111
            if distance <= radius:
                results.append((member, distance))
        return sorted(results, key=lambda result: result[1])


class FakeRedisPipeline:
    def __init__(self, client: FakeRedis) -> None:
        self.client = client
        self.commands: list[tuple[str, tuple[Any, ...]]] = []

    def __enter__(self) -> FakeRedisPipeline:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def geoadd(self, key: str, values: list[float | str]) -> None:
        self.commands.append(("geoadd", (key, values)))

    def zadd(self, key: str, values: dict[str, float]) -> None:
        self.commands.append(("zadd", (key, values)))

    def zscore(self, key: str, member: str) -> None:
        self.commands.append(("zscore", (key, member)))

    def execute(self) -> list[Any]:
        results = []
        for name, args in self.commands:
            results.append(getattr(self.client, name)(*args))
        return results


@pytest.fixture
def tracking_client() -> Any:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    rider_user = User(
        id=7,
        email="rider@example.com",
        role=UserRole.RIDER,
        is_active=True,
    )
    customer = User(
        id=8,
        email="customer@example.com",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    rider = Rider(
        id=22,
        user_id=rider_user.id,
        name="Test Rider",
        phone="+10000000022",
        is_available=True,
        active_orders=1,
        max_capacity=3,
    )
    db = MagicMock(spec=Session)
    db.scalar.return_value = rider
    app.dependency_overrides[get_current_user] = lambda: rider_user
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as client:
        yield client, rider_user, customer, rider, db
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("latitude", "longitude"),
    (
        (-90.01, 0),
        (90.01, 0),
        (0, -180.01),
        (0, 180.01),
        (float("nan"), 0),
        (0, float("inf")),
    ),
)
def test_location_request_rejects_out_of_range_and_non_finite_values(
    latitude: float,
    longitude: float,
) -> None:
    with pytest.raises(ValidationError):
        RiderLocationUpdateRequest(latitude=latitude, longitude=longitude)


def test_store_location_writes_latest_value_with_server_utc_timestamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = FakeRedis()
    monkeypatch.setattr(service, "get_redis_client", lambda: redis)

    result = service.store_rider_location(
        rider_id=22,
        latitude=12.5,
        longitude=77.6,
    )

    assert result.status == "stored"
    assert result.updated_at.tzinfo is not None
    assert redis.last_geoadd == (
        service.RIDER_GEO_KEY,
        77.6,
        12.5,
        "22",
    )
    assert "22" in redis.last_seen
    latest = service.get_latest_rider_location(22)
    assert latest is not None
    assert latest.latitude == 12.5
    assert latest.longitude == 77.6


def test_geo_search_orders_nearby_riders_and_excludes_stale_locations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = FakeRedis()
    now = datetime.now(timezone.utc).timestamp()
    redis.geo = {
        "22": (77.6000, 12.5000),
        "23": (77.6002, 12.5000),
        "24": (77.60001, 12.5000),
    }
    redis.last_seen = {
        "22": now,
        "23": now,
        "24": now - service.DISPATCH_LOCATION_MAX_AGE_SECONDS - 1,
    }
    monkeypatch.setattr(service, "get_redis_client", lambda: redis)

    nearby = service.find_nearby_riders(latitude=12.5, longitude=77.6)

    assert [candidate.rider_id for candidate in nearby] == [22, 23]
    assert nearby[0].distance_km < nearby[1].distance_km
    assert all(
        (datetime.now(timezone.utc) - candidate.last_seen).total_seconds() <= 60
        for candidate in nearby
    )


def test_dispatch_location_freshness_recheck_uses_last_seen_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = FakeRedis()
    now = datetime.now(timezone.utc)
    redis.last_seen = {
        "31": now.timestamp() - service.DISPATCH_LOCATION_MAX_AGE_SECONDS,
        "32": now.timestamp() - service.DISPATCH_LOCATION_MAX_AGE_SECONDS - 0.01,
    }
    monkeypatch.setattr(service, "get_redis_client", lambda: redis)

    assert service.is_rider_location_fresh(31, now=now) is True
    assert service.is_rider_location_fresh(32, now=now) is False


def test_location_route_checks_rider_ownership_and_stores_location(
    tracking_client: tuple[TestClient, User, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _, rider, db = tracking_client
    redis = FakeRedis()
    monkeypatch.setattr(service, "get_redis_client", lambda: redis)

    response = client.post(
        f"/api/riders/{rider.id}/location",
        json={"latitude": 12.5, "longitude": 77.6},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "stored"
    statement = db.scalar.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "riders.id =" in sql
    assert "riders.user_id =" in sql


def test_location_route_rejects_another_rider_id_and_non_rider_role(
    tracking_client: tuple[TestClient, User, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, customer, rider, db = tracking_client
    redis = FakeRedis()
    monkeypatch.setattr(service, "get_redis_client", lambda: redis)
    db.scalar.return_value = None

    mismatch = client.post(
        f"/api/riders/{rider.id + 1}/location",
        json={"latitude": 12.5, "longitude": 77.6},
    )
    client.app.dependency_overrides[get_current_user] = lambda: customer
    forbidden = client.post(
        f"/api/riders/{rider.id}/location",
        json={"latitude": 12.5, "longitude": 77.6},
    )

    assert mismatch.status_code == 404
    assert forbidden.status_code == 403
    assert redis.last_geoadd is None
    db.scalar.assert_called_once()


def test_order_tracking_hides_missing_or_non_owned_orders() -> None:
    db = MagicMock(spec=Session)
    db.scalar.return_value = None

    with pytest.raises(service.TrackingOrderNotFoundError):
        service.get_tracking_snapshot(
            db,
            customer=User(id=8, email="customer@example.com"),
            order_id=31,
        )

    statement = db.scalar.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "orders.id =" in sql
    assert "orders.customer_id =" in sql


def test_tracking_reports_missing_location_and_skips_eta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = Order(
        id=31,
        customer_id=8,
        restaurant_id=9,
        rider_id=22,
        status=OrderStatus.ASSIGNED,
    )
    restaurant = Restaurant(
        id=9,
        name="Restaurant",
        address="Address",
        latitude=12.5,
        longitude=77.6,
    )
    db = MagicMock(spec=Session)
    db.scalar.return_value = order
    db.get.return_value = restaurant
    monkeypatch.setattr(service, "get_latest_rider_location", lambda _: None)

    snapshot = service.get_tracking_snapshot(
        db,
        customer=User(id=8, email="customer@example.com"),
        order_id=order.id,
    )
    response = service.tracking_response(snapshot)

    assert response.status is OrderStatus.ASSIGNED
    assert response.location_available is False
    assert response.location is None
    assert response.eta_minutes is None


def test_eta_uses_haversine_distance_and_documents_approximation() -> None:
    assert service.estimate_eta_minutes(0, 0, 0, 0) == 0
    assert service.estimate_eta_minutes(0, 0, 0, 1) == 267

    response = service.tracking_response(
        service.TrackingSnapshot(
            order_id=31,
            status=OrderStatus.ASSIGNED,
            rider_id=22,
            restaurant_latitude=0,
            restaurant_longitude=1,
            location=service.RiderLocationResponse(
                latitude=0,
                longitude=0,
                updated_at=datetime.now(timezone.utc),
            ),
        )
    )
    assert response.eta_minutes == 267
    assert "straight-line" in response.eta_description
    assert "customer destination coordinates are not available" in response.eta_description


def test_redis_unavailable_returns_safe_service_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = FakeRedis()
    redis.unavailable = True
    monkeypatch.setattr(service, "get_redis_client", lambda: redis)

    with pytest.raises(service.TrackingUnavailableError) as error:
        service.store_rider_location(
            rider_id=22,
            latitude=12.5,
            longitude=77.6,
        )
    assert "private redis connection details" not in str(error.value)

    with pytest.raises(service.TrackingUnavailableError):
        service.get_latest_rider_location(22)


def test_tracking_route_enforces_owner_and_reports_redis_unavailable(
    tracking_client: tuple[TestClient, User, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, customer, _, db = tracking_client
    client.app.dependency_overrides[get_current_user] = lambda: customer
    db.scalar.return_value = None

    not_owner = client.get("/api/orders/31/track")
    assert not_owner.status_code == 404

    order = Order(
        id=31,
        customer_id=customer.id,
        restaurant_id=9,
        rider_id=22,
        status=OrderStatus.ASSIGNED,
    )
    restaurant = Restaurant(
        id=9,
        name="Restaurant",
        address="Address",
        latitude=12.5,
        longitude=77.6,
    )
    db.scalar.return_value = order
    db.get.return_value = restaurant
    monkeypatch.setattr(
        service,
        "get_latest_rider_location",
        lambda _: (_ for _ in ()).throw(service.TrackingUnavailableError()),
    )

    unavailable = client.get("/api/orders/31/track")
    assert unavailable.status_code == 503
    assert "redis" not in unavailable.text.casefold()


def test_sse_emits_initial_unavailable_tracking_state(
    tracking_client: tuple[TestClient, User, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, customer, _, db = tracking_client
    client.app.dependency_overrides[get_current_user] = lambda: customer
    order = Order(
        id=31,
        customer_id=customer.id,
        restaurant_id=9,
        rider_id=None,
        status=OrderStatus.READY_FOR_PICKUP,
    )
    db.scalar.return_value = order
    db.get.return_value = Restaurant(
        id=9,
        name="Restaurant",
        address="Address",
        latitude=12.5,
        longitude=77.6,
    )
    monkeypatch.setattr(routes, "_SSE_POLL_INTERVAL_SECONDS", 0)

    response = client.get("/api/orders/31/track/stream")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: tracking" in response.text
    assert '"location_available":false' in response.text


def test_sse_emits_new_location_without_blocking_route(
    tracking_client: tuple[TestClient, User, User, Rider, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, customer, rider, _ = tracking_client
    client.app.dependency_overrides[get_current_user] = lambda: customer
    snapshot = service.TrackingSnapshot(
        order_id=31,
        status=OrderStatus.ASSIGNED,
        rider_id=rider.id,
        restaurant_latitude=12.5,
        restaurant_longitude=77.6,
        location=None,
    )
    location = service.RiderLocationResponse(
        latitude=12.51,
        longitude=77.61,
        updated_at=datetime.now(timezone.utc),
    )
    monkeypatch.setattr(service, "get_tracking_snapshot", lambda *args, **kwargs: snapshot)
    monkeypatch.setattr(service, "get_latest_rider_location", lambda _: location)
    monkeypatch.setattr(routes, "_SSE_POLL_INTERVAL_SECONDS", 0.01)

    with client.stream("GET", "/api/orders/31/track/stream") as response:
        lines = iter(response.iter_lines())
        assert response.status_code == 200
        assert next(lines) == "event: tracking"
        first_data = next(lines)
        assert '"location_available":false' in first_data
        assert next(lines) == ""
        assert next(lines) == "event: tracking"
        second_data = next(lines)
        assert '"location_available":true' in second_data
        assert '"latitude":12.51' in second_data
