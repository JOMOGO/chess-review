"""Training recommendations: rank a player's weaknesses and propose actions.

The goal is *prescriptive* analytics. Other modules surface raw numbers (CPL
per phase, win-rate per opening, etc.); this one synthesises them into a short
ranked list of "things to work on" with concrete training links.

Heuristic, not ML — every recommendation is auditable: each item carries the
raw numbers that produced it, including the interval or z-score that
justified flagging it.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from typing import Any
from urllib.parse import quote

import chess
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from chess_review.analysis.motifs import _PIECE_VALUE
from chess_review.analysis.winning import WINNING_CP, WON_MIN_PLIES, held_won_position
from chess_review.analytics.accuracy import compute_game_accuracy
from chess_review.analytics.common import (
    capped_cpl,
    capped_cpl_sql,
    count_decided_sql,
    decided_sql,
)
from chess_review.analytics.openings_winrate import get_opening_stats
from chess_review.analytics.phase_split import get_phase_performance
from chess_review.analytics.rating_performance import RATING_BUCKETS
from chess_review.analytics.stats import (
    ClusteredMean,
    benjamini_hochberg,
    cohens_d,
    cohens_h,
    elo_expected,
    mean_sd_se,
    p_lower,
    p_two_sided,
    p_upper,
    proportion_score_test,
    two_proportion_z,
    welch_z,
    wilson_interval,
    z_for_one_sided,
)
from chess_review.analytics.time_pressure import get_time_pressure
from chess_review.models import EndgameReach, Game, GameMove, MoveTactic, Position

logger = logging.getLogger(__name__)

# --- Statistical policy -------------------------------------------------------
#
# Every detector compares a group of games or moves with a *reference* and
# only flags it when two things hold:
#
# 1. The difference is statistically supported. Scores (win 1, draw 1/2,
#    loss 0) and other proportions use the Wilson interval / score test
#    (``analytics/stats.py``): "worse than your baseline" means the upper
#    bound of the interval lies below the baseline. CPL and accuracy means
#    use a z-score on the difference of two means (Welch), with games as
#    clusters for move-level CPL because the moves of one game are not
#    independent.
# 2. The difference is big enough to matter (a minimum effect per detector,
#    in the detector's own units), so a huge sample can't turn a negligible
#    gap into a recommendation.
#
# References are the player's own numbers (overall score, overall CPL, the
# other phases, the calmest clock bucket, the Elo expectation from both
# ratings, the opponents in the same games), never absolute floors — with
# two exceptions that have no natural own reference and say so: the
# conversion of won positions (missed wins) and the share of blunders that
# hang a piece.
#
# Level: ALPHA = 0.05, one-sided (the detectors only ask "is this worse?").
# Detectors that test many groups at once (openings, rating buckets, endgame
# buckets, clock buckets, hour buckets, phases) would find a few "leaks" by
# chance alone: with 40 openings tested at 5 % each, two false alarms are
# expected. Those families are corrected with Benjamini-Hochberg at the same
# 0.05: among the items a family flags, at most about 1 in 20 is expected to
# be a fluke. BH rather than Bonferroni because a recommendation is a
# screening result (the cost of a false alarm is some wasted review time),
# and Bonferroni's "not a single false alarm across all groups" would hide
# every real but moderate leak. Only groups that meet the detector's
# minimum sample count as tests. The interval reported for a flagged item is
# computed at the corrected level, so "upper bound below your baseline"
# holds literally for what is shown.
ALPHA = 0.05

# Clustered standard errors need enough games to be trustworthy; no CPL test
# runs on fewer.
MIN_GAMES_FOR_CPL_TEST = 10

# Severity is a standardised effect size: Cohen's h for scores and other
# proportions, Cohen's d (difference over the per-observation standard
# deviation) for CPL and accuracy. Both use the same conventional scale
# (0.2 small, 0.5 medium, 0.8 large), so severities are comparable across
# detectors; 0.8 ("large") maps to severity 1. Note that per-move CPL is very
# spread out (one blunder costs hundreds of centipawns), so CPL effects tend
# to come out smaller than score effects of similar practical weight.
EFFECT_FULL = 0.8

# Volume is the share of the period's play the item concerns, 0..1, with no
# per-detector factor: games in the group / games in the period, or moves in
# the group / moves in the period.

# Opening leak (>= 5 games) and anti-repertoire (3-4 games): the score in the
# opening against your overall score, and the CPL in it against your overall
# CPL (only with >= MIN_GAMES_FOR_CPL_TEST games).
MIN_GAMES_FOR_OPENING_LEAK = 5
ANTI_REP_MIN_GAMES = 3
OPENING_MIN_SCORE_GAP = 0.10   # score at least 10 points under your baseline
OPENING_LEAK_CPL_RATIO = 1.4   # CPL at least 1.4x your baseline

PHASE_WEAK_CPL_RATIO = 1.25    # phase CPL >= 1.25x your CPL in the other phases

# Time pressure: a clock bucket takes part with >= 30 moves from >= 10 games;
# the reference is the calmest bucket that qualifies.
TIME_PRESSURE_MIN_MOVES = 30
TIME_CLIFF_CPL_RATIO = 1.5

# Rating wall: actual score vs the Elo expectation per bucket of opponent
# rating. chess.com stores the ratings *after* the game, which nudges each
# game's expectation towards its result (the player's rating up and the
# opponent's down after a win, the reverse after a loss). In a bucket that is
# mostly losses — the only kind this detector flags — that lowers the
# expectation, so the test errs on the cautious side.
RATING_WALL_MIN_GAMES = 10
RATING_WALL_MIN_GAP = 0.05     # at least 5 score points under expectation

# Color asymmetry: two-sided test (which colour is weaker isn't known in
# advance). White normally scores a few points more than black, so the
# minimum gap is well above that.
COLOR_MIN_GAMES = 10
COLOR_MIN_GAP = 0.10

# Missed wins / conversion. "Winning" is the shared won-position definition
# (analysis/winning.py). There is no own baseline for converting a won
# position, so the reference stays an absolute 60 %, but the interval must
# lie below it.
MISSED_WINS_FLOOR = 0.60
MISSED_WINS_MIN_GAMES = 5

# Hung-piece blunder detection. Reference: 40 % of blunders (no own baseline
# exists; the interval must lie above it).
BLUNDER_PATTERN_MIN_BLUNDERS = 20
BLUNDER_PATTERN_HUNG_FLOOR = 0.40
# A piece counts as hung when the cheapest legal capture wins at least this
# much material net (piece values from analysis/motifs.py, so a minor piece
# for a pawn or the exchange qualifies, an even trade does not).
HUNG_MIN_NET_LOSS = 150

# Time-of-day cliff, in the machine's local time (the app runs on the
# player's own PC). Daily (correspondence) games are left out: their
# played_at is when the game ended, which says nothing about when the moves
# were played.
TIME_OF_DAY_BUCKET_HOURS = 3
TIME_OF_DAY_MIN_GAMES_IN_BUCKET = 10
TIME_OF_DAY_CPL_RATIO = 1.3    # bucket CPL >= 1.3x your CPL at other hours

# Tilt: accuracy of a game played right after a loss vs right after a game
# you did not lose (win or draw), within one session. A game whose
# predecessor has no result is not counted. Daily games are left out (no
# sessions).
TILT_MIN_SAMPLES_EACH = 10
TILT_MIN_ACCURACY_GAP = 3.0    # accuracy points
SESSION_GAP_SECONDS = 60 * 60  # 60 minutes between games = new session

# Tactic blindspot: which motifs your missed tactics contain. The pipeline
# stores motifs only for the player's own mistakes, so there is no reference
# for how often players at your level miss each motif (motifs differ wildly
# in how common they are, so "above the average motif" would just mean
# "common motif"). The detector therefore describes the distribution and
# makes no "more than expected" claim; its severity is 0.
BLINDSPOT_MIN_MISSES = 10
_MOTIF_HUMAN_LABEL = {
    "fork": "forks",
    "pin": "pins",
    "skewer": "skewers",
    "discovered_attack": "discovered attacks",
    "removal_of_defender": "defender-removal tactics",
    "back_rank_mate": "back-rank mates",
    "smothered_mate": "smothered mates",
    "trapped_piece": "trapped-piece tactics",
    "deflection": "deflections",
    "pawn_promotion": "promotion tactics",
}
# Lichess puzzle theme slugs (camelCase as Lichess serves them). Motifs
# without a clean Lichess theme fall back to the mixed trainer via
# _lichess_puzzle_url.
_MOTIF_PUZZLE_THEME = {
    "fork": "fork",
    "pin": "pin",
    "skewer": "skewer",
    "discovered_attack": "discoveredAttack",
    "removal_of_defender": "attraction",
    "back_rank_mate": "backRankMate",
    "smothered_mate": "smotheredMate",
    "deflection": "deflection",
    "pawn_promotion": "promotion",
}

# Endgame-type weakness: score after reaching a won endgame of this material
# signature, against your score after reaching any won endgame.
ENDGAME_PATTERN_MIN_REACHED = 5
ENDGAME_PATTERN_MIN_GAP = 0.10

# Phase vs peer: your CPL in a phase against your opponents' CPL in the same
# phase of the same games.
PHASE_VS_PEER_MIN_OPP_MOVES = 50
PHASE_VS_PEER_MIN_RATIO = 1.15  # your CPL >= 1.15x theirs

# Top-N returned to the page
TOP_N = 12


# --- Helpers ----------------------------------------------------------------

def _window(since: datetime | None, until: datetime | None) -> list:
    """``played_at`` filters for the half-open period ``[since, until)``."""
    out = []
    if since is not None:
        out.append(Game.played_at >= since)
    if until is not None:
        out.append(Game.played_at < until)
    return out


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _score(severity: float, volume: float) -> float:
    """Blend severity and volume into a single 0-1 priority score.

    Severity matters more than volume — a single blunder pattern that costs
    games is worth more than a tiny edge spread across many positions — but
    rare leaks are deprioritised.
    """
    return round(0.65 * severity + 0.35 * volume, 4)


def _severity(effect: float) -> float:
    """Standardised effect size (Cohen's h or d) -> 0..1."""
    return _clamp01(effect / EFFECT_FULL)


def _share(part: float, whole: float) -> float:
    return _clamp01(part / whole) if whole > 0 else 0.0


def _result_points(user_result: str | None) -> float | None:
    return {"win": 1.0, "draw": 0.5, "loss": 0.0}.get(user_result or "")


def _corrected_z(level: float) -> float:
    """Critical z for the per-test level a BH family ended up at."""
    return z_for_one_sided(level if level > 0 else ALPHA)


def _ci(points: float, n: int, z: float) -> list[float]:
    lo, hi = wilson_interval(points, n, z)
    return [round(lo, 3), round(hi, 3)]


def _confidence(level: float) -> float:
    """One-sided confidence of an interval computed at ``level``."""
    return round(1.0 - level, 4)


async def _player_baseline(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
) -> dict:
    """Player-wide baseline: total games, accuracy, CPL, blunder rate."""
    game_filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None)]
    game_filters += _window(since, until)

    games = (await session.execute(
        select(Game.id).where(and_(*game_filters))
    )).scalars().all()
    if not games:
        return {
            "games": 0, "accuracy": 0.0, "avg_cpl": 0.0, "cpl_sd": 0.0,
            "blunder_rate": 0.0, "user_moves": 0,
        }

    move_rows = (await session.execute(
        select(GameMove)
        .where(GameMove.game_id.in_(games))
        .order_by(GameMove.game_id, GameMove.ply)
    )).scalars().all()

    by_game: dict[uuid.UUID, list[GameMove]] = {}
    for m in move_rows:
        by_game.setdefault(m.game_id, []).append(m)

    accs: list[float] = []
    cpls: list[float] = []
    blunders = 0
    user_moves = 0
    for gid, moves in by_game.items():
        acc, _, n = compute_game_accuracy(moves)
        if n == 0:
            continue
        accs.append(acc)
        for m in moves:
            if not m.is_user_move or m.cp_loss is None:
                continue
            user_moves += 1
            cpls.append(capped_cpl(m.cp_loss))
            if m.classification in ("blunder", "miss"):
                blunders += 1

    avg_cpl, cpl_sd, _ = mean_sd_se(cpls)
    return {
        "games": len(accs),
        "accuracy": round(sum(accs) / len(accs), 1) if accs else 0.0,
        "avg_cpl": round(avg_cpl, 1),
        # Per-move standard deviation of (capped) CPL, the scale for effect
        # sizes of CPL differences.
        "cpl_sd": round(cpl_sd, 1),
        "blunder_rate": round(blunders / user_moves, 4) if user_moves else 0.0,
        "user_moves": user_moves,
    }


