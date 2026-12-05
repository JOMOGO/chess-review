"""Practice mode (``analytics/practice.py``, ``api/practice.py``): which
positions qualify, the repetition schedule, the move check (stored best
move, the interactive engine faked) and the stored attempts."""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import chess
import chess.engine
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import migrations
from chess_review.analytics import practice
from chess_review.analytics.practice import Filters, practice_candidates, practice_queue, schedule
from chess_review.api import practice as practice_api
from chess_review.db import engine as app_engine
from chess_review.models import Game, GameMove, MoveTactic, Player, PositionEval, PracticeAttempt

from conftest import make_game, make_player

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
ITALIAN = ["e4", "e5", "Nf3", "Nc6"]


async def _error_game(
    session: AsyncSession,
    player: Player,
    sans: list[str],
    *,
    ply: int,
    best: str,
    pv: str | None = None,
    user_color: str = "white",
    classification: str = "mistake",
    cp_loss: int = 150,
    user_before: int = 0,
    user_after: int = -150,
    phase: str = "opening",
    played_at: datetime | None = None,
    opening_name: str | None = None,
    motif: str | None = None,
) -> Game:
    """An analysed game whose move at ``ply`` is graded ``classification``,
    with the stored best move ``best`` in the position before it. The evals
    are given from the user's side."""
    game = await make_game(
        session, player, sans, user_color=user_color, analyzed=True,
        played_at=played_at or datetime(2026, 1, 1, tzinfo=timezone.utc),
        opening_name=opening_name,
    )
    sign = 1 if user_color == "white" else -1
    moves = (await session.execute(
        select(GameMove).where(GameMove.game_id == game.id).order_by(GameMove.ply)
    )).scalars().all()
    for m in moves:
        m.classification, m.cp_loss, m.phase = "best", 0, phase
        m.eval_before_cp = m.eval_after_cp = 0
    err = moves[ply - 1]
    err.classification, err.cp_loss = classification, cp_loss
    err.eval_before_cp, err.eval_after_cp = sign * user_before, sign * user_after
    stored = (await session.execute(
        select(PositionEval.id).where(PositionEval.position_id == err.position_before_id)
    )).first()
    if stored is None:  # a position shared with an earlier game has its eval already
        session.add(PositionEval(
            position_id=err.position_before_id, engine="stockfish-18", depth=20,
            eval_cp=sign * user_before, eval_mate=None, best_move_uci=best, pv=pv or best,
            computed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ))
    if motif:
        session.add(MoveTactic(game_move_id=err.id, motif=motif))
    await session.flush()
    return game


# --- which positions -----------------------------------------------------------------

async def test_candidates_keep_real_errors_and_skip_the_rest(session: AsyncSession) -> None:
    player = await make_player(session)
    kept = await _error_game(session, player, ITALIAN, ply=3, best="d2d4", pv="d2d4 e5d4 d1d4")
    # Hardly better than what was played.
    await _error_game(session, player, ["d4", "d5", "c4"], ply=3, best="g1f3", cp_loss=60)
    # Already lost before the move.
    await _error_game(session, player, ["c4", "e5", "Nc3"], ply=3, best="g1f3",
                      user_before=-400, user_after=-700, cp_loss=300)
    # Still clearly winning after it.
    await _error_game(session, player, ["Nf3", "d5", "g3"], ply=3, best="d2d4",
                      user_before=600, user_after=350, cp_loss=250)
    # The stored best move is the move played.
    await _error_game(session, player, ["e4", "c5", "Nf3"], ply=3, best="g1f3")
    # The stored best move is not legal there.
    await _error_game(session, player, ["e4", "e6", "d4"], ply=3, best="e1e8")
    # An inaccuracy is not practised.
    await _error_game(session, player, ["b3", "e5", "Bb2"], ply=3, best="c2c4",
                      classification="inaccuracy")
    # The opponent's error (ply 2) is not yours.
    await _error_game(session, player, ["g3", "f5", "Bg2"], ply=2, best="g8f6")
    await session.commit()

    cands = await practice_candidates(session, player.id, Filters())
    assert [(c.game_id, c.ply) for c in cands] == [(kept.id, 3)]
    (c,) = cands
    assert (c.best_uci, c.played_uci, c.user_color) == ("d2d4", "g1f3", "white")


