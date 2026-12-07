"""Cancelling a job: the task manager, the analysis queue, the engine pool and
the cancel endpoint. No Stockfish, no network."""

import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import chess
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.api import players as players_api
from chess_review.db import async_session
from chess_review.engine import analysis_orchestrator as orchestrator_mod
from chess_review.engine import stockfish_pool as pool_mod
from chess_review.engine.stockfish_pool import StockfishPool
from chess_review.models import Game, ImportJob
from chess_review.taskqueue import manager as manager_mod
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState, TaskManager
from chess_review.util.fen import fen_key

from conftest import make_game, make_player
from test_analysis_pipeline import FakeOrchestrator


async def _until(cond: Any, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not cond():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


# --- TaskManager ------------------------------------------------------------------------------

async def test_cancel_running_job() -> None:
    tm = TaskManager(max_concurrent=2)
    await tm.start()
    started = asyncio.Event()
    seen: list[JobState] = []

    async def job(*, progress: JobState) -> None:
        seen.append(progress)
        started.set()
        await asyncio.Event().wait()

    try:
        job_id = await tm.enqueue(job, job_key="k1")
        await asyncio.wait_for(started.wait(), 5)
        assert tm.find("k1") == job_id
        assert await tm.cancel("k1") is True
        state = tm.get_status(job_id)
        assert state is not None and state.status == "cancelled"
        assert state.cancel_requested and state.completed_at is not None
        assert seen[0] is state
        # Task and key are gone; cancelling again does nothing.
        assert tm.find("k1") is None and job_id not in tm._tasks
        assert await tm.cancel("k1") is False
    finally:
        await tm.stop()


async def test_cancel_job_waiting_for_a_slot_never_runs() -> None:
    tm = TaskManager(max_concurrent=1)
    await tm.start()
    ran: list[str] = []
    first_started = asyncio.Event()

    async def blocker(*, progress: JobState) -> None:
        first_started.set()
        await asyncio.Event().wait()

    async def second(*, progress: JobState) -> None:
        ran.append("second")

    try:
        await tm.enqueue(blocker, job_key="a")
        await asyncio.wait_for(first_started.wait(), 5)
        second_id = await tm.enqueue(second, job_key="b")
        await asyncio.sleep(0.05)  # it is waiting on the semaphore now
        assert await tm.cancel("b") is True
        state = tm.get_status(second_id)
        assert state is not None and state.status == "cancelled"
        assert await tm.cancel("a") is True
        await asyncio.sleep(0.05)
        assert ran == []
    finally:
        await tm.stop()


async def test_cancel_before_the_loop_picked_it_up() -> None:
    tm = TaskManager(max_concurrent=1)  # loop not started yet
    ran: list[str] = []

    async def job(*, progress: JobState) -> None:
        ran.append("ran")

    job_id = await tm.enqueue(job, job_key="queued")
    assert await tm.cancel("queued") is True
    await tm.start()
    try:
        await _until(lambda: tm.get_status(job_id) is None or tm.get_status(job_id).status == "cancelled")  # type: ignore[union-attr]
        assert ran == []
    finally:
        await tm.stop()


async def test_unknown_key_is_not_cancelled() -> None:
    tm = TaskManager()
    assert await tm.cancel("nope") is False


async def test_stop_cancels_running_jobs_without_a_cancel_request() -> None:
    tm = TaskManager(max_concurrent=2)
    await tm.start()
    started = asyncio.Event()
    flags: list[bool] = []

    async def job(*, progress: JobState) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            flags.append(progress.cancel_requested)
            raise

    job_id = await tm.enqueue(job, job_key="k")
    await asyncio.wait_for(started.wait(), 5)
    await tm.stop()
    state = tm.get_status(job_id)
    assert state is not None and state.status == "cancelled"
    # App closing is not a user cancel: tasks leave their row alone.
    assert flags == [False]


async def test_finished_jobs_are_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_mod, "_FINISHED_KEPT", 3)
    tm = TaskManager(max_concurrent=4)
    await tm.start()

    async def quick(*, progress: JobState) -> None:
        return None

    try:
        ids = [await tm.enqueue(quick, job_key=f"j{i}") for i in range(6)]
        await _until(lambda: len(tm._finished) >= 3 and not tm._tasks)
        await asyncio.sleep(0.05)
        assert set(tm._jobs) == set(ids[-3:])
        assert tm._keys == {} and tm._tasks == {}
    finally:
        await tm.stop()


# --- the engine pool ---------------------------------------------------------------------------

class _Transport:
    def __init__(self) -> None:
        self.closed = False

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