async def _score_baseline(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None,
) -> tuple[int, float]:
    """Number of analysed games with a result, and the points scored in them
    (win 1, draw 1/2)."""
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None), decided_sql()]
    filters += _window(since, until)
    row = (await session.execute(
        select(
            func.count().label("n"),
            func.sum(case((Game.user_result == "win", 1.0),
                          (Game.user_result == "draw", 0.5), else_=0.0)).label("points"),
        ).where(and_(*filters))
    )).one()
    return int(row.n or 0), float(row.points or 0.0)


async def _analyzed_game_count(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None,
) -> int:
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None)]
    filters += _window(since, until)
    return int((await session.execute(
        select(func.count()).select_from(Game).where(and_(*filters))
    )).scalar_one())


def _cpl_aggregates() -> tuple[Any, Any, Any]:
    """Per-group SQL aggregates of user CPL: count, sum, sum of squares."""
    cpl = capped_cpl_sql()
    return (
        func.count().label("n"),
        func.sum(cpl).label("cpl_sum"),
        func.sum(cpl * cpl).label("cpl_sq"),
    )


async def _color_split(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
) -> dict[str, dict]:
    """Win rate + clamped avg CPL split by user_color."""
    clamped_cpl = capped_cpl_sql()
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None)]
    filters += _window(since, until)

    rows = (await session.execute(
        select(
            Game.user_color,
            # Win/draw/loss games only: "unknown" results stay out of the
            # rates and their denominator.
            count_decided_sql().label("n"),
            func.sum(case((Game.user_result == "win", 1), else_=0)).label("w"),
            func.sum(case((Game.user_result == "draw", 1), else_=0)).label("d"),
        )
        .where(and_(*filters))
        .group_by(Game.user_color)
    )).all()

    out: dict[str, dict] = {}
    for r in rows:
        out[r.user_color] = {
            "games": r.n or 0,
            "wins": r.w or 0,
            "draws": r.d or 0,
            "win_rate": round((r.w or 0) / r.n, 3) if r.n else 0.0,
            "score_rate": round(((r.w or 0) + 0.5 * (r.d or 0)) / r.n, 3) if r.n else 0.0,
        }

    cpl_rows = (await session.execute(
        select(Game.user_color, func.avg(clamped_cpl))
        .join(GameMove, GameMove.game_id == Game.id)
        .where(and_(
            *filters,
            GameMove.is_user_move.is_(True),
            GameMove.cp_loss.isnot(None),
        ))
        .group_by(Game.user_color)
    )).all()
    for color, cpl in cpl_rows:
        if color in out:
            out[color]["avg_cpl"] = round(float(cpl or 0), 1)
    return out


# --- Action-link builders ---------------------------------------------------
# We don't host trainers; we deep-link to existing app pages and to Lichess
# study/puzzle URLs that the player can use immediately.

# Lichess puzzle theme slugs that Lichess actually serves. "tactics" is NOT
# one of them — Lichess routes /training (no slug) to a mixed tactics trainer.
# Motif themes here mirror keys in _MOTIF_PUZZLE_THEME (kept in sync by
# convention; if a motif maps to a slug not in this set the URL builder
# falls back to /training, which is a graceful degradation).
_LICHESS_PUZZLE_THEMES = {
    "opening", "middlegame", "endgame", "hangingPiece",
    "fork", "pin", "skewer", "discoveredAttack", "attraction",
    "backRankMate", "smotheredMate", "deflection", "promotion",
}


def _lichess_puzzle_url(theme: str) -> str:
    """Map an internal theme name to a Lichess training URL.

    Unknown / synthetic themes (e.g. "tactics") fall back to the mixed
    trainer at ``/training``, which is the default tactics puzzle queue.
    """
    if theme in _LICHESS_PUZZLE_THEMES:
        return f"https://lichess.org/training/{quote(theme)}"
    return "https://lichess.org/training"


_PLACEHOLDER_OPENING_NAMES = {"undefined", "unknown", "?"}


def _opening_browser_url(eco: str | None, name: str | None) -> str:
    """Build a Lichess Opening Browser URL.

    Lichess accepts ``/opening/<Name_With_Underscores>`` (no trailing move).
    If only an ECO code is known, the landing page (``/opening``) is the safe
    fallback — it has search, and a bogus name would 404. chess.com sometimes
    writes ``Undefined`` as a placeholder opening name; treat those as missing.
    """
    if name and name.strip().lower() not in _PLACEHOLDER_OPENING_NAMES:
        slug = quote(name.replace(" ", "_"), safe="_")
        return f"https://lichess.org/opening/{slug}"
    if eco:
        return f"https://lichess.org/opening?eco={quote(eco)}"
    return "https://lichess.org/opening"


# Lichess Puzzle Storm is the timed puzzle mode (analogous to chess.com Puzzle Rush).
_PUZZLE_STORM_URL = "https://lichess.org/storm"

# Studies tagged "Opening" — Lichess study topic pages require a /hot or
# /mine suffix; the bare /study/topic/Opening 404s.
_OPENING_STUDIES_URL = "https://lichess.org/study/topic/Opening/hot"


# --- Detectors --------------------------------------------------------------

@dataclass
class _Test:
    """One hypothesis test inside a detector family."""

    key: Any
    p_value: float
    passes_min_effect: bool
    rejected: bool = False


def _run_family(tests: list[_Test]) -> float:
    """Benjamini-Hochberg over a detector family; marks ``rejected`` and
    returns the per-test level used (0.0 if nothing was rejected)."""
    flags, level = benjamini_hochberg([t.p_value for t in tests], ALPHA)
    for t, flag in zip(tests, flags):
        t.rejected = flag
    return level


async def _opening_cpl(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None,
) -> dict[tuple[str | None, str, str], ClusteredMean]:
    """User CPL per (eco, opening, colour), clustered by game. Same games as
    ``get_opening_stats``' CPL column."""
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        Game.opening_name.isnot(None),
        GameMove.is_user_move.is_(True),
        GameMove.cp_loss.isnot(None),
    ]
    filters += _window(since, until)
    rows = (await session.execute(
        select(Game.eco, Game.opening_name, Game.user_color, *_cpl_aggregates())
        .join(GameMove, GameMove.game_id == Game.id)
        .where(and_(*filters))
        .group_by(Game.id)
    )).all()
    out: dict[tuple[str | None, str, str], ClusteredMean] = {}
    for r in rows:
        out.setdefault((r.eco, r.opening_name, r.user_color), ClusteredMean()).add(
            int(r.n), float(r.cpl_sum or 0), float(r.cpl_sq or 0),
        )
    return out


