import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from chess_review.analytics import recommendations as rec
from chess_review.db import Base
from chess_review.analytics.endgames import get_endgame_summary
from chess_review.analytics.openings_winrate import get_opening_stats
from chess_review.analytics.phase_split import get_phase_performance
from chess_review.analytics.rating_performance import get_rating_performance
from chess_review.analytics.time_pressure import get_time_pressure
from chess_review.models import EndgameReach, Game, GameMove, Player, Position

from conftest import store_accuracy


@pytest.fixture
async def mem_session() -> AsyncIterator[AsyncSession]:
    """Independent in-memory SQLite (one shared connection)."""
    eng = create_async_engine(
        "sqlite+aiosqlite:///:memory:", poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(eng, expire_on_commit=False)() as s:
        yield s
    await eng.dispose()


async def _add_scored_game(
    session: AsyncSession,
    player_id: uuid.UUID,
    position_id: uuid.UUID,
    played_at: datetime,
    cp_loss: int,
    *,
    moves: int = 4,
) -> None:
    game = Game(
        player_id=player_id, provider="chesscom", provider_game_id=str(uuid.uuid4()),
        pgn="", white_username="w", black_username="b", user_color="white",
        white_rating=1500, black_rating=1500, opening_name="Test Opening",
        result="1-0", user_result="win", time_control="180", time_class="blitz",
        played_at=played_at, ply_count=moves * 2,
        analyzed_at=datetime.now(timezone.utc),
    )
    session.add(game)
    await session.flush()
    session.add(EndgameReach(
        game_id=game.id, entry_ply=1, bucket="KRvK", user_cp_at_entry=500, converted=True,
    ))
    for i in range(moves):
        session.add(GameMove(
            game_id=game.id, ply=2 * i + 1, san="x", uci="a2a3",
            position_before_id=position_id, position_after_id=position_id,
            is_user_move=True, cp_loss=cp_loss, classification="good",
            eval_before_cp=0, eval_after_cp=-cp_loss, clock_remaining_ms=150_000,
            phase="middlegame",
        ))
    await store_accuracy(session, game)


# --- _prior_window --------------------------------------------------------------

def test_prior_window_all_time_has_no_prior() -> None:
    assert rec._prior_window(None) is None


def test_prior_window_same_length_ending_at_since() -> None:
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=7)
    prior = rec._prior_window(since)
    assert prior is not None
    # Same length as the current window (allow for clock movement in the test).
    assert abs((since - prior) - timedelta(days=7)) < timedelta(seconds=5)


# --- _run_with_trend --------------------------------------------------------------

def _rec(rid: str, severity: float) -> dict:
    return {"id": rid, "severity": severity, "score": severity}


def _period(since: datetime | None, until: datetime | None = None, games: int = 50) -> rec._Period:
    return rec._Period(since=since, until=until, baseline={"games": games})


async def test_run_with_trend_without_prior_runs_once_without_trend() -> None:
    calls: list[rec._Period] = []

    async def run(p: rec._Period) -> list[dict]:
        calls.append(p)
        return [_rec("a", 0.5)]

    out = await rec._run_with_trend(run, _period(None), None)
    assert len(calls) == 1
    assert "trend" not in out[0]


async def test_run_with_trend_labels_against_prior_period() -> None:
    now = datetime.now(timezone.utc)
    current = _period(now - timedelta(days=30))
    prior = _period(now - timedelta(days=60), now - timedelta(days=30))

    async def run(p: rec._Period) -> list[dict]:
        if p is current:
            return [_rec("same", 0.5), _rec("worse", 0.8), _rec("better", 0.2), _rec("new", 0.4)]
        return [_rec("same", 0.52), _rec("worse", 0.3), _rec("better", 0.6)]

    out = {r["id"]: r for r in await rec._run_with_trend(run, current, prior)}
    assert out["same"]["trend"]["direction"] == "stable"
    assert out["worse"]["trend"]["direction"] == "worsening"
    assert out["better"]["trend"]["direction"] == "improving"
    assert out["new"]["trend"]["note"] == "new since prior period"


async def test_run_with_trend_prior_failure_suppresses_trend() -> None:
    now = datetime.now(timezone.utc)
    current = _period(now - timedelta(days=30))
    prior = _period(now - timedelta(days=60), now - timedelta(days=30))

    async def run(p: rec._Period) -> list[dict]:
        if p is prior:
            raise RuntimeError("boom")
        return [_rec("a", 0.5)]

    out = await rec._run_with_trend(run, current, prior)
    assert "trend" not in out[0]


# --- prior period: bounded, own baseline, enough data ------------------------------

