"""Run-once data/schema migrations, tracked in SQLite ``PRAGMA user_version``.

``run_migrations`` runs at startup, in the background after the lifespan's
``Base.metadata.create_all`` (see ``startup.py``; the API answers 503 until
it is done). Each numbered step runs at most once, inside
its own transaction, and bumps ``user_version`` in that same transaction —
a step that raises leaves both the data and the version untouched, and is
retried on the next start.

A fresh database starts at version 0 with empty tables; every step is a
no-op on empty tables, so it ends up at the latest version without doing
anything. Steps must stay safe to run on any data the app could have
written before them.

To add a step: append ``(next_number, "short-name", coroutine)`` to
``MIGRATIONS``. Never renumber or edit an already-released step.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any, TypeVar

import chess
from sqlalchemy import bindparam, delete, exists, func, insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.orm import aliased

from chess_review.analysis.game_classification import (
    EvalEntry,
    MoveView,
    PositionView,
    classify_game_moves,
    fill_forced_positions,
    finding_rows,
    is_forced,
    missing_positions,
    store_game_facts,
    won_position_rows,
)
from chess_review.analytics.accuracy import ACCURACY_COLUMNS, game_accuracy_values
from chess_review.config import settings
from chess_review.engine.analysis_orchestrator import eval_to_cp, mated_cp
from chess_review.engine.lichess_tablebase import dtm_plies_to_mate_moves
from chess_review.engine.scores import TB_WIN_CP
from chess_review.ingestion.pgn_parser import chesscom_style_opening_name
from chess_review.ingestion.termination import UNKNOWN as TERMINATION_UNKNOWN
from chess_review.ingestion.termination import termination_from_pgn
from chess_review.models import (
    AppSetting,
    EndgameReach,
    Game,
    GameMove,
    MoveTactic,
    Player,
    PlayerAccount,
    Position,
    PositionEval,
    WonPosition,
)
from chess_review.util.time_control import move_times, parse_time_control

logger = logging.getLogger(__name__)

MigrationStep = Callable[[AsyncConnection], Awaitable[str]]

_CHUNK = 500  # keeps IN (...) lists well under SQLite's parameter limit
_RECLASSIFY_GAMES_PER_BATCH = 200

T = TypeVar("T")


def _chunks(items: Sequence[T], size: int = _CHUNK) -> Iterable[Sequence[T]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


async def get_user_version(conn: AsyncConnection) -> int:
    return int((await conn.execute(text("PRAGMA user_version"))).scalar_one())


async def run_migrations(
    engine: AsyncEngine,
    steps: Sequence[tuple[int, str, MigrationStep]] | None = None,
) -> int:
    """Apply every step newer than the DB's ``user_version``. Returns the
    resulting version."""
    steps = MIGRATIONS if steps is None else steps
    async with engine.connect() as conn:
        current = await get_user_version(conn)

    for version, name, step in steps:
        if version <= current:
            continue
        started = time.monotonic()
        async with engine.begin() as conn:
            summary = await step(conn)
            # PRAGMA takes no bound parameters; ``version`` is an int literal
            # from MIGRATIONS, never user input.
            await conn.execute(text(f"PRAGMA user_version = {int(version)}"))
        logger.info(
            "Migration %d (%s) applied in %.2fs: %s",
            version, name, time.monotonic() - started, summary,
        )
        current = version
    return current


# --- shared helpers ------------------------------------------------------------

def _scored_eval_exists(position_id_col: Any) -> Any:
    return exists().where(
        PositionEval.position_id == position_id_col,
        or_(PositionEval.eval_cp.isnot(None), PositionEval.eval_mate.isnot(None)),
    )


async def _has_accuracy_columns(conn: AsyncConnection) -> bool:
    """``games`` has the stored-accuracy columns (step 9). Steps 1-4 run
    before step 9 on an older database, so the shared helpers below only
    touch those columns once they exist."""
    rows = (await conn.execute(text("PRAGMA table_info(games)"))).all()
    return set(ACCURACY_COLUMNS) <= {r[1] for r in rows}


async def _has_game_facts(conn: AsyncConnection) -> bool:
    """The stored recommendation facts exist (step 22: the ``won_positions``
    table and ``game_moves.hung_piece_loss``). The shared helpers below run
    in older steps too, on a database step 22 has not reached yet."""
    moves = {r[1] for r in (await conn.execute(text("PRAGMA table_info(game_moves)"))).all()}
    won = (await conn.execute(text("PRAGMA table_info(won_positions)"))).all()
    return "hung_piece_loss" in moves and bool(won)


async def _reset_games(conn: AsyncConnection, game_ids: Sequence[uuid.UUID]) -> None:
    """Mark games unanalyzed and drop everything derived from their evals,
    so the startup recovery re-analyzes them from scratch."""
    game_values: dict[str, Any] = {"analyzed_at": None}
    if await _has_accuracy_columns(conn):
        game_values.update(dict.fromkeys(ACCURACY_COLUMNS))
    move_values: dict[str, Any] = dict.fromkeys(
        ("eval_before_cp", "eval_after_cp", "cp_loss", "classification", "phase"),
    )
    facts = await _has_game_facts(conn)
    if facts:
        move_values["hung_piece_loss"] = None
    for chunk in _chunks(list(game_ids)):
        move_ids = select(GameMove.id).where(GameMove.game_id.in_(chunk))
        await conn.execute(delete(MoveTactic).where(MoveTactic.game_move_id.in_(move_ids)))
        await conn.execute(delete(EndgameReach).where(EndgameReach.game_id.in_(chunk)))
        if facts:
            await conn.execute(delete(WonPosition).where(WonPosition.game_id.in_(chunk)))
        await conn.execute(
            update(GameMove).where(GameMove.game_id.in_(chunk)).values(**move_values)
        )
        await conn.execute(update(Game).where(Game.id.in_(chunk)).values(**game_values))


# --- step 1 --------------------------------------------------------------------

async def _step1_reset_games_with_missing_evals(conn: AsyncConnection) -> str:
    """Before this fix, a position the engine failed on was classified as if
    it were 0.00 and the game still got ``analyzed_at``. Such a position has
    no ``PositionEval`` row. Find analyzed games with a move whose before- or
    after-position has no scored eval row and reset them.

    A forced-move position (one legal move) whose after-position does have
    an eval is not counted: the analysis used to derive its eval without
    writing a row.
    """
    pos_before = aliased(Position)
    rows = (await conn.execute(
        select(
            GameMove.game_id,
            pos_before.fen_key,
            _scored_eval_exists(GameMove.position_before_id).label("before_ok"),
            _scored_eval_exists(GameMove.position_after_id).label("after_ok"),
        )
        .join(Game, Game.id == GameMove.game_id)
        .join(pos_before, pos_before.id == GameMove.position_before_id)
        .where(
            Game.analyzed_at.isnot(None),
            or_(
                ~_scored_eval_exists(GameMove.position_before_id),
                ~_scored_eval_exists(GameMove.position_after_id),
            ),
        )
    )).all()

    polluted: set[uuid.UUID] = set()
    forced_excluded = 0
    for game_id, before_fen, before_ok, after_ok in rows:
        if not after_ok:
            polluted.add(game_id)
        elif not before_ok:
            if is_forced(before_fen):
                forced_excluded += 1
            else:
                polluted.add(game_id)

    if polluted:
        await _reset_games(conn, sorted(polluted))
    logger.info(
        "Migration 1: reset %d analyzed game(s) with unevaluated positions "
        "(%d forced-move position(s) not counted)",
        len(polluted), forced_excluded,
    )
    return f"{len(polluted)} game(s) reset to unanalyzed"


# --- step 2 --------------------------------------------------------------------

async def _step2_fix_mate_sign_and_reclassify(conn: AsyncConnection) -> str:
    """(a) Rewrite stored ``eval_mate = 0`` rows (checkmated positions, sign
    lost) to the signed ``MATED_CP`` sentinel that ``score_to_cp`` now
    writes. (b) Re-classify every analyzed game from its stored evals with
    the shared classifier — no engine work.
    """
    # (a) mate-0 rows -> signed centipawns. The side to move is the mated side.
    mate_rows = (await conn.execute(
        select(PositionEval.id, Position.fen_key)
        .join(Position, Position.id == PositionEval.position_id)
        .where(PositionEval.eval_mate == 0)
    )).all()
    if mate_rows:
        await conn.execute(
            update(PositionEval.__table__)
            .where(PositionEval.__table__.c.id == bindparam("b_id"))
            .values(eval_cp=bindparam("b_cp"), eval_mate=None),
            [
                {"b_id": row_id, "b_cp": mated_cp(fen.split(" ")[1] == "w")}
                for row_id, fen in mate_rows
            ],
        )

    # (b) re-classify.
    games = (await conn.execute(
        select(Game.id, Game.user_color, Game.user_result)
        .where(Game.analyzed_at.isnot(None))
        .order_by(Game.id)
    )).all()

    reclassified = 0
    moves_changed = 0
    reset: list[uuid.UUID] = []
    for batch in _chunks(games, _RECLASSIFY_GAMES_PER_BATCH):
        done, changed, failed = await _reclassify_batch(conn, batch)
        reclassified += done
        moves_changed += changed
        reset.extend(failed)
    if reset:
        await _reset_games(conn, reset)

    logger.info(
        "Migration 2: rewrote %d mate-0 eval row(s); re-classified %d game(s), "
        "%d move(s) changed; %d game(s) reset for missing evals",
        len(mate_rows), reclassified, moves_changed, len(reset),
    )
    return (
        f"{len(mate_rows)} mate-0 eval(s) fixed, {reclassified} game(s) re-classified "
        f"({moves_changed} move(s) changed), {len(reset)} reset"
    )


async def _reclassify_batch(
    conn: AsyncConnection,
    games: Sequence[Any],
) -> tuple[int, int, list[uuid.UUID]]:
    game_ids = [g.id for g in games]
    pos_before = aliased(Position)
    pos_after = aliased(Position)
    move_rows = (await conn.execute(
        select(
            GameMove.id, GameMove.game_id, GameMove.ply, GameMove.uci,
            GameMove.is_user_move, GameMove.position_before_id,
            GameMove.position_after_id, GameMove.classification, GameMove.cp_loss,
            pos_before.fen_key.label("before_fen"),
            pos_after.fen_key.label("after_fen"),
        )
        .join(pos_before, pos_before.id == GameMove.position_before_id)
        .join(pos_after, pos_after.id == GameMove.position_after_id)
        .where(GameMove.game_id.in_(game_ids))
        .order_by(GameMove.game_id, GameMove.ply)
    )).all()

    moves_by_game: dict[uuid.UUID, list[MoveView]] = {}
    old_by_move: dict[uuid.UUID, tuple[str | None, int | None]] = {}
    position_ids: set[uuid.UUID] = set()
    for r in move_rows:
        moves_by_game.setdefault(r.game_id, []).append(MoveView(
            id=r.id, ply=r.ply, uci=r.uci, is_user_move=r.is_user_move,
            position_before_id=r.position_before_id,
            position_after_id=r.position_after_id,
            position_before=PositionView(r.before_fen),
            position_after=PositionView(r.after_fen),
        ))
        old_by_move[r.id] = (r.classification, r.cp_loss)
        position_ids.add(r.position_before_id)
        position_ids.add(r.position_after_id)

    # Best stored eval per position: deepest, then most recent. Same choice
    # the live analysis makes when it reads its cache.
    best: dict[str, tuple[int, Any, EvalEntry]] = {}
    for chunk in _chunks(sorted(position_ids)):
        eval_rows = (await conn.execute(
            select(
                PositionEval.position_id, PositionEval.engine, PositionEval.depth,
                PositionEval.eval_cp, PositionEval.eval_mate,
                PositionEval.best_move_uci, PositionEval.pv, PositionEval.computed_at,
            ).where(
                PositionEval.position_id.in_(chunk),
                or_(PositionEval.eval_cp.isnot(None), PositionEval.eval_mate.isnot(None)),
            )
        )).all()
        for e in eval_rows:
            key = str(e.position_id)
            prev = best.get(key)
            rank = (e.depth, e.computed_at)
            if prev is not None and (prev[0], prev[1]) >= rank:
                continue
            best[key] = (e.depth, e.computed_at, {
                "eval_cp": e.eval_cp, "eval_mate": e.eval_mate,
                "best_move_uci": e.best_move_uci, "pv": e.pv,
                "engine": e.engine, "depth": e.depth,
            })
    evals: dict[str, EvalEntry] = {k: v[2] for k, v in best.items()}

    move_updates: list[dict[str, Any]] = []
    motif_rows: list[dict[str, Any]] = []
    reach_rows: list[dict[str, Any]] = []
    won_rows: list[dict[str, Any]] = []
    accuracy_updates: list[dict[str, Any]] = []
    classified_game_ids: list[uuid.UUID] = []
    failed: list[uuid.UUID] = []
    changed = 0
    for g in games:
        moves = moves_by_game.get(g.id, [])
        # A forced fill only depends on the position (its single legal move
        # and the resulting position), so filling the shared dict is safe.
        fill_forced_positions(moves, evals)
        if missing_positions(moves, evals):
            failed.append(g.id)
            continue
        result = classify_game_moves(moves, g.user_color, evals)
        classified_game_ids.append(g.id)
        accuracy_updates.append(
            {"b_id": g.id, **{f"b_{k}": v for k, v in result.accuracy.items()}}
        )
        m_rows, r_rows = finding_rows(g.id, result, g.user_result)
        motif_rows.extend(m_rows)
        reach_rows.extend(r_rows)
        won_rows.extend(won_position_rows(g.id, result.won_position))
        for m in moves:
            if old_by_move[m.id] != (m.classification, m.cp_loss):
                changed += 1
            move_updates.append({
                "b_id": m.id,
                "b_eval_before_cp": m.eval_before_cp,
                "b_eval_after_cp": m.eval_after_cp,
                "b_cp_loss": m.cp_loss,
                "b_classification": m.classification,
                "b_phase": m.phase,
                "b_hung_piece_loss": m.hung_piece_loss,
            })

    # The stored recommendation facts only once step 22 has created them; an
    # older database gets them from step 22 itself.
    facts = await _has_game_facts(conn)
    gm = GameMove.__table__
    if move_updates:
        values: dict[str, Any] = {
            "eval_before_cp": bindparam("b_eval_before_cp"),
            "eval_after_cp": bindparam("b_eval_after_cp"),
            "cp_loss": bindparam("b_cp_loss"),
            "classification": bindparam("b_classification"),
            "phase": bindparam("b_phase"),
        }
        if facts:
            values["hung_piece_loss"] = bindparam("b_hung_piece_loss")
        else:
            for u in move_updates:
                del u["b_hung_piece_loss"]
        await conn.execute(
            update(gm).where(gm.c.id == bindparam("b_id")).values(**values),
            move_updates,
        )
    if accuracy_updates and await _has_accuracy_columns(conn):
        await _write_accuracy(conn, accuracy_updates)
    for chunk in _chunks(classified_game_ids):
        move_ids = select(GameMove.id).where(GameMove.game_id.in_(chunk))
        await conn.execute(delete(MoveTactic).where(MoveTactic.game_move_id.in_(move_ids)))
        await conn.execute(delete(EndgameReach).where(EndgameReach.game_id.in_(chunk)))
        if facts:
            await conn.execute(delete(WonPosition).where(WonPosition.game_id.in_(chunk)))
    if motif_rows:
        await conn.execute(insert(MoveTactic), motif_rows)
    if reach_rows:
        await conn.execute(insert(EndgameReach), reach_rows)
    if won_rows and facts:
        await conn.execute(insert(WonPosition), won_rows)

    return len(classified_game_ids), changed, failed


# --- step 3 --------------------------------------------------------------------

# A game is reset when at least this many positions were certainly skipped by
# its deep pass. A broken deep pass leaves a run of them (the engine died and
# every later position failed: 9 to 52 per game on real data); a healthy game
# has none, or at most an odd one where Stockfish stopped short of the target
# depth on a mate.
_STEP3_MIN_SKIPPED = 3


async def _step3_reset_games_without_deep_pass(conn: AsyncConnection) -> str:
    """Reset analyzed games whose deep pass demonstrably did not run.

    The analysis re-evaluates both positions of every move whose eval swings
    by more than ``swing_threshold_cp`` at a deeper depth (the deep pass).
    Before the fix the deep pass swallowed engine errors, and games that
    were analyzed on fake 0.00 evals had their deep pass aimed at the wrong
    moves; both kinds were classified anyway. Step 1 doesn't see them (every
    position has an eval row by now), so they keep inventory-depth evals at
    exactly the moves that matter.

    A position counts as *skipped* when:

    * it is part of a move that swings by more than the threshold for every
      combination of the stored evals (depth >= ``inventory_depth``) of its
      two positions — so the deep pass must have picked it, whichever of
      those evals it saw at the time;
    * it has no eval deeper than ``inventory_depth`` (any deeper row means
      the deep pass, or a deeper source, did evaluate it); and
    * it is not checkmate or stalemate (nothing to search there).

    Games with at least ``_STEP3_MIN_SKIPPED`` such positions are reset with
    ``_reset_games``. The recovery then re-runs them: the inventory evals
    are cache hits and only the deep pass costs engine time.
    """
    game_ids = list((await conn.execute(
        select(Game.id).where(Game.analyzed_at.isnot(None)).order_by(Game.id)
    )).scalars().all())

    flagged: list[uuid.UUID] = []
    for batch in _chunks(game_ids, _RECLASSIFY_GAMES_PER_BATCH):
        flagged.extend(await _games_without_deep_pass(conn, batch))
    if flagged:
        await _reset_games(conn, flagged)

    logger.info(
        "Migration 3: reset %d of %d analyzed game(s) whose deep pass did not run",
        len(flagged), len(game_ids),
    )
    return f"{len(flagged)} game(s) reset to unanalyzed"


async def _games_without_deep_pass(
    conn: AsyncConnection, game_ids: Sequence[uuid.UUID],
) -> list[uuid.UUID]:
    pos_before = aliased(Position)
    pos_after = aliased(Position)
    move_rows = (await conn.execute(
        select(
            GameMove.game_id, GameMove.position_before_id, GameMove.position_after_id,
            pos_before.fen_key.label("before_fen"), pos_after.fen_key.label("after_fen"),
        )
        .join(pos_before, pos_before.id == GameMove.position_before_id)
        .join(pos_after, pos_after.id == GameMove.position_after_id)
        .where(GameMove.game_id.in_(game_ids))
    )).all()

    position_ids = sorted(
        {r.position_before_id for r in move_rows} | {r.position_after_id for r in move_rows}
    )
    scores: dict[uuid.UUID, list[int]] = {}
    deeper: set[uuid.UUID] = set()
    for chunk in _chunks(position_ids):
        eval_rows = (await conn.execute(
            select(
                PositionEval.position_id, PositionEval.depth,
                PositionEval.eval_cp, PositionEval.eval_mate,
            ).where(
                PositionEval.position_id.in_(chunk),
                PositionEval.depth >= settings.inventory_depth,
                or_(PositionEval.eval_cp.isnot(None), PositionEval.eval_mate.isnot(None)),
            )
        )).all()
        for e in eval_rows:
            scores.setdefault(e.position_id, []).append(eval_to_cp(e.eval_cp, e.eval_mate))
            if e.depth > settings.inventory_depth:
                deeper.add(e.position_id)

    terminal: dict[str, bool] = {}

    def is_terminal(fen: str) -> bool:
        if fen not in terminal:
            terminal[fen] = not any(chess.Board(fen + " 0 1").legal_moves)
        return terminal[fen]

    skipped: dict[uuid.UUID, set[uuid.UUID]] = {}
    for r in move_rows:
        before = scores.get(r.position_before_id)
        after = scores.get(r.position_after_id)
        if not before or not after:
            continue
        smallest_swing = min(abs(b - a) for b in before for a in after)
        if smallest_swing <= settings.swing_threshold_cp:
            continue
        for pid, fen in ((r.position_before_id, r.before_fen), (r.position_after_id, r.after_fen)):
            if pid not in deeper and not is_terminal(fen):
                skipped.setdefault(r.game_id, set()).add(pid)

    return sorted(gid for gid, pids in skipped.items() if len(pids) >= _STEP3_MIN_SKIPPED)


# --- step 4 --------------------------------------------------------------------

def _corrected_tablebase_score(
    fen_key: str, eval_mate: int,
) -> tuple[int | None, int | None]:
    """New white-POV ``(eval_cp, eval_mate)`` for a stored Lichess-tablebase
    mate score, written by the old probe as ``eval_mate = dtm`` (plies, from
    the side to move, sign flipped to white POV) or, without a dtm, as
    ``±1`` ("mate in 1").

    * The position is checkmate: the old probe got ``dtm = 0`` and stored
      "mate in 1" for the winner; it becomes the signed ``MATED_CP``
      sentinel, like step 2's mate-0 rows.
    * ``±1`` where the winning side can't actually mate within one of its
      moves: there was no dtm (7 pieces). It becomes ``±TB_WIN_CP`` cp.
      The test looks at the winner's colour, not the side to move, because
      a forced-move position copies the eval of the position after its
      only move (``forced_entry``), engine name included.
    * Otherwise the value is a dtm in plies; it becomes mate in moves.
    """
    board = chess.Board(fen_key + " 0 1")
    if board.is_checkmate():
        return mated_cp(board.turn == chess.WHITE), None
    winner = chess.WHITE if eval_mate > 0 else chess.BLACK
    if abs(eval_mate) == 1 and not _mates_within_one_move(board, winner):
        return (TB_WIN_CP if eval_mate > 0 else -TB_WIN_CP), None
    return None, dtm_plies_to_mate_moves(eval_mate)


def _mates_within_one_move(board: chess.Board, winner: chess.Color) -> bool:
    """``winner`` mates with its next move, whatever the opponent plays
    first if it is the opponent's turn."""
    def mate_now(b: chess.Board) -> bool:
        for move in b.legal_moves:
            b.push(move)
            mated = b.is_checkmate()
            b.pop()
            if mated:
                return True
        return False

    if board.turn == winner:
        return mate_now(board)
    replies = list(board.legal_moves)
    if not replies:
        return False
    for move in replies:
        board.push(move)
        ok = mate_now(board)
        board.pop()
        if not ok:
            return False
    return True


