"""Honest API errors: JSON 404s for unknown players and API paths, bounded
query parameters, a static fallback that stays inside its folder, and a
username check against chess.com before a player is created. No network
(respx), no Stockfish."""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import main as main_mod
from chess_review.api import games as games_api
from chess_review.api import insights as insights_api
from chess_review.api import players as players_api
from chess_review.ingestion.chesscom import BASE_URL, ChessComClient
from chess_review.models import Player
from chess_review.startup import PHASE_READY

from conftest import make_game, make_player

USER = "testplayer"
UNKNOWN_ID = "00000000-0000-4000-8000-000000000000"


def _bare_app() -> FastAPI:
    app = FastAPI()
    app.include_router(players_api.router, prefix="/api")
    app.include_router(games_api.router, prefix="/api")
    app.include_router(insights_api.router, prefix="/api")
    return app


@pytest.fixture
async def http(app_db: None) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_bare_app()), base_url="http://test",
    ) as client:
        yield client


@pytest.fixture
async def player_id(session: AsyncSession) -> str:
    player = await make_player(session, USER)
    await make_game(session, player, ["e4", "e5"], analyzed=True)
    await session.commit()
    return str(player.id)


# --- unknown player ------------------------------------------------------------------------

_INSIGHTS = [
    "opening-tree", "phase-performance", "phase-performance/middlegame",
    "time-pressure", "accuracy-trend", "opening-stats", "rating-performance",
    "recommendations", "motifs", "motifs/fork", "endgames", "endgames/KRvK",
    "move-times", "game-endings", "rating-history", "punishment",
    "clock-comparison",
]


@pytest.mark.parametrize("path", _INSIGHTS)
async def test_insights_give_404_for_unknown_player(http: httpx.AsyncClient, path: str) -> None:
    resp = await http.get(f"/api/players/{UNKNOWN_ID}/insights/{path}")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Player not found"}


@pytest.mark.parametrize("path", _INSIGHTS)
async def test_insights_answer_for_known_player(
    http: httpx.AsyncClient, player_id: str, path: str,
) -> None:
    resp = await http.get(f"/api/players/{player_id}/insights/{path}")
    assert resp.status_code == 200, resp.text


async def test_game_list_gives_404_for_unknown_player(http: httpx.AsyncClient) -> None:
    resp = await http.get(f"/api/players/{UNKNOWN_ID}/games")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Player not found"


# --- parameter bounds ------------------------------------------------------------------------

@pytest.mark.parametrize("limit", ["0", "-1", "201", "abc"])
async def test_game_list_limit_is_bounded(
    http: httpx.AsyncClient, player_id: str, limit: str,
) -> None:
    resp = await http.get(f"/api/players/{player_id}/games", params={"limit": limit})
    assert resp.status_code == 422
    assert isinstance(resp.json()["detail"], list)


async def test_game_list_limit_inside_bounds(http: httpx.AsyncClient, player_id: str) -> None:
    for limit in ("1", "200"):
        resp = await http.get(f"/api/players/{player_id}/games", params={"limit": limit})
        assert resp.status_code == 200
        assert resp.json()["total"] == 1


@pytest.mark.parametrize("name", ["played_from", "played_to"])
async def test_game_list_unreadable_date_is_422(
    http: httpx.AsyncClient, player_id: str, name: str,
) -> None:
    resp = await http.get(f"/api/players/{player_id}/games", params={name: "yesterday"})
    assert resp.status_code == 422
    assert name in resp.json()["detail"]
    ok = await http.get(f"/api/players/{player_id}/games", params={name: "2026-01-01T00:00:00Z"})
    assert ok.status_code == 200


@pytest.mark.parametrize(("path", "params"), [
    ("phase-performance/middlegame", {"limit": "0"}),
    ("phase-performance/middlegame", {"limit": "101"}),
    ("motifs/fork", {"limit": "-5"}),
    ("endgames/KRvK", {"limit": "1000"}),
    ("opening-tree", {"min_visits": "0"}),
    ("opening-tree", {"max_ply": "0"}),
    ("opening-tree", {"max_ply": "61"}),
    ("opening-tree", {"color": "green"}),
    ("opening-stats", {"min_games": "0"}),
    ("opening-stats", {"color": "both"}),
    ("endgames", {"min_reached": "-1"}),
    ("recommendations", {"range": "decade"}),
    ("accuracy-trend", {"range": "ALL"}),
    ("phase-performance", {"since": "last tuesday"}),
    ("move-times", {"time_class": "daily"}),
    ("game-endings", {"range": "decade"}),
    ("rating-history", {"time_class": "correspondence"}),
    ("punishment", {"range": "ALL"}),
])
async def test_insights_reject_out_of_bounds_parameters(
    http: httpx.AsyncClient, player_id: str, path: str, params: dict[str, str],
) -> None:
    resp = await http.get(f"/api/players/{player_id}/insights/{path}", params=params)
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize("range_", ["day", "week", "month", "year", "all"])
async def test_insights_accept_every_range_token(
    http: httpx.AsyncClient, player_id: str, range_: str,
) -> None:
    resp = await http.get(
        f"/api/players/{player_id}/insights/accuracy-trend", params={"range": range_},
    )
    assert resp.status_code == 200


