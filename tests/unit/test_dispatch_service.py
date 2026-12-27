"""Unit tests for creating a single rider offer."""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import Engine, create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - register all model tables
import app.modules.dispatch.service as dispatch_service
import app.modules.dispatch.service as dispatch_service
from app.database.base import Base
from app.models.enums import ActorType, OrderStatus, UserRole
from app.models.order import Order
from app.models.order_history import OrderStatusHistory
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.models.user import User
from app.modules.dispatch.service import (
    DuplicateRiderOfferError,
    OfferExpiredError,
    OfferNotPendingError,
    InvalidOfferExpiryError,
    OfferPersistenceError,
    OrderAlreadyAssignedError,
    OrderNotFoundError,
    OrderNotReadyForOfferError,
    RiderAtCapacityError,
    RiderNotFoundError,
    RiderOfferNotFoundError,
    RiderUnavailableError,
    accept_rider_offer,
    create_rider_offer,
)


@pytest.fixture
def dispatch_session() -> Iterator[tuple[Session, Engine, int, int]]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)

    rider_user = User(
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
    db.add_all((rider_user, customer, restaurant))
    db.flush()

    rider = Rider(
        user_id=rider_user.id,
        name="Test Rider",
        phone="+10000000001",
        is_available=True,
        active_orders=1,
        max_capacity=3,
    )
    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        status=OrderStatus.READY_FOR_PICKUP,
        rider_id=None,
    )
    db.add_all((rider, order))
    db.commit()

    try:
        yield db, engine, order.id, rider.id
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def pending_offer_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(RiderOffer)) or 0


def create_offer(
    db: Session,
    *,
    order_id: int,
    rider_id: int,
    status: str = "PENDING",
    expires_at: datetime | None = None,
) -> RiderOffer:
    offer = RiderOffer(
        order_id=order_id,
        rider_id=rider_id,
        status=status,
        expires_at=expires_at or datetime.now(timezone.utc) + timedelta(minutes=5),
        responded_at=(
            datetime.now(timezone.utc) if status != "PENDING" else None
        ),
    )
    db.add(offer)
    db.commit()
    return offer


def create_another_rider(db: Session) -> tuple[User, Rider]:
    user = User(
        email="second-rider@example.com",
        password_hash="test-only-hash",
        role=UserRole.RIDER,
    )
    db.add(user)
    db.flush()
    rider = Rider(
        user_id=user.id,
        name="Second Rider",
        phone="+10000000002",
        is_available=True,
        active_orders=0,
        max_capacity=3,
    )
    db.add(rider)
    db.commit()
    return user, rider


def get_primary_rider_user(db: Session) -> User:
    user = db.scalar(select(User).where(User.email == "rider@example.com"))
    assert user is not None
    return user


