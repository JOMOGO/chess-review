"""Task definitions for import and analysis jobs."""

import asyncio
import logging
import time
import uuid as uuid_mod
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, cast

import chess
from sqlalchemy import Table, func, select, union, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from chess_review.analysis.game_classification import (
    classify_game_moves,
    forced_entry,
    has_eval,
    missing_positions,
    replace_game_findings,
)
from chess_review.config import settings
from chess_review.db import async_session
from chess_review.ingestion.chesscom import ChessComClient, Month, archive_month
from chess_review.ingestion.pgn_parser import chesscom_game_id, parse_chesscom_game
from chess_review.models import (
    Game,
    GameMove,
    ImportJob,
    Player,
    Position,
    PositionEval,
)
from chess_review.taskqueue.manager import JobState

logger = logging.getLogger(__name__)

_SENTINEL = "DONE"

ENGINE_UNAVAILABLE_MESSAGE = (
    "Imported {n} games, but analysis was skipped: the Stockfish engine is "
    "not available. Analysis will run automatically on the next start once "
    "the engine is available."
)


ENGINE_UNAVAILABLE_REANALYSIS_MESSAGE = (
    "Analysis was skipped: the Stockfish engine is not available."
)

INTERRUPTED_MESSAGE = "The app was closed before this job finished."

# Job statuses that mean "not finished yet".
ACTIVE_JOB_STATUSES = ("pending", "running")
# Final status of a job the user cancelled (``cancel_job``). Not an error:
# what was finished is kept, and the games still without analysis are picked
# up by the recovery at the next start.
CANCELLED_STATUS = "cancelled"

# An incremental import re-reads the archive months from this long before
# the previous import on, so a game that ended just before a month boundary
# (or that chess.com published late) is not missed.
_ARCHIVE_OVERLAP = timedelta(days=1)

_CHUNK = 500  # keeps IN (...) lists well under SQLite's parameter limit

# While a game is being analysed, the job's counters are written at most this
# often (one write for all concurrent games together), so the progress shown
# keeps moving during a long game instead of only when a game finishes.
PROGRESS_WRITE_INTERVAL_S = 5.0


def _incomplete_message(n: int) -> str:
    return (
        f"{n} game(s) could not be fully analyzed (engine error) and were left "
        "unanalyzed; they will be retried on the next start."
    )


def _skipped_months_message(months: Sequence[str]) -> str:
    return (
        f"{len(months)} month(s) could not be downloaded from chess.com "
        f"({', '.join(months)}); they will be retried on the next import."
    )


def _job_notes(stats: "_Stats", *, include_incomplete: bool = True) -> list[str]:
    notes: list[str] = []
    if include_incomplete and stats.games_incomplete:
        notes.append(_incomplete_message(stats.games_incomplete))
    if stats.skipped_months:
        notes.append(_skipped_months_message(stats.skipped_months))
    return notes


# One import/reanalysis job at a time per player.
#
# Why this is enough to stop two jobs analyzing the same game at once: a game
# only ever belongs to one player (unique provider id), the only code paths
# that analyze games are ``import_and_analyze`` and ``reanalyze_player``,
# both take this lock *before* choosing which games to analyze and hold it
# until their analysis queue is fully drained, and everything runs on the one
# event loop of this process (TaskManager tasks), so a plain asyncio.Lock is
# a real mutual exclusion. A second job for the same player simply waits,
# and by then sees the first job's results (``analyzed_at`` set).
_player_locks: dict[uuid_mod.UUID, asyncio.Lock] = {}


def _player_lock(pid: uuid_mod.UUID) -> asyncio.Lock:
    lock = _player_locks.get(pid)
    if lock is None:  # no await between get and set: atomic on the loop
        lock = _player_locks[pid] = asyncio.Lock()
    return lock


def _as_utc(ts: datetime) -> datetime:
    """SQLite hands back naive datetimes; they were stored as UTC."""
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts


def import_since_month(last_imported_at: datetime | None, *, full: bool) -> Month | None:
    """First archive month an import fetches; ``None`` means all of them."""
    if full or last_imported_at is None:
        return None
    start = _as_utc(last_imported_at) - _ARCHIVE_OVERLAP
    return start.year, start.month


def import_watermark(now: datetime, skipped_months: Sequence[str]) -> datetime:
    """Value for ``Player.last_imported_at`` after a completed import.

    With skipped months it goes no later than the start of the oldest one,
    so the next incremental import fetches that month again. (Labels that
    aren't ``YYYY/MM`` belong to archive URLs whose month can't be read;
    those are fetched on every import anyway.)
    """
    mark = now
    for label in skipped_months:
        month = archive_month(label)
        if month is not None:
            mark = min(mark, datetime(month[0], month[1], 1, tzinfo=timezone.utc))
    return mark