async def test_timestamp_without_offset_is_read_as_utc(
    http: httpx.AsyncClient, player_id: str,
) -> None:
    # The seeded game is from 2026-01-01 12:00 UTC.
    base = f"/api/players/{player_id}/games"
    before = await http.get(base, params={"played_from": "2026-01-01T11:00:00"})
    after = await http.get(base, params={"played_from": "2026-01-01T13:00:00"})
    assert before.status_code == after.status_code == 200
    assert (before.json()["total"], after.json()["total"]) == (1, 0)


# --- unknown API paths and the SPA fallback ----------------------------------------------------

@pytest.fixture
def ready_main_app() -> Iterator[FastAPI]:
    """The real app, past the startup gate (no lifespan: no Stockfish)."""
    app = main_mod.app
    missing = object()
    previous = getattr(app.state, "startup", missing)
    app.state.startup = SimpleNamespace(state=SimpleNamespace(phase=PHASE_READY, error=None))
    try:
        yield app
    finally:
        if previous is missing:
            del app.state.startup
        else:
            app.state.startup = previous


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
async def test_unknown_api_path_is_a_json_404(ready_main_app: FastAPI, method: str) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ready_main_app), base_url="http://test",
    ) as client:
        resp = await client.request(method, "/api/does-not-exist/at/all")
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json()["detail"] == "Unknown API endpoint: /api/does-not-exist/at/all"


