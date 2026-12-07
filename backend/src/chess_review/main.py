"""FastAPI application entry point."""

import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from chess_review import app_settings
from chess_review.api.analysis import router as analysis_router
from chess_review.api.export import router as export_router
from chess_review.api.games import router as games_router
from chess_review.api.insights import router as insights_router
from chess_review.api.players import router as players_router
from chess_review.api.practice import router as practice_router
from chess_review.api.repertoire import router as repertoire_router
from chess_review.api.settings import router as settings_router
from chess_review.api.updates import router as updates_router
from chess_review.config import settings
from chess_review.db import Base, async_session, engine
from chess_review.engine.stockfish_pool import StockfishPool
from chess_review.engine_control import EngineControl
from chess_review.schemas import EngineRetryResponse, HealthResponse
from chess_review.startup import (
    PHASE_DOWNLOADING_ENGINE,
    PHASE_ERROR,
    PHASE_MIGRATING,
    PHASE_READY,
    PHASE_STARTING,
    PHASE_STARTING_ENGINE,
    Startup,
)
from chess_review.taskqueue.manager import TaskManager
from chess_review.util.paths import get_log_path, get_static_dir
from chess_review.util.version import __version__

_log_file = get_log_path()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(str(_log_file), encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)
logger.info("Chess Review %s, log file: %s", __version__, _log_file)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Only fast work happens before ``yield``, so ``/api/health`` answers
    right away and the window always opens. Migrations, the Stockfish
    download and engine start run afterwards in ``Startup`` (see
    ``startup.py``); until that is done every other ``/api/...`` request
    gets a 503 (``require_ready`` below)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("Database tables ensured")

    # Values saved on the Settings page, on top of the defaults (an
    # environment variable still wins). Read here, before the worker count
    # below is decided; ``create_all`` above made sure the table exists.
    try:
        async with async_session() as session:
            stored = await app_settings.load_stored(session)
        app_settings.apply_stored(stored, settings, locked=app_settings.env_locked())
    except Exception:
        logger.exception("Could not read saved settings; using the defaults")

    # Auto-detect worker count. Leave 2 cores free for the user (browser,
    # OS, IDE) so analysis doesn't freeze the machine, then run one worker
    # per remaining core with Threads=1. That maximises parallelism on
    # multi-game imports (each game pins one engine, so more workers = more
    # games in flight). Set on the Settings page or CHESS_REVIEW_SF_WORKERS;
    # a change on the Settings page replaces the running pool once no job
    # uses it (engine_control.py).
    cpu_count = app_settings.cpu_count()
    worker_count = app_settings.resolve_worker_count(settings.sf_workers, cpu_count)
    app.state.worker_count = worker_count
    logger.info(
        "Using %d Stockfish workers (cores: %d, threads/engine: %d)",
        worker_count, cpu_count, settings.sf_threads,
    )

    tm = TaskManager(max_concurrent=worker_count)
    await tm.start()
    app.state.task_manager = tm

    # Placeholder until startup has a working engine: never started, so
    # ``available`` is false. Startup replaces it on app.state.sf_pool.
    app.state.sf_pool = StockfishPool("", pool_size=worker_count)

    startup = Startup(app.state, worker_count)
    app.state.startup = startup
    # Worker changes and the speed measurement after startup.
    engine_control = EngineControl(app.state)
    app.state.engine_control = engine_control
    startup.start()

    yield

    # Cancel startup and pool maintenance first (they may be about to start
    # engines), then the queue, then the engines that are actually running.
    await engine_control.stop()
    await startup.stop()
    await tm.stop()
    await app.state.sf_pool.stop()
    await engine.dispose()


app = FastAPI(title="Chess Review", version=__version__, lifespan=lifespan)

# Paths that answer while startup is still running. The update check needs
# neither the database nor the engine, and keeping it open means a build whose
# startup fails (say, a broken migration) can still be replaced by a fixed one.
_ALWAYS_OPEN = frozenset({"/api/health", "/api/update-check"})
# Paths that answer once startup has ended, also when it ended in an error,
# but not halfway through it: the installer closes the app, and that should
# not happen in the middle of a migration.
_OPEN_AFTER_STARTUP = frozenset({"/api/update/install"})

_PHASE_LABELS = {
    PHASE_STARTING: "starting",
    PHASE_MIGRATING: "updating the database",
    PHASE_DOWNLOADING_ENGINE: "downloading Stockfish",
    PHASE_STARTING_ENGINE: "starting Stockfish",
}


