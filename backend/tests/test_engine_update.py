"""The Stockfish release the app expects: first download, checksum and test,
the switch after an app update (an engine folder that still holds an older
Stockfish), the fallback when that fails, the running pool switching
binaries, the engine's own name in the stored evals, and engines that refuse
a position (Stockfish 19 ends itself on an invalid one).

No network and no real Stockfish: downloads go through respx, the binary
check reads a marker from the file (``FAKE:<id name>``), and the engine
processes in the pool tests are ``fake_uci_engine.py`` run with this Python.
"""

import asyncio
import hashlib
import io
import logging
import sys
import threading
import uuid
import zipfile
from pathlib import Path
from typing import Any

import chess
import chess.engine
import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import main as main_mod
from chess_review import startup as startup_mod
from chess_review.db import async_session
from chess_review.engine import sf_download
from chess_review.engine import stockfish_pool as pool_mod
from chess_review.engine.analysis_orchestrator import AnalysisOrchestrator
from chess_review.engine.stockfish_pool import (
    EngineRejectedError,
    GuardedUciProtocol,
    StockfishPool,
    engine_eval_name,
    eval_engine_name,
)
from chess_review.models import Game, ImportJob, PositionEval
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState

from conftest import make_game, make_player
from test_analysis_pipeline import FakeOrchestrator
from test_merge_points import _analysis_app, _InteractivePool

app = main_mod.app
FAKE_ENGINE = Path(__file__).with_name("fake_uci_engine.py")
OLD_EXE = "stockfish-windows-x86-64-bmi2.exe"
NEW_EXE = "stockfish-windows-x86-64-universal.exe"


# --- fixtures -----------------------------------------------------------------------

def _exe(directory: Path, name: str, release: str) -> Path:
    path = directory / name
    path.write_bytes(f"FAKE:{release}".encode())
    return path


def _fake_probe(path: Path) -> str | None:
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return data[5:].decode() if data.startswith(b"FAKE:") else None


@pytest.fixture
def engine_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "engine"
    d.mkdir()
    monkeypatch.setattr(sf_download, "_sf_dir", lambda: d)
    monkeypatch.setattr(sf_download, "probe_binary", _fake_probe)
    return d