async def fail_interrupted_jobs() -> int:
    """Mark every unfinished ``ImportJob`` as failed. Called at startup:
    nothing can be running yet, so such rows are left over from a session
    that was closed mid-job. Returns the number of rows changed."""
    async with async_session() as session:
        result = await session.execute(
            update(ImportJob)
            .where(ImportJob.status.in_(ACTIVE_JOB_STATUSES))
            .values(
                status="failed",
                error=INTERRUPTED_MESSAGE,
                completed_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def mark_job_cancelled(jid: uuid_mod.UUID) -> bool:
    """Set a job that is still pending or running to ``cancelled``. Only
    changes an unfinished row, so a job that ended on its own just before
    the cancel keeps its real outcome. Returns whether the row changed."""
    async with async_session() as session:
        result = await session.execute(
            update(ImportJob)
            .where(ImportJob.id == jid, ImportJob.status.in_(ACTIVE_JOB_STATUSES))
            .values(status=CANCELLED_STATUS, completed_at=datetime.now(timezone.utc))
        )
        await session.commit()
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def create_reanalysis_job(player_id: uuid_mod.UUID, n_games: int) -> uuid_mod.UUID:
    """Create the pending ``ImportJob`` row for a startup reanalysis before
    the task is enqueued, so ``start_import`` sees it and returns it instead
    of starting a second job for the same player."""
    async with async_session() as session:
        job = ImportJob(
            player_id=player_id,
            status="pending",
            total_games=n_games,
            imported_games=n_games,
        )
        session.add(job)
        await session.commit()
        return job.id


async def _position_counts(
    session: AsyncSession, game_ids: Sequence[uuid_mod.UUID],
) -> dict[uuid_mod.UUID, int]:
    """Distinct positions per game (before/after union) — the same set
    ``_analyze_single_game`` iterates over."""
    counts: dict[uuid_mod.UUID, int] = {}
    for i in range(0, len(game_ids), _CHUNK):
        chunk = list(game_ids[i:i + _CHUNK])
        u = union(
            select(GameMove.game_id, GameMove.position_before_id.label("pos"))
            .where(GameMove.game_id.in_(chunk)),
            select(GameMove.game_id, GameMove.position_after_id.label("pos"))
            .where(GameMove.game_id.in_(chunk)),
        ).subquery()
        rows = (await session.execute(
            select(u.c.game_id, func.count()).group_by(u.c.game_id)
        )).all()
        for gid, n in rows:
            counts[gid] = int(n)
    return counts


async def _count_player_games(session: AsyncSession, pid: uuid_mod.UUID) -> int:
    return int((await session.execute(
        select(func.count()).select_from(Game).where(Game.player_id == pid)
    )).scalar_one())


class _Stats:
    """Mutable counters shared between import and analysis coroutines.

    ``total_games`` / ``imported`` count the games *this job* handles: games
    newly downloaded plus already-stored games that still need analysis.
    Already-analyzed games are not counted, so a job without new work ends
    at 0 / 0 instead of a half-filled progress bar.
    """

    def __init__(self) -> None:
        self.imported = 0
        self.total_games = 0
        # Games inserted into the DB by this job.
        self.new_games = 0
        # "YYYY/MM" archive months that could not be downloaded.
        self.skipped_months: list[str] = []
        self.analyzed = 0
        self.total_positions = 0
        self.estimated_total = 0
        # Games fully analyzed and classified (or already analyzed before).
        self.games_done = 0
        # Games picked up for analysis (for log numbering only).
        self.games_started = 0
        # Games left unanalyzed because a position could not be evaluated.
        # They keep analyzed_at = NULL so startup recovery retries them.
        self.games_incomplete = 0
        self.cache_hits = 0
        self.cloud_hits = 0
        self.tablebase_hits = 0
        self.engine_hits = 0
        # Deep pass: positions re-run at deep_depth, done / picked so far.
        # The total grows as each game picks its positions; a game whose
        # deep pass fails takes its unfinished positions back out.
        self.deep_done = 0
        self.deep_total = 0
        # time.monotonic() of the last mid-game progress write (shared by all
        # concurrent games, see PROGRESS_WRITE_INTERVAL_S).
        self.last_progress_write = 0.0
        # Running count of unique (game, position) pairs across all imported
        # games. Matches what the analysis side iterates over (distinct
        # positions per game, summed), so it equals what the old union-COUNT
        # query returned — without the quadratic scan.
        self.imported_positions = 0


async def import_and_analyze(
    player_id: str,
    *,
    job_id: str,
    sf_pool: object,
    progress: JobState,
    full: bool = False,
) -> None:
    """Import games and analyze concurrently.

    Analysis starts as soon as the first games are committed to DB,
    running in parallel with the remaining import. ``full`` re-reads every
    chess.com archive month instead of only those since the last import.
    """
    pid = uuid_mod.UUID(player_id)
    async with _player_lock(pid):
        await _import_and_analyze_locked(pid, job_id, sf_pool, progress, full)


async def _import_and_analyze_locked(
    pid: uuid_mod.UUID,
    job_id: str,
    sf_pool: object,
    progress: JobState,
    full: bool,
) -> None:
    jid = uuid_mod.UUID(job_id)
    client = ChessComClient()
    stats = _Stats()
    game_queue: asyncio.Queue[str] = asyncio.Queue()

    try:
        # Look up player
        async with async_session() as session:
            player = (await session.execute(
                select(Player).where(Player.id == pid)
            )).scalar_one()
            job = (await session.execute(
                select(ImportJob).where(ImportJob.id == jid)
            )).scalar_one()
            username = player.username
            job.status = "running"
            await session.commit()

        analysis_enabled = bool(getattr(sf_pool, "available", False))
        if analysis_enabled:
            # Run import and analysis concurrently. Wait for both even if one
            # fails (the import's ``finally`` still ends the queue), so no
            # analysis outlives this job and its player lock.
            results = await asyncio.gather(
                _import_games(pid, jid, username, client, stats, progress, game_queue, full=full),
                _analyze_from_queue(pid, jid, sf_pool, stats, progress, game_queue),
                return_exceptions=True,
            )
            for res in results:
                if isinstance(res, BaseException):
                    raise res
        else:
            # No engine: import only. Games keep analyzed_at = NULL, so the
            # startup recovery analyzes them once an engine is available.
            logger.warning(
                "Stockfish engine not available; importing games for %s without analysis",
                username,
            )
            await _import_games(
                pid, jid, username, client, stats, progress, game_queue,
                full=full, queue_existing=False,
            )

        # Mark complete
        async with async_session() as session:
            job = (await session.execute(select(ImportJob).where(ImportJob.id == jid))).scalar_one()
            if analysis_enabled:
                job.status = "done"
                job.error = " ".join(_job_notes(stats)) or None
            else:
                # A skipped analysis ends as failed with an explicit reason
                # rather than as a plain "done", so the UI shows why.
                job.status = "failed"
                job.error = " ".join([
                    ENGINE_UNAVAILABLE_MESSAGE.format(n=stats.imported),
                    *_job_notes(stats, include_incomplete=False),
                ])
            progress.error = job.error
            job.total_games = stats.total_games
            job.imported_games = stats.imported
            job.analyzed_positions = stats.analyzed
            job.total_positions = stats.imported_positions
            job.analyzed_games = stats.games_done
            job.cache_hits = stats.cache_hits
            job.cloud_hits = stats.cloud_hits
            job.tablebase_hits = stats.tablebase_hits
            job.engine_hits = stats.engine_hits
            job.deep_analyzed_positions = stats.deep_done
            job.deep_total_positions = stats.deep_total
            job.completed_at = datetime.now(timezone.utc)
            await session.commit()

        logger.info(
            "All done: %d games imported, %d analyzed, %d left unanalyzed, %d positions evaluated",
            stats.imported, stats.games_done, stats.games_incomplete, stats.analyzed,
        )

    except Exception as e:
        logger.exception("Import/analysis failed for player %s", pid)
        progress.error = str(e)
        try:
            async with async_session() as session:
                job = (await session.execute(
                    select(ImportJob).where(ImportJob.id == jid)
                )).scalar_one()
                job.status = "failed"
                job.error = str(e)
                job.completed_at = datetime.now(timezone.utc)
                await session.commit()
        except Exception:
            logger.exception("Failed to update job status")
        raise
    finally:
        await client.close()


# Keep old name as alias for the API
import_player_games = import_and_analyze


async def reanalyze_player(
    player_id: str,
    *,
    sf_pool: object,
    progress: JobState,
    job_id: str | None = None,
) -> None:
    """Re-run analysis on every game belonging to ``player_id`` whose
    ``analyzed_at`` is still NULL.

    Used by the startup recovery hook to clean up games whose analysis was
    interrupted in a previous session (app killed mid-analysis, dead
    Stockfish engines, etc.). The work shows up in the progress UI (toast +
    ``/import/status``) through an ``ImportJob`` row: ``job_id`` when the
    caller created one up front (see ``create_reanalysis_job``), otherwise
    a new row is created when there is work to do.
    """
    pid = uuid_mod.UUID(player_id)
    jid = uuid_mod.UUID(job_id) if job_id else None

    if not getattr(sf_pool, "available", False):
        logger.warning(
            "Stockfish engine not available; not re-analyzing games for player %s",
            player_id,
        )
        if jid is not None:
            await _finish_job(jid, "failed", ENGINE_UNAVAILABLE_REANALYSIS_MESSAGE)
        return

    async with _player_lock(pid):
        await _reanalyze_locked(pid, jid, sf_pool, progress)


async def _finish_job(jid: uuid_mod.UUID, status: str, error: str | None) -> None:
    async with async_session() as session:
        job = (await session.execute(
            select(ImportJob).where(ImportJob.id == jid)
        )).scalar_one()
        job.status = status
        job.error = error
        job.completed_at = datetime.now(timezone.utc)
        await session.commit()


async def _reanalyze_locked(
    pid: uuid_mod.UUID,
    jid: uuid_mod.UUID | None,
    sf_pool: object,
    progress: JobState,
) -> None:
    stats = _Stats()
    game_queue: asyncio.Queue[str] = asyncio.Queue()

    async with async_session() as session:
        game_ids = (await session.execute(
            select(Game.id).where(
                Game.player_id == pid,
                Game.analyzed_at.is_(None),
            ).order_by(Game.played_at.desc())
        )).scalars().all()
        if not game_ids:
            # Another job (e.g. an import that held the lock first) already
            # analyzed everything.
            if jid is not None:
                job = (await session.execute(
                    select(ImportJob).where(ImportJob.id == jid)
                )).scalar_one()
                job.status = "done"
                job.total_games = job.imported_games = 0
                job.completed_at = datetime.now(timezone.utc)
                await session.commit()
            return

        if jid is None:
            job = ImportJob(player_id=pid)
            session.add(job)
        else:
            job = (await session.execute(
                select(ImportJob).where(ImportJob.id == jid)
            )).scalar_one()
        job.status = "running"
        job.total_games = len(game_ids)
        job.imported_games = len(game_ids)
        # Known up front, so the analysis bar has a real denominator.
        job.total_positions = sum((await _position_counts(session, game_ids)).values())
        job.started_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(job)
        jid = job.id

    progress.total_items = len(game_ids)
    progress.completed_items = len(game_ids)  # all already imported
    for gid in game_ids:
        await game_queue.put(str(gid))
    await game_queue.put(_SENTINEL)

    try:
        await _analyze_from_queue(pid, jid, sf_pool, stats, progress, game_queue)
        async with async_session() as session:
            job = (await session.execute(
                select(ImportJob).where(ImportJob.id == jid)
            )).scalar_one()
            job.status = "done"
            job.completed_at = datetime.now(timezone.utc)
            job.analyzed_games = stats.games_done
            job.analyzed_positions = stats.analyzed
            job.deep_analyzed_positions = stats.deep_done
            job.deep_total_positions = stats.deep_total
            if stats.games_incomplete:
                job.error = _incomplete_message(stats.games_incomplete)
            await session.commit()
        logger.info(
            "Reanalysis done for player %s: %d games analyzed, %d left unanalyzed, %d positions",
            pid, stats.games_done, stats.games_incomplete, stats.analyzed,
        )
    except Exception as e:
        logger.exception("Reanalysis failed for player %s", pid)
        async with async_session() as session:
            try:
                job = (await session.execute(
                    select(ImportJob).where(ImportJob.id == jid)
                )).scalar_one()
                job.status = "failed"
                job.error = str(e)
                job.completed_at = datetime.now(timezone.utc)
                await session.commit()
            except Exception:
                logger.exception("Failed to update reanalysis job status")
        raise


async def _import_games(
    pid: uuid_mod.UUID,
    jid: uuid_mod.UUID,
    username: str,
    client: ChessComClient,
    stats: _Stats,
    progress: JobState,
    game_queue: asyncio.Queue[str],
    *,
    full: bool = False,
    queue_existing: bool = True,
) -> None:
    """Download and import games, pushing IDs to the analysis queue.

    Only the archive months since the previous import are fetched (all of
    them for a first or ``full`` import). They are fetched bounded-parallel
    up front so ``total_games`` is known before any game is processed — the
    progress bar shows a real ratio from 0% to 100%.

    Games that are already stored are recognised by their chess.com id
    without parsing their PGN, and are not queued again. With
    ``queue_existing`` every stored game of this player that still has no
    analysis (``analyzed_at`` NULL) is queued as well — whether or not its
    month was fetched — so an import also retries failed analyses.

    ``Player.last_imported_at`` is only advanced when this function runs to
    the end; it stays at or before the oldest month that could not be
    downloaded.
    """
    try:
        async with async_session() as session:
            player_obj = (await session.execute(
                select(Player).where(Player.id == pid)
            )).scalar_one()
            since = import_since_month(player_obj.last_imported_at, full=full)
            logger.info(
                "Fetching games for %s (%s)", username,
                "all months" if since is None else f"from {since[0]:04d}/{since[1]:02d}",
            )

            fetch = await client.get_games(username, since)
            stats.skipped_months = list(fetch.skipped_months)

            # Recognise stored games by id (no PGN parsing). Global lookup:
            # the unique index is (provider, provider_game_id).
            game_ids = [chesscom_game_id(raw) for raw in fetch.games]
            stored_ids = await _stored_game_ids(session, game_ids)
            new_raw: list[dict[str, Any]] = []
            seen: set[str] = set()
            for raw, gid_str in zip(fetch.games, game_ids):
                if gid_str in stored_ids or gid_str in seen:
                    continue
                seen.add(gid_str)
                new_raw.append(raw)

            unanalyzed: list[uuid_mod.UUID] = []
            if queue_existing:
                unanalyzed = list((await session.execute(
                    select(Game.id).where(
                        Game.player_id == pid,
                        Game.analyzed_at.is_(None),
                    ).order_by(Game.played_at.desc())
                )).scalars().all())

            stats.total_games = len(new_raw) + len(unanalyzed)
            progress.total_items = stats.total_games
            logger.info(
                "%d fetched games: %d new, %d already stored; %d stored game(s) still need analysis",
                len(fetch.games), len(new_raw), len(fetch.games) - len(new_raw), len(unanalyzed),
            )

            # Stored games without analysis go first: they need no download.
            if unanalyzed:
                counts = await _position_counts(session, unanalyzed)
                for gid in unanalyzed:
                    stats.imported += 1
                    stats.imported_positions += counts.get(gid, 0)
                    await game_queue.put(str(gid))
                progress.completed_items = stats.imported

            await _write_import_progress(session, pid, jid, stats)
            await session.commit()

            BATCH = 25
            games_since_stats = 0
            casing_synced = False

            for raw in new_raw:
                parsed = parse_chesscom_game(raw, username)
                if parsed is None:
                    # Not importable (no PGN, player not in it): drop it from
                    # the total so the download step can still reach 100%.
                    stats.total_games -= 1
                    progress.total_items = stats.total_games
                    continue

                # The first game we successfully parse carries the player's
                # canonical chess.com casing in its [White]/[Black] header.
                # If the stored Player row was created from a lowercase typed
                # username, sync it to the canonical form for display.
                if not casing_synced:
                    casing_synced = True
                    target_lower = username.lower()
                    canonical: str | None = None
                    if parsed["white_username"].lower() == target_lower:
                        canonical = parsed["white_username"]
                    elif parsed["black_username"].lower() == target_lower:
                        canonical = parsed["black_username"]
                    if canonical and canonical != username:
                        player_obj = (await session.execute(
                            select(Player).where(Player.id == pid)
                        )).scalar_one()
                        if player_obj.username != canonical:
                            logger.info(
                                "Syncing player username casing: %s -> %s",
                                player_obj.username, canonical,
                            )
                            player_obj.username = canonical
                            await session.commit()

                # Distinct positions referenced by this game's moves. Matches
                # what _analyze_single_game iterates over (union of before/after
                # IDs per game).
                game_unique_positions = len(
                    {m["position_before_fen_key"] for m in parsed["moves"]}
                    | {m["position_after_fen_key"] for m in parsed["moves"]}
                )

                # One bulk SELECT for all unique fen_keys in this game, then a
                # single add_all + flush for the misses. Replaces N round-trips
                # (one SELECT + one flush per unique position) with two.
                unique_pos: dict[str, int] = {}
                for pos_data in parsed["positions"]:
                    fk = pos_data["fen_key"]
                    if fk not in unique_pos:
                        unique_pos[fk] = pos_data["material"]

                position_map: dict[str, Position] = {}
                if unique_pos:
                    existing_rows = (await session.execute(
                        select(Position).where(
                            Position.fen_key.in_(list(unique_pos.keys()))
                        )
                    )).scalars().all()
                    for row in existing_rows:
                        position_map[row.fen_key] = row
                    new_positions = [
                        Position(fen_key=fk, material=material)
                        for fk, material in unique_pos.items()
                        if fk not in position_map
                    ]
                    if new_positions:
                        session.add_all(new_positions)
                        await session.flush()
                        for pos in new_positions:
                            position_map[pos.fen_key] = pos

                game = Game(
                    player_id=pid, provider="chesscom",
                    provider_game_id=parsed["provider_game_id"],
                    pgn=parsed["pgn"],
                    white_username=parsed["white_username"],
                    black_username=parsed["black_username"],
                    white_rating=parsed["white_rating"],
                    black_rating=parsed["black_rating"],
                    user_color=parsed["user_color"],
                    result=parsed["result"],
                    user_result=parsed["user_result"],
                    time_control=parsed["time_control"],
                    time_class=parsed["time_class"],
                    eco=parsed["eco"],
                    opening_name=parsed["opening_name"],
                    played_at=parsed["played_at"],
                    ply_count=parsed["ply_count"],
                )
                session.add(game)
                await session.flush()

                for move_data in parsed["moves"]:
                    pos_before = position_map[move_data["position_before_fen_key"]]
                    pos_after = position_map[move_data["position_after_fen_key"]]
                    session.add(GameMove(
                        game_id=game.id, ply=move_data["ply"],
                        san=move_data["san"], uci=move_data["uci"],
                        position_before_id=pos_before.id,
                        position_after_id=pos_after.id,
                        clock_remaining_ms=move_data["clock_remaining_ms"],
                        is_user_move=move_data["is_user_move"],
                    ))

                stats.imported += 1
                stats.new_games += 1
                stats.imported_positions += game_unique_positions
                progress.completed_items = stats.imported

                # Commit per game so the SQLite write lock is released quickly,
                # then hand the game to analysis. Stats refresh runs on the
                # BATCH boundary; total_positions comes from the running
                # counter (no rescan of GameMove).
                await session.commit()
                await game_queue.put(str(game.id))
                games_since_stats += 1

                if games_since_stats >= BATCH:
                    await _write_import_progress(session, pid, jid, stats)
                    await session.commit()
                    logger.info("Imported %d/%d games", stats.imported, stats.total_games)
                    games_since_stats = 0

            # Final update. Reaching this line means the import was not
            # aborted, so the watermark may move.
            await _write_import_progress(session, pid, jid, stats)
            progress.total_items = stats.total_games
            player_obj = (await session.execute(select(Player).where(Player.id == pid))).scalar_one()
            player_obj.last_imported_at = import_watermark(
                datetime.now(timezone.utc), stats.skipped_months,
            )
            await session.commit()
            if stats.skipped_months:
                logger.warning(
                    "Import for %s skipped %d month(s): %s",
                    username, len(stats.skipped_months), ", ".join(stats.skipped_months),
                )
            logger.info(
                "Import complete for %s: %d new game(s), %d queued for analysis",
                username, stats.new_games, stats.imported,
            )
    finally:
        # Signal analysis that import is done
        await game_queue.put(_SENTINEL)


async def _stored_game_ids(session: AsyncSession, game_ids: Sequence[str]) -> set[str]:
    """The subset of chess.com ``provider_game_id``s already in the DB."""
    unique = list(dict.fromkeys(game_ids))
    found: set[str] = set()
    for i in range(0, len(unique), _CHUNK):
        rows = (await session.execute(
            select(Game.provider_game_id).where(
                Game.provider == "chesscom",
                Game.provider_game_id.in_(unique[i:i + _CHUNK]),
            )
        )).scalars().all()
        found.update(rows)
    return found


async def _write_import_progress(
    session: AsyncSession, pid: uuid_mod.UUID, jid: uuid_mod.UUID, stats: _Stats,
) -> None:
    """Import-side counters onto the job row, and the player's game total
    (a real COUNT: an incremental import only sees the newest months)."""
    job = (await session.execute(select(ImportJob).where(ImportJob.id == jid))).scalar_one()
    job.total_games = stats.total_games
    job.imported_games = stats.imported
    job.total_positions = stats.imported_positions
    player_obj = (await session.execute(select(Player).where(Player.id == pid))).scalar_one()
    player_obj.total_games_imported = await _count_player_games(session, pid)


async def _analyze_from_queue(
    pid: uuid_mod.UUID,
    jid: uuid_mod.UUID,
    sf_pool: object,
    stats: _Stats,
    progress: JobState,
    game_queue: asyncio.Queue[str],
) -> None:
    """Consume game IDs from the queue and analyze them.

    Runs up to ``sf_pool.pool_size`` games concurrently. Each game pins one
    Stockfish engine for its lifetime so positions of that game flow serially
    through the same engine — keeping the transposition table warm across
    moves that share most of their search tree.
    """
    from chess_review.engine.analysis_orchestrator import AnalysisOrchestrator

    orchestrator = AnalysisOrchestrator(sf_pool)  # type: ignore[arg-type]
    max_concurrent = max(1, getattr(sf_pool, "pool_size", 1))

    in_flight: set[asyncio.Task[None]] = set()

    async def _run(gid: uuid_mod.UUID) -> None:
        # Pin one engine for the lifetime of this game (B1). All local-SF
        # calls below route to this engine so its TT stays warm across the
        # game's positions. May be None if the pool isn't started; in that
        # case the orchestrator's SF path will error as before.
        pinned_engine = await sf_pool.acquire()  # type: ignore[attr-defined]
        interrupted = False
        try:
            await _analyze_single_game(
                gid, jid, pinned_engine, orchestrator, stats, progress,
            )
        except asyncio.CancelledError:
            # Job cancelled (or app closing) mid-game: nothing of this game
            # is classified, so analyzed_at stays NULL and a later run picks
            # it up. The engine may be mid-search; the pool lets it settle.
            interrupted = True
            raise
        except Exception:
            stats.games_incomplete += 1
            logger.exception("Failed to analyze game %s, leaving it unanalyzed", gid)
        finally:
            sf_pool.release(pinned_engine, interrupted=interrupted)  # type: ignore[attr-defined]

    try:
        while True:
            game_id_str = await game_queue.get()
            if game_id_str == _SENTINEL:
                break

            gid = uuid_mod.UUID(game_id_str)
            # Cap in-flight games at pool_size so we don't oversubscribe engines.
            # We remove completed tasks explicitly here (the done_callback also
            # does so, idempotently) so the while-check shrinks immediately
            # without depending on event-loop callback ordering.
            while len(in_flight) >= max_concurrent:
                done, _ = await asyncio.wait(
                    in_flight, return_when=asyncio.FIRST_COMPLETED
                )
                in_flight -= done
            task = asyncio.create_task(_run(gid))
            in_flight.add(task)
            task.add_done_callback(in_flight.discard)

        # Drain
        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)
    except asyncio.CancelledError:
        # The job is being cancelled. The per-game tasks are separate tasks
        # and don't get the cancellation by themselves: stop them and wait
        # until they have released their engines, so no analysis outlives
        # the job (and its player lock).
        for task in in_flight:
            task.cancel()
        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)
        raise
    finally:
        await orchestrator.close()


