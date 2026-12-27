"""Unit and HTTP tests for customer order cancellation."""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - register model tables
from app.database.base import Base
from app.database.session import get_db
from app.models.enums import ActorType, OrderStatus, UserRole
from app.models.order import Order
from app.models.order_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.modules.auth.dependencies import get_current_user
from app.modules.orders import service
from app.modules.orders.routes import router


def make_order(
    *,
    order_id: int = 5,
    customer_id: int = 7,
    rider_id: int | None = None,
    status: OrderStatus = OrderStatus.PLACED,
) -> Order:
    now = datetime.now(timezone.utc)
    return Order(
        id=order_id,
        customer_id=customer_id,
        restaurant_id=12,
        rider_id=rider_id,
        status=status,
        created_at=now - timedelta(minutes=1),
        updated_at=now - timedelta(minutes=1),
    )


@pytest.fixture
def delivery_session() -> Iterator[tuple[Session, Engine, User, int, int]]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)
    rider_user = User(
        email="delivery-rider@example.com",
        password_hash="test-only-hash",
        role=UserRole.RIDER,
    )
    customer = User(
        email="delivery-customer@example.com",
        password_hash="test-only-hash",
        role=UserRole.CUSTOMER,
    )
    restaurant = Restaurant(
        name="Delivery Test Restaurant",
        address="Test address",
        latitude=0,
        longitude=0,
    )
    db.add_all((rider_user, customer, restaurant))
    db.flush()
    rider = Rider(
        user_id=rider_user.id,
        name="Delivery Rider",
        phone="+10000000021",
        is_available=True,
        active_orders=1,
        max_capacity=3,
    )
    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        rider_id=rider.id if rider.id else None,
        status=OrderStatus.PICKED_UP,
    )
    db.add(rider)
    db.flush()
    order.rider_id = rider.id
    db.add(order)
    db.commit()
    result = (db, engine, rider_user, order.id, rider.id)
    try:
        yield result
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def make_session(order: Order | None) -> MagicMock:
    db = MagicMock(spec=Session)
    db.scalar.return_value = order
    return db


def test_owner_cancels_order_and_writes_customer_history() -> None:
    order = make_order(status=OrderStatus.CONFIRMED)
    db = make_session(order)
    customer = User(id=order.customer_id, email="customer@example.com")
    original_updated_at = order.updated_at

    result = service.cancel_customer_order(db, customer, order.id)

    assert result is order
    assert order.status is OrderStatus.CANCELLED
    assert order.updated_at > original_updated_at
    statement = db.scalar.call_args.args[0]
    assert "FOR UPDATE" in str(statement.compile(dialect=postgresql.dialect()))
    history = db.add.call_args.args[0]
    assert isinstance(history, OrderStatusHistory)
    assert history.order_id == order.id
    assert history.old_status is OrderStatus.CONFIRMED
    assert history.new_status is OrderStatus.CANCELLED
    assert history.actor_type is ActorType.CUSTOMER
    assert history.actor_id == customer.id
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_non_owner_gets_not_found_without_order_mutation() -> None:
    db = make_session(None)
    other_customer = User(id=8, email="other@example.com")

    with pytest.raises(service.OrderNotFoundError):
        service.cancel_customer_order(db, other_customer, 5)

    statement = db.scalar.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "orders.id =" in sql
    assert "orders.customer_id =" in sql
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_nonexistent_order_gets_not_found() -> None:
    db = make_session(None)
    customer = User(id=7, email="customer@example.com")

    with pytest.raises(service.OrderNotFoundError):
        service.cancel_customer_order(db, customer, 999)

    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    "current_status",
    (
        OrderStatus.PREPARING,
        OrderStatus.READY_FOR_PICKUP,
        OrderStatus.ASSIGNED,
        OrderStatus.PICKED_UP,
        OrderStatus.DELIVERED,
        OrderStatus.CANCELLED,
    ),
)
def test_cancellation_from_disallowed_state_is_rejected(
    current_status: OrderStatus,
) -> None:
    order = make_order(status=current_status)
    db = make_session(order)
    customer = User(id=order.customer_id, email="customer@example.com")

    with pytest.raises(service.InvalidOrderTransitionError):
        service.cancel_customer_order(db, customer, order.id)

    assert order.status is current_status
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_persistence_failure_rolls_back_cancellation_and_history() -> None:
    order = make_order()
    db = make_session(order)
    db.commit.side_effect = SQLAlchemyError("database details must stay private")
    customer = User(id=order.customer_id, email="customer@example.com")

    with pytest.raises(service.OrderPersistenceError) as error:
        service.cancel_customer_order(db, customer, order.id)

    assert "database details must stay private" not in str(error.value)
    db.add.assert_called_once()
    db.rollback.assert_called_once_with()


