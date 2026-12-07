"""Progress over time for one practice group: how practising it went, and
how often that kind of error happened in your games, before and since you
started practising it.

**A group** is what the Practice page tallies: a tactical motif (``fork``,
``pin``, ...) or a phase (``opening``, ``middlegame``, ``endgame``). An
attempt belongs to a group through the move it was made on, as the analysis
has that move now (``practice_progress`` does the same): the move's phase,
and the motifs tagged on it. A re-classification can change that (a move
regraded as an inaccuracy loses its motifs; a game reset for re-analysis has
no phase and no motifs until it is analysed again), so a group's attempts,
and the first one, follow the current analysis.

**Practice, per period**: the attempts in the group and how many were right
with the first move (no second try, no hint). Attempts include repeats of
the same positions, and on days without the engine only the stored best
move counted as right.

**Your games, per period** (analysed games of every account and every
tempo, dated by ``played_at``; nothing here reads a rating):

* a phase: your mistakes, blunders and misses in that phase per 100 of your
  graded moves in that phase;
* a motif: your mistakes, blunders and misses tagged with that motif per
  100 games. The analysis only tags a motif on your errors, so there is no
  count of the chances you had to see one; the denominator is games played.

**Before and since.** *Since* runs from the first attempt in the group to
now. *Before* is the same number of days before the first attempt, at least
``MIN_LOOKBACK`` (four weeks), and starts no earlier than your first
analysed game. A game counts on the side its ``played_at`` falls on, also a
game you were playing when the first attempt was made; a daily game's
``played_at`` is when it ended. With fewer than
``MIN_GAMES`` analysed games on either side there is no direction, only the
counts. With enough, the direction is descriptive (``RATE_SAME_WITHIN``
decides "about the same"); there is no significance test, and games change
for many reasons.

**Periods** are calendar weeks (Monday first) or calendar months of the
PC's local time (``tz`` in tests), chosen from the span of the chart: the
before and since windows, at least ``MIN_CHART_SPAN``; weeks up to
``MAX_WEEKS_SPAN``, months beyond that, at most ``MAX_MONTHS`` of them. A
period without games has no rate (``None``), never 0; one without attempts
has no share.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any, Literal

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.practice import PRACTICE_CLASSES
from chess_review.models import Game, GameMove, MoveTactic, PracticeAttempt

GroupKind = Literal["motif", "phase"]

# Fewer analysed games than this on either side: counts only, no direction.
MIN_GAMES = 20
# "Before" covers as many days as have passed since the first attempt, at
# least this many.
MIN_LOOKBACK = timedelta(days=28)
# The charts cover the before and since windows, and at least this much.
MIN_CHART_SPAN = timedelta(weeks=12)
# Weeks up to this span (about 27 bars), months beyond it.
MAX_WEEKS_SPAN = timedelta(weeks=26)
# The charts never show more months than this (the newest ones).
MAX_MONTHS = 48
# Rates within this share of the "before" rate are "about the same".
RATE_SAME_WITHIN = 0.15
PER = 100


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def _local_date(ts: datetime, tz: tzinfo | None) -> date:
    """The calendar day of ``ts`` in ``tz`` (None: the PC's local time)."""
    return _aware(ts).astimezone(tz).date()


def _local_midnight(d: date, tz: tzinfo | None) -> datetime:
    """The start of local day ``d`` as a UTC moment."""
    if tz is None:
        return datetime.combine(d, time()).astimezone(timezone.utc)
    return datetime.combine(d, time(), tzinfo=tz).astimezone(timezone.utc)


def period_start(d: date, unit: str) -> date:
    """The first day of the calendar week (Monday) or month holding ``d``."""
    if unit == "week":
        return d - timedelta(days=d.weekday())
    return d.replace(day=1)


def _next_period(d: date, unit: str) -> date:
    if unit == "week":
        return d + timedelta(days=7)
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def _months_back(d: date, n: int) -> date:
    """The first of the month ``n`` months before the month of ``d``."""
    index = d.year * 12 + (d.month - 1) - n
    return date(index // 12, index % 12 + 1, 1)


def choose_unit(span: timedelta) -> str:
    return "week" if span <= MAX_WEEKS_SPAN else "month"


@dataclass
class _Side:
    games: int = 0
    moves: int = 0
    errors: int = 0


def _rate(errors: int, base: int) -> float | None:
    return round(PER * errors / base, 2) if base else None


def direction(before: float | None, since: float | None) -> str | None:
    """``lower``, ``higher`` or ``same`` for two rates (descriptive)."""
    if before is None or since is None:
        return None
    if before == 0:
        return "same" if since == 0 else "higher"
    change = (since - before) / before
    if abs(change) < RATE_SAME_WITHIN:
        return "same"
    return "lower" if change < 0 else "higher"


async def _group_attempts(
    session: AsyncSession, player_id: uuid.UUID, kind: GroupKind, key: str,
) -> list[tuple[datetime, bool, str]]:
    """``(attempted_at, right at once, fen_key)`` of every attempt in the
    group, through the move as the analysis has it now."""
    query = (
        select(PracticeAttempt.attempted_at, PracticeAttempt.correct, PracticeAttempt.fen_key)
        .join(GameMove, and_(
            GameMove.game_id == PracticeAttempt.game_id, GameMove.ply == PracticeAttempt.ply,
        ))
        .where(PracticeAttempt.player_id == player_id)
    )
    if kind == "phase":
        query = query.where(GameMove.phase == key)
    else:
        query = query.join(MoveTactic, and_(
            MoveTactic.game_move_id == GameMove.id, MoveTactic.motif == key,
        ))
    rows = (await session.execute(query)).all()
    return [(_aware(at), bool(correct), fen) for at, correct, fen in rows]


async def _game_rows(
    session: AsyncSession, player_id: uuid.UUID, kind: GroupKind, key: str, start: datetime,
) -> list[tuple[datetime, int, int]]:
    """``(played_at, moves, errors)`` per analysed game played from
    ``start`` on: for a phase your graded moves and errors in it, for a
    motif 0 and your errors tagged with it."""
    games = (await session.execute(
        select(Game.id, Game.played_at).where(
            Game.player_id == player_id,
            Game.analyzed_at.isnot(None),
            Game.played_at >= start,
        )
    )).all()
    if not games:
        return []
    moves: dict[uuid.UUID, int] = {}
    errors: dict[uuid.UUID, int] = {}
    in_window = and_(
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        Game.played_at >= start,
        GameMove.is_user_move.is_(True),
    )
    is_error = GameMove.classification.in_(PRACTICE_CLASSES)
    if kind == "phase":
        rows = (await session.execute(
            select(
                GameMove.game_id,
                func.count(GameMove.id),
                func.sum(case((is_error, 1), else_=0)),
            )
            .join(Game, Game.id == GameMove.game_id)
            .where(in_window, GameMove.phase == key, GameMove.classification.isnot(None))
            .group_by(GameMove.game_id)
        )).all()
        for game_id, n, e in rows:
            moves[game_id] = int(n)
            errors[game_id] = int(e or 0)
    else:
        rows = (await session.execute(
            select(GameMove.game_id, func.count(MoveTactic.id))
            .join(GameMove, GameMove.id == MoveTactic.game_move_id)
            .join(Game, Game.id == GameMove.game_id)
            .where(in_window, MoveTactic.motif == key, is_error)
            .group_by(GameMove.game_id)
        )).all()
        for game_id, n in rows:
            errors[game_id] = int(n)
    return [
        (_aware(played_at), moves.get(game_id, 0), errors.get(game_id, 0))
        for game_id, played_at in games
    ]


async def _first_game_at(session: AsyncSession, player_id: uuid.UUID) -> datetime | None:
    first = (await session.execute(
        select(func.min(Game.played_at)).where(
            Game.player_id == player_id, Game.analyzed_at.isnot(None),
        )
    )).scalar_one_or_none()
    return _aware(first) if first is not None else None


def _side_out(side: _Side, kind: GroupKind, start: datetime, end: datetime) -> dict[str, Any]:
    base = side.moves if kind == "phase" else side.games
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "games": side.games,
        "moves": side.moves if kind == "phase" else None,
        "errors": side.errors,
        "rate": _rate(side.errors, base),
    }


async def group_over_time(
    session: AsyncSession,
    player_id: uuid.UUID,
    kind: GroupKind,
    key: str,
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    """One group over time (see the module docstring): the period series of
    practice and of your games, and the before/since comparison. A group
    without attempts answers ``practised: false`` and nothing else."""
    now = _aware(now or datetime.now(timezone.utc))
    out: dict[str, Any] = {
        "kind": kind, "key": key, "practised": False,
        "rate_of": "moves" if kind == "phase" else "games", "per": PER,
        "min_games": MIN_GAMES,
        "first_attempt_at": None, "first_period": None, "unit": None, "periods": [],
        "practice": {"attempts": 0, "correct": 0, "share": None, "positions": 0},
        "comparison": None,
    }
    attempts = [a for a in await _group_attempts(session, player_id, kind, key) if a[0] <= now]
    if not attempts:
        return out
    first = min(a[0] for a in attempts)

    # The comparison windows.
    since_span = now - first
    lookback = max(since_span, MIN_LOOKBACK)
    before_start = first - lookback
    first_game = await _first_game_at(session, player_id)
    from_first_game = first_game is not None and first_game > before_start
    if first_game is not None and from_first_game:
        before_start = min(first_game, first)

    # The chart's periods.
    chart_from = min(before_start, now - MIN_CHART_SPAN)
    unit = choose_unit(now - chart_from)
    last = period_start(_local_date(now, tz), unit)
    start_day = period_start(_local_date(chart_from, tz), unit)
    if unit == "month":
        start_day = max(start_day, _months_back(last, MAX_MONTHS - 1))
    days: list[date] = []
    d = start_day
    while d <= last:
        days.append(d)
        d = _next_period(d, unit)
    chart_start = _local_midnight(start_day, tz)

    # Practice per period.
    tried: Counter[date] = Counter()
    right: Counter[date] = Counter()
    for at, correct, _ in attempts:
        p = period_start(_local_date(at, tz), unit)
        tried[p] += 1
        right[p] += int(correct)

    # Games per period and on each side.
    games_in: dict[date, _Side] = defaultdict(_Side)
    before, since = _Side(), _Side()
    for played_at, moves, errors in await _game_rows(
        session, player_id, kind, key, min(chart_start, before_start),
    ):
        if played_at > now:
            continue
        p = period_start(_local_date(played_at, tz), unit)
        if p >= start_day:
            g = games_in[p]
            g.games += 1
            g.moves += moves
            g.errors += errors
        side = since if played_at >= first else before if played_at >= before_start else None
        if side is not None:
            side.games += 1
            side.moves += moves
            side.errors += errors

    periods = []
    for p in days:
        g = games_in.get(p, _Side())
        n = tried[p]
        periods.append({
            "start": p.isoformat(),
            "attempts": n,
            "correct": right[p],
            "share": round(right[p] / n, 3) if n else None,
            "games": g.games,
            "moves": g.moves if kind == "phase" else None,
            "errors": g.errors,
            "rate": _rate(g.errors, g.moves if kind == "phase" else g.games),
        })

    total = len(attempts)
    correct_total = sum(1 for a in attempts if a[1])
    before_out = _side_out(before, kind, before_start, first)
    since_out = _side_out(since, kind, first, now)
    enough = before.games >= MIN_GAMES and since.games >= MIN_GAMES
    out.update({
        "practised": True,
        "first_attempt_at": first.isoformat(),
        "first_period": period_start(_local_date(first, tz), unit).isoformat(),
        "unit": unit,
        "periods": periods,
        "practice": {
            "attempts": total, "correct": correct_total,
            "share": round(correct_total / total, 3),
            "positions": len({a[2] for a in attempts}),
        },
        "comparison": {
            "since_days": since_span.days,
            "lookback_days": (first - before_start).days,
            "min_lookback_days": MIN_LOOKBACK.days,
            "from_first_game": from_first_game,
            "before": before_out,
            "since": since_out,
            "enough": enough,
            "direction": direction(before_out["rate"], since_out["rate"]) if enough else None,
            "same_within": RATE_SAME_WITHIN,
        },
    })
    return out
