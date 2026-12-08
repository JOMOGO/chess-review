"""Import flow: month selection, retries, skipped months, no re-queueing of
analyzed games, and one job per player. No network (respx), no Stockfish."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import chess
import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.api import players as players_api
from chess_review.db import async_session
from chess_review.ingestion import pgn_parser
from chess_review.ingestion.chesscom import (
    BASE_URL,
    ChessComClient,
    PlayerNotFoundError,
    select_archives,
)
from chess_review.models import Game, ImportJob, Player
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState

from conftest import make_game, make_player, set_watermark

USER = "testplayer"
ARCHIVES_URL = f"{BASE_URL}/player/{USER}/games/archives"


def _month_url(year: int, month: int) -> str:
    return f"{BASE_URL}/player/{USER}/games/{year:04d}/{month:02d}"


def _variation(sans: list[str]) -> str:
    board = chess.Board()
    moves = []
    for s in sans:
        mv = board.parse_san(s)
        moves.append(mv)
        board.push(mv)
    return chess.Board().variation_san(moves)


def _raw(game_id: str, sans: list[str], end: datetime) -> dict[str, Any]:
    pgn = (
        f'[Event "Live Chess"]\n[White "{USER}"]\n[Black "opponent"]\n'
        '[Result "1-0"]\n[WhiteElo "1500"]\n[BlackElo "1500"]\n'
        f'[TimeControl "180"]\n\n{_variation(sans)} 1-0\n'
    )
    return {
        "url": f"https://www.chess.com/game/live/{game_id}",
        "pgn": pgn,
        "time_class": "blitz",
        "end_time": int(end.timestamp()),
    }


@pytest.fixture(autouse=True)
def no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ChessComClient, "retry_delays", (0.0, 0.0, 0.0))


@pytest.fixture
def chesscom() -> Iterator[respx.MockRouter]:
    # Any request without a matching route fails the test (no real network).
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        yield router


def _archives(router: respx.MockRouter, months: list[tuple[int, int]]) -> None:
    router.get(ARCHIVES_URL).mock(return_value=httpx.Response(
        200, json={"archives": [_month_url(y, m) for y, m in months]},
    ))


# --- month selection -------------------------------------------------------------

def test_select_archives_from_month_inclusive() -> None:
    urls = [_month_url(2025, 12), _month_url(2026, 1), _month_url(2026, 2), "https://x/odd"]
    assert select_archives(urls, None) == urls
    assert select_archives(urls, (2026, 1)) == urls[1:]
    # An unreadable URL is always kept.
    assert select_archives(urls, (2027, 1)) == ["https://x/odd"]


def test_import_since_month() -> None:
    assert tasks.import_since_month(None, full=False) is None
    ts = datetime(2026, 4, 15, 10, 0, tzinfo=timezone.utc)
    assert tasks.import_since_month(ts, full=True) is None
    assert tasks.import_since_month(ts, full=False) == (2026, 4)
    # SQLite returns naive datetimes; they are UTC.
    assert tasks.import_since_month(ts.replace(tzinfo=None), full=False) == (2026, 4)
    # Early on the 1st the previous month is re-read as well.
    assert tasks.import_since_month(
        datetime(2026, 5, 1, 0, 30, tzinfo=timezone.utc), full=False,
    ) == (2026, 4)


def test_import_watermark_stops_at_oldest_skipped_month() -> None:
    now = datetime(2026, 6, 10, tzinfo=timezone.utc)
    assert tasks.import_watermark(now, []) == now
    assert tasks.import_watermark(now, ["2026/02", "2026/05"]) == datetime(2026, 2, 1, tzinfo=timezone.utc)
    assert tasks.import_watermark(now, ["https://x/odd"]) == now


async def test_only_months_since_last_import_are_fetched(chesscom: respx.MockRouter) -> None:
    _archives(chesscom, [(2026, 1), (2026, 2), (2026, 3), (2026, 4)])
    old = [chesscom.get(_month_url(2026, m)).mock(return_value=httpx.Response(200, json={"games": []}))
           for m in (1, 2)]
    new = [chesscom.get(_month_url(2026, m)).mock(return_value=httpx.Response(200, json={"games": []}))
           for m in (3, 4)]
    client = ChessComClient()
    try:
        result = await client.get_games(USER, (2026, 3))
    finally:
        await client.close()
    assert [r.call_count for r in old] == [0, 0]
    assert [r.call_count for r in new] == [1, 1]
    assert result.months_requested == 2 and result.skipped_months == []


# --- retries and skipped months ----------------------------------------------------

async def test_month_is_retried_after_transient_errors(chesscom: respx.MockRouter) -> None:
    _archives(chesscom, [(2026, 4)])
    game = _raw("2001", ["e4", "e5"], datetime(2026, 4, 2, tzinfo=timezone.utc))
    route = chesscom.get(_month_url(2026, 4)).mock(side_effect=[
        httpx.ConnectTimeout("timed out"),
        httpx.Response(429),
        httpx.Response(503),
        httpx.Response(200, json={"games": [game]}),
    ])
    client = ChessComClient()
    try:
        result = await client.get_games(USER)
    finally:
        await client.close()
    assert route.call_count == 4
    assert result.skipped_months == []
    assert [g["url"] for g in result.games] == [game["url"]]


async def test_month_that_keeps_failing_is_skipped(chesscom: respx.MockRouter) -> None:
    _archives(chesscom, [(2026, 3), (2026, 4), (2026, 5)])
    g3 = _raw("3001", ["e4"], datetime(2026, 3, 2, tzinfo=timezone.utc))
    g5 = _raw("5001", ["d4"], datetime(2026, 5, 2, tzinfo=timezone.utc))
    chesscom.get(_month_url(2026, 3)).mock(return_value=httpx.Response(200, json={"games": [g3]}))
    bad = chesscom.get(_month_url(2026, 4)).mock(side_effect=httpx.ConnectError("refused"))
    chesscom.get(_month_url(2026, 5)).mock(return_value=httpx.Response(200, json={"games": [g5]}))
    client = ChessComClient()
    try:
        result = await client.get_games(USER)
    finally:
        await client.close()
    assert bad.call_count == 1 + len(ChessComClient.retry_delays)
    assert result.skipped_months == ["2026/04"]
    # Newest month first; the rest of the import goes on.
    assert [g["url"] for g in result.games] == [g5["url"], g3["url"]]


async def test_archive_list_is_retried(chesscom: respx.MockRouter) -> None:
    route = chesscom.get(ARCHIVES_URL).mock(side_effect=[
        httpx.ReadTimeout("slow"),
        httpx.Response(200, json={"archives": []}),
    ])
    client = ChessComClient()
    try:
        result = await client.get_games(USER)
    finally:
        await client.close()
    assert route.call_count == 2 and result.games == []


async def test_unknown_username_gives_readable_error(chesscom: respx.MockRouter) -> None:
    chesscom.get(ARCHIVES_URL).mock(return_value=httpx.Response(404, json={"message": "not found"}))
    client = ChessComClient()
    try:
        with pytest.raises(PlayerNotFoundError) as exc:
            await client.get_games(USER)
    finally:
        await client.close()
    assert f"chess.com user '{USER}' was not found" in str(exc.value)
    assert "httpx" not in str(exc.value) and "https://" not in str(exc.value)


# --- the importer -------------------------------------------------------------------

async def _drain(queue: "asyncio.Queue[str]") -> list[str]:
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


async def _new_job(session: AsyncSession, player: Player) -> ImportJob:
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    return job


async def test_import_skips_stored_games_and_queues_only_unanalyzed(
    session: AsyncSession, chesscom: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await make_player(session, USER)
    await set_watermark(session, player, datetime(2026, 4, 15, tzinfo=timezone.utc))
    analyzed = await make_game(session, player, ["e4", "e5"], analyzed=True)
    analyzed.provider_game_id = "4001"
    # Unanalyzed and from a month that is not fetched again: still queued.
    pending = await make_game(session, player, ["d4", "d5"], analyzed=False,
                              played_at=datetime(2026, 1, 5, tzinfo=timezone.utc))
    pending.provider_game_id = "1001"
    job = await _new_job(session, player)

    _archives(chesscom, [(2026, 1), (2026, 2), (2026, 3), (2026, 4), (2026, 5)])
    early = [chesscom.get(_month_url(2026, m)).mock(return_value=httpx.Response(200, json={"games": []}))
             for m in (1, 2, 3)]
    stored_raw = _raw("4001", ["e4", "e5"], datetime(2026, 4, 3, tzinfo=timezone.utc))
    new_raw = _raw("5001", ["c4", "e5", "Nc3"], datetime(2026, 5, 3, tzinfo=timezone.utc))
    chesscom.get(_month_url(2026, 4)).mock(return_value=httpx.Response(200, json={"games": [stored_raw]}))
    chesscom.get(_month_url(2026, 5)).mock(return_value=httpx.Response(200, json={"games": [new_raw]}))

    parsed_ids: list[str] = []
    real_parse = pgn_parser.parse_chesscom_game

    def counting_parse(raw: dict[str, Any], username: str) -> dict[str, Any]:
        parsed_ids.append(pgn_parser.chesscom_game_id(raw))
        return real_parse(raw, username)

    monkeypatch.setattr(pgn_parser, "parse_chesscom_game", counting_parse)

    stats = tasks._Stats()
    queue: asyncio.Queue[str] = asyncio.Queue()
    await tasks._import_games(player.id, job.id, stats, JobState(), queue)

    assert [r.call_count for r in early] == [0, 0, 0]
    assert parsed_ids == ["5001"]  # the stored game's PGN is never parsed
    items = await _drain(queue)
    assert items[-1] == tasks._SENTINEL
    async with async_session() as s:
        new_game = (await s.execute(select(Game).where(Game.provider_game_id == "5001"))).scalar_one()
        assert set(items[:-1]) == {str(pending.id), str(new_game.id)}
        stored_job = await s.get(ImportJob, job.id)
        assert stored_job is not None
        assert (stored_job.total_games, stored_job.imported_games) == (2, 2)
        # 3 distinct positions for d4 d5 + 4 for c4 e5 Nc3.
        assert stored_job.total_positions == 3 + 4
        stored_player = await s.get(Player, player.id)
        assert stored_player is not None
        assert stored_player.total_games_imported == 3
        assert stored_player.last_imported_at is not None
        assert tasks._as_utc(stored_player.last_imported_at) > datetime(2026, 4, 15, tzinfo=timezone.utc)
    assert (stats.new_games, stats.imported, stats.total_games) == (1, 2, 2)


class _FakePool:
    available = True
    pool_size = 1


async def _drain_analysis(pid, jid, sf_pool, stats, progress, game_queue):  # type: ignore[no-untyped-def]
    while await game_queue.get() != tasks._SENTINEL:
        stats.games_done += 1


async def test_import_without_new_games_ends_done_at_zero(
    session: AsyncSession, chesscom: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await make_player(session, USER)
    game = await make_game(session, player, ["e4", "e5"], analyzed=True)
    game.provider_game_id = "4001"
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()
    _archives(chesscom, [(2026, 4)])
    chesscom.get(_month_url(2026, 4)).mock(return_value=httpx.Response(200, json={
        "games": [_raw("4001", ["e4", "e5"], datetime(2026, 4, 3, tzinfo=timezone.utc))],
    }))
    monkeypatch.setattr(tasks, "_analyze_from_queue", _drain_analysis)

    await tasks.import_and_analyze(str(player.id), job_id=str(job.id), sf_pool=_FakePool(), progress=JobState())

    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None
        assert stored.status == "done" and stored.error is None
        assert (stored.total_games, stored.imported_games, stored.analyzed_games) == (0, 0, 0)
        assert stored.total_positions == 0


async def test_skipped_month_is_reported_and_retried_next_time(
    session: AsyncSession, chesscom: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await make_player(session, USER)
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()
    _archives(chesscom, [(2026, 3), (2026, 4), (2026, 5)])
    chesscom.get(_month_url(2026, 3)).mock(return_value=httpx.Response(200, json={
        "games": [_raw("3001", ["e4", "e5"], datetime(2026, 3, 3, tzinfo=timezone.utc))],
    }))
    chesscom.get(_month_url(2026, 4)).mock(return_value=httpx.Response(429))
    chesscom.get(_month_url(2026, 5)).mock(return_value=httpx.Response(200, json={
        "games": [_raw("5001", ["d4", "d5"], datetime(2026, 5, 3, tzinfo=timezone.utc))],
    }))
    monkeypatch.setattr(tasks, "_analyze_from_queue", _drain_analysis)

    await tasks.import_and_analyze(str(player.id), job_id=str(job.id), sf_pool=_FakePool(), progress=JobState())

    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None
        assert stored.status == "done"
        assert stored.error is not None and "04-2026" in stored.error
        assert stored.imported_games == 2
        stored_player = await s.get(Player, player.id)
        assert stored_player is not None and stored_player.last_imported_at is not None
        assert tasks._as_utc(stored_player.last_imported_at) == datetime(2026, 4, 1, tzinfo=timezone.utc)
        # So the next incremental import starts at (or before) April again.
        since = tasks.import_since_month(stored_player.last_imported_at, full=False)
        assert since is not None and since <= (2026, 4)


async def test_unknown_username_fails_job_with_readable_message(
    session: AsyncSession, chesscom: respx.MockRouter,
) -> None:
    player = await make_player(session, USER)
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()
    chesscom.get(ARCHIVES_URL).mock(return_value=httpx.Response(404))

    with pytest.raises(PlayerNotFoundError):
        await tasks.import_and_analyze(str(player.id), job_id=str(job.id), sf_pool=_FakePool(), progress=JobState())

    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None and stored.status == "failed"
        assert stored.error is not None and "was not found" in stored.error
        stored_player = await s.get(Player, player.id)
        assert stored_player is not None and stored_player.last_imported_at is None


# --- one job per player ---------------------------------------------------------------

class _FakeTaskManager:
    def __init__(self) -> None:
        self.enqueued: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

    async def enqueue(self, func: Any, *args: Any, **kwargs: Any) -> uuid.UUID:
        self.enqueued.append((func, args, kwargs))
        return uuid.uuid4()


def _request(tm: _FakeTaskManager) -> Any:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(task_manager=tm, sf_pool=_FakePool())))


async def test_start_import_returns_the_active_job(session: AsyncSession) -> None:
    player = await make_player(session, USER)
    await session.commit()
    tm = _FakeTaskManager()

    async with async_session() as s:
        first = await players_api.start_import(player.id, _request(tm), full=True, session=s)
    async with async_session() as s:
        second = await players_api.start_import(player.id, _request(tm), session=s)
    assert first["job_id"] == second["job_id"]
    assert (first["started"], second["started"]) == (True, False)
    assert len(tm.enqueued) == 1
    assert tm.enqueued[0][2]["full"] is True

    # Once it has finished, a new import is started.
    async with async_session() as s:
        job = await s.get(ImportJob, uuid.UUID(first["job_id"]))
        assert job is not None
        job.status = "done"
        await s.commit()
    async with async_session() as s:
        third = await players_api.start_import(player.id, _request(tm), session=s)
    assert third["job_id"] != first["job_id"] and third["started"] is True
    assert len(tm.enqueued) == 2


async def test_start_import_http_full_flag(session: AsyncSession) -> None:
    """The query parameter the frontend sends reaches the task (bare app,
    no lifespan, so no Stockfish and no download)."""
    from fastapi import FastAPI

    player = await make_player(session, USER)
    await session.commit()
    app = FastAPI()
    app.include_router(players_api.router, prefix="/api")
    tm = _FakeTaskManager()
    app.state.task_manager = tm
    app.state.sf_pool = _FakePool()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        resp = await http.post(f"/api/players/{player.id}/import?full=true")
        assert resp.status_code == 200 and resp.json()["started"] is True
        again = await http.post(f"/api/players/{player.id}/import")
        assert again.json() == {"job_id": resp.json()["job_id"], "started": False}
    assert len(tm.enqueued) == 1 and tm.enqueued[0][2]["full"] is True


async def test_start_import_returns_pending_recovery_job(session: AsyncSession) -> None:
    player = await make_player(session, USER)
    await session.commit()
    recovery_id = await tasks.create_reanalysis_job(player.id, 3)
    tm = _FakeTaskManager()
    async with async_session() as s:
        result = await players_api.start_import(player.id, _request(tm), session=s)
    assert result == {"job_id": str(recovery_id), "started": False}
    assert tm.enqueued == []


async def test_concurrent_start_import_requests_start_one_job(session: AsyncSession) -> None:
    player = await make_player(session, USER)
    await session.commit()
    tm = _FakeTaskManager()

    async def call() -> dict[str, str]:
        async with async_session() as s:
            return await players_api.start_import(player.id, _request(tm), session=s)

    results = await asyncio.gather(call(), call(), call())
    assert len({r["job_id"] for r in results}) == 1
    assert len(tm.enqueued) == 1


async def test_reanalysis_and_import_never_analyze_at_the_same_time(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await make_player(session, USER)
    await make_game(session, player, ["e4", "e5"], analyzed=False)
    import_job = ImportJob(player_id=player.id, status="pending")
    session.add(import_job)
    await session.commit()
    recovery_id = await tasks.create_reanalysis_job(player.id, 1)

    events: list[tuple[str, uuid.UUID]] = []

    async def recording_analysis(pid, jid, sf_pool, stats, progress, game_queue):  # type: ignore[no-untyped-def]
        events.append(("start", jid))
        await asyncio.sleep(0.05)  # gives the other job every chance to interleave
        while await game_queue.get() != tasks._SENTINEL:
            pass
        events.append(("end", jid))

    async def fake_import(pid, jid, stats, progress, game_queue, **kwargs):  # type: ignore[no-untyped-def]
        await game_queue.put(tasks._SENTINEL)

    class _Client:
        async def close(self) -> None:
            pass

    monkeypatch.setattr(tasks, "_analyze_from_queue", recording_analysis)
    monkeypatch.setattr(tasks, "_import_games", fake_import)
    monkeypatch.setattr(tasks, "ChessComClient", _Client)

    await asyncio.gather(
        tasks.reanalyze_player(str(player.id), sf_pool=_FakePool(), progress=JobState(),
                               job_id=str(recovery_id)),
        tasks.import_and_analyze(str(player.id), job_id=str(import_job.id), sf_pool=_FakePool(),
                                 progress=JobState()),
    )

    assert [e[0] for e in events] == ["start", "end", "start", "end"]
    assert events[0][1] == events[1][1] and events[2][1] == events[3][1]
    assert {events[0][1], events[2][1]} == {recovery_id, import_job.id}


async def test_reanalysis_job_sets_position_total(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    player = await make_player(session, USER)
    await make_game(session, player, ["e4", "e5", "Nf3"], analyzed=False)  # 4 positions
    await make_game(session, player, ["e4", "c5"], analyzed=False)  # 3, start + e4 shared
    await session.commit()
    recovery_id = await tasks.create_reanalysis_job(player.id, 2)
    monkeypatch.setattr(tasks, "_analyze_from_queue", _drain_analysis)

    await tasks.reanalyze_player(str(player.id), sf_pool=_FakePool(), progress=JobState(),
                                 job_id=str(recovery_id))

    async with async_session() as s:
        job = await s.get(ImportJob, recovery_id)
        assert job is not None and job.status == "done"
        assert job.total_games == 2 and job.total_positions == 4 + 3


async def test_reanalysis_job_without_engine_is_closed(session: AsyncSession) -> None:
    player = await make_player(session, USER)
    await session.commit()
    recovery_id = await tasks.create_reanalysis_job(player.id, 1)

    class _NoEngine:
        available = False

    await tasks.reanalyze_player(str(player.id), sf_pool=_NoEngine(), progress=JobState(),
                                 job_id=str(recovery_id))
    async with async_session() as s:
        job = await s.get(ImportJob, recovery_id)
        assert job is not None and job.status == "failed" and job.error


# --- startup cleanup / status -----------------------------------------------------------

async def test_fail_interrupted_jobs(session: AsyncSession) -> None:
    player = await make_player(session, USER)
    for status in ("running", "pending", "done", "failed"):
        session.add(ImportJob(player_id=player.id, status=status))
    await session.commit()

    assert await tasks.fail_interrupted_jobs() == 2

    async with async_session() as s:
        jobs = (await s.execute(select(ImportJob))).scalars().all()
        assert sorted(j.status for j in jobs) == ["done", "failed", "failed", "failed"]
        interrupted = [j for j in jobs if j.error == tasks.INTERRUPTED_MESSAGE]
        assert len(interrupted) == 2 and all(j.completed_at is not None for j in interrupted)


async def test_import_status_prefers_active_job(session: AsyncSession) -> None:
    player = await make_player(session, USER)
    active = ImportJob(player_id=player.id, status="running",
                       started_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    newer_done = ImportJob(player_id=player.id, status="done",
                           started_at=datetime(2026, 2, 1, tzinfo=timezone.utc))
    session.add_all([active, newer_done])
    await session.commit()
    # An app without a task manager (say, in a test): the row alone.
    request: Any = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    async with async_session() as s:
        shown = await players_api.import_status(player.id, request, session=s)
    assert shown is not None and shown.id == active.id
    assert shown.waiting_until is None and shown.note_is_info is False
