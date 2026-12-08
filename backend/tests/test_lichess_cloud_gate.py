"""Lichess cloud evaluations and the Lichess import share lichess.org: one
request at a time for the whole process, no cloud lookup while an export
stream runs, and a 429 stops the cloud. Made-up usernames; no network
(respx), no Stockfish (a fake engine pool)."""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import chess
import chess.engine
import httpx
import pytest
import respx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.config import settings
from chess_review.db import async_session
from chess_review.engine import lichess_cloud
from chess_review.engine.lichess_cloud import CLOUD_EVAL_URL, LichessCloudClient
from chess_review.ingestion import lichess
from chess_review.ingestion.chesscom import BASE_URL as CHESSCOM_URL
from chess_review.ingestion.chesscom import ChessComClient
from chess_review.ingestion.lichess import BASE_URL, LichessClient
from chess_review.models import Game, ImportJob, Player
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState

from conftest import make_player

USER = "GatePlayer"
OPP = "opponent7"
START_FEN = chess.STARTING_FEN
NOW = datetime.now(timezone.utc)


def _ms(ts: datetime) -> int:
    return int(ts.timestamp() * 1000)


def _lichess_game(game_id: str, sans: list[str], created: datetime) -> dict[str, Any]:
    """One finished game as the export sends it (``pgnInJson``)."""
    board = chess.Board()
    parts = []
    for i, san in enumerate(sans):
        board.push_san(san)
        parts.append(f"{i // 2 + 1}. {san}" if i % 2 == 0 else san)
    pgn = (
        f'[Event "Rated game"]\n[White "{USER}"]\n[Black "{OPP}"]\n[Result "1-0"]\n'
        f'[Variant "Standard"]\n[TimeControl "180+2"]\n\n{" ".join(parts)} 1-0\n'
    )
    return {
        "id": game_id, "rated": True, "variant": "standard", "speed": "blitz", "perf": "blitz",
        "createdAt": _ms(created), "lastMoveAt": _ms(created + timedelta(minutes=5)),
        "status": "resign", "winner": "white",
        "players": {
            "white": {"user": {"name": USER, "id": USER.lower()}, "rating": 1500},
            "black": {"user": {"name": OPP, "id": OPP}, "rating": 1500},
        },
        "clock": {"initial": 180, "increment": 2, "totalTime": 260},
        "pgn": pgn,
    }


class _FakeEnginePool:
    """Stands in for ``StockfishPool``: every position is +0.20, the best
    move is the first legal one."""

    available = True
    pool_size = 2

    def __init__(self) -> None:
        self.searches = 0

    async def acquire(self) -> object:
        return object()

    def release(self, engine: object, *, interrupted: bool = False) -> None:
        pass

    async def analyse_on(
        self, engine: object, board: chess.Board, depth: int, **kw: Any,
    ) -> chess.engine.InfoDict:
        self.searches += 1
        await asyncio.sleep(0)
        return {
            "depth": depth,
            "score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE),
            "pv": [next(iter(board.legal_moves))],
        }


class _Cloud:
    """The cloud-eval endpoint: a miss for every position. Records whether
    a Lichess export stream was running at each request, and the most
    requests in flight at once."""

    def __init__(self, router: respx.MockRouter, *, delay: float = 0.0,
                 status: int = 404) -> None:
        self.during_stream: list[bool] = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.delay = delay
        self.status = status
        self.route = router.get(CLOUD_EVAL_URL).mock(side_effect=self.answer)

    async def answer(self, request: httpx.Request) -> httpx.Response:
        self.during_stream.append(lichess.export_streaming())
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.in_flight -= 1
        return httpx.Response(self.status, json={"error": "Not found"})


