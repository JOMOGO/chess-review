"""Settings page backend: validation, the order defaults < saved < environment,
the endpoints, opening the two fixed paths (never for real), migration 6 and
the version source. No Stockfish, no network."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from chess_review import app_settings, migrations
from chess_review.util import version
from chess_review.api import settings as settings_api
from chess_review.config import Settings, settings
from chess_review.db import Base, async_session
from chess_review.models import AppSetting
from chess_review.util.paths import get_app_data_dir, get_log_path

CURRENT = {"inventory_depth": 14, "deep_depth": 25, "sf_workers": 0, "lichess_cloud_enabled": True}


# --- validation ----------------------------------------------------------------------------------

def test_valid_changes_pass() -> None:
    clean = app_settings.validate(
        {"inventory_depth": 16, "deep_depth": 22, "sf_workers": 4, "lichess_cloud_enabled": False},
        CURRENT, locked=(), cores=8,
    )
    assert clean == {"inventory_depth": 16, "deep_depth": 22, "sf_workers": 4,
                     "lichess_cloud_enabled": False}
    assert app_settings.validate({"sf_workers": 0}, CURRENT, locked=(), cores=8) == {"sf_workers": 0}


@pytest.mark.parametrize("changes, message", [
    ({"inventory_depth": 7}, "between 8 and 30"),
    ({"deep_depth": 31}, "between 8 and 30"),
    ({"sf_workers": 9}, "between 1 and 8"),
    ({"sf_workers": -1}, "between 1 and 8"),
    ({"inventory_depth": True}, "whole number"),
    ({"lichess_cloud_enabled": 1}, "true or false"),
    ({"stockfish_path": "x"}, "Unknown setting"),
    ({"deep_depth": 12}, "can't be lower than the inventory depth"),
    ({"inventory_depth": 26}, "can't be lower than the inventory depth"),
    ({"deep_nodes": 50_000}, "node limit must be between"),
    ({"deep_nodes": -1}, "node limit must be between"),
    ({"deep_max_positions": 501}, "between 0 and 500"),
    ({"deep_max_positions": -1}, "between 0 and 500"),
])
def test_invalid_changes_are_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(app_settings.SettingsError, match=message):
        app_settings.validate(changes, CURRENT, locked=(), cores=8)


def test_deep_pass_limits_pass() -> None:
    clean = app_settings.validate(
        {"deep_nodes": 0, "deep_max_positions": 0}, CURRENT, locked=(), cores=8,
    )
    assert clean == {"deep_nodes": 0, "deep_max_positions": 0}
    clean = app_settings.validate(
        {"deep_nodes": 2_000_000, "deep_max_positions": 40}, CURRENT, locked=(), cores=8,
    )
    assert clean == {"deep_nodes": 2_000_000, "deep_max_positions": 40}
    assert {"deep_nodes", "deep_max_positions"} <= app_settings.LIVE_KEYS


def test_deep_depth_is_checked_against_a_locked_inventory_depth() -> None:
    current = {**CURRENT, "inventory_depth": 20}  # fixed by the environment
    with pytest.raises(app_settings.SettingsError, match="can't be lower"):
        app_settings.validate({"deep_depth": 18}, current, locked={"inventory_depth"}, cores=8)


def test_locked_setting_is_refused() -> None:
    with pytest.raises(app_settings.SettingsError, match="CHESS_REVIEW_DEEP_DEPTH"):
        app_settings.validate({"deep_depth": 22}, CURRENT, locked={"deep_depth"}, cores=8)


def test_apply_skips_locked_and_conflicting_values() -> None:
    target = Settings()
    target.inventory_depth, target.deep_depth = 14, 25
    cloud_before = target.lichess_cloud_enabled
    applied = app_settings.apply_stored(
        {"deep_depth": 22, "lichess_cloud_enabled": not cloud_before}, target,
        locked={"lichess_cloud_enabled"},
    )
    assert applied == {"deep_depth": 22}
    assert target.deep_depth == 22 and target.lichess_cloud_enabled is cloud_before
    # A saved pair that contradicts itself is not applied at all.
    applied = app_settings.apply_stored({"inventory_depth": 20, "deep_depth": 16}, target, locked=())
    assert applied == {} and (target.inventory_depth, target.deep_depth) == (14, 22)


def test_env_wins_over_saved_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHESS_REVIEW_DEEP_DEPTH", "20")
    target = Settings()
    locked = frozenset(target.model_fields_set)
    assert "deep_depth" in locked
    app_settings.apply_stored({"deep_depth": 28}, target, locked=locked)
    assert target.deep_depth == 20


def test_worker_count() -> None:
    assert app_settings.auto_worker_count(8) == 6
    assert app_settings.auto_worker_count(2) == 1
    assert app_settings.resolve_worker_count(0, 8) == 6
    assert app_settings.resolve_worker_count(3, 8) == 3


# --- endpoints -----------------------------------------------------------------------------------

@pytest.fixture
def restore_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Endpoints change the shared settings object; put it back afterwards."""
    for key in app_settings.SPECS:
        monkeypatch.setattr(settings, key, getattr(settings, key))


