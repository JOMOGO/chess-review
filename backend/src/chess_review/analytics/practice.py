"""Practice: your own errors as puzzles.

**Which positions.** Your moves graded ``mistake``, ``blunder`` or ``miss``
in an analysed game, where the stored best move (``best_stored_evals``) is
legal in the position and differs from the move you played. Left out:

* the best move is hardly better than what you played: the stored loss
  (``cp_loss``, the eval with the best move minus the eval after yours) is
  under ``MIN_GAIN_CP``;
* the position was already decided: you were already lost before the move
  (``DECIDED_LOSS_CP``, -300 from your side), or still clearly winning after
  it (``STILL_WINNING_CP``, +300), so the result did not hinge on it.

A position you went wrong in in several games is one puzzle (the most
recent game is the one shown and linked).

**Repetition rule** (kept small on purpose), per position, from its
attempts (``PracticeAttempt``):

* never practised: due now (``new``);
* the last attempt was not solved with the first move: due again
  ``AGAIN_AFTER`` (10 minutes) after it (``again``), so it comes back in the
  same session once a few other puzzles have passed;
* the last attempt was right with the first move: due after one day times
  three to the power ``k - 1``, where ``k`` is the number of first-move
  successes in a row up to the last attempt (1, 3, 9, 27 days, at most
  ``MAX_INTERVAL``) (``review``).

What is due is offered in this order: ``again`` (longest overdue first),
then ``new`` (most recent game first), then ``review`` (longest overdue
first). Positions that are not due yet are not offered.

**Is a move right?** (``judge_move``) The stored best move always is, and
so is a move that mates at once. Any other move is checked with the
interactive engine (the one behind ``POST /api/analyze``, separate from the
analysis pool): the position after your move and the position after the
best move are searched to the same depth, and your move counts as right
when ``classify_move`` would grade it ``best`` or ``good`` against the best
move (under 40 cp worse, or in a decided position as little as 3.7 points
of winning chances). Without an engine, or while an import or analysis is
running, only the stored best move counts, and the answer says so.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import chess
import chess.engine
from sqlalchemy import and_, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import best_stored_evals, time_class_filter
from chess_review.engine.analysis_orchestrator import (
    DECIDED_LOSS_CP,
    STILL_WINNING_CP,
    classify_move,
    eval_to_cp,
    mated_cp,
    score_to_cp,
)
from chess_review.models import Game, GameMove, MoveTactic, Position, PracticeAttempt

PRACTICE_CLASSES = ("mistake", "blunder", "miss")
PHASES = ("opening", "middlegame", "endgame")
MIN_GAIN_CP = 100

AGAIN_AFTER = timedelta(minutes=10)
FIRST_INTERVAL = timedelta(days=1)
INTERVAL_FACTOR = 3
MAX_INTERVAL = timedelta(days=90)

# Moves of the engine's main line shown after a puzzle (the stored line is
# at most 5 moves; see engine/analysis_orchestrator.py).
LINE_MAX_PLIES = 6
# Search depth of the engine check of a move other than the stored best.
CHECK_DEPTH = 16
CORRECT_GRADES = ("best", "good")

STATUS_ORDER = {"again": 0, "new": 1, "review": 2}


@dataclass
class Schedule:
    status: str                  # new | again | review
    due_at: datetime | None      # None: due now (never practised)
    attempts: int = 0
    last_at: datetime | None = None
    last_correct: bool | None = None


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def schedule(attempts: list[tuple[datetime, bool]]) -> Schedule:
    """The repetition state of one position from its attempts
    ``(attempted_at, correct)`` in any order (see the module docstring)."""
    if not attempts:
        return Schedule(status="new", due_at=None)
    ordered = sorted(((_aware(t), c) for t, c in attempts), key=lambda a: a[0])
    last_at, last_correct = ordered[-1]
    if not last_correct:
        return Schedule("again", last_at + AGAIN_AFTER, len(ordered), last_at, False)
    streak = 0
    for _, correct in reversed(ordered):
        if not correct:
            break
        streak += 1
    interval = min(FIRST_INTERVAL * INTERVAL_FACTOR ** (streak - 1), MAX_INTERVAL)
    return Schedule("review", last_at + interval, len(ordered), last_at, True)


def is_due(s: Schedule, now: datetime) -> bool:
    return s.due_at is None or s.due_at <= now


@dataclass
class Candidate:
    """One practice position (the most recent game it occurred in)."""

    move_id: uuid.UUID
    game_id: uuid.UUID
    ply: int
    fen_key: str
    played_uci: str
    played_san: str
    classification: str
    cp_loss: int
    eval_before_cp: int
    eval_after_cp: int
    phase: str | None
    user_color: str
    played_at: datetime
    opening_name: str | None
    eco: str | None
    time_class: str
    opponent: str
    opponent_rating: int | None
    best_uci: str
    pv: str
    motifs: list[str] = field(default_factory=list)


@dataclass
class Filters:
    since: datetime | None = None
    time_class: str | None = None
    phase: str | None = None
    motif: str | None = None
    opening: str | None = None
    color: str | None = None


def _legal(board: chess.Board, uci: str) -> chess.Move | None:
    try:
        return board.parse_uci(uci)
    except ValueError:
        return None


def _board(fen_key: str) -> chess.Board | None:
    try:
        return chess.Board(fen_key + " 0 1")
    except ValueError:
        return None


def decided(eval_before_cp: int, eval_after_cp: int, user_white: bool) -> bool:
    """Already lost before the move, or still clearly winning after it
    (both from the user's side)."""
    sign = 1 if user_white else -1
    return sign * eval_before_cp <= DECIDED_LOSS_CP or sign * eval_after_cp >= STILL_WINNING_CP


async def practice_candidates(
    session: AsyncSession, player_id: uuid.UUID, filters: Filters,
) -> list[Candidate]:
    """Every practice position within ``filters``, most recent game first,
    one per position (see the module docstring for what qualifies)."""
    conditions = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        GameMove.is_user_move.is_(True),
        GameMove.classification.in_(PRACTICE_CLASSES),
        GameMove.cp_loss >= MIN_GAIN_CP,
        GameMove.eval_before_cp.isnot(None),
        GameMove.eval_after_cp.isnot(None),
    ]
    if filters.since is not None:
        conditions.append(Game.played_at >= filters.since)
    conditions += time_class_filter(filters.time_class)
    if filters.phase:
        conditions.append(GameMove.phase == filters.phase)
    if filters.opening:
        conditions.append(Game.opening_name == filters.opening)
    if filters.color:
        conditions.append(Game.user_color == filters.color)
    if filters.motif:
        conditions.append(exists().where(
            MoveTactic.game_move_id == GameMove.id, MoveTactic.motif == filters.motif,
        ))
    rows = (await session.execute(
        select(
            GameMove.id, GameMove.game_id, GameMove.ply, GameMove.uci, GameMove.san,
            GameMove.classification, GameMove.cp_loss, GameMove.eval_before_cp,
            GameMove.eval_after_cp, GameMove.phase, GameMove.position_before_id,
            Position.fen_key, Game.user_color, Game.played_at, Game.opening_name, Game.eco,
            Game.time_class, Game.white_username, Game.black_username,
            Game.white_rating, Game.black_rating,
        )
        .join(Game, Game.id == GameMove.game_id)
        .join(Position, Position.id == GameMove.position_before_id)
        .where(and_(*conditions))
        .order_by(Game.played_at.desc(), Game.id, GameMove.ply)
    )).all()

    rows = [
        r for r in rows
        if not decided(r.eval_before_cp, r.eval_after_cp, r.user_color == "white")
    ]
    stored = await best_stored_evals(session, {r.position_before_id for r in rows})

    out: list[Candidate] = []
    seen: set[str] = set()
    for r in rows:
        if r.fen_key in seen:
            continue
        entry = stored.get(r.position_before_id)
        board = _board(r.fen_key)
        if entry is None or not entry.best_move_uci or board is None:
            continue
        best = _legal(board, entry.best_move_uci)
        played = _legal(board, r.uci)
        if best is None or played is None or best == played:
            continue
        seen.add(r.fen_key)
        user_white = r.user_color == "white"
        out.append(Candidate(
            move_id=r.id, game_id=r.game_id, ply=r.ply, fen_key=r.fen_key,
            played_uci=played.uci(), played_san=r.san, classification=r.classification,
            cp_loss=r.cp_loss, eval_before_cp=r.eval_before_cp, eval_after_cp=r.eval_after_cp,
            phase=r.phase, user_color=r.user_color, played_at=r.played_at,
            opening_name=r.opening_name, eco=r.eco, time_class=r.time_class,
            opponent=r.black_username if user_white else r.white_username,
            opponent_rating=r.black_rating if user_white else r.white_rating,
            best_uci=best.uci(), pv=entry.pv,
        ))

    if out:
        motif_rows = (await session.execute(
            select(MoveTactic.game_move_id, MoveTactic.motif)
            .where(MoveTactic.game_move_id.in_([c.move_id for c in out]))
        )).all()
        by_move: dict[uuid.UUID, list[str]] = defaultdict(list)
        for move_id, motif in motif_rows:
            by_move[move_id].append(motif)
        for c in out:
            c.motifs = sorted(by_move.get(c.move_id, []))
    return out


