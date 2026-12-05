"""Practice endpoints: the next positions to practise, a check of a move,
recording a finished attempt, and the progress so far.

The rules (which positions, the repetition schedule, when a move counts as
right) are in ``analytics/practice.py``. Nothing here is cached: an attempt
changes the queue but not the insights cache's fingerprint.
"""

import uuid
from typing import Any, Literal

import chess
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from chess_review.analysis.motifs import ALL_MOTIFS
from chess_review.analytics.common import TimeClass
from chess_review.analytics.practice import (
    Filters,
    find_practice_move,
    judge_move,
    practice_progress,
    practice_queue,
)
from chess_review.api.deps import require_player
from chess_review.api.insights import Range, _resolve_since
from chess_review.db import get_session
from chess_review.models import Game, PracticeAttempt
from chess_review.schemas import PracticeAttemptRequest, PracticeCheckRequest

router = APIRouter(tags=["practice"])

Phase = Literal["opening", "middlegame", "endgame"]
Color = Literal["white", "black"]
Motif = Literal[ALL_MOTIFS]  # type: ignore[valid-type]

NO_ENGINE_NOTE = "The engine is not available, so only the stored best move counts."
BUSY_NOTE = "An import or analysis is running, so only the stored best move counts."


def engine_status(request: Request) -> tuple[bool, str | None]:
    """Whether a move other than the stored best can be checked with the
    interactive engine now, and if not, why (for the interface)."""
    state = request.app.state
    sf = getattr(state, "sf_pool", None)
    if sf is None or not sf.available:
        return False, NO_ENGINE_NOTE
    tm = getattr(state, "task_manager", None)
    if tm is not None and tm.has_active_jobs():
        return False, BUSY_NOTE
    return True, None


@router.get("/players/{player_id}/practice", dependencies=[Depends(require_player)])
async def get_practice(
    player_id: uuid.UUID,
    request: Request,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    phase: Phase | None = None,
    motif: Motif | None = None,
    opening: str | None = Query(None, max_length=200),
    color: Color | None = None,
    limit: int = Query(10, ge=1, le=50),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The next due practice positions within the app-wide range and tempo
    and the filters (phase, motif, exact opening name and your colour),
    with the counts, and whether the engine can check other moves."""
    filters = Filters(
        since=_resolve_since(range, None), time_class=time_class, phase=phase,
        motif=motif, opening=opening or None, color=color,
    )
    out = await practice_queue(session, player_id, filters, limit=limit)
    ok, note = engine_status(request)
    out["engine_check"] = ok
    out["engine_note"] = note
    return out


@router.get("/players/{player_id}/practice/progress", dependencies=[Depends(require_player)])
async def get_practice_progress(
    player_id: uuid.UUID, session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Positions practised, attempts and the share right with the first
    move, overall and per motif and phase."""
    return await practice_progress(session, player_id)


@router.post("/practice/check")
async def check_practice_move(
    body: PracticeCheckRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Is ``move`` (UCI) a right answer in the position before the user's
    move at ``ply``? 404 for an unknown game or ply, 422 for a move that is
    not legal there. Nothing is stored."""
    found = await find_practice_move(session, body.game_id, body.ply)
    if found is None:
        raise HTTPException(status_code=404, detail="No such move in this game.")
    _, fen_key, best_uci = found
    board = chess.Board(fen_key + " 0 1")
    try:
        move = board.parse_uci(body.move.strip())
    except ValueError:
        raise HTTPException(status_code=422, detail="That move is not legal here.") from None
    best = None
    if best_uci:
        try:
            best = board.parse_uci(best_uci)
        except ValueError:
            best = None
    ok, note = engine_status(request)
    return await judge_move(
        board, move, best, getattr(request.app.state, "sf_pool", None),
        engine_ok=ok, engine_note=note,
    )


@router.post("/players/{player_id}/practice/attempts", dependencies=[Depends(require_player)])
async def record_practice_attempt(
    player_id: uuid.UUID,
    body: PracticeAttemptRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Store one finished attempt (keyed by game, ply and the position
    before the move; see ``PracticeAttempt``). 404 when the game is not
    this player's or has no move at that ply."""
    game = await session.get(Game, body.game_id, options=[defer(Game.pgn)])
    if game is None or game.player_id != player_id:
        raise HTTPException(status_code=404, detail="Game not found")
    found = await find_practice_move(session, body.game_id, body.ply)
    if found is None:
        raise HTTPException(status_code=404, detail="No such move in this game.")
    _, fen_key, _ = found
    attempt = PracticeAttempt(
        player_id=player_id, game_id=body.game_id, ply=body.ply, fen_key=fen_key,
        correct=body.correct, tries=body.tries, solved=body.solved or body.correct,
        hint_used=body.hint_used,
    )
    session.add(attempt)
    await session.commit()
    return {"id": str(attempt.id), "attempted_at": attempt.attempted_at.isoformat()}
