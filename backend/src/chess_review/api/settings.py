"""Settings page endpoints: read and save the user settings, the analysis
profiles with their time on this PC, the speed measurement of this PC, the
version and the data paths, and opening those paths in Explorer."""

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import analysis_profiles, app_settings
from chess_review import engine_control as control_mod
from chess_review import startup as startup_mod
from chess_review.config import settings
from chess_review.db import get_session
from chess_review.db_backup import sqlite_file
from chess_review.engine import pc_benchmark
from chess_review.engine.stockfish_pool import total_ram_mb
from chess_review.schemas import (
    BenchmarkOut,
    BenchmarkStartResponse,
    EstimateOut,
    OpenPathRequest,
    OpenPathResponse,
    ProfileOut,
    SettingItem,
    SettingsResponse,
    SettingsUpdate,
    WorkModelOut,
)
from chess_review.util.paths import get_app_data_dir, get_log_path
from chess_review.util.version import __version__

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings", tags=["settings"])

_BENCH_MESSAGES = {
    control_mod.BENCH_BUSY: control_mod.BUSY_MESSAGE,
    control_mod.BENCH_NO_ENGINE: control_mod.NO_ENGINE_MESSAGE,
}


def _running_pool(request: Request) -> Any | None:
    pool = getattr(request.app.state, "sf_pool", None)
    return pool if pool is not None and getattr(pool, "available", False) else None


def pool_setup(pool: Any) -> tuple[str, int, int]:
    """(engine name, engines running, Hash per engine) of a running pool:
    what a speed measurement is valid for."""
    return (
        str(getattr(pool, "engine_name", "unknown")),
        int(getattr(pool, "engine_count", getattr(pool, "pool_size", 1))),
        int(getattr(pool, "hash_mb", 0)),
    )


def _workers_running(request: Request) -> int:
    pool = _running_pool(request)
    if pool is not None:
        return int(pool.pool_size)
    count = getattr(request.app.state, "worker_count", None)
    return int(count) if count else app_settings.resolve_worker_count(settings.sf_workers)


def _backup_dir() -> str | None:
    db = sqlite_file(settings.get_database_url())
    return str(db.resolve().parent) if db is not None else None


def _estimate_out(est: analysis_profiles.Estimate) -> EstimateOut:
    return EstimateOut(
        seconds_per_game=round(est.seconds_per_game, 1),
        seconds_per_100=round(est.seconds_per_100),
        seconds_per_deep_position=round(est.seconds_per_deep_position, 2),
        deep_positions_per_game=round(est.deep_positions_per_game, 1),
    )


async def speed_of_this_pc(
    request: Request, session: AsyncSession,
) -> tuple[pc_benchmark.BenchmarkResult | None, bool]:
    """The stored measurement and whether it is out of date (measured with
    another engine, number of engines or Hash than the pool runs now)."""
    result = await pc_benchmark.load(session)
    pool = _running_pool(request)
    if result is None or pool is None:
        return result, False
    stale = not result.matches(*pool_setup(pool))
    return result, stale