async def _attempts_by_position(
    session: AsyncSession, player_id: uuid.UUID,
) -> dict[str, list[tuple[datetime, bool]]]:
    rows = (await session.execute(
        select(PracticeAttempt.fen_key, PracticeAttempt.attempted_at, PracticeAttempt.correct)
        .where(PracticeAttempt.player_id == player_id)
    )).all()
    out: dict[str, list[tuple[datetime, bool]]] = defaultdict(list)
    for fen, at, correct in rows:
        out[fen].append((at, bool(correct)))
    return out


def _queue_key(c: Candidate, s: Schedule, index: int) -> tuple[Any, ...]:
    """Sort key for what is due: again, then new (newest game first, which
    is the candidates' own order), then review; overdue longest first."""
    order = STATUS_ORDER[s.status]
    if s.status == "new":
        return (order, index)
    assert s.due_at is not None
    return (order, s.due_at.timestamp(), index)


def _line_san(board: chess.Board, pv: str, first: str) -> list[str]:
    """The stored main line (or just the best move) in SAN, legal moves
    only, at most ``LINE_MAX_PLIES``."""
    tokens = pv.split()
    if not tokens or _legal(board, tokens[0]) != _legal(board, first):
        tokens = [first]
    board = board.copy(stack=False)
    out: list[str] = []
    for token in tokens[:LINE_MAX_PLIES]:
        move = _legal(board, token)
        if move is None:
            break
        out.append(board.san(move))
        board.push(move)
    return out


