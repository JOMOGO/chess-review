"""Recommendation detectors: statistical gates, references and definitions.

Each test sets up a situation the old fixed thresholds got wrong (flagging
noise, or measuring against the wrong reference) next to one that should
still be flagged.
"""

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import datetime, timedelta, timezone, tzinfo

import chess
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from chess_review.analysis import hung_piece
from chess_review.analytics import recommendations as rec
from chess_review.db import Base
from chess_review.models import EndgameReach, Game, GameMove, MoveTactic, Player, Position
from chess_review.util.fen import fen_key

from conftest import store_accuracy

T0 = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)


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


async def _player(session: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    name = f"t-{uuid.uuid4().hex[:8]}"
    player = Player(provider="chesscom", username=name, username_lower=name)
    pos = Position(fen_key=f"k-{uuid.uuid4()}", material=0)
    session.add_all([player, pos])
    await session.flush()
    return player.id, pos.id


async def _game(
    session: AsyncSession,
    pid: uuid.UUID,
    pos: uuid.UUID,
    *,
    played_at: datetime = T0,
    result: str = "win",
    color: str = "white",
    opening: str | None = None,
    own_rating: int | None = 1500,
    opp_rating: int | None = 1500,
    time_class: str = "blitz",
    user_cpl: Sequence[int] = (20, 20, 20, 20),
    opp_cpl: Sequence[int] = (),
    clock_ms: int | None = 150_000,
    phase: str = "middlegame",
) -> Game:
    white = color == "white"
    game = Game(
        player_id=pid, provider="chesscom", provider_game_id=str(uuid.uuid4()),
        pgn="", white_username="w", black_username="b", user_color=color,
        white_rating=own_rating if white else opp_rating,
        black_rating=opp_rating if white else own_rating,
        opening_name=opening, result="*", user_result=result,
        time_control="180", time_class=time_class, played_at=played_at,
        ply_count=2 * max(len(user_cpl), len(opp_cpl)),
        analyzed_at=datetime.now(timezone.utc),
    )
    session.add(game)
    await session.flush()
    user_first = 1 if white else 2
    for i, cpl in enumerate(user_cpl):
        session.add(GameMove(
            game_id=game.id, ply=user_first + 2 * i, san="x", uci="a2a3",
            position_before_id=pos, position_after_id=pos, is_user_move=True,
            cp_loss=cpl, classification="good", eval_before_cp=0,
            eval_after_cp=-cpl if white else cpl, clock_remaining_ms=clock_ms, phase=phase,
        ))
    for i, cpl in enumerate(opp_cpl):
        session.add(GameMove(
            game_id=game.id, ply=(3 - user_first) + 2 * i, san="x", uci="a7a6",
            position_before_id=pos, position_after_id=pos, is_user_move=False,
            cp_loss=cpl, classification="good", eval_before_cp=0,
            eval_after_cp=0, clock_remaining_ms=clock_ms, phase=phase,
        ))
    await session.flush()
    await store_accuracy(session, game)
    return game


def _vary(base: int, i: int, spread: int) -> list[int]:
    """Four move CPLs around ``base`` that differ from game to game."""
    off = (i % 3 - 1) * spread
    return [base + off] * 4


# --- rating wall ----------------------------------------------------------------

async def test_rating_wall_uses_elo_expectation_and_counts_draws(mem_session: AsyncSession) -> None:
    """1500 vs 1700: Elo expects ~24%. Scoring 20% (the old rule fired below
    30%) is not evidence of a wall; neither is 10 draws out of 20 (old rule:
    0% wins). Scoring nothing out of 20 is."""
    for wins, draws, expect_flag in ((4, 0, False), (0, 10, False), (0, 0, True)):
        pid, pos = await _player(mem_session)
        for i in range(20):
            res = "win" if i < wins else "draw" if i < wins + draws else "loss"
            await _game(mem_session, pid, pos, result=res, opp_rating=1700,
                        played_at=T0 + timedelta(hours=i))
        # Unrated games don't count towards any bucket.
        for i in range(5):
            await _game(mem_session, pid, pos, result="win", opp_rating=None,
                        played_at=T0 + timedelta(days=2, hours=i))
        baseline = await rec._player_baseline(mem_session, pid, None)
        out = await rec._detect_rating_walls(mem_session, pid, baseline, since=None)
        assert bool(out) == expect_flag, (wins, draws)
        if out:
            ev = out[0]["evidence"]
            assert ev["bucket"] == "1600-1800"
            assert ev["games"] == 20
            assert ev["expected_score_rate"] == pytest.approx(0.24, abs=0.005)
            assert ev["score_ci"][1] < ev["expected_score_rate"]
            assert 0 < out[0]["volume"] <= 1


async def test_rating_wall_not_flagged_for_expected_losses(mem_session: AsyncSession) -> None:
    """Losing most games against much stronger opponents is what the ratings
    predict, not a wall."""
    pid, pos = await _player(mem_session)
    for i in range(20):
        # 1 win in 20 against +400: Elo expects ~9%.
        await _game(mem_session, pid, pos, result="win" if i == 0 else "loss",
                    own_rating=1300, opp_rating=1700, played_at=T0 + timedelta(hours=i))
    baseline = await rec._player_baseline(mem_session, pid, None)
    assert await rec._detect_rating_walls(mem_session, pid, baseline, since=None) == []


# --- openings ---------------------------------------------------------------------

async def _opening_games(session: AsyncSession, pid: uuid.UUID, pos: uuid.UUID,
                         name: str, results: Sequence[str], start: int) -> None:
    for i, res in enumerate(results):
        await _game(session, pid, pos, opening=name, result=res,
                    played_at=T0 + timedelta(hours=start + i))


async def test_opening_leak_needs_interval_below_baseline(mem_session: AsyncSession) -> None:
    pid, pos = await _player(mem_session)
    await _opening_games(mem_session, pid, pos, "Good", ["win"] * 14 + ["loss"] * 6, 0)
    await _opening_games(mem_session, pid, pos, "Bad", ["loss"] * 12, 100)
    # 1 win in 5 (20%) was a leak under the old "win rate < 40%" rule; with
    # a 37% baseline that is well within chance.
    await _opening_games(mem_session, pid, pos, "Meh", ["win"] + ["loss"] * 4, 200)
    # 0 out of 4: too few games to carry any claim.
    await _opening_games(mem_session, pid, pos, "Rare", ["loss"] * 4, 300)
    baseline = await rec._player_baseline(mem_session, pid, None)

    leaks = await rec._detect_opening_leaks(mem_session, pid, baseline, baseline["games"], since=None)
    assert [r["evidence"]["opening_name"] for r in leaks] == ["Bad"]
    ev = leaks[0]["evidence"]
    assert ev["flagged_on"] == ["score"]
    assert ev["score_ci"][1] < ev["baseline_score_rate"]
    assert ev["baseline_score_rate"] == pytest.approx(15 / 41, abs=1e-3)
    assert leaks[0]["volume"] == pytest.approx(12 / 41, abs=1e-3)

    anti = await rec._detect_anti_repertoire(mem_session, pid, baseline, since=None, skip_keys=set())
    assert anti == []


async def test_opening_leak_counts_draws_as_half(mem_session: AsyncSession) -> None:
    """Twelve draws score 50%: not a leak against a 50% baseline, although
    the old win-rate rule saw 0% wins."""
    pid, pos = await _player(mem_session)
    await _opening_games(mem_session, pid, pos, "Solid", ["draw"] * 12, 0)
    await _opening_games(mem_session, pid, pos, "Sharp", ["win", "loss"] * 10, 100)
    baseline = await rec._player_baseline(mem_session, pid, None)
    assert await rec._detect_opening_leaks(mem_session, pid, baseline, baseline["games"], since=None) == []


async def test_opening_leak_cpl_arm(mem_session: AsyncSession) -> None:
    """Same score as everywhere else, but far less accurate: flagged on CPL
    alone (needs >= 10 games and a clustered z above the bar)."""
    pid, pos = await _player(mem_session)
    for i in range(20):
        await _game(mem_session, pid, pos, opening="Calm", result="win" if i % 2 else "loss",
                    user_cpl=_vary(20, i, 5), played_at=T0 + timedelta(hours=i))
    for i in range(12):
        await _game(mem_session, pid, pos, opening="Sloppy", result="win" if i % 2 else "loss",
                    user_cpl=_vary(150, i, 50), played_at=T0 + timedelta(days=2, hours=i))
    baseline = await rec._player_baseline(mem_session, pid, None)

    (leak,) = await rec._detect_opening_leaks(mem_session, pid, baseline, baseline["games"], since=None)
    ev = leak["evidence"]
    assert ev["opening_name"] == "Sloppy"
    assert ev["flagged_on"] == ["cpl"]
    assert ev["tests_in_family"] == 4      # score + CPL arm for both openings
    assert ev["cpl_z"] > 3
    assert leak["summary"].startswith("CPL 150 vs your overall")


# --- color asymmetry ----------------------------------------------------------------

@pytest.mark.parametrize("white_wins,black_wins,expect", [(15, 5, "black"), (12, 9, None)])
async def test_color_asymmetry_needs_a_significant_gap(
    mem_session: AsyncSession, white_wins: int, black_wins: int, expect: str | None,
) -> None:
    pid, pos = await _player(mem_session)
    for color, wins in (("white", white_wins), ("black", black_wins)):
        for i in range(20):
            await _game(mem_session, pid, pos, color=color,
                        result="win" if i < wins else "loss",
                        played_at=T0 + timedelta(hours=i, minutes=1 if color == "black" else 0))
    out = await rec._detect_color_asymmetry(mem_session, pid, since=None)
    if expect is None:
        # 60% vs 45% was flagged by the old 15-point rule; z is about 0.95.
        assert out == []
    else:
        assert out[0]["evidence"]["weaker_color"] == expect
        assert out[0]["evidence"]["z"] >= 1.96
        assert out[0]["volume"] == pytest.approx(0.5)


# --- time pressure --------------------------------------------------------------------

async def test_time_pressure_ignores_thin_buckets_and_tests_against_calm(mem_session: AsyncSession) -> None:
    pid, pos = await _player(mem_session)
    for i in range(12):
        await _game(mem_session, pid, pos, user_cpl=_vary(20, i, 5), clock_ms=150_000,
                    played_at=T0 + timedelta(hours=i))
    # Three terrible moves under 10 seconds: far too little to say anything.
    for i in range(3):
        await _game(mem_session, pid, pos, user_cpl=[300], clock_ms=5_000,
                    played_at=T0 + timedelta(days=1, hours=i))
    assert await rec._detect_time_pressure(mem_session, pid, since=None) == []

    for i in range(10):
        await _game(mem_session, pid, pos, user_cpl=_vary(150, i, 40), clock_ms=5_000,
                    played_at=T0 + timedelta(days=2, hours=i))
    (out,) = await rec._detect_time_pressure(mem_session, pid, since=None)
    ev = out["evidence"]
    # time_control "180": 150 s left is 83% of the clock, 5 s is 3%.
    assert ev["worst_bucket"]["bucket"] == "<5%"
    assert ev["reference_bucket"]["bucket"] == ">50%"
    assert ev["z"] >= ev["z_needed"]
    assert 0 < out["volume"] < 1


# --- phase vs peer ---------------------------------------------------------------------

@pytest.mark.parametrize("user_base,expect", [(60, True), (22, False)])
async def test_phase_vs_peer_needs_minimum_effect(
    mem_session: AsyncSession, user_base: int, expect: bool,
) -> None:
    pid, pos = await _player(mem_session)
    for i in range(30):
        await _game(mem_session, pid, pos, phase="endgame",
                    user_cpl=[user_base + (i % 3 - 1) * 5] * 5,
                    opp_cpl=[20 + (i % 2) * 4 - 2] * 5,
                    played_at=T0 + timedelta(hours=i))
    out = await rec._detect_phase_vs_peer(mem_session, pid, since=None)
    if expect:
        assert out[0]["evidence"]["phase"] == "endgame"
        assert out[0]["evidence"]["z"] >= out[0]["evidence"]["z_needed"]
    else:
        # 22 vs 20 cp over 150 moves each: not worth a recommendation.
        assert out == []


# --- tilt ---------------------------------------------------------------------------------

async def test_tilt_compares_after_loss_with_after_win_or_draw(mem_session: AsyncSession) -> None:
    """Twelve sessions start with a loss and twelve with a draw, none with a
    win. The old detector (after a loss vs after a win) had no comparison
    group; draws now count as "not a loss"."""
    pid, pos = await _player(mem_session)
    t = T0
    for i in range(24):
        after_loss = i % 2 == 0
        await _game(mem_session, pid, pos, result="loss" if after_loss else "draw",
                    time_class="rapid", played_at=t)
        await _game(mem_session, pid, pos, result="unknown", time_class="rapid",
                    user_cpl=_vary(200 if after_loss else 15, i, 10),
                    played_at=t + timedelta(minutes=20))
        t += timedelta(hours=3)
    (out,) = await rec._detect_tilt(mem_session, pid, since=None)
    ev = out["evidence"]
    assert ev["post_loss_sample"] == 12
    assert ev["post_win_or_draw_sample"] == 12
    assert ev["z"] >= ev["z_needed"]


async def test_tilt_ignores_daily_games(mem_session: AsyncSession) -> None:
    pid, pos = await _player(mem_session)
    t = T0
    for i in range(24):
        after_loss = i % 2 == 0
        await _game(mem_session, pid, pos, result="loss" if after_loss else "win",
                    time_class="daily", played_at=t)
        await _game(mem_session, pid, pos, result="unknown", time_class="daily",
                    user_cpl=_vary(200 if after_loss else 15, i, 10),
                    played_at=t + timedelta(minutes=20))
        t += timedelta(hours=3)
    assert await rec._detect_tilt(mem_session, pid, since=None) == []


# --- time of day in local time ---------------------------------------------------------------

def _last_sunday(year: int, month: int) -> datetime:
    d = datetime(year, month + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() + 1) % 7)