async def _step4_fix_tablebase_scores_and_reclassify(conn: AsyncConnection) -> str:
    """(a) Correct stored Lichess-tablebase mate scores (see
    ``_corrected_tablebase_score``): checkmates written as mate in 1, wins
    without a dtm written as mate in 1, and dtm in plies where mate scores
    count moves. "cursed-win" / "blessed-loss" rows (now stored as 0 cp)
    can't be recognised: the category was not stored, and a dtm doesn't
    tell, so those stay as they are.
    (b) Re-classify every analyzed game from its stored evals with the
    shared classifier (new move classification, phase rule and won-position
    definition) — no engine work. Same routine as step 2.
    """
    tb_rows = (await conn.execute(
        select(PositionEval.id, Position.fen_key, PositionEval.eval_mate)
        .join(Position, Position.id == PositionEval.position_id)
        .where(
            PositionEval.engine == "lichess-tablebase",
            PositionEval.eval_mate.isnot(None),
            PositionEval.eval_mate != 0,
        )
    )).all()
    tb_updates: list[dict[str, Any]] = []
    for row_id, fen, mate in tb_rows:
        cp, new_mate = _corrected_tablebase_score(fen, mate)
        if (cp, new_mate) != (None, mate):
            tb_updates.append({"b_id": row_id, "b_cp": cp, "b_mate": new_mate})
    if tb_updates:
        await conn.execute(
            update(PositionEval.__table__)
            .where(PositionEval.__table__.c.id == bindparam("b_id"))
            .values(eval_cp=bindparam("b_cp"), eval_mate=bindparam("b_mate")),
            tb_updates,
        )

    games = (await conn.execute(
        select(Game.id, Game.user_color, Game.user_result)
        .where(Game.analyzed_at.isnot(None))
        .order_by(Game.id)
    )).all()
    reclassified = 0
    moves_changed = 0
    reset: list[uuid.UUID] = []
    for batch in _chunks(games, _RECLASSIFY_GAMES_PER_BATCH):
        done, changed, failed = await _reclassify_batch(conn, batch)
        reclassified += done
        moves_changed += changed
        reset.extend(failed)
    if reset:
        await _reset_games(conn, reset)

    logger.info(
        "Migration 4: corrected %d of %d tablebase mate row(s); re-classified %d "
        "game(s), %d move(s) changed; %d game(s) reset for missing evals",
        len(tb_updates), len(tb_rows), reclassified, moves_changed, len(reset),
    )
    return (
        f"{len(tb_updates)} tablebase eval(s) corrected, {reclassified} game(s) "
        f"re-classified ({moves_changed} move(s) changed), {len(reset)} reset"
    )


