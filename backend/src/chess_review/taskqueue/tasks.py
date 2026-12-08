"""Task definitions for import and analysis jobs."""

import asyncio
import logging
from collections import Counter
from contextlib import aclosing
import time
import uuid as uuid_mod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, cast

from sqlalchemy import ColumnElement, Table, and_, delete, func, or_, select, union, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from chess_review.analysis.game_classification import (
    classify_game_moves,
    forced_entry,
    has_eval,
    is_forced,
    missing_positions,
    replace_game_findings,
)
from chess_review.analytics.cache import insights_cache
from chess_review.config import settings
from chess_review.db import async_session, optimize_database
from chess_review.engine.analysis_orchestrator import TERMINAL_ENGINE
from chess_review.engine.stockfish_pool import EngineRejectedError, eval_engine_name
from chess_review.ingestion import pgn_parser
from chess_review.ingestion.chesscom import ChessComClient, Month, archive_month
from chess_review.ingestion.lichess import LichessClient
from chess_review.ingestion.pgn_parser import GameSkipped
from chess_review.ingestion.source import LICHESS, GameSource, SourceError, provider_name
from chess_review.models import (
    Game,
    GameMove,
    ImportJob,
    Player,
    PlayerAccount,
    Position,
    PositionEval,
)
from chess_review.taskqueue.manager import JobState
from chess_review.util.paths import data_location_hint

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

# ``ImportJob.kind`` values (NULL on old rows reads as an import).
JOB_IMPORT = "import"
JOB_RECOVERY = "recovery"
JOB_REANALYSIS = "reanalysis"

# Re-analysis modes (``reanalyze_with_current``): games analysed with a
# lower setting than the current one, or every analysed game by the
# current engine.
REANALYZE_LOWER = "lower"
REANALYZE_ENGINE = "engine"
REANALYZE_MODES = (REANALYZE_LOWER, REANALYZE_ENGINE)

# Eval sources that are not a local engine search: exact (checkmate or
# stalemate on the board, the tablebase) or Lichess's cloud. They count as
# current for every engine. A forced-move row ("forced-move", or the name of
# the engine whose eval it copies) is derived again whenever its game is.
ENGINE_INDEPENDENT_EVALS = (TERMINAL_ENGINE, "lichess-tablebase", "lichess-cloud")
NON_ENGINE_EVALS = frozenset({*ENGINE_INDEPENDENT_EVALS, "forced-move"})
EXACT_EVAL_DEPTH = 254


@dataclass(frozen=True)
class Refresh:
    """A game that already has an analysis is analysed again
    (``reanalyze_with_current``). Its old analysis stays in place until the
    new one is complete: the new evals are only written in the transaction
    that replaces the classification, and a game that fails or is cancelled
    keeps everything it had. ``engine``: only evals of this engine (and the
    engine-independent sources) count as cache; when the game is done, the
    other engines' rows of its positions are removed once no other game
    still rests on them (``_drop_superseded_evals``), so every reader (they
    take the deepest row) sees the new ones."""

    engine: str | None = None


def _incomplete_message(n: int, rejected: int = 0) -> str:
    """The job's note about games left unanalyzed. ``rejected`` of the ``n``
    stopped at a position Stockfish refused as invalid (it ends itself on
    one since version 19): those are named separately, since retrying them
    gives the same answer until the cause is fixed."""
    other = n - rejected
    parts: list[str] = []
    if other > 0:
        parts.append(
            f"{other} game(s) could not be fully analyzed (engine error) and were left "
            "unanalyzed; they will be retried on the next start."
        )
    if rejected > 0:
        parts.append(
            f"{rejected} game(s) contain a position Stockfish refused as invalid and "
            "were left unanalyzed; the position and the reason are in chess_review.log "
            f"in {data_location_hint()}."
        )
    return " ".join(parts)


def month_label(label: str) -> str:
    """A "YYYY/MM" archive month as the app shows a month: "MM-YYYY"
    (day-month-year order). Other labels are shown as they are."""
    month = archive_month(label)
    return f"{month[1]:02d}-{month[0]}" if month is not None else label


def _skipped_months_message(months: Sequence[str], source_name: str = "chess.com") -> str:
    return (
        f"{len(months)} month(s) could not be downloaded from {source_name} "
        f"({', '.join(month_label(m) for m in months)}); they will be retried on the next import."
    )


def stopped_download_message(source_name: str, stopped_at: datetime) -> str:
    """The job's note about a source read as one range (Lichess) whose
    download stopped part-way: the older games were not read, and the
    account's watermark stayed where it was."""
    return (
        f"The {source_name} download stopped at {stopped_at:%m-%Y}; "
        "the rest is fetched at the next import."
    )


# How each reason a game was not imported reads in the job's note.
_SKIP_PHRASES: dict[str, str] = {
    pgn_parser.SKIP_VARIANT: "in another chess variant",
    pgn_parser.SKIP_SETUP: "from a set-up starting position",
    pgn_parser.SKIP_ABORTED: "aborted or never started",
    pgn_parser.SKIP_UNREADABLE: "that could not be read",
    pgn_parser.SKIP_NOT_PLAYER: "without this player on either side",
}


def skipped_games_message(reasons: Counter[str], variants: Counter[str]) -> str | None:
    """The job's note about games that were not imported, e.g. "Skipped 3
    game(s) the analysis can't use: 2 in another chess variant (Chess960);
    1 from a set-up starting position." None when nothing was skipped."""
    total = sum(reasons.values())
    if not total:
        return None
    parts: list[str] = []
    for reason in pgn_parser.SKIP_REASONS:
        n = reasons.get(reason, 0)
        if not n:
            continue
        text = f"{n} {_SKIP_PHRASES[reason]}"
        if reason == pgn_parser.SKIP_VARIANT and variants:
            names = [name for name, _ in variants.most_common(3)]
            text += f" ({', '.join(names)}{', ...' if len(variants) > 3 else ''})"
        parts.append(text)
    return f"Skipped {total} game(s) the analysis can't use: {'; '.join(parts)}."


# One game the analysis can't use, per reason, as the end of "and it ...".
_SKIP_PHRASES_ONE: dict[str, str] = {
    pgn_parser.SKIP_VARIANT: "it is in another chess variant",
    pgn_parser.SKIP_SETUP: "it started from a set-up position",
    pgn_parser.SKIP_ABORTED: "it was aborted or never started",
    pgn_parser.SKIP_UNREADABLE: "it could not be read",
    pgn_parser.SKIP_NOT_PLAYER: "it does not have this player on either side",
}


def lichess_empty_account_message(
    username: str,
    skips: Counter[str],
    variants: Counter[str],
    *,
    played: int | None,
    uploaded: int | None,
) -> str:
    """The job's note for a Lichess account whose import stored no game
    (and none was stored before): what Lichess has, in plain words.
    ``skips``/``variants`` are the account's games the analysis can't use
    (the games the export returned); ``played`` and ``uploaded`` are the
    account's ``count.all`` and ``count.import``."""
    total = sum(skips.values())
    if total == 0:
        first = (
            f"Lichess has no games played by {username}." if played in (0, None)
            else f"Lichess has no finished games played by {username}."
        )
    elif total == 1:
        reason = next(r for r in pgn_parser.SKIP_REASONS if skips.get(r))
        phrase = _SKIP_PHRASES_ONE[reason]
        if reason == pgn_parser.SKIP_VARIANT and variants:
            phrase += f" ({next(iter(variants))})"
        first = (
            f"Lichess has 1 game played by {username}, and {phrase}, "
            "which the analysis can't use."
        )
    else:
        detail = (skipped_games_message(skips, variants) or "").split(": ", 1)[-1]
        first = (
            f"Lichess has {total} games played by {username}, and the analysis "
            f"can't use any of them: {detail}"
        )
    if not uploaded:
        return first
    if uploaded == 1:
        return (
            f"{first} The 1 game uploaded to Lichess for analysis is not a game "
            "played there and is not imported."
        )
    return (
        f"{first} The {uploaded} games uploaded to Lichess for analysis are not "
        "games played there and are not imported."
    )


def source_failure_message(provider: str, username: str, error: Exception) -> str:
    """The job's note about one account whose import stopped at its source
    (unknown or closed account, source unreachable); the other accounts'
    games were imported. ``error`` is a ``SourceError``, readable as it is."""
    return f"The import from {provider_name(provider)} ({username}) stopped: {error}"


