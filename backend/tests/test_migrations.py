"""PRAGMA user_version migrations."""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path

import chess
import pytest
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine

from chess_review import app_settings, migrations
from chess_review.analytics.accuracy import ACCURACY_COLUMNS, game_accuracy_values
from chess_review.config import settings
from chess_review.db import Base, async_session, engine as app_engine
from chess_review.models import (
    EndgameReach,
    Game,
    GameMove,
    ImportJob,
    MoveTactic,
    Player,
    Position,
    PositionEval,
)
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState

from conftest import make_game, make_player
from test_analysis_pipeline import RUY_EXCHANGE, SCHOLARS_MATE, FakeOrchestrator


@pytest.fixture
async def file_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "m.db").as_posix())
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


async def _version(eng: AsyncEngine) -> int:
    async with eng.connect() as conn:
        return await migrations.get_user_version(conn)


async def test_fresh_database_goes_straight_to_latest(file_engine: AsyncEngine) -> None:
    assert await _version(file_engine) == 0
    assert await migrations.run_migrations(file_engine) == migrations.LATEST_VERSION
    assert await _version(file_engine) == migrations.LATEST_VERSION
    # Idempotent: nothing left to run.
    assert await migrations.run_migrations(file_engine) == migrations.LATEST_VERSION


async def test_failing_step_rolls_back_data_and_version(file_engine: AsyncEngine) -> None:
    async def ok(conn: AsyncConnection) -> str:
        await conn.execute(insert(Player).values(provider="x", username="a", username_lower="a"))
        return "ok"

    async def boom(conn: AsyncConnection) -> str:
        await conn.execute(insert(Player).values(provider="x", username="b", username_lower="b"))
        raise RuntimeError("step failed")

    steps = [(1, "ok", ok), (2, "boom", boom)]
    with pytest.raises(RuntimeError):
        await migrations.run_migrations(file_engine, steps)
    assert await _version(file_engine) == 1
    async with file_engine.connect() as conn:
        names = (await conn.execute(select(Player.username))).scalars().all()
    assert names == ["a"]

    # Fixed step is retried on the next start; step 1 is not re-run.
    async def fixed(conn: AsyncConnection) -> str:
        return "fixed"

    assert await migrations.run_migrations(file_engine, [(1, "ok", ok), (2, "boom", fixed)]) == 2
    async with file_engine.connect() as conn:
        assert (await conn.execute(select(func.count()).select_from(Player))).scalar_one() == 1


# --- step 1 --------------------------------------------------------------------

async def _add_eval(session: AsyncSession, fen: str, cp: int | None = 0, mate: int | None = None, depth: int = 14) -> None:
    pos_id = (await session.execute(select(Position.id).where(Position.fen_key == fen))).scalar_one()
    session.add(PositionEval(
        position_id=pos_id, engine="stockfish-18", depth=depth, eval_cp=cp, eval_mate=mate,
        best_move_uci="", pv="", computed_at=datetime.now(timezone.utc),
    ))


def _keys(sans: list[str], start: str | None = None) -> list[str]:
    board = chess.Board(start) if start else chess.Board()
    out = [" ".join(board.fen().split()[:4])]
    for san in sans:
        board.push_san(san)
        out.append(" ".join(board.fen().split()[:4]))
    return out


