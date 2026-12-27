"""Unit tests for application SQLAlchemy session management."""

from collections.abc import Generator

import pytest
from sqlalchemy.orm import Session

from app.database.engine import engine
from app.database import session as session_module


def test_session_factory_is_bound_to_application_engine() -> None:
    assert session_module.SessionLocal.kw["bind"] is engine
    assert session_module.SessionLocal.kw["autocommit"] is False
    assert session_module.SessionLocal.kw["autoflush"] is False
    assert session_module.SessionLocal.kw["expire_on_commit"] is False


def test_session_factory_creates_independent_sessions() -> None:
    first = session_module.SessionLocal()
    second = session_module.SessionLocal()
    try:
        assert isinstance(first, Session)
        assert isinstance(second, Session)
        assert first is not second
        assert engine.pool.checkedout() == 0
    finally:
        first.close()
        second.close()


class TrackingSession:
    """Minimal session double for verifying dependency cleanup."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> "TrackingSession":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def install_tracking_session(
    monkeypatch: pytest.MonkeyPatch,
) -> TrackingSession:
    tracked = TrackingSession()
    monkeypatch.setattr(session_module, "SessionLocal", lambda: tracked)
    return tracked


def test_get_db_closes_session_after_normal_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracked = install_tracking_session(monkeypatch)
    dependency: Generator[Session, None, None] = session_module.get_db()

    assert next(dependency) is tracked
    with pytest.raises(StopIteration):
        next(dependency)

    assert tracked.closed


def test_get_db_closes_session_when_consumer_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracked = install_tracking_session(monkeypatch)
    dependency: Generator[Session, None, None] = session_module.get_db()
    next(dependency)

    with pytest.raises(RuntimeError, match="request failed"):
        dependency.throw(RuntimeError("request failed"))

    assert tracked.closed
