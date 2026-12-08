"""Test configuration.

Isolation comes first: the app's DB engine and data directory are created at
import time from settings, so the environment must point at throw-away
locations *before* anything from ``chess_review`` is imported. Tests never
touch ``%LOCALAPPDATA%\\ChessReview`` and never start Stockfish.
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

_TMP_ROOT = Path(tempfile.mkdtemp(prefix="chess_review_tests_"))
atexit.register(shutil.rmtree, _TMP_ROOT, ignore_errors=True)
# Every path under the app data (log, engine, WebView2 profile, update
# downloads) follows this one variable (util/paths.py). LOCALAPPDATA itself
# is left alone: tests that need it set it per test with monkeypatch.
os.environ["CHESS_REVIEW_DATA_DIR"] = str(_TMP_ROOT / "appdata")
os.environ["CHESS_REVIEW_DATABASE_URL"] = (
    "sqlite+aiosqlite:///" + (_TMP_ROOT / "app.db").as_posix()
)
os.environ["CHESS_REVIEW_LICHESS_CLOUD_ENABLED"] = "false"

import uuid  # noqa: E402
from collections.abc import AsyncIterator, Iterator  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

import chess  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from chess_review.analysis.game_classification import store_game_facts  # noqa: E402
from chess_review.analytics.accuracy import game_accuracy_values  # noqa: E402
from chess_review.analytics.cache import insights_cache  # noqa: E402
from chess_review.db import Base, async_session, engine  # noqa: E402
from chess_review.models import Game, GameMove, Player, PlayerAccount, Position  # noqa: E402
from chess_review.util.fen import fen_key  # noqa: E402
from chess_review.util.paths import get_app_data_dir  # noqa: E402

# A guard against a change that stops honouring the variable: the tests
# would then write into the owner's real data folder.
assert get_app_data_dir().is_relative_to(_TMP_ROOT.resolve()), get_app_data_dir()


@pytest.fixture(autouse=True)
def _empty_insights_cache() -> None:
    """Every test starts without cached insights answers."""
    insights_cache.clear()


@pytest.fixture(autouse=True)
def lichess_waits(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Waits of ``ingestion.lichess`` (the 429 pause, the gap between
    requests, retries) are recorded instead of waited for, on a fake clock
    that each wait moves on. Every test starts without a pause, with the
    smallest gap and no previous response."""
    from chess_review.ingestion import lichess

    waits: list[float] = []
    now = [1_000.0]

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] += max(seconds, 0.0)

    monkeypatch.setattr(lichess, "_sleep", fake_sleep)
    monkeypatch.setattr(lichess, "_clock", lambda: now[0])
    lichess.reset_request_state()
    yield waits
    lichess.reset_request_state()


