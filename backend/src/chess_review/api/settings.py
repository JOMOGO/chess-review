"""Settings page endpoints: read and save the user settings, show the
version and the data paths, and open those paths in Explorer."""

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import app_settings
from chess_review.config import settings
from chess_review.db import get_session
from chess_review.db_backup import sqlite_file
from chess_review.schemas import (
    OpenPathRequest,
    OpenPathResponse,
    SettingItem,
    SettingsResponse,
    SettingsUpdate,
)
from chess_review.util.paths import get_app_data_dir, get_log_path
from chess_review.util.version import __version__

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings", tags=["settings"])


def _workers_running(request: Request) -> int:
    count = getattr(request.app.state, "worker_count", None)
    return int(count) if count else app_settings.resolve_worker_count(settings.sf_workers)


def _backup_dir() -> str | None:
    db = sqlite_file(settings.get_database_url())
    return str(db.resolve().parent) if db is not None else None


async def _response(request: Request, session: AsyncSession) -> SettingsResponse:
    locked = app_settings.env_locked()
    stored = await app_settings.load_stored(session)
    defaults = app_settings.defaults()
    cores = app_settings.cpu_count()
    items: dict[str, SettingItem] = {}
    for key, spec in app_settings.SPECS.items():
        if key in locked or key in app_settings.LIVE_KEYS:
            value = getattr(settings, key)  # what the app uses right now
        else:
            # Workers: the saved value (used after a restart), else the
            # value this session started with.
            value = stored.get(key, getattr(settings, key))
        items[key] = SettingItem(
            value=value,
            default=defaults[key],
            locked=key in locked,
            env_var=app_settings.env_var(key),
            minimum=spec.minimum,
            maximum=cores if key == "sf_workers" else spec.maximum,
        )
    return SettingsResponse(
        version=__version__,
        data_dir=str(get_app_data_dir()),
        log_file=str(get_log_path()),
        backup_dir=_backup_dir(),
        cpu_count=cores,
        workers_running=_workers_running(request),
        workers_auto=app_settings.auto_worker_count(cores),
        settings=items,
    )


@router.get("", response_model=SettingsResponse)
async def get_settings(
    request: Request, session: AsyncSession = Depends(get_session),
) -> SettingsResponse:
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
    apply at once (see ``app_settings``); the worker count after a restart.
    """
    changes: dict[str, Any] = body.model_dump(exclude_none=True)
    current = {key: getattr(settings, key) for key in app_settings.SPECS}
    try:
        clean = app_settings.validate(
            changes, current, locked=app_settings.env_locked(), cores=app_settings.cpu_count(),
        )
    except app_settings.SettingsError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if clean:
        await app_settings.save(session, clean)
        app_settings.apply_stored(
            clean, settings, locked=app_settings.env_locked(), keys=app_settings.LIVE_KEYS,
        )
        logger.info("Settings saved: %s", clean)
    return await _response(request, session)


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