async def _opening_family(
    session: AsyncSession,
    player_id: uuid.UUID,
    baseline: dict,
    since: datetime | None,
    until: datetime | None,
    *,
    min_games: int,
    max_games: int | None,
) -> list[dict]:
    """Test every opening (eco, name, colour) with ``min_games <= games <
    max_games`` decided games against the player's own baseline score and
    baseline CPL, as one BH family. Returns the flagged openings with their
    statistics."""
    n_all, points_all = await _score_baseline(session, player_id, since, until)
    if n_all == 0:
        return []
    base_score = points_all / n_all
    base_cpl = baseline["avg_cpl"]
    base_sd = baseline.get("cpl_sd") or 0.0

    stats = await get_opening_stats(
        session, player_id, min_games=min_games, since=since, until=until,
    )
    stats = [
        o for o in stats
        if o["opening_name"] and (max_games is None or o["games"] < max_games)
    ]
    cpl_by_group = await _opening_cpl(session, player_id, since, until)

    tests: list[_Test] = []
    for o in stats:
        n = o["games"]
        points = o["wins"] + 0.5 * o["draws"]
        z = proportion_score_test(points, n, base_score)
        tests.append(_Test(
            key=(id(o), "score"),
            p_value=p_lower(z),
            passes_min_effect=base_score - points / n >= OPENING_MIN_SCORE_GAP,
        ))
        cm = cpl_by_group.get((o["eco"], o["opening_name"], o["color"]))
        if cm is not None and cm.games >= MIN_GAMES_FOR_CPL_TEST and base_cpl > 0 and cm.se > 0:
            z_cpl = (cm.mean - base_cpl) / cm.se
            tests.append(_Test(
                key=(id(o), "cpl"),
                p_value=p_upper(z_cpl),
                passes_min_effect=cm.mean >= OPENING_LEAK_CPL_RATIO * base_cpl,
            ))
    level = _run_family(tests)
    z_crit = _corrected_z(level)
    flagged = {t.key for t in tests if t.rejected and t.passes_min_effect}

    out: list[dict] = []
    for o in stats:
        score_hit = (id(o), "score") in flagged
        cpl_hit = (id(o), "cpl") in flagged
        if not (score_hit or cpl_hit):
            continue
        n = o["games"]
        points = o["wins"] + 0.5 * o["draws"]
        cm = cpl_by_group.get((o["eco"], o["opening_name"], o["color"]))
        effects = []
        if score_hit:
            effects.append(cohens_h(base_score, points / n))
        if cpl_hit and cm is not None:
            effects.append(cohens_d(cm.mean - base_cpl, cm.sd, base_sd))
        cpl_z = (
            round((cm.mean - base_cpl) / cm.se, 2)
            if cm is not None and cm.se > 0 and base_cpl > 0 else None
        )
        out.append({
            "opening": o,
            "score_hit": score_hit,
            "cpl_hit": cpl_hit,
            "severity": _severity(max(effects)),
            "volume": _share(n, n_all),
            "evidence": {
                "opening_name": o["opening_name"],
                "eco": o["eco"],
                "color": o["color"],
                "games": n,
                "wins": o["wins"], "draws": o["draws"], "losses": o["losses"],
                "score_rate": o["score_rate"],
                "baseline_score_rate": round(base_score, 3),
                "score_ci": _ci(points, n, z_crit),
                "avg_cpl": o["avg_cpl"],
                "baseline_cpl": base_cpl,
                "cpl_z": cpl_z,
                "flagged_on": [a for a, hit in (("score", score_hit), ("cpl", cpl_hit)) if hit],
                "ci_confidence": _confidence(level),
                "tests_in_family": len(tests),
            },
        })
    return out


def _opening_summary(item: dict, prefix: str = "") -> str:
    """Lead with the arm(s) that triggered the item; the other number is
    context."""
    ev = item["evidence"]
    lo, hi = ev["score_ci"]
    score = (
        f"score {ev['score_rate'] * 100:.0f}% over {ev['games']} games "
        f"(plausible range {lo * 100:.0f}-{hi * 100:.0f}%) vs your overall "
        f"{ev['baseline_score_rate'] * 100:.0f}%"
    )
    cpl = f"CPL {ev['avg_cpl']:.0f} vs your overall {ev['baseline_cpl']:.0f}"
    if item["score_hit"] and item["cpl_hit"]:
        text = f"{score.capitalize()}, and {cpl}."
    elif item["score_hit"]:
        text = f"{score.capitalize()}."
    else:
        text = (
            f"{cpl} over {ev['games']} games (z = {ev['cpl_z']:.1f}); "
            f"score {ev['score_rate'] * 100:.0f}% vs your overall "
            f"{ev['baseline_score_rate'] * 100:.0f}%."
        )
    return prefix + text


