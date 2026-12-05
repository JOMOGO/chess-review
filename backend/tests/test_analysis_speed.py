"""Round 4, part B: deep-pass selection and limits, forced moves and end
positions without a search, one lookup per position, tablebase back-off,
hung engines, Hash budget and the month-by-month import. No Stockfish, no
network (respx)."""

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any

import chess
import chess.engine
import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import db as db_mod
from chess_review.analysis.deep_pass import (
    select_deep_positions,
    select_followup_positions,
    swing_win_pct,
)
from chess_review.analysis.game_classification import (
    MoveView,
    PositionView,
    forced_entry,
    forced_score,
)
from chess_review.config import settings
from chess_review.db import async_session
from chess_review.engine import stockfish_pool as pool_mod
from chess_review.engine.analysis_orchestrator import (
    EXACT_DEPTH,
    TERMINAL_ENGINE,
    AnalysisOrchestrator,
    terminal_eval,
)
from chess_review.engine.lichess_tablebase import LichessTablebaseClient
from chess_review.engine.scores import MATED_CP
from chess_review.engine.stockfish_pool import EngineTimeoutError, StockfishPool, auto_hash_mb
from chess_review.ingestion.chesscom import BASE_URL, ChessComClient
from chess_review.models import Game, GameMove, ImportJob, Position, PositionEval
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState
from chess_review.util.fen import fen_key

from conftest import make_game, make_player
from test_analysis_pipeline import RUY_EXCHANGE, FakeOrchestrator

# --- end positions ------------------------------------------------------------------

FOOLS_MATE = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq -"  # white is mated
STALEMATE = "7k/5Q2/6K1/8/8/8/8/8 b - -"


def test_terminal_eval_reads_mate_and_stalemate_off_the_board() -> None:
    mate = terminal_eval(FOOLS_MATE)
    assert mate is not None
    assert mate["eval_cp"] == -MATED_CP and mate["eval_mate"] is None
    assert mate["engine"] == TERMINAL_ENGINE and mate["depth"] == EXACT_DEPTH
    stale = terminal_eval(STALEMATE)
    assert stale is not None and stale["eval_cp"] == 0
    assert terminal_eval(fen_key(chess.Board())) is None


async def test_prefetch_answers_an_end_position_without_any_request() -> None:
    orch = AnalysisOrchestrator(StockfishPool(""))
    try:
        with respx.mock(assert_all_mocked=True) as router:
            router.get(TB_URL).mock(return_value=httpx.Response(404))
            # Not terminal: goes to the tablebase (3 pieces).
            assert await orch.prefetch_non_sf(KQK, 14) is None
            assert router.calls.call_count == 1
            res = await orch.prefetch_non_sf(STALEMATE, 14)
            assert res is not None and res["engine"] == TERMINAL_ENGINE
            assert router.calls.call_count == 1
    finally:
        await orch.close()


# --- forced moves ---------------------------------------------------------------------

def test_forced_score_keeps_cp_and_fixes_the_mate_distance() -> None:
    # Ordinary scores carry over (white POV).
    assert forced_score(-35, None, mover_white=True) == (-35, None)
    # White, the forced mover, mates: one more white move to go.
    assert forced_score(None, 2, mover_white=True) == (None, 3)
    # Black is forced and white mates: the distance in white moves is unchanged.
    assert forced_score(None, 2, mover_white=False) == (None, 2)
    # Black forced, black mates in 4 after the move: mate in 5 before it.
    assert forced_score(None, -4, mover_white=False) == (None, -5)
    # The forced move itself mates.
    assert forced_score(MATED_CP, None, mover_white=True) == (None, 1)
    assert forced_score(-MATED_CP, None, mover_white=False) == (None, -1)


def test_forced_entry_without_mover_copies_as_before() -> None:
    after = {"eval_cp": None, "eval_mate": 2, "pv": "a1a2", "engine": "x", "depth": 20}
    assert forced_entry(after, "b1b2")["eval_mate"] == 2
    assert forced_entry(after, "b1b2", mover_white=True)["eval_mate"] == 3


# --- deep-pass selection -----------------------------------------------------------------

def _moves(n: int, user_white: bool = True) -> list[MoveView]:
    out = []
    for i in range(n):
        ply = i + 1
        out.append(MoveView(
            id=uuid.uuid4(), ply=ply, uci="a2a3", is_user_move=(ply % 2 == 1) == user_white,
            position_before_id=uuid.UUID(int=i), position_after_id=uuid.UUID(int=i + 1),
            position_before=PositionView(f"p{i}"), position_after=PositionView(f"p{i + 1}"),
        ))
    return out