async def _analyze_single_game(
    gid: uuid_mod.UUID,
    jid: uuid_mod.UUID,
    pinned_engine: object,
    orchestrator: object,
    stats: _Stats,
    progress: JobState,
) -> bool:
    """Analyze a single game: eval positions, classify moves, update DB.

    Pins one Stockfish engine for the duration of the game. Non-SF lookups
    (tablebase + Lichess cloud) run concurrently per position; local SF runs
    serially on the pinned engine in game order so the transposition table
    stays hot across positions.

    Returns ``True`` when the game ends up analyzed. If any position cannot
    be evaluated (inventory or deep pass), the evals that did succeed are
    committed as cache, but the game is NOT classified and ``analyzed_at``
    stays NULL so the startup recovery retries it — a missing eval must never
    be stored as if it were 0.00.
    """
    from chess_review.engine.analysis_orchestrator import eval_to_cp

    async with async_session() as session:
        game = (await session.execute(
            select(Game).where(Game.id == gid)
            .options(
                selectinload(Game.moves).selectinload(GameMove.position_before),
                selectinload(Game.moves).selectinload(GameMove.position_after),
            )
        )).scalar_one()

        # Skip if already analyzed
        if game.analyzed_at is not None:
            stats.games_done += 1
            return True

        stats.games_started += 1
        logger.info("Analyzing game %d (%s)", stats.games_started, game.id)
        move_evals: dict[str, dict[str, object]] = {}

        # Collect unique positions for this game (preserving game order, position_before first).
        # Also record the earliest ply each position appears at — used to skip
        # Lichess cloud lookups past the opening where cloud rarely has hits.
        unique_positions: list[object] = []
        seen_ids: set[str] = set()
        position_min_ply: dict[str, int] = {}
        for move in game.moves:
            before_ply = max(0, move.ply - 1)
            after_ply = move.ply
            for pos, ply in ((move.position_before, before_ply), (move.position_after, after_ply)):
                pos_id_str = str(pos.id)
                prev_ply = position_min_ply.get(pos_id_str)
                if prev_ply is None or ply < prev_ply:
                    position_min_ply[pos_id_str] = ply
                if pos_id_str in seen_ids:
                    continue
                seen_ids.add(pos_id_str)
                unique_positions.append(pos)

        # Bulk cache lookup at inventory depth — one query, pick best per position_id.
        position_ids = [pos.id for pos in unique_positions]  # type: ignore[attr-defined]
        cached_inv: dict[str, PositionEval] = {}
        if position_ids:
            rows = (await session.execute(
                select(PositionEval)
                .where(
                    PositionEval.position_id.in_(position_ids),
                    PositionEval.depth >= settings.inventory_depth,
                )
            )).scalars().all()
            for row in rows:
                if row.eval_cp is None and row.eval_mate is None:
                    continue
                key = str(row.position_id)
                prev = cached_inv.get(key)
                if prev is None or row.depth > prev.depth:
                    cached_inv[key] = row

        uncached: list[tuple[str, object]] = []
        for pos in unique_positions:
            pos_id_str = str(pos.id)  # type: ignore[attr-defined]
            existing = cached_inv.get(pos_id_str)
            if existing:
                move_evals[pos_id_str] = _eval_entry_from_row(existing)
                stats.cache_hits += 1
                stats.analyzed += 1
            else:
                uncached.append((pos_id_str, pos))

        stats.total_positions += len(unique_positions)

        # A3: forced-move skip. When a position has exactly one legal move, the
        # engine's eval is identical to the eval of the resulting position
        # (mover has no choice). If the forced position isn't reachable any
        # other way in this game, we can skip searching it and copy the after
        # position's eval after analysis.
        # NOTE: every position_before except ply 1's is also the previous
        # move's position_after, so in practice this only ever applies to a
        # game's initial position.
        positions_as_after: set[str] = {str(m.position_after_id) for m in game.moves}
        forced_skip: dict[str, tuple[str, str]] = {}  # before_id -> (after_id, forced_uci)
        if uncached:
            uncached_ids = {pid_s for pid_s, _ in uncached}
            for move in game.moves:
                pid_before = str(move.position_before_id)
                if pid_before not in uncached_ids or pid_before in forced_skip:
                    continue
                if pid_before in positions_as_after:
                    continue
                try:
                    board_check = chess.Board(move.position_before.fen_key + " 0 1")
                except Exception:
                    continue
                if board_check.legal_moves.count() == 1:
                    forced_skip[pid_before] = (str(move.position_after_id), move.uci)
            if forced_skip:
                uncached = [(pid_s, pos) for pid_s, pos in uncached if pid_s not in forced_skip]

        # Two-phase inventory analysis (B1): non-SF lookups in parallel, then
        # local Stockfish serially on the pinned engine in game order so the
        # engine's transposition table stays warm across positions.
        game_token = str(gid)
        failed_fen: str | None = None
        if uncached:
            prefetch_results = await asyncio.gather(*[
                orchestrator.prefetch_non_sf(  # type: ignore[attr-defined]
                    pos.fen_key,
                    settings.inventory_depth,
                    ply=position_min_ply.get(pid_s),
                )
                for pid_s, pos in uncached
            ])
            sf_needed: list[tuple[str, object]] = []
            for (pid_s, pos), res in zip(uncached, prefetch_results):
                if res and _has_score(res):
                    _record_inventory_eval(session, pos, pid_s, res, move_evals, stats)
                else:
                    sf_needed.append((pid_s, pos))

            # Serial SF on pinned engine; positions are in game order so TT
            # entries from move N help the search at move N+1.
            for pid_s, pos in sf_needed:
                try:
                    result = await orchestrator.analyze_position(  # type: ignore[attr-defined]
                        pos.fen_key,
                        min_depth=settings.inventory_depth,
                        game=game_token,
                        ply=position_min_ply.get(pid_s),
                        engine=pinned_engine,
                    )
                except Exception:
                    logger.exception("Failed to analyze %s", pos.fen_key)  # type: ignore[attr-defined]
                    failed_fen = pos.fen_key  # type: ignore[attr-defined]
                    # Usually the engine died; the rest of this game would
                    # fail the same way. Stop and let a later run retry.
                    break
                if not _has_score(result):
                    logger.warning("No score returned for %s", pos.fen_key)  # type: ignore[attr-defined]
                    failed_fen = pos.fen_key  # type: ignore[attr-defined]
                    break
                _record_inventory_eval(session, pos, pid_s, result, move_evals, stats)
                await _maybe_write_progress(jid, stats, progress)

            # Commit (not just flush) so SQLite write lock is released before
            # the slow deep-pass below; otherwise concurrent imports block.
            # Evals that succeeded are kept as cache even if the game fails.
            await _write_pending_evals(session)
            await session.commit()

        if failed_fen is not None:
            return await _leave_unanalyzed(session, gid, jid, stats, f"inventory pass failed at {failed_fen}")

        # Post-fill forced-skip positions from their after-position eval, and
        # persist them so the position has its own cached eval row.
        for pid_before, (pid_after, forced_uci) in forced_skip.items():
            ae = move_evals.get(pid_after)
            if not has_eval(ae):
                continue
            _record_forced_eval(session, pid_before, forced_uci, ae, move_evals, stats)  # type: ignore[arg-type]

        missing = missing_positions(game.moves, move_evals)
        if missing:
            return await _leave_unanalyzed(
                session, gid, jid, stats, f"{len(missing)} position(s) without evaluation",
            )

        # Deep pass candidates come from two feeders:
        #   1. Eval swings — |cp_before - cp_after| > swing_threshold. Catches
        #      played blunders (eval tanked when you moved).
        #   2. Missed tactics — user moves where the engine prefers a different
        #      move and inventory-depth doesn't show a swing. Depth-14 sometimes
        #      can't see a tactic that depth-25 will; re-eval position_before so
        #      the classifier reruns on the better number. Capped per game so
        #      this doesn't explode on amateur games where played != best is
        #      the common case.
        deep_candidates: list[object] = []
        deep_seen: set[str] = set()
        for move in game.moves:
            be = move_evals[str(move.position_before_id)]
            ae = move_evals[str(move.position_after_id)]
            cb = eval_to_cp(be.get("eval_cp"), be.get("eval_mate"))  # type: ignore[arg-type]
            ca = eval_to_cp(ae.get("eval_cp"), ae.get("eval_mate"))  # type: ignore[arg-type]

            if abs(cb - ca) > settings.swing_threshold_cp:
                for pos in [move.position_before, move.position_after]:
                    pid_s = str(pos.id)
                    if pid_s in deep_seen:
                        continue
                    deep_seen.add(pid_s)
                    deep_candidates.append(pos)

        # Missed-tactic feeder. Score by mover-POV cp_before so the deepest
        # cases (the ones most likely to hide a tactic) get the budget.
        missed_scored: list[tuple[int, object, object]] = []
        for move in game.moves:
            if not move.is_user_move:
                continue
            be = move_evals[str(move.position_before_id)]
            ae = move_evals[str(move.position_after_id)]
            best_uci = be.get("best_move_uci", "")
            if not best_uci or best_uci == move.uci:
                continue
            cb = eval_to_cp(be.get("eval_cp"), be.get("eval_mate"))  # type: ignore[arg-type]
            ca = eval_to_cp(ae.get("eval_cp"), ae.get("eval_mate"))  # type: ignore[arg-type]
            if abs(cb - ca) > settings.swing_threshold_cp:
                continue  # swing path already covered this move
            pid_before = str(move.position_before_id)
            if pid_before in deep_seen:
                continue
            sign = 1 if move.ply % 2 == 1 else -1
            mover_cp_before = sign * cb
            # Skip clearly losing positions — a tactic in a -2 position rarely
            # rescues the game, and we'd rather spend the budget elsewhere.
            if mover_cp_before < -100:
                continue
            missed_scored.append((mover_cp_before, move.position_before, move.position_after))

        missed_scored.sort(key=lambda x: x[0], reverse=True)
        if len(missed_scored) > settings.missed_tactic_max_per_game:
            logger.info(
                "Game %s: missed-tactic cap hit (%d candidates, keeping top %d)",
                gid, len(missed_scored), settings.missed_tactic_max_per_game,
            )
        for _, pos_before, pos_after in missed_scored[: settings.missed_tactic_max_per_game]:
            for pos in (pos_before, pos_after):
                pid_s = str(pos.id)  # type: ignore[attr-defined]
                if pid_s in deep_seen:
                    continue
                deep_seen.add(pid_s)
                deep_candidates.append(pos)

        cached_deep: dict[str, PositionEval] = {}
        if deep_candidates:
            # Forced-move rows recorded above: written here, where the ORM
            # used to autoflush them, so this lookup still sees them.
            await _write_pending_evals(session)
            deep_ids = [pos.id for pos in deep_candidates]  # type: ignore[attr-defined]
            rows = (await session.execute(
                select(PositionEval)
                .where(
                    PositionEval.position_id.in_(deep_ids),
                    PositionEval.depth >= settings.deep_depth,
                )
            )).scalars().all()
            for row in rows:
                if row.eval_cp is None and row.eval_mate is None:
                    continue
                key = str(row.position_id)
                prev = cached_deep.get(key)
                if prev is None or row.depth > prev.depth:
                    cached_deep[key] = row

        deep_needed: list[tuple[str, object]] = []
        for pos in deep_candidates:
            pid_s = str(pos.id)  # type: ignore[attr-defined]
            ed = cached_deep.get(pid_s)
            if ed:
                move_evals[pid_s] = _eval_entry_from_row(ed)
            else:
                deep_needed.append((pid_s, pos))

        if deep_needed:
            # Progress: these positions join the job's deep-pass total now.
            stats.deep_total += len(deep_needed)
            deep_done_here = 0
            # Same two-phase split as the inventory pass.
            try:
                deep_prefetch = await asyncio.gather(*[
                    orchestrator.prefetch_non_sf(  # type: ignore[attr-defined]
                        pos.fen_key,
                        settings.deep_depth,
                        ply=position_min_ply.get(pid_s),
                    )
                    for pid_s, pos in deep_needed
                ])
            except BaseException:
                # The game ends here: its positions leave the total again.
                stats.deep_total -= len(deep_needed)
                raise
            deep_sf: list[tuple[str, object]] = []
            for (pid_s, pos), res in zip(deep_needed, deep_prefetch):
                if res and _has_score(res):
                    _record_deep_eval(session, pos, pid_s, res, move_evals)
                    deep_done_here += 1
                    stats.deep_done += 1
                else:
                    deep_sf.append((pid_s, pos))
            await _maybe_write_progress(jid, stats, progress)

            for pid_s, pos in deep_sf:
                try:
                    result = await orchestrator.analyze_position(  # type: ignore[attr-defined]
                        pos.fen_key,
                        min_depth=settings.deep_depth,
                        game=game_token,
                        ply=position_min_ply.get(pid_s),
                        engine=pinned_engine,
                    )
                except Exception:
                    logger.exception("Deep analysis failed for %s", pos.fen_key)  # type: ignore[attr-defined]
                    failed_fen = pos.fen_key  # type: ignore[attr-defined]
                    break
                if not _has_score(result):
                    logger.warning("No deep score returned for %s", pos.fen_key)  # type: ignore[attr-defined]
                    failed_fen = pos.fen_key  # type: ignore[attr-defined]
                    break
                _record_deep_eval(session, pos, pid_s, result, move_evals)
                deep_done_here += 1
                stats.deep_done += 1
                await _maybe_write_progress(jid, stats, progress)
            if failed_fen is not None:
                # The positions this game won't get to leave the total, so
                # done can still reach total.
                stats.deep_total -= len(deep_needed) - deep_done_here
                await _maybe_write_progress(jid, stats, progress)
            await _write_pending_evals(session)
            await session.commit()

        if failed_fen is not None:
            return await _leave_unanalyzed(session, gid, jid, stats, f"deep pass failed at {failed_fen}")

        # Classify moves + motifs + endgame reach (shared with migration 2).
        classified = classify_game_moves(game.moves, game.user_color, move_evals)
        await replace_game_findings(
            session, game.id, [m.id for m in game.moves], classified, game.user_result,
        )

        # Accuracy per colour, stored with the classification (same routine
        # as the re-classify migrations).
        for column, value in classified.accuracy.items():
            setattr(game, column, value)
        game.analyzed_at = datetime.now(timezone.utc)
        stats.games_done += 1

        # Write stats + game result in same transaction
        await _write_job_progress(session, jid, stats)
        await _write_pending_evals(session)
        await session.commit()

    logger.info(
        "Game %d done (%d pos: %d cache, %d cloud, %d tb, %d engine)",
        stats.games_done, stats.analyzed,
        stats.cache_hits, stats.cloud_hits, stats.tablebase_hits, stats.engine_hits,
    )
    return True


