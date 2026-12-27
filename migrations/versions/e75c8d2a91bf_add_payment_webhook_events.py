"""Add durable payment webhook event idempotency records.

Revision ID: e75c8d2a91bf
Revises: d94e5b7a1c30
Create Date: 2026-12-26
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e75c8d2a91bf"
down_revision: Union[str, Sequence[str], None] = "d94e5b7a1c30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "payment_webhook_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("payment_status", sa.String(length=20), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "event_type IN ('payment.succeeded', 'payment.failed')",
            name="ck_payment_webhook_events_event_type_valid",
        ),
        sa.CheckConstraint(
            "payment_status IN ('SUCCEEDED', 'FAILED')",
            name="ck_payment_webhook_events_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_payment_webhook_events_order_id_orders",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", name="uq_payment_webhook_events_event_id"),
    )
    op.create_index(
        "ix_payment_webhook_events_order_id",
        "payment_webhook_events",
        ["order_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_payment_webhook_events_order_id",
        table_name="payment_webhook_events",
    )
    op.drop_table("payment_webhook_events")
