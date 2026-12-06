"""Time pressure curve: CPL bucketed by the share of the starting time left.

Buckets are relative to each game's own starting time (from
``Game.time_control``), so one set of buckets means the same thing in
bullet, blitz and rapid: "under 10 % of your time left" is 6 seconds in a
1-minute game and 90 seconds in a 15-minute game. Fixed-second buckets
(the previous design) put almost every rapid move in ">120s" and left that
bucket empty in bullet.

Bucket edges (fraction of the starting time left when the move was made):
>= 50 %, 25-50 %, 10-25 %, 5-10 %, < 5 %. Halving steps at the top, finer
steps at the bottom where play changes fastest. On a real history of ~100
analysed rapid games (mostly 15+10) the moves split 62 / 17 / 9 / 5 / 6 %
over these buckets and every bucket has 20+ games, so the detector can test
each of them; a handful of 1+0 bullet games also fills all five. An even
finer split (for instance < 2 %) would leave the bottom bucket nearly empty
for most players; merging 5-10 % and < 5 % would hide exactly the zone
where time trouble starts.

With an increment the clock can climb above the starting time; such moves
are in the top bucket (it is open-ended). Daily games have no starting time
and are not part of this analysis; games without clock data or with a
time control that cannot be read are counted and reported, not silently
dropped.
"""

import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Float, Integer, and_, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import CLOCKED_TIME_CLASSES, capped_cpl_sql
from chess_review.analytics.stats import ClusteredMean
from chess_review.models import Game, GameMove

# (key, readable label, lowest fraction of the starting time left, highest).
# The order is calmest first; the detector relies on that.
BUCKETS: list[tuple[str, str, float, float | None]] = [
    (">50%", "More than half of your starting time left", 0.50, None),
    ("25-50%", "A quarter to half of your starting time left", 0.25, 0.50),
    ("10-25%", "10-25% of your starting time left", 0.10, 0.25),
    ("5-10%", "5-10% of your starting time left", 0.05, 0.10),
    ("<5%", "Less than 5% of your starting time left", 0.0, 0.05),
]


def bucket_index(clock_ms: int, base_seconds: int) -> int:
    """Index into :data:`BUCKETS` for a clock reading in a game with this
    starting time."""
    fraction = clock_ms / (base_seconds * 1000)
    for i, (_key, _label, low, _high) in enumerate(BUCKETS):
        if fraction >= low:
            return i
    return len(BUCKETS) - 1


def _base_seconds_sql() -> Any:
    """SQL expression: the starting time in seconds from
    ``Game.time_control``, NULL when there is none. Accepts exactly what
    ``util.time_control.parse_time_control`` accepts: digits, optionally
    ``+`` and digits, a starting time above zero (daily games, ``"?"`` and
    malformed headers give NULL)."""
    tc = func.trim(Game.time_control, " \t\r\n")
    plus = func.instr(tc, "+")
    base_txt = case((plus > 0, func.substr(tc, 1, plus - 1)), else_=tc)
    inc_txt = case((plus > 0, func.substr(tc, plus + 1)), else_="0")
    valid = and_(
        base_txt != "", base_txt.op("NOT GLOB")("*[^0-9]*"),
        inc_txt != "", inc_txt.op("NOT GLOB")("*[^0-9]*"),
        cast(base_txt, Integer) > 0,
    )
    return case((valid, cast(base_txt, Integer)), else_=None)


# Bucket keys besides the indexes into BUCKETS.
_NO_TIME_CONTROL = -1
_NO_CLOCK = -2


def _bucket_sql(base: Any) -> Any:
    """SQL expression: index into :data:`BUCKETS` for the move's clock
    (same arithmetic as :func:`bucket_index`) in a game whose starting time
    is ``base`` seconds, ``_NO_TIME_CONTROL`` when the game has no readable
    starting time, ``_NO_CLOCK`` when the move has no clock reading."""
    fraction = cast(GameMove.clock_remaining_ms, Float) / (base * 1000)
    return case(
        (base.is_(None), _NO_TIME_CONTROL),
        (GameMove.clock_remaining_ms.is_(None), _NO_CLOCK),
        *[(fraction >= low, i) for i, (_k, _l, low, _h) in enumerate(BUCKETS[:-1])],
        else_=len(BUCKETS) - 1,
    )


async def get_time_pressure(
    session: AsyncSession,
    player_id: uuid.UUID,
    time_class: str = "blitz",
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, Any]:
    """CPL per clock bucket for the user's moves in one tempo.

    Returns ``{"time_class", "buckets", "games", "skipped", "time_controls"}``:

    * ``buckets``: one entry per non-empty bucket, calmest first, with
      ``bucket`` (short key), ``label`` (readable), ``min_fraction`` /
      ``max_fraction``, ``sample_size`` (moves), ``games`` (games the moves
      come from), ``avg_cpl``, ``cpl_sd`` / ``cpl_se`` (per-move standard
      deviation and the standard error of the mean with games as clusters,
      see ``analytics/stats.py``) and ``blunder_rate``;
    * ``games``: games that contributed moves;
    * ``skipped``: analysed games with scored moves that could not be used,
      split into ``no_clock`` (no clock readings) and
      ``unknown_time_control`` (no readable starting time);
    * ``time_controls``: the time controls of the games used, with counts.
    """
    by_class = await get_time_pressure_by_class(
        session, player_id, [time_class], since=since, until=until,
    )
    return by_class[time_class]