# --- step 5 --------------------------------------------------------------------

# Columns added to ``import_jobs`` for the deep-pass progress counters. The
# definitions are literals (never user input) and match ``ImportJob``.
_STEP5_COLUMNS = (
    ("deep_analyzed_positions", "INTEGER NOT NULL DEFAULT 0"),
    ("deep_total_positions", "INTEGER NOT NULL DEFAULT 0"),
)


async def _step5_add_deep_progress_columns(conn: AsyncConnection) -> str:
    """Add the deep-pass progress counters to ``import_jobs``.

    ``Base.metadata.create_all`` creates a new table with them but does not
    add columns to an existing one. A column that is already there (a
    database created after this change) is left alone, as is a missing
    table. ``DEFAULT 0`` fills the existing job rows, so the status endpoint
    (integers) keeps working for jobs from before the change.
    """
    rows = (await conn.execute(text("PRAGMA table_info(import_jobs)"))).all()
    if not rows:
        return "no import_jobs table"
    present = {r[1] for r in rows}
    added = [name for name, _ in _STEP5_COLUMNS if name not in present]
    for name, definition in _STEP5_COLUMNS:
        if name in added:
            await conn.execute(text(f"ALTER TABLE import_jobs ADD COLUMN {name} {definition}"))
    logger.info("Migration 5: added %d column(s) to import_jobs", len(added))
    return f"{len(added)} column(s) added" if added else "columns already present"