def full_fen(fen_key: str, ply: int) -> str:
    """A board FEN for the position before the move at ``ply`` (the stored
    ``fen_key`` has no move counters)."""
    return f"{fen_key} 0 {(ply + 1) // 2}"


def _item(
    c: Candidate, s: Schedule,
    previous: dict[tuple[uuid.UUID, int], tuple[str, str]],
) -> dict[str, Any]:
    board = _board(c.fen_key)
    assert board is not None
    best = _legal(board, c.best_uci)
    assert best is not None
    last = previous.get((c.game_id, c.ply - 1))
    line = _line_san(board, c.pv, c.best_uci)
    return {
        "game_id": str(c.game_id),
        "ply": c.ply,
        "fen": full_fen(c.fen_key, c.ply),
        "fen_key": c.fen_key,
        "user_color": c.user_color,
        "last_move": {"uci": last[0], "san": last[1]} if last else None,
        "played": {
            "uci": c.played_uci, "san": c.played_san, "classification": c.classification,
            "cp_loss": c.cp_loss, "eval_before_cp": c.eval_before_cp,
            "eval_after_cp": c.eval_after_cp,
        },
        "best": {
            "uci": c.best_uci,
            "san": board.san(best),
            "line_san": line,
            "piece": chess.piece_name(board.piece_type_at(best.from_square) or chess.PAWN),
            "from_square": chess.square_name(best.from_square),
        },
        "motifs": c.motifs,
        "phase": c.phase,
        "opening_name": c.opening_name,
        "eco": c.eco,
        "played_at": c.played_at.isoformat(),
        "time_class": c.time_class,
        "opponent": c.opponent,
        "opponent_rating": c.opponent_rating,
        "status": s.status,
        "attempts": s.attempts,
        "last_attempt_at": s.last_at.isoformat() if s.last_at else None,
        "last_correct": s.last_correct,
    }


