"""Helpers shared by the analytics queries.

* CPL cap: a single missed mate costs ~10000 cp and would swamp any average,
  so every average of ``GameMove.cp_loss`` caps each move at ``CPL_CAP``.
* Decided results: a game whose PGN result is ``*`` is stored with
  ``user_result == "unknown"``. It is neither a win, a draw nor a loss, so
  it is left out of win/draw/loss counts *and* of their denominators.
"""

from typing import Any

from sqlalchemy import case, func

from chess_review.models import Game, GameMove

CPL_CAP = 1000

DECIDED_RESULTS = ("win", "draw", "loss")


def capped_cpl(cp_loss: int) -> int:
    """``cp_loss`` capped at ``CPL_CAP``."""
    return min(cp_loss, CPL_CAP)


def capped_cpl_sql() -> Any:
    """SQL expression: ``GameMove.cp_loss`` capped at ``CPL_CAP`` (NULL
    stays NULL, so ``avg`` still skips it)."""
    return case((GameMove.cp_loss > CPL_CAP, CPL_CAP), else_=GameMove.cp_loss)


def is_decided(user_result: str | None) -> bool:
    return user_result in DECIDED_RESULTS


def decided_sql() -> Any:
    """SQL condition: the game has a win, draw or loss result."""
    return Game.user_result.in_(DECIDED_RESULTS)


def count_decided_sql() -> Any:
    """SQL aggregate: number of decided games in the group (the denominator
    for win/draw/loss rates)."""
    return func.sum(case((decided_sql(), 1), else_=0))
