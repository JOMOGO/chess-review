"""Your clock against your opponents' clock, for one time control at a time.

The rest of the time-pressure page looks at your own clock over a whole
tempo. This module puts both sides of the same games beside each other:
who has less time left, where in the game the time goes, and how that
develops from game to game. It describes and does not test: a hard position
gets both a long think and an error, so nothing here says that thinking long
causes errors.

**One time control.** A tempo mixes controls with very different budgets (a
10-minute and a 30-minute game are both rapid), and a mean clock over both
says nothing. Games are grouped by the parsed control
(``util.time_control.parse_time_control``), so ``600`` and ``600+0`` are
one; both sources store ``600`` for a game without increment. Without a
choice, or with one that has no usable game in the range, the control is the
one of the most recently played usable game among the controls with at least
``MIN_DEFAULT_GAMES`` usable games; when no control has that many, the one
with the most usable games (the most recently played on a tie).

**Usable game**: analysed, each side made at least ``MIN_MOVES`` moves, and
the last move of both sides has a clock reading. Left out and reported per
reason: too short (also a game in which one side never moved), and no clock
data. Every figure then uses the readings it needs: a game with a reading
missing halfway still counts at the end and not at that checkpoint.

**A reading** is the clock right after a move, as both sources store it: the
increment of that move is already in it. A side's k-th move is ply ``2k - 1``
for White and ``2k`` for Black. "Less time" is strictly less.

* *Checkpoints*: after move 10, 15, 20 and 30, over the games in which both
  sides made that move. ``even_pace_ms`` is the clock left there when a side
  spends the starting time evenly over ``PACE_MOVES`` moves and every
  increment as it comes: ``base - k * base / 40``, a pace of
  ``base / 40 + increment`` per move.
* *End*: each side's reading after its last move. A player who lost on time
  spent what was left there on a move that was never made.
* *Low clock*: games in which a side ever had a reading under
  ``LOW_CLOCK_FRACTION`` of the starting time.
* *Time per move*: ``GameMove.time_spent_ms``, overall and per block of
  moves, with the block's share of that side's total time. The error rate
  (``common.ERROR_CLASSES`` per graded move) is over the same moves.
* *Long thinks*: moves that took at least ``LONG_THINK_FRACTION`` of the
  starting time (60 s in 10+5). Fixed on purpose: a threshold relative to
  your own average would move along as you speed up. *Decided* is an
  evaluation of at least ``DECIDED_CP`` for either side before the move; a
  move without an evaluation never counts as decided.
* *History*: both clocks per checkpoint of the most recent games, oldest
  first, to see over time whether the difference changes.

Everything is aggregated in SQL; no request reads all moves into memory.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from chess_review.analytics.common import ERROR_CLASSES, example_details
from chess_review.models import Game, GameMove
from chess_review.util.time_control import TimeControl, clock_before_ms, parse_time_control

MIN_MOVES = 5  # per side
MIN_DEFAULT_GAMES = 5
CHECKPOINTS = (10, 15, 20, 30)
PACE_MOVES = 40
LOW_CLOCK_FRACTION = 0.10
LONG_THINK_FRACTION = 0.10
DECIDED_CP = 500
HISTORY_GAMES = 50
EXAMPLES = 12

# (first move, last move) of each block; None = until the end of the game.
MOVE_BLOCKS: tuple[tuple[int, int | None], ...] = (
    (1, 5), (6, 10), (11, 15), (16, 20), (21, 30), (31, None),
)


def control_key(control: TimeControl) -> str:
    """One spelling per control, in the stored notation: ``600``, ``600+5``."""
    if control.increment_seconds == 0:
        return str(control.base_seconds)
    return f"{control.base_seconds}+{control.increment_seconds}"


def even_pace_clock_ms(control: TimeControl, move: int) -> int:
    """The clock after ``move`` moves at an even pace over ``PACE_MOVES``."""
    base_ms = control.base_seconds * 1000
    return round(base_ms - move * base_ms / PACE_MOVES)


@dataclass
class _ControlGames:
    """The analysed games of one control in the tempo and range."""

    control: TimeControl
    raw: list[str] = field(default_factory=list)  # as stored
    usable: int = 0
    too_short: int = 0
    no_clock: int = 0
    last_played: datetime | None = None  # of the usable games


def _default_control(controls: Iterable[_ControlGames]) -> _ControlGames | None:
    usable = [c for c in controls if c.usable and c.last_played is not None]
    enough = [c for c in usable if c.usable >= MIN_DEFAULT_GAMES]
    if enough:
        return max(enough, key=lambda c: (c.last_played, c.usable))
    return max(usable, key=lambda c: (c.usable, c.last_played), default=None)


async def _load_controls(
    session: AsyncSession, filters: Sequence[Any],
) -> dict[TimeControl, _ControlGames]:
    """The controls of the analysed games, with their usable and left-out
    games. Reads two moves per game, through the (game, ply) index."""
    last, previous = aliased(GameMove), aliased(GameMove)
    too_short = Game.ply_count < 2 * MIN_MOVES
    no_clock = or_(last.clock_remaining_ms.is_(None), previous.clock_remaining_ms.is_(None))
    kind = case((too_short, "too_short"), (no_clock, "no_clock"), else_="usable").label("kind")
    out: dict[TimeControl, _ControlGames] = {}
    for raw, what, games, played in (await session.execute(
        select(Game.time_control, kind, func.count(), func.max(Game.played_at))
        .outerjoin(last, and_(last.game_id == Game.id, last.ply == Game.ply_count))
        .outerjoin(previous, and_(
            previous.game_id == Game.id, previous.ply == Game.ply_count - 1,
        ))
        .where(*filters)
        .group_by(Game.time_control, kind)
    )).all():
        control = parse_time_control(raw)
        if control is None:
            continue
        entry = out.setdefault(control, _ControlGames(control))
        if raw not in entry.raw:
            entry.raw.append(raw)
        if what == "usable":
            entry.usable += int(games)
            if entry.last_played is None or played > entry.last_played:
                entry.last_played = played
        elif what == "too_short":
            entry.too_short += int(games)
        else:
            entry.no_clock += int(games)
    return out


def _usable_games(filters: Sequence[Any], raw_controls: Sequence[str]) -> Any:
    """CTE of the usable games of one control: id, date, result, and both
    sides' last reading."""
    last, previous = aliased(GameMove), aliased(GameMove)
    return (
        select(
            Game.id.label("game_id"), Game.played_at, Game.user_result,
            case(
                (last.is_user_move.is_(True), last.clock_remaining_ms),
                else_=previous.clock_remaining_ms,
            ).label("user_end"),
            case(
                (last.is_user_move.is_(True), previous.clock_remaining_ms),
                else_=last.clock_remaining_ms,
            ).label("opponent_end"),
        )
        .join(last, and_(last.game_id == Game.id, last.ply == Game.ply_count))
        .join(previous, and_(previous.game_id == Game.id, previous.ply == Game.ply_count - 1))
        .where(
            *filters,
            Game.time_control.in_(raw_controls),
            Game.ply_count >= 2 * MIN_MOVES,
            last.clock_remaining_ms.isnot(None),
            previous.clock_remaining_ms.isnot(None),
        )
        .cte("cc_games")
        .prefix_with("MATERIALIZED")
    )