def _release(monkeypatch: pytest.MonkeyPatch, content: bytes = b"FAKE:Stockfish 19") -> bytes:
    """A release archive laid out like the real one (the exe in a
    ``stockfish/`` folder next to docs and sources), with its checksum set
    as the expected one."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("stockfish/", "")
        zf.writestr("stockfish/README.md", "readme")
        zf.writestr(f"stockfish/{NEW_EXE}", content)
        zf.writestr("stockfish/src/uci.cpp", "// source")
    data = buf.getvalue()
    monkeypatch.setattr(sf_download, "SF_ASSET_SHA256", hashlib.sha256(data).hexdigest())
    return data


def _exes(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


# --- sf_download: download, checksum, test, fallback --------------------------------

def test_first_run_downloads_checks_and_installs(
    engine_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _release(monkeypatch)
    notified: list[str] = []
    with respx.mock() as mock:
        route = mock.get(sf_download.SF_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=data))
        setup = sf_download.ensure_stockfish_blocking(
            on_download=lambda: notified.append("download"),
            on_update=lambda old: notified.append(f"update {old}"),
        )
    assert route.call_count == 1
    assert notified == ["download"]
    assert setup == sf_download.EngineSetup(engine_dir / NEW_EXE, "Stockfish 19")
    # Only the exe lands in the folder, at the top; nothing left of the staging.
    assert _exes(engine_dir) == [NEW_EXE]


def test_download_url_is_the_universal_windows_build_of_the_release() -> None:
    assert sf_download.SF_RELEASE_TAG == "sf_19"
    assert sf_download.SF_DOWNLOAD_URL == (
        "https://github.com/official-stockfish/Stockfish/releases/download/"
        "sf_19/stockfish-windows-x86-64-universal.zip"
    )
    assert len(sf_download.SF_ASSET_SHA256) == 64


def test_older_release_is_replaced_once_the_new_one_works(
    engine_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _exe(engine_dir, OLD_EXE, "Stockfish 18")
    data = _release(monkeypatch)
    notified: list[str] = []
    with respx.mock() as mock:
        mock.get(sf_download.SF_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=data))
        setup = sf_download.ensure_stockfish_blocking(
            on_download=lambda: notified.append("download"),
            on_update=lambda old: notified.append(f"update {old}"),
        )
    assert notified == ["update Stockfish 18"]
    assert setup.path == engine_dir / NEW_EXE and setup.name == "Stockfish 19"
    assert setup.replaced == "Stockfish 18" and setup.update_error is None
    assert _exes(engine_dir) == [NEW_EXE]  # the old one is gone


def test_expected_release_is_found_by_its_name_whatever_the_file_is_called(
    engine_dir: Path,
) -> None:
    # Renamed by hand, and a leftover old engine that could not be deleted
    # earlier (it was running): no download, the leftover goes.
    _exe(engine_dir, "stockfish-mine.exe", "Stockfish 19")
    _exe(engine_dir, OLD_EXE, "Stockfish 18")
    (engine_dir / "notes.txt").write_text("not an engine")
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(url__startswith="https://").mock(return_value=httpx.Response(500))
        setup = sf_download.ensure_stockfish_blocking(
            on_download=lambda: pytest.fail("no download expected"),
            on_update=lambda old: pytest.fail("no update expected"),
        )
    assert route.call_count == 0
    assert setup == sf_download.EngineSetup(engine_dir / "stockfish-mine.exe", "Stockfish 19")
    assert _exes(engine_dir) == ["notes.txt", "stockfish-mine.exe"]


def test_offline_update_keeps_the_old_engine_with_a_reason(engine_dir: Path) -> None:
    old = _exe(engine_dir, OLD_EXE, "Stockfish 18")
    with respx.mock() as mock:
        route = mock.get(sf_download.SF_DOWNLOAD_URL).mock(side_effect=httpx.ConnectError("offline"))
        setup = sf_download.ensure_stockfish_blocking()
    assert route.call_count == 1
    assert setup.path == old and setup.name == "Stockfish 18"
    assert setup.update_error is not None and "could not be reached" in setup.update_error
    assert _exes(engine_dir) == [OLD_EXE]


def test_download_with_the_wrong_checksum_is_not_installed(
    engine_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _exe(engine_dir, OLD_EXE, "Stockfish 18")
    data = _release(monkeypatch)
    monkeypatch.setattr(sf_download, "SF_ASSET_SHA256", "0" * 64)
    with respx.mock() as mock:
        mock.get(sf_download.SF_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=data))
        setup = sf_download.ensure_stockfish_blocking()
    assert setup.name == "Stockfish 18"
    assert setup.update_error is not None and "checksum" in setup.update_error
    assert _exes(engine_dir) == [OLD_EXE]


def test_new_binary_that_fails_its_test_is_not_installed(
    engine_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _exe(engine_dir, OLD_EXE, "Stockfish 18")
    data = _release(monkeypatch, content=b"not a program")
    with respx.mock() as mock:
        mock.get(sf_download.SF_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=data))
        setup = sf_download.ensure_stockfish_blocking()
    assert setup.name == "Stockfish 18"
    assert setup.update_error is not None and "did not start" in setup.update_error
    assert _exes(engine_dir) == [OLD_EXE]


def test_first_run_failure_raises_a_readable_reason(engine_dir: Path) -> None:
    # A broken exe doesn't count as an engine; HTTP errors are named.
    (engine_dir / "stockfish.exe").write_bytes(b"broken")
    with respx.mock() as mock:
        route = mock.get(sf_download.SF_DOWNLOAD_URL).mock(return_value=httpx.Response(404))
        with pytest.raises(sf_download.StockfishDownloadError, match="HTTP 404"):
            sf_download.ensure_stockfish_blocking()
    assert route.call_count == 1  # one build for every CPU: nothing else to try


def test_probe_reads_the_engine_name_without_a_console_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    class _Proc:
        def __init__(self, args: list[str], **kwargs: Any) -> None:
            seen["args"], seen["kwargs"] = args, kwargs

        def communicate(self, input: bytes, timeout: float) -> tuple[bytes, bytes]:
            seen["input"] = input
            return (
                b"Stockfish 19 by the Stockfish developers\r\nid name Stockfish 19\r\n"
                b"id author the Stockfish developers\r\noption name Hash type spin\r\nuciok\r\n",
                b"",
            )

    monkeypatch.setattr(sf_download.subprocess, "Popen", _Proc)
    assert sf_download.probe_binary(tmp_path / "x.exe") == "Stockfish 19"
    assert seen["input"] == b"uci\nquit\n"
    if sys.platform == "win32":
        assert seen["kwargs"]["creationflags"] & sf_download.subprocess.CREATE_NO_WINDOW


# --- startup: the update after an app update ----------------------------------------

class ScenarioPool:
    """Stands in for ``StockfishPool`` in the startup scenarios: starts no
    process, names itself after the binary it was given (via the faked
    binary check) and analyses with fixed scores on fake engines that carry
    that name, so the stored evals show which engine did the work."""

    instances: list["ScenarioPool"] = []

    def __init__(self, path: str, pool_size: int = 2, hash_mb: int = 256, **_: Any) -> None:
        self.path = path
        self.pool_size = pool_size
        self.switched: list[str] = []
        self._started = False
        self.stopped = False
        ScenarioPool.instances.append(self)

    @property
    def available(self) -> bool:
        return self._started

    @property
    def engine_name(self) -> str:
        return _fake_probe(Path(self.path)) or "unknown"

    async def start(self) -> None:
        self._started = True

    async def stop(self) -> None:
        self._started = False
        self.stopped = True

    async def switch_binary(self, path: str) -> None:
        self.switched.append(path)
        self.path = path

    async def acquire(self) -> Any:
        engine = type("FakeEngine", (), {})()
        engine.id = {"name": self.engine_name}
        return engine

    def release(self, engine: Any, *, interrupted: bool = False) -> None:
        pass

    async def analyse_on(self, engine: Any, board: chess.Board, depth: int, **_: Any) -> Any:
        return {
            "score": chess.engine.PovScore(chess.engine.Cp(15), chess.WHITE),
            "depth": depth, "nodes": 1000, "pv": [next(iter(board.legal_moves))],
        }


@pytest.fixture
def scenario(engine_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ScenarioPool.instances = []
    monkeypatch.setattr(startup_mod, "StockfishPool", ScenarioPool)
    monkeypatch.setattr(startup_mod.settings, "stockfish_path", "")
    return engine_dir


async def _health(client: httpx.AsyncClient) -> dict[str, Any]:
    resp = await asyncio.wait_for(client.get("/api/health"), timeout=2)
    assert resp.status_code == 200
    return resp.json()  # type: ignore[no-any-return]


def _startup() -> startup_mod.Startup:
    return app.state.startup  # type: ignore[no-any-return]


async def _analyse_one_game(session: AsyncSession, pool: Any) -> set[str]:
    """Analyse a short game with the real orchestrator on ``pool``; the
    engine names of the evals it stored."""
    player = await make_player(session, f"p{uuid.uuid4().hex[:6]}")
    game = await make_game(session, player, ["e4", "e5", "Nf3"], analyzed=False)
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    orchestrator = AnalysisOrchestrator(pool)
    engine = await pool.acquire()
    try:
        assert await tasks._analyze_single_game(
            game.id, job.id, engine, orchestrator, tasks._Stats(), JobState(),
        )
    finally:
        pool.release(engine)
        await orchestrator.close()
    async with async_session() as s:
        return set((await s.execute(select(PositionEval.engine).distinct())).scalars().all())


async def test_app_update_switches_an_old_engine_to_the_new_release(
    scenario: Path, monkeypatch: pytest.MonkeyPatch, session: AsyncSession,
) -> None:
    """After the installer replaced the app, the data folder still holds
    Stockfish 18: startup downloads and tests 19, shows that it is updating,
    switches, removes 18, and the analysis then runs on 19."""
    _exe(scenario, OLD_EXE, "Stockfish 18")
    data = _release(monkeypatch)
    entered = threading.Event()
    release = threading.Event()

    def slow_download(request: httpx.Request) -> httpx.Response:
        entered.set()
        assert release.wait(timeout=10)
        return httpx.Response(200, content=data)

    with respx.mock(assert_all_called=False) as mock:
        mock.get(sf_download.SF_DOWNLOAD_URL).mock(side_effect=slow_download)
        async with main_mod.lifespan(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
            ) as client:
                assert await asyncio.to_thread(entered.wait, 10)
                health = await _health(client)
                # An existing phase (the waiting screen knows it), plus the flag.
                assert health["startup"] == "downloading_engine"
                assert health["engine_state"] == "downloading"
                assert health["engine_updating"] is True
                resp = await client.get(f"/api/players/{uuid.uuid4()}")
                assert resp.status_code == 503 and "updating Stockfish" in resp.json()["detail"]

                release.set()
                await asyncio.wait_for(_startup().wait(), timeout=10)
                health = await _health(client)
                assert health["startup"] == "ready" and health["engine_state"] == "ready"
                assert health["engine_updating"] is False and health["engine_notice"] is None
                assert health["engine"] == "Stockfish 19"

                pool = app.state.sf_pool
                assert isinstance(pool, ScenarioPool) and pool.path == str(scenario / NEW_EXE)
                assert _exes(scenario) == [NEW_EXE]
                assert await _analyse_one_game(session, pool) == {"stockfish-19"}


async def test_failed_update_keeps_analysing_with_the_old_engine_until_retry(
    scenario: Path, monkeypatch: pytest.MonkeyPatch, session: AsyncSession,
) -> None:
    _exe(scenario, OLD_EXE, "Stockfish 18")
    data = _release(monkeypatch)
    online = False

    def download(request: httpx.Request) -> httpx.Response:
        if not online:
            raise httpx.ConnectError("offline")
        return httpx.Response(200, content=data)

    with respx.mock(assert_all_called=False) as mock:
        mock.get(sf_download.SF_DOWNLOAD_URL).mock(side_effect=download)
        async with main_mod.lifespan(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
            ) as client:
                await asyncio.wait_for(_startup().wait(), timeout=10)
                health = await _health(client)
                # Usable, on the old engine, and the reason is given.
                assert health["startup"] == "ready" and health["engine_state"] == "ready"
                assert health["engine"] == "Stockfish 18" and health["engine_error"] is None
                notice = health["engine_notice"]
                assert "Stockfish 19 could not be installed" in notice
                assert "could not be reached" in notice and "Stockfish 18" in notice
                pool = app.state.sf_pool
                assert pool.path == str(scenario / OLD_EXE)
                assert await _analyse_one_game(session, pool) == {"stockfish-18"}

                # Try again, now online: installs 19 and switches the
                # running pool (no restart, no new pool).
                online = True
                first = (await client.post("/api/engine/retry")).json()
                assert first["started"] is True and first["engine_updating"] is True
                assert (await client.post("/api/engine/retry")).json()["started"] is False
                await asyncio.wait_for(_startup().wait(), timeout=10)
                health = await _health(client)
                assert health["engine_notice"] is None and health["engine_updating"] is False
                assert health["engine"] == "Stockfish 19"
                assert app.state.sf_pool is pool
                assert pool.switched == [str(scenario / NEW_EXE)]
                assert NEW_EXE in _exes(scenario)
                # Up to date: nothing to retry.
                assert (await client.post("/api/engine/retry")).json()["started"] is False


async def test_update_whose_binary_fails_its_test_keeps_the_old_engine(
    scenario: Path, monkeypatch: pytest.MonkeyPatch, app_db: None,
) -> None:
    _exe(scenario, OLD_EXE, "Stockfish 18")
    data = _release(monkeypatch, content=b"not a program")
    with respx.mock(assert_all_called=False) as mock:
        mock.get(sf_download.SF_DOWNLOAD_URL).mock(return_value=httpx.Response(200, content=data))
        async with main_mod.lifespan(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
            ) as client:
                await asyncio.wait_for(_startup().wait(), timeout=10)
                health = await _health(client)
    assert health["engine_state"] == "ready" and health["engine"] == "Stockfish 18"
    assert "did not start on this computer" in health["engine_notice"]
    assert _exes(scenario) == [OLD_EXE]


async def test_engine_set_by_the_user_is_never_replaced(
    scenario: Path, monkeypatch: pytest.MonkeyPatch, app_db: None,
) -> None:
    own = _exe(scenario.parent, "my-stockfish.exe", "Stockfish 18")
    monkeypatch.setattr(startup_mod.settings, "stockfish_path", str(own))

    async def no_download(*a: Any, **kw: Any) -> Any:
        raise AssertionError("CHESS_REVIEW_STOCKFISH_PATH must not be updated")

    monkeypatch.setattr(sf_download, "ensure_stockfish", no_download)
    async with main_mod.lifespan(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            await asyncio.wait_for(_startup().wait(), timeout=10)
            health = await _health(client)
            assert health["engine"] == "Stockfish 18" and health["engine_notice"] is None
            assert (await client.post("/api/engine/retry")).json()["started"] is False
    assert app.state.sf_pool.path == str(own)


# --- the engine's own name in the evals ---------------------------------------------

def test_eval_engine_name_normalises_the_uci_name() -> None:
    assert eval_engine_name("Stockfish 19") == "stockfish-19"
    assert eval_engine_name("Stockfish 18") == "stockfish-18"
    assert eval_engine_name("  Stockfish  dev-20260901-ab12cd  ") == "stockfish-dev-20260901-ab12cd"
    assert eval_engine_name("Lc0 v0.31.2") == "lc0-v0.31.2"
    assert eval_engine_name(None) == eval_engine_name("") == "uci-engine"
    # Never the name of a non-engine source in the cache.
    assert eval_engine_name("Terminal") == "engine-terminal"
    assert eval_engine_name("Lichess Cloud") == "engine-lichess-cloud"
    engine = type("E", (), {"id": {"name": "Stockfish 19"}})()
    assert engine_eval_name(engine) == "stockfish-19"
    assert engine_eval_name(object()) == "uci-engine"


async def test_rows_of_two_engines_at_the_same_depth_live_side_by_side(session: AsyncSession) -> None:
    """A position evaluated by Stockfish 18 earlier and by 19 now at the same
    depth gets a second row (the unique key includes the engine); a rerun of
    19 updates its own row, and the cache picks the most recent."""
    from datetime import datetime, timedelta, timezone

    from chess_review.config import settings
    from chess_review.models import Position

    pos = Position(fen_key="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -")
    session.add(pos)
    await session.commit()
    old_time = datetime.now(timezone.utc) - timedelta(days=30)

    def row(engine: str, cp: int, at: datetime) -> dict[str, Any]:
        return dict(position_id=pos.id, engine=engine, depth=settings.inventory_depth,
                    eval_cp=cp, eval_mate=None, best_move_uci="e7e5", pv="e7e5", nodes=10,
                    computed_at=at)

    async with async_session() as s:
        tasks._queue_eval(s, row("stockfish-18", -30, old_time))
        tasks._queue_eval(s, row("stockfish-19", -25, datetime.now(timezone.utc)))
        await tasks._write_pending_evals(s)
        await s.commit()
        tasks._queue_eval(s, row("stockfish-19", -20, datetime.now(timezone.utc)))
        await tasks._write_pending_evals(s)
        await s.commit()
        rows = (await s.execute(
            select(PositionEval.engine, PositionEval.eval_cp).order_by(PositionEval.engine)
        )).all()
        cached = await tasks._cached_evals(s, [pos.id])
    assert [tuple(r) for r in rows] == [("stockfish-18", -30), ("stockfish-19", -20)]
    assert cached[str(pos.id)]["engine"] == "stockfish-19"
    assert cached[str(pos.id)]["eval_cp"] == -20


# --- engines that refuse a position --------------------------------------------------

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -"
REJECT_MARKER = "4P3/8/PPPP1PPP/RNBQKBNR b"  # the position after 1. e4


@pytest.fixture
def fake_engines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Two "binaries": engines started from ``old.exe`` call themselves
    Stockfish 18, from ``new.exe`` Stockfish 19. Each is
    ``fake_uci_engine.py``, which refuses the position after 1. e4."""
    old, new = tmp_path / "old.exe", tmp_path / "new.exe"
    old.write_bytes(b"")
    new.write_bytes(b"")
    original = GuardedUciProtocol.popen.__func__  # type: ignore[attr-defined]

    async def popen(cls: Any, command: Any, **kwargs: Any) -> Any:
        name = "Stockfish 18" if str(command).endswith("old.exe") else "Stockfish 19"
        return await original(cls, [sys.executable, str(FAKE_ENGINE), name, REJECT_MARKER], **kwargs)

    monkeypatch.setattr(GuardedUciProtocol, "popen", classmethod(popen))
    return old, new


