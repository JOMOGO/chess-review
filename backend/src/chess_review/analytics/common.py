"""Helpers shared by the analytics queries.

* CPL cap: a single missed mate costs ~10000 cp and would swamp any average,
  so every average of ``GameMove.cp_loss`` caps each move at ``CPL_CAP``.
* Decided results: a game whose PGN result is ``*`` is stored with
  ``user_result == "unknown"``. It is neither a win, a draw nor a loss, so
  it is left out of win/draw/loss counts *and* of their denominators.
* Time class (tempo): every analytics function takes an optional
  ``time_class`` and filters with :func:`time_class_filter`. ``None`` means
  all tempos together.
* Accuracy: stored per game and colour (``Game.white_accuracy`` etc.); read
  the user's value with :func:`user_accuracy_sql` instead of loading moves.
* Stored evals: a position can have several eval rows (depths, sources);
  every reader takes the one :func:`best_stored_evals` picks.
* Example cards: :func:`example_details` reads the fields of a few moves.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.models import Game, GameMove, PositionEval

CPL_CAP = 1000

DECIDED_RESULTS = ("win", "draw", "loss")

# The grades that count as an error wherever errors are counted against
# thinking time and the clock.
ERROR_CLASSES = ("mistake", "blunder", "miss")

# The values in ``Game.time_class``: chess.com's ``time_class`` names, which
# the Lichess importer maps its speeds onto (ultraBullet -> bullet,
# correspondence -> daily, see ``ingestion/lichess.py``). "classical" only
# comes from Lichess: chess.com's slowest live games are "rapid".
TimeClass = Literal["bullet", "blitz", "rapid", "classical", "daily"]
TIME_CLASSES: tuple[TimeClass, ...] = ("bullet", "blitz", "rapid", "classical", "daily")
# Tempos played on a running clock. Daily games have a clock per move (days),
# so clock-based analyses (time pressure) and session/hour-based ones (tilt,
# time of day) leave them out.
ClockedTimeClass = Literal["bullet", "blitz", "rapid", "classical"]
CLOCKED_TIME_CLASSES: tuple[ClockedTimeClass, ...] = ("bullet", "blitz", "rapid", "classical")


def time_class_filter(time_class: str | None) -> list[Any]:
    """SQL conditions restricting games to one tempo (empty list = all)."""
    return [] if time_class is None else [Game.time_class == time_class]


def capped_cpl(cp_loss: int) -> int:
    """``cp_loss`` capped at ``CPL_CAP``."""
    return min(cp_loss, CPL_CAP)


def mover_eval(cp: int | None, ply: int) -> int | None:
    """A stored White-POV eval (``GameMove.eval_before_cp`` /
    ``eval_after_cp``) from the point of view of the side that played ply
    ``ply`` (odd plies are White's). For the user's own moves that is the
    user's point of view, which is how the frontend shows evals
    (``formatUserEval``: mate in n is ``±(10000 - 10n)``)."""
    if cp is None:
        return None
    return cp if ply % 2 == 1 else -cp


# Severity of an error grade for "worst moves" lists: a blunder or a miss
# first, then mistakes, then inaccuracies; ties are broken by ``cp_loss``.
# Sorting by ``cp_loss`` alone would rank a mistake made in an already lost
# position (minus 3 to mated: about 9,700 cp on the mate scale) above a real
# eight-pawn blunder.
def error_severity_sql() -> Any:
    """SQL expression: 0 for blunder/miss, 1 for mistake, 2 otherwise."""
    return case(
        (GameMove.classification.in_(("blunder", "miss")), 0),
        (GameMove.classification == "mistake", 1),
        else_=2,
    )


def capped_cpl_sql() -> Any:
    """SQL expression: ``GameMove.cp_loss`` capped at ``CPL_CAP`` (NULL
    stays NULL, so ``avg`` still skips it)."""
    return case((GameMove.cp_loss > CPL_CAP, CPL_CAP), else_=GameMove.cp_loss)


def user_accuracy_sql() -> Any:
    """SQL expression: the user's stored accuracy in the game (the column of
    ``Game.user_color``; NULL while the game is unanalyzed)."""
    return case((Game.user_color == "white", Game.white_accuracy), else_=Game.black_accuracy)


def user_avg_cpl_sql() -> Any:
    """SQL expression: the user's stored average capped CPL in the game."""
    return case((Game.user_color == "white", Game.white_avg_cpl), else_=Game.black_avg_cpl)


