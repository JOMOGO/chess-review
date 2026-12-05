"""Analysis pipeline behaviour with a fake orchestrator (no Stockfish)."""

import uuid
from datetime import datetime, timezone

import chess
import chess.engine
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analysis.game_classification import (
    MoveView,
    PositionView,
    fill_forced_positions,
    missing_positions,
)
from chess_review.config import settings
from chess_review.db import async_session
from chess_review.engine.analysis_orchestrator import score_to_cp
from chess_review.models import Game, GameMove, ImportJob, Position, PositionEval
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState

from conftest import make_game, make_player

SCHOLARS_MATE = ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6", "Qxf7#"]
# Bishop takes knight, pawn takes back: two >100cp swings -> deep candidates.
RUY_EXCHANGE = ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Bxc6", "dxc6"]

_VALUES = {chess.PAWN: 100, chess.KNIGHT: 300, chess.BISHOP: 300, chess.ROOK: 500, chess.QUEEN: 900}


class FakeOrchestrator:
    """Deterministic stand-in: eval = material balance, best move = first
    legal move. Checkmates go through the real ``score_to_cp`` conversion."""

    def __init__(self, fail_on: set[str] | None = None, fail_deep: bool = False) -> None:
        self.fail_on = fail_on or set()
        self.fail_deep = fail_deep
        self.calls: list[tuple[str, int]] = []

    async def prefetch_non_sf(
        self, fen: str, target_depth: int, *, ply: int | None = None, cloud: bool = True,
    ) -> None:
        return None

    async def analyze_position(
        self, fen: str, min_depth: int | None = None, *,
        game: object | None = None, ply: int | None = None, engine: object | None = None,
        prefetch: bool = True, nodes: int | None = None, timeout: float | None = None,
    ) -> dict[str, object]:
        depth = min_depth or settings.inventory_depth
        self.calls.append((fen, depth))
        if fen in self.fail_on or (self.fail_deep and depth == settings.deep_depth):
            raise chess.engine.EngineTerminatedError("engine process died unexpectedly")
        board = chess.Board(fen)
        if board.is_checkmate():
            info: chess.engine.InfoDict = {
                "depth": 0,
                "score": chess.engine.PovScore(chess.engine.Mate(-0), board.turn),
            }
            cp, mate = score_to_cp(info)
            best = ""
        else:
            cp = sum(
                _VALUES.get(p.piece_type, 0) * (1 if p.color == chess.WHITE else -1)
                for p in board.piece_map().values()
            )
            mate = None
            best = next(iter(board.legal_moves)).uci()
        return {
            "engine": "stockfish-18", "depth": depth, "eval_cp": cp, "eval_mate": mate,
            "best_move_uci": best, "pv": best, "nodes": 1,
            "computed_at": datetime.now(timezone.utc),
        }


async def _setup(session: AsyncSession, sans: list[str]) -> tuple[uuid.UUID, uuid.UUID]:
    player = await make_player(session)
    game = await make_game(session, player, sans)
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    return game.id, job.id


async def _run(gid: uuid.UUID, jid: uuid.UUID, orch: FakeOrchestrator, stats: tasks._Stats) -> bool:
    return await tasks._analyze_single_game(gid, jid, None, orch, stats, JobState())


async def _fens(session: AsyncSession, sans: list[str]) -> list[str]:
    board = chess.Board()
    out = [" ".join(board.fen().split()[:4])]
    for san in sans:
        board.push_san(san)
        out.append(" ".join(board.fen().split()[:4]))
    return out


async def test_complete_game_is_classified_and_counted(session: AsyncSession) -> None:
    gid, jid = await _setup(session, SCHOLARS_MATE)
    stats = tasks._Stats()
    assert await _run(gid, jid, FakeOrchestrator(), stats) is True

    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None and game.analyzed_at is not None
        moves = (await s.execute(
            select(GameMove).where(GameMove.game_id == gid).order_by(GameMove.ply)
        )).scalars().all()
        assert all(m.classification is not None for m in moves)
        # The mating move: white has mated -> strongly positive, not a blunder.
        assert moves[-1].eval_after_cp == 10000
        assert moves[-1].classification not in ("blunder", "miss", "mistake")
        job = await s.get(ImportJob, jid)
        assert job is not None and job.analyzed_games == 1
    assert stats.games_done == 1 and stats.games_incomplete == 0


