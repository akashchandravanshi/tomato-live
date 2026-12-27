"""PostgreSQL race test for payment webhook event idempotency.

Uses only TOMATO_TEST_DATABASE_URL, requires a dedicated test-named PostgreSQL
database, rejects Neon, and creates a random temporary schema.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - register model tables and enum types
from app.database.base import Base
from app.models.enums import OrderStatus, UserRole
from app.models.order import Order
from app.models.order_history import OrderStatusHistory
from app.models.payment_webhook_event import PaymentWebhookEvent
from app.models.restaurant import Restaurant
from app.models.user import User
from app.modules.payments.service import process_payment_webhook
from app.schemas.payments import PaymentWebhookData, PaymentWebhookRequest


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
        pytest.fail("Neon URLs are not accepted for payment integration tests.")

    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    admin_engine = create_engine(url, poolclass=NullPool)
    schema_name = f"payment_webhook_test_{uuid4().hex}"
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


def test_concurrent_duplicate_payment_event_processes_once(
    postgres_test_engine: Engine,
) -> None:
    unique = uuid4().hex
    with Session(postgres_test_engine) as setup:
        customer = User(
            email=f"payment-customer-{unique}@example.test",
            password_hash="integration-test-hash",
            role=UserRole.CUSTOMER,
            is_active=True,
        )
        restaurant = Restaurant(
            name=f"Payment Restaurant {unique}",
            address="Integration test address",
            latitude=0,
            longitude=0,
            is_active=True,
        )
        setup.add_all((customer, restaurant))
        setup.flush()
        order = Order(
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            status=OrderStatus.PLACED,
        )
        setup.add(order)
        setup.commit()
        order_id = order.id

    payload = PaymentWebhookRequest(
        id=f"evt-{unique}",
        type="payment.succeeded",
        data=PaymentWebhookData(order_id=order_id, amount=100),
    )
    barrier = Barrier(2)

    @event.listens_for(postgres_test_engine, "before_cursor_execute")
    def synchronize_order_locks(
        _: object,
        __: object,
        statement: str,
        ___: object,
        ____: object,
        _____: bool,
    ) -> None:
        if "FOR UPDATE" in statement and "FROM orders" in statement:
            barrier.wait(timeout=20)

    def process() -> bool:
        with Session(postgres_test_engine) as db:
            return process_payment_webhook(
                db,
                payload=payload,
                payload_sha256="f" * 64,
            )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = tuple(executor.map(lambda _: process(), range(2)))
    finally:
        event.remove(
            postgres_test_engine,
            "before_cursor_execute",
            synchronize_order_locks,
        )

    assert sorted(results) == [False, True]
    with Session(postgres_test_engine) as verify:
        event_count = verify.scalar(
            select(func.count()).select_from(PaymentWebhookEvent).where(
                PaymentWebhookEvent.event_id == payload.id
            )
        )
        order = verify.get(Order, order_id)
        history_count = verify.scalar(
            select(func.count()).select_from(OrderStatusHistory).where(
                OrderStatusHistory.order_id == order_id,
            )
        )

    assert event_count == 1
    assert order is not None and order.status is OrderStatus.PLACED
    assert history_count == 0