# --- step 6 --------------------------------------------------------------------

# Same definition ``Base.metadata.create_all`` gives ``AppSetting``.
_STEP6_TABLE = """
CREATE TABLE IF NOT EXISTS app_settings (
    "key" TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY ("key")
)
"""


async def _step6_add_app_settings_table(conn: AsyncConnection) -> str:
    """Create ``app_settings`` (values saved on the Settings page).

    The lifespan's ``create_all`` normally created it already before this
    runs; the step makes the schema change explicit and is a no-op then.
    """
    existed = bool((await conn.execute(text("PRAGMA table_info(app_settings)"))).all())
    await conn.execute(text(_STEP6_TABLE))
    logger.info("Migration 6: app_settings %s", "already present" if existed else "created")
    return "table already present" if existed else "table created"


# --- step 7 --------------------------------------------------------------------

# Same names and columns as the ``Index`` entries in ``models/tables.py``, so
# a database created by ``create_all`` after this change already has them.
# Measured on a 5,000-game copy: (player_id, played_at) is used by every
# analytics query and the game list (a played_at range then reads only that
# range); game_moves(position_after_id) serves the game list's position
# filter; (player_id, analyzed_at) answers the insights cache's fingerprint
# from the index alone (0.5 ms instead of 16 ms: columns after ``pgn`` in
# the row cost an overflow-page read per game). An index on
# game_moves(position_before_id) made no measurable difference (no query
# uses it) and was left out.
_STEP7_INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_games_player_played ON games (player_id, played_at)",
    "CREATE INDEX IF NOT EXISTS ix_games_player_analyzed ON games (player_id, analyzed_at)",
    "CREATE INDEX IF NOT EXISTS ix_game_moves_position_after ON game_moves (position_after_id)",
)


async def _step7_add_query_indexes(conn: AsyncConnection) -> str:
    """Indexes for the analytics queries and the game list."""
    for ddl in _STEP7_INDEXES:
        await conn.execute(text(ddl))
    logger.info("Migration 7: ensured %d index(es)", len(_STEP7_INDEXES))
    return f"{len(_STEP7_INDEXES)} index(es) ensured"


# --- step 8 --------------------------------------------------------------------

# Every row of a (position, engine, depth) group except the one to keep: a
# row with a score before one without, then the most recent, then the last
# written.
_STEP8_DUPLICATES = """
SELECT id FROM (
    SELECT id, ROW_NUMBER() OVER (
        PARTITION BY position_id, engine, depth
        ORDER BY (eval_cp IS NOT NULL OR eval_mate IS NOT NULL) DESC,
                 computed_at DESC, rowid DESC
    ) AS rn
    FROM position_evals
) WHERE rn > 1
"""
_STEP8_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_position_evals_pos_engine_depth "
    "ON position_evals (position_id, engine, depth)"
)


async def _step8_dedupe_position_evals(conn: AsyncConnection) -> str:
    """Keep one ``position_evals`` row per (position, engine, depth) and make
    that unique.

    Two games analysed at the same time could both miss the cache for a
    shared position and both write its eval, so the same eval was stored
    twice. The readers pick the deepest row, then the most recent, so
    keeping the most recent row of each group changes no classification.
    From now on the analysis writes with an upsert on this key.
    """
    removed = (await conn.execute(
        text(f"DELETE FROM position_evals WHERE id IN ({_STEP8_DUPLICATES})")
    )).rowcount
    await conn.execute(text(_STEP8_INDEX))
    logger.info("Migration 8: removed %d duplicate eval row(s)", removed)
    return f"{removed} duplicate eval row(s) removed"


# --- step 9 --------------------------------------------------------------------

_STEP9_COLUMN_TYPE = "FLOAT"
_ACCURACY_GAMES_PER_BATCH = 500


async def _write_accuracy(conn: AsyncConnection, rows: Sequence[dict[str, Any]]) -> None:
    """Executemany update of the stored accuracy; ``rows`` hold ``b_id`` and
    ``b_<column>`` for every column in ``ACCURACY_COLUMNS``."""
    await conn.execute(
        update(Game).where(Game.id == bindparam("b_id")).values(
            {col: bindparam(f"b_{col}") for col in ACCURACY_COLUMNS}
        ),
        list(rows),
    )


async def _step9_store_game_accuracy(conn: AsyncConnection) -> str:
    """Add the stored per-game accuracy columns to ``games`` and fill them
    for every analyzed game.

    The values come from the game's stored move evals with
    ``analytics.accuracy.game_accuracy_values``, the same function the
    classification uses from now on (so they equal what the review page
    computed until now). Unanalyzed games keep NULL. A column that is
    already there (a database created after this change) is left alone;
    the fill then rewrites the same values.
    """
    present = {r[1] for r in (await conn.execute(text("PRAGMA table_info(games)"))).all()}
    if not present:
        return "no games table"
    added = [c for c in ACCURACY_COLUMNS if c not in present]
    for col in added:
        await conn.execute(text(f"ALTER TABLE games ADD COLUMN {col} {_STEP9_COLUMN_TYPE}"))

    game_ids = list((await conn.execute(
        select(Game.id).where(Game.analyzed_at.isnot(None)).order_by(Game.id)
    )).scalars().all())
    filled = 0
    for chunk in _chunks(game_ids, _ACCURACY_GAMES_PER_BATCH):
        move_rows = (await conn.execute(
            select(
                GameMove.game_id, GameMove.ply, GameMove.is_user_move,
                GameMove.eval_before_cp, GameMove.eval_after_cp, GameMove.cp_loss,
            )
            .where(GameMove.game_id.in_(chunk))
            .order_by(GameMove.game_id, GameMove.ply)
        )).all()
        by_game: dict[uuid.UUID, list[Any]] = {gid: [] for gid in chunk}
        for r in move_rows:
            by_game[r.game_id].append(r)
        rows = [
            {"b_id": gid, **{f"b_{k}": v for k, v in game_accuracy_values(moves).items()}}
            for gid, moves in by_game.items()
        ]
        await _write_accuracy(conn, rows)
        filled += sum(1 for r in rows if r["b_white_accuracy"] is not None
                      or r["b_black_accuracy"] is not None)
    logger.info(
        "Migration 9: added %d column(s); stored accuracy for %d of %d analyzed game(s)",
        len(added), filled, len(game_ids),
    )
    return f"{len(added)} column(s) added, accuracy stored for {filled} game(s)"