async def _seed_two_periods(
    session: AsyncSession, current_games: int, prior_games: int, *, now: datetime
) -> uuid.UUID:
    player = Player(provider="chesscom", username="t", username_lower="t")
    pos = Position(fen_key="k", material=0)
    session.add_all([player, pos])
    await session.flush()
    for i in range(current_games):
        await _add_scored_game(session, player.id, pos.id, now - timedelta(days=1, hours=i), 80)
    for i in range(prior_games):
        await _add_scored_game(session, player.id, pos.id, now - timedelta(days=10, hours=i), 20)
    await session.flush()
    return player.id


async def test_prior_period_is_bounded_and_has_its_own_baseline(mem_session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    pid = await _seed_two_periods(mem_session, current_games=12, prior_games=15, now=now)
    since = now - timedelta(days=7)
    current_baseline = await rec._player_baseline(mem_session, pid, since)
    assert current_baseline["games"] == 12

    prior = await rec._prior_period(mem_session, pid, rec._Period(since, None, current_baseline))
    assert prior is not None
    assert prior.until == since
    assert prior.since is not None and prior.since < since
    # Only the prior period's games, not the current ones on top.
    assert prior.baseline["games"] == 15
    assert prior.baseline["avg_cpl"] == 20.0


async def test_prior_period_with_too_little_data_gives_no_trend(mem_session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    pid = await _seed_two_periods(mem_session, current_games=12, prior_games=3, now=now)
    since = now - timedelta(days=7)
    current_baseline = await rec._player_baseline(mem_session, pid, since)
    assert await rec._prior_period(mem_session, pid, rec._Period(since, None, current_baseline)) is None
    # All-time view never has a prior period.
    assert await rec._prior_period(mem_session, pid, rec._Period(None, None, current_baseline)) is None


async def test_analytics_functions_respect_until(mem_session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    pid = await _seed_two_periods(mem_session, current_games=12, prior_games=15, now=now)
    since = now - timedelta(days=7)
    prior_since = now - timedelta(days=14)
    window = {"since": prior_since, "until": since}

    openings = await get_opening_stats(mem_session, pid, min_games=1, **window)
    assert [o["games"] for o in openings] == [15]
    phases = await get_phase_performance(mem_session, pid, **window)
    assert [p["sample_size"] for p in phases] == [15 * 4]
    tp = await get_time_pressure(mem_session, pid, "blitz", **window)
    assert [b["sample_size"] for b in tp["buckets"]] == [15 * 4]
    ratings = await get_rating_performance(mem_session, pid, **window)
    assert [b["games"] for b in ratings] == [15]
    endgames = await get_endgame_summary(mem_session, pid, **window)
    assert [b["reached"] for b in endgames] == [15]
    # And without an upper bound the current games are included again.
    assert (await get_opening_stats(mem_session, pid, min_games=1, since=prior_since))[0]["games"] == 27


async def test_get_recommendations_runs_every_detector_for_both_periods(mem_session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    pid = await _seed_two_periods(mem_session, current_games=12, prior_games=15, now=now)
    out = await rec.get_recommendations(mem_session, pid, since=now - timedelta(days=7))
    assert out["baseline"]["games"] == 12
    assert "recommendations" in out


# --- time-of-day buckets ----------------------------------------------------------

async def test_time_of_day_buckets_are_three_hours_wide(mem_session: AsyncSession) -> None:
    player = Player(provider="chesscom", username="t", username_lower="t")
    pos = Position(fen_key="k", material=0)
    mem_session.add_all([player, pos])
    await mem_session.flush()

    day = datetime(2026, 3, 1, tzinfo=timezone.utc)
    for i in range(10):
        d = day + timedelta(days=i)
        # CPL varies a little from game to game, as it does in real games.
        jitter = (i % 3 - 1) * 10
        # 03:xx and 05:xx belong to the same 03:00-06:00 bucket.
        await _add_scored_game(mem_session, player.id, pos.id, d.replace(hour=3, minute=10), 100 + jitter)
        await _add_scored_game(mem_session, player.id, pos.id, d.replace(hour=5, minute=50), 100 - jitter)
        # 13:xx belongs to 12:00-15:00.
        await _add_scored_game(mem_session, player.id, pos.id, d.replace(hour=13, minute=30), 20 + jitter // 2)
    await mem_session.flush()

    # UTC passed explicitly; the default is this machine's local time zone.
    out = await rec._detect_time_of_day(mem_session, player.id, since=None, tz=timezone.utc)
    assert len(out) == 1
    ev = out[0]["evidence"]
    assert ev["worst_bucket_local_start_hour"] == 3
    assert ev["worst_bucket_games"] == 20
    assert ev["worst_bucket_label"] == "03:00-06:00"
    assert ev["other_hours_games"] == 10