def _job_notes(stats: "_Stats", *, include_incomplete: bool = True) -> list[str]:
    """The job's notes about problems (shown as "Finished, with a
    problem"). The informational ones are ``stats.info_notes``."""
    notes: list[str] = []
    if include_incomplete and stats.games_incomplete:
        notes.append(_incomplete_message(stats.games_incomplete, stats.games_rejected))
    notes.extend(stats.source_failures)
    notes.extend(stats.stopped_downloads)
    for source_name, months in stats.skipped_months_by_source.items():
        if months:
            notes.append(_skipped_months_message(months, source_name))
    skipped = skipped_games_message(stats.reported_skips, stats.reported_variants)
    if skipped:
        notes.append(skipped)
    return notes


# One import/reanalysis job at a time per player.
#
# Why this is enough to stop two jobs analyzing the same game at once: a game
# row only ever belongs to one player (the unique index is per player: a game
# between two followed players is stored once for each), the only code paths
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


def import_since(last_imported_at: datetime | None, *, full: bool) -> datetime | None:
    """Moment from which an import asks the source for games; ``None``
    means the whole history. chess.com reduces it to its month
    (:func:`import_since_month`), Lichess uses it as it is."""
    if full or last_imported_at is None:
        return None
    return _as_utc(last_imported_at) - _ARCHIVE_OVERLAP


def import_since_month(last_imported_at: datetime | None, *, full: bool) -> Month | None:
    """First archive month an import fetches; ``None`` means all of them."""
    start = import_since(last_imported_at, full=full)
    return None if start is None else (start.year, start.month)


def source_for(provider: str) -> GameSource:
    """The game source of an account's ``provider`` (chess.com unless it is
    Lichess: every player created before Lichess existed is chess.com)."""
    if provider == LICHESS:
        return LichessClient()
    return ChessComClient()