async def test_step1_resets_only_games_with_unevaluated_positions(session: AsyncSession) -> None:
    player = await make_player(session)
    good = await make_game(session, player, ["e4", "e5"], analyzed=True)
    bad = await make_game(session, player, ["d4", "d5", "c4"], analyzed=True)
    pending = await make_game(session, player, ["c4"], analyzed=False)
    for fen in set(_keys(["e4", "e5"])) | set(_keys(["d4", "d5"])):
        await _add_eval(session, fen)
    # "bad": the position after c4 never got an eval row.
    bad_moves = (await session.execute(
        select(GameMove).where(GameMove.game_id == bad.id).order_by(GameMove.ply)
    )).scalars().all()
    for m in bad_moves:
        m.classification, m.cp_loss, m.eval_before_cp, m.eval_after_cp, m.phase = "best", 0, 0, 0, "opening"
    session.add(MoveTactic(game_move_id=bad_moves[0].id, motif="fork"))
    session.add(EndgameReach(game_id=bad.id, entry_ply=1, bucket="KvK", user_cp_at_entry=300, converted=True))
    session.add(EndgameReach(game_id=good.id, entry_ply=1, bucket="KvK", user_cp_at_entry=300, converted=True))
    await session.commit()

    summary = await _run_step(migrations._step1_reset_games_with_missing_evals)
    assert summary.startswith("1 game(s)")

    async with async_session() as s:
        assert (await s.get(Game, good.id)).analyzed_at is not None  # type: ignore[union-attr]
        assert (await s.get(Game, bad.id)).analyzed_at is None  # type: ignore[union-attr]
        assert (await s.get(Game, pending.id)).analyzed_at is None  # type: ignore[union-attr]
        moves = (await s.execute(select(GameMove).where(GameMove.game_id == bad.id))).scalars().all()
        assert all(m.classification is None and m.cp_loss is None for m in moves)
        assert (await s.execute(select(func.count()).select_from(MoveTactic))).scalar_one() == 0
        reach_games = (await s.execute(select(EndgameReach.game_id))).scalars().all()
        assert reach_games == [good.id]


async def test_step1_does_not_count_forced_positions(session: AsyncSession) -> None:
    """A forced-move position whose after-position has an eval used to get
    its eval derived without a row of its own; that is not pollution."""
    player = await make_player(session)
    forced_start = "k7/8/8/8/8/8/1q6/K7 w - - 0 1"
    assert chess.Board(forced_start).legal_moves.count() == 1
    before, after = _keys(["Kxb2"], start=forced_start)
    for fen in (before, after):
        session.add(Position(fen_key=fen, material=0))
    await session.flush()
    await _add_eval(session, after)
    ids = dict((await session.execute(select(Position.fen_key, Position.id))).all())
    game = Game(
        player_id=player.id, provider="chesscom", provider_game_id="f", pgn="",
        white_username="w", black_username="b", user_color="white", result="*",
        user_result="draw", time_control="180", time_class="blitz",
        played_at=datetime.now(timezone.utc), ply_count=1,
        analyzed_at=datetime.now(timezone.utc),
    )
    session.add(game)
    await session.flush()
    session.add(GameMove(
        game_id=game.id, ply=1, san="Kxb2", uci="a1b2",
        position_before_id=ids[before], position_after_id=ids[after], is_user_move=True,
    ))
    await session.commit()

    summary = await _run_step(migrations._step1_reset_games_with_missing_evals)
    assert summary.startswith("0 game(s)")
    async with async_session() as s:
        assert (await s.get(Game, game.id)).analyzed_at is not None  # type: ignore[union-attr]


async def _run_step(step: migrations.MigrationStep) -> str:
    async with app_engine.begin() as conn:
        return await step(conn)


# --- step 2 --------------------------------------------------------------------

async def _analyze(session: AsyncSession, sans: list[str]) -> uuid.UUID:
    player = await make_player(session, username=f"p{uuid.uuid4().hex[:6]}")
    game = await make_game(session, player, sans)
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()
    assert await tasks._analyze_single_game(
        game.id, job.id, None, FakeOrchestrator(), tasks._Stats(), JobState()
    )
    return game.id


async def _snapshot(gid: uuid.UUID) -> list[tuple[object, ...]]:
    async with async_session() as s:
        return [tuple(r) for r in (await s.execute(
            select(
                GameMove.ply, GameMove.eval_before_cp, GameMove.eval_after_cp,
                GameMove.cp_loss, GameMove.classification, GameMove.phase,
            ).where(GameMove.game_id == gid).order_by(GameMove.ply)
        )).all()]


