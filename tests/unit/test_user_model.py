"""Metadata tests for the SQLAlchemy User model."""

from sqlalchemy import Boolean, DateTime, Integer, String

from app.database.base import Base
from app.models.user import User


def test_user_uses_shared_declarative_base() -> None:
    assert issubclass(User, Base)
    assert Base.metadata.tables["users"] is User.__table__


def test_id_is_integer_primary_key() -> None:
    column = User.__table__.c.id

    assert isinstance(column.type, Integer)
    assert column.primary_key
    assert not column.nullable


def test_email_is_required_unique_and_indexed() -> None:
    column = User.__table__.c.email

    assert isinstance(column.type, String)
    assert column.type.length == 320
    assert not column.nullable
    assert column.unique
    assert any(
        index.unique and tuple(col.name for col in index.columns) == ("email",)
        for index in User.__table__.indexes
    )


def test_password_hash_and_role_are_required_strings() -> None:
    password_hash = User.__table__.c.password_hash
    role = User.__table__.c.role

    assert isinstance(password_hash.type, String)
    assert password_hash.type.length == 255
    assert not password_hash.nullable
    assert isinstance(role.type, String)
    assert role.type.length == 50
    assert not role.nullable


def test_is_active_defaults_to_true_in_python_and_database() -> None:
    column = User.__table__.c.is_active

    assert isinstance(column.type, Boolean)
    assert not column.nullable
    assert column.default is not None
    assert column.default.arg is True
    assert column.server_default is not None


def test_created_at_is_timezone_aware_and_database_generated() -> None:
    column = User.__table__.c.created_at

    assert isinstance(column.type, DateTime)
    assert column.type.timezone is True
    assert not column.nullable
    assert column.server_default is not None
