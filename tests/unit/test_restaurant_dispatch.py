"""Restaurant ownership and atomic READY/outbox transition tests."""

from collections.abc import Iterator
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import pytest
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - register all tables
from app.database.base import Base
from app.models.dispatch_job import DispatchJob
from app.models.enums import ActorType, OrderStatus, UserRole
from app.models.order import Order
from app.models.order_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.user import User
from app.modules.orders.service import (
    InvalidOrderTransitionError,
    OrderNotFoundError,
    mark_restaurant_order_ready,
)


MIGRATION_PATH = (
    Path(__file__).parents[2]
    / "migrations"
    / "versions"
    / "b83f20d7a419_add_restaurant_mapping_dispatch_jobs.py"
)
MIGRATION_SPEC = spec_from_file_location("dispatch_outbox_migration", MIGRATION_PATH)
assert MIGRATION_SPEC is not None and MIGRATION_SPEC.loader is not None
MIGRATION = module_from_spec(MIGRATION_SPEC)
MIGRATION_SPEC.loader.exec_module(MIGRATION)


@pytest.fixture
def restaurant_order() -> Iterator[tuple[Session, Engine, User, User, Order]]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)
    owner = User(
        email="restaurant-owner@example.com",
        password_hash="test-only-hash",
        role=UserRole.RESTAURANT,
    )
    other_restaurant_user = User(
        email="restaurant-other@example.com",
        password_hash="test-only-hash",
        role=UserRole.RESTAURANT,
    )
    customer = User(
        email="restaurant-customer@example.com",
        password_hash="test-only-hash",
        role=UserRole.CUSTOMER,
    )
    db.add_all((owner, other_restaurant_user, customer))
    db.flush()
    restaurant = Restaurant(
        user_id=owner.id,
        name="Mapped Restaurant",
        address="Test address",
        latitude=12,
        longitude=77,
    )
    db.add(restaurant)
    db.flush()
    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        status=OrderStatus.PREPARING,
    )
    db.add(order)
    db.commit()
    try:
        yield db, engine, owner, other_restaurant_user, order
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_restaurant_owner_transitions_order_and_inserts_one_outbox_job(
    restaurant_order: tuple[Session, Engine, User, User, Order],
) -> None:
    db, _, owner, _, order = restaurant_order

    returned = mark_restaurant_order_ready(db, owner, order.id)

    assert returned.status is OrderStatus.READY_FOR_PICKUP
    history = db.scalar(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    )
    assert history is not None
    assert history.old_status is OrderStatus.PREPARING
    assert history.new_status is OrderStatus.READY_FOR_PICKUP
    assert history.actor_type is ActorType.RESTAURANT
    assert history.actor_id == owner.id
    job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order.id))
    assert job is not None and job.status == "PENDING"
    assert DispatchJob.__table__.c.next_attempt_at.type.timezone is True
    assert db.scalar(
        select(func.count()).select_from(DispatchJob).where(
            DispatchJob.order_id == order.id
        )
    ) == 1


def test_another_restaurant_cannot_mark_order_ready(
    restaurant_order: tuple[Session, Engine, User, User, Order],
) -> None:
    db, _, _, other_user, order = restaurant_order

    with pytest.raises(OrderNotFoundError):
        mark_restaurant_order_ready(db, other_user, order.id)

    db.expire_all()
    persisted = db.get(Order, order.id)
    assert persisted is not None and persisted.status is OrderStatus.PREPARING
    assert db.scalar(select(DispatchJob).where(DispatchJob.order_id == order.id)) is None


def test_repeating_ready_transition_cannot_create_a_second_dispatch_job(
    restaurant_order: tuple[Session, Engine, User, User, Order],
) -> None:
    db, _, owner, _, order = restaurant_order
    mark_restaurant_order_ready(db, owner, order.id)

    with pytest.raises(InvalidOrderTransitionError):
        mark_restaurant_order_ready(db, owner, order.id)

    assert db.scalar(
        select(func.count()).select_from(DispatchJob).where(
            DispatchJob.order_id == order.id
        )
    ) == 1


def test_database_unique_order_constraint_rejects_duplicate_dispatch_job(
    restaurant_order: tuple[Session, Engine, User, User, Order],
) -> None:
    db, _, owner, _, order = restaurant_order
    mark_restaurant_order_ready(db, owner, order.id)
    db.add(DispatchJob(order_id=order.id))

    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    assert db.scalar(
        select(func.count()).select_from(DispatchJob).where(
            DispatchJob.order_id == order.id
        )
    ) == 1


def test_restaurant_user_mapping_is_nullable_and_unique() -> None:
    column = Restaurant.__table__.c.user_id
    unique = next(
        constraint
        for constraint in Restaurant.__table__.constraints
        if constraint.name == "uq_restaurants_user_id"
    )

    assert column.nullable is True
    assert next(iter(column.foreign_keys)).target_fullname == "users.id"
    assert [item.name for item in unique.columns] == ["user_id"]


def test_dispatch_migration_follows_order_total_migration() -> None:
    assert MIGRATION.revision == "b83f20d7a419"
    assert MIGRATION.down_revision == "f2a6d8c9134b"