async def test_step2_fixes_legacy_mate_zero_and_matches_live_classification(session: AsyncSession) -> None:
    mate_gid = await _analyze(session, SCHOLARS_MATE)
    other_gid = await _analyze(session, RUY_EXCHANGE)
    expected_mate = await _snapshot(mate_gid)
    expected_other = await _snapshot(other_gid)
    assert expected_mate[-1][2] == 10000  # mating move, after the fix

    # Recreate the pre-fix state: the mated position stored as mate 0 and the
    # moves classified from it (or simply scrambled).
    mated_fen = _keys(SCHOLARS_MATE)[-1]
    async with async_session() as s:
        mated_id = (await s.execute(select(Position.id).where(Position.fen_key == mated_fen))).scalar_one()
        await s.execute(update(PositionEval).where(PositionEval.position_id == mated_id).values(eval_cp=None, eval_mate=0))
        await s.execute(update(GameMove).values(classification="blunder", cp_loss=999, eval_after_cp=-10000))
        await s.commit()

    async with app_engine.begin() as conn:
        await conn.execute(text("PRAGMA user_version = 1"))
    assert await migrations.run_migrations(app_engine) == migrations.LATEST_VERSION

    async with async_session() as s:
        rows = (await s.execute(
            select(PositionEval.eval_cp, PositionEval.eval_mate).where(PositionEval.position_id == mated_id)
        )).all()
        assert rows and all(r == (10000, None) for r in rows)  # black to move = black mated
        assert (await s.get(Game, mate_gid)).analyzed_at is not None  # type: ignore[union-attr]
    assert await _snapshot(mate_gid) == expected_mate
    assert await _snapshot(other_gid) == expected_other


async def test_step2_resets_game_that_still_lacks_evals(session: AsyncSession) -> None:
    player = await make_player(session)
    game = await make_game(session, player, ["e4"], analyzed=True)
    await session.commit()
    summary = await _run_step(migrations._step2_fix_mate_sign_and_reclassify)
    assert "1 reset" in summary
    async with async_session() as s:
        assert (await s.get(Game, game.id)).analyzed_at is None  # type: ignore[union-attr]


# --- step 3 --------------------------------------------------------------------

# Bishop takes knight, queen takes back: two >100cp swings, three positions.
_BISHOP_TRADE = ["d4", "Nf6", "Bg5", "e6", "Bxf6", "Qxf6"]
# One >100cp swing at the end: two positions.
_ONE_CAPTURE = ["Nf3", "d5", "Ne5", "f6", "Nd3", "e5", "Nc5", "Bxc5"]


async def _drop_deep_evals(gid: uuid.UUID, plies: set[int] | None = None) -> None:
    """Delete the deep-pass rows of a game's positions (all, or only the
    after-positions of ``plies`` and their before-positions)."""
    async with async_session() as s:
        moves = (await s.execute(select(GameMove).where(GameMove.game_id == gid))).scalars().all()
        pos_ids: set[uuid.UUID] = set()
        for m in moves:
            if plies is None or m.ply in plies:
                pos_ids |= {m.position_before_id, m.position_after_id}
        await s.execute(
            PositionEval.__table__.delete().where(
                PositionEval.position_id.in_(pos_ids),
                PositionEval.depth > settings.inventory_depth,
            )
        )
        await s.commit()


async def test_step3_resets_only_games_whose_deep_pass_did_not_run(session: AsyncSession) -> None:
    broken = await _analyze(session, RUY_EXCHANGE)     # 3 swing positions, deep rows removed
    healthy = await _analyze(session, _BISHOP_TRADE)   # 3 swing positions, deep rows kept
    mate = await _analyze(session, SCHOLARS_MATE)      # mated position is never searched deep
    small = await _analyze(session, _ONE_CAPTURE)      # only 2 swing positions without deep rows
    await _drop_deep_evals(broken)
    await _drop_deep_evals(small)
    healthy_before = await _snapshot(healthy)

    summary = await _run_step(migrations._step3_reset_games_without_deep_pass)
    assert summary.startswith("1 game(s)")

    async with async_session() as s:
        assert (await s.get(Game, broken)).analyzed_at is None  # type: ignore[union-attr]
        for gid in (healthy, mate, small):
            assert (await s.get(Game, gid)).analyzed_at is not None  # type: ignore[union-attr]
        moves = (await s.execute(select(GameMove).where(GameMove.game_id == broken))).scalars().all()
        assert all(m.classification is None for m in moves)
        # The inventory evals stay as cache for the re-run.
        n_inventory = (await s.execute(
            select(func.count()).select_from(PositionEval)
            .where(PositionEval.position_id.in_([m.position_after_id for m in moves]))
        )).scalar_one()
        assert n_inventory >= len(moves)
    assert await _snapshot(healthy) == healthy_before


