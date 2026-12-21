"""Hand-computed checks for the bootstrap and agreement helpers."""

from __future__ import annotations

import math
from typing import Any

import pytest

from weave_eval import stats

SETTINGS: dict[str, Any] = {"resamples": 2000, "seed": 7, "confidence": 0.95}


def test_mean_and_sample_sd() -> None:
    assert stats.mean([1.0, 2.0, 3.0, 4.0]) == 2.5
    # Sum of squared deviations from 5 is 32; 32 / (8 - 1).
    assert stats.sample_sd([2, 4, 4, 4, 5, 5, 7, 9]) == pytest.approx(math.sqrt(32 / 7))
    assert stats.sample_sd([3.0]) is None
    assert stats.sample_sd([]) is None
    with pytest.raises(ValueError):
        stats.mean([])


def test_quantile_interpolates_linearly() -> None:
    values = [1.0, 2.0, 3.0, 4.0]
    assert stats.quantile(values, 0.0) == 1.0
    assert stats.quantile(values, 1.0) == 4.0
    assert stats.quantile(values, 0.25) == pytest.approx(1.75)  # position 0.75
    assert stats.quantile(values, 0.5) == pytest.approx(2.5)
    assert stats.quantile([5.0], 0.3) == 5.0


def test_percentile_interval() -> None:
    # confidence 0.5: quantiles 0.25 and 0.75 at positions 1 and 3 of five values.
    assert stats.percentile_interval([5, 1, 4, 2, 3], 0.5) == (2.0, 4.0)
    with pytest.raises(ValueError):
        stats.percentile_interval([1.0], 1.0)


def test_bootstrap_needs_two_observations() -> None:
    assert stats.mean_ci([], **SETTINGS) is None
    assert stats.mean_ci([1.0], **SETTINGS) is None


def test_bootstrap_of_constant_is_that_constant() -> None:
    assert stats.mean_ci([3.0, 3.0, 3.0], **SETTINGS) == (3.0, 3.0)


def test_bootstrap_two_point_sample() -> None:
    # Resample means of [0, 1] are 0, 0.5, 1 with probabilities 1/4, 1/2, 1/4, so the 40th and
    # 60th percentiles are both 0.5.
    lo_hi = stats.mean_ci([0.0, 1.0], resamples=4000, seed=1, confidence=0.2)
    assert lo_hi == (0.5, 0.5)
    assert stats.mean_ci([0.0, 1.0], resamples=4000, seed=1, confidence=0.95) == (0.0, 1.0)


def test_bootstrap_is_deterministic_for_a_seed() -> None:
    values = [0.1, 0.7, 0.3, 0.9, 0.4]
    first = stats.mean_ci(values, **SETTINGS)
    assert first == stats.mean_ci(values, **SETTINGS)
    assert first != stats.mean_ci(values, resamples=2000, seed=8, confidence=0.95)
    assert first is not None and first[0] <= stats.mean(values) <= first[1]


def test_bootstrap_drops_undefined_resamples() -> None:
    def odd(sample: object) -> float | None:
        return None

    assert stats.bootstrap_ci([1, 2, 3], odd, **SETTINGS) is None


def test_paired_difference() -> None:
    assert stats.paired_difference_ci([1.0, 2.0, 3.0], [2.0, 3.0, 4.0], **SETTINGS) == (1.0, 1.0)
    with pytest.raises(ValueError):
        stats.paired_difference_ci([1.0], [1.0, 2.0], **SETTINGS)


def test_unpaired_difference() -> None:
    assert stats.unpaired_difference_ci([1.0, 1.0], [3.0, 3.0], **SETTINGS) == (2.0, 2.0)
    assert stats.unpaired_difference_ci([1.0], [3.0, 3.0], **SETTINGS) is None


def test_ratio_of_means() -> None:
    assert stats.ratio_of_means_ci([2.0, 2.0], [1.0, 1.0], **SETTINGS) == (2.0, 2.0)
    assert stats.ratio_of_means_ci([2.0, 2.0], [0.0, 0.0], **SETTINGS) is None
    # Denominator resamples [0, 0] are dropped; the rest have mean 1 or 2, so ratios 1 or 0.5.
    ci = stats.ratio_of_means_ci([1.0, 1.0], [0.0, 2.0], **SETTINGS)
    assert ci is not None and 0.5 <= ci[0] <= ci[1] <= 1.0


