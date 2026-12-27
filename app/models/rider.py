
"""Rider persistence model."""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class Rider(Base):
    """Rider identity, availability, and delivery capacity."""

    __tablename__ = "riders"

    __table_args__ = (
        CheckConstraint(
            "active_orders >= 0",
            name="ck_riders_active_orders_nonnegative"
        ),
        CheckConstraint(
            "max_capacity > 0",
            name="ck_riders_max_capacity_positive"
        ),
        CheckConstraint(
            "active_orders <= max_capacity",
            name="ck_riders_capacity_not_exceeded"
        ),
        UniqueConstraint("user_id", name="uq_riders_user_id"),
    )

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )

    user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", name="fk_riders_user_id_users"),
        nullable=True,
    )

    name: Mapped[str] = mapped_column(
        String(150),
        nullable=False
    )

    phone: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        unique=True
    )

    is_available: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false()
    )

    active_orders: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0"
    )

    max_capacity: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=3,
        server_default="3"
    )