async def test_step3_reset_game_gets_its_deep_pass_on_reanalysis(session: AsyncSession) -> None:
    gid = await _analyze(session, RUY_EXCHANGE)
    await _drop_deep_evals(gid)
    await _run_step(migrations._step3_reset_games_without_deep_pass)

    orch = FakeOrchestrator()
    async with async_session() as s:
        job = ImportJob(player_id=(await s.get(Game, gid)).player_id, status="running")  # type: ignore[union-attr]
        s.add(job)
        await s.commit()
    assert await tasks._analyze_single_game(gid, job.id, None, orch, tasks._Stats(), JobState())
    # Only the deep pass ran: every inventory eval was a cache hit.
    assert orch.calls and all(depth == settings.deep_depth for _, depth in orch.calls)
    # And afterwards the game is no longer a step-3 candidate.
    summary = await _run_step(migrations._step3_reset_games_without_deep_pass)
    assert summary.startswith("0 game(s)")


# --- step 4 --------------------------------------------------------------------

async def _tb_row(session: AsyncSession, fen: str, cp: int | None, mate: int | None, engine: str = "lichess-tablebase") -> uuid.UUID:
    pos = Position(fen_key=fen, material=0)
    session.add(pos)
    await session.flush()
    row = PositionEval(
        position_id=pos.id, engine=engine, depth=254, eval_cp=cp, eval_mate=mate,
        best_move_uci="", pv="", computed_at=datetime.now(timezone.utc),
    )
    session.add(row)
    await session.flush()
    return row.id


async def test_step4_corrects_stored_tablebase_scores(session: AsyncSession) -> None:
    rows = {
        # 7 pieces, no dtm: the old probe stored "mate in 1" for the winner.
        "no_dtm_white": await _tb_row(session, "8/8/4k3/8/2p5/1pP5/1P1R4/4K3 w - -", None, 1),
        "no_dtm_black": await _tb_row(session, "8/8/4k3/8/2p5/1pP5/1P1R4/4K3 b - -", None, 1),
        # Checkmated (dtm 0, falsy): stored as mate in 1 for the winner.
        "checkmate": await _tb_row(session, "k7/1Q6/1K6/8/8/8/8/8 b - -", None, 1),
        # A real dtm, in plies.
        "dtm_plies": await _tb_row(session, "8/8/8/8/8/2k5/8/K1Q5 w - -", None, 7),
        "dtm_loss": await _tb_row(session, "8/8/8/8/8/2k5/8/K1Q5 b - -", None, 8),
        # A real mate in 1 (dtm 1 ply).
        "mate_in_1": await _tb_row(session, "k7/8/1K6/8/8/8/8/2Q5 w - -", None, 1),
        # Forced move, eval copied from the position after it, where black
        # mates in 1: a real mate for black although white is to move.
        "forced_copy": await _tb_row(session, "8/5k2/8/8/8/7r/4q3/2K5 w - -", None, -1),
        "draw": await _tb_row(session, "8/8/8/8/8/2k5/8/K7 w - -", 0, None),
        "stockfish": await _tb_row(session, "8/8/8/8/8/2k5/8/K1Q5 w - -".replace("K1Q5", "K2Q4"), None, 7, engine="stockfish-18"),
    }
    await session.commit()

    summary = await _run_step(migrations._step4_fix_tablebase_scores_and_reclassify)
    assert summary.startswith("5 tablebase eval(s) corrected")

    async with async_session() as s:
        got = {
            name: tuple((await s.execute(
                select(PositionEval.eval_cp, PositionEval.eval_mate).where(PositionEval.id == rid)
            )).one())
            for name, rid in rows.items()
        }
    assert got == {
        "no_dtm_white": (8000, None),
        "no_dtm_black": (8000, None),     # value is white-POV: white wins
        "checkmate": (10000, None),
        "dtm_plies": (None, 4),
        "dtm_loss": (None, 4),
        "mate_in_1": (None, 1),
        "forced_copy": (None, -1),
        "draw": (0, None),
        "stockfish": (None, 7),
    }


