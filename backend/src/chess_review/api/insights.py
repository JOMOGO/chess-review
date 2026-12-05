"""Insight endpoints."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.accuracy import get_accuracy_trend
from chess_review.analytics.common import ClockedTimeClass, TimeClass
from chess_review.analytics.endgames import get_endgame_examples, get_endgame_summary
from chess_review.analytics.motifs import get_motif_examples, get_motif_summary
from chess_review.analytics.opening_tree import build_opening_tree
from chess_review.analytics.openings_winrate import get_opening_stats
from chess_review.analytics.phase_split import get_phase_examples, get_phase_performance
from chess_review.analytics.rating_performance import get_rating_performance
from chess_review.analytics.recommendations import get_recommendations
from chess_review.analytics.time_pressure import get_time_pressure
from chess_review.api.deps import parse_timestamp, require_player
from chess_review.db import get_session

# Every endpoint answers 404 for an unknown player (one shared check).
router = APIRouter(
    prefix="/players/{player_id}/insights",
    tags=["insights"],
    dependencies=[Depends(require_player)],
)

# ``time_class`` (tempo) on every endpoint: one of chess.com's tempos
# (``analytics.common.TIME_CLASSES``); left out = all tempos together. Any
# other value is answered with 422 by FastAPI's validation instead of being
# silently ignored. Time pressure needs a running clock, so it takes only
# the three live tempos.


# Range tokens supported by every analytics endpoint. ``all`` means no filter.
# Any other value is a 422 (FastAPI validation), not a silent "all".
_RANGE_TO_DAYS = {
    "day": 1,
    "week": 7,
    "month": 30,
    "year": 365,
}
Range = Literal["day", "week", "month", "year", "all"]
Color = Literal["white", "black"]

# Bounds for the numeric query parameters. ``Annotated`` keeps the plain
# default, so the endpoint functions can still be called directly.
ExampleLimit = Annotated[int, Query(ge=1, le=100)]
MinCount = Annotated[int, Query(ge=1, le=1000)]
MaxPly = Annotated[int, Query(ge=1, le=60)]


def _resolve_since(range_: Range | None, since: str | None) -> datetime | None:
    """Pick the effective ``played_at >= X`` cutoff.

    ``range`` is the dropdown token (day/week/month/year/all). ``since`` is an
    explicit ISO-8601 timestamp override (kept for backwards compatibility);
    an unreadable one is a 422.
    """
    parsed = parse_timestamp(since, "since")
    if parsed is not None:
        return parsed
    if range_ and range_ != "all":
        return datetime.now(timezone.utc) - timedelta(days=_RANGE_TO_DAYS[range_])
    return None


@router.get("/opening-tree")
async def opening_tree(
    player_id: uuid.UUID,
    min_visits: MinCount = 5,
    max_ply: MaxPly = 24,
    range: Range | None = None,
    color: Color | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    nodes = await build_opening_tree(
        session, player_id, max_ply, min_visits,
        since=_resolve_since(range, None),
        color=color,
        time_class=time_class,
    )
    return {"nodes": nodes}


@router.get("/phase-performance")
async def phase_performance(
    player_id: uuid.UUID,
    since: str | None = None,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    return await get_phase_performance(
        session, player_id, _resolve_since(range, since), time_class=time_class,
    )


@router.get("/phase-performance/{phase}")
async def phase_examples(
    player_id: uuid.UUID,
    phase: str,
    limit: ExampleLimit = 20,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    return await get_phase_examples(
        session, player_id, phase, limit=limit,
        since=_resolve_since(range, None), time_class=time_class,
    )


@router.get("/time-pressure")
async def time_pressure(
    player_id: uuid.UUID,
    time_class: ClockedTimeClass = "blitz",
    range: Range | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict:
    return await get_time_pressure(
        session, player_id, time_class,
        since=_resolve_since(range, None),
    )


@router.get("/accuracy-trend")
async def accuracy_trend(
    player_id: uuid.UUID,
    time_class: TimeClass | None = None,
    range: Range | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    return await get_accuracy_trend(
        session, player_id, time_class,
        since=_resolve_since(range, None),
    )


@router.get("/opening-stats")
async def opening_stats(
    player_id: uuid.UUID,
    min_games: MinCount = 3,
    color: Color | None = None,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    return await get_opening_stats(
        session, player_id, min_games, color,
        since=_resolve_since(range, None), time_class=time_class,
    )


@router.get("/rating-performance")
async def rating_performance(
    player_id: uuid.UUID,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    return await get_rating_performance(
        session, player_id,
        since=_resolve_since(range, None), time_class=time_class,
    )


@router.get("/recommendations")
async def recommendations(
    player_id: uuid.UUID,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    return await get_recommendations(
        session, player_id,
        since=_resolve_since(range, None), time_class=time_class,
    )


@router.get("/motifs")
async def motifs(
    player_id: uuid.UUID,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    return await get_motif_summary(
        session, player_id,
        since=_resolve_since(range, None), time_class=time_class,
    )


@router.get("/motifs/{motif}")
async def motif_examples(
    player_id: uuid.UUID,
    motif: str,
    limit: ExampleLimit = 20,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    return await get_motif_examples(
        session, player_id, motif, limit=limit,
        since=_resolve_since(range, None), time_class=time_class,
    )


@router.get("/endgames")
async def endgames(
    player_id: uuid.UUID,
    min_reached: MinCount = 2,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    return await get_endgame_summary(
        session, player_id, since=_resolve_since(range, None),
        min_reached=min_reached, time_class=time_class,
    )


@router.get("/endgames/{bucket}")
async def endgame_examples(
    player_id: uuid.UUID,
    bucket: str,
    limit: ExampleLimit = 20,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    return await get_endgame_examples(
        session, player_id, bucket, limit=limit,
        since=_resolve_since(range, None), time_class=time_class,
    )
