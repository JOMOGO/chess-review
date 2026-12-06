"""Changes to the running Stockfish pool after startup.

* The number of workers (``set_workers``): the pool is replaced by one of
  the new size, without a restart, as soon as nothing uses it: no import or
  re-analysis queued or running, no engine retry or update in progress, no
  speed measurement. While something does, the change waits and is applied
  the moment it is over (``pending_workers``). The new pool is started
  before the old one is stopped, so a job enqueued in between still finds
  a working pool; the swap itself has no ``await`` between the last check
  and the assignment, so no job can slip in unseen.
* The speed measurement of this PC (``start_benchmark``, see
  ``engine/pc_benchmark.py``), which borrows every engine for a few seconds
  and therefore never runs while a job does.

Both take ``_lock``, so they never overlap. One instance per app run, on
``app.state.engine_control``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from chess_review import startup as startup_mod
from chess_review.db import async_session
from chess_review.engine import pc_benchmark

logger = logging.getLogger(__name__)

# set_workers outcomes.
WORKERS_APPLIED = "applied"      # the pool runs with the new number now
WORKERS_PENDING = "pending"      # applied when the job (or retry) ends
WORKERS_UNCHANGED = "unchanged"  # the pool already has this size
WORKERS_LATER = "later"          # no engine running: used when it starts
WORKERS_FAILED = "failed"        # the new engines didn't start; old pool kept

# start_benchmark outcomes.
BENCH_STARTED = "started"
BENCH_RUNNING = "running"
BENCH_BUSY = "busy"              # a job is running; not measured
BENCH_NO_ENGINE = "no_engine"

BUSY_MESSAGE = (
    "An import or analysis is running. Measuring now would take its engines, "
    "so this PC is measured once it has finished."
)
NO_ENGINE_MESSAGE = "Stockfish isn't running, so this PC can't be measured now."

# How often a waiting worker change looks whether the pool is free.
POLL_S = 1.0
# How long the old pool's live-analysis search may take to finish.
INTERACTIVE_WAIT_S = 30.0


class EngineControl:
    def __init__(self, app_state: Any) -> None:
        self._app_state = app_state
        self._lock = asyncio.Lock()
        self.pending_workers: int | None = None
        self.resize_error: str | None = None
        self._waiter: asyncio.Task[None] | None = None
        self.benchmark_running = False
        self.benchmark_error: str | None = None
        self._bench_task: asyncio.Task[None] | None = None
        self._auto_key: tuple[str, int, int] | None = None

    # --- shared state ---------------------------------------------------------

    @property
    def pool(self) -> Any:
        return getattr(self._app_state, "sf_pool", None)

    def jobs_active(self) -> bool:
        tm = getattr(self._app_state, "task_manager", None)
        return bool(tm is not None and tm.has_active_jobs())

    def _engine_task_running(self) -> bool:
        startup = getattr(self._app_state, "startup", None)
        is_busy = getattr(startup, "engine_task_running", None)
        return bool(is_busy()) if callable(is_busy) else False

    def busy_reason(self) -> str | None:
        """Why the pool can't be replaced or borrowed right now, or None."""
        if self.jobs_active():
            return "job"
        if self._engine_task_running():
            return "engine"
        if self._lock.locked():
            return "maintenance"
        return None

    async def stop(self) -> None:
        """Cancel a waiting worker change and a running measurement (app closing)."""
        for task in (self._waiter, self._bench_task):
            if task is not None and not task.done():
                task.cancel()
        for task in (self._waiter, self._bench_task):
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.exception("Engine maintenance task failed during shutdown")

    # --- workers --------------------------------------------------------------

    async def set_workers(self, workers: int) -> str:
        """Run the pool with ``workers`` engines: now when nothing uses it,
        otherwise as soon as that is over. Never raises; a pool that can't
        be started leaves the old one running (logged)."""
        workers = max(1, workers)
        pool = self.pool
        startup = getattr(self._app_state, "startup", None)
        if startup is not None and hasattr(startup, "set_worker_count"):
            startup.set_worker_count(workers)
        if pool is None or not getattr(pool, "available", False):
            # No engine yet: the next engine start uses the new number.
            self._app_state.worker_count = workers
            self.pending_workers = None
            return WORKERS_LATER
        if pool.pool_size == workers:
            self.pending_workers = None
            return WORKERS_UNCHANGED
        self.pending_workers = workers
        self.resize_error = None
        if self.busy_reason() is None:
            outcome = await self._resize_when_free()
            if outcome != WORKERS_PENDING:
                return outcome
        if self._waiter is None or self._waiter.done():
            self._waiter = asyncio.create_task(self._wait_and_resize(), name="resize-pool")
        return WORKERS_PENDING

    async def _wait_and_resize(self) -> None:
        while self.pending_workers is not None:
            if self.busy_reason() is None:
                if await self._resize_when_free() != WORKERS_PENDING:
                    return
            await asyncio.sleep(POLL_S)

    async def _resize_when_free(self) -> str:
        """Replace the pool with one of ``pending_workers`` engines. Returns
        ``WORKERS_PENDING`` when a job turned up meanwhile (tried again
        later), ``WORKERS_FAILED`` when the new engines didn't start (the
        old pool keeps running), else ``WORKERS_APPLIED``/``UNCHANGED``."""
        async with self._lock:
            workers = self.pending_workers
            old = self.pool
            if workers is None or old is None or not getattr(old, "available", False):
                self.pending_workers = None
                return WORKERS_UNCHANGED
            if old.pool_size == workers:
                self.pending_workers = None
                return WORKERS_UNCHANGED
            new = startup_mod.make_pool(old.path, workers)
            try:
                await new.start()
            except Exception:
                logger.exception("Could not start %d Stockfish engines", workers)
                await new.stop()
            if not new.available:
                logger.error(
                    "Could not start %d Stockfish engines; keeping %d", workers, old.pool_size,
                )
                await new.stop()
                self.pending_workers = None
                self.resize_error = (
                    f"Stockfish could not be started with {workers} engines; "
                    f"{old.pool_size} keep running. Details are in chess_review.log."
                )
                return WORKERS_FAILED
            # No await from the check to the swap: atomic on the event loop.
            if self.jobs_active() or self._engine_task_running():
                await new.stop()
                return WORKERS_PENDING
            self._app_state.sf_pool = new
            self._app_state.worker_count = workers
            self.pending_workers = None
        logger.info("Stockfish workers: %d -> %d (no restart needed)", old.pool_size, workers)
        await old.wait_interactive_idle(INTERACTIVE_WAIT_S)
        await old.stop()
        return WORKERS_APPLIED

    # --- speed measurement ----------------------------------------------------

    def auto_benchmark(self, key: tuple[str, int, int]) -> str | None:
        """Start the measurement by itself once per engine set-up ``key``
        (engine name, engines, Hash) that has no up-to-date result. Returns
        the outcome, or None when it was already tried for this set-up (a
        failed or skipped attempt is not repeated on every page refresh;
        the button can always ask again)."""
        if self._auto_key == key:
            return None
        outcome = self.start_benchmark()
        if outcome in (BENCH_STARTED, BENCH_RUNNING):
            self._auto_key = key
        return outcome

    def start_benchmark(self) -> str:
        """Start the speed measurement in the background, unless it can't
        run now (a job, no engine) or already runs."""
        if self.benchmark_running:
            return BENCH_RUNNING
        pool = self.pool
        if pool is None or not getattr(pool, "available", False):
            return BENCH_NO_ENGINE
        if self.busy_reason() is not None:
            return BENCH_BUSY
        # No await between the checks and setting the flag.
        self.benchmark_running = True
        self.benchmark_error = None
        self._bench_task = asyncio.create_task(self._run_benchmark(), name="pc-benchmark")
        return BENCH_STARTED

    async def _run_benchmark(self) -> None:
        try:
            async with self._lock:
                if self.jobs_active():
                    self.benchmark_error = BUSY_MESSAGE
                    return
                result = await pc_benchmark.measure(self.pool)
            async with async_session() as session:
                await pc_benchmark.save(session, result)
        except pc_benchmark.BenchmarkError as e:
            self.benchmark_error = str(e)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("Speed measurement failed")
            self.benchmark_error = f"The measurement failed: {e}"
        finally:
            self.benchmark_running = False