# --- step 10 -------------------------------------------------------------------

_TERMINATION_GAMES_PER_BATCH = 500


async def _step10_store_game_termination(conn: AsyncConnection) -> str:
    """Add ``games.termination`` and fill it for every game that has none,
    from the ``Termination`` header of the stored PGN
    (``ingestion.termination.termination_from_pgn``; the importer reads
    chess.com's result codes from then on). Unrecognised texts are stored
    as "unknown". No-op on an empty table; a column that is already there
    is left alone.

    Nothing here changes the insights cache's fingerprint (game count,
    analysed count, latest ``analyzed_at``), and it does not need to: the
    cache lives in memory only and the migrations run at startup, before the
    API answers anything.
    """
    present = {r[1] for r in (await conn.execute(text("PRAGMA table_info(games)"))).all()}
    if not present:
        return "no games table"
    added = "termination" not in present
    if added:
        await conn.execute(text("ALTER TABLE games ADD COLUMN termination TEXT"))

    game_ids = list((await conn.execute(
        select(Game.id).where(Game.termination.is_(None)).order_by(Game.id)
    )).scalars().all())
    counts: dict[str, int] = {}
    for chunk in _chunks(game_ids, _TERMINATION_GAMES_PER_BATCH):
        rows = (await conn.execute(
            select(Game.id, Game.pgn).where(Game.id.in_(chunk))
        )).all()
        updates = []
        for gid, pgn in rows:
            reason = termination_from_pgn(pgn)
            counts[reason] = counts.get(reason, 0) + 1
            updates.append({"b_id": gid, "b_termination": reason})
        if updates:
            await conn.execute(
                update(Game).where(Game.id == bindparam("b_id")).values(
                    termination=bindparam("b_termination"),
                ),
                updates,
            )
    unknown = counts.get(TERMINATION_UNKNOWN, 0)
    logger.info(
        "Migration 10: %s termination column; filled %d game(s), %d unknown: %s",
        "added" if added else "kept", len(game_ids), unknown,
        ", ".join(f"{k} {v}" for k, v in sorted(counts.items())),
    )
    return (
        f"{'1 column' if added else '0 columns'} added, termination stored for "
        f"{len(game_ids)} game(s) ({unknown} unknown)"
    )


# --- step 11 -------------------------------------------------------------------

_MOVE_TIME_GAMES_PER_BATCH = 500


async def _step11_store_move_time_spent(conn: AsyncConnection) -> str:
    """Add ``game_moves.time_spent_ms`` and fill it for the moves of every
    game with a running clock, from the stored clock readings and the
    game's time control (``util.time_control.move_times``, the function the
    importer uses from then on). Daily games and moves without a usable
    reading keep NULL. No-op on empty tables; a column that is already
    there is left alone (the fill then writes the same values again).
    """
    present = {r[1] for r in (await conn.execute(text("PRAGMA table_info(game_moves)"))).all()}
    if not present:
        return "no game_moves table"
    added = "time_spent_ms" not in present
    if added:
        await conn.execute(text("ALTER TABLE game_moves ADD COLUMN time_spent_ms INTEGER"))

    games = [
        (gid, tc) for gid, tc in (await conn.execute(
            select(Game.id, Game.time_control).order_by(Game.id)
        )).all()
        if parse_time_control(tc) is not None
    ]
    filled = 0
    for chunk in _chunks(games, _MOVE_TIME_GAMES_PER_BATCH):
        tc_by_game = dict(chunk)
        rows = (await conn.execute(
            select(GameMove.id, GameMove.game_id, GameMove.clock_remaining_ms)
            .where(GameMove.game_id.in_(list(tc_by_game)))
            .order_by(GameMove.game_id, GameMove.ply)
        )).all()
        by_game: dict[uuid.UUID, list[Any]] = {}
        for r in rows:
            by_game.setdefault(r.game_id, []).append(r)
        updates: list[dict[str, Any]] = []
        for gid, moves in by_game.items():
            spent = move_times([m.clock_remaining_ms for m in moves], tc_by_game[gid])
            updates.extend(
                {"b_id": m.id, "b_spent": ms}
                for m, ms in zip(moves, spent) if ms is not None
            )
        if updates:
            await conn.execute(
                update(GameMove).where(GameMove.id == bindparam("b_id")).values(
                    time_spent_ms=bindparam("b_spent"),
                ),
                updates,
            )
            filled += len(updates)
    logger.info(
        "Migration 11: %s time_spent_ms column; filled %d move(s) of %d clocked game(s)",
        "added" if added else "kept", filled, len(games),
    )
    return (
        f"{'1 column' if added else '0 columns'} added, time spent stored for "
        f"{filled} move(s) in {len(games)} game(s)"
    )


# --- step 12 -------------------------------------------------------------------

async def _motif_counts(conn: AsyncConnection) -> dict[str, int]:
    rows = (await conn.execute(
        select(MoveTactic.motif, func.count()).group_by(MoveTactic.motif)
    )).all()
    return {motif: int(n) for motif, n in rows}


async def _step12_redetect_motifs(conn: AsyncConnection) -> str:
    """Re-detect the tactical motifs of every analyzed game.

    The motif detector (``analysis/motifs.py``) counted the moving piece as
    the piece it uncovered (a piece sliding along a line was a "discovered
    attack"), read a captured defender's duties from the attacks of the
    piece that took it, and counted pins, forks and traps the moving piece
    already had before it moved. The stored ``MoveTactic`` rows were
    written by that detector. This step runs the shared re-classify routine
    (``_reclassify_batch``, as steps 2 and 4 do) from the stored evals: it
    replaces each game's motif rows and endgame entry and rewrites the
    classification, phase and accuracy with the same values as before (the
    classifier did not change). No engine work. A game whose evals are
    incomplete is reset, as in steps 2 and 4 (none are expected: every
    analyzed game was classified from complete evals).
    """
    motif_counts_before = await _motif_counts(conn)
    games = (await conn.execute(
        select(Game.id, Game.user_color, Game.user_result)
        .where(Game.analyzed_at.isnot(None))
        .order_by(Game.id)
    )).all()
    reclassified = 0
    moves_changed = 0
    reset: list[uuid.UUID] = []
    for batch in _chunks(games, _RECLASSIFY_GAMES_PER_BATCH):
        done, changed, failed = await _reclassify_batch(conn, batch)
        reclassified += done
        moves_changed += changed
        reset.extend(failed)
    if reset:
        await _reset_games(conn, reset)
    motif_counts_after = await _motif_counts(conn)

    def fmt(counts: dict[str, int]) -> str:
        return ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"

    logger.info(
        "Migration 12: re-detected motifs in %d game(s) (%d move(s) changed, %d reset); "
        "motif rows before: %s; after: %s",
        reclassified, moves_changed, len(reset),
        fmt(motif_counts_before), fmt(motif_counts_after),
    )
    return (
        f"{reclassified} game(s) re-detected, {sum(motif_counts_before.values())} -> "
        f"{sum(motif_counts_after.values())} motif row(s), {moves_changed} move(s) "
        f"changed, {len(reset)} reset"
    )


# --- step 13 -------------------------------------------------------------------

# Literal definitions (never user input), matching ``Game.notes``,
# ``Game.is_bookmarked`` and the ``ix_games_player_bookmarked`` index.
_STEP13_COLUMNS = (
    ("notes", "TEXT"),
    ("is_bookmarked", "BOOLEAN NOT NULL DEFAULT 0"),
)
_STEP13_INDEX = (
    "CREATE INDEX IF NOT EXISTS ix_games_player_bookmarked ON games (player_id, is_bookmarked)"
)