@pytest.fixture(autouse=True)
def _clean_lichess_state(
    monkeypatch: pytest.MonkeyPatch, lichess_waits: list[float],
) -> list[float]:
    """No stream counted and no 429 pause from another test; retries,
    pauses and gaps are recorded instead of waited for (conftest's
    ``lichess_waits``)."""
    monkeypatch.setattr(lichess, "_export_streams", 0)
    monkeypatch.setattr(lichess, "_importer_waiting", 0)
    monkeypatch.setattr(LichessClient, "retry_delays", (0.0, 0.0, 0.0))
    monkeypatch.setattr(ChessComClient, "retry_delays", (0.0, 0.0, 0.0))
    return lichess_waits


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as r:
        yield r


# --- the cloud client ------------------------------------------------------------------

async def test_one_request_at_a_time_across_jobs(
    router: respx.MockRouter, _clean_lichess_state: list[float],
) -> None:
    """Two jobs (two clients) with lookups in parallel: lichess.org sees
    one request at a time, and the lookups do not wait the importer's gap
    between requests."""
    cloud = _Cloud(router, delay=0.01)
    first, second = LichessCloudClient(), LichessCloudClient()
    try:
        await asyncio.gather(*[
            client.get_eval(f"{START_FEN[:-3]}{n} 1")
            for n in range(1, 7) for client in (first, second)
        ])
    finally:
        await first.close()
        await second.close()
    assert cloud.route.call_count == 12
    assert cloud.max_in_flight == 1
    assert _clean_lichess_state == []


