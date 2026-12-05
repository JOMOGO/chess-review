"""Pure statistics helpers used by the recommendation detectors."""

import math

import pytest

from chess_review.analytics.stats import (
    ClusteredMean,
    benjamini_hochberg,
    cohens_d,
    cohens_h,
    elo_expected,
    mean_sd_se,
    p_lower,
    p_two_sided,
    proportion_score_test,
    two_proportion_z,
    welch_z,
    wilson_interval,
    z_for_one_sided,
)


def test_z_for_one_sided() -> None:
    assert z_for_one_sided(0.05) == pytest.approx(1.6449, abs=1e-4)
    assert z_for_one_sided(0.025) == pytest.approx(1.9600, abs=1e-4)
    with pytest.raises(ValueError):
        z_for_one_sided(0.0)


def test_wilson_interval_known_values() -> None:
    # Textbook values at z = 1.96, plain Wilson.
    lo, hi = wilson_interval(0, 10, 1.96, continuity=False)
    assert lo == 0.0
    assert hi == pytest.approx(0.2775, abs=1e-4)
    lo, hi = wilson_interval(5, 10, 1.96, continuity=False)
    assert (lo, hi) == (pytest.approx(0.2366, abs=1e-4), pytest.approx(0.7634, abs=1e-4))
    assert wilson_interval(3, 0, 1.96) == (0.0, 1.0)


def test_continuity_corrected_wilson_is_close_to_exact_for_small_samples() -> None:
    # Newcombe (1998), worked examples for method 4 (score with continuity
    # correction), 95 % two-sided.
    for (x, n), (lo_ref, hi_ref) in {
        (81, 263): (0.2535, 0.3682),
        (15, 148): (0.0598, 0.1644),
        (0, 20): (0.0, 0.2005),
        (1, 29): (0.0018, 0.1963),
    }.items():
        lo, hi = wilson_interval(x, n, 1.96)
        assert (lo, hi) == (pytest.approx(lo_ref, abs=1e-4), pytest.approx(hi_ref, abs=1e-4))
    # 0 out of 4, one-sided 95 %: exact (Clopper-Pearson) upper bound is
    # 1 - 0.05 ** (1/4) = 0.527; plain Wilson says 0.404.
    assert wilson_interval(0, 4, 1.645, continuity=False)[1] == pytest.approx(0.4035, abs=1e-3)
    assert wilson_interval(0, 4, 1.645)[1] == pytest.approx(0.535, abs=2e-3)
    assert wilson_interval(0, 4, 1.645)[1] > 1 - 0.05 ** 0.25


def test_wilson_accepts_fractional_successes_for_scores() -> None:
    # 2 wins + 2 draws out of 6 = 3 points.
    lo, hi = wilson_interval(3.0, 6, 1.645)
    assert lo < 0.5 < hi


@pytest.mark.parametrize("points,n,p0", [
    (0, 5, 0.5), (1, 8, 0.45), (3, 20, 0.5), (7, 30, 0.52), (12.5, 40, 0.4),
])
def test_wilson_upper_bound_agrees_with_score_test(points: float, n: int, p0: float) -> None:
    """The interval is the inversion of the score test: "upper bound below
    p0" and "one-sided p-value below alpha" are the same statement, with and
    without continuity correction."""
    for continuity in (True, False):
        for alpha in (0.05, 0.01, 0.0025):
            z = z_for_one_sided(alpha)
            _, hi = wilson_interval(points, n, z, continuity=continuity)
            stat = proportion_score_test(points, n, p0, continuity=continuity)
            assert (hi < p0) == (p_lower(stat) < alpha)


def test_elo_expected() -> None:
    assert elo_expected(0) == 0.5
    assert elo_expected(-200) == pytest.approx(0.2403, abs=1e-4)
    assert elo_expected(200) + elo_expected(-200) == pytest.approx(1.0)
    assert elo_expected(400) == pytest.approx(10 / 11)


