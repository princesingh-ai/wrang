from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings
from app.models.base import Base
from app.obs.timing import begin_db_query, end_db_query

_engine: AsyncEngine | None = None
_maker: async_sessionmaker[AsyncSession] | None = None


def make_engine(url: str) -> AsyncEngine:
    engine = create_async_engine(
        url, future=True, pool_pre_ping=url.startswith("postgresql")
    )

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _before_cursor(*_args: object) -> None:
        begin_db_query()

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def _after_cursor(*_args: object) -> None:
        end_db_query()

    return engine


def get_engine(url: str | None = None) -> AsyncEngine:
    global _engine, _maker
    if _engine is None or url is not None:
        target = url or get_settings().database_url
        _engine = make_engine(target)
        _maker = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)
    return _engine


def get_sessionmaker(url: str | None = None) -> async_sessionmaker[AsyncSession]:
    get_engine(url)
    assert _maker is not None
    return _maker


async def reset_db() -> None:
    global _engine, _maker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _maker = None


async def init_models(url: str | None = None) -> None:
    engine = get_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@asynccontextmanager
async def session_scope(url: str | None = None) -> AsyncIterator[AsyncSession]:
    maker = get_sessionmaker(url)
    async with maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
