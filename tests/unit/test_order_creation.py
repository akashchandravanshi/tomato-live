"""Unit tests for idempotent order creation and its HTTP route."""

from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.enums import ActorType, OrderStatus, UserRole
from app.models.order import ORDER_IDEMPOTENCY_CONSTRAINT, Order
from app.models.order_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.user import User
from app.modules.auth.dependencies import get_current_user
from app.modules.orders import service
from app.modules.orders.routes import router
from app.schemas.orders import OrderCreateRequest


KEY = "order-request-001"


def make_order(
    *,
    customer_id: int = 7,
    restaurant_id: int = 12,
    idempotency_key: str | None = KEY,
) -> Order:
    now = datetime.now(timezone.utc)
    return Order(
        id=21,
        customer_id=customer_id,
        restaurant_id=restaurant_id,
        idempotency_key=idempotency_key,
        rider_id=None,
        status=OrderStatus.PLACED,
        created_at=now,
        updated_at=now,
    )


def make_service_session(
    *,
    order: Order | None = None,
    restaurant: Restaurant | None = None,
    inserted_id: int | None = 21,
) -> MagicMock:
    db = MagicMock(spec=Session)
    db.scalar.side_effect = [None, order or make_order()]
    db.get.return_value = restaurant or Restaurant(id=12, name="Test", is_active=True)
    result = MagicMock()
    result.scalar_one_or_none.return_value = inserted_id
    db.execute.return_value = result
    return db


def test_create_order_commits_order_and_initial_history_together() -> None:
    db = make_service_session()
    customer = User(id=7, email="customer@example.com", role=UserRole.CUSTOMER)

    order, created = service.create_order(
        db, customer, OrderCreateRequest(restaurant_id=12), KEY
    )

    assert created is True
    assert order.customer_id == customer.id
    assert order.status is OrderStatus.PLACED
    history = db.add.call_args.args[0]
    assert isinstance(history, OrderStatusHistory)
    assert history.order_id == order.id
    assert history.old_status is None
    assert history.new_status is OrderStatus.PLACED
    assert history.actor_type is ActorType.CUSTOMER
    assert history.actor_id == customer.id
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_same_customer_key_and_payload_returns_existing_order() -> None:
    existing = make_order()
    db = MagicMock(spec=Session)
    db.scalar.return_value = existing
    customer = User(id=existing.customer_id, email="customer@example.com")

    order, created = service.create_order(
        db, customer, OrderCreateRequest(restaurant_id=existing.restaurant_id), KEY
    )

    assert order is existing
    assert created is False
    db.execute.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_same_customer_key_with_different_payload_conflicts() -> None:
    existing = make_order(restaurant_id=12)
    db = MagicMock(spec=Session)
    db.scalar.return_value = existing
    customer = User(id=existing.customer_id, email="customer@example.com")

    with pytest.raises(service.OrderIdempotencyConflictError):
        service.create_order(
            db, customer, OrderCreateRequest(restaurant_id=13), KEY
        )

    db.execute.assert_not_called()
    db.add.assert_not_called()


def test_new_insert_uses_customer_scoped_named_conflict_target() -> None:
    db = make_service_session()
    customer = User(id=31, email="another@example.com", role=UserRole.CUSTOMER)

    service.create_order(db, customer, OrderCreateRequest(restaurant_id=12), KEY)

    statement = db.execute.call_args.args[0]
    compiled = statement.compile(dialect=postgresql.dialect())
    assert f"ON CONFLICT ON CONSTRAINT {ORDER_IDEMPOTENCY_CONSTRAINT}" in str(compiled)
    assert compiled.params["customer_id"] == customer.id
    assert compiled.params["idempotency_key"] == KEY