def import_watermark(now: datetime, skipped_months: Sequence[str]) -> datetime:
    """Value for ``PlayerAccount.last_imported_at`` after a completed import.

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
            kind=JOB_RECOVERY,
        )
        session.add(job)
        await session.commit()
        return job.id


def _lower_limit(column: Any, current: int) -> ColumnElement[bool]:
    """``column`` (a recorded limit where 0 means none) is below ``current``,
    or not known."""
    if current <= 0:
        return or_(column.is_(None), column != 0)
    return or_(column.is_(None), and_(column != 0, column < current))


def lower_setting_filter(values: dict[str, int]) -> ColumnElement[bool]:
    """Games whose analysis used a lower setting than ``values`` (the four
    analysis settings), or whose setting is not known: a lower inventory
    depth or deep depth, a lower node limit or a lower cap on deep
    positions (0 counts as no limit, the highest)."""
    return or_(
        Game.analysis_inventory_depth.is_(None),
        Game.analysis_inventory_depth < values["inventory_depth"],
        Game.analysis_deep_depth.is_(None),
        Game.analysis_deep_depth < values["deep_depth"],
        _lower_limit(Game.analysis_deep_nodes, values["deep_nodes"]),
        _lower_limit(Game.analysis_deep_max_positions, values["deep_max_positions"]),
    )


def current_analysis_values() -> dict[str, int]:
    return {
        "inventory_depth": settings.inventory_depth,
        "deep_depth": settings.deep_depth,
        "deep_nodes": settings.deep_nodes,
        "deep_max_positions": settings.deep_max_positions,
    }


def reanalysis_scope(
    player_id: uuid_mod.UUID, mode: str, values: dict[str, int],
) -> ColumnElement[bool]:
    """WHERE clause for the games a re-analysis in ``mode`` takes: the
    player's analysed games, for ``lower`` only those with a lower or
    unknown setting."""
    where = and_(Game.player_id == player_id, Game.analyzed_at.isnot(None))
    if mode == REANALYZE_LOWER:
        where = and_(where, lower_setting_filter(values))
    return where


async def create_job(player_id: uuid_mod.UUID, kind: str) -> uuid_mod.UUID:
    async with async_session() as session:
        job = ImportJob(player_id=player_id, status="pending", kind=kind)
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
        # "YYYY/MM" archive months that could not be downloaded, of every
        # account together, and per source (its name as shown in messages:
        # "chess.com", "Lichess"). Each account's watermark only reads its
        # own (``_import_account``).
        self.skipped_months: list[str] = []
        self.skipped_months_by_source: dict[str, list[str]] = {}
        # Notes about accounts whose import stopped at the source
        # (``source_failure_message``); the other accounts went on.
        self.source_failures: list[str] = []
        # Notes about a download read as one range that stopped part-way
        # (``stopped_download_message``; Lichess).
        self.stopped_downloads: list[str] = []
        # Notes that inform without reporting a problem: a Lichess account
        # without a game the analysis can use
        # (``lichess_empty_account_message``).
        self.info_notes: list[str] = []
        # Games not imported, per reason (``pgn_parser.SKIP_REASONS``), and
        # the variants among them. ``reported_*`` only count the games that
        # ended after the previous import (all of them in a first or full
        # import): the overlap re-read on every import must not report the
        # same game again each time the app opens.
        self.skipped_games: Counter[str] = Counter()
        self.reported_skips: Counter[str] = Counter()
        self.reported_variants: Counter[str] = Counter()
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
        # Of those, the games that stopped at a position the engine refused
        # as invalid (``EngineRejectedError``), and those positions.
        self.games_rejected = 0
        self.rejected_positions: set[str] = set()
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
    running in parallel with the remaining import. The games come from
    each of the player's accounts (``PlayerAccount``: chess.com and/or
    Lichess), one after the other, in this one job. ``full`` re-reads the
    whole history instead of only what is new since each account's last
    import.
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
                _import_games(pid, jid, stats, progress, game_queue, full=full),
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
                pid, jid, stats, progress, game_queue, full=full, queue_existing=False,
            )

        # Mark complete
        async with async_session() as session:
            job = (await session.execute(select(ImportJob).where(ImportJob.id == jid))).scalar_one()
            if analysis_enabled:
                job.status = "done"
                problems = _job_notes(stats)
                job.error = " ".join([*problems, *stats.info_notes]) or None
                # Only notes that inform: a finish without a warning. Kept
                # in memory (``JobState``); no column holds it.
                progress.note_is_info = bool(stats.info_notes) and not problems
            else:
                # A skipped analysis ends as failed with an explicit reason
                # rather than as a plain "done", so the UI shows why.
                job.status = "failed"
                job.error = " ".join([
                    ENGINE_UNAVAILABLE_MESSAGE.format(n=stats.imported),
                    *_job_notes(stats, include_incomplete=False),
                    *stats.info_notes,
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
        # New games and moves can change which plan is best; refresh the
        # planner statistics where they are missing or stale (cheap).
        await optimize_database()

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


REANALYSIS_KEPT_MESSAGE = (
    "{n} game(s) could not be re-analyzed (engine error) and keep their previous "
    "analysis; the details are in chess_review.log in "
    # A template for str.format: braces in a folder name must stay literal.
    + data_location_hint().replace("{", "{{").replace("}", "}}") + "."
)


async def reanalyze_with_current(
    player_id: str,
    *,
    sf_pool: object,
    progress: JobState,
    job_id: str,
    mode: str = REANALYZE_LOWER,
) -> None:
    """Analyse the player's already analysed games again with the current
    settings: ``lower`` takes the games whose recorded setting is lower than
    the current one or not known (``lower_setting_filter``), ``engine`` takes
    every analysed game and lets only the current engine's evals count (an
    older engine's evals are searched again and then removed).

    Each game keeps its previous analysis until the new one is complete
    (``Refresh``); a cancel or an engine failure leaves the games that were
    not finished exactly as they were. Notes, bookmarks, practice attempts
    and daily sets are never touched (the moves are updated in place). The
    job is not resumed after a restart: the games keep ``analyzed_at``, so
    the startup recovery leaves them alone.
    """
    pid = uuid_mod.UUID(player_id)
    jid = uuid_mod.UUID(job_id)
    if mode not in REANALYZE_MODES:
        raise ValueError(f"Unknown re-analysis mode: {mode}")
    if not getattr(sf_pool, "available", False):
        await _finish_job(jid, "failed", ENGINE_UNAVAILABLE_REANALYSIS_MESSAGE)
        return
    engine = (
        eval_engine_name(getattr(sf_pool, "engine_name", None))
        if mode == REANALYZE_ENGINE else None
    )
    async with _player_lock(pid):
        # The settings at the moment the job starts choose the games.
        where = reanalysis_scope(pid, mode, current_analysis_values())
        await _reanalyze_locked(pid, jid, sf_pool, progress, where=where, refresh=Refresh(engine))
    insights_cache.clear()


async def _reanalyze_locked(
    pid: uuid_mod.UUID,
    jid: uuid_mod.UUID | None,
    sf_pool: object,
    progress: JobState,
    *,
    where: ColumnElement[bool] | None = None,
    refresh: Refresh | None = None,
) -> None:
    """Analyse the games ``where`` selects (default: the player's games
    without analysis) on the job ``jid`` (created when None)."""
    stats = _Stats()
    game_queue: asyncio.Queue[str] = asyncio.Queue()
    if where is None:
        where = and_(Game.player_id == pid, Game.analyzed_at.is_(None))

    async with async_session() as session:
        game_ids = (await session.execute(
            select(Game.id).where(where).order_by(Game.played_at.desc())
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
            job = ImportJob(player_id=pid, kind=JOB_RECOVERY)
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
        if refresh is None:
            await _analyze_from_queue(pid, jid, sf_pool, stats, progress, game_queue)
        else:
            await _analyze_from_queue(
                pid, jid, sf_pool, stats, progress, game_queue, refresh=refresh,
            )
        async with async_session() as session:
            job = (await session.execute(
                select(ImportJob).where(ImportJob.id == jid)
            )).scalar_one()
            job.status = "done"
            job.completed_at = datetime.now(timezone.utc)
            job.analyzed_games = stats.games_done
            job.analyzed_positions = stats.analyzed
            job.cache_hits = stats.cache_hits
            job.cloud_hits = stats.cloud_hits
            job.tablebase_hits = stats.tablebase_hits
            job.engine_hits = stats.engine_hits
            job.deep_analyzed_positions = stats.deep_done
            job.deep_total_positions = stats.deep_total
            if stats.games_incomplete:
                job.error = (
                    REANALYSIS_KEPT_MESSAGE.format(n=stats.games_incomplete)
                    if refresh is not None
                    else _incomplete_message(stats.games_incomplete, stats.games_rejected)
                )
            await session.commit()
        await optimize_database()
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


@dataclass(frozen=True)
class ImportAccount:
    """One account of a player as an import reads it (a snapshot of its
    ``PlayerAccount`` row)."""

    id: uuid_mod.UUID
    provider: str
    username: str
    last_imported_at: datetime | None


async def load_accounts(session: AsyncSession, pid: uuid_mod.UUID) -> list[ImportAccount]:
    """The player's accounts, oldest first (the first one is the player's
    first source). A player without any (written by an older version of
    the app after migration 20 had run) gets the account its own row
    names, unless another player has that account by now. The caller
    commits."""
    rows = list((await session.execute(
        select(PlayerAccount)
        .where(PlayerAccount.player_id == pid)
        .order_by(PlayerAccount.created_at, PlayerAccount.id)
    )).scalars().all())
    if not rows:
        player = await session.get(Player, pid)
        if player is None:
            return []
        taken = (await session.execute(
            select(PlayerAccount.id).where(
                PlayerAccount.provider == player.provider,
                PlayerAccount.username_lower == player.username_lower,
            )
        )).first()
        if taken is not None:
            logger.warning(
                "Player %s has no account, and its %s account belongs to another player",
                pid, provider_name(player.provider),
            )
            return []
        account = PlayerAccount(
            player_id=pid, provider=player.provider, username=player.username,
            username_lower=player.username_lower, last_imported_at=player.last_imported_at,
            created_at=player.created_at or datetime.now(timezone.utc),
        )
        session.add(account)
        await session.flush()
        logger.info(
            "Player %s had no account; added its %s account", pid, provider_name(player.provider),
        )
        rows = [account]
    return [
        ImportAccount(a.id, a.provider, a.username, a.last_imported_at) for a in rows
    ]


async def sync_player_with_accounts(session: AsyncSession, pid: uuid_mod.UUID) -> None:
    """Keep the fields of the player row that mirror its accounts in step
    (``PlayerAccount`` is authoritative): ``provider``/``username`` name one
    of its accounts (the one they named, with that account's current
    casing; else the oldest account), and ``last_imported_at`` is the latest
    watermark of any account. Nothing changes for a player without
    accounts. The caller commits."""
    player = await session.get(Player, pid)
    if player is None:
        return
    accounts = list((await session.execute(
        select(PlayerAccount)
        .where(PlayerAccount.player_id == pid)
        .order_by(PlayerAccount.created_at, PlayerAccount.id)
    )).scalars().all())
    if not accounts:
        return
    named = next(
        (a for a in accounts
         if a.provider == player.provider and a.username_lower == player.username_lower),
        accounts[0],
    )
    if (player.provider, player.username, player.username_lower) != (
        named.provider, named.username, named.username_lower,
    ):
        player.provider = named.provider
        player.username = named.username
        player.username_lower = named.username_lower
    marks = [_as_utc(a.last_imported_at) for a in accounts if a.last_imported_at is not None]
    latest = max(marks) if marks else None
    current = _as_utc(player.last_imported_at) if player.last_imported_at is not None else None
    if latest != current:
        player.last_imported_at = latest


async def _import_games(
    pid: uuid_mod.UUID,
    jid: uuid_mod.UUID,
    stats: _Stats,
    progress: JobState,
    game_queue: asyncio.Queue[str],
    *,
    full: bool = False,
    queue_existing: bool = True,
) -> None:
    """Download and import the games of every account of the player,
    pushing IDs to the analysis queue.

    With ``queue_existing`` every stored game of this player that still has
    no analysis (``analyzed_at`` NULL) is queued first — whether or not its
    month is fetched again — so an import also retries failed analyses.
    Then each account is imported in turn (``_import_account``), through
    its own source (``source_for``): its own username, watermark and casing.
    An account linked while this runs is imported too, as long as the
    downloads have not finished. The counters on ``stats`` cover all
    accounts together.

    An account whose source fails before or while listing its games (an
    unknown or closed account, the source unreachable, a lasting Lichess
    rate limit: ``SourceError``)
    does not stop the others: what was imported stays, the account's
    watermark does not move, and the job gets a note
    (``source_failure_message``). When every account failed that way the
    error is raised (the job fails): the one error for a single account,
    their notes together for several. Anything else (a cancel, a bug)
    stops the import at once.
    """
    try:
        async with async_session() as session:
            unanalyzed: list[uuid_mod.UUID] = []
            if queue_existing:
                unanalyzed = list((await session.execute(
                    select(Game.id).where(
                        Game.player_id == pid,
                        Game.analyzed_at.is_(None),
                    ).order_by(Game.played_at.desc())
                )).scalars().all())

            stats.total_games = len(unanalyzed)
            progress.total_items = stats.total_games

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

            done: set[uuid_mod.UUID] = set()
            failures: list[SourceError] = []
            while True:
                accounts = [a for a in await load_accounts(session, pid) if a.id not in done]
                await session.commit()
                if not accounts:
                    break
                for account in accounts:
                    done.add(account.id)
                    client = source_for(account.provider)
                    try:
                        await _import_account(
                            session, pid, jid, account, client, stats, progress, game_queue,
                            full=full,
                        )
                    except SourceError as e:
                        await session.rollback()
                        logger.warning(
                            "Import from %s for %s stopped: %s",
                            provider_name(account.provider), account.username, e,
                        )
                        failures.append(e)
                        stats.source_failures.append(
                            source_failure_message(account.provider, account.username, e)
                        )
                    finally:
                        # No "waiting for Lichess" left on the card after
                        # the account (finished, failed or cancelled).
                        progress.waiting_source = progress.waiting_until = None
                        await client.close()

            if done and len(failures) == len(done):
                if len(failures) == 1:
                    raise failures[0]
                raise SourceError(" ".join(stats.source_failures))
    finally:
        # Signal analysis that import is done
        await game_queue.put(_SENTINEL)


async def _import_account(
    session: AsyncSession,
    pid: uuid_mod.UUID,
    jid: uuid_mod.UUID,
    account: ImportAccount,
    client: GameSource,
    stats: _Stats,
    progress: JobState,
    game_queue: asyncio.Queue[str],
    *,
    full: bool = False,
) -> None:
    """Import the games of one account of the player through ``client``
    (its source), pushing IDs to the analysis queue.

    Only the games since the account's previous import are fetched (all of
    them for a first or ``full`` import). They are imported one batch at a
    time, newest first, as the source's ``iter_batches`` hands them out (a
    chess.com month, a chunk of a Lichess month), so the raw JSON of the
    whole history is never in memory at once. ``total_games`` therefore
    grows batch by batch: it counts the games found so far plus the stored
    games queued up front.

    Games that are already stored for this player from this source are
    recognised by their id at the source without parsing their PGN, and are
    not queued again. Games the analysis can't use (another variant, a
    set-up position, an aborted or unreadable game) are skipped and counted
    per reason.

    The account's ``last_imported_at`` is only advanced when this function
    runs to the end. chess.com: it stays at or before the oldest of *its*
    months that could not be downloaded. Lichess reads one range newest
    first; when that download stopped part-way (a batch with
    ``stopped_at``) everything older was not read, so the watermark does
    not move at all (a first import stays a first import, an incremental
    one starts from the same moment again) and the job gets a note
    (``stopped_download_message``). The player row follows
    (``sync_player_with_accounts``).

    A Lichess account whose first or full import stores no game, with none
    stored before, gets an informational note saying what Lichess has
    (``lichess_empty_account_message``) instead of the general note about
    skipped games. While the Lichess client sits out a rate-limit pause the
    job's ``progress`` says until when (``waiting_until``).
    """
    provider = account.provider
    username = account.username
    source = provider_name(provider)

    def show_wait(until: datetime | None) -> None:
        progress.waiting_source = source if until is not None else None
        progress.waiting_until = until

    if isinstance(client, LichessClient):
        client.on_wait = show_wait
    previous_import = (
        None if full or account.last_imported_at is None
        else _as_utc(account.last_imported_at)
    )
    since = import_since(account.last_imported_at, full=full)
    logger.info(
        "Fetching %s games for %s (%s)", source, username,
        "whole history" if since is None else f"since {since:%Y-%m-%d %H:%M} UTC",
    )

    BATCH = 25
    games_since_stats = 0
    casing = _CasingSync(account.id)
    fetched = 0
    new_before = stats.new_games
    skipped_before = sum(stats.skipped_games.values())
    seen: set[str] = set()
    skipped_months: list[str] = []
    # Where a download read as one range stopped (Lichess), if it did.
    stopped_at: datetime | None = None
    # This account's reported skips are the difference from these.
    reported_before = Counter(stats.reported_skips)
    variants_before = Counter(stats.reported_variants)

    # aclosing: when the import stops early (cancelled), the batches
    # still downloading ahead are stopped at once.
    async with aclosing(client.iter_batches(username, since)) as batches:
        async for batch in batches:
            if batch.games is None:
                if batch.stopped_at is not None:
                    stopped_at = (
                        batch.stopped_at if stopped_at is None
                        else min(stopped_at, batch.stopped_at)
                    )
                    continue
                if batch.label not in skipped_months:
                    skipped_months.insert(0, batch.label)  # oldest first
                    stats.skipped_months.insert(0, batch.label)
                    stats.skipped_months_by_source.setdefault(source, []).insert(0, batch.label)
                continue
            fetched += len(batch.games)
            # Recognise stored games by id (no PGN parsing), for this
            # player: the unique index is (player_id, provider,
            # provider_game_id), so a game between two followed
            # players is stored for each of them.
            game_ids = [client.game_id(raw) for raw in batch.games]
            stored_ids = await _stored_game_ids(session, pid, provider, game_ids)
            new_raw: list[dict[str, Any]] = []
            for raw, gid_str in zip(batch.games, game_ids):
                if gid_str in stored_ids or gid_str in seen:
                    continue
                seen.add(gid_str)
                new_raw.append(raw)
            stats.total_games += len(new_raw)
            progress.total_items = stats.total_games

            for raw in new_raw:
                game_id = await _store_game(
                    session, pid, username, raw, stats, casing,
                    client=client, provider=provider,
                    previous_import=previous_import,
                )
                if game_id is None:
                    # Skipped (see _store_game): drop it from the
                    # total so the download step can reach 100%.
                    stats.total_games -= 1
                    progress.total_items = stats.total_games
                    continue
                progress.completed_items = stats.imported
                # Commit per game so the SQLite write lock is released
                # quickly, then hand the game to analysis.
                await session.commit()
                await game_queue.put(str(game_id))
                games_since_stats += 1

                if games_since_stats >= BATCH:
                    await _write_import_progress(session, pid, jid, stats)
                    await session.commit()
                    logger.info("Imported %d/%d games", stats.imported, stats.total_games)
                    games_since_stats = 0

    new_games = stats.new_games - new_before
    skipped_total = sum(stats.skipped_games.values()) - skipped_before
    logger.info(
        "%d fetched %s games: %d new, %d skipped, %d already stored",
        fetched, source, new_games, skipped_total, fetched - new_games - skipped_total,
    )
    if skipped_total:
        logger.info(
            "Skipped games for %s: %s", username,
            ", ".join(f"{k} {v}" for k, v in sorted(stats.skipped_games.items())),
        )

    if stopped_at is not None:
        stats.stopped_downloads.append(stopped_download_message(source, stopped_at))
    elif (
        isinstance(client, LichessClient) and previous_import is None
        and not skipped_months and new_games == 0
        and not await _has_games(session, pid, provider)
    ):
        # Nothing to analyse from this account: say what Lichess has. This
        # note explains the account's skipped games itself.
        account_skips = stats.reported_skips - reported_before
        account_variants = stats.reported_variants - variants_before
        stats.info_notes.append(lichess_empty_account_message(
            username, account_skips, account_variants,
            played=client.played_games, uploaded=client.uploaded_games,
        ))
        stats.reported_skips -= account_skips
        stats.reported_variants -= account_variants

    # Final update. Reaching this line means the import was not
    # aborted, so the watermark may move (not after a stopped download:
    # the games older than where it stopped were not read).
    await _write_import_progress(session, pid, jid, stats)
    progress.total_items = stats.total_games
    row = await session.get(PlayerAccount, account.id)
    if row is not None and stopped_at is None:
        row.last_imported_at = import_watermark(datetime.now(timezone.utc), skipped_months)
    await sync_player_with_accounts(session, pid)
    await session.commit()
    if stopped_at is not None:
        logger.warning(
            "The %s download for %s stopped at %s UTC; the watermark stays",
            source, username, f"{stopped_at:%Y-%m-%d %H:%M}",
        )
    if skipped_months:
        logger.warning(
            "Import from %s for %s skipped %d month(s): %s",
            source, username, len(skipped_months), ", ".join(skipped_months),
        )
    logger.info(
        "Import from %s complete for %s: %d new game(s)", source, username, new_games,
    )


class _CasingSync:
    """Whether the account's stored username casing was already checked
    against the first game parsed in this import (``account_id``: the
    account whose name it is)."""

    def __init__(self, account_id: uuid_mod.UUID | None = None) -> None:
        self.account_id = account_id
        self.done = False


def _record_skip(
    stats: _Stats,
    client: GameSource,
    raw: dict[str, Any],
    skipped: GameSkipped,
    previous_import: datetime | None,
) -> None:
    """Count a game that was not imported. It is reported on the job only
    when it ended after the previous import (or the time is unknown), so
    the overlap an incremental import re-reads is not reported again."""
    stats.skipped_games[skipped.reason] += 1
    ended = client.game_time(raw)
    if previous_import is None or ended is None or ended >= previous_import:
        stats.reported_skips[skipped.reason] += 1
        if skipped.reason == pgn_parser.SKIP_VARIANT and skipped.detail:
            stats.reported_variants[skipped.detail] += 1
    logger.debug("Skipped game %s: %s", client.game_id(raw), skipped)


async def _store_game(
    session: AsyncSession,
    pid: uuid_mod.UUID,
    username: str,
    raw: dict[str, Any],
    stats: _Stats,
    casing: _CasingSync,
    *,
    client: GameSource,
    provider: str,
    previous_import: datetime | None = None,
) -> uuid_mod.UUID | None:
    """Parse one raw game of the player's source and add it (positions,
    game, moves) to the session, uncommitted. Returns the new game's id, or
    None when the game is skipped (counted in ``stats``). A game that can't
    be parsed never fails the import."""
    try:
        parsed = client.parse_game(raw, username)
    except GameSkipped as skipped:
        _record_skip(stats, client, raw, skipped, previous_import)
        return None
    except Exception as e:  # a bug or a shape nobody expected: skip, don't fail
        logger.exception("Could not parse game %s", client.game_id(raw))
        _record_skip(
            stats, client, raw,
            GameSkipped(pgn_parser.SKIP_UNREADABLE, type(e).__name__), previous_import,
        )
        return None

    # The first game we successfully parse carries the account's canonical
    # casing at the source in its [White]/[Black] header. If the stored
    # account was created from a lowercase typed username, sync it to the
    # canonical form for display (and the player row with it when it names
    # this account).
    if not casing.done:
        casing.done = True
        target_lower = username.lower()
        canonical: str | None = None
        if parsed["white_username"].lower() == target_lower:
            canonical = parsed["white_username"]
        elif parsed["black_username"].lower() == target_lower:
            canonical = parsed["black_username"]
        if canonical and canonical != username and casing.account_id is not None:
            account = await session.get(PlayerAccount, casing.account_id)
            if account is not None and account.username != canonical:
                logger.info(
                    "Syncing account username casing: %s -> %s",
                    account.username, canonical,
                )
                account.username = canonical
                await sync_player_with_accounts(session, pid)
                await session.commit()

    # Distinct positions referenced by this game's moves. Matches what
    # _analyze_single_game iterates over (union of before/after ids per game).
    game_unique_positions = len(
        {m["position_before_fen_key"] for m in parsed["moves"]}
        | {m["position_after_fen_key"] for m in parsed["moves"]}
    )

    # One bulk SELECT for all unique fen_keys in this game, then a single
    # add_all + flush for the misses.
    unique_pos: dict[str, int] = {}
    for pos_data in parsed["positions"]:
        fk = pos_data["fen_key"]
        if fk not in unique_pos:
            unique_pos[fk] = pos_data["material"]

    position_map: dict[str, Position] = {}
    if unique_pos:
        existing_rows = (await session.execute(
            select(Position).where(Position.fen_key.in_(list(unique_pos.keys())))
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
        player_id=pid, provider=provider,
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
        termination=parsed.get("termination"),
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
            time_spent_ms=move_data.get("time_spent_ms"),
            is_user_move=move_data["is_user_move"],
        ))

    stats.imported += 1
    stats.new_games += 1
    stats.imported_positions += game_unique_positions
    return game.id


async def _has_games(session: AsyncSession, pid: uuid_mod.UUID, provider: str) -> bool:
    """Whether the player has any game from ``provider``."""
    return (await session.execute(
        select(Game.id).where(Game.player_id == pid, Game.provider == provider).limit(1)
    )).first() is not None


async def _stored_game_ids(
    session: AsyncSession, pid: uuid_mod.UUID, provider: str, game_ids: Sequence[str],
) -> set[str]:
    """The subset of ``provider_game_id``s already stored for this player
    (the same game of another followed player does not count)."""
    unique = list(dict.fromkeys(game_ids))
    found: set[str] = set()
    for i in range(0, len(unique), _CHUNK):
        rows = (await session.execute(
            select(Game.provider_game_id).where(
                Game.player_id == pid,
                Game.provider == provider,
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
    *,
    refresh: Refresh | None = None,
) -> None:
    """Consume game IDs from the queue and analyze them.

    Runs up to ``sf_pool.pool_size`` games concurrently. Each game pins one
    Stockfish engine for its lifetime so positions of that game flow serially
    through the same engine — keeping the transposition table warm across
    moves that share most of their search tree. ``refresh``: the games
    already have an analysis and get a new one (see ``Refresh``).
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
                gid, jid, pinned_engine, orchestrator, stats, progress, refresh=refresh,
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
    *,
    refresh: Refresh | None = None,
) -> bool:
    """Analyze a single game: eval positions, classify moves, update DB.

    Pins one Stockfish engine for the duration of the game. Non-SF lookups
    (no legal moves, tablebase, Lichess cloud) run concurrently per position,
    once per position; local SF runs serially on the pinned engine in game
    order so the transposition table stays hot across positions.

    Two passes: the inventory pass evaluates every position at
    ``inventory_depth``; the deep pass re-evaluates the positions of the
    critical moves (``analysis/deep_pass.py``) at ``deep_depth``, each search
    capped at ``deep_nodes``. A forced-move position is never searched: it
    takes the eval of the position after its only move.

    No database connection is held while the engine works: the read
    transaction ends before the inventory searches, and the evals are
    written right before each commit.

    Returns ``True`` when the game ends up analyzed. If any position cannot
    be evaluated (inventory or deep pass, including a search that runs past
    ``search_timeout_s``), the evals that did succeed are committed as cache,
    but the game is NOT classified and ``analyzed_at`` stays NULL so the
    startup recovery retries it — a missing eval must never be stored as if
    it were 0.00.

    ``refresh``: the game already has an analysis and is analysed again with
    the current settings (and, with ``refresh.engine``, by the current
    engine only). Nothing is written until the new analysis is complete;
    then the evals, the classification and ``analyzed_at`` change in one
    transaction. A failure or a cancel leaves the old analysis as it was.
    The settings the analysis used are recorded on the game either way
    (``Game.analysis_*``).
    """
    from chess_review.analysis.deep_pass import (
        select_deep_positions,
        select_followup_positions,
    )

    # The settings this game is analysed with, recorded on it at the end.
    # (They are read again below; a change saved mid-game is rare and only
    # makes the record slightly off for that one game.)
    used = {
        "analysis_inventory_depth": settings.inventory_depth,
        "analysis_deep_depth": settings.deep_depth,
        "analysis_deep_nodes": settings.deep_nodes,
        "analysis_deep_max_positions": settings.deep_max_positions,
    }

    async with async_session() as session:
        if refresh is not None:
            session.info[_DEFER_EVALS] = True
        game = (await session.execute(
            select(Game).where(Game.id == gid)
            .options(
                selectinload(Game.moves).selectinload(GameMove.position_before),
                selectinload(Game.moves).selectinload(GameMove.position_after),
            )
        )).scalar_one()

        # Skip if already analyzed (a re-analysis does it again)
        if game.analyzed_at is not None and refresh is None:
            stats.games_done += 1
            return True

        stats.games_started += 1
        logger.info("Analyzing game %d (%s)", stats.games_started, game.id)
        move_evals: dict[str, dict[str, object]] = {}

        # Collect unique positions for this game (preserving game order, position_before first).
        # Also record the earliest ply each position appears at — used to skip
        # Lichess cloud lookups past the opening where cloud rarely has hits.
        unique_positions: list[Position] = []
        pos_by_id: dict[str, Position] = {}
        position_min_ply: dict[str, int] = {}
        for move in game.moves:
            before_ply = max(0, move.ply - 1)
            after_ply = move.ply
            for pos, ply in ((move.position_before, before_ply), (move.position_after, after_ply)):
                pos_id_str = str(pos.id)
                prev_ply = position_min_ply.get(pos_id_str)
                if prev_ply is None or ply < prev_ply:
                    position_min_ply[pos_id_str] = ply
                if pos_id_str in pos_by_id:
                    continue
                pos_by_id[pos_id_str] = pos
                unique_positions.append(pos)

        # Bulk cache lookup — one query, best usable row per position.
        cached = await _cached_evals(
            session, [pos.id for pos in unique_positions],
            engine=refresh.engine if refresh is not None else None,
        )
        # End the read transaction now: the connection goes back to the pool
        # while the engine works (loaded rows stay usable, expire_on_commit
        # is off; the evals are written right before the next commit).
        await session.commit()

        uncached: list[tuple[str, Position]] = []
        for pos in unique_positions:
            pos_id_str = str(pos.id)
            existing = cached.get(pos_id_str)
            if existing:
                move_evals[pos_id_str] = existing
                stats.cache_hits += 1
                stats.analyzed += 1
            else:
                uncached.append((pos_id_str, pos))

        stats.total_positions += len(unique_positions)

        # Forced moves: a position with exactly one legal move has the eval
        # of the position after that move (the mover has no choice), so it
        # is never searched; its eval is filled in from the after-position
        # once that one has an eval.
        forced = _forced_moves(game.moves)
        forced_skip = {pid_s for pid_s, _ in uncached if pid_s in forced}
        if forced_skip:
            uncached = [(pid_s, pos) for pid_s, pos in uncached if pid_s not in forced_skip]

        game_token = str(gid)
        timeout = settings.search_timeout_s
        failed_fen: str | None = None
        # Positions offered to the tablebase/cloud in this run: the deep pass
        # doesn't ask the cloud about them again (same answer, and a second
        # miss would count twice towards the cloud's miss budget).
        prefetched: set[str] = set()
        if uncached:
            prefetch_results = await asyncio.gather(*[
                orchestrator.prefetch_non_sf(  # type: ignore[attr-defined]
                    pos.fen_key,
                    settings.inventory_depth,
                    ply=position_min_ply.get(pid_s),
                )
                for pid_s, pos in uncached
            ])
            prefetched.update(pid_s for pid_s, _ in uncached)
            sf_needed: list[tuple[str, Position]] = []
            for (pid_s, pos), res in zip(uncached, prefetch_results):
                if res and _has_score(res):
                    _record_inventory_eval(session, pos, pid_s, res, move_evals, stats)
                else:
                    sf_needed.append((pid_s, pos))

            # Serial SF on pinned engine; positions are in game order so TT
            # entries from move N help the search at move N+1.
            failed_fen = await _inventory_search(
                session, sf_needed, orchestrator, pinned_engine, game_token,
                position_min_ply, move_evals, stats, jid, progress, timeout,
            )

        if failed_fen is None and forced_skip:
            _fill_forced(session, game.moves, forced, forced_skip, move_evals, stats=stats)
            # A cycle of forced moves (theoretically possible in a
            # repetition) never gets an eval this way: search those.
            leftover = [(p, pos_by_id[p]) for p in forced_skip if not has_eval(move_evals.get(p))]
            if leftover:
                failed_fen = await _inventory_search(
                    session, leftover, orchestrator, pinned_engine, game_token,
                    position_min_ply, move_evals, stats, jid, progress, timeout,
                )

        # Commit (not just flush) so the SQLite write lock is released
        # before the slow deep pass below; otherwise concurrent imports
        # block. Evals that succeeded are kept as cache even if the game fails.
        await _write_pending_evals(session)
        await session.commit()

        if failed_fen is not None:
            return await _leave_unanalyzed(
                session, gid, jid, stats, f"inventory pass failed at {failed_fen}",
                rejected=failed_fen in stats.rejected_positions,
            )

        missing = missing_positions(game.moves, move_evals)
        if missing:
            return await _leave_unanalyzed(
                session, gid, jid, stats, f"{len(missing)} position(s) without evaluation",
            )

        def deep_done(pid_s: str) -> bool:
            return _deep_enough(move_evals[pid_s])

        # What the deep pass would want without its cap and without the
        # cache (only exact evals need nothing): recorded on the game, so
        # the Settings page can estimate the work of a setting.
        wanted = select_deep_positions(
            game.moves, move_evals,
            trigger_win_pct=settings.deep_trigger_win_pct,
            missed_tactic_max=settings.missed_tactic_max_per_game,
            max_positions=0,
            is_done=lambda p: _is_exact(move_evals[p]),
            forced=forced,
        )
        used["analysis_deep_wanted"] = len(wanted.positions)

        selection = select_deep_positions(
            game.moves, move_evals,
            trigger_win_pct=settings.deep_trigger_win_pct,
            missed_tactic_max=settings.missed_tactic_max_per_game,
            max_positions=settings.deep_max_positions,
            is_done=deep_done,
            forced=forced,
        )
        if selection.skipped_moves:
            logger.info(
                "Game %s: deep pass capped at %d position(s); %d candidate move(s) left at inventory depth",
                gid, settings.deep_max_positions, selection.skipped_moves,
            )
        deep_searched = len(selection.positions)
        ctx = _DeepContext(
            session=session, orchestrator=orchestrator, pinned_engine=pinned_engine,
            game_token=game_token, position_min_ply=position_min_ply, pos_by_id=pos_by_id,
            prefetched=prefetched, moves=game.moves, forced=forced, move_evals=move_evals,
            stats=stats, jid=jid, progress=progress, timeout=timeout,
        )
        failed_fen = await _deep_round(ctx, selection)
        if failed_fen is None and selection.positions:
            # One follow-up round for the neighbours of what was just
            # searched (see ``select_followup_positions``), within what is
            # left of the per-game cap.
            left = 0
            if settings.deep_max_positions > 0:
                left = settings.deep_max_positions - deep_searched
            if settings.deep_max_positions <= 0 or left > 0:
                followup = select_followup_positions(
                    game.moves, move_evals,
                    trigger_win_pct=settings.deep_trigger_win_pct,
                    max_positions=left, is_done=deep_done, forced=forced,
                )
                deep_searched += len(followup.positions)
                failed_fen = await _deep_round(ctx, followup)
        if deep_searched:
            await _write_pending_evals(session)
            await session.commit()

        if failed_fen is not None:
            return await _leave_unanalyzed(
                session, gid, jid, stats, f"deep pass failed at {failed_fen}",
                rejected=failed_fen in stats.rejected_positions,
            )

        # Classify moves + motifs + endgame reach (shared with migration 2).
        classified = classify_game_moves(game.moves, game.user_color, move_evals)
        await replace_game_findings(
            session, game.id, [m.id for m in game.moves], classified, game.user_result,
        )

        # Accuracy per colour, stored with the classification (same routine
        # as the re-classify migrations).
        for column, value in classified.accuracy.items():
            setattr(game, column, value)
        used["analysis_engine"] = _main_engine(move_evals)
        for column, value in used.items():
            setattr(game, column, value)
        game.analyzed_at = datetime.now(timezone.utc)
        stats.games_done += 1

        # Write stats + game result in same transaction (for a re-analysis
        # also every eval it made, and only now).
        await _write_job_progress(session, jid, stats)
        await _write_pending_evals(session, final=True)
        if refresh is not None and refresh.engine:
            await _drop_superseded_evals(session, move_evals, refresh.engine, game.id)
        await session.commit()

    logger.info(
        "Game %d done (%d pos: %d cache, %d cloud, %d tb, %d engine; deep pass %d)",
        stats.games_done, stats.analyzed,
        stats.cache_hits, stats.cloud_hits, stats.tablebase_hits, stats.engine_hits,
        deep_searched,
    )
    return True


