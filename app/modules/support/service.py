"""Customer-scoped support context and deterministic fallback behavior."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.enums import OrderStatus
from app.models.order import Order
from app.models.payment_webhook_event import PaymentWebhookEvent
from app.models.user import User
from app.modules.support import provider
from app.schemas.support import SupportAskRequest, SupportAskResponse


class SupportOrderNotFoundError(LookupError):
    """Raised when an order is missing or not owned by the current customer."""


class SupportPersistenceError(RuntimeError):
    """Raised when safe support context cannot be loaded from the database."""


_ORDER_PROGRESS = {
    OrderStatus.PLACED: "placed and awaiting restaurant confirmation",
    OrderStatus.CONFIRMED: "confirmed by the restaurant",
    OrderStatus.PREPARING: "being prepared by the restaurant",
    OrderStatus.READY_FOR_PICKUP: "ready for rider pickup",
    OrderStatus.ASSIGNED: "assigned to a rider",
    OrderStatus.PICKED_UP: "picked up and in delivery progress",
    OrderStatus.DELIVERED: "marked delivered",
    OrderStatus.CANCELLED: "cancelled",
}


def ask_customer_support(
    db: Session,
    *,
    customer: User,
    request: SupportAskRequest,
) -> SupportAskResponse:
    """Answer using only owner-scoped order/payment data and a safe fallback."""
    context: dict[str, Any] | None = None
    if request.order_id is not None:
        try:
            order = db.scalar(
                select(Order).where(
                    Order.id == request.order_id,
                    Order.customer_id == customer.id,
                )
            )
            if order is None:
                raise SupportOrderNotFoundError

            latest_payment = db.scalar(
                select(PaymentWebhookEvent)
                .where(PaymentWebhookEvent.order_id == order.id)
                .order_by(
                    PaymentWebhookEvent.received_at.desc(),
                    PaymentWebhookEvent.id.desc(),
                )
                .limit(1)
            )
            context = {
                "order_id": order.id,
                "order_status": order.status.value,
                "rider_assigned": order.rider_id is not None,
                "latest_recorded_payment_status": (
                    latest_payment.payment_status if latest_payment else None
                ),
            }
        except SupportOrderNotFoundError:
            _rollback_safely(db)
            raise
        except SQLAlchemyError:
            _rollback_safely(db)
            raise SupportPersistenceError from None

    try:
        answer = provider.generate_answer(
            question=request.question,
            verified_order_context=context,
        )
    except provider.SupportProviderUnavailable:
        answer = deterministic_fallback(context)
        ai_generated = False
    else:
        ai_generated = True

    return SupportAskResponse(
        answer=answer,
        order_id=request.order_id,
        order_context_used=context is not None,
        ai_generated=ai_generated,
        result="answered" if ai_generated else "fallback",
    )


def deterministic_fallback(context: dict[str, Any] | None) -> str:
    """Return a concise answer containing only verified or documented facts."""
    if context is None:
        return (
            "I can help with order status, delivery progress, and payment events. "
            "Include an order ID for verified order-specific information. "
            "Live rider location and ETA are not available through this support response."
        )

    status = OrderStatus(context["order_status"])
    answer = f"Order {context['order_id']} is { _ORDER_PROGRESS[status] }."
    payment_status = context["latest_recorded_payment_status"]
    if payment_status is None:
        answer += " No payment event is recorded for this order."
    else:
        answer += f" The latest recorded payment event is {payment_status.lower()}."
    if status in {OrderStatus.ASSIGNED, OrderStatus.PICKED_UP}:
        answer += " A live rider location and ETA are not available in this support view."
    elif not context["rider_assigned"] and status not in {
        OrderStatus.CANCELLED,
        OrderStatus.DELIVERED,
    }:
        answer += " No rider assignment is currently recorded."
    return answer


def _rollback_safely(db: Session) -> None:
    try:
        db.rollback()
    except SQLAlchemyError:
        pass
