"""Win rate breakdown by opening.

Besides the W/D/L split and CPL, each opening carries the average rating of
the opponents met in it, per source (chess.com's and Lichess's ratings are
different scales, so a row with games from both never gets one mixed
average) and, with enough games, a *recent form* note: the
score over the last ``RECENT_FORM_GAMES`` games in that opening against the
score over all its games in the range. Recent form is descriptive: five
games are far too few for a test, so it only says which way the last games
went, and only when the opening has at least ``RECENT_FORM_MIN_GAMES``
games (the last five are then at most half of them).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import (
    capped_cpl_sql,
    count_decided_sql,
    decided_sql,
    time_class_filter,
)
from chess_review.models import Game, GameMove

RECENT_FORM_GAMES = 5
RECENT_FORM_MIN_GAMES = 10
# Recent score this far above / below the overall score points up / down
# (0.15 of a point per game is three-quarters of a point over five games).
RECENT_FORM_MIN_GAP = 0.15

_POINTS = {"win": 1.0, "draw": 0.5}


def _opponent_rating_sql() -> Any:
    return case((Game.user_color == "white", Game.black_rating), else_=Game.white_rating)


def recent_form(recent_results: list[str], games: int, score_rate: float) -> dict[str, Any] | None:
    """Recent-form note for one opening, or ``None`` with too few games.

    ``recent_results`` are the user results of its newest games (at most
    ``RECENT_FORM_GAMES``, newest first); ``games`` and ``score_rate`` are
    over all its decided games in the range."""
    if games < RECENT_FORM_MIN_GAMES or not recent_results:
        return None
    n = len(recent_results)
    points = sum(_POINTS.get(r, 0.0) for r in recent_results)
    rate = points / n
    gap = rate - score_rate
    direction = "up" if gap >= RECENT_FORM_MIN_GAP else "down" if gap <= -RECENT_FORM_MIN_GAP else "flat"
    return {
        "games": n,
        "points": points,
        "score_rate": round(rate, 3),
        "direction": direction,
    }


async def _recent_results(
    session: AsyncSession, filters: list[Any],
) -> dict[tuple[str | None, str, str], list[str]]:
    """The newest ``RECENT_FORM_GAMES`` decided results per (eco, opening,
    colour), newest first, in one query."""
    rn = func.row_number().over(
        partition_by=(Game.eco, Game.opening_name, Game.user_color),
        order_by=(Game.played_at.desc(), Game.id.desc()),
    ).label("rn")
    ranked = (
        select(
            Game.eco, Game.opening_name, Game.user_color, Game.user_result,
            Game.played_at, rn,
        )
        .where(and_(*filters, decided_sql()))
        .subquery()
    )
    rows = (await session.execute(
        select(ranked.c.eco, ranked.c.opening_name, ranked.c.user_color, ranked.c.user_result)
        .where(ranked.c.rn <= RECENT_FORM_GAMES)
        .order_by(ranked.c.rn)
    )).all()
    out: dict[tuple[str | None, str, str], list[str]] = {}
    for eco, name, colour, result in rows:
        out.setdefault((eco, name, colour), []).append(result)
    return out


async def get_opening_stats(
    session: AsyncSession,
    player_id: uuid.UUID,
    min_games: int = 3,
    color: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    time_class: str | None = None,
) -> list[dict]:
    """Win/draw/loss rate and average CPL per opening.

    ``since``/``until`` bound ``played_at`` to ``[since, until)``;
    ``time_class`` limits it to one tempo.
    """
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        Game.opening_name.isnot(None),
        Game.opening_name != "",
        # Old imports stored chess.com's "Undefined" placeholder literally.
        # Excluding here covers existing DB rows; the ingestion path now
        # normalises this to NULL so new imports won't carry it.
        func.lower(Game.opening_name) != "undefined",
        func.lower(Game.opening_name) != "unknown",
    ]
    if color:
        filters.append(Game.user_color == color)
    if since is not None:
        filters.append(Game.played_at >= since)
    if until is not None:
        filters.append(Game.played_at < until)
    filters += time_class_filter(time_class)

    # Games without a result ("unknown") are not part of the W/D/L split, so
    # they don't count towards ``games`` (the rates' denominator) either.
    decided = count_decided_sql()
    rows = (await session.execute(
        select(
            Game.eco,
            Game.opening_name,
            Game.user_color,
            decided.label("games"),
            func.sum(case((Game.user_result == "win", 1), else_=0)).label("wins"),
            func.sum(case((Game.user_result == "draw", 1), else_=0)).label("draws"),
            func.sum(case((Game.user_result == "loss", 1), else_=0)).label("losses"),
            func.max(Game.played_at).label("last_played_at"),
            # Opponent ratings over the games that have one (sum and count
            # skip NULL), so a page that merges rows can still average them;
            # all games of the group, like the CPL column.
            func.sum(_opponent_rating_sql()).label("opponent_rating_total"),
            func.count(_opponent_rating_sql()).label("rated_games"),
        )
        .where(and_(*filters))
        .group_by(Game.eco, Game.opening_name, Game.user_color)
        .having(decided >= max(min_games, 1))
        .order_by(decided.desc())
    )).all()

    # Average capped CPL per (eco, opening, colour) group, in one query. A
    # separate query because joining the moves into the W/D/L aggregate
    # would count each game once per move.
    cpl_rows = (await session.execute(
        select(
            Game.eco,
            Game.opening_name,
            Game.user_color,
            func.avg(capped_cpl_sql()).label("avg_cpl"),
        )
        .join(GameMove, GameMove.game_id == Game.id)
        .where(and_(
            *filters,
            GameMove.is_user_move.is_(True),
            GameMove.cp_loss.isnot(None),
        ))
        .group_by(Game.eco, Game.opening_name, Game.user_color)
    )).all()
    cpl_by_group = {(c.eco, c.opening_name, c.user_color): c.avg_cpl for c in cpl_rows}
    # Opponent ratings per source, in a query of their own so the
    # ``min_games`` threshold above stays on the whole row.
    rating_rows = (await session.execute(
        select(
            Game.eco,
            Game.opening_name,
            Game.user_color,
            Game.provider,
            func.sum(_opponent_rating_sql()).label("total"),
            func.count(_opponent_rating_sql()).label("rated"),
        )
        .where(and_(*filters))
        .group_by(Game.eco, Game.opening_name, Game.user_color, Game.provider)
    )).all() if rows else []
    ratings_by_group: dict[tuple[str | None, str, str], dict[str, dict[str, int]]] = {}
    for rr in rating_rows:
        if not rr.rated:
            continue
        total, rated = int(rr.total or 0), int(rr.rated)
        ratings_by_group.setdefault((rr.eco, rr.opening_name, rr.user_color), {})[rr.provider] = {
            "total": total, "games": rated, "avg": round(total / rated),
        }
    recent = await _recent_results(session, filters) if rows else {}

    results = []
    for r in rows:
        n = r.games
        cpl_row = cpl_by_group.get((r.eco, r.opening_name, r.user_color))
        score_rate = (r.wins + 0.5 * r.draws) / n

        by_provider = ratings_by_group.get((r.eco, r.opening_name, r.user_color), {})
        results.append({
            "eco": r.eco,
            # ECO codes are 1 letter + 2 digits (e.g. B20). The leading letter
            # groups openings into the five canonical families (A/B/C/D/E).
            "parent_eco": r.eco[0] if r.eco else None,
            "opening_name": r.opening_name,
            "color": r.user_color,
            "games": n,
            "wins": r.wins,
            "draws": r.draws,
            "losses": r.losses,
            "win_rate": round(r.wins / n, 3),
            # Chess-standard performance score: win=1, draw=0.5, loss=0.
            "score_rate": round(score_rate, 3),
            # None when no move of the user's in these games has a CPL (for
            # instance games abandoned before the user's first move), so
            # the page shows a dash instead of a misleading 0.
            "avg_cpl": round(float(cpl_row), 1) if cpl_row is not None else None,
            "last_played_at": r.last_played_at.isoformat() if r.last_played_at else None,
            # The average when the rated games come from one source; None
            # when they come from both (see ``opponent_rating_by_provider``).
            "avg_opponent_rating": (
                round(r.opponent_rating_total / r.rated_games)
                if r.rated_games and len(by_provider) <= 1 else None
            ),
            # Over all sources together: only meaningful to average when
            # ``opponent_rating_by_provider`` has one source.
            "opponent_rating_total": int(r.opponent_rating_total or 0),
            "rated_games": int(r.rated_games or 0),
            # Per source with rated games: {"total", "games", "avg"}, so a
            # page that merges rows can average each source on its own.
            "opponent_rating_by_provider": by_provider,
            "recent_form": recent_form(
                recent.get((r.eco, r.opening_name, r.user_color), []), n, score_rate,
            ),
        })

    return results
