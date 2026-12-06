"""Re-analysis of games that already have an analysis (Settings page):
which games it takes, the settings recorded on a game, the old analysis
staying intact until the new one is complete (also on failure and cancel),
re-analysis by the current engine, and the endpoints. No Stockfish, no
network."""

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any

import chess
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.api import players as players_api
from chess_review.config import settings
from chess_review.db import async_session
from chess_review.engine import analysis_orchestrator as orchestrator_mod
from chess_review.models import (
    Game,
    GameMove,
    ImportJob,
    PositionEval,
    PracticeAttempt,
    PracticeDailyItem,
)
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState, TaskManager
from chess_review.util.fen import fen_key

from conftest import make_game, make_player
from test_analysis_pipeline import RUY_EXCHANGE, SCHOLARS_MATE, FakeOrchestrator


class EngineOrchestrator(FakeOrchestrator):
    """FakeOrchestrator under another engine name, with every score moved
    by ``shift`` cp (so a new analysis is visible in the stored evals)."""

    def __init__(self, engine: str = "stockfish-18", shift: int = 0, **kw: Any) -> None:
        super().__init__(**kw)
        self.engine = engine
        self.shift = shift

    async def analyze_position(self, fen: str, min_depth: int | None = None, **kw: Any) -> dict[str, object]:
        result = await super().analyze_position(fen, min_depth, **kw)
        result["engine"] = self.engine
        if result["eval_cp"] is not None and abs(int(result["eval_cp"])) < 5000:  # type: ignore[call-overload]
            result["eval_cp"] = int(result["eval_cp"]) + self.shift  # type: ignore[call-overload]
        return result

    async def close(self) -> None:
        return None


class BlockingOrchestrator(EngineOrchestrator):
    def __init__(self, block_fen: str, **kw: Any) -> None:
        super().__init__(**kw)
        self.block_fen = block_fen
        self.blocked = asyncio.Event()

    async def analyze_position(self, fen: str, min_depth: int | None = None, **kw: Any) -> dict[str, object]:
        if fen == self.block_fen:
            self.blocked.set()
            await asyncio.Event().wait()  # a search that never ends
        return await super().analyze_position(fen, min_depth, **kw)

    async def close(self) -> None:
        return None


class PinPool:
    """One fake engine; ``engine_name`` as the running pool reports it."""

    available = True
    pool_size = 1

    def __init__(self, engine_name: str = "Stockfish 19") -> None:
        self.engine_name = engine_name
        self.free = asyncio.Queue[object]()
        self.free.put_nowait(object())

    async def acquire(self) -> object:
        return await self.free.get()

    def release(self, engine: object, *, interrupted: bool = False) -> None:
        self.free.put_nowait(engine)


@pytest.fixture
def restore_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("inventory_depth", "deep_depth", "deep_nodes", "deep_max_positions"):
        monkeypatch.setattr(settings, key, getattr(settings, key))