async def test_a_position_from_several_games_is_one_puzzle(session: AsyncSession) -> None:
    player = await make_player(session)
    old = await _error_game(session, player, ITALIAN, ply=3, best="d2d4",
                            played_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    new = await _error_game(session, player, ITALIAN, ply=3, best="d2d4",
                            played_at=datetime(2026, 2, 1, tzinfo=timezone.utc))
    await session.commit()
    cands = await practice_candidates(session, player.id, Filters())
    assert [c.game_id for c in cands] == [new.id]
    assert old.id != new.id


async def test_filters(session: AsyncSession) -> None:
    player = await make_player(session)
    fork = await _error_game(session, player, ITALIAN, ply=3, best="d2d4", motif="fork",
                             opening_name="Italian Game")
    late = await _error_game(session, player, ["d4", "d5", "Nf3", "Nf6", "e3"], ply=5,
                             best="c2c4", phase="middlegame",
                             played_at=datetime.now(timezone.utc) - timedelta(days=2))
    black = await _error_game(session, player, ["e4", "c5", "Nf3", "Nc6"], ply=4, best="d7d6",
                              user_color="black", user_before=0, user_after=-150)
    await session.commit()

    async def ids(**kw: object) -> set[uuid.UUID]:
        return {c.game_id for c in await practice_candidates(session, player.id, Filters(**kw))}  # type: ignore[arg-type]

    assert await ids() == {fork.id, late.id, black.id}
    assert await ids(motif="fork") == {fork.id}
    assert await ids(phase="middlegame") == {late.id}
    assert await ids(opening="Italian Game") == {fork.id}
    assert await ids(color="black") == {black.id}
    assert await ids(since=datetime.now(timezone.utc) - timedelta(days=7)) == {late.id}


# --- repetition schedule -------------------------------------------------------------

def test_schedule_rule() -> None:
    assert schedule([]).status == "new" and schedule([]).due_at is None
    wrong = schedule([(NOW, False)])
    assert (wrong.status, wrong.due_at) == ("again", NOW + timedelta(minutes=10))
    one = schedule([(NOW, True)])
    assert (one.status, one.due_at) == ("review", NOW + timedelta(days=1))
    two = schedule([(NOW - timedelta(days=2), True), (NOW, True)])
    assert two.due_at == NOW + timedelta(days=3)
    three = schedule([(NOW - timedelta(days=9), True), (NOW - timedelta(days=4), True), (NOW, True)])
    assert three.due_at == NOW + timedelta(days=9)
    # A miss resets the streak.
    reset = schedule([(NOW - timedelta(days=9), True), (NOW - timedelta(days=4), False), (NOW, True)])
    assert reset.due_at == NOW + timedelta(days=1)
    long = schedule([(NOW - timedelta(days=i), True) for i in range(10)])
    assert long.due_at == NOW + timedelta(days=90)


async def test_queue_order_and_counts(session: AsyncSession) -> None:
    player = await make_player(session)
    again = await _error_game(session, player, ITALIAN, ply=3, best="d2d4",
                              played_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    review = await _error_game(session, player, ["d4", "d5", "c4"], ply=3, best="b1c3",
                               played_at=datetime(2026, 1, 2, tzinfo=timezone.utc))
    later = await _error_game(session, player, ["c4", "e5", "g3"], ply=3, best="b1c3",
                              played_at=datetime(2026, 1, 3, tzinfo=timezone.utc))
    fresh = await _error_game(session, player, ["Nf3", "d5", "g3"], ply=3, best="d2d4",
                              played_at=datetime(2026, 1, 4, tzinfo=timezone.utc))
    await session.commit()
    cands = {c.game_id: c for c in await practice_candidates(session, player.id, Filters())}
    for game, at, correct in (
        (again, NOW - timedelta(hours=1), False),
        (review, NOW - timedelta(days=2), True),
        (later, NOW - timedelta(hours=1), True),
    ):
        session.add(PracticeAttempt(
            player_id=player.id, game_id=game.id, ply=3, fen_key=cands[game.id].fen_key,
            correct=correct, tries=1 if correct else 3, solved=correct, hint_used=False,
            attempted_at=at,
        ))
    await session.commit()

    out = await practice_queue(session, player.id, Filters(), now=NOW)
    assert [i["game_id"] for i in out["items"]] == [str(again.id), str(fresh.id), str(review.id)]
    assert [i["status"] for i in out["items"]] == ["again", "new", "review"]
    assert (out["total"], out["due"], out["new"]) == (4, 3, 1)
    assert out["next_due_at"] == (NOW - timedelta(hours=1) + timedelta(days=1)).isoformat()

    item = out["items"][0]
    assert item["fen"] == cands[again.id].fen_key + " 0 2"
    assert item["last_move"] == {"uci": "e7e5", "san": "e5"}
    assert item["best"]["san"] == "d4" and item["best"]["piece"] == "pawn"
    assert item["best"]["from_square"] == "d2"
    assert item["played"]["san"] == "Nf3" and item["played"]["cp_loss"] == 150


async def test_line_is_given_in_san_and_stops_at_an_illegal_move(session: AsyncSession) -> None:
    player = await make_player(session)
    await _error_game(session, player, ITALIAN, ply=3, best="d2d4", pv="d2d4 e5d4 a1a8 d1d4")
    await session.commit()
    (item,) = (await practice_queue(session, player.id, Filters(), now=NOW))["items"]
    assert item["best"]["line_san"] == ["d4", "exd4"]


# --- the move check ------------------------------------------------------------------

class _FakeEngine:
    """The interactive engine: a fixed White-POV score per position."""

    def __init__(self, scores: dict[str, int]) -> None:
        self.available = True
        self.scores = scores
        self.calls: list[str] = []

    async def analyse_interactive(
        self, board: chess.Board, depth: int, multipv: int, *, reduced: bool = False,
    ) -> list[chess.engine.InfoDict]:
        self.calls.append(board.board_fen())
        cp = self.scores.get(board.board_fen(), 0)
        return [{"depth": depth, "score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE)}]


def _after(sans: list[str], extra: str) -> str:
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    board.push_san(extra)
    return board.board_fen()


def _app(sf: object | None, busy: bool = False) -> FastAPI:
    app = FastAPI()
    app.include_router(practice_api.router, prefix="/api")
    app.state.sf_pool = sf
    app.state.task_manager = SimpleNamespace(has_active_jobs=lambda: busy)
    return app


@pytest.fixture
async def setup(app_db: None) -> AsyncIterator[tuple[Player, Game]]:
    from chess_review.db import async_session
    async with async_session() as s:
        player = await make_player(s)
        game = await _error_game(s, player, ITALIAN[:2] + ["Nc3", "Nc6"], ply=3, best="g1f3",
                                 pv="g1f3 b8c6")
        await s.commit()
        yield player, game


async def _check(app: FastAPI, game: Game, move: str) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        return await c.post("/api/practice/check", json={"game_id": str(game.id), "ply": 3, "move": move})


async def test_stored_best_move_is_right_without_an_engine(setup: tuple[Player, Game]) -> None:
    _, game = setup
    body = (await _check(_app(None), game, "g1f3")).json()
    assert body["correct"] is True and body["verdict"] == "best" and body["judged_by"] == "stored"
    assert body["move_san"] == "Nf3"


async def test_other_move_without_engine_or_while_busy_only_the_stored_move_counts(
    setup: tuple[Player, Game],
) -> None:
    _, game = setup
    body = (await _check(_app(None), game, "d2d4")).json()
    assert body["correct"] is False and body["engine_note"] == practice_api.NO_ENGINE_NOTE
    engine = _FakeEngine({})
    body = (await _check(_app(engine, busy=True), game, "d2d4")).json()
    assert body["correct"] is False and body["engine_note"] == practice_api.BUSY_NOTE
    assert engine.calls == []


async def test_engine_accepts_a_nearly_as_good_move_and_refuses_a_worse_one(
    setup: tuple[Player, Game],
) -> None:
    _, game = setup
    start = ["e4", "e5"]
    engine = _FakeEngine({
        _after(start, "Nf3"): 40,    # the stored best move
        _after(start, "Bc4"): 25,    # 15 cp worse: good
        _after(start, "Qh5"): -160,  # 200 cp worse
    })
    body = (await _check(_app(engine), game, "f1c4")).json()
    assert (body["correct"], body["verdict"], body["judged_by"], body["loss_cp"]) == (
        True, "alternative", "engine", 15,
    )
    body = (await _check(_app(engine), game, "d1h5")).json()
    assert (body["correct"], body["verdict"], body["loss_cp"]) == (False, "wrong", 200)


async def test_check_refuses_an_illegal_move_and_an_unknown_ply(setup: tuple[Player, Game]) -> None:
    _, game = setup
    assert (await _check(_app(None), game, "e1e8")).status_code == 422
    assert (await _check(_app(None), game, "nonsense")).status_code == 422
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(None)), base_url="http://t") as c:
        resp = await c.post("/api/practice/check", json={"game_id": str(game.id), "ply": 99, "move": "e2e4"})
    assert resp.status_code == 404


async def test_a_mating_move_is_always_right(session: AsyncSession) -> None:
    from chess_review.analytics.practice import judge_move
    board = chess.Board("6k1/5ppp/8/8/8/8/8/K2R3R w - - 0 1")
    best = board.parse_uci("a1b1")  # some other stored move
    out = await judge_move(board, board.parse_uci("d1d8"), best, None, engine_ok=False, engine_note="x")
    assert out["correct"] is True and out["verdict"] == "mate"


# --- attempts ------------------------------------------------------------------------

async def test_attempts_are_stored_and_survive_a_reset(setup: tuple[Player, Game]) -> None:
    player, game = setup
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(None)), base_url="http://t") as c:
        resp = await c.post(f"/api/players/{player.id}/practice/attempts", json={
            "game_id": str(game.id), "ply": 3, "correct": False, "tries": 3,
            "solved": False, "hint_used": True,
        })
        assert resp.status_code == 200, resp.text
        progress = (await c.get(f"/api/players/{player.id}/practice/progress")).json()
        assert (progress["positions"], progress["attempts"], progress["correct"]) == (1, 1, 0)
        assert progress["by_phase"] == [{"phase": "opening", "attempts": 1, "correct": 0, "share": 0.0}]

        # Someone else's player id: not found.
        other = uuid.uuid4()
        resp = await c.post(f"/api/players/{other}/practice/attempts", json={
            "game_id": str(game.id), "ply": 3, "correct": True, "tries": 1, "solved": True,
        })
        assert resp.status_code == 404

    from chess_review.db import async_session
    async with async_session() as s:
        (attempt,) = (await s.execute(select(PracticeAttempt))).scalars().all()
        before = (await s.execute(
            select(GameMove).where(GameMove.game_id == game.id, GameMove.ply == 3)
        )).scalar_one()
    # A reset by a migration updates the move rows in place: the attempt
    # still names the same game, ply and position.
    async with app_engine.begin() as conn:
        await migrations._reset_games(conn, [game.id])
    async with async_session() as s:
        after = (await s.execute(
            select(GameMove).where(GameMove.game_id == game.id, GameMove.ply == 3)
        )).scalar_one()
        assert after.id == before.id and after.position_before_id == before.position_before_id
        from chess_review.models import Position
        fen = (await s.execute(
            select(Position.fen_key).where(Position.id == after.position_before_id)
        )).scalar_one()
    assert attempt.fen_key == fen and attempt.hint_used is True


