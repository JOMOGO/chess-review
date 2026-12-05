"""Today's 10 (``analytics/practice_daily.py``, the daily endpoints in
``api/practice.py``): the composition of the set, the set staying fixed for
the day, outcomes, the streak of days, and migration 16."""

import json
import random
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path

import chess
import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from chess_review import migrations
from chess_review.analytics import practice_daily
from chess_review.analytics.practice import Candidate, Schedule
from chess_review.analytics.practice_daily import (
    compose,
    day_streak,
    daily_view,
    local_day,
    record_outcome,
    set_completed,
    start_daily,
)
from chess_review.db import Base, async_session
from chess_review.db import engine as app_engine
from chess_review.models import (
    Game,
    GameMove,
    Player,
    PositionEval,
    PracticeAttempt,
    PracticeDailyItem,
    PracticeDailyNoSet,
)

from conftest import make_game, make_player
from test_practice import _app

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
TODAY = date(2026, 3, 1)


# --- the streak ------------------------------------------------------------------

def _d(day: int, month: int = 3) -> date:
    return date(2026, month, day)


def test_streak_counts_consecutive_days_and_a_gap_breaks_it() -> None:
    done = [_d(1), _d(2), _d(4), _d(5), _d(6)]
    s = day_streak(done, _d(6))
    assert (s.current, s.longest, s.today_done) == (3, 3, True)
    # Today not done yet: yesterday's run still stands.
    s = day_streak(done, _d(7))
    assert (s.current, s.longest, s.today_done) == (3, 3, False)
    # One missed day (the 7th) breaks it; the longest run stays.
    s = day_streak(done, _d(8))
    assert (s.current, s.longest) == (0, 3)
    # A one-day gap in the middle: 1-2, then 4-6.
    assert day_streak([_d(1), _d(2), _d(4)], _d(4)).current == 1
    assert day_streak([], _d(4)) == practice_daily.Streak(0, 0, False)
    # Days after today (a clock set back) are left out.
    assert day_streak([_d(9)], _d(8)) == practice_daily.Streak(0, 0, False)


class _Amsterdam2026(tzinfo):
    """Central European time for 2026: summer time from 29 March 01:00 UTC
    to 25 October 01:00 UTC (no tz database on Windows without tzdata)."""

    START = datetime(2026, 3, 29, 1, 0)
    END = datetime(2026, 10, 25, 1, 0)

    def _offset_at_utc(self, utc: datetime) -> timedelta:
        return timedelta(hours=2 if self.START <= utc < self.END else 1)

    def fromutc(self, dt: datetime) -> datetime:
        utc = dt.replace(tzinfo=None)
        return (utc + self._offset_at_utc(utc)).replace(tzinfo=self)

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(hours=1)
        return self._offset_at_utc(dt.replace(tzinfo=None) - timedelta(hours=1))

    def dst(self, dt: datetime | None) -> timedelta:
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt: datetime | None) -> str:
        return "CEST" if self.dst(dt) else "CET"


AMS = _Amsterdam2026()


