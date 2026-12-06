"""``CHESS_REVIEW_DATA_DIR``: one variable that moves all app data.

With it, every path the app keeps data under (database, log, engine,
WebView2 profile, backups, update downloads) lies in the given folder; the
Settings page shows and opens that folder. Without it, the data folder is
``%LOCALAPPDATA%\\ChessReview`` exactly as before. ``LOCALAPPDATA`` is only
ever changed with monkeypatch, inside this process.
"""

import os
import re
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from chess_review import startup
from chess_review.api import settings as settings_api
from chess_review.config import Settings
from chess_review.db_backup import backup_path, sqlite_file
from chess_review.engine import sf_download
from chess_review.util import paths

SRC = Path(paths.__file__).resolve().parents[1]


def _all_data_paths() -> dict[str, Path]:
    """Every location the app keeps data in, as the app itself builds it."""
    db = sqlite_file(Settings(database_url="").get_database_url())
    assert db is not None
    return {
        "data dir": paths.get_app_data_dir(),
        "database": db,
        "backup": backup_path(db, 1, 2, date(2026, 1, 1)),
        "log": paths.get_log_path(),
        "engine dir": paths.get_stockfish_dir(),
        "engine": paths.get_stockfish_path(),
        "engine download dir": sf_download._sf_dir(),
        "webview": paths.get_webview_dir(),
        "update": paths.get_update_dir(),
        "window": paths.get_window_state_path(),
    }


def test_every_path_lies_in_the_given_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "elsewhere"
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(target))
    monkeypatch.delenv("CHESS_REVIEW_DATABASE_URL", raising=False)
    # LOCALAPPDATA points somewhere else again: nothing may land there.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    for name, path in _all_data_paths().items():
        assert path.resolve().is_relative_to(target.resolve()), (name, path)
    assert paths.get_app_data_dir() == target.resolve()
    assert target.is_dir()
    assert not (tmp_path / "localappdata").exists()


def test_without_the_variable_nothing_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    monkeypatch.delenv("CHESS_REVIEW_DATABASE_URL", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    real = tmp_path / "ChessReview"
    found = _all_data_paths()
    assert found["data dir"] == real
    assert found["database"] == real / "chess_review.db"
    assert found["log"] == real / "chess_review.log"
    assert found["engine dir"] == real / "engine"
    assert found["webview"] == real / "webview"
    assert found["update"] == real / "update"
    assert paths.data_location_hint() == "%LOCALAPPDATA%\\ChessReview"


def test_an_empty_variable_counts_as_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(paths.DATA_DIR_ENV, "  ")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert paths.get_app_data_dir() == tmp_path / "ChessReview"


def test_a_relative_folder_is_made_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(paths.DATA_DIR_ENV, "rel")
    assert paths.get_app_data_dir() == (tmp_path / "rel").resolve()


def test_the_database_url_still_wins_for_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    url = "sqlite+aiosqlite:///" + (tmp_path / "other.db").as_posix()
    assert Settings(database_url=url).get_database_url() == url
    assert paths.get_log_path().parent == (tmp_path / "data").resolve()


def test_messages_name_the_folder_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path))
    assert paths.data_location_hint() == str(tmp_path.resolve())
    # The test session itself runs with the variable set (conftest.py).
    assert "%LOCALAPPDATA%" not in startup.LOG_HINT


def test_webview_profile_follows_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from chess_review import entry

    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path))
    monkeypatch.delenv("WEBVIEW2_USER_DATA_FOLDER", raising=False)
    entry._pin_webview2_user_data_dir()
    assert os.environ["WEBVIEW2_USER_DATA_FOLDER"] == str(tmp_path.resolve() / "webview")


def test_no_module_builds_an_app_data_path_itself() -> None:
    """Only ``util/paths.py`` reads LOCALAPPDATA or appends to the data
    folder; everything else asks it, so the variable moves everything."""
    offenders = []
    pattern = re.compile(r"LOCALAPPDATA\"|'LOCALAPPDATA'|get_app_data_dir\(\)\s*/")
    for f in SRC.rglob("*.py"):
        if f.name == "paths.py" and f.parent.name == "util":
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{f.relative_to(SRC)}:{n}: {line.strip()}")
    assert offenders == []


@pytest.fixture
async def http(app_db: None) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(settings_api.router, prefix="/api")
    app.state.worker_count = 1
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_settings_page_shows_and_opens_the_redirected_folder(
    http: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = (tmp_path / "data").resolve()
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(target))
    body = (await http.get("/api/settings")).json()
    assert body["data_dir"] == str(target)
    assert body["log_file"] == str(target / "chess_review.log")
    opened: list[tuple[Path, bool]] = []
    monkeypatch.setattr(settings_api, "open_in_explorer",
                        lambda path, *, select: opened.append((path, select)))
    for which in ("data_dir", "log_file"):
        assert (await http.post("/api/settings/open", json={"target": which})).status_code == 200
    assert opened == [(target, False), (target / "chess_review.log", True)]