def test_rider_delivery_updates_order_capacity_and_history_once() -> None:
    rider = Rider(
        id=22,
        user_id=7,
        name="Test Rider",
        phone="+10000000022",
        is_available=True,
        active_orders=2,
        max_capacity=3,
    )
    order = make_order(
        order_id=44,
        rider_id=rider.id,
        status=OrderStatus.PICKED_UP,
    )
    db = make_session(order)
    db.scalar.side_effect = [rider, order, rider, order]
    db.execute.return_value.scalar_one_or_none.return_value = rider.id
    rider_user = User(id=rider.user_id, email="rider@example.com")

    result = service.complete_rider_delivery(db, rider_user, order.id)

    assert result is order
    assert order.status is OrderStatus.DELIVERED
    assert order.updated_at > order.created_at
    history = db.add.call_args.args[0]
    assert isinstance(history, OrderStatusHistory)
    assert history.old_status is OrderStatus.PICKED_UP
    assert history.new_status is OrderStatus.DELIVERED
    assert history.actor_type is ActorType.RIDER
    assert history.actor_id == rider_user.id
    update_statement = db.execute.call_args.args[0]
    sql = str(update_statement.compile(dialect=postgresql.dialect()))
    assert "UPDATE riders" in sql
    assert "riders.active_orders >" in sql
    assert "riders.active_orders -" in sql
    assert "RETURNING riders.id" in sql
    db.commit.assert_called_once_with()

    with pytest.raises(service.InvalidOrderTransitionError):
        service.complete_rider_delivery(db, rider_user, order.id)

    db.execute.assert_called_once()
    db.commit.assert_called_once_with()
    db.rollback.assert_called_once_with()


def test_rider_delivery_rejects_missing_mapping() -> None:
    db = make_session(None)
    rider_user = User(id=7, email="rider@example.com")

    with pytest.raises(service.RiderNotFoundError):
        service.complete_rider_delivery(db, rider_user, 44)

    db.execute.assert_not_called()
    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()


def test_rider_delivery_hides_wrong_rider_order_ownership() -> None:
    rider = Rider(
        id=22,
        user_id=7,
        name="Test Rider",
        phone="+10000000022",
        is_available=True,
        active_orders=1,
        max_capacity=3,
    )
    db = make_session(None)
    db.scalar.side_effect = [rider, None]

    with pytest.raises(service.OrderNotFoundError):
        service.complete_rider_delivery(
            db,
            User(id=7, email="rider@example.com"),
            44,
        )

    locked_order_statement = db.scalar.call_args.args[0]
    sql = str(locked_order_statement.compile(dialect=postgresql.dialect()))
    assert "orders.id =" in sql
    assert "orders.rider_id =" in sql
    assert "FOR UPDATE" in sql
    db.execute.assert_not_called()
    db.rollback.assert_called_once_with()


def test_rider_delivery_rejects_invalid_state_before_decrement() -> None:
    rider = Rider(
        id=22,
        user_id=7,
        name="Test Rider",
        phone="+10000000022",
        is_available=True,
        active_orders=1,
        max_capacity=3,
    )
    order = make_order(
        rider_id=rider.id,
        status=OrderStatus.ASSIGNED,
    )
    db = make_session(order)
    db.scalar.side_effect = [rider, order]

    with pytest.raises(service.InvalidOrderTransitionError):
        service.complete_rider_delivery(
            db,
            User(id=7, email="rider@example.com"),
            order.id,
        )

    db.execute.assert_not_called()
    db.add.assert_not_called()
    db.rollback.assert_called_once_with()


