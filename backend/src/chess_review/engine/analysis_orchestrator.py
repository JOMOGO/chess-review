"""Orchestrates two-tier analysis: Lichess cloud -> Stockfish inventory -> deep pass."""

import logging
from datetime import datetime, timezone

import chess

from chess_review.analysis.winning import WINNING_CP
from chess_review.config import settings
from chess_review.engine.lichess_cloud import LichessCloudClient
from chess_review.engine.lichess_tablebase import LichessTablebaseClient
from chess_review.engine.scores import FORCED_RESULT_CP, TB_WIN_CP, win_percent
from chess_review.engine.scores import MATED_CP as MATED_CP
from chess_review.engine.scores import mated_cp as mated_cp
from chess_review.engine.stockfish_pool import StockfishPool, engine_eval_name, eval_engine_name

logger = logging.getLogger(__name__)


def score_to_cp(info: chess.engine.InfoDict) -> tuple[int | None, int | None]:
    """Extract centipawn and mate scores from White's perspective."""
    score = info.get("score")
    if score is None:
        return None, None
    pov = score.white()
    if pov.is_mate():
        mate = pov.mate()
        if mate == 0:
            # Stockfish reports a checkmated position as "mate 0" relative to
            # the side to move. An int 0 can't carry a sign, so store it as a
            # signed centipawn sentinel instead (python-chess keeps the sign in
            # MateGiven vs Mate(-0), which .score(mate_score=...) resolves).
            return pov.score(mate_score=MATED_CP), None
        return None, mate
    return pov.score(), None


# Engine name and depth of an eval read off the board itself (checkmate or
# stalemate): exact, so it ranks with the tablebase above any search depth
# and every later run finds it in the cache.
TERMINAL_ENGINE = "terminal"
EXACT_DEPTH = 254


def terminal_eval(fen: str) -> dict[str, object] | None:
    """The eval of a position without legal moves, or ``None``.

    Checkmate is the signed ``MATED_CP`` sentinel (what ``score_to_cp``
    makes of Stockfish's "mate 0"), stalemate 0 cp. No engine needed:
    Stockfish only reports depth 0 there, which never reached the cache's
    depth threshold, so such positions used to be searched on every run.
    """
    try:
        board = chess.Board(fen)
    except ValueError:
        return None
    if any(board.legal_moves):
        return None
    eval_cp = mated_cp(board.turn == chess.WHITE) if board.is_check() else 0
    return {
        "engine": TERMINAL_ENGINE,
        "depth": EXACT_DEPTH,
        "eval_cp": eval_cp,
        "eval_mate": None,
        "best_move_uci": "",
        "pv": "",
        "nodes": 0,
        "computed_at": datetime.now(timezone.utc),
    }