async def test_known_api_routes_still_win_over_the_catch_all(
    ready_main_app: FastAPI, app_db: None,
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ready_main_app), base_url="http://test",
    ) as client:
        resp = await client.get(f"/api/players/{UNKNOWN_ID}")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Player not found"


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    root = tmp_path / "static"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<html>spa</html>", encoding="utf-8")
    (root / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (root / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    return root


def test_static_file_inside_the_folder_is_served(static_dir: Path) -> None:
    resolve = main_mod.resolve_static_file
    root = static_dir.resolve()
    assert resolve(static_dir, "favicon.svg") == root / "favicon.svg"
    assert resolve(static_dir, "assets/app.js") == root / "assets" / "app.js"
    assert resolve(static_dir, "assets/../favicon.svg") == root / "favicon.svg"


@pytest.mark.parametrize("full_path", [
    "", "players/abc", "games/123", "assets", "missing.png",
])
def test_other_paths_fall_back_to_index(static_dir: Path, full_path: str) -> None:
    assert main_mod.resolve_static_file(static_dir, full_path) == static_dir.resolve() / "index.html"


def test_paths_outside_the_folder_fall_back_to_index(static_dir: Path) -> None:
    secret = static_dir.parent / "secret.txt"
    index = static_dir.resolve() / "index.html"
    for attempt in (
        "../secret.txt",
        "..\\secret.txt",
        "assets/../../secret.txt",
        str(secret),                      # absolute (drive letter on Windows)
        secret.as_posix(),
        "a\x00b",
    ):
        assert main_mod.resolve_static_file(static_dir, attempt) == index, attempt


async def test_spa_route_serves_files_and_falls_back(static_dir: Path) -> None:
    app = FastAPI()
    main_mod.mount_spa(app, static_dir)
    secret = (static_dir.parent / "secret.txt").resolve().as_posix()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        assert (await client.get("/assets/app.js")).text == "console.log(1)"
        assert (await client.get("/favicon.svg")).text == "<svg/>"
        page = await client.get("/players/abc/games")
        assert page.status_code == 200 and page.text == "<html>spa</html>"
        sneaky = await client.get("/" + secret.lstrip("/"))
        assert sneaky.text == "<html>spa</html>"


# --- creating a player: shape and chess.com check ------------------------------------------

ARCHIVES_URL = f"{BASE_URL}/player/{USER}/games/archives"


@pytest.fixture(autouse=True)
def no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ChessComClient, "retry_delays", (0.0, 0.0, 0.0))
    monkeypatch.setattr(ChessComClient, "check_retry_delays", (0.0,))


@pytest.fixture
def chesscom() -> Iterator[respx.MockRouter]:
    # Any request without a matching route fails the test (no real network).
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        yield router


async def _player_count(session: AsyncSession) -> int:
    return (await session.execute(select(func.count()).select_from(Player))).scalar_one()


async def _create(http: httpx.AsyncClient, **body: Any) -> httpx.Response:
    return await http.post("/api/players", json=body)


async def test_known_chesscom_user_is_created(
    http: httpx.AsyncClient, session: AsyncSession, chesscom: respx.MockRouter,
) -> None:
    route = chesscom.get(ARCHIVES_URL).mock(return_value=httpx.Response(200, json={"archives": []}))
    resp = await _create(http, username=f"  {USER}  ")
    assert resp.status_code == 200, resp.text
    assert resp.json()["username"] == USER and resp.json()["provider"] == "chesscom"
    assert route.call_count == 1
    assert await _player_count(session) == 1


@pytest.mark.parametrize("status", [404, 410])
async def test_unknown_chesscom_user_is_refused_and_leaves_nothing(
    http: httpx.AsyncClient, session: AsyncSession, chesscom: respx.MockRouter, status: int,
) -> None:
    chesscom.get(ARCHIVES_URL).mock(return_value=httpx.Response(status))
    resp = await _create(http, username=USER)
    assert resp.status_code == 422
    assert resp.json()["detail"] == (
        f"chess.com user '{USER}' was not found. Check the spelling of the username."
    )
    assert await _player_count(session) == 0
    # Even when the user asked to continue: chess.com did answer "no such user".
    resp = await _create(http, username=USER, allow_unverified=True)
    assert resp.status_code == 422
    assert await _player_count(session) == 0


async def test_unreachable_chesscom_asks_before_creating(
    http: httpx.AsyncClient, session: AsyncSession, chesscom: respx.MockRouter,
) -> None:
    route = chesscom.get(ARCHIVES_URL).mock(side_effect=httpx.ConnectError("offline"))
    resp = await _create(http, username=USER)
    assert resp.status_code == 502
    assert "Could not reach chess.com" in resp.json()["detail"]
    assert route.call_count == 2          # one quick retry, not the import's four attempts
    assert await _player_count(session) == 0

    resp = await _create(http, username=USER, allow_unverified=True)
    assert resp.status_code == 200
    assert await _player_count(session) == 1


async def test_chesscom_server_errors_count_as_unreachable(
    http: httpx.AsyncClient, session: AsyncSession, chesscom: respx.MockRouter,
) -> None:
    chesscom.get(ARCHIVES_URL).mock(return_value=httpx.Response(503))
    resp = await _create(http, username=USER)
    assert resp.status_code == 502
    assert "HTTP 503" in resp.json()["detail"]
    assert await _player_count(session) == 0


async def test_existing_player_is_returned_without_asking_chesscom(
    http: httpx.AsyncClient, session: AsyncSession, chesscom: respx.MockRouter,
) -> None:
    player = await make_player(session, USER)
    await session.commit()
    resp = await _create(http, username=USER.upper())
    assert resp.status_code == 200
    assert resp.json()["id"] == str(player.id)
    assert chesscom.calls.call_count == 0


@pytest.mark.parametrize("username", ["", "   ", "two words", "a/b", "../x", "naïve", "x" * 51])
async def test_malformed_username_is_refused_without_a_request(
    http: httpx.AsyncClient, session: AsyncSession, chesscom: respx.MockRouter, username: str,
) -> None:
    resp = await _create(http, username=username)
    assert resp.status_code == 422
    (error,) = resp.json()["detail"]
    assert error["loc"] == ["body", "username"]
    assert chesscom.calls.call_count == 0
    assert await _player_count(session) == 0


async def test_only_known_sources_are_a_provider(
    http: httpx.AsyncClient, session: AsyncSession, chesscom: respx.MockRouter,
) -> None:
    resp = await _create(http, provider="chess24", username=USER)
    assert resp.status_code == 422
    assert resp.json()["detail"][0]["loc"] == ["body", "provider"]
    assert chesscom.calls.call_count == 0


def test_start_page_is_not_cached_by_the_embedded_browser(static_dir: Path) -> None:
    """After an update the window must not show the previous version's
    start page from the browser cache."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    spa = FastAPI()
    main_mod.mount_spa(spa, static_dir)
    client = TestClient(spa)
    for path in ("/", "/players/abc", "/favicon.svg"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.headers["cache-control"] == "no-cache", path


def test_window_address_changes_with_the_version(monkeypatch: pytest.MonkeyPatch) -> None:
    from chess_review import entry
    from chess_review.util import version

    monkeypatch.setattr(version, "get_version", lambda: "9.9.9")
    assert entry.window_url("http://127.0.0.1:18765") == "http://127.0.0.1:18765/?v=9.9.9"
