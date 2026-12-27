"""Offline structural tests for the initial PostgreSQL migration."""

import importlib.util
from io import StringIO
from pathlib import Path
from typing import Callable

from alembic.migration import MigrationContext
from alembic.operations import Operations


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "versions"
    / "96906a60b3fd_create_initial_schema.py"
)
SPEC = importlib.util.spec_from_file_location("initial_schema_migration", MIGRATION_PATH)
assert SPEC is not None and SPEC.loader is not None
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


def render_offline(function: Callable[[], None]) -> str:
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={"as_sql": True, "output_buffer": output},
    )
    with Operations.context(context):
        function()
    return output.getvalue()


def test_upgrade_creates_each_enum_once_before_tables_and_reuses_them() -> None:
    sql = render_offline(MIGRATION.upgrade)

    assert sql.count("CREATE TYPE order_status AS ENUM") == 1
    assert sql.count("CREATE TYPE actor_type AS ENUM") == 1
    first_table = sql.index("CREATE TABLE restaurants")
    assert sql.index("CREATE TYPE order_status AS ENUM") < first_table
    assert sql.index("CREATE TYPE actor_type AS ENUM") < first_table
    assert "status order_status NOT NULL" in sql
    assert "old_status order_status" in sql
    assert "new_status order_status NOT NULL" in sql
    assert "actor_type actor_type NOT NULL" in sql
    assert "ck_restaurants_latitude_range" in sql
    assert "ck_restaurants_longitude_range" in sql
    assert "ck_riders_capacity_not_exceeded" in sql


def test_downgrade_drops_tables_before_enum_types() -> None:
    sql = render_offline(MIGRATION.downgrade)

    last_table_drop = max(
        sql.rindex("DROP TABLE order_status_history"),
        sql.rindex("DROP TABLE orders"),
        sql.rindex("DROP TABLE users"),
        sql.rindex("DROP TABLE riders"),
        sql.rindex("DROP TABLE restaurants"),
    )
    assert last_table_drop < sql.index("DROP TYPE actor_type")
    assert sql.index("DROP TYPE actor_type") < sql.index("DROP TYPE order_status")