async def _leave_unanalyzed(
    session: object,
    gid: uuid_mod.UUID,
    jid: uuid_mod.UUID,
    stats: _Stats,
    reason: str,
) -> bool:
    """Bail out of a game without classifying it. Already-recorded evals
    are committed (cache); ``analyzed_at`` stays NULL for a later retry."""
    stats.games_incomplete += 1
    logger.warning("Game %s left unanalyzed (will be retried): %s", gid, reason)
    await _write_job_progress(session, jid, stats)
    await _write_pending_evals(session)
    await session.commit()  # type: ignore[attr-defined]
    return False


async def _write_job_progress(session: object, jid: uuid_mod.UUID, stats: _Stats) -> None:
    job = (await session.execute(  # type: ignore[attr-defined]
        select(ImportJob).where(ImportJob.id == jid)
    )).scalar_one()
    job.analyzed_positions = stats.analyzed
    job.analyzed_games = stats.games_done
    # Don't overwrite total_positions — import side sets the real count
    job.cache_hits = stats.cache_hits
    job.cloud_hits = stats.cloud_hits
    job.tablebase_hits = stats.tablebase_hits
    job.engine_hits = stats.engine_hits
    job.deep_analyzed_positions = stats.deep_done
    job.deep_total_positions = stats.deep_total


