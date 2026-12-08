"""A copy of the database file before the migrations change it.

At startup, when at least one migration step is about to run on a database
that already holds data (a player or a game), ``backup_before_migrations``
first copies the database file next to the original, as
``<name>.backup-v<old>-to-v<new>-<YYYYMMDD><suffix>`` (for example
``chess_review.backup-v6-to-v9-20261205.db``). It uses SQLite's online
backup API, so changes still in the WAL file are part of the copy. Only the
newest ``KEEP_BACKUPS`` such copies are kept.

If the copy fails (for instance a full disk) ``BackupError`` is raised and
the migrations must not run: the startup reports the error and the database
stays as it was. A database that is not a file (in memory) or does not
exist yet, and an empty one (first start), get no copy.

Removing an account from a player deletes that source's games, and removing
a player deletes all of the player's data, so each makes the same kind of
copy first (``backup_before_removal``), under a name of its own
(``removal_backup_path``: ``backup-account-removal-...`` or
``backup-player-removal-...``); the newest ``KEEP_BACKUPS`` of each kind
are kept, apart from the copies before migrations.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sqlite3
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

KEEP_BACKUPS = 3


class BackupError(RuntimeError):
    """The safety copy before the migrations could not be made."""


def sqlite_file(url: str) -> Path | None:
    """The database file of a SQLite URL, or ``None`` for an in-memory or
    non-SQLite database."""
    parsed = make_url(url)
    if not parsed.get_backend_name() == "sqlite":
        return None
    database = parsed.database
    if not database or database == ":memory:" or database.startswith("file:"):
        return None
    return Path(database)


def backup_path(db: Path, old: int, new: int, today: date) -> Path:
    return db.with_name(f"{db.stem}.backup-v{old}-to-v{new}-{today:%Y%m%d}{db.suffix}")


def backup_pattern(db: Path) -> re.Pattern[str]:
    """File names made by :func:`backup_path` for this database."""
    return re.compile(
        rf"{re.escape(db.stem)}\.backup-v\d+-to-v\d+-\d{{8}}{re.escape(db.suffix)}"
    )


# What is removed: an account with its games, or a whole player.
RemovalKind = Literal["account", "player"]


def removal_backup_path(db: Path, now: datetime, what: RemovalKind = "account") -> Path:
    """The copy made before an account and its games, or a player and all
    its data, are removed (``api/players.py``), e.g. ``chess_review.backup-
    account-removal-20261207-153000.db`` or ``chess_review.backup-player-
    removal-20261208-101500.db``: a name of its own, so it never replaces or
    pushes out a copy made before the migrations, and two removals on one
    day keep both."""
    return db.with_name(f"{db.stem}.backup-{what}-removal-{now:%Y%m%d-%H%M%S}{db.suffix}")


def removal_backup_pattern(db: Path, what: RemovalKind = "account") -> re.Pattern[str]:
    """File names made by :func:`removal_backup_path` for this database."""
    return re.compile(
        rf"{re.escape(db.stem)}\.backup-{what}-removal-\d{{8}}-\d{{6}}{re.escape(db.suffix)}"
    )


def list_backups(db: Path, pattern: re.Pattern[str] | None = None) -> list[Path]:
    """This database's backup copies (of ``pattern``; default the copies
    before migrations), newest first."""
    if not db.parent.is_dir():
        return []
    pattern = pattern or backup_pattern(db)
    found = [p for p in db.parent.iterdir() if p.is_file() and pattern.fullmatch(p.name)]
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def copy_database(db: Path, target: Path) -> None:
    """Copy ``db`` to ``target`` with SQLite's backup API. Written to a
    temporary name first, so a failed copy never looks like a finished one."""
    tmp = target.with_name(target.name + ".tmp")
    try:
        src = sqlite3.connect(str(db))
        try:
            dst = sqlite3.connect(str(tmp))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.replace(tmp, target)
    except (sqlite3.Error, OSError) as e:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise BackupError(
            f"No backup copy of the database could be made before updating it ({e}). "
            "Nothing was changed. Free some disk space and restart the app."
        ) from e


def prune_backups(
    db: Path, keep: int = KEEP_BACKUPS, *, pattern: re.Pattern[str] | None = None,
) -> list[Path]:
    """Delete all but the newest ``keep`` backup copies (of ``pattern``;
    default the copies before migrations); returns the deleted ones. A copy
    that can't be deleted is left (and logged)."""
    removed: list[Path] = []
    for old in list_backups(db, pattern)[keep:]:
        try:
            old.unlink()
            removed.append(old)
        except OSError as e:
            logger.warning("Could not delete old backup %s: %s", old, e)
    return removed


async def _has_data(engine: AsyncEngine) -> bool:
    async with engine.connect() as conn:
        for table in ("players", "games"):
            exists = (await conn.execute(text(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :t"
            ), {"t": table})).first()
            # Table names are literals from the tuple above, never input.
            if exists and (await conn.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))).first():
                return True
    return False


async def backup_before_migrations(
    engine: AsyncEngine,
    current: int,
    versions: Sequence[int],
    today: date | None = None,
) -> Path | None:
    """Make the safety copy when a step newer than ``current`` (of
    ``versions``) is about to run on a file database with data. Returns the
    copy, or ``None`` when none was needed. Raises ``BackupError``."""
    pending = [v for v in versions if v > current]
    if not pending:
        return None
    db = sqlite_file(engine.url.render_as_string(hide_password=False))
    if db is None or not db.is_file():
        return None
    if not await _has_data(engine):
        return None
    target = backup_path(db, current, max(pending), today or date.today())
    copy_database(db, target)
    logger.info("Database backed up to %s before migrating from version %d", target, current)
    removed = prune_backups(db)
    if removed:
        logger.info("Removed %d old backup(s)", len(removed))
    return target


def _backup_for_removal(db: Path, now: datetime, what: RemovalKind) -> Path:
    target = removal_backup_path(db, now, what)
    copy_database(db, target)
    removed = prune_backups(db, pattern=removal_backup_pattern(db, what))
    if removed:
        logger.info("Removed %d old %s-removal backup(s)", len(removed), what)
    return target


async def backup_before_removal(
    engine: AsyncEngine, what: RemovalKind, now: datetime | None = None,
) -> Path | None:
    """The safety copy before an account and its games, or a player and all
    its data, are deleted: the same copy as before the migrations (SQLite's
    backup API, so the WAL is included), under :func:`removal_backup_path`;
    the newest ``KEEP_BACKUPS`` of each kind are kept. Runs in a thread
    (the copy is synchronous). ``None`` for a database that is not a file.
    Raises ``BackupError``; the caller must then delete nothing."""
    db = sqlite_file(engine.url.render_as_string(hide_password=False))
    if db is None or not db.is_file():
        return None
    target = await asyncio.to_thread(_backup_for_removal, db, now or datetime.now(), what)
    logger.info("Database backed up to %s before removing a%s %s",
                target, "n" if what == "account" else "", what)
    return target