def _evals(cps: list[int | None], mates: dict[int, int] | None = None) -> dict[str, dict[str, object]]:
    mates = mates or {}
    return {
        str(uuid.UUID(int=i)): {
            "eval_cp": None if i in mates else cp, "eval_mate": mates.get(i),
            "best_move_uci": "a2a3", "pv": "", "depth": 14,
        }
        for i, cp in enumerate(cps)
    }


def _select(moves, evals, **kw):  # type: ignore[no-untyped-def]
    args: dict[str, Any] = dict(
        trigger_win_pct=9.2, missed_tactic_max=0, max_positions=0,
        is_done=lambda pid: False, forced={},
    )
    args.update(kw)
    return select_deep_positions(moves, evals, **args)


def test_swing_trigger_uses_winning_chances() -> None:
    # 0 -> -150 near equality: a swing; +800 -> +950 inside a won position: not.
    moves = _moves(3)
    evals = _evals([0, -150, 800, 950])
    sel = _select(moves, evals)
    assert sel.moves == [1, 2]  # move 2 (-150 -> +800) swings too
    assert str(uuid.UUID(int=3)) not in sel.positions
    assert swing_win_pct(evals[str(uuid.UUID(int=2))], evals[str(uuid.UUID(int=3))]) < 9.2


def test_mate_distance_changes_are_no_swing() -> None:
    moves = _moves(2)
    evals = _evals([0, 0, 0], mates={0: 3, 1: 5, 2: 2})
    assert _select(moves, evals).positions == []


def test_cap_takes_whole_moves_users_largest_swing_first() -> None:
    # Moves: 1 (user) 0 -> -200, 2 (opp) -200 -> +300, 3 (user) +300 -> -100.
    moves = _moves(3)
    evals = _evals([0, -200, 300, -100])
    sel = _select(moves, evals, max_positions=2)
    # The user's largest swing is move 3 (+300 -> -100); it takes both positions.
    assert sel.moves == [3]
    assert sel.positions == [str(uuid.UUID(int=2)), str(uuid.UUID(int=3))]
    assert sel.skipped_moves == 2
    # One more position: move 2 shares position 2 and fits.
    sel = _select(moves, evals, max_positions=3)
    assert sel.moves == [2, 3]


def test_done_positions_cost_nothing_and_forced_ones_are_searched_via_the_next() -> None:
    moves = _moves(2)
    evals = _evals([0, -300, -300])
    p0, p1, p2 = (str(uuid.UUID(int=i)) for i in range(3))
    # p1 is forced: its only move leads to p2.
    sel = _select(moves, evals, forced={p1: (p2, "a2a3")}, is_done=lambda pid: pid == p0)
    assert sel.positions == [p2]
    assert sel.derived == {p1: (p2, "a2a3")}


def test_missed_tactic_candidates_come_after_swings_and_are_capped() -> None:
    moves = _moves(5)
    evals = _evals([0, 10, 20, 30, 40, 50])
    for i in range(6):
        evals[str(uuid.UUID(int=i))]["best_move_uci"] = "h2h4"  # engine wanted another move
    sel = _select(moves, evals, missed_tactic_max=2)
    assert len(sel.moves) == 2 and all(p % 2 == 1 for p in sel.moves)


def test_followup_round_evens_out_a_neighbour_with_one_deep_side() -> None:
    # Move 2 (+0 -> -60) was no swing at inventory depth; its after-position
    # came out at -400 in the deep pass (shared with move 3, a swing).
    moves = _moves(3)
    evals = _evals([0, 0, -400, 300])
    p0, p1, p2, p3 = (str(uuid.UUID(int=i)) for i in range(4))
    deep = {p2, p3}
    sel = select_followup_positions(
        moves, evals, trigger_win_pct=9.2, max_positions=0,
        is_done=lambda pid: pid in deep, forced={},
    )
    assert sel.positions == [p1] and sel.moves == [2]
    # Without budget left nothing is added.
    sel = select_followup_positions(
        moves, evals, trigger_win_pct=9.2, max_positions=0,
        is_done=lambda pid: True, forced={},
    )
    assert sel.positions == []


# --- the pipeline -----------------------------------------------------------------------

