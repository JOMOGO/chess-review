"""In-process async task queue replacing Redis+ARQ."""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine

logger = logging.getLogger(__name__)

# Job statuses in memory. ``cancelled`` means stopped on request (``cancel``);
# a job cut off by ``stop()`` (app closing) also ends as ``cancelled`` here,
# but its ``ImportJob`` row is left for ``fail_interrupted_jobs`` at the next
# start.
FINAL_STATUSES = ("done", "failed", "cancelled")

# How many finished jobs ``get_status`` still knows about.
_FINISHED_KEPT = 20

# How long ``cancel`` / ``stop`` wait for a cancelled job to wind down. The
# job only has to leave its awaits (engines settle in the background, see
# ``StockfishPool.release``), so this is a safety net, not a normal wait.
CANCEL_WAIT_S = 15.0


@dataclass
class JobState:
    status: str = "pending"
    total_items: int = 0
    completed_items: int = 0
    # Deep analysis pass: positions done / picked so far (import jobs).
    deep_done: int = 0
    deep_total: int = 0
    error: str | None = None
    # ``error`` only informs (an account without usable games), it is no
    # problem with the job: the progress card shows it without a warning.
    note_is_info: bool = False
    # While the import sits out a source's request to slow down (a Lichess
    # 429 pause, not the short gap between requests): the source's name and
    # the moment (UTC) it goes on. Cleared when a request got an answer.
    waiting_source: str | None = None
    waiting_until: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    # Set by ``TaskManager.cancel`` before the task is cancelled, so a task
    # can tell a cancel the user asked for from the app closing.
    cancel_requested: bool = False


@dataclass
class _Job:
    id: uuid.UUID
    func: Callable[..., Coroutine[Any, Any, None]]
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    key: str | None


class TaskManager:
    """In-process async task queue. Created at app startup.

    A job can be given a ``key`` when it is enqueued (the ``ImportJob`` id
    for import and reanalysis jobs); ``cancel(key)`` stops it.
    """

    def __init__(self, max_concurrent: int = 2) -> None:
        self._jobs: dict[uuid.UUID, JobState] = {}
        self._finished: list[uuid.UUID] = []
        self._keys: dict[str, uuid.UUID] = {}
        # Keys of finished jobs whose state is still kept (``state_for_key``).
        self._finished_keys: dict[str, uuid.UUID] = {}
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._max_concurrent = max_concurrent
        self._queue: asyncio.Queue[_Job] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._worker_task = asyncio.create_task(self._run_loop())
        logger.info("TaskManager started (max_concurrent=%d)", self._max_concurrent)

    async def stop(self) -> None:
        """Stop taking jobs and cancel the ones that are queued or running
        (app closing). Their ``ImportJob`` rows are not touched: the next
        start marks them as interrupted."""
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=CANCEL_WAIT_S)
            if pending:
                logger.warning("%d job(s) did not stop within %.0fs", len(pending), CANCEL_WAIT_S)
        logger.info("TaskManager stopped")

    async def enqueue(
        self,
        func: Callable[..., Coroutine[Any, Any, None]],
        *args: Any,
        job_key: str | None = None,
        **kwargs: Any,
    ) -> uuid.UUID:
        """Queue ``func(*args, progress=<JobState>, **kwargs)``. ``job_key``
        (not passed to ``func``) names the job for ``cancel``."""
        job_id = uuid.uuid4()
        self._jobs[job_id] = JobState()
        if job_key is not None:
            self._keys[job_key] = job_id
        await self._queue.put(_Job(job_id, func, args, kwargs, job_key))
        logger.info("Enqueued job %s -> %s", job_id, func.__name__)
        return job_id

    def get_status(self, job_id: uuid.UUID) -> JobState | None:
        return self._jobs.get(job_id)

    def has_active_jobs(self) -> bool:
        """True while any job is queued or running (and not being cancelled).

        The live analysis board (``POST /api/analyze``) uses this to run its
        engine on fewer threads while an import/reanalysis is in flight, so a
        single-position search doesn't steal CPU from the import pool.
        """
        return any(
            state.status in ("pending", "running") and not state.cancel_requested
            for state in self._jobs.values()
        )

    def find(self, job_key: str) -> uuid.UUID | None:
        """The id of the job enqueued under ``job_key``, while it is known."""
        return self._keys.get(job_key)

    def state_for_key(self, job_key: str) -> JobState | None:
        """The state of the job enqueued under ``job_key``: while it is
        queued or running, and afterwards as long as its state is kept
        (the last ``_FINISHED_KEPT`` jobs). None when unknown (say, after a
        restart)."""
        job_id = self._keys.get(job_key) or self._finished_keys.get(job_key)
        return self._jobs.get(job_id) if job_id is not None else None

    async def cancel(self, job_key: str, *, timeout: float = CANCEL_WAIT_S) -> bool:
        """Cancel the job enqueued under ``job_key`` and wait (up to
        ``timeout``) until it has stopped. Returns ``False`` when no such
        job is queued or running.

        A job that has not started yet never runs. A running job gets
        ``CancelledError`` at its current ``await``; ``progress.
        cancel_requested`` is set first so it can tell this from shutdown.
        """
        job_id = self._keys.get(job_key)
        if job_id is None:
            return False
        state = self._jobs.get(job_id)
        if state is None or state.status in FINAL_STATUSES:
            return False
        state.cancel_requested = True
        task = self._tasks.get(job_id)
        if task is None:
            # Still in the queue: ``_execute`` sees the flag and skips it.
            logger.info("Cancelled job %s before it started", job_id)
            return True
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done:
            logger.warning("Job %s did not stop within %.0fs after cancel", job_id, timeout)
        return True

    async def _run_loop(self) -> None:
        while True:
            job = await self._queue.get()
            task = asyncio.create_task(self._execute(job), name=f"job-{job.id}")
            self._tasks[job.id] = task

    async def _execute(self, job: _Job) -> None:
        state = self._jobs[job.id]
        try:
            if state.cancel_requested:
                state.status = "cancelled"
                return
            async with self._semaphore:
                state.status = "running"
                state.started_at = datetime.now(timezone.utc)
                logger.info("Starting job %s", job.id)
                await job.func(*job.args, progress=state, **job.kwargs)
                state.status = "done"
                logger.info("Job %s completed", job.id)
        except asyncio.CancelledError:
            # Cancelled while waiting for a slot or while running. Not
            # re-raised: this task is the job, and nothing awaits its result
            # except ``cancel``/``stop``, which only wait for it to end.
            state.status = "cancelled"
            logger.info("Job %s cancelled", job.id)
        except Exception:
            state.status = "failed"
            logger.exception("Job %s failed", job.id)
        finally:
            state.completed_at = datetime.now(timezone.utc)
            self._forget(job)

    def _forget(self, job: _Job) -> None:
        """Drop the finished job's task and key; keep its state for the last
        ``_FINISHED_KEPT`` jobs only, so ``_jobs`` doesn't grow forever."""
        self._tasks.pop(job.id, None)
        if job.key is not None:
            if self._keys.get(job.key) == job.id:
                del self._keys[job.key]
            self._finished_keys[job.key] = job.id
        self._finished.append(job.id)
        while len(self._finished) > _FINISHED_KEPT:
            dropped = self._finished.pop(0)
            self._jobs.pop(dropped, None)
            for key in [k for k, v in self._finished_keys.items() if v == dropped]:
                del self._finished_keys[key]
