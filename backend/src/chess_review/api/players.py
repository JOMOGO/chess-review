"""Player endpoints."""

import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import analysis_profiles
from chess_review.api.settings import speed_of_this_pc
from chess_review.db import get_session
from chess_review.engine.stockfish_pool import eval_engine_name
from chess_review.ingestion.source import PlayerNotFoundError, SourceError, provider_name
from chess_review.models import Game, ImportJob, Player
from chess_review.schemas import (
    CancelImportResponse,
    CreatePlayerRequest,
    ImportStatusResponse,
    PlayerOut,
    PlayerSummary,
    ReanalysisEstimate,
)
from chess_review.taskqueue import tasks
from chess_review.taskqueue.tasks import (
    ACTIVE_JOB_STATUSES,
    import_player_games,
    mark_job_cancelled,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/players", tags=["players"])


@router.post("", response_model=PlayerOut)
async def create_player(
    body: CreatePlayerRequest,
    session: AsyncSession = Depends(get_session),
) -> Player:
    """Return the player with this username at this source (chess.com or
    Lichess), creating it if needed.

    A new player is only created once the source has confirmed the name
    exists (the same request the import starts with), so a typo leaves
    nothing behind:

    * unknown or closed account: 422 with a readable ``detail``;
    * source unreachable: 502 with a readable ``detail``, unless
      ``allow_unverified`` is set (the user chose to continue anyway).

    A player that is already in the database is returned without asking
    the source. The same name at the two sources is two players.
    """
    lower = body.username.lower()
    stmt = select(Player).where(
        Player.provider == body.provider, Player.username_lower == lower
    )
    result = await session.execute(stmt)
    player = result.scalar_one_or_none()
    if player:
        return player

    client = tasks.source_for(body.provider)
    try:
        await client.check_player(body.username)
    except PlayerNotFoundError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except SourceError as e:
        if not body.allow_unverified:
            raise HTTPException(status_code=502, detail=str(e)) from e
        logger.warning(
            "Creating player %s without a %s check: %s",
            body.username, provider_name(body.provider), e,
        )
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


@router.get("", response_model=list[PlayerSummary])
async def list_players(
    session: AsyncSession = Depends(get_session),
) -> list[PlayerSummary]:
    """Every player in the database with its source, number of stored and
    analysed games and last import, most recently imported first (players
    never imported last). For switching between accounts without typing
    the name again or starting an import."""
    counts = (
        select(
            Game.player_id.label("pid"),
            func.count().label("games"),
            func.count(Game.analyzed_at).label("analyzed"),
        )
        .group_by(Game.player_id)
        .subquery()
    )
    rows = (await session.execute(
        select(Player, counts.c.games, counts.c.analyzed)
        .outerjoin(counts, counts.c.pid == Player.id)
        .order_by(
            Player.last_imported_at.is_(None),
            Player.last_imported_at.desc(),
            Player.username_lower,
        )
    )).all()
    return [
        PlayerSummary(
            id=p.id, provider=p.provider, username=p.username,
            last_imported_at=p.last_imported_at,
            game_count=int(games or 0), analyzed_count=int(analyzed or 0),
        )
        for p, games, analyzed in rows
    ]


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
    re-reads the player's whole history at the source instead of only what
    is new since the previous import.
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

        job = ImportJob(player_id=player.id, status="pending", kind=tasks.JOB_IMPORT)
        session.add(job)
        await session.commit()
        await session.refresh(job)

        tm = request.app.state.task_manager
        await tm.enqueue(
            import_player_games, str(player.id),
            job_key=str(job.id),
            job_id=str(job.id), sf_pool=request.app.state.sf_pool, full=full,
        )
    return {"job_id": str(job.id), "started": True}


def _mode(mode: str) -> str:
    if mode not in tasks.REANALYZE_MODES:
        raise HTTPException(
            status_code=422, detail=f"mode must be one of: {', '.join(tasks.REANALYZE_MODES)}.",
        )
    return mode


def engine_label(name: str | None) -> str | None:
    """A ``PositionEval.engine`` name for display: "stockfish-18" ->
    "Stockfish 18"."""
    if not name:
        return None
    text = name.replace("-", " ")
    return text[:1].upper() + text[1:]


@router.get("/{player_id}/reanalyze/estimate", response_model=ReanalysisEstimate)
async def reanalysis_estimate(
    player_id: uuid.UUID,
    request: Request,
    mode: str = tasks.REANALYZE_LOWER,
    session: AsyncSession = Depends(get_session),
) -> ReanalysisEstimate:
    """How many games a re-analysis in ``mode`` would take and roughly how
    long it runs on this PC (``seconds`` null until the PC was measured).
    ``lower``: games analysed with a lower setting than the current one, or
    whose setting is not known; ``engine``: every analysed game, by the
    current engine (an older engine's evals are searched again)."""
    mode = _mode(mode)
    if (await session.get(Player, player_id)) is None:
        raise HTTPException(status_code=404, detail="Player not found")
    pool = request.app.state.sf_pool if hasattr(request.app.state, "sf_pool") else None
    available = bool(getattr(pool, "available", False))
    current = eval_engine_name(pool.engine_name) if available else None
    engine = current if mode == tasks.REANALYZE_ENGINE else None
    values = tasks.current_analysis_values()
    where = tasks.reanalysis_scope(player_id, mode, values)

    bench, _ = await speed_of_this_pc(request, session)
    model = await analysis_profiles.load_work_model(session)
    work = await analysis_profiles.reanalysis_work(
        session, where, values,
        engine=engine,
        engine_independent=tasks.ENGINE_INDEPENDENT_EVALS,
        non_engine=tuple(tasks.NON_ENGINE_EVALS),
        model=model,
        nps=bench.nps_all if bench is not None else None,
        workers=int(pool.pool_size) if available else 1,
    )

    other_games, other_label = 0, None
    if current is not None:
        rows = (await session.execute(
            select(Game.analysis_engine, func.count())
            .where(
                Game.player_id == player_id, Game.analyzed_at.isnot(None),
                Game.analysis_engine.isnot(None), Game.analysis_engine != current,
            )
            .group_by(Game.analysis_engine)
            .order_by(func.count().desc())
        )).all()
        other_games = sum(int(n) for _, n in rows)
        other_label = engine_label(rows[0][0]) if rows else None
    return ReanalysisEstimate(
        mode=mode, games=work.games, unknown_settings=work.unknown_settings,
        other_engine_games=other_games, engine_label=other_label,
        inventory_searches=work.inventory_searches, deep_searches=work.deep_searches,
        seconds=round(work.seconds) if work.seconds is not None else None,
    )


@router.post("/{player_id}/reanalyze")
async def start_reanalysis(
    player_id: uuid.UUID,
    request: Request,
    mode: str = tasks.REANALYZE_LOWER,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str | bool]:
    """Re-analyse the player's analysed games with the current settings
    (``mode`` as in the estimate). A job like an import: one per player
    (an unfinished job is returned with ``started: false``), shown in the
    progress panel, cancellable. Every game keeps its previous analysis
    until its new one is complete. 409 when Stockfish isn't running."""
    mode = _mode(mode)
    player = await session.get(Player, player_id)
    if player is None:
        raise HTTPException(status_code=404, detail="Player not found")
    pool = request.app.state.sf_pool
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
        if not getattr(pool, "available", False):
            raise HTTPException(
                status_code=409,
                detail="Stockfish isn't running, so the games can't be re-analyzed now.",
            )
        job = ImportJob(player_id=player.id, status="pending", kind=tasks.JOB_REANALYSIS)
        session.add(job)
        await session.commit()
        await session.refresh(job)
        await request.app.state.task_manager.enqueue(
            tasks.reanalyze_with_current, str(player.id),
            job_key=str(job.id), job_id=str(job.id), sf_pool=pool, mode=mode,
        )
    logger.info("Re-analysis (%s) started for player %s", mode, player.id)
    return {"job_id": str(job.id), "started": True}


@router.post("/{player_id}/import/cancel", response_model=CancelImportResponse)
async def cancel_import(
    player_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> CancelImportResponse:
    """Cancel the player's pending or running import/reanalysis job.

    The job stops at its current step: games whose analysis had finished
    stay analyzed, the game being analyzed at that moment stays unanalyzed
    (``analyzed_at`` NULL), and the engines go back to the pool. The job
    ends as ``cancelled``; nothing restarts it in this session (the startup
    recovery picks up the remaining games next time). ``cancelled: false``
    when there was no unfinished job, or it finished by itself first.
    """
    player = (await session.execute(
        select(Player).where(Player.id == player_id)
    )).scalar_one_or_none()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")

    # Same lock as start_import, so no new job starts halfway through.
    async with _start_lock:
        active = (await session.execute(
            select(ImportJob.id)
            .where(
                ImportJob.player_id == player.id,
                ImportJob.status.in_(ACTIVE_JOB_STATUSES),
            )
            .order_by(ImportJob.started_at.desc())
            .limit(1)
        )).scalar_one_or_none()
        if active is None:
            return CancelImportResponse(cancelled=False, job_id=None)
        tm = request.app.state.task_manager
        # Waits until the task has stopped (or never started).
        await tm.cancel(str(active))
        # Written after the task has ended, and only while the row is still
        # unfinished: covers a job that never started as well as one that
        # was cut off mid-way.
        changed = await mark_job_cancelled(active)
    if changed:
        logger.info("Cancelled job %s for player %s", active, player.id)
    return CancelImportResponse(cancelled=changed, job_id=active)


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
