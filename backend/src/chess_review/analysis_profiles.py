"""Analysis profiles (Fast / Balanced / Thorough) and how long analysis
takes on this PC.

A profile sets the four analysis settings at once (``PROFILE_KEYS``). Values
that match no profile are "custom". The values come from measurements with
Stockfish 19 on a fixed set of eight games, 4 engines (engine time per game,
and the classification compared with a run without a node limit at deep
depth 25): Fast 18 s per game, 11% of the moves graded differently;
Balanced 54 s, 8%; Thorough 181 s, 6%; the earlier default (deep depth 25,
2 million nodes) 100 s, 7%. Two runs of one setting with only another hash
size already differ in about 12% of the moves, so the three profiles grade
about equally well on this sample; they differ in time, and Thorough stays
closest to the deepest analysis.

Time estimate (``estimate``), per game and per 100 games, for a setting on
this PC:

    engine nodes per game = positions × nodes per inventory search
                          + critical positions × nodes per deep search
    seconds per game      = nodes / (nodes per second of one engine while
                            all engines run, measured on this PC)
    seconds per 100 games = 100 × seconds per game / number of engines

Positions per game and critical positions per game come from the player's
own database when enough analysed games record them (``load_work_model``),
otherwise from the measurement. Nodes per search come from the measurement:
an inventory search takes ``inventory_nodes(depth)`` nodes (measured at
depths 10-16, ``WORK_INVENTORY_NODES``); a deep search
stops at its node limit or when it reaches the deep depth, whichever comes
first (``WORK_NODES_TO_DEPTH`` holds, per depth, how many nodes the measured
critical positions needed to reach it).

Recommendation (``recommend``): the most thorough profile that analyses 100
games within ``RECOMMEND_MAX_S_PER_100`` on this PC; Fast when none does.
The app never changes the setting itself.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, exists, func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.models import Game, GameMove, PositionEval

PROFILE_KEYS = ("inventory_depth", "deep_depth", "deep_nodes", "deep_max_positions")
CUSTOM = "custom"


@dataclass(frozen=True)
class Profile:
    key: str
    label: str
    inventory_depth: int
    deep_depth: int
    deep_nodes: int
    deep_max_positions: int
    # One sentence: what this profile gives up or gains.
    summary: str

    def values(self) -> dict[str, int]:
        return {k: int(getattr(self, k)) for k in PROFILE_KEYS}


PROFILES: tuple[Profile, ...] = (
    Profile(
        "fast", "Fast", inventory_depth=14, deep_depth=20, deep_nodes=500_000,
        deep_max_positions=20,
        summary=(
            "About a third of the time of Balanced; at most 20 critical positions per game "
            "get the deep search, so a few more moves end up called a mistake."
        ),
    ),
    Profile(
        "balanced", "Balanced", inventory_depth=14, deep_depth=22, deep_nodes=1_000_000,
        deep_max_positions=0,
        summary=(
            "The recommended starting point: every critical position gets the deep search, "
            "and more engine time changed the grades no more than two runs of one setting differ."
        ),
    ),
    Profile(
        "thorough", "Thorough", inventory_depth=14, deep_depth=25, deep_nodes=5_000_000,
        deep_max_positions=0,
        summary=(
            "About three and a half times Balanced; each critical position may use up to "
            "five times the nodes, for the closest calls."
        ),
    ),
)
PROFILES_BY_KEY = {p.key: p for p in PROFILES}
DEFAULT_PROFILE = "balanced"


def match_profile(values: Mapping[str, Any]) -> str:
    """The key of the profile with exactly these four values, or ``CUSTOM``."""
    for profile in PROFILES:
        if all(int(values[k]) == getattr(profile, k) for k in PROFILE_KEYS):
            return profile.key
    return CUSTOM


# --- work per game, from the measurement ------------------------------------------------------
#
# Stockfish 19, 8 games, 4 engines, Hash 256 MB, cloud off (see the module
# docstring). Replaceable per player by ``load_work_model``.

# Positions per game that need an inventory search (distinct positions minus
# the ones the tablebase or the board itself answer).
WORK_POSITIONS_PER_GAME = 58.4
# Share of a game's distinct positions that need no search (checkmate,
# stalemate, tablebase); used to turn a count of positions into searches.
WORK_EXACT_SHARE = 0.06
# Critical positions the deep pass wanted per game, before its cap, in the
# measured games (the first round; see WORK_FOLLOWUP_FACTOR).
WORK_DEEP_WANTED: tuple[int, ...] = (44, 23, 24, 55, 31, 33, 38, 27)
# The follow-up round adds this share on top of the first round (6 of 277).
WORK_FOLLOWUP_FACTOR = 1.02
# Nodes of one inventory search, measured at depths 10-16 (the hash table is
# warm from the previous position of the game); beyond, the growth per
# depth of the measured critical positions (median ratio, depth d to d+1).
WORK_INVENTORY_NODES: dict[int, float] = {
    10: 4_700, 12: 13_400, 13: 23_500, 14: 46_100, 16: 146_200,
}
WORK_DEPTH_GROWTH: dict[int, float] = {
    9: 1.35, 10: 1.36, 11: 1.43, 14: 1.86, 15: 1.55, 16: 1.43, 17: 1.47, 18: 1.44,
    19: 1.39, 20: 1.37, 21: 1.32, 22: 1.30, 23: 1.32, 24: 1.30,
}
# Nodes the measured critical positions needed to complete each depth
# (a sample of the distribution, one value per position).
WORK_NODES_TO_DEPTH: dict[int, tuple[int, ...]] = {
    16: (
        8951, 31133, 50279, 62134, 75689, 82621, 94225, 104650, 117820, 128161, 138694, 148945,
        159626, 177914, 193736, 215487, 251921, 281468, 356049, 524212,
    ),
    17: (
        20581, 47759, 74201, 93448, 120308, 135233, 155615, 169383, 177905, 191824, 207646,
        226478, 252368, 281316, 313665, 336373, 384497, 480237, 600840, 1009858,
    ),
    18: (
        35334, 70713, 112709, 153956, 178075, 201196, 224099, 241037, 277492, 294208, 322320,
        348021, 368922, 427694, 498264, 554571, 623413, 781059, 969343, 1818936,
    ),
    19: (
        49233, 95507, 203038, 228246, 257008, 297053, 325204, 357708, 399367, 448454, 485295,
        532427, 569171, 646049, 722061, 802756, 915957, 1170308, 1510052, 2926607,
    ),
    20: (
        62064, 162303, 268104, 323864, 364483, 411526, 479100, 541921, 599317, 652391, 716192,
        805141, 862056, 945161, 1050278, 1187324, 1356845, 1705128, 2402995, 5188372,
    ),
    21: (
        78701, 261356, 382182, 442077, 500543, 597560, 668399, 740509, 838278, 901827, 984558,
        1084885, 1214702, 1325367, 1459983, 1763293, 2007481, 2744940, 3544276, 8949273,
    ),
    22: (
        114498, 375580, 478657, 600195, 726705, 856544, 928806, 1010119, 1059678, 1185558,
        1315076, 1509976, 1663838, 1927956, 2131112, 2444935, 2811196, 3963049, 5151971,
        15080418,
    ),
    23: (
        157609, 518269, 637395, 807039, 996299, 1153171, 1238930, 1324883, 1448223, 1627958,
        1847255, 2124651, 2276056, 2551225, 2748066, 3293248, 3767990, 5047097, 7863501,
        17290123,
    ),
    24: (
        217915, 664902, 899086, 1118108, 1235557, 1485349, 1665700, 1869080, 2012531, 2183326,
        2538933, 2843813, 3059485, 3321416, 3745459, 4299654, 5027816, 6678947, 11550469,
        26786859,
    ),
    25: (
        325566, 793882, 1202298, 1422546, 1738506, 1928557, 2161740, 2356015, 2725979, 2994628,
        3393500, 3746560, 4030150, 4440654, 5151866, 5723537, 6795960, 9163429, 17114350,
        33549276,
    ),
}
# Growth per depth beyond the deepest depth in WORK_NODES_TO_DEPTH, and
# for the shallowest depths of WORK_DEPTH_GROWTH outside the measurement.
WORK_DEEP_GROWTH = 1.31
# Classifying a game and writing it, besides the engine (seconds).
WORK_OVERHEAD_S_PER_GAME = 0.1

# Enough analysed games to use the player's own averages.
MIN_GAMES_FOR_OWN_AVERAGES = 20

RECOMMEND_MAX_S_PER_100 = 3600.0


def inventory_nodes(depth: int) -> float:
    """Average nodes of one inventory search at ``depth``."""
    if depth in WORK_INVENTORY_NODES:
        return WORK_INVENTORY_NODES[depth]
    if depth == 15:
        return (WORK_INVENTORY_NODES[14] * WORK_INVENTORY_NODES[16]) ** 0.5
    if depth > 16:
        nodes = WORK_INVENTORY_NODES[16]
        for d in range(16, depth):
            nodes *= WORK_DEPTH_GROWTH.get(d, WORK_DEEP_GROWTH)
        return nodes
    if depth == 11:
        return (WORK_INVENTORY_NODES[10] * WORK_INVENTORY_NODES[12]) ** 0.5
    nodes = WORK_INVENTORY_NODES[10]
    for d in range(depth, 10):
        nodes /= WORK_DEPTH_GROWTH.get(d, WORK_DEEP_GROWTH)
    return nodes


def _nodes_to_depth(depth: int) -> Sequence[float]:
    deepest = max(WORK_NODES_TO_DEPTH)
    shallowest = min(WORK_NODES_TO_DEPTH)
    if depth > deepest:
        factor = WORK_DEEP_GROWTH ** (depth - deepest)
        return [n * factor for n in WORK_NODES_TO_DEPTH[deepest]]
    if depth < shallowest:
        factor = WORK_DEEP_GROWTH ** (depth - shallowest)
        return [n * factor for n in WORK_NODES_TO_DEPTH[shallowest]]
    return WORK_NODES_TO_DEPTH[depth]


def deep_nodes(depth: int, limit: int) -> float:
    """Average nodes of one deep search: it stops at ``limit`` nodes (0 = no
    limit) or when it reaches ``depth``, whichever comes first."""
    sample = _nodes_to_depth(depth)
    if limit > 0:
        return sum(min(float(limit), n) for n in sample) / len(sample)
    return sum(sample) / len(sample)


@dataclass
class WorkModel:
    """Work per game: positions needing an inventory search, and the
    critical positions the deep pass wants (one value per game, before the
    cap and the follow-up round)."""

    positions_per_game: float = WORK_POSITIONS_PER_GAME
    deep_wanted: Sequence[float] = field(default_factory=lambda: list(WORK_DEEP_WANTED))
    # "database" when the player's own games gave the numbers, else "measurement".
    positions_source: str = "measurement"
    deep_source: str = "measurement"
    games: int = 0

    def deep_positions(self, cap: int) -> float:
        """Average critical positions searched per game with this cap."""
        wanted = [w * WORK_FOLLOWUP_FACTOR for w in self.deep_wanted] or [0.0]
        if cap > 0:
            return sum(min(float(cap), w) for w in wanted) / len(wanted)
        return sum(wanted) / len(wanted)


@dataclass(frozen=True)
class Estimate:
    seconds_per_game: float
    seconds_per_100: float
    # One critical position (one deep search) on one engine.
    seconds_per_deep_position: float
    deep_positions_per_game: float


def estimate(
    values: Mapping[str, Any], model: WorkModel, nps: float, workers: int,
) -> Estimate:
    """How long analysis with ``values`` takes on this PC (``nps``: nodes
    per second of one engine while ``workers`` engines run)."""
    nps = max(1.0, float(nps))
    workers = max(1, int(workers))
    deep_count = model.deep_positions(int(values["deep_max_positions"]))
    per_deep = deep_nodes(int(values["deep_depth"]), int(values["deep_nodes"]))
    nodes = (
        model.positions_per_game * inventory_nodes(int(values["inventory_depth"]))
        + deep_count * per_deep
    )
    per_game = nodes / nps + WORK_OVERHEAD_S_PER_GAME
    return Estimate(
        seconds_per_game=per_game,
        seconds_per_100=100.0 * per_game / workers,
        seconds_per_deep_position=per_deep / nps,
        deep_positions_per_game=deep_count,
    )


def recommend(estimates: Mapping[str, Estimate]) -> tuple[str, str]:
    """(profile key, reason): the most thorough profile that analyses 100
    games within ``RECOMMEND_MAX_S_PER_100`` on this PC, else Fast."""
    limit = format_duration(RECOMMEND_MAX_S_PER_100)
    for profile in reversed(PROFILES):
        est = estimates.get(profile.key)
        if est is not None and est.seconds_per_100 <= RECOMMEND_MAX_S_PER_100:
            return profile.key, (
                f"The most thorough profile that analyzes 100 games within {limit} on "
                f"this PC (about {format_duration(est.seconds_per_100)})."
            )
    fast = estimates.get("fast")
    took = f" (about {format_duration(fast.seconds_per_100)})" if fast else ""
    return "fast", (
        f"No profile analyzes 100 games within {limit} on this PC; Fast is the "
        f"quickest{took}."
    )


def format_duration(seconds: float) -> str:
    """'40 seconds', '12 minutes', '1 hour 20 minutes', '6 hours'."""
    s = max(0.0, seconds)
    if s < 90:
        n = max(1, round(s))
        return f"{n} second{'s' if n != 1 else ''}"
    minutes = round(s / 60)
    if minutes < 60:
        return f"{minutes} minutes"
    hours, rest = divmod(minutes, 60)
    if hours >= 10:
        h = round(s / 3600)
        return f"{h} hours"
    rest = int(round(rest / 10.0) * 10)
    if rest == 60:
        hours, rest = hours + 1, 0
    head = f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{head} {rest} minutes" if rest else head


# --- the player's own averages ----------------------------------------------------------------

_model_cache: dict[tuple[Any, ...], tuple[float, WorkModel]] = {}
_MODEL_TTL_S = 600.0


async def load_work_model(session: AsyncSession) -> WorkModel:
    """Work per game from the analysed games in the database, where there
    are at least ``MIN_GAMES_FOR_OWN_AVERAGES``: distinct positions over all
    analysed games per game (a position two games share is searched once,
    so a long history needs fewer searches per game than one game alone),
    and the critical positions the deep pass wanted (``analysis_deep_wanted``,
    recorded from this version on). The rest comes from the measurement."""
    analyzed, recorded = (await session.execute(
        select(func.count(Game.id), func.count(Game.analysis_deep_wanted))
        .where(Game.analyzed_at.isnot(None))
    )).one()
    analyzed, recorded = int(analyzed), int(recorded)
    key = (analyzed, recorded)
    hit = _model_cache.get(key)
    if hit is not None and time.monotonic() - hit[0] < _MODEL_TTL_S:
        return hit[1]

    model = WorkModel(games=analyzed)
    if analyzed >= MIN_GAMES_FOR_OWN_AVERAGES:
        played = select(Game.id).where(Game.analyzed_at.isnot(None))
        positions = union(
            select(GameMove.position_before_id.label("pid")).where(GameMove.game_id.in_(played)),
            select(GameMove.position_after_id.label("pid")).where(GameMove.game_id.in_(played)),
        ).subquery()
        distinct = int((await session.execute(
            select(func.count()).select_from(positions)
        )).scalar_one())
        model.positions_per_game = distinct / analyzed * (1.0 - WORK_EXACT_SHARE)
        model.positions_source = "database"
    if recorded >= MIN_GAMES_FOR_OWN_AVERAGES:
        wanted = (await session.execute(
            select(Game.analysis_deep_wanted)
            .where(Game.analyzed_at.isnot(None), Game.analysis_deep_wanted.isnot(None))
            .order_by(Game.played_at.desc())
            .limit(5000)
        )).scalars().all()
        model.deep_wanted = [float(w) for w in wanted]
        model.deep_source = "database"
    _model_cache.clear()
    _model_cache[key] = (time.monotonic(), model)
    return model


# --- re-analysis --------------------------------------------------------------------------------

@dataclass(frozen=True)
class ReanalysisWork:
    games: int
    # Of those, games whose deep-pass settings are not known (analysed
    # before they were recorded).
    unknown_settings: int
    inventory_searches: int
    deep_searches: int
    seconds: float | None


def _usable(
    position_col: Any, values: Mapping[str, int], engine: str | None,
    engine_independent: Sequence[str],
) -> Any:
    """EXISTS: a scored eval of this position the inventory pass can use."""
    cond = [
        PositionEval.position_id == position_col,
        PositionEval.depth >= int(values["inventory_depth"]),
        or_(PositionEval.eval_cp.isnot(None), PositionEval.eval_mate.isnot(None)),
    ]
    if engine is not None:
        cond.append(PositionEval.engine.in_((engine, *engine_independent)))
    return exists().where(and_(*cond))


def _deep_ok(
    position_col: Any, values: Mapping[str, int], engine: str | None,
    non_engine: Sequence[str],
) -> Any:
    """EXISTS: a local engine search of this position that already counts
    for the deep pass (deep depth reached, or the node limit spent)."""
    enough = PositionEval.depth >= int(values["deep_depth"])
    if int(values["deep_nodes"]) > 0:
        enough = or_(enough, PositionEval.nodes >= int(values["deep_nodes"]))
    cond = [
        PositionEval.position_id == position_col,
        enough,
        PositionEval.engine.notin_(tuple(non_engine)),
        or_(PositionEval.eval_cp.isnot(None), PositionEval.eval_mate.isnot(None)),
    ]
    if engine is not None:
        cond.append(PositionEval.engine == engine)
    return exists().where(and_(*cond))


async def reanalysis_work(
    session: AsyncSession,
    where: Any,
    values: Mapping[str, int],
    *,
    engine: str | None,
    engine_independent: Sequence[str],
    non_engine: Sequence[str],
    model: WorkModel,
    nps: float | None,
    workers: int,
) -> ReanalysisWork:
    """What re-analysing the games ``where`` selects would take: positions
    without a usable eval (searched again at the inventory depth), critical
    positions not yet searched deep enough (expected per game minus those
    already done), and the time on this PC (None without a measurement).
    ``engine``: only that engine's evals count (re-analysis by the current
    engine)."""
    games, unknown = (await session.execute(
        select(func.count(Game.id), func.count(Game.id).filter(Game.analysis_deep_depth.is_(None)))
        .where(where)
    )).one()
    games, unknown = int(games), int(unknown)
    if games == 0:
        return ReanalysisWork(0, 0, 0, 0, 0.0 if nps else None)
    chosen = select(Game.id).where(where)
    positions = union(
        select(GameMove.position_before_id.label("pid")).where(GameMove.game_id.in_(chosen)),
        select(GameMove.position_after_id.label("pid")).where(GameMove.game_id.in_(chosen)),
    ).subquery()
    inv_missing, deep_done = (await session.execute(
        select(
            func.count().filter(~_usable(positions.c.pid, values, engine, engine_independent)),
            func.count().filter(_deep_ok(positions.c.pid, values, engine, non_engine)),
        ).select_from(positions)
    )).one()
    expected_deep = games * model.deep_positions(int(values["deep_max_positions"]))
    deep_needed = max(0, math.ceil(expected_deep - int(deep_done)))
    inv_needed = int(round(int(inv_missing) * (1.0 - WORK_EXACT_SHARE)))
    seconds: float | None = None
    if nps:
        nodes = (
            inv_needed * inventory_nodes(int(values["inventory_depth"]))
            + deep_needed * deep_nodes(int(values["deep_depth"]), int(values["deep_nodes"]))
        )
        seconds = (
            nodes / max(1.0, nps) + games * WORK_OVERHEAD_S_PER_GAME
        ) / max(1, workers)
    return ReanalysisWork(games, unknown, inv_needed, deep_needed, seconds)