@pytest.fixture
async def http(app_db: None, restore_settings: None) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(settings_api.router, prefix="/api")
    app.state.worker_count = 3
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _stored() -> dict[str, Any]:
    async with async_session() as s:
        return await app_settings.load_stored(s)


async def test_get_settings(http: httpx.AsyncClient) -> None:
    body = (await http.get("/api/settings")).json()
    assert body["version"] == version.__version__
    assert body["data_dir"] == str(get_app_data_dir())
    assert body["log_file"] == str(get_log_path())
    assert body["workers_running"] == 3
    # No engine pool in this bare app: nothing runs, whatever the count.
    assert body["engines_running"] == 0
    assert body["cpu_count"] >= 1 and body["workers_auto"] >= 1
    items = body["settings"]
    assert set(items) == set(app_settings.SPECS)
    assert items["deep_depth"]["default"] == 22 and items["inventory_depth"]["minimum"] == 8
    assert items["sf_workers"]["maximum"] == body["cpu_count"]
    # conftest sets CHESS_REVIEW_LICHESS_CLOUD_ENABLED, so it is fixed here.
    assert items["lichess_cloud_enabled"]["locked"] is True
    assert items["lichess_cloud_enabled"]["env_var"] == "CHESS_REVIEW_LICHESS_CLOUD_ENABLED"
    assert items["deep_depth"]["locked"] is False


async def test_saving_depth_applies_at_once_and_is_stored(http: httpx.AsyncClient) -> None:
    resp = await http.put("/api/settings", json={"inventory_depth": 16, "deep_depth": 22})
    assert resp.status_code == 200
    assert resp.json()["settings"]["inventory_depth"]["value"] == 16
    assert (settings.inventory_depth, settings.deep_depth) == (16, 22)
    assert await _stored() == {"inventory_depth": 16, "deep_depth": 22}
    # Saving again overwrites, no duplicate rows.
    await http.put("/api/settings", json={"deep_depth": 24})
    assert await _stored() == {"inventory_depth": 16, "deep_depth": 24}


async def test_workers_are_stored_and_applied_to_the_settings(http: httpx.AsyncClient) -> None:
    """The saved worker count is the live setting; without an engine pool
    (this bare app) nothing else changes yet. Replacing a running pool is
    tested in test_pc_speed.py."""
    resp = await http.put("/api/settings", json={"sf_workers": 1})
    assert resp.status_code == 200
    body = resp.json()
    assert body["settings"]["sf_workers"]["value"] == 1
    assert body["workers_running"] == 3
    assert settings.sf_workers == 1
    assert await _stored() == {"sf_workers": 1}


@pytest.mark.parametrize("payload, status, fragment", [
    ({"deep_depth": 10}, 422, "can't be lower"),
    ({"inventory_depth": 40}, 422, "between 8 and 30"),
    ({"lichess_cloud_enabled": False}, 422, "set by the environment"),
    ({"inventory_depth": "16"}, 422, None),
    ({"stockfish_path": "C:\\evil.exe"}, 422, None),
])
async def test_invalid_saves_are_refused(
    http: httpx.AsyncClient, payload: dict[str, Any], status: int, fragment: str | None,
) -> None:
    resp = await http.put("/api/settings", json=payload)
    assert resp.status_code == status
    if fragment:
        assert fragment in resp.json()["detail"]
    assert await _stored() == {}


async def test_cloud_can_be_saved_when_not_locked(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_settings, "env_locked", lambda: frozenset())
    resp = await http.put("/api/settings", json={"lichess_cloud_enabled": True})
    assert resp.status_code == 200
    assert resp.json()["settings"]["lichess_cloud_enabled"]["locked"] is False
    assert settings.lichess_cloud_enabled is True
    assert await _stored() == {"lichess_cloud_enabled": True}


async def test_unreadable_saved_row_is_ignored(app_db: None) -> None:
    async with async_session() as s:
        s.add(AppSetting(key="deep_depth", value="not json"))
        s.add(AppSetting(key="inventory_depth", value=json.dumps("sixteen")))
        s.add(AppSetting(key="something_else", value="1"))
        await s.commit()
        assert await app_settings.load_stored(s) == {}