def _clocks_per_game(games: Any) -> Any:
    """Subquery: per game of ``games`` both sides' reading at each
    checkpoint (``user_10``, ``opponent_10``, ...; NULL when that move was
    not made or has no reading)."""
    plies = [ply for k in CHECKPOINTS for ply in (2 * k - 1, 2 * k)]
    columns = []
    for k in CHECKPOINTS:
        for side, is_user in (("user", True), ("opponent", False)):
            columns.append(func.max(case((
                and_(GameMove.ply.in_((2 * k - 1, 2 * k)), GameMove.is_user_move.is_(is_user)),
                GameMove.clock_remaining_ms,
            ))).label(f"{side}_{k}"))
    return (
        select(
            games.c.game_id, games.c.played_at, games.c.user_result,
            games.c.user_end, games.c.opponent_end, *columns,
        )
        .outerjoin(GameMove, and_(
            GameMove.game_id == games.c.game_id, GameMove.ply.in_(plies),
        ))
        .group_by(games.c.game_id)
        .subquery()
    )


def _mean(value: Any) -> int | None:
    return None if value is None else round(value)


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


@dataclass
class _Side:
    """One side's totals over the timed moves of the usable games."""

    moves: int = 0
    spent: int = 0
    graded: int = 0
    errors: int = 0
    long: int = 0
    long_spent: int = 0
    long_errors: int = 0
    long_decided: int = 0
    blocks: dict[int, tuple[int, int]] = field(default_factory=dict)  # moves, spent

    def block(self, index: int) -> dict[str, Any]:
        moves, spent = self.blocks.get(index, (0, 0))
        return {
            "moves": moves,
            "avg_spent_ms": round(spent / moves) if moves else None,
            "share_of_time": _share(spent, self.spent),
        }

    def overall(self) -> dict[str, Any]:
        return {
            "moves": self.moves,
            "avg_spent_ms": round(self.spent / self.moves) if self.moves else None,
            "errors": self.errors,
            "error_rate": _share(self.errors, self.graded),
        }

    def long_thinks(self) -> dict[str, Any]:
        return {
            "moves": self.long,
            "share_of_moves": _share(self.long, self.moves),
            "share_of_time": _share(self.long_spent, self.spent),
            "errors": self.long_errors,
        }


