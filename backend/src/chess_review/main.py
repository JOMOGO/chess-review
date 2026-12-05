"""FastAPI application entry point."""

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, text

from chess_review.api.analysis import router as analysis_router
from chess_review.api.games import router as games_router
from chess_review.api.insights import router as insights_router
from chess_review.api.players import router as players_router
from chess_review.config import settings
from chess_review.db import Base, async_session, engine
from chess_review.engine.stockfish_pool import StockfishPool, auto_hash_mb
from chess_review.migrations import run_migrations
from chess_review.models import Game
from chess_review.schemas import HealthResponse
from chess_review.taskqueue.manager import TaskManager
from chess_review.taskqueue.tasks import (
    create_reanalysis_job,
    fail_interrupted_jobs,
    reanalyze_player,
)
from chess_review.util.paths import get_static_dir

from chess_review.util.paths import get_app_data_dir

_log_file = get_app_data_dir() / "chess_review.log"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(str(_log_file), encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)
logger.info("Log file: %s", _log_file)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Create tables
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("Database tables ensured")

    # Run-once data migrations (PRAGMA user_version), before anything reads
    # or analyzes games.
    db_version = await run_migrations(engine)
    logger.info("Database at migration version %d", db_version)

    # Nothing runs yet, so any job still marked pending/running was cut off
    # when the app last closed. Close those rows before recovery is planned
    # (and before the API can report them as active).
    n_interrupted = await fail_interrupted_jobs()
    if n_interrupted:
        logger.info("Marked %d interrupted import job(s) as failed", n_interrupted)

    # Auto-detect worker count. Leave 2 cores free for the user (browser,
    # OS, IDE) so analysis doesn't freeze the machine, then run one worker
    # per remaining core with Threads=1. That maximises parallelism on
    # multi-game imports (each game pins one engine, so more workers = more
    # games in flight). Power users can override via CHESS_REVIEW_SF_WORKERS.
    import os
    cpu_count = os.cpu_count() or 4
    worker_count = settings.sf_workers or max(1, cpu_count - 2)
    logger.info(
        "Using %d Stockfish workers (cores: %d, threads/engine: %d)",
        worker_count, cpu_count, settings.sf_threads,
    )

    # Start task manager
    tm = TaskManager(max_concurrent=worker_count)
    await tm.start()
    app.state.task_manager = tm

    # Ensure Stockfish binary exists (auto-download if needed)
    from chess_review.engine.sf_download import ensure_stockfish

    sf_path = settings.stockfish_path  # explicit override from env
    if not sf_path:
        resolved = await ensure_stockfish()
        sf_path = str(resolved) if resolved else ""

    # Pick Hash size: explicit override wins, otherwise auto-size by pool + RAM.
    hash_mb = settings.sf_hash_mb if settings.sf_hash_mb > 0 else auto_hash_mb(worker_count)
    logger.info("Stockfish Hash: %d MB per engine (%d engines)", hash_mb, worker_count)

    # Start Stockfish pool
    sf = StockfishPool(
        sf_path,
        pool_size=worker_count,
        hash_mb=hash_mb,
    )
    await sf.start()
    app.state.sf_pool = sf

    # Recover analysis for any games whose previous session was interrupted —
    # app killed mid-analysis, Stockfish crashed, etc. One reanalysis task
    # per affected player so the toast shows progress. The job row is created
    # before the API serves requests, so the on-open import from the frontend
    # gets this job back instead of starting a second one (see start_import);
    # the per-player lock in tasks.py keeps them apart regardless.
    if sf.available:
        async with async_session() as session:
            rows = (await session.execute(
                select(Game.player_id, func.count(Game.id))
                .where(Game.analyzed_at.is_(None))
                .group_by(Game.player_id)
            )).all()
        for player_id, count in rows:
            logger.info(
                "Recovering %d unanalyzed game(s) for player %s",
                count, player_id,
            )
            job_id = await create_reanalysis_job(player_id, count)
            await tm.enqueue(reanalyze_player, str(player_id), sf_pool=sf, job_id=str(job_id))

    yield

    await tm.stop()
    await sf.stop()
    await engine.dispose()


app = FastAPI(title="Chess Review", version="0.1.0", lifespan=lifespan)

# CORS for dev mode (Vite on :5173)
if settings.dev_mode:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

# API routes
app.include_router(players_router, prefix="/api")
app.include_router(games_router, prefix="/api")
app.include_router(analysis_router, prefix="/api")
app.include_router(insights_router, prefix="/api")


@app.get("/api/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    # Check DB
    db_ok = False
    try:
        async with async_session() as session:
            await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        logger.exception("DB health check failed")

    # Check engine
    sf: StockfishPool = app.state.sf_pool
    engine_name = sf.engine_name if sf.available else "unavailable"

    # Check queue
    tm: TaskManager = app.state.task_manager
    queue_ok = tm._worker_task is not None and not tm._worker_task.done()

    status = "ok" if (db_ok and sf.available and queue_ok) else "degraded"
    return HealthResponse(status=status, db=db_ok, engine=engine_name, queue=queue_ok)


# Serve React SPA (static files)
static_dir = get_static_dir()
if static_dir.exists() and (static_dir / "index.html").exists():
    app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

    # Serve other static files (favicon, etc.) from root
    @app.get("/favicon.ico")
    async def favicon() -> FileResponse:
        return FileResponse(static_dir / "favicon.ico")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str) -> FileResponse:
        """SPA fallback: serve index.html for all non-API routes."""
        file_path = static_dir / full_path
        if file_path.is_file():
            return FileResponse(file_path)
        return FileResponse(static_dir / "index.html")