async def test_queue_endpoint_reports_the_engine_state(setup: tuple[Player, Game]) -> None:
    player, game = setup
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(None)), base_url="http://t") as c:
        body = (await c.get(f"/api/players/{player.id}/practice", params={"motif": "fork"})).json()
        assert body["total"] == 0 and body["engine_check"] is False
        body = (await c.get(f"/api/players/{player.id}/practice")).json()
        assert body["total"] == 1 and body["items"][0]["game_id"] == str(game.id)
        assert body["engine_note"] == practice_api.NO_ENGINE_NOTE
        assert (await c.get(f"/api/players/{player.id}/practice", params={"motif": "nope"})).status_code == 422
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(_FakeEngine({}))), base_url="http://t",
    ) as c:
        body = (await c.get(f"/api/players/{player.id}/practice")).json()
        assert body["engine_check"] is True and body["engine_note"] is None


def test_decided_is_from_the_users_side() -> None:
    assert practice.decided(-400, -700, user_white=True)
    assert practice.decided(400, 700, user_white=False)       # Black lost before
    assert practice.decided(-600, -350, user_white=False)     # Black still winning after
    assert not practice.decided(0, -150, user_white=True)


# --- castling in both notations ---------------------------------------------------------
# The Lichess cloud stores castling as king-takes-rook ("e1h1"); the
# engine and the game moves use "e1g1". Both must mean the same move.

