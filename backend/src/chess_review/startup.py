"""Slow startup work, run in the background after the API is already up.

The lifespan in ``main.py`` only creates the tables and starts the task
manager, so ``/api/health`` answers within a second and the window always
opens. Everything that can take long or fail runs here, in order:

1. data migrations (``migrations.py``) — in a separate thread with its own
   event loop and DB engine, so CPU-heavy steps never stall the API. When a
   step will run on a database with data, a backup copy of the file is made
   first (``db_backup.py``); if that fails, nothing is migrated;
2. closing import jobs left over from the previous session;
3. making sure a Stockfish binary of the expected release exists
   (download on first run; after an app update that moved to a newer
   Stockfish, download that one and switch to it once it works, see
   ``engine/sf_download.py``);
4. starting the Stockfish pool and planning recovery jobs for games that
   still need analysis.

``StartupState`` tracks where this is; ``/api/health`` reports it and the
``require_ready`` middleware in ``main.py`` answers every other ``/api/...``
request with 503 until ``phase`` is ``ready``. A missing engine does not
stop the app from becoming ready: the data is still readable, the engine
error is reported separately and ``retry_engine`` tries again without a
restart.

Replacing an older Stockfish shows as ``engine_updating`` (during the
``downloading_engine`` phase at startup). When it fails, the old engine
keeps running and ``engine_notice`` says why; ``retry_engine`` then tries
the update again and switches the running pool over (``switch_binary``)
without interrupting a game in progress.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import create_async_engine

from chess_review import app_settings
from chess_review.config import settings
from chess_review.db import _set_sqlite_pragma, async_session, optimize_database
from chess_review.db_backup import BackupError, backup_before_migrations
from chess_review.engine import sf_download
from chess_review.engine.stockfish_pool import StockfishPool, auto_hash_mb
from chess_review.migrations import MIGRATIONS, get_user_version, run_migrations
from chess_review.models import Game, ImportJob
from chess_review.taskqueue.manager import TaskManager
from chess_review.taskqueue.tasks import (
    ACTIVE_JOB_STATUSES,
    create_reanalysis_job,
    fail_interrupted_jobs,
    reanalyze_player,
)
from chess_review.util.paths import data_location_hint
from chess_review.util.threads import run_in_daemon_thread

logger = logging.getLogger(__name__)

# Startup phases, in order. ``error`` is final: the database could not be
# prepared, so the app stays blocked until it is restarted.
PHASE_STARTING = "starting"
PHASE_MIGRATING = "migrating"
PHASE_DOWNLOADING_ENGINE = "downloading_engine"
PHASE_STARTING_ENGINE = "starting_engine"
PHASE_READY = "ready"
PHASE_ERROR = "error"

# Engine states. Independent of the phase once the app is ready, because a
# retry can run (and fail) later.
ENGINE_PENDING = "pending"
ENGINE_DOWNLOADING = "downloading"
ENGINE_STARTING = "starting"
ENGINE_READY = "ready"
ENGINE_ERROR = "error"

LOG_HINT = f"Details are in chess_review.log in {data_location_hint()}."


@dataclass
class StartupState:
    phase: str = PHASE_STARTING
    error: str | None = None
    engine_state: str = ENGINE_PENDING
    engine_error: str | None = None
    # True while an older Stockfish is being replaced by the release the app
    # expects (download + test of the new one).
    engine_updating: bool = False
    # Set when that replacement failed and the old engine is still in use:
    # a readable reason. ``retry_engine`` tries again.
    engine_notice: str | None = None


def hash_for(workers: int) -> int:
    """Hash (MB) per engine for a pool of ``workers`` engines."""
    return settings.sf_hash_mb if settings.sf_hash_mb > 0 else auto_hash_mb(workers)


def make_pool(sf_path: str, workers: int) -> StockfishPool:
    """A (not yet started) pool of ``workers`` engines: one thread each, for
    import throughput. Its separate interactive engine (the live analysis
    board) gets every core when idle and drops to the cores the pool leaves
    free while an import runs, so it never oversubscribes the CPU. Used at
    startup, by an engine retry and when the number of workers changes
    (``engine_control.py``)."""
    hash_mb = hash_for(workers)
    logger.info("Stockfish Hash: %d MB per engine (%d engines)", hash_mb, workers)
    cpu_count = app_settings.cpu_count()
    return StockfishPool(
        sf_path,
        pool_size=workers,
        hash_mb=hash_mb,
        interactive_threads=cpu_count,
        interactive_hash_mb=hash_mb,
        interactive_busy_threads=max(1, cpu_count - workers),
    )


def update_notice(setup: sf_download.EngineSetup) -> str | None:
    """The readable notice for an update that did not happen, or None."""
    if not setup.update_error:
        return None
    old = setup.name or "the current engine"
    return (
        f"{sf_download.SF_RELEASE_NAME} could not be installed: {setup.update_error} "
        f"Analysis keeps using {old} for now; Chess Review tries again at the next "
        "start, or press Try again."
    )


def _migrate_blocking() -> int:
    """Run the migrations on a private engine in this (worker) thread,
    after a backup copy of the database file when a step will run on
    existing data. A failed copy raises ``BackupError`` before any step."""

    async def _run() -> int:
        eng = create_async_engine(
            settings.get_database_url(), connect_args={"check_same_thread": False},
        )
        event.listen(eng.sync_engine, "connect", _set_sqlite_pragma)
        try:
            async with eng.connect() as conn:
                current = await get_user_version(conn)
            await backup_before_migrations(eng, current, [v for v, _, _ in MIGRATIONS])
            version = await run_migrations(eng)
            # Statistics for the query planner (missing on a database that
            # was never analysed, stale after a migration added indexes or
            # rows). A no-op when nothing changed.
            await optimize_database(eng)
            return version
        finally:
            await eng.dispose()

    return asyncio.run(_run())


async def reapply_saved_analysis_settings() -> None:
    """Apply the saved analysis settings again (not the worker count, which
    the running pool was sized with). Never raises."""
    try:
        async with async_session() as session:
            stored = await app_settings.load_stored(session)
        app_settings.apply_stored(
            stored, settings, locked=app_settings.env_locked(),
            keys=app_settings.LIVE_KEYS - {"sf_workers"},
        )
    except Exception:
        logger.exception("Could not read the saved settings after the migrations")


async def migrate_database() -> int:
    """Apply pending migrations without blocking the API's event loop: the
    steps re-classify games in Python, which takes seconds per thousand
    games, so they run in their own thread with their own event loop and
    DB engine (SQLite is in WAL mode; nothing else writes meanwhile, since
    the API answers 503 until startup is done)."""
    return await run_in_daemon_thread(_migrate_blocking, "db-migrations")


async def schedule_recovery(tm: TaskManager, pool: object) -> int:
    """Plan one reanalysis job per player with unanalyzed games — app killed
    mid-analysis, Stockfish crashed, engine missing earlier, etc. — so the
    toast shows progress. Players that already have an active job are left
    alone (one job per player; the next import picks their games up).
    Returns the number of jobs planned."""
    async with async_session() as session:
        rows = (await session.execute(
            select(Game.player_id, func.count(Game.id))
            .where(Game.analyzed_at.is_(None))
            .group_by(Game.player_id)
        )).all()
        busy = set((await session.execute(
            select(ImportJob.player_id).where(ImportJob.status.in_(ACTIVE_JOB_STATUSES))
        )).scalars().all())
    planned = 0
    for player_id, count in rows:
        if player_id in busy:
            continue
        logger.info("Recovering %d unanalyzed game(s) for player %s", count, player_id)
        job_id = await create_reanalysis_job(player_id, count)
        await tm.enqueue(
            reanalyze_player, str(player_id),
            job_key=str(job_id), sf_pool=pool, job_id=str(job_id),
        )
        planned += 1
    return planned


class Startup:
    """Owns the background startup task, the engine (re)start and their
    state. One instance per app run, on ``app.state.startup``."""

    def __init__(self, app_state: Any, worker_count: int) -> None:
        self._app_state = app_state
        self._worker_count = worker_count
        self.state = StartupState()
        self._task: asyncio.Task[None] | None = None
        self._engine_task: asyncio.Task[None] | None = None

    # --- lifecycle -------------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="startup")

    async def stop(self) -> None:
        """Cancel whatever is still running (app closing)."""
        for task in (self._task, self._engine_task):
            if task is not None and not task.done():
                task.cancel()
        for task in (self._task, self._engine_task):
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.exception("Startup task failed during shutdown")

    async def wait(self) -> None:
        """Wait for the startup task and any engine retry to end."""
        for task in (self._task, self._engine_task):
            if task is not None:
                await task

    async def _run(self) -> None:
        try:
            self.state.phase = PHASE_MIGRATING
            version = await migrate_database()
            logger.info("Database at migration version %d", version)
            # A migration can save settings (migration 19 keeps the earlier
            # analysis defaults); the lifespan read them before it ran.
            await reapply_saved_analysis_settings()
            # Nothing runs yet (every other API call gets 503), so any job
            # still marked pending/running was cut off when the app last
            # closed. Close those rows before recovery is planned.
            n_interrupted = await fail_interrupted_jobs()
            if n_interrupted:
                logger.info("Marked %d interrupted import job(s) as failed", n_interrupted)
        except BackupError as e:
            logger.exception("No backup before the migrations; database left as it was")
            self.state.error = f"{e} {LOG_HINT}"
            self.state.phase = PHASE_ERROR
            return
        except Exception as e:
            logger.exception("Startup failed while preparing the database")
            self.state.error = f"The database could not be updated: {e}. {LOG_HINT}"
            self.state.phase = PHASE_ERROR
            return

        await self._setup_engine(initial=True)
        self.state.phase = PHASE_READY
        logger.info("Startup complete")

    # --- engine ----------------------------------------------------------------

    def set_worker_count(self, workers: int) -> None:
        """The number of engines the next engine start (a retry) uses."""
        self._worker_count = max(1, workers)

    def engine_task_running(self) -> bool:
        """An engine retry or update is in progress (or startup has not got
        to a working engine yet): the pool must not be replaced meanwhile."""
        if self._engine_task is not None and not self._engine_task.done():
            return True
        return self.state.phase != PHASE_READY and self.state.phase != PHASE_ERROR

    def retry_engine(self) -> bool:
        """Start another attempt in the background: to download/start
        Stockfish when there is no engine, or to install the expected
        release when an update failed earlier (``engine_notice``) and the
        old engine is running. Returns ``False`` (and does nothing) when the
        app isn't ready yet, the engine is running with nothing to update,
        or an attempt is still in progress."""
        if self.state.phase != PHASE_READY:
            return False
        if self._engine_task is not None and not self._engine_task.done():
            return False
        running = getattr(self._app_state.sf_pool, "available", False)
        if running:
            if not self.state.engine_notice:
                return False
            # No await between the checks and creating the task: atomic on the loop.
            self.state.engine_updating = True
            self._engine_task = asyncio.create_task(
                self._retry_update(), name="engine-update-retry",
            )
            return True
        self.state.engine_state = ENGINE_STARTING
        self.state.engine_error = None
        self._engine_task = asyncio.create_task(
            self._setup_engine(initial=False), name="engine-retry",
        )
        return True

    async def _retry_update(self) -> None:
        """Install the expected Stockfish while the old one keeps running,
        then switch the running pool to it. Games in progress finish on
        their pinned (old) engine; every engine started from then on runs
        the new binary. Never raises."""
        st = self.state
        st.engine_updating = True
        try:
            setup = await sf_download.ensure_stockfish()
        except sf_download.StockfishDownloadError as e:
            # The old engine vanished meanwhile; the running pool still works.
            st.engine_notice = (
                f"{sf_download.SF_RELEASE_NAME} could not be installed: {e} "
                "Chess Review tries again at the next start."
            )
            return
        except Exception as e:
            logger.exception("Stockfish update failed")
            st.engine_notice = f"Stockfish could not be updated: {e}. {LOG_HINT}"
            return
        finally:
            st.engine_updating = False
        notice = update_notice(setup)
        if notice is not None:
            st.engine_notice = notice
            return
        pool = self._app_state.sf_pool
        try:
            await pool.switch_binary(str(setup.path))
        except Exception as e:
            logger.exception("Could not switch the running engines to %s", setup.path)
            st.engine_notice = f"Stockfish was updated but could not be started: {e}. {LOG_HINT}"
            return
        st.engine_notice = None
        logger.info("Now using %s (%s)", setup.name, setup.path)

    async def _setup_engine(self, *, initial: bool) -> None:
        """Get a binary, start a pool, put it on ``app.state.sf_pool`` and
        plan recovery. Failures end in ``engine_state = error`` with a
        readable ``engine_error``; they never raise."""
        st = self.state

        def downloading() -> None:  # called from the download thread
            st.engine_state = ENGINE_DOWNLOADING
            if initial:
                st.phase = PHASE_DOWNLOADING_ENGINE

        def updating(old_name: str) -> None:  # called from the download thread
            st.engine_updating = True
            downloading()

        st.engine_state = ENGINE_STARTING
        st.engine_error = None
        if initial:
            st.phase = PHASE_STARTING_ENGINE
        try:
            sf_path = settings.stockfish_path  # explicit override from env: never replaced
            if not sf_path:
                try:
                    setup = await sf_download.ensure_stockfish(
                        on_download=downloading, on_update=updating,
                    )
                finally:
                    st.engine_updating = False
                st.engine_notice = update_notice(setup)
                sf_path = str(setup.path)
            elif not Path(sf_path).is_file():
                raise sf_download.StockfishDownloadError(
                    f"No Stockfish program found at {sf_path} (CHESS_REVIEW_STOCKFISH_PATH)."
                )

            st.engine_state = ENGINE_STARTING
            if initial:
                st.phase = PHASE_STARTING_ENGINE
            pool = make_pool(sf_path, self._worker_count)
            await pool.start()
            if not pool.available:
                await pool.stop()
                raise sf_download.StockfishDownloadError(
                    f"Stockfish was found but could not be started. {LOG_HINT}"
                )

            # New jobs read app.state.sf_pool, so from here on they get the
            # working pool. The old one was never started (no engine), so
            # no job holds one of its engines.
            old = self._app_state.sf_pool
            self._app_state.sf_pool = pool
            self._app_state.worker_count = self._worker_count
            await old.stop()
        except sf_download.StockfishDownloadError as e:
            st.engine_state = ENGINE_ERROR
            st.engine_error = str(e)
            logger.error("Stockfish unavailable: %s", e)
            return
        except Exception as e:
            logger.exception("Stockfish setup failed")
            st.engine_state = ENGINE_ERROR
            st.engine_error = f"Stockfish could not be set up: {e}. {LOG_HINT}"
            return

        # Plan recovery before reporting the engine as ready, so a client that
        # reacts to "ready" (the toast after a retry) finds the job.
        try:
            n = await schedule_recovery(self._app_state.task_manager, self._app_state.sf_pool)
            if n:
                logger.info("Planned %d recovery job(s)", n)
        except Exception:
            logger.exception("Could not plan recovery jobs")
        st.engine_state = ENGINE_READY
        st.engine_error = None
