"""SQLAlchemy async engine and session factory for SQLite."""

import os

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from chess_review.config import settings

def _pool_args(url: str) -> dict[str, int]:
    """Connection pool size for a file database (an in-memory one has a
    single shared connection and takes no size).

    The analysis holds no connection while the engine works (see
    ``_analyze_single_game``), only while it reads or writes, so the
    default 5 + 10 is normally plenty. The overflow is still sized for the
    worst case: every Stockfish worker (at most one per core, the bound on
    the Settings page) writing at once, plus the import, the progress
    writes and a handful of API requests.
    """
    if ":memory:" in url or "mode=memory" in url:
        return {}
    return {"pool_size": 5, "max_overflow": (os.cpu_count() or 4) + 10}


_url = settings.get_database_url()
engine = create_async_engine(
    _url,
    echo=False,
    connect_args={"check_same_thread": False},
    **_pool_args(_url),
)


@event.listens_for(engine.sync_engine, "connect")
def _set_sqlite_pragma(dbapi_conn, connection_record):  # type: ignore[no-untyped-def]
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_session() -> AsyncSession:  # type: ignore[misc]
    async with async_session() as session:
        yield session  # type: ignore[misc]
