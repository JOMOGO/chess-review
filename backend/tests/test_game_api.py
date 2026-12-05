"""Game endpoints: the group filters of the game list, and what ``get_game``
serves for the review page (engine line, accuracy per colour). No
Stockfish."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import chess
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.accuracy import compute_game_accuracy
from chess_review.api import games as games_api
from chess_review.models import EndgameReach, GameMove, MoveTactic, Player, PositionEval
from chess_review.util.fen import fen_key

from conftest import make_game, make_player, store_accuracy

RUY = ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6"]
ITALIAN = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5"]
# The knights go out and back: the position after 1.Nf3 occurs twice.
SHUFFLE = ["Nf3", "Nf6", "Ng1", "Ng8", "Nf3", "Nf6"]


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(games_api.router, prefix="/api")
    return app


@pytest.fixture
async def http(app_db: None) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://test",
    ) as client:
        yield client


def _key_after(sans: list[str]) -> str:
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    return fen_key(board)


async def _ids(http: httpx.AsyncClient, player: Player, **params: str) -> set[str]:
    resp = await http.get(f"/api/players/{player.id}/games", params=params)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == len(body["games"])
    return {g["id"] for g in body["games"]}


# --- list filters -------------------------------------------------------------------------

async def test_endgame_and_motif_filters(http: httpx.AsyncClient, session: AsyncSession) -> None:
    player = await make_player(session)
    a = await make_game(session, player, RUY, analyzed=True)
    b = await make_game(session, player, ITALIAN, analyzed=True)
    c = await make_game(session, player, RUY, analyzed=True, user_color="black")
    session.add(EndgameReach(game_id=a.id, entry_ply=5, bucket="KRvK", user_cp_at_entry=500,
                             converted=True))
    moves = {
        (m.game_id, m.ply): m
        for m in (await session.execute(select(GameMove))).scalars().all()
    }
    # A user move of b with two motifs counts b once; an opponent move of c
    # (ply 1 is white's, c's user is black) doesn't count at all.
    session.add(MoveTactic(game_move_id=moves[(b.id, 1)].id, motif="fork"))
    session.add(MoveTactic(game_move_id=moves[(b.id, 3)].id, motif="fork"))
    session.add(MoveTactic(game_move_id=moves[(c.id, 1)].id, motif="fork"))
    await session.commit()

    assert await _ids(http, player, endgame="KRvK") == {str(a.id)}
    assert await _ids(http, player, endgame="KQvK") == set()
    assert await _ids(http, player, motif="fork") == {str(b.id)}


async def test_position_filter(http: httpx.AsyncClient, session: AsyncSession) -> None:
    player = await make_player(session)
    ruy = await make_game(session, player, RUY)
    italian = await make_game(session, player, ITALIAN)
    shuffle = await make_game(session, player, SHUFFLE)
    await session.commit()

    after_nc6 = _key_after(RUY[:4])
    assert await _ids(http, player, position=after_nc6) == {str(ruy.id), str(italian.id)}
    # A full FEN is accepted too and normalised with fen_key.
    board = chess.Board()
    for san in RUY:
        board.push_san(san)
    assert await _ids(http, player, position=board.fen()) == {str(ruy.id)}
    # A position the game reaches twice still lists the game once.
    resp = await http.get(
        f"/api/players/{player.id}/games", params={"position": _key_after(["Nf3"])},
    )
    assert resp.json()["total"] == 1
    assert resp.json()["games"][0]["id"] == str(shuffle.id)

    bad = await http.get(f"/api/players/{player.id}/games", params={"position": "not a fen"})
    assert bad.status_code == 422


@pytest.mark.parametrize("param,value", [
    ("opp_rating_min", "-1"), ("opp_rating_max", "4001"),
    ("user_rating_min", "-5"), ("user_rating_max", "99999"),
])
async def test_rating_filters_are_bounded(
    http: httpx.AsyncClient, session: AsyncSession, param: str, value: str,
) -> None:
    player = await make_player(session)
    await session.commit()
    resp = await http.get(f"/api/players/{player.id}/games", params={param: value})
    assert resp.status_code == 422


async def test_opening_and_rating_filters_match_a_group(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    """The filters a recommendation link uses: exact opening name + eco +
    colour, opponent rating [min, max), result, analysed only."""
    player = await make_player(session)
    keep = await make_game(session, player, RUY, analyzed=True, opening_name="Ruy Lopez",
                           user_result="loss")
    keep.eco = "C60"
    longer = await make_game(session, player, RUY, analyzed=True,
                             opening_name="Ruy Lopez Morphy Defense")
    longer.eco = "C60"
    unanalyzed = await make_game(session, player, RUY, opening_name="Ruy Lopez")
    unanalyzed.eco = "C60"
    await session.commit()

    assert await _ids(http, player, opening_name="Ruy Lopez", eco="C60", user_color="white",
                      analyzed="true") == {str(keep.id)}
    # make_game rates both sides 1500: inside [1400, 1600), outside [1500+1, ...).
    assert await _ids(http, player, opp_rating_min="1400", opp_rating_max="1600",
                      user_result="loss", analyzed="true") == {str(keep.id)}
    assert await _ids(http, player, opp_rating_min="1600", opp_rating_max="1800") == set()
    del longer, unanalyzed


# --- get_game -----------------------------------------------------------------------------

async def _evals(session: AsyncSession, game_id: object) -> list[GameMove]:
    """Give every move of the game evals (a slow slide for white) and a
    classification."""
    moves = list((await session.execute(
        select(GameMove).where(GameMove.game_id == game_id).order_by(GameMove.ply)
    )).scalars().all())
    cp = 30
    for m in moves:
        m.eval_before_cp = cp
        cp -= 40 if m.ply == 3 else 5
        m.eval_after_cp = cp
        m.cp_loss = abs(m.eval_before_cp - m.eval_after_cp)
        m.classification = "inaccuracy" if m.ply == 3 else "good"
    return moves


async def test_get_game_serves_accuracy_per_colour(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session)
    game = await make_game(session, player, RUY)
    await session.commit()

    resp = await http.get(f"/api/games/{game.id}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["player_id"] == str(player.id)
    # Not analysed: no number, so the page can say so.
    assert body["accuracy"] == {"white": None, "black": None}
    assert body["analyzed_at"] is None

    moves = await _evals(session, game.id)
    game.analyzed_at = datetime.now(timezone.utc)
    await store_accuracy(session, game)
    await session.commit()
    body = (await http.get(f"/api/games/{game.id}")).json()
    user_acc, _, n = compute_game_accuracy(moves)
    assert n == 3
    assert body["accuracy"]["white"] == user_acc  # the user played white
    black_acc, _, _ = compute_game_accuracy(moves, side="black")
    assert body["accuracy"]["black"] == black_acc
    assert body["accuracy"]["white"] < body["accuracy"]["black"]  # white's 40 cp slip
    assert body["analyzed_at"] is not None


async def test_get_game_serves_the_engine_line_in_san(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session)
    game = await make_game(session, player, RUY)
    await session.commit()
    first, second = (await session.execute(
        select(GameMove).where(GameMove.game_id == game.id, GameMove.ply.in_((1, 2)))
        .order_by(GameMove.ply)
    )).scalars().all()
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def row(pos: object, depth: int, best: str, pv: str, age: int,
            engine: str = "stockfish-18") -> PositionEval:
        return PositionEval(position_id=pos, engine=engine, depth=depth, eval_cp=20,
                            eval_mate=None, best_move_uci=best, pv=pv, nodes=1,
                            computed_at=t + timedelta(minutes=age))

    session.add_all([
        # Start position: the deepest row wins; on a tie (one row per engine
        # and depth, so from another source) the newer one.
        row(first.position_before_id, 14, "e2e4", "e2e4 e7e5", 0),
        row(first.position_before_id, 22, "c2c4", "c2c4 e7e5 b1c3", 1, engine="lichess-cloud"),
        row(first.position_before_id, 22, "d2d4", "d2d4 d7d5 c2c4 e7e6 b1c3 g8f6 c1g5", 2),
        # After 1.e4: the line breaks off at an illegal move.
        row(second.position_before_id, 18, "e7e5", "e7e5 g1f3 e5e4 b8c6", 0),
    ])
    await session.commit()

    moves = (await http.get(f"/api/games/{game.id}")).json()["moves"]
    assert moves[0]["best_move_uci"] == "d2d4"
    # Capped at PV_MAX_PLIES.
    assert moves[0]["best_line_san"] == ["d4", "d5", "c4", "e6", "Nc3", "Nf6"]
    assert len(moves[0]["best_line_san"]) == games_api.PV_MAX_PLIES
    # After 1...e5 2.Nf3 the e5 pawn is blocked by the e4 pawn: e5e4 is illegal.
    assert moves[1]["best_line_san"] == ["e5", "Nf3"]
    # No eval for the other positions: no line.
    assert moves[2]["best_line_san"] == []
    assert moves[2]["best_move_uci"] is None


def test_line_san_stops_at_garbage() -> None:
    start = fen_key(chess.Board())
    assert games_api._line_san(start, "e2e4 zz e7e5") == ["e4"]
    assert games_api._line_san(start, "") == []
    assert games_api._line_san("not a fen", "e2e4") == []


async def test_castling_stored_as_king_takes_rook_is_served_in_standard_uci(
    session: AsyncSession, http: httpx.AsyncClient,
) -> None:
    """The Lichess cloud stores castling as king-takes-rook ("e1h1"); the
    review gets the standard "e1g1" for its arrow, and the line goes on
    through the castling move."""
    player = await make_player(session)
    game = await make_game(session, player, ITALIAN + ["O-O"])
    await session.commit()
    castle = (await session.execute(
        select(GameMove).where(GameMove.game_id == game.id, GameMove.ply == 7)
    )).scalar_one()
    session.add(PositionEval(
        position_id=castle.position_before_id, engine="lichess-cloud", depth=30, eval_cp=20,
        eval_mate=None, best_move_uci="e1h1", pv="e1h1 g8f6 d2d3 e8h8", nodes=1,
        computed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    ))
    await session.commit()
    moves = (await http.get(f"/api/games/{game.id}")).json()["moves"]
    assert moves[6]["uci"] == moves[6]["best_move_uci"] == "e1g1"
    assert moves[6]["best_line_san"] == ["O-O", "Nf6", "d3", "O-O"]


def test_standard_uci_and_line_take_both_castling_notations() -> None:
    board = chess.Board()
    for san in ITALIAN:
        board.push_san(san)
    key = fen_key(board)
    assert games_api._standard_uci(key, "e1h1") == games_api._standard_uci(key, "e1g1") == "e1g1"
    assert games_api._line_san(key, "e1h1 g8f6") == games_api._line_san(key, "e1g1 g8f6") == ["O-O", "Nf6"]
    # Not legal there, or no position: returned unchanged.
    assert games_api._standard_uci(key, "e1e8") == "e1e8"
    assert games_api._standard_uci(None, "e1h1") == "e1h1"
    assert games_api._line_san(key, "0000 e1g1") == []