async def _until(predicate: Any, timeout: float = 10.0) -> None:
    for _ in range(int(timeout / 0.02)):
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def test_refused_position_is_logged_and_the_engine_replaced(
    fake_engines: tuple[Path, Path], caplog: pytest.LogCaptureFixture,
) -> None:
    old, _ = fake_engines
    pool = StockfishPool(str(old), pool_size=1, hash_mb=16, interactive_threads=1)
    await pool.start()
    try:
        engine = await pool.acquire()
        assert engine is not None
        with caplog.at_level(logging.ERROR, logger=pool_mod.__name__):
            with pytest.raises(EngineRejectedError, match="Incorrect number of kings") as err:
                await pool.analyse_on(engine, chess.Board(AFTER_E4), 1, timeout=10)
        assert "CRITICAL ERROR" in str(err.value) and REJECT_MARKER in str(err.value)
        assert any("CRITICAL ERROR" in r.getMessage() for r in caplog.records)
        pool.release(engine)
        await _until(lambda: len(pool._engines) == 1 and pool._engines[0] is not engine)
        fresh = await pool.acquire()
        assert fresh is not None and fresh is not engine
        info = await pool.analyse_on(fresh, chess.Board(), 1, timeout=10)
        assert info["score"].white().score() == 13
        pool.release(fresh)
    finally:
        await pool.stop()


