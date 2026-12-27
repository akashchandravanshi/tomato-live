"""Real PostgreSQL race test for customer-scoped order idempotency.

Set TOMATO_TEST_DATABASE_URL to a dedicated PostgreSQL database whose name
contains a clear ``test`` marker. This test creates and drops only its own
random temporary schema. It never reads DATABASE_URL or the application .env.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - register all model tables and enum types
from app.database.base import Base
from app.models.enums import OrderStatus, UserRole
from app.models.order import Order
from app.models.order_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.user import User
from app.modules.orders.service import (
    InvalidOrderTransitionError,
    cancel_customer_order,
    create_order,
)
from app.schemas.orders import OrderCreateRequest


@pytest.fixture
def postgres_test_engine() -> Iterator[Engine]:
    database_url = os.environ.get("TOMATO_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("TOMATO_TEST_DATABASE_URL is not set.")

    url = make_url(database_url)
    database_name = (url.database or "").casefold()
    name_parts = database_name.replace("-", "_").split("_")
    if url.get_backend_name() != "postgresql":
        pytest.fail("TOMATO_TEST_DATABASE_URL must use PostgreSQL.")
    if "test" not in name_parts:
        pytest.fail("The PostgreSQL test database name must contain a test segment.")
    if url.host and "neon.tech" in url.host.casefold():
        pytest.fail("Neon URLs are not accepted for this integration test.")

    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    admin_engine = create_engine(url, poolclass=NullPool)
    schema_name = f"order_idempotency_test_{uuid4().hex}"
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))

    test_engine = create_engine(url, pool_size=4, max_overflow=0)

    @event.listens_for(test_engine, "connect")
    def set_test_schema(dbapi_connection: object, _: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        cursor.execute(f'SET search_path TO "{schema_name}"')
        cursor.close()

    try:
        Base.metadata.create_all(test_engine)
        yield test_engine
    finally:
        test_engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
        admin_engine.dispose()


def test_concurrent_duplicate_requests_create_one_order_and_history(
    postgres_test_engine: Engine,
) -> None:
    with Session(postgres_test_engine) as setup_session:
        customer = User(
            email=f"{uuid4().hex}@example.test",
            password_hash="test-only-hash",
            role=UserRole.CUSTOMER.value,
            is_active=True,
        )
        restaurant = Restaurant(
            name="Concurrency Test Restaurant",
            address="Test address",
            latitude=0,
            longitude=0,
            is_active=True,
        )
        setup_session.add_all((customer, restaurant))
        setup_session.commit()
        customer_id = customer.id
        restaurant_id = restaurant.id

    insert_barrier = Barrier(2)

    @event.listens_for(postgres_test_engine, "before_cursor_execute")
    def synchronize_conflicting_inserts(
        _: object,
        __: object,
        statement: str,
        ___: object,
        ____: object,
        _____: bool,
    ) -> None:
        if "ON CONFLICT ON CONSTRAINT uq_orders_customer_idempotency_key" in statement:
            insert_barrier.wait(timeout=20)

    def submit() -> tuple[int, bool]:
        with Session(postgres_test_engine) as session:
            customer_ref = session.get(User, customer_id)
            assert customer_ref is not None
            order, created = create_order(
                session,
                customer_ref,
                OrderCreateRequest(restaurant_id=restaurant_id),
                "concurrent-identical-key",
            )
            return order.id, created

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = tuple(executor.map(lambda _: submit(), range(2)))
    finally:
        event.remove(
            postgres_test_engine,
            "before_cursor_execute",
            synchronize_conflicting_inserts,
        )

    assert results[0][0] == results[1][0]
    assert sorted(created for _, created in results) == [False, True]

    with Session(postgres_test_engine) as verify_session:
        order_count = verify_session.scalar(
            select(func.count()).select_from(Order).where(
                Order.customer_id == customer_id,
                Order.idempotency_key == "concurrent-identical-key",
            )
        )
        history_count = verify_session.scalar(
            select(func.count())
            .select_from(OrderStatusHistory)
            .join(Order, OrderStatusHistory.order_id == Order.id)
            .where(
                Order.customer_id == customer_id,
                Order.idempotency_key == "concurrent-identical-key",
            )
        )

    assert order_count == 1
    assert history_count == 1


def test_concurrent_cancellations_allow_only_one_status_transition(
    postgres_test_engine: Engine,
) -> None:
    with Session(postgres_test_engine) as setup_session:
        customer = User(
            email=f"{uuid4().hex}@example.test",
            password_hash="test-only-hash",
            role=UserRole.CUSTOMER.value,
            is_active=True,
        )
        restaurant = Restaurant(
            name="Cancellation Test Restaurant",
            address="Test address",
            latitude=0,
            longitude=0,
            is_active=True,
        )
        setup_session.add_all((customer, restaurant))
        setup_session.flush()
        order = Order(
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            status=OrderStatus.CONFIRMED,
        )
        setup_session.add(order)
        setup_session.commit()
        customer_id = customer.id
        order_id = order.id

    lock_barrier = Barrier(2)

    @event.listens_for(postgres_test_engine, "before_cursor_execute")
    def synchronize_order_locks(
        _: object,
        __: object,
        statement: str,
        ___: object,
        ____: object,
        _____: bool,
    ) -> None:
        if "FOR UPDATE" in statement:
            lock_barrier.wait(timeout=20)

    def cancel() -> bool:
        with Session(postgres_test_engine) as session:
            customer_ref = session.get(User, customer_id)
            assert customer_ref is not None
            try:
                cancel_customer_order(session, customer_ref, order_id)
            except InvalidOrderTransitionError:
                return False
            return True

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = tuple(executor.map(lambda _: cancel(), range(2)))
    finally:
        event.remove(
            postgres_test_engine,
            "before_cursor_execute",
            synchronize_order_locks,
        )

    assert sorted(results) == [False, True]
    with Session(postgres_test_engine) as verify_session:
        persisted_order = verify_session.get(Order, order_id)
        history_count = verify_session.scalar(
            select(func.count()).select_from(OrderStatusHistory).where(
                OrderStatusHistory.order_id == order_id,
                OrderStatusHistory.new_status == OrderStatus.CANCELLED,
            )
        )

    assert persisted_order is not None
    assert persisted_order.status is OrderStatus.CANCELLED
    assert history_count == 1
