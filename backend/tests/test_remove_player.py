"""Removing a player (``DELETE /api/players/{id}``, preview at
``GET /api/players/{id}/removal``): every row of the player goes, nothing of
another player, a database copy is made first, refused while a job runs, and
a player created afterwards inherits nothing.

Which tables hold a player's rows is read from the models (every table that
points at a player, or at a row of one, through a foreign key or a
``player_id``/``game_id`` column), so a table added later is checked too.
"""

import sqlite3
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import chess
import httpx
import pytest
import respx
from fastapi import FastAPI
from sqlalchemy import Column, Table, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import db_backup
from chess_review.analytics.cache import insights_cache
from chess_review.api import games as games_api
from chess_review.api import players as players_api
from chess_review.db import Base, async_session
from chess_review.ingestion.chesscom import BASE_URL as CHESSCOM_URL
from chess_review.models import (
    EndgameReach,
    GameMove,
    ImportJob,
    MoveTactic,
    Player,
    Position,
    PositionEval,
    PracticeAttempt,
    PracticeDailyItem,
    PracticeDailyNoSet,
    RepertoireMove,
)
from chess_review.taskqueue import tasks
from chess_review.util.fen import fen_key

from conftest import make_account, make_game, make_player, store_facts
from test_game_facts import KNIGHT_TO_QUEEN, T0, _seed

START_KEY = fen_key(chess.Board())


@pytest.fixture
def router() -> AsyncIterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as r:
        yield r


