"""SQLAlchemy 2.0 declarative base, engine management, and transactional sessions."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import DateTime, Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings


def utc_now() -> datetime:
    """Timezone-aware UTC timestamp helper."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


class TimestampMixin:
    """Standard created_at / updated_at columns for domain tables."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None
_configured_url: str | None = None


def build_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy Engine with appropriate SQLite pooling flags."""
    if database_url.startswith("sqlite"):
        is_memory = database_url in ("sqlite://", "sqlite:///:memory:") or ":memory:" in database_url
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if is_memory:
            kwargs["poolclass"] = StaticPool
        return create_engine(database_url, **kwargs)
    return create_engine(database_url, pool_pre_ping=True)


def configure_database(database_url: str | None = None) -> Engine:
    """Configure (or reconfigure) the active database engine and session factory."""
    global _engine, _session_factory, _configured_url
    target_url = database_url or get_settings().DATABASE_URL
    if _engine is not None and _configured_url == target_url:
        return _engine
    if _engine is not None:
        _engine.dispose()
    _engine = build_engine(target_url)
    _session_factory = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    _configured_url = target_url
    return _engine


def get_engine() -> Engine:
    """Return the active SQLAlchemy engine, initializing from settings if needed."""
    if _engine is None:
        return configure_database(get_settings().DATABASE_URL)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    """Return the active SQLAlchemy sessionmaker."""
    get_engine()
    assert _session_factory is not None
    return _session_factory


def init_db(database_url: str | None = None) -> Engine:
    """Ensure all ORM models are imported and tables exist."""
    # Import ORM modules so metadata is populated before create_all
    import app.models.bills  # noqa: F401
    import app.models.invoices  # noqa: F401
    import app.models.oauth_tokens  # noqa: F401
    import app.models.webhook_events  # noqa: F401

    engine = configure_database(database_url) if database_url else get_engine()
    Base.metadata.create_all(bind=engine)
    return engine


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Provide a transactional scope around a series of database operations."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
    finally:
        session.close()
