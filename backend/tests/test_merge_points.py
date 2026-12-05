"""The places where the desktop-app work and the released v2.x line (live
analysis board, installer, in-app updates) were merged into one solution:

* one version source and one ``version`` field in ``/api/health``;
* the update endpoints and the background startup phases;
* the single-instance lock and the updater's silent-install relaunch;
* the live analysis endpoint (``/api/analyze``), ``has_active_jobs`` and the
  interactive engine next to the pool;
* one job per player (recovery vs. import).

No network (GitHub is replaced by fakes / respx), no Stockfish.
"""

import asyncio
import json
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import chess
import chess.engine
import httpx
import pytest
import respx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import main as main_mod
from chess_review import startup as startup_mod
from chess_review import updater
from chess_review.api import analysis as analysis_api
from chess_review.api import updates as updates_api
from chess_review.engine import sf_download
from chess_review.engine.stockfish_pool import StockfishPool
from chess_review.models import ImportJob
from chess_review.taskqueue.manager import TaskManager
from chess_review.util import single_instance as si
from chess_review.util import version

from conftest import make_game, make_player
from test_startup import FakePool

app = main_mod.app
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def no_github(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every update check gets a canned answer instead of asking GitHub, and
    the module cache starts empty. Returns the list of versions "fetched"."""
    calls: list[str] = []

    async def fake_fetch(current: str) -> updater.UpdateInfo:
        calls.append(current)
        return updater.UpdateInfo(current, None, False, None, None, None)

    monkeypatch.setattr(updater, "_fetch_latest", fake_fetch)
    monkeypatch.setattr(updater, "_cache", None)
    return calls


@pytest.fixture
def fake_engine_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    FakePool.instances = []
    monkeypatch.setattr(startup_mod, "StockfishPool", FakePool)
    monkeypatch.setattr(startup_mod.settings, "stockfish_path", "")

    async def found(on_download: Any = None, on_update: Any = None) -> sf_download.EngineSetup:
        return sf_download.EngineSetup(Path("stockfish.exe"), "Stockfish 19")

    monkeypatch.setattr(sf_download, "ensure_stockfish", found)


def _newer(current: str, *, download: bool = True) -> updater.UpdateInfo:
    return updater.UpdateInfo(
        current=current,
        latest="v99.0.0",
        update_available=True,
        release_url="https://example.invalid/release",
        download_url="https://example.invalid/ChessReview-Setup-v99.0.0.exe" if download else None,
        asset_name="ChessReview-Setup-v99.0.0.exe" if download else None,
    )


# --- one version ---------------------------------------------------------------------


def test_one_version_module() -> None:
    # The old top-level module is gone; util/version.py is the only source.
    with pytest.raises(ModuleNotFoundError):
        __import__("chess_review.version")
    assert version.get_version() == version.__version__ == version.pyproject_version()
    assert updater.get_version is version.get_version


def test_frontend_and_backend_carry_the_same_version() -> None:
    # The /release flow bumps exactly these two files (not the lockfile).
    package = json.loads((REPO / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert package["version"] == version.pyproject_version()


async def test_health_has_one_version_field(
    monkeypatch: pytest.MonkeyPatch, app_db: None, fake_engine_setup: None,
) -> None:
    async def no_migrations(engine: Any) -> int:
        return 0

    monkeypatch.setattr(startup_mod, "run_migrations", no_migrations)
    async with main_mod.lifespan(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            body = (await client.get("/api/health")).json()
            assert body["version"] == version.__version__
            await asyncio.wait_for(app.state.startup.wait(), timeout=5)
            settings_body = (await client.get("/api/settings")).json()
            assert settings_body["version"] == body["version"]
            check = (await client.get("/api/update-check")).json()
            assert check["current"] == body["version"]


# --- update endpoints and startup ----------------------------------------------------


async def test_update_check_answers_during_startup_install_waits(
    monkeypatch: pytest.MonkeyPatch, app_db: None, fake_engine_setup: None,
) -> None:
    release = threading.Event()
    entered = threading.Event()

    async def slow_migrations(engine: Any) -> int:
        entered.set()
        assert release.wait(timeout=10)
        return 0

    monkeypatch.setattr(startup_mod, "run_migrations", slow_migrations)
    async with main_mod.lifespan(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            assert await asyncio.to_thread(entered.wait, 5)
            check = await client.get("/api/update-check")
            assert check.status_code == 200
            assert check.json()["update_available"] is False
            # The installer closes the app: not in the middle of a migration.
            install = await client.post("/api/update/install")
            assert install.status_code == 503
            assert install.json()["startup"] == "migrating"
            release.set()
            await asyncio.wait_for(app.state.startup.wait(), timeout=5)
            # Ready: reachable (nothing newer -> 409).
            assert (await client.post("/api/update/install")).status_code == 409


async def test_update_install_reachable_after_failed_startup(
    monkeypatch: pytest.MonkeyPatch, app_db: None, fake_engine_setup: None,
) -> None:
    """A build whose migration fails can still be replaced by a fixed one."""
    async def broken(engine: Any) -> int:
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(startup_mod, "run_migrations", broken)

    async def newer(*, force: bool = False) -> updater.UpdateInfo:
        return _newer(version.__version__)

    monkeypatch.setattr(updater, "check_for_update", newer)
    async with main_mod.lifespan(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            await asyncio.wait_for(app.state.startup.wait(), timeout=5)
            assert (await client.get("/api/health")).json()["startup"] == "error"
            assert (await client.get("/api/update-check")).json()["update_available"] is True
            # Dev build (not frozen): no self-install, the UI opens the page.
            resp = await client.post("/api/update/install")
            assert resp.status_code == 200
            assert resp.json()["started"] is False
            # Other endpoints stay blocked.
            assert (await client.get(f"/api/players/{uuid.uuid4()}")).status_code == 503


def _updates_app() -> FastAPI:
    bare = FastAPI()
    bare.include_router(updates_api.router, prefix="/api")
    return bare


async def test_update_install_in_packaged_app_launches_installer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched: list[updater.UpdateInfo] = []
    forced: list[bool] = []

    async def newer(*, force: bool = False) -> updater.UpdateInfo:
        forced.append(force)
        return _newer("2.1.3")

    async def launch(info: updater.UpdateInfo) -> Path:
        launched.append(info)
        return Path("setup.exe")

    monkeypatch.setattr(updater, "check_for_update", newer)
    monkeypatch.setattr(updater, "download_and_launch_installer", launch)
    monkeypatch.setattr(updater, "is_frozen", lambda: True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_updates_app()), base_url="http://test",
    ) as client:
        check = (await client.get("/api/update-check")).json()
        assert check["can_self_install"] is True
        resp = await client.post("/api/update/install")
    assert resp.status_code == 200 and resp.json()["started"] is True
    assert len(launched) == 1
    assert forced == [False, True]  # the install always re-checks GitHub


async def test_update_install_failure_is_a_readable_500(monkeypatch: pytest.MonkeyPatch) -> None:
    async def newer(*, force: bool = False) -> updater.UpdateInfo:
        return _newer("2.1.3")

    async def launch(info: updater.UpdateInfo) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(updater, "check_for_update", newer)
    monkeypatch.setattr(updater, "download_and_launch_installer", launch)
    monkeypatch.setattr(updater, "is_frozen", lambda: True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_updates_app()), base_url="http://test",
    ) as client:
        resp = await client.post("/api/update/install")
    assert resp.status_code == 500
    assert "disk full" in resp.json()["detail"]


def test_version_comparison() -> None:
    assert updater._is_newer("v2.10.0", "2.9.9")
    assert not updater._is_newer("v2.1.3", "2.1.3")
    assert not updater._is_newer("v2.1.3-rc1", "2.1.3")
    assert updater._version_key("garbage") == (0,)


async def test_check_for_update_is_cached(no_github: list[str]) -> None:
    await updater.check_for_update()
    await updater.check_for_update()
    assert len(no_github) == 1
    await updater.check_for_update(force=True)
    assert len(no_github) == 2


async def test_fetch_latest_parses_the_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real parser against a mocked GitHub answer (respx: any request
    without a route fails, so nothing leaves the machine)."""
    monkeypatch.undo()  # use the real _fetch_latest
    release = {
        "tag_name": "v9.9.9",
        "html_url": "https://example.invalid/release",
        "assets": [
            {"name": "notes.txt", "browser_download_url": "https://example.invalid/notes.txt"},
            {"name": "ChessReview-Setup-v9.9.9.exe",
             "browser_download_url": "https://example.invalid/setup.exe"},
        ],
    }
    with respx.mock(assert_all_mocked=True) as router:
        router.get(updater._LATEST_URL).mock(return_value=httpx.Response(200, json=release))
        info = await updater._fetch_latest("2.1.3")
        assert info.update_available and info.latest == "v9.9.9"
        assert info.download_url == "https://example.invalid/setup.exe"
        router.get(updater._LATEST_URL).mock(return_value=httpx.Response(403))
        offline = await updater._fetch_latest("2.1.3")
        assert offline.update_available is False and offline.latest is None


# --- single instance and the updater's relaunch ---------------------------------------


def test_wait_for_lock_retries_until_the_old_instance_is_gone() -> None:
    held = {"left": 3}
    now = {"t": 0.0}

    def acquire(name: str) -> si.InstanceLock | None:
        if held["left"] > 0:
            held["left"] -= 1
            return None
        return si.InstanceLock(None)

    def sleep(s: float) -> None:
        now["t"] += s

    lock = si.wait_for_instance_lock(
        5.0, "x", interval=0.5, acquire=acquire, clock=lambda: now["t"], sleep=sleep,
    )
    assert lock is not None
    assert now["t"] == pytest.approx(1.5)


def test_wait_for_lock_gives_up_after_the_timeout() -> None:
    now = {"t": 0.0}

    def sleep(s: float) -> None:
        now["t"] += s

    lock = si.wait_for_instance_lock(
        2.0, "x", interval=0.5, acquire=lambda name: None, clock=lambda: now["t"], sleep=sleep,
    )
    assert lock is None
    assert now["t"] == pytest.approx(2.0)


@pytest.mark.skipif(sys.platform != "win32", reason="named mutexes are Windows-only")
def test_wait_for_real_mutex_released_by_the_old_instance() -> None:
    name = f"Local\\ChessReview.Test.{uuid.uuid4().hex}"
    old = si.acquire_instance_lock(name)
    assert old is not None and old.handle is not None
    try:
        assert si.acquire_instance_lock(name) is None
        # The "old instance" lets go a moment later (its process ending).
        timer = threading.Timer(0.3, old.release)
        timer.start()
        new = si.wait_for_instance_lock(5.0, name, interval=0.05)
        timer.join()
        assert new is not None and new.handle is not None
        new.release()
    finally:
        old.release()


def test_only_the_after_update_start_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = pytest.importorskip("chess_review.entry")
    calls: list[str] = []
    monkeypatch.setattr(entry, "acquire_instance_lock", lambda: calls.append("once") or None)
    monkeypatch.setattr(
        entry, "wait_for_instance_lock", lambda timeout: calls.append(f"wait {timeout}") or None,
    )
    entry.take_instance_lock([])
    entry.take_instance_lock(["--something-else"])
    entry.take_instance_lock([si.AFTER_UPDATE_ARG])
    assert calls == ["once", "once", f"wait {si.AFTER_UPDATE_WAIT_S}"]


def test_installer_relaunches_with_the_after_update_flag() -> None:
    """The flag lives in two files: the silent [Run] entry of the installer
    must pass exactly what entry.py waits for, and the wizard entry must not."""
    iss = (REPO / "installer" / "chess-review.iss").read_text(encoding="utf-8")
    run_lines = [
        line for line in iss.splitlines()
        if line.startswith("Filename:") and "chess-review.exe" in line
    ]
    silent = [line for line in run_lines if "skipifnotsilent" in line]
    wizard = [line for line in run_lines if "skipifsilent" in line]
    assert len(silent) == 1 and len(wizard) == 1
    assert f'Parameters: "{si.AFTER_UPDATE_ARG}"' in silent[0]
    assert si.AFTER_UPDATE_ARG not in wizard[0]
    assert "RestartApplications=no" in iss and "CloseApplications=yes" in iss


# --- live analysis endpoint ------------------------------------------------------------


class _InteractivePool:
    """Stands in for StockfishPool on /api/analyze: records the calls."""

    def __init__(self, available: bool = True) -> None:
        self.available = available
        self.calls: list[dict[str, Any]] = []

    async def analyse_interactive(
        self, board: chess.Board, depth: int, multipv: int, *, reduced: bool = False,
    ) -> list[chess.engine.InfoDict]:
        self.calls.append({"fen": board.fen(), "depth": depth, "multipv": multipv, "reduced": reduced})
        e4 = chess.Move.from_uci("e2e4")
        d4 = chess.Move.from_uci("d2d4")
        return [
            {"score": chess.engine.PovScore(chess.engine.Cp(30), chess.WHITE), "pv": [e4], "depth": depth},
            {"score": chess.engine.PovScore(chess.engine.Mate(3), chess.WHITE), "pv": [d4], "depth": depth},
        ][:multipv]


def _analysis_app(pool: Any, tm: Any) -> FastAPI:
    bare = FastAPI()
    bare.include_router(analysis_api.router, prefix="/api")
    bare.state.sf_pool = pool
    bare.state.task_manager = tm
    return bare


async def _noop(*, progress: Any) -> None:
    await asyncio.sleep(0)


async def test_analyze_runs_reduced_while_a_job_is_active() -> None:
    pool = _InteractivePool()
    tm = TaskManager(max_concurrent=1)  # not started: an enqueued job stays pending
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_analysis_app(pool, tm)), base_url="http://test",
    ) as client:
        body = {"fen": chess.STARTING_FEN, "multipv": 2, "depth": 99}
        idle = (await client.post("/api/analyze", json=body)).json()
        assert idle["reduced"] is False and idle["turn"] == "white"
        assert [ln["best_move_san"] for ln in idle["lines"]] == ["e4", "d4"]
        assert idle["lines"][0]["eval_cp"] == 30 and idle["lines"][1]["eval_mate"] == 3
        assert pool.calls[-1]["depth"] == 24  # clamped

        await tm.enqueue(_noop, job_key="k")
        assert tm.has_active_jobs()
        busy = (await client.post("/api/analyze", json=body)).json()
        assert busy["reduced"] is True and pool.calls[-1]["reduced"] is True

        # A job being cancelled no longer counts.
        assert await tm.cancel("k")
        assert not tm.has_active_jobs()


