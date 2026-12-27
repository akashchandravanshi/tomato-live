"""Persistence model for rider delivery offers."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class RiderOffer(Base):
    """A dispatch offer linking one rider to one order."""

    __tablename__ = "rider_offers"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'ACCEPTED', 'DECLINED', 'EXPIRED')",
            name="ck_rider_offers_status_valid",
        ),
        UniqueConstraint(
            "order_id",
            "rider_id",
            name="uq_rider_offers_order_id_rider_id",
        ),
        Index(
            "ix_rider_offers_rider_status_expires_at",
            "rider_id",
            "status",
            "expires_at",
        ),
        Index(
            "ix_rider_offers_order_status",
            "order_id",
            "status",
        ),
        Index(
            "uq_rider_offers_one_pending_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
            sqlite_where=text("status = 'PENDING'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.id", name="fk_rider_offers_order_id_orders"),
        nullable=False,
    )
    rider_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("riders.id", name="fk_rider_offers_rider_id_riders"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    responded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
