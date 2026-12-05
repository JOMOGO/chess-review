"""Win rate breakdown by opening."""

import uuid
from datetime import datetime

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import capped_cpl_sql, count_decided_sql, time_class_filter
from chess_review.models import Game, GameMove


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

    results = []
    for r in rows:
        n = r.games
        cpl_row = cpl_by_group.get((r.eco, r.opening_name, r.user_color))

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
            "score_rate": round((r.wins + 0.5 * r.draws) / n, 3),
            "avg_cpl": round(float(cpl_row or 0), 1),
            "last_played_at": r.last_played_at.isoformat() if r.last_played_at else None,
        })

    return results
