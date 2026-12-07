"""Training recommendations: rank a player's weaknesses and propose actions.

The goal is *prescriptive* analytics. Other modules surface raw numbers (CPL
per phase, win-rate per opening, etc.); this one synthesises them into a short
ranked list of "things to work on" with concrete training links.

Heuristic, not ML — every recommendation is auditable: each item carries the
raw numbers that produced it, including the interval or z-score that
justified flagging it.
"""

import logging
import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from typing import Any
from urllib.parse import quote, urlencode

import chess
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from chess_review.analysis.motifs import _PIECE_VALUE, motif_in_sentence
from chess_review.analysis.winning import (
    WINNING_CP,
    WON_MIN_PLIES,
    is_clearly_lost,
    won_run_starts,
)
from chess_review.analytics.common import (
    capped_cpl_sql,
    CLOCKED_TIME_CLASSES,
    count_decided_sql,
    decided_sql,
    time_class_filter,
    user_accuracy_sql,
)
from chess_review.analytics.openings_winrate import get_opening_stats
from chess_review.analytics.phase_split import get_phase_performance
from chess_review.analytics.punishment import get_punishment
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
from chess_review.analytics.time_pressure import get_time_pressure_by_class
from chess_review.ingestion.source import provider_name
from chess_review.ingestion.termination import TIMEOUT as TERMINATION_TIMEOUT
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
# ratings, the opponents in the same games — also for losses on time),
# never absolute floors — with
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
# Example games (won positions that were not won) listed with the item.
MISSED_WINS_SAMPLES = 3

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
# The found-versus-missed comparison (analytics/punishment.py): when an
# opponent's error left a tactic on the board, how often you punished it, per
# motif of the engine's punishing line. Reference: your punish rate in the
# other opportunities (those without that motif). One BH family over the
# motifs. When a motif clearly falls short the item becomes a tested one;
# otherwise the descriptive item above stays as it was.
BLINDSPOT_MIN_OPPORTUNITIES = 20
BLINDSPOT_TENTATIVE_MIN_OPPORTUNITIES = 10
BLINDSPOT_MIN_GAP = 0.15        # punish rate at least 15 points under the rest
BLINDSPOT_SAMPLES = 3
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

# Time losses: of your clocked games decided on time, the share you lost
# (your flag fell) against 50 % (your opponents' flags fall as often). Each
# such game is one trial of a sign test, so the test needs no assumption about
# how often games are decided on time at all. Own reference: the opponents in
# the same games. Daily games are left out (a daily timeout means not moving
# for days, not a falling flag).
TIME_LOSS_MIN_GAMES = 10           # games decided on time
TIME_LOSS_TENTATIVE_MIN_GAMES = 6
TIME_LOSS_MIN_SHARE = 0.60         # you lose at least 60 % of them (3 to 2)
TIME_LOSS_REFERENCE = 0.50
TIME_LOSS_SAMPLES = 3

# Top-N returned to the page
TOP_N = 12

# --- Second layer: possible patterns ------------------------------------------
#
# Everything above defines the first layer (confirmed recommendations) and is
# not touched by what follows. With a few hundred games that layer is often
# nearly empty: a real but moderate leak needs more games than the player has
# to clear the corrected bar. The second layer shows what the first layer
# turned down *only because the test fell short*, clearly marked as tentative:
#
# * the candidate meets the detector's minimum effect (the same one as in the
#   first layer: a 10-point score gap, a 1.25x CPL ratio, ...);
# * it meets a minimum sample: the first layer's own minimum, or a lower one
#   (the *_TENTATIVE_MIN_* constants) for detectors whose test works on counts
#   (score / proportion tests with a continuity correction stay honest on
#   small samples). Tests on means keep their minimum: below
#   MIN_GAMES_FOR_CPL_TEST games a clustered standard error, and therefore a
#   p-value, is not worth reporting. A group below the first layer's minimum
#   is never added to the first layer's BH family (that would change the
#   first layer); its p-value is judged on its own;
# * its *uncorrected* one-sided p-value is below TENTATIVE_MAX_P = 0.10 (z >=
#   1.28: the gap is at least 1.28 standard errors). That is the noise floor.
#   0.20 (z >= 0.84) was considered and rejected: it lets in 0 out of 3 in an
#   opening against a 46% baseline (p = 0.15) and 0 out of 6 against a 24%
#   rating expectation (p = 0.18), outcomes that happen by chance about once
#   in six or seven tries, i.e. exactly the noise this layer must keep out.
#   Under pure chance about 1 in 10 tested groups still passes 0.10, which is
#   why the effect minimum, the sample minimum and the small cap
#   (TENTATIVE_TOP_N) stay in place. For the two-sided colour test the
#   floor is p < 0.20 two-sided, the same 0.10 on the observed side.
#
# Each tentative item has the same shape as a recommendation plus
# ``layer: "tentative"`` and ``evidence.tentative``: its p-value and z, the
# p-value and z the first layer would have needed (given the other tests in
# its family), and its sample against the first layer's minimum. Tentative
# items never get a trend chip and are ranked by the strength of their
# evidence, z (closest to the bar first; z rather than p because the colour
# test is two-sided): ranking them by severity would put the smallest, most
# extreme samples on top, the least reliable ones.
TENTATIVE_MAX_P = 0.10
TENTATIVE_TOP_N = 5
RATING_WALL_TENTATIVE_MIN_GAMES = 6
COLOR_TENTATIVE_MIN_GAMES = 6
BLUNDER_PATTERN_TENTATIVE_MIN_BLUNDERS = 12


# --- Helpers ----------------------------------------------------------------

def _window(
    since: datetime | None, until: datetime | None, time_class: str | None = None,
) -> list:
    """Game filters for the half-open period ``[since, until)`` and, when
    given, one tempo."""
    out = []
    if since is not None:
        out.append(Game.played_at >= since)
    if until is not None:
        out.append(Game.played_at < until)
    return out + time_class_filter(time_class)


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


def _lc(label: str) -> str:
    """A capitalised label for use mid-sentence."""
    return label[:1].lower() + label[1:]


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
    time_class: str | None = None,
) -> dict:
    """Player-wide baseline: total games, accuracy, CPL, blunder rate.

    Accuracy is the stored per-game value (games without one, i.e. without a
    scored move of the user's, don't count); CPL and blunders are summed
    over the user's scored moves in SQL."""
    game_filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None)]
    game_filters += _window(since, until, time_class)

    accs = [float(a) for a in (await session.execute(
        select(user_accuracy_sql())
        .where(and_(*game_filters), user_accuracy_sql().isnot(None))
        .order_by(Game.id)
    )).scalars().all()]

    cpl = capped_cpl_sql()
    row = (await session.execute(
        select(
            func.count().label("n"),
            func.sum(cpl).label("cpl_sum"),
            func.sum(cpl * cpl).label("cpl_sq"),
            func.sum(case(
                (GameMove.classification.in_(("blunder", "miss")), 1), else_=0,
            )).label("blunders"),
        )
        .join(Game, Game.id == GameMove.game_id)
        .where(and_(
            *game_filters, GameMove.is_user_move.is_(True), GameMove.cp_loss.isnot(None),
        ))
    )).one()
    user_moves = int(row.n or 0)
    blunders = int(row.blunders or 0)
    avg_cpl, cpl_sd = _mean_sd(user_moves, int(row.cpl_sum or 0), int(row.cpl_sq or 0))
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


def _mean_sd(n: int, total: int, total_sq: int) -> tuple[float, float]:
    """Mean and sample standard deviation of ``n`` integers from their sum
    and sum of squares: the statistic ``stats.mean_sd_se`` computes from the
    values themselves, here with exact integer arithmetic (no cancellation)."""
    if n == 0:
        return 0.0, 0.0
    mean = total / n
    if n < 2:
        return mean, 0.0
    return mean, math.sqrt((n * total_sq - total * total) / (n * (n - 1)))


async def _score_baseline(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None,
    time_class: str | None = None,
) -> tuple[int, float]:
    """Number of analysed games with a result, and the points scored in them
    (win 1, draw 1/2)."""
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None), decided_sql()]
    filters += _window(since, until, time_class)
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
    time_class: str | None = None,
) -> int:
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None)]
    filters += _window(since, until, time_class)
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
    time_class: str | None = None,
) -> dict[str, dict]:
    """Win rate + clamped avg CPL split by user_color."""
    clamped_cpl = capped_cpl_sql()
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None)]
    filters += _window(since, until, time_class)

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


