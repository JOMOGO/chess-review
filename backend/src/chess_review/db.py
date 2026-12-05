"""SQLAlchemy async engine and session factory for SQLite."""

import logging
import os

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from chess_review.config import settings

logger = logging.getLogger(__name__)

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


# ``PRAGMA optimize`` with 0x10000 (look at every table, not only the ones
# this connection queried) and 0x00002 (run ANALYZE where it helps). It
# analyses a table that has no statistics yet and re-analyses one whose size
# changed a lot since; otherwise it does nothing. Without statistics SQLite
# can pick a worse plan when a table has several usable indexes (round 4: two
# pages got slower after an index was added). Measured on a 5,000-game copy:
# 0.17 s for the first run, which analyses every table.
#
# That behaviour (the 0x10000 flag, analysing never-analysed tables) dates
# from SQLite 3.46. An older SQLite (the Python the build uses may bundle
# one) gets a plain ANALYZE instead: always correct, and about as cheap at
# this size.
_OPTIMIZE_SQL = "PRAGMA optimize=0x10002"
_ANALYZE_SQL = "ANALYZE"
_OPTIMIZE_MIN_SQLITE = (3, 46, 0)


def _sqlite_version(raw: str) -> tuple[int, ...]:
    return tuple(int(part) for part in raw.split(".")[:3] if part.isdigit())


async def optimize_database(target: AsyncEngine | None = None) -> None:
    """Refresh the query planner's statistics where they are missing or
    stale. Run after the migrations and after an import or analysis job;
    a failure is logged, never raised (statistics only affect speed)."""
    try:
        async with (target or engine).connect() as conn:
            raw = (await conn.exec_driver_sql("SELECT sqlite_version()")).scalar_one()
            new_enough = _sqlite_version(str(raw)) >= _OPTIMIZE_MIN_SQLITE
            await conn.exec_driver_sql(_OPTIMIZE_SQL if new_enough else _ANALYZE_SQL)
            await conn.commit()
    except Exception:
        logger.exception("PRAGMA optimize failed")


async def get_session() -> AsyncSession:  # type: ignore[misc]
    async with async_session() as session:
        yield session  # type: ignore[misc]
