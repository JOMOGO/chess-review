"""A practice group over time (``analytics/practice_trend.py``,
``GET /players/{id}/practice/progress/{kind}/{key}``): the period series of
practice and of your games, the first-practice marker, before against since
with the look-back, the floor on games, and the honest empty answers."""

import uuid
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics import practice_trend
from chess_review.analytics.practice_trend import direction, group_over_time, period_start
from chess_review.api import practice as practice_api
from chess_review.models import Game, GameMove, MoveTactic, Player, Position, PracticeAttempt

from conftest import make_account, make_game, make_player

UTC = timezone.utc
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)  # a Sunday
# Three user moves (White's plies 1, 3 and 5) per game.
SANS = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5"]


def at(y: int, m: int, d: int, h: int = 12) -> datetime:
    return datetime(y, m, d, h, tzinfo=UTC)


async def _game(
    session: AsyncSession,
    player: Player,
    played_at: datetime,
    *,
    phase: str = "endgame",
    errors: int = 0,
    motif: str | None = None,
    provider: str = "chesscom",
    analyzed: bool = True,
) -> Game:
    """An analysed game whose moves are all in ``phase``; the first
    ``errors`` of your three moves are mistakes, tagged ``motif`` if given."""
    game = await make_game(
        session, player, SANS, played_at=played_at, analyzed=analyzed, provider=provider,
    )
    moves = (await session.execute(
        select(GameMove).where(GameMove.game_id == game.id).order_by(GameMove.ply)
    )).scalars().all()
    for m in moves:
        m.classification, m.cp_loss, m.phase = "best", 0, phase
    for m in [m for m in moves if m.is_user_move][:errors]:
        m.classification, m.cp_loss = "mistake", 150
        if motif:
            session.add(MoveTactic(game_move_id=m.id, motif=motif))
    await session.flush()
    return game


async def _attempt(
    session: AsyncSession, player: Player, game: Game, when: datetime,
    *, ply: int = 1, correct: bool = True,
) -> None:
    fen = (await session.execute(
        select(Position.fen_key)
        .join(GameMove, GameMove.position_before_id == Position.id)
        .where(GameMove.game_id == game.id, GameMove.ply == ply)
    )).scalar_one()
    session.add(PracticeAttempt(
        player_id=player.id, game_id=game.id, ply=ply, fen_key=fen, correct=correct,
        tries=1 if correct else 3, solved=correct, hint_used=False, attempted_at=when,
    ))
    await session.flush()


def _by_start(out: dict) -> dict[str, dict]:
    return {p["start"]: p for p in out["periods"]}


# --- helpers ---------------------------------------------------------------------------

def test_period_start_weeks_and_months() -> None:
    assert period_start(date(2026, 3, 1), "week") == date(2026, 2, 23)   # Sunday -> Monday
    assert period_start(date(2026, 2, 23), "week") == date(2026, 2, 23)
    assert period_start(date(2026, 3, 31), "month") == date(2026, 3, 1)


def test_direction_is_descriptive_with_a_band_for_about_the_same() -> None:
    assert direction(10.0, 5.0) == "lower"
    assert direction(10.0, 12.0) == "higher"
    assert direction(10.0, 9.0) == "same"        # within 15 %
    assert direction(0.0, 0.0) == "same"
    assert direction(0.0, 1.0) == "higher"
    assert direction(None, 1.0) is None


# --- a phase: the series, the marker, before and since -----------------------------------