ITALIAN_BOTH = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5"]   # White may castle at ply 7
BLACK_CASTLE = ["e4", "e5", "Nf3", "Nf6", "Bc4", "Be7", "d3"]  # Black may castle at ply 8


@pytest.mark.parametrize("stored", ["e1h1", "e1g1"])
async def test_stored_castling_best_move_in_either_notation(session: AsyncSession, stored: str) -> None:
    player = await make_player(session)
    game = await _error_game(session, player, ITALIAN_BOTH + ["d3"], ply=7, best=stored,
                             pv=f"{stored} g8f6 d2d3 e8h8")
    # Castling that was itself played is no puzzle, whichever notation the best move has.
    await _error_game(session, player, ["d4", "d5", "Nf3", "Nf6", "e3", "e6", "Be2", "Be7", "O-O"],
                      ply=9, best="e1h1" if stored == "e1g1" else "e1g1")
    await session.commit()
    (item,) = (await practice_queue(session, player.id, Filters(), now=NOW))["items"]
    assert item["game_id"] == str(game.id)
    assert item["best"]["uci"] == "e1g1" and item["best"]["san"] == "O-O"
    assert item["best"]["from_square"] == "e1" and item["best"]["piece"] == "king"
    assert item["best"]["line_san"] == ["O-O", "Nf6", "d3", "O-O"]
    # The move played in the game, in UCI, for the board's arrow.
    assert item["played"]["uci"] == "d2d3" and item["played"]["san"] == "d3"


