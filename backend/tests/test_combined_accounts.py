"""One player with a chess.com and a Lichess account: the accounts table and
its migrations, linking and removing an account, an import over both
sources, ratings kept per source, and Lichess opening names in chess.com's
form. Made-up usernames; no network (respx), no Stockfish."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import migrations
from chess_review.analytics import recommendations as rec
from chess_review.analytics.openings_winrate import get_opening_stats
from chess_review.analytics.rating_history import get_rating_history
from chess_review.analytics.rating_performance import get_rating_performance
from chess_review.api import games as games_api
from chess_review.api import players as players_api
from chess_review.db import async_session, engine as app_engine
from chess_review.ingestion.chesscom import BASE_URL as CHESSCOM_URL
from chess_review.ingestion.lichess import BASE_URL as LICHESS_URL
from chess_review.ingestion.pgn_parser import _parse_opening_name, chesscom_style_opening_name
from chess_review.ingestion.source import SourceError
from chess_review.models import (
    EndgameReach,
    Game,
    GameMove,
    ImportJob,
    MoveTactic,
    Player,
    PlayerAccount,
    PracticeAttempt,
    PracticeDailyItem,
    PracticeDailyNoSet,
)
from chess_review.taskqueue import tasks
from chess_review.taskqueue.manager import JobState

from conftest import make_account, make_game, make_player
from test_import_flow import _FakePool, _drain_analysis, _raw
from test_lichess_import import NOW, FakeLichess, _game as lichess_game, no_waiting  # noqa: F401

CC_USER = "testplayer"      # White in test_import_flow._raw's PGN
LI_USER = "TestPlayer"      # test_lichess_import's Lichess user
OTHER = "someoneelse"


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


async def _accounts(pid: uuid.UUID) -> list[PlayerAccount]:
    async with async_session() as s:
        return list((await s.execute(
            select(PlayerAccount).where(PlayerAccount.player_id == pid)
            .order_by(PlayerAccount.created_at)
        )).scalars().all())


def _utc(ts: datetime | None) -> datetime | None:
    return None if ts is None else tasks._as_utc(ts)


# --- the opening-name rule -------------------------------------------------------------

@pytest.mark.parametrize(("lichess", "stored"), [
    ("King's Knight Opening: Normal Variation", "Kings Knight Opening Normal Variation"),
    ("Caro-Kann Defense: Advance Variation, Short Variation",
     "Caro Kann Defense Advance Variation Short Variation"),
    ("Réti Opening", "Reti Opening"),
    ("Grünfeld Defense: Exchange Variation", "Grunfeld Defense Exchange Variation"),
    ("Queen’s Gambit Declined", "Queens Gambit Declined"),
    ("Sicilian Defense:  Najdorf Variation ", "Sicilian Defense Najdorf Variation"),
])
def test_lichess_names_take_the_chesscom_form(lichess: str, stored: str) -> None:
    assert chesscom_style_opening_name(lichess) == stored
    # Idempotent: import and migration 21 agree, a second pass changes nothing.
    assert chesscom_style_opening_name(stored) == stored


def test_the_rule_matches_what_the_chesscom_parser_stores() -> None:
    for slug, lichess in [
        ("Queens-Gambit-Declined-Exchange-Variation", "Queen's Gambit Declined: Exchange Variation"),
        ("Caro-Kann-Defense-Advance-Variation", "Caro-Kann Defense: Advance Variation"),
        ("Sicilian-Defense-Najdorf-Variation", "Sicilian Defense: Najdorf Variation"),
    ]:
        chesscom = _parse_opening_name(f"https://www.chess.com/openings/{slug}")
        assert chesscom is not None
        assert chesscom_style_opening_name(lichess) == chesscom
        # A chess.com name (move numbers included) passes unchanged.
        assert chesscom_style_opening_name(chesscom) == chesscom
    assert chesscom_style_opening_name("Sicilian Defense Open 2...d6 3.d4 cxd4") == (
        "Sicilian Defense Open 2...d6 3.d4 cxd4"
    )
    assert chesscom_style_opening_name(None) is None
    assert chesscom_style_opening_name("  ") is None
    # Where the sites name a line differently, the names stay different.
    assert chesscom_style_opening_name("King's Pawn Game") == "Kings Pawn Game"


# --- migrations 20 and 21 --------------------------------------------------------------

async def _table_shape(name: str) -> tuple[list[tuple[object, ...]], set[str]]:
    async with app_engine.connect() as conn:
        cols = [tuple(r) for r in (await conn.execute(text(f"PRAGMA table_info({name})"))).all()]
        idx = set((await conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"
        ), {"t": name})).scalars().all())
    return cols, idx


async def test_step20_gives_every_existing_player_its_account(session: AsyncSession) -> None:
    created_by_create_all = await _table_shape("player_accounts")
    imported = datetime(2026, 5, 1, 12, tzinfo=timezone.utc)
    cc = Player(provider="chesscom", username="CcName", username_lower="ccname",
                last_imported_at=imported)
    li = Player(provider="lichess", username="LiName", username_lower="liname")
    session.add_all([cc, li])
    await session.flush()
    game = await make_game(session, cc, ["e4"], analyzed=True)
    game.notes = "keep"
    await session.commit()
    async with app_engine.begin() as conn:  # as before this version
        await conn.execute(text("DROP TABLE player_accounts"))

    async with app_engine.begin() as conn:
        assert await migrations._step20_add_player_accounts(conn) == "2 account(s) added"
    assert await _table_shape("player_accounts") == created_by_create_all

    cc_accounts, li_accounts = await _accounts(cc.id), await _accounts(li.id)
    assert [(a.provider, a.username, a.username_lower, _utc(a.last_imported_at))
            for a in cc_accounts] == [("chesscom", "CcName", "ccname", imported)]
    assert [(a.provider, a.username, a.last_imported_at) for a in li_accounts] == [
        ("lichess", "LiName", None),
    ]
    async with async_session() as s:
        stored = await s.get(Game, game.id)
    assert stored is not None and stored.notes == "keep" and stored.analyzed_at is not None
    # Again (or a database created after the change): nothing to add.
    async with app_engine.begin() as conn:
        assert await migrations._step20_add_player_accounts(conn) == "0 account(s) added"


async def test_step20_runs_after_create_all_made_the_empty_table(session: AsyncSession) -> None:
    """The owner's case: the lifespan's create_all made the table, empty,
    before the migrations run from version 19."""
    player = Player(provider="chesscom", username="CcName", username_lower="ccname")
    session.add(player)
    await session.commit()
    async with app_engine.begin() as conn:
        await conn.execute(text("PRAGMA user_version = 19"))
    assert await migrations.run_migrations(app_engine) == migrations.LATEST_VERSION
    assert [(a.provider, a.username) for a in await _accounts(player.id)] == [("chesscom", "CcName")]


async def test_steps_20_and_21_are_noops_on_a_fresh_database(tmp_path: Path) -> None:
    from sqlalchemy.ext.asyncio import create_async_engine

    from chess_review.db import Base

    eng = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "f.db").as_posix())
    try:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with eng.begin() as conn:
            assert await migrations._step20_add_player_accounts(conn) == "0 account(s) added"
            assert await migrations._step21_lichess_opening_names(conn) == (
                "0 Lichess opening name(s) rewritten"
            )
    finally:
        await eng.dispose()


async def test_step21_rewrites_lichess_opening_names_only(session: AsyncSession) -> None:
    player = await make_player(session, CC_USER)
    await make_account(session, player, "lichess", LI_USER)
    li = await make_game(session, player, ["e4"], provider="lichess",
                         opening_name="Caro-Kann Defense: Advance Variation")
    li.notes = "a note"
    li_plain = await make_game(session, player, ["d4"], provider="lichess",
                               opening_name="Kings Pawn Game")
    cc = await make_game(session, player, ["c4"], opening_name="Queens Gambit Declined")
    await session.commit()
    async with app_engine.begin() as conn:
        assert await migrations._step21_lichess_opening_names(conn) == (
            "1 Lichess opening name(s) rewritten"
        )
    async with async_session() as s:
        names = {g.id: (g.opening_name, g.notes) for g in (await s.execute(select(Game))).scalars()}
    assert names[li.id] == ("Caro Kann Defense Advance Variation", "a note")
    assert names[li_plain.id][0] == "Kings Pawn Game"
    assert names[cc.id][0] == "Queens Gambit Declined"
    async with app_engine.begin() as conn:
        assert (await migrations._step21_lichess_opening_names(conn)).startswith("0 ")


# --- linking an account --------------------------------------------------------------------

def _lichess_user(router: respx.MockRouter, name: str, response: httpx.Response) -> respx.Route:
    return router.get(f"{LICHESS_URL}/api/user/{name}").mock(return_value=response)


def _lichess_ok(name: str) -> httpx.Response:
    return httpx.Response(200, json={"id": name.lower(), "username": name})


async def test_link_a_lichess_account_to_a_chesscom_player(
    http: httpx.AsyncClient, session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await make_player(session, CC_USER)
    await make_game(session, player, ["e4"])
    await session.commit()
    check = _lichess_user(router, LI_USER, _lichess_ok(LI_USER))

    resp = await http.post(f"/api/players/{player.id}/accounts",
                           json={"provider": "lichess", "username": LI_USER})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert check.call_count == 1
    assert body["id"] == str(player.id)
    # The player keeps its name and first source.
    assert (body["provider"], body["username"]) == ("chesscom", CC_USER)
    assert [(a["provider"], a["username"], a["games"], a["last_imported_at"])
            for a in body["accounts"]] == [
        ("chesscom", CC_USER, 1, None), ("lichess", LI_USER, 0, None),
    ]
    # The same in the player and in the list.
    assert (await http.get(f"/api/players/{player.id}")).json()["accounts"] == body["accounts"]
    listed = (await http.get("/api/players")).json()
    assert listed[0]["accounts"] == body["accounts"]

    # Typing the Lichess name on the start page finds this player.
    found = await http.post("/api/players", json={"provider": "lichess", "username": LI_USER.lower()})
    assert found.status_code == 200 and found.json()["id"] == str(player.id)
    assert check.call_count == 1  # an account in the database is not checked again


async def test_link_refusals(
    http: httpx.AsyncClient, session: AsyncSession, router: respx.MockRouter,
) -> None:
    player = await make_player(session, CC_USER)
    other = await make_player(session, OTHER, provider="lichess")
    await session.commit()
    url = f"/api/players/{player.id}/accounts"

    # Already this player's account.
    resp = await http.post(url, json={"provider": "chesscom", "username": CC_USER.upper()})
    assert resp.status_code == 409
    assert resp.json()["detail"] == f"The chess.com account '{CC_USER}' is already linked to this player."
    # Another player's account.
    resp = await http.post(url, json={"provider": "lichess", "username": OTHER})
    assert resp.status_code == 409
    assert resp.json()["detail"] == (
        f"The Lichess account '{OTHER}' already belongs to another player ({OTHER}). "
        "An account can belong to one player only."
    )
    # A second chess.com account.
    resp = await http.post(url, json={"provider": "chesscom", "username": "secondname"})
    assert resp.status_code == 409
    assert resp.json()["detail"] == (
        f"This player already has a chess.com account ({CC_USER}). "
        "Remove it first to link another one."
    )
    # None of these asked a source (respx would have failed on an unknown route).

    # Unknown at Lichess, Lichess unreachable, then continuing anyway.
    _lichess_user(router, "nobodyhere", httpx.Response(404))
    resp = await http.post(url, json={"provider": "lichess", "username": "nobodyhere"})
    assert resp.status_code == 422
    assert resp.json()["detail"] == (
        "Lichess user 'nobodyhere' was not found. Check the spelling of the username."
    )
    router.get(f"{LICHESS_URL}/api/user/{LI_USER}").mock(side_effect=httpx.ConnectError("down"))
    resp = await http.post(url, json={"provider": "lichess", "username": LI_USER})
    assert resp.status_code == 502 and "Could not reach Lichess" in resp.json()["detail"]
    resp = await http.post(url, json={"provider": "lichess", "username": LI_USER,
                                      "allow_unverified": True})
    assert resp.status_code == 200
    # A malformed name never reaches a source (pydantic: a list of errors).
    bad = await http.post(url, json={"provider": "lichess", "username": "two words"})
    assert bad.status_code == 422 and "Lichess username" in bad.json()["detail"][0]["msg"]
    unknown = await http.post(f"/api/players/{uuid.uuid4()}/accounts",
                              json={"provider": "lichess", "username": "x"})
    assert unknown.status_code == 404
    assert [a.provider for a in await _accounts(other.id)] == ["lichess"]


# --- an import over both sources -------------------------------------------------------

def _cc_month(year: int, month: int) -> str:
    return f"{CHESSCOM_URL}/player/{CC_USER}/games/{year:04d}/{month:02d}"


async def _two_account_player(session: AsyncSession) -> tuple[Player, PlayerAccount, PlayerAccount]:
    player = await make_player(session, CC_USER)
    cc = (await session.execute(
        select(PlayerAccount).where(PlayerAccount.player_id == player.id)
    )).scalar_one()
    li = await make_account(session, player, "lichess", LI_USER)
    return player, cc, li


async def test_one_import_fetches_both_sources_with_their_own_watermarks(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    player, cc, li = await _two_account_player(session)
    cc.last_imported_at = datetime(2026, 3, 10, tzinfo=timezone.utc)
    li_mark = NOW - timedelta(days=3)
    li.last_imported_at = li_mark
    await session.commit()

    router.get(f"{CHESSCOM_URL}/player/{CC_USER}/games/archives").mock(return_value=httpx.Response(
        200, json={"archives": [_cc_month(2026, m) for m in (1, 2, 3, 4, 5)]},
    ))
    early = [router.get(_cc_month(2026, m)).mock(return_value=httpx.Response(200, json={"games": []}))
             for m in (1, 2)]
    router.get(_cc_month(2026, 3)).mock(return_value=httpx.Response(200, json={
        "games": [_raw("3001", ["e4", "e5"], datetime(2026, 3, 20, tzinfo=timezone.utc))],
    }))
    router.get(_cc_month(2026, 4)).mock(return_value=httpx.Response(429))  # keeps failing
    router.get(_cc_month(2026, 5)).mock(return_value=httpx.Response(200, json={
        "games": [_raw("5001", ["d4", "d5"], datetime(2026, 5, 3, tzinfo=timezone.utc))],
    }))
    fake = FakeLichess(router, [
        lichess_game("newgame1", created=NOW - timedelta(days=1)),
        lichess_game("oldgame1", created=NOW - timedelta(days=10)),  # before its window
    ], username=LI_USER, created=NOW - timedelta(days=400))

    stats = tasks._Stats()
    queue: asyncio.Queue[str] = asyncio.Queue()
    async with async_session() as s:
        job = ImportJob(player_id=player.id, status="running")
        s.add(job)
        await s.commit()
    progress = JobState()
    await tasks._import_games(player.id, job.id, stats, progress, queue)

    async with async_session() as s:
        games = (await s.execute(
            select(Game.provider, Game.provider_game_id).where(Game.player_id == player.id)
        )).all()
    assert sorted(games) == [("chesscom", "3001"), ("chesscom", "5001"), ("lichess", "newgame1")]
    assert [r.call_count for r in early] == [0, 0]
    # Lichess was asked from its own watermark (less the day of overlap).
    main = [r for r in fake.requests if "perfType" not in r]
    assert min(int(r["since"]) for r in main) == int((li_mark - timedelta(days=1)).timestamp() * 1000)
    # Counters cover both; the skipped month is chess.com's alone.
    assert (stats.new_games, stats.imported, stats.total_games) == (3, 3, 3)
    assert progress.completed_items == 3
    assert "1 month(s) could not be downloaded from chess.com (04-2026)" in " ".join(
        tasks._job_notes(stats)
    )
    accounts = {a.provider: a for a in await _accounts(player.id)}
    # chess.com's watermark is held at its skipped month; Lichess's moved on.
    assert _utc(accounts["chesscom"].last_imported_at) == datetime(2026, 4, 1, tzinfo=timezone.utc)
    li_after = _utc(accounts["lichess"].last_imported_at)
    assert li_after is not None and li_after > NOW - timedelta(minutes=5)
    async with async_session() as s:
        stored = await s.get(Player, player.id)
    assert stored is not None and _utc(stored.last_imported_at) == li_after
    assert stored.total_games_imported == 3
    assert (stored.provider, stored.username) == ("chesscom", CC_USER)


async def test_a_failing_source_keeps_the_other_sources_games(
    session: AsyncSession, router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player, _, _ = await _two_account_player(session)
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()
    router.get(f"{CHESSCOM_URL}/player/{CC_USER}/games/archives").mock(return_value=httpx.Response(
        200, json={"archives": [_cc_month(2026, 5)]},
    ))
    router.get(_cc_month(2026, 5)).mock(return_value=httpx.Response(200, json={
        "games": [_raw("5001", ["d4", "d5"], datetime(2026, 5, 3, tzinfo=timezone.utc))],
    }))
    _lichess_user(router, LI_USER, httpx.Response(404))
    monkeypatch.setattr(tasks, "_analyze_from_queue", _drain_analysis)

    await tasks.import_and_analyze(str(player.id), job_id=str(job.id), sf_pool=_FakePool(),
                                   progress=JobState())

    async with async_session() as s:
        stored_job = await s.get(ImportJob, job.id)
        games = (await s.execute(select(Game.provider_game_id))).scalars().all()
    assert games == ["5001"]
    assert stored_job is not None and stored_job.status == "done"
    assert stored_job.error == (
        f"The import from Lichess ({LI_USER}) stopped: Lichess user '{LI_USER}' was not found. "
        "Check the spelling of the username."
    )
    accounts = {a.provider: a for a in await _accounts(player.id)}
    assert accounts["chesscom"].last_imported_at is not None
    assert accounts["lichess"].last_imported_at is None  # tried again next time


async def test_every_source_failing_fails_the_job(
    session: AsyncSession, router: respx.MockRouter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player, _, _ = await _two_account_player(session)
    job = ImportJob(player_id=player.id, status="pending")
    session.add(job)
    await session.commit()
    router.get(f"{CHESSCOM_URL}/player/{CC_USER}/games/archives").mock(
        return_value=httpx.Response(404),
    )
    _lichess_user(router, LI_USER, httpx.Response(404))
    monkeypatch.setattr(tasks, "_analyze_from_queue", _drain_analysis)

    with pytest.raises(SourceError):
        await tasks.import_and_analyze(str(player.id), job_id=str(job.id), sf_pool=_FakePool(),
                                       progress=JobState())
    async with async_session() as s:
        stored_job = await s.get(ImportJob, job.id)
        stored = await s.get(Player, player.id)
    assert stored_job is not None and stored_job.status == "failed"
    assert stored_job.error is not None
    assert f"The import from chess.com ({CC_USER}) stopped" in stored_job.error
    assert f"The import from Lichess ({LI_USER}) stopped" in stored_job.error
    assert stored is not None and stored.last_imported_at is None


async def test_casing_is_synced_per_account(
    session: AsyncSession, router: respx.MockRouter,
) -> None:
    """A Lichess name typed in lower case takes the casing of the games; the
    player keeps its (chess.com) name."""
    player = await make_player(session, CC_USER)
    await make_account(session, player, "lichess", LI_USER.lower())
    await session.commit()
    router.get(f"{CHESSCOM_URL}/player/{CC_USER}/games/archives").mock(
        return_value=httpx.Response(200, json={"archives": []}),
    )
    FakeLichess(router, [lichess_game("newgame1", created=NOW - timedelta(days=1))],
                username=LI_USER.lower(), created=NOW - timedelta(days=5))
    async with async_session() as s:
        job = ImportJob(player_id=player.id, status="running")
        s.add(job)
        await s.commit()
    await tasks._import_games(player.id, job.id, tasks._Stats(), JobState(), asyncio.Queue())
    accounts = {a.provider: a.username for a in await _accounts(player.id)}
    assert accounts == {"chesscom": CC_USER, "lichess": LI_USER}
    async with async_session() as s:
        stored = await s.get(Player, player.id)
    assert stored is not None and stored.username == CC_USER


async def test_an_account_linked_during_the_import_is_fetched_too(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = await make_player(session, CC_USER)
    await session.commit()
    seen: list[str] = []

    async def fake_account(session, pid, jid, account, client, stats, progress, game_queue, **kw):  # type: ignore[no-untyped-def]
        seen.append(account.provider)
        if account.provider == "chesscom":  # linked while chess.com downloads
            async with async_session() as s:
                await make_account(s, player, "lichess", LI_USER)
                await s.commit()

    monkeypatch.setattr(tasks, "_import_account", fake_account)
    async with async_session() as s:
        job = ImportJob(player_id=player.id, status="running")
        s.add(job)
        await s.commit()
    await tasks._import_games(player.id, job.id, tasks._Stats(), JobState(), asyncio.Queue())
    assert seen == ["chesscom", "lichess"]


# --- removing an account -------------------------------------------------------------------

async def _attempt(session: AsyncSession, player: Player, game: Game) -> None:
    session.add(PracticeAttempt(
        player_id=player.id, game_id=game.id, ply=1, fen_key=f"k-{uuid.uuid4()}",
        correct=False, tries=1, solved=True, hint_used=False,
    ))


async def _daily(session: AsyncSession, player: Player, day: str, position: int, game: Game) -> None:
    session.add(PracticeDailyItem(
        player_id=player.id, day=day, position=position, game_id=game.id, ply=1,
        fen_key=f"k-{uuid.uuid4()}", source="new", item=json.dumps({}),
        outcome="correct", tries=1,
    ))


async def test_removing_an_account_deletes_its_games_and_nothing_else(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player, cc, li = await _two_account_player(session)
    cc1 = await make_game(session, player, ["e4", "e5"], analyzed=True)
    cc1.notes, cc1.is_bookmarked = "keep this", True
    cc2 = await make_game(session, player, ["d4"])
    li1 = await make_game(session, player, ["c4", "e5"], provider="lichess")
    li1.notes, li1.is_bookmarked = "gone", True
    li2 = await make_game(session, player, ["Nf3"], provider="lichess", analyzed=True)
    for game in (cc1, li1, li1):
        await _attempt(session, player, game)
    await _daily(session, player, "2026-12-01", 1, li1)   # a set of Lichess games only
    await _daily(session, player, "2026-12-01", 2, li2)
    await _daily(session, player, "2026-12-02", 1, cc1)   # a mixed set
    await _daily(session, player, "2026-12-02", 2, li2)
    li1_move = (await session.execute(
        select(GameMove).where(GameMove.game_id == li1.id).order_by(GameMove.ply)
    )).scalars().first()
    assert li1_move is not None
    session.add(MoveTactic(game_move_id=li1_move.id, motif="fork"))
    session.add(EndgameReach(game_id=li1.id, entry_ply=1, bucket="KRvK", user_cp_at_entry=500,
                             converted=True))
    await session.commit()

    preview = await http.get(f"/api/players/{player.id}/accounts/{li.id}/removal")
    assert preview.status_code == 200, preview.text
    expected = {
        "games": 2, "analyzed_games": 1, "games_with_notes": 1, "bookmarked_games": 1,
        "practice_attempts": 2, "daily_items": 3, "can_remove": True, "reason": None,
    }
    assert {k: preview.json()[k] for k in expected} == expected
    assert preview.json()["account"]["provider"] == "lichess"

    resp = await http.delete(f"/api/players/{player.id}/accounts/{li.id}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert {k: body[k] for k in expected} == expected
    assert body["backup_path"] and ".backup-account-removal-" in body["backup_path"]
    assert Path(body["backup_path"]).is_file()
    Path(body["backup_path"]).unlink()
    assert [a["provider"] for a in body["player"]["accounts"]] == ["chesscom"]

    async with async_session() as s:
        games = {g.id: g for g in (await s.execute(select(Game))).scalars()}
        attempts = (await s.execute(select(PracticeAttempt.game_id))).scalars().all()
        daily = (await s.execute(
            select(PracticeDailyItem.day, PracticeDailyItem.game_id)
        )).all()
        no_set = (await s.execute(select(PracticeDailyNoSet.day))).scalars().all()
        tactics = (await s.execute(select(MoveTactic))).scalars().all()
        reaches = (await s.execute(select(EndgameReach))).scalars().all()
        stored = await s.get(Player, player.id)
    assert set(games) == {cc1.id, cc2.id}
    assert (games[cc1.id].notes, games[cc1.id].is_bookmarked) == ("keep this", True)
    assert attempts == [cc1.id]
    assert daily == [("2026-12-02", cc1.id)]
    # The day whose whole set went counts as a day without a set: the
    # streak is not broken by it.
    assert no_set == ["2026-12-01"]
    assert tactics == [] and reaches == []
    assert stored is not None and stored.total_games_imported == 2
    assert [a.provider for a in await _accounts(player.id)] == ["chesscom"]

    # The last account stays.
    last = await http.delete(f"/api/players/{player.id}/accounts/{cc.id}")
    assert last.status_code == 409 and last.json()["detail"] == players_api.LAST_ACCOUNT_MESSAGE
    gone = await http.get(f"/api/players/{player.id}/accounts/{li.id}/removal")
    assert gone.status_code == 404 and gone.json()["detail"] == "Account not found"


async def test_removing_the_first_account_renames_the_player_and_waits_for_jobs(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player, cc, li = await _two_account_player(session)
    await make_game(session, player, ["e4"])
    job = ImportJob(player_id=player.id, status="running")
    session.add(job)
    await session.commit()

    preview = (await http.get(f"/api/players/{player.id}/accounts/{cc.id}/removal")).json()
    assert (preview["can_remove"], preview["reason"]) == (False, players_api.JOB_RUNNING_MESSAGE)
    refused = await http.delete(f"/api/players/{player.id}/accounts/{cc.id}")
    assert refused.status_code == 409 and refused.json()["detail"] == players_api.JOB_RUNNING_MESSAGE
    async with async_session() as s:
        assert len((await s.execute(select(Game))).scalars().all()) == 1

    async with async_session() as s:
        stored_job = await s.get(ImportJob, job.id)
        assert stored_job is not None
        stored_job.status = "done"
        await s.commit()
    resp = await http.delete(f"/api/players/{player.id}/accounts/{cc.id}")
    assert resp.status_code == 200, resp.text
    Path(resp.json()["backup_path"]).unlink()
    assert (resp.json()["player"]["provider"], resp.json()["player"]["username"]) == (
        "lichess", LI_USER,
    )
    # The chess.com account is free for another player now.
    async with async_session() as s:
        assert (await s.execute(select(Game))).scalars().all() == []
        stored = await s.get(Player, player.id)
    assert stored is not None and stored.username_lower == LI_USER.lower()


async def test_no_backup_no_removal(
    http: httpx.AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from chess_review import db_backup

    player, _, li = await _two_account_player(session)
    game = await make_game(session, player, ["e4"], provider="lichess")
    await session.commit()

    def full_disk(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(db_backup.os, "replace", full_disk)
    resp = await http.delete(f"/api/players/{player.id}/accounts/{li.id}")
    assert resp.status_code == 500
    assert resp.json()["detail"].startswith(
        "No backup copy of the database could be made, so nothing was removed ("
    )
    async with async_session() as s:
        assert await s.get(Game, game.id) is not None
    assert [a.provider for a in await _accounts(player.id)] == ["chesscom", "lichess"]


# --- ratings per source ---------------------------------------------------------------------

async def test_rating_history_has_a_series_per_source_and_tempo(session: AsyncSession) -> None:
    player, _, _ = await _two_account_player(session)
    t = datetime(2026, 5, 1, tzinfo=timezone.utc)
    await make_game(session, player, ["e4"], played_at=t, ratings=(1500, 1400))
    await make_game(session, player, ["e4"], played_at=t + timedelta(hours=1), ratings=(1510, 1400))
    await make_game(session, player, ["e4"], played_at=t, provider="lichess", ratings=(1850, 1800))
    await make_game(session, player, ["e4"], played_at=t, provider="lichess", time_class="rapid",
                    ratings=(1900, 1800))
    await session.commit()

    out = await get_rating_history(session, player.id)
    assert out["providers"] == ["chesscom", "lichess"]
    assert [(s["key"], s["provider"], s["time_class"], s["games"]) for s in out["time_classes"]] == [
        ("chesscom:blitz", "chesscom", "blitz", 2),
        ("lichess:blitz", "lichess", "blitz", 1),
        ("lichess:rapid", "lichess", "rapid", 1),
    ]
    assert out["default"] == "chesscom:blitz"
    assert out["series"]["chesscom:blitz"]["change"] == 10
    assert [p["rating"] for p in out["series"]["lichess:blitz"]["points"]] == [1850]
    assert out["series"]["lichess:rapid"]["provider"] == "lichess"

    perf = await get_rating_performance(session, player.id)
    assert perf == []  # no analysed games
    for g in (await session.execute(select(Game))).scalars():
        g.analyzed_at = datetime.now(timezone.utc)
    await session.commit()
    perf = await get_rating_performance(session, player.id)
    assert [(r["provider"], r["bucket"], r["games"]) for r in perf] == [
        ("chesscom", "1400-1600", 2), ("lichess", "1800-2000", 2),
    ]


async def test_rating_wall_never_mixes_the_sources(session: AsyncSession) -> None:
    """chess.com: 20 losses against equal opponents (a wall). Lichess: 20
    wins against equal opponents. Mixed into one bucket they would score
    what the ratings predict and hide the wall."""
    player, _, _ = await _two_account_player(session)
    t = datetime(2026, 5, 1, tzinfo=timezone.utc)
    for i in range(20):
        await make_game(session, player, ["e4"], analyzed=True, user_result="loss",
                        played_at=t + timedelta(hours=i), ratings=(1500, 1500))
        await make_game(session, player, ["e4"], analyzed=True, user_result="win",
                        provider="lichess", played_at=t + timedelta(hours=i), ratings=(1500, 1500))
    await session.commit()
    baseline = await rec._player_baseline(session, player.id, None)
    out = await rec._detect_rating_walls(session, player.id, baseline, since=None)
    assert len(out) == 1
    (item,) = out
    ev = item["evidence"]
    assert (ev["provider"], ev["bucket"], ev["games"], ev["losses"]) == ("chesscom", "1400-1600", 20, 20)
    assert item["id"] == "rating:chesscom:1400-1600"
    assert "on chess.com" in item["title"]
    links = {a["kind"]: a["href"] for a in item["actions"] if not a.get("external")}
    assert "provider=chesscom" in links["review_games"]
    assert "provider=chesscom" in links["view_ratings"]


async def test_opponent_rating_per_opening_is_given_per_source(session: AsyncSession) -> None:
    player, _, _ = await _two_account_player(session)
    for opp in (1400, 1500):
        await make_game(session, player, ["e4"], analyzed=True, opening_name="Sicilian Defense",
                        ratings=(1500, opp))
    await make_game(session, player, ["e4"], analyzed=True, opening_name="Sicilian Defense",
                    provider="lichess", ratings=(1800, 1900))
    await make_game(session, player, ["d4"], analyzed=True, opening_name="Queens Gambit",
                    ratings=(1500, 1600))
    await session.commit()

    rows = {r["opening_name"]: r for r in await get_opening_stats(session, player.id, min_games=1)}
    mixed = rows["Sicilian Defense"]
    assert mixed["games"] == 3
    assert mixed["avg_opponent_rating"] is None  # never one mixed number
    assert mixed["opponent_rating_by_provider"] == {
        "chesscom": {"total": 2900, "games": 2, "avg": 1450},
        "lichess": {"total": 1900, "games": 1, "avg": 1900},
    }
    single = rows["Queens Gambit"]
    assert single["avg_opponent_rating"] == 1600
    assert single["opponent_rating_by_provider"] == {"chesscom": {"total": 1600, "games": 1, "avg": 1600}}


async def test_game_list_filters_on_the_source(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player, _, _ = await _two_account_player(session)
    await make_game(session, player, ["e4"], ratings=(1500, 1450))
    await make_game(session, player, ["d4"], provider="lichess", ratings=(1800, 1450))
    await session.commit()
    url = f"/api/players/{player.id}/games"
    both = (await http.get(url, params={"opp_rating_min": 1400, "opp_rating_max": 1500})).json()
    assert both["total"] == 2
    li = (await http.get(url, params={"provider": "lichess", "opp_rating_min": 1400})).json()
    assert [g["provider"] for g in li["games"]] == ["lichess"] and li["total"] == 1
    assert (await http.get(url, params={"provider": "fics"})).status_code == 422