def _decided_sql() -> Any:
    """SQL condition: the position before the move was decided (a missing
    evaluation is not)."""
    return and_(
        GameMove.eval_before_cp.isnot(None), func.abs(GameMove.eval_before_cp) >= DECIDED_CP,
    )


async def _load_sides(
    session: AsyncSession, games: Any, long_think_ms: int,
) -> tuple[_Side, _Side]:
    """(user, opponents): time, errors and long thinks, added up per side
    and block of moves."""
    block = case(
        *[(GameMove.ply <= 2 * to, i) for i, (_from, to) in enumerate(MOVE_BLOCKS)
          if to is not None],
        else_=len(MOVE_BLOCKS) - 1,
    ).label("block")
    spent = GameMove.time_spent_ms
    is_long = spent >= long_think_ms
    is_error = GameMove.classification.in_(ERROR_CLASSES)

    def count(*conditions: Any) -> Any:
        return func.sum(case((and_(*conditions), 1), else_=0))

    user, opponent = _Side(), _Side()
    for row in (await session.execute(
        select(
            GameMove.is_user_move, block, func.count().label("moves"),
            func.sum(spent).label("spent"),
            func.count(GameMove.classification).label("graded"),
            count(is_error).label("errors"),
            count(is_long).label("long"),
            func.sum(case((is_long, spent), else_=0)).label("long_spent"),
            count(is_long, is_error).label("long_errors"),
            count(is_long, _decided_sql()).label("long_decided"),
        )
        .join(games, games.c.game_id == GameMove.game_id)
        .where(spent.isnot(None))
        .group_by(GameMove.is_user_move, block)
    )).all():
        side = user if row.is_user_move else opponent
        side.blocks[int(row.block)] = (int(row.moves), int(row.spent))
        side.moves += int(row.moves)
        side.spent += int(row.spent)
        side.graded += int(row.graded)
        side.errors += int(row.errors)
        side.long += int(row.long)
        side.long_spent += int(row.long_spent)
        side.long_errors += int(row.long_errors)
        side.long_decided += int(row.long_decided)
    return user, opponent


async def _load_examples(
    session: AsyncSession, games: Any, control: TimeControl, long_think_ms: int, limit: int,
) -> list[dict[str, Any]]:
    """Your long thinks that ended in an error or were played in a decided
    position, newest game first."""
    is_error = GameMove.classification.in_(ERROR_CLASSES)
    rows = (await session.execute(
        select(
            GameMove.game_id, GameMove.ply, GameMove.time_spent_ms, GameMove.clock_remaining_ms,
            case((is_error, "error"), else_="decided").label("reason"),
        )
        .join(games, games.c.game_id == GameMove.game_id)
        .where(
            GameMove.is_user_move.is_(True),
            GameMove.time_spent_ms >= long_think_ms,
            or_(is_error, _decided_sql()),
        )
        .order_by(games.c.played_at.desc(), GameMove.game_id, GameMove.ply)
        .limit(limit)
    )).all()
    details = await example_details(session, rows)
    return [
        {
            **details[(r.game_id, r.ply)],
            "reason": r.reason,
            "time_spent_ms": r.time_spent_ms,
            "clock_before_ms": clock_before_ms(r.clock_remaining_ms, r.time_spent_ms, control),
        }
        for r in rows
    ]


