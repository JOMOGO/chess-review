"""Read stored UCI moves on their position before comparing them.

Moves from different sources are stored in different notations for the
same move: python-chess and Stockfish write castling as the king's two-square
move ("e1g1"), the Lichess cloud as king-takes-rook ("e1h1"). Comparing the
strings would miss that both are the same move, so a stored move is first
read with ``board.parse_uci`` (which accepts both) and written back in
standard UCI.
"""

from __future__ import annotations

from functools import lru_cache

import chess


def _board(fen: str) -> chess.Board:
    # A ``fen_key`` has no move counters; a full FEN is used as it is.
    return chess.Board(fen + " 0 1" if len(fen.split()) == 4 else fen)


@lru_cache(maxsize=65536)
def standard_uci(fen: str, uci: str) -> str:
    """``uci`` in standard UCI for the position ``fen`` (a ``fen_key`` or a
    full FEN): castling stored as king-takes-rook becomes the king's
    two-square move. A move that is not legal there, an empty one or a
    position that can't be read is returned unchanged."""
    if not uci or not fen:
        return uci
    try:
        move = _board(fen).parse_uci(uci)
    except ValueError:
        return uci
    return move.uci() if move else uci


def same_move(fen: str, stored: str, played: str) -> bool:
    """True when the stored move ``stored`` (e.g. an engine's best move) is
    the move ``played`` in the position ``fen``, whatever castling notation
    either uses. Empty moves never match."""
    if not stored or not played:
        return False
    if stored == played:
        return True
    return standard_uci(fen, stored) == standard_uci(fen, played)


def standard_line(fen: str, line: str) -> str:
    """A space-separated UCI line from ``fen`` in standard UCI, move by
    move. From the first move that isn't legal on (or a position that can't
    be read) the rest is kept as it is."""
    tokens = line.split()
    if not tokens:
        return line
    try:
        board = _board(fen)
    except ValueError:
        return line
    out: list[str] = []
    for i, token in enumerate(tokens):
        try:
            move = board.parse_uci(token)
        except ValueError:
            return " ".join(out + tokens[i:])
        if not move:  # a null move ("0000"): nothing to play on from
            return " ".join(out + tokens[i:])
        out.append(move.uci())
        board.push(move)
    return " ".join(out)
