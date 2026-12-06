"""The speed measurement of this PC, the analysis profiles, the time
estimate and the recommendation, and changing the number of Stockfish
workers without a restart. The engines are ``fake_uci_engine.py``; no
Stockfish, no network."""

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import analysis_profiles as profiles
from chess_review import app_settings, engine_control
from chess_review import startup as startup_mod
from chess_review.api import settings as settings_api
from chess_review.config import settings
from chess_review.db import async_session
from chess_review.engine import pc_benchmark
from chess_review.engine.stockfish_pool import GuardedUciProtocol, StockfishPool
from chess_review.models import Game
from chess_review.taskqueue.manager import TaskManager

from conftest import make_game, make_player

FAKE_ENGINE = Path(__file__).with_name("fake_uci_engine.py")


@pytest.fixture
def fake_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every engine started is ``fake_uci_engine.py`` calling itself Stockfish 19."""
    exe = tmp_path / "stockfish.exe"
    exe.write_bytes(b"")
    original = GuardedUciProtocol.popen.__func__  # type: ignore[attr-defined]

    async def popen(cls: Any, command: Any, **kwargs: Any) -> Any:
        return await original(cls, [sys.executable, str(FAKE_ENGINE), "Stockfish 19"], **kwargs)

    monkeypatch.setattr(GuardedUciProtocol, "popen", classmethod(popen))
    return exe


@pytest.fixture
def restore_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in app_settings.SPECS:
        monkeypatch.setattr(settings, key, getattr(settings, key))
    monkeypatch.setattr(settings, "sf_hash_mb", 16)  # small, fixed Hash for the fakes


async def _until(cond: Any, timeout: float = 10.0) -> None:
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


# --- profiles -----------------------------------------------------------------------------

def test_profiles_are_valid_settings_and_ordered() -> None:
    keys = [p.key for p in profiles.PROFILES]
    assert keys == ["fast", "balanced", "thorough"]
    for p in profiles.PROFILES:
        # Every profile passes the Settings page's own validation.
        current = {**p.values(), "sf_workers": 0, "lichess_cloud_enabled": True}
        assert app_settings.validate(p.values(), current, locked=(), cores=8) == p.values()
        assert p.summary.endswith(".")
    fast, balanced, thorough = profiles.PROFILES
    model = profiles.WorkModel()
    times = [profiles.estimate(p.values(), model, 600_000, 4).seconds_per_game
             for p in (fast, balanced, thorough)]
    assert times[0] < times[1] < times[2]


def test_profile_matching_and_custom() -> None:
    for p in profiles.PROFILES:
        assert profiles.match_profile(p.values()) == p.key
    balanced = profiles.PROFILES_BY_KEY["balanced"].values()
    assert profiles.match_profile({**balanced, "deep_nodes": 3_000_000}) == profiles.CUSTOM
    assert profiles.match_profile({**balanced, "inventory_depth": 13}) == profiles.CUSTOM


def test_estimate_follows_the_formula() -> None:
    model = profiles.WorkModel(positions_per_game=50.0, deep_wanted=[10.0, 30.0])
    values = {"inventory_depth": 14, "deep_depth": 25, "deep_nodes": 1_000_000,
              "deep_max_positions": 0}
    est = profiles.estimate(values, model, nps=500_000, workers=5)
    deep = (10 + 30) / 2 * profiles.WORK_FOLLOWUP_FACTOR
    per_search = profiles.deep_nodes(25, 1_000_000)
    assert per_search <= 1_000_000
    nodes = 50 * profiles.inventory_nodes(14) + deep * per_search
    assert est.seconds_per_game == pytest.approx(nodes / 500_000 + profiles.WORK_OVERHEAD_S_PER_GAME)
    assert est.seconds_per_100 == pytest.approx(100 * est.seconds_per_game / 5)
    assert est.seconds_per_deep_position == pytest.approx(per_search / 500_000)
    # A cap of 20 critical positions per game cuts the second game's.
    capped = profiles.estimate({**values, "deep_max_positions": 20}, model, 500_000, 5)
    f = profiles.WORK_FOLLOWUP_FACTOR
    assert capped.deep_positions_per_game == pytest.approx((10 * f + 20) / 2)
    # More engines: the same time per game, less per 100 games.
    assert profiles.estimate(values, model, 500_000, 10).seconds_per_100 == pytest.approx(
        est.seconds_per_100 / 2)
    # A higher node limit never makes a deep search cheaper; a higher depth neither.
    assert profiles.deep_nodes(25, 5_000_000) >= profiles.deep_nodes(25, 2_000_000)
    assert profiles.deep_nodes(27, 0) >= profiles.deep_nodes(25, 0)
    assert profiles.inventory_nodes(16) > profiles.inventory_nodes(14) > profiles.inventory_nodes(12)


def test_recommendation_rule() -> None:
    def est(per_100: float) -> profiles.Estimate:
        return profiles.Estimate(per_100 / 25, per_100, 1.0, 30.0)

    limit = profiles.RECOMMEND_MAX_S_PER_100
    key, reason = profiles.recommend(
        {"fast": est(limit / 8), "balanced": est(limit / 3), "thorough": est(limit * 0.9)})
    assert key == "thorough" and "100 games" in reason
    key, _ = profiles.recommend(
        {"fast": est(limit / 8), "balanced": est(limit / 3), "thorough": est(limit * 2)})
    assert key == "balanced"
    key, reason = profiles.recommend(
        {"fast": est(limit * 2), "balanced": est(limit * 5), "thorough": est(limit * 12)})
    assert key == "fast" and "No profile" in reason


@pytest.mark.parametrize("seconds, text", [
    (1, "1 second"), (45, "45 seconds"), (600, "10 minutes"), (3600, "1 hour"),
    (4800, "1 hour 20 minutes"), (7300, "2 hours"), (50_000, "14 hours"),
])
def test_format_duration(seconds: float, text: str) -> None:
    assert profiles.format_duration(seconds) == text


async def test_work_model_from_the_database(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    profiles._model_cache.clear()
    monkeypatch.setattr(profiles, "MIN_GAMES_FOR_OWN_AVERAGES", 3)
    player = await make_player(session)
    assert (await profiles.load_work_model(session)).positions_source == "measurement"
    games = [await make_game(session, player, ["e4", "e5", "Nf3"], analyzed=True)
             for _ in range(3)]
    for g, wanted in zip(games, (4, 8, 12)):
        g.analysis_deep_wanted = wanted
    await session.commit()
    model = await profiles.load_work_model(session)
    # Three games sharing the same 4 positions: 4/3 per game.
    assert model.positions_source == "database" and model.deep_source == "database"
    assert model.positions_per_game == pytest.approx(4 / 3 * (1 - profiles.WORK_EXACT_SHARE))
    assert sorted(model.deep_wanted) == [4.0, 8.0, 12.0]
    profiles._model_cache.clear()


# --- the speed measurement ------------------------------------------------------------------

async def test_measurement_uses_every_engine_and_gives_them_back(fake_binary: Path) -> None:
    pool = StockfishPool(str(fake_binary), pool_size=2, hash_mb=16, interactive_threads=1)
    await pool.start()
    try:
        result = await pc_benchmark.measure(pool)
        assert result.engine == "Stockfish 19" and result.workers == 2 and result.hash_mb == 16
        assert result.nps_all > 0 and result.nps_one > 0
        assert result.matches("Stockfish 19", 2, 16) and not result.matches("Stockfish 19", 3, 16)
        # All engines are back in the pool.
        engines = [await asyncio.wait_for(pool.acquire(), 2) for _ in range(2)]
        for e in engines:
            pool.release(e)
    finally:
        await pool.stop()


async def test_measurement_is_stored_and_read_back(app_db: None) -> None:
    result = pc_benchmark.BenchmarkResult(
        engine="Stockfish 19", workers=4, hash_mb=256, nps_all=630_000, nps_one=900_000,
        measured_at=datetime(2026, 12, 1, tzinfo=timezone.utc), seconds=4.2,
    )
    async with async_session() as s:
        assert await pc_benchmark.load(s) is None
        await pc_benchmark.save(s, result)
        assert await pc_benchmark.load(s) == result
        # The row never counts as a setting.
        assert await app_settings.load_stored(s) == {}
    assert pc_benchmark.BenchmarkResult.from_json("{not json") is None
    assert pc_benchmark.BenchmarkResult.from_json('{"engine": "x"}') is None


async def test_measurement_without_engine_is_refused() -> None:
    with pytest.raises(pc_benchmark.BenchmarkError, match="isn't running"):
        await pc_benchmark.measure(StockfishPool("", pool_size=1))


class _State:
    """A stand-in for ``app.state``."""

    def __init__(self, pool: Any, tm: TaskManager | None = None) -> None:
        self.sf_pool = pool
        self.task_manager = tm
        self.worker_count = getattr(pool, "pool_size", 1)


async def _blocking_job(release: asyncio.Event, progress: Any) -> None:
    await release.wait()


async def test_no_measurement_while_a_job_runs(app_db: None, fake_binary: Path) -> None:
    pool = StockfishPool(str(fake_binary), pool_size=1, hash_mb=16, interactive_threads=1)
    await pool.start()
    tm = TaskManager(max_concurrent=1)
    await tm.start()
    release = asyncio.Event()
    control = engine_control.EngineControl(_State(pool, tm))
    try:
        await tm.enqueue(_blocking_job, release)
        assert control.start_benchmark() == engine_control.BENCH_BUSY
        release.set()
        await _until(lambda: not tm.has_active_jobs())
        assert control.start_benchmark() == engine_control.BENCH_STARTED
        assert control.start_benchmark() == engine_control.BENCH_RUNNING
        await _until(lambda: not control.benchmark_running)
        assert control.benchmark_error is None
        async with async_session() as s:
            stored = await pc_benchmark.load(s)
        assert stored is not None and stored.workers == 1
    finally:
        await control.stop()
        await tm.stop()
        await pool.stop()


# --- workers without a restart --------------------------------------------------------------

async def test_workers_change_at_once_when_nothing_runs(
    restore_settings: None, fake_binary: Path,
) -> None:
    pool = startup_mod.make_pool(str(fake_binary), 1)
    await pool.start()
    tm = TaskManager(max_concurrent=1)
    await tm.start()
    state = _State(pool, tm)
    control = engine_control.EngineControl(state)
    try:
        assert await control.set_workers(2) == engine_control.WORKERS_APPLIED
        assert state.sf_pool is not pool and state.sf_pool.pool_size == 2
        assert state.sf_pool.engine_count == 2 and state.worker_count == 2
        assert not pool.available  # the old pool was stopped
        assert control.pending_workers is None
        assert await control.set_workers(2) == engine_control.WORKERS_UNCHANGED
    finally:
        await control.stop()
        await tm.stop()
        await state.sf_pool.stop()


async def test_workers_change_waits_for_a_running_job(
    restore_settings: None, fake_binary: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_control, "POLL_S", 0.02)
    pool = startup_mod.make_pool(str(fake_binary), 1)
    await pool.start()
    tm = TaskManager(max_concurrent=1)
    await tm.start()
    state = _State(pool, tm)
    control = engine_control.EngineControl(state)
    release = asyncio.Event()
    try:
        await tm.enqueue(_blocking_job, release)
        assert await control.set_workers(2) == engine_control.WORKERS_PENDING
        assert control.pending_workers == 2
        await asyncio.sleep(0.1)
        assert state.sf_pool is pool and pool.available  # the job keeps its engines
        release.set()
        await _until(lambda: control.pending_workers is None)
        assert state.sf_pool is not pool and state.sf_pool.pool_size == 2
        await _until(lambda: not pool.available)
    finally:
        await control.stop()
        await tm.stop()
        await state.sf_pool.stop()


async def test_workers_without_engine_are_used_at_the_next_start() -> None:
    state = _State(StockfishPool("", pool_size=1))
    control = engine_control.EngineControl(state)
    assert await control.set_workers(3) == engine_control.WORKERS_LATER
    assert state.worker_count == 3 and control.pending_workers is None


# --- the endpoints --------------------------------------------------------------------------

@pytest.fixture
async def settings_app(app_db: None, restore_settings: None, fake_binary: Path) -> Any:
    pool = startup_mod.make_pool(str(fake_binary), 1)
    await pool.start()
    tm = TaskManager(max_concurrent=1)
    await tm.start()
    app = FastAPI()
    app.include_router(settings_api.router, prefix="/api")
    app.state.sf_pool = pool
    app.state.task_manager = tm
    app.state.worker_count = 1
    app.state.engine_control = engine_control.EngineControl(app.state)
    yield app
    await app.state.engine_control.stop()
    await tm.stop()
    await app.state.sf_pool.stop()


async def test_settings_page_measures_by_itself_and_estimates_profiles(settings_app: FastAPI) -> None:
    profiles._model_cache.clear()
    transport = httpx.ASGITransport(app=settings_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        body = (await http.get("/api/settings")).json()
        assert body["benchmark_status"] == "running"
        assert body["engine_name"] == "Stockfish 19" and body["hash_mb"] == 16
        assert body["profile"] == profiles.match_profile(
            {k: getattr(settings, k) for k in profiles.PROFILE_KEYS})
        assert [p["key"] for p in body["profiles"]] == ["fast", "balanced", "thorough"]
        await _until(lambda: not settings_app.state.engine_control.benchmark_running)
        body = (await http.get("/api/settings")).json()
        assert body["benchmark"]["workers"] == 1 and body["benchmark"]["stale"] is False
        assert body["benchmark_status"] == "idle"
        assert all(p["estimate"]["seconds_per_game"] > 0 for p in body["profiles"])
        assert body["recommended"] in {"fast", "balanced", "thorough"}
        assert body["recommended_reason"]
        assert body["work_model"]["positions_source"] == "measurement"

        est = await http.get("/api/settings/estimate", params={
            "inventory_depth": 15, "deep_depth": 24, "deep_nodes": 3_000_000,
            "deep_max_positions": 25})
        assert est.status_code == 200 and est.json()["seconds_per_game"] > 0
        bad = await http.get("/api/settings/estimate", params={
            "inventory_depth": 99, "deep_depth": 24, "deep_nodes": 0, "deep_max_positions": 0})
        assert bad.status_code == 422

        # Changing the workers applies at once (nothing runs) and makes the
        # measurement out of date, so a new one starts by itself.
        monkey_cores = app_settings.cpu_count()
        if monkey_cores >= 2:
            body = (await http.put("/api/settings", json={"sf_workers": 2})).json()
            assert body["workers_running"] == 2 and body["workers_pending"] is None
            assert body["engines_running"] == 2
            assert body["benchmark"]["stale"] is True or body["benchmark_status"] == "running"
            assert settings.sf_workers == 2


async def test_benchmark_endpoint_refuses_while_a_job_runs(settings_app: FastAPI) -> None:
    release = asyncio.Event()
    await settings_app.state.task_manager.enqueue(_blocking_job, release)
    transport = httpx.ASGITransport(app=settings_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        resp = (await http.post("/api/settings/benchmark")).json()
        assert resp["status"] == "busy" and "running" in resp["message"]
        body = (await http.get("/api/settings")).json()
        assert body["benchmark_status"] == "busy" and body["benchmark"] is None
        assert all(p["estimate"] is None for p in body["profiles"])
    release.set()
    await _until(lambda: not settings_app.state.task_manager.has_active_jobs())


async def test_game_columns_exist_for_estimates(session: AsyncSession) -> None:
    player = await make_player(session)
    g = await make_game(session, player, ["e4"], analyzed=True)
    g.analysis_deep_wanted = 5
    await session.commit()
    async with async_session() as s:
        stored = await s.get(Game, g.id)
    assert stored is not None and stored.analysis_deep_wanted == 5


def test_the_defaults_are_the_balanced_profile() -> None:
    from chess_review.config import Settings

    defaults = {k: Settings.model_fields[k].default for k in profiles.PROFILE_KEYS}
    assert profiles.match_profile(defaults) == profiles.DEFAULT_PROFILE == "balanced"


async def test_settings_saved_by_a_migration_apply_in_the_same_session(
    app_db: None, restore_settings: None,
) -> None:
    async with async_session() as s:
        await app_settings.save(s, {"deep_depth": 25, "deep_nodes": 2_000_000, "sf_workers": 1})
    before_workers = settings.sf_workers
    await startup_mod.reapply_saved_analysis_settings()
    assert (settings.deep_depth, settings.deep_nodes) == (25, 2_000_000)
    assert settings.sf_workers == before_workers  # the running pool's size is left alone