async def test_played_castling_stored_as_king_takes_rook(session: AsyncSession) -> None:
    player = await make_player(session)
    game = await _error_game(session, player, BLACK_CASTLE + ["O-O"], ply=8, best="h7h6",
                             user_color="black")
    move = (await session.execute(
        select(GameMove).where(GameMove.game_id == game.id, GameMove.ply == 8)
    )).scalar_one()
    move.uci = "e8h8"
    await session.commit()
    (item,) = (await practice_queue(session, player.id, Filters(), now=NOW))["items"]
    assert item["played"]["uci"] == "e8g8" and item["user_color"] == "black"


@pytest.mark.parametrize("stored", ["e1h1", "e1g1"])
@pytest.mark.parametrize("answer", ["e1h1", "e1g1"])
async def test_check_takes_castling_in_either_notation(app_db: None, stored: str, answer: str) -> None:
    from chess_review.db import async_session
    async with async_session() as s:
        player = await make_player(s)
        game = await _error_game(s, player, ITALIAN_BOTH + ["d3"], ply=7, best=stored)
        await s.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(None)), base_url="http://t") as c:
        resp = await c.post("/api/practice/check", json={"game_id": str(game.id), "ply": 7, "move": answer})
    body = resp.json()
    assert (body["correct"], body["verdict"], body["move_uci"], body["move_san"]) == (
        True, "best", "e1g1", "O-O",
    )
    assert body["best_uci"] == "e1g1"