class _EuropeLike(tzinfo):
    """UTC+1, and UTC+2 from the last Sunday of March to the last Sunday of
    October (switching at 01:00 UTC), like Central European Time. The test
    machine has no tz database, so the rule is written out here."""

    def _summer(self, utc_naive: datetime) -> bool:
        start = _last_sunday(utc_naive.year, 3).replace(hour=1)
        end = _last_sunday(utc_naive.year, 10).replace(hour=1)
        return start <= utc_naive < end

    def fromutc(self, dt: datetime) -> datetime:
        utc = dt.replace(tzinfo=None)
        return (utc + self.utcoffset(None, utc)).replace(tzinfo=self)

    def utcoffset(self, dt: datetime | None, _utc: datetime | None = None) -> timedelta:
        if _utc is None and dt is not None:
            _utc = dt.replace(tzinfo=None) - timedelta(hours=1)
        return timedelta(hours=2 if _utc is not None and self._summer(_utc) else 1)

    def dst(self, dt: datetime | None) -> timedelta:
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt: datetime | None) -> str:
        return "CEST" if self.dst(dt) else "CET"


def test_local_hour_follows_summer_time() -> None:
    tz = _EuropeLike()
    assert rec._local_hour(datetime(2026, 1, 10, 13, 30, tzinfo=timezone.utc), tz) == 14
    assert rec._local_hour(datetime(2026, 7, 10, 13, 30, tzinfo=timezone.utc), tz) == 15
    # SQLite hands back naive datetimes; they are UTC.
    assert rec._local_hour(datetime(2026, 7, 10, 13, 30), tz) == 15
    # The switch on 29 March 2026 at 01:00 UTC (02:00 -> 03:00 local).
    assert rec._local_hour(datetime(2026, 3, 29, 0, 59, tzinfo=timezone.utc), tz) == 1
    assert rec._local_hour(datetime(2026, 3, 29, 1, 0, tzinfo=timezone.utc), tz) == 3
    assert rec._local_hour(datetime(2026, 1, 10, 13, 30, tzinfo=timezone.utc), timezone.utc) == 13


