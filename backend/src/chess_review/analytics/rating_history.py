"""The player's own rating over time, one series per source and tempo.

chess.com and Lichess keep a separate rating per tempo (bullet, blitz,
rapid, classical and daily are separate pools), and the two sites' ratings
are different scales, so a series is one source's one tempo: they are never
mixed or averaged. The rating of a game is the player's rating stored with
it, the rating *after* the game (chess.com writes that one; for Lichess the
importer adds the game's rating change to the rating before it); the first
point of a range is therefore the rating after the first game in it, and
the change over the range is last minus first. Every game with a rating
counts, analysed or not (the rating needs no analysis).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import TIME_CLASSES
from chess_review.ingestion.source import PROVIDERS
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


def series_key(provider: str, time_class: str) -> str:
    """The key of one series: ``"<provider>:<time_class>"``, e.g.
    ``"lichess:blitz"``."""
    return f"{provider}:{time_class}"


async def get_rating_history(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None = None,
    time_class: str | None = None,
) -> dict[str, Any]:
    """Rating points per source and tempo, oldest first, with the highest
    and lowest point and the change over the range.

    Returns ``providers`` (sources with at least one rated game, in
    ``PROVIDERS`` order), ``time_classes`` (one entry per series, most games
    first: ``key``, ``provider``, ``time_class``, ``games``), ``default``
    (the key of the series to show first: of the requested tempo if given,
    else the one with the most games; ``None`` without data) and ``series``
    by key: ``key``, ``provider``, ``time_class``, ``points``, ``first``,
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
            Game.id, Game.provider, Game.time_class, Game.played_at, Game.user_result,
            rating.label("rating"),
        )
        .where(and_(*filters))
        .order_by(Game.played_at.asc(), Game.id)
    )).all()

    by_series: dict[tuple[str, str], list[Any]] = {}
    for r in rows:
        by_series.setdefault((r.provider, r.time_class), []).append(r)

    series: dict[str, dict[str, Any]] = {}
    for (provider, tc), points in by_series.items():
        highest = max(points, key=lambda p: (p.rating, -p.played_at.timestamp()))
        lowest = min(points, key=lambda p: (p.rating, p.played_at.timestamp()))
        key = series_key(provider, tc)
        series[key] = {
            "key": key,
            "provider": provider,
            "time_class": tc,
            "points": [_point(p) for p in points],
            "first": _point(points[0]),
            "last": _point(points[-1]),
            "change": int(points[-1].rating) - int(points[0].rating),
            "highest": _point(highest),
            "lowest": _point(lowest),
        }

    tc_order: dict[str, int] = {tc: i for i, tc in enumerate(TIME_CLASSES)}
    src_order: dict[str, int] = {p: i for i, p in enumerate(PROVIDERS)}
    ordered = sorted(by_series, key=lambda k: (
        -len(by_series[k]), tc_order.get(k[1], 99), src_order.get(k[0], 99), k,
    ))
    providers = sorted({p for p, _ in by_series}, key=lambda p: (src_order.get(p, 99), p))
    default = series_key(*ordered[0]) if ordered else None
    return {
        "providers": providers,
        "time_classes": [
            {"key": series_key(p, tc), "provider": p, "time_class": tc,
             "games": len(by_series[(p, tc)])}
            for p, tc in ordered
        ],
        "default": default,
        "series": series,
    }