@app.middleware("http")
async def require_ready(
    request: Request, call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Until startup is ``ready`` the database may be half-migrated and the
    engine not set up, so every API call except the health check gets a 503
    with a readable reason (the frontend shows a waiting screen meanwhile)."""
    path = request.url.path
    if path.startswith("/api/") and path not in _ALWAYS_OPEN:
        startup: Startup | None = getattr(request.app.state, "startup", None)
        phase = startup.state.phase if startup else PHASE_STARTING
        allowed = phase == PHASE_READY or (
            phase == PHASE_ERROR and path in _OPEN_AFTER_STARTUP
        )
        if not allowed:
            if phase == PHASE_ERROR and startup and startup.state.error:
                detail = startup.state.error
            elif startup and startup.state.engine_updating:
                label = "updating Stockfish"
                detail = f"Chess Review is still starting up ({label}). Try again in a moment."
            else:
                label = _PHASE_LABELS.get(phase, "starting")
                detail = f"Chess Review is still starting up ({label}). Try again in a moment."
            return JSONResponse(
                status_code=503,
                content={"detail": detail, "startup": phase},
                headers={"Retry-After": "1"},
            )
    return await call_next(request)


# CORS for dev mode (Vite on :5173). Added after require_ready so it wraps
# it: the 503s get CORS headers too.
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
app.include_router(settings_router, prefix="/api")
app.include_router(updates_router, prefix="/api")
app.include_router(export_router, prefix="/api")
app.include_router(practice_router, prefix="/api")
app.include_router(repertoire_router, prefix="/api")


@app.get("/api/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    # Check DB
    db_ok = False
    try:
        async with async_session() as session:
            await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        logger.exception("DB health check failed")

    # Check engine
    sf: StockfishPool = request.app.state.sf_pool
    engine_name = sf.engine_name if sf.available else "unavailable"

    # Check queue
    tm: TaskManager = request.app.state.task_manager
    queue_ok = tm._worker_task is not None and not tm._worker_task.done()

    st = request.app.state.startup.state
    ready = st.phase == PHASE_READY
    status = "ok" if (db_ok and sf.available and queue_ok and ready) else "degraded"
    return HealthResponse(
        status=status, version=__version__, db=db_ok, engine=engine_name, queue=queue_ok,
        startup=st.phase, startup_error=st.error,
        engine_state=st.engine_state, engine_error=st.engine_error,
        engine_updating=st.engine_updating, engine_notice=st.engine_notice,
    )


@app.post("/api/engine/retry", response_model=EngineRetryResponse)
async def retry_engine(request: Request) -> EngineRetryResponse:
    """Try again to download and start Stockfish without restarting the app,
    or, when an update to the expected Stockfish release failed earlier
    (``engine_notice``), to install it while the old engine keeps running.

    Does nothing (``started: false``) when the engine is running with
    nothing to update, or an attempt is still in progress. The attempt runs
    in the background; follow it through ``engine_state`` /
    ``engine_updating`` / ``engine_notice`` in ``/api/health``. When a
    missing engine starts, the games that still need analysis are queued.
    """
    startup: Startup = request.app.state.startup
    started = startup.retry_engine()
    st = startup.state
    return EngineRetryResponse(
        started=started, engine_state=st.engine_state, engine_error=st.engine_error,
        engine_updating=st.engine_updating, engine_notice=st.engine_notice,
    )


# Any /api/... path that no router above handled is a JSON 404, never the
# SPA's index.html (the frontend would choke on HTML where it expects JSON).
# Registered after every API route and before the SPA fallback.
_ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


@app.api_route("/api/{rest:path}", methods=_ALL_METHODS, include_in_schema=False)
async def api_not_found(rest: str) -> JSONResponse:
    return JSONResponse(
        status_code=404, content={"detail": f"Unknown API endpoint: /api/{rest}"},
    )


def resolve_static_file(static_dir: Path, full_path: str) -> Path:
    """The file under ``static_dir`` that ``full_path`` names, or
    ``index.html`` (the SPA fallback) when there is none.

    Never returns anything outside ``static_dir``: on Windows an absolute or
    drive-letter path would replace the base entirely, and ``..`` or
    backslashes could climb out of it, so the resolved path is checked.
    """
    root = static_dir.resolve()
    if full_path:
        try:
            candidate = (root / full_path).resolve()
        except (OSError, ValueError):  # e.g. an embedded NUL
            candidate = None
        if candidate is not None and candidate.is_relative_to(root) and candidate.is_file():
            return candidate
    return root / "index.html"


def mount_spa(target: FastAPI, static_dir: Path) -> None:
    """Serve the built React app: hashed assets under ``/assets``, any other
    existing file from the build folder, and ``index.html`` for every other
    non-API path (client-side routes)."""
    if (static_dir / "assets").is_dir():
        target.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

    @target.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> FileResponse:
        return FileResponse(
            resolve_static_file(static_dir, full_path), headers=spa_headers(),
        )


def spa_headers() -> dict[str, str]:
    """Headers for files served outside ``/assets``. ``no-cache`` makes the
    embedded browser check with the server before reusing its copy. Without
    it WebView2 kept showing the previous version's ``index.html`` (and the
    old bundle it names, also from its cache) for days after an update,
    because a file that was last modified months ago counts as fresh for a
    tenth of that time."""
    return {"Cache-Control": "no-cache"}


# Serve React SPA (static files)
static_dir = get_static_dir()
if static_dir.exists() and (static_dir / "index.html").exists():
    mount_spa(app, static_dir)