async def test_time_of_day_groups_by_local_hour_across_dst(mem_session: AsyncSession) -> None:
    """Games at 16:10 local time in winter (15:10 UTC) and in summer (14:10
    UTC) are the same evening block; in UTC they split over two blocks."""
    pid, pos = await _player(mem_session)
    for i in range(10):
        await _game(mem_session, pid, pos, user_cpl=_vary(100, i, 20),
                    played_at=datetime(2026, 1, 5 + i, 15, 10, tzinfo=timezone.utc))
        await _game(mem_session, pid, pos, user_cpl=_vary(100, i, 20),
                    played_at=datetime(2026, 7, 5 + i, 14, 10, tzinfo=timezone.utc))
    for i in range(20):
        await _game(mem_session, pid, pos, user_cpl=_vary(20, i, 5),
                    played_at=datetime(2026, 2, 1 + i, 8, 0, tzinfo=timezone.utc))

    (local,) = await rec._detect_time_of_day(mem_session, pid, since=None, tz=_EuropeLike())
    assert local["evidence"]["worst_bucket_local_start_hour"] == 15
    assert local["evidence"]["worst_bucket_games"] == 20
    assert local["evidence"]["worst_bucket_label"] == "15:00-18:00"

    (utc,) = await rec._detect_time_of_day(mem_session, pid, since=None, tz=timezone.utc)
    assert utc["evidence"]["worst_bucket_games"] == 10