def test_cohen_kappa_hand_computed() -> None:
    # po = 3/4; pa = 1/2, pb = 1/4; pe = 1/8 + 3/8 = 1/2; kappa = (3/4 - 1/2) / (1/2) = 1/2.
    a = [True, True, False, False]
    b = [True, False, False, False]
    assert stats.cohen_kappa(a, b) == pytest.approx(0.5)
    assert stats.cohen_kappa(a, a) == 1.0
    # Total disagreement on a balanced split: po = 0, pe = 1/2, kappa = -1.
    assert stats.cohen_kappa([True, False], [False, True]) == pytest.approx(-1.0)


def test_cohen_kappa_undefined() -> None:
    assert stats.cohen_kappa([], []) is None
    assert stats.cohen_kappa([False, False], [False, False]) is None
    with pytest.raises(ValueError):
        stats.cohen_kappa([True], [True, False])


# -- proportions: checked against published values ----------------------------------------------


def test_wilson_matches_newcombe_1998() -> None:
    # Newcombe (1998), Statistics in Medicine 17:857, example 81/263: 0.2553 to 0.3662.
    low, high = stats.wilson_interval(81, 263, 0.95) or (0.0, 0.0)
    assert (round(low, 4), round(high, 4)) == (0.2553, 0.3662)


@pytest.mark.parametrize(("k", "n"), [(0, 3), (3, 3), (2, 3), (0, 1), (1, 1)])
def test_wilson_stays_in_range_with_nonzero_width(k: int, n: int) -> None:
    ci = stats.wilson_interval(k, n, 0.95)
    assert ci is not None
    low, high = ci
    assert 0.0 <= low <= k / n <= high <= 1.0 and low < high
    assert (low == 0.0) == (k == 0) and (high == 1.0) == (k == n)


def test_wilson_is_none_without_runs_and_refuses_bad_counts() -> None:
    assert stats.wilson_interval(0, 0, 0.95) is None
    with pytest.raises(ValueError):
        stats.wilson_interval(4, 3, 0.95)


def test_newcombe_unpaired_matches_newcombe_1998() -> None:
    # Newcombe (1998), Statistics in Medicine 17:873, 56/70 vs 48/80, method 10: 0.0524 to 0.3339
    # for p1 - p2. This function returns p_b - p_a, so with a = 56/70 the signs flip.
    ci = stats.newcombe_unpaired(56, 70, 48, 80, 0.95)
    assert ci is not None
    assert (round(ci[0], 4), round(ci[1], 4)) == (-0.3339, -0.0524)


def test_newcombe_paired_matches_a_published_example() -> None:
    # PHUSE CAMIS, "Confidence intervals for paired proportions" (SAS), MOVER-W / Newcombe
    # square-and-add: both yes 20, active only 15, placebo only 6, neither 5 -> 0.002602, 0.369943.
    a: list[bool] = []  # placebo
    b: list[bool] = []  # active
    for active, placebo, count in ((1, 1, 20), (1, 0, 15), (0, 1, 6), (0, 0, 5)):
        b += [bool(active)] * count
        a += [bool(placebo)] * count
    ci = stats.newcombe_paired(a, b, 0.95)
    assert ci is not None
    assert (round(ci[0], 6), round(ci[1], 6)) == (0.002602, 0.369943)


@pytest.mark.parametrize(
    ("a", "b"),
    [([True] * 3, [True] * 3), ([False] * 3, [False] * 3), ([False] * 3, [True] * 3)],
)
def test_newcombe_paired_has_width_at_the_extremes(a: list[bool], b: list[bool]) -> None:
    ci = stats.newcombe_paired(a, b, 0.95)
    assert ci is not None
    d = (sum(b) - sum(a)) / len(a)
    assert -1.0 <= ci[0] <= d <= ci[1] <= 1.0 and ci[0] < ci[1]
