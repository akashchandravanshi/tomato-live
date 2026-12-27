"""Synchronous SQLAlchemy application engine."""

from sqlalchemy import create_engine

from app.core.config import get_database_url


engine = create_engine(
    get_database_url(),
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=2,
    pool_timeout=30,
)