# --- endgame pattern --------------------------------------------------------------------------

async def test_endgame_pattern_against_own_won_endgame_score(mem_session: AsyncSession) -> None:
    pid, pos = await _player(mem_session)
    plan = [("KRvK", "loss", 6), ("KPvK", "win", 20), ("KBvK", "loss", 3)]
    h = 0
    for bucket, res, n in plan:
        for _ in range(n):
            g = await _game(mem_session, pid, pos, result=res, played_at=T0 + timedelta(hours=h))
            mem_session.add(EndgameReach(game_id=g.id, entry_ply=1, bucket=bucket,
                                         user_cp_at_entry=500, converted=res == "win"))
            h += 1
    await mem_session.flush()
    out = await rec._detect_endgame_pattern(mem_session, pid, since=None)
    # KBvK (3 reaches) is below the minimum sample and not tested at all.
    assert [r["evidence"]["bucket"] for r in out] == ["KRvK"]
    ev = out[0]["evidence"]
    assert ev["baseline_score_rate"] == pytest.approx(20 / 29, abs=1e-3)
    assert ev["score_ci"][1] < ev["baseline_score_rate"]
    assert ev["tests_in_family"] == 2


# --- tactic blindspot -------------------------------------------------------------------------

async def test_tactic_blindspot_counts_moves_and_makes_no_baseline_claim(mem_session: AsyncSession) -> None:
    pid, pos = await _player(mem_session)
    for i in range(10):
        g = await _game(mem_session, pid, pos, played_at=T0 + timedelta(hours=i))
        await mem_session.flush()
        move = (await mem_session.execute(
            GameMove.__table__.select().where(GameMove.game_id == g.id, GameMove.ply == 1)
        )).first()
        assert move is not None
        mem_session.add(MoveTactic(game_move_id=move.id, motif="fork"))
        if i < 5:  # half of them were also a pin: still one missed move each
            mem_session.add(MoveTactic(game_move_id=move.id, motif="pin"))
    await mem_session.flush()

    (out,) = await rec._detect_tactic_blindspot(mem_session, pid, since=None)
    ev = out["evidence"]
    assert ev["total_missed_tactic_moves"] == 10
    assert ev["moves"] == 10
    assert ev["share_of_missed_tactic_moves"] == 1.0
    assert ev["moves_per_motif"] == {"fork": 10, "pin": 5}
    assert out["severity"] == 0.0
    assert out["descriptive"] is True
    assert "more than expected" not in out["title"]


