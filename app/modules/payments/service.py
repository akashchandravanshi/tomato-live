"""Atomic, idempotent processing of verified payment events."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.enums import OrderStatus
from app.models.order import Order
from app.models.payment_webhook_event import PaymentWebhookEvent
from app.schemas.payments import PaymentWebhookRequest


class PaymentOrderNotFoundError(LookupError):
    """Raised when a payment event references no order."""


class PaymentOrderStateConflictError(ValueError):
    """Raised when payment processing is invalid for the current order state."""


class PaymentEventConflictError(ValueError):
    """Raised when an event ID is reused with a different signed payload."""


class PaymentPersistenceError(RuntimeError):
    """Raised when a payment event cannot be safely persisted."""


def process_payment_webhook(
    db: Session,
    *,
    payload: PaymentWebhookRequest,
    payload_sha256: str,
) -> bool:
    """Process an event once; return False for an identical duplicate delivery.

    Successful and failed payment events are recorded only while the order is
    PLACED. Payment processing does not change order status or create order
    history; restaurant acceptance remains a separate workflow action.
    """
    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == payload.data.order_id)
            .with_for_update()
        )
        if order is None:
            raise PaymentOrderNotFoundError

        existing_event = db.scalar(
            select(PaymentWebhookEvent).where(
                PaymentWebhookEvent.event_id == payload.id
            )
        )
        if existing_event is not None:
            _ensure_same_event(existing_event, payload_sha256)
            _rollback_safely(db)
            return False

        if order.status is not OrderStatus.PLACED:
            raise PaymentOrderStateConflictError

        db.add(
            PaymentWebhookEvent(
                event_id=payload.id,
                order_id=payload.data.order_id,
                event_type=payload.type,
                payment_status=(
                    "SUCCEEDED" if payload.type == "payment.succeeded" else "FAILED"
                ),
                payload_sha256=payload_sha256,
            )
        )
        db.flush()

        db.commit()
        return True
    except (
        PaymentOrderNotFoundError,
        PaymentOrderStateConflictError,
        PaymentEventConflictError,
    ):
        _rollback_safely(db)
        raise
    except IntegrityError:
        _rollback_safely(db)
        return _resolve_duplicate_after_race(db, payload.id, payload_sha256)
    except SQLAlchemyError:
        _rollback_safely(db)
        raise PaymentPersistenceError from None
    except Exception:
        _rollback_safely(db)
        raise


def _resolve_duplicate_after_race(
    db: Session,
    event_id: str,
    payload_sha256: str,
) -> bool:
    try:
        existing_event = db.scalar(
            select(PaymentWebhookEvent).where(
                PaymentWebhookEvent.event_id == event_id
            )
        )
    except SQLAlchemyError:
        _rollback_safely(db)
        raise PaymentPersistenceError from None
    if existing_event is None:
        _rollback_safely(db)
        raise PaymentPersistenceError from None
    try:
        _ensure_same_event(existing_event, payload_sha256)
    except PaymentEventConflictError:
        _rollback_safely(db)
        raise
    _rollback_safely(db)
    return False


def _ensure_same_event(
    existing_event: PaymentWebhookEvent,
    payload_sha256: str,
) -> None:
    if existing_event.payload_sha256 != payload_sha256:
        raise PaymentEventConflictError


def _rollback_safely(db: Session) -> None:
    try:
        db.rollback()
    except SQLAlchemyError:
        pass
