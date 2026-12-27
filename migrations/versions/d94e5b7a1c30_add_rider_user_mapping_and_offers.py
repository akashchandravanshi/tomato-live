"""add rider user mapping and rider offers

Revision ID: d94e5b7a1c30
Revises: a42c9b7e1f30
Create Date: 2026-12-26

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d94e5b7a1c30"
down_revision: Union[str, Sequence[str], None] = "a42c9b7e1f30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add nullable rider accounts and durable rider offer records."""
    op.add_column(
        "riders",
        sa.Column("user_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_riders_user_id_users",
        "riders",
        "users",
        ["user_id"],
        ["id"],
    )
    op.create_unique_constraint(
        "uq_riders_user_id",
        "riders",
        ["user_id"],
    )

    op.create_table(
        "rider_offers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("rider_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'ACCEPTED', 'DECLINED', 'EXPIRED')",
            name="ck_rider_offers_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_rider_offers_order_id_orders",
        ),
        sa.ForeignKeyConstraint(
            ["rider_id"],
            ["riders.id"],
            name="fk_rider_offers_rider_id_riders",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "order_id",
            "rider_id",
            name="uq_rider_offers_order_id_rider_id",
        ),
    )
    op.create_index(
        "ix_rider_offers_rider_status_expires_at",
        "rider_offers",
        ["rider_id", "status", "expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_rider_offers_order_status",
        "rider_offers",
        ["order_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    """Drop rider offers and the optional user mapping."""
    op.drop_index(
        "ix_rider_offers_order_status",
        table_name="rider_offers",
    )
    op.drop_index(
        "ix_rider_offers_rider_status_expires_at",
        table_name="rider_offers",
    )
    op.drop_table("rider_offers")

    op.drop_constraint("uq_riders_user_id", "riders", type_="unique")
    op.drop_constraint(
        "fk_riders_user_id_users",
        "riders",
        type_="foreignkey",
    )
    op.drop_column("riders", "user_id")