async def _response(
    request: Request, session: AsyncSession, *, auto_benchmark: bool = True,
) -> SettingsResponse:
    state = request.app.state
    locked = app_settings.env_locked()
    defaults = app_settings.defaults()
    cores = app_settings.cpu_count()
    items: dict[str, SettingItem] = {}
    for key, spec in app_settings.SPECS.items():
        items[key] = SettingItem(
            value=getattr(settings, key),  # what the app uses right now
            default=defaults[key],
            locked=key in locked,
            env_var=app_settings.env_var(key),
            minimum=spec.minimum,
            maximum=cores if key == "sf_workers" else spec.maximum,
        )

    pool = _running_pool(request)
    control: control_mod.EngineControl | None = getattr(state, "engine_control", None)
    startup = getattr(state, "startup", None)
    st = getattr(startup, "state", None)
    workers = _workers_running(request)

    bench, stale = await speed_of_this_pc(request, session)
    status, message = "idle", None
    if control is not None:
        if control.benchmark_running:
            status = "running"
        elif auto_benchmark and pool is not None and (bench is None or stale):
            key = pool_setup(pool)
            outcome = control.auto_benchmark(key)
            if outcome in (control_mod.BENCH_STARTED, control_mod.BENCH_RUNNING):
                status = "running"
            elif outcome is not None:
                status = outcome
                message = _BENCH_MESSAGES.get(outcome)
        if status == "idle" and control.benchmark_error:
            message = control.benchmark_error
    if pool is None and status == "idle" and bench is None:
        status, message = control_mod.BENCH_NO_ENGINE, control_mod.NO_ENGINE_MESSAGE

    model = await analysis_profiles.load_work_model(session)
    estimates: dict[str, analysis_profiles.Estimate] = {}
    if bench is not None:
        for profile in analysis_profiles.PROFILES:
            estimates[profile.key] = analysis_profiles.estimate(
                profile.values(), model, bench.nps_all, workers,
            )
    recommended, reason = (
        analysis_profiles.recommend(estimates) if estimates else (None, None)
    )
    current = {k: getattr(settings, k) for k in analysis_profiles.PROFILE_KEYS}
    return SettingsResponse(
        version=__version__,
        data_dir=str(get_app_data_dir()),
        log_file=str(get_log_path()),
        backup_dir=_backup_dir(),
        cpu_count=cores,
        workers_running=workers,
        workers_auto=app_settings.auto_worker_count(cores),
        engines_running=int(pool.pool_size) if pool is not None else 0,
        workers_pending=control.pending_workers if control is not None else None,
        workers_error=control.resize_error if control is not None else None,
        ram_mb=total_ram_mb(),
        hash_mb=pool_setup(pool)[2] if pool is not None else startup_mod.hash_for(workers),
        hash_auto=settings.sf_hash_mb <= 0,
        hash_by_workers={n: startup_mod.hash_for(n) for n in range(1, cores + 1)},
        engine_name=pool_setup(pool)[0] if pool is not None else None,
        engine_state=getattr(st, "engine_state", "pending"),
        engine_error=getattr(st, "engine_error", None),
        engine_updating=bool(getattr(st, "engine_updating", False)),
        engine_notice=getattr(st, "engine_notice", None),
        benchmark=BenchmarkOut(
            engine=bench.engine, workers=bench.workers, hash_mb=bench.hash_mb,
            nps_all=bench.nps_all, nps_one=bench.nps_one,
            measured_at=bench.measured_at, seconds=bench.seconds, stale=stale,
        ) if bench is not None else None,
        benchmark_status=status,
        benchmark_message=message,
        profiles=[
            ProfileOut(
                key=p.key, label=p.label, inventory_depth=p.inventory_depth,
                deep_depth=p.deep_depth, deep_nodes=p.deep_nodes,
                deep_max_positions=p.deep_max_positions, summary=p.summary,
                estimate=_estimate_out(estimates[p.key]) if p.key in estimates else None,
            )
            for p in analysis_profiles.PROFILES
        ],
        profile=analysis_profiles.match_profile(current),
        recommended=recommended,
        recommended_reason=reason,
        work_model=WorkModelOut(
            positions_per_game=round(model.positions_per_game, 1),
            deep_positions_per_game=round(model.deep_positions(0), 1),
            positions_source=model.positions_source,
            deep_source=model.deep_source,
            games=model.games,
        ),
        settings=items,
    )


@router.get("", response_model=SettingsResponse)
async def get_settings(
    request: Request, session: AsyncSession = Depends(get_session),
) -> SettingsResponse:
    """The settings, the profiles with their time on this PC and what the
    app knows about this PC. Starts the speed measurement by itself when
    there is no up-to-date one and no job runs (``benchmark_status``)."""
    return await _response(request, session)


