"""Durable idempotency records for verified payment webhook events."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class PaymentWebhookEvent(Base):
    """Minimal payment event metadata; never stores card/payment credentials."""

    __tablename__ = "payment_webhook_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('payment.succeeded', 'payment.failed')",
            name="ck_payment_webhook_events_event_type_valid",
        ),
        CheckConstraint(
            "payment_status IN ('SUCCEEDED', 'FAILED')",
            name="ck_payment_webhook_events_status_valid",
        ),
        UniqueConstraint("event_id", name="uq_payment_webhook_events_event_id"),
        Index("ix_payment_webhook_events_order_id", "order_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.id", name="fk_payment_webhook_events_order_id_orders"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    payment_status: Mapped[str] = mapped_column(String(20), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