# Upper bound for a deep search without a node cap (``deep_nodes = 0``,
# depth only): such a search can legitimately take many minutes (one stored
# depth-25 search took 626M nodes, about 10 minutes on one core here).
UNCAPPED_DEEP_TIMEOUT_S = 3600.0


def deep_search_timeout(timeout: float) -> float:
    """``search_timeout_s`` for a node-capped deep search; without a cap at
    least ``UNCAPPED_DEEP_TIMEOUT_S``, so only a really hung engine hits it."""
    if settings.deep_nodes > 0:
        return timeout
    return max(timeout, UNCAPPED_DEEP_TIMEOUT_S)


@dataclass
class _DeepContext:
    """What a deep-pass round of one game needs (see ``_deep_round``)."""

    session: AsyncSession
    orchestrator: Any
    pinned_engine: object
    game_token: str
    position_min_ply: dict[str, int]
    pos_by_id: dict[str, Any]
    prefetched: set[str]
    moves: Sequence[Any]
    forced: dict[str, tuple[str, str]]
    move_evals: dict[str, dict[str, object]]
    stats: _Stats
    jid: uuid_mod.UUID
    progress: JobState
    timeout: float


async def _deep_round(ctx: _DeepContext, selection: Any) -> str | None:
    """Re-evaluate ``selection.positions`` at ``deep_depth`` (each search
    capped at ``deep_nodes``) on the pinned engine, in game order, after one
    tablebase/cloud lookup each (the cloud only for positions this run did
    not ask yet). Then re-derive the forced positions of the selected
    moves. Returns the FEN of the position that failed (the rest of the
    round is not tried), or None. The rows are written by the caller."""
    stats = ctx.stats
    needed = [(pid_s, ctx.pos_by_id[pid_s]) for pid_s in selection.positions]
    if not needed:
        return None
    # Progress: these positions join the job's deep-pass total now.
    stats.deep_total += len(needed)
    done_here = 0
    try:
        prefetch = await asyncio.gather(*[
            ctx.orchestrator.prefetch_non_sf(
                pos.fen_key,
                settings.deep_depth,
                ply=ctx.position_min_ply.get(pid_s),
                cloud=pid_s not in ctx.prefetched,
            )
            for pid_s, pos in needed
        ])
    except BaseException:
        # The game ends here: its positions leave the total again.
        stats.deep_total -= len(needed)
        raise
    to_search: list[tuple[str, Any]] = []
    for (pid_s, pos), res in zip(needed, prefetch):
        if res and _has_score(res):
            _record_deep_eval(ctx.session, pos, pid_s, res, ctx.move_evals)
            done_here += 1
            stats.deep_done += 1
        else:
            to_search.append((pid_s, pos))
    await _maybe_write_progress(ctx.jid, stats, ctx.progress)

    failed_fen: str | None = None
    for pid_s, pos in to_search:
        try:
            result = await ctx.orchestrator.analyze_position(
                pos.fen_key,
                min_depth=settings.deep_depth,
                game=ctx.game_token,
                ply=ctx.position_min_ply.get(pid_s),
                engine=ctx.pinned_engine,
                prefetch=False,
                nodes=settings.deep_nodes or None,
                timeout=deep_search_timeout(ctx.timeout),
            )
        except Exception as e:
            _log_search_failure("Deep analysis failed for %s", pos.fen_key, e, stats)
            failed_fen = str(pos.fen_key)
            break
        if not _has_score(result):
            logger.warning("No deep score returned for %s", pos.fen_key)
            failed_fen = str(pos.fen_key)
            break
        _record_deep_eval(ctx.session, pos, pid_s, result, ctx.move_evals)
        done_here += 1
        stats.deep_done += 1
        await _maybe_write_progress(ctx.jid, stats, ctx.progress)
    if failed_fen is not None:
        # The positions this game won't get to leave the total, so done
        # can still reach total.
        stats.deep_total -= len(needed) - done_here
        await _maybe_write_progress(ctx.jid, stats, ctx.progress)
        return failed_fen
    if selection.derived:
        # Forced positions on a selected move follow the deeper eval of the
        # position after their only move.
        _fill_forced(
            ctx.session, ctx.moves, ctx.forced, set(selection.derived), ctx.move_evals, stats=None,
        )
    return None