async def test_descriptive_items_get_no_trend_chip() -> None:
    now = datetime.now(timezone.utc)
    current = rec._Period(now - timedelta(days=30), None, {"games": 50})
    prior = rec._Period(now - timedelta(days=60), now - timedelta(days=30), {"games": 50})

    async def run(p: rec._Period) -> list[dict]:
        if p is current:
            return [{"id": "d", "severity": 0.0, "score": 0.1, "descriptive": True}]
        return []

    (out,) = await rec._run_with_trend(run, current, prior)
    assert "trend" not in out


# --- second layer: possible patterns ------------------------------------------------------------

async def _rating_games(session: AsyncSession, pid: uuid.UUID, pos: uuid.UUID,
                        results: Sequence[str], *, opp_rating: int = 1700,
                        start: int = 0) -> None:
    for i, res in enumerate(results):
        await _game(session, pid, pos, result=res, opp_rating=opp_rating,
                    played_at=T0 + timedelta(hours=start + i))


async def test_candidate_just_under_the_bar_is_tentative_only(mem_session: AsyncSession) -> None:
    """0 of 12 against 1700 (Elo expects 24%): p is about 0.054 where 0.05 is
    needed. Not a recommendation, but a possible pattern."""
    pid, pos = await _player(mem_session)
    await _rating_games(mem_session, pid, pos, ["loss"] * 12)
    baseline = await rec._player_baseline(mem_session, pid, None)

    # Without a sink the detector behaves exactly as before.
    assert await rec._detect_rating_walls(mem_session, pid, baseline, since=None) == []

    tentative: list[dict] = []
    out = await rec._detect_rating_walls(mem_session, pid, baseline, since=None, tentative=tentative)
    assert out == []
    (item,) = tentative
    assert item["layer"] == "tentative"
    assert "trend" not in item
    t = item["evidence"]["tentative"]
    assert t["p_needed"] == pytest.approx(rec.ALPHA)
    assert rec.ALPHA < t["p_value"] < rec.TENTATIVE_MAX_P
    assert t["z"] < t["z_needed"] == pytest.approx(1.64, abs=0.01)
    assert (t["sample"], t["sample_needed"]) == (12, rec.RATING_WALL_MIN_GAMES)
    assert "Not conclusive yet: p = 0.05" in item["summary"]


async def test_candidate_far_under_the_bar_is_in_neither_layer(mem_session: AsyncSession) -> None:
    """2 of 12 against a 24% expectation: 7 points below, so past the effect
    minimum, but p is about 0.4: noise, kept out of both layers."""
    pid, pos = await _player(mem_session)
    await _rating_games(mem_session, pid, pos, ["win"] * 2 + ["loss"] * 10)
    baseline = await rec._player_baseline(mem_session, pid, None)
    tentative: list[dict] = []
    assert await rec._detect_rating_walls(
        mem_session, pid, baseline, since=None, tentative=tentative,
    ) == []
    assert tentative == []