def test_different_customers_can_use_the_same_key_independently() -> None:
    customer_ids = (7, 31)
    statements = []
    for customer_id in customer_ids:
        db = make_service_session(order=make_order(customer_id=customer_id))
        customer = User(id=customer_id, email=f"customer{customer_id}@example.com")

        service.create_order(db, customer, OrderCreateRequest(restaurant_id=12), KEY)

        statements.append(db.execute.call_args.args[0])

    compiled = [statement.compile(dialect=postgresql.dialect()) for statement in statements]
    assert [statement.params["customer_id"] for statement in compiled] == list(customer_ids)
    assert all(statement.params["idempotency_key"] == KEY for statement in compiled)


def test_conflict_race_returns_winner_without_adding_history() -> None:
    winner = make_order()
    db = MagicMock(spec=Session)
    db.scalar.side_effect = [None, winner]
    db.get.return_value = Restaurant(id=12, name="Test", is_active=True)
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    db.execute.return_value = result
    customer = User(id=winner.customer_id, email="customer@example.com")

    order, created = service.create_order(
        db, customer, OrderCreateRequest(restaurant_id=winner.restaurant_id), KEY
    )

    assert order is winner
    assert created is False
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("restaurant", (None, Restaurant(id=12, is_active=False)))
def test_missing_or_inactive_restaurant_is_rejected(restaurant: Restaurant | None) -> None:
    db = MagicMock(spec=Session)
    db.scalar.return_value = None
    db.get.return_value = restaurant
    customer = User(id=7, email="customer@example.com")

    with pytest.raises(service.RestaurantUnavailableError):
        service.create_order(db, customer, OrderCreateRequest(restaurant_id=12), KEY)

    db.execute.assert_not_called()
    db.add.assert_not_called()


def test_commit_failure_rolls_back_order_and_history_transaction() -> None:
    db = make_service_session()
    db.commit.side_effect = SQLAlchemyError("private database detail")
    customer = User(id=7, email="customer@example.com")

    with pytest.raises(service.OrderPersistenceError) as error:
        service.create_order(db, customer, OrderCreateRequest(restaurant_id=12), KEY)

    assert "private database detail" not in str(error.value)
    db.rollback.assert_called_once_with()


@pytest.fixture
def order_client(monkeypatch: pytest.MonkeyPatch) -> Any:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    customer = User(id=7, email="customer@example.com", role=UserRole.CUSTOMER)
    db = MagicMock(spec=Session)
    app.dependency_overrides[get_current_user] = lambda: customer
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as client:
        yield client, customer, db
    app.dependency_overrides.clear()


