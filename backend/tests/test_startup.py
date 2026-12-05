"""Background startup: health answers at once, the API waits for ``ready``,
engine download failures are reported and can be retried.

No network, no real Stockfish: the download and the pool are replaced by
fakes. The migrations run for real (in their own thread) unless a test
replaces them.
"""

import asyncio
import threading
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import main as main_mod
from chess_review import startup as startup_mod
from chess_review.api import players as players_api
from chess_review.engine import sf_download
from chess_review.engine.stockfish_pool import StockfishPool
from chess_review.taskqueue.manager import JobState

from conftest import make_game, make_player

app = main_mod.app


class FakePool:
    """Stands in for ``StockfishPool``: starts instantly, no processes."""

    instances: list["FakePool"] = []

    def __init__(
        self, path: str, pool_size: int = 2, hash_mb: int = 256, **interactive: int,
    ) -> None:
        self.path = path
        self.pool_size = pool_size
        # interactive_threads / interactive_hash_mb / interactive_busy_threads
        self.interactive = interactive
        self._started = False
        self.stopped = False
        FakePool.instances.append(self)

    @property
    def available(self) -> bool:
        return self._started

    @property
    def engine_name(self) -> str:
        return "Fake Stockfish"

    async def start(self) -> None:
        self._started = True

    async def stop(self) -> None:
        self._started = False
        self.stopped = True


@pytest.fixture(autouse=True)
def fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    FakePool.instances = []
    monkeypatch.setattr(startup_mod, "StockfishPool", FakePool)
    monkeypatch.setattr(startup_mod.settings, "stockfish_path", "")

    async def found(on_download: Any = None) -> Path:
        return Path("stockfish.exe")

    monkeypatch.setattr(sf_download, "ensure_stockfish", found)


async def _health(client: httpx.AsyncClient) -> dict[str, Any]:
    resp = await asyncio.wait_for(client.get("/api/health"), timeout=2)
    assert resp.status_code == 200
    return resp.json()  # type: ignore[no-any-return]


def _startup() -> startup_mod.Startup:
    return app.state.startup  # type: ignore[no-any-return]


