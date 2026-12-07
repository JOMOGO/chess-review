"""The one definition of "a won position", shared by every consumer.

Used by the ``miss`` move classification (``game_classification.py``), the
won-endgame detection (``analysis/endgames.py``) and the missed-wins
recommendation (``analytics/recommendations.py``, through the per-game
``won_position`` stored at classification).

A player *holds a won position* once their eval (from their own point of
view) has been at least ``WINNING_CP`` after each of ``WON_MIN_PLIES``
consecutive plies. With alternating moves that is two of the player's own
moves and the opponent's two replies: the advantage survived the player's
own play and the opponent's best attempts, twice. An advantage that exists
for a single ply (the opponent blunders and the player doesn't take it, or
one engine search that the next one contradicts) is not a won position.

Why these numbers: +200 cp is already a large edge on Stockfish's
normalised scale (100 cp = 50 % win chance) and was the threshold of both
the won-endgame detection and the ``miss`` label; four plies was the
won-endgame detection's blip filter. The missed-wins recommendation used to
count any single ply at +300.

This module only works on plain numbers so the engine layer can use it
without import cycles.
"""

from __future__ import annotations

from collections.abc import Sequence

WINNING_CP = 200
WON_MIN_PLIES = 4


def won_run_starts(evals: Sequence[tuple[int, int | None]]) -> list[int | None]:
    """For each ``(ply, user_eval)`` entry, the ply at which the player's
    current won position began, or ``None`` if they don't hold one there.

    ``evals`` are the positions *after* each ply, ordered by ply, with the
    eval from the player's point of view. ``None`` (no eval, or a ply the
    caller wants to exclude) and a gap in the ply numbers both break a run.

    Entry ``i`` is not ``None`` when the run of consecutive plies at or above
    ``WINNING_CP`` that ends at entry ``i`` is at least ``WON_MIN_PLIES``
    long; the value is that run's first ply.
    """
    out: list[int | None] = []
    run_start: int | None = None
    run_len = 0
    prev_ply: int | None = None
    for ply, value in evals:
        consecutive = prev_ply is not None and ply == prev_ply + 1
        if value is not None and value >= WINNING_CP:
            if run_start is None or not consecutive:
                run_start, run_len = ply, 0
            run_len += 1
        else:
            run_start, run_len = None, 0
        prev_ply = ply
        out.append(run_start if run_start is not None and run_len >= WON_MIN_PLIES else None)
    return out


def held_won_position(evals: Sequence[tuple[int, int | None]]) -> bool:
    """True if the player held a won position at any point."""
    return any(start is not None for start in won_run_starts(evals))


# Which of the player's moves let a won position slip, in order of preference.
_SLIP_ORDER = (("miss",), ("blunder", "mistake"), ("inaccuracy",))


def slip_ply(user_moves: Sequence[tuple[int, str | None]], won_from: int) -> int:
    """The player's move where a won position slipped away: the first
    ``miss`` (the classifier's label for exactly that) from ``won_from`` on,
    else the first blunder or mistake, else the first inaccuracy;
    ``won_from`` itself when none is found. ``user_moves`` are ``(ply,
    classification)`` in ply order."""
    for labels in _SLIP_ORDER:
        for ply, classification in user_moves:
            if ply >= won_from and classification in labels:
                return ply
    return won_from


def won_position(
    evals: Sequence[tuple[int, int | None]],
    user_moves: Sequence[tuple[int, str | None]],
) -> tuple[int, int] | None:
    """The player's first won position in a game: ``(won_from, slip)``,
    the ply its run began and the move where it slipped (``slip_ply``), or
    ``None`` when they never held one. ``evals`` as for ``won_run_starts``
    (every ply, player's point of view); ``user_moves`` the player's own
    ``(ply, classification)``, in ply order.

    The missed-wins recommendation counts the games that have one and lists
    the slip of those not won; it is stored per game
    (``models.WonPosition``) where the game is classified."""
    first = next((s for s in won_run_starts(evals) if s is not None), None)
    if first is None:
        return None
    return first, slip_ply(user_moves, first)


def is_clearly_lost(user_cp: int) -> bool:
    """A single eval, from the player's point of view, that is clearly lost:
    at most ``-WINNING_CP``, the mirror of the winning threshold. A forced
    mate against the player (``-(10000 - 10 n)`` on the ``eval_to_cp``
    scale, ``engine/scores.py``) and a tablebase loss are far below it, so
    they count as lost too.

    This is a judgement on one position (the last one of a game, for the
    end-of-game insights); a *won position* needs the sustained run above.
    """
    return user_cp <= -WINNING_CP


def eval_outlook(user_cp: int) -> str:
    """``"winning"`` (at least ``WINNING_CP``), ``"lost"``
    (:func:`is_clearly_lost`) or ``"balanced"`` (anything in between) for
    one eval from the player's point of view."""
    if user_cp >= WINNING_CP:
        return "winning"
    if is_clearly_lost(user_cp):
        return "lost"
    return "balanced"