async def _inventory_search(
    session: object,
    positions: Sequence[tuple[str, object]],
    orchestrator: object,
    pinned_engine: object,
    game_token: str,
    position_min_ply: dict[str, int],
    move_evals: dict[str, dict[str, object]],
    stats: _Stats,
    jid: uuid_mod.UUID,
    progress: JobState,
    timeout: float,
) -> str | None:
    """Search ``positions`` at inventory depth on the pinned engine, in
    order. Returns the FEN of the first position that failed (the rest are
    not tried: usually the engine died or hung), or None."""
    for pid_s, pos in positions:
        try:
            result = await orchestrator.analyze_position(  # type: ignore[attr-defined]
                pos.fen_key,  # type: ignore[attr-defined]
                min_depth=settings.inventory_depth,
                game=game_token,
                ply=position_min_ply.get(pid_s),
                engine=pinned_engine,
                prefetch=False,
                timeout=timeout,
            )
        except Exception as e:
            _log_search_failure("Failed to analyze %s", pos.fen_key, e, stats)  # type: ignore[attr-defined]
            return str(pos.fen_key)  # type: ignore[attr-defined]
        if not _has_score(result):
            logger.warning("No score returned for %s", pos.fen_key)  # type: ignore[attr-defined]
            return str(pos.fen_key)  # type: ignore[attr-defined]
        _record_inventory_eval(session, pos, pid_s, result, move_evals, stats)
        await _maybe_write_progress(jid, stats, progress)
    return None