class _CountingOrchestrator(FakeOrchestrator):
    """Records every prefetch (with its cloud flag) and every search's
    keyword arguments; prefetch answers end positions like the real one."""

    def __init__(self, deep_depth_result: int | None = None, deep_nodes_result: int | None = None) -> None:
        super().__init__()
        self.prefetches: list[tuple[str, int, bool]] = []
        self.search_kw: list[dict[str, object]] = []
        self.deep_depth_result = deep_depth_result
        self.deep_nodes_result = deep_nodes_result

    async def prefetch_non_sf(self, fen, target_depth, *, ply=None, cloud=True):  # type: ignore[no-untyped-def]
        self.prefetches.append((fen, target_depth, cloud))
        return terminal_eval(fen)

    async def analyze_position(self, fen, min_depth=None, **kw):  # type: ignore[no-untyped-def]
        self.search_kw.append({"fen": fen, "depth": min_depth, **kw})
        res = await super().analyze_position(fen, min_depth, **kw)
        if min_depth == settings.deep_depth and self.deep_depth_result is not None:
            res["depth"] = self.deep_depth_result
            res["nodes"] = self.deep_nodes_result
        return res


async def _game(session: AsyncSession, sans: list[str]) -> tuple[uuid.UUID, uuid.UUID]:
    player = await make_player(session)
    game = await make_game(session, player, sans)
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    return game.id, job.id


def _keys(sans: list[str]) -> list[str]:
    board = chess.Board()
    out = [fen_key(board)]
    for san in sans:
        board.push_san(san)
        out.append(fen_key(board))
    return out


# Fool's mate for black: the last position is checkmate.
FORCED_LINE = ["e4", "f6", "d4", "g5", "Qh5#"]
# 2.Qh5+ leaves black only ...g6, 3.Qxg6+ only ...hxg6.
CHECK_LINE = ["e4", "f6", "Qh5+", "g6", "Qxg6+", "hxg6"]


async def test_each_position_is_looked_up_once_and_searched_without_prefetch(
    session: AsyncSession,
) -> None:
    gid, jid = await _game(session, RUY_EXCHANGE)
    orch = _CountingOrchestrator()
    assert await tasks._analyze_single_game(gid, jid, None, orch, tasks._Stats(), JobState())
    inventory = [f for f, d, _ in orch.prefetches if d == settings.inventory_depth]
    assert len(inventory) == len(set(inventory)) == len(set(_keys(RUY_EXCHANGE)))
    assert all(kw["prefetch"] is False for kw in orch.search_kw)
    # Deep-pass prefetches never ask the cloud again for a position the
    # inventory pass already offered to it.
    assert all(cloud is False for _, d, cloud in orch.prefetches if d == settings.deep_depth)
    # Node-capped by default: every search has the ordinary bound.
    assert settings.deep_nodes > 0
    assert all(kw["timeout"] == settings.search_timeout_s for kw in orch.search_kw)


async def test_end_position_is_exact_and_cached_for_the_next_run(session: AsyncSession) -> None:
    gid, jid = await _game(session, FORCED_LINE)
    mate_key = _keys(FORCED_LINE)[-1]
    # What Stockfish used to store for a checkmate: a row at depth 0, below
    # the cache threshold, so the position was searched again every run.
    mate_pos = (await session.execute(select(Position).where(Position.fen_key == mate_key))).scalar_one()
    session.add(PositionEval(
        position_id=mate_pos.id, engine="stockfish-18", depth=0, eval_cp=MATED_CP,
        eval_mate=None, best_move_uci="", pv="", nodes=0,
    ))
    await session.commit()

    orch = _CountingOrchestrator()
    assert await tasks._analyze_single_game(gid, jid, None, orch, tasks._Stats(), JobState())
    assert mate_key not in [kw["fen"] for kw in orch.search_kw]
    async with async_session() as s:
        rows = set((await s.execute(
            select(PositionEval.engine, PositionEval.depth, PositionEval.eval_cp)
            .where(PositionEval.position_id == mate_pos.id)
        )).all())
    # White mated black: +MATED_CP from White's point of view.
    assert rows == {(TERMINAL_ENGINE, EXACT_DEPTH, MATED_CP), ("stockfish-18", 0, MATED_CP)}

    # The next run finds every position in the cache and searches nothing.
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None
        game.analyzed_at = None
        await s.commit()
    orch2 = _CountingOrchestrator()
    stats = tasks._Stats()
    assert await tasks._analyze_single_game(gid, jid, None, orch2, stats, JobState())
    assert orch2.search_kw == [] and stats.cache_hits == len(set(_keys(FORCED_LINE)))


