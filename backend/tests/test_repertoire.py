"""The opening repertoire: migration 23, setting and removing moves (and
their validation), the lines from the start, the report of where the games
left the repertoire, and the repertoire surviving re-analysis, resets and
the removal of an account's games. Made-up usernames; no network, no
Stockfish."""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import chess
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from chess_review import migrations
from chess_review.analytics.repertoire import REPORT_MAX_PLY
from chess_review.api import players as players_api
from chess_review.api import repertoire as repertoire_api
from chess_review.db import Base, async_session, engine as app_engine
from chess_review.models import Game, Player, PlayerAccount, RepertoireMove
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState
from chess_review.util.fen import fen_key

from conftest import make_account, make_game, make_player
from test_reanalysis import EngineOrchestrator, _analyzed_game, restore_settings  # noqa: F401
from test_analysis_pipeline import RUY_EXCHANGE


@pytest.fixture
async def http(app_db: None) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(players_api.router, prefix="/api")
    app.include_router(repertoire_api.router, prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


def key_after(*sans: str) -> str:
    """The ``fen_key`` after these moves from the start."""
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    return fen_key(board)


START = key_after()


async def _put(
    http: httpx.AsyncClient, player: Player, color: str, before: list[str], uci: str,
) -> httpx.Response:
    return await http.put(f"/api/players/{player.id}/repertoire/moves", json={
        "color": color, "fen_key": key_after(*before), "move_uci": uci,
    })


async def _get(http: httpx.AsyncClient, player: Player, color: str, **params: Any) -> dict[str, Any]:
    resp = await http.get(f"/api/players/{player.id}/repertoire", params={"color": color, **params})
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def _by_key(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {e["fen_key"]: e for e in body["entries"]}


async def _stored(player: Player) -> list[tuple[str, str, str]]:
    async with async_session() as s:
        return [tuple(r) for r in (await s.execute(  # type: ignore[misc]
            select(RepertoireMove.color, RepertoireMove.fen_key, RepertoireMove.move_uci)
            .where(RepertoireMove.player_id == player.id)
            .order_by(RepertoireMove.color, RepertoireMove.fen_key)
        )).all()]


# --- migration 23 ----------------------------------------------------------------------

async def _table_shape(name: str) -> tuple[list[tuple[object, ...]], set[str]]:
    async with app_engine.connect() as conn:
        cols = [tuple(r) for r in (await conn.execute(text(f"PRAGMA table_info({name})"))).all()]
        idx = set((await conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"
        ), {"t": name})).scalars().all())
    return cols, idx


async def test_step23_creates_the_table_on_an_older_database(session: AsyncSession) -> None:
    created_by_create_all = await _table_shape("repertoire_moves")
    player = await make_player(session, "repuser")
    game = await make_game(session, player, ["e4", "e5"], analyzed=True)
    game.notes = "keep"
    await session.commit()
    async with app_engine.begin() as conn:  # a database of the previous version
        await conn.execute(text("DROP TABLE repertoire_moves"))
        await conn.execute(text("PRAGMA user_version = 22"))

    assert await migrations.run_migrations(app_engine) == migrations.LATEST_VERSION == 23
    assert await _table_shape("repertoire_moves") == created_by_create_all
    assert "ux_repertoire_moves_player_color_fen" in created_by_create_all[1]
    async with async_session() as s:
        stored = await s.get(Game, game.id)
        assert stored is not None and stored.notes == "keep"
        assert (await s.execute(select(RepertoireMove))).first() is None
    # Again, with the table there (create_all made it): a no-op.
    async with app_engine.begin() as conn:
        assert await migrations._step23_add_repertoire_moves_table(conn) == "table already present"


async def test_step23_on_an_empty_database(tmp_path: Path) -> None:
    eng = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "e.db").as_posix())
    try:
        async with eng.begin() as conn:
            assert await migrations._step23_add_repertoire_moves_table(conn) == "table created"
        eng2 = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "f.db").as_posix())
        try:
            async with eng2.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            assert await migrations.run_migrations(eng2) == 23
        finally:
            await eng2.dispose()
    finally:
        await eng.dispose()


# --- setting and removing moves --------------------------------------------------------

