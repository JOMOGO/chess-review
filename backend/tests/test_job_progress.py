"""Job progress during a game's analysis: the counters (incl. the deep pass)
reach the ImportJob row mid-game at a calm, shared interval; migration 5
adds the deep-pass columns to existing databases. No Stockfish."""

import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from chess_review import migrations
from chess_review.config import settings
from chess_review.db import async_session
from chess_review.models import ImportJob, Player
from chess_review.schemas import ImportStatusResponse
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState

from test_analysis_pipeline import RUY_EXCHANGE, FakeOrchestrator, _setup


class _Recorder(FakeOrchestrator):
    """Reads the job row at every deep-pass search, i.e. while the game is
    still being analysed."""

    def __init__(self, jid: uuid.UUID, fail_deep: bool = False) -> None:
        super().__init__(fail_deep=fail_deep)
        self.jid = jid
        self.seen: list[tuple[int, int, int]] = []

    async def analyze_position(self, fen, min_depth=None, **kw):  # type: ignore[no-untyped-def]
        if min_depth == settings.deep_depth:
            async with async_session() as s:
                job = await s.get(ImportJob, self.jid)
                assert job is not None
                self.seen.append(
                    (job.analyzed_positions, job.deep_analyzed_positions, job.deep_total_positions)
                )
        return await super().analyze_position(fen, min_depth, **kw)


async def test_counters_move_during_the_game(session, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(tasks, "PROGRESS_WRITE_INTERVAL_S", 0.0)
    gid, jid = await _setup(session, RUY_EXCHANGE)
    orch = _Recorder(jid)
    stats = tasks._Stats()
    progress = JobState()
    assert await tasks._analyze_single_game(gid, jid, None, orch, stats, progress) is True

    assert len(orch.seen) >= 2
    # Before the first deep search the inventory positions and the deep
    # total are already on the row; the deep count climbs search by search.
    first = orch.seen[0]
    assert first[0] == stats.analyzed > 0
    assert first[1] == 0 and first[2] == stats.deep_total > 0
    assert [s[1] for s in orch.seen] == list(range(len(orch.seen)))
    assert stats.deep_done == stats.deep_total
    assert (progress.deep_done, progress.deep_total) == (stats.deep_done, stats.deep_total)
    async with async_session() as s:
        job = await s.get(ImportJob, jid)
        assert job is not None
        assert job.deep_analyzed_positions == job.deep_total_positions == stats.deep_total
        assert job.analyzed_games == 1


async def test_writes_are_throttled(session, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(tasks, "PROGRESS_WRITE_INTERVAL_S", 3600.0)
    gid, jid = await _setup(session, RUY_EXCHANGE)
    stats = tasks._Stats()
    stats.last_progress_write = time.monotonic()  # just written
    orch = _Recorder(jid)
    assert await tasks._analyze_single_game(gid, jid, None, orch, stats, JobState()) is True
    # Nothing reached the row mid-game; the end-of-game write still does.
    assert all(seen == (0, 0, 0) for seen in orch.seen)
    async with async_session() as s:
        job = await s.get(ImportJob, jid)
        assert job is not None and job.deep_total_positions == stats.deep_total > 0


async def test_failed_deep_pass_takes_its_positions_out_of_the_total(session) -> None:  # type: ignore[no-untyped-def]
    gid, jid = await _setup(session, RUY_EXCHANGE)
    stats = tasks._Stats()
    orch = FakeOrchestrator(fail_deep=True)
    assert await tasks._analyze_single_game(gid, jid, None, orch, stats, JobState()) is False
    assert stats.deep_done == stats.deep_total == 0


# --- migration 5 ------------------------------------------------------------------------------

_OLD_IMPORT_JOBS = """
CREATE TABLE import_jobs (
    id CHAR(32) PRIMARY KEY, player_id CHAR(32) NOT NULL, status TEXT NOT NULL,
    total_games INTEGER, imported_games INTEGER, analyzed_positions INTEGER,
    total_positions INTEGER, analyzed_games INTEGER, cache_hits INTEGER,
    cloud_hits INTEGER, tablebase_hits INTEGER, engine_hits INTEGER,
    error TEXT, started_at DATETIME, completed_at DATETIME
)
"""


async def test_step5_adds_columns_and_old_rows_read_as_zero(tmp_path: Path) -> None:
    eng = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "old.db").as_posix())
    try:
        jid = uuid.uuid4().hex
        async with eng.begin() as conn:
            await conn.execute(text(_OLD_IMPORT_JOBS))
            await conn.execute(text(
                "INSERT INTO import_jobs VALUES (:id, :pid, 'done', 1, 1, 10, 10, 1, 0, 0, 0, 10,"
                " NULL, '2026-01-01 00:00:00', NULL)"
            ), {"id": jid, "pid": uuid.uuid4().hex})
            summary = await migrations._step5_add_deep_progress_columns(conn)
            assert summary == "2 column(s) added"
            row = (await conn.execute(text(
                "SELECT * FROM import_jobs WHERE id = :id"), {"id": jid},
            )).mappings().one()
            assert row["deep_analyzed_positions"] == 0
            assert row["deep_total_positions"] == 0
            # The status endpoint's model accepts the old row.
            status = ImportStatusResponse.model_validate({**row, "id": uuid.UUID(jid)})
            assert status.deep_total_positions == 0
            # Running it again changes nothing.
            assert await migrations._step5_add_deep_progress_columns(conn) == (
                "columns already present"
            )
    finally:
        await eng.dispose()


async def test_step5_is_a_no_op_on_a_new_or_empty_database(tmp_path: Path) -> None:
    from chess_review.db import Base

    eng = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "new.db").as_posix())
    try:
        async with eng.begin() as conn:
            assert await migrations._step5_add_deep_progress_columns(conn) == (
                "no import_jobs table"
            )
            await conn.run_sync(Base.metadata.create_all)
            assert await migrations._step5_add_deep_progress_columns(conn) == (
                "columns already present"
            )
            await conn.execute(insert(Player).values(
                id=uuid.uuid4(), provider="chesscom", username="a", username_lower="a",
            ))
            pid = (await conn.execute(select(Player.id))).scalar_one()
            await conn.execute(insert(ImportJob).values(id=uuid.uuid4(), player_id=pid))
            job = (await conn.execute(select(ImportJob.deep_total_positions))).scalar_one()
            assert job == 0
    finally:
        await eng.dispose()