async def test_step4_matches_live_classification(session: AsyncSession) -> None:
    mate_gid = await _analyze(session, SCHOLARS_MATE)
    other_gid = await _analyze(session, RUY_EXCHANGE)
    expected_mate = await _snapshot(mate_gid)
    expected_other = await _snapshot(other_gid)

    async with async_session() as s:
        await s.execute(update(GameMove).values(classification="good", cp_loss=1, phase="endgame"))
        await s.commit()
    async with app_engine.begin() as conn:
        await conn.execute(text("PRAGMA user_version = 3"))
    assert await migrations.run_migrations(app_engine) == migrations.LATEST_VERSION

    assert await _snapshot(mate_gid) == expected_mate
    assert await _snapshot(other_gid) == expected_other


# --- steps 7-9 (indexes, unique evals, stored accuracy) ---------------------------

_NEW_INDEXES = (
    "ix_games_player_played", "ix_games_player_analyzed", "ix_game_moves_position_after",
    "ux_position_evals_pos_engine_depth",
)


async def _accuracy(gid: uuid.UUID) -> dict[str, object]:
    async with async_session() as s:
        row = (await s.execute(
            select(*[getattr(Game, c) for c in ACCURACY_COLUMNS], Game.analyzed_at)
            .where(Game.id == gid)
        )).one()
    return {**dict(zip(ACCURACY_COLUMNS, row[:-1])), "analyzed": row[-1] is not None}


async def _accuracy_from_moves(gid: uuid.UUID) -> dict[str, float | None]:
    async with async_session() as s:
        moves = (await s.execute(
            select(GameMove).where(GameMove.game_id == gid).order_by(GameMove.ply)
        )).scalars().all()
    return game_accuracy_values(moves)


async def _index_names() -> set[str]:
    async with app_engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ))).scalars().all()
    return set(rows)


async def test_live_analysis_stores_accuracy_per_colour(session: AsyncSession) -> None:
    gid = await _analyze(session, RUY_EXCHANGE)
    stored = await _accuracy(gid)
    assert stored["analyzed"]
    expected = await _accuracy_from_moves(gid)
    assert all(v is not None for v in expected.values())
    assert {c: stored[c] for c in ACCURACY_COLUMNS} == expected


async def test_reset_game_loses_its_accuracy(session: AsyncSession) -> None:
    gid = await _analyze(session, RUY_EXCHANGE)
    assert (await _accuracy(gid))["white_accuracy"] is not None
    async with app_engine.begin() as conn:
        await migrations._reset_games(conn, [gid])
    stored = await _accuracy(gid)
    assert not stored["analyzed"]
    assert all(stored[c] is None for c in ACCURACY_COLUMNS)