async def test_switch_binary_replaces_idle_engines_now_and_a_pinned_one_after_its_game(
    fake_engines: tuple[Path, Path],
) -> None:
    old, new = fake_engines
    pool = StockfishPool(str(old), pool_size=2, hash_mb=16, interactive_threads=1)
    await pool.start()
    try:
        assert pool.engine_name == "Stockfish 18"
        pinned = await pool.acquire()  # a game in progress
        assert pinned is not None
        await pool.switch_binary(str(new))
        await _until(lambda: len(pool._engines) == 2)
        assert pool.engine_name == "Stockfish 19"
        assert pool.uses_path(str(old))  # the pinned engine still runs
        # The game finishes on its own engine (warm hash table).
        await pool.analyse_on(pinned, chess.Board(), 1, timeout=10)
        assert engine_eval_name(pinned) == "stockfish-18"
        pool.release(pinned)
        await _until(lambda: not pool.uses_path(str(old)) and len(pool._engines) == 2)
        names = set()
        for _ in range(2):
            e = await pool.acquire()
            names.add(engine_eval_name(e))
            pool.release(e)
        assert names == {"stockfish-19"}
        infos = await pool.analyse_interactive(chess.Board(), 1, 1)
        assert infos and pool._interactive is not None
        assert pool._interactive.id["name"] == "Stockfish 19"
    finally:
        await pool.stop()


