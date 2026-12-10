"""Database wiring: one engine, one request-scoped session."""
from __future__ import annotations

from typing import Annotated, Iterator

from fastapi import Depends
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from .clock import utcnow  # noqa: F401  (re-exported for callers)
from .config import Settings

_engine = None
_session_factory = None


def configure(settings: Settings) -> None:
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        connect_args={"options": f"-c search_path={settings.schema},public"},
    )
    _session_factory = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)


def dispose() -> None:
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


def engine():
    if _engine is None:
        configure(Settings.from_env())
    return _engine


def get_db() -> Iterator[Session]:
    if _session_factory is None:
        configure(Settings.from_env())
    db = _session_factory()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def ping() -> int:
    with engine().connect() as conn:
        return int(conn.execute(text("select 1")).scalar_one())


DbSession = Annotated[Session, Depends(get_db)]