async def _maybe_write_progress(
    jid: uuid_mod.UUID, stats: _Stats, progress: JobState,
) -> None:
    """Copy the deep-pass counters to the in-memory job state, and write the
    analysis counters to the job row mid-game, at most once per
    ``PROGRESS_WRITE_INTERVAL_S`` across all concurrent games.

    Uses its own short session and commits at once, so the game's session
    (which may hold evals not yet committed) is not touched and the SQLite
    write lock is held only for this one update. A failed write is logged
    and skipped: progress display must never stop an analysis.
    """
    progress.deep_done = stats.deep_done
    progress.deep_total = stats.deep_total
    now = time.monotonic()
    if now - stats.last_progress_write < PROGRESS_WRITE_INTERVAL_S:
        return
    # Claim the slot before awaiting, so concurrent games don't all write.
    stats.last_progress_write = now
    try:
        async with async_session() as session:
            await _write_job_progress(session, jid, stats)
            await session.commit()
    except Exception:
        logger.warning("Could not write job progress for %s", jid, exc_info=True)


def _has_score(result: dict[str, object] | None) -> bool:
    return bool(result) and (
        result.get("eval_cp") is not None or result.get("eval_mate") is not None  # type: ignore[union-attr]
    )


def _eval_entry_from_row(row: PositionEval) -> dict[str, object]:
    return {
        "eval_cp": row.eval_cp, "eval_mate": row.eval_mate,
        "best_move_uci": row.best_move_uci, "pv": row.pv,
        "engine": row.engine, "depth": row.depth,
    }


