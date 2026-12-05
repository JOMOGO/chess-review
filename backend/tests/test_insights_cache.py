"""The in-process cache of the insights answers (analytics/cache.py)."""

from collections.abc import AsyncIterator
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.cache import InsightsCache, insights_cache
from chess_review.api import insights as insights_api
from chess_review.models import GameMove

from conftest import make_game, make_player, store_accuracy

LINE = ["e4", "e5", "Nf3", "Nc6"]


@pytest.fixture
async def http(app_db: None) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(insights_api.router, prefix="/api")
    insights_cache.clear()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        yield client
    insights_cache.clear()


async def test_answer_is_reused_until_the_games_change(session: AsyncSession) -> None:
    cache = InsightsCache()
    player = await make_player(session)
    await make_game(session, player, LINE)
    await session.commit()
    calls = 0

    async def compute() -> int:
        nonlocal calls
        calls += 1
        return calls

    async def get() -> int:
        return await cache.get_or_compute(session, player.id, "k", compute, ranged=False)

    assert await get() == 1
    assert await get() == 1  # cached

    game = await make_game(session, player, LINE)  # imported
    await session.commit()
    assert await get() == 2

    game.analyzed_at = datetime.now(timezone.utc)  # analysed
    await session.commit()
    assert await get() == 3

    game.analyzed_at = None  # reset
    await session.commit()
    assert await get() == 4
    assert await get() == 4


async def test_sliding_window_answers_expire(session: AsyncSession) -> None:
    cache = InsightsCache(ranged_ttl_s=0.0)
    player = await make_player(session)
    await session.commit()
    calls = 0

    async def compute() -> int:
        nonlocal calls
        calls += 1
        return calls

    assert await cache.get_or_compute(session, player.id, "w", compute, ranged=True) == 1
    assert await cache.get_or_compute(session, player.id, "w", compute, ranged=True) == 2
    assert await cache.get_or_compute(session, player.id, "a", compute, ranged=False) == 3
    assert await cache.get_or_compute(session, player.id, "a", compute, ranged=False) == 3


async def test_cache_is_bounded(session: AsyncSession) -> None:
    cache = InsightsCache(max_entries=2)
    player = await make_player(session)
    await session.commit()

    async def compute() -> str:
        return "x"

    for key in ("a", "b", "c"):
        await cache.get_or_compute(session, player.id, key, compute, ranged=False)
    assert len(cache._entries) == 2


async def test_endpoint_shows_a_newly_analysed_game(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session)
    await make_game(session, player, LINE)
    await session.commit()
    url = f"/api/players/{player.id}/insights/accuracy-trend"
    assert (await http.get(url)).json() == []

    game = await make_game(session, player, LINE)
    for m in (await session.execute(
        select(GameMove).where(GameMove.game_id == game.id)
    )).scalars().all():
        m.eval_before_cp, m.eval_after_cp, m.cp_loss, m.classification = 0, 0, 0, "best"
    game.analyzed_at = datetime.now(timezone.utc)
    await store_accuracy(session, game)
    await session.commit()

    trend = (await http.get(url)).json()
    assert [p["game_id"] for p in trend] == [str(game.id)]
    assert trend[0]["accuracy"] == 100.0
