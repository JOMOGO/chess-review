"""Endgame reach + bucket classification.

We look for the *first* ply in a game where the user holds a won position
(the shared definition in ``analysis/winning.py``) in the endgame phase,
and bucket the position by material (e.g. ``KRPvKR``, ``KQvKR``). Pairs
with the game's final ``user_result`` to tell us how often the user
actually converted from that kind of position.
"""

from __future__ import annotations

from typing import Any

import chess

from chess_review.analysis.winning import won_run_starts

# Per-piece-type letter, in priority order for the bucket string.
_PIECE_LETTER: list[tuple[chess.PieceType, str]] = [
    (chess.QUEEN, "Q"),
    (chess.ROOK, "R"),
    (chess.BISHOP, "B"),
    (chess.KNIGHT, "N"),
]


def _piece_letters(board: chess.Board, color: chess.Color) -> str:
    """King first, then heavy pieces, then minors (one letter per piece),
    then a single ``P`` if the side has any pawns at all.

    e.g. White has K + R + 3P -> ``KRP``; K + 2N -> ``KNN``.
    """
    out = ["K"]
    for piece_type, letter in _PIECE_LETTER:
        out.append(letter * len(board.pieces(piece_type, color)))
    if board.pieces(chess.PAWN, color):
        out.append("P")
    return "".join(out)


def classify_endgame_bucket(board: chess.Board, user_color_str: str) -> str:
    """Return a bucket label like ``KRPvKR`` for the position.

    Format is ``{user}v{opp}`` so the same bucket means "I had X against Y"
    regardless of which colour the user was. Pieces are counted, pawns are
    not: ``P`` means "with pawns". The endgame phase (``classify_phase``)
    counts pieces without pawns, so a rook ending can carry any number of
    pawns; counting them would split every ending into near-unique buckets.
    """
    user_color = chess.WHITE if user_color_str == "white" else chess.BLACK
    user_pieces = _piece_letters(board, user_color)
    opp_pieces = _piece_letters(board, not user_color)
    return f"{user_pieces}v{opp_pieces}"


def detect_won_endgame(
    moves: list[Any],
    user_color_str: str,
) -> dict[str, Any] | None:
    """Return the entry point of the first won endgame, or ``None``.

    The entry is the first ply of the first run of plies where
    ``GameMove.phase == "endgame"`` and the user's eval after the ply
    (``eval_after_cp``, sign-flipped for black) makes a won position by the
    shared definition (``analysis/winning.py``: at least ``WINNING_CP`` for
    ``WON_MIN_PLIES`` consecutive plies). A ply outside the endgame or
    without an eval breaks the run.

    Returned dict has ``entry_ply``, ``bucket``, ``user_cp_at_entry``.
    """
    sign = 1 if user_color_str == "white" else -1
    starts = won_run_starts([
        (
            move.ply,
            sign * move.eval_after_cp
            if move.phase == "endgame" and move.eval_after_cp is not None
            else None,
        )
        for move in moves
    ])
    entry_ply = next((s for s in starts if s is not None), None)
    if entry_ply is None:
        return None
    entry = next(m for m in moves if m.ply == entry_ply)
    # Bucket from the material on the board after the entry move.
    try:
        board = chess.Board(entry.position_after.fen_key + " 0 1")
    except (ValueError, AttributeError):
        return None
    return {
        "entry_ply": entry.ply,
        "bucket": classify_endgame_bucket(board, user_color_str),
        "user_cp_at_entry": int(sign * entry.eval_after_cp),
    }