class AnalysisOrchestrator:
    """Coordinates Lichess cloud checks and local Stockfish analysis."""

    def __init__(self, sf_pool: StockfishPool) -> None:
        self._sf = sf_pool
        self._cloud = LichessCloudClient() if settings.lichess_cloud_enabled else None
        self._tablebase = LichessTablebaseClient()
        self._inventory_depth = settings.inventory_depth
        self._deep_depth = settings.deep_depth

    async def close(self) -> None:
        if self._cloud:
            await self._cloud.close()
        await self._tablebase.close()

    async def prefetch_non_sf(
        self,
        fen: str,
        target_depth: int,
        *,
        ply: int | None = None,
        cloud: bool = True,
    ) -> dict[str, object] | None:
        """Try everything except local Stockfish: a position without legal
        moves (``terminal_eval``), then the tablebase, then the Lichess
        cloud. Returns None if none of them answers.

        Used by the per-game flow to fan out non-SF lookups in parallel before
        serializing local-Stockfish calls onto a pinned engine. The flow then
        calls ``analyze_position`` with ``prefetch=False`` for the misses, so
        each position is looked up here once. ``cloud=False`` leaves the
        cloud out (the deep pass, for a position this run already asked).
        """
        terminal = terminal_eval(fen)
        if terminal:
            return terminal

        tb = await self._tablebase.probe(fen)
        if tb:
            tb["computed_at"] = datetime.now(timezone.utc)
            return tb

        cloud_eligible = cloud and self._cloud and (ply is None or ply <= settings.cloud_max_ply)
        if cloud_eligible:
            hit = await self._cloud.get_eval(fen, min_depth=target_depth)  # type: ignore[union-attr]
            if hit:
                best_uci = ""
                pv_str = hit.get("pv", "")
                if isinstance(pv_str, str) and pv_str:
                    best_uci = pv_str.split()[0]
                return {
                    "engine": "lichess-cloud",
                    "depth": hit["depth"],
                    "eval_cp": hit["eval_cp"],
                    "eval_mate": hit["eval_mate"],
                    "best_move_uci": best_uci,
                    "pv": _truncate_pv(pv_str, 5),
                    "nodes": hit.get("nodes"),
                    "computed_at": datetime.now(timezone.utc),
                }
        return None

    async def analyze_position(
        self,
        fen: str,
        min_depth: int | None = None,
        *,
        game: object | None = None,
        ply: int | None = None,
        engine: object | None = None,
        prefetch: bool = True,
        nodes: int | None = None,
        timeout: float | None = None,
    ) -> dict[str, object]:
        """Analyze a single position. Returns eval dict.

        Priority: no legal moves (exact) > tablebase (perfect) > cloud cache
        > local Stockfish. ``prefetch=False`` skips the tablebase and cloud
        (the caller already asked them via ``prefetch_non_sf``).

        ``nodes`` caps the Stockfish search besides ``min_depth``;
        ``timeout`` is the generous upper bound in seconds after which the
        pinned engine counts as hung (see ``StockfishPool.analyse_on``).

        ``game`` is a stable per-game token forwarded to the Stockfish pool to
        keep the TT warm across positions of the same game.

        ``ply`` is an optional position-ply hint. When provided and greater
        than ``settings.cloud_max_ply``, the Lichess cloud check is skipped
        because cloud coverage drops off sharply after the opening.

        ``engine`` is an optional pinned engine acquired via
        :meth:`StockfishPool.acquire`. When provided, local Stockfish runs on
        that engine directly (no pool semaphore handoff) — used by the
        per-game flow to preserve transposition-table locality.
        """
        target_depth = min_depth or self._inventory_depth

        if prefetch:
            prefetched = await self.prefetch_non_sf(fen, target_depth, ply=ply)
            if prefetched:
                return prefetched
        else:
            terminal = terminal_eval(fen)
            if terminal:
                return terminal

        # Local Stockfish
        if not self._sf.available:
            raise RuntimeError("Stockfish not available")

        board = chess.Board(fen)
        if engine is not None:
            info = await self._sf.analyse_on(
                engine, board, target_depth, game=game, nodes=nodes, timeout=timeout,  # type: ignore[arg-type]
            )
            # The name the engine itself reports ("Stockfish 19" ->
            # "stockfish-19"), also for a binary set with
            # CHESS_REVIEW_STOCKFISH_PATH.
            engine_name = engine_eval_name(engine)
        else:
            info = await self._sf.analyse(board, target_depth, game=game)
            engine_name = eval_engine_name(self._sf.engine_name)
        cp, mate = score_to_cp(info)
        pv_moves = info.get("pv", [])
        best_uci = pv_moves[0].uci() if pv_moves else ""
        pv_str = " ".join(m.uci() for m in pv_moves[:5])

        return {
            "engine": engine_name,
            "depth": info.get("depth", target_depth),
            "eval_cp": cp,
            "eval_mate": mate,
            "best_move_uci": best_uci,
            "pv": pv_str,
            "nodes": info.get("nodes"),
            "computed_at": datetime.now(timezone.utc),
        }


def _truncate_pv(pv: str | object, max_moves: int) -> str:
    if not isinstance(pv, str):
        return ""
    parts = pv.split()
    return " ".join(parts[:max_moves])


# --- move classification thresholds (centipawns, mover's point of view) -------

# Ordinary grading of the centipawn loss.
BEST_MAX_LOSS = 10        # loss < 10            -> best
GOOD_MAX_LOSS = 40        # loss < 40            -> good
INACCURACY_MAX_LOSS = 100  # loss < 100          -> inaccuracy
MISTAKE_MAX_LOSS = 300    # loss < 300           -> mistake, else blunder

