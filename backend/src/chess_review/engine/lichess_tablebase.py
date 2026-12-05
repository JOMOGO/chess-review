"""Lichess tablebase API — perfect endgame evaluation for positions with ≤7 pieces."""

import asyncio
import logging

import chess
import httpx

from chess_review.engine.scores import TB_WIN_CP, mated_cp

logger = logging.getLogger(__name__)

# Lichess tablebase categories (side-to-move POV). "cursed-win" and
# "blessed-loss" are wins/losses that the 50-move rule turns into a draw,
# so in a real game they are draws.
_WIN = frozenset({"win", "maybe-win", "syzygy-win"})
_LOSS = frozenset({"loss", "maybe-loss", "syzygy-loss"})
_DRAW = frozenset({"draw", "cursed-win", "blessed-loss"})


def dtm_plies_to_mate_moves(dtm: int) -> int:
    """Lichess's ``dtm`` counts plies (a win is odd, a loss even); mate
    scores everywhere else (Stockfish, ``eval_to_cp``) count moves of the
    winning side. Sign is kept."""
    moves = (abs(dtm) + 1) // 2
    return moves if dtm > 0 else -moves


def tablebase_score(
    board: chess.Board,
    category: str,
    dtm: object,
    checkmate: bool = False,
) -> tuple[int | None, int | None] | None:
    """White-POV ``(eval_cp, eval_mate)`` for a tablebase answer, or
    ``None`` for a category we can't use.

    ``category`` and ``dtm`` are from the side to move's point of view (the
    Lichess API's convention); every other eval in this codebase is
    white-POV, so the sign is flipped for black to move.

    * checkmate -> the signed ``MATED_CP`` sentinel, like Stockfish's mate 0;
    * win / loss with a ``dtm`` -> mate in ``ceil(|dtm| / 2)`` moves;
    * win / loss without ``dtm`` (7 pieces) -> ``±TB_WIN_CP`` centipawns, a
      forced result below every mate score (see ``engine/scores.py``), not
      a fake mate in 1;
    * draw, cursed-win, blessed-loss -> 0 cp.
    """
    stm_sign = 1 if board.turn == chess.WHITE else -1
    if checkmate or board.is_checkmate():
        return mated_cp(board.turn == chess.WHITE), None
    if category in _DRAW:
        return 0, None
    if category in _WIN:
        result = 1
    elif category in _LOSS:
        result = -1
    else:
        return None
    if isinstance(dtm, int) and not isinstance(dtm, bool) and dtm != 0 and (dtm > 0) == (result > 0):
        return None, stm_sign * dtm_plies_to_mate_moves(dtm)
    return stm_sign * result * TB_WIN_CP, None


class LichessTablebaseClient:
    """Query Lichess Syzygy tablebase API for endgame positions.

    One client per analysis job (``AnalysisOrchestrator``). At most
    ``_MAX_CONCURRENT`` requests are in flight at once, whatever the number
    of games analysed in parallel. Like the cloud client it backs off when
    Lichess refuses: a 429 (rate limit) switches the tablebase off for the
    rest of the job at once, and ``_FAIL_LIMIT`` consecutive timeouts,
    connection errors or server errors do the same. While it is off every
    probe returns ``None`` immediately, so the positions go to Stockfish
    instead of each waiting for the 2 s timeout.
    """

    _MAX_CONCURRENT = 3
    _FAIL_LIMIT = 5

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=2.0,
            headers={"User-Agent": "chess-review/0.1"},
        )
        self._sem = asyncio.Semaphore(self._MAX_CONCURRENT)
        self._consecutive_failures = 0
        self._disabled = False

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def disabled(self) -> bool:
        return self._disabled

    def _disable(self, reason: str) -> None:
        if not self._disabled:
            self._disabled = True
            logger.info(
                "Lichess tablebase disabled for this job (%s); endgame positions "
                "go to Stockfish instead.", reason,
            )

    def _note_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._FAIL_LIMIT:
            self._disable(f"{self._consecutive_failures} consecutive timeouts/errors")

    def is_tablebase_position(self, fen: str) -> bool:
        """Check if position has ≤7 pieces (full Lichess tablebase coverage).

        Once a game drops to ≤7 pieces, all remaining positions are also ≤7.
        Requests are fired concurrently so latency is amortized.
        """
        try:
            board = chess.Board(fen)
            return len(board.piece_map()) <= 7
        except Exception:
            return False

    async def probe(self, fen: str) -> dict[str, object] | None:
        """Probe the tablebase for a position.

        Returns eval dict with perfect WDL result, or None if not available.
        """
        if self._disabled or not self.is_tablebase_position(fen):
            return None

        async with self._sem:
            if self._disabled:  # switched off while this one waited
                return None
            try:
                resp = await self._client.get(
                    "https://tablebase.lichess.org/standard",
                    params={"fen": fen},
                )
            except Exception:
                logger.debug("Tablebase probe failed for %s", fen, exc_info=True)
                self._note_failure()
                return None
        if resp.status_code == 429:
            self._disable("rate limited by Lichess (HTTP 429)")
            return None
        if resp.status_code >= 500:
            self._note_failure()
            return None
        # A real answer: the service is reachable.
        self._consecutive_failures = 0
        if resp.status_code != 200:
            return None

        try:
            data = resp.json()
            category = data.get("category")
            if not category:
                return None

            score = tablebase_score(
                chess.Board(fen),
                str(category),
                data.get("dtm"),
                bool(data.get("checkmate")),
            )
            if score is None:
                return None
            eval_cp, eval_mate = score

            # Best move
            moves = data.get("moves", [])
            best_uci = moves[0]["uci"] if moves else ""

            return {
                "engine": "lichess-tablebase",
                "depth": 254,  # tablebase = perfect depth
                "eval_cp": eval_cp,
                "eval_mate": eval_mate,
                "best_move_uci": best_uci,
                "pv": best_uci,
                "nodes": 0,
            }

        except Exception:
            logger.debug("Tablebase probe failed for %s", fen, exc_info=True)
            return None