async def test_phase_series_marker_and_before_since(session: AsyncSession) -> None:
    player = await make_player(session)
    await _game(session, player, at(2025, 12, 10), errors=1)                # chart only
    g6 = await _game(session, player, at(2026, 1, 5), phase="middlegame", errors=3)
    g1 = await _game(session, player, at(2026, 1, 20), errors=2)            # before
    g2 = await _game(session, player, at(2026, 2, 10))                      # before
    await _game(session, player, at(2026, 2, 15, 11))                       # before, an hour early
    await _game(session, player, at(2026, 2, 15, 13), errors=1)             # since
    await _game(session, player, at(2026, 2, 24))                           # since
    await _game(session, player, at(2026, 2, 25), errors=3, analyzed=False)  # not analysed
    # An attempt in another group, earlier: not this group's start.
    await _attempt(session, player, g6, at(2026, 2, 1))
    await _attempt(session, player, g1, at(2026, 2, 15), correct=False)
    await _attempt(session, player, g2, at(2026, 2, 16), ply=3)
    await session.commit()

    out =await group_over_time(session, player.id, "phase", "endgame", now=NOW, tz=UTC)
    assert out["practised"] is True and out["unit"] == "week" and out["rate_of"] == "moves"
    # Twelve weeks at least, Monday first, up to the week of now.
    starts = [p["start"] for p in out["periods"]]
    assert starts[0] == "2025-12-01" and starts[-1] == "2026-02-23" and len(starts) == 13
    assert out["first_attempt_at"].startswith("2026-02-15T12:00")
    assert out["first_period"] == "2026-02-09"

    p = _by_start(out)
    assert (p["2025-12-08"]["games"], p["2025-12-08"]["moves"], p["2025-12-08"]["errors"]) == (1, 3, 1)
    assert p["2025-12-08"]["rate"] == 33.33
    # A week with a game but no endgame move, and a week without games: no rate.
    assert (p["2026-01-05"]["games"], p["2026-01-05"]["moves"], p["2026-01-05"]["rate"]) == (1, 0, None)
    assert (p["2025-12-15"]["games"], p["2025-12-15"]["rate"]) == (0, None)
    week = p["2026-02-09"]
    assert (week["games"], week["moves"], week["errors"]) == (3, 9, 1)
    assert (week["attempts"], week["correct"], week["share"]) == (1, 0, 0.0)
    assert (p["2026-02-16"]["attempts"], p["2026-02-16"]["share"], p["2026-02-16"]["rate"]) == (1, 1.0, None)
    assert p["2026-02-23"]["rate"] == 0.0
    assert p["2026-01-12"]["share"] is None

    assert out["practice"] == {"attempts": 2, "correct": 1, "share": 0.5, "positions": 2}
    c = out["comparison"]
    # 14 days since; before is at least four weeks.
    assert (c["since_days"], c["lookback_days"], c["from_first_game"]) == (14, 28, False)
    assert c["before"]["start"].startswith("2026-01-18T12:00")
    assert (c["before"]["games"], c["before"]["moves"], c["before"]["errors"], c["before"]["rate"]) == (
        3, 9, 2, 22.22,
    )
    assert (c["since"]["games"], c["since"]["moves"], c["since"]["errors"], c["since"]["rate"]) == (
        2, 6, 1, 16.67,
    )
    assert c["enough"] is False and c["direction"] is None


async def test_periods_follow_the_local_calendar(session: AsyncSession) -> None:
    player = await make_player(session)
    late = await _game(session, player, at(2026, 2, 22, 23), errors=1)  # Sunday 23:00 UTC
    await _attempt(session, player, late, at(2026, 2, 25))
    await session.commit()
    plus2 = timezone(timedelta(hours=2))  # Monday 01:00 there
    out = await group_over_time(session, player.id, "phase", "endgame", now=NOW, tz=plus2)
    p = _by_start(out)
    assert p["2026-02-23"]["games"] == 1 and p["2026-02-16"]["games"] == 0


async def test_the_look_back_follows_the_days_since_and_starts_at_the_first_game(
    session: AsyncSession,
) -> None:
    player = await make_player(session)
    first = NOW - timedelta(days=40)
    await _game(session, player, first - timedelta(days=45), errors=1)    # outside the look-back
    inside = await _game(session, player, first - timedelta(days=35), errors=2)
    await _attempt(session, player, inside, first)
    await session.commit()
    c = (await group_over_time(session, player.id, "phase", "endgame", now=NOW, tz=UTC))["comparison"]
    assert (c["since_days"], c["lookback_days"], c["from_first_game"]) == (40, 40, False)
    assert (c["before"]["games"], c["before"]["errors"]) == (1, 2)

    # Your first analysed game is ten days before the first attempt: before
    # starts there, not four weeks back.
    other = await make_player(session, "second")
    g = await _game(session, other, NOW - timedelta(days=24), errors=1)
    await _attempt(session, other, g, NOW - timedelta(days=14))
    await session.commit()
    c = (await group_over_time(session, other.id, "phase", "endgame", now=NOW, tz=UTC))["comparison"]
    assert (c["lookback_days"], c["from_first_game"], c["before"]["games"]) == (10, True, 1)


async def test_months_for_a_long_span(session: AsyncSession) -> None:
    player = await make_player(session)
    first = NOW - timedelta(days=200)
    g = await _game(session, player, first - timedelta(days=250), errors=1)
    await _attempt(session, player, g, first)
    await session.commit()
    out = await group_over_time(session, player.id, "phase", "endgame", now=NOW, tz=UTC)
    assert out["unit"] == "month"
    starts = [p["start"] for p in out["periods"]]
    # Before reaches back 200 days from mid-August 2025: January 2025.
    assert starts[0] == "2025-01-01" and starts[-1] == "2026-03-01" and len(starts) == 15
    assert out["first_period"] == "2025-08-01"
    assert all(s.endswith("-01") for s in starts)


