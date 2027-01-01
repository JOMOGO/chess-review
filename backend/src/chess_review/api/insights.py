"""Insight endpoints."""

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal, TypeVar

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.accuracy import get_accuracy_trend
from chess_review.analytics.cache import insights_cache
from chess_review.analytics.clock_comparison import get_clock_comparison
from chess_review.analytics.common import ClockedTimeClass, TimeClass
from chess_review.analytics.endgames import get_endgame_examples, get_endgame_summary
from chess_review.analytics.endings import get_game_endings
from chess_review.analytics.motifs import get_motif_examples, get_motif_summary
from chess_review.analytics.move_times import get_move_times
from chess_review.analytics.punishment import get_punishment
from chess_review.analytics.rating_history import get_rating_history
from chess_review.analytics.opening_tree import build_opening_tree
from chess_review.analytics.openings_winrate import get_opening_stats
from chess_review.analytics.phase_split import get_phase_examples, get_phase_performance
from chess_review.analytics.rating_performance import get_rating_performance
from chess_review.analytics.recommendations import get_recommendations
from chess_review.analytics.time_pressure import get_time_pressure, get_time_pressure_auto
from chess_review.api.deps import parse_timestamp, require_player
from chess_review.db import get_session

# Every endpoint answers 404 for an unknown player (one shared check), and
# serves its answer through the in-process cache (``_cached``).
router = APIRouter(
    prefix="/players/{player_id}/insights",
    tags=["insights"],
    dependencies=[Depends(require_player)],
)

# ``time_class`` (tempo) on every endpoint: one of the stored tempos
# (``analytics.common.TIME_CLASSES``); left out = all tempos together. Any
# other value is answered with 422 by FastAPI's validation instead of being
# silently ignored. Time pressure needs a running clock, so it takes only
# the live tempos (``CLOCKED_TIME_CLASSES``).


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
# A live time control as stored ("600", "600+5"); anything else is a 422. In
# a URL the "+" is written %2B.
TimeControlParam = Annotated[
    str | None, Query(max_length=12, pattern=r"^[0-9]{1,6}(\+[0-9]{1,4})?$"),
]


T = TypeVar("T")


async def _cached(
    session: AsyncSession,
    player_id: uuid.UUID,
    name: str,
    params: dict[str, object],
    compute: Callable[[], Awaitable[T]],
) -> T:
    """Serve the answer from the in-process cache (``analytics/cache.py``),
    keyed on the endpoint and its raw parameters (the range token, not the
    resolved timestamp)."""
    ranged = params.get("range") not in (None, "all") or params.get("since") is not None
    key = (name, tuple(sorted(params.items())))
    return await insights_cache.get_or_compute(
        session, player_id, key, compute, ranged=ranged,
    )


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
    since = _resolve_since(range, None)

    async def compute() -> dict[str, object]:
        nodes = await build_opening_tree(
            session, player_id, max_ply, min_visits,
            since=since, color=color, time_class=time_class,
        )
        return {"nodes": nodes}

    return await _cached(session, player_id, "opening-tree", {
        "min_visits": min_visits, "max_ply": max_ply, "range": range,
        "color": color, "time_class": time_class,
    }, compute)