async def test_migration_from_a_pre_round4_database(session: AsyncSession) -> None:
    """A database from before steps 7-9 (no accuracy columns, no new
    indexes, duplicate eval rows) goes through every step from version 0:
    steps 1-4 run without the accuracy columns (step 1 resets a game), step
    8 keeps the newest of each duplicate group, step 9 stores the accuracy
    of the analysed game only."""
    kept = await _analyze(session, RUY_EXCHANGE)
    reset = await _analyze(session, SCHOLARS_MATE)
    expected = await _accuracy(kept)

    # A position only the second game has loses its evals: step 1 resets it.
    lost_fen = _keys(SCHOLARS_MATE)[-1]
    async with async_session() as s:
        lost_id = (await s.execute(select(Position.id).where(Position.fen_key == lost_fen))).scalar_one()
        await s.execute(PositionEval.__table__.delete().where(PositionEval.position_id == lost_id))
        await s.commit()

    async with app_engine.begin() as conn:
        for name in _NEW_INDEXES:
            await conn.execute(text(f"DROP INDEX {name}"))
        for col in ACCURACY_COLUMNS:
            await conn.execute(text(f"ALTER TABLE games DROP COLUMN {col}"))
        # An older, worse duplicate of one of the first game's eval rows.
        newest = (await conn.execute(text(
            "SELECT position_id, engine, depth, eval_cp, best_move_uci, pv, computed_at "
            "FROM position_evals ORDER BY computed_at DESC LIMIT 1"
        ))).one()
        await conn.execute(text(
            "INSERT INTO position_evals (id, position_id, engine, depth, eval_cp, eval_mate, "
            "best_move_uci, pv, nodes, computed_at) VALUES (:id, :p, :e, :d, :cp, NULL, "
            "'a1a2', '', 1, '2000-01-01 00:00:00.000000')"
        ), {"id": uuid.uuid4().hex, "p": newest.position_id, "e": newest.engine,
            "d": newest.depth, "cp": (newest.eval_cp or 0) - 500})
        await conn.execute(text("PRAGMA user_version = 0"))

    assert await migrations.run_migrations(app_engine) == migrations.LATEST_VERSION

    assert set(_NEW_INDEXES) <= await _index_names()
    async with app_engine.connect() as conn:
        groups = (await conn.execute(text(
            "SELECT count(*) FROM (SELECT 1 FROM position_evals "
            "GROUP BY position_id, engine, depth HAVING count(*) > 1)"
        ))).scalar_one()
        survivor = (await conn.execute(text(
            "SELECT best_move_uci, eval_cp FROM position_evals "
            "WHERE position_id = :p AND engine = :e AND depth = :d"
        ), {"p": newest.position_id, "e": newest.engine, "d": newest.depth})).one()
    assert groups == 0
    assert tuple(survivor) == (newest.best_move_uci, newest.eval_cp)

    assert await _accuracy(kept) == expected
    stored_reset = await _accuracy(reset)
    assert not stored_reset["analyzed"]
    assert all(stored_reset[c] is None for c in ACCURACY_COLUMNS)


async def test_step8_keeps_a_scored_row_over_a_newer_empty_one(file_engine: AsyncEngine) -> None:
    async with file_engine.begin() as conn:
        await conn.execute(text("DROP INDEX ux_position_evals_pos_engine_depth"))
        pos = uuid.uuid4()
        await conn.execute(insert(Position).values(id=pos, fen_key="k", material=0))
        for cp, when in ((35, datetime(2026, 1, 1, tzinfo=timezone.utc)),
                         (None, datetime(2026, 2, 1, tzinfo=timezone.utc))):
            await conn.execute(insert(PositionEval).values(
                position_id=pos, engine="stockfish-18", depth=14, eval_cp=cp,
                best_move_uci="", pv="", computed_at=when,
            ))
        summary = await migrations._step8_dedupe_position_evals(conn)
        rows = (await conn.execute(select(PositionEval.eval_cp))).scalars().all()
    assert summary.startswith("1 ")
    assert rows == [35]


async def test_new_steps_are_noops_on_a_fresh_database(file_engine: AsyncEngine) -> None:
    async with file_engine.begin() as conn:
        assert await migrations._step7_add_query_indexes(conn) == "3 index(es) ensured"
        assert (await migrations._step8_dedupe_position_evals(conn)).startswith("0 ")
        assert await migrations._step9_store_game_accuracy(conn) == (
            "0 column(s) added, accuracy stored for 0 game(s)"
        )



# --- steps 12-14 (motifs re-detected, notes and bookmarks, practice attempts) ----

