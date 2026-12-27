"""Add durable failure tracking to dispatch jobs.

Revision ID: c71d9f2a840e
Revises: b83f20d7a419
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c71d9f2a840e"
down_revision: Union[str, Sequence[str], None] = "b83f20d7a419"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "dispatch_jobs",
        sa.Column(
            "failure_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "dispatch_jobs",
        sa.Column("failure_reason", sa.String(length=64), nullable=True),
    )
    op.drop_constraint(
        "ck_dispatch_jobs_counts_nonnegative", "dispatch_jobs", type_="check"
    )
    op.create_check_constraint(
        "ck_dispatch_jobs_counts_nonnegative",
        "dispatch_jobs",
        "attempt_count >= 0 AND retry_count >= 0 AND failure_count >= 0",
    )
    op.drop_constraint(
        "ck_dispatch_jobs_status_valid", "dispatch_jobs", type_="check"
    )
    op.create_check_constraint(
        "ck_dispatch_jobs_status_valid",
        "dispatch_jobs",
        "status IN ('PENDING', 'WAITING', 'COMPLETED', 'EXHAUSTED', 'FAILED')",
    )


def downgrade() -> None:
    # Preserve terminal meaning when removing the newer FAILED state.
    op.execute(
        sa.text("UPDATE dispatch_jobs SET status = 'EXHAUSTED' WHERE status = 'FAILED'")
    )
    op.drop_constraint(
        "ck_dispatch_jobs_status_valid", "dispatch_jobs", type_="check"
    )
    op.create_check_constraint(
        "ck_dispatch_jobs_status_valid",
        "dispatch_jobs",
        "status IN ('PENDING', 'WAITING', 'COMPLETED', 'EXHAUSTED')",
    )
    op.drop_constraint(
        "ck_dispatch_jobs_counts_nonnegative", "dispatch_jobs", type_="check"
    )
    op.create_check_constraint(
        "ck_dispatch_jobs_counts_nonnegative",
        "dispatch_jobs",
        "attempt_count >= 0 AND retry_count >= 0",
    )
    op.drop_column("dispatch_jobs", "failure_reason")
    op.drop_column("dispatch_jobs", "failure_count")
