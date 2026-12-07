"""Repertoire endpoints: the player's intended opening moves per colour,
setting and removing them, and the report of where the games left them.

The rules (lines, the report) are in ``analytics/repertoire.py``. Nothing
here is cached: a changed repertoire shows at once, and the report reads
only the user's moves at the repertoire's positions.

The repertoire belongs to the player, not to games: only these endpoints
write ``repertoire_moves``.
"""

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import TimeClass
from chess_review.analytics.repertoire import (
    Color,
    RepertoireError,
    board_of,
    connect_lines,
    describe_entry,
    list_entries,
    normalise_entry,
    repertoire_view,
)
from chess_review.api.deps import require_player
from chess_review.api.insights import Range, _resolve_since
from chess_review.db import get_session
from chess_review.models import RepertoireMove
from chess_review.schemas import RepertoireMoveRequest

router = APIRouter(
    prefix="/players/{player_id}/repertoire",
    tags=["repertoire"],
    dependencies=[Depends(require_player)],
)


@router.get("")
async def get_repertoire(
    player_id: uuid.UUID,
    color: Color,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    report: bool = True,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """The repertoire of one colour: every entry with its line from the
    start (or none, when it doesn't connect), and with ``report`` (the
    default) what the player's games of that colour did at each position
    within the range and tempo, and the totals. ``report=false`` gives the
    entries only (``totals`` is null)."""
    return await repertoire_view(
        session, player_id, color, report=report,
        since=_resolve_since(range, None), time_class=time_class,
    )


@router.put("/moves")
async def set_repertoire_move(
    player_id: uuid.UUID,
    body: RepertoireMoveRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Set the move the player intends to play in a position, replacing the
    one stored there for that colour. 422 when the position can't be read,
    the colour is not to move there or the move is not legal there.
    Answers with the entry and the move it replaced (null when there was
    none, or it was the same move)."""
    try:
        key, uci = normalise_entry(body.color, body.fen_key, body.move_uci)
    except RepertoireError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    previous = (await session.execute(
        select(RepertoireMove.move_uci).where(
            RepertoireMove.player_id == player_id,
            RepertoireMove.color == body.color,
            RepertoireMove.fen_key == key,
        )
    )).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    await session.execute(
        sqlite_insert(RepertoireMove)
        .values(
            id=uuid.uuid4(), player_id=player_id, color=body.color, fen_key=key,
            move_uci=uci, created_at=now, updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=["player_id", "color", "fen_key"],
            set_={"move_uci": uci, "updated_at": now},
        )
    )
    await session.commit()

    entries = await list_entries(session, player_id, body.color)
    lines = connect_lines(body.color, {e.fen_key: e.move_uci for e in entries})
    entry = next(e for e in entries if e.fen_key == key)
    replaced = None
    if previous is not None and previous != uci:
        board = board_of(key)
        try:
            san = board.san(board.parse_uci(previous))
        except ValueError:
            san = previous
        replaced = {"move_uci": previous, "san": san}
    return {"entry": describe_entry(entry, lines.get(key)), "replaced": replaced}


@router.delete("/moves/{move_id}")
async def delete_repertoire_move(
    player_id: uuid.UUID,
    move_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> dict[str, int]:
    """Remove one entry. 404 when it is not this player's."""
    result = await session.execute(
        delete(RepertoireMove).where(
            RepertoireMove.id == move_id, RepertoireMove.player_id == player_id,
        )
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        await session.rollback()
        raise HTTPException(status_code=404, detail="No such move in your repertoire.")
    await session.commit()
    return {"deleted": 1}


@router.delete("")
async def clear_repertoire(
    player_id: uuid.UUID,
    color: Color,
    session: AsyncSession = Depends(get_session),
) -> dict[str, int]:
    """Remove every entry of one colour (``color`` is required: the other
    colour's repertoire stays). The interface asks first."""
    result = await session.execute(
        delete(RepertoireMove).where(
            RepertoireMove.player_id == player_id, RepertoireMove.color == color,
        )
    )
    await session.commit()
    return {"deleted": int(result.rowcount or 0)}  # type: ignore[attr-defined]
