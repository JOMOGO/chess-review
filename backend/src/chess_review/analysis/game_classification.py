"""Classify one game's moves from already-computed position evaluations.

Shared by the live analysis pipeline (``taskqueue/tasks.py``) and by the
startup migration that re-classifies stored games without engine work
(``migrations.py``), so both produce identical results.

``moves`` are objects with the attributes of :class:`GameMove` that the
classifier reads (``id``, ``ply``, ``uci``, ``is_user_move``,
``position_before_id``, ``position_after_id``, ``position_after.fen_key``,
``position_before.fen_key``) and writes (``eval_before_cp``,
``eval_after_cp``, ``cp_loss``, ``classification``, ``phase``). Both ORM
``GameMove`` rows and the light :class:`MoveView` qualify. Moves must be
ordered by ply.

``move_evals`` maps ``str(position_id)`` to an eval entry dict with at least
``eval_cp``, ``eval_mate``, ``best_move_uci`` and ``pv``.

The result also carries the game's accuracy per colour
(``GameClassification.accuracy``); the caller stores it on the ``Game`` row,
so the analysis and the re-classify migrations store the same numbers.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Sequence

import chess
from sqlalchemy import delete, insert

from chess_review.analysis.endgames import detect_won_endgame
from chess_review.analysis.motifs import detect_motifs
from chess_review.analysis.winning import won_run_starts
from chess_review.analytics.accuracy import game_accuracy_values
from chess_review.engine.analysis_orchestrator import (
    classify_move,
    classify_phase,
    eval_to_cp,
)
from chess_review.engine.scores import MATED_CP
from chess_review.models import EndgameReach, MoveTactic
from chess_review.util.uci import same_move, standard_line, standard_uci

logger = logging.getLogger(__name__)

EvalEntry = dict[str, object]


@dataclass
class PositionView:
    fen_key: str


@dataclass
class MoveView:
    """Minimal stand-in for a ``GameMove`` row (used by the migration)."""

    id: uuid.UUID
    ply: int
    uci: str
    is_user_move: bool
    position_before_id: uuid.UUID
    position_after_id: uuid.UUID
    position_before: PositionView
    position_after: PositionView
    eval_before_cp: int | None = None
    eval_after_cp: int | None = None
    cp_loss: int | None = None
    classification: str | None = None
    phase: str | None = None


@dataclass
class GameClassification:
    motifs: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    endgame_reach: dict[str, Any] | None = None
    # The game's stored accuracy columns (``analytics.accuracy.ACCURACY_COLUMNS``)
    # computed from the moves just classified; the caller writes them on the
    # ``Game`` row together with ``analyzed_at``.
    accuracy: dict[str, float | None] = field(default_factory=dict)


def has_eval(entry: EvalEntry | None) -> bool:
    """True if ``entry`` carries a usable score (cp or mate)."""
    return bool(entry) and (
        entry.get("eval_cp") is not None or entry.get("eval_mate") is not None  # type: ignore[union-attr]
    )


def is_forced(fen_key: str) -> bool:
    """Exactly one legal move in this position."""
    try:
        return chess.Board(fen_key + " 0 1").legal_moves.count() == 1
    except ValueError:
        return False


def forced_score(
    eval_cp: int | None, eval_mate: int | None, mover_white: bool,
) -> tuple[int | None, int | None]:
    """White-POV score of a forced-move position from the score of the
    position after its only move.

    Ordinary centipawns carry over unchanged (white POV, the mover has no
    choice). A mate distance counts the winning side's moves, so it grows by
    one when the forced mover is the side that mates, and stays the same
    when the mover is the side being mated. A checkmate after the move (the
    signed ``MATED_CP`` sentinel) means the forced move itself mates: mate
    in 1 for the mover. A tablebase win without a distance (``±TB_WIN_CP``)
    carries over.
    """
    if eval_mate is not None:
        if eval_mate == 0:
            return eval_cp, eval_mate
        winner_white = eval_mate > 0
        if winner_white == mover_white:
            return None, eval_mate + (1 if eval_mate > 0 else -1)
        return None, eval_mate
    if eval_cp is not None and abs(eval_cp) == MATED_CP:
        return None, 1 if mover_white else -1
    return eval_cp, eval_mate


def forced_entry(
    after: EvalEntry, forced_uci: str, mover_white: bool | None = None,
) -> EvalEntry:
    """Eval of a forced-move position = eval of the position after the
    forced move (the mover has no choice).

    With ``mover_white`` (the side to move in the forced position) a mate
    score is adjusted to the right distance (``forced_score``). Without it
    the score is copied as it is, which is what the released migration
    steps did and keep doing."""
    after_pv = after.get("pv") or ""
    pv = " ".join(([forced_uci] + str(after_pv).split())[:5])
    eval_cp = after.get("eval_cp")
    eval_mate = after.get("eval_mate")
    if mover_white is not None:
        eval_cp, eval_mate = forced_score(eval_cp, eval_mate, mover_white)  # type: ignore[arg-type]
    return {
        "eval_cp": eval_cp,
        "eval_mate": eval_mate,
        "best_move_uci": forced_uci,
        "pv": pv,
        "engine": after.get("engine", ""),
        "depth": after.get("depth", 0),
    }


def fill_forced_positions(moves: Sequence[Any], move_evals: dict[str, EvalEntry]) -> list[str]:
    """Derive evals for forced-move positions that have none of their own,
    from the position after the (only) move. Returns the filled ids."""
    filled: list[str] = []
    for move in moves:
        pid_before = str(move.position_before_id)
        if has_eval(move_evals.get(pid_before)):
            continue
        after = move_evals.get(str(move.position_after_id))
        if not has_eval(after) or not is_forced(move.position_before.fen_key):
            continue
        move_evals[pid_before] = forced_entry(after, move.uci)  # type: ignore[arg-type]
        filled.append(pid_before)
    return filled


def missing_positions(moves: Sequence[Any], move_evals: dict[str, EvalEntry]) -> set[str]:
    """Position ids (before or after any move) without a usable eval."""
    missing: set[str] = set()
    for move in moves:
        for pid in (str(move.position_before_id), str(move.position_after_id)):
            if not has_eval(move_evals.get(pid)):
                missing.add(pid)
    return missing


def classify_game_moves(
    moves: Sequence[Any],
    user_color: str,
    move_evals: dict[str, EvalEntry],
) -> GameClassification:
    """Label every move and detect motifs + the won-endgame entry point.

    Raises ``ValueError`` if any position lacks an evaluation — a missing
    eval must never be classified as if it were 0.00.
    """
    missing = missing_positions(moves, move_evals)
    if missing:
        raise ValueError(f"{len(missing)} position(s) without evaluation")

    out = GameClassification()
    scores: list[tuple[int, int]] = []
    for move in moves:
        be = move_evals[str(move.position_before_id)]
        ae = move_evals[str(move.position_after_id)]
        scores.append((
            eval_to_cp(be.get("eval_cp"), be.get("eval_mate")),  # type: ignore[arg-type]
            eval_to_cp(ae.get("eval_cp"), ae.get("eval_mate")),  # type: ignore[arg-type]
        ))

    # Won-position runs per colour (shared definition, analysis/winning.py),
    # over the evals after each ply.
    won_from: dict[bool, list[int | None]] = {
        white: won_run_starts([
            (m.ply, cp_after if white else -cp_after)
            for m, (_, cp_after) in zip(moves, scores)
        ])
        for white in (True, False)
    }

    board = chess.Board()
    for i, move in enumerate(moves):
        be = move_evals[str(move.position_before_id)]
        cp_before, cp_after = scores[i]
        best_uci = str(be.get("best_move_uci") or "")
        fen_before = move.position_before.fen_key
        # The stored best move may write castling as king-takes-rook (the
        # Lichess cloud does): read it on the position before comparing.
        played_best = bool(best_uci) and same_move(fen_before, best_uci, move.uci)

        if not best_uci:
            cp_after_best = cp_before
        elif played_best:
            cp_after_best = cp_after
        else:
            cp_after_best = cp_before

        mover_is_white = move.ply % 2 == 1
        # The position before this move is the one after the previous ply.
        won_before = (
            i > 0
            and moves[i - 1].ply == move.ply - 1
            and won_from[mover_is_white][i - 1] is not None
        )
        classification, cp_loss = classify_move(
            cp_before, cp_after, cp_after_best, mover_is_white, won_before=won_before,
        )

        move.eval_before_cp = cp_before
        move.eval_after_cp = cp_after
        move.cp_loss = cp_loss
        move.classification = classification
        move.phase = classify_phase(board, move.ply)

        # Motif detection on user mistakes/blunders/misses where the engine
        # recommended a different move. The detector runs on the engine's
        # preferred line (the tactic the user missed), not on the move that
        # was played.
        if (
            move.is_user_move
            and classification in ("mistake", "blunder", "miss")
            and best_uci
            and not played_best
        ):
            pv_str = be.get("pv", "")
            if isinstance(pv_str, str):
                eval_mate = be.get("eval_mate")
                try:
                    motifs = detect_motifs(
                        board.fen(),
                        standard_uci(fen_before, best_uci),
                        standard_line(fen_before, pv_str),
                        eval_mate if isinstance(eval_mate, int) else None,
                    )
                except Exception:
                    logger.exception("Motif detection failed for move %s", move.id)
                    motifs = []
                for motif in motifs:
                    out.motifs.append((move.id, motif))

        try:
            board.push_uci(move.uci)
        except Exception:
            pass

    # Endgame reach: first ply where the user holds a won position
    # (analysis/winning.py) within the endgame phase. At most one per game.
    out.endgame_reach = detect_won_endgame(list(moves), user_color)
    out.accuracy = game_accuracy_values(moves)
    return out


async def replace_game_findings(
    conn: Any,
    game_id: uuid.UUID,
    move_ids: Sequence[uuid.UUID],
    result: GameClassification,
    user_result: str,
) -> None:
    """Replace the game's ``MoveTactic`` and ``EndgameReach`` rows with
    ``result``. ``conn`` is an ``AsyncSession`` or ``AsyncConnection``.

    Delete-then-insert keeps (re)classification idempotent and avoids the
    unique indexes on ``move_tactics(game_move_id, motif)`` and
    ``endgame_reaches(game_id)``.
    """
    if move_ids:
        await conn.execute(delete(MoveTactic).where(MoveTactic.game_move_id.in_(list(move_ids))))
    await conn.execute(delete(EndgameReach).where(EndgameReach.game_id == game_id))

    motif_rows, reach_rows = finding_rows(game_id, result, user_result)
    if motif_rows:
        await conn.execute(insert(MoveTactic), motif_rows)
    if reach_rows:
        await conn.execute(insert(EndgameReach), reach_rows)


def finding_rows(
    game_id: uuid.UUID,
    result: GameClassification,
    user_result: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Insert parameter rows for ``MoveTactic`` and ``EndgameReach``."""
    seen: set[tuple[uuid.UUID, str]] = set()
    motif_rows: list[dict[str, Any]] = []
    for move_id, motif in result.motifs:
        if (move_id, motif) in seen:
            continue
        seen.add((move_id, motif))
        motif_rows.append({"game_move_id": move_id, "motif": motif})

    reach_rows: list[dict[str, Any]] = []
    reach = result.endgame_reach
    if reach is not None:
        reach_rows.append({
            "game_id": game_id,
            "entry_ply": reach["entry_ply"],
            "bucket": reach["bucket"],
            "user_cp_at_entry": reach["user_cp_at_entry"],
            "converted": user_result == "win",
        })
    return motif_rows, reach_rows