async def test_confirmed_item_is_not_repeated_as_tentative(mem_session: AsyncSession) -> None:
    pid, pos = await _player(mem_session)
    await _rating_games(mem_session, pid, pos, ["loss"] * 20)
    baseline = await rec._player_baseline(mem_session, pid, None)
    tentative: list[dict] = []
    (item,) = await rec._detect_rating_walls(
        mem_session, pid, baseline, since=None, tentative=tentative,
    )
    assert item["id"] == "rating:chesscom:1600-1800"
    assert tentative == []


async def test_time_pressure_reports_one_pattern_per_tempo(mem_session: AsyncSession) -> None:
    """A 5-10% bucket just under the bar is tentative on its own; next to a
    confirmed cliff in the same tempo it is not listed a second time."""
    pid, pos = await _player(mem_session)
    for i in range(12):
        await _game(mem_session, pid, pos, user_cpl=_vary(20, i, 5), clock_ms=150_000,
                    played_at=T0 + timedelta(hours=i))
    # 12 s of a 180-second game is 6.7%.
    for i in range(10):
        await _game(mem_session, pid, pos, user_cpl=_vary(40, i, 38), clock_ms=12_000,
                    played_at=T0 + timedelta(days=1, hours=i))
    tentative: list[dict] = []
    assert await rec._detect_time_pressure(mem_session, pid, since=None, tentative=tentative) == []
    (item,) = tentative
    assert item["id"] == "time:blitz:5-10%"
    assert item["evidence"]["tentative"]["z"] < item["evidence"]["tentative"]["z_needed"]
    assert "Not conclusive yet: z = " in item["summary"]

    for i in range(10):
        await _game(mem_session, pid, pos, user_cpl=_vary(150, i, 40), clock_ms=5_000,
                    played_at=T0 + timedelta(days=2, hours=i))
    tentative = []
    (out,) = await rec._detect_time_pressure(mem_session, pid, since=None, tentative=tentative)
    assert out["id"] == "time:blitz:<5%"
    assert tentative == []


_CAUTIOUS = ("may ", "might ", "Possible ", "Possibly ")


async def test_tentative_title_is_cautious_and_confirmed_title_unchanged(
    mem_session: AsyncSession,
) -> None:
    """A possible pattern has not passed the test, so its title says "may";
    the same weakness once confirmed keeps its plain title and its id."""
    pid, pos = await _player(mem_session)
    await _rating_games(mem_session, pid, pos, ["loss"] * 12)
    baseline = await rec._player_baseline(mem_session, pid, None)
    tentative: list[dict] = []
    assert await rec._detect_rating_walls(
        mem_session, pid, baseline, since=None, tentative=tentative,
    ) == []
    (possible,) = tentative
    assert possible["title"] == (
        "Opponents rated 1600-1800 may score better against you than their rating predicts"
    )

    await _rating_games(mem_session, pid, pos, ["loss"] * 8, start=50)
    baseline = await rec._player_baseline(mem_session, pid, None)
    (confirmed,) = await rec._detect_rating_walls(mem_session, pid, baseline, since=None)
    assert confirmed["title"] == (
        "Opponents rated 1600-1800 score better against you than their rating predicts"
    )
    assert confirmed["id"] == possible["id"]
    assert "layer" not in confirmed or confirmed["layer"] != "tentative"


async def test_tentative_time_pressure_title_is_cautious(mem_session: AsyncSession) -> None:
    pid, pos = await _player(mem_session)
    for i in range(12):
        await _game(mem_session, pid, pos, user_cpl=_vary(20, i, 5), clock_ms=150_000,
                    played_at=T0 + timedelta(hours=i))
    for i in range(10):
        await _game(mem_session, pid, pos, user_cpl=_vary(40, i, 38), clock_ms=12_000,
                    played_at=T0 + timedelta(days=1, hours=i))
    tentative: list[dict] = []
    await rec._detect_time_pressure(mem_session, pid, since=None, tentative=tentative)
    (item,) = tentative
    assert item["title"].startswith("You may collapse with ")
    assert item["title"].endswith(" in blitz")