def _eval_entry_from_result(result: dict[str, object]) -> dict[str, object]:
    return {
        "eval_cp": result["eval_cp"], "eval_mate": result["eval_mate"],
        "best_move_uci": result["best_move_uci"],
        "pv": result.get("pv", ""),
        "engine": result["engine"], "depth": result["depth"],
    }


def _record_inventory_eval(
    session: object,
    pos: object,
    pid_s: str,
    result: dict[str, object],
    move_evals: dict[str, dict[str, object]],
    stats: _Stats,
) -> None:
    """Persist an inventory-pass eval row and update counters."""
    _queue_eval(session, dict(
        position_id=pos.id, engine=result["engine"], depth=result["depth"],  # type: ignore[attr-defined]
        eval_cp=result["eval_cp"], eval_mate=result["eval_mate"],
        best_move_uci=result["best_move_uci"], pv=result["pv"],
        nodes=result["nodes"], computed_at=result["computed_at"],
    ))
    move_evals[pid_s] = _eval_entry_from_result(result)
    engine_name = result["engine"]
    if engine_name == "lichess-cloud":
        stats.cloud_hits += 1
    elif engine_name == "lichess-tablebase":
        stats.tablebase_hits += 1
    else:
        stats.engine_hits += 1
    stats.analyzed += 1


