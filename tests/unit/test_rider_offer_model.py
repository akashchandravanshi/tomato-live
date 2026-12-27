"""Database metadata and constraint tests for riders and rider offers."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import CheckConstraint, UniqueConstraint, create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - register all model tables
from app.database.base import Base
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.models.user import User


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = Session(engine)

    user = User(
        email="rider@example.com",
        password_hash="test-only-hash",
        role="RIDER",
    )
    customer = User(
        email="customer@example.com",
        password_hash="test-only-hash",
        role="CUSTOMER",
    )
    restaurant = Restaurant(
        name="Test Restaurant",
        address="Test address",
        latitude=0,
        longitude=0,
    )
    db.add_all((user, customer, restaurant))
    db.flush()

    rider = Rider(
        user_id=user.id,
        name="Test Rider",
        phone="+10000000001",
    )
    unmapped_rider = Rider(
        user_id=None,
        name="Unmapped Rider",
        phone="+10000000002",
    )
    order = Order(customer_id=customer.id, restaurant_id=restaurant.id)
    db.add_all((rider, unmapped_rider, order))
    db.commit()

    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_rider_user_mapping_is_nullable_unique_and_references_users() -> None:
    column = Rider.__table__.c.user_id
    unique_constraints = {
        constraint.name: constraint
        for constraint in Rider.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    }

    assert column.nullable is True
    assert next(iter(column.foreign_keys)).target_fullname == "users.id"
    assert tuple(
        col.name for col in unique_constraints["uq_riders_user_id"].columns
    ) == ("user_id",)


def test_database_prevents_two_riders_from_sharing_one_user(session: Session) -> None:
    user_id = session.query(User).filter_by(email="rider@example.com").one().id
    session.add(
        Rider(
            user_id=user_id,
            name="Duplicate Rider Mapping",
            phone="+10000000003",
        )
    )

    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_existing_unmapped_rider_remains_valid(session: Session) -> None:
    rider = session.query(Rider).filter_by(phone="+10000000002").one()

    assert rider.user_id is None


def test_rider_offer_has_required_fields_and_foreign_keys() -> None:
    table = RiderOffer.__table__
    assert table.c.id.primary_key
    for column_name in (
        "order_id",
        "rider_id",
        "status",
        "created_at",
        "expires_at",
    ):
        assert table.c[column_name].nullable is False
    assert table.c.responded_at.nullable is True
    assert table.c.created_at.type.timezone is True
    assert table.c.expires_at.type.timezone is True
    assert table.c.responded_at.type.timezone is True
    assert {
        foreign_key.target_fullname
        for column in (table.c.order_id, table.c.rider_id)
        for foreign_key in column.foreign_keys
    } == {"orders.id", "riders.id"}


def test_duplicate_order_rider_offer_is_rejected_by_database(session: Session) -> None:
    order = session.query(Order).one()
    rider = session.query(Rider).filter_by(phone="+10000000001").one()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
    session.add(
        RiderOffer(
            order_id=order.id,
            rider_id=rider.id,
            status="PENDING",
            expires_at=expires_at,
        )
    )
    session.commit()

    session.add(
        RiderOffer(
            order_id=order.id,
            rider_id=rider.id,
            status="DECLINED",
            expires_at=expires_at,
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_invalid_offer_status_is_rejected_by_database(session: Session) -> None:
    order = session.query(Order).one()
    rider = session.query(Rider).filter_by(phone="+10000000001").one()
    session.add(
        RiderOffer(
            order_id=order.id,
            rider_id=rider.id,
            status="IN_FLIGHT",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
    )

    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_rider_capacity_constraints_are_preserved() -> None:
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in Rider.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }

    assert checks == {
        "ck_riders_active_orders_nonnegative": "active_orders >= 0",
        "ck_riders_max_capacity_positive": "max_capacity > 0",
        "ck_riders_capacity_not_exceeded": "active_orders <= max_capacity",
    }


def test_pending_offer_lookup_indexes_exist() -> None:
    indexes = {
        index.name: tuple(column.name for column in index.columns)
        for index in RiderOffer.__table__.indexes
    }

    assert indexes["ix_rider_offers_rider_status_expires_at"] == (
        "rider_id",
        "status",
        "expires_at",
    )
    assert indexes["ix_rider_offers_order_status"] == ("order_id", "status")