async def test_open_paths_only_opens_the_two_fixed_locations(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[tuple[Path, bool]] = []
    monkeypatch.setattr(settings_api, "open_in_explorer",
                        lambda path, *, select: opened.append((path, select)))
    resp = await http.post("/api/settings/open", json={"target": "data_dir"})
    assert resp.status_code == 200 and resp.json()["opened"] == str(get_app_data_dir())
    # A path in the request is ignored; only the target name counts.
    resp = await http.post("/api/settings/open",
                           json={"target": "log_file", "path": "C:\\Windows\\System32"})
    assert resp.status_code == 200
    assert opened == [(get_app_data_dir(), False), (get_log_path(), True)]
    for bad in ({"target": "C:\\Windows"}, {"target": "../.."}, {}):
        assert (await http.post("/api/settings/open", json=bad)).status_code == 422
    assert len(opened) == 2


def test_explorer_select_command_quotes_only_the_path() -> None:
    path = Path("C:/Users/A B/AppData/Local/ChessReview/chess_review.log")
    assert settings_api.explorer_select_command(path) == f'explorer /select,"{path}"'


async def test_out_of_bounds_saved_values_are_ignored_on_load(app_db: None) -> None:
    async with async_session() as s:
        await app_settings.save(s, {"sf_workers": 64, "deep_depth": 99, "inventory_depth": 16})
        # A data folder from a PC with more cores: 64 workers don't fit here.
        assert await app_settings.load_stored(s, cores=8) == {"inventory_depth": 16}
        assert (await app_settings.load_stored(s, cores=64))["sf_workers"] == 64


async def test_open_failure_is_reported(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(path: Path, *, select: bool) -> None:
        raise OSError("no explorer")

    monkeypatch.setattr(settings_api, "open_in_explorer", broken)
    resp = await http.post("/api/settings/open", json={"target": "data_dir"})
    assert resp.status_code == 500 and "no explorer" in resp.json()["detail"]


# --- the lifespan reads saved values -------------------------------------------------------------

async def test_lifespan_applies_saved_settings(
    app_db: None, restore_settings: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from chess_review import main as main_mod
    from chess_review import startup as startup_mod

    async with async_session() as s:
        await app_settings.save(s, {"deep_depth": 21, "sf_workers": 1,
                                    "lichess_cloud_enabled": True})

    started = asyncio.Event()

    async def idle_startup(self: Any) -> None:
        started.set()

    monkeypatch.setattr(startup_mod.Startup, "_run", idle_startup)
    app = main_mod.app
    async with main_mod.lifespan(app):
        await asyncio.wait_for(started.wait(), 5)
        assert settings.deep_depth == 21
        assert app.state.worker_count == 1
        # Fixed by the environment in the tests: the saved value loses.
        assert settings.lichess_cloud_enabled is False


# --- migration 6 ---------------------------------------------------------------------------------

async def test_step6_creates_the_table_like_create_all(tmp_path: Path) -> None:
    old = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "old.db").as_posix())
    new = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "new.db").as_posix())
    try:
        async with old.begin() as conn:
            assert await migrations._step6_add_app_settings_table(conn) == "table created"
            assert await migrations._step6_add_app_settings_table(conn) == "table already present"
            old_cols = (await conn.execute(text("PRAGMA table_info(app_settings)"))).all()
        async with new.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            assert await migrations._step6_add_app_settings_table(conn) == "table already present"
            new_cols = (await conn.execute(text("PRAGMA table_info(app_settings)"))).all()
        assert old_cols == new_cols
    finally:
        await old.dispose()
        await new.dispose()


# --- version -------------------------------------------------------------------------------------

def test_version_comes_from_pyproject_in_a_checkout(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "chess-review"\nversion = "9.8.7"\n', encoding="utf-8")
    assert version.read_version(frozen=False, pyproject=pyproject) == "9.8.7"


def test_version_falls_back_to_metadata_then_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing.toml"
    monkeypatch.setattr(version, "metadata_version", lambda dist=version.DIST_NAME: "1.2.3")
    assert version.read_version(frozen=False, pyproject=missing) == "1.2.3"
    # Frozen: the file is never read, only the bundled metadata.
    good = tmp_path / "pyproject.toml"
    good.write_text('[project]\nversion = "9.9.9"\n', encoding="utf-8")
    assert version.read_version(frozen=True, pyproject=good) == "1.2.3"
    monkeypatch.setattr(version, "metadata_version", lambda dist=version.DIST_NAME: None)
    assert version.read_version(frozen=True, pyproject=good) == version.UNKNOWN_VERSION


def test_one_version_everywhere() -> None:
    from chess_review import main as main_mod

    assert main_mod.app.version == version.__version__
    assert settings.chesscom_user_agent == f"chess-review/{version.__version__}"
    assert version.__version__ == version.pyproject_version()
