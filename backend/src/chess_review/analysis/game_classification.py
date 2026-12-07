"""Classify one game's moves from already-computed position evaluations.

Shared by the live analysis pipeline (``taskqueue/tasks.py``) and by the
startup migration that re-classifies stored games without engine work
(``migrations.py``), so both produce identical results.

``moves`` are objects with the attributes of :class:`GameMove` that the
classifier reads (``id``, ``ply``, ``uci``, ``is_user_move``,
``position_before_id``, ``position_after_id``, ``position_after.fen_key``,
``position_before.fen_key``) and writes (``eval_before_cp``,
``eval_after_cp``, ``cp_loss``, ``classification``, ``phase``,
``hung_piece_loss``). Both ORM ``GameMove`` rows and the light
:class:`MoveView` qualify. Moves must be ordered by ply.

``move_evals`` maps ``str(position_id)`` to an eval entry dict with at least
``eval_cp``, ``eval_mate``, ``best_move_uci`` and ``pv``.

The result also carries the game's accuracy per colour
(``GameClassification.accuracy``); the caller stores it on the ``Game`` row,
so the analysis and the re-classify migrations store the same numbers.

Facts the recommendations need per game or per move are stored here too, so
no request has to recompute them from every move: the user's first won
position (``WonPosition``, through ``replace_game_findings``) and, per user
blunder or miss, the material left hanging (``GameMove.hung_piece_loss``).
``store_game_facts`` computes the same values from stored moves (migration
22 and test fixtures).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Sequence, cast

import chess
from sqlalchemy import Table, and_, bindparam, delete, insert, select, update
from sqlalchemy.orm import aliased

from chess_review.analysis.endgames import detect_won_endgame
from chess_review.analysis.hung_piece import HUNG_PIECE_GRADES, hung_piece_loss
from chess_review.analysis.motifs import detect_motifs
from chess_review.analysis.winning import won_position, won_run_starts
from chess_review.analytics.accuracy import game_accuracy_values
from chess_review.engine.analysis_orchestrator import (
    classify_move,
    classify_phase,
    eval_to_cp,
)
from chess_review.engine.scores import MATED_CP
from chess_review.models import EndgameReach, Game, GameMove, MoveTactic, Position, WonPosition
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
    hung_piece_loss: int | None = None


@dataclass
class GameClassification:
    motifs: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    endgame_reach: dict[str, Any] | None = None
    # The game's stored accuracy columns (``analytics.accuracy.ACCURACY_COLUMNS``)
    # computed from the moves just classified; the caller writes them on the
    # ``Game`` row together with ``analyzed_at``.
    accuracy: dict[str, float | None] = field(default_factory=dict)
    # The user's first won position, ``(won_from_ply, slip_ply)``
    # (``analysis/winning.py::won_position``), or None; stored as a
    # ``WonPosition`` row by ``replace_game_findings``.
    won_position: tuple[int, int] | None = None


def game_won_position(moves: Sequence[Any], user_color: str) -> tuple[int, int] | None:
    """``winning.won_position`` of a game from its classified moves
    (``ply``, ``eval_after_cp`` (White's point of view), ``is_user_move``,
    ``classification``; in ply order), from the user's point of view."""
    sign = 1 if user_color == "white" else -1
    return won_position(
        [(m.ply, None if m.eval_after_cp is None else sign * m.eval_after_cp) for m in moves],
        [(m.ply, m.classification) for m in moves if m.is_user_move],
    )


def move_hung_piece_loss(
    is_user_move: bool, classification: str | None,
    fen_before: str | None, fen_after: str, uci: str | None, user_color: str,
) -> int | None:
    """The value stored in ``GameMove.hung_piece_loss``: ``hung_piece_loss``
    for a user move graded blunder or miss, else None."""
    if not is_user_move or classification not in HUNG_PIECE_GRADES:
        return None
    return hung_piece_loss(fen_before, fen_after, uci, user_color == "white")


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
    # Stored facts the recommendations read (see the module docstring).
    for move in moves:
        move.hung_piece_loss = move_hung_piece_loss(
            move.is_user_move, move.classification, move.position_before.fen_key,
            move.position_after.fen_key, move.uci, user_color,
        )
    out.won_position = game_won_position(moves, user_color)
    return out


async def replace_game_findings(
    conn: Any,
    game_id: uuid.UUID,
    move_ids: Sequence[uuid.UUID],
    result: GameClassification,
    user_result: str,
) -> None:
    """Replace the game's ``MoveTactic``, ``EndgameReach`` and
    ``WonPosition`` rows with ``result``. ``conn`` is an ``AsyncSession`` or
    ``AsyncConnection``.

    Delete-then-insert keeps (re)classification idempotent and avoids the
    unique indexes on ``move_tactics(game_move_id, motif)`` and
    ``endgame_reaches(game_id)`` and the key of ``won_positions``.
    """
    if move_ids:
        await conn.execute(delete(MoveTactic).where(MoveTactic.game_move_id.in_(list(move_ids))))
    await conn.execute(delete(EndgameReach).where(EndgameReach.game_id == game_id))
    await conn.execute(delete(WonPosition).where(WonPosition.game_id == game_id))

    motif_rows, reach_rows = finding_rows(game_id, result, user_result)
    if motif_rows:
        await conn.execute(insert(MoveTactic), motif_rows)
    if reach_rows:
        await conn.execute(insert(EndgameReach), reach_rows)
    won_rows = won_position_rows(game_id, result.won_position)
    if won_rows:
        await conn.execute(insert(WonPosition), won_rows)


def won_position_rows(
    game_id: uuid.UUID, won: tuple[int, int] | None,
) -> list[dict[str, Any]]:
    """Insert parameter rows for ``WonPosition`` (none or one)."""
    if won is None:
        return []
    return [{"game_id": game_id, "won_from_ply": won[0], "slip_ply": won[1]}]


async def store_game_facts(conn: Any, game_ids: Sequence[uuid.UUID]) -> tuple[int, int]:
    """Compute the stored facts (``WonPosition`` rows and
    ``GameMove.hung_piece_loss``) of already classified games from their
    stored moves, with the same functions the classification uses, and
    replace what was stored. Games without ``analyzed_at`` get nothing.
    ``conn`` is an ``AsyncSession`` or ``AsyncConnection``; ``game_ids``
    at most a few hundred (one ``IN`` list). Returns (won positions, moves
    given a value).

    Used by migration 22 for games classified before the values were
    stored, and by test fixtures that write classified moves directly."""
    ids = list(game_ids)
    if not ids:
        return 0, 0
    colours = dict((await conn.execute(
        select(Game.id, Game.user_color).where(Game.id.in_(ids), Game.analyzed_at.isnot(None))
    )).all())
    await conn.execute(delete(WonPosition).where(WonPosition.game_id.in_(ids)))
    await conn.execute(
        update(GameMove)
        .where(GameMove.game_id.in_(ids), GameMove.hung_piece_loss.isnot(None))
        .values(hung_piece_loss=None)
    )
    if not colours:
        return 0, 0

    analysed = list(colours)
    moves = (await conn.execute(
        select(
            GameMove.game_id, GameMove.ply, GameMove.eval_after_cp,
            GameMove.is_user_move, GameMove.classification,
        )
        .where(GameMove.game_id.in_(analysed))
        .order_by(GameMove.game_id, GameMove.ply)
    )).all()
    by_game: dict[uuid.UUID, list[Any]] = {}
    for m in moves:
        by_game.setdefault(m.game_id, []).append(m)
    won_rows: list[dict[str, Any]] = []
    for gid, game_moves in by_game.items():
        won_rows += won_position_rows(gid, game_won_position(game_moves, colours[gid]))

    # Only user blunders and misses get a value: read their positions alone.
    before = aliased(Position)
    after = aliased(Position)
    graded = (await conn.execute(
        select(
            GameMove.id, GameMove.game_id, GameMove.uci,
            before.fen_key.label("fen_before"), after.fen_key.label("fen_after"),
        )
        .join(before, before.id == GameMove.position_before_id)
        .join(after, after.id == GameMove.position_after_id)
        .where(and_(
            GameMove.game_id.in_(analysed),
            GameMove.is_user_move.is_(True),
            GameMove.classification.in_(HUNG_PIECE_GRADES),
        ))
    )).all()
    hung_updates = [
        {"b_id": r.id, "b_loss": loss}
        for r in graded
        if (loss := hung_piece_loss(
            r.fen_before, r.fen_after, r.uci, colours[r.game_id] == "white",
        )) is not None
    ]

    if won_rows:
        await conn.execute(insert(WonPosition), won_rows)
    if hung_updates:
        # The table, not the entity: an executemany UPDATE matched on id.
        gm = cast(Table, GameMove.__table__)
        await conn.execute(
            update(gm).where(gm.c.id == bindparam("b_id")).values(
                hung_piece_loss=bindparam("b_loss"),
            ),
            hung_updates,
        )
    return len(won_rows), len(hung_updates)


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