async def test_game_at_a_refused_position_stays_unanalyzed_and_is_counted(
    fake_engines: tuple[Path, Path], session: AsyncSession,
) -> None:
    _, new = fake_engines
    player = await make_player(session)
    game = await make_game(session, player, ["e4", "e5"], analyzed=False)
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    pool = StockfishPool(str(new), pool_size=1, hash_mb=16, interactive_threads=1)
    await pool.start()
    try:
        queue: asyncio.Queue[str] = asyncio.Queue()
        await queue.put(str(game.id))
        await queue.put(tasks._SENTINEL)
        stats = tasks._Stats()
        await tasks._analyze_from_queue(player.id, job.id, pool, stats, JobState(), queue)
        assert stats.games_incomplete == 1 and stats.games_rejected == 1
        assert AFTER_E4 in stats.rejected_positions
        note = tasks._incomplete_message(stats.games_incomplete, stats.games_rejected)
        assert "refused as invalid" in note and "retried on the next start" not in note
        async with async_session() as s:
            stored = await s.get(Game, game.id)
            engines = set((await s.execute(select(PositionEval.engine).distinct())).scalars().all())
        assert stored is not None and stored.analyzed_at is None
        # The position searched before the refusal is kept, under the
        # engine's own name.
        assert engines == {"stockfish-19"}
        await _until(lambda: len(pool._engines) == 1)  # replaced
    finally:
        await pool.stop()