async def test_put_validates_the_move_and_the_side_to_move(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session, "repuser")
    await session.commit()

    illegal = await _put(http, player, "white", [], "e2e5")
    assert illegal.status_code == 422
    assert illegal.json()["detail"] == "That move is not legal in this position."
    null = await _put(http, player, "white", [], "0000")
    assert null.status_code == 422
    garbage = await _put(http, player, "white", [], "hello")
    assert garbage.status_code == 422
    # Black's repertoire, but White is to move in the initial position.
    wrong_side = await _put(http, player, "black", [], "e2e4")
    assert wrong_side.status_code == 422
    assert wrong_side.json()["detail"] == "It is not Black's move in that position."
    bad_fen = await http.put(f"/api/players/{player.id}/repertoire/moves", json={
        "color": "white", "fen_key": "not a fen", "move_uci": "e2e4",
    })
    assert bad_fen.status_code == 422
    no_kings = await http.put(f"/api/players/{player.id}/repertoire/moves", json={
        "color": "white", "fen_key": "8/8/8/8/8/8/4P3/8 w - -", "move_uci": "e2e4",
    })
    assert no_kings.status_code == 422
    bad_color = await http.put(f"/api/players/{player.id}/repertoire/moves", json={
        "color": "green", "fen_key": START, "move_uci": "e2e4",
    })
    assert bad_color.status_code == 422
    unknown = await http.put(f"/api/players/{uuid.uuid4()}/repertoire/moves", json={
        "color": "white", "fen_key": START, "move_uci": "e2e4",
    })
    assert unknown.status_code == 404
    assert await _stored(player) == []


