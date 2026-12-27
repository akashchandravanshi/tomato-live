"""Rider offer creation operations."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.enums import ActorType, OrderStatus
from app.models.order import Order
from app.models.order_history import OrderStatusHistory
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.models.user import User
from app.modules.orders.state_machine import (
    InvalidOrderTransitionError,
    validate_order_transition,
)


class OrderNotFoundError(LookupError):
    """Raised when the requested order does not exist."""


class RiderNotFoundError(LookupError):
    """Raised when the requested rider does not exist."""


class OrderNotReadyForOfferError(ValueError):
    """Raised when the order is not ready to receive an offer."""


class OrderAlreadyAssignedError(ValueError):
    """Raised when the order already has a rider."""


class RiderUnavailableError(ValueError):
    """Raised when the rider is not accepting offers."""


class RiderAtCapacityError(ValueError):
    """Raised when the rider has no available delivery capacity."""


class InvalidOfferExpiryError(ValueError):
    """Raised when an offer expiry is naive or not in the future."""


class DuplicateRiderOfferError(ValueError):
    """Raised when an order/rider offer pair already exists."""


class OfferPersistenceError(RuntimeError):
    """Raised when the offer cannot be safely persisted."""


class RiderOfferNotFoundError(LookupError):
    """Raised when an offer is missing or is not owned by the rider."""


class OfferNotPendingError(ValueError):
    """Raised when the offer is no longer pending."""


class OfferExpiredError(ValueError):
    """Raised when the offer expiry time has passed."""


def create_rider_offer(
    db: Session,
    *,
    order_id: int,
    rider_id: int,
    expires_at: datetime,
) -> RiderOffer:
    """Create one pending offer without reserving rider capacity."""
    try:
        offer = create_rider_offer_in_transaction(
            db,
            order_id=order_id,
            rider_id=rider_id,
            expires_at=expires_at,
            now=datetime.now(timezone.utc),
        )
        db.commit()
        return offer
    except (
        InvalidOfferExpiryError,
        DuplicateRiderOfferError,
        OrderNotFoundError,
        OrderNotReadyForOfferError,
        OrderAlreadyAssignedError,
        RiderNotFoundError,
        RiderUnavailableError,
        RiderAtCapacityError,
    ):
        _rollback_safely(db)
        raise
    except IntegrityError:
        _rollback_safely(db)
        if _offer_pair_exists(db, order_id, rider_id):
            raise DuplicateRiderOfferError(
                "An offer already exists for this order and rider."
            ) from None
        raise OfferPersistenceError from None
    except SQLAlchemyError:
        _rollback_safely(db)
        raise OfferPersistenceError from None


def create_rider_offer_in_transaction(
    db: Session,
    *,
    order_id: int,
    rider_id: int,
    expires_at: datetime,
    now: datetime,
) -> RiderOffer:
    """Add and flush an offer inside a caller-owned transaction.

    This helper intentionally does not commit or roll back. The outbox worker
    needs to persist the offer and job scheduling state atomically.
    """
    if expires_at.tzinfo is None or expires_at.utcoffset() is None:
        raise InvalidOfferExpiryError("Offer expiry must be timezone-aware.")
    if expires_at <= now:
        raise InvalidOfferExpiryError("Offer expiry must be later than now.")
    if expires_at > now + timedelta(minutes=5):
        raise InvalidOfferExpiryError(
            "Offer expiry must be no more than 5 minutes in the future."
        )

    existing_offer = db.scalar(
        select(RiderOffer).where(
            RiderOffer.order_id == order_id,
            RiderOffer.rider_id == rider_id,
        )
    )
    if existing_offer is not None:
        raise DuplicateRiderOfferError(
            "An offer already exists for this order and rider."
        )

    order = db.scalar(
        select(Order).where(Order.id == order_id).with_for_update()
    )
    if order is None:
        raise OrderNotFoundError("Order not found.")
    if order.status is not OrderStatus.READY_FOR_PICKUP:
        raise OrderNotReadyForOfferError("Order is not ready for pickup.")
    if order.rider_id is not None:
        raise OrderAlreadyAssignedError("Order already has a rider.")

    rider = db.scalar(
        select(Rider).where(Rider.id == rider_id).with_for_update()
    )
    if rider is None:
        raise RiderNotFoundError("Rider not found.")
    if not rider.is_available:
        raise RiderUnavailableError("Rider is unavailable.")
    if rider.active_orders >= rider.max_capacity:
        raise RiderAtCapacityError("Rider is at capacity.")

    offer = RiderOffer(
        order_id=order_id,
        rider_id=rider_id,
        status="PENDING",
        created_at=now,
        expires_at=expires_at,
        responded_at=None,
    )
    db.add(offer)
    db.flush()
    return offer


def accept_rider_offer(
    db: Session,
    *,
    offer_id: int,
    current_user: User,
) -> RiderOffer:
    """Accept an offer for the rider mapped to the authenticated user."""
    now = datetime.now(timezone.utc)

    try:
        order_id = db.scalar(
            select(RiderOffer.order_id).where(RiderOffer.id == offer_id)
        )
        if order_id is None:
            raise RiderOfferNotFoundError("Offer not found.")

        order = db.scalar(
            select(Order)
            .where(Order.id == order_id)
            .with_for_update()
        )
        if order is None:
            raise OrderNotFoundError("Order not found.")

        offer = db.scalar(
            select(RiderOffer)
            .where(RiderOffer.id == offer_id)
            .with_for_update()
        )
        if offer is None:
            raise RiderOfferNotFoundError("Offer not found.")

        rider = db.scalar(
            select(Rider).where(Rider.user_id == current_user.id)
        )
        if rider is None:
            raise RiderNotFoundError("Rider account not found.")
        if offer.rider_id != rider.id:
            # Keep missing and other-rider offers indistinguishable to callers.
            raise RiderOfferNotFoundError("Offer not found.")
        if offer.status != "PENDING":
            raise OfferNotPendingError("Offer is no longer pending.")

        expires_at = offer.expires_at
        if expires_at.tzinfo is None or expires_at.utcoffset() is None:
            # SQLite drops timezone metadata; persisted offer timestamps are UTC.
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at.astimezone(timezone.utc) <= now:
            raise OfferExpiredError("Offer has expired.")

        if order.status is not OrderStatus.READY_FOR_PICKUP:
            raise OrderNotReadyForOfferError("Order is not ready for pickup.")
        if order.rider_id is not None:
            raise OrderAlreadyAssignedError("Order already has a rider.")

        validate_order_transition(
            order.status,
            OrderStatus.ASSIGNED,
            ActorType.SYSTEM,
        )

        reserved_rider_id = db.execute(
            update(Rider)
            .where(
                Rider.id == rider.id,
                Rider.is_available.is_(True),
                Rider.active_orders < Rider.max_capacity,
            )
            .values(active_orders=Rider.active_orders + 1)
            .returning(Rider.id)
        ).scalar_one_or_none()
        if reserved_rider_id is None:
            rider_state = db.execute(
                select(
                    Rider.is_available,
                    Rider.active_orders,
                    Rider.max_capacity,
                ).where(Rider.id == rider.id)
            ).one_or_none()
            if rider_state is None:
                raise RiderNotFoundError("Rider account not found.")
            if not rider_state.is_available:
                raise RiderUnavailableError("Rider is unavailable.")
            raise RiderAtCapacityError("Rider is at capacity.")

        assigned_order_id = db.execute(
            update(Order)
            .where(
                Order.id == order.id,
                Order.status == OrderStatus.READY_FOR_PICKUP,
                Order.rider_id.is_(None),
            )
            .values(
                rider_id=rider.id,
                status=OrderStatus.ASSIGNED,
                updated_at=now,
            )
            .returning(Order.id)
        ).scalar_one_or_none()
        if assigned_order_id is None:
            current_order = db.scalar(
                select(Order)
                .where(Order.id == order.id)
                .with_for_update()
            )
            if current_order is None:
                raise OrderNotFoundError("Order not found.")
            if current_order.rider_id is not None:
                raise OrderAlreadyAssignedError("Order already has a rider.")
            raise OrderNotReadyForOfferError("Order is not ready for pickup.")

        offer.status = "ACCEPTED"
        offer.responded_at = now
        db.execute(
            update(RiderOffer)
            .where(
                RiderOffer.order_id == order.id,
                RiderOffer.id != offer.id,
                RiderOffer.status == "PENDING",
            )
            .values(status="EXPIRED", responded_at=now)
        )
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=OrderStatus.READY_FOR_PICKUP,
                new_status=OrderStatus.ASSIGNED,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
            )
        )
        db.commit()
        return offer
    except (
        RiderOfferNotFoundError,
        RiderNotFoundError,
        OfferNotPendingError,
        OfferExpiredError,
        OrderNotFoundError,
        OrderNotReadyForOfferError,
        OrderAlreadyAssignedError,
        RiderUnavailableError,
        RiderAtCapacityError,
        InvalidOrderTransitionError,
    ):
        _rollback_safely(db)
        raise
    except SQLAlchemyError:
        _rollback_safely(db)
        raise OfferPersistenceError from None
    except Exception:
        _rollback_safely(db)
        raise


def list_pending_rider_offers(
    db: Session,
    *,
    rider_id: int,
) -> list[RiderOffer]:
    """Return pending offers for one already-authorized rider."""
    try:
        return list(
            db.scalars(
                select(RiderOffer)
                .where(
                    RiderOffer.rider_id == rider_id,
                    RiderOffer.status == "PENDING",
                )
                .order_by(RiderOffer.created_at.desc(), RiderOffer.id.desc())
            ).all()
        )
    except SQLAlchemyError:
        _rollback_safely(db)
        raise OfferPersistenceError from None


def _offer_pair_exists(db: Session, order_id: int, rider_id: int) -> bool:
    try:
        return (
            db.scalar(
                select(RiderOffer.id).where(
                    RiderOffer.order_id == order_id,
                    RiderOffer.rider_id == rider_id,
                )
            )
            is not None
        )
    except SQLAlchemyError:
        _rollback_safely(db)
        raise OfferPersistenceError from None


def _rollback_safely(db: Session) -> None:
    try:
        db.rollback()
    except SQLAlchemyError:
        # Keep driver and database diagnostics out of caller-visible errors.
        pass