@pytest.fixture
async def app_db() -> AsyncIterator[None]:
    """Fresh schema on the app's (temporary) module-level engine."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    # Close pooled connections (each test has its own event loop, and the
    # temp dir can only be removed at exit when no file handle is open).
    await engine.dispose()


@pytest.fixture
async def session(app_db: None) -> AsyncIterator[AsyncSession]:
    async with async_session() as s:
        yield s


async def make_player(
    session: AsyncSession, username: str = "tester", *, provider: str = "chesscom",
) -> Player:
    """A player with one account (``provider``, ``username``), as
    ``POST /api/players`` creates it."""
    player = Player(provider=provider, username=username, username_lower=username.lower())
    session.add(player)
    await session.flush()
    await make_account(session, player, provider, username)
    return player


async def make_account(
    session: AsyncSession, player: Player, provider: str, username: str,
    *, last_imported_at: datetime | None = None,
) -> PlayerAccount:
    """Link an account at ``provider`` to the player. ``created_at`` is a
    fixed moment in the past, one second per account the player already
    has: the order of the accounts never depends on the clock's resolution,
    and an account linked through the API afterwards comes last."""
    existing = len((await session.execute(
        select(PlayerAccount.id).where(PlayerAccount.player_id == player.id)
    )).all())
    account = PlayerAccount(
        player_id=player.id, provider=provider, username=username,
        username_lower=username.lower(), last_imported_at=last_imported_at,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=existing),
    )
    session.add(account)
    await session.flush()
    return account


async def set_watermark(session: AsyncSession, player: Player, when: datetime | None) -> None:
    """Set the import watermark of every account of the player (and the
    player row's copy of it), as after an import at ``when``."""
    for account in (await session.execute(
        select(PlayerAccount).where(PlayerAccount.player_id == player.id)
    )).scalars().all():
        account.last_imported_at = when
    player.last_imported_at = when
    await session.flush()


async def store_accuracy(session: AsyncSession, *games: Game) -> None:
    """Store each game's accuracy columns from its moves, as the analysis
    does right after classifying (with the same ``game_accuracy_values``).
    Fixtures that write classified moves directly call this, because the
    analytics read the stored value."""
    for game in games:
        moves = (await session.execute(
            select(GameMove).where(GameMove.game_id == game.id).order_by(GameMove.ply)
        )).scalars().all()
        for column, value in game_accuracy_values(moves).items():
            setattr(game, column, value)
    await session.flush()


async def store_facts(session: AsyncSession, *games: Game) -> None:
    """Store each analysed game's recommendation facts (its won position
    and the hung-piece value of its blunders and misses) from its stored
    moves, with the routine migration 22 uses (``store_game_facts``, the
    same functions as the classification). Fixtures that write classified
    moves directly call this, because the detectors read the stored
    values."""
    await session.flush()
    await store_game_facts(session, [g.id for g in games])
    await session.flush()


async def make_game(
    session: AsyncSession,
    player: Player,
    sans: list[str],
    *,
    user_color: str = "white",
    played_at: datetime | None = None,
    user_result: str = "win",
    analyzed: bool = False,
    time_class: str = "blitz",
    opening_name: str | None = None,
    provider: str = "chesscom",
    ratings: tuple[int | None, int | None] = (1500, 1500),
) -> Game:
    """Insert a game (positions + moves) built from SAN moves.

    Positions are deduplicated through ``fen_key`` exactly like the importer.
    ``ratings`` are White's and Black's.
    """
    board = chess.Board()
    keys = [fen_key(board)]
    ucis: list[str] = []
    for san in sans:
        move = board.parse_san(san)
        ucis.append(move.uci())
        board.push(move)
        keys.append(fen_key(board))

    pos_by_key: dict[str, Position] = {}
    for k in keys:
        if k in pos_by_key:
            continue
        existing = (await session.execute(
            Position.__table__.select().where(Position.fen_key == k)
        )).first()
        if existing is not None:
            pos = await session.get(Position, existing.id)
            assert pos is not None
        else:
            pos = Position(fen_key=k, material=0)
            session.add(pos)
            await session.flush()
        pos_by_key[k] = pos

    game = Game(
        player_id=player.id,
        provider=provider,
        provider_game_id=str(uuid.uuid4()),
        pgn="",
        white_username="w",
        black_username="b",
        white_rating=ratings[0],
        black_rating=ratings[1],
        user_color=user_color,
        result="1-0",
        user_result=user_result,
        time_control="180",
        time_class=time_class,
        opening_name=opening_name,
        played_at=played_at or datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
        ply_count=len(sans),
        analyzed_at=datetime.now(timezone.utc) if analyzed else None,
    )
    session.add(game)
    await session.flush()
    for i, uci in enumerate(ucis):
        ply = i + 1
        session.add(GameMove(
            game_id=game.id,
            ply=ply,
            san=sans[i],
            uci=uci,
            position_before_id=pos_by_key[keys[i]].id,
            position_after_id=pos_by_key[keys[i + 1]].id,
            is_user_move=(ply % 2 == 1) == (user_color == "white"),
        ))
    await session.flush()
    return game