async def test_put_sets_replaces_and_normalises(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session, "repuser")
    await session.commit()

    first = await _put(http, player, "white", [], "e2e4")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["replaced"] is None
    entry = body["entry"]
    assert (entry["fen_key"], entry["move_uci"], entry["san"]) == (START, "e2e4", "e4")
    assert entry["fen"] == START + " 0 1"
    assert entry["after_fen_key"] == key_after("e4")
    assert (entry["path"], entry["parent"], entry["ply"]) == ([], None, 1)

    # The same move again: nothing replaced. Another move: replaces it.
    again = (await _put(http, player, "white", [], "e2e4")).json()
    assert again["replaced"] is None and again["entry"]["id"] == entry["id"]
    other = (await _put(http, player, "white", [], "d2d4")).json()
    assert other["replaced"] == {"move_uci": "e2e4", "san": "e4"}
    assert other["entry"]["id"] == entry["id"] and other["entry"]["san"] == "d4"
    assert await _stored(player) == [("white", START, "d2d4")]

    # A full FEN is stored as its fen_key; castling as the king taking its
    # own rook is stored as the king's two-square move.
    castle_line = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5"]
    board = chess.Board()
    for san in castle_line:
        board.push_san(san)
    resp = await http.put(f"/api/players/{player.id}/repertoire/moves", json={
        "color": "white", "fen_key": board.fen(), "move_uci": "e1h1",
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["entry"]["fen_key"] == fen_key(board)
    assert resp.json()["entry"]["move_uci"] == "e1g1"
    assert resp.json()["entry"]["san"] == "O-O"

    # Each colour has its own entry for a position.
    black = await _put(http, player, "black", ["e4"], "c7c5")
    assert black.status_code == 200
    assert len(await _stored(player)) == 3


async def test_delete_one_and_clear_a_colour(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session, "repuser")
    other = await make_player(session, "someoneelse")
    await session.commit()
    e4 = (await _put(http, player, "white", [], "e2e4")).json()["entry"]
    await _put(http, player, "white", ["e4", "e5"], "g1f3")
    await _put(http, player, "black", ["e4"], "c7c5")
    await _put(http, player, "black", ["d4"], "g8f6")
    theirs = (await _put(http, other, "white", [], "d2d4")).json()["entry"]

    # Not this player's entry: 404, and it stays.
    wrong = await http.delete(f"/api/players/{player.id}/repertoire/moves/{theirs['id']}")
    assert wrong.status_code == 404
    gone = await http.delete(f"/api/players/{player.id}/repertoire/moves/{e4['id']}")
    assert gone.status_code == 200 and gone.json() == {"deleted": 1}
    again = await http.delete(f"/api/players/{player.id}/repertoire/moves/{e4['id']}")
    assert again.status_code == 404
    assert [k for c, k, _ in await _stored(player) if c == "white"] == [key_after("e4", "e5")]

    # Clearing needs the colour and leaves the other colour and player alone.
    assert (await http.delete(f"/api/players/{player.id}/repertoire")).status_code == 422
    cleared = await http.delete(f"/api/players/{player.id}/repertoire", params={"color": "black"})
    assert cleared.json() == {"deleted": 2}
    assert [c for c, _, _ in await _stored(player)] == ["white"]
    assert len(await _stored(other)) == 1


async def test_lines_connect_entries_from_the_start(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session, "repuser")
    await session.commit()
    await _put(http, player, "black", ["e4"], "c7c5")
    await _put(http, player, "black", ["e4", "c5", "Nf3"], "d7d6")
    await _put(http, player, "black", ["d4"], "g8f6")
    # Not reachable from the entries above (1.d4 Nf6 is answered, but 1.c4
    # has no entry, so this position after 1.c4 e5 2.Nc3 is on its own).
    await _put(http, player, "black", ["c4", "e5", "Nc3"], "g8f6")

    body = await _get(http, player, "black", report="false")
    assert body["totals"] is None and "report" not in body["entries"][0]
    entries = _by_key(body)
    assert entries[key_after("e4")]["path"] == ["e4"]
    assert entries[key_after("e4")]["ply"] == 2
    assert entries[key_after("e4", "c5", "Nf3")]["path"] == ["e4", "c5", "Nf3"]
    assert entries[key_after("e4", "c5", "Nf3")]["parent"] == key_after("e4")
    assert entries[key_after("e4", "c5", "Nf3")]["ply"] == 4
    loose = entries[key_after("c4", "e5", "Nc3")]
    assert (loose["path"], loose["parent"], loose["ply"]) == (None, None, None)
    # Lines first, by ply; the loose entry last.
    assert [e["ply"] for e in body["entries"]] == [2, 2, 4, None]


# --- the report ------------------------------------------------------------------------

def _alt(entry: dict[str, Any], san: str) -> dict[str, Any]:
    return next(a for a in entry["report"]["alternatives"] if a["san"] == san)


async def test_report_follows_leaves_once_and_matches_transpositions(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session, "repuser")
    day = lambda d: datetime(2026, 3, d, 12, tzinfo=timezone.utc)  # noqa: E731
    # White: 1.e4, and after 1.e4 e5 2.Nf3; after 1.e4 c5 2.Nc3.
    # Games: not analysed (the report uses every imported game with moves).
    await make_game(session, player, ["e4", "e5", "Nf3", "Nc6", "Bb5"], played_at=day(1))
    await make_game(session, player, ["e4", "e5", "Bc4", "Nf6"], user_result="loss",
                    played_at=day(2))
    await make_game(session, player, ["e4", "e5", "Bc4"], user_result="draw", played_at=day(3))
    await make_game(session, player, ["e4", "c5", "Nf3"], played_at=day(4))
    # Leaves at the start; it would leave again after 1.d4 d5 2.c4 e6 (a
    # loose entry), which must not count.
    await make_game(session, player, ["d4", "d5", "c4", "e6", "Nf3"], played_at=day(5))
    # Black: after 1.d4 Nf6 2.c4 -> e6, reached by transposition (1.c4 Nf6 2.d4).
    await make_game(session, player, ["c4", "Nf6", "d4", "e6"], user_color="black",
                    played_at=day(6))
    await make_game(session, player, ["c4", "Nf6", "d4", "g6"], user_color="black",
                    user_result="loss", played_at=day(7))
    await make_game(session, player, ["e4", "e5"], user_color="black", played_at=day(8))
    # Never reaches the black repertoire.
    await make_game(session, player, ["b3", "e5"], user_color="black", played_at=day(9))
    await session.commit()

    for before, uci in ([[], "e2e4"], [["e4", "e5"], "g1f3"], [["e4", "c5"], "b1c3"],
                        [["d4", "d5", "c4", "e6"], "b1c3"]):
        assert (await _put(http, player, "white", before, uci)).status_code == 200
    for before, uci in ([["e4"], "c7c5"], [["d4", "Nf6", "c4"], "e7e6"]):
        assert (await _put(http, player, "black", before, uci)).status_code == 200

    white = await _get(http, player, "white")
    assert white["report_max_ply"] == REPORT_MAX_PLY
    assert {k: white["totals"][k] for k in ("games", "reached", "followed", "left")} == {
        "games": 5, "reached": 5, "followed": 1, "left": 4,
    }
    entries = _by_key(white)
    start = entries[START]["report"]
    assert (start["reached"], start["left"]) == (5, 1)
    assert start["followed"]["games"] == 4
    d4 = _alt(entries[START], "d4")
    assert (d4["uci"], d4["games"], d4["wins"]) == ("d2d4", 1, 1)
    assert d4["recent"][0]["ply"] == 1 and d4["recent"][0]["opponent"] == "b"

    e5 = entries[key_after("e4", "e5")]["report"]
    assert (e5["reached"], e5["left"]) == (3, 2)
    assert e5["followed"] == {"games": 1, "wins": 1, "draws": 0, "losses": 0, "score_rate": 1.0}
    bc4 = _alt(entries[key_after("e4", "e5")], "Bc4")
    assert (bc4["games"], bc4["wins"], bc4["draws"], bc4["losses"], bc4["score_rate"]) == (
        2, 0, 1, 1, 0.25,
    )
    # Most recent first, with the ply of the move played instead.
    assert [r["played_at"][:10] for r in bc4["recent"]] == ["2026-03-03", "2026-03-02"]
    assert {r["ply"] for r in bc4["recent"]} == {3}
    assert {r["result"] for r in bc4["recent"]} == {"draw", "loss"}

    c5 = entries[key_after("e4", "c5")]["report"]
    assert (c5["reached"], c5["left"]) == (1, 1)
    assert _alt(entries[key_after("e4", "c5")], "Nf3")["games"] == 1
    # The game that left at the start never counts at the loose entry.
    loose = entries[key_after("d4", "d5", "c4", "e6")]["report"]
    assert (loose["reached"], loose["left"], loose["alternatives"]) == (0, 0, [])
    assert [t["fen_key"] for t in white["totals"]["top_leaves"]] == [
        key_after("e4", "e5"), START, key_after("e4", "c5"),
    ]

    black = await _get(http, player, "black")
    assert {k: black["totals"][k] for k in ("games", "reached", "followed", "left")} == {
        "games": 4, "reached": 3, "followed": 1, "left": 2,
    }
    entries = _by_key(black)
    trans = entries[key_after("d4", "Nf6", "c4")]
    assert key_after("d4", "Nf6", "c4") == key_after("c4", "Nf6", "d4")
    assert (trans["report"]["reached"], trans["report"]["followed"]["games"]) == (2, 1)
    g6 = _alt(trans, "g6")
    assert (g6["games"], g6["losses"], g6["recent"][0]["ply"]) == (1, 1, 4)
    after_e4 = entries[key_after("e4")]
    assert _alt(after_e4, "e5")["recent"][0]["opponent"] == "w"


async def test_report_filters_on_range_and_tempo(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session, "repuser")
    now = datetime.now(timezone.utc)
    await make_game(session, player, ["d4"], played_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
                    time_class="rapid")
    await make_game(session, player, ["c4"], played_at=now, time_class="rapid")
    await make_game(session, player, ["e4"], played_at=now, time_class="blitz")
    await session.commit()
    await _put(http, player, "white", [], "e2e4")

    every = await _get(http, player, "white")
    assert (every["totals"]["games"], every["totals"]["left"]) == (3, 2)
    recent = await _get(http, player, "white", range="month")
    assert (recent["totals"]["games"], recent["totals"]["left"]) == (2, 1)
    assert [a["san"] for a in recent["entries"][0]["report"]["alternatives"]] == ["c4"]
    blitz = await _get(http, player, "white", time_class="blitz")
    assert (blitz["totals"]["games"], blitz["totals"]["followed"], blitz["totals"]["left"]) == (
        1, 1, 0,
    )
    assert blitz["totals"]["top_leaves"] == []
    bad = await http.get(f"/api/players/{player.id}/repertoire",
                         params={"color": "white", "time_class": "slow"})
    assert bad.status_code == 422


async def test_an_empty_repertoire_reports_nothing(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session, "repuser")
    await make_game(session, player, ["e4"])
    await session.commit()
    body = await _get(http, player, "white")
    assert body["entries"] == []
    assert body["totals"] == {"games": 1, "reached": 0, "followed": 0, "left": 0, "top_leaves": []}


# --- the repertoire is the player's: it survives everything done to games -------------

async def test_repertoire_survives_reanalysis_reset_and_account_removal(
    http: httpx.AsyncClient, session: AsyncSession, restore_settings: None,  # noqa: F811
) -> None:
    player = await make_player(session, "repuser")
    await make_account(session, player, "lichess", "RepUserLi")
    gid, jid = await _analyzed_game(session, RUY_EXCHANGE, player=player)
    await make_game(session, player, ["e4", "e5"], provider="lichess", analyzed=True)
    await session.commit()
    await _put(http, player, "white", [], "e2e4")
    await _put(http, player, "black", ["e4"], "c7c5")
    before = await _stored(player)
    assert len(before) == 2

    # A re-analysis of the game replaces its analysis only.
    assert await tasks._analyze_single_game(
        gid, jid, None, EngineOrchestrator(shift=3), tasks._Stats(), JobState(),
        refresh=tasks.Refresh(),
    )
    assert await _stored(player) == before
    # A reset by a migration.
    async with app_engine.begin() as conn:
        await migrations._reset_games(conn, [gid])
    assert await _stored(player) == before

    # Removing the Lichess account deletes its games, not the repertoire.
    async with async_session() as s:
        li = (await s.execute(
            select(PlayerAccount).where(
                PlayerAccount.player_id == player.id, PlayerAccount.provider == "lichess",
            )
        )).scalar_one()
    resp = await http.delete(f"/api/players/{player.id}/accounts/{li.id}")
    assert resp.status_code == 200, resp.text
    Path(resp.json()["backup_path"]).unlink()
    assert await _stored(player) == before
    body = await _get(http, player, "white")
    assert body["totals"]["games"] == 1 and body["totals"]["reached"] == 1