def _utc(y: int, mo: int, d: int, h: int, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


def test_local_day_around_midnight() -> None:
    # 23:59 and 00:01 local time (CET, UTC+1) are different days.
    assert local_day(_utc(2026, 3, 1, 22, 59), AMS) == _d(1)
    assert local_day(_utc(2026, 3, 1, 23, 1), AMS) == _d(2)
    # A naive time is taken as UTC.
    assert local_day(datetime(2026, 3, 1, 23, 1), AMS) == _d(2)


def test_a_set_started_before_midnight_counts_for_its_own_day() -> None:
    # Composed at 23:58 on the 1st (local), finished at 00:03 on the 2nd:
    # the set's day is the 1st, the day it was composed.
    composed_on = local_day(_utc(2026, 3, 1, 22, 58), AMS)
    finished = local_day(_utc(2026, 3, 1, 23, 3), AMS)
    assert (composed_on, finished) == (_d(1), _d(2))
    # Just after midnight the 2nd is today, still open: the streak stands.
    s = day_streak([composed_on], finished)
    assert (s.current, s.today_done) == (1, False)
    # Finishing the 2nd's own set makes it two.
    assert day_streak([composed_on, _d(2)], _d(2)).current == 2


def test_streak_across_daylight_saving_changes() -> None:
    # Spring: Sunday 29 March has 23 hours. Sets done at 21:30 local on the
    # 28th (CET), the 29th and the 30th (CEST) are three days in a row,
    # although only 23 hours lie between the first two.
    times = [_utc(2026, 3, 28, 20, 30), _utc(2026, 3, 29, 19, 30), _utc(2026, 3, 30, 19, 30)]
    assert times[1] - times[0] == timedelta(hours=23)
    days = [local_day(t, AMS) for t in times]
    assert days == [_d(28), _d(29), _d(30)]
    assert day_streak(days, _d(30)).current == 3
    # Autumn: Sunday 25 October has 25 hours; 00:10 local on the 25th and
    # 23:50 local on the 25th are the same day although 24h40m apart.
    early, late = _utc(2026, 10, 24, 22, 10), _utc(2026, 10, 25, 22, 50)
    assert late - early == timedelta(hours=24, minutes=40)
    assert local_day(early, AMS) == local_day(late, AMS) == _d(25, 10)
    # 23:50 local on the 24th and 00:10 on the 26th: one day (the 25th) between.
    days = [local_day(_utc(2026, 10, 24, 21, 50), AMS), local_day(_utc(2026, 10, 25, 23, 10), AMS)]
    assert days == [_d(24, 10), _d(26, 10)]
    assert day_streak(days, _d(26, 10)).current == 1


def test_a_day_without_a_set_neither_counts_nor_breaks_the_streak() -> None:
    # Done the 1st and 2nd, no set on the 3rd, done the 4th: three in a row.
    s = day_streak([_d(1), _d(2), _d(4)], _d(4), no_set=[_d(3)])
    assert (s.current, s.longest, s.last_broken) == (3, 3, None)
    # Today without a set: yesterday's run stands, today isn't done.
    s = day_streak([_d(1), _d(2)], _d(3), no_set=[_d(3)])
    assert (s.current, s.today_done) == (2, False)
    # Two no-set days in a row bridge as well; tomorrow still open.
    assert day_streak([_d(1), _d(4)], _d(5), no_set=[_d(2), _d(3)]).current == 2
    # A no-set day next to a missed day: the missed day still breaks it.
    s = day_streak([_d(1), _d(4)], _d(4), no_set=[_d(2)])
    assert (s.current, s.longest) == (1, 1)
    assert s.last_broken == practice_daily.BrokenRun(last_day=_d(1), missed_day=_d(3), length=1)
    # A day that counted wins over a no-set mark.
    assert day_streak([_d(1), _d(2)], _d(2), no_set=[_d(2)]).current == 2
    # No-set days alone are no streak.
    assert day_streak([], _d(4), no_set=[_d(2), _d(3)]) == practice_daily.Streak(0, 0, False)


def test_the_run_a_missed_day_ended() -> None:
    # 1-5 done, the 6th missed (the streak ended yesterday), today the 7th open.
    days = [_d(d) for d in range(1, 6)]
    s = day_streak(days, _d(7))
    assert (s.current, s.longest) == (0, 5)
    assert s.last_broken == practice_daily.BrokenRun(last_day=_d(5), missed_day=_d(6), length=5)
    # Today not done yet is no break.
    assert day_streak(days, _d(6)).last_broken is None
    # A later run: the most recent broken one is reported.
    s = day_streak(days + [_d(8), _d(9)], _d(11))
    assert s.last_broken == practice_daily.BrokenRun(last_day=_d(9), missed_day=_d(10), length=2)
    assert (s.current, s.longest) == (0, 5)


def test_week_marks() -> None:
    week = practice_daily.week_marks
    # Gaps, a day without a set, today open; days before the first set are
    # "before", not missed.
    marks = week([_d(4), _d(5), _d(8)], [_d(6)], _d(9), first_day=_d(4))
    assert marks == [
        (_d(3), "before"), (_d(4), "done"), (_d(5), "done"), (_d(6), "no_set"),
        (_d(7), "missed"), (_d(8), "done"), (_d(9), "open"),
    ]
    # Today done; today without a set.
    assert week([_d(9)], [], _d(9), first_day=_d(9))[-1] == (_d(9), "done")
    assert week([], [_d(9)], _d(9), first_day=_d(9))[-1] == (_d(9), "no_set")
    # An empty history: nothing missed, today open.
    assert week([], [], _d(9), first_day=None) == [
        *((_d(d), "before") for d in range(3, 9)), (_d(9), "open"),
    ]
    # Midnight: just before and after it the week ends on another day.
    before = local_day(_utc(2026, 3, 1, 22, 59), AMS)
    after = local_day(_utc(2026, 3, 1, 23, 1), AMS)
    assert week([before], [], before, first_day=before)[-1] == (_d(1), "done")
    assert week([before], [], after, first_day=before)[-2:] == [(_d(1), "done"), (_d(2), "open")]
    # Across the spring daylight-saving change (the 29th has 23 hours):
    # seven calendar days, none doubled or missing.
    marks = week([_d(28), _d(29), _d(30)], [], _d(31), first_day=_d(28))
    assert [d for d, _ in marks] == [_d(d) for d in range(25, 32)]
    assert [s for _, s in marks] == ["before"] * 3 + ["done"] * 3 + ["open"]


def test_when_a_day_counts() -> None:
    assert not set_completed([])
    assert not set_completed([("correct", 1), (None, None)])            # not all done
    assert set_completed([("correct", 1), ("revealed", 3)])
    # Half of them (rounded up) must have had a move played.
    ten_skipped = [("skipped", 0)] * 10
    assert not set_completed(ten_skipped)
    assert not set_completed([("correct", 1)] * 4 + [("skipped", 0)] * 6)
    assert set_completed([("correct", 1)] * 5 + [("skipped", 0)] * 5)
    # Showing the solution without playing a move is not trying.
    assert not set_completed([("revealed", 0)] * 3 + [("solved", 2)] * 2 + [("skipped", 0)] * 5)
    # A short set of three: two tried.
    assert set_completed([("solved", 2), ("revealed", 1), ("skipped", 0)])
    assert not set_completed([("solved", 2), ("skipped", 0), ("skipped", 0)])


# --- composition (pure) ----------------------------------------------------------

_games: dict[str, uuid.UUID] = {}


def _cand(game: str, ply: int, *, phase: str = "middlegame", motifs: tuple[str, ...] = ()) -> Candidate:
    gid = _games.setdefault(game, uuid.uuid4())
    return Candidate(
        move_id=uuid.uuid4(), game_id=gid, ply=ply, fen_key=f"{game}-{ply}",
        played_uci="e2e4", played_san="e4", classification="mistake", cp_loss=150,
        eval_before_cp=0, eval_after_cp=-150, phase=phase, user_color="white",
        played_at=NOW, opening_name=None, eco=None, time_class="blitz", opponent="x",
        opponent_rating=None, best_uci="d2d4", pv="d2d4", motifs=list(motifs),
    )


NEW = Schedule("new", None)


def _again(minutes_ago: int) -> Schedule:
    at = NOW - timedelta(minutes=minutes_ago)
    return Schedule("again", at + timedelta(minutes=10), 1, at, False)


def _review(days_ago: int, *, due: bool = True) -> Schedule:
    at = NOW - timedelta(days=days_ago)
    return Schedule("review", at + timedelta(days=1 if due else 30), 1, at, True)


def _keys(picks: list[practice_daily.Pick]) -> list[str]:
    return [p.candidate.fen_key for p in picks]


def test_compose_order_due_then_focus_then_new() -> None:
    scheduled = [
        (_cand("g1", 3, phase="endgame"), NEW),
        (_cand("g2", 3), _review(2)),
        (_cand("g3", 3), _again(60)),
        (_cand("g4", 3), _review(5)),
        (_cand("g5", 3), _review(1, due=False)),           # not due: never in the set
        (_cand("g6", 3, motifs=("fork",)), NEW),
        (_cand("g7", 3), _again(30)),
        (_cand("g8", 3, motifs=("fork",)), NEW),
        (_cand("g9", 3), NEW),
    ]
    # Forks: 2 of 6 right at once in practice, the weakest group with enough attempts.
    tallies = {"motif:fork": (6, 2), "phase:middlegame": (10, 7), "phase:endgame": (3, 0)}
    picks, focus = compose(scheduled, NOW, tallies)
    assert focus is not None and (focus.group, focus.basis) == ("motif:fork", "practice")
    assert _keys(picks) == [
        "g3-3", "g7-3",            # missed last time, longest overdue first
        "g4-3", "g2-3",            # right last time, interval passed
        "g6-3", "g8-3",            # new, forks
        "g1-3", "g9-3",            # other new, most recent game first
    ]
    assert [p.source for p in picks] == ["again"] * 2 + ["review"] * 2 + ["focus"] * 2 + ["new"] * 2
    assert [p.focus for p in picks if p.source == "focus"] == ["motif:fork", "motif:fork"]


def test_focus_without_enough_practice_is_where_most_errors_are() -> None:
    scheduled = [
        (_cand("a", 3, phase="endgame"), NEW),
        (_cand("b", 3, phase="endgame"), NEW),
        (_cand("c", 3, phase="opening", motifs=("pin",)), NEW),
        (_cand("d", 3, phase="endgame"), _review(2)),
    ]
    # Too few attempts anywhere (fewer than FOCUS_MIN_ATTEMPTS).
    picks, focus = compose(scheduled, NOW, {"motif:pin": (2, 0)})
    assert focus is not None and (focus.group, focus.basis, focus.positions) == ("phase:endgame", "games", 3)
    assert _keys(picks) == ["d-3", "a-3", "b-3", "c-3"]


def test_focus_skips_a_weak_group_without_new_positions() -> None:
    scheduled = [
        (_cand("a", 3, motifs=("pin",)), _review(2)),
        (_cand("b", 3, phase="endgame"), NEW),
    ]
    tallies = {"motif:pin": (8, 0), "phase:endgame": (8, 4), "phase:middlegame": (8, 6)}
    _, focus = compose(scheduled, NOW, tallies)
    assert focus is not None and focus.group == "phase:endgame"


def test_compose_spreads_over_games() -> None:
    # One game with twelve errors and three games with one each.
    big = [(_cand("big", ply), NEW) for ply in range(3, 27, 2)]
    small = [(_cand(f"s{i}", 3), NEW) for i in range(3)]
    picks, _ = compose(big[:6] + small + big[6:], NOW, {})
    assert len(picks) == 10
    per_game = Counter(p.candidate.game_id for p in picks)
    # Two from the big game first, then the small ones; only then more of
    # the big game, as there are not enough other games.
    assert per_game[_games["big"]] == 7
    assert _keys(picks)[:5] == ["big-3", "big-5", "s0-3", "s1-3", "s2-3"]
    # With enough other games, no game gives more than two.
    many = [(_cand(f"m{i}", 3), NEW) for i in range(10)]
    picks, _ = compose(big + many, NOW, {})
    assert max(Counter(p.candidate.game_id for p in picks).values()) == 2
    # Ten due positions from one game still make a set of ten.
    picks, _ = compose([(_cand("one", p), _again(60)) for p in range(3, 23, 2)], NOW, {})
    assert len(picks) == 10


def test_focus_gets_at_most_half_of_the_open_places() -> None:
    # Two due positions leave eight places: at most four for the focus
    # group (endgame, the weakest in practice), although it has eight new.
    due = [(_cand(f"d{i}", 3), _again(60 - i)) for i in range(2)]
    endgame = [(_cand(f"e{i}", 3, phase="endgame"), NEW) for i in range(8)]
    other = [(_cand(f"o{i}", 3, phase="opening"), NEW) for i in range(8)]
    tallies = {"phase:endgame": (6, 1), "phase:opening": (6, 5), "phase:middlegame": (6, 4)}
    picks, focus = compose(due + endgame + other, NOW, tallies)
    assert focus is not None and focus.group == "phase:endgame"
    assert [p.source for p in picks] == ["again"] * 2 + ["focus"] * 4 + ["new"] * 4
    # Seven open places: four (rounded up).
    picks, _ = compose(due[:1] + [(_cand("r", 3), _review(2))] + due[1:] + endgame + other, NOW, tallies)
    assert Counter(p.source for p in picks)["focus"] == 4
    # Not enough other positions: the focus group fills the set after all.
    picks, _ = compose(endgame + other[:2], NOW, tallies)
    assert len(picks) == 10 and Counter(p.source for p in picks) == {"focus": 8, "new": 2}
    assert [p.source for p in picks][:5] == ["focus"] * 5


def test_other_new_positions_are_spread_over_phases_and_motifs() -> None:
    # No practice history: the middlegame has the most errors and is the
    # focus (half the set); the rest alternates between the phases least in
    # the set, a position with a motif first, the rarest motif first.
    middle = [(_cand(f"m{i}", 3), NEW) for i in range(8)]
    opening = [
        (_cand("o1", 3, phase="opening"), NEW),
        (_cand("o2", 3, phase="opening", motifs=("fork",)), NEW),
        (_cand("o3", 3, phase="opening", motifs=("pin",)), NEW),
        (_cand("o4", 3, phase="opening"), NEW),
    ]
    endgame = [
        (_cand("e1", 3, phase="endgame"), NEW),
        (_cand("e2", 3, phase="endgame", motifs=("fork",)), NEW),
        (_cand("e3", 3, phase="endgame"), NEW),
    ]
    picks, focus = compose(middle + opening + endgame, NOW, {})
    assert focus is not None and (focus.group, focus.basis) == ("phase:middlegame", "games")
    assert _keys(picks) == [
        "m0-3", "m1-3", "m2-3", "m3-3", "m4-3",
        "o2-3", "e2-3", "o3-3", "e1-3", "o1-3",
    ]
    assert Counter(p.candidate.phase for p in picks) == {"middlegame": 5, "opening": 3, "endgame": 2}


def test_spread_keeps_two_per_game() -> None:
    # One opening game with four errors, one endgame game with one: the
    # opening game gives two, the others come from the rest.
    picks, _ = compose(
        [(_cand("mid", p), NEW) for p in (3, 5)]
        + [(_cand("op", p, phase="opening"), NEW) for p in (3, 5, 7, 9)]
        + [(_cand("end", 3, phase="endgame"), NEW)],
        NOW, {}, size=5,
    )
    assert max(Counter(p.candidate.game_id for p in picks).values()) == 2
    assert Counter(p.candidate.phase for p in picks) == {"middlegame": 2, "opening": 2, "endgame": 1}


def test_focus_with_practice_history_takes_the_weaker_of_phase_and_motif() -> None:
    scheduled = [
        (_cand("a", 3, phase="endgame"), NEW),
        (_cand("b", 3, motifs=("fork",)), NEW),
    ]
    # The weakest phase (endgame, 0 of 5) is weaker than the weakest motif.
    tallies = {"phase:endgame": (5, 0), "phase:middlegame": (9, 6), "motif:fork": (6, 2)}
    _, focus = compose(scheduled, NOW, tallies)
    assert focus is not None and (focus.group, focus.basis) == ("phase:endgame", "practice")
    # And the other way round.
    tallies["phase:endgame"] = (5, 4)
    _, focus = compose(scheduled, NOW, tallies)
    assert focus is not None and focus.group == "motif:fork"
    # Too few attempts everywhere: the phase with the most errors, never a
    # motif, however many forks there are.
    many_forks = [(_cand(f"f{i}", 3, phase="opening", motifs=("fork",)), NEW) for i in range(3)]
    _, focus = compose(many_forks + [(_cand(f"m{i}", 3), NEW) for i in range(4)], NOW, {})
    assert focus is not None and focus.group == "phase:middlegame"


def test_compose_with_few_or_no_positions() -> None:
    picks, focus = compose([(_cand("x", 3), NEW)], NOW, {})
    assert len(picks) == 1
    picks, focus = compose([(_cand("y", 3), _review(1, due=False))], NOW, {})
    assert picks == [] and focus is None


# --- stored sets -------------------------------------------------------------------

def _random_sans(seed: int, plies: int = 16) -> list[str]:
    rng = random.Random(seed)
    board = chess.Board()
    out: list[str] = []
    for _ in range(plies):
        moves = sorted(board.legal_moves, key=lambda m: m.uci())
        if not moves:
            break
        move = rng.choice(moves)
        out.append(board.san(move))
        board.push(move)
    return out


async def _errors_game(
    session: AsyncSession,
    player: Player,
    seed: int,
    plies: list[int],
    *,
    played_at: datetime | None = None,
) -> Game:
    """An analysed game (made-up moves) with a mistake by the user (White)
    at each of ``plies``; the stored best move is another legal move."""
    sans = _random_sans(seed)
    game = await make_game(
        session, player, sans, analyzed=True,
        played_at=played_at or datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(hours=seed),
    )
    moves = (await session.execute(
        select(GameMove).where(GameMove.game_id == game.id).order_by(GameMove.ply)
    )).scalars().all()
    board = chess.Board()
    for m in moves:
        m.classification, m.cp_loss, m.phase = "best", 0, "middlegame"
        m.eval_before_cp = m.eval_after_cp = 0
        if m.ply in plies:
            m.classification, m.cp_loss = "mistake", 150
            m.eval_after_cp = -150
            best = next(x for x in sorted(board.legal_moves, key=lambda x: x.uci()) if x.uci() != m.uci)
            session.add(PositionEval(
                position_id=m.position_before_id, engine="stockfish-18", depth=20, eval_cp=0,
                eval_mate=None, best_move_uci=best.uci(), pv=best.uci(),
                computed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            ))
        board.push_uci(m.uci)
    await session.flush()
    return game


async def _set_keys(day: date = TODAY) -> list[tuple[str, int]]:
    async with async_session() as s:
        view = await daily_view(s, PLAYER_ID[0], day, today=day, now=NOW)
    return [(i["item"]["game_id"], i["item"]["ply"]) for i in view["items"]]


PLAYER_ID: list[uuid.UUID] = []


@pytest.fixture
async def player(app_db: None) -> Player:
    async with async_session() as s:
        p = await make_player(s)
        await s.commit()
    PLAYER_ID[:] = [p.id]
    return p


async def test_set_is_fixed_for_the_day_and_survives_a_restart(player: Player) -> None:
    async with async_session() as s:
        for seed in range(1, 7):
            await _errors_game(s, player, seed, [3, 5])
        await s.commit()

    async with async_session() as s:
        view = await daily_view(s, player.id, TODAY, today=TODAY, now=NOW)
        assert (view["started"], view["available"], view["items"]) == (False, 10, [])
        # Reading never composes.
        assert (await s.execute(select(PracticeDailyItem))).first() is None
        assert await start_daily(s, player.id, TODAY, now=NOW)
    first = await _set_keys()
    assert len(first) == 10
    assert len({g for g, _ in first}) >= 5   # at most two per game

    # More errors and attempts arrive; a second start changes nothing.
    async with async_session() as s:
        await _errors_game(s, player, 99, [3, 5, 7], played_at=datetime(2026, 2, 1, tzinfo=timezone.utc))
        g, ply = first[0]
        row = (await s.execute(
            select(PracticeDailyItem).where(PracticeDailyItem.position == 1)
        )).scalar_one()
        s.add(PracticeAttempt(
            player_id=player.id, game_id=uuid.UUID(g), ply=ply, fen_key=row.fen_key,
            correct=True, tries=1, solved=True, hint_used=False, attempted_at=NOW,
        ))
        await s.commit()
        assert await start_daily(s, player.id, TODAY, now=NOW + timedelta(hours=1))
    assert await _set_keys() == first

    # "Restart": every pooled connection closed, a fresh session.
    await app_engine.dispose()
    assert await _set_keys() == first
    async with async_session() as s:
        assert (await s.execute(select(PracticeDailyItem.id))).all().__len__() == 10

    # The next day has its own set (not yet composed).
    async with async_session() as s:
        tomorrow = await daily_view(s, player.id, TODAY + timedelta(days=1), today=TODAY + timedelta(days=1), now=NOW)
    assert tomorrow["started"] is False and tomorrow["available"] == 10


async def test_a_short_set_and_nothing_available(player: Player) -> None:
    async with async_session() as s:
        game = await _errors_game(s, player, 3, [3, 5, 7])
        await s.commit()
        assert await start_daily(s, player.id, TODAY, now=NOW)
        view = await daily_view(s, player.id, TODAY, today=TODAY, now=NOW)
    # Three positions from one game: the cap of two per game gives way.
    assert len(view["items"]) == 3 and view["size"] == 10 and view["min_tried"] == 2
    assert {i["item"]["game_id"] for i in view["items"]} == {str(game.id)}

    # Practise all three right: nothing is due tomorrow; the page says when.
    async with async_session() as s:
        for item in view["items"]:
            await record_outcome(s, player.id, uuid.UUID(item["id"]), outcome="correct",
                                 tries=1, hint_used=False, now=NOW)
        tomorrow = TODAY + timedelta(days=1)
        later = NOW + timedelta(hours=12)
        empty = await daily_view(s, player.id, tomorrow, today=tomorrow, now=later)
        assert await start_daily(s, player.id, tomorrow, now=later) is False
    assert empty["available"] == 0 and empty["total"] == 3
    assert empty["next_due_at"] == (NOW + timedelta(days=1)).isoformat()


async def test_outcomes_and_the_attempts_they_store(player: Player) -> None:
    async with async_session() as s:
        for seed in (1, 2):
            await _errors_game(s, player, seed, [3, 5])
        await s.commit()
        await start_daily(s, player.id, TODAY, now=NOW)
        rows = (await s.execute(
            select(PracticeDailyItem).order_by(PracticeDailyItem.position)
        )).scalars().all()
        ids = [r.id for r in rows]

        await record_outcome(s, player.id, ids[0], outcome="correct", tries=1, hint_used=False, now=NOW)
        # Only the first outcome counts.
        await record_outcome(s, player.id, ids[0], outcome="revealed", tries=3, hint_used=True, now=NOW)
        # A skip stores no attempt, and a skipped position may still be done.
        await record_outcome(s, player.id, ids[1], outcome="skipped", tries=0, hint_used=False, now=NOW)
        assert len((await s.execute(select(PracticeAttempt))).all()) == 1
        await record_outcome(s, player.id, ids[1], outcome="solved", tries=2, hint_used=True, now=NOW)
        await record_outcome(s, player.id, ids[2], outcome="skipped", tries=0, hint_used=False, now=NOW)
        # Someone else's player id.
        assert await record_outcome(s, uuid.uuid4(), ids[3], outcome="correct", tries=1,
                                    hint_used=False, now=NOW) is None

        view = await daily_view(s, player.id, TODAY, today=TODAY, now=NOW)
        attempts = (await s.execute(
            select(PracticeAttempt.correct, PracticeAttempt.solved, PracticeAttempt.tries,
                   PracticeAttempt.hint_used).order_by(PracticeAttempt.tries)
        )).all()
    assert [i["outcome"] for i in view["items"]] == ["correct", "solved", "skipped", None]
    assert (view["done"], view["tried"], view["first_try"], view["completed"]) == (3, 2, 1, False)
    assert [tuple(a) for a in attempts] == [(True, True, 1, False), (False, True, 2, True)]
    streak = {k: view["streak"][k] for k in ("current", "longest", "today_done", "last_broken")}
    assert streak == {"current": 0, "longest": 0, "today_done": False, "last_broken": None}
    # Started today, not counted yet: open (the days before it: before the first set).
    assert [m["state"] for m in view["streak"]["week"]] == ["before"] * 6 + ["open"]

    async with async_session() as s:
        await record_outcome(s, player.id, ids[3], outcome="revealed", tries=1, hint_used=True, now=NOW)
        view = await daily_view(s, player.id, TODAY, today=TODAY, now=NOW)
    assert view["completed"] is True
    streak = {k: view["streak"][k] for k in ("current", "longest", "today_done")}
    assert streak == {"current": 1, "longest": 1, "today_done": True}
    assert view["streak"]["week"][-1] == {"day": "2026-03-01", "state": "done"}


async def test_a_game_reset_for_reanalysis_does_not_break_the_set(player: Player) -> None:
    async with async_session() as s:
        game = await _errors_game(s, player, 5, [3, 5])
        await s.commit()
        await start_daily(s, player.id, TODAY, now=NOW)
    before = await _set_keys()
    async with app_engine.begin() as conn:
        await migrations._reset_games(conn, [game.id])

    async with async_session() as s:
        view = await daily_view(s, player.id, TODAY, today=TODAY, now=NOW)
    # Same positions, the puzzle as it was served (the game no longer has
    # any practice candidates).
    assert [(i["item"]["game_id"], i["item"]["ply"]) for i in view["items"]] == before
    item = view["items"][0]
    assert item["item"]["best"]["uci"] and item["item"]["played"]["uci"]

    app = _app(None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        resp = await c.post("/api/practice/check", json={
            "game_id": item["item"]["game_id"], "ply": item["item"]["ply"],
            "move": item["item"]["best"]["uci"],
        })
        assert resp.status_code == 200 and resp.json()["correct"] is True
        resp = await c.put(f"/api/players/{player.id}/practice/daily/items/{item['id']}", json={
            "outcome": "correct", "tries": 1,
        })
        assert resp.status_code == 200, resp.text
        assert resp.json()["items"][0]["outcome"] == "correct"


async def test_daily_endpoints(player: Player, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(practice_daily, "local_day", lambda *a, **k: TODAY)
    async with async_session() as s:
        for seed in (1, 2, 3):
            await _errors_game(s, player, seed, [3])
        await s.commit()
    app = _app(None)
    base = f"/api/players/{player.id}/practice/daily"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        body = (await c.get(base)).json()
        assert (body["day"], body["started"], body["available"]) == ("2026-03-01", False, 3)
        assert body["engine_check"] is False
        started = (await c.post(base)).json()
        assert started["started"] is True and len(started["items"]) == 3
        assert (await c.post(base)).json()["items"] == started["items"]
        assert (await c.get(base)).json()["items"] == started["items"]
        first = started["items"][0]
        # All in the middlegame, no practice yet: the phase with the most errors.
        assert (first["source"], first["focus"], first["position"]) == ("focus", "phase:middlegame", 1)
        assert started["focus"] == {"kind": "phase", "key": "middlegame", "basis": None}
        assert body["focus"]["basis"] == "games" and body["focus"]["positions"] == 3
        assert first["item"]["played"]["uci"] and first["item"]["best"]["uci"] != first["item"]["played"]["uci"]

        url = f"{base}/items/{first['id']}"
        assert (await c.put(url, json={"outcome": "nope", "tries": 1})).status_code == 422
        assert (await c.put(url, json={"outcome": "correct", "tries": 99})).status_code == 422
        assert (await c.put(f"{base}/items/{uuid.uuid4()}", json={"outcome": "correct", "tries": 1})).status_code == 404
        other = f"/api/players/{uuid.uuid4()}/practice/daily/items/{first['id']}"
        assert (await c.put(other, json={"outcome": "correct", "tries": 1})).status_code == 404
        for item in started["items"]:
            body = (await c.put(f"{base}/items/{item['id']}", json={"outcome": "solved", "tries": 2})).json()
        assert body["completed"] is True and body["streak"]["current"] == 1
        progress = (await c.get(f"/api/players/{player.id}/practice/progress")).json()
        assert progress["attempts"] == 3


async def test_two_starts_at_once_make_one_set(
    player: Player, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with async_session() as s:
        await _errors_game(s, player, 7, [3, 5])
        await s.commit()
    # The second start looked before the first one stored its set, so it
    # composes too; the unique index keeps the first.
    real = practice_daily._set_rows
    looks = Counter[str]()

    async def stale_first_look(session: AsyncSession, pid: uuid.UUID, day: date) -> list[PracticeDailyItem]:
        looks["n"] += 1
        return [] if looks["n"] == 2 else await real(session, pid, day)

    monkeypatch.setattr(practice_daily, "_set_rows", stale_first_look)
    async with async_session() as a, async_session() as b:
        assert await start_daily(a, player.id, TODAY, now=NOW)
        assert await start_daily(b, player.id, TODAY, now=NOW + timedelta(minutes=1))
    assert looks["n"] == 2
    async with async_session() as s:
        rows = (await s.execute(select(PracticeDailyItem))).scalars().all()
    assert sorted(r.position for r in rows) == [1, 2]
    assert all(json.loads(r.item)["fen"] for r in rows)


# --- days without a set ----------------------------------------------------------

async def test_a_day_without_a_set_is_noted_and_does_not_break_the_streak(
    player: Player, monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = {"today": TODAY}
    monkeypatch.setattr(practice_daily, "local_day", lambda *a, **k: day["today"])
    app = _app(None)
    base = f"/api/players/{player.id}/practice/daily"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        # No positions at all: today is noted as a day without a set.
        body = (await c.get(base)).json()
        assert (body["started"], body["available"]) == (False, 0)
        assert body["streak"]["week"][-1] == {"day": "2026-03-01", "state": "no_set"}
        assert (await c.post(base)).json()["started"] is False
        async with async_session() as s:
            assert [r.day for r in (await s.execute(select(PracticeDailyNoSet))).scalars()] == ["2026-03-01"]

        # The next day positions came up: the set is done, the 1st stays a
        # day without a set (no break) and the 2nd counts.
        day["today"] = TODAY + timedelta(days=1)
        async with async_session() as s:
            await _errors_game(s, player, 1, [3])
            await s.commit()
        started = (await c.post(base)).json()
        for item in started["items"]:
            body = (await c.put(f"{base}/items/{item['id']}", json={"outcome": "solved", "tries": 2})).json()
        assert body["completed"] is True and body["streak"]["current"] == 1
        assert [m["state"] for m in body["streak"]["week"][-2:]] == ["no_set", "done"]

    # Later the same day positions come up after an empty look: the mark goes.
    async with async_session() as s:
        third = TODAY + timedelta(days=2)
        assert await practice_daily.note_no_set(s, player.id, third, True) is True
        assert await practice_daily.note_no_set(s, player.id, third, True) is False
        assert await practice_daily.note_no_set(s, player.id, third, False) is True
        days = [r.day for r in (await s.execute(select(PracticeDailyNoSet))).scalars()]
    assert days == ["2026-03-01"]


async def test_a_started_set_overrides_a_no_set_mark(player: Player) -> None:
    async with async_session() as s:
        await _errors_game(s, player, 2, [3])
        await s.commit()
        # Noted empty in the morning; later a set was started and left undone.
        await practice_daily.note_no_set(s, player.id, TODAY, True)
        assert await start_daily(s, player.id, TODAY, now=NOW)
        tomorrow = TODAY + timedelta(days=1)
        view = await daily_view(s, player.id, tomorrow, today=tomorrow, now=NOW)
    assert [m["state"] for m in view["streak"]["week"][-2:]] == ["missed", "open"]


# --- migration 16 ------------------------------------------------------------------

async def test_step16_creates_the_daily_table_on_an_older_database(app_db: None) -> None:
    async with app_engine.begin() as conn:
        await conn.execute(text("DROP TABLE practice_daily_items"))
        await conn.execute(text("PRAGMA user_version = 15"))
    assert await migrations.run_migrations(app_engine) == migrations.LATEST_VERSION
    async with app_engine.connect() as conn:
        cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(practice_daily_items)"))).all()}
        indexes = set((await conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'practice_daily_items'"
        ))).scalars().all())
    assert {"player_id", "day", "position", "game_id", "ply", "fen_key", "source", "focus",
            "item", "outcome", "tries", "finished_at", "created_at"} <= cols
    assert "ux_practice_daily_player_day_pos" in indexes
    # The ORM writes to the table the step made.
    async with async_session() as s:
        p = await make_player(s)
        await _errors_game(s, p, 1, [3])
        await s.commit()
        assert await start_daily(s, p.id, TODAY, now=NOW)


async def test_step16_is_a_noop_on_a_fresh_database(tmp_path: Path) -> None:
    eng = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "fresh.db").as_posix())
    try:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with eng.begin() as conn:
            assert await migrations._step16_add_practice_daily_items_table(conn) == "table already present"
        # An empty database (no tables at all) goes through every step.
        empty = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "empty.db").as_posix())
        try:
            async with empty.begin() as conn:
                assert await migrations._step16_add_practice_daily_items_table(conn) == "table created"
        finally:
            await empty.dispose()
    finally:
        await eng.dispose()


# --- migration 17 ------------------------------------------------------------------

async def test_step17_creates_the_no_set_table_on_an_older_database(app_db: None) -> None:
    async with app_engine.begin() as conn:
        await conn.execute(text("DROP TABLE practice_daily_no_set"))
        await conn.execute(text("PRAGMA user_version = 16"))
    assert await migrations.run_migrations(app_engine) == migrations.LATEST_VERSION == 17
    async with app_engine.connect() as conn:
        cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(practice_daily_no_set)"))).all()}
    assert cols == {"player_id", "day", "created_at"}
    # The ORM writes to the table the step made.
    async with async_session() as s:
        p = await make_player(s)
        await s.commit()
        assert await practice_daily.note_no_set(s, p.id, TODAY, True)
        assert [r.day for r in (await s.execute(select(PracticeDailyNoSet))).scalars()] == ["2026-03-01"]


async def test_step17_is_a_noop_on_a_fresh_database(tmp_path: Path) -> None:
    eng = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "fresh.db").as_posix())
    try:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with eng.begin() as conn:
            assert await migrations._step17_add_practice_daily_no_set_table(conn) == "table already present"
    finally:
        await eng.dispose()