@router.put("", response_model=SettingsResponse)
async def update_settings(
    body: SettingsUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> SettingsResponse:
    """Save the given settings (only the fields sent). 422 with a readable
    ``detail`` for a value out of bounds, a deep depth below the inventory
    depth, or a field the environment has fixed. Depths and the cloud flag
    apply at once (see ``app_settings``). A new worker count replaces the
    running pool now when no job uses it, otherwise once the job has ended
    (``workers_pending``).
    """
    changes: dict[str, Any] = body.model_dump(exclude_none=True)
    current = {key: getattr(settings, key) for key in app_settings.SPECS}
    locked = app_settings.env_locked()
    try:
        clean = app_settings.validate(
            changes, current, locked=locked, cores=app_settings.cpu_count(),
        )
    except app_settings.SettingsError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if clean:
        await app_settings.save(session, clean)
        app_settings.apply_stored(clean, settings, locked=locked, keys=app_settings.LIVE_KEYS)
        logger.info("Settings saved: %s", clean)
        control = getattr(request.app.state, "engine_control", None)
        if "sf_workers" in clean and control is not None:
            outcome = await control.set_workers(
                app_settings.resolve_worker_count(settings.sf_workers),
            )
            logger.info("Worker change: %s", outcome)
    return await _response(request, session)


@router.get("/estimate", response_model=EstimateOut | None)
async def estimate_setting(
    request: Request,
    inventory_depth: int = Query(ge=app_settings.DEPTH_MIN, le=app_settings.DEPTH_MAX),
    deep_depth: int = Query(ge=app_settings.DEPTH_MIN, le=app_settings.DEPTH_MAX),
    deep_nodes: int = Query(ge=0, le=app_settings.DEEP_NODES_MAX),
    deep_max_positions: int = Query(ge=0, le=app_settings.DEEP_POSITIONS_MAX),
    session: AsyncSession = Depends(get_session),
) -> EstimateOut | None:
    """How long analysis with these four values takes on this PC (for
    values that match no profile); null until this PC has been measured."""
    bench, _ = await speed_of_this_pc(request, session)
    if bench is None:
        return None
    model = await analysis_profiles.load_work_model(session)
    values = {
        "inventory_depth": inventory_depth, "deep_depth": deep_depth,
        "deep_nodes": deep_nodes, "deep_max_positions": deep_max_positions,
    }
    return _estimate_out(analysis_profiles.estimate(
        values, model, bench.nps_all, _workers_running(request),
    ))


@router.post("/benchmark", response_model=BenchmarkStartResponse)
async def start_benchmark(request: Request) -> BenchmarkStartResponse:
    """Measure the speed of this PC again (in the background, a few
    seconds; follow ``benchmark_status`` in ``GET /api/settings``). Not while
    an import or analysis runs (``busy``): it would take the job's engines."""
    control: control_mod.EngineControl | None = getattr(
        request.app.state, "engine_control", None,
    )
    if control is None:
        return BenchmarkStartResponse(
            status=control_mod.BENCH_NO_ENGINE, message=control_mod.NO_ENGINE_MESSAGE,
        )
    outcome = control.start_benchmark()
    return BenchmarkStartResponse(status=outcome, message=_BENCH_MESSAGES.get(outcome))


def explorer_select_command(path: Path) -> str:
    """The command line that opens Explorer with ``path`` selected.

    Built as one string on purpose: as an argument list, Python puts the
    whole ``/select,<path>`` in quotes when the path has a space,
    and Explorer then ignores ``/select`` and opens a default folder. Only
    the path is quoted here. (Windows paths can't contain ``"``.)
    """
    return f'explorer /select,"{path}"'


def open_in_explorer(path: Path, *, select: bool) -> None:
    """Show ``path`` in Windows Explorer: a folder opened, a file selected
    in its folder. Replaced in tests (nothing may really open there)."""
    if sys.platform != "win32":
        raise OSError("Opening folders is only supported on Windows.")
    if select and path.is_file():
        subprocess.Popen(  # noqa: S603 — fixed program, path from the app itself
            explorer_select_command(path),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        os.startfile(path if path.is_dir() else path.parent)  # type: ignore[attr-defined]


@router.post("/open", response_model=OpenPathResponse)
async def open_path(body: OpenPathRequest) -> OpenPathResponse:
    """Open the data folder, or show the log file in its folder. Only these
    two fixed locations; the request only says which one."""
    if body.target == "data_dir":
        path, select = get_app_data_dir(), False
    else:
        path, select = get_log_path(), True
    try:
        open_in_explorer(path, select=select)
    except OSError as e:
        logger.warning("Could not open %s: %s", path, e)
        raise HTTPException(status_code=500, detail=f"Could not open {path}: {e}") from e
    return OpenPathResponse(opened=str(path))
