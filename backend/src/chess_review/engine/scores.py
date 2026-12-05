"""Score scale shared by every evaluation source (white POV, centipawns).

Stockfish, the Lichess cloud and the Lichess tablebase all end up on one
centipawn scale via ``eval_to_cp`` (``analysis_orchestrator.py``):

* ordinary evaluations are centipawns;
* mate in ``n`` moves is ``±(10000 - 10 * n)``, so mate in 1 is 9990;
* a checkmated position is ``±MATED_CP`` (10000);
* a tablebase win without a known distance to mate is ``±TB_WIN_CP``.

Everything at or beyond ``±FORCED_RESULT_CP`` is a forced result (a forced
mate, or a tablebase win), not an engine's estimate.
"""

import math

# Centipawn value of "already checkmated" (white POV sign). Same scale as
# ``eval_to_cp``'s mate mapping, where mate-in-1 is 9990.
MATED_CP = 10000

# A tablebase win whose distance to mate is unknown (the Lichess tablebase
# gives no ``dtm`` for 7-piece positions). It is a forced win, so it sits in
# the forced-result range, but below every mate score a game can produce
# (mate in 200 moves would be 8000; the longest tablebase mate is far
# shorter). When the tablebase later reports the distance to mate, the
# winning side's eval therefore only rises: no artificial drop, and no
# artificial "loss" on the winner's move.
TB_WIN_CP = 8000

# |cp| >= this: a forced result (mate score or tablebase win).
FORCED_RESULT_CP = TB_WIN_CP


def mated_cp(white_to_move: bool) -> int:
    """White-POV centipawn value of a checkmated position. In a checkmate
    the side to move is the side that has been mated."""
    return -MATED_CP if white_to_move else MATED_CP


def win_percent(cp: float) -> float:
    """White's winning chances in percent for a white-POV centipawn eval.

    Lichess's sigmoid: ``50 + 50 * (2 / (1 + exp(-0.00368208 * cp)) - 1)``.
    It saturates, so mate scores need no clamping (0 to 100).
    """
    x = max(-20000.0, min(20000.0, float(cp)))
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * x)) - 1.0)