async def test_analyze_edge_cases() -> None:
    pool = _InteractivePool()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_analysis_app(pool, None)), base_url="http://test",
    ) as client:
        bad = await client.post("/api/analyze", json={"fen": "not a fen"})
        assert bad.status_code == 400
        mate = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"
        over = (await client.post("/api/analyze", json={"fen": mate})).json()
        assert over["game_over"] is True and over["lines"] == []
        assert pool.calls == []

    gone = _InteractivePool(available=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_analysis_app(gone, None)), base_url="http://test",
    ) as client:
        resp = await client.post("/api/analyze", json={"fen": chess.STARTING_FEN})
        assert resp.status_code == 503


async def test_analyze_uses_the_current_pool_after_an_engine_retry() -> None:
    """Startup swaps app.state.sf_pool when the engine (re)starts; the
    endpoint must read it per request, not keep the placeholder."""
    placeholder = _InteractivePool(available=False)
    bare = _analysis_app(placeholder, None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bare), base_url="http://test",
    ) as client:
        assert (await client.post("/api/analyze", json={"fen": chess.STARTING_FEN})).status_code == 503
        working = _InteractivePool()
        bare.state.sf_pool = working
        assert (await client.post("/api/analyze", json={"fen": chess.STARTING_FEN})).status_code == 200
        assert len(working.calls) == 1


