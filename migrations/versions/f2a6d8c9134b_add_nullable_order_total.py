"""Add nullable order total without inventing prices."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f2a6d8c9134b"
down_revision: Union[str, None] = "e75c8d2a91bf"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("total", sa.Numeric(precision=12, scale=2), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("orders", "total")
