"""Player endpoints."""

import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import ColumnElement, case, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.db import get_session
from chess_review.ingestion.chesscom import ChessComClient, ChessComError, PlayerNotFoundError
from chess_review.models import ImportJob, Player
from chess_review.schemas import CreatePlayerRequest, ImportStatusResponse, PlayerOut
from chess_review.taskqueue.tasks import ACTIVE_JOB_STATUSES, import_player_games

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/players", tags=["players"])


@router.post("", response_model=PlayerOut)
async def create_player(
    body: CreatePlayerRequest,
    session: AsyncSession = Depends(get_session),
) -> Player:
    """Return the player with this username, creating it if needed.

    A new player is only created once chess.com has confirmed the name
    exists (the same archive-list request the import starts with), so a
    typo leaves nothing behind:

    * unknown or closed chess.com account: 422 with a readable ``detail``;
    * chess.com unreachable: 502 with a readable ``detail``, unless
      ``allow_unverified`` is set (the user chose to continue anyway).

    A player that is already in the database is returned without asking
    chess.com.
    """
    lower = body.username.lower()
    stmt = select(Player).where(
        Player.provider == body.provider, Player.username_lower == lower
    )
    result = await session.execute(stmt)
    player = result.scalar_one_or_none()
    if player:
        return player

    client = ChessComClient()
    try:
        await client.check_player(body.username)
    except PlayerNotFoundError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except ChessComError as e:
        if not body.allow_unverified:
            raise HTTPException(status_code=502, detail=str(e)) from e
        logger.warning("Creating player %s without a chess.com check: %s", body.username, e)
    finally:
        await client.close()

    player = Player(
        provider=body.provider,
        username=body.username,
        username_lower=lower,
    )
    session.add(player)
    await session.commit()
    await session.refresh(player)
    return player


@router.get("/{player_id}", response_model=PlayerOut)
async def get_player(
    player_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> Player:
    stmt = select(Player).where(Player.id == player_id)
    result = await session.execute(stmt)
    player = result.scalar_one_or_none()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")
    return player


# Serialises check-then-create in start_import, so two requests arriving
# together can't both see "no active job" and each start one.
_start_lock = asyncio.Lock()


def _active_first() -> ColumnElement[int]:
    return case((ImportJob.status.in_(ACTIVE_JOB_STATUSES), 0), else_=1)


@router.post("/{player_id}/import")
async def start_import(
    player_id: uuid.UUID,
    request: Request,
    full: bool = False,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str | bool]:
    """Start an import for the player, or return the job already running.

    Only one import/reanalysis job per player runs at a time: if one is
    pending or running, its id is returned with ``started: false`` and
    nothing new is started (so ``full`` is ignored then). ``full=true``
    re-reads every chess.com archive month instead of only those since the
    previous import.
    """
    stmt = select(Player).where(Player.id == player_id)
    result = await session.execute(stmt)
    player = result.scalar_one_or_none()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")

    async with _start_lock:
        active = (await session.execute(
            select(ImportJob)
            .where(
                ImportJob.player_id == player.id,
                ImportJob.status.in_(ACTIVE_JOB_STATUSES),
            )
            .order_by(ImportJob.started_at.desc())
            .limit(1)
        )).scalar_one_or_none()
        if active is not None:
            return {"job_id": str(active.id), "started": False}

        job = ImportJob(player_id=player.id, status="pending")
        session.add(job)
        await session.commit()
        await session.refresh(job)

        tm = request.app.state.task_manager
        await tm.enqueue(
            import_player_games, str(player.id),
            job_id=str(job.id), sf_pool=request.app.state.sf_pool, full=full,
        )
    return {"job_id": str(job.id), "started": True}


@router.get("/{player_id}/import/status", response_model=ImportStatusResponse | None)
async def import_status(
    player_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> ImportJob | None:
    # An unfinished job wins over a newer finished one, so the toast never
    # loses sight of work that is still going on.
    stmt = (
        select(ImportJob)
        .where(ImportJob.player_id == player_id)
        .order_by(_active_first(), ImportJob.started_at.desc())
        .limit(1)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()