async def test_failed_position_leaves_game_unanalyzed_but_keeps_evals(session: AsyncSession) -> None:
    gid, jid = await _setup(session, SCHOLARS_MATE)
    fens = await _fens(session, SCHOLARS_MATE)
    failing = fens[4]
    stats = tasks._Stats()
    orch = FakeOrchestrator(fail_on={failing})
    assert await _run(gid, jid, orch, stats) is False

    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None and game.analyzed_at is None
        moves = (await s.execute(select(GameMove).where(GameMove.game_id == gid))).scalars().all()
        assert all(m.classification is None and m.eval_before_cp is None for m in moves)
        # Evals computed before the failure are committed as cache...
        n_rows = (await s.execute(select(func.count()).select_from(PositionEval))).scalar_one()
        assert n_rows == 4
        # ...and the failed position has no (fake) row.
        failed_rows = (await s.execute(
            select(func.count()).select_from(PositionEval)
            .join(Position, Position.id == PositionEval.position_id)
            .where(Position.fen_key == failing)
        )).scalar_one()
        assert failed_rows == 0
        job = await s.get(ImportJob, jid)
        assert job is not None and job.analyzed_games == 0
    assert stats.games_done == 0
    assert stats.games_incomplete == 1
    assert stats.analyzed == 4  # only positions that really got an eval

    # A later run (e.g. startup recovery) finishes it from the cache.
    stats2 = tasks._Stats()
    orch2 = FakeOrchestrator()
    assert await _run(gid, jid, orch2, stats2) is True
    inventory_calls = [f for f, d in orch2.calls if d == settings.inventory_depth]
    assert fens[0] not in inventory_calls and failing in inventory_calls
    assert stats2.cache_hits == 4
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None and game.analyzed_at is not None


async def test_deep_pass_failure_leaves_game_unanalyzed(session: AsyncSession) -> None:
    gid, jid = await _setup(session, RUY_EXCHANGE)
    stats = tasks._Stats()
    orch = FakeOrchestrator(fail_deep=True)
    assert await _run(gid, jid, orch, stats) is False
    assert any(d == settings.deep_depth for _, d in orch.calls)
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None and game.analyzed_at is None
        # All inventory evals were kept.
        n_rows = (await s.execute(select(func.count()).select_from(PositionEval))).scalar_one()
        assert n_rows == len(set(await _fens(s, RUY_EXCHANGE)))
    assert stats.games_incomplete == 1 and stats.games_done == 0


