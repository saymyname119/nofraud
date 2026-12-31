"""
app/database.py — Async SQLAlchemy engine + session factory + DB init.
"""
from __future__ import annotations

import logging
from typing import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from app.audit.models import Base, install_audit_guards
from app.config import get_settings

logger = logging.getLogger(__name__)

_engine = None
_session_factory = None


def get_engine():
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            settings.database_url,
            echo=False,
            connect_args={"timeout": 15} if settings.database_url.startswith("sqlite") else {},
            pool_pre_ping=True,
        )
    return _engine


def get_session_factory():
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _session_factory


async def init_db() -> None:
    """Create all tables if they don't exist."""
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await install_audit_guards(conn)
    logger.info("Initialized %s ledger", engine.dialect.name)


async def close_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = _session_factory = None


async def begin_payment_write(session: AsyncSession) -> None:
    """Serialize the replay check and audit append with other payment writers."""
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        await session.execute(text("BEGIN IMMEDIATE"))
    elif dialect == "postgresql":
        await session.execute(text("LOCK TABLE audit_log IN SHARE ROW EXCLUSIVE MODE"))


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI async dependency yielding a database session."""
    factory = get_session_factory()
    async with factory() as session:
        session.info["payment_ledger"] = True
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