@router.get("/phase-performance")
async def phase_performance(
    player_id: uuid.UUID,
    since: str | None = None,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    cutoff = _resolve_since(range, since)
    return await _cached(session, player_id, "phase-performance", {
        "since": since, "range": range, "time_class": time_class,
    }, lambda: get_phase_performance(session, player_id, cutoff, time_class=time_class))


@router.get("/phase-performance/{phase}")
async def phase_examples(
    player_id: uuid.UUID,
    phase: str,
    limit: ExampleLimit = 20,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "phase-examples", {
        "phase": phase, "limit": limit, "range": range, "time_class": time_class,
    }, lambda: get_phase_examples(
        session, player_id, phase, limit=limit, since=cutoff, time_class=time_class,
    ))


@router.get("/time-pressure")
async def time_pressure(
    player_id: uuid.UUID,
    time_class: ClockedTimeClass | None = None,
    range: Range | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Without ``time_class`` the tempo with the most clocked games in the
    range is chosen (``get_time_pressure_auto``); the answer's
    ``time_class`` says which."""
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "time-pressure", {
        "range": range, "time_class": time_class,
    }, lambda: (
        get_time_pressure(session, player_id, time_class, since=cutoff)
        if time_class is not None
        else get_time_pressure_auto(session, player_id, since=cutoff)
    ))


@router.get("/move-times")
async def move_times(
    player_id: uuid.UUID,
    time_class: ClockedTimeClass = "blitz",
    range: Range | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "move-times", {
        "range": range, "time_class": time_class,
    }, lambda: get_move_times(session, player_id, time_class, since=cutoff))


@router.get("/clock-comparison")
async def clock_comparison(
    player_id: uuid.UUID,
    time_class: ClockedTimeClass = "blitz",
    range: Range | None = None,
    time_control: TimeControlParam = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Without ``time_control``, or with one that has no usable games in the
    range, a control is chosen; the answer's ``time_control`` and
    ``chosen_by`` say which and how."""
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "clock-comparison", {
        "range": range, "time_class": time_class, "time_control": time_control,
    }, lambda: get_clock_comparison(
        session, player_id, time_class, since=cutoff, time_control=time_control,
    ))


@router.get("/game-endings")
async def game_endings(
    player_id: uuid.UUID,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "game-endings", {
        "range": range, "time_class": time_class,
    }, lambda: get_game_endings(session, player_id, since=cutoff, time_class=time_class))


@router.get("/rating-history")
async def rating_history(
    player_id: uuid.UUID,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "rating-history", {
        "range": range, "time_class": time_class,
    }, lambda: get_rating_history(session, player_id, since=cutoff, time_class=time_class))


@router.get("/punishment")
async def punishment(
    player_id: uuid.UUID,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    motif: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "punishment", {
        "range": range, "time_class": time_class, "motif": motif,
    }, lambda: get_punishment(
        session, player_id, since=cutoff, time_class=time_class, motif=motif,
    ))


@router.get("/accuracy-trend")
async def accuracy_trend(
    player_id: uuid.UUID,
    time_class: TimeClass | None = None,
    range: Range | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "accuracy-trend", {
        "range": range, "time_class": time_class,
    }, lambda: get_accuracy_trend(session, player_id, time_class, since=cutoff))


@router.get("/opening-stats")
async def opening_stats(
    player_id: uuid.UUID,
    min_games: MinCount = 3,
    color: Color | None = None,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "opening-stats", {
        "min_games": min_games, "color": color, "range": range, "time_class": time_class,
    }, lambda: get_opening_stats(
        session, player_id, min_games, color, since=cutoff, time_class=time_class,
    ))


@router.get("/rating-performance")
async def rating_performance(
    player_id: uuid.UUID,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "rating-performance", {
        "range": range, "time_class": time_class,
    }, lambda: get_rating_performance(
        session, player_id, since=cutoff, time_class=time_class,
    ))


@router.get("/recommendations")
async def recommendations(
    player_id: uuid.UUID,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "recommendations", {
        "range": range, "time_class": time_class,
    }, lambda: get_recommendations(
        session, player_id, since=cutoff, time_class=time_class,
    ))


@router.get("/motifs")
async def motifs(
    player_id: uuid.UUID,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "motifs", {
        "range": range, "time_class": time_class,
    }, lambda: get_motif_summary(session, player_id, since=cutoff, time_class=time_class))


@router.get("/motifs/{motif}")
async def motif_examples(
    player_id: uuid.UUID,
    motif: str,
    limit: ExampleLimit = 20,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "motif-examples", {
        "motif": motif, "limit": limit, "range": range, "time_class": time_class,
    }, lambda: get_motif_examples(
        session, player_id, motif, limit=limit, since=cutoff, time_class=time_class,
    ))


@router.get("/endgames")
async def endgames(
    player_id: uuid.UUID,
    min_reached: MinCount = 2,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "endgames", {
        "min_reached": min_reached, "range": range, "time_class": time_class,
    }, lambda: get_endgame_summary(
        session, player_id, since=cutoff, min_reached=min_reached, time_class=time_class,
    ))


@router.get("/endgames/{bucket}")
async def endgame_examples(
    player_id: uuid.UUID,
    bucket: str,
    limit: ExampleLimit = 20,
    range: Range | None = None,
    time_class: TimeClass | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    cutoff = _resolve_since(range, None)
    return await _cached(session, player_id, "endgame-examples", {
        "bucket": bucket, "limit": limit, "range": range, "time_class": time_class,
    }, lambda: get_endgame_examples(
        session, player_id, bucket, limit=limit, since=cutoff, time_class=time_class,
    ))