def test_zero_active_orders_cannot_be_decremented() -> None:
    rider = Rider(
        id=22,
        user_id=7,
        name="Test Rider",
        phone="+10000000022",
        is_available=True,
        active_orders=0,
        max_capacity=3,
    )
    order = make_order(
        rider_id=rider.id,
        status=OrderStatus.PICKED_UP,
    )
    db = make_session(order)
    db.scalar.side_effect = [rider, order]
    db.execute.return_value.scalar_one_or_none.return_value = None

    with pytest.raises(service.RiderActiveOrderInvariantError):
        service.complete_rider_delivery(
            db,
            User(id=7, email="rider@example.com"),
            order.id,
        )

    assert order.status is OrderStatus.PICKED_UP
    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()


def test_rider_delivery_persistence_failure_rolls_back_all_changes(
    delivery_session: tuple[Session, Engine, User, int, int],
) -> None:
    db, _, rider_user, order_id, rider_id = delivery_session
    db.execute(
        text(
            "CREATE TRIGGER reject_delivery_history BEFORE INSERT "
            "ON order_status_history BEGIN "
            "SELECT RAISE(ABORT, 'synthetic delivery history failure'); END"
        )
    )
    db.commit()

    with pytest.raises(service.OrderPersistenceError) as error:
        service.complete_rider_delivery(db, rider_user, order_id)

    assert "synthetic delivery history failure" not in str(error.value)
    db.expire_all()
    order = db.get(Order, order_id)
    rider = db.get(Rider, rider_id)
    history_count = db.scalar(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order_id)
    )
    assert order is not None and rider is not None
    assert order.status is OrderStatus.PICKED_UP
    assert order.rider_id == rider_id
    assert rider.active_orders == 1
    assert history_count is None


def test_rider_delivery_persists_history_timestamp_and_decrements_once(
    delivery_session: tuple[Session, Engine, User, int, int],
) -> None:
    db, _, rider_user, order_id, rider_id = delivery_session

    completed = service.complete_rider_delivery(db, rider_user, order_id)
    assert completed.status is OrderStatus.DELIVERED

    with pytest.raises(service.InvalidOrderTransitionError):
        service.complete_rider_delivery(db, rider_user, order_id)

    db.expire_all()
    rider = db.get(Rider, rider_id)
    order = db.get(Order, order_id)
    history_rows = db.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order_id)
    ).all()
    assert rider is not None and order is not None
    assert rider.active_orders == 0
    assert order.status is OrderStatus.DELIVERED
    assert order.updated_at is not None
    assert len(history_rows) == 1
    history = history_rows[0]
    assert history.old_status is OrderStatus.PICKED_UP
    assert history.new_status is OrderStatus.DELIVERED
    assert history.actor_type is ActorType.RIDER
    assert history.actor_id == rider_user.id
    assert history.created_at is not None


@pytest.fixture
def cancellation_client() -> Any:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    customer = User(id=7, email="customer@example.com", role=UserRole.CUSTOMER)
    db = MagicMock(spec=Session)
    app.dependency_overrides[get_current_user] = lambda: customer
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as client:
        yield client, customer, db
    app.dependency_overrides.clear()