async def get_clock_comparison(
    session: AsyncSession,
    player_id: uuid.UUID,
    time_class: str = "blitz",
    since: datetime | None = None,
    time_control: str | None = None,
    examples: int = EXAMPLES,
) -> dict[str, Any]:
    """Both sides' clocks in one time control of one tempo (the definitions
    are in the module docstring).

    ``time_control`` in the answer is the control shown (``600+5``; ``None``
    when no control has a usable game) and ``chosen_by`` whether it was the
    one asked for (``"request"``) or the default (``"default"``).
    ``controls`` lists those with usable games, most games first. Without a
    usable game ``skipped`` counts the left-out games of every control in
    the tempo, and the figures are empty.
    """
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        Game.time_class == time_class,
    ]
    if since is not None:
        filters.append(Game.played_at >= since)

    controls = await _load_controls(session, filters)
    asked = parse_time_control(time_control)
    chosen = controls.get(asked) if asked is not None else None
    requested = chosen is not None and chosen.usable > 0
    if not requested:
        chosen = _default_control(controls.values())

    left_out = [chosen] if chosen is not None else list(controls.values())
    too_short = sum(c.too_short for c in left_out)
    no_clock = sum(c.no_clock for c in left_out)
    result: dict[str, Any] = {
        "time_class": time_class,
        "time_control": None,
        "chosen_by": None,
        "controls": [
            {"time_control": control_key(c.control), "games": c.usable}
            for c in sorted(
                (c for c in controls.values() if c.usable),
                key=lambda c: (-c.usable, c.control.base_seconds, c.control.increment_seconds),
            )
        ],
        "games": 0,
        "skipped": {
            "too_short": too_short, "no_clock": no_clock, "total": too_short + no_clock,
        },
        "min_moves": MIN_MOVES,
        "starting_time_ms": None,
        "pace": None,
        "checkpoints": [],
        "end": None,
        "low_clock": None,
        "time_per_move": None,
        "long_thinks": None,
        "history": [],
    }
    if chosen is None:
        return result

    control = chosen.control
    base_ms = control.base_seconds * 1000
    # Whole milliseconds: a tenth of a number of thousands.
    low_ms = round(base_ms * LOW_CLOCK_FRACTION)
    long_ms = round(base_ms * LONG_THINK_FRACTION)
    games = _usable_games(filters, chosen.raw)
    per_game = _clocks_per_game(games)

    # The checkpoints and the end, over every usable game.
    def both(user: Any, opponent: Any, name: str) -> list[Any]:
        known = and_(user.isnot(None), opponent.isnot(None))
        return [
            func.sum(case((known, 1), else_=0)).label(f"n_{name}"),
            func.avg(case((known, user))).label(f"user_{name}"),
            func.avg(case((known, opponent))).label(f"opponent_{name}"),
            func.sum(case((and_(known, user < opponent), 1), else_=0)).label(f"behind_{name}"),
        ]

    columns = both(per_game.c.user_end, per_game.c.opponent_end, "end")
    for k in CHECKPOINTS:
        columns += both(per_game.c[f"user_{k}"], per_game.c[f"opponent_{k}"], str(k))
    clocks = (await session.execute(select(*columns))).one()._mapping

    def clock_figures(name: str) -> dict[str, Any]:
        return {
            "games": int(clocks[f"n_{name}"] or 0),
            "user_clock_ms": _mean(clocks[f"user_{name}"]),
            "opponent_clock_ms": _mean(clocks[f"opponent_{name}"]),
            "user_behind": int(clocks[f"behind_{name}"] or 0),
        }

    low = {bool(is_user): int(n) for is_user, n in (await session.execute(
        select(GameMove.is_user_move, func.count(func.distinct(GameMove.game_id)))
        .join(games, games.c.game_id == GameMove.game_id)
        .where(GameMove.clock_remaining_ms < low_ms)
        .group_by(GameMove.is_user_move)
    )).all()}

    user, opponent = await _load_sides(session, games, long_ms)

    newest = (
        select(games)
        .order_by(games.c.played_at.desc(), games.c.game_id)
        .limit(HISTORY_GAMES)
        .cte("cc_newest")
    )
    recent = _clocks_per_game(newest)
    history = (await session.execute(
        select(recent).order_by(recent.c.played_at, recent.c.game_id.desc())
    )).all()

    result.update({
        "time_control": control_key(control),
        "chosen_by": "request" if requested else "default",
        "games": chosen.usable,
        "starting_time_ms": base_ms,
        "pace": {
            "per_move_ms": round(base_ms / PACE_MOVES) + control.increment_seconds * 1000,
            "moves": PACE_MOVES,
        },
        "checkpoints": [
            {"move": k, **clock_figures(str(k)), "even_pace_ms": even_pace_clock_ms(control, k)}
            for k in CHECKPOINTS
        ],
        "end": clock_figures("end"),
        "low_clock": {
            "threshold_ms": low_ms,
            "user_games": low.get(True, 0),
            "opponent_games": low.get(False, 0),
        },
        "time_per_move": {
            "user": user.overall(),
            "opponent": opponent.overall(),
            "blocks": [
                {
                    "from_move": first, "to_move": to,
                    "user": user.block(i), "opponent": opponent.block(i),
                }
                for i, (first, to) in enumerate(MOVE_BLOCKS)
            ],
        },
        "long_thinks": {
            "threshold_ms": long_ms,
            "decided_cp": DECIDED_CP,
            "user": {**user.long_thinks(), "decided": user.long_decided},
            "opponent": opponent.long_thinks(),
            "examples": await _load_examples(session, games, control, long_ms, examples),
        },
        "history": [
            {
                "game_id": str(g.game_id),
                "played_at": g.played_at.isoformat() if g.played_at else None,
                "user_result": g.user_result,
                "clocks": [
                    {
                        "move": k,
                        "user_clock_ms": g._mapping[f"user_{k}"],
                        "opponent_clock_ms": g._mapping[f"opponent_{k}"],
                    }
                    for k in CHECKPOINTS
                ],
            }
            for g in history
        ],
    })
    return result