async def test_months_are_capped(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(practice_trend, "MAX_MONTHS", 6)
    player = await make_player(session)
    first = NOW - timedelta(days=200)
    early = await _game(session, player, first - timedelta(days=100), errors=1)
    await _attempt(session, player, early, first)
    await session.commit()
    out = await group_over_time(session, player.id, "phase", "endgame", now=NOW, tz=UTC)
    assert [p["start"] for p in out["periods"]][0] == "2025-10-01" and len(out["periods"]) == 6
    # The comparison still covers the whole look-back.
    assert out["comparison"]["before"]["games"] == 1


# --- a motif, both sources, the floor ---------------------------------------------------

async def test_motif_rate_per_100_games_from_both_sources(session: AsyncSession) -> None:
    player = await make_player(session, "twosites")
    await make_account(session, player, "lichess", "twosites-li")
    a = await _game(session, player, at(2026, 2, 3), errors=2, motif="fork")
    await _game(session, player, at(2026, 2, 4), errors=1, motif="pin", provider="lichess")
    await _game(session, player, at(2026, 2, 5), errors=1, motif="fork", provider="lichess")
    await _game(session, player, at(2026, 2, 5, 15), provider="lichess")
    # A fork on the opponent's move is not yours.
    opp = await _game(session, player, at(2026, 2, 6))
    opp_move = (await session.execute(
        select(GameMove).where(GameMove.game_id == opp.id, GameMove.ply == 2)
    )).scalar_one()
    opp_move.classification = "blunder"
    session.add(MoveTactic(game_move_id=opp_move.id, motif="fork"))
    await _attempt(session, player, a, at(2026, 2, 20))
    await session.commit()

    out = await group_over_time(session, player.id, "motif", "fork", now=NOW, tz=UTC)
    assert out["rate_of"] == "games"
    week = _by_start(out)["2026-02-02"]
    # Five games from both sites; three of your errors were forks.
    assert (week["games"], week["moves"], week["errors"], week["rate"]) == (5, None, 3, 60.0)
    c = out["comparison"]
    assert (c["before"]["games"], c["before"]["errors"], c["before"]["moves"]) == (5, 3, None)
    assert c["before"]["rate"] == 60.0
    assert (c["since"]["games"], c["since"]["rate"]) == (0, None)

    # The pin was never practised: the only attempt is on a fork.
    pin =await group_over_time(session, player.id, "motif", "pin", now=NOW, tz=UTC)
    assert pin["practised"] is False


async def test_too_few_games_gives_counts_only_and_enough_gives_a_direction(
    session: AsyncSession,
) -> None:
    player = await make_player(session)
    first = NOW - timedelta(days=60)
    games = []
    for i in range(20):
        games.append(await _game(session, player, first - timedelta(days=50 - 2 * i), errors=1, motif="fork"))
    for i in range(19):
        await _game(session, player, first + timedelta(days=2 + 2 * i), errors=i % 2, motif="fork")
    await _attempt(session, player, games[0], first)
    await session.commit()

    c = (await group_over_time(session, player.id, "motif", "fork", now=NOW, tz=UTC))["comparison"]
    assert (c["before"]["games"], c["since"]["games"]) == (20, 19)
    assert c["enough"] is False and c["direction"] is None
    assert c["before"]["rate"] == 100.0  # the counts are still there

    await _game(session, player, NOW - timedelta(days=1), motif="fork")
    await session.commit()
    c = (await group_over_time(session, player.id, "motif", "fork", now=NOW, tz=UTC))["comparison"]
    assert (c["since"]["games"], c["since"]["errors"]) == (20, 9)
    assert c["enough"] is True and c["direction"] == "lower"


async def test_a_group_never_practised(session: AsyncSession) -> None:
    player = await make_player(session)
    g = await _game(session, player, at(2026, 2, 1), errors=1, motif="fork")
    await _attempt(session, player, g, at(2026, 2, 2))
    await session.commit()
    out = await group_over_time(session, player.id, "phase", "opening", now=NOW, tz=UTC)
    assert out["practised"] is False and out["periods"] == [] and out["comparison"] is None
    assert out["practice"]["attempts"] == 0


# --- the endpoint ------------------------------------------------------------------------

def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(practice_api.router, prefix="/api")
    return app


async def test_endpoint_for_a_player_without_attempts(app_db: None) -> None:
    from chess_review.db import async_session
    async with async_session() as s:
        player = await make_player(s)
        await _game(s, player, at(2026, 2, 1), errors=1)
        await s.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://t") as c:
        progress = (await c.get(f"/api/players/{player.id}/practice/progress")).json()
        assert (progress["attempts"], progress["by_motif"], progress["by_phase"]) == (0, [], [])
        resp = await c.get(f"/api/players/{player.id}/practice/progress/phase/endgame")
        assert resp.status_code == 200
        body = resp.json()
        assert body["practised"] is False and body["comparison"] is None
        assert (await c.get(f"/api/players/{player.id}/practice/progress/motif/fork")).status_code == 200
        assert (await c.get(f"/api/players/{player.id}/practice/progress/motif/nonsense")).status_code == 422
        assert (await c.get(f"/api/players/{player.id}/practice/progress/phase/fork")).status_code == 422
        assert (await c.get(f"/api/players/{player.id}/practice/progress/opening/x")).status_code == 422
        assert (await c.get(f"/api/players/{uuid.uuid4()}/practice/progress/phase/endgame")).status_code == 404