def test_status_route_allows_only_cancelled_request(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = cancellation_client
    cancel = MagicMock(return_value=make_order(status=OrderStatus.CANCELLED))
    monkeypatch.setattr(service, "cancel_customer_order", cancel)

    response = client.post(
        "/api/orders/5/status",
        json={"status": "PLACED"},
    )

    assert response.status_code == 422
    cancel.assert_not_called()


def test_status_route_returns_cancelled_order_for_customer(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, customer, db = cancellation_client
    order = make_order(customer_id=customer.id, status=OrderStatus.CANCELLED)
    cancel = MagicMock(return_value=order)
    monkeypatch.setattr(service, "cancel_customer_order", cancel)

    response = client.post(
        "/api/orders/5/status",
        json={"status": "CANCELLED"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == OrderStatus.CANCELLED.value
    cancel.assert_called_once_with(db, customer, 5)


def test_status_route_returns_generic_not_found(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = cancellation_client
    monkeypatch.setattr(
        service,
        "cancel_customer_order",
        MagicMock(side_effect=service.OrderNotFoundError),
    )

    response = client.post(
        "/api/orders/5/status",
        json={"status": "CANCELLED"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Order not found."}


def test_status_route_maps_invalid_state_to_conflict(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = cancellation_client
    monkeypatch.setattr(
        service,
        "cancel_customer_order",
        MagicMock(side_effect=service.InvalidOrderTransitionError("internal")),
    )

    response = client.post(
        "/api/orders/5/status",
        json={"status": "CANCELLED"},
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Order cannot be cancelled from its current status."
    }


def test_status_route_maps_persistence_failure_to_generic_service_error(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = cancellation_client
    monkeypatch.setattr(
        service,
        "cancel_customer_order",
        MagicMock(side_effect=service.OrderPersistenceError("private SQL detail")),
    )

    response = client.post(
        "/api/orders/5/status",
        json={"status": "CANCELLED"},
    )

    assert response.status_code == 503
    assert "private SQL detail" not in response.text


def test_rider_cannot_request_customer_cancellation(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = cancellation_client
    rider = User(
        id=8, email="rider@example.com", role=UserRole.RIDER
    )
    client.app.dependency_overrides[get_current_user] = lambda: rider
    cancel = MagicMock()
    monkeypatch.setattr(service, "cancel_customer_order", cancel)

    response = client.post(
        "/api/orders/5/status",
        json={"status": "CANCELLED"},
    )

    assert response.status_code == 422
    cancel.assert_not_called()


def test_rider_route_completes_delivery_using_authenticated_user(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, db = cancellation_client
    rider = User(id=8, email="rider@example.com", role=UserRole.RIDER)
    client.app.dependency_overrides[get_current_user] = lambda: rider
    order = make_order(
        order_id=5,
        rider_id=33,
        status=OrderStatus.DELIVERED,
    )
    complete = MagicMock(return_value=order)
    monkeypatch.setattr(service, "complete_rider_delivery", complete)

    response = client.post(
        "/api/orders/5/status",
        json={"status": "DELIVERED"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == OrderStatus.DELIVERED.value
    complete.assert_called_once_with(db, rider, 5)


def test_customer_cannot_request_delivery_completion(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = cancellation_client
    complete = MagicMock()
    monkeypatch.setattr(service, "complete_rider_delivery", complete)

    response = client.post(
        "/api/orders/5/status",
        json={"status": "DELIVERED"},
    )

    assert response.status_code == 422
    complete.assert_not_called()


def test_restaurant_role_may_request_only_ready_transition(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = cancellation_client
    client.app.dependency_overrides[get_current_user] = lambda: User(
        id=9,
        email="restaurant@example.com",
        role=UserRole.RESTAURANT,
    )
    update_restaurant = MagicMock()
    monkeypatch.setattr(service, "update_restaurant_order_status", update_restaurant)

    response = client.post(
        "/api/orders/5/status",
        json={"status": "DELIVERED"},
    )

    assert response.status_code == 422
    update_restaurant.assert_not_called()


def test_restaurant_ready_request_uses_authenticated_user_and_order_id(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, db = cancellation_client
    restaurant_user = User(
        id=9,
        email="restaurant@example.com",
        role=UserRole.RESTAURANT,
    )
    client.app.dependency_overrides[get_current_user] = lambda: restaurant_user
    order = make_order(order_id=5, status=OrderStatus.READY_FOR_PICKUP)
    update_restaurant = MagicMock(return_value=order)
    monkeypatch.setattr(service, "update_restaurant_order_status", update_restaurant)

    response = client.post(
        "/api/orders/5/status",
        json={"status": "READY_FOR_PICKUP"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == OrderStatus.READY_FOR_PICKUP.value
    update_restaurant.assert_called_once_with(
        db,
        restaurant_user,
        5,
        OrderStatus.READY_FOR_PICKUP,
    )


def test_unauthenticated_cannot_call_status_route(
    cancellation_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = cancellation_client
    client.app.dependency_overrides.pop(get_current_user)
    cancel = MagicMock()
    monkeypatch.setattr(service, "cancel_customer_order", cancel)

    response = client.post(
        "/api/orders/5/status",
        json={"status": "CANCELLED"},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    cancel.assert_not_called()