async def test_interactive_engine_never_spawns_for_a_stopped_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = StockfishPool(str(tmp_path / "missing.exe"), pool_size=1)
    spawned: list[Any] = []

    async def spawn_one(**kwargs: Any) -> None:
        spawned.append(kwargs)

    monkeypatch.setattr(pool, "_spawn_one", spawn_one)
    with pytest.raises(RuntimeError):
        await pool.analyse_interactive(chess.Board(), 10, 1)  # never started
    await pool.stop()
    with pytest.raises(RuntimeError):
        await pool.analyse_interactive(chess.Board(), 10, 1)  # stopped
    assert spawned == []


async def test_cancel_while_the_interactive_engine_starts_quits_the_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    exe = tmp_path / "stockfish.exe"
    exe.write_bytes(b"")
    pool = StockfishPool(str(exe), pool_size=2, interactive_threads=8)
    quits: list[object] = []
    hang = asyncio.Event()
    kinds: list[str] = []

    class _Engine:
        async def quit(self) -> None:
            quits.append(self)

    async def spawn_one(*, threads: int | None = None, hash_mb: int | None = None) -> _Engine:
        kinds.append("interactive" if threads is not None else "pool")
        if threads is not None:
            await hang.wait()  # the app closes while the interactive engine starts
        return _Engine()

    monkeypatch.setattr(pool, "_spawn_one", spawn_one)
    task = asyncio.create_task(pool.start())
    for _ in range(100):
        if "interactive" in kinds:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert kinds == ["pool", "pool", "interactive"]
    assert len(quits) == 2  # both pool engines, nothing left without an owner
    assert not pool.available