# "miss": the won position is gone after the move.
MISS_AFTER_BELOW = 100
MISS_MIN_LOSS = 150

# Damping applies in a clearly decided position: winning by at least
# DECIDED_WIN_CP with the best move and still at least STILL_WINNING_CP after
# the played move, or at most DECIDED_LOSS_CP whatever is played.
DECIDED_WIN_CP = 500
STILL_WINNING_CP = 300
DECIDED_LOSS_CP = -300

_CLASS_ORDER = ("best", "good", "inaccuracy", "mistake", "blunder")


def _grade(loss: float) -> str:
    """Ordinary grade of a centipawn loss (without ``best``)."""
    if loss < GOOD_MAX_LOSS:
        return "good"
    if loss < INACCURACY_MAX_LOSS:
        return "inaccuracy"
    if loss < MISTAKE_MAX_LOSS:
        return "mistake"
    return "blunder"


def _chance_drop(loss_at_equality: int) -> float:
    """Drop in winning chances (percentage points) that a loss of
    ``loss_at_equality`` cp costs in a level position."""
    return win_percent(0) - win_percent(-loss_at_equality)


def _damped_grade(best: int, actual: int) -> str:
    """Grade a decided position's move by the winning chances it gives
    away, with the ordinary 40/100/300 cp thresholds converted to the drop
    in winning chances they cost in a level position (3.7 / 9.1 / 25.1
    percentage points)."""
    drop = win_percent(best) - win_percent(actual)
    if drop < _chance_drop(GOOD_MAX_LOSS):
        return "good"
    if drop < _chance_drop(INACCURACY_MAX_LOSS):
        return "inaccuracy"
    if drop < _chance_drop(MISTAKE_MAX_LOSS):
        return "mistake"
    return "blunder"


def _unknown_mate_distance_on_both_sides(best: int, actual: int) -> bool:
    """Both evals are a forced result for the same side, and one of them is
    a tablebase win without a known distance to mate (``±TB_WIN_CP``). The
    two can't be compared: the difference is only the mate distance, and
    one of those is unknown."""
    same_forced = (
        (best >= FORCED_RESULT_CP and actual >= FORCED_RESULT_CP)
        or (best <= -FORCED_RESULT_CP and actual <= -FORCED_RESULT_CP)
    )
    return same_forced and TB_WIN_CP in (abs(best), abs(actual))


def classify_move(
    cp_before: int,
    cp_after_actual: int,
    cp_after_best: int,
    mover_is_white: bool,
    *,
    won_before: bool = False,
) -> tuple[str, int]:
    """Classify a move. Returns ``(classification, cp_loss)``.

    Inputs are White-POV centipawns (``eval_to_cp`` scale: mate in n is
    ``±(10000 - 10n)``); internally everything is flipped to the mover's
    point of view. ``best`` is the eval after the engine's move, ``actual``
    the eval after the played move and ``loss = max(0, best - actual)``,
    which is returned as ``cp_loss``. One exception: when both are a forced
    result for the same side and one of them is a tablebase win without a
    known distance to mate (``±TB_WIN_CP``), ``loss`` is 0 — only the mate
    distance differs, and it is unknown.

    ``won_before`` says whether the mover held a won position (see
    ``analysis/winning.py``: at least +200 for four consecutive plies) up to
    this move. The caller works that out from the game's history; a single
    move can't.

    Rules, first match wins:

    1. ``best`` — ``loss < 10``. Always, also in a won or lost position.
    2. ``miss`` — ``won_before``, the best move keeps at least +200
       (``WINNING_CP``), the played move leaves less than +100 and
       ``loss >= 150``: a won position given away.
    3. Damping, in a clearly decided position: either the best move keeps
       at least +500 and the played move still leaves at least +300 (still
       clearly winning), or the best move is at most -300 (lost whatever you
       play). The grade comes from the drop in winning chances (Lichess's
       win-% curve, ``engine/scores.py``) instead of raw centipawns, using
       the ordinary thresholds converted to winning chances in a level
       position: < 3.7 points ``good``, < 9.1 ``inaccuracy``, < 25.1
       ``mistake``. So +900 -> +750 is ``good``, but -350 -> -1500 or
       mate -> +600 is a ``mistake``; moving around inside a mate or a
       tablebase win/loss is ``good``. Damping never grades harsher than
       the ordinary rule would.
       A move that loses a forced result (forced mate or tablebase win
       -> no longer forced) or allows one (-> forced mate or tablebase loss
       against you) is at least an ``inaccuracy`` here.
    4. Ordinary grading of ``loss``: < 40 ``good``, < 100 ``inaccuracy``,
       < 300 ``mistake``, otherwise ``blunder``. This also covers a move
       that turns a won position (best >= +500) into one below +300, and
       any position that isn't clearly decided.
    """
    sign = 1 if mover_is_white else -1
    best = sign * cp_after_best
    actual = sign * cp_after_actual
    loss = max(0, best - actual)
    if _unknown_mate_distance_on_both_sides(best, actual):
        loss = 0

    if loss < BEST_MAX_LOSS:
        return "best", loss

    if (
        won_before
        and best >= WINNING_CP
        and actual < MISS_AFTER_BELOW
        and loss >= MISS_MIN_LOSS
    ):
        return "miss", loss

    decided = (best >= DECIDED_WIN_CP and actual >= STILL_WINNING_CP) or best <= DECIDED_LOSS_CP
    if decided:
        cls = _damped_grade(best, actual)
        forced_changed = (
            best >= FORCED_RESULT_CP > actual          # forced win given up
            or actual <= -FORCED_RESULT_CP < best      # forced loss allowed
        )
        if forced_changed and _CLASS_ORDER.index(cls) < _CLASS_ORDER.index("inaccuracy"):
            cls = "inaccuracy"
        ordinary = _grade(loss)
        if _CLASS_ORDER.index(ordinary) < _CLASS_ORDER.index(cls):
            cls = ordinary
        return cls, loss

    return _grade(loss), loss


