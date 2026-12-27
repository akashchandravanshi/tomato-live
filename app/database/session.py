"""Request-scoped SQLAlchemy session management."""

from collections.abc import Generator

from sqlalchemy.orm import Session, sessionmaker

from app.database.engine import engine


SessionLocal = sessionmaker(
    bind=engine,
    class_=Session,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Yield a session for one request and always close it afterward."""
    with SessionLocal() as session:
        yield session