async def test_health_answers_during_slow_migration_and_api_waits(
    monkeypatch: pytest.MonkeyPatch, app_db: None,
) -> None:
    release = threading.Event()
    entered = threading.Event()

    async def slow_migrations(engine: Any) -> int:
        # Blocks its thread (like a long CPU-bound step) until released.
        entered.set()
        assert release.wait(timeout=10)
        return 3

    monkeypatch.setattr(startup_mod, "run_migrations", slow_migrations)

    async with main_mod.lifespan(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            assert await asyncio.to_thread(entered.wait, 5)
            health = await _health(client)
            assert health["startup"] == "migrating"
            assert health["status"] == "degraded"
            assert {"db", "engine", "queue"} <= health.keys()  # old fields stay

            # Data and import endpoints wait for the migration.
            pid = uuid.uuid4()
            for method, path in (
                ("GET", f"/api/players/{pid}"),
                ("POST", f"/api/players/{pid}/import"),
                ("GET", f"/api/players/{pid}/games"),
                ("POST", "/api/engine/retry"),
            ):
                resp = await client.request(method, path)
                assert resp.status_code == 503, path
                assert "updating the database" in resp.json()["detail"]

            release.set()
            await asyncio.wait_for(_startup().wait(), timeout=5)

            health = await _health(client)
            assert health["startup"] == "ready" and health["startup_error"] is None
            assert health["engine_state"] == "ready" and health["engine"] == "Fake Stockfish"
            assert health["status"] == "ok"
            assert app.state.sf_pool is FakePool.instances[-1]
            # Past the gate: a normal 404 for an unknown player.
            assert (await client.get(f"/api/players/{pid}")).status_code == 404


async def test_migration_failure_reports_error(
    monkeypatch: pytest.MonkeyPatch, app_db: None,
) -> None:
    async def broken(engine: Any) -> int:
        raise RuntimeError("disk I/O error")

    download_called = False

    async def download(on_download: Any = None) -> Path:
        nonlocal download_called
        download_called = True
        return Path("stockfish.exe")

    monkeypatch.setattr(startup_mod, "run_migrations", broken)
    monkeypatch.setattr(sf_download, "ensure_stockfish", download)

    async with main_mod.lifespan(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            await asyncio.wait_for(_startup().wait(), timeout=5)
            health = await _health(client)
            assert health["startup"] == "error"
            assert "disk I/O error" in health["startup_error"]
            resp = await client.get(f"/api/players/{uuid.uuid4()}")
            assert resp.status_code == 503
            assert "could not be updated" in resp.json()["detail"]
    assert not download_called


async def _set_version(version: int) -> None:
    from sqlalchemy import text

    from chess_review.db import engine as app_engine

    async with app_engine.begin() as conn:
        await conn.execute(text(f"PRAGMA user_version = {int(version)}"))


async def _version() -> int:
    from chess_review.db import engine as app_engine
    from chess_review.migrations import get_user_version

    async with app_engine.connect() as conn:
        return await get_user_version(conn)


def _db_file() -> Path:
    from chess_review.db_backup import sqlite_file

    db = sqlite_file(startup_mod.settings.get_database_url())
    assert db is not None
    return db


async def test_startup_backs_up_the_database_before_migrating(
    session: AsyncSession,
) -> None:
    from chess_review.db_backup import list_backups
    from chess_review.migrations import LATEST_VERSION

    await make_player(session)
    await session.commit()
    await _set_version(LATEST_VERSION - 1)
    db = _db_file()
    for old in list_backups(db):
        old.unlink()

    async with main_mod.lifespan(app):
        await asyncio.wait_for(_startup().wait(), timeout=10)
        assert _startup().state.phase == startup_mod.PHASE_READY
    try:
        copies = list_backups(db)
        assert len(copies) == 1
        assert f"-v{LATEST_VERSION - 1}-to-v{LATEST_VERSION}-" in copies[0].name
        assert await _version() == LATEST_VERSION
    finally:
        for copy in list_backups(db):
            copy.unlink()


async def test_failed_backup_stops_the_migrations_with_a_readable_error(
    monkeypatch: pytest.MonkeyPatch, session: AsyncSession,
) -> None:
    from chess_review import db_backup

    await make_player(session)
    await session.commit()
    await _set_version(0)
    migrated = False

    async def migrations_ran(engine: Any) -> int:
        nonlocal migrated
        migrated = True
        return 0

    def full_disk(src: object, dst: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(startup_mod, "run_migrations", migrations_ran)
    monkeypatch.setattr(db_backup.os, "replace", full_disk)

    async with main_mod.lifespan(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            await asyncio.wait_for(_startup().wait(), timeout=10)
            health = await _health(client)
            assert health["startup"] == "error"
            assert "No backup copy of the database" in health["startup_error"]
            assert "Free some disk space" in health["startup_error"]
    assert not migrated
    assert await _version() == 0
    assert db_backup.list_backups(_db_file()) == []


async def test_failed_download_is_reported_and_retry_recovers(
    monkeypatch: pytest.MonkeyPatch, session: AsyncSession,
) -> None:
    # A player with a game that still needs analysis: recovery must be
    # planned once the engine works, with the new pool.
    waiting = await make_player(session, "waiting")
    await make_game(session, waiting, ["e4", "e5"], analyzed=False)
    other = await make_player(session, "other")
    await session.commit()

    attempts = 0
    allow_success = asyncio.Event()

    async def flaky_download(on_download: Any = None) -> Path:
        nonlocal attempts
        attempts += 1
        if on_download is not None:
            on_download()
        if attempts == 1:
            raise sf_download.StockfishDownloadError(
                "Could not download Stockfish: GitHub could not be reached."
            )
        await allow_success.wait()
        return Path("stockfish.exe")

    recovered: list[dict[str, Any]] = []

    async def fake_reanalyze(player_id: str, *, sf_pool: object, progress: JobState,
                             job_id: str | None = None) -> None:
        recovered.append({"player_id": player_id, "sf_pool": sf_pool, "job_id": job_id})

    imports: list[dict[str, Any]] = []

    async def fake_import(player_id: str, *, job_id: str, sf_pool: object,
                          progress: JobState, full: bool = False) -> None:
        imports.append({"player_id": player_id, "sf_pool": sf_pool})

    monkeypatch.setattr(sf_download, "ensure_stockfish", flaky_download)
    monkeypatch.setattr(startup_mod, "reanalyze_player", fake_reanalyze)
    monkeypatch.setattr(players_api, "import_player_games", fake_import)

    async with main_mod.lifespan(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            await asyncio.wait_for(_startup().wait(), timeout=5)
            health = await _health(client)
            # The app is usable, the engine is not, and the reason is given.
            assert health["startup"] == "ready"
            assert health["engine_state"] == "error"
            assert "could not be reached" in health["engine_error"]
            assert health["engine"] == "unavailable"
            assert not app.state.sf_pool.available
            assert recovered == []  # nothing planned without an engine

            # Retry: runs in the background, only once at a time.
            first = (await client.post("/api/engine/retry")).json()
            assert first["started"] is True and first["engine_error"] is None
            second = (await client.post("/api/engine/retry")).json()
            assert second["started"] is False
            health = await _health(client)
            assert health["engine_state"] == "downloading"
            assert health["startup"] == "ready"  # a retry doesn't block the app

            allow_success.set()
            await asyncio.wait_for(_startup().wait(), timeout=5)
            health = await _health(client)
            assert health["engine_state"] == "ready" and health["engine_error"] is None
            assert health["engine"] == "Fake Stockfish"
            assert attempts == 2

            new_pool = app.state.sf_pool
            assert isinstance(new_pool, FakePool) and new_pool.available

            # Recovery for the waiting player got the new pool.
            for _ in range(100):
                if recovered:
                    break
                await asyncio.sleep(0.01)
            assert [r["player_id"] for r in recovered] == [str(waiting.id)]
            assert recovered[0]["sf_pool"] is new_pool

            # New imports get the working pool too.
            resp = await client.post(f"/api/players/{other.id}/import")
            assert resp.status_code == 200 and resp.json()["started"] is True
            for _ in range(100):
                if imports:
                    break
                await asyncio.sleep(0.01)
            assert imports and imports[0]["sf_pool"] is new_pool

            # Engine present: retry does nothing.
            again = (await client.post("/api/engine/retry")).json()
            assert again["started"] is False and again["engine_state"] == "ready"
            assert attempts == 2

    assert new_pool.stopped  # stopped on shutdown


async def test_shutdown_during_download_cancels_startup(
    monkeypatch: pytest.MonkeyPatch, app_db: None,
) -> None:
    started = asyncio.Event()
    cancelled = False

    async def endless_download(on_download: Any = None) -> Path:
        nonlocal cancelled
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled = True
            raise
        raise AssertionError("unreachable")

    monkeypatch.setattr(sf_download, "ensure_stockfish", endless_download)

    async with main_mod.lifespan(app):
        await asyncio.wait_for(started.wait(), timeout=5)
        assert _startup().state.phase == startup_mod.PHASE_STARTING_ENGINE
    assert cancelled
    assert FakePool.instances == []  # no pool was started


async def test_pool_start_cancelled_halfway_stops_started_engines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    exe = tmp_path / "stockfish.exe"
    exe.write_bytes(b"")
    pool = StockfishPool(str(exe), pool_size=3)
    quits: list[object] = []

    class _Engine:
        async def quit(self) -> None:
            quits.append(self)

    spawned = 0
    hang = asyncio.Event()

    async def spawn_one() -> _Engine:
        nonlocal spawned
        spawned += 1
        if spawned == 2:
            await hang.wait()  # the app closes while the 2nd engine starts
        return _Engine()

    monkeypatch.setattr(pool, "_spawn_one", spawn_one)
    task = asyncio.create_task(pool.start())
    for _ in range(100):
        if spawned == 2:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(quits) == 1
    assert not pool.available


async def test_pool_without_binary_is_unavailable() -> None:
    pool = StockfishPool("", pool_size=2)
    await pool.start()  # Path("") is the current directory, not a binary
    assert not pool.available
    await pool.stop()


# --- sf_download -------------------------------------------------------------------

def test_download_failure_gives_readable_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sf_download, "_find_existing", lambda: None)
    monkeypatch.setattr(sf_download, "detect_best_tier", lambda: "bmi2")
    notified: list[bool] = []
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(url__startswith="https://github.com/").mock(
            side_effect=httpx.ConnectError("offline"),
        )
        with pytest.raises(sf_download.StockfishDownloadError, match="could not be reached"):
            sf_download.ensure_stockfish_blocking(on_download=lambda: notified.append(True))
    assert notified == [True]
    assert route.call_count == 1  # offline: the fallback tier isn't tried as well


def test_download_http_error_tries_fallback_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sf_download, "_find_existing", lambda: None)
    monkeypatch.setattr(sf_download, "detect_best_tier", lambda: "bmi2")
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(url__startswith="https://github.com/").mock(
            return_value=httpx.Response(404),
        )
        with pytest.raises(sf_download.StockfishDownloadError, match="HTTP 404"):
            sf_download.ensure_stockfish_blocking()
    assert route.call_count == 2  # bmi2, then x86-64


async def test_ensure_stockfish_does_not_block_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def slow(on_download: Any = None) -> Path:
        assert release.wait(timeout=5)
        return Path("stockfish.exe")

    # The autouse fixture replaced ensure_stockfish; use the real one here.
    monkeypatch.undo()
    monkeypatch.setattr(sf_download, "ensure_stockfish_blocking", slow)
    task = asyncio.create_task(sf_download.ensure_stockfish())
    await asyncio.sleep(0.05)  # the loop keeps running meanwhile
    assert not task.done()
    release.set()
    assert await asyncio.wait_for(task, timeout=5) == Path("stockfish.exe")