async def test_step12_replaces_stored_motifs_and_changes_nothing_else(session: AsyncSession) -> None:
    gid = await _analyze(session, RUY_EXCHANGE)
    before = await _snapshot(gid)
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None
        game.notes, game.is_bookmarked = "keep me", True
        user_move = (await s.execute(
            select(GameMove.id).where(GameMove.game_id == gid, GameMove.is_user_move.is_(True))
        )).scalars().first()
        # A motif the old detector could have written; the current one doesn't.
        s.add(MoveTactic(game_move_id=user_move, motif="discovered_attack"))
        await s.commit()

    summary = await _run_step(migrations._step12_redetect_motifs)
    assert "0 move(s) changed, 0 reset" in summary
    async with async_session() as s:
        motifs = (await s.execute(
            select(MoveTactic.motif).join(GameMove, GameMove.id == MoveTactic.game_move_id)
            .where(GameMove.game_id == gid)
        )).scalars().all()
        game = await s.get(Game, gid)
    assert "discovered_attack" not in motifs
    assert await _snapshot(gid) == before
    assert game is not None and game.analyzed_at is not None
    assert (game.notes, game.is_bookmarked) == ("keep me", True)


async def test_step13_adds_note_and_bookmark_columns_to_an_older_database(
    session: AsyncSession,
) -> None:
    player = await make_player(session)
    game = await make_game(session, player, ["e4"])
    await session.commit()
    async with app_engine.begin() as conn:
        await conn.execute(text("DROP INDEX ix_games_player_bookmarked"))
        await conn.execute(text("ALTER TABLE games DROP COLUMN notes"))
        await conn.execute(text("ALTER TABLE games DROP COLUMN is_bookmarked"))
    assert await _run_step(migrations._step13_add_game_notes_and_bookmarks) == (
        "2 column(s) added, 1 index ensured"
    )
    assert "ix_games_player_bookmarked" in await _index_names()
    async with async_session() as s:
        stored = await s.get(Game, game.id)
    assert stored is not None and stored.notes is None and stored.is_bookmarked is False
    # Run again (a database created after the change): nothing to add.
    assert (await _run_step(migrations._step13_add_game_notes_and_bookmarks)).startswith("0 column(s)")


async def test_step14_creates_the_practice_table(session: AsyncSession) -> None:
    async with app_engine.begin() as conn:
        await conn.execute(text("DROP TABLE practice_attempts"))
    assert await _run_step(migrations._step14_add_practice_attempts_table) == "table created"
    names = await _index_names()
    assert {"ix_practice_attempts_player_fen", "ix_practice_attempts_game_ply"} <= names
    assert await _run_step(migrations._step14_add_practice_attempts_table) == "table already present"


async def test_reset_keeps_note_and_bookmark(session: AsyncSession) -> None:
    gid = await _analyze(session, RUY_EXCHANGE)
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None
        game.notes, game.is_bookmarked = "a note", True
        await s.commit()
    async with app_engine.begin() as conn:
        await migrations._reset_games(conn, [gid])
    async with async_session() as s:
        game = await s.get(Game, gid)
    assert game is not None and game.analyzed_at is None
    assert (game.notes, game.is_bookmarked) == ("a note", True)

    # And the re-analysis that follows leaves them too.
    async with async_session() as s:
        job = ImportJob(player_id=game.player_id, status="running")
        s.add(job)
        await s.commit()
    assert await tasks._analyze_single_game(
        gid, job.id, None, FakeOrchestrator(), tasks._Stats(), JobState()
    )
    async with async_session() as s:
        game = await s.get(Game, gid)
    assert game is not None and game.analyzed_at is not None
    assert (game.notes, game.is_bookmarked) == ("a note", True)


async def test_steps_12_to_14_are_noops_on_a_fresh_database(file_engine: AsyncEngine) -> None:
    async with file_engine.begin() as conn:
        assert (await migrations._step12_redetect_motifs(conn)).startswith("0 game(s)")
        assert await migrations._step13_add_game_notes_and_bookmarks(conn) == (
            "0 column(s) added, 1 index ensured"
        )
        assert await migrations._step14_add_practice_attempts_table(conn) == "table already present"