@pytest.fixture
async def http(app_db: None) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(players_api.router, prefix="/api")
    app.include_router(games_api.router, prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


# --- the tables that hold a player's rows, from the models -----------------------------------

Link = tuple[Column[Any], Column[Any]]


def _player_tables() -> dict[str, tuple[Table, list[Link]]]:
    """Every table that holds rows of a player, parents first, with the
    links (column here -> column of a parent table) through which a row
    belongs to the player: foreign keys to ``players`` or to such a table,
    and any ``player_id``/``game_id`` column even without a foreign key."""
    meta = Base.metadata
    named = {"player_id": meta.tables["players"].c.id, "game_id": meta.tables["games"].c.id}
    out: dict[str, tuple[Table, list[Link]]] = {"players": (meta.tables["players"], [])}
    for table in meta.sorted_tables:
        if table.name == "players":
            continue
        links: list[Link] = [
            (fk.parent, fk.column) for fk in table.foreign_keys if fk.column.table.name in out
        ]
        for name, target in named.items():
            if name in table.c and all(c.name != name for c, _ in links):
                links.append((table.c[name], target))
        if links:
            out[table.name] = (table, links)
    return out


Values = dict[str, dict[str, set[Any]]]


async def _rows_of(
    player_id: uuid.UUID, seed: Values | None = None,
) -> tuple[dict[str, set[tuple[Any, ...]]], Values]:
    """The rows of the player per table, and per table the values of each
    column in them. With ``seed`` (the values from before a removal) a row
    belongs to the player when it points at any of those: after the removal
    that finds whatever was left behind."""
    rows: dict[str, set[tuple[Any, ...]]] = {}
    values: Values = {}
    async with async_session() as s:
        for name, (table, links) in _player_tables().items():
            found = (await s.execute(select(table))).all()
            if name == "players":
                mine = [r for r in found if r._mapping["id"] == player_id]
            else:
                lookup = seed or values
                mine = [
                    r for r in found
                    if any(r._mapping[child.name] in lookup.get(parent.table.name, {})
                           .get(parent.name, set())
                           for child, parent in links)
                ]
            rows[name] = {tuple(r) for r in mine}
            values[name] = {c.name: {r._mapping[c.name] for r in mine} for c in table.columns}
    return rows, values


# --- two players with one of everything ------------------------------------------------------

async def _seed_player(s: AsyncSession, name: str) -> Player:
    """A player with two accounts, an analysed game (moves, a motif, an
    endgame entry, a won position, a note, a bookmark) and an unanalysed one,
    a practice attempt, a daily set, a day without one, a repertoire move and
    a finished job."""
    player = await make_player(s, name)
    await make_account(s, player, "lichess", f"{name}-li")
    analysed = await _seed(
        s, player, KNIGHT_TO_QUEEN, evals=[300, 300, 300, 300, -50], grades={5: "miss"},
        played_at=T0,
    )
    analysed.notes, analysed.is_bookmarked = f"note of {name}", True
    await make_game(s, player, ["d4", "d5"], provider="lichess")
    await store_facts(s, analysed)
    miss = (await s.execute(
        select(GameMove).where(GameMove.game_id == analysed.id, GameMove.ply == 5)
    )).scalar_one()
    s.add(MoveTactic(game_move_id=miss.id, motif="fork"))
    s.add(EndgameReach(game_id=analysed.id, entry_ply=3, bucket="KRvK", user_cp_at_entry=300,
                       converted=False))
    s.add(PracticeAttempt(player_id=player.id, game_id=analysed.id, ply=5, fen_key=f"k-{name}",
                          correct=False, tries=1, solved=True, hint_used=False))
    s.add(PracticeDailyItem(player_id=player.id, day="2026-12-01", position=1,
                            game_id=analysed.id, ply=5, fen_key=f"k-{name}", source="new",
                            item="{}", outcome="correct", tries=1))
    s.add(PracticeDailyNoSet(player_id=player.id, day="2026-12-02"))
    s.add(RepertoireMove(player_id=player.id, color="white", fen_key=START_KEY, move_uci="e2e4"))
    s.add(ImportJob(player_id=player.id, status="done", kind=tasks.JOB_IMPORT))
    await s.flush()
    return player


async def _two_players(session: AsyncSession) -> tuple[Player, Player]:
    alice = await _seed_player(session, "alice")
    bob = await _seed_player(session, "bob")
    # One eval in the shared cache, so its staying is checked too.
    pos = (await session.execute(select(Position).limit(1))).scalar_one()
    session.add(PositionEval(position_id=pos.id, engine="stockfish-19", depth=14, eval_cp=20,
                             best_move_uci="e2e4", pv="e2e4"))
    await session.commit()
    return alice, bob


async def _shared_cache() -> tuple[int, int]:
    async with async_session() as s:
        return (
            int((await s.execute(select(func.count()).select_from(Position))).scalar_one()),
            int((await s.execute(select(func.count()).select_from(PositionEval))).scalar_one()),
        )


def _expected_counts(rows: dict[str, set[tuple[Any, ...]]], values: Values) -> dict[str, int]:
    """The preview's counts, from the rows read straight from the tables."""
    games = _player_tables()["games"][0]
    col = {c.name: i for i, c in enumerate(games.columns)}
    game_rows = rows["games"]
    return {
        "accounts": len(rows["player_accounts"]),
        "games": len(game_rows),
        "analyzed_games": sum(1 for g in game_rows if g[col["analyzed_at"]] is not None),
        "games_with_notes": sum(1 for g in game_rows if (g[col["notes"]] or "").strip()),
        "bookmarked_games": sum(1 for g in game_rows if g[col["is_bookmarked"]]),
        "practice_attempts": len(rows["practice_attempts"]),
        "daily_sets": len(values["practice_daily_items"]["day"]),
        "daily_items": len(rows["practice_daily_items"]),
        "repertoire_moves": len(rows["repertoire_moves"]),
        "import_jobs": len(rows["import_jobs"]),
    }


# --- the tests ---------------------------------------------------------------------------------

def test_the_walk_finds_every_table_of_a_player() -> None:
    """The check below covers at least these (a new table joins by itself)."""
    assert set(_player_tables()) >= {
        "players", "player_accounts", "games", "game_moves", "move_tactics", "endgame_reaches",
        "won_positions", "practice_attempts", "practice_daily_items", "practice_daily_no_set",
        "repertoire_moves", "import_jobs",
    }
    assert "positions" not in _player_tables() and "position_evals" not in _player_tables()


async def test_removing_a_player_deletes_all_of_it_and_nothing_of_another(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    alice, bob = await _two_players(session)
    before, before_values = await _rows_of(alice.id)
    bob_before, _ = await _rows_of(bob.id)
    # Not a vacuous check: every table holds rows of both players.
    for name in _player_tables():
        assert before[name], f"no row of alice in {name}"
        assert bob_before[name], f"no row of bob in {name}"
    cache_before = await _shared_cache()

    preview = await http.get(f"/api/players/{alice.id}/removal")
    assert preview.status_code == 200, preview.text
    p = preview.json()
    expected = _expected_counts(before, before_values)
    assert {k: p[k] for k in expected} == expected
    assert expected == {
        "accounts": 2, "games": 2, "analyzed_games": 1, "games_with_notes": 1,
        "bookmarked_games": 1, "practice_attempts": 1, "daily_sets": 1, "daily_items": 1,
        "repertoire_moves": 1, "import_jobs": 1,
    }
    assert (p["can_remove"], p["reason"]) == (True, None)
    assert p["player"]["username"] == "alice"
    assert [a["provider"] for a in p["player"]["accounts"]] == ["chesscom", "lichess"]

    resp = await http.delete(f"/api/players/{alice.id}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert {k: body[k] for k in expected} == expected
    assert body["player"]["id"] == str(alice.id)

    # The copy was made before anything was deleted: it still holds alice.
    copy = Path(body["backup_path"])
    assert ".backup-player-removal-" in copy.name and copy.is_file()
    con = sqlite3.connect(copy)
    try:
        in_copy = con.execute(
            "SELECT count(*) FROM games WHERE player_id = ?", (alice.id.hex,)
        ).fetchone()[0]
    finally:
        con.close()
    copy.unlink()
    assert in_copy == expected["games"]

    left, _ = await _rows_of(alice.id, seed=before_values)
    assert {name: rows for name, rows in left.items() if rows} == {}
    assert (await _rows_of(bob.id))[0] == bob_before
    assert await _shared_cache() == cache_before

    listed = (await http.get("/api/players")).json()
    assert [pl["username"] for pl in listed] == ["bob"]
    assert (await http.get(f"/api/players/{alice.id}")).status_code == 404


async def test_no_backup_no_removal(
    http: httpx.AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, _ = await _two_players(session)
    before, _ = await _rows_of(alice.id)

    def full_disk(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(db_backup.os, "replace", full_disk)
    resp = await http.delete(f"/api/players/{alice.id}")
    assert resp.status_code == 500
    assert resp.json()["detail"].startswith(
        "No backup copy of the database could be made, so nothing was removed ("
    )
    assert (await _rows_of(alice.id))[0] == before


@pytest.mark.parametrize("status", ["pending", "running"])
async def test_refused_while_a_job_of_the_player_runs(
    http: httpx.AsyncClient, session: AsyncSession, status: str,
) -> None:
    alice, _ = await _two_players(session)
    job = ImportJob(player_id=alice.id, status=status, kind=tasks.JOB_IMPORT)
    session.add(job)
    await session.commit()
    before, _ = await _rows_of(alice.id)

    preview = (await http.get(f"/api/players/{alice.id}/removal")).json()
    assert (preview["can_remove"], preview["reason"]) == (
        False, players_api.PLAYER_JOB_RUNNING_MESSAGE,
    )
    refused = await http.delete(f"/api/players/{alice.id}")
    assert refused.status_code == 409
    assert refused.json()["detail"] == players_api.PLAYER_JOB_RUNNING_MESSAGE
    assert (await _rows_of(alice.id))[0] == before

    async with async_session() as s:
        stored = await s.get(ImportJob, job.id)
        assert stored is not None
        stored.status = "done"
        await s.commit()
    resp = await http.delete(f"/api/players/{alice.id}")
    assert resp.status_code == 200, resp.text
    Path(resp.json()["backup_path"]).unlink()


async def test_unknown_player(http: httpx.AsyncClient) -> None:
    unknown = uuid.uuid4()
    for resp in (await http.get(f"/api/players/{unknown}/removal"),
                 await http.delete(f"/api/players/{unknown}")):
        assert resp.status_code == 404 and resp.json()["detail"] == "Player not found"


async def test_removing_the_only_player_leaves_an_empty_app_that_starts_afresh(
    http: httpx.AsyncClient, session: AsyncSession, router: respx.MockRouter,
) -> None:
    alice = await _seed_player(session, "alice")
    await session.commit()
    old_id = alice.id
    # Something of alice in memory: a cached insights answer and a job lock.
    async with async_session() as s:
        await insights_cache.get_or_compute(
            s, old_id, ("test", old_id), _answer("alice's"), ranged=False,
        )
    tasks._player_lock(old_id)

    resp = await http.delete(f"/api/players/{old_id}")
    assert resp.status_code == 200, resp.text
    Path(resp.json()["backup_path"]).unlink()
    assert (await http.get("/api/players")).json() == []
    assert old_id not in tasks._player_locks
    assert not insights_cache._entries

    # The same name again, as after a typo: a new player that has nothing
    # of the old one.
    router.get(f"{CHESSCOM_URL}/player/alice/games/archives").mock(
        return_value=httpx.Response(200, json={"archives": []}),
    )
    created = await http.post("/api/players", json={"username": "alice", "provider": "chesscom"})
    assert created.status_code == 200, created.text
    new = created.json()
    assert new["id"] != str(old_id)
    assert new["total_games_imported"] == 0
    assert [a["username"] for a in new["accounts"]] == ["alice"]
    new_id = uuid.UUID(new["id"])
    assert (await http.get(f"/api/players/{new_id}/import/status")).json() is None
    assert (await http.get(f"/api/players/{new_id}/games")).json()["total"] == 0
    preview = (await http.get(f"/api/players/{new_id}/removal")).json()
    assert {k: preview[k] for k in ("games", "practice_attempts", "daily_sets",
                                    "repertoire_moves", "import_jobs")} == dict.fromkeys(
        ("games", "practice_attempts", "daily_sets", "repertoire_moves", "import_jobs"), 0,
    )
    # The insights cache was cleared: the new player's answer is computed.
    async with async_session() as s:
        answer = await insights_cache.get_or_compute(
            s, new_id, ("test", old_id), _answer("new"), ranged=False,
        )
    assert answer == "new"
    assert [p["id"] for p in (await http.get("/api/players")).json()] == [new["id"]]


def _answer(text: str) -> Any:
    async def compute() -> str:
        return text
    return compute


async def test_a_job_cannot_start_for_a_removed_player(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    alice, _ = await _two_players(session)
    resp = await http.delete(f"/api/players/{alice.id}")
    assert resp.status_code == 200, resp.text
    Path(resp.json()["backup_path"]).unlink()
    assert (await http.post(f"/api/players/{alice.id}/import")).status_code == 404