async def _analyzed_game(
    session: AsyncSession, sans: list[str], *, orch: FakeOrchestrator | None = None,
    played_at: datetime | None = None, player: Any = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    player = player or await make_player(session)
    game = await make_game(session, player, sans, played_at=played_at)
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    ok = await tasks._analyze_single_game(
        game.id, job.id, None, orch or EngineOrchestrator(), tasks._Stats(), JobState(),
    )
    assert ok
    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None
        stored.status = "done"
        await s.commit()
    return game.id, job.id


async def _moves(gid: uuid.UUID) -> list[tuple[Any, ...]]:
    async with async_session() as s:
        rows = (await s.execute(
            select(GameMove.ply, GameMove.eval_before_cp, GameMove.eval_after_cp,
                   GameMove.cp_loss, GameMove.classification)
            .where(GameMove.game_id == gid).order_by(GameMove.ply)
        )).all()
    return [tuple(r) for r in rows]


async def _game(gid: uuid.UUID) -> Game:
    async with async_session() as s:
        game = await s.get(Game, gid)
    assert game is not None
    return game


async def _eval_rows() -> list[tuple[Any, ...]]:
    async with async_session() as s:
        rows = (await s.execute(
            select(PositionEval.position_id, PositionEval.engine, PositionEval.depth,
                   PositionEval.eval_cp)
            .order_by(PositionEval.position_id, PositionEval.engine, PositionEval.depth)
        )).all()
    return [tuple(r) for r in rows]


async def _add_user_data(gid: uuid.UUID) -> None:
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None
        game.notes, game.is_bookmarked = "my note", True
        s.add(PracticeAttempt(
            player_id=game.player_id, game_id=gid, ply=1, fen_key="x", correct=True,
            tries=1, solved=True, hint_used=False,
        ))
        s.add(PracticeDailyItem(
            player_id=game.player_id, day="2026-12-01", position=0, game_id=gid, ply=1,
            fen_key="x", source="new", item=json.dumps({"ply": 1}), outcome="correct", tries=1,
        ))
        await s.commit()


async def _user_data(gid: uuid.UUID) -> tuple[Any, ...]:
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None
        attempts = (await s.execute(
            select(func.count()).select_from(PracticeAttempt).where(PracticeAttempt.game_id == gid)
        )).scalar_one()
        daily = (await s.execute(
            select(PracticeDailyItem.outcome).where(PracticeDailyItem.game_id == gid)
        )).scalars().all()
    return game.notes, game.is_bookmarked, attempts, list(daily)


# --- what an analysis records -----------------------------------------------------------

async def test_analysis_records_its_settings_and_engine(
    session: AsyncSession, restore_settings: None,
) -> None:
    settings.deep_max_positions = 30
    gid, _ = await _analyzed_game(session, RUY_EXCHANGE)
    game = await _game(gid)
    assert game.analysis_engine == "stockfish-18"
    assert (game.analysis_inventory_depth, game.analysis_deep_depth) == (
        settings.inventory_depth, settings.deep_depth,
    )
    assert game.analysis_deep_nodes == settings.deep_nodes
    assert game.analysis_deep_max_positions == 30
    # Two big material swings: the deep pass wanted their positions.
    assert game.analysis_deep_wanted is not None and game.analysis_deep_wanted > 0


async def test_lower_setting_filter(session: AsyncSession) -> None:
    player = await make_player(session)
    base = {"inventory_depth": 14, "deep_depth": 25, "deep_nodes": 2_000_000,
            "deep_max_positions": 0}

    async def game_with(**recorded: Any) -> uuid.UUID:
        g = await make_game(session, player, ["e4"], analyzed=True)
        for k, v in recorded.items():
            setattr(g, f"analysis_{k}", v)
        await session.flush()
        return g.id

    same = await game_with(**base)
    lower_inv = await game_with(**{**base, "inventory_depth": 12})
    lower_nodes = await game_with(**{**base, "deep_nodes": 1_000_000})
    capped = await game_with(**{**base, "deep_max_positions": 20})
    unknown_deep = await game_with(inventory_depth=14)
    higher = await game_with(**{**base, "inventory_depth": 16, "deep_nodes": 5_000_000})
    unlimited = await game_with(**{**base, "deep_nodes": 0})
    unanalyzed = await make_game(session, player, ["d4"])
    await session.commit()

    async def chosen(values: dict[str, int], mode: str = tasks.REANALYZE_LOWER) -> set[uuid.UUID]:
        async with async_session() as s:
            return set((await s.execute(
                select(Game.id).where(tasks.reanalysis_scope(player.id, mode, values))
            )).scalars().all())

    assert await chosen(base) == {lower_inv, lower_nodes, capped, unknown_deep}
    # No node limit now: every game with a limit had less.
    assert await chosen({**base, "deep_nodes": 0}) == {
        lower_inv, lower_nodes, capped, unknown_deep, same, higher,
    }
    # A lower setting than what the games had takes only the unknown one.
    low = {"inventory_depth": 10, "deep_depth": 20, "deep_nodes": 500_000, "deep_max_positions": 10}
    assert await chosen(low) == {unknown_deep}
    assert unlimited not in await chosen(base)
    # By the current engine: every analysed game.
    assert unanalyzed.id not in await chosen(base, tasks.REANALYZE_ENGINE)
    assert len(await chosen(base, tasks.REANALYZE_ENGINE)) == 7


# --- the old analysis stays until the new one is complete ------------------------------

async def test_refresh_replaces_the_analysis_and_keeps_user_data(
    session: AsyncSession, restore_settings: None,
) -> None:
    gid, jid = await _analyzed_game(session, RUY_EXCHANGE)
    await _add_user_data(gid)
    before_moves = await _moves(gid)
    before = await _game(gid)
    user = await _user_data(gid)

    # Deeper than every stored eval, so nothing comes from the cache.
    settings.inventory_depth, settings.deep_depth = 26, 27
    orch = EngineOrchestrator(shift=7)
    stats = tasks._Stats()
    assert await tasks._analyze_single_game(
        gid, jid, None, orch, stats, JobState(), refresh=tasks.Refresh(),
    )
    after = await _game(gid)
    after_moves = await _moves(gid)
    assert after_moves != before_moves
    assert after_moves[0][1] == before_moves[0][1] + 7  # the new evals are used
    assert after.analyzed_at is not None and before.analyzed_at is not None
    assert after.analyzed_at > before.analyzed_at
    assert after.analysis_inventory_depth == 26
    assert stats.games_done == 1
    # Every position was searched again at the new inventory depth.
    assert {d for _, d in orch.calls} >= {26}
    assert await _user_data(gid) == user


async def test_refresh_that_fails_keeps_the_old_analysis_and_writes_nothing(
    session: AsyncSession, restore_settings: None,
) -> None:
    gid, jid = await _analyzed_game(session, RUY_EXCHANGE)
    before_moves = await _moves(gid)
    before = await _game(gid)
    rows_before = await _eval_rows()

    # Deeper than every stored eval, so nothing comes from the cache.
    settings.inventory_depth, settings.deep_depth = 26, 27
    board_fen = fen_key(chess.Board())
    stats = tasks._Stats()
    ok = await tasks._analyze_single_game(
        gid, jid, None, EngineOrchestrator(shift=7, fail_on={board_fen}), stats, JobState(),
        refresh=tasks.Refresh(),
    )
    assert ok is False
    assert stats.games_incomplete == 1
    after = await _game(gid)
    assert await _moves(gid) == before_moves
    assert after.analyzed_at == before.analyzed_at
    assert after.analysis_inventory_depth == before.analysis_inventory_depth
    # Not even the evals that did succeed were written.
    assert await _eval_rows() == rows_before


async def test_cancelled_reanalysis_leaves_unfinished_games_as_they_were(
    session: AsyncSession, restore_settings: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await make_player(session)
    newer, _ = await _analyzed_game(
        session, ["e4", "e5", "Nf3"], player=player,
        played_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
    )
    older, _ = await _analyzed_game(
        session, ["d4", "d5", "c4"], player=player,
        played_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    await _add_user_data(older)
    older_moves, older_game = await _moves(older), await _game(older)
    older_user = await _user_data(older)
    newer_moves = await _moves(newer)

    # Deeper than every stored eval, so nothing comes from the cache.
    settings.inventory_depth, settings.deep_depth = 26, 27  # a higher setting for both games
    board = chess.Board()
    for san in ("d4", "d5"):
        board.push_san(san)
    orch = BlockingOrchestrator(fen_key(board), shift=7)
    monkeypatch.setattr(orchestrator_mod, "AnalysisOrchestrator", lambda pool: orch)

    tm = TaskManager(max_concurrent=1)
    await tm.start()
    app = FastAPI()
    app.include_router(players_api.router, prefix="/api")
    app.state.task_manager = tm
    app.state.sf_pool = PinPool()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as http:
            resp = await http.post(f"/api/players/{player.id}/reanalyze?mode=lower")
            assert resp.status_code == 200 and resp.json()["started"] is True
            job_id = resp.json()["job_id"]
            # One job per player: the running one comes back.
            again = await http.post(f"/api/players/{player.id}/reanalyze")
            assert again.json() == {"job_id": job_id, "started": False}
            await asyncio.wait_for(orch.blocked.wait(), 5)
            cancel = await http.post(f"/api/players/{player.id}/import/cancel")
            assert cancel.json()["cancelled"] is True
        async with async_session() as s:
            job = await s.get(ImportJob, uuid.UUID(job_id))
            assert job is not None and job.status == "cancelled"
            assert job.kind == tasks.JOB_REANALYSIS and job.total_games == 2
    finally:
        await tm.stop()

    # The newer game (first in line) was finished with the new setting.
    assert (await _game(newer)).analysis_inventory_depth == 26
    assert await _moves(newer) != newer_moves
    # The game that was cut off has exactly its old analysis and user data.
    cut = await _game(older)
    assert await _moves(older) == older_moves
    assert cut.analyzed_at == older_game.analyzed_at
    assert cut.analysis_inventory_depth == older_game.analysis_inventory_depth
    assert await _user_data(older) == older_user
    assert not tasks._player_lock(player.id).locked()


async def test_reanalysis_by_the_current_engine_replaces_older_engine_evals(
    session: AsyncSession, restore_settings: None,
) -> None:
    gid, jid = await _analyzed_game(session, SCHOLARS_MATE)
    # The start position also has a Lichess cloud eval: not a local search,
    # so it counts for every engine and stays.
    async with async_session() as s:
        start = (await s.execute(
            select(GameMove.position_before_id).where(GameMove.game_id == gid, GameMove.ply == 1)
        )).scalar_one()
        s.add(PositionEval(position_id=start, engine="lichess-cloud", depth=40, eval_cp=20,
                           best_move_uci="e2e4", pv="e2e4"))
        await s.commit()
    old_rows = await _eval_rows()
    assert {r[1] for r in old_rows} == {"stockfish-18", "lichess-cloud"}

    orch = EngineOrchestrator(engine="stockfish-19", shift=3)
    assert await tasks._analyze_single_game(
        gid, jid, None, orch, tasks._Stats(), JobState(),
        refresh=tasks.Refresh(engine="stockfish-19"),
    )
    rows = await _eval_rows()
    # The older engine's rows are gone wherever the new engine searched; the
    # start position took the cloud eval, so its rows are left as they are.
    assert {r[1] for r in rows if r[0] != start} == {"stockfish-19"}
    assert {r[1] for r in rows if r[0] == start} == {"stockfish-18", "lichess-cloud"}
    # The cache of the older engine did not count: every searchable
    # position was searched again.
    assert orch.calls
    game = await _game(gid)
    assert game.analysis_engine == "stockfish-19"

    # Run again by the same engine: everything comes from the cache now.
    orch2 = EngineOrchestrator(engine="stockfish-19", shift=3)
    assert await tasks._analyze_single_game(
        gid, jid, None, orch2, tasks._Stats(), JobState(),
        refresh=tasks.Refresh(engine="stockfish-19"),
    )
    assert orch2.calls == []


async def test_older_evals_stay_while_another_game_still_rests_on_them(
    session: AsyncSession, restore_settings: None,
) -> None:
    """Two games share their opening. Re-analysing one by the new engine
    (then stopping) must leave every eval the other game rests on in place."""
    player = await make_player(session)
    first, jid = await _analyzed_game(session, RUY_EXCHANGE, player=player)
    second, _ = await _analyzed_game(session, RUY_EXCHANGE[:4] + ["Bc4", "Bc5"], player=player)
    second_moves = await _moves(second)

    assert await tasks._analyze_single_game(
        first, jid, None, EngineOrchestrator(engine="stockfish-19", shift=3), tasks._Stats(),
        JobState(), refresh=tasks.Refresh(engine="stockfish-19"),
    )
    rows = await _eval_rows()
    async with async_session() as s:
        shared = set((await s.execute(
            select(GameMove.position_before_id).where(GameMove.game_id == second)
        )).scalars().all()) & set((await s.execute(
            select(GameMove.position_before_id).where(GameMove.game_id == first)
        )).scalars().all())
    assert shared
    for pid in shared:
        assert any(r[0] == pid and r[1] == "stockfish-18" for r in rows)
    # The second game itself is untouched, and none of its evals were lost.
    assert await _moves(second) == second_moves
    async with async_session() as s:
        second_positions = set((await s.execute(
            select(GameMove.position_after_id).where(GameMove.game_id == second)
        )).scalars().all())
    old_positions = {r[0] for r in rows if r[1] == "stockfish-18"}
    assert second_positions <= old_positions

    # Once the second game is re-analysed too, the shared old rows go.
    assert await tasks._analyze_single_game(
        second, jid, None, EngineOrchestrator(engine="stockfish-19", shift=3), tasks._Stats(),
        JobState(), refresh=tasks.Refresh(engine="stockfish-19"),
    )
    rows = await _eval_rows()
    for pid in shared:
        assert not any(r[0] == pid and r[1] == "stockfish-18" for r in rows)


async def test_reanalysis_job_only_takes_games_with_a_lower_setting(
    session: AsyncSession, restore_settings: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await make_player(session)
    current, _ = await _analyzed_game(session, ["e4", "e5"], player=player)
    lower, _ = await _analyzed_game(session, ["d4", "d5"], player=player)
    async with async_session() as s:
        g = await s.get(Game, lower)
        assert g is not None
        g.analysis_inventory_depth = settings.inventory_depth - 2
        await s.commit()
    current_moves = await _moves(current)
    current_at = (await _game(current)).analyzed_at

    orch = EngineOrchestrator(shift=5)
    monkeypatch.setattr(orchestrator_mod, "AnalysisOrchestrator", lambda pool: orch)
    job_id = await tasks.create_job(player.id, tasks.JOB_REANALYSIS)
    await tasks.reanalyze_with_current(
        str(player.id), sf_pool=PinPool(), progress=JobState(), job_id=str(job_id),
        mode=tasks.REANALYZE_LOWER,
    )
    async with async_session() as s:
        job = await s.get(ImportJob, job_id)
    assert job is not None and job.status == "done" and job.analyzed_games == 1
    assert (await _game(lower)).analysis_inventory_depth == settings.inventory_depth
    assert await _moves(current) == current_moves
    assert (await _game(current)).analyzed_at == current_at


async def test_reanalysis_without_engine_fails_the_job(session: AsyncSession) -> None:
    player = await make_player(session)
    await session.commit()
    job_id = await tasks.create_job(player.id, tasks.JOB_REANALYSIS)

    class NoEngine:
        available = False

    await tasks.reanalyze_with_current(
        str(player.id), sf_pool=NoEngine(), progress=JobState(), job_id=str(job_id),
    )
    async with async_session() as s:
        job = await s.get(ImportJob, job_id)
    assert job is not None and job.status == "failed"
    assert "not available" in (job.error or "")


async def test_reanalysis_is_not_resumed_by_the_startup_recovery(
    session: AsyncSession,
) -> None:
    """A re-analysed game keeps ``analyzed_at`` throughout, so the recovery
    (games without analysis) never picks it up after a restart."""
    from chess_review import startup as startup_mod

    gid, _ = await _analyzed_game(session, ["e4", "e5"])
    planned: list[Any] = []

    class TM:
        async def enqueue(self, *a: Any, **k: Any) -> None:
            planned.append(a)

    assert await startup_mod.schedule_recovery(TM(), PinPool()) == 0  # type: ignore[arg-type]
    assert planned == []
    assert (await _game(gid)).analyzed_at is not None


# --- endpoints --------------------------------------------------------------------------

@pytest.fixture
def players_app(app_db: None) -> FastAPI:
    app = FastAPI()
    app.include_router(players_api.router, prefix="/api")
    app.state.sf_pool = PinPool()
    app.state.task_manager = TaskManager(max_concurrent=1)
    return app


@pytest.fixture
async def http(players_app: FastAPI) -> Any:
    transport = httpx.ASGITransport(app=players_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_estimate_counts_games_and_engines(
    session: AsyncSession, http: httpx.AsyncClient, restore_settings: None,
) -> None:
    player = await make_player(session)
    await _analyzed_game(session, RUY_EXCHANGE, player=player)
    pid = player.id
    resp = await http.get(f"/api/players/{pid}/reanalyze/estimate?mode=lower")
    assert resp.status_code == 200
    body = resp.json()
    # Analysed with the current settings: nothing to do in "lower".
    assert body["games"] == 0 and body["seconds"] is None

    body = (await http.get(f"/api/players/{pid}/reanalyze/estimate?mode=engine")).json()
    assert body["games"] == 1
    # The game's evals are Stockfish 18's; the pool runs Stockfish 19.
    assert body["other_engine_games"] == 1 and body["engine_label"] == "Stockfish 18"
    assert body["inventory_searches"] > 0
    assert body["seconds"] is None  # this PC was not measured

    assert (await http.get(f"/api/players/{pid}/reanalyze/estimate?mode=all")).status_code == 422
    assert (await http.get(f"/api/players/{uuid.uuid4()}/reanalyze/estimate")).status_code == 404


async def test_reanalysis_needs_a_running_engine(
    session: AsyncSession, players_app: FastAPI, http: httpx.AsyncClient,
) -> None:
    player = await make_player(session)
    await session.commit()
    players_app.state.sf_pool = type("P", (), {"available": False})()
    resp = await http.post(f"/api/players/{player.id}/reanalyze?mode=engine")
    assert resp.status_code == 409 and "Stockfish" in resp.json()["detail"]
    assert (await http.post(f"/api/players/{player.id}/reanalyze?mode=x")).status_code == 422


async def test_reanalysis_job_by_the_current_engine_takes_every_game(
    session: AsyncSession, restore_settings: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """mode=engine: the engine name comes from the running pool ("Stockfish
    19" -> "stockfish-19") and every analysed game is redone by it, also one
    analysed with the current settings."""
    player = await make_player(session)
    first, _ = await _analyzed_game(session, ["e4", "e5", "Nf3"], player=player)
    second, _ = await _analyzed_game(session, ["d4", "d5", "c4"], player=player)
    orch = EngineOrchestrator(engine="stockfish-19", shift=2)
    monkeypatch.setattr(orchestrator_mod, "AnalysisOrchestrator", lambda pool: orch)
    job_id = await tasks.create_job(player.id, tasks.JOB_REANALYSIS)
    await tasks.reanalyze_with_current(
        str(player.id), sf_pool=PinPool("Stockfish 19"), progress=JobState(),
        job_id=str(job_id), mode=tasks.REANALYZE_ENGINE,
    )
    async with async_session() as s:
        job = await s.get(ImportJob, job_id)
    assert job is not None and job.status == "done" and job.analyzed_games == 2
    for gid in (first, second):
        assert (await _game(gid)).analysis_engine == "stockfish-19"
    assert "stockfish-18" not in {r[1] for r in await _eval_rows()}