class _PeriodQueries:
    """Results of the queries several detectors share, for one period
    (``[since, until)`` and tempo) of one request: each is computed at most
    once and then handed to every detector that needs it. Lives only as
    long as the request; nothing is kept across requests.

    Every detector takes an optional instance and makes its own when called
    without one (as the tests do), so it gets the same numbers either way.
    """

    def __init__(
        self,
        session: AsyncSession,
        player_id: uuid.UUID,
        since: datetime | None,
        until: datetime | None,
        time_class: str | None,
    ) -> None:
        self.session = session
        self.player_id = player_id
        self.since = since
        self.until = until
        self.time_class = time_class
        self._done: dict[object, Any] = {}

    async def _once(self, key: object, make: Callable[[], Awaitable[Any]]) -> Any:
        if key not in self._done:
            self._done[key] = await make()
        return self._done[key]

    async def score_baseline(self) -> tuple[int, float]:
        result: tuple[int, float] = await self._once("score", lambda: _score_baseline(
            self.session, self.player_id, self.since, self.until, self.time_class,
        ))
        return result

    async def analyzed_game_count(self) -> int:
        result: int = await self._once("analyzed", lambda: _analyzed_game_count(
            self.session, self.player_id, self.since, self.until, self.time_class,
        ))
        return result

    async def opening_stats(self, min_games: int) -> list[dict[str, Any]]:
        """``get_opening_stats`` with ``min_games``: one query for every
        opening, filtered here (the same rows, in the same order, as asking
        with that minimum)."""
        rows: list[dict[str, Any]] = await self._once("openings", lambda: get_opening_stats(
            self.session, self.player_id, min_games=1, since=self.since, until=self.until,
            time_class=self.time_class,
        ))
        return [o for o in rows if o["games"] >= min_games]

    async def opening_cpl(self) -> dict[tuple[str | None, str, str], ClusteredMean]:
        result: dict[tuple[str | None, str, str], ClusteredMean] = await self._once(
            "opening_cpl", lambda: _opening_cpl(
                self.session, self.player_id, self.since, self.until, self.time_class,
            ),
        )
        return result

    async def phase_cpl_rows(self) -> list["_PhaseRow"]:
        result: list[_PhaseRow] = await self._once("phase_rows", lambda: _phase_cpl_rows(
            self.session, self.player_id, self.since, self.until, self.time_class,
        ))
        return result

    async def time_pressure(self, classes: list[str]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = await self._once(
            ("time_pressure", tuple(classes)), lambda: get_time_pressure_by_class(
                self.session, self.player_id, classes, since=self.since, until=self.until,
            ),
        )
        return result


def _queries_for(
    queries: "_PeriodQueries | None",
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None,
    time_class: str | None,
) -> "_PeriodQueries":
    """The shared query results of this period, or a private set when the
    caller passed none."""
    if queries is not None:
        return queries
    return _PeriodQueries(session, player_id, since, until, time_class)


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


def _games_href(player_id: uuid.UUID, **filters: str | int | None) -> str:
    """In-app link to the game list, filtered to the group an item is about.

    The keys are the game list's URL parameters (``pages/GameList.tsx``):
    ``openingName`` (exact name), ``eco``, ``color``, ``result``,
    ``oppMin``/``oppMax`` (opponent rating, ``[min, max)``), ``endgame``
    (won-endgame bucket), ``motif`` (missed tactic), ``termination``
    (how the game ended) and ``provider`` (one source: chesscom | lichess,
    with the rating bounds, whose scale differs per source). Every detector only
    counts analysed games, so the link does too. The page adds the
    app-wide range and tempo, so the list shows the games the item rests on.
    ``None`` values are left out.
    """
    params = {k: str(v) for k, v in filters.items() if v is not None}
    params["analyzed"] = "yes"
    return f"/players/{player_id}/games?{urlencode(params)}"


def _page_href(player_id: uuid.UUID, page: str, **selection: str) -> str:
    """In-app link to an analysis page, with its selection (query
    parameters the page reads, e.g. ``bucket`` or ``motif``)."""
    qs = f"?{urlencode(selection)}" if selection else ""
    return f"/players/{player_id}/{page}{qs}"


def _practice_action(player_id: uuid.UUID, **selection: str) -> dict[str, Any]:
    """"Practice these": the Practice page with the item's group as its
    filter (the positions where you went wrong in that group)."""
    return {
        "kind": "practice",
        "label": "Practice these",
        "href": _page_href(player_id, "practice", **selection),
    }


# Lichess Puzzle Storm is the timed puzzle mode (analogous to chess.com Puzzle Rush).
_PUZZLE_STORM_URL = "https://lichess.org/storm"

# Studies tagged "Opening" — Lichess study topic pages require a /hot or
# /mine suffix; the bare /study/topic/Opening 404s.
_OPENING_STUDIES_URL = "https://lichess.org/study/topic/Opening/hot"


# --- Detectors --------------------------------------------------------------

@dataclass
class _Test:
    """One hypothesis test inside a detector family.

    ``in_family`` is False for a group that only meets the second layer's
    (lower) sample minimum: it is left out of the BH family and can only
    ever become a tentative item.
    """

    key: Any
    p_value: float
    passes_min_effect: bool
    in_family: bool = True
    rejected: bool = False


def _run_family(tests: list[_Test]) -> float:
    """Benjamini-Hochberg over a detector family (the ``in_family`` tests);
    marks ``rejected`` and returns the per-test level used (0.0 if nothing
    was rejected)."""
    family = [t for t in tests if t.in_family]
    flags, level = benjamini_hochberg([t.p_value for t in family], ALPHA)
    for t, flag in zip(family, flags):
        t.rejected = flag
    return level


def _is_confirmed(t: _Test) -> bool:
    return t.rejected and t.passes_min_effect


def _is_tentative(t: _Test) -> bool:
    """Turned down by the test only: big enough, enough data for the second
    layer, and above the noise floor."""
    return not _is_confirmed(t) and t.passes_min_effect and t.p_value < TENTATIVE_MAX_P


def _p_needed(tests: list[_Test], t: _Test) -> float:
    """The p-value ``t`` would have needed for BH to accept it, the other
    tests unchanged.

    With R rejections among m family tests, a not-rejected test is rejected
    exactly when its p-value is at most ALPHA * (R + 1) / m (it would become
    the (R+1)-th smallest). A test outside the family is judged as if it had
    been added to it (m + 1 tests).
    """
    family = [x for x in tests if x.in_family]
    m = len(family) + (0 if t.in_family else 1)
    r = sum(1 for x in family if x.rejected)
    return ALPHA * (r + 1) / max(m, 1)


def _tentative_evidence(
    *,
    p_value: float,
    p_needed: float,
    sample: int,
    sample_needed: int,
    unit: str = "games",
    tests_in_family: int = 1,
    two_sided: bool = False,
) -> dict:
    """How far a tentative candidate is from the first layer's bar."""
    def z_of(p: float) -> float:
        p = min(max(p, 1e-12), 1 - 1e-12)
        return z_for_one_sided(p / 2 if two_sided else p)

    return {
        "p_value": round(p_value, 4),
        "p_needed": round(p_needed, 4),
        "z": round(z_of(p_value), 2),
        "z_needed": round(z_of(p_needed), 2),
        "two_sided": two_sided,
        "sample": sample,
        "sample_needed": sample_needed,
        "sample_unit": unit,
        "tests_in_family": tests_in_family,
        "noise_floor_p": 2 * TENTATIVE_MAX_P if two_sided else TENTATIVE_MAX_P,
    }


def _tentative_note(info: dict, use_z: bool) -> str:
    """One plain sentence for the summary: what is missing."""
    unit = info["sample_unit"]
    if info["sample"] < info["sample_needed"]:
        return (
            f" Not conclusive yet: only {info['sample']} {unit} where "
            f"{info['sample_needed']} are needed for a firm conclusion "
            f"(p = {info['p_value']:.2f})."
        )
    checks = (
        f", {info['tests_in_family']} checks" if info["tests_in_family"] > 1 else ""
    )
    if use_z:
        bar = f"z = {info['z']:.2f} where {info['z_needed']:.2f} is needed{checks}"
    else:
        bar = f"p = {info['p_value']:.3f} where {info['p_needed']:.3f} is needed{checks}"
    return f" Not conclusive yet: {bar}, over {info['sample']} {unit}."


def _as_tentative(item: dict, info: dict, *, title: str, use_z: bool = False) -> dict:
    """Mark ``item`` as a second-layer item.

    ``title`` replaces the first-layer title, which states the weakness as a
    fact ("You collapse...", "...is underperforming"). A possible pattern has
    not passed the test, so its title must be cautious ("may", "might"); it
    is required so no detector can forget it. The ``id`` stays the same.
    """
    item["layer"] = "tentative"
    item["title"] = title
    item["evidence"]["tentative"] = info
    item["summary"] += _tentative_note(info, use_z)
    item.pop("trend", None)
    return item


def _family_tentative(
    tests: list[_Test], t: _Test, sample: int, sample_needed: int, unit: str = "games",
) -> dict:
    """``_tentative_evidence`` for a test inside a (BH) family."""
    return _tentative_evidence(
        p_value=t.p_value,
        p_needed=_p_needed(tests, t),
        sample=sample,
        sample_needed=sample_needed,
        unit=unit,
        tests_in_family=sum(1 for x in tests if x.in_family),
    )


async def _opening_cpl(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None,
    time_class: str | None = None,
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
    filters += _window(since, until, time_class)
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
    time_class: str | None = None,
    queries: _PeriodQueries | None = None,
) -> list[dict]:
    """Test every opening (eco, name, colour) with ``min_games <= games <
    max_games`` decided games against the player's own baseline score and
    baseline CPL, as one BH family. Returns the flagged openings with their
    statistics: ``layer`` "confirmed" when an arm passes the corrected test,
    else "tentative" (with ``tentative`` evidence) when an arm qualifies for
    the second layer."""
    q = _queries_for(queries, session, player_id, since, until, time_class)
    n_all, points_all = await q.score_baseline()
    if n_all == 0:
        return []
    base_score = points_all / n_all
    base_cpl = baseline["avg_cpl"]
    base_sd = baseline.get("cpl_sd") or 0.0

    stats = await q.opening_stats(min_games)
    stats = [
        o for o in stats
        if o["opening_name"] and (max_games is None or o["games"] < max_games)
    ]
    cpl_by_group = await q.opening_cpl()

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
    by_key = {t.key: t for t in tests}

    out: list[dict] = []
    for o in stats:
        arms = {
            arm: by_key[(id(o), arm)] for arm in ("score", "cpl") if (id(o), arm) in by_key
        }
        hits = {arm for arm, t in arms.items() if _is_confirmed(t)}
        layer = "confirmed"
        if not hits:
            # Second layer only when no arm is confirmed, so an opening is
            # never in both layers.
            hits = {arm for arm, t in arms.items() if _is_tentative(t)}
            layer = "tentative"
        if not hits:
            continue
        score_hit = "score" in hits
        cpl_hit = "cpl" in hits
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
        tentative = None
        if layer == "tentative":
            closest = min((arms[a] for a in hits), key=lambda t: t.p_value)
            tentative = _family_tentative(tests, closest, n, min_games)
            tentative["arm"] = closest.key[1]
        out.append({
            "opening": o,
            "layer": layer,
            "tentative": tentative,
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
                # A number in the evidence (pinned by its test): an opening
                # without a scored move of the user's counts as 0 here.
                "avg_cpl": o["avg_cpl"] if o["avg_cpl"] is not None else 0.0,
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
    time_class: str | None = None,
    tentative: list[dict] | None = None,
    queries: _PeriodQueries | None = None,
) -> list[dict]:
    """Openings (>= 5 games) where you score clearly below your own overall
    score, or play clearly less accurately than your own overall CPL.

    Returns the confirmed items; second-layer items are appended to
    ``tentative`` when a list is given (as for every detector)."""
    if total_games == 0:
        return []
    items = await _opening_family(
        session, player_id, baseline, since, until,
        min_games=MIN_GAMES_FOR_OPENING_LEAK, max_games=None, time_class=time_class,
        queries=queries,
    )
    out: list[dict] = []
    for it in items:
        o = it["opening"]
        severity, volume = it["severity"], it["volume"]
        item = {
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
                    "href": _opening_games_href(player_id, o),
                },
                _practice_action(player_id, opening=o["opening_name"], color=o["color"]),
                {
                    "kind": "study_line",
                    "label": "Open on Lichess Opening Browser",
                    "href": _opening_browser_url(o["eco"], o["opening_name"]),
                    "external": True,
                },
            ],
        }
        _route(
            item, it, out, tentative,
            tentative_title=f"Possible leak in {o['opening_name']} as {o['color']}",
        )
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