def test_as_tentative_requires_a_title() -> None:
    item = {"title": "You collapse", "summary": "s.", "evidence": {}, "trend": {}}
    info = {"sample": 5, "sample_needed": 10, "sample_unit": "games", "p_value": 0.2}
    with pytest.raises(TypeError):
        rec._as_tentative(dict(item), info)  # type: ignore[call-arg]
    out = rec._as_tentative(dict(item, evidence={}), info, title="You may collapse")
    assert out["title"] == "You may collapse"
    assert out["layer"] == "tentative" and "trend" not in out


async def test_lower_sample_minimum_stays_out_of_the_family(mem_session: AsyncSession) -> None:
    """8 games (below the first layer's 10) can only be tentative, and do not
    count as a test in the first layer's correction."""
    pid, pos = await _player(mem_session)
    await _rating_games(mem_session, pid, pos, ["loss"] * 20)
    # 0 of 8 against equal ratings (Elo expects 50%).
    await _rating_games(mem_session, pid, pos, ["loss"] * 8, opp_rating=1500, start=100)
    baseline = await rec._player_baseline(mem_session, pid, None)
    tentative: list[dict] = []
    (item,) = await rec._detect_rating_walls(
        mem_session, pid, baseline, since=None, tentative=tentative,
    )
    assert item["id"] == "rating:chesscom:1600-1800"
    assert item["evidence"]["tests_in_family"] == 1
    (small,) = tentative
    assert small["id"] == "rating:chesscom:1400-1600"
    t = small["evidence"]["tentative"]
    assert t["p_value"] < rec.ALPHA      # strong, but too few games to confirm
    assert (t["sample"], t["sample_needed"]) == (8, rec.RATING_WALL_MIN_GAMES)
    assert "only 8 games where 10 are needed" in small["summary"]


def test_p_needed_follows_benjamini_hochberg() -> None:
    tests = [rec._Test(key=k, p_value=p, passes_min_effect=True) for k, p in
             (("a", 0.03), ("b", 0.2), ("c", 0.5))]
    assert rec._run_family(tests) == 0.0
    # Nothing rejected among 3: the smallest p needed 0.05 / 3 (z 2.13).
    assert rec._p_needed(tests, tests[0]) == pytest.approx(0.05 / 3)
    info = rec._family_tentative(tests, tests[0], 29, 10)
    assert info["z_needed"] == pytest.approx(2.13, abs=0.005)

    tests = [rec._Test(key=k, p_value=p, passes_min_effect=True) for k, p in
             (("a", 0.001), ("b", 0.04), ("c", 0.5))]
    rec._run_family(tests)
    assert [t.rejected for t in tests] == [True, False, False]
    assert rec._p_needed(tests, tests[1]) == pytest.approx(0.05 * 2 / 3)
    outside = rec._Test(key="d", p_value=0.04, passes_min_effect=True, in_family=False)
    assert rec._p_needed(tests + [outside], outside) == pytest.approx(0.05 * 2 / 4)


