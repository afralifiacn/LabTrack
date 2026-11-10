from datetime import datetime, timezone
from typing import Generator
from fastapi import Request
from sqlalchemy import DateTime, create_engine, event
from sqlalchemy.engine import Dialect, Engine
from sqlalchemy.types import TypeDecorator
from sqlalchemy.orm import DeclarativeBase, sessionmaker, Session


def create_database_engine(database_url: str, *, echo: bool = False) -> Engine:
    """Create an SQLAlchemy engine for an explicitly selected database URL."""
    engine = create_engine(
        database_url,
        connect_args={"check_same_thread": False},
        echo=echo,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def configure_sqlite_connection(dbapi_connection, connection_record):
        """Ensure SQLite enforces foreign-key constraints on each connection."""
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def create_session_factory(engine: Engine):
    return sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
        future=True,
    )


class UTCDateTime(TypeDecorator[datetime]):
    """Store datetimes as UTC and return timezone-aware UTC values."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(
        self,
        value: datetime | None,
        dialect: Dialect,
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("UTCDateTime requires a timezone-aware datetime")

        value = value.astimezone(timezone.utc)
        if dialect.name == "sqlite":
            return value.replace(tzinfo=None)
        return value

    def process_result_value(
        self,
        value: datetime | None,
        dialect: Dialect,
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


# Declarative base class for SQLAlchemy 2.0 ORM models
class Base(DeclarativeBase):
    pass


def get_db(request: Request) -> Generator[Session, None, None]:
    """
    FastAPI dependency yielding a session bound to the current app's engine.
    Ensures sessions are cleanly closed when requests finish.
    """
    db = request.app.state.session_factory()
    try:
        yield db
    finally:
        db.close()

