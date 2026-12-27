"""Real PostgreSQL concurrency tests for rider dispatch invariants.

These tests use only TOMATO_TEST_DATABASE_URL. The target must be a dedicated
PostgreSQL test database; each test fixture uses a random temporary schema.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - register all model tables and enum types
from app.database.base import Base
from app.models.enums import ActorType, OrderStatus, UserRole
from app.models.order import Order
from app.models.order_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.models.user import User
from app.modules.dispatch.service import (
    OfferNotPendingError,
    RiderAtCapacityError,
    accept_rider_offer,
)
from app.modules.dispatch.worker import process_one_due_job
from app.modules.orders.service import complete_rider_delivery
from app.modules.orders.state_machine import InvalidOrderTransitionError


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
        pytest.fail("Neon URLs are not accepted for dispatch integration tests.")

    from sqlalchemy.pool import NullPool
    from sqlalchemy import create_engine

    admin_engine = create_engine(url, poolclass=NullPool)
    schema_name = f"dispatch_concurrency_test_{uuid4().hex}"
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))

    test_engine = create_engine(url, pool_size=6, max_overflow=0)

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


def _new_rider(db: Session, *, email: str, active_orders: int) -> tuple[User, Rider]:
    user = User(
        email=email,
        password_hash="integration-test-hash",
        role=UserRole.RIDER,
        is_active=True,
    )
    db.add(user)
    db.flush()
    rider = Rider(
        user_id=user.id,
        name=f"Rider {email.split('@')[0]}",
        phone=f"+1{uuid4().int % 10**10:010d}",
        is_available=True,
        active_orders=active_orders,
        max_capacity=3,
    )
    db.add(rider)
    db.flush()
    return user, rider


def _new_order(
    db: Session,
    *,
    customer_id: int,
    restaurant_id: int,
    status: OrderStatus,
    rider_id: int | None = None,
) -> Order:
    order = Order(
        customer_id=customer_id,
        restaurant_id=restaurant_id,
        status=status,
        rider_id=rider_id,
    )
    db.add(order)
    db.flush()
    return order


def _offer(
    db: Session,
    *,
    order_id: int,
    rider_id: int,
) -> RiderOffer:
    from datetime import datetime, timedelta, timezone

    offer = RiderOffer(
        order_id=order_id,
        rider_id=rider_id,
        status="PENDING",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    db.add(offer)
    db.flush()
    return offer


def _setup_records(
    db: Session,
    *,
    rider_count: int,
    active_orders: int = 0,
    order_count: int = 1,
    order_status: OrderStatus = OrderStatus.READY_FOR_PICKUP,
) -> tuple[int, int, list[tuple[int, int]], list[int]]:
    unique = uuid4().hex
    customer = User(
        email=f"customer-{unique}@example.test",
        password_hash="integration-test-hash",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    restaurant = Restaurant(
        name=f"Restaurant {unique}",
        address="Integration test address",
        latitude=0,
        longitude=0,
        is_active=True,
    )
    db.add_all((customer, restaurant))
    db.flush()

    riders: list[tuple[int, int]] = []
    for index in range(rider_count):
        user, rider = _new_rider(
            db,
            email=f"rider-{index}-{unique}@example.test",
            active_orders=active_orders,
        )
        riders.append((user.id, rider.id))

    order_ids: list[int] = []
    for _ in range(order_count):
        order = _new_order(
            db,
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            status=order_status,
        )
        order_ids.append(order.id)
    db.commit()
    return customer.id, restaurant.id, riders, order_ids


def test_duplicate_accept_requests_for_one_offer_assign_exactly_once(
    postgres_test_engine: Engine,
) -> None:
    with Session(postgres_test_engine) as setup:
        _, _, riders, order_ids = _setup_records(setup, rider_count=1)
        order_id = order_ids[0]
        user_id, rider_id = riders[0]
        offer_id = _offer(setup, order_id=order_id, rider_id=rider_id).id
        setup.commit()

    order_lock_barrier = Barrier(2)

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
            order_lock_barrier.wait(timeout=20)

    def accept() -> tuple[str, int | None]:
        with Session(postgres_test_engine) as db:
            user = db.get(User, user_id)
            assert user is not None
            try:
                accepted = accept_rider_offer(
                    db,
                    offer_id=offer_id,
                    current_user=user,
                )
                return "accepted", accepted.id
            except (OfferNotPendingError, InvalidOrderTransitionError):
                return "rejected", None

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = tuple(executor.map(lambda _: accept(), range(2)))
    finally:
        event.remove(
            postgres_test_engine,
            "before_cursor_execute",
            synchronize_order_locks,
        )

    assert sum(outcome == "accepted" for outcome, _ in outcomes) == 1
    winning_offer_id = next(offer_id for outcome, offer_id in outcomes if outcome == "accepted")
    assert winning_offer_id is not None

    with Session(postgres_test_engine) as verify:
        order = verify.get(Order, order_id)
        offers = list(
            verify.scalars(
                select(RiderOffer).where(RiderOffer.order_id == order_id)
            ).all()
        )
        history_count = verify.scalar(
            select(func.count()).select_from(OrderStatusHistory).where(
                OrderStatusHistory.order_id == order_id,
                OrderStatusHistory.old_status == OrderStatus.READY_FOR_PICKUP,
                OrderStatusHistory.new_status == OrderStatus.ASSIGNED,
                OrderStatusHistory.actor_type == ActorType.SYSTEM,
            )
        )
        rider_row = verify.get(Rider, rider_id)

    winner = next(offer for offer in offers if offer.id == winning_offer_id)
    assert order is not None
    assert order.status is OrderStatus.ASSIGNED
    assert order.rider_id == winner.rider_id
    assert winner.status == "ACCEPTED"
    assert sum(offer.status == "ACCEPTED" for offer in offers) == 1
    assert history_count == 1
    assert rider_row is not None and rider_row.active_orders == 1


def test_concurrent_workers_claim_one_outbox_job_once(
    postgres_test_engine: Engine,
) -> None:
    with Session(postgres_test_engine) as setup:
        _, _, riders, order_ids = _setup_records(setup, rider_count=2)
        order_id = order_ids[0]
        rider_ids = [rider_id for _, rider_id in riders]
        from app.models.dispatch_job import DispatchJob

        job = DispatchJob(order_id=order_id)
        setup.add(job)
        setup.commit()

    claim_barrier = Barrier(2)

    @event.listens_for(postgres_test_engine, "before_cursor_execute")
    def synchronize_job_claims(
        _: object,
        __: object,
        statement: str,
        ___: object,
        ____: object,
        _____: bool,
    ) -> None:
        if "FROM dispatch_jobs" in statement and "SKIP LOCKED" in statement:
            claim_barrier.wait(timeout=20)

    def process() -> bool:
        with Session(postgres_test_engine) as db:
            return process_one_due_job(
                db,
                nearby_rider_ids=lambda *_: rider_ids,
            )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = tuple(executor.map(lambda _: process(), range(2)))
    finally:
        event.remove(
            postgres_test_engine,
            "before_cursor_execute",
            synchronize_job_claims,
        )

    assert sum(results) == 1
    with Session(postgres_test_engine) as verify:
        offers = list(
            verify.scalars(
                select(RiderOffer).where(RiderOffer.order_id == order_id)
            ).all()
        )
        assert len(offers) == 1
        assert offers[0].status == "PENDING"


def test_one_capacity_slot_allows_only_one_concurrent_acceptance(
    postgres_test_engine: Engine,
) -> None:
    with Session(postgres_test_engine) as setup:
        _, _, riders, order_ids = _setup_records(
            setup,
            rider_count=1,
            active_orders=2,
            order_count=2,
        )
        user_id, rider_id = riders[0]
        offer_ids = [
            _offer(setup, order_id=order_id, rider_id=rider_id).id
            for order_id in order_ids
        ]
        setup.commit()

    capacity_update_barrier = Barrier(2)

    @event.listens_for(postgres_test_engine, "before_cursor_execute")
    def synchronize_capacity_updates(
        _: object,
        __: object,
        statement: str,
        ___: object,
        ____: object,
        _____: bool,
    ) -> None:
        if (
            "UPDATE riders SET active_orders=" in statement
            and "riders.active_orders < riders.max_capacity" in statement
        ):
            capacity_update_barrier.wait(timeout=20)

    def accept(index: int) -> str:
        with Session(postgres_test_engine) as db:
            user = db.get(User, user_id)
            assert user is not None
            try:
                accept_rider_offer(
                    db,
                    offer_id=offer_ids[index],
                    current_user=user,
                )
                return "accepted"
            except RiderAtCapacityError:
                return "capacity_rejected"

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = tuple(executor.map(accept, range(2)))
    finally:
        event.remove(
            postgres_test_engine,
            "before_cursor_execute",
            synchronize_capacity_updates,
        )

    assert outcomes.count("accepted") == 1
    assert outcomes.count("capacity_rejected") == 1

    with Session(postgres_test_engine) as verify:
        rider = verify.get(Rider, rider_id)
        orders = [verify.get(Order, order_id) for order_id in order_ids]
        offers = list(
            verify.scalars(
                select(RiderOffer).where(RiderOffer.id.in_(offer_ids))
            ).all()
        )
        history_count = verify.scalar(
            select(func.count())
            .select_from(OrderStatusHistory)
            .where(OrderStatusHistory.new_status == OrderStatus.ASSIGNED)
        )

    assert rider is not None
    assert rider.active_orders == rider.max_capacity == 3
    assert sum(order is not None and order.rider_id == rider_id for order in orders) == 1
    assert sum(offer.status == "ACCEPTED" for offer in offers) == 1
    assert sum(offer.status == "PENDING" for offer in offers) == 1
    assert history_count == 1


def test_concurrent_delivery_decrements_capacity_once(
    postgres_test_engine: Engine,
) -> None:
    with Session(postgres_test_engine) as setup:
        customer_id, restaurant_id, riders, _ = _setup_records(
            setup,
            rider_count=1,
            active_orders=1,
            order_count=0,
            order_status=OrderStatus.PICKED_UP,
        )
        user_id, rider_id = riders[0]
        order = _new_order(
            setup,
            customer_id=customer_id,
            restaurant_id=restaurant_id,
            status=OrderStatus.PICKED_UP,
            rider_id=rider_id,
        )
        order_id = order.id
        setup.commit()

    order_lock_barrier = Barrier(2)

    @event.listens_for(postgres_test_engine, "before_cursor_execute")
    def synchronize_delivery_locks(
        _: object,
        __: object,
        statement: str,
        ___: object,
        ____: object,
        _____: bool,
    ) -> None:
        if "FOR UPDATE" in statement and "FROM orders" in statement:
            order_lock_barrier.wait(timeout=20)

    def deliver() -> str:
        with Session(postgres_test_engine) as db:
            user = db.get(User, user_id)
            assert user is not None
            try:
                complete_rider_delivery(db, user, order_id)
                return "delivered"
            except InvalidOrderTransitionError:
                return "rejected"

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = tuple(executor.map(lambda _: deliver(), range(2)))
    finally:
        event.remove(
            postgres_test_engine,
            "before_cursor_execute",
            synchronize_delivery_locks,
        )

    assert outcomes.count("delivered") == 1
    assert outcomes.count("rejected") == 1

    with Session(postgres_test_engine) as verify:
        order = verify.get(Order, order_id)
        rider = verify.get(Rider, rider_id)
        delivery_history_count = verify.scalar(
            select(func.count()).select_from(OrderStatusHistory).where(
                OrderStatusHistory.order_id == order_id,
                OrderStatusHistory.old_status == OrderStatus.PICKED_UP,
                OrderStatusHistory.new_status == OrderStatus.DELIVERED,
                OrderStatusHistory.actor_type == ActorType.RIDER,
                OrderStatusHistory.actor_id == user_id,
            )
        )

    assert order is not None and order.status is OrderStatus.DELIVERED
    assert rider is not None and rider.active_orders == 0
    assert rider.active_orders >= 0
    assert delivery_history_count == 1
