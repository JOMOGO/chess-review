"""Did a move leave a piece the opponent can simply win?

The hung-piece recommendation (``analytics/recommendations.py``) asks this of
every blunder and miss of the user. The answer depends only on the move and
the positions around it, so it is computed once, where the game's moves are
classified (``analysis/game_classification.py``), and stored on the move
(``game_moves.hung_piece_loss``); the recommendation reads the stored number
and applies its threshold.

Replaces a plain "more attackers than defenders" count, which called an
ordinary trade (a bishop taking a knight and being recaptured) a hung piece,
called a knight attacked by a queen and a rook but defended by a pawn hung,
and missed a defended knight attacked by a pawn.
"""

from __future__ import annotations

import chess

from chess_review.analysis.motifs import _PIECE_VALUE

# The grades of the user's moves the value is stored for. A miss can also be
# a hung-piece blunder (you were winning, hung a piece, gave back the win).
HUNG_PIECE_GRADES = ("blunder", "miss")


def hung_net_loss(board: chess.Board, user_colour: chess.Color, captured_value: int) -> int:
    """Material the side to move (the opponent) wins net by capturing the
    user's most vulnerable non-pawn piece, minus what the user's move just
    captured.

    Per user piece (not pawns, not the king) that the opponent can capture
    with a legal move: undefended, it is lost outright; defended, the loss is
    its value minus the value of the cheapest capturer (who gets recaptured).
    Legal moves rather than raw attacks, so pinned pieces and checks are
    respected.
    """
    cheapest: dict[chess.Square, int] = {}
    for mv in board.legal_moves:
        capturer = board.piece_at(mv.from_square)
        if capturer is None:
            continue
        v = _PIECE_VALUE[capturer.piece_type]
        if mv.to_square not in cheapest or v < cheapest[mv.to_square]:
            cheapest[mv.to_square] = v

    worst = 0
    for sq, attacker_value in cheapest.items():
        piece = board.piece_at(sq)
        if piece is None or piece.color != user_colour:
            continue
        if piece.piece_type in (chess.PAWN, chess.KING):
            continue
        value = _PIECE_VALUE[piece.piece_type]
        defended = bool(board.attackers(user_colour, sq))
        loss = max(0, value - attacker_value) if defended else value
        worst = max(worst, loss)
    return worst - captured_value


def captured_value(fen_before: str | None, uci: str | None) -> int:
    """Value of the piece the move captured (0 if none or unknown)."""
    if not fen_before or not uci:
        return 0
    try:
        board = chess.Board(fen_before + " 0 1")
        move = chess.Move.from_uci(uci)
    except (ValueError, IndexError):
        return 0
    if board.is_en_passant(move):
        return _PIECE_VALUE[chess.PAWN]
    victim = board.piece_at(move.to_square)
    if victim is None or victim.color == board.turn:
        return 0
    return _PIECE_VALUE[victim.piece_type]


def hung_piece_loss(
    fen_before: str | None, fen_after: str, uci: str | None, user_is_white: bool,
) -> int | None:
    """``hung_net_loss`` right after the user's move ``uci``: what the
    opponent can win net, after what the move itself captured. ``None`` when
    the position after cannot be judged (it does not parse, or the user is
    the side to move there): such a move does not count as a hung piece.

    The FENs are ``fen_key`` values (no halfmove/fullmove); placeholders are
    appended so python-chess accepts them.
    """
    try:
        board = chess.Board(fen_after + " 0 1")
    except (ValueError, IndexError):
        return None
    user_colour = chess.WHITE if user_is_white else chess.BLACK
    if board.turn == user_colour:
        return None
    return hung_net_loss(board, user_colour, captured_value(fen_before, uci))