def _opening_games_href(player_id: uuid.UUID, o: dict[str, Any]) -> str:
    """The games of one opening group: (eco, exact name, colour), the same
    grouping as ``get_opening_stats``."""
    return _games_href(
        player_id, openingName=o["opening_name"], eco=o["eco"], color=o["color"],
    )


def _route(
    item: dict, it: dict, out: list[dict], tentative: list[dict] | None,
    *, tentative_title: str,
) -> None:
    """Put an opening-family item in the confirmed list or, marked and with
    its cautious title, in the tentative sink."""
    if it["layer"] == "confirmed":
        out.append(item)
    elif tentative is not None:
        use_z = it["tentative"].get("arm") == "cpl"
        tentative.append(
            _as_tentative(item, it["tentative"], title=tentative_title, use_z=use_z)
        )


async def _detect_anti_repertoire(
    session: AsyncSession,
    player_id: uuid.UUID,
    baseline: dict,
    since: datetime | None,
    skip_keys: set[str],
    until: datetime | None = None,
    time_class: str | None = None,
    tentative: list[dict] | None = None,
    queries: _PeriodQueries | None = None,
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
        time_class=time_class, queries=queries,
    )
    out: list[dict] = []
    for it in items:
        o = it["opening"]
        key = f"{o['opening_name']}:{o['color']}"
        if key in skip_keys:
            continue
        severity, volume = it["severity"], it["volume"]
        prefix = (
            "Only a few games, but clearly bad. " if it["layer"] == "confirmed"
            else "Only a few games. "
        )
        item = {
            "id": f"anti_repertoire:{key}",
            "kind": "anti_repertoire",
            "title": f"Unprepared line: {o['opening_name']} as {o['color']}",
            "summary": _opening_summary(it, prefix=prefix),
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
                    "href": _opening_games_href(player_id, o),
                },
                _practice_action(player_id, opening=o["opening_name"], color=o["color"]),
            ],
        }
        _route(
            item, it, out, tentative,
            tentative_title=f"Possibly unprepared line: {o['opening_name']} as {o['color']}",
        )
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


_PhaseRow = tuple[uuid.UUID, str, bool, int, float, float]


async def _phase_cpl_rows(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None,
    time_class: str | None = None,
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
    filters += _window(since, until, time_class)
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
    time_class: str | None = None,
    tentative: list[dict] | None = None,
    queries: _PeriodQueries | None = None,
) -> list[dict]:
    """A phase where your CPL is clearly higher than in your other phases."""
    if baseline["avg_cpl"] == 0:
        return []
    q = _queries_for(queries, session, player_id, since, until, time_class)
    phases = await get_phase_performance(
        session, player_id, since, until=until, time_class=time_class,
    )
    rows = await q.phase_cpl_rows()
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
        confirmed = _is_confirmed(t)
        if not (confirmed or (tentative is not None and _is_tentative(t))):
            continue
        ph = t.key
        s = stats[ph]
        cm, rest = s["cm"], s["rest"]
        p = by_phase.get(ph, {})
        severity = _severity(cohens_d(s["diff"], cm.sd, rest.sd))
        volume = _share(cm.n, total_moves)
        theme = _PHASE_THEME.get(ph, "middlegame")
        ratio = cm.mean / rest.mean
        item = {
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
                _practice_action(player_id, phase=ph),
            ],
        }
        if confirmed:
            out.append(item)
        elif tentative is not None:
            info = _family_tentative(tests, t, cm.games, MIN_GAMES_FOR_CPL_TEST)
            tentative.append(_as_tentative(
                item, info, use_z=True, title=f"{ph.capitalize()} may be your weak phase",
            ))
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