def test_two_proportion_z() -> None:
    diff, z = two_proportion_z(30, 100, 50, 100)
    assert diff == pytest.approx(-0.2)
    # pooled p = 0.4, se = sqrt(0.24 * 0.02)
    assert z == pytest.approx(-0.2 / math.sqrt(0.24 * 0.02))
    assert two_proportion_z(0, 0, 1, 2) == (0.0, 0.0)
    assert p_two_sided(1.96) == pytest.approx(0.05, abs=1e-3)


def test_welch_z_and_mean_sd_se() -> None:
    mean, sd, se = mean_sd_se([2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0])
    assert mean == 5.0
    assert sd == pytest.approx(math.sqrt(32 / 7))
    assert se == pytest.approx(sd / math.sqrt(8))
    diff, se2, z = welch_z(10.0, 3.0, 4.0, 4.0)
    assert (diff, se2, z) == (6.0, 5.0, pytest.approx(1.2))
    assert welch_z(1.0, 0.0, 1.0, 0.0) == (0.0, 0.0, 0.0)


def test_effect_sizes() -> None:
    assert cohens_h(0.5, 0.2) == pytest.approx(2 * math.asin(math.sqrt(0.5)) - 2 * math.asin(math.sqrt(0.2)))
    assert cohens_h(0.3, 0.3) == 0.0
    assert cohens_d(10.0, 20.0, 20.0) == 0.5
    assert cohens_d(1.0, 0.0, 0.0) == 0.0


def test_clustered_mean_equal_clusters_matches_se_of_cluster_means() -> None:
    """With equally sized games the clustered error is the ordinary standard
    error of the per-game means."""
    games = [[10, 20, 30], [50, 60, 70], [0, 0, 30], [100, 80, 90]]
    cm = ClusteredMean()
    for g in games:
        cm.add(len(g), sum(g), sum(x * x for x in g))
    flat = [x for g in games for x in g]
    assert cm.n == 12 and cm.games == 4
    assert cm.mean == pytest.approx(sum(flat) / 12)
    _, flat_sd, _ = mean_sd_se(flat)
    assert cm.sd == pytest.approx(flat_sd)
    _, _, se_of_game_means = mean_sd_se([sum(g) / 3 for g in games])
    assert cm.se == pytest.approx(se_of_game_means)


def test_clustered_se_is_larger_than_naive_when_games_differ() -> None:
    """Moves of one game move together; the clustered error must not
    pretend each move is independent."""
    cm = ClusteredMean()
    flat: list[float] = []
    for level in (10, 10, 200, 200, 10, 200):
        moves = [level] * 10
        cm.add(10, sum(moves), sum(x * x for x in moves))
        flat += moves
    _, _, naive_se = mean_sd_se(flat)
    assert cm.se > 2 * naive_se


def test_clustered_merge() -> None:
    a, b = ClusteredMean(), ClusteredMean()
    a.add(2, 10, 50)
    b.add(3, 30, 300)
    b.add(0, 0, 0)  # ignored
    a.merge(b)
    assert (a.n, a.games, a.mean) == (5, 2, 8.0)


def test_benjamini_hochberg() -> None:
    rejected, level = benjamini_hochberg([0.01, 0.04, 0.03, 0.2], 0.05)
    assert rejected == [True, False, False, False]
    assert level == pytest.approx(0.0125)
    # Step-up: ranks 3 and 4 miss their thresholds (0.03, 0.04) but rank 5
    # meets its own (0.05), so all five are rejected.
    rejected, level = benjamini_hochberg([0.001, 0.008, 0.039, 0.041, 0.042], 0.05)
    assert rejected == [True] * 5
    assert level == pytest.approx(0.05)
    assert benjamini_hochberg([], 0.05) == ([], 0.0)
    assert benjamini_hochberg([0.2], 0.05) == ([False], 0.0)
    assert benjamini_hochberg([0.04], 0.05) == ([True], 0.05)