def _log_search_failure(msg: str, fen: object, exc: Exception, stats: _Stats) -> None:
    """Log a failed search. A position the engine refused as invalid is
    remembered (``stats.rejected_positions``) so the game is counted apart,
    and logged with the engine's own reason instead of a traceback."""
    if isinstance(exc, EngineRejectedError):
        stats.rejected_positions.add(str(fen))
        logger.error(msg + ": Stockfish refused the position (%s)", fen, exc)
        return
    logger.error(msg, fen, exc_info=exc)


async def _cached_evals(
    session: AsyncSession,
    position_ids: Sequence[uuid_mod.UUID],
    *,
    engine: str | None = None,
) -> dict[str, dict[str, object]]:
    """Best stored eval per position at >= ``inventory_depth``, as eval
    entries by ``str(position_id)``. A row that already counts for the deep
    pass (``_deep_enough``) wins over one that doesn't, then the deeper one.
    ``engine``: only rows of that engine count, besides the sources that are
    not a local search (checkmate/stalemate, tablebase, Lichess cloud)."""
    best: dict[str, PositionEval] = {}
    for i in range(0, len(position_ids), _CHUNK):
        query = select(PositionEval).where(
            PositionEval.position_id.in_(list(position_ids[i:i + _CHUNK])),
            PositionEval.depth >= settings.inventory_depth,
        )
        if engine is not None:
            query = query.where(PositionEval.engine.in_((engine, *ENGINE_INDEPENDENT_EVALS)))
        rows = (await session.execute(query)).scalars().all()
        for row in rows:
            if row.eval_cp is None and row.eval_mate is None:
                continue
            key = str(row.position_id)
            prev = best.get(key)
            if prev is None or _row_rank(row) > _row_rank(prev):
                best[key] = row
    return {key: _eval_entry_from_row(row) for key, row in best.items()}