async def _detect_time_pressure(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
    time_class: str | None = None,
    tentative: list[dict] | None = None,
    queries: _PeriodQueries | None = None,
) -> list[dict]:
    """Per time class: a clock bucket whose CPL is clearly higher than in the
    calmest bucket that has enough data.

    Buckets are shares of the starting time left (``analytics/time_pressure``).
    The calmest qualifying bucket is the reference (not the best one: picking
    the best and the worst bucket out of five both stretch the gap by
    chance). Each other qualifying bucket is tested against it; all buckets
    of all time classes form one BH family. Daily games have no running
    clock and are not part of it (a ``time_class`` of "daily" gives nothing).
    """
    per_tc: dict[str, list[dict]] = {}
    total_moves = 0
    classes: list[str] = [
        c for c in CLOCKED_TIME_CLASSES if time_class is None or c == time_class
    ]
    q = _queries_for(queries, session, player_id, since, until, time_class)
    by_class = await q.time_pressure(classes) if classes else {}
    for tc in classes:
        buckets = by_class[tc]["buckets"]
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

    # One item per time class: its worst confirmed bucket or, when none is
    # confirmed, its worst tentative bucket (never both for one class).
    worst_by_tc: dict[str, tuple[bool, float, dict, _Test]] = {}
    for t in tests:
        confirmed = _is_confirmed(t)
        if not (confirmed or _is_tentative(t)):
            continue
        tc = t.key[0]
        i = info[t.key]
        d = cohens_d(i["diff"], i["bucket"]["cpl_sd"], i["ref"]["cpl_sd"])
        if tc not in worst_by_tc or (confirmed, d) > worst_by_tc[tc][:2]:
            worst_by_tc[tc] = (confirmed, d, i, t)

    out: list[dict] = []
    for tc, (confirmed, d, i, t) in worst_by_tc.items():
        if not confirmed and tentative is None:
            continue
        worst, ref = i["bucket"], i["ref"]
        ratio = worst["avg_cpl"] / ref["avg_cpl"]
        severity = _severity(d)
        volume = _share(worst["sample_size"], total_moves)
        item = {
            "id": f"time:{tc}:{worst['bucket']}",
            "kind": "time_pressure",
            "title": f"You collapse with {_lc(worst['label'])} in {tc}",
            "summary": (
                f"CPL jumps to {worst['avg_cpl']:.0f} with {_lc(worst['label'])} "
                f"(vs {ref['avg_cpl']:.0f} with {_lc(ref['label'])}, "
                f"{ratio:.1f}x worse) over {worst['sample_size']} moves from "
                f"{worst['games']} games. Blunder rate {worst['blunder_rate'] * 100:.1f}%."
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
                    "label": _SLOWER_CONTROL.get(tc, "Try a slower time control"),
                },
                {
                    "kind": "puzzle_theme",
                    "label": "Practise Puzzle Storm (timed)",
                    "href": _PUZZLE_STORM_URL,
                    "external": True,
                },
                {
                    "kind": "view_time",
                    "label": f"Open Time Pressure page ({tc})",
                    "href": _page_href(player_id, "time", tempo=tc),
                },
            ],
        }
        if confirmed:
            out.append(item)
        elif tentative is not None:
            info_t = _family_tentative(tests, t, worst["games"], MIN_GAMES_FOR_CPL_TEST)
            tentative.append(_as_tentative(
                item, info_t, use_z=True,
                title=f"You may collapse with {_lc(worst['label'])} in {tc}",
            ))
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


