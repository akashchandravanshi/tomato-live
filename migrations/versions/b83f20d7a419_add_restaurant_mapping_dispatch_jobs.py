"""Add restaurant ownership and durable dispatch jobs.

Revision ID: b83f20d7a419
Revises: f2a6d8c9134b
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b83f20d7a419"
down_revision: Union[str, Sequence[str], None] = "f2a6d8c9134b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("restaurants", sa.Column("user_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_restaurants_user_id_users",
        "restaurants",
        "users",
        ["user_id"],
        ["id"],
    )
    op.create_unique_constraint(
        "uq_restaurants_user_id",
        "restaurants",
        ["user_id"],
    )

    op.create_table(
        "dispatch_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="PENDING",
            nullable=False,
        ),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "retry_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'WAITING', 'COMPLETED', 'EXHAUSTED')",
            name="ck_dispatch_jobs_status_valid",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND retry_count >= 0",
            name="ck_dispatch_jobs_counts_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_dispatch_jobs_order_id_orders",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", name="uq_dispatch_jobs_order_id"),
    )
    op.create_index(
        "ix_dispatch_jobs_status_next_attempt",
        "dispatch_jobs",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.execute(
        sa.text(
            "INSERT INTO dispatch_jobs (order_id, status) "
            "SELECT id, 'PENDING' FROM orders "
            "WHERE status = 'READY_FOR_PICKUP' AND rider_id IS NULL "
            "ON CONFLICT (order_id) DO NOTHING"
        )
    )

    # Older manual/test dispatch may have left multiple pending offers. Keep the
    # newest one and expire the rest before enforcing one pending offer/order.
    op.execute(
        sa.text(
            "WITH ranked AS ("
            " SELECT id, row_number() OVER ("
            "  PARTITION BY order_id ORDER BY created_at DESC, id DESC"
            " ) AS position FROM rider_offers WHERE status = 'PENDING'"
            ") UPDATE rider_offers AS offer SET status = 'EXPIRED',"
            " responded_at = COALESCE(offer.responded_at, now())"
            " FROM ranked WHERE offer.id = ranked.id AND ranked.position > 1"
        )
    )
    op.create_index(
        "uq_rider_offers_one_pending_per_order",
        "rider_offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_rider_offers_one_pending_per_order",
        table_name="rider_offers",
    )
    op.drop_index("ix_dispatch_jobs_status_next_attempt", table_name="dispatch_jobs")
    op.drop_table("dispatch_jobs")
    op.drop_constraint("uq_restaurants_user_id", "restaurants", type_="unique")
    op.drop_constraint(
        "fk_restaurants_user_id_users",
        "restaurants",
        type_="foreignkey",
    )
    op.drop_column("restaurants", "user_id")