async def test_forced_position_is_not_searched_and_gets_its_own_row(session: AsyncSession) -> None:
    keys = _keys(CHECK_LINE)
    forced = [k for k in keys if chess.Board(k + " 0 1").legal_moves.count() == 1]
    assert len(forced) == 2
    gid, jid = await _game(session, CHECK_LINE)
    orch = _CountingOrchestrator()
    assert await tasks._analyze_single_game(gid, jid, None, orch, tasks._Stats(), JobState())
    searched = {kw["fen"] for kw in orch.search_kw}
    assert not set(forced) & searched
    async with async_session() as s:
        for k in forced:
            rows = (await s.execute(
                select(PositionEval).join(Position, Position.id == PositionEval.position_id)
                .where(Position.fen_key == k)
            )).scalars().all()
            assert rows and all(r.eval_cp is not None or r.eval_mate is not None for r in rows)
        moves = (await s.execute(
            select(GameMove).where(GameMove.game_id == gid).order_by(GameMove.ply)
        )).scalars().all()
        assert all(m.classification is not None for m in moves)


async def test_node_capped_deep_result_counts_as_deep_on_the_next_run(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "deep_nodes", 1_000_000)
    gid, jid = await _game(session, RUY_EXCHANGE)
    orch = _CountingOrchestrator(deep_depth_result=19, deep_nodes_result=1_000_100)
    assert await tasks._analyze_single_game(gid, jid, None, orch, tasks._Stats(), JobState())
    deep = [kw for kw in orch.search_kw if kw["depth"] == settings.deep_depth]
    assert deep and all(kw["nodes"] == 1_000_000 for kw in deep)

    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None
        game.analyzed_at = None
        await s.commit()
    orch2 = _CountingOrchestrator()
    assert await tasks._analyze_single_game(gid, jid, None, orch2, tasks._Stats(), JobState())
    assert [kw for kw in orch2.search_kw if kw["depth"] == settings.deep_depth] == []


async def test_deep_cap_limits_searches_per_game(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "deep_max_positions", 2)
    gid, jid = await _game(session, RUY_EXCHANGE)
    orch = _CountingOrchestrator()
    stats = tasks._Stats()
    assert await tasks._analyze_single_game(gid, jid, None, orch, stats, JobState())
    assert len([kw for kw in orch.search_kw if kw["depth"] == settings.deep_depth]) == 2
    assert stats.deep_total == stats.deep_done == 2


async def test_session_holds_no_connection_during_engine_work(session: AsyncSession) -> None:
    gid, jid = await _game(session, RUY_EXCHANGE)
    pool = db_mod.engine.sync_engine.pool
    seen: list[int] = []

    class _Watching(FakeOrchestrator):
        async def analyze_position(self, fen, min_depth=None, **kw):  # type: ignore[no-untyped-def]
            seen.append(pool.checkedout())  # type: ignore[attr-defined]
            return await super().analyze_position(fen, min_depth, **kw)

    assert await tasks._analyze_single_game(gid, jid, None, _Watching(), tasks._Stats(), JobState())
    # The test's own session fixture holds at most one connection.
    assert seen and max(seen) <= 1


def test_pool_is_sized_for_workers_plus_api() -> None:
    args = db_mod._pool_args("sqlite+aiosqlite:///x.db")
    assert args["pool_size"] + args["max_overflow"] >= (pool_mod.os.cpu_count() or 4) + 10
    assert db_mod._pool_args("sqlite+aiosqlite:///:memory:") == {}


# --- tablebase ------------------------------------------------------------------------

TB_URL = "https://tablebase.lichess.org/standard"
KQK = "8/8/8/8/8/5k2/8/4QK2 w - -"


async def test_tablebase_429_switches_it_off_for_the_job() -> None:
    client = LichessTablebaseClient()
    try:
        with respx.mock(assert_all_mocked=True) as router:
            route = router.get(TB_URL).mock(return_value=httpx.Response(429))
            assert await client.probe(KQK) is None
            assert client.disabled
            assert await client.probe(KQK) is None
            assert route.call_count == 1
    finally:
        await client.close()


