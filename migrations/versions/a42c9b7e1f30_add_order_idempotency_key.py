"""add customer-scoped order idempotency key

Revision ID: a42c9b7e1f30
Revises: 96906a60b3fd
Create Date: 2026-12-26

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a42c9b7e1f30"
down_revision: Union[str, Sequence[str], None] = "96906a60b3fd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add nullable idempotency storage without changing existing orders."""
    op.add_column(
        "orders",
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
    )
    op.create_unique_constraint(
        "uq_orders_customer_idempotency_key",
        "orders",
        ["customer_id", "idempotency_key"],
    )


def downgrade() -> None:
    """Remove the customer-scoped idempotency constraint and column."""
    op.drop_constraint(
        "uq_orders_customer_idempotency_key",
        "orders",
        type_="unique",
    )
    op.drop_column("orders", "idempotency_key")