_SLOWER_CONTROL = {
    "bullet": "Try a slower time control (blitz)",
    "blitz": "Try a slower time control (rapid)",
    "rapid": "Try a longer rapid control (for example 30 minutes)",
    "classical": "Try a longer classical control, or one with a larger increment",
}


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
    time_class: str | None = None,
    tentative: list[dict] | None = None,
) -> list[dict]:
    """Opponent-rating buckets where you score clearly below what the two
    ratings predict.

    Per game the expected score is Elo's ``1 / (1 + 10^(-diff/400))`` from
    your rating and your opponent's rating in that game; per bucket the
    actual score (win 1, draw 1/2) is compared with the sum of those
    expectations. Games without a result or without both ratings don't
    count.

    The buckets are absolute ratings and chess.com's and Lichess's ratings
    are different scales, so a bucket is one source's bucket: its games,
    ratings and averages all come from that source alone (``provider`` in
    the evidence; the links filter on it). The buckets of both sources are
    one Benjamini-Hochberg family, like the buckets of one source.
    """
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        decided_sql(),
        Game.white_rating.isnot(None),
        Game.black_rating.isnot(None),
    ]
    filters += _window(since, until, time_class)
    games = (await session.execute(
        select(
            Game.id, Game.provider, Game.user_color, Game.white_rating, Game.black_rating,
            Game.user_result,
        )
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

    buckets: dict[tuple[str, str], dict] = {}
    for g in games:
        user_white = g.user_color == "white"
        own = g.white_rating if user_white else g.black_rating
        opp = g.black_rating if user_white else g.white_rating
        bucket = _rating_bucket(opp)
        points = _result_points(g.user_result)
        if bucket is None or points is None:
            continue
        b = buckets.setdefault((g.provider, bucket[0]), {
            "provider": g.provider, "label": bucket[0], "low": bucket[1], "high": bucket[2], "games": 0, "points": 0.0,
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
    several_sources = len({b["provider"] for b in buckets.values()}) > 1
    tests: list[_Test] = []
    for key, b in buckets.items():
        if b["games"] < RATING_WALL_TENTATIVE_MIN_GAMES:
            continue
        exp_rate = b["expected"] / b["games"]
        z = proportion_score_test(b["points"], b["games"], exp_rate)
        tests.append(_Test(
            key=key, p_value=p_lower(z),
            passes_min_effect=exp_rate - b["points"] / b["games"] >= RATING_WALL_MIN_GAP,
            # 6-9 games: second layer only, outside the family.
            in_family=b["games"] >= RATING_WALL_MIN_GAMES,
        ))
    level = _run_family(tests)
    z_crit = _corrected_z(level)
    family_size = sum(1 for t in tests if t.in_family)

    base_cpl = max(baseline["avg_cpl"], 5.0)
    out: list[dict] = []
    for t in tests:
        confirmed = _is_confirmed(t)
        if not (confirmed or (tentative is not None and _is_tentative(t))):
            continue
        b = buckets[t.key]
        n = b["games"]
        score_rate = b["points"] / n
        exp_rate = b["expected"] / n
        avg_cpl = b["cpl_sum"] / b["cpl_n"] if b["cpl_n"] else 0.0
        # Distinguish "out-prepared" (CPL ~normal) vs "blundering" (CPL high).
        cpl_ratio = avg_cpl / base_cpl
        provider = b["provider"]
        # "Opponents rated 1400-1600" names the source when the games come
        # from two: the numbers mean something else on each site.
        where = f" on {provider_name(provider)}" if several_sources else ""
        # The losses in this bracket (all its games if there are none: a
        # bracket can fall short on draws alone).
        if b["losses"]:
            review = {
                "kind": "review_games",
                "label": f"Review your {b['losses']} losses against this bracket",
                "href": _games_href(
                    player_id, oppMin=b["low"], oppMax=b["high"], result="loss",
                    provider=provider,
                ),
            }
        else:
            review = {
                "kind": "review_games",
                "label": f"Review your {n} games against this bracket",
                "href": _games_href(
                    player_id, oppMin=b["low"], oppMax=b["high"], provider=provider,
                ),
            }
        bracket_page = {
            "kind": "view_ratings",
            "label": "Open Performance by Rating (this bracket)",
            "href": _page_href(player_id, "ratings", bucket=b["label"], provider=provider),
        }
        if cpl_ratio < 1.1:
            mode = "out-prepared / positional"
            why = "Your CPL is fine here — losses don't come from blunders."
            actions = [
                review,
                {
                    "kind": "study_repertoire",
                    "label": "Strengthen your opening repertoire (Lichess studies)",
                    "href": _OPENING_STUDIES_URL,
                    "external": True,
                },
                bracket_page,
            ]
        else:
            mode = "blunder-driven"
            why = f"CPL is {cpl_ratio:.1f}x baseline against this strength — they punish your mistakes."
            actions = [
                review,
                {
                    "kind": "puzzle_theme",
                    "label": "Solve tactics puzzles",
                    "href": _lichess_puzzle_url("tactics"),
                    "external": True,
                },
                bracket_page,
            ]

        severity = _severity(cohens_h(exp_rate, score_rate))
        volume = _share(n, total_games)
        lo, hi = wilson_interval(b["points"], n, z_crit)
        item = {
            "id": f"rating:{provider}:{b['label']}",
            "kind": "rating_wall",
            "title": (
                f"Opponents rated {b['label']}{where} score better against you "
                "than their rating predicts"
            ),
            "summary": (
                f"You scored {score_rate * 100:.0f}% over {n} games (plausible range "
                f"{lo * 100:.0f}-{hi * 100:.0f}%) where the ratings predict "
                f"{exp_rate * 100:.0f}%. {why}"
            ),
            "score": _score(severity, volume),
            "severity": round(severity, 3),
            "volume": round(volume, 3),
            "evidence": {
                # The source whose games and ratings these are
                # (chesscom | lichess).
                "provider": provider,
                "bucket": b["label"],
                # Opponent rating range of the bucket, [low, high).
                "low": b["low"],
                "high": b["high"],
                "games": n,
                "wins": b["wins"], "draws": b["draws"], "losses": b["losses"],
                "score_rate": round(score_rate, 3),
                "expected_score_rate": round(exp_rate, 3),
                "points": b["points"],
                "expected_points": round(b["expected"], 2),
                "score_ci": [round(lo, 3), round(hi, 3)],
                "ci_confidence": _confidence(level),
                "tests_in_family": family_size,
                "avg_own_rating": round(b["own_sum"] / n),
                "avg_opponent_rating": round(b["opp_sum"] / n),
                "avg_cpl": round(avg_cpl, 1),
                "baseline_cpl": base_cpl,
                "mode": mode,
            },
            "actions": actions,
        }
        if confirmed:
            out.append(item)
        elif tentative is not None:
            info = _family_tentative(tests, t, n, RATING_WALL_MIN_GAMES)
            tentative.append(_as_tentative(
                item, info,
                title=(
                    f"Opponents rated {b['label']}{where} may score better against you "
                    "than their rating predicts"
                ),
            ))
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


async def _detect_color_asymmetry(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
    time_class: str | None = None,
    tentative: list[dict] | None = None,
) -> list[dict]:
    """A clear score gap between your white and your black games
    (two-proportion test on the score, two-sided)."""
    by = await _color_split(session, player_id, since, until, time_class)
    if "white" not in by or "black" not in by:
        return []
    w, b = by["white"], by["black"]
    fewest = min(w["games"], b["games"])
    if fewest < COLOR_TENTATIVE_MIN_GAMES:
        return []

    w_points = w["wins"] + 0.5 * w["draws"]
    b_points = b["wins"] + 0.5 * b["draws"]
    diff, z = two_proportion_z(w_points, w["games"], b_points, b["games"])
    p = p_two_sided(z)
    if abs(diff) < COLOR_MIN_GAP:
        return []
    confirmed = fewest >= COLOR_MIN_GAMES and p < ALPHA
    # Second layer: two-sided floor 2 * TENTATIVE_MAX_P (the same one-sided
    # 0.10 on the side the gap is on).
    if not confirmed and (tentative is None or p >= 2 * TENTATIVE_MAX_P):
        return []

    weaker = "white" if diff < 0 else "black"
    stronger = "black" if weaker == "white" else "white"
    w_rate, b_rate = w_points / w["games"], b_points / b["games"]
    rates = {"white": w_rate, "black": b_rate}
    severity = _severity(cohens_h(rates[stronger], rates[weaker]))
    volume = _share(by[weaker]["games"], w["games"] + b["games"])
    gap = abs(diff) * 100

    item = {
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
                "label": f"Review your {by[weaker]['games']} {weaker} games",
                "href": _games_href(player_id, color=weaker),
            },
        ],
    }
    if confirmed:
        return [item]
    if tentative is not None:
        info = _tentative_evidence(
            p_value=p, p_needed=ALPHA, sample=fewest, sample_needed=COLOR_MIN_GAMES,
            unit="games per colour", two_sided=True,
        )
        tentative.append(_as_tentative(
            item, info, title=f"Your {weaker} repertoire may be underperforming",
        ))
    return []


async def _detect_missed_wins(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
    time_class: str | None = None,
    tentative: list[dict] | None = None,
) -> list[dict]:
    """Games where the user held a won position and failed to convert.

    "Held a won position" is the shared definition (``analysis/winning.py``),
    so a one-ply spike doesn't count. Games without a result ("unknown") are
    left out: they are neither converted nor missed. Flags when the interval
    around the conversion rate lies below ``MISSED_WINS_FLOOR``.
    """
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None), decided_sql()]
    filters += _window(since, until, time_class)

    rows = (await session.execute(
        select(Game.id, Game.user_color, Game.user_result, Game.played_at)
        .where(and_(*filters))
        .order_by(Game.played_at.desc())
    )).all()
    if not rows:
        return []

    moves = (await session.execute(
        select(
            GameMove.game_id, GameMove.ply, GameMove.eval_after_cp,
            GameMove.is_user_move, GameMove.classification,
        )
        .join(Game, Game.id == GameMove.game_id)
        .where(and_(*filters))
        .order_by(GameMove.game_id, GameMove.ply)
    )).all()

    color_by_game = {r.id: r.user_color for r in rows}
    evals_by_game: dict[uuid.UUID, list[tuple[int, int | None]]] = {}
    user_moves_by_game: dict[uuid.UUID, list[tuple[int, str | None]]] = {}
    for gid, ply, eval_cp, is_user, classification in moves:
        sign = 1 if color_by_game[gid] == "white" else -1
        evals_by_game.setdefault(gid, []).append(
            (ply, None if eval_cp is None else sign * eval_cp)
        )
        if is_user:
            user_moves_by_game.setdefault(gid, []).append((ply, classification))

    winning_games: list[uuid.UUID] = []
    # Games that were won on the board but not won: the examples to review,
    # newest first, each with the move where the win slipped away.
    missed_samples: list[dict[str, Any]] = []
    converted = 0
    drawn = 0
    lost = 0
    for r in rows:
        starts = won_run_starts(evals_by_game.get(r.id, []))
        if not any(s is not None for s in starts):
            continue
        winning_games.append(r.id)
        if r.user_result == "win":
            converted += 1
            continue
        if r.user_result == "draw":
            drawn += 1
        else:
            lost += 1
        if len(missed_samples) < MISSED_WINS_SAMPLES:
            first_won = next(s for s in starts if s is not None)
            missed_samples.append({
                "game_id": str(r.id),
                "move_ply": _slip_ply(user_moves_by_game.get(r.id, []), first_won),
            })

    n = len(winning_games)
    if n < MISSED_WINS_MIN_GAMES:
        return []
    conversion = converted / n
    z_crit = z_for_one_sided(ALPHA)
    lo, hi = wilson_interval(converted, n, z_crit)
    confirmed = hi < MISSED_WINS_FLOOR
    # The same score test the interval inverts, for the second layer.
    p = p_lower(proportion_score_test(converted, n, MISSED_WINS_FLOOR))
    if not confirmed and (
        tentative is None or conversion >= MISSED_WINS_FLOOR or p >= TENTATIVE_MAX_P
    ):
        return []

    severity = _severity(cohens_h(MISSED_WINS_FLOOR, conversion))
    volume = _share(n, len(rows))
    missed = drawn + lost

    item = {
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
            "sample_games": missed_samples,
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
    }
    if confirmed:
        return [item]
    if tentative is not None:
        info = _tentative_evidence(
            p_value=p, p_needed=ALPHA, sample=n, sample_needed=MISSED_WINS_MIN_GAMES,
        )
        tentative.append(_as_tentative(
            item, info, title="You may be leaving winning positions on the board",
        ))
    return []


_SLIP_ORDER = (("miss",), ("blunder", "mistake"), ("inaccuracy",))


def _slip_ply(user_moves: list[tuple[int, str | None]], won_from: int) -> int:
    """The user move where a won position slipped away: the first ``miss``
    (the classifier's label for exactly that) from ``won_from`` on, else the
    first blunder or mistake, else the first inaccuracy; ``won_from`` itself
    when none is found. ``user_moves`` are ``(ply, classification)`` in ply
    order."""
    for labels in _SLIP_ORDER:
        for ply, classification in user_moves:
            if ply >= won_from and classification in labels:
                return ply
    return won_from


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
    time_class: str | None = None,
    tentative: list[dict] | None = None,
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
    filters += _window(since, until, time_class)

    before = aliased(Position)
    rows = (await session.execute(
        select(
            GameMove.game_id,
            GameMove.ply,
            GameMove.uci,
            before.fen_key.label("fen_before"),
            Position.fen_key.label("fen_after"),
            Game.user_color,
        )
        .join(Game, GameMove.game_id == Game.id)
        .join(Position, GameMove.position_after_id == Position.id)
        .join(before, GameMove.position_before_id == before.id)
        .where(and_(*filters))
        # Newest games first, so the examples are recent ones.
        .order_by(Game.played_at.desc(), GameMove.ply)
    )).all()

    total = len(rows)
    if total < BLUNDER_PATTERN_TENTATIVE_MIN_BLUNDERS:
        return []

    hung = 0
    hung_games: set[uuid.UUID] = set()
    samples: list[dict[str, Any]] = []
    for r in rows:
        captured = _captured_value(r.fen_before, r.uci)
        if _is_hung_piece_blunder(r.fen_after, r.user_color == "white", captured):
            hung += 1
            if len(samples) < 3 and r.game_id not in hung_games:
                samples.append({"game_id": str(r.game_id), "move_ply": r.ply})
            hung_games.add(r.game_id)

    rate = hung / total
    lo, hi = wilson_interval(hung, total, z_for_one_sided(ALPHA))
    confirmed = total >= BLUNDER_PATTERN_MIN_BLUNDERS and lo > BLUNDER_PATTERN_HUNG_FLOOR
    p = p_upper(proportion_score_test(hung, total, BLUNDER_PATTERN_HUNG_FLOOR))
    if not confirmed and (
        tentative is None or rate <= BLUNDER_PATTERN_HUNG_FLOOR or p >= TENTATIVE_MAX_P
    ):
        return []

    severity = _severity(cohens_h(rate, BLUNDER_PATTERN_HUNG_FLOOR))
    volume = _share(len(hung_games), baseline["games"])

    item = {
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
            "sample_games": samples,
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
    }
    if confirmed:
        return [item]
    if tentative is not None:
        info = _tentative_evidence(
            p_value=p, p_needed=ALPHA, sample=total,
            sample_needed=BLUNDER_PATTERN_MIN_BLUNDERS, unit="blunders",
        )
        tentative.append(_as_tentative(
            item, info, title="Your blunders may be mostly hanging pieces",
        ))
    return []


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
    time_class: str | None = None,
    tentative: list[dict] | None = None,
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
    filters += _window(since, until, time_class)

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

    # One item: the worst confirmed block or, if none, the worst tentative one.
    flagged = [t for t in tests if _is_confirmed(t)]
    confirmed = bool(flagged)
    if not confirmed and tentative is not None:
        flagged = [t for t in tests if _is_tentative(t)]
    if not flagged:
        return []
    best = max(
        flagged,
        key=lambda t: cohens_d(
            info[t.key]["diff"], info[t.key]["cm"].sd, info[t.key]["rest"].sd,
        ),
    )
    start = best.key
    i = info[start]
    cm, rest = i["cm"], i["rest"]
    ratio = cm.mean / rest.mean
    severity = _severity(cohens_d(i["diff"], cm.sd, rest.sd))
    volume = _share(cm.games, total_games)
    label = _bucket_label(start)

    item = {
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
    }
    if confirmed:
        return [item]
    assert tentative is not None
    info_t = _family_tentative(tests, best, cm.games, TIME_OF_DAY_MIN_GAMES_IN_BUCKET)
    tentative.append(_as_tentative(
        item, info_t, use_z=True, title="You may play worse at certain hours",
    ))
    return []


