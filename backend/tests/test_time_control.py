"""Time-control parsing and the relative clock buckets of time pressure."""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from sqlalchemy import select

from chess_review.analytics.time_pressure import (
    BUCKETS,
    _base_seconds_sql,
    _bucket_sql,
    bucket_index,
    get_time_pressure,
    get_time_pressure_auto,
)
from chess_review.db import Base
from chess_review.models import Game, GameMove, Player, Position
from chess_review.util.time_control import TimeControl, parse_time_control


@pytest.mark.parametrize("raw,expected", [
    ("600", TimeControl(600, 0)),
    ("180+2", TimeControl(180, 2)),
    ("900+10", TimeControl(900, 10)),
    (" 60 ", TimeControl(60, 0)),
    # Daily: a move per day, no starting time.
    ("1/86400", None),
    ("1/259200", None),
    # The importer's placeholder for a missing header, and other junk.
    ("?", None),
    ("-", None),
    ("", None),
    (None, None),
    ("0", None),
    ("0+5", None),
    ("180+", None),
    ("+2", None),
    ("abc", None),
    ("180+2+1", None),
    ("-60", None),
])
def test_parse_time_control(raw: str | None, expected: TimeControl | None) -> None:
    assert parse_time_control(raw) == expected


@pytest.mark.parametrize("clock_ms,base,expected", [
    (60_000, 60, ">50%"),       # the full clock
    (30_000, 60, ">50%"),       # exactly half: lower edge belongs to the bucket
    (29_999, 60, "25-50%"),
    (6_000, 60, "10-25%"),      # 10% of a 1-minute game is 6 seconds
    (5_999, 60, "5-10%"),
    (2_000, 60, "<5%"),
    (0, 60, "<5%"),
    (89_000, 900, "5-10%"),     # 89 s of a 15-minute game is 9.9%
    (1_000_000, 900, ">50%"),   # increment pushed the clock above the start
])
def test_bucket_index(clock_ms: int, base: int, expected: str) -> None:
    assert BUCKETS[bucket_index(clock_ms, base)][0] == expected


# --- get_time_pressure on a database ---------------------------------------------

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


