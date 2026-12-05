"""The player's own rating over time, one series per tempo.

chess.com and Lichess keep a separate rating per tempo (bullet, blitz,
rapid, classical and daily are separate pools), so the series are never
mixed or averaged. The rating of a game is the player's rating stored with
it, the rating *after* the game (chess.com writes that one; for Lichess the
importer adds the game's rating change to the rating before it); the first point of a range is therefore the rating after
the first game in it, and the change over the range is last minus first.
Every game with a rating counts, analysed or not (the rating needs no
analysis).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import TIME_CLASSES
from chess_review.models import Game


def _own_rating_sql() -> Any:
    return case((Game.user_color == "white", Game.white_rating), else_=Game.black_rating)


def _point(r: Any) -> dict[str, Any]:
    return {
        "game_id": str(r.id),
        "played_at": r.played_at.isoformat() if r.played_at else None,
        "rating": int(r.rating),
        "user_result": r.user_result,
    }


async def get_rating_history(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None = None,
    time_class: str | None = None,
) -> dict[str, Any]:
    """Rating points per tempo, oldest first, with the highest and lowest
    point and the change over the range.

    Returns ``time_classes`` (tempos with at least one rated game, most
    games first: ``time_class``, ``games``), ``default`` (the tempo to show
    first: the requested one, else the one with the most games; ``None``
    without data) and ``series`` per tempo: ``points``, ``first``,
    ``last``, ``change``, ``highest`` and ``lowest`` (points; the earliest
    one on a tie).
    """
    rating = _own_rating_sql()
    filters = [Game.player_id == player_id, rating.isnot(None)]
    if since is not None:
        filters.append(Game.played_at >= since)
    if time_class is not None:
        filters.append(Game.time_class == time_class)
    rows = (await session.execute(
        select(
            Game.id, Game.time_class, Game.played_at, Game.user_result,
            rating.label("rating"),
        )
        .where(and_(*filters))
        .order_by(Game.played_at.asc(), Game.id)
    )).all()

    by_class: dict[str, list[Any]] = {}
    for r in rows:
        by_class.setdefault(r.time_class, []).append(r)

    series: dict[str, dict[str, Any]] = {}
    for tc, points in by_class.items():
        highest = max(points, key=lambda p: (p.rating, -p.played_at.timestamp()))
        lowest = min(points, key=lambda p: (p.rating, p.played_at.timestamp()))
        series[tc] = {
            "points": [_point(p) for p in points],
            "first": _point(points[0]),
            "last": _point(points[-1]),
            "change": int(points[-1].rating) - int(points[0].rating),
            "highest": _point(highest),
            "lowest": _point(lowest),
        }

    order: dict[str, int] = {tc: i for i, tc in enumerate(TIME_CLASSES)}
    classes = sorted(by_class, key=lambda tc: (-len(by_class[tc]), order.get(tc, 99), tc))
    default = time_class if time_class in by_class else (classes[0] if classes else None)
    return {
        "time_classes": [{"time_class": tc, "games": len(by_class[tc])} for tc in classes],
        "default": default,
        "series": series,
    }
