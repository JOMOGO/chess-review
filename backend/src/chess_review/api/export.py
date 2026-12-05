"""Annotated PGN export: one game, or every bookmarked game of a player;
as text (for the clipboard) or saved as a file in the user's Downloads
folder.

The embedded window (pywebview) does not handle a download link, so the
"save" endpoints write the file themselves. The folder is always the
Downloads folder (``util.paths.get_downloads_dir``) and the file name is
built here from the game; nothing in the request names a path.
"""

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from chess_review.analysis.annotated_pgn import (
    ExportGame,
    ExportMove,
    annotated_pgn,
    game_filename,
    safe_filename_part,
)
from chess_review.analytics.common import best_stored_evals
from chess_review.api.deps import require_player
from chess_review.db import get_session
from chess_review.models import Game, GameMove, Player
from chess_review.schemas import SavedFileResponse
from chess_review.util.paths import get_downloads_dir

logger = logging.getLogger(__name__)

router = APIRouter(tags=["export"])


def downloads_dir() -> Path:
    """Where exports are saved. Replaced in tests."""
    return get_downloads_dir()


async def _export_games(session: AsyncSession, games: list[Game]) -> list[ExportGame]:
    """The export data of ``games`` (moves loaded), with the stored best
    move and main line of every position a move was played from."""
    position_ids = {m.position_before_id for g in games for m in g.moves}
    stored = await best_stored_evals(session, position_ids)
    out: list[ExportGame] = []
    for g in games:
        moves = sorted(g.moves, key=lambda m: m.ply)
        out.append(ExportGame(
            pgn=g.pgn,
            white=g.white_username,
            black=g.black_username,
            white_rating=g.white_rating,
            black_rating=g.black_rating,
            result=g.result,
            played_at=g.played_at,
            time_control=g.time_control,
            eco=g.eco,
            opening_name=g.opening_name,
            start_fen=moves[0].position_before.fen_key if moves else None,
            notes=g.notes,
            moves=[
                ExportMove(
                    ply=m.ply,
                    uci=m.uci,
                    classification=m.classification,
                    eval_after_cp=m.eval_after_cp,
                    clock_remaining_ms=m.clock_remaining_ms,
                    best_move_uci=(
                        stored[m.position_before_id].best_move_uci
                        if m.position_before_id in stored else None
                    ),
                    pv=stored[m.position_before_id].pv if m.position_before_id in stored else "",
                )
                for m in moves
            ],
        ))
    return out


def _with_moves() -> Any:
    return selectinload(Game.moves).selectinload(GameMove.position_before)


async def _one(session: AsyncSession, game_id: uuid.UUID) -> ExportGame:
    game = (await session.execute(
        select(Game).where(Game.id == game_id).options(_with_moves())
    )).scalar_one_or_none()
    if game is None:
        raise HTTPException(status_code=404, detail="Game not found")
    return (await _export_games(session, [game]))[0]


async def _bookmarked(session: AsyncSession, player_id: uuid.UUID) -> tuple[str, list[ExportGame]]:
    player = await session.get(Player, player_id)
    games = list((await session.execute(
        select(Game)
        .where(Game.player_id == player_id, Game.is_bookmarked.is_(True))
        .order_by(Game.played_at)
        .options(_with_moves())
    )).scalars().all())
    if not games:
        raise HTTPException(status_code=404, detail="No bookmarked games.")
    return (player.username if player else "player"), await _export_games(session, games)


def _bookmarks_filename(username: str) -> str:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return f"{safe_filename_part(username, 'player')}-bookmarked-{today}-annotated.pgn"


def _save(filename: str, text: str) -> SavedFileResponse:
    """Write ``text`` to ``filename`` in the Downloads folder without
    replacing an existing file (``name (2).pgn`` and so on)."""
    folder = downloads_dir()
    stem, suffix = Path(filename).stem, Path(filename).suffix
    target = folder / filename
    n = 2
    while target.exists():
        target = folder / f"{stem} ({n}){suffix}"
        n += 1
    try:
        target.write_text(text, encoding="utf-8")
    except OSError as e:
        logger.warning("Could not save %s: %s", target, e)
        raise HTTPException(status_code=500, detail=f"Could not save the file: {e}") from e
    logger.info("Saved annotated PGN to %s", target)
    return SavedFileResponse(path=str(target), filename=target.name)


@router.get("/games/{game_id}/annotated-pgn")
async def get_annotated_pgn(
    game_id: uuid.UUID, session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """The game as an annotated PGN (``analysis/annotated_pgn.py``)."""
    game = await _one(session, game_id)
    return {"pgn": annotated_pgn(game), "filename": game_filename(game)}


@router.post("/games/{game_id}/annotated-pgn/save", response_model=SavedFileResponse)
async def save_annotated_pgn(
    game_id: uuid.UUID, session: AsyncSession = Depends(get_session),
) -> SavedFileResponse:
    """Save the annotated PGN in the Downloads folder; returns where."""
    game = await _one(session, game_id)
    return _save(game_filename(game), annotated_pgn(game))


@router.get("/players/{player_id}/bookmarks/pgn", dependencies=[Depends(require_player)])
async def get_bookmarked_pgn(
    player_id: uuid.UUID, session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """Every bookmarked game of the player, oldest first, as one annotated
    PGN file. 404 when there is none."""
    username, games = await _bookmarked(session, player_id)
    return {
        "pgn": "\n".join(annotated_pgn(g) for g in games),
        "filename": _bookmarks_filename(username),
        "games": len(games),
    }


@router.post("/players/{player_id}/bookmarks/pgn/save", dependencies=[Depends(require_player)])
async def save_bookmarked_pgn(
    player_id: uuid.UUID, session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """Save every bookmarked game as one annotated PGN in Downloads."""
    username, games = await _bookmarked(session, player_id)
    saved = _save(_bookmarks_filename(username), "\n".join(annotated_pgn(g) for g in games))
    return {"path": saved.path, "filename": saved.filename, "games": len(games)}