async def _step13_add_game_notes_and_bookmarks(conn: AsyncConnection) -> str:
    """Add ``games.notes`` and ``games.is_bookmarked`` (the user's note and
    star on a game) and the index for the bookmarked filter.

    Every existing game starts without a note and without a star
    (``DEFAULT 0``). A column that is already there (a database created
    after this change) is left alone; ``create_all`` does not add an index
    to an existing table, so the index is ensured here either way.
    """
    present = {r[1] for r in (await conn.execute(text("PRAGMA table_info(games)"))).all()}
    if not present:
        return "no games table"
    added = [name for name, _ in _STEP13_COLUMNS if name not in present]
    for name, definition in _STEP13_COLUMNS:
        if name in added:
            await conn.execute(text(f"ALTER TABLE games ADD COLUMN {name} {definition}"))
    await conn.execute(text(_STEP13_INDEX))
    logger.info("Migration 13: added %d column(s) to games, ensured 1 index", len(added))
    return f"{len(added)} column(s) added, 1 index ensured"


# --- step 14 -------------------------------------------------------------------

# Same definition ``Base.metadata.create_all`` gives ``PracticeAttempt``.
_STEP14_TABLE = """
CREATE TABLE IF NOT EXISTS practice_attempts (
    id CHAR(32) NOT NULL,
    player_id CHAR(32) NOT NULL,
    game_id CHAR(32) NOT NULL,
    ply INTEGER NOT NULL,
    fen_key TEXT NOT NULL,
    correct BOOLEAN NOT NULL,
    tries INTEGER NOT NULL,
    solved BOOLEAN NOT NULL,
    hint_used BOOLEAN NOT NULL,
    attempted_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(player_id) REFERENCES players (id),
    FOREIGN KEY(game_id) REFERENCES games (id)
)
"""
_STEP14_INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_practice_attempts_player_fen "
    "ON practice_attempts (player_id, fen_key, attempted_at)",
    "CREATE INDEX IF NOT EXISTS ix_practice_attempts_game_ply "
    "ON practice_attempts (game_id, ply)",
)


async def _step14_add_practice_attempts_table(conn: AsyncConnection) -> str:
    """Create ``practice_attempts`` (the Practice page's attempts) with its
    indexes. The lifespan's ``create_all`` normally created it already; the
    step makes the schema change explicit and is a no-op then."""
    existed = bool((await conn.execute(text("PRAGMA table_info(practice_attempts)"))).all())
    await conn.execute(text(_STEP14_TABLE))
    for ddl in _STEP14_INDEXES:
        await conn.execute(text(ddl))
    logger.info(
        "Migration 14: practice_attempts %s", "already present" if existed else "created",
    )
    return "table already present" if existed else "table created"


# --- step 15 -------------------------------------------------------------------

# Literal DDL (never user input), matching the ``Index`` in ``Game``.
_STEP15_DROP = "DROP INDEX IF EXISTS ix_games_provider_id"
_STEP15_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_games_player_provider_id "
    "ON games (player_id, provider, provider_game_id)"
)


async def _step15_unique_games_per_player(conn: AsyncConnection) -> str:
    """Make a game unique per player instead of globally.

    The old unique index on ``(provider, provider_game_id)`` let a game
    between two followed players belong only to whoever was imported first;
    the other player's import counted it as "already stored". The new index
    is on ``(player_id, provider, provider_game_id)``, which every existing
    database already satisfies (it is weaker), so no row changes. Games the
    second player missed come in with that player's next full import.
    """
    present = bool((await conn.execute(text("PRAGMA table_info(games)"))).all())
    if not present:
        return "no games table"
    had_old = bool((await conn.execute(text(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'ix_games_provider_id'"
    ))).first())
    await conn.execute(text(_STEP15_INDEX))
    await conn.execute(text(_STEP15_DROP))
    logger.info(
        "Migration 15: games unique per player (old global index %s)",
        "dropped" if had_old else "was not there",
    )
    return "per-player unique index ensured" + (", global index dropped" if had_old else "")


# --- step 16 -------------------------------------------------------------------

# Same definition ``Base.metadata.create_all`` gives ``PracticeDailyItem``.
_STEP16_TABLE = """
CREATE TABLE IF NOT EXISTS practice_daily_items (
    id CHAR(32) NOT NULL,
    player_id CHAR(32) NOT NULL,
    day TEXT NOT NULL,
    position INTEGER NOT NULL,
    game_id CHAR(32) NOT NULL,
    ply INTEGER NOT NULL,
    fen_key TEXT NOT NULL,
    source TEXT NOT NULL,
    focus TEXT,
    item TEXT NOT NULL,
    outcome TEXT,
    tries INTEGER,
    finished_at DATETIME,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(player_id) REFERENCES players (id),
    FOREIGN KEY(game_id) REFERENCES games (id)
)
"""
_STEP16_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_practice_daily_player_day_pos "
    "ON practice_daily_items (player_id, day, position)"
)


async def _step16_add_practice_daily_items_table(conn: AsyncConnection) -> str:
    """Create ``practice_daily_items`` (the daily practice set, "Today's
    10") with its unique index. Like step 14: the lifespan's ``create_all``
    normally created it already, and the step is a no-op then."""
    existed = bool((await conn.execute(text("PRAGMA table_info(practice_daily_items)"))).all())
    await conn.execute(text(_STEP16_TABLE))
    await conn.execute(text(_STEP16_INDEX))
    logger.info(
        "Migration 16: practice_daily_items %s", "already present" if existed else "created",
    )
    return "table already present" if existed else "table created"


# --- step 17 -------------------------------------------------------------------

# Same definition ``Base.metadata.create_all`` gives ``PracticeDailyNoSet``.
_STEP17_TABLE = """
CREATE TABLE IF NOT EXISTS practice_daily_no_set (
    player_id CHAR(32) NOT NULL,
    day TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (player_id, day),
    FOREIGN KEY(player_id) REFERENCES players (id)
)
"""


async def _step17_add_practice_daily_no_set_table(conn: AsyncConnection) -> str:
    """Create ``practice_daily_no_set`` (days on which no daily set could be
    composed; they don't break the streak). Like steps 14 and 16: the
    lifespan's ``create_all`` normally created it already, and the step is
    a no-op then."""
    existed = bool((await conn.execute(text("PRAGMA table_info(practice_daily_no_set)"))).all())
    await conn.execute(text(_STEP17_TABLE))
    logger.info(
        "Migration 17: practice_daily_no_set %s", "already present" if existed else "created",
    )
    return "table already present" if existed else "table created"


# --- step 18 -------------------------------------------------------------------

async def _step18_reclassify_castling_best_moves(conn: AsyncConnection) -> str:
    """Re-classify every analyzed game from its stored evals, now that a
    stored best move is read on its position before it is compared.

    Best moves from the Lichess cloud write castling as king-takes-rook
    ("e1h1"), the played moves as the king's two-square move ("e1g1"). The
    classifier compared the two as text, so castling exactly as the engine
    recommended counted as another move (graded against the eval before the
    move instead of after it), and the motif detector skipped such best
    moves. Both read the stored move with ``util/uci.py`` now. This step
    runs the shared re-classify routine (``_reclassify_batch``, as steps 2,
    4 and 12 do): classification, cp loss, phase, accuracy, motif rows and
    the endgame entry are written again. No engine work; notes, bookmarks,
    practice attempts and the daily sets are not touched. A game whose evals
    are incomplete is reset, as in those steps (none are expected).
    """
    games = (await conn.execute(
        select(Game.id, Game.user_color, Game.user_result)
        .where(Game.analyzed_at.isnot(None))
        .order_by(Game.id)
    )).all()
    reclassified = 0
    moves_changed = 0
    reset: list[uuid.UUID] = []
    for batch in _chunks(games, _RECLASSIFY_GAMES_PER_BATCH):
        done, changed, failed = await _reclassify_batch(conn, batch)
        reclassified += done
        moves_changed += changed
        reset.extend(failed)
    if reset:
        await _reset_games(conn, reset)
    logger.info(
        "Migration 18: re-classified %d game(s) with castling read on the position "
        "(%d move(s) changed, %d reset)",
        reclassified, moves_changed, len(reset),
    )
    return f"{reclassified} game(s) re-classified, {moves_changed} move(s) changed, {len(reset)} reset"


