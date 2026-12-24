
"""Order status history persistence model."""

from datetime import datetime

from sqlalchemy import (
    DateTime,
    Enum as SQLAlchemyEnum,
    ForeignKey,
    Integer,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.models.enums import ActorType, OrderStatus


class OrderStatusHistory(Base):
    """Audit record for an order status transition."""

    __tablename__ = "order_status_history"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )

    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id"),
        nullable=False,
        index=True
    )

    old_status: Mapped[OrderStatus | None] = mapped_column(
        SQLAlchemyEnum(OrderStatus, name="order_status"),
        nullable=True
    )

    new_status: Mapped[OrderStatus] = mapped_column(
        SQLAlchemyEnum(OrderStatus, name="order_status"),
        nullable=False
    )

    actor_type: Mapped[ActorType] = mapped_column(
        SQLAlchemyEnum(ActorType, name="actor_type"),
        nullable=False
    )

    actor_id: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now()
    )