def _row_rank(row: PositionEval) -> tuple[bool, int, datetime]:
    """Cache preference: deep enough for the deep pass, then deeper, then
    more recent (the tie-break the re-classify migrations and the insights
    use too, so two engines' rows at the same depth resolve the same way)."""
    return (
        _deep_enough({"depth": row.depth, "nodes": row.nodes}), row.depth,
        _naive_utc(row.computed_at),
    )


def _naive_utc(ts: datetime | None) -> datetime:
    if ts is None:
        return datetime.min
    if ts.tzinfo is not None:
        return ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts


def _deep_enough(entry: dict[str, object]) -> bool:
    """The eval needs no deep search: it reached ``deep_depth`` (exact
    sources sit at depth 254), or its search used at least the deep pass's
    node budget (``deep_nodes``), which is all a deep search would spend.
    The node test is what keeps a node-capped deep result (stopped below
    ``deep_depth``) in the cache on the next run."""
    depth = entry.get("depth")
    if isinstance(depth, int) and depth >= settings.deep_depth:
        return True
    nodes = entry.get("nodes")
    return bool(
        settings.deep_nodes > 0 and isinstance(nodes, int) and nodes >= settings.deep_nodes
    )


def _is_exact(entry: dict[str, object]) -> bool:
    """An eval no search can improve: checkmate/stalemate or the tablebase."""
    depth = entry.get("depth")
    return isinstance(depth, int) and depth >= EXACT_EVAL_DEPTH


def _main_engine(move_evals: dict[str, dict[str, object]]) -> str | None:
    """The engine most of the game's evals came from (sources that are not a
    local search left out), or None when there is none."""
    counts = Counter(
        str(e.get("engine")) for e in move_evals.values()
        if e.get("engine") and e.get("engine") not in NON_ENGINE_EVALS
    )
    if not counts:
        return None
    return max(sorted(counts), key=lambda name: counts[name])


