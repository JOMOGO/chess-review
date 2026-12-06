"""The ``time_class`` (tempo) filter on every analytics function and every
insights endpoint."""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from chess_review.analytics import recommendations as rec
from chess_review.analytics.accuracy import get_accuracy_trend
from chess_review.analytics.endgames import get_endgame_examples, get_endgame_summary
from chess_review.analytics.motifs import get_motif_examples, get_motif_summary
from chess_review.analytics.opening_tree import build_opening_tree
from chess_review.analytics.openings_winrate import get_opening_stats
from chess_review.analytics.phase_split import get_phase_examples, get_phase_performance
from chess_review.analytics.rating_performance import get_rating_performance
from chess_review.api import insights as insights_api
from chess_review.db import Base, get_session
from chess_review.models import EndgameReach, Game, GameMove, MoveTactic, Player, Position

from conftest import store_accuracy

T0 = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
MOVES = 3


@pytest.fixture
async def mem_session() -> AsyncIterator[AsyncSession]:
    eng = create_async_engine(
        "sqlite+aiosqlite:///:memory:", poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(eng, expire_on_commit=False)() as s:
        yield s
    await eng.dispose()


async def _seed(session: AsyncSession) -> uuid.UUID:
    """3 blitz and 2 rapid games, each with an inaccuracy carrying a motif,
    a reached endgame, an opening and opponent rating 1100."""
    player = Player(provider="chesscom", username="t", username_lower="t")
    pos = Position(fen_key="k", material=0)
    session.add_all([player, pos])
    await session.flush()
    for i, tc in enumerate(["blitz"] * 3 + ["rapid"] * 2):
        game = Game(
            player_id=player.id, provider="chesscom", provider_game_id=str(uuid.uuid4()),
            pgn="", white_username="w", black_username="b", user_color="white",
            white_rating=1500, black_rating=1100, opening_name="Test Opening",
            result="1-0", user_result="win", time_control="180" if tc == "blitz" else "600",
            time_class=tc, played_at=T0 + timedelta(hours=i), ply_count=2 * MOVES,
            analyzed_at=datetime.now(timezone.utc),
        )
        session.add(game)
        await session.flush()
        for m in range(MOVES):
            move = GameMove(
                game_id=game.id, ply=2 * m + 1, san="x", uci="a2a3",
                position_before_id=pos.id, position_after_id=pos.id, is_user_move=True,
                cp_loss=60 if m == 0 else 5,
                classification="inaccuracy" if m == 0 else "good",
                eval_before_cp=0, eval_after_cp=-5, clock_remaining_ms=100_000,
                phase="middlegame",
            )
            session.add(move)
            await session.flush()
            if m == 0:
                session.add(MoveTactic(game_move_id=move.id, motif="fork"))
        session.add(EndgameReach(
            game_id=game.id, entry_ply=1, bucket="KRvK", user_cp_at_entry=500, converted=True,
        ))
        await store_accuracy(session, game)
    await session.flush()
    return player.id


@pytest.mark.parametrize("time_class,games", [(None, 5), ("blitz", 3), ("rapid", 2), ("bullet", 0)])
async def test_every_analytics_function_filters_on_tempo(
    mem_session: AsyncSession, time_class: str | None, games: int,
) -> None:
    pid = await _seed(mem_session)
    tc = {"time_class": time_class}

    phases = await get_phase_performance(mem_session, pid, **tc)
    assert sum(p["sample_size"] for p in phases) == games * MOVES
    assert len(await get_phase_examples(mem_session, pid, "middlegame", **tc)) == games

    tree = await build_opening_tree(mem_session, pid, min_visits=1, **tc)
    assert sum(n["visit_count"] for n in tree) == games

    openings = await get_opening_stats(mem_session, pid, min_games=1, **tc)
    assert sum(o["games"] for o in openings) == games

    ratings = await get_rating_performance(mem_session, pid, **tc)
    assert sum(b["games"] for b in ratings) == games

    motifs = await get_motif_summary(mem_session, pid, **tc)
    assert sum(m["count"] for m in motifs) == games
    assert len(await get_motif_examples(mem_session, pid, "fork", **tc)) == games

    endgames = await get_endgame_summary(mem_session, pid, **tc)
    assert sum(e["reached"] for e in endgames) == games
    assert len(await get_endgame_examples(mem_session, pid, "KRvK", **tc)) == games

    assert len(await get_accuracy_trend(mem_session, pid, **tc)) == games

    baseline = await rec._player_baseline(mem_session, pid, None, **tc)
    assert baseline["games"] == games
    out = await rec.get_recommendations(mem_session, pid, **tc)
    assert out["baseline"]["games"] == games
    assert out["time_class"] == time_class
    assert "tentative" in out


async def test_time_pressure_detector_skips_daily(mem_session: AsyncSession) -> None:
    pid = await _seed(mem_session)
    assert await rec._detect_time_pressure(mem_session, pid, since=None, time_class="daily") == []


# --- API ------------------------------------------------------------------------

@pytest.fixture
async def http(mem_session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(insights_api.router, prefix="/api")

    async def _session() -> AsyncIterator[AsyncSession]:
        yield mem_session

    app.dependency_overrides[get_session] = _session
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        yield client


_ENDPOINTS = [
    "opening-tree", "phase-performance", "phase-performance/middlegame",
    "accuracy-trend", "opening-stats", "rating-performance", "recommendations",
    "motifs", "motifs/fork", "endgames", "endgames/KRvK",
    "game-endings", "rating-history", "punishment",
]


@pytest.mark.parametrize("path", _ENDPOINTS)
async def test_insights_endpoints_validate_tempo(
    mem_session: AsyncSession, http: httpx.AsyncClient, path: str,
) -> None:
    pid = await _seed(mem_session)
    base = f"/api/players/{pid}/insights/{path}"
    assert (await http.get(base, params={"time_class": "rapid"})).status_code == 200
    assert (await http.get(base, params={"time_class": "daily"})).status_code == 200
    assert (await http.get(base)).status_code == 200
    # "classical" (Lichess) is a tempo; an unknown one is an error, not "all".
    assert (await http.get(base, params={"time_class": "classical"})).status_code == 200
    assert (await http.get(base, params={"time_class": "correspondence"})).status_code == 422


async def test_time_pressure_endpoint_takes_only_clocked_tempos(
    mem_session: AsyncSession, http: httpx.AsyncClient,
) -> None:
    pid = await _seed(mem_session)
    base = f"/api/players/{pid}/insights/time-pressure"
    resp = await http.get(base, params={"time_class": "rapid"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["games"] == 2 and body["skipped"]["total"] == 0
    # Without a tempo the page starts on the one with the most clocked
    # games: 3 blitz against 2 rapid.
    auto = (await http.get(base)).json()
    assert auto["time_class"] == "blitz" and auto["games"] == 3
    assert (await http.get(base, params={"time_class": "daily"})).status_code == 422
    assert (await http.get(base, params={"time_class": "classical"})).status_code == 200
    assert (await http.get(base, params={"time_class": "correspondence"})).status_code == 422
