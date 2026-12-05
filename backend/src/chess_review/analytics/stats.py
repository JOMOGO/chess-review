"""Small, dependency-free statistics used by the recommendation detectors.

Everything here is a pure function of plain numbers (standard library only),
so it can be tested in isolation.

Conventions
-----------
* One-sided tests: the detectors only ever ask "is this group *worse*?", so
  a level ``alpha`` means a one-sided false-alarm rate of ``alpha`` per test.
* Scores: win = 1, draw = 1/2, loss = 0. Proportion helpers accept a
  fractional number of "successes" so they work on scores. They use the
  binomial variance ``p(1 - p) / n``, which is the largest variance a
  0..1-valued outcome with mean ``p`` can have; with draws the true variance
  is smaller, so the intervals are slightly too wide (conservative).
* Move-level averages (CPL): the moves of one game are not independent (one
  bad position produces several bad moves), so the standard error of a
  move-weighted mean is computed with games as clusters
  (:class:`ClusteredMean`), not with moves as independent observations.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from statistics import NormalDist

_STD_NORMAL = NormalDist()


# --- normal distribution -----------------------------------------------------

def z_for_one_sided(alpha: float) -> float:
    """Critical z for a one-sided test at level ``alpha`` (0.05 -> 1.645)."""
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")
    return _STD_NORMAL.inv_cdf(1.0 - alpha)


def p_lower(z: float) -> float:
    """One-sided p-value for "the true value is *below* the reference" given
    a z statistic (observed - reference) / se."""
    return _STD_NORMAL.cdf(z)


def p_upper(z: float) -> float:
    """One-sided p-value for "the true value is *above* the reference"."""
    return 1.0 - _STD_NORMAL.cdf(z)


def p_two_sided(z: float) -> float:
    return 2.0 * (1.0 - _STD_NORMAL.cdf(abs(z)))


# --- proportions / scores ----------------------------------------------------

def _wilson_bounds(p: float, n: int, z: float) -> tuple[float, float]:
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return (centre - half, centre + half)


def wilson_interval(
    successes: float, n: int, z: float, *, continuity: bool = True,
) -> tuple[float, float]:
    """Wilson score interval for a proportion, ``z`` standard errors wide on
    each side. ``successes`` may be fractional (a score with draws as 1/2).

    The Wilson interval is the inversion of the score test: a reference value
    ``p0`` lies outside the interval exactly when
    :func:`proportion_score_test` (with the same ``continuity``) rejects
    ``p0`` at the matching level. That is what lets a detector say "the
    upper bound is below your baseline" and "the test is significant"
    interchangeably.

    ``continuity`` (default) applies Yates' continuity correction (Newcombe's
    method 4): each bound is the plain Wilson bound computed at ``p_hat -/+
    1 / (2n)``. Without it the interval is too narrow for a handful of games
    (0 out of 4 against a 40 % baseline would pass at 5 %, while the exact
    binomial chance of that is 13 %); with it the bounds stay close to the
    exact (Clopper-Pearson) ones.
    """
    if n <= 0:
        return (0.0, 1.0)
    p = min(max(successes / n, 0.0), 1.0)
    if not continuity:
        lo, hi = _wilson_bounds(p, n, z)
        return (max(0.0, lo), min(1.0, hi))
    cc = 1.0 / (2 * n)
    lo = 0.0 if p - cc <= 0 else _wilson_bounds(p - cc, n, z)[0]
    hi = 1.0 if p + cc >= 1 else _wilson_bounds(p + cc, n, z)[1]
    return (max(0.0, lo), min(1.0, hi))


def proportion_score_test(
    successes: float, n: int, p0: float, *, continuity: bool = True,
) -> float:
    """z statistic of the score test of "true proportion == ``p0``":
    ``(p_hat - p0) / sqrt(p0 (1 - p0) / n)``. Negative = below ``p0``.

    ``continuity`` (default) moves ``p_hat`` ``1 / (2n)`` towards ``p0``
    first (Yates), matching :func:`wilson_interval`."""
    if n <= 0 or not 0.0 < p0 < 1.0:
        return 0.0
    diff = successes / n - p0
    if continuity:
        cc = 1.0 / (2 * n)
        diff = math.copysign(max(abs(diff) - cc, 0.0), diff)
    return diff / math.sqrt(p0 * (1 - p0) / n)


def two_proportion_z(x1: float, n1: int, x2: float, n2: int) -> tuple[float, float]:
    """Difference ``p1 - p2`` of two independent proportions and its z
    statistic, using the pooled standard error (the usual test of equality).
    Returns ``(diff, z)``; z is 0 when it is undefined."""
    if n1 <= 0 or n2 <= 0:
        return (0.0, 0.0)
    p1, p2 = x1 / n1, x2 / n2
    pooled = (x1 + x2) / (n1 + n2)
    var = pooled * (1 - pooled) * (1 / n1 + 1 / n2)
    diff = p1 - p2
    return (diff, diff / math.sqrt(var) if var > 0 else 0.0)


def cohens_h(p1: float, p2: float) -> float:
    """Standardised difference between two proportions, ``h = 2 asin(sqrt p1)
    - 2 asin(sqrt p2)`` (Cohen: 0.2 small, 0.5 medium, 0.8 large)."""
    def phi(p: float) -> float:
        return 2 * math.asin(math.sqrt(min(max(p, 0.0), 1.0)))

    return phi(p1) - phi(p2)


# --- Elo -------------------------------------------------------------------------

def elo_expected(rating_diff: float) -> float:
    """Expected score for a player rated ``rating_diff`` points above the
    opponent (Elo's logistic curve: +0 -> 0.5, -200 -> ~0.24)."""
    return 1.0 / (1.0 + math.pow(10.0, -rating_diff / 400.0))


# --- means -----------------------------------------------------------------------

def welch_z(
    mean1: float, se1: float, mean2: float, se2: float,
) -> tuple[float, float, float]:
    """Difference of two independent means ``mean1 - mean2`` with the Welch
    (unpooled) standard error ``sqrt(se1^2 + se2^2)``.

    Takes standard errors rather than variances and sample sizes so callers
    can pass either plain (``sd / sqrt(n)``) or game-clustered errors.
    Returns ``(diff, se, z)``; z is 0 when the error is 0.
    """
    diff = mean1 - mean2
    se = math.sqrt(se1 * se1 + se2 * se2)
    return (diff, se, diff / se if se > 0 else 0.0)


def mean_sd_se(values: Sequence[float]) -> tuple[float, float, float]:
    """Mean, sample standard deviation and standard error of the mean."""
    n = len(values)
    if n == 0:
        return (0.0, 0.0, 0.0)
    mean = sum(values) / n
    if n < 2:
        return (mean, 0.0, 0.0)
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    sd = math.sqrt(var)
    return (mean, sd, sd / math.sqrt(n))


def cohens_d(diff: float, sd1: float, sd2: float) -> float:
    """Standardised mean difference: ``diff`` over the root-mean-square of the
    two (per-observation) standard deviations."""
    sd = math.sqrt((sd1 * sd1 + sd2 * sd2) / 2)
    return diff / sd if sd > 0 else 0.0


@dataclass
class ClusteredMean:
    """Move-weighted mean of a per-move quantity, with a standard error that
    treats each game as one cluster.

    Feed it per-game aggregates ``(n, sum, sum of squares)``. The mean is the
    usual ``sum / n`` over all moves; the standard error is the
    cluster-robust (sandwich) error of that ratio,
    ``sqrt(G / (G - 1) * sum_g (S_g - mean * n_g)^2) / N``. With few games
    this error is itself unreliable, so callers require a minimum number of
    games before testing.
    """

    clusters: list[tuple[int, float]] = field(default_factory=list)
    n: int = 0
    total: float = 0.0
    total_sq: float = 0.0

    def add(self, n: int, total: float, total_sq: float) -> None:
        if n <= 0:
            return
        self.clusters.append((n, total))
        self.n += n
        self.total += total
        self.total_sq += total_sq

    def merge(self, other: ClusteredMean) -> None:
        self.clusters.extend(other.clusters)
        self.n += other.n
        self.total += other.total
        self.total_sq += other.total_sq

    @property
    def games(self) -> int:
        return len(self.clusters)

    @property
    def mean(self) -> float:
        return self.total / self.n if self.n else 0.0

    @property
    def sd(self) -> float:
        """Per-move standard deviation (for effect sizes)."""
        if self.n < 2:
            return 0.0
        var = (self.total_sq - self.n * self.mean ** 2) / (self.n - 1)
        return math.sqrt(max(var, 0.0))

    @property
    def se(self) -> float:
        g = len(self.clusters)
        if g < 2 or self.n == 0:
            return 0.0
        m = self.mean
        resid = sum((s - m * n) ** 2 for n, s in self.clusters)
        return math.sqrt(g / (g - 1) * resid) / self.n


# --- multiple testing ----------------------------------------------------------

def benjamini_hochberg(p_values: Sequence[float], q: float) -> tuple[list[bool], float]:
    """Benjamini-Hochberg step-up procedure at false-discovery rate ``q``.

    Returns ``(rejected, level)``: which hypotheses are rejected, and the
    single per-test level ``q * R / m`` that every rejected p-value is at or
    below (0.0 when nothing is rejected). Reporting each flagged item's
    interval at that level keeps the evidence consistent with the decision.

    With one hypothesis this is an ordinary test at level ``q``.
    """
    m = len(p_values)
    if m == 0:
        return ([], 0.0)
    order = sorted(range(m), key=lambda i: p_values[i])
    r = 0
    for rank, i in enumerate(order, start=1):
        if p_values[i] <= q * rank / m:
            r = rank
    rejected = [False] * m
    for i in order[:r]:
        rejected[i] = True
    return (rejected, q * r / m)
