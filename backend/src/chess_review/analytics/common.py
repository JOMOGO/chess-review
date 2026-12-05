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
"""

from typing import Any, Literal

from sqlalchemy import case, func

from chess_review.models import Game, GameMove

CPL_CAP = 1000

DECIDED_RESULTS = ("win", "draw", "loss")

# The values chess.com puts in ``time_class`` (and so in ``Game.time_class``).
# chess.com has no "classical": its slowest live games are "rapid".
TimeClass = Literal["bullet", "blitz", "rapid", "daily"]
TIME_CLASSES: tuple[TimeClass, ...] = ("bullet", "blitz", "rapid", "daily")
# Tempos played on a running clock. Daily games have a clock per move (days),
# so clock-based analyses (time pressure) and session/hour-based ones (tilt,
# time of day) leave them out.
ClockedTimeClass = Literal["bullet", "blitz", "rapid"]
CLOCKED_TIME_CLASSES: tuple[ClockedTimeClass, ...] = ("bullet", "blitz", "rapid")


def time_class_filter(time_class: str | None) -> list[Any]:
    """SQL conditions restricting games to one tempo (empty list = all)."""
    return [] if time_class is None else [Game.time_class == time_class]


def capped_cpl(cp_loss: int) -> int:
    """``cp_loss`` capped at ``CPL_CAP``."""
    return min(cp_loss, CPL_CAP)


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