# Endgame: the pieces of both sides together are worth at most this much
# (queen 9, rook 5, bishop and knight 3; pawns and kings don't count).
ENDGAME_MAX_PIECE_POINTS = 26
_PIECE_POINTS = {chess.QUEEN: 9, chess.ROOK: 5, chess.BISHOP: 3, chess.KNIGHT: 3}


def piece_points(board: chess.Board, color: chess.Color) -> int:
    """Material of ``color``'s pieces, pawns and king not counted."""
    return sum(
        points * len(board.pieces(piece_type, color))
        for piece_type, points in _PIECE_POINTS.items()
    )


def classify_phase(board: chess.Board, ply: int) -> str:
    """Classify the game phase of a position.

    * ``opening`` — ply <= 20 and at least 24 non-king units (pieces and
      pawns) still on the board.
    * ``endgame`` — the pieces of both sides together are worth at most
      ``ENDGAME_MAX_PIECE_POINTS`` (26) points (Q 9, R 5, B/N 3), whatever
      the number of pawns. Pawns don't decide the phase: rook + five pawns
      against rook + five pawns is a rook endgame. 26 points is two rooks
      and a minor piece each, or a queen and a minor piece each, so all
      textbook endings count, and so does a lopsided position with few
      pieces (two queens against a bare king); queen + rook against queen +
      rook (28) is still a middlegame.
    * ``middlegame`` — everything else.
    """
    total_non_king = chess.popcount(board.occupied & ~board.kings)
    if ply <= 20 and total_non_king >= 24:
        return "opening"
    if piece_points(board, chess.WHITE) + piece_points(board, chess.BLACK) <= ENDGAME_MAX_PIECE_POINTS:
        return "endgame"
    return "middlegame"


def eval_to_cp(eval_cp: int | None, eval_mate: int | None) -> int:
    """Convert eval to centipawns. Mate scores mapped to large values.

    ``eval_mate == 0`` is ambiguous (its sign is lost) and is no longer
    written: ``score_to_cp`` stores checkmated positions as ``MATED_CP`` and
    migration 2 rewrote older rows. Callers must not pass ``(None, None)``
    for a real position — that means "no evaluation", not "equal".
    """
    if eval_cp is not None:
        return eval_cp
    if eval_mate is not None:
        # Positive mate = white mates, negative = black mates
        if eval_mate > 0:
            return 10000 - eval_mate * 10
        return -10000 - eval_mate * 10
    return 0