# --- step 19 -------------------------------------------------------------------

# Literal definitions (never user input), matching the ``Game.analysis_*``
# columns and ``ImportJob.kind``.
_STEP19_GAME_COLUMNS = (
    ("analysis_engine", "TEXT"),
    ("analysis_inventory_depth", "INTEGER"),
    ("analysis_deep_depth", "INTEGER"),
    ("analysis_deep_nodes", "BIGINT"),
    ("analysis_deep_max_positions", "INTEGER"),
    ("analysis_deep_wanted", "INTEGER"),
)
_STEP19_JOB_COLUMNS = (("kind", "TEXT"),)
# Eval sources that are not a local engine search: their depth says nothing
# about the settings a game was analysed with. Same names as
# ``engine/stockfish_pool.py::_RESERVED_EVAL_ENGINES``.
_NON_ENGINE_EVALS = ("terminal", "lichess-cloud", "lichess-tablebase", "forced-move")
_EXACT_DEPTH = 254
_STEP19_WRITE_BATCH = 500


async def _add_columns(
    conn: AsyncConnection, table: str, columns: Sequence[tuple[str, str]],
) -> int | None:
    """Add the columns ``table`` lacks; None when the table doesn't exist.
    ``table`` and the definitions are literals from this module."""
    present = {r[1] for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).all()}
    if not present:
        return None
    added = 0
    for name, definition in columns:
        if name not in present:
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
            added += 1
    return added


async def _step19_record_analysis_settings(conn: AsyncConnection) -> str:
    """Add the columns that record what a game's analysis was made with
    (``Game.analysis_*``) and what a job does (``ImportJob.kind``).

    For games that are already analysed, two of them can be read off the
    stored evals: per position the shallowest row of a local engine search
    (not the cloud, the tablebase or a checkmate), which is its inventory
    search (a deep-pass position has a deeper row besides), then per game
    the engine that gave most of those rows and their most common depth:
    the inventory depth the game was analysed with. The deep-pass limits
    and the number of critical
    positions are not visible in the evals; they stay NULL ("not known")
    until the game is analysed again. Notes, bookmarks, practice data and
    the classification are not touched.
    """
    games_added = await _add_columns(conn, "games", _STEP19_GAME_COLUMNS)
    jobs_added = await _add_columns(conn, "import_jobs", _STEP19_JOB_COLUMNS)
    if games_added is None:
        return "no games table"

    # Shallowest local-engine row per position (its inventory search; a
    # deep-pass position has a deeper row besides). SQLite returns the bare
    # ``engine`` column from the row that holds the MIN(depth).
    best: dict[uuid.UUID, tuple[int, str]] = {}
    rows = await conn.stream(
        select(PositionEval.position_id, PositionEval.engine, func.min(PositionEval.depth))
        .where(
            PositionEval.engine.notin_(_NON_ENGINE_EVALS),
            PositionEval.depth < _EXACT_DEPTH,
            or_(PositionEval.eval_cp.isnot(None), PositionEval.eval_mate.isnot(None)),
        )
        .group_by(PositionEval.position_id)
    )
    async for pid, engine_name, depth in rows:
        best[pid] = (int(depth), str(engine_name))

    moves = await conn.stream(
        select(GameMove.game_id, GameMove.position_before_id, GameMove.position_after_id)
        .join(Game, Game.id == GameMove.game_id)
        .where(
            Game.analyzed_at.isnot(None),
            Game.analysis_engine.is_(None),
            Game.analysis_inventory_depth.is_(None),
        )
        .order_by(GameMove.game_id)
    )
    # Rows are written after the read has finished (writing to ``games``
    # while a SELECT that filters on it is still open is undefined in SQLite).
    pending: list[dict[str, Any]] = []
    current: uuid.UUID | None = None
    positions: set[uuid.UUID] = set()

    def derive(gid: uuid.UUID, pids: set[uuid.UUID]) -> dict[str, Any] | None:
        found = [best[p] for p in pids if p in best]
        if not found:
            return None
        engines: dict[str, int] = {}
        depths: dict[int, int] = {}
        for depth, name in found:
            engines[name] = engines.get(name, 0) + 1
            depths[depth] = depths.get(depth, 0) + 1
        engine_name = max(sorted(engines), key=lambda n: engines[n])
        # The most common one (the deeper on a tie): a row left by another
        # game with a lower setting doesn't decide it.
        depth = max(sorted(depths), key=lambda d: depths[d])
        return {"b_id": gid, "b_engine": engine_name, "b_depth": depth}

    async for gid, before_id, after_id in moves:
        if gid != current:
            if current is not None:
                row = derive(current, positions)
                if row is not None:
                    pending.append(row)
            current, positions = gid, set()
        positions.add(before_id)
        positions.add(after_id)
    if current is not None:
        row = derive(current, positions)
        if row is not None:
            pending.append(row)
    for batch in _chunks(pending, _STEP19_WRITE_BATCH):
        await conn.execute(
            update(Game).where(Game.id == bindparam("b_id")).values(
                analysis_engine=bindparam("b_engine"),
                analysis_inventory_depth=bindparam("b_depth"),
            ),
            list(batch),
        )
    filled = len(pending)
    pinned = await _keep_previous_defaults(conn)
    logger.info(
        "Migration 19: added %d column(s) to games and %d to import_jobs; "
        "engine and inventory depth read for %d analysed game(s)",
        games_added, jobs_added or 0, filled,
    )
    summary = f"{games_added + (jobs_added or 0)} column(s) added, {filled} game(s) filled"
    if pinned:
        logger.info("Migration 19: kept the earlier defaults as saved settings: %s", pinned)
        summary += f", earlier defaults kept: {', '.join(pinned)}"
    return summary


# The analysis defaults before the profiles (config.py has the "Balanced"
# profile since migration 19). Literal values, never user input.
_PREVIOUS_DEFAULTS = (("deep_depth", "25"), ("deep_nodes", "2000000"))


async def _keep_previous_defaults(conn: AsyncConnection) -> list[str]:
    """A database with analysed games was analysed with the earlier defaults
    unless the user saved other values: save those defaults for the keys
    that have no saved value, so updating the app doesn't change the
    analysis setting by itself (the Settings page then shows them as
    "Custom" next to the profiles). An environment variable still wins. A
    new, empty database gets the new defaults. Returns the keys saved."""
    if not (await conn.execute(text("PRAGMA table_info(app_settings)"))).all():
        return []
    analysed = (await conn.execute(
        select(func.count()).select_from(Game).where(Game.analyzed_at.isnot(None))
    )).scalar_one()
    if not analysed:
        return []
    saved = set((await conn.execute(text("SELECT key FROM app_settings"))).scalars().all())
    pinned: list[str] = []
    for key, value in _PREVIOUS_DEFAULTS:
        if key in saved:
            continue
        await conn.execute(
            insert(AppSetting).values(key=key, value=value, updated_at=datetime.now(timezone.utc))
        )
        pinned.append(key)
    return pinned


# --- step 20 -------------------------------------------------------------------

# Same definition ``Base.metadata.create_all`` gives ``PlayerAccount``.
_STEP20_TABLE = """
CREATE TABLE IF NOT EXISTS player_accounts (
    id CHAR(32) NOT NULL,
    player_id CHAR(32) NOT NULL,
    provider TEXT NOT NULL,
    username TEXT NOT NULL,
    username_lower TEXT NOT NULL,
    last_imported_at DATETIME,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(player_id) REFERENCES players (id)
)
"""
_STEP20_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_player_accounts_provider_username "
    "ON player_accounts (provider, username_lower)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_player_accounts_player_provider "
    "ON player_accounts (player_id, provider)",
)


