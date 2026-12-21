"""Small, pure-Python statistics for experiment metrics (no numpy).

Every bootstrap here is a seeded percentile bootstrap: it draws ``resamples`` resamples with
``random.Random(seed)``, computes the statistic on each, and returns the ``(1 - confidence) / 2``
and ``(1 + confidence) / 2`` quantiles of those values, interpolated linearly between order
statistics (the same rule as numpy's default ``"linear"`` method). A fresh generator is created per
call, so each interval depends only on its own data and the seed, never on what was computed
before it.

A statistic may return None for a resample on which it is undefined (for example a ratio whose
denominator resamples to 0). Such resamples are dropped; if every resample is dropped the interval
is None. Intervals are None for fewer than two observations.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from typing import TypeVar

T = TypeVar("T")

Interval = tuple[float, float]


def mean(values: Sequence[float]) -> float:
    if not values:
        raise ValueError("mean of no values")
    return math.fsum(values) / len(values)


def sample_sd(values: Sequence[float]) -> float | None:
    """Sample standard deviation (n - 1 denominator). None for fewer than two values."""
    n = len(values)
    if n < 2:
        return None
    m = mean(values)
    return math.sqrt(math.fsum((v - m) ** 2 for v in values) / (n - 1))


def quantile(sorted_values: Sequence[float], q: float) -> float:
    """Linear interpolation between order statistics at position ``(n - 1) * q``."""
    if not sorted_values:
        raise ValueError("quantile of no values")
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"quantile {q} outside [0, 1]")
    pos = (len(sorted_values) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac


def percentile_interval(stats: Sequence[float], confidence: float) -> Interval:
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence {confidence} outside (0, 1)")
    ordered = sorted(stats)
    alpha = (1.0 - confidence) / 2.0
    return quantile(ordered, alpha), quantile(ordered, 1.0 - alpha)


def _resample(rng: random.Random, items: Sequence[T]) -> list[T]:
    n = len(items)
    return [items[rng.randrange(n)] for _ in range(n)]


def _check(resamples: int) -> None:
    if resamples < 1:
        raise ValueError("resamples must be at least 1")


def bootstrap_ci(
    samples: Sequence[T],
    statistic: Callable[[Sequence[T]], float | None],
    *,
    resamples: int,
    seed: int,
    confidence: float,
) -> Interval | None:
    """Percentile CI of ``statistic`` by resampling ``samples`` (the units) with replacement."""
    _check(resamples)
    if len(samples) < 2:
        return None
    rng = random.Random(seed)
    stats = [s for _ in range(resamples) if (s := statistic(_resample(rng, samples))) is not None]
    return percentile_interval(stats, confidence) if stats else None


def mean_ci(
    values: Sequence[float], *, resamples: int, seed: int, confidence: float
) -> Interval | None:
    return bootstrap_ci(values, mean, resamples=resamples, seed=seed, confidence=confidence)


def paired_difference_ci(
    a: Sequence[float],
    b: Sequence[float],
    *,
    resamples: int,
    seed: int,
    confidence: float,
) -> Interval | None:
    """CI of mean(b - a) over pairs ``(a[i], b[i])``, resampling pairs."""
    if len(a) != len(b):
        raise ValueError("paired samples differ in length")
    diffs = [y - x for x, y in zip(a, b, strict=True)]
    return mean_ci(diffs, resamples=resamples, seed=seed, confidence=confidence)


def unpaired_difference_ci(
    a: Sequence[float],
    b: Sequence[float],
    *,
    resamples: int,
    seed: int,
    confidence: float,
) -> Interval | None:
    """CI of mean(b) - mean(a), resampling each sample independently. None if either has n < 2."""
    _check(resamples)
    if len(a) < 2 or len(b) < 2:
        return None
    rng = random.Random(seed)
    stats = [mean(_resample(rng, b)) - mean(_resample(rng, a)) for _ in range(resamples)]
    return percentile_interval(stats, confidence)


def ratio_of_means_ci(
    numerator: Sequence[float],
    denominator: Sequence[float],
    *,
    resamples: int,
    seed: int,
    confidence: float,
) -> Interval | None:
    """CI of mean(numerator) / mean(denominator), resampling each sample independently.

    Resamples whose denominator mean is 0 are dropped. None if either sample has n < 2."""
    _check(resamples)
    if len(numerator) < 2 or len(denominator) < 2:
        return None
    rng = random.Random(seed)
    stats: list[float] = []
    for _ in range(resamples):
        num = mean(_resample(rng, numerator))
        den = mean(_resample(rng, denominator))
        if den != 0:
            stats.append(num / den)
    return percentile_interval(stats, confidence) if stats else None


def cohen_kappa(a: Sequence[bool], b: Sequence[bool]) -> float | None:
    """Cohen's kappa for two raters' yes/no judgements of the same units.

    None when there are no units or chance agreement is 1 (both raters gave every unit the same
    single label), where kappa is undefined."""
    if len(a) != len(b):
        raise ValueError("raters judged different numbers of units")
    n = len(a)
    if n == 0:
        return None
    observed = sum(x == y for x, y in zip(a, b, strict=True)) / n
    pa, pb = sum(a) / n, sum(b) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    if expected == 1:
        return None
    return (observed - expected) / (1 - expected)
