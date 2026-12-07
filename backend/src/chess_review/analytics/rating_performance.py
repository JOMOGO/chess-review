"""Performance by opponent rating bucket, per source.

The buckets are absolute ratings, and chess.com's and Lichess's ratings are
different scales, so a player with accounts at both gets the buckets once
per source: every row names its ``provider`` and only counts that source's
games.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import capped_cpl_sql, decided_sql, time_class_filter
from chess_review.ingestion.source import PROVIDERS
from chess_review.models import Game, GameMove

RATING_BUCKETS = [
    ("<800", 0, 800),
    ("800-1000", 800, 1000),
    ("1000-1200", 1000, 1200),
    ("1200-1400", 1200, 1400),
    ("1400-1600", 1400, 1600),
    ("1600-1800", 1600, 1800),
    ("1800-2000", 1800, 2000),
    ("2000+", 2000, 9999),
]


def _opponent_bucket_sql() -> Any:
    """SQL expression: index into ``RATING_BUCKETS`` of the opponent's
    rating, NULL when the opponent is unrated or outside every bucket."""
    opp = case(
        (Game.user_color == "white", Game.black_rating),
        (Game.user_color == "black", Game.white_rating),
    )
    return case(
        *[((opp >= low) & (opp < high), i) for i, (_label, low, high) in enumerate(RATING_BUCKETS)],
        else_=None,
    )


async def get_rating_performance(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None = None,
    until: datetime | None = None,
    time_class: str | None = None,
) -> list[dict]:
    """Win rate and accuracy bucketed by opponent rating, per source.

    One row per (source, bucket) with games, the sources in ``PROVIDERS``
    order and the buckets low to high within each; every row carries its
    ``provider``. A player with one account gets one row per bucket, as
    before. Ratings of different tempos come from different rating pools;
    pass a ``time_class`` to keep them apart.

    One query: the user's CPL is summed per game first (so a game counts
    once in the W/D/L columns however many moves it has), then the games
    are grouped by the opponent's rating bucket.
    """
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None)]
    if since is not None:
        filters.append(Game.played_at >= since)
    if until is not None:
        filters.append(Game.played_at < until)
    filters += time_class_filter(time_class)

    cpl = capped_cpl_sql()
    per_game = (
        select(
            Game.provider.label("provider"),
            _opponent_bucket_sql().label("bucket"),
            Game.user_result.label("user_result"),
            case((decided_sql(), 1), else_=0).label("decided"),
            func.count(GameMove.id).label("cpl_n"),
            func.sum(cpl).label("cpl_sum"),
        )
        .select_from(Game)
        .outerjoin(GameMove, and_(
            GameMove.game_id == Game.id,
            GameMove.is_user_move.is_(True),
            GameMove.cp_loss.isnot(None),
        ))
        .where(and_(*filters))
        .group_by(Game.id)
        .subquery()
    )
    rows = (await session.execute(
        select(
            per_game.c.provider,
            per_game.c.bucket,
            # Only win/draw/loss games: an "unknown" result is neither, and
            # must not end up among the losses or the denominator. The CPL
            # still covers every analysed game of the bucket.
            func.sum(per_game.c.decided).label("n"),
            func.sum(case((per_game.c.user_result == "win", 1), else_=0)).label("wins"),
            func.sum(case((per_game.c.user_result == "draw", 1), else_=0)).label("draws"),
            func.sum(case((per_game.c.user_result == "loss", 1), else_=0)).label("losses"),
            func.sum(per_game.c.cpl_n).label("cpl_n"),
            func.sum(per_game.c.cpl_sum).label("cpl_sum"),
        )
        .where(per_game.c.bucket.isnot(None))
        .group_by(per_game.c.provider, per_game.c.bucket)
    )).all()
    by_bucket = {(r.provider, int(r.bucket)): r for r in rows}
    order = {p: i for i, p in enumerate(PROVIDERS)}
    providers = sorted({r.provider for r in rows}, key=lambda p: (order.get(p, 99), p))

    results = []
    for provider in providers:
        results.extend(_rows_of(provider, by_bucket))
    return results


def _rows_of(provider: str, by_bucket: dict[tuple[str, int], Any]) -> list[dict[str, Any]]:
    results = []
    for i, (label, low, high) in enumerate(RATING_BUCKETS):
        row = by_bucket.get((provider, i))
        n = int(row.n or 0) if row is not None else 0
        if row is None or n == 0:
            continue
        cpl_n = int(row.cpl_n or 0)
        avg_cpl = float(row.cpl_sum or 0) / cpl_n if cpl_n else 0.0
        results.append({
            "provider": provider,
            "bucket": label,
            "low": low,
            "high": high,
            "games": n,
            "wins": int(row.wins or 0),
            "draws": int(row.draws or 0),
            "losses": int(row.losses or 0),
            "win_rate": round((row.wins or 0) / n, 3),
            "avg_cpl": round(avg_cpl, 1),
        })

    return results