class _Engine:
    def __init__(self, ping_ok: bool = True) -> None:
        self.transport = _Transport()
        self.ping_ok = ping_ok
        self.quit_called = False
        self.pings = 0

    async def ping(self) -> None:
        self.pings += 1
        if not self.ping_ok:
            await asyncio.Event().wait()  # never answers

    async def quit(self) -> None:
        self.quit_called = True
        self.transport.closed = True


def _pool_with(engine: _Engine) -> StockfishPool:
    pool = StockfishPool("", pool_size=1)
    pool._started = True
    pool._engines.append(engine)  # type: ignore[arg-type]
    pool._available.put_nowait(engine)  # type: ignore[arg-type]
    return pool


async def test_interrupted_engine_settles_before_it_is_handed_out_again() -> None:
    eng = _Engine()
    pool = _pool_with(eng)
    got = await pool.acquire()
    assert got is eng
    pool.release(got, interrupted=True)
    again = await asyncio.wait_for(pool.acquire(), 5)
    assert again is eng and eng.pings == 1 and not eng.quit_called
    pool.release(again)
    await pool.stop()


async def test_engine_that_does_not_settle_is_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pool_mod, "SETTLE_TIMEOUT_S", 0.05)
    stuck = _Engine(ping_ok=False)
    fresh = _Engine()
    pool = _pool_with(stuck)

    async def spawn_one() -> _Engine:
        return fresh

    monkeypatch.setattr(pool, "_spawn_one", spawn_one)
    got = await pool.acquire()
    pool.release(got, interrupted=True)
    replacement = await asyncio.wait_for(pool.acquire(), 5)
    assert replacement is fresh
    assert stuck.quit_called and stuck not in pool._engines
    pool.release(replacement)
    await pool.stop()
    assert fresh.quit_called


async def test_stop_during_settle_leaves_no_engine_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pool_mod, "SETTLE_TIMEOUT_S", 0.05)
    stuck = _Engine(ping_ok=False)
    spawned: list[_Engine] = []
    pool = _pool_with(stuck)

    async def spawn_one() -> _Engine:
        eng = _Engine()
        spawned.append(eng)
        return eng

    monkeypatch.setattr(pool, "_spawn_one", spawn_one)
    got = await pool.acquire()
    pool.release(got, interrupted=True)
    await pool.stop()
    assert stuck.quit_called
    # A replacement started during stop is quit, never handed out.
    assert all(e.quit_called for e in spawned)
    assert not pool.available


# --- the analysis queue and the endpoint ------------------------------------------------------

class _PinPool:
    """Engine pool with one fake engine; records how it was released."""

    available = True
    pool_size = 1

    def __init__(self) -> None:
        self.engine = object()
        self.free = asyncio.Queue[object]()
        self.free.put_nowait(self.engine)
        self.releases: list[bool] = []

    async def acquire(self) -> object:
        return await self.free.get()

    def release(self, engine: object, *, interrupted: bool = False) -> None:
        self.releases.append(interrupted)
        self.free.put_nowait(engine)


class _BlockingOrchestrator(FakeOrchestrator):
    def __init__(self, block_fen: str) -> None:
        super().__init__()
        self.block_fen = block_fen
        self.blocked = asyncio.Event()
        self.closed = False

    async def analyze_position(self, fen, min_depth=None, **kw):  # type: ignore[no-untyped-def]
        if fen == self.block_fen:
            self.blocked.set()
            await asyncio.Event().wait()  # a search that never ends
        return await super().analyze_position(fen, min_depth, **kw)

    async def close(self) -> None:
        self.closed = True


def _key_after(sans: list[str]) -> str:
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    return fen_key(board)