async def test_startup_gives_the_pool_an_interactive_engine_config(
    monkeypatch: pytest.MonkeyPatch, app_db: None, fake_engine_setup: None,
) -> None:
    async def no_migrations(engine: Any) -> int:
        return 0

    monkeypatch.setattr(startup_mod, "run_migrations", no_migrations)
    monkeypatch.setattr(startup_mod.app_settings, "cpu_count", lambda: 12)
    st = startup_mod.Startup(SimpleNamespace(
        sf_pool=FakePool("", pool_size=4), task_manager=TaskManager(max_concurrent=4),
    ), 4)
    await st._setup_engine(initial=False)
    pool = FakePool.instances[-1]
    assert pool.interactive == {
        "interactive_threads": 12,
        "interactive_hash_mb": pool.interactive["interactive_hash_mb"],
        "interactive_busy_threads": 8,  # the cores the 4 pool engines leave free
    }
    assert pool.interactive["interactive_hash_mb"] > 0


# --- one job per player -----------------------------------------------------------------


async def test_recovery_skips_a_player_whose_import_is_running(session: AsyncSession) -> None:
    """Their race (v2.1.0): the on-open import and the startup recovery for
    the same player must not both run. An import that is already active
    keeps the player; recovery plans nothing for them."""
    busy = await make_player(session, "busy")
    idle = await make_player(session, "idle")
    await make_game(session, busy, ["e4", "e5"], analyzed=False)
    await make_game(session, idle, ["d4", "d5"], analyzed=False)
    session.add(ImportJob(player_id=busy.id, status="running"))
    await session.commit()

    enqueued: list[tuple[Any, tuple[Any, ...], dict[str, Any]]] = []

    class _TM:
        async def enqueue(self, func: Any, *args: Any, **kwargs: Any) -> uuid.UUID:
            enqueued.append((func, args, kwargs))
            return uuid.uuid4()

    planned = await startup_mod.schedule_recovery(_TM(), object())  # type: ignore[arg-type]
    assert planned == 1
    assert enqueued[0][1] == (str(idle.id),)
    # The job is keyed by its ImportJob row, which exists before it runs,
    # so /import returns it instead of starting a second job.
    assert enqueued[0][2]["job_key"] == enqueued[0][2]["job_id"]