async def _step20_add_player_accounts(conn: AsyncConnection) -> str:
    """Create ``player_accounts`` (a player's accounts at chess.com and
    Lichess, so one player can combine both) and give every existing player
    the account it was created with: its provider, username and import
    watermark (``players.last_imported_at``). The lifespan's ``create_all``
    normally created the table already (empty); a player that already has
    an account is left alone, so the step is safe to run again. Games,
    notes, bookmarks and practice data are not touched: they stay with the
    player."""
    await conn.execute(text(_STEP20_TABLE))
    for ddl in _STEP20_INDEXES:
        await conn.execute(text(ddl))
    if not (await conn.execute(text("PRAGMA table_info(players)"))).all():
        return "no players table"
    have_account = select(PlayerAccount.player_id)
    players = (await conn.execute(
        select(
            Player.id, Player.provider, Player.username, Player.username_lower,
            Player.last_imported_at, Player.created_at,
        )
        .where(Player.id.notin_(have_account))
        .order_by(Player.created_at, Player.id)
    )).all()
    now = datetime.now(timezone.utc)
    for pid, provider, username, lower, last_imported, created in players:
        await conn.execute(insert(PlayerAccount).values(
            id=uuid.uuid4(), player_id=pid, provider=provider, username=username,
            username_lower=lower, last_imported_at=last_imported,
            created_at=created or now,
        ))
    logger.info("Migration 20: player_accounts ensured, %d account(s) added", len(players))
    return f"{len(players)} account(s) added"


# --- step 21 -------------------------------------------------------------------

async def _step21_lichess_opening_names(conn: AsyncConnection) -> str:
    """Rewrite the opening name of stored Lichess games in the form the
    chess.com parser gives (``pgn_parser.chesscom_style_opening_name``, the
    rule new Lichess imports follow), so an opening played on both sites is
    one row in the opening list, the recommendations and the filters. Only
    ``games.opening_name`` changes; nothing else about a game, and no chess.com
    game."""
    rows = (await conn.execute(
        select(Game.id, Game.opening_name)
        .where(Game.provider == "lichess", Game.opening_name.isnot(None))
    )).all()
    changes = [
        {"b_id": gid, "b_name": new}
        for gid, name in rows
        if (new := chesscom_style_opening_name(name)) != name
    ]
    for batch in _chunks(changes, _STEP19_WRITE_BATCH):
        await conn.execute(
            update(Game).where(Game.id == bindparam("b_id")).values(
                opening_name=bindparam("b_name"),
            ),
            list(batch),
        )
    logger.info(
        "Migration 21: opening name of %d of %d Lichess game(s) rewritten",
        len(changes), len(rows),
    )
    return f"{len(changes)} Lichess opening name(s) rewritten"


# --- step 22 -------------------------------------------------------------------

# Same definition ``Base.metadata.create_all`` gives ``WonPosition``.
_STEP22_TABLE = """
CREATE TABLE IF NOT EXISTS won_positions (
    game_id CHAR(32) NOT NULL,
    won_from_ply INTEGER NOT NULL,
    slip_ply INTEGER NOT NULL,
    PRIMARY KEY (game_id),
    FOREIGN KEY(game_id) REFERENCES games (id)
)
"""


async def _step22_store_won_positions_and_hung_pieces(conn: AsyncConnection) -> str:
    """Store, for every analysed game, what the missed-wins and hung-piece
    recommendations used to recompute from every move on each request: the
    user's first won position (``won_positions``, one row per game that had
    one) and, per user blunder or miss, the material left hanging
    (``game_moves.hung_piece_loss``, a new column). Computed from the stored
    moves and positions with the functions the classification now uses
    (``game_classification.store_game_facts``), so the recommendations say
    exactly what they said before. No grade, eval, note, bookmark or
    practice row changes; unanalysed games get nothing."""
    added = await _add_columns(conn, "game_moves", (("hung_piece_loss", "INTEGER"),))
    if added is None:
        return "no game_moves table"
    await conn.execute(text(_STEP22_TABLE))
    await conn.execute(delete(WonPosition))
    await conn.execute(
        update(GameMove).where(GameMove.hung_piece_loss.isnot(None)).values(hung_piece_loss=None)
    )
    game_ids = (await conn.execute(
        select(Game.id).where(Game.analyzed_at.isnot(None)).order_by(Game.id)
    )).scalars().all()
    won = hung = 0
    for chunk in _chunks(game_ids):
        w, h = await store_game_facts(conn, chunk)
        won += w
        hung += h
    logger.info(
        "Migration 22: %d analysed game(s): %d with a won position, %d blunder/miss "
        "move(s) given a hung-piece value",
        len(game_ids), won, hung,
    )
    return f"{len(game_ids)} game(s): {won} won position(s), {hung} hung-piece value(s)"


# --- step 23 -------------------------------------------------------------------

# Same definition ``Base.metadata.create_all`` gives ``RepertoireMove``.
_STEP23_TABLE = """
CREATE TABLE IF NOT EXISTS repertoire_moves (
    id CHAR(32) NOT NULL,
    player_id CHAR(32) NOT NULL,
    color TEXT NOT NULL,
    fen_key TEXT NOT NULL,
    move_uci TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(player_id) REFERENCES players (id)
)
"""
_STEP23_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_repertoire_moves_player_color_fen "
    "ON repertoire_moves (player_id, color, fen_key)"
)
# The repertoire report (analytics/repertoire.py) reads the user's moves at
# the repertoire's positions through ix_game_moves_game_ply (per game, plies
# up to a cap; EXPLAIN QUERY PLAN of the statement it sends). With an index
# on game_moves(position_before_id) an equivalent query, timed on a copy with
# 8,058 games, was no faster (0.14 s against 0.15 s), so it is not added.


async def _step23_add_repertoire_moves_table(conn: AsyncConnection) -> str:
    """Create ``repertoire_moves`` (the player's opening repertoire: one
    intended move per position and colour) with its unique index. Like
    steps 14, 16 and 17: the lifespan's ``create_all`` normally created it
    already, and the step is a no-op then. Nothing is filled in: the
    repertoire is written by the player only."""
    existed = bool((await conn.execute(text("PRAGMA table_info(repertoire_moves)"))).all())
    await conn.execute(text(_STEP23_TABLE))
    await conn.execute(text(_STEP23_INDEX))
    logger.info(
        "Migration 23: repertoire_moves %s", "already present" if existed else "created",
    )
    return "table already present" if existed else "table created"


MIGRATIONS: list[tuple[int, str, MigrationStep]] = [
    (1, "reset-games-with-missing-evals", _step1_reset_games_with_missing_evals),
    (2, "fix-mate-sign-and-reclassify", _step2_fix_mate_sign_and_reclassify),
    (3, "reset-games-without-deep-pass", _step3_reset_games_without_deep_pass),
    (4, "fix-tablebase-scores-and-reclassify", _step4_fix_tablebase_scores_and_reclassify),
    (5, "add-deep-progress-columns", _step5_add_deep_progress_columns),
    (6, "add-app-settings-table", _step6_add_app_settings_table),
    (7, "add-query-indexes", _step7_add_query_indexes),
    (8, "dedupe-position-evals", _step8_dedupe_position_evals),
    (9, "store-game-accuracy", _step9_store_game_accuracy),
    (10, "store-game-termination", _step10_store_game_termination),
    (11, "store-move-time-spent", _step11_store_move_time_spent),
    (12, "redetect-motifs", _step12_redetect_motifs),
    (13, "add-game-notes-and-bookmarks", _step13_add_game_notes_and_bookmarks),
    (14, "add-practice-attempts-table", _step14_add_practice_attempts_table),
    (15, "unique-games-per-player", _step15_unique_games_per_player),
    (16, "add-practice-daily-items-table", _step16_add_practice_daily_items_table),
    (17, "add-practice-daily-no-set-table", _step17_add_practice_daily_no_set_table),
    (18, "reclassify-castling-best-moves", _step18_reclassify_castling_best_moves),
    (19, "record-analysis-settings", _step19_record_analysis_settings),
    (20, "add-player-accounts", _step20_add_player_accounts),
    (21, "lichess-opening-names", _step21_lichess_opening_names),
    (22, "store-won-positions-and-hung-pieces", _step22_store_won_positions_and_hung_pieces),
    (23, "add-repertoire-moves-table", _step23_add_repertoire_moves_table),
]

LATEST_VERSION = MIGRATIONS[-1][0]