def _record_forced_eval(
    session: object,
    pid_before: str,
    forced_uci: str,
    after: dict[str, object],
    move_evals: dict[str, dict[str, object]],
    stats: _Stats,
) -> None:
    """Persist the eval of a forced-move position, copied from the position
    after its only legal move, so it has its own cached row."""
    entry = forced_entry(after, forced_uci)
    _queue_eval(session, dict(
        position_id=uuid_mod.UUID(pid_before),
        engine=str(entry["engine"] or "forced-move"),
        depth=int(entry["depth"] or 0),  # type: ignore[call-overload]
        eval_cp=entry["eval_cp"], eval_mate=entry["eval_mate"],
        best_move_uci=forced_uci, pv=entry["pv"],
        nodes=0, computed_at=datetime.now(timezone.utc),
    ))
    move_evals[pid_before] = entry
    stats.analyzed += 1


def _record_deep_eval(
    session: object,
    pos: object,
    pid_s: str,
    result: dict[str, object],
    move_evals: dict[str, dict[str, object]],
) -> None:
    """Persist a deep-pass eval row. Does not bump stats — those positions
    were already counted in the inventory pass."""
    _queue_eval(session, dict(
        position_id=pos.id, engine=result["engine"], depth=result["depth"],  # type: ignore[attr-defined]
        eval_cp=result["eval_cp"], eval_mate=result["eval_mate"],
        best_move_uci=result["best_move_uci"], pv=result["pv"],
        nodes=result["nodes"], computed_at=result["computed_at"],
    ))
    move_evals[pid_s] = _eval_entry_from_result(result)


