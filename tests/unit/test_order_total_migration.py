"""Structural checks for the nullable order-total migration."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from app.models.order import Order


MIGRATION_PATH = (
    Path(__file__).parents[2]
    / "migrations"
    / "versions"
    / "f2a6d8c9134b_add_nullable_order_total.py"
)
SPEC = spec_from_file_location("order_total_migration", MIGRATION_PATH)
assert SPEC is not None and SPEC.loader is not None
MIGRATION = module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


def test_order_total_is_nullable_numeric_in_model_metadata() -> None:
    column = Order.__table__.c.total

    assert column.nullable is True
    assert column.type.precision == 12
    assert column.type.scale == 2


def test_order_total_migration_revision_follows_payment_event_migration() -> None:
    assert MIGRATION.revision == "f2a6d8c9134b"
    assert MIGRATION.down_revision == "e75c8d2a91bf"