async def practice_queue(
    session: AsyncSession,
    player_id: uuid.UUID,
    filters: Filters,
    *,
    limit: int = 10,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The next ``limit`` due practice positions within ``filters`` (in the
    order of the module docstring) and the counts: ``total`` positions,
    ``due`` now (of which ``new``), and when the next one not yet due
    comes up (``next_due_at``)."""
    now = now or datetime.now(timezone.utc)
    candidates = await practice_candidates(session, player_id, filters)
    attempts = await _attempts_by_position(session, player_id)
    scheduled = [(c, schedule(attempts.get(c.fen_key, []))) for c in candidates]
    due = [
        (i, c, s) for i, (c, s) in enumerate(scheduled) if is_due(s, now)
    ]
    due.sort(key=lambda t: _queue_key(t[1], t[2], t[0]))
    later = [s.due_at for _, s in scheduled if not is_due(s, now) and s.due_at is not None]

    picked = due[:limit]
    return {
        "items": await practice_items(session, [(c, s) for _, c, s in picked]),
        "total": len(candidates),
        "due": len(due),
        "new": sum(1 for _, _, s in due if s.status == "new"),
        "next_due_at": min(later).isoformat() if later else None,
    }


async def practice_items(
    session: AsyncSession, picked: list[tuple[Candidate, Schedule]],
) -> list[dict[str, Any]]:
    """The puzzles as served to the page (with the opponent's move that led
    to each position), in the order given."""
    previous: dict[tuple[uuid.UUID, int], tuple[str, str]] = {}
    wanted = [(c.game_id, c.ply - 1) for c, _ in picked if c.ply > 1]
    if wanted:
        rows = (await session.execute(
            select(GameMove.game_id, GameMove.ply, GameMove.uci, GameMove.san).where(
                GameMove.game_id.in_({g for g, _ in wanted}),
                GameMove.ply.in_({p for _, p in wanted}),
            )
        )).all()
        previous = {(r.game_id, r.ply): (r.uci, r.san) for r in rows}
    return [_item(c, s, previous) for c, s in picked]


async def scheduled_candidates(
    session: AsyncSession, player_id: uuid.UUID, filters: Filters,
) -> list[tuple[Candidate, Schedule]]:
    """Every practice position within ``filters`` with its repetition
    state, most recent game first."""
    candidates = await practice_candidates(session, player_id, filters)
    attempts = await _attempts_by_position(session, player_id)
    return [(c, schedule(attempts.get(c.fen_key, []))) for c in candidates]


async def practice_progress(session: AsyncSession, player_id: uuid.UUID) -> dict[str, Any]:
    """What you practised: positions, attempts, the share right with the
    first move, overall and per motif and phase of the move (as the
    analysis now has them)."""
    rows = (await session.execute(
        select(
            PracticeAttempt.fen_key, PracticeAttempt.correct, PracticeAttempt.solved,
            GameMove.id, GameMove.phase,
        )
        .outerjoin(GameMove, and_(
            GameMove.game_id == PracticeAttempt.game_id, GameMove.ply == PracticeAttempt.ply,
        ))
        .where(PracticeAttempt.player_id == player_id)
    )).all()
    motif_rows = (await session.execute(
        select(MoveTactic.game_move_id, MoveTactic.motif)
        .where(MoveTactic.game_move_id.in_({r.id for r in rows if r.id is not None}))
    )).all() if rows else []
    motifs: dict[uuid.UUID, list[str]] = defaultdict(list)
    for move_id, motif in motif_rows:
        motifs[move_id].append(motif)

    def tally() -> Counter[str]:
        return Counter(attempts=0, correct=0)

    total = tally()
    by_motif: dict[str, Counter[str]] = defaultdict(tally)
    by_phase: dict[str, Counter[str]] = defaultdict(tally)
    solved = 0
    for r in rows:
        groups = [total]
        if r.phase:
            groups.append(by_phase[r.phase])
        for m in motifs.get(r.id, []) if r.id is not None else []:
            groups.append(by_motif[m])
        for g in groups:
            g["attempts"] += 1
            g["correct"] += int(bool(r.correct))
        solved += int(bool(r.solved) or bool(r.correct))

    def row(key: str, value: str, t: Counter[str]) -> dict[str, Any]:
        n = t["attempts"]
        return {key: value, "attempts": n, "correct": t["correct"],
                "share": round(t["correct"] / n, 3) if n else None}

    n = total["attempts"]
    return {
        "positions": len({r.fen_key for r in rows}),
        "attempts": n,
        "correct": total["correct"],
        "share": round(total["correct"] / n, 3) if n else None,
        "solved": solved,
        "by_motif": [
            row("motif", m, t)
            for m, t in sorted(by_motif.items(), key=lambda kv: (-kv[1]["attempts"], kv[0]))
        ],
        "by_phase": [row("phase", p, by_phase[p]) for p in PHASES if by_phase[p]["attempts"]],
    }


async def find_practice_move(
    session: AsyncSession, game_id: uuid.UUID, ply: int,
) -> tuple[GameMove, str, str | None] | None:
    """The user's move at ``ply`` of the game, the position before it and
    its stored best move (``None`` when there is none)."""
    row = (await session.execute(
        select(GameMove, Position.fen_key)
        .join(Position, Position.id == GameMove.position_before_id)
        .where(GameMove.game_id == game_id, GameMove.ply == ply)
    )).first()
    if row is None:
        return None
    move, fen_key = row
    stored = await best_stored_evals(session, [move.position_before_id])
    entry = stored.get(move.position_before_id)
    return move, fen_key, (entry.best_move_uci or None) if entry else None


def _search_cp(info: list[chess.engine.InfoDict], board: chess.Board) -> int | None:
    """White-POV ``eval_to_cp`` score of a finished search, or of the
    position itself when nothing can be searched (stalemate, a draw)."""
    if board.is_checkmate():
        return mated_cp(board.turn == chess.WHITE)
    if board.is_game_over(claim_draw=False):
        return 0
    if not info:
        return None
    cp, mate = score_to_cp(info[0])
    if cp is None and mate is None:
        return None
    return eval_to_cp(cp, mate)


async def judge_move(
    board: chess.Board,
    move: chess.Move,
    best: chess.Move | None,
    engine: Any,
    *,
    engine_ok: bool,
    engine_note: str | None,
) -> dict[str, Any]:
    """Is ``move`` a right answer in ``board`` (see the module docstring)?

    ``engine`` is the ``StockfishPool`` (its interactive engine is used);
    ``engine_ok`` False (no engine, or a job running) leaves only the
    stored best move, with ``engine_note`` saying why."""
    san = board.san(move)
    out: dict[str, Any] = {
        "move_uci": move.uci(), "move_san": san,
        "best_uci": best.uci() if best else None,
        "best_san": board.san(best) if best else None,
        "loss_cp": None, "judged_by": "stored", "engine_note": None,
    }
    if best is not None and move == best:
        return {**out, "correct": True, "verdict": "best"}
    after = board.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        return {**out, "correct": True, "verdict": "mate"}
    if best is None or not engine_ok:
        return {**out, "correct": False, "verdict": "wrong", "engine_note": engine_note}

    after_best = board.copy(stack=False)
    after_best.push(best)
    try:
        info_move = [] if after.is_game_over() else await engine.analyse_interactive(
            after, CHECK_DEPTH, 1,
        )
        info_best = [] if after_best.is_game_over() else await engine.analyse_interactive(
            after_best, CHECK_DEPTH, 1,
        )
    except RuntimeError:
        return {
            **out, "correct": False, "verdict": "wrong",
            "engine_note": "The engine did not answer, so only the stored best move counts.",
        }
    cp_move = _search_cp(info_move, after)
    cp_best = _search_cp(info_best, after_best)
    if cp_move is None or cp_best is None:
        return {
            **out, "correct": False, "verdict": "wrong",
            "engine_note": "The engine gave no score, so only the stored best move counts.",
        }
    grade, loss = classify_move(cp_best, cp_move, cp_best, board.turn == chess.WHITE)
    correct = grade in CORRECT_GRADES
    return {
        **out, "correct": correct, "verdict": "alternative" if correct else "wrong",
        "loss_cp": loss, "judged_by": "engine",
    }