async def _detect_tilt(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
    time_class: str | None = None,
    tentative: list[dict] | None = None,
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
    game_filters += _window(since, until, time_class)

    games = (await session.execute(
        select(
            Game.id, Game.played_at, Game.user_result,
            user_accuracy_sql().label("accuracy"),
        )
        .where(and_(*game_filters))
        .order_by(Game.played_at.asc())
    )).all()
    if len(games) < TILT_MIN_SAMPLES_EACH * 2:
        return []

    # The stored accuracy (None for a game without a scored move of yours).
    accuracy_by_game: dict[uuid.UUID, float] = {
        g.id: float(g.accuracy) for g in games if g.accuracy is not None
    }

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
    if gap < TILT_MIN_ACCURACY_GAP:
        return []
    confirmed = z >= z_crit
    p = p_upper(z)
    if not confirmed and (tentative is None or p >= TENTATIVE_MAX_P):
        return []

    severity = _severity(cohens_d(gap, sd_other, sd_loss))
    volume = _share(len(post_loss), len(games))

    item = {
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
    }
    if confirmed:
        return [item]
    assert tentative is not None
    info = _tentative_evidence(
        p_value=p, p_needed=ALPHA,
        sample=min(len(post_loss), len(post_other)), sample_needed=TILT_MIN_SAMPLES_EACH,
        unit="games per group",
    )
    tentative.append(_as_tentative(
        item, info, use_z=True, title="You may play worse after a loss in the same session",
    ))
    return []


async def _detect_time_losses(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
    time_class: str | None = None,
    tentative: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """You lose clearly more of your games decided on time than your
    opponents do (sign test against 50 %, see the tunables).

    Context in the evidence: how many of those time losses came in a
    position that was not clearly lost at the moment the flag fell (the
    eval after the last move, ``analysis/winning.py::is_clearly_lost``).
    """
    classes = [c for c in CLOCKED_TIME_CLASSES if time_class is None or c == time_class]
    if not classes:
        return []
    base = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        Game.time_class.in_(classes),
    ]
    base += _window(since, until)
    clocked_games = int((await session.execute(
        select(func.count()).select_from(Game).where(and_(*base))
    )).scalar_one())
    rows = (await session.execute(
        select(Game.id, Game.user_result, Game.user_color, Game.ply_count)
        .where(and_(
            *base, Game.termination == TERMINATION_TIMEOUT,
            Game.user_result.in_(("win", "loss")),
        ))
        .order_by(Game.played_at.desc(), Game.id)
    )).all()
    losses = [r for r in rows if r.user_result == "loss"]
    wins = len(rows) - len(losses)
    n = len(rows)
    if n < TIME_LOSS_TENTATIVE_MIN_GAMES:
        return []

    share = len(losses) / n
    lo, hi = wilson_interval(len(losses), n, z_for_one_sided(ALPHA))
    p = p_upper(proportion_score_test(len(losses), n, TIME_LOSS_REFERENCE))
    big_enough = share >= TIME_LOSS_MIN_SHARE
    confirmed = n >= TIME_LOSS_MIN_GAMES and lo > TIME_LOSS_REFERENCE and big_enough
    if not confirmed and (tentative is None or not big_enough or p >= TENTATIVE_MAX_P):
        return []

    # The eval after the last move of each time loss (user's point of view).
    final_evals: dict[uuid.UUID, int] = {}
    if losses:
        last = (await session.execute(
            select(GameMove.game_id, GameMove.eval_after_cp)
            .join(Game, Game.id == GameMove.game_id)
            .where(
                Game.id.in_([r.id for r in losses]),
                GameMove.ply == Game.ply_count,
                GameMove.eval_after_cp.isnot(None),
            )
        )).all()
        colour = {r.id: r.user_color for r in losses}
        final_evals = {
            gid: (cp if colour[gid] == "white" else -cp) for gid, cp in last
        }
    holdable = [r for r in losses if r.id in final_evals and not is_clearly_lost(final_evals[r.id])]

    severity = _severity(cohens_h(share, TIME_LOSS_REFERENCE))
    volume = _share(len(losses), clocked_games)
    item = {
        "id": "time_losses",
        "kind": "time_losses",
        "title": "You lose on time more often than your opponents",
        "summary": (
            f"Of your {n} games decided on time you lost {len(losses)} "
            f"({share * 100:.0f}%, plausible range {lo * 100:.0f}-{hi * 100:.0f}%) "
            f"where an even split would be 50%. {len(holdable)} of those losses "
            f"came in a position that was not lost when the flag fell."
        ),
        "score": _score(severity, volume),
        "severity": round(severity, 3),
        "volume": round(volume, 3),
        "evidence": {
            "time_losses": len(losses),
            "time_wins": wins,
            "decided_on_time": n,
            "loss_share": round(share, 3),
            "loss_share_ci": [round(lo, 3), round(hi, 3)],
            "ci_confidence": _confidence(ALPHA),
            "reference_share": TIME_LOSS_REFERENCE,
            "min_share": TIME_LOSS_MIN_SHARE,
            "clocked_games": clocked_games,
            "holdable_time_losses": len(holdable),
            "holdable_samples": [
                {"game_id": str(r.id), "final_ply": r.ply_count}
                for r in holdable[:TIME_LOSS_SAMPLES]
            ],
        },
        "actions": [
            {
                "kind": "view_endings",
                "label": "Open Game Endings (lost on time)",
                "href": _page_href(player_id, "endings"),
            },
            {
                "kind": "review_games",
                # No count: the list has no "clocked only" filter, so with
                # every tempo selected it also shows daily timeouts.
                "label": "Review your losses on time",
                "href": _games_href(player_id, termination=TERMINATION_TIMEOUT, result="loss"),
            },
            {
                "kind": "habit",
                "label": "Keep a time reserve: move faster in the opening and in simple positions.",
            },
        ],
    }
    if confirmed:
        return [item]
    assert tentative is not None
    info = _tentative_evidence(
        p_value=p, p_needed=ALPHA, sample=n, sample_needed=TIME_LOSS_MIN_GAMES,
        unit="games decided on time",
    )
    tentative.append(_as_tentative(
        item, info, title="You may lose on time more often than your opponents",
    ))
    return []


def _motif_label(motif: str) -> str:
    """The motif in a sentence, in the app's one set of names (``MOTIF_NAMES``)."""
    return motif_in_sentence(motif)


async def _punish_comparison(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None,
    time_class: str | None,
) -> tuple[dict[str, dict[str, int]], list[_Test], float, dict[str, dict[str, Any]]]:
    """Found versus missed per motif in the opportunities your opponents'
    errors gave you (see the tunables). Returns the counts per motif, the
    tests (one per motif with enough opportunities), the BH level and the
    per-motif statistics of the tested motifs."""
    data = await get_punishment(
        session, player_id, since=since, until=until, time_class=time_class, examples=0,
    )
    per_motif = {
        r["motif"]: {k: r[k] for k in ("opportunities", "punished", "partly", "missed")}
        for r in data["by_motif"]
    }
    n_all, found_all = data["opportunities"], data["punished"]
    tests: list[_Test] = []
    stats_by_motif: dict[str, dict[str, Any]] = {}
    for motif, c in per_motif.items():
        n = c["opportunities"]
        rest_n, rest_found = n_all - n, found_all - c["punished"]
        if n < BLINDSPOT_TENTATIVE_MIN_OPPORTUNITIES or rest_n < BLINDSPOT_MIN_OPPORTUNITIES:
            continue
        rest_rate = rest_found / rest_n
        if not 0.0 < rest_rate < 1.0:
            continue
        rate = c["punished"] / n
        z = proportion_score_test(c["punished"], n, rest_rate)
        stats_by_motif[motif] = {"n": n, "found": c["punished"], "rate": rate, "rest_rate": rest_rate}
        tests.append(_Test(
            key=motif, p_value=p_lower(z),
            passes_min_effect=rest_rate - rate >= BLINDSPOT_MIN_GAP,
            in_family=n >= BLINDSPOT_MIN_OPPORTUNITIES,
        ))
    level = _run_family(tests)
    return per_motif, tests, level, stats_by_motif


async def _missed_opportunity_samples(
    session: AsyncSession,
    player_id: uuid.UUID,
    motif: str,
    since: datetime | None,
    until: datetime | None,
    time_class: str | None,
) -> list[dict[str, Any]]:
    data = await get_punishment(
        session, player_id, since=since, until=until, time_class=time_class,
        examples=BLINDSPOT_SAMPLES, motif=motif,
    )
    return [{"game_id": e["game_id"], "move_ply": e["ply"]} for e in data["examples"]]


async def _detect_tactic_blindspot(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
    time_class: str | None = None,
    queries: _PeriodQueries | None = None,
    tentative: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Which tactical motifs your missed tactics contain, and whether you
    find one kind clearly less often than the others.

    Descriptive part: counts *moves*: one missed tactic can carry several
    motifs (a fork that is also a discovered attack), so the denominator is
    the number of moves with at least one motif, and per motif the number
    of moves with it. There is no reference for how often other players miss
    each motif (see the tunables), so on its own this item reports the
    distribution and is ranked on volume only (severity 0, no trend chip).

    Tested part (the found-versus-missed comparison, see the tunables): a
    motif whose punish rate is clearly below your punish rate in the other
    opportunities replaces the descriptive item (confirmed), or becomes a
    second-layer item next to it (tentative). The evidence has the same
    fields either way; the comparison fields are ``None`` when the item is
    descriptive.
    """
    per_motif, tests, level, cmp_stats = await _punish_comparison(
        session, player_id, since, until, time_class,
    )
    confirmed_tests = [t for t in tests if _is_confirmed(t)]
    tentative_tests = [t for t in tests if _is_tentative(t)] if tentative is not None else []
    filters = [
        Game.player_id == player_id,
        Game.analyzed_at.isnot(None),
        GameMove.is_user_move.is_(True),
    ]
    filters += _window(since, until, time_class)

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
    total_moves = int((await session.execute(
        _base(func.count(func.distinct(MoveTactic.game_move_id)))
    )).scalar_one()) if rows else 0
    rows_by_motif = {r.motif: r for r in rows}
    distribution = {
        r.motif: int(r.moves)
        for r in sorted(rows, key=lambda r: (-int(r.moves), r.motif))
    }
    n_opportunities = sum(c["opportunities"] for c in per_motif.values())

    def evidence(
        motif: str, test: _Test | None, samples: list[dict[str, Any]],
    ) -> dict[str, Any]:
        r = rows_by_motif.get(motif)
        moves = int(r.moves) if r is not None else 0
        cmp = cmp_stats.get(motif) if test is not None else None
        # The interval of a family member at the BH level the family ended
        # at (as for every family); otherwise at ALPHA.
        ci_level = level if test is not None and test.in_family and level > 0 else ALPHA
        ci = _ci(cmp["found"], cmp["n"], z_for_one_sided(ci_level)) if cmp else None
        return {
            "motif": motif,
            "moves": moves,
            "games_affected": int(r.games) if r is not None else 0,
            "share_of_missed_tactic_moves": round(moves / total_moves, 3) if total_moves else 0.0,
            "total_missed_tactic_moves": total_moves,
            "avg_cp_loss": round(float(r.avg_cp_loss or 0), 0) if r is not None else 0.0,
            "moves_per_motif": distribution,
            # The found-versus-missed comparison; None when descriptive.
            "tested": cmp is not None,
            "opportunities_per_motif": per_motif,
            "opportunities": cmp["n"] if cmp else None,
            "found": cmp["found"] if cmp else None,
            "found_rate": round(cmp["rate"], 3) if cmp else None,
            "other_found_rate": round(cmp["rest_rate"], 3) if cmp else None,
            "found_rate_ci": ci,
            "ci_confidence": _confidence(ci_level) if cmp else None,
            "tests_in_family": sum(1 for t in tests if t.in_family) if cmp else None,
            "sample_games": samples,
        }

    async def tested_item(t: _Test, confirmed: bool) -> dict[str, Any]:
        motif = t.key
        cmp = cmp_stats[motif]
        label = _motif_label(motif)
        theme = _MOTIF_PUZZLE_THEME.get(motif)
        samples = await _missed_opportunity_samples(
            session, player_id, motif, since, until, time_class,
        )
        ev = evidence(motif, t, samples)
        lo, hi = ev["found_rate_ci"]
        severity = _severity(cohens_h(cmp["rest_rate"], cmp["rate"]))
        volume = _share(cmp["n"], n_opportunities)
        actions: list[dict[str, Any]] = []
        if theme is not None:
            actions.append({
                "kind": "puzzle_theme",
                "label": f"Solve Lichess '{theme}' puzzles",
                "href": _lichess_puzzle_url(theme),
                "external": True,
            })
        actions.append({
            "kind": "view_tactics",
            "label": f"Open Tactical Patterns (punishing errors: {label})",
            "href": _page_href(player_id, "tactics", punish=motif),
        })
        actions.append(_practice_action(player_id, motif=motif))
        item = {
            "id": f"tactic_blindspot:found:{motif}",
            "kind": "tactic_blindspot",
            "title": f"You often miss {label} your opponents allow",
            "summary": (
                f"When an opponent's error left {label} on the board you punished it "
                f"{cmp['found']} of {cmp['n']} times ({cmp['rate'] * 100:.0f}%, plausible "
                f"range {lo * 100:.0f}-{hi * 100:.0f}%) vs {cmp['rest_rate'] * 100:.0f}% "
                f"in your other chances to punish an error."
            ),
            "score": _score(severity, volume),
            "severity": round(severity, 3),
            "volume": round(volume, 3),
            "evidence": ev,
            "actions": actions,
        }
        if confirmed:
            return item
        info = _family_tentative(
            tests, t, cmp["n"], BLINDSPOT_MIN_OPPORTUNITIES, unit="opportunities",
        )
        return _as_tentative(
            item, info, title=f"You may miss {label} your opponents allow more often",
        )

    if confirmed_tests:
        best = max(
            confirmed_tests,
            key=lambda t: cohens_h(cmp_stats[t.key]["rest_rate"], cmp_stats[t.key]["rate"]),
        )
        return [await tested_item(best, confirmed=True)]

    if tentative is not None and tentative_tests:
        best = min(tentative_tests, key=lambda t: t.p_value)
        tentative.append(await tested_item(best, confirmed=False))

    if not rows:
        return []
    top = max(rows, key=lambda r: (int(r.moves), r.motif))
    moves = int(top.moves)
    if moves < BLINDSPOT_MIN_MISSES:
        return []
    analysed = await _queries_for(
        queries, session, player_id, since, until, time_class,
    ).analyzed_game_count()
    share = moves / total_moves if total_moves else 0.0
    others = ", ".join(f"{_motif_label(m)} {c}" for m, c in list(distribution.items())[1:4])

    label = _motif_label(top.motif)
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
        "kind": "review_games",
        "label": f"Review the {int(top.games)} games where you missed {label}",
        "href": _games_href(player_id, motif=top.motif),
    })
    actions.append({
        "kind": "view_tactics",
        "label": f"Open Tactical Patterns ({label}, at the missed move)",
        "href": _page_href(player_id, "tactics", motif=top.motif),
    })
    actions.append(_practice_action(player_id, motif=top.motif))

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
        "evidence": evidence(top.motif, None, []),
        "actions": actions,
    }]


async def _detect_endgame_pattern(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
    time_class: str | None = None,
    tentative: list[dict] | None = None,
    queries: _PeriodQueries | None = None,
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
    filters += _window(since, until, time_class)
    rows = (await session.execute(
        select(EndgameReach.bucket, Game.user_result, EndgameReach.user_cp_at_entry)
        .join(Game, Game.id == EndgameReach.game_id)
        .where(and_(*filters))
    )).all()
    if not rows:
        return []
    n_games, _ = await _queries_for(
        queries, session, player_id, since, until, time_class,
    ).score_baseline()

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
        confirmed = _is_confirmed(t)
        if not (confirmed or (tentative is not None and _is_tentative(t))):
            continue
        name = t.key
        b = buckets[name]
        n = b["reached"]
        rate = b["points"] / n
        lost_the_win = n - b["converted"]
        lo, hi = wilson_interval(b["points"], n, z_crit)
        severity = _severity(cohens_h(base, rate))
        volume = _share(n, n_games)
        item = {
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
                    "kind": "review_games",
                    "label": f"Review your {n} games that reached {name} from a won position",
                    "href": _games_href(player_id, endgame=name),
                },
                {
                    "kind": "view_endgames",
                    "label": f"Open Endgames ({name}, at the moment it was won)",
                    "href": _page_href(player_id, "endgames", bucket=name),
                },
                {
                    "kind": "puzzle_theme",
                    "label": "Solve Lichess endgame puzzles",
                    "href": _lichess_puzzle_url("endgame"),
                    "external": True,
                },
            ],
        }
        if confirmed:
            out.append(item)
        elif tentative is not None:
            info = _family_tentative(tests, t, n, ENDGAME_PATTERN_MIN_REACHED)
            tentative.append(_as_tentative(
                item, info,
                title=(
                    f"{name} endings might be a weak spot: {rate * 100:.0f}% "
                    "scored from a won position"
                ),
            ))

    out.sort(key=lambda r: r["score"], reverse=True)
    return out


async def _detect_phase_vs_peer(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None,
    until: datetime | None = None,
    time_class: str | None = None,
    tentative: list[dict] | None = None,
    queries: _PeriodQueries | None = None,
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
    rows = await _queries_for(
        queries, session, player_id, since, until, time_class,
    ).phase_cpl_rows()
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
        confirmed = _is_confirmed(t)
        if not (confirmed or (tentative is not None and _is_tentative(t))):
            continue
        ph = t.key
        i = info[ph]
        you, opp = i["you"], i["opp"]
        severity = _severity(cohens_d(i["diff"], you.sd, opp.sd))
        volume = _share(you.n, total_user_moves)
        theme = _PHASE_THEME.get(ph, "middlegame")

        item = {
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
                _practice_action(player_id, phase=ph),
                {
                    "kind": "puzzle_theme",
                    "label": f"Solve Lichess '{theme}' puzzles",
                    "href": _lichess_puzzle_url(theme),
                    "external": True,
                },
            ],
        }
        if confirmed:
            out.append(item)
        elif tentative is not None:
            info_t = _family_tentative(tests, t, you.games, MIN_GAMES_FOR_CPL_TEST)
            tentative.append(_as_tentative(
                item, info_t, use_z=True, title=f"Opponents might outplay you in the {ph}",
            ))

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
    time_class: str | None = None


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
    baseline = await _player_baseline(
        session, player_id, prior_since, until=current.since, time_class=current.time_class,
    )
    needed = max(TREND_MIN_PRIOR_GAMES, TREND_MIN_PRIOR_SHARE * current.baseline["games"])
    if baseline["games"] < needed:
        return None
    return _Period(
        since=prior_since, until=current.since, baseline=baseline,
        time_class=current.time_class,
    )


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

def _tentative_rank(item: dict) -> tuple[float, float]:
    """Closest to the first layer's bar first (highest z, which is on one
    scale for one- and two-sided tests alike), then priority."""
    return (-item["evidence"]["tentative"]["z"], -item["score"])


async def get_recommendations(
    session: AsyncSession,
    player_id: uuid.UUID,
    since: datetime | None = None,
    time_class: str | None = None,
) -> dict:
    """Return a ranked list of weaknesses + training actions.

    ``recommendations`` is the confirmed first layer; ``tentative`` the
    second layer of possible patterns (see the policy at the top). With a
    ``time_class`` every detector, the baseline and the prior period only
    see games of that tempo.
    """
    baseline = await _player_baseline(session, player_id, since, time_class=time_class)

    if baseline["games"] == 0:
        return {
            "baseline": baseline,
            "recommendations": [],
            "tentative": [],
            "time_class": time_class,
            "message": "No analyzed games in this range yet — finish an import first.",
        }

    current = _Period(since=since, until=None, baseline=baseline, time_class=time_class)
    # Trend chips only for non-"all" ranges with enough prior data.
    prior = await _prior_period(session, player_id, current)

    # Second-layer items are collected for the current period only: the
    # prior-period run exists for trend chips, which tentative items never
    # get.
    tentative: list[dict] = []

    def sink(p: _Period) -> list[dict] | None:
        return tentative if p is current else None

    # Skip-set per period so anti_repertoire doesn't duplicate any opening
    # already promoted to a full leak in that same period.
    leak_keys: dict[_Period, set[str]] = {}

    # Queries several detectors share run once per period (this request only).
    shared: dict[_Period, _PeriodQueries] = {}

    def q(p: _Period) -> _PeriodQueries:
        if p not in shared:
            shared[p] = _PeriodQueries(session, player_id, p.since, p.until, p.time_class)
        return shared[p]

    async def opening_leaks_run(p: _Period) -> list[dict]:
        recs = await _detect_opening_leaks(
            session, player_id, p.baseline, p.baseline["games"],
            since=p.since, until=p.until, time_class=p.time_class, tentative=sink(p),
            queries=q(p),
        )
        leak_keys[p] = {_leak_key(r) for r in recs}
        return recs

    runs: list[DetectorRun] = [
        opening_leaks_run,
        lambda p: _detect_phase_weakness(
            session, player_id, p.baseline, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p), queries=q(p),
        ),
        lambda p: _detect_phase_vs_peer(
            session, player_id, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p), queries=q(p),
        ),
        lambda p: _detect_time_pressure(
            session, player_id, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p), queries=q(p),
        ),
        lambda p: _detect_rating_walls(
            session, player_id, p.baseline, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p),
        ),
        lambda p: _detect_color_asymmetry(
            session, player_id, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p),
        ),
        lambda p: _detect_missed_wins(
            session, player_id, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p),
        ),
        lambda p: _detect_endgame_pattern(
            session, player_id, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p), queries=q(p),
        ),
        lambda p: _detect_tactic_blindspot(
            session, player_id, since=p.since, until=p.until, time_class=p.time_class,
            queries=q(p), tentative=sink(p),
        ),
        lambda p: _detect_blunder_pattern(
            session, player_id, p.baseline, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p),
        ),
        lambda p: _detect_time_of_day(
            session, player_id, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p),
        ),
        lambda p: _detect_tilt(
            session, player_id, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p),
        ),
        lambda p: _detect_time_losses(
            session, player_id, since=p.since, until=p.until,
            time_class=p.time_class, tentative=sink(p),
        ),
        # Must come after opening_leaks_run (uses its skip-set).
        lambda p: _detect_anti_repertoire(
            session, player_id, p.baseline, since=p.since, until=p.until,
            skip_keys=leak_keys.get(p, set()),
            time_class=p.time_class, tentative=sink(p), queries=q(p),
        ),
    ]

    parts: list[dict] = []
    for run in runs:
        parts += await _run_with_trend(run, current, prior)
    for r in parts:
        r["layer"] = "confirmed"

    parts.sort(key=lambda r: r["score"], reverse=True)
    # Top-N — the user has a finite attention budget.
    top = parts[:TOP_N]

    # Defensive: a pattern is never in both layers (the detectors already
    # make sure of that).
    confirmed_ids = {r["id"] for r in parts}
    tentative = [r for r in tentative if r["id"] not in confirmed_ids]
    tentative.sort(key=_tentative_rank)
    tentative_top = tentative[:TENTATIVE_TOP_N]

    return {
        "baseline": baseline,
        "recommendations": top,
        "tentative": tentative_top,
        "time_class": time_class,
        "totals": {
            "candidates": len(parts),
            "returned": len(top),
            "tentative_candidates": len(tentative),
            "tentative_returned": len(tentative_top),
        },
    }
