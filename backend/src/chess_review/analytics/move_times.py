"""Thinking time per move: quick moves in critical moments, and how the
clock is spent over the game.

The time spent on a move is stored per move (``GameMove.time_spent_ms``,
``util.time_control.move_times``): the mover's previous clock reading plus
the increment minus this reading. Only clocked tempos (daily games have no
running clock) and analysed games (the grades and phases come from the
analysis) take part.

**Your usual time** is the mean time you spent per move in games of the same
time control within the selected range and tempo. Per time control rather
than per tempo, because one tempo mixes controls with very different
budgets (a 10-minute and a 30-minute game are both rapid): "a quarter of
your usual time" then means the same thing in every game.

**Quick errors**: your mistakes, blunders and misses, split by the time
spent on them relative to your usual time. An error made in under a quarter
of your usual time is *impulsive*; one made that quickly while at least half
of the starting time was still on the clock (read before the move) had no
clock excuse.

**Time over the game**: per phase your mean time per move and your error
rate, and the clock you had (as a share of the starting time) when you made
your first move of the middlegame and of the endgame.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Float, and_, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import mover_eval
from chess_review.models import Game, GameMove
from chess_review.util.time_control import parse_time_control

ERROR_CLASSES = ("mistake", "blunder", "miss")

# (key, label, lowest ratio to your usual time, highest). Quickest first.
RATIO_BUCKETS: list[tuple[str, str, float, float | None]] = [
    ("<25%", "Under a quarter of your usual time", 0.0, 0.25),
    ("25-50%", "A quarter to half of your usual time", 0.25, 0.5),
    ("50-100%", "Half to all of your usual time", 0.5, 1.0),
    ("100-200%", "Up to twice your usual time", 1.0, 2.0),
    (">200%", "More than twice your usual time", 2.0, None),
]
IMPULSIVE_MAX_RATIO = 0.25
# "Plenty of time": at least this share of the starting time on the clock
# before the move (the top bucket of the time-pressure page).
PLENTY_OF_TIME_FRACTION = 0.5

PHASES = ("opening", "middlegame", "endgame")
EXAMPLES = 12


def ratio_bucket(ratio: float) -> int:
    """Index into :data:`RATIO_BUCKETS` for a time spent / usual time ratio."""
    for i, (_key, _label, _low, high) in enumerate(RATIO_BUCKETS):
        if high is None or ratio < high:
            return i
    return len(RATIO_BUCKETS) - 1


async def get_move_times(
    session: AsyncSession,
    player_id: uuid.UUID,
    time_class: str = "blitz",
    since: datetime | None = None,
    examples: int = EXAMPLES,
) -> dict[str, Any]:
    """Quick errors and time per phase for the user's moves in one tempo.

    Returns ``time_class``, ``games``, ``moves`` (your moves with a time),
    ``usual_times`` (per time control: ``time_control``, ``moves``,
    ``usual_ms``), ``errors`` (errors with a time), ``impulsive_errors``,
    ``impulsive_share``, ``impulsive_with_plenty`` (of the impulsive
    errors, made with plenty of time on the clock), ``buckets`` (per
    ratio bucket: ``moves``, ``errors``, ``error_rate``, ``share_of_errors``),
    ``phases`` (per phase: ``moves``, ``avg_spent_ms``, ``errors``,
    ``error_rate``, and for middlegame and endgame ``games_reached``,
    ``clock_at_start_fraction``, ``clock_at_start_ms``) and ``examples``
    (impulsive errors with plenty of time, newest first).
    """
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        Game.time_class == time_class,
        GameMove.is_user_move.is_(True),
        GameMove.time_spent_ms.isnot(None),
        GameMove.classification.isnot(None),
    ]
    if since is not None:
        filters.append(Game.played_at >= since)
    # Your usual time per time control (the moves' spent time is never NULL
    # here, and a reading of the clock comes with it).
    totals_rows = (await session.execute(
        select(
            Game.time_control, func.count(), func.sum(GameMove.time_spent_ms),
            func.count(func.distinct(GameMove.game_id)),
        )
        .join(Game, Game.id == GameMove.game_id)
        .where(and_(*filters))
        .group_by(Game.time_control)
    )).all()
    totals = {tc: (int(n), int(total or 0)) for tc, n, total, _g in totals_rows}
    games_by_tc = {tc: int(g) for tc, _n, _t, g in totals_rows}
    controls = {tc: parse_time_control(tc) for tc in totals}
    usual = {
        tc: total / n for tc, (n, total) in totals.items()
        if n and total > 0 and controls[tc] is not None
    }
    if usual:
        filters.append(Game.time_control.in_(list(usual)))
    usual_sql = case(*[(Game.time_control == tc, ms) for tc, ms in usual.items()], else_=None)
    ratio = cast(GameMove.time_spent_ms, Float) / usual_sql
    bucket_sql = case(
        *[(ratio < high, i) for i, (_k, _l, _lo, high) in enumerate(RATIO_BUCKETS) if high is not None],
        else_=len(RATIO_BUCKETS) - 1,
    )
    is_error = case((GameMove.classification.in_(ERROR_CLASSES), 1), else_=0)

    buckets = [[0, 0] for _ in RATIO_BUCKETS]  # moves, errors
    phase_stats = {ph: [0, 0, 0] for ph in PHASES}  # moves, spent sum, errors
    games = 0
    impulsive = impulsive_plenty = errors = 0
    example_keys: list[Any] = []
    reached: dict[str, list[tuple[float, int]]] = {ph: [] for ph in PHASES}
    if usual:
        # One pass for the buckets and the phases together.
        for idx, phase, n, spent, errs in (await session.execute(
            select(
                bucket_sql.label("b"), GameMove.phase, func.count(),
                func.sum(GameMove.time_spent_ms), func.sum(is_error),
            )
            .join(Game, Game.id == GameMove.game_id)
            .where(and_(*filters))
            .group_by("b", GameMove.phase)
        )).all():
            buckets[int(idx)][0] += int(n)
            buckets[int(idx)][1] += int(errs or 0)
            if phase in phase_stats:
                ps = phase_stats[phase]
                ps[0] += int(n)
                ps[1] += int(spent or 0)
                ps[2] += int(errs or 0)
        # A game has one time control, so this counts every game once.
        games = sum(games_by_tc[tc] for tc in usual)

        def clock_before(clock: int, spent: int, tc: str) -> int:
            """The clock before the move: this reading plus the time spent
            minus the increment that came with the move."""
            control = controls[tc]
            assert control is not None
            return clock + spent - control.increment_seconds * 1000

        # Errors only, newest first: the quick ones and their clock.
        for r in (await session.execute(
            select(
                GameMove.game_id, GameMove.ply, GameMove.time_spent_ms, GameMove.clock_remaining_ms,
                Game.time_control,
            )
            .join(Game, Game.id == GameMove.game_id)
            .where(and_(*filters), GameMove.classification.in_(ERROR_CLASSES))
            .order_by(Game.played_at.desc(), GameMove.game_id, GameMove.ply)
        )).all():
            errors += 1
            usual_ms = usual[r.time_control]
            if r.time_spent_ms >= IMPULSIVE_MAX_RATIO * usual_ms:
                continue
            impulsive += 1
            control = controls[r.time_control]
            assert control is not None
            before = clock_before(r.clock_remaining_ms, r.time_spent_ms, r.time_control)
            if before >= PLENTY_OF_TIME_FRACTION * control.base_seconds * 1000:
                impulsive_plenty += 1
                if len(example_keys) < examples:
                    example_keys.append((r, usual_ms, before))

        # The clock before your first move of each phase in each game.
        rn = func.row_number().over(
            partition_by=(GameMove.game_id, GameMove.phase), order_by=GameMove.ply,
        ).label("rn")
        firsts = (
            select(
                GameMove.phase, GameMove.time_spent_ms, GameMove.clock_remaining_ms,
                Game.time_control, rn,
            )
            .join(Game, Game.id == GameMove.game_id)
            .where(and_(*filters), GameMove.phase.in_(PHASES[1:]))
            .subquery()
        )
        for phase, spent, clock, tc in (await session.execute(
            select(firsts.c.phase, firsts.c.time_spent_ms, firsts.c.clock_remaining_ms,
                   firsts.c.time_control)
            .where(firsts.c.rn == 1)
        )).all():
            control = controls[tc]
            assert control is not None
            before = clock_before(clock, spent, tc)
            reached[phase].append((before / (control.base_seconds * 1000), before))

    phases_out = []
    for ph in PHASES:
        n, spent, errs = phase_stats[ph]
        entry: dict[str, Any] = {
            "phase": ph,
            "moves": n,
            "avg_spent_ms": round(spent / n) if n else None,
            "errors": errs,
            "error_rate": round(errs / n, 4) if n else None,
        }
        if ph != "opening":
            got = reached[ph]
            entry["games_reached"] = len(got)
            entry["clock_at_start_fraction"] = (
                round(sum(f for f, _ in got) / len(got), 3) if got else None
            )
            entry["clock_at_start_ms"] = round(sum(ms for _, ms in got) / len(got)) if got else None
        phases_out.append(entry)

    example_rows = await _example_details(session, [e[0] for e in example_keys])
    examples_out = []
    for r, usual_ms, clock_before in example_keys:
        d = example_rows.get((r.game_id, r.ply))
        if d is None:
            continue
        examples_out.append({
            **d,
            "time_spent_ms": r.time_spent_ms,
            "usual_ms": round(usual_ms),
            "clock_before_ms": clock_before,
            "time_control": r.time_control,
        })

    moves_used = sum(b[0] for b in buckets)
    return {
        "time_class": time_class,
        "games": games,
        "moves": moves_used,
        "usual_times": [
            {"time_control": tc, "moves": totals[tc][0], "usual_ms": round(ms)}
            for tc, ms in sorted(usual.items(), key=lambda kv: (-totals[kv[0]][0], kv[0]))
            if controls.get(tc) is not None
        ],
        "errors": errors,
        "impulsive_errors": impulsive,
        "impulsive_share": round(impulsive / errors, 4) if errors else None,
        "impulsive_with_plenty": impulsive_plenty,
        "plenty_fraction": PLENTY_OF_TIME_FRACTION,
        "impulsive_max_ratio": IMPULSIVE_MAX_RATIO,
        "buckets": [
            {
                "bucket": key,
                "label": label,
                "min_ratio": low,
                "max_ratio": high,
                "moves": m,
                "errors": e,
                "error_rate": round(e / m, 4) if m else None,
                "share_of_errors": round(e / errors, 4) if errors else None,
            }
            for (key, label, low, high), (m, e) in zip(RATIO_BUCKETS, buckets)
        ],
        "phases": phases_out,
        "examples": examples_out,
    }


async def _example_details(
    session: AsyncSession, rows: list[Any],
) -> dict[tuple[uuid.UUID, int], dict[str, Any]]:
    """The example-card fields (move, grade, loss, opening, result, date)
    of a few (game, ply) moves."""
    if not rows:
        return {}
    game_ids = list({r.game_id for r in rows})
    wanted = {(r.game_id, r.ply) for r in rows}
    detail = (await session.execute(
        select(
            GameMove.game_id, GameMove.ply, GameMove.san, GameMove.classification,
            GameMove.cp_loss, GameMove.eval_before_cp, GameMove.eval_after_cp,
            GameMove.phase, Game.opening_name, Game.user_result, Game.played_at,
        )
        .join(Game, Game.id == GameMove.game_id)
        .where(GameMove.game_id.in_(game_ids), GameMove.is_user_move.is_(True))
    )).all()
    out: dict[tuple[uuid.UUID, int], dict[str, Any]] = {}
    for d in detail:
        if (d.game_id, d.ply) not in wanted:
            continue
        out[(d.game_id, d.ply)] = {
            "game_id": str(d.game_id),
            "ply": d.ply,
            "san": d.san,
            "classification": d.classification,
            "cp_loss": d.cp_loss,
            "user_eval_before": mover_eval(d.eval_before_cp, d.ply),
            "user_eval_after": mover_eval(d.eval_after_cp, d.ply),
            "phase": d.phase,
            "opening_name": d.opening_name,
            "user_result": d.user_result,
            "played_at": d.played_at.isoformat() if d.played_at else None,
        }
    return out