async def test_no_lookup_while_a_stream_runs_and_no_miss_counted(
    router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud = _Cloud(router)
    client = LichessCloudClient()
    try:
        monkeypatch.setattr(lichess, "_export_streams", 1)
        for _ in range(LichessCloudClient._MISS_LIMIT + LichessCloudClient._FAIL_LIMIT):
            assert await client.get_eval(START_FEN) is None
        assert cloud.route.call_count == 0
        # Skips are neither misses nor failures: the cloud is still on.
        assert (client._consecutive_misses, client._consecutive_failures) == (0, 0)
        assert not client.disabled
        monkeypatch.setattr(lichess, "_export_streams", 0)
        assert await client.get_eval(START_FEN) is None  # a real miss now
        assert cloud.route.call_count == 1
    finally:
        await client.close()


async def test_a_lookup_waiting_for_its_turn_is_dropped_when_a_stream_starts(
    router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud = _Cloud(router)
    client = LichessCloudClient()
    try:
        slot = lichess.request_slot()
        await slot.acquire()  # say, a user check is running
        lookup = asyncio.create_task(client.get_eval(START_FEN))
        await asyncio.sleep(0.01)
        monkeypatch.setattr(lichess, "_export_streams", 1)  # then an import starts
        slot.release()
        assert await lookup is None
        assert cloud.route.call_count == 0
    finally:
        await client.close()


async def test_a_user_check_does_not_queue_behind_the_lookups(
    router: respx.MockRouter,
) -> None:
    """Thirty lookups wait for their turn when a Lichess user check comes
    in: it goes after the one lookup already running, the rest step aside."""
    cloud = _Cloud(router, delay=0.01)
    order: list[str] = []

    def user(request: httpx.Request) -> httpx.Response:
        order.append(f"user after {cloud.route.call_count} lookup(s)")
        return httpx.Response(200, json={"id": USER.lower(), "username": USER})

    router.get(f"{BASE_URL}/api/user/{USER}").mock(side_effect=user)
    client, importer = LichessCloudClient(), LichessClient()
    try:
        lookups = [asyncio.create_task(client.get_eval(START_FEN)) for _ in range(30)]
        await asyncio.sleep(0.005)  # the first lookup is on its way
        await importer.check_player(USER)
        await asyncio.gather(*lookups)
    finally:
        await client.close()
        await importer.close()
    assert order == ["user after 1 lookup(s)"]
    assert cloud.route.call_count < 30
    assert cloud.max_in_flight == 1


async def test_a_429_switches_the_cloud_off_and_pauses_lichess(
    router: respx.MockRouter, _clean_lichess_state: list[float],
) -> None:
    cloud = _Cloud(router, status=429)
    client, other_job = LichessCloudClient(), LichessCloudClient()
    try:
        assert await client.get_eval(START_FEN) is None
        assert client.disabled
        assert lichess.requests_paused()
        # Nothing more from this job, nor from another job during the pause.
        assert await client.get_eval(START_FEN) is None
        assert await other_job.get_eval(START_FEN) is None
        assert cloud.route.call_count == 1
    finally:
        await client.close()
        await other_job.close()
    # The pause is the minute plus the margin, and the importer's gap grew.
    assert lichess.current_gap() == 2 * lichess.MIN_GAP_S
    # The importer waits out the same pause before its next request.
    router.get(f"{BASE_URL}/api/user/{USER}").mock(
        return_value=httpx.Response(200, json={"id": USER.lower(), "username": USER}),
    )
    importer = LichessClient()
    try:
        await importer.check_player(USER)
    finally:
        await importer.close()
    assert any(w >= lichess_cloud.RATE_LIMIT_WAIT_S - 1 for w in _clean_lichess_state)


async def test_stream_flag_is_cleared_when_the_stream_ends_or_fails(
    router: respx.MockRouter,
) -> None:
    created = NOW - timedelta(hours=2)
    router.get(f"{BASE_URL}/api/user/{USER}").mock(return_value=httpx.Response(
        200, json={"id": USER.lower(), "username": USER, "createdAt": _ms(created)},
    ))
    body = json.dumps(_lichess_game("gate0001", ["e4", "e5"], created)) + "\n"
    router.route(method="GET", host="lichess.org", path=f"/api/games/user/{USER}").mock(
        return_value=httpx.Response(200, content=body.encode()),
    )
    router.get(f"{BASE_URL}/api/user/unknown9").mock(return_value=httpx.Response(404))
    client = LichessClient()
    try:
        assert not lichess.export_streaming()
        seen = []
        async for _ in client.iter_batches(USER):
            seen.append(lichess.export_streaming())
        assert seen and all(seen)
        assert not lichess.export_streaming()

        # Stopped early (a cancelled import closes the generator).
        batches = client.iter_batches(USER)
        await batches.__anext__()
        assert lichess.export_streaming()
        await batches.aclose()
        assert not lichess.export_streaming()

        # Failed (unknown user).
        with pytest.raises(lichess.LichessPlayerNotFoundError):
            async for _ in client.iter_batches("unknown9"):
                pass
        assert not lichess.export_streaming()
    finally:
        await client.close()


# --- a whole import with analysis ------------------------------------------------------------

async def _new_job(session: AsyncSession, player: Player) -> ImportJob:
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()
    return job


async def _analyzed_games(pid: Any) -> int:
    async with async_session() as s:
        return int((await s.execute(
            select(func.count()).select_from(Game)
            .where(Game.player_id == pid, Game.analyzed_at.is_not(None))
        )).scalar_one())


async def _wait_for(pid: Any, n: int, task: "asyncio.Task[None]") -> None:
    for _ in range(400):
        if await _analyzed_games(pid) >= n:
            return
        if task.done():
            task.result()
        await asyncio.sleep(0.025)
    raise AssertionError(f"{n} game(s) were not analyzed in time")


async def test_lichess_import_asks_the_cloud_only_after_its_stream(
    session: AsyncSession, router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While the export stream is stalled mid-way, the games already
    downloaded are analysed (by the engine) without a single cloud request;
    the game that arrives at the end of the stream is looked up in the
    cloud after the stream has ended."""
    monkeypatch.setattr(settings, "lichess_cloud_enabled", True)
    monkeypatch.setattr(LichessClient, "chunk_size", 2)
    player = Player(provider="lichess", username=USER, username_lower=USER.lower())
    session.add(player)
    await session.flush()
    job = await _new_job(session, player)
    t0 = NOW - timedelta(minutes=30)
    router.get(f"{BASE_URL}/api/user/{USER}").mock(return_value=httpx.Response(
        200, json={"id": USER.lower(), "username": USER, "createdAt": _ms(t0 - timedelta(minutes=5))},
    ))
    first_chunk = [
        _lichess_game("gate0001", ["e4", "e5", "Nf3", "Nc6"], t0),
        _lichess_game("gate0002", ["e4", "c5", "Nf3", "d6"], t0 - timedelta(minutes=1)),
    ]
    last_game = _lichess_game("gate0003", ["d4", "d5", "c4", "e6"], t0 - timedelta(minutes=2))
    stalled = asyncio.Event()
    go_on = asyncio.Event()

    async def stalled_stream() -> AsyncIterator[bytes]:
        stalled.set()
        await go_on.wait()  # Lichess is slow to send the rest
        yield (json.dumps(last_game) + "\n").encode()

    export_calls = 0

    def export(request: httpx.Request) -> httpx.Response:
        nonlocal export_calls
        export_calls += 1
        if export_calls == 1:
            return httpx.Response(200, content="".join(json.dumps(g) + "\n" for g in first_chunk).encode())
        if export_calls == 2:
            return httpx.Response(200, content=stalled_stream())
        return httpx.Response(200, content=b"")  # an earlier month, if any

    router.route(method="GET", host="lichess.org", path=f"/api/games/user/{USER}").mock(side_effect=export)
    cloud = _Cloud(router)
    pool = _FakeEnginePool()

    task = asyncio.create_task(tasks.import_and_analyze(
        str(player.id), job_id=str(job.id), sf_pool=pool, progress=JobState(),
    ))
    try:
        await asyncio.wait_for(stalled.wait(), 10)
        await _wait_for(player.id, 2, task)
        # Both games analysed while the stream was still open: by the engine
        # alone, the cloud was not asked once.
        assert lichess.export_streaming()
        assert cloud.route.call_count == 0
        assert pool.searches > 0

        go_on.set()
        await asyncio.wait_for(task, 10)
    finally:
        go_on.set()
        if not task.done():
            task.cancel()
    assert await _analyzed_games(player.id) == 3
    # After the stream the cloud was asked again (for the new positions of
    # the last game), never while a stream ran.
    assert cloud.route.call_count > 0
    assert not any(cloud.during_stream)
    assert not lichess.export_streaming()
    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None and stored.status == "done"


async def test_chesscom_import_still_asks_the_cloud(
    session: AsyncSession, router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No Lichess stream, so nothing changes for a chess.com import: its
    games are looked up in the cloud as before (one request at a time)."""
    from test_import_flow import _raw

    monkeypatch.setattr(settings, "lichess_cloud_enabled", True)
    player = await make_player(session, "gatechesscom")
    job = await _new_job(session, player)
    month = f"{CHESSCOM_URL}/player/gatechesscom/games/2026/05"
    router.get(f"{CHESSCOM_URL}/player/gatechesscom/games/archives").mock(
        return_value=httpx.Response(200, json={"archives": [month]}),
    )
    raw = _raw("7001", ["e4", "e5", "Nf3", "Nc6"], datetime(2026, 5, 3, tzinfo=timezone.utc))
    raw["pgn"] = raw["pgn"].replace("testplayer", "gatechesscom")
    router.get(month).mock(return_value=httpx.Response(200, json={"games": [raw]}))
    cloud = _Cloud(router, delay=0.001)

    await asyncio.wait_for(tasks.import_and_analyze(
        str(player.id), job_id=str(job.id), sf_pool=_FakeEnginePool(), progress=JobState(),
    ), 10)

    assert await _analyzed_games(player.id) == 1
    # Every distinct position of the game (5) was offered to the cloud.
    assert cloud.route.call_count == 5
    assert cloud.max_in_flight == 1
    assert not any(cloud.during_stream)