# The tempo shown when none is asked for and no tempo has clocked games.
DEFAULT_TIME_CLASS = "blitz"


async def get_time_pressure_auto(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, Any]:
    """:func:`get_time_pressure` for the tempo with the most games that
    contributed moves (analysed games with clock data) in the window: what
    the page shows before the user picks a tempo. A tie goes to the tempo
    with more moves, then to the first in ``CLOCKED_TIME_CLASSES``; without
    any such game it is :data:`DEFAULT_TIME_CLASS`. The chosen tempo is the
    result's ``time_class``."""
    by_class = await get_time_pressure_by_class(
        session, player_id, CLOCKED_TIME_CLASSES, since=since, until=until,
    )

    def weight(tc: str) -> tuple[int, int]:
        r = by_class[tc]
        return r["games"], sum(b["sample_size"] for b in r["buckets"])

    best = max(CLOCKED_TIME_CLASSES, key=weight)  # max keeps the first on a tie
    return by_class[best] if by_class[best]["games"] > 0 else by_class[DEFAULT_TIME_CLASS]


async def get_time_pressure_by_class(
    session: AsyncSession,
    player_id: uuid.UUID,
    time_classes: Sequence[str],
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """:func:`get_time_pressure` for several tempos in one query (per
    tempo the same result). The moves are aggregated in SQL per (game,
    bucket), which is what the clustered standard error needs."""
    game_filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        Game.time_class.in_(list(time_classes)),
    ]
    if since is not None:
        game_filters.append(Game.played_at >= since)
    if until is not None:
        game_filters.append(Game.played_at < until)

    # The starting time is read once per game (MATERIALIZED keeps SQLite
    # from copying the string parsing into the per-move expression).
    games = (
        select(
            Game.id.label("game_id"), Game.time_class, Game.time_control,
            _base_seconds_sql().label("base_seconds"),
        )
        .where(and_(*game_filters))
        .cte("tp_games")
        .prefix_with("MATERIALIZED")
    )
    cpl = capped_cpl_sql()
    bucket = _bucket_sql(games.c.base_seconds).label("bucket")
    rows = (await session.execute(
        select(
            games.c.time_class,
            GameMove.game_id,
            games.c.time_control,
            bucket,
            func.count().label("n"),
            func.sum(cpl).label("cpl_sum"),
            func.sum(cpl * cpl).label("cpl_sq"),
            # Misses count as blunders for time-pressure stats.
            func.sum(case(
                (GameMove.classification.in_(("blunder", "miss")), 1), else_=0,
            )).label("blunders"),
        )
        .join(games, GameMove.game_id == games.c.game_id)
        .where(
            GameMove.is_user_move.is_(True),
            GameMove.cp_loss.isnot(None),
            GameMove.classification.isnot(None),
        )
        .group_by(GameMove.game_id, bucket)
    )).all()

    per_class: dict[str, list[Any]] = {tc: [] for tc in time_classes}
    for r in rows:
        per_class.setdefault(r.time_class, []).append(r)
    return {tc: _summarise(tc, per_class.get(tc, [])) for tc in time_classes}


def _summarise(time_class: str, rows: Sequence[Any]) -> dict[str, Any]:
    """One tempo's result from its (game, bucket) aggregates."""
    per_bucket: dict[int, tuple[ClusteredMean, list[int]]] = {}
    unparsed: set[uuid.UUID] = set()
    seen: dict[uuid.UUID, str] = {}
    used: set[uuid.UUID] = set()
    for r in rows:
        seen[r.game_id] = r.time_control
        idx = int(r.bucket)
        if idx == _NO_TIME_CONTROL:
            unparsed.add(r.game_id)
            continue
        if idx == _NO_CLOCK:
            continue
        used.add(r.game_id)
        cm, b = per_bucket.setdefault(idx, (ClusteredMean(), [0]))
        cm.add(int(r.n), float(r.cpl_sum or 0), float(r.cpl_sq or 0))
        b[0] += int(r.blunders or 0)

    buckets = []
    for idx, (key, label, low, high) in enumerate(BUCKETS):
        if idx not in per_bucket:
            continue
        cm, b = per_bucket[idx]
        buckets.append({
            "bucket": key,
            "label": label,
            "min_fraction": low,
            "max_fraction": high,
            "sample_size": cm.n,
            "games": cm.games,
            "avg_cpl": round(cm.mean, 1),
            "cpl_sd": round(cm.sd, 1),
            "cpl_se": round(cm.se, 2),
            "blunder_rate": round(b[0] / cm.n, 4),
        })

    no_clock = len(set(seen) - used - unparsed)
    controls = Counter(seen[g] for g in used)
    return {
        "time_class": time_class,
        "buckets": buckets,
        "games": len(used),
        "skipped": {
            "no_clock": no_clock,
            "unknown_time_control": len(unparsed),
            "total": no_clock + len(unparsed),
        },
        "time_controls": [
            {"time_control": tc, "games": n}
            for tc, n in sorted(controls.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
    }
