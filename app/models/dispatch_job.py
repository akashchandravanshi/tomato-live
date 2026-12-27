"""Durable PostgreSQL outbox records for asynchronous order dispatch."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class DispatchJob(Base):
    """One durable dispatch workflow per order, advanced by a worker."""

    __tablename__ = "dispatch_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'WAITING', 'COMPLETED', 'EXHAUSTED', 'FAILED')",
            name="ck_dispatch_jobs_status_valid",
        ),
        CheckConstraint(
            "attempt_count >= 0 AND retry_count >= 0 AND failure_count >= 0",
            name="ck_dispatch_jobs_counts_nonnegative",
        ),
        UniqueConstraint("order_id", name="uq_dispatch_jobs_order_id"),
        Index("ix_dispatch_jobs_status_next_attempt", "status", "next_attempt_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("orders.id", name="fk_dispatch_jobs_order_id_orders"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="PENDING",
        server_default="PENDING",
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    retry_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    failure_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    failure_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