def test_route_returns_201_for_creation_and_200_for_retry(
    order_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, customer, db = order_client
    order = make_order()
    results = iter(((order, True), (order, False)))
    calls: list[tuple[Session, User, OrderCreateRequest, str]] = []

    def create(
        passed_db: Session,
        passed_customer: User,
        request: OrderCreateRequest,
        key: str,
    ) -> tuple[Order, bool]:
        calls.append((passed_db, passed_customer, request, key))
        return next(results)

    monkeypatch.setattr(service, "create_order", create)
    headers = {"Idempotency-Key": KEY}
    first = client.post("/api/orders", json={"restaurant_id": 12}, headers=headers)
    retry = client.post("/api/orders", json={"restaurant_id": 12}, headers=headers)

    assert first.status_code == 201
    assert retry.status_code == 200
    assert first.json() == retry.json()
    assert len(calls) == 2
    assert calls[0][0] is db
    assert calls[0][1] is customer
    assert calls[0][3] == KEY


@pytest.mark.parametrize(
    "headers",
    (
        {},
        {"Idempotency-Key": ""},
        {"Idempotency-Key": "   "},
        {"Idempotency-Key": "x" * 256},
    ),
)
def test_invalid_idempotency_keys_are_rejected(
    order_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
) -> None:
    client, _, _ = order_client
    create = MagicMock()
    monkeypatch.setattr(service, "create_order", create)

    response = client.post("/api/orders", json={"restaurant_id": 12}, headers=headers)

    assert response.status_code == 422
    create.assert_not_called()


def test_route_preserves_nonblank_idempotency_key_exactly(
    order_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = order_client
    order = make_order()
    create = MagicMock(return_value=(order, True))
    monkeypatch.setattr(service, "create_order", create)
    key = "  preserve-this-value  "

    response = client.post(
        "/api/orders",
        json={"restaurant_id": 12},
        headers={"Idempotency-Key": key},
    )

    assert response.status_code == 201
    assert create.call_args.args[3] == key


def test_route_maps_payload_conflict_to_409(
    order_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = order_client
    monkeypatch.setattr(
        service,
        "create_order",
        MagicMock(side_effect=service.OrderIdempotencyConflictError),
    )

    response = client.post(
        "/api/orders",
        json={"restaurant_id": 12},
        headers={"Idempotency-Key": KEY},
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Idempotency key was already used with a different request."
    }


def test_get_order_route_returns_owned_order_with_nullable_total(
    order_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, customer, db = order_client
    order = make_order(customer_id=customer.id)
    get_order = MagicMock(return_value=order)
    monkeypatch.setattr(service, "get_customer_order", get_order)

    response = client.get(f"/api/orders/{order.id}")

    assert response.status_code == 200
    assert response.json()["id"] == order.id
    assert response.json()["status"] == OrderStatus.PLACED.value
    assert response.json()["total"] is None
    get_order.assert_called_once_with(db, customer, order.id)


def test_get_order_route_hides_missing_and_non_owned_orders(
    order_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = order_client
    monkeypatch.setattr(
        service,
        "get_customer_order",
        MagicMock(side_effect=service.OrderNotFoundError),
    )

    response = client.get("/api/orders/999")

    assert response.status_code == 404
    assert response.json() == {"detail": "Order not found."}


def test_get_customer_order_query_is_customer_scoped() -> None:
    db = MagicMock(spec=Session)
    order = make_order(customer_id=7)
    db.scalar.return_value = order
    customer = User(id=7, email="customer@example.com", role=UserRole.CUSTOMER)

    assert service.get_customer_order(db, customer, order.id) is order

    statement = db.scalar.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "orders.id =" in sql
    assert "orders.customer_id =" in sql


@pytest.mark.parametrize(
    ("exception", "status_code"),
    (
        (service.RestaurantUnavailableError, 404),
        (service.OrderPersistenceError, 503),
    ),
)
def test_route_maps_service_failures_safely(
    order_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
    exception: type[Exception],
    status_code: int,
) -> None:
    client, _, _ = order_client
    monkeypatch.setattr(
        service,
        "create_order",
        MagicMock(side_effect=exception("internal marker")),
    )

    response = client.post(
        "/api/orders",
        json={"restaurant_id": 12},
        headers={"Idempotency-Key": KEY},
    )

    assert response.status_code == status_code
    assert "internal marker" not in response.text


def test_non_customer_is_rejected_before_service_call(
    order_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = order_client
    app = client.app
    app.dependency_overrides[get_current_user] = lambda: User(
        id=7, email="rider@example.com", role=UserRole.RIDER
    )
    create = MagicMock()
    monkeypatch.setattr(service, "create_order", create)

    response = client.post(
        "/api/orders",
        json={"restaurant_id": 12},
        headers={"Idempotency-Key": KEY},
    )

    assert response.status_code == 403
    create.assert_not_called()


def test_unauthenticated_request_is_rejected(
    order_client: tuple[TestClient, User, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = order_client
    client.app.dependency_overrides.pop(get_current_user)
    create = MagicMock()
    monkeypatch.setattr(service, "create_order", create)

    response = client.post(
        "/api/orders",
        json={"restaurant_id": 12},
        headers={"Idempotency-Key": KEY},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    create.assert_not_called()


def test_order_model_has_nullable_bounded_customer_scoped_constraint() -> None:
    idempotency_column = Order.__table__.c.idempotency_key
    constraints = {
        constraint.name: constraint
        for constraint in Order.__table__.constraints
    }

    assert idempotency_column.nullable is True
    assert idempotency_column.type.length == 255
    unique_constraint = constraints[ORDER_IDEMPOTENCY_CONSTRAINT]
    assert [column.name for column in unique_constraint.columns] == [
        "customer_id",
        "idempotency_key",
    ]
