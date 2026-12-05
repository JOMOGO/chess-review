"""How the player's games end: the reasons per result, and three endings
worth a second look.

* **Lost on time**: losses by timeout, with the eval at the moment the flag
  fell (the position after the last move): winning, balanced or lost. Only
  clocked games get an eval; a daily game lost on time is counted but has
  no flag moment (the player stopped moving for days).
* **Resigned in a holdable position**: losses by resignation whose last eval
  was not clearly lost.
* **Drawn from a won position**: draws by agreement, repetition or
  stalemate while the player held a won position at the end.

"Won" and "lost" come from ``analysis/winning.py``: a won position is the
shared sustained-run definition (at least +200 for four consecutive plies),
a clearly lost single eval is at most -200 from the player's point of view
(a forced mate against counts as lost). "Holdable" means not clearly lost.

The reason distribution covers every game with a result in the range (it
needs no analysis); the three eval-based endings only look at analysed
games, and say how many of the games of that kind were analysed.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analysis.winning import (
    WINNING_CP,
    WON_MIN_PLIES,
    eval_outlook,
    won_run_starts,
)
from chess_review.analytics.common import (
    CLOCKED_TIME_CLASSES,
    DECIDED_RESULTS,
    time_class_filter,
)
from chess_review.ingestion.termination import (
    CHOSEN_DRAWS,
    RESIGNATION,
    TERMINATIONS,
    TIMEOUT,
    UNKNOWN,
)
from chess_review.models import Game, GameMove

# Example games listed per ending, newest first.
EXAMPLES_PER_ENDING = 12


def _opponent_rating_sql() -> Any:
    return case((Game.user_color == "white", Game.black_rating), else_=Game.white_rating)


def _reason(stored: str | None) -> str:
    return stored if stored in TERMINATIONS else UNKNOWN


def drawn_from_won(user_evals: list[tuple[int, int | None]]) -> bool:
    """The player held a won position (``analysis/winning.py``) after the
    last ply or the one before it. ``user_evals`` are ``(ply, eval)`` from
    the player's point of view, in ply order, ending with the last ply.

    The ply before counts too because the move that ends a game in a draw
    can itself throw the win away: a stalemating move leaves a 0.00
    position, and so can the move into a repetition."""
    starts = won_run_starts(user_evals)
    return any(s is not None for s in starts[-2:])


async def get_game_endings(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None = None,
    time_class: str | None = None,
    examples: int = EXAMPLES_PER_ENDING,
) -> dict[str, Any]:
    """Reasons per result and the three endings above. See the module
    docstring for the definitions.

    Returns ``games`` (games with a result), ``analyzed_games``,
    ``outcomes`` (win, draw, loss: ``games`` and ``reasons`` with counts,
    in the order of ``TERMINATIONS``), ``unknown_reason_games``,
    ``time_losses``, ``resigned_holdable``, ``drawn_from_won`` and
    ``thresholds``. Each example is enough to open the game at its final
    position (``final_ply``).
    """
    filters = [Game.player_id == player_id, Game.user_result.in_(DECIDED_RESULTS)]
    if since is not None:
        filters.append(Game.played_at >= since)
    filters += time_class_filter(time_class)

    games = (await session.execute(
        select(
            Game.id, Game.user_result, Game.termination, Game.user_color,
            Game.played_at, Game.time_class, Game.opening_name, Game.ply_count,
            Game.analyzed_at, _opponent_rating_sql().label("opponent_rating"),
        )
        .where(and_(*filters))
        .order_by(Game.played_at.desc(), Game.id)
    )).all()

    reasons: dict[str, Counter[str]] = {r: Counter() for r in DECIDED_RESULTS}
    for g in games:
        reasons[g.user_result][_reason(g.termination)] += 1

    # The last WON_MIN_PLIES + 1 plies of each analysed game whose ending
    # needs an eval: enough to see a won run at the last two plies.
    wanted = {
        g.id for g in games
        if g.analyzed_at is not None and (
            (g.user_result == "loss" and g.termination in (TIMEOUT, RESIGNATION))
            or (g.user_result == "draw" and g.termination in CHOSEN_DRAWS)
        )
    }
    tail: dict[uuid.UUID, list[tuple[int, int | None]]] = {}
    if wanted:
        move_rows = (await session.execute(
            select(GameMove.game_id, GameMove.ply, GameMove.eval_after_cp, Game.user_color)
            .join(Game, Game.id == GameMove.game_id)
            .where(
                and_(*filters),
                Game.analyzed_at.isnot(None),
                or_(
                    and_(Game.user_result == "loss", Game.termination.in_((TIMEOUT, RESIGNATION))),
                    and_(Game.user_result == "draw", Game.termination.in_(CHOSEN_DRAWS)),
                ),
                GameMove.ply >= Game.ply_count - WON_MIN_PLIES,
            )
            .order_by(GameMove.game_id, GameMove.ply)
        )).all()
        for gid, ply, cp, colour in move_rows:
            if gid not in wanted:
                continue
            sign = 1 if colour == "white" else -1
            tail.setdefault(gid, []).append((ply, None if cp is None else sign * cp))

    def final_eval(gid: uuid.UUID) -> int | None:
        entries = tail.get(gid)
        return entries[-1][1] if entries else None

    def example(g: Any, eval_cp: int | None) -> dict[str, Any]:
        return {
            "game_id": str(g.id),
            "played_at": g.played_at.isoformat() if g.played_at else None,
            "user_result": g.user_result,
            "termination": _reason(g.termination),
            "time_class": g.time_class,
            "opening_name": g.opening_name,
            "opponent_rating": g.opponent_rating,
            "user_color": g.user_color,
            "final_ply": g.ply_count,
            "final_eval_cp": eval_cp,
        }

    time_losses = [g for g in games if g.user_result == "loss" and g.termination == TIMEOUT]
    outlook: Counter[str] = Counter()
    time_examples: list[dict[str, Any]] = []
    for g in time_losses:
        # A daily game is lost on time by not moving for days: no flag
        # falling in a position, so no eval "at the flag".
        if g.time_class not in CLOCKED_TIME_CLASSES:
            continue
        cp = final_eval(g.id)
        if cp is None:
            continue
        view = eval_outlook(cp)
        outlook[view] += 1
        if view != "lost" and len(time_examples) < examples:
            time_examples.append(example(g, cp))

    resignations = [g for g in games if g.user_result == "loss" and g.termination == RESIGNATION]
    resigned_analyzed = 0
    resigned_holdable: list[dict[str, Any]] = []
    resigned_count = 0
    for g in resignations:
        cp = final_eval(g.id)
        if cp is None:
            continue
        resigned_analyzed += 1
        if eval_outlook(cp) != "lost":
            resigned_count += 1
            if len(resigned_holdable) < examples:
                resigned_holdable.append(example(g, cp))

    chosen_draws = [g for g in games if g.user_result == "draw" and g.termination in CHOSEN_DRAWS]
    draws_analyzed = 0
    drawn_count = 0
    drawn_examples: list[dict[str, Any]] = []
    for g in chosen_draws:
        entries = tail.get(g.id)
        if not entries:
            continue
        draws_analyzed += 1
        if drawn_from_won(entries):
            drawn_count += 1
            if len(drawn_examples) < examples:
                drawn_examples.append(example(g, entries[-1][1]))

    analyzed_time = sum(outlook.values())
    return {
        "games": len(games),
        "analyzed_games": sum(1 for g in games if g.analyzed_at is not None),
        "outcomes": [
            {
                "result": result,
                "games": sum(reasons[result].values()),
                "reasons": [
                    {"reason": r, "count": reasons[result][r]}
                    for r in TERMINATIONS if reasons[result][r]
                ],
            }
            for result in DECIDED_RESULTS
        ],
        "unknown_reason_games": sum(c[UNKNOWN] for c in reasons.values()),
        "time_losses": {
            "losses": sum(reasons["loss"].values()),
            "count": len(time_losses),
            "daily": sum(1 for g in time_losses if g.time_class not in CLOCKED_TIME_CLASSES),
            "time_wins": reasons["win"][TIMEOUT],
            "analyzed": analyzed_time,
            "winning": outlook["winning"],
            "balanced": outlook["balanced"],
            "lost": outlook["lost"],
            "holdable": outlook["winning"] + outlook["balanced"],
            "examples": time_examples,
        },
        "resigned_holdable": {
            "resignations": len(resignations),
            "analyzed": resigned_analyzed,
            "count": resigned_count,
            "examples": resigned_holdable,
        },
        "drawn_from_won": {
            "draws": len(chosen_draws),
            "analyzed": draws_analyzed,
            "count": drawn_count,
            "examples": drawn_examples,
        },
        "thresholds": {"winning_cp": WINNING_CP, "won_min_plies": WON_MIN_PLIES},
    }