async def test_cancel_endpoint_stops_the_job_mid_game(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await make_player(session)
    done_game = await make_game(session, player, ["e4", "e5"],
                                played_at=datetime(2026, 2, 1, tzinfo=timezone.utc))
    cut_game = await make_game(session, player, ["d4", "d5"],
                               played_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    await session.commit()
    job_id = await tasks.create_reanalysis_job(player.id, 2)

    orch = _BlockingOrchestrator(_key_after(["d4"]))
    monkeypatch.setattr(orchestrator_mod, "AnalysisOrchestrator", lambda pool: orch)
    pool = _PinPool()
    tm = TaskManager(max_concurrent=1)
    await tm.start()
    app = FastAPI()
    app.include_router(players_api.router, prefix="/api")
    app.state.task_manager = tm
    app.state.sf_pool = pool
    try:
        await tm.enqueue(tasks.reanalyze_player, str(player.id), job_key=str(job_id),
                         sf_pool=pool, job_id=str(job_id))
        await asyncio.wait_for(orch.blocked.wait(), 5)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as http:
            resp = await http.post(f"/api/players/{player.id}/import/cancel")
            assert resp.status_code == 200
            assert resp.json() == {"cancelled": True, "job_id": str(job_id)}
            # Nothing left to cancel.
            again = await http.post(f"/api/players/{player.id}/import/cancel")
            assert again.json() == {"cancelled": False, "job_id": None}
            missing = await http.post(f"/api/players/{uuid.uuid4()}/import/cancel")
            assert missing.status_code == 404

        async with async_session() as s:
            job = await s.get(ImportJob, job_id)
            assert job is not None and job.status == "cancelled"
            assert job.completed_at is not None and job.error is None
            assert job.analyzed_games == 1
            finished = await s.get(Game, done_game.id)
            interrupted = await s.get(Game, cut_game.id)
            assert finished is not None and finished.analyzed_at is not None
            assert interrupted is not None and interrupted.analyzed_at is None
        # The engine went back (flagged as interrupted) and the orchestrator
        # was closed; the player's lock is free for the next job.
        assert pool.releases == [False, True]
        assert pool.free.qsize() == 1
        assert orch.closed
        assert not tasks._player_lock(player.id).locked()
    finally:
        await tm.stop()


async def test_cancel_during_an_import(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Import and analysis run side by side; cancelling stops both, closes
    the chess.com client and frees the player for the next job."""
    player = await make_player(session)
    game = await make_game(session, player, ["d4", "d5"])
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()

    orch = _BlockingOrchestrator(_key_after(["d4"]))
    monkeypatch.setattr(orchestrator_mod, "AnalysisOrchestrator", lambda pool: orch)
    closed: list[bool] = []

    class _Client:
        async def close(self) -> None:
            closed.append(True)

    # The stored game without analysis is queued by the import itself; the
    # account's download then never ends.
    async def slow_account(session, pid, jid, account, client, stats, progress, game_queue, **kw):  # type: ignore[no-untyped-def]
        await asyncio.Event().wait()  # still downloading when the cancel comes

    monkeypatch.setattr(tasks, "ChessComClient", _Client)
    monkeypatch.setattr(tasks, "_import_account", slow_account)
    pool = _PinPool()
    tm = TaskManager(max_concurrent=1)
    await tm.start()
    try:
        await tm.enqueue(tasks.import_and_analyze, str(player.id), job_key=str(job.id),
                         job_id=str(job.id), sf_pool=pool)
        await asyncio.wait_for(orch.blocked.wait(), 5)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(task_manager=tm)))
        async with async_session() as s:
            result = await players_api.cancel_import(player.id, request, session=s)  # type: ignore[arg-type]
        assert result.cancelled is True
        async with async_session() as s:
            stored = await s.get(ImportJob, job.id)
            assert stored is not None and stored.status == "cancelled"
            g = await s.get(Game, game.id)
            assert g is not None and g.analyzed_at is None
        assert closed == [True] and orch.closed
        assert pool.releases == [True] and pool.free.qsize() == 1
        assert not tasks._player_lock(player.id).locked()
    finally:
        await tm.stop()


async def test_cancel_marks_a_job_that_never_started(session: AsyncSession) -> None:
    """A row that is still pending but has no task (or one that has not run
    yet) is closed as cancelled too."""
    player = await make_player(session)
    await session.commit()
    job_id = await tasks.create_reanalysis_job(player.id, 1)
    tm = TaskManager()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(task_manager=tm)))
    async with async_session() as s:
        result = await players_api.cancel_import(player.id, request, session=s)  # type: ignore[arg-type]
    assert result.cancelled is True and result.job_id == job_id
    async with async_session() as s:
        job = await s.get(ImportJob, job_id)
        assert job is not None and job.status == "cancelled"


async def test_cancelled_status_is_not_overwritten_by_a_finished_job(session: AsyncSession) -> None:
    player = await make_player(session)
    job = ImportJob(player_id=player.id, status="done")
    session.add(job)
    await session.commit()
    assert await tasks.mark_job_cancelled(job.id) is False
    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None and stored.status == "done"


async def test_cancelled_jobs_are_not_marked_interrupted_at_startup(session: AsyncSession) -> None:
    player = await make_player(session)
    session.add(ImportJob(player_id=player.id, status="cancelled"))
    await session.commit()
    assert await tasks.fail_interrupted_jobs() == 0