async def _detect_opening_leaks(
    session: AsyncSession,
    player_id: uuid.UUID,
    baseline: dict,
    total_games: int,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """Openings (>= 5 games) where you score clearly below your own overall
    score, or play clearly less accurately than your own overall CPL."""
    if total_games == 0:
        return []
    items = await _opening_family(
        session, player_id, baseline, since, until,
        min_games=MIN_GAMES_FOR_OPENING_LEAK, max_games=None,
    )
    out: list[dict] = []
    for it in items:
        o = it["opening"]
        severity, volume = it["severity"], it["volume"]
        out.append({
            "id": f"opening:{o['opening_name']}:{o['color']}",
            "kind": "opening_leak",
            "title": f"Leak in {o['opening_name']} as {o['color']}",
            "summary": _opening_summary(it),
            "score": _score(severity, volume),
            "severity": round(severity, 3),
            "volume": round(volume, 3),
            "evidence": it["evidence"],
            "actions": [
                {
                    "kind": "review_games",
                    "label": f"Review your {o['games']} games in this opening",
                    "href": f"/players/{player_id}/opening-stats",
                },
                {
                    "kind": "study_line",
                    "label": "Open on Lichess Opening Browser",
                    "href": _opening_browser_url(o["eco"], o["opening_name"]),
                    "external": True,
                },
            ],
        })
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


async def _detect_anti_repertoire(
    session: AsyncSession,
    player_id: uuid.UUID,
    baseline: dict,
    since: datetime | None,
    skip_keys: set[str],
    until: datetime | None = None,
) -> list[dict]:
    """Openings you have met only 3-4 times but score badly in.

    Same test as the opening leak (its own BH family), on the score only:
    3-4 games are too few for a CPL test. With so few games only an extreme
    result can carry the claim, so this rarely fires — by design: 0 out of 3
    is not yet evidence of a repertoire hole.
    """
    items = await _opening_family(
        session, player_id, baseline, since, until,
        min_games=ANTI_REP_MIN_GAMES, max_games=MIN_GAMES_FOR_OPENING_LEAK,
    )
    out: list[dict] = []
    for it in items:
        o = it["opening"]
        key = f"{o['opening_name']}:{o['color']}"
        if key in skip_keys:
            continue
        severity, volume = it["severity"], it["volume"]
        out.append({
            "id": f"anti_repertoire:{key}",
            "kind": "anti_repertoire",
            "title": f"Unprepared line: {o['opening_name']} as {o['color']}",
            "summary": _opening_summary(it, prefix="Only a few games, but clearly bad. "),
            "score": _score(severity, volume),
            "severity": round(severity, 3),
            "volume": round(volume, 3),
            "evidence": it["evidence"],
            "actions": [
                {
                    "kind": "study_line",
                    "label": "Open on Lichess Opening Browser",
                    "href": _opening_browser_url(o["eco"], o["opening_name"]),
                    "external": True,
                },
                {
                    "kind": "review_games",
                    "label": f"Review your {o['games']} games in this line",
                    "href": f"/players/{player_id}/opening-stats",
                },
            ],
        })
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


_PhaseRow = tuple[uuid.UUID, str, bool, int, float, float]


async def _phase_cpl_rows(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None,
) -> list[_PhaseRow]:
    """CPL aggregates per (game, phase, is_user_move): ``(game_id, phase,
    is_user, n, sum, sum of squares)``. Same moves as
    ``get_phase_performance``."""
    filters = [
        GameMove.classification.isnot(None),
        GameMove.phase.isnot(None),
        GameMove.cp_loss.isnot(None),
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
    ]
    filters += _window(since, until)
    rows = (await session.execute(
        select(GameMove.game_id, GameMove.phase, GameMove.is_user_move, *_cpl_aggregates())
        .join(Game, GameMove.game_id == Game.id)
        .where(and_(*filters))
        .group_by(GameMove.game_id, GameMove.phase, GameMove.is_user_move)
    )).all()
    return [
        (r.game_id, r.phase, bool(r.is_user_move), int(r.n),
         float(r.cpl_sum or 0), float(r.cpl_sq or 0))
        for r in rows
    ]


def _clustered(rows: list[_PhaseRow], keep: Callable[[str, bool], bool]) -> ClusteredMean:
    """Clustered CPL over the rows ``keep(phase, is_user)`` selects, with one
    cluster per game (a game's moves in several selected phases are summed
    first, so the game is not counted as several independent clusters)."""
    per_game: dict[uuid.UUID, list[float]] = {}
    for gid, phase, is_user, n, total, total_sq in rows:
        if not keep(phase, is_user):
            continue
        acc = per_game.setdefault(gid, [0.0, 0.0, 0.0])
        acc[0] += n
        acc[1] += total
        acc[2] += total_sq
    cm = ClusteredMean()
    for n, total, total_sq in per_game.values():
        cm.add(int(n), total, total_sq)
    return cm


_PHASE_THEME = {"opening": "opening", "middlegame": "middlegame", "endgame": "endgame"}


async def _detect_phase_weakness(
    session: AsyncSession,
    player_id: uuid.UUID,
    baseline: dict,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """A phase where your CPL is clearly higher than in your other phases."""
    if baseline["avg_cpl"] == 0:
        return []
    phases = await get_phase_performance(session, player_id, since, until=until)
    rows = await _phase_cpl_rows(session, player_id, since, until)
    total_moves = sum(r[3] for r in rows if r[2])

    tests: list[_Test] = []
    stats: dict[str, dict] = {}
    for ph in sorted({r[1] for r in rows if r[2]}):
        cm = _clustered(rows, lambda phase, is_user, ph=ph: is_user and phase == ph)
        rest = _clustered(rows, lambda phase, is_user, ph=ph: is_user and phase != ph)
        if cm.games < MIN_GAMES_FOR_CPL_TEST or rest.games < MIN_GAMES_FOR_CPL_TEST:
            continue
        diff, se, z = welch_z(cm.mean, cm.se, rest.mean, rest.se)
        stats[ph] = {"cm": cm, "rest": rest, "z": z, "diff": diff, "se": se}
        tests.append(_Test(
            key=ph, p_value=p_upper(z),
            passes_min_effect=rest.mean > 0 and cm.mean >= PHASE_WEAK_CPL_RATIO * rest.mean,
        ))
    level = _run_family(tests)

    by_phase = {p["phase"]: p for p in phases}
    out: list[dict] = []
    for t in tests:
        if not (t.rejected and t.passes_min_effect):
            continue
        ph = t.key
        s = stats[ph]
        cm, rest = s["cm"], s["rest"]
        p = by_phase.get(ph, {})
        severity = _severity(cohens_d(s["diff"], cm.sd, rest.sd))
        volume = _share(cm.n, total_moves)
        theme = _PHASE_THEME.get(ph, "middlegame")
        ratio = cm.mean / rest.mean
        out.append({
            "id": f"phase:{ph}",
            "kind": "phase_weakness",
            "title": f"{ph.capitalize()} is your weak phase",
            "summary": (
                f"CPL in the {ph} is {cm.mean:.0f} vs {rest.mean:.0f} in your other "
                f"phases ({ratio:.1f}x). Blunder rate "
                f"{p.get('blunder_rate', 0) * 100:.1f}% across {cm.n} moves."
            ),
            "score": _score(severity, volume),
            "severity": round(severity, 3),
            "volume": round(volume, 3),
            "evidence": {
                "phase": ph,
                "sample_size": cm.n,
                "games": cm.games,
                "avg_cpl": round(cm.mean, 1),
                "other_phases_cpl": round(rest.mean, 1),
                "ratio": round(ratio, 2),
                "diff_se": round(s["se"], 2),
                "z": round(s["z"], 2),
                "z_needed": round(_corrected_z(level), 2),
                "blunder_rate": p.get("blunder_rate"),
                "mistake_rate": p.get("mistake_rate"),
                "inaccuracy_rate": p.get("inaccuracy_rate"),
                "baseline_cpl": baseline["avg_cpl"],
            },
            "actions": [
                {
                    "kind": "puzzle_theme",
                    "label": f"Solve Lichess '{theme}' puzzles",
                    "href": _lichess_puzzle_url(theme),
                    "external": True,
                },
                {
                    "kind": "view_phase",
                    "label": "Open Phase dashboard",
                    "href": f"/players/{player_id}/phases",
                },
            ],
        })
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


async def _detect_time_pressure(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """Per time class: a clock bucket whose CPL is clearly higher than in the
    calmest bucket that has enough data.

    The calmest qualifying bucket is the reference (not the best one: picking
    the best and the worst bucket out of five both stretch the gap by
    chance). Each other qualifying bucket is tested against it; all buckets
    of all time classes form one BH family.
    """
    per_tc: dict[str, list[dict]] = {}
    total_moves = 0
    for tc in ("blitz", "rapid", "bullet", "classical"):
        buckets = await get_time_pressure(session, player_id, tc, since=since, until=until)
        total_moves += sum(b["sample_size"] for b in buckets)
        eligible = [
            b for b in buckets
            if b["sample_size"] >= TIME_PRESSURE_MIN_MOVES
            and b["games"] >= MIN_GAMES_FOR_CPL_TEST
        ]
        if len(eligible) >= 2:
            per_tc[tc] = eligible

    tests: list[_Test] = []
    info: dict[tuple[str, str], dict] = {}
    for tc, eligible in per_tc.items():
        ref = eligible[0]  # buckets come calmest-first
        for b in eligible[1:]:
            diff, se, z = welch_z(b["avg_cpl"], b["cpl_se"], ref["avg_cpl"], ref["cpl_se"])
            info[(tc, b["bucket"])] = {"bucket": b, "ref": ref, "diff": diff, "se": se, "z": z}
            tests.append(_Test(
                key=(tc, b["bucket"]), p_value=p_upper(z),
                passes_min_effect=(
                    ref["avg_cpl"] > 0
                    and b["avg_cpl"] >= TIME_CLIFF_CPL_RATIO * ref["avg_cpl"]
                ),
            ))
    level = _run_family(tests)

    worst_by_tc: dict[str, tuple[float, dict]] = {}
    for t in tests:
        if not (t.rejected and t.passes_min_effect):
            continue
        tc = t.key[0]
        i = info[t.key]
        d = cohens_d(i["diff"], i["bucket"]["cpl_sd"], i["ref"]["cpl_sd"])
        if tc not in worst_by_tc or d > worst_by_tc[tc][0]:
            worst_by_tc[tc] = (d, i)

    out: list[dict] = []
    for tc, (d, i) in worst_by_tc.items():
        worst, ref = i["bucket"], i["ref"]
        ratio = worst["avg_cpl"] / ref["avg_cpl"]
        severity = _severity(d)
        volume = _share(worst["sample_size"], total_moves)
        out.append({
            "id": f"time:{tc}:{worst['bucket']}",
            "kind": "time_pressure",
            "title": f"You collapse under {worst['bucket']} in {tc}",
            "summary": (
                f"CPL jumps to {worst['avg_cpl']:.0f} with {worst['bucket']} on the "
                f"clock (vs {ref['avg_cpl']:.0f} with {ref['bucket']}, {ratio:.1f}x "
                f"worse) over {worst['sample_size']} moves from {worst['games']} games. "
                f"Blunder rate {worst['blunder_rate'] * 100:.1f}%."
            ),
            "score": _score(severity, volume),
            "severity": round(severity, 3),
            "volume": round(volume, 3),
            "evidence": {
                "time_class": tc,
                "worst_bucket": worst,
                "reference_bucket": ref,
                "ratio": round(ratio, 2),
                "diff_se": round(i["se"], 2),
                "z": round(i["z"], 2),
                "z_needed": round(_corrected_z(level), 2),
                "min_moves_per_bucket": TIME_PRESSURE_MIN_MOVES,
            },
            "actions": [
                {
                    "kind": "play_slower",
                    "label": "Try a slower time control (rapid)",
                },
                {
                    "kind": "puzzle_theme",
                    "label": "Practise Puzzle Storm (timed)",
                    "href": _PUZZLE_STORM_URL,
                    "external": True,
                },
                {
                    "kind": "view_time",
                    "label": "Open Time Pressure page",
                    "href": f"/players/{player_id}/time",
                },
            ],
        })
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


def _rating_bucket(rating: int) -> tuple[str, int, int] | None:
    for label, low, high in RATING_BUCKETS:
        if low <= rating < high:
            return (label, low, high)
    return None


async def _detect_rating_walls(
    session: AsyncSession,
    player_id: uuid.UUID,
    baseline: dict,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """Opponent-rating buckets where you score clearly below what the two
    ratings predict.

    Per game the expected score is Elo's ``1 / (1 + 10^(-diff/400))`` from
    your rating and your opponent's rating in that game; per bucket the
    actual score (win 1, draw 1/2) is compared with the sum of those
    expectations. Games without a result or without both ratings don't
    count.
    """
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        decided_sql(),
        Game.white_rating.isnot(None),
        Game.black_rating.isnot(None),
    ]
    filters += _window(since, until)
    games = (await session.execute(
        select(Game.id, Game.user_color, Game.white_rating, Game.black_rating, Game.user_result)
        .where(and_(*filters))
    )).all()
    if not games:
        return []

    cpl_filters = filters + [GameMove.is_user_move.is_(True), GameMove.cp_loss.isnot(None)]
    cpl_rows = (await session.execute(
        select(Game.id, *_cpl_aggregates())
        .join(GameMove, GameMove.game_id == Game.id)
        .where(and_(*cpl_filters))
        .group_by(Game.id)
    )).all()
    cpl_by_game = {r.id: (int(r.n), float(r.cpl_sum or 0)) for r in cpl_rows}

    buckets: dict[str, dict] = {}
    for g in games:
        user_white = g.user_color == "white"
        own = g.white_rating if user_white else g.black_rating
        opp = g.black_rating if user_white else g.white_rating
        bucket = _rating_bucket(opp)
        points = _result_points(g.user_result)
        if bucket is None or points is None:
            continue
        b = buckets.setdefault(bucket[0], {
            "label": bucket[0], "low": bucket[1], "games": 0, "points": 0.0,
            "expected": 0.0, "wins": 0, "draws": 0, "losses": 0,
            "own_sum": 0, "opp_sum": 0, "cpl_n": 0, "cpl_sum": 0.0,
        })
        b["games"] += 1
        b["points"] += points
        b["expected"] += elo_expected(own - opp)
        b[{"win": "wins", "draw": "draws", "loss": "losses"}[g.user_result]] += 1
        b["own_sum"] += own
        b["opp_sum"] += opp
        n_moves, s = cpl_by_game.get(g.id, (0, 0.0))
        b["cpl_n"] += n_moves
        b["cpl_sum"] += s

    total_games = sum(b["games"] for b in buckets.values())
    tests: list[_Test] = []
    for label, b in buckets.items():
        if b["games"] < RATING_WALL_MIN_GAMES:
            continue
        exp_rate = b["expected"] / b["games"]
        z = proportion_score_test(b["points"], b["games"], exp_rate)
        tests.append(_Test(
            key=label, p_value=p_lower(z),
            passes_min_effect=exp_rate - b["points"] / b["games"] >= RATING_WALL_MIN_GAP,
        ))
    level = _run_family(tests)
    z_crit = _corrected_z(level)

    base_cpl = max(baseline["avg_cpl"], 5.0)
    out: list[dict] = []
    for t in tests:
        if not (t.rejected and t.passes_min_effect):
            continue
        b = buckets[t.key]
        n = b["games"]
        score_rate = b["points"] / n
        exp_rate = b["expected"] / n
        avg_cpl = b["cpl_sum"] / b["cpl_n"] if b["cpl_n"] else 0.0
        # Distinguish "out-prepared" (CPL ~normal) vs "blundering" (CPL high).
        cpl_ratio = avg_cpl / base_cpl
        if cpl_ratio < 1.1:
            mode = "out-prepared / positional"
            why = "Your CPL is fine here — losses don't come from blunders."
            actions = [
                {
                    "kind": "study_repertoire",
                    "label": "Strengthen your opening repertoire (Lichess studies)",
                    "href": _OPENING_STUDIES_URL,
                    "external": True,
                },
                {
                    "kind": "review_games",
                    "label": "Drill into your losses against this bracket",
                    "href": f"/players/{player_id}/ratings",
                },
            ]
        else:
            mode = "blunder-driven"
            why = f"CPL is {cpl_ratio:.1f}x baseline against this strength — they punish your mistakes."
            actions = [
                {
                    "kind": "puzzle_theme",
                    "label": "Solve tactics puzzles",
                    "href": _lichess_puzzle_url("tactics"),
                    "external": True,
                },
                {
                    "kind": "review_games",
                    "label": "Review your losses to this bracket",
                    "href": f"/players/{player_id}/ratings",
                },
            ]

        severity = _severity(cohens_h(exp_rate, score_rate))
        volume = _share(n, total_games)
        lo, hi = wilson_interval(b["points"], n, z_crit)
        out.append({
            "id": f"rating:{b['label']}",
            "kind": "rating_wall",
            "title": f"Opponents rated {b['label']} score better against you than their rating predicts",
            "summary": (
                f"You scored {score_rate * 100:.0f}% over {n} games (plausible range "
                f"{lo * 100:.0f}-{hi * 100:.0f}%) where the ratings predict "
                f"{exp_rate * 100:.0f}%. {why}"
            ),
            "score": _score(severity, volume),
            "severity": round(severity, 3),
            "volume": round(volume, 3),
            "evidence": {
                "bucket": b["label"],
                "games": n,
                "wins": b["wins"], "draws": b["draws"], "losses": b["losses"],
                "score_rate": round(score_rate, 3),
                "expected_score_rate": round(exp_rate, 3),
                "points": b["points"],
                "expected_points": round(b["expected"], 2),
                "score_ci": [round(lo, 3), round(hi, 3)],
                "ci_confidence": _confidence(level),
                "tests_in_family": len(tests),
                "avg_own_rating": round(b["own_sum"] / n),
                "avg_opponent_rating": round(b["opp_sum"] / n),
                "avg_cpl": round(avg_cpl, 1),
                "baseline_cpl": base_cpl,
                "mode": mode,
            },
            "actions": actions,
        })
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


async def _detect_color_asymmetry(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """A clear score gap between your white and your black games
    (two-proportion test on the score, two-sided)."""
    by = await _color_split(session, player_id, since, until)
    if "white" not in by or "black" not in by:
        return []
    w, b = by["white"], by["black"]
    if w["games"] < COLOR_MIN_GAMES or b["games"] < COLOR_MIN_GAMES:
        return []

    w_points = w["wins"] + 0.5 * w["draws"]
    b_points = b["wins"] + 0.5 * b["draws"]
    diff, z = two_proportion_z(w_points, w["games"], b_points, b["games"])
    p = p_two_sided(z)
    if p >= ALPHA or abs(diff) < COLOR_MIN_GAP:
        return []

    weaker = "white" if diff < 0 else "black"
    stronger = "black" if weaker == "white" else "white"
    w_rate, b_rate = w_points / w["games"], b_points / b["games"]
    rates = {"white": w_rate, "black": b_rate}
    severity = _severity(cohens_h(rates[stronger], rates[weaker]))
    volume = _share(by[weaker]["games"], w["games"] + b["games"])
    gap = abs(diff) * 100

    return [{
        "id": f"color:{weaker}",
        "kind": "color_asymmetry",
        "title": f"Your {weaker} repertoire is underperforming",
        "summary": (
            f"Score rate as {weaker}: {rates[weaker] * 100:.0f}% vs "
            f"{rates[stronger] * 100:.0f}% as {stronger} "
            f"({gap:.0f}-pt gap, z = {abs(z):.1f})."
        ),
        "score": _score(severity, volume),
        "severity": round(severity, 3),
        "volume": round(volume, 3),
        "evidence": {
            "weaker_color": weaker,
            "white": w,
            "black": b,
            "gap_pct": round(gap, 1),
            "z": round(abs(z), 2),
            "p_value": round(p, 4),
            "alpha_two_sided": ALPHA,
        },
        "actions": [
            {
                "kind": "study_repertoire",
                "label": f"Build a better {weaker} repertoire",
                "href": _OPENING_STUDIES_URL,
                "external": True,
            },
            {
                "kind": "filter_games",
                "label": f"Filter to your {weaker} games",
                "href": f"/players/{player_id}/games?color={weaker}",
            },
        ],
    }]


async def _detect_missed_wins(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """Games where the user held a won position and failed to convert.

    "Held a won position" is the shared definition (``analysis/winning.py``),
    so a one-ply spike doesn't count. Games without a result ("unknown") are
    left out: they are neither converted nor missed. Flags when the interval
    around the conversion rate lies below ``MISSED_WINS_FLOOR``.
    """
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None), decided_sql()]
    filters += _window(since, until)

    rows = (await session.execute(
        select(Game.id, Game.user_color, Game.user_result, Game.played_at)
        .where(and_(*filters))
        .order_by(Game.played_at.desc())
    )).all()
    if not rows:
        return []

    game_ids = [r.id for r in rows]
    moves = (await session.execute(
        select(GameMove.game_id, GameMove.ply, GameMove.eval_after_cp)
        .where(GameMove.game_id.in_(game_ids))
        .order_by(GameMove.game_id, GameMove.ply)
    )).all()

    color_by_game = {r.id: r.user_color for r in rows}
    evals_by_game: dict[uuid.UUID, list[tuple[int, int | None]]] = {}
    for gid, ply, eval_cp in moves:
        sign = 1 if color_by_game[gid] == "white" else -1
        evals_by_game.setdefault(gid, []).append(
            (ply, None if eval_cp is None else sign * eval_cp)
        )

    winning_games: list[uuid.UUID] = []
    converted = 0
    drawn = 0
    lost = 0
    for r in rows:
        if not held_won_position(evals_by_game.get(r.id, [])):
            continue
        winning_games.append(r.id)
        if r.user_result == "win":
            converted += 1
        elif r.user_result == "draw":
            drawn += 1
        else:
            lost += 1

    n = len(winning_games)
    if n < MISSED_WINS_MIN_GAMES:
        return []
    conversion = converted / n
    z_crit = z_for_one_sided(ALPHA)
    lo, hi = wilson_interval(converted, n, z_crit)
    if hi >= MISSED_WINS_FLOOR:
        return []

    severity = _severity(cohens_h(MISSED_WINS_FLOOR, conversion))
    volume = _share(n, len(rows))
    missed = drawn + lost
    samples = [str(g) for g in winning_games[:3]]

    return [{
        "id": "missed_wins",
        "kind": "missed_wins",
        "title": "You're leaving winning positions on the board",
        "summary": (
            f"Converted only {conversion * 100:.0f}% (plausible range "
            f"{lo * 100:.0f}-{hi * 100:.0f}%) of {n} games where you held "
            f"+{WINNING_CP / 100:.1f} or more for {WON_MIN_PLIES} plies: "
            f"{converted}W / {drawn}D / {lost}L."
        ),
        "score": _score(severity, volume),
        "severity": round(severity, 3),
        "volume": round(volume, 3),
        "evidence": {
            "winning_positions": n,
            "converted": converted,
            "drawn": drawn,
            "lost": lost,
            "missed": missed,
            "conversion_rate": round(conversion, 3),
            "conversion_ci": [round(lo, 3), round(hi, 3)],
            "ci_confidence": _confidence(ALPHA),
            "reference_rate": MISSED_WINS_FLOOR,
            "threshold_cp": WINNING_CP,
            "min_plies": WON_MIN_PLIES,
            "sample_game_ids": samples,
        },
        "actions": [
            {
                "kind": "puzzle_theme",
                "label": "Solve Lichess 'endgame' puzzles",
                "href": _lichess_puzzle_url("endgame"),
                "external": True,
            },
            {
                "kind": "view_phase",
                "label": "Open Phase dashboard (endgame breakdown)",
                "href": f"/players/{player_id}/phases",
            },
        ],
    }]


def _hung_net_loss(board: chess.Board, user_colour: chess.Color, captured_value: int) -> int:
    """Material the side to move (the opponent) wins net by capturing the
    user's most vulnerable non-pawn piece, minus what the user's move just
    captured.

    Per user piece (not pawns, not the king) that the opponent can capture
    with a legal move: undefended, it is lost outright; defended, the loss is
    its value minus the value of the cheapest capturer (who gets recaptured).
    Legal moves rather than raw attacks, so pinned pieces and checks are
    respected.
    """
    cheapest: dict[chess.Square, int] = {}
    for mv in board.legal_moves:
        capturer = board.piece_at(mv.from_square)
        if capturer is None:
            continue
        v = _PIECE_VALUE[capturer.piece_type]
        if mv.to_square not in cheapest or v < cheapest[mv.to_square]:
            cheapest[mv.to_square] = v

    worst = 0
    for sq, attacker_value in cheapest.items():
        piece = board.piece_at(sq)
        if piece is None or piece.color != user_colour:
            continue
        if piece.piece_type in (chess.PAWN, chess.KING):
            continue
        value = _PIECE_VALUE[piece.piece_type]
        defended = bool(board.attackers(user_colour, sq))
        loss = max(0, value - attacker_value) if defended else value
        worst = max(worst, loss)
    return worst - captured_value


def _captured_value(fen_before: str | None, uci: str | None) -> int:
    """Value of the piece the move captured (0 if none or unknown)."""
    if not fen_before or not uci:
        return 0
    try:
        board = chess.Board(fen_before + " 0 1")
        move = chess.Move.from_uci(uci)
    except (ValueError, IndexError):
        return 0
    if board.is_en_passant(move):
        return _PIECE_VALUE[chess.PAWN]
    victim = board.piece_at(move.to_square)
    if victim is None or victim.color == board.turn:
        return 0
    return _PIECE_VALUE[victim.piece_type]


def _is_hung_piece_blunder(fen_after: str, user_is_white: bool, captured_value: int = 0) -> bool:
    """Heuristic: after the user's move, can the opponent win a piece (net at
    least ``HUNG_MIN_NET_LOSS``, after what the move itself captured)?

    Replaces a plain "more attackers than defenders" count, which called an
    ordinary trade (a bishop taking a knight and being recaptured) a hung
    piece, called a knight attacked by a queen and a rook but defended by a
    pawn hung, and missed a defended knight attacked by a pawn.

    fen_after is a fen_key (no halfmove/fullmove). Append placeholders so
    python-chess accepts it.
    """
    try:
        board = chess.Board(fen_after + " 0 1")
    except (ValueError, IndexError):
        return False
    user_colour = chess.WHITE if user_is_white else chess.BLACK
    if board.turn == user_colour:
        return False
    return _hung_net_loss(board, user_colour, captured_value) >= HUNG_MIN_NET_LOSS


async def _detect_blunder_pattern(
    session: AsyncSession,
    player_id: uuid.UUID,
    baseline: dict,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """Are the user's blunders mostly hung pieces (basic safety failures)?"""
    filters = [
        GameMove.is_user_move.is_(True),
        # A miss can also be a hung-piece blunder (you were winning, hung a
        # piece, gave back the win). Include both for the heuristic check.
        GameMove.classification.in_(("blunder", "miss")),
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
    ]
    filters += _window(since, until)

    before = aliased(Position)
    rows = (await session.execute(
        select(
            GameMove.game_id,
            GameMove.uci,
            before.fen_key.label("fen_before"),
            Position.fen_key.label("fen_after"),
            Game.user_color,
        )
        .join(Game, GameMove.game_id == Game.id)
        .join(Position, GameMove.position_after_id == Position.id)
        .join(before, GameMove.position_before_id == before.id)
        .where(and_(*filters))
    )).all()

    total = len(rows)
    if total < BLUNDER_PATTERN_MIN_BLUNDERS:
        return []

    hung = 0
    hung_games: set[uuid.UUID] = set()
    sample_game_ids: list[uuid.UUID] = []
    for r in rows:
        captured = _captured_value(r.fen_before, r.uci)
        if _is_hung_piece_blunder(r.fen_after, r.user_color == "white", captured):
            hung += 1
            hung_games.add(r.game_id)
            if len(sample_game_ids) < 3 and r.game_id not in sample_game_ids:
                sample_game_ids.append(r.game_id)

    rate = hung / total
    lo, hi = wilson_interval(hung, total, z_for_one_sided(ALPHA))
    if lo <= BLUNDER_PATTERN_HUNG_FLOOR:
        return []

    severity = _severity(cohens_h(rate, BLUNDER_PATTERN_HUNG_FLOOR))
    volume = _share(len(hung_games), baseline["games"])

    return [{
        "id": "blunder_pattern:hung_piece",
        "kind": "blunder_pattern",
        "title": "Your blunders are mostly hanging pieces",
        "summary": (
            f"{hung} of your {total} blunders ({rate * 100:.0f}%, plausible range "
            f"{lo * 100:.0f}-{hi * 100:.0f}%) left a piece that the opponent could "
            f"simply win, in {len(hung_games)} games. Basic-safety drills will beat "
            f"deep tactics here."
        ),
        "score": _score(severity, volume),
        "severity": round(severity, 3),
        "volume": round(volume, 3),
        "evidence": {
            "total_blunders": total,
            "hung_piece_blunders": hung,
            "hung_rate": round(rate, 3),
            "hung_rate_ci": [round(lo, 3), round(hi, 3)],
            "ci_confidence": _confidence(ALPHA),
            "reference_rate": BLUNDER_PATTERN_HUNG_FLOOR,
            "games_affected": len(hung_games),
            "sample_game_ids": [str(g) for g in sample_game_ids],
        },
        "actions": [
            {
                "kind": "puzzle_theme",
                "label": "Solve Lichess 'hanging piece' puzzles",
                "href": _lichess_puzzle_url("hangingPiece"),
                "external": True,
            },
            {
                "kind": "habit",
                "label": "Before every move: ask 'what does this piece attack?'",
            },
        ],
    }]


def _local_hour(played_at: datetime, tz: tzinfo | None) -> int:
    """Hour of day of ``played_at`` in ``tz`` (``None`` = this machine's local
    time zone, with the offset that applied on that date, so summer time is
    handled per game). SQLite hands timestamps back without an offset; they
    are stored in UTC."""
    if played_at.tzinfo is None:
        played_at = played_at.replace(tzinfo=timezone.utc)
    return played_at.astimezone(tz).hour


def _bucket_label(start: int) -> str:
    end = (start + TIME_OF_DAY_BUCKET_HOURS) % 24
    return f"{start:02d}:00-{end:02d}:00"


async def _detect_time_of_day(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
    tz: tzinfo | None = None,
) -> list[dict]:
    """A 3-hour block of the day (local time) where your CPL is clearly
    higher than in your games at other hours."""
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        Game.time_class != "daily",
        GameMove.is_user_move.is_(True),
        GameMove.cp_loss.isnot(None),
    ]
    filters += _window(since, until)

    rows = (await session.execute(
        select(Game.id, Game.played_at, *_cpl_aggregates())
        .join(GameMove, GameMove.game_id == Game.id)
        .where(and_(*filters))
        .group_by(Game.id)
    )).all()
    if not rows:
        return []

    buckets: dict[int, ClusteredMean] = {}
    for r in rows:
        hour = _local_hour(r.played_at, tz)
        start = (hour // TIME_OF_DAY_BUCKET_HOURS) * TIME_OF_DAY_BUCKET_HOURS
        buckets.setdefault(start, ClusteredMean()).add(
            int(r.n), float(r.cpl_sum or 0), float(r.cpl_sq or 0),
        )
    total_games = len(rows)

    tests: list[_Test] = []
    info: dict[int, dict] = {}
    for start, cm in buckets.items():
        if cm.games < TIME_OF_DAY_MIN_GAMES_IN_BUCKET:
            continue
        rest = ClusteredMean()
        for other, ocm in buckets.items():
            if other != start:
                rest.merge(ocm)
        if rest.games < TIME_OF_DAY_MIN_GAMES_IN_BUCKET:
            continue
        diff, se, z = welch_z(cm.mean, cm.se, rest.mean, rest.se)
        info[start] = {"cm": cm, "rest": rest, "diff": diff, "se": se, "z": z}
        tests.append(_Test(
            key=start, p_value=p_upper(z),
            passes_min_effect=rest.mean > 0 and cm.mean >= TIME_OF_DAY_CPL_RATIO * rest.mean,
        ))
    level = _run_family(tests)

    flagged = [t.key for t in tests if t.rejected and t.passes_min_effect]
    if not flagged:
        return []
    start = max(
        flagged,
        key=lambda s: cohens_d(info[s]["diff"], info[s]["cm"].sd, info[s]["rest"].sd),
    )
    i = info[start]
    cm, rest = i["cm"], i["rest"]
    ratio = cm.mean / rest.mean
    severity = _severity(cohens_d(i["diff"], cm.sd, rest.sd))
    volume = _share(cm.games, total_games)
    label = _bucket_label(start)

    return [{
        "id": f"time_of_day:{start}",
        "kind": "time_of_day",
        "title": "You play meaningfully worse at certain hours",
        "summary": (
            f"CPL between {label} (local time) is {cm.mean:.0f} over {cm.games} "
            f"games vs {rest.mean:.0f} in your games at other hours ({ratio:.1f}x worse)."
        ),
        "score": _score(severity, volume),
        "severity": round(severity, 3),
        "volume": round(volume, 3),
        "evidence": {
            "worst_bucket_local_start_hour": start,
            "worst_bucket_label": label,
            "worst_bucket_games": cm.games,
            "worst_bucket_cpl": round(cm.mean, 1),
            "other_hours_games": rest.games,
            "other_hours_cpl": round(rest.mean, 1),
            "bucket_hours": TIME_OF_DAY_BUCKET_HOURS,
            "ratio": round(ratio, 2),
            "diff_se": round(i["se"], 2),
            "z": round(i["z"], 2),
            "z_needed": round(_corrected_z(level), 2),
            "tests_in_family": len(tests),
        },
        "actions": [
            {
                "kind": "habit",
                "label": "Save serious chess for your strong hours; play casually otherwise.",
            },
        ],
    }]


async def _detect_tilt(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """Within a session, compare the accuracy of a game played right after a
    loss with that of a game played right after a game you did not lose.

    Definitions (see the tunables): a session is a run of games less than
    ``SESSION_GAP_SECONDS`` apart; only the game directly after a game
    counts; "after a loss" = the previous game was lost, the comparison group
    is "after a win or a draw"; a game after a game without a result is not
    counted; daily games are left out.
    """
    game_filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        Game.time_class != "daily",
    ]
    game_filters += _window(since, until)

    games = (await session.execute(
        select(Game.id, Game.played_at, Game.user_result)
        .where(and_(*game_filters))
        .order_by(Game.played_at.asc())
    )).all()
    if len(games) < TILT_MIN_SAMPLES_EACH * 2:
        return []

    game_ids = [g.id for g in games]
    move_rows = (await session.execute(
        select(GameMove)
        .where(GameMove.game_id.in_(game_ids))
        .order_by(GameMove.game_id, GameMove.ply)
    )).scalars().all()
    moves_by_game: dict[uuid.UUID, list[GameMove]] = {}
    for m in move_rows:
        moves_by_game.setdefault(m.game_id, []).append(m)

    accuracy_by_game: dict[uuid.UUID, float] = {}
    for gid, ms in moves_by_game.items():
        acc, _cpl, n = compute_game_accuracy(ms)
        if n > 0:
            accuracy_by_game[gid] = acc

    post_loss: list[float] = []
    post_other: list[float] = []
    for i in range(1, len(games)):
        prev, cur = games[i - 1], games[i]
        if not prev.played_at or not cur.played_at:
            continue
        if (cur.played_at - prev.played_at).total_seconds() > SESSION_GAP_SECONDS:
            continue
        cur_acc = accuracy_by_game.get(cur.id)
        if cur_acc is None:
            continue
        if prev.user_result == "loss":
            post_loss.append(cur_acc)
        elif prev.user_result in ("win", "draw"):
            post_other.append(cur_acc)

    if len(post_loss) < TILT_MIN_SAMPLES_EACH or len(post_other) < TILT_MIN_SAMPLES_EACH:
        return []

    avg_loss, sd_loss, se_loss = mean_sd_se(post_loss)
    avg_other, sd_other, se_other = mean_sd_se(post_other)
    gap, se, z = welch_z(avg_other, se_other, avg_loss, se_loss)
    z_crit = z_for_one_sided(ALPHA)
    if z < z_crit or gap < TILT_MIN_ACCURACY_GAP:
        return []

    severity = _severity(cohens_d(gap, sd_other, sd_loss))
    volume = _share(len(post_loss), len(games))

    return [{
        "id": "tilt:post_loss",
        "kind": "tilt",
        "title": "You play worse after a loss in the same session",
        "summary": (
            f"After-loss accuracy is {avg_loss:.1f}% vs {avg_other:.1f}% after a win "
            f"or draw ({gap:.1f}-point gap, z = {z:.1f}, across "
            f"{len(post_loss)}/{len(post_other)} games)."
        ),
        "score": _score(severity, volume),
        "severity": round(severity, 3),
        "volume": round(volume, 3),
        "evidence": {
            "post_loss_avg_accuracy": round(avg_loss, 1),
            "post_loss_sample": len(post_loss),
            "post_win_or_draw_avg_accuracy": round(avg_other, 1),
            "post_win_or_draw_sample": len(post_other),
            "gap_points": round(gap, 1),
            "gap_se": round(se, 2),
            "z": round(z, 2),
            "z_needed": round(z_crit, 2),
            "session_gap_minutes": SESSION_GAP_SECONDS // 60,
        },
        "actions": [
            {
                "kind": "habit",
                "label": "Stop the session after 2 consecutive losses.",
            },
            {
                "kind": "view_trend",
                "label": "Open Accuracy Trend",
                "href": f"/players/{player_id}/accuracy",
            },
        ],
    }]


async def _detect_tactic_blindspot(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """Which tactical motifs your missed tactics contain (descriptive).

    Counts *moves*: one missed tactic can carry several motifs (a fork that
    is also a discovered attack), so the denominator is the number of moves
    with at least one motif, and per motif the number of moves with it.
    There is no reference for how often other players miss each motif (see
    the tunables), so this item reports the distribution and is ranked on
    volume only (severity 0, no trend chip).
    """
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        GameMove.is_user_move.is_(True),
    ]
    filters += _window(since, until)

    def _base(*cols: Any) -> Any:
        return (
            select(*cols)
            .join(GameMove, GameMove.id == MoveTactic.game_move_id)
            .join(Game, Game.id == GameMove.game_id)
            .where(and_(*filters))
        )

    rows = (await session.execute(
        _base(
            MoveTactic.motif,
            func.count(func.distinct(MoveTactic.game_move_id)).label("moves"),
            func.count(func.distinct(GameMove.game_id)).label("games"),
            func.avg(capped_cpl_sql()).label("avg_cp_loss"),
        ).group_by(MoveTactic.motif)
    )).all()
    if not rows:
        return []
    total_moves = int((await session.execute(
        _base(func.count(func.distinct(MoveTactic.game_move_id)))
    )).scalar_one())

    top = max(rows, key=lambda r: (int(r.moves), r.motif))
    moves = int(top.moves)
    if moves < BLINDSPOT_MIN_MISSES:
        return []
    analysed = await _analyzed_game_count(session, player_id, since, until)
    share = moves / total_moves if total_moves else 0.0
    distribution = {
        r.motif: int(r.moves)
        for r in sorted(rows, key=lambda r: (-int(r.moves), r.motif))
    }
    others = ", ".join(
        f"{_MOTIF_HUMAN_LABEL.get(m, m.replace('_', ' '))} {c}"
        for m, c in list(distribution.items())[1:4]
    )

    label = _MOTIF_HUMAN_LABEL.get(top.motif, top.motif.replace("_", " "))
    theme = _MOTIF_PUZZLE_THEME.get(top.motif)
    actions: list[dict] = []
    if theme is not None:
        actions.append({
            "kind": "puzzle_theme",
            "label": f"Solve Lichess '{theme}' puzzles",
            "href": _lichess_puzzle_url(theme),
            "external": True,
        })
    actions.append({
        "kind": "view_tactics",
        "label": "Open Tactical Patterns page",
        "href": f"/players/{player_id}/tactics",
    })

    severity = 0.0
    volume = _share(int(top.games), analysed)
    return [{
        "id": f"tactic_blindspot:{top.motif}",
        "kind": "tactic_blindspot",
        "descriptive": True,
        "title": f"Your most-missed tactic: {label}",
        "summary": (
            f"{label.capitalize()} were on the board in {moves} of the {total_moves} "
            f"moves where you missed a tactic ({share * 100:.0f}%), in {int(top.games)} "
            f"games." + (f" Next: {others}." if others else "")
            + " This shows where your misses are, not that you miss them more than others."
        ),
        "score": _score(severity, volume),
        "severity": severity,
        "volume": round(volume, 3),
        "evidence": {
            "motif": top.motif,
            "moves": moves,
            "games_affected": int(top.games),
            "share_of_missed_tactic_moves": round(share, 3),
            "total_missed_tactic_moves": total_moves,
            "avg_cp_loss": round(float(top.avg_cp_loss or 0), 0),
            "moves_per_motif": distribution,
        },
        "actions": actions,
    }]


async def _detect_endgame_pattern(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """Endgame buckets (KRPvKR, KPvK, etc.) where you score clearly worse
    after reaching a won position than you do in won endgames overall.

    Complements ``missed_wins`` (whole-game) by pinpointing *which kind* of
    endgame is leaking points — a player who converts 90% of pawn endings
    but 30% of rook endings should drill rook technique, not "endgames" as
    a vague category. A player who converts every kind equally badly gets
    no item here (``missed_wins`` covers that).
    """
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        # A game without a result was neither converted nor thrown away.
        decided_sql(),
    ]
    filters += _window(since, until)
    rows = (await session.execute(
        select(EndgameReach.bucket, Game.user_result, EndgameReach.user_cp_at_entry)
        .join(Game, Game.id == EndgameReach.game_id)
        .where(and_(*filters))
    )).all()
    if not rows:
        return []
    n_games, _ = await _score_baseline(session, player_id, since, until)

    buckets: dict[str, dict] = {}
    all_points = 0.0
    for bucket, result, cp_entry in rows:
        pts = _result_points(result) or 0.0
        all_points += pts
        b = buckets.setdefault(bucket, {"reached": 0, "points": 0.0, "converted": 0,
                                        "drawn": 0, "cp_sum": 0})
        b["reached"] += 1
        b["points"] += pts
        b["converted"] += result == "win"
        b["drawn"] += result == "draw"
        b["cp_sum"] += cp_entry or 0
    base = all_points / len(rows)
    if not 0.0 < base < 1.0:
        return []

    tests: list[_Test] = []
    for name, b in buckets.items():
        if b["reached"] < ENDGAME_PATTERN_MIN_REACHED:
            continue
        z = proportion_score_test(b["points"], b["reached"], base)
        tests.append(_Test(
            key=name, p_value=p_lower(z),
            passes_min_effect=base - b["points"] / b["reached"] >= ENDGAME_PATTERN_MIN_GAP,
        ))
    level = _run_family(tests)
    z_crit = _corrected_z(level)

    out: list[dict] = []
    for t in tests:
        if not (t.rejected and t.passes_min_effect):
            continue
        name = t.key
        b = buckets[name]
        n = b["reached"]
        rate = b["points"] / n
        lost_the_win = n - b["converted"]
        lo, hi = wilson_interval(b["points"], n, z_crit)
        severity = _severity(cohens_h(base, rate))
        volume = _share(n, n_games)
        out.append({
            "id": f"endgame_pattern:{name}",
            "kind": "endgame_pattern",
            "title": f"{name} endings: only {rate * 100:.0f}% scored from a won position",
            "summary": (
                f"Reached {name} with a winning eval in {n} games and scored "
                f"{rate * 100:.0f}% (plausible range {lo * 100:.0f}-{hi * 100:.0f}%) "
                f"vs {base * 100:.0f}% across all your won endgames. Didn't win "
                f"{lost_the_win} time{'s' if lost_the_win != 1 else ''}."
            ),
            "score": _score(severity, volume),
            "severity": round(severity, 3),
            "volume": round(volume, 3),
            "evidence": {
                "bucket": name,
                "reached": n,
                "converted": b["converted"],
                "drawn": b["drawn"],
                "score_rate": round(rate, 3),
                "baseline_score_rate": round(base, 3),
                "score_ci": [round(lo, 3), round(hi, 3)],
                "ci_confidence": _confidence(level),
                "tests_in_family": len(tests),
                "lost_the_win": lost_the_win,
                "avg_cp_at_entry": round(b["cp_sum"] / n),
            },
            "actions": [
                {
                    "kind": "view_endgames",
                    "label": "Open Endgames page (drill into this bucket)",
                    "href": f"/players/{player_id}/endgames",
                },
                {
                    "kind": "puzzle_theme",
                    "label": "Solve Lichess endgame puzzles",
                    "href": _lichess_puzzle_url("endgame"),
                    "external": True,
                },
            ],
        })

    out.sort(key=lambda r: r["score"], reverse=True)
    return out


async def _detect_phase_vs_peer(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
) -> list[dict]:
    """Phases where your CPL is clearly worse than your opponents' in the
    same games.

    Different angle than ``phase_weakness``: that one compares a phase to
    YOUR other phases (so a player whose all phases are equally bad gets
    no flag); this one compares to the opponents you actually face, which
    catches "this phase looks normal for me but the people I play do it
    much better."

    Your moves and your opponents' come from the same games and tend to go
    wrong together; treating the two means as independent overstates the
    error of their difference, so the test errs on the cautious side.
    """
    rows = await _phase_cpl_rows(session, player_id, since, until)
    total_user_moves = sum(r[3] for r in rows if r[2])

    tests: list[_Test] = []
    info: dict[str, dict] = {}
    for ph in sorted({r[1] for r in rows if r[2]}):
        you = _clustered(rows, lambda phase, is_user, ph=ph: is_user and phase == ph)
        opp = _clustered(rows, lambda phase, is_user, ph=ph: not is_user and phase == ph)
        if opp.n < PHASE_VS_PEER_MIN_OPP_MOVES:
            continue
        if you.games < MIN_GAMES_FOR_CPL_TEST or opp.games < MIN_GAMES_FOR_CPL_TEST:
            continue
        diff, se, z = welch_z(you.mean, you.se, opp.mean, opp.se)
        info[ph] = {"you": you, "opp": opp, "diff": diff, "se": se, "z": z}
        tests.append(_Test(
            key=ph, p_value=p_upper(z),
            passes_min_effect=opp.mean > 0 and you.mean >= PHASE_VS_PEER_MIN_RATIO * opp.mean,
        ))
    level = _run_family(tests)

    out: list[dict] = []
    for t in tests:
        if not (t.rejected and t.passes_min_effect):
            continue
        ph = t.key
        i = info[ph]
        you, opp = i["you"], i["opp"]
        severity = _severity(cohens_d(i["diff"], you.sd, opp.sd))
        volume = _share(you.n, total_user_moves)
        theme = _PHASE_THEME.get(ph, "middlegame")

        out.append({
            "id": f"phase_vs_peer:{ph}",
            "kind": "phase_vs_peer",
            "title": f"Opponents outplay you in the {ph}",
            "summary": (
                f"CPL in the {ph}: you {you.mean:.1f} vs opponents "
                f"{opp.mean:.1f} (+{i['diff']:.1f}, z = {i['z']:.1f}). They handle this "
                f"phase materially better than you do."
            ),
            "score": _score(severity, volume),
            "severity": round(severity, 3),
            "volume": round(volume, 3),
            "evidence": {
                "phase": ph,
                "user_avg_cpl": round(you.mean, 1),
                "opponent_avg_cpl": round(opp.mean, 1),
                "delta_cp": round(i["diff"], 1),
                "delta_se": round(i["se"], 2),
                "z": round(i["z"], 2),
                "z_needed": round(_corrected_z(level), 2),
                "user_moves": you.n,
                "opponent_moves": opp.n,
                "games": you.games,
            },
            "actions": [
                {
                    "kind": "view_phase",
                    "label": "Open Phase Performance (with You/Opp/Δ breakdown)",
                    "href": f"/players/{player_id}/phases",
                },
                {
                    "kind": "puzzle_theme",
                    "label": f"Solve Lichess '{theme}' puzzles",
                    "href": _lichess_puzzle_url(theme),
                    "external": True,
                },
            ],
        })

    out.sort(key=lambda r: r["score"], reverse=True)
    return out


# --- Trend wrapper ----------------------------------------------------------

# A trend chip compares the current period with the equally long period just
# before it. Below this much prior data the comparison says nothing, so no
# chip ("worsening", "new since prior period", ...) is attached at all.
TREND_MIN_PRIOR_GAMES = 10
TREND_MIN_PRIOR_SHARE = 1 / 3  # prior games >= 1/3 of the current period's games


@dataclass(frozen=True, eq=False)
class _Period:
    """A half-open ``[since, until)`` window plus the player baseline computed
    over exactly that window."""

    since: datetime | None
    until: datetime | None
    baseline: dict


DetectorRun = Callable[[_Period], Awaitable[list[dict]]]


def _prior_window(since: datetime | None) -> datetime | None:
    """For a "current range starting at ``since``", return the start of the
    equivalent prior period (same length, ending where the current period
    begins). ``None`` for all-time: there is no prior period.
    """
    if since is None:
        return None
    delta = datetime.now(timezone.utc) - since
    return since - delta


async def _prior_period(
    session: AsyncSession,
    player_id: uuid.UUID,
    current: _Period,
) -> _Period | None:
    """The period ``[prior_since, current.since)`` with its own baseline, or
    ``None`` when there is no prior period or too little data in it."""
    prior_since = _prior_window(current.since)
    if prior_since is None:
        return None
    baseline = await _player_baseline(session, player_id, prior_since, until=current.since)
    needed = max(TREND_MIN_PRIOR_GAMES, TREND_MIN_PRIOR_SHARE * current.baseline["games"])
    if baseline["games"] < needed:
        return None
    return _Period(since=prior_since, until=current.since, baseline=baseline)


async def _run_with_trend(
    run: DetectorRun,
    current: _Period,
    prior: _Period | None,
) -> list[dict]:
    """Run a detector for the current period and, if there is a usable prior
    period, for that period too; then attach a ``trend`` field to each
    current rec.

    ``run`` receives the period and must pass its ``since``, ``until`` and
    ``baseline`` to the detector, so both runs see only their own games.
    Descriptive items (no severity to compare) get no trend.
    """
    recs = await run(current)
    if prior is None or all(r.get("descriptive") for r in recs):
        return recs

    try:
        prior_recs = await run(prior)
    except Exception:
        logger.exception("Prior-period detector failed; trend chip suppressed")
        return recs

    prior_by_id = {r["id"]: r for r in prior_recs}
    for rec in recs:
        if rec.get("descriptive"):
            continue
        p = prior_by_id.get(rec["id"])
        cur_sev = float(rec.get("severity", 0))
        if p is None:
            rec["trend"] = {
                "direction": "worsening",
                "current": cur_sev,
                "prior": 0.0,
                "delta": cur_sev,
                "note": "new since prior period",
            }
        else:
            prior_sev = float(p.get("severity", 0))
            delta = cur_sev - prior_sev
            if abs(delta) < 0.05:
                direction = "stable"
            elif delta > 0:
                direction = "worsening"
            else:
                direction = "improving"
            rec["trend"] = {
                "direction": direction,
                "current": cur_sev,
                "prior": prior_sev,
                "delta": round(delta, 3),
            }
    return recs


def _leak_key(rec: dict) -> str:
    return f"{rec['evidence']['opening_name']}:{rec['evidence']['color']}"


# --- Public entry point -----------------------------------------------------

async def get_recommendations(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None = None,
) -> dict:
    """Return a ranked list of weaknesses + training actions."""
    baseline = await _player_baseline(session, player_id, since)

    if baseline["games"] == 0:
        return {
            "baseline": baseline,
            "recommendations": [],
            "message": "No analyzed games in this range yet — finish an import first.",
        }

    current = _Period(since=since, until=None, baseline=baseline)
    # Trend chips only for non-"all" ranges with enough prior data.
    prior = await _prior_period(session, player_id, current)

    # Skip-set per period so anti_repertoire doesn't duplicate any opening
    # already promoted to a full leak in that same period.
    leak_keys: dict[_Period, set[str]] = {}

    async def opening_leaks_run(p: _Period) -> list[dict]:
        recs = await _detect_opening_leaks(
            session, player_id, p.baseline, p.baseline["games"],
            since=p.since, until=p.until,
        )
        leak_keys[p] = {_leak_key(r) for r in recs}
        return recs

    runs: list[DetectorRun] = [
        opening_leaks_run,
        lambda p: _detect_phase_weakness(session, player_id, p.baseline, since=p.since, until=p.until),
        lambda p: _detect_phase_vs_peer(session, player_id, since=p.since, until=p.until),
        lambda p: _detect_time_pressure(session, player_id, since=p.since, until=p.until),
        lambda p: _detect_rating_walls(session, player_id, p.baseline, since=p.since, until=p.until),
        lambda p: _detect_color_asymmetry(session, player_id, since=p.since, until=p.until),
        lambda p: _detect_missed_wins(session, player_id, since=p.since, until=p.until),
        lambda p: _detect_endgame_pattern(session, player_id, since=p.since, until=p.until),
        lambda p: _detect_tactic_blindspot(session, player_id, since=p.since, until=p.until),
        lambda p: _detect_blunder_pattern(session, player_id, p.baseline, since=p.since, until=p.until),
        lambda p: _detect_time_of_day(session, player_id, since=p.since, until=p.until),
        lambda p: _detect_tilt(session, player_id, since=p.since, until=p.until),
        # Must come after opening_leaks_run (uses its skip-set).
        lambda p: _detect_anti_repertoire(
            session, player_id, p.baseline, since=p.since, until=p.until,
            skip_keys=leak_keys.get(p, set()),
        ),
    ]

    parts: list[dict] = []
    for run in runs:
        parts += await _run_with_trend(run, current, prior)

    parts.sort(key=lambda r: r["score"], reverse=True)
    # Top-N — the user has a finite attention budget.
    top = parts[:TOP_N]

    return {
        "baseline": baseline,
        "recommendations": top,
        "totals": {
            "candidates": len(parts),
            "returned": len(top),
        },
    }