async def test_reanalysis_job_names_refused_games_apart(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await make_player(session)
    refused = await make_game(session, player, ["e4", "e5"], analyzed=False)
    broken = await make_game(session, player, ["d4", "d5"], analyzed=False)
    await session.commit()
    after_d4 = "rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq -"

    class _Orch(FakeOrchestrator):
        async def analyze_position(self, fen: str, *a: Any, **kw: Any) -> dict[str, object]:
            if fen == AFTER_E4:
                raise EngineRejectedError("CRITICAL ERROR: Command `position fen ...` failed.")
            if fen == after_d4:
                raise chess.engine.EngineTerminatedError("engine process died unexpectedly")
            return await super().analyze_position(fen, *a, **kw)

        async def close(self) -> None:
            pass

    monkeypatch.setattr(
        "chess_review.engine.analysis_orchestrator.AnalysisOrchestrator", lambda pool: _Orch(),
    )

    class _Pool:
        available = True
        pool_size = 1

        async def acquire(self) -> None:
            return None

        def release(self, engine: Any, *, interrupted: bool = False) -> None:
            pass

    job_id = await tasks.create_reanalysis_job(player.id, 2)
    await tasks.reanalyze_player(str(player.id), sf_pool=_Pool(), progress=JobState(), job_id=str(job_id))
    async with async_session() as s:
        job = await s.get(ImportJob, job_id)
        games = (await s.execute(select(Game.analyzed_at).where(Game.id.in_([refused.id, broken.id])))).all()
    assert job is not None and job.status == "done"
    assert job.error is not None
    assert "1 game(s) could not be fully analyzed (engine error)" in job.error
    assert "1 game(s) contain a position Stockfish refused as invalid" in job.error
    assert all(r.analyzed_at is None for r in games)


async def test_analyze_refuses_an_illegal_position_before_the_engine_sees_it() -> None:
    pool = _InteractivePool()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_analysis_app(pool, None)), base_url="http://test",
    ) as client:
        for fen in (
            "8/8/8/8/8/8/8/8 w - - 0 1",                                   # no kings
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKKNR w - - 0 1",        # two white kings
            "4k3/8/8/8/8/8/4Q3/4K3 w - - 0 1",                             # side not to move in check
            "P3k3/8/8/8/8/8/8/4K3 w - - 0 1",                              # pawn on the last rank
        ):
            resp = await client.post("/api/analyze", json={"fen": fen})
            assert resp.status_code == 400, fen
            assert "not legal" in resp.json()["detail"]
        assert pool.calls == []
        # Leftover castling rights and an en-passant square without a
        # capture are cleaned up, not refused.
        sloppy = "4k3/8/8/8/8/8/4P3/4K3 w KQkq e6 0 1"
        resp = await client.post("/api/analyze", json={"fen": sloppy})
        assert resp.status_code == 200
        assert pool.calls[-1]["fen"] == "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"