def test_valid_offer_creation_changes_only_offer_state(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    order = db.get(Order, order_id)
    rider = db.get(Rider, rider_id)
    assert order is not None and rider is not None
    original_active_orders = rider.active_orders
    original_status = order.status
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

    offer = create_rider_offer(
        db,
        order_id=order_id,
        rider_id=rider_id,
        expires_at=expires_at,
    )

    assert offer.id is not None
    assert offer.status == "PENDING"
    assert offer.created_at.tzinfo is not None
    assert offer.expires_at == expires_at
    assert offer.responded_at is None
    assert rider.active_orders == original_active_orders
    assert order.status is original_status
    assert order.rider_id is None
    assert pending_offer_count(db) == 1


def test_missing_order_is_rejected_without_writes(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, _, rider_id = dispatch_session

    with pytest.raises(OrderNotFoundError):
        create_rider_offer(
            db,
            order_id=999,
            rider_id=rider_id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    assert pending_offer_count(db) == 0


def test_missing_rider_is_rejected_without_writes(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, _ = dispatch_session

    with pytest.raises(RiderNotFoundError):
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=999,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    assert pending_offer_count(db) == 0


def test_order_not_ready_for_pickup_is_rejected(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    order = db.get(Order, order_id)
    rider = db.get(Rider, rider_id)
    assert order is not None and rider is not None
    order.status = OrderStatus.PREPARING
    db.commit()
    original_rider_name = rider.name
    rider.name = "Uncommitted rider name"

    with pytest.raises(
        OrderNotReadyForOfferError,
        match="Order is not ready for pickup\\.",
    ) as error:
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    assert type(error.value) is OrderNotReadyForOfferError
    db.expire_all()
    refreshed_rider = db.get(Rider, rider_id)
    assert refreshed_rider is not None
    assert refreshed_rider.name == original_rider_name
    assert pending_offer_count(db) == 0


def test_already_assigned_order_is_rejected(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    order = db.get(Order, order_id)
    rider = db.get(Rider, rider_id)
    assert order is not None and rider is not None
    order.rider_id = rider_id
    db.commit()
    original_rider_name = rider.name
    rider.name = "Uncommitted rider name"

    with pytest.raises(
        OrderAlreadyAssignedError,
        match="Order already has a rider\\.",
    ) as error:
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    assert type(error.value) is OrderAlreadyAssignedError
    db.expire_all()
    refreshed_rider = db.get(Rider, rider_id)
    assert refreshed_rider is not None
    assert refreshed_rider.name == original_rider_name
    assert pending_offer_count(db) == 0


def test_unavailable_rider_is_rejected(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    rider = db.get(Rider, rider_id)
    assert rider is not None
    rider.is_available = False
    db.commit()

    with pytest.raises(RiderUnavailableError):
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    assert pending_offer_count(db) == 0


def test_rider_at_capacity_is_rejected(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    rider = db.get(Rider, rider_id)
    assert rider is not None
    rider.active_orders = rider.max_capacity
    db.commit()

    with pytest.raises(RiderAtCapacityError):
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    assert rider.active_orders == rider.max_capacity
    assert pending_offer_count(db) == 0


def test_naive_expiry_is_rejected(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session

    with pytest.raises(InvalidOfferExpiryError, match="timezone-aware"):
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=datetime.now() + timedelta(minutes=5),
        )

    assert pending_offer_count(db) == 0


def test_offer_expiry_at_five_minute_limit_is_accepted(
    dispatch_session: tuple[Session, Engine, int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _, order_id, rider_id = dispatch_session
    frozen_now = datetime(2030, 1, 1, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: timezone | None = None) -> datetime:
            return frozen_now if tz is not None else frozen_now.replace(tzinfo=None)

    monkeypatch.setattr(dispatch_service, "datetime", FrozenDateTime)
    expires_at = frozen_now + timedelta(minutes=5)

    offer = create_rider_offer(
        db,
        order_id=order_id,
        rider_id=rider_id,
        expires_at=expires_at,
    )

    assert offer.expires_at == expires_at
    assert pending_offer_count(db) == 1


def test_offer_expiry_beyond_five_minute_limit_is_rejected(
    dispatch_session: tuple[Session, Engine, int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _, order_id, rider_id = dispatch_session
    frozen_now = datetime(2030, 1, 1, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: timezone | None = None) -> datetime:
            return frozen_now if tz is not None else frozen_now.replace(tzinfo=None)

    monkeypatch.setattr(dispatch_service, "datetime", FrozenDateTime)

    with pytest.raises(InvalidOfferExpiryError, match="no more than 5 minutes"):
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=frozen_now + timedelta(minutes=5, microseconds=1),
        )

    assert pending_offer_count(db) == 0


@pytest.mark.parametrize(
    "expires_at",
    (
        datetime.now(timezone.utc) - timedelta(seconds=1),
        datetime.now(timezone.utc),
    ),
)
def test_current_or_expired_expiry_is_rejected(
    dispatch_session: tuple[Session, Engine, int, int],
    expires_at: datetime,
) -> None:
    db, _, order_id, rider_id = dispatch_session

    with pytest.raises(InvalidOfferExpiryError, match="later than now"):
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=expires_at,
        )

    assert pending_offer_count(db) == 0


def test_existing_offer_pair_conflicts_even_if_prior_offer_is_declined(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    existing = RiderOffer(
        order_id=order_id,
        rider_id=rider_id,
        status="DECLINED",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        responded_at=datetime.now(timezone.utc),
    )
    db.add(existing)
    db.commit()

    with pytest.raises(DuplicateRiderOfferError, match="already exists"):
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    assert pending_offer_count(db) == 1


def test_unique_constraint_race_resolves_to_duplicate_domain_error(
    dispatch_session: tuple[Session, Engine, int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _, order_id, rider_id = dispatch_session
    existing = RiderOffer(
        order_id=order_id,
        rider_id=rider_id,
        status="EXPIRED",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        responded_at=datetime.now(timezone.utc),
    )
    db.add(existing)
    db.commit()

    real_scalar = db.scalar
    scalar_calls = 0

    def miss_first_pair_lookup(statement: object) -> object:
        nonlocal scalar_calls
        scalar_calls += 1
        if scalar_calls == 1:
            return None
        return real_scalar(statement)

    monkeypatch.setattr(db, "scalar", miss_first_pair_lookup)

    with pytest.raises(DuplicateRiderOfferError):
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    assert pending_offer_count(db) == 1


def test_failed_offer_insert_rolls_back_without_changing_order_or_rider(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    order = db.get(Order, order_id)
    rider = db.get(Rider, rider_id)
    assert order is not None and rider is not None
    original_status = order.status
    original_rider_id = order.rider_id
    original_active_orders = rider.active_orders
    db.execute(
        text(
            "CREATE TRIGGER reject_rider_offer BEFORE INSERT ON rider_offers "
            "BEGIN SELECT RAISE(ABORT, 'synthetic insert failure'); END"
        )
    )
    db.commit()

    with pytest.raises(OfferPersistenceError) as error:
        create_rider_offer(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    assert "synthetic insert failure" not in str(error.value)
    db.expire_all()
    order = db.get(Order, order_id)
    rider = db.get(Rider, rider_id)
    assert order is not None and rider is not None
    assert order.status is original_status
    assert order.rider_id == original_rider_id
    assert rider.active_orders == original_active_orders
    assert pending_offer_count(db) == 0


def test_accept_offer_updates_order_offer_and_history(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    current_user = get_primary_rider_user(db)
    rider = db.get(Rider, rider_id)
    assert rider is not None
    starting_active_orders = rider.active_orders
    current_offer = create_offer(db, order_id=order_id, rider_id=rider_id)
    accepted = accept_rider_offer(
        db,
        offer_id=current_offer.id,
        current_user=current_user,
    )

    db.expire_all()
    order = db.get(Order, order_id)
    rider = db.get(Rider, rider_id)
    accepted_offer = db.get(RiderOffer, current_offer.id)
    history = db.scalar(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order_id)
    )
    assert order is not None and rider is not None
    assert accepted_offer is not None
    assert accepted.id == current_offer.id
    assert order.status is OrderStatus.ASSIGNED
    assert order.rider_id == rider_id
    assert order.updated_at is not None
    assert rider.active_orders == starting_active_orders + 1
    assert accepted_offer.status == "ACCEPTED"
    assert accepted_offer.responded_at is not None
    assert history is not None
    assert history.old_status is OrderStatus.READY_FOR_PICKUP
    assert history.new_status is OrderStatus.ASSIGNED
    assert history.actor_type is ActorType.SYSTEM
    assert history.actor_id is None

    with pytest.raises(OfferNotPendingError):
        accept_rider_offer(
            db,
            offer_id=current_offer.id,
            current_user=current_user,
        )
    db.expire_all()
    rider = db.get(Rider, rider_id)
    assert rider is not None
    assert rider.active_orders == starting_active_orders + 1


def test_accept_missing_offer_returns_safe_not_found(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, _, _ = dispatch_session

    with pytest.raises(RiderOfferNotFoundError, match="^Offer not found\\.$"):
        accept_rider_offer(
            db,
            offer_id=999,
            current_user=get_primary_rider_user(db),
        )


def test_accept_rejects_user_without_rider_mapping(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    offer = create_offer(db, order_id=order_id, rider_id=rider_id)
    customer = db.scalar(select(User).where(User.email == "customer@example.com"))
    assert customer is not None

    with pytest.raises(RiderNotFoundError, match="Rider account not found\\."):
        accept_rider_offer(db, offer_id=offer.id, current_user=customer)

    db.expire_all()
    assert db.get(RiderOffer, offer.id).status == "PENDING"
    assert db.get(Rider, rider_id).active_orders == 1


def test_accept_hides_offer_ownership_mismatch(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, _ = dispatch_session
    other_user, other_rider = create_another_rider(db)
    offer = create_offer(db, order_id=order_id, rider_id=other_rider.id)

    with pytest.raises(RiderOfferNotFoundError, match="^Offer not found\\.$"):
        accept_rider_offer(
            db,
            offer_id=offer.id,
            current_user=get_primary_rider_user(db),
        )

    db.expire_all()
    assert db.get(RiderOffer, offer.id).status == "PENDING"
    assert db.get(Rider, other_rider.id).active_orders == 0
    assert other_user.id == other_rider.user_id


@pytest.mark.parametrize(
    ("status", "expires_at", "expected_error", "expected_message"),
    (
        (
            "PENDING",
            datetime.now(timezone.utc) - timedelta(seconds=1),
            OfferExpiredError,
            "Offer has expired.",
        ),
        (
            "DECLINED",
            datetime.now(timezone.utc) + timedelta(minutes=5),
            OfferNotPendingError,
            "Offer is no longer pending.",
        ),
    ),
)
def test_accept_rejects_expired_or_non_pending_offer(
    dispatch_session: tuple[Session, Engine, int, int],
    status: str,
    expires_at: datetime,
    expected_error: type[Exception],
    expected_message: str,
) -> None:
    db, _, order_id, rider_id = dispatch_session
    offer = create_offer(
        db,
        order_id=order_id,
        rider_id=rider_id,
        status=status,
        expires_at=expires_at,
    )

    with pytest.raises(expected_error, match=expected_message) as error:
        accept_rider_offer(
            db,
            offer_id=offer.id,
            current_user=get_primary_rider_user(db),
        )

    assert type(error.value) is expected_error
    db.expire_all()
    assert db.get(RiderOffer, offer.id).status == status
    assert db.get(Rider, rider_id).active_orders == 1


@pytest.mark.parametrize(
    ("order_status", "assigned", "expected_error"),
    (
        (OrderStatus.PREPARING, False, OrderNotReadyForOfferError),
        (OrderStatus.READY_FOR_PICKUP, True, OrderAlreadyAssignedError),
    ),
)
def test_accept_rejects_unavailable_order_and_rolls_back(
    dispatch_session: tuple[Session, Engine, int, int],
    order_status: OrderStatus,
    assigned: bool,
    expected_error: type[Exception],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    order = db.get(Order, order_id)
    assert order is not None
    order.status = order_status
    if assigned:
        order.rider_id = rider_id
    db.commit()
    offer = create_offer(db, order_id=order_id, rider_id=rider_id)
    rider = db.get(Rider, rider_id)
    assert rider is not None
    original_name = rider.name
    rider.name = "Pending change that must roll back"

    with pytest.raises(expected_error) as error:
        accept_rider_offer(
            db,
            offer_id=offer.id,
            current_user=get_primary_rider_user(db),
        )

    assert type(error.value) is expected_error
    assert str(error.value) in {
        "Order is not ready for pickup.",
        "Order already has a rider.",
    }
    db.expire_all()
    rider = db.get(Rider, rider_id)
    persisted_offer = db.get(RiderOffer, offer.id)
    assert rider is not None and persisted_offer is not None
    assert rider.name == original_name
    assert rider.active_orders == 1
    assert persisted_offer.status == "PENDING"
    assert pending_offer_count(db) == 1


@pytest.mark.parametrize(
    ("is_available", "active_orders", "expected_error"),
    (
        (False, 1, RiderUnavailableError),
        (True, 3, RiderAtCapacityError),
    ),
)
def test_accept_requires_available_rider_capacity(
    dispatch_session: tuple[Session, Engine, int, int],
    is_available: bool,
    active_orders: int,
    expected_error: type[Exception],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    rider = db.get(Rider, rider_id)
    assert rider is not None
    rider.is_available = is_available
    rider.active_orders = active_orders
    rider.max_capacity = 3
    db.commit()
    offer = create_offer(db, order_id=order_id, rider_id=rider_id)

    with pytest.raises(expected_error):
        accept_rider_offer(
            db,
            offer_id=offer.id,
            current_user=get_primary_rider_user(db),
        )

    db.expire_all()
    rider = db.get(Rider, rider_id)
    assert rider is not None
    assert rider.active_orders == active_orders
    assert db.get(RiderOffer, offer.id).status == "PENDING"


def test_accept_rolls_back_every_write_when_history_insert_fails(
    dispatch_session: tuple[Session, Engine, int, int],
) -> None:
    db, _, order_id, rider_id = dispatch_session
    offer = create_offer(db, order_id=order_id, rider_id=rider_id)
    db.execute(
        text(
            "CREATE TRIGGER reject_order_history BEFORE INSERT "
            "ON order_status_history BEGIN "
            "SELECT RAISE(ABORT, 'synthetic history failure'); END"
        )
    )
    db.commit()

    with pytest.raises(OfferPersistenceError) as error:
        accept_rider_offer(
            db,
            offer_id=offer.id,
            current_user=get_primary_rider_user(db),
        )

    assert "synthetic history failure" not in str(error.value)
    db.expire_all()
    order = db.get(Order, order_id)
    rider = db.get(Rider, rider_id)
    persisted_offer = db.get(RiderOffer, offer.id)
    history_count = db.scalar(
        select(func.count()).select_from(OrderStatusHistory)
    )
    assert order is not None and rider is not None and persisted_offer is not None
    assert order.status is OrderStatus.READY_FOR_PICKUP
    assert order.rider_id is None
    assert rider.active_orders == 1
    assert persisted_offer.status == "PENDING"
    assert persisted_offer.responded_at is None
    assert history_count == 0


def test_accept_rolls_back_and_reraises_unexpected_exception(
    dispatch_session: tuple[Session, Engine, int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _, order_id, rider_id = dispatch_session
    offer = create_offer(db, order_id=order_id, rider_id=rider_id)
    rider = db.get(Rider, rider_id)
    assert rider is not None
    original_name = rider.name
    rider.name = "Pending change that must roll back"
    unexpected_error = RuntimeError("unexpected acceptance failure")

    def fail_transition(*_: object) -> None:
        raise unexpected_error

    monkeypatch.setattr(
        dispatch_service,
        "validate_order_transition",
        fail_transition,
    )

    with pytest.raises(RuntimeError) as error:
        accept_rider_offer(
            db,
            offer_id=offer.id,
            current_user=get_primary_rider_user(db),
        )

    assert error.value is unexpected_error
    db.expire_all()
    refreshed_rider = db.get(Rider, rider_id)
    persisted_offer = db.get(RiderOffer, offer.id)
    assert refreshed_rider is not None and persisted_offer is not None
    assert refreshed_rider.name == original_name
    assert refreshed_rider.active_orders == 1
    assert persisted_offer.status == "PENDING"
    assert db.get(Order, order_id).rider_id is None