# --- step 19 (what a game's analysis was made with) ------------------------------

_STEP19_DROPPED = (
    "analysis_engine", "analysis_inventory_depth", "analysis_deep_depth",
    "analysis_deep_nodes", "analysis_deep_max_positions", "analysis_deep_wanted",
)


async def test_step19_reads_engine_and_inventory_depth_on_an_older_database(
    session: AsyncSession,
) -> None:
    gid = await _analyze(session, RUY_EXCHANGE)
    player = await make_player(session, username="unanalysed")
    open_game = await make_game(session, player, ["d4"])
    await session.commit()
    async with async_session() as s:
        game = await s.get(Game, gid)
        assert game is not None
        game.notes = "keep"
        # A newer engine searched one position deeper: most evals stay 18's.
        first_move = (await s.execute(
            select(GameMove).where(GameMove.game_id == gid).order_by(GameMove.ply)
        )).scalars().first()
        assert first_move is not None
        s.add(PositionEval(position_id=first_move.position_after_id, engine="stockfish-19",
                           depth=30, eval_cp=10, best_move_uci="e7e5", pv="e7e5"))
        await s.commit()
    before = await _snapshot(gid)
    # As before this version: none of the columns exist.
    async with app_engine.begin() as conn:
        for name in _STEP19_DROPPED:
            await conn.execute(text(f"ALTER TABLE games DROP COLUMN {name}"))
        await conn.execute(text("ALTER TABLE import_jobs DROP COLUMN kind"))

    assert await _run_step(migrations._step19_record_analysis_settings) == (
        "7 column(s) added, 1 game(s) filled, earlier defaults kept: deep_depth, deep_nodes"
    )
    # The games were analysed with the earlier defaults: they stay the setting.
    async with async_session() as s:
        saved = await app_settings.load_stored(s)
    assert saved == {"deep_depth": 25, "deep_nodes": 2_000_000}
    async with async_session() as s:
        game = await s.get(Game, gid)
        other = await s.get(Game, open_game.id)
        job_kinds = (await s.execute(select(ImportJob.kind))).scalars().all()
    assert game is not None and other is not None
    assert game.analysis_engine == "stockfish-18"
    assert game.analysis_inventory_depth == settings.inventory_depth
    # The deep-pass settings are not visible in the evals: not known.
    assert game.analysis_deep_depth is None and game.analysis_deep_nodes is None
    assert game.analysis_deep_max_positions is None and game.analysis_deep_wanted is None
    assert other.analysis_engine is None and other.analysis_inventory_depth is None
    assert set(job_kinds) == {None}
    assert game.notes == "keep" and await _snapshot(gid) == before
    # Run again (or on a database created after the change): nothing to do.
    assert await _run_step(migrations._step19_record_analysis_settings) == (
        "0 column(s) added, 0 game(s) filled"
    )


async def test_step19_is_a_noop_on_a_fresh_database(file_engine: AsyncEngine) -> None:
    async with file_engine.begin() as conn:
        assert await migrations._step19_record_analysis_settings(conn) == (
            "0 column(s) added, 0 game(s) filled"
        )


async def test_all_steps_run_on_an_empty_database_up_to_22(file_engine: AsyncEngine) -> None:
    assert migrations.LATEST_VERSION == 22
    assert await migrations.run_migrations(file_engine) == 22


async def test_step19_keeps_a_saved_value_and_leaves_a_new_database_alone(
    session: AsyncSession,
) -> None:
    # No analysed games: nothing to keep, the new defaults apply.
    assert "earlier defaults" not in await _run_step(migrations._step19_record_analysis_settings)
    await _analyze(session, ["e4", "e5"])
    async with async_session() as s:
        await app_settings.save(s, {"deep_depth": 20})
    summary = await _run_step(migrations._step19_record_analysis_settings)
    assert summary.endswith("earlier defaults kept: deep_nodes")
    async with async_session() as s:
        assert await app_settings.load_stored(s) == {"deep_depth": 20, "deep_nodes": 2_000_000}