async def _drop_superseded_evals(
    session: object, move_evals: dict[str, dict[str, object]], engine: str,
    game_id: uuid_mod.UUID,
) -> None:
    """Remove the other engines' rows of the positions this game now has an
    ``engine`` eval for (part of the commit that stores its new analysis),
    so readers, which take the deepest row per position, show the new ones.

    A position that another analysed game also passes through keeps its old
    rows while that game's analysis still rests on another engine (or one
    not known): its classification was made from them, and it must stay
    reproducible until that game is re-analysed too. The last game through
    a position to be re-analysed removes them. Rows of sources that are not
    a local search always stay."""
    pids = [uuid_mod.UUID(p) for p, e in move_evals.items() if e.get("engine") == engine]
    for i in range(0, len(pids), _CHUNK):
        chunk = pids[i:i + _CHUNK]
        older = and_(
            Game.id != game_id,
            Game.analyzed_at.isnot(None),
            or_(Game.analysis_engine.is_(None), Game.analysis_engine != engine),
        )
        blocked: set[uuid_mod.UUID] = set()
        for column in (GameMove.position_before_id, GameMove.position_after_id):
            rows = await session.execute(  # type: ignore[attr-defined]
                select(column).distinct()
                .join(Game, Game.id == GameMove.game_id)
                .where(column.in_(chunk), older)
            )
            blocked.update(rows.scalars().all())
        free = [p for p in chunk if p not in blocked]
        if not free:
            continue
        await session.execute(  # type: ignore[attr-defined]
            delete(PositionEval).where(
                PositionEval.position_id.in_(free),
                PositionEval.engine.notin_((engine, *NON_ENGINE_EVALS)),
            )
        )


def _forced_moves(moves: Sequence[Any]) -> dict[str, tuple[str, str]]:
    """Every forced-move position (exactly one legal move) that is the
    position before a move of this game: before id -> (after id, uci)."""
    forced: dict[str, tuple[str, str]] = {}
    for move in moves:
        pid_before = str(move.position_before_id)
        if pid_before in forced:
            continue
        if is_forced(move.position_before.fen_key):
            forced[pid_before] = (str(move.position_after_id), move.uci)
    return forced


def _fill_forced(
    session: object,
    moves: Sequence[Any],
    forced: dict[str, tuple[str, str]],
    targets: set[str],
    move_evals: dict[str, dict[str, object]],
    *,
    stats: _Stats | None,
) -> None:
    """Give each forced position in ``targets`` the eval of the position
    after its only move (``forced_entry``: same score, the mate distance
    adjusted for the mover) and record it as its own cached row. Works from
    the end of the game backwards, so a chain of forced moves is filled
    from its last position; positions whose after-position has no eval are
    left alone."""
    done: set[str] = set()
    progress_made = True
    while progress_made:
        progress_made = False
        for move in reversed(moves):
            pid_before = str(move.position_before_id)
            if pid_before not in targets or pid_before in done:
                continue
            pid_after, forced_uci = forced[pid_before]
            if pid_after in targets and pid_after not in done:
                continue  # fill the later position of the chain first
            after = move_evals.get(pid_after)
            if not has_eval(after):
                continue
            mover_white = move.position_before.fen_key.split(" ")[1] == "w"
            _record_forced_eval(
                session, pid_before, forced_uci, after, move_evals, stats,  # type: ignore[arg-type]
                mover_white=mover_white,
            )
            done.add(pid_before)
            progress_made = True


async def _leave_unanalyzed(
    session: object,
    gid: uuid_mod.UUID,
    jid: uuid_mod.UUID,
    stats: _Stats,
    reason: str,
    *,
    rejected: bool = False,
) -> bool:
    """Bail out of a game without classifying it. Already-recorded evals
    are committed (cache); ``analyzed_at`` stays NULL for a later retry.
    ``rejected``: it stopped at a position the engine refused as invalid.

    In a re-analysis (``Refresh``) the game keeps its previous analysis and
    nothing of this attempt is written: the recorded evals are dropped."""
    stats.games_incomplete += 1
    if rejected:
        stats.games_rejected += 1
    info = session.info  # type: ignore[attr-defined]
    if info.get(_DEFER_EVALS):
        info.pop(_PENDING_EVALS, None)
        logger.warning("Game %s keeps its previous analysis: %s", gid, reason)
    else:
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
        "engine": row.engine, "depth": row.depth, "nodes": row.nodes,
    }


def _eval_entry_from_result(result: dict[str, object]) -> dict[str, object]:
    return {
        "eval_cp": result["eval_cp"], "eval_mate": result["eval_mate"],
        "best_move_uci": result["best_move_uci"],
        "pv": result.get("pv", ""),
        "engine": result["engine"], "depth": result["depth"],
        "nodes": result.get("nodes"),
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
    elif engine_name != TERMINAL_ENGINE:  # checkmate/stalemate: no lookup at all
        stats.engine_hits += 1
    stats.analyzed += 1


def _record_forced_eval(
    session: object,
    pid_before: str,
    forced_uci: str,
    after: dict[str, object],
    move_evals: dict[str, dict[str, object]],
    stats: _Stats | None,
    *,
    mover_white: bool,
) -> None:
    """Persist the eval of a forced-move position, derived from the position
    after its only legal move (``forced_entry``), so it has its own cached
    row. It keeps the after-position's engine, depth and node count, so the
    cache ranks it like the eval it came from. ``stats`` is None when the
    position was already counted (re-derived after the deep pass)."""
    entry = forced_entry(after, forced_uci, mover_white)
    entry["nodes"] = after.get("nodes")
    _queue_eval(session, dict(
        position_id=uuid_mod.UUID(pid_before),
        engine=str(entry["engine"] or "forced-move"),
        depth=int(entry["depth"] or 0),  # type: ignore[call-overload]
        eval_cp=entry["eval_cp"], eval_mate=entry["eval_mate"],
        best_move_uci=forced_uci, pv=entry["pv"],
        nodes=entry["nodes"], computed_at=datetime.now(timezone.utc),
    ))
    move_evals[pid_before] = entry
    if stats is not None:
        stats.analyzed += 1


def _record_deep_eval(
    session: object,
    pos: object,
    pid_s: str,
    result: dict[str, object],
    move_evals: dict[str, dict[str, object]],
) -> None:
    """Persist a deep-pass eval row. Does not bump stats — those positions
    were already counted in the inventory pass. The game uses the result
    unless it is shallower than the eval it already has (a node-capped
    search on a hard position can, in theory, stop below the inventory
    depth); the row is cached either way."""
    _queue_eval(session, dict(
        position_id=pos.id, engine=result["engine"], depth=result["depth"],  # type: ignore[attr-defined]
        eval_cp=result["eval_cp"], eval_mate=result["eval_mate"],
        best_move_uci=result["best_move_uci"], pv=result["pv"],
        nodes=result["nodes"], computed_at=result["computed_at"],
    ))
    prev = move_evals.get(pid_s)
    prev_depth = prev.get("depth") if prev else None
    new_depth = result.get("depth")
    if (
        isinstance(prev_depth, int) and isinstance(new_depth, int) and new_depth < prev_depth
    ):
        return
    move_evals[pid_s] = _eval_entry_from_result(result)


# Eval rows recorded on a game's session, written by ``_write_pending_evals``.
_PENDING_EVALS = "pending_position_evals"
# Set on the session of a re-analysed game: its eval rows wait for the final
# commit (see ``Refresh``).
_DEFER_EVALS = "defer_position_evals"
_EVAL_VALUE_COLUMNS = ("eval_cp", "eval_mate", "best_move_uci", "pv", "nodes", "computed_at")


def _queue_eval(session: object, values: dict[str, object]) -> None:
    """Record an eval row on the game's session; it is written at the next
    ``_write_pending_evals``, right before the session commits (where the
    ORM used to flush the rows, so the SQLite write lock is taken no
    earlier than before)."""
    values.setdefault("id", uuid_mod.uuid4())
    session.info.setdefault(_PENDING_EVALS, []).append(values)  # type: ignore[attr-defined]


async def _write_pending_evals(session: object, *, final: bool = False) -> None:
    """Upsert the recorded eval rows on ``(position_id, engine, depth)``
    (unique since migration 8). Two games analysed at the same time can
    evaluate the same position; the later write then replaces the values
    of the earlier one (the most recent eval wins) instead of failing.

    On a re-analysis session (``_DEFER_EVALS``) the rows are kept back until
    ``final``: the commit that also replaces the game's classification."""
    info = session.info  # type: ignore[attr-defined]
    if info.get(_DEFER_EVALS) and not final:
        return
    rows = info.pop(_PENDING_EVALS, None)
    if not rows:
        return
    stmt = sqlite_insert(cast(Table, PositionEval.__table__))
    stmt = stmt.on_conflict_do_update(
        index_elements=["position_id", "engine", "depth"],
        set_={col: stmt.excluded[col] for col in _EVAL_VALUE_COLUMNS},
    )
    await session.execute(stmt, rows)  # type: ignore[attr-defined]
