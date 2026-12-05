"""The backup copy of the database file before migrations (db_backup.py)."""

import os
import sqlite3
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from chess_review import db_backup
from chess_review.db import Base

VERSIONS = [1, 2, 3, 7, 8, 9]
DAY = date(2026, 12, 5)


@pytest.fixture
async def file_db(tmp_path: Path) -> AsyncIterator[tuple[Path, AsyncEngine]]:
    path = tmp_path / "chess_review.db"
    eng = create_async_engine("sqlite+aiosqlite:///" + path.as_posix())
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield path, eng
    await eng.dispose()


def _add_player(path: Path, name: str = "someone", con: sqlite3.Connection | None = None) -> None:
    own = con is None
    con = con or sqlite3.connect(path)
    con.execute(
        "INSERT INTO players (id, provider, username, username_lower, created_at, "
        "total_games_imported) VALUES (?, 'chesscom', ?, ?, '2026-01-01 00:00:00', 0)",
        (os.urandom(16).hex(), name, name),
    )
    con.commit()
    if own:
        con.close()


def _players(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return int(con.execute("SELECT count(*) FROM players").fetchone()[0])
    finally:
        con.close()


def test_only_a_file_database_has_a_file() -> None:
    assert db_backup.sqlite_file("sqlite+aiosqlite:///:memory:") is None
    assert db_backup.sqlite_file("sqlite+aiosqlite://") is None
    assert db_backup.sqlite_file("sqlite+aiosqlite:///C:/data/x.db") == Path("C:/data/x.db")


async def test_backup_before_pending_steps_includes_the_wal(
    file_db: tuple[Path, AsyncEngine],
) -> None:
    path, eng = file_db
    # Rows still in the WAL file (a connection stays open, no checkpoint).
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    _add_player(path, "a", con)
    _add_player(path, "b", con)
    try:
        copy = await db_backup.backup_before_migrations(eng, 6, VERSIONS, today=DAY)
    finally:
        con.close()
    assert copy == path.with_name("chess_review.backup-v6-to-v9-20261205.db")
    assert copy.is_file()
    assert _players(copy) == 2
    assert not list(path.parent.glob("*.tmp"))


async def test_no_backup_when_nothing_is_pending_or_there_is_no_data(
    file_db: tuple[Path, AsyncEngine],
) -> None:
    path, eng = file_db
    # Fresh install: tables but no data.
    assert await db_backup.backup_before_migrations(eng, 0, VERSIONS, today=DAY) is None
    _add_player(path)
    # Already at the latest version.
    assert await db_backup.backup_before_migrations(eng, 9, VERSIONS, today=DAY) is None
    assert db_backup.list_backups(path) == []


async def test_no_backup_for_an_in_memory_database() -> None:
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        assert await db_backup.backup_before_migrations(eng, 0, VERSIONS, today=DAY) is None
    finally:
        await eng.dispose()


async def test_same_day_retry_replaces_the_copy_and_only_three_are_kept(
    file_db: tuple[Path, AsyncEngine],
) -> None:
    path, eng = file_db
    _add_player(path)
    unrelated = [
        path.with_name("chess_review.db-wal.bak"),
        path.with_name("other.backup-v1-to-v2-20260101.db"),
        path.with_name("notes.txt"),
    ]
    for f in unrelated:
        f.write_text("keep me")
    made = []
    for i, day in enumerate((date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1), date(2026, 4, 1))):
        copy = await db_backup.backup_before_migrations(eng, i, VERSIONS, today=day)
        assert copy is not None
        os.utime(copy, (1_700_000_000 + i * 100, 1_700_000_000 + i * 100))
        made.append(copy)
    # A failed step is retried on the same day: the same name, no extra copy.
    again = await db_backup.backup_before_migrations(eng, 3, VERSIONS, today=date(2026, 4, 1))
    assert again == made[-1]

    kept = db_backup.list_backups(path)
    assert len(kept) == 3
    assert made[0] not in kept and set(made[1:]) == set(kept)
    assert all(f.read_text() == "keep me" for f in unrelated)


async def test_failed_copy_raises_and_leaves_no_partial_file(
    file_db: tuple[Path, AsyncEngine], monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, eng = file_db
    _add_player(path)

    def full_disk(src: object, dst: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(db_backup.os, "replace", full_disk)
    with pytest.raises(db_backup.BackupError, match="No backup copy .* No space left"):
        await db_backup.backup_before_migrations(eng, 6, VERSIONS, today=DAY)
    assert db_backup.list_backups(path) == []
    assert not list(path.parent.glob("*.tmp"))