# Eval rows recorded on a game's session, written by ``_write_pending_evals``.
_PENDING_EVALS = "pending_position_evals"
_EVAL_VALUE_COLUMNS = ("eval_cp", "eval_mate", "best_move_uci", "pv", "nodes", "computed_at")


def _queue_eval(session: object, values: dict[str, object]) -> None:
    """Record an eval row on the game's session; it is written at the next
    ``_write_pending_evals``, right before the session commits (where the
    ORM used to flush the rows, so the SQLite write lock is taken no
    earlier than before)."""
    values.setdefault("id", uuid_mod.uuid4())
    session.info.setdefault(_PENDING_EVALS, []).append(values)  # type: ignore[attr-defined]


async def _write_pending_evals(session: object) -> None:
    """Upsert the recorded eval rows on ``(position_id, engine, depth)``
    (unique since migration 8). Two games analysed at the same time can
    evaluate the same position; the later write then replaces the values
    of the earlier one (the most recent eval wins) instead of failing."""
    rows = session.info.pop(_PENDING_EVALS, None)  # type: ignore[attr-defined]
    if not rows:
        return
    stmt = sqlite_insert(cast(Table, PositionEval.__table__))
    stmt = stmt.on_conflict_do_update(
        index_elements=["position_id", "engine", "depth"],
        set_={col: stmt.excluded[col] for col in _EVAL_VALUE_COLUMNS},
    )
    await session.execute(stmt, rows)  # type: ignore[attr-defined]