async def _seed_player(session: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    player = Player(provider="chesscom", username="t", username_lower="t")
    pos = Position(fen_key="k", material=0)
    session.add_all([player, pos])
    await session.flush()
    return player.id, pos.id


async def _game(
    session: AsyncSession, pid: uuid.UUID, pos: uuid.UUID, *,
    time_control: str, clocks: list[int | None], time_class: str = "blitz",
) -> None:
    game = Game(
        player_id=pid, provider="chesscom", provider_game_id=str(uuid.uuid4()),
        pgn="", white_username="w", black_username="b", user_color="white",
        white_rating=1500, black_rating=1500, result="1-0", user_result="win",
        time_control=time_control, time_class=time_class,
        played_at=datetime(2026, 1, 1, tzinfo=timezone.utc), ply_count=2 * len(clocks),
        analyzed_at=datetime.now(timezone.utc),
    )
    session.add(game)
    await session.flush()
    for i, clock in enumerate(clocks):
        session.add(GameMove(
            game_id=game.id, ply=2 * i + 1, san="x", uci="a2a3",
            position_before_id=pos, position_after_id=pos, is_user_move=True,
            cp_loss=10 * (i + 1), classification="good", eval_before_cp=0,
            eval_after_cp=0, clock_remaining_ms=clock, phase="middlegame",
        ))
    await session.flush()


async def test_time_pressure_buckets_relative_to_each_games_start(mem_session: AsyncSession) -> None:
    pid, pos = await _seed_player(mem_session)
    # 1-minute bullet clock readings and 15+10 rapid readings that land in
    # the same relative buckets although the seconds differ 15-fold.
    await _game(mem_session, pid, pos, time_control="60", time_class="bullet",
                clocks=[50_000, 20_000, 9_000, 4_000, 1_000])
    await _game(mem_session, pid, pos, time_control="900+10", time_class="bullet",
                clocks=[920_000, 300_000, 135_000, 60_000, 15_000])
    tp = await get_time_pressure(mem_session, pid, "bullet")
    assert [b["bucket"] for b in tp["buckets"]] == [">50%", "25-50%", "10-25%", "5-10%", "<5%"]
    assert all(b["sample_size"] == 2 and b["games"] == 2 for b in tp["buckets"])
    assert tp["buckets"][0]["label"] == "More than half of your starting time left"
    assert {"cpl_sd", "cpl_se", "avg_cpl", "blunder_rate"} <= tp["buckets"][0].keys()
    assert tp["games"] == 2
    assert tp["skipped"] == {"no_clock": 0, "unknown_time_control": 0, "total": 0}
    assert tp["time_controls"] == [
        {"time_control": "60", "games": 1}, {"time_control": "900+10", "games": 1},
    ]


async def test_time_pressure_reports_skipped_games(mem_session: AsyncSession) -> None:
    pid, pos = await _seed_player(mem_session)
    await _game(mem_session, pid, pos, time_control="180", clocks=[170_000, 100_000])
    # No clock readings at all.
    await _game(mem_session, pid, pos, time_control="180", clocks=[None, None])
    await _game(mem_session, pid, pos, time_control="300+2", clocks=[None])
    # Clock readings, but no starting time to compare them with.
    await _game(mem_session, pid, pos, time_control="?", clocks=[100_000])
    # Another tempo: not counted anywhere.
    await _game(mem_session, pid, pos, time_control="?", time_class="rapid", clocks=[None])

    tp = await get_time_pressure(mem_session, pid, "blitz")
    assert tp["games"] == 1
    assert sum(b["sample_size"] for b in tp["buckets"]) == 2
    assert tp["skipped"] == {"no_clock": 2, "unknown_time_control": 1, "total": 3}


# --- the SQL version of the parsing and the buckets -----------------------------------

_TRICKY_CONTROLS = [
    "600", "180+2", "60+0", "1/86400", "?", "", " 300 ", "0", "0+5", "180+", "+5",
    "abc", "60+1+2", "120 + 1", "010", "1e3", "-60", "60.5", "15+10", "1/259200",
]


async def test_sql_reads_the_starting_time_like_parse_time_control(
    mem_session: AsyncSession,
) -> None:
    """The time-pressure query reads the starting time in SQL; it must
    accept and reject exactly what ``parse_time_control`` does."""
    pid, pos = await _seed_player(mem_session)
    for tc in _TRICKY_CONTROLS:
        await _game(mem_session, pid, pos, time_control=tc, clocks=[1000])
    rows = (await mem_session.execute(
        select(Game.time_control, _base_seconds_sql())
    )).all()
    assert len(rows) == len(_TRICKY_CONTROLS)
    for raw, base in rows:
        parsed = parse_time_control(raw)
        assert base == (parsed.base_seconds if parsed else None), raw


async def test_sql_buckets_match_bucket_index(mem_session: AsyncSession) -> None:
    """Same bucket as ``bucket_index`` for clocks on and next to every edge
    (the SQL divides the same doubles, so no rounding drift)."""
    pid, pos = await _seed_player(mem_session)
    cases: list[tuple[str, int]] = []
    for tc, base in (("180", 180), ("7+2", 7), ("600", 600), ("15+10", 15)):
        clocks = sorted({
            max(0, int(base * 1000 * low) + d)
            for _k, _l, low, _h in BUCKETS for d in (-1, 0, 1)
        } | {base * 1000 * 3})
        await _game(mem_session, pid, pos, time_control=tc, clocks=clocks)  # type: ignore[arg-type]
        cases += [(tc, c) for c in clocks]
    rows = (await mem_session.execute(
        select(Game.time_control, GameMove.clock_remaining_ms, _bucket_sql(_base_seconds_sql()))
        .join(Game, Game.id == GameMove.game_id)
    )).all()
    assert len(rows) == len(cases)
    for tc, clock, bucket in rows:
        parsed = parse_time_control(tc)
        assert parsed is not None
        assert bucket == bucket_index(clock, parsed.base_seconds), (tc, clock)


# --- the tempo chosen when none is asked for ---------------------------------------

async def test_auto_tempo_is_the_one_with_most_clocked_games(mem_session: AsyncSession) -> None:
    pid, pos = await _seed_player(mem_session)
    for _ in range(3):
        await _game(mem_session, pid, pos, time_control="900+10", time_class="rapid",
                    clocks=[800_000])
    await _game(mem_session, pid, pos, time_control="180", time_class="blitz",
                clocks=[170_000, 100_000])
    # Games without clock data don't count, however many there are.
    for _ in range(5):
        await _game(mem_session, pid, pos, time_control="60", time_class="bullet",
                    clocks=[None])
    tp = await get_time_pressure_auto(mem_session, pid)
    assert tp["time_class"] == "rapid" and tp["games"] == 3
    assert tp == await get_time_pressure(mem_session, pid, "rapid")


async def test_auto_tempo_breaks_a_tie_on_moves_then_order(mem_session: AsyncSession) -> None:
    pid, pos = await _seed_player(mem_session)
    await _game(mem_session, pid, pos, time_control="900", time_class="rapid", clocks=[800_000])
    await _game(mem_session, pid, pos, time_control="180", time_class="blitz",
                clocks=[170_000, 100_000])
    # One game each: blitz has more moves.
    assert (await get_time_pressure_auto(mem_session, pid))["time_class"] == "blitz"
    await _game(mem_session, pid, pos, time_control="60", time_class="bullet",
                clocks=[50_000, 20_000])
    # Same games and moves as blitz: the first in CLOCKED_TIME_CLASSES.
    assert (await get_time_pressure_auto(mem_session, pid))["time_class"] == "bullet"


async def test_auto_tempo_without_clocked_games_is_blitz(mem_session: AsyncSession) -> None:
    pid, pos = await _seed_player(mem_session)
    await _game(mem_session, pid, pos, time_control="900", time_class="rapid", clocks=[None])
    tp = await get_time_pressure_auto(mem_session, pid)
    assert tp["time_class"] == "blitz" and tp["games"] == 0 and tp["buckets"] == []