async def test_get_recommendations_returns_both_layers_apart(mem_session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    pid, pos = await _player(mem_session)
    # Current week: 0 of 12 against 1700 (tentative rating wall). Prior week:
    # enough games for trend chips on confirmed items.
    for i in range(12):
        await _game(mem_session, pid, pos, result="loss", opp_rating=1700,
                    played_at=now - timedelta(days=1, hours=i))
    for i in range(15):
        await _game(mem_session, pid, pos, result="win" if i % 2 else "loss",
                    played_at=now - timedelta(days=10, hours=i))
    out = await rec.get_recommendations(mem_session, pid, since=now - timedelta(days=7))
    assert out["baseline"]["games"] == 12
    ids = {r["id"] for r in out["recommendations"]}
    tentative_ids = {r["id"] for r in out["tentative"]}
    assert "rating:chesscom:1600-1800" in tentative_ids
    assert not ids & tentative_ids
    assert all(r["layer"] == "confirmed" for r in out["recommendations"])
    assert all(r["layer"] == "tentative" and "trend" not in r for r in out["tentative"])
    assert len(out["tentative"]) <= rec.TENTATIVE_TOP_N
    z_values = [r["evidence"]["tentative"]["z"] for r in out["tentative"]]
    assert z_values == sorted(z_values, reverse=True)
    assert out["totals"]["tentative_returned"] == len(out["tentative"])
    # Every second-layer title is worded as a possibility, none as a verdict.
    assert out["tentative"]
    assert all(any(w in r["title"] for w in _CAUTIOUS) for r in out["tentative"])
    assert not any(any(w in r["title"] for w in _CAUTIOUS) for r in out["recommendations"])


async def test_prior_period_respects_tempo(mem_session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    pid, pos = await _player(mem_session)
    for i in range(12):
        await _game(mem_session, pid, pos, time_class="rapid",
                    played_at=now - timedelta(days=1, hours=i))
    # Prior week: 15 rapid games and 20 blitz games.
    for i in range(15):
        await _game(mem_session, pid, pos, time_class="rapid",
                    played_at=now - timedelta(days=10, hours=i))
    for i in range(20):
        await _game(mem_session, pid, pos, time_class="blitz",
                    played_at=now - timedelta(days=10, hours=i, minutes=30))
    since = now - timedelta(days=7)
    baseline = await rec._player_baseline(mem_session, pid, since, time_class="rapid")
    assert baseline["games"] == 12
    prior = await rec._prior_period(
        mem_session, pid, rec._Period(since, None, baseline, time_class="rapid"),
    )
    assert prior is not None
    assert prior.time_class == "rapid"
    assert prior.baseline["games"] == 15
    # Without a tempo the blitz games count too.
    all_prior = await rec._prior_period(
        mem_session, pid,
        rec._Period(since, None, await rec._player_baseline(mem_session, pid, since)),
    )
    assert all_prior is not None and all_prior.baseline["games"] == 35


# --- hung-piece heuristic ---------------------------------------------------------------------

def _after(moves: Sequence[str], fen: str | None = None) -> tuple[chess.Board, chess.Board]:
    board = chess.Board(fen) if fen else chess.Board()
    for san in moves[:-1]:
        board.push_san(san)
    before = board.copy()
    board.push_san(moves[-1])
    return before, board


# (moves, start FEN, user is white, hung?)
_HUNG_CASES = [
    # Exchange Ruy Lopez 4.Bxc6: bishop for knight, recaptured. The old
    # heuristic saw 2 attackers vs 0 defenders and called it hung.
    (["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6"], None, True, False),
    # Knight on d5 defended by e4, attacked only by a queen and a rook:
    # taking it loses the capturer. Old: 2 > 1, hung.
    (["Nd5"], "3r2k1/5ppp/8/q7/4P3/2N5/5PPP/6K1 w - - 0 1", True, False),
    # Knight on d5 defended by e4 but attacked by the c6 pawn: loses a piece
    # for a pawn. Old: 1 vs 1, not hung.
    (["Nd5"], "6k1/5ppp/2p5/8/4P3/2N5/5PPP/6K1 w - - 0 1", True, True),
    # Cases the old heuristic already got right and must stay right:
    # undefended knight attacked by a bishop,
    (["Nd5"], "6k1/1b3ppp/8/8/8/2N5/5PPP/6K1 w - - 0 1", True, True),
    # defended knight attacked by a knight (even trade).
    (["Nd5"], "6k1/5ppp/8/2n5/4P3/2N5/5PPP/6K1 w - - 0 1", True, False),
    # Black side: knight on e4 attacked by the d3 pawn, defended by d5.
    (["Ne4"], "6k1/5ppp/8/3p4/8/2nP4/5PPP/6K1 b - - 0 1", False, True),
]


def _is_hung(fen_before: str | None, fen_after: str, uci: str | None, user_white: bool) -> bool:
    """The detector's reading of the stored value."""
    loss = hung_piece.hung_piece_loss(fen_before, fen_after, uci, user_white)
    return loss is not None and loss >= rec.HUNG_MIN_NET_LOSS


@pytest.mark.parametrize("moves,fen,user_white,hung", _HUNG_CASES)
def test_hung_piece_heuristic(moves: list[str], fen: str | None, user_white: bool, hung: bool) -> None:
    before, after = _after(moves, fen)
    assert _is_hung(fen_key(before), fen_key(after), after.peek().uci(), user_white) is hung


def test_captured_value() -> None:
    before, after = _after(["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6"])
    assert hung_piece.captured_value(fen_key(before), after.peek().uci()) == 320
    # Without the capture credit the bishop on c6 is simply lost.
    assert _is_hung(None, fen_key(after), after.peek().uci(), True) is True
    assert hung_piece.captured_value(None, "e2e4") == 0
    assert hung_piece.captured_value(fen_key(chess.Board()), "e2e4") == 0


def test_hung_piece_loss_needs_the_opponent_to_move() -> None:
    _, after = _after(["Nd5"], "6k1/1b3ppp/8/8/8/2N5/5PPP/6K1 w - - 0 1")
    # Judged from Black's side the side to move is the "user": not judged.
    assert hung_piece.hung_piece_loss(None, fen_key(after), "c3d5", False) is None
    assert hung_piece.hung_piece_loss(None, "not a fen", "c3d5", True) is None
    assert hung_piece.hung_piece_loss(None, fen_key(after), "c3d5", True) == 320
