import uuid
from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import Settings, get_settings
from app.core.uuidv7 import uuid7


class Base(DeclarativeBase):
    """SQLAlchemy 2.x declarative base for all Esisama ORM models."""


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def create_db_engine(settings: Settings | None = None) -> AsyncEngine:
    cfg = settings or get_settings()
    return create_async_engine(
        cfg.database_url,
        pool_size=cfg.database_pool_size,
        max_overflow=cfg.database_max_overflow,
        pool_pre_ping=True,
    )


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_db_engine()
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


def reset_db_engine() -> None:
    """Reset cached engine/sessionmaker (used in test harnesses)."""
    global _engine, _session_factory
    _engine = None
    _session_factory = None


async def set_tenant_rls(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Bind PostgreSQL session-local RLS tenant context for the active transaction."""
    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"),
        {"tid": str(tenant_id)},
    )


async def clear_tenant_rls(session: AsyncSession) -> None:
    """Clear PostgreSQL session-local RLS tenant context."""
    await session.execute(text("SELECT set_config('app.current_tenant_id', '', true)"))


async def bootstrap_tenant_record(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID | None = None,
    slug: str,
    name: str,
    country_code: str = "GH",
    currency_code: str = "GHS",
    tin: str | None = None,
    business_type: str | None = None,
    contact_email: str | None = None,
    contact_phone: str | None = None,
) -> uuid.UUID:
    """
    Create a tenant record through the restricted SECURITY DEFINER database helper
    and immediately bind app.current_tenant_id in the active transaction.
    """
    tid = tenant_id or uuid7()
    await session.execute(
        text(
            "SELECT bootstrap_tenant_record("
            ":tenant_id, :slug, :name, :country_code, :currency_code, "
            ":tin, :business_type, :contact_email, :contact_phone"
            ")"
        ),
        {
            "tenant_id": tid,
            "slug": slug,
            "name": name,
            "country_code": country_code,
            "currency_code": currency_code,
            "tin": tin,
            "business_type": business_type,
            "contact_email": contact_email,
            "contact_phone": contact_phone,
        },
    )
    return tid


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """Provide an async SQLAlchemy session with explicit commit/rollback boundaries."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            if session.in_transaction():
                await session.commit()
        except Exception:
            if session.in_transaction():
                await session.rollback()
            raise