async def test_import_without_engine_skips_analysis_with_message(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    player = await make_player(session)
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()

    class _Client:
        async def close(self) -> None:
            pass

    async def fake_import(pid, jid, username, client, stats, progress, game_queue, **kwargs):  # type: ignore[no-untyped-def]
        stats.imported = 2
        await game_queue.put(tasks._SENTINEL)

    async def must_not_analyze(*a, **k):  # type: ignore[no-untyped-def]
        raise AssertionError("analysis must not start without an engine")

    class _NoEngine:
        available = False
        pool_size = 1

    monkeypatch.setattr(tasks, "ChessComClient", _Client)
    monkeypatch.setattr(tasks, "_import_games", fake_import)
    monkeypatch.setattr(tasks, "_analyze_from_queue", must_not_analyze)

    progress = JobState()
    await tasks.import_and_analyze(str(player.id), job_id=str(job.id), sf_pool=_NoEngine(), progress=progress)

    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None
        assert stored.status == "failed"
        assert stored.error is not None
        assert "Stockfish engine is not available" in stored.error
        assert "Imported 2 games" in stored.error
        assert stored.imported_games == 2
        assert stored.analyzed_games == 0
    assert progress.error == stored.error


async def test_reanalyze_without_engine_does_nothing(session: AsyncSession) -> None:
    player = await make_player(session)
    await make_game(session, player, SCHOLARS_MATE)
    await session.commit()

    class _NoEngine:
        available = False

    await tasks.reanalyze_player(str(player.id), sf_pool=_NoEngine(), progress=JobState())
    async with async_session() as s:
        assert (await s.execute(select(func.count()).select_from(ImportJob))).scalar_one() == 0


# --- shared classification helpers ------------------------------------------------

def _view(before: str, after: str, uci: str, ply: int = 1) -> MoveView:
    return MoveView(
        id=uuid.uuid4(), ply=ply, uci=uci, is_user_move=True,
        position_before_id=uuid.uuid5(uuid.NAMESPACE_URL, before),
        position_after_id=uuid.uuid5(uuid.NAMESPACE_URL, after),
        position_before=PositionView(before), position_after=PositionView(after),
    )


def test_forced_position_is_filled_from_after_eval() -> None:
    before = "k7/8/8/8/8/8/1q6/K7 w - -"  # only legal move: Kxb2
    board = chess.Board(before)
    assert board.legal_moves.count() == 1
    board.push_uci("a1b2")
    after = " ".join(board.fen().split()[:4])
    mv = _view(before, after, "a1b2")
    evals: dict[str, dict[str, object]] = {
        str(mv.position_after_id): {"eval_cp": 0, "eval_mate": None, "best_move_uci": "a8b7", "pv": "a8b7", "engine": "x", "depth": 20},
    }
    assert missing_positions([mv], evals) == {str(mv.position_before_id)}
    assert fill_forced_positions([mv], evals) == [str(mv.position_before_id)]
    assert missing_positions([mv], evals) == set()
    filled = evals[str(mv.position_before_id)]
    assert filled["eval_cp"] == 0 and filled["best_move_uci"] == "a1b2"
    assert filled["pv"] == "a1b2 a8b7" and filled["depth"] == 20


def test_non_forced_position_is_not_filled() -> None:
    start = " ".join(chess.Board().fen().split()[:4])
    b = chess.Board()
    b.push_san("e4")
    mv = _view(start, " ".join(b.fen().split()[:4]), "e2e4")
    evals: dict[str, dict[str, object]] = {
        str(mv.position_after_id): {"eval_cp": 30, "eval_mate": None, "best_move_uci": "", "pv": ""},
    }
    assert fill_forced_positions([mv], evals) == []
    assert missing_positions([mv], evals) == {str(mv.position_before_id)}


def test_entry_without_score_counts_as_missing() -> None:
    mv = _view("a", "b", "e2e4")
    evals: dict[str, dict[str, object]] = {
        str(mv.position_before_id): {"eval_cp": None, "eval_mate": None},
        str(mv.position_after_id): {"eval_cp": 10, "eval_mate": None},
    }
    assert missing_positions([mv], evals) == {str(mv.position_before_id)}


async def test_replace_game_findings_via_session_is_idempotent(session: AsyncSession) -> None:
    from chess_review.analysis.game_classification import GameClassification, replace_game_findings
    from chess_review.models import EndgameReach, MoveTactic

    player = await make_player(session)
    game = await make_game(session, player, ["e4", "e5"])
    await session.commit()
    move_ids = (await session.execute(
        select(GameMove.id).where(GameMove.game_id == game.id).order_by(GameMove.ply)
    )).scalars().all()
    result = GameClassification(
        motifs=[(move_ids[0], "fork"), (move_ids[0], "fork"), (move_ids[0], "pin")],
        endgame_reach={"entry_ply": 2, "bucket": "KRvK", "user_cp_at_entry": 500},
    )
    for _ in range(2):
        await replace_game_findings(session, game.id, list(move_ids), result, "win")
        await session.commit()

    async with async_session() as s:
        motifs = sorted((await s.execute(select(MoveTactic.motif))).scalars().all())
        assert motifs == ["fork", "pin"]
        reaches = (await s.execute(select(EndgameReach))).scalars().all()
        assert len(reaches) == 1 and reaches[0].converted is True and reaches[0].bucket == "KRvK"


# --- one eval row per (position, engine, depth) ------------------------------------

class _YieldingOrchestrator(FakeOrchestrator):
    """Gives the other game a turn before every answer, so two games
    analysed together both miss the cache for the positions they share."""

    async def analyze_position(self, *args: object, **kwargs: object) -> dict[str, object]:
        import asyncio

        await asyncio.sleep(0.001)
        return await super().analyze_position(*args, **kwargs)  # type: ignore[arg-type]


async def test_two_games_evaluating_the_same_positions_both_finish(session: AsyncSession) -> None:
    """Before the unique key, two games analysed at the same time stored
    the shared positions twice. Now the second write is an upsert: both
    games finish and each (position, engine, depth) has one row."""
    import asyncio

    player = await make_player(session)
    first = await make_game(session, player, RUY_EXCHANGE)
    second = await make_game(session, player, RUY_EXCHANGE)
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()

    orch = _YieldingOrchestrator()
    stats = tasks._Stats()
    done = await asyncio.gather(
        tasks._analyze_single_game(first.id, job.id, None, orch, stats, JobState()),
        tasks._analyze_single_game(second.id, job.id, None, orch, stats, JobState()),
    )
    assert done == [True, True]
    # Both games did search the shared positions (no cache hit in between).
    assert len(orch.calls) > len(set(orch.calls))

    async with async_session() as s:
        rows = (await s.execute(
            select(PositionEval.position_id, PositionEval.engine, PositionEval.depth)
        )).all()
        assert len(rows) == len(set(rows))
        for gid in (first.id, second.id):
            game = await s.get(Game, gid)
            assert game is not None and game.analyzed_at is not None
            assert game.white_accuracy is not None and game.black_accuracy is not None


async def test_pending_eval_for_an_existing_key_updates_the_row(session: AsyncSession) -> None:
    pos = Position(fen_key="k", material=0)
    session.add(pos)
    await session.commit()
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def row(cp: int, minute: int) -> dict[str, object]:
        return dict(
            position_id=pos.id, engine="stockfish-18", depth=14, eval_cp=cp, eval_mate=None,
            best_move_uci="e2e4", pv="e2e4", nodes=1, computed_at=t0.replace(minute=minute),
        )

    tasks._queue_eval(session, row(10, 1))
    await tasks._write_pending_evals(session)
    await session.commit()
    # The same key twice in one batch, and again over the stored row.
    tasks._queue_eval(session, row(20, 2))
    tasks._queue_eval(session, row(30, 3))
    await tasks._write_pending_evals(session)
    await session.commit()

    async with async_session() as s:
        stored = (await s.execute(select(PositionEval.eval_cp, PositionEval.computed_at))).all()
    assert len(stored) == 1
    assert stored[0][0] == 30