def is_decided(user_result: str | None) -> bool:
    return user_result in DECIDED_RESULTS


def decided_sql() -> Any:
    """SQL condition: the game has a win, draw or loss result."""
    return Game.user_result.in_(DECIDED_RESULTS)


def count_decided_sql() -> Any:
    """SQL aggregate: number of decided games in the group (the denominator
    for win/draw/loss rates)."""
    return func.sum(case((decided_sql(), 1), else_=0))


@dataclass(frozen=True)
class StoredEval:
    """One position's eval row as the readers use it (White's point of
    view, mate in moves; ``best_move_uci``/``pv`` may be empty)."""

    eval_cp: int | None
    eval_mate: int | None
    best_move_uci: str
    pv: str
    depth: int
    engine: str


_EVAL_CHUNK = 500  # keeps IN (...) lists well under SQLite's parameter limit


async def best_stored_evals(
    session: AsyncSession, position_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, StoredEval]:
    """The eval row per position: the deepest row with a score, the most
    recent on a tie. The same choice the analysis makes when it reads its
    cache (and the re-classify migrations make), so the best move and line
    shown anywhere are the ones the classification used."""
    best: dict[uuid.UUID, tuple[tuple[int, datetime], StoredEval]] = {}
    ids = sorted(set(position_ids))
    for i in range(0, len(ids), _EVAL_CHUNK):
        rows = (await session.execute(
            select(
                PositionEval.position_id, PositionEval.depth, PositionEval.computed_at,
                PositionEval.eval_cp, PositionEval.eval_mate,
                PositionEval.best_move_uci, PositionEval.pv, PositionEval.engine,
            ).where(
                PositionEval.position_id.in_(ids[i:i + _EVAL_CHUNK]),
                or_(PositionEval.eval_cp.isnot(None), PositionEval.eval_mate.isnot(None)),
            )
        )).all()
        for r in rows:
            rank = (r.depth, r.computed_at)
            prev = best.get(r.position_id)
            if prev is None or rank > prev[0]:
                best[r.position_id] = (rank, StoredEval(
                    eval_cp=r.eval_cp, eval_mate=r.eval_mate,
                    best_move_uci=r.best_move_uci or "", pv=r.pv or "",
                    depth=r.depth, engine=r.engine,
                ))
    return {pid: v[1] for pid, v in best.items()}


async def example_details(
    session: AsyncSession, rows: Iterable[Any],
) -> dict[tuple[uuid.UUID, int], dict[str, Any]]:
    """The example-card fields (move, grade, loss, opening, result, date)
    of a few moves of the user (``rows`` with ``game_id`` and ``ply``)."""
    wanted = {(r.game_id, r.ply) for r in rows}
    if not wanted:
        return {}
    game_ids = list({game_id for game_id, _ply in wanted})
    detail = (await session.execute(
        select(
            GameMove.game_id, GameMove.ply, GameMove.san, GameMove.classification,
            GameMove.cp_loss, GameMove.eval_before_cp, GameMove.eval_after_cp,
            GameMove.phase, Game.opening_name, Game.user_result, Game.played_at,
        )
        .join(Game, Game.id == GameMove.game_id)
        .where(GameMove.game_id.in_(game_ids), GameMove.is_user_move.is_(True))
    )).all()
    out: dict[tuple[uuid.UUID, int], dict[str, Any]] = {}
    for d in detail:
        if (d.game_id, d.ply) not in wanted:
            continue
        out[(d.game_id, d.ply)] = {
            "game_id": str(d.game_id),
            "ply": d.ply,
            "san": d.san,
            "classification": d.classification,
            "cp_loss": d.cp_loss,
            "user_eval_before": mover_eval(d.eval_before_cp, d.ply),
            "user_eval_after": mover_eval(d.eval_after_cp, d.ply),
            "phase": d.phase,
            "opening_name": d.opening_name,
            "user_result": d.user_result,
            "played_at": d.played_at.isoformat() if d.played_at else None,
        }
    return out