async def test_tablebase_timeouts_switch_it_off_after_a_few() -> None:
    client = LichessTablebaseClient()
    try:
        with respx.mock(assert_all_mocked=True) as router:
            route = router.get(TB_URL).mock(side_effect=httpx.ReadTimeout("slow"))
            for _ in range(LichessTablebaseClient._FAIL_LIMIT + 3):
                assert await client.probe(KQK) is None
            assert client.disabled and route.call_count == LichessTablebaseClient._FAIL_LIMIT
    finally:
        await client.close()


async def test_tablebase_answer_resets_the_failure_count() -> None:
    client = LichessTablebaseClient()
    ok = httpx.Response(200, json={"category": "win", "dtm": 19, "moves": [{"uci": "e1e2"}]})
    try:
        with respx.mock(assert_all_mocked=True) as router:
            router.get(TB_URL).mock(side_effect=[
                httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"), ok,
                httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"),
            ])
            results = [await client.probe(KQK) for _ in range(5)]
            assert results[2] is not None and results[2]["eval_mate"] == 10
            assert not client.disabled
    finally:
        await client.close()


async def test_tablebase_requests_are_limited_in_parallel() -> None:
    client = LichessTablebaseClient()
    in_flight = 0
    peak = 0

    async def slow(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return httpx.Response(200, json={"category": "draw", "moves": []})

    try:
        with respx.mock(assert_all_mocked=True) as router:
            router.get(TB_URL).mock(side_effect=slow)
            await asyncio.gather(*[client.probe(KQK) for _ in range(12)])
    finally:
        await client.close()
    assert 1 <= peak <= LichessTablebaseClient._MAX_CONCURRENT


# --- hung engines and the Hash budget ---------------------------------------------------

class _Transport:
    def __init__(self) -> None:
        self.closed = False

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


class _HangingEngine:
    def __init__(self) -> None:
        self.transport = _Transport()
        self.quit_called = False

    async def analyse(self, board: chess.Board, limit: chess.engine.Limit, **kw: object) -> object:
        self.limit = limit
        await asyncio.Event().wait()  # never answers

    async def quit(self) -> None:
        self.quit_called = True
        await asyncio.Event().wait()  # doesn't answer quit either


async def test_search_past_its_bound_raises_and_the_engine_is_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hung = _HangingEngine()
    fresh = _HangingEngine()
    pool = StockfishPool("", pool_size=1)
    pool._started = True
    pool._engines.append(hung)  # type: ignore[arg-type]
    pool._available.put_nowait(hung)  # type: ignore[arg-type]

    async def spawn_one() -> _HangingEngine:
        return fresh

    monkeypatch.setattr(pool, "_spawn_one", spawn_one)
    got = await pool.acquire()
    with pytest.raises(EngineTimeoutError):
        await pool.analyse_on(got, chess.Board(), 25, nodes=5000, timeout=0.05)  # type: ignore[arg-type]
    assert hung.limit.nodes == 5000 and hung.limit.depth == 25
    pool.release(got)  # an ordinary release: the pool knows it hung
    for _ in range(200):  # the replacement starts in the background
        if fresh in pool._engines:
            break
        await asyncio.sleep(0.01)
    replacement = await asyncio.wait_for(pool.acquire(), 5)
    assert replacement is fresh
    assert hung.transport.closed and hung not in pool._engines
    pool._engines.clear()  # the fakes never quit; nothing real to stop
    pool._started = False


async def test_timed_out_search_leaves_the_game_unanalyzed(session: AsyncSession) -> None:
    gid, jid = await _game(session, RUY_EXCHANGE)

    class _Timeout(FakeOrchestrator):
        async def analyze_position(self, fen, min_depth=None, **kw):  # type: ignore[no-untyped-def]
            if min_depth == settings.deep_depth:
                raise EngineTimeoutError("Stockfish search did not finish within 300 s")
            return await super().analyze_position(fen, min_depth, **kw)

    stats = tasks._Stats()
    assert await tasks._analyze_single_game(gid, jid, None, _Timeout(), stats, JobState()) is False
    assert stats.games_incomplete == 1
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None and game.analyzed_at is None


async def test_uncapped_deep_search_gets_a_much_longer_bound(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the node limit switched off (depth only) a hard position may
    take many minutes; the bound must not treat that as a hung engine."""
    monkeypatch.setattr(settings, "deep_nodes", 0)
    gid, jid = await _game(session, RUY_EXCHANGE)
    orch = _CountingOrchestrator()
    assert await tasks._analyze_single_game(gid, jid, None, orch, tasks._Stats(), JobState())
    deep = [kw for kw in orch.search_kw if kw["depth"] == settings.deep_depth]
    inv = [kw for kw in orch.search_kw if kw["depth"] == settings.inventory_depth]
    assert deep and all(kw["nodes"] is None for kw in deep)
    assert all(kw["timeout"] >= tasks.UNCAPPED_DEEP_TIMEOUT_S for kw in deep)
    assert all(kw["timeout"] == settings.search_timeout_s for kw in inv)


@pytest.mark.parametrize("ram_mb", [2048, 4096, 8192, 16384, 32768, 65536])
@pytest.mark.parametrize("workers", [1, 2, 4, 10, 14, 30])
def test_hash_total_stays_within_a_quarter_of_ram(ram_mb: int, workers: int) -> None:
    per_engine = auto_hash_mb(workers, total_ram_mb=ram_mb)
    assert pool_mod.HASH_MIN_MB <= per_engine <= pool_mod.HASH_MAX_MB
    # Pool engines plus the interactive engine.
    assert per_engine * (workers + 1) <= ram_mb // 4


def test_hash_uses_the_cap_on_a_big_machine() -> None:
    assert auto_hash_mb(4, total_ram_mb=65536) == pool_mod.HASH_MAX_MB


# --- month-by-month import ------------------------------------------------------------

USER = "testplayer"


def _month_url(year: int, month: int) -> str:
    return f"{BASE_URL}/player/{USER}/games/{year:04d}/{month:02d}"


async def test_months_are_downloaded_a_few_ahead_not_all_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ChessComClient, "month_lookahead", 1)
    months = [(2026, m) for m in range(1, 6)]
    with respx.mock(assert_all_mocked=True) as router:
        router.get(f"{BASE_URL}/player/{USER}/games/archives").mock(return_value=httpx.Response(
            200, json={"archives": [_month_url(y, m) for y, m in months]},
        ))
        routes = {
            m: router.get(_month_url(2026, m)).mock(return_value=httpx.Response(200, json={"games": []}))
            for _, m in months
        }
        client = ChessComClient()
        try:
            seen: list[str] = []
            async for month in client.iter_months(USER):
                seen.append(month.label)
                if len(seen) == 1:
                    # Newest month in hand, one more downloading at most.
                    assert sum(r.call_count for r in routes.values()) <= 2
                    assert routes[1].call_count == 0
        finally:
            await client.close()
    assert seen == ["2026/05", "2026/04", "2026/03", "2026/02", "2026/01"]
    assert all(r.call_count == 1 for r in routes.values())


async def test_import_handles_months_one_by_one(session: AsyncSession) -> None:
    """The importer stores the games of each month as it arrives; the totals
    end as before and a month that fails is still reported."""
    from test_import_flow import _raw

    player = await make_player(session, USER)
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    with respx.mock(assert_all_mocked=True) as router:
        router.get(f"{BASE_URL}/player/{USER}/games/archives").mock(return_value=httpx.Response(
            200, json={"archives": [_month_url(2026, m) for m in (3, 4, 5)]},
        ))
        router.get(_month_url(2026, 3)).mock(return_value=httpx.Response(200, json={
            "games": [_raw("3001", ["e4", "e5"], datetime(2026, 3, 3, tzinfo=timezone.utc))],
        }))
        router.get(_month_url(2026, 4)).mock(return_value=httpx.Response(404))
        router.get(_month_url(2026, 5)).mock(return_value=httpx.Response(200, json={
            "games": [_raw("5001", ["d4", "d5"], datetime(2026, 5, 3, tzinfo=timezone.utc)),
                      _raw("5002", ["c4"], datetime(2026, 5, 4, tzinfo=timezone.utc))],
        }))
        stats = tasks._Stats()
        queue: asyncio.Queue[str] = asyncio.Queue()
        progress = JobState()
        client = ChessComClient()
        try:
            await tasks._import_games(player.id, job.id, USER, client, stats, progress, queue)
        finally:
            await client.close()
    assert stats.skipped_months == ["2026/04"]
    assert (stats.new_games, stats.imported, stats.total_games) == (3, 3, 3)
    assert progress.total_items == 3 and progress.completed_items == 3
    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None and (stored.total_games, stored.imported_games) == (3, 3)
