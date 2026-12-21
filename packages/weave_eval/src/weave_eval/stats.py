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

Proportions are not bootstrapped: a sample of all successes resamples only to all successes, so
the percentile interval of 3 of 3 is [1, 1]. Rates use the Wilson score interval, and differences
of rates use Newcombe's score intervals built from it (unpaired, or paired by seed). All three
stay inside [0, 1] or [-1, 1] and have nonzero width at 0 of n and n of n.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from statistics import NormalDist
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


# -- proportions --------------------------------------------------------------------------------


def _z(confidence: float) -> float:
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1")
    return NormalDist().inv_cdf((1 + confidence) / 2)


def wilson_interval(successes: int, n: int, confidence: float) -> Interval | None:
    """Wilson score interval for ``successes`` of ``n``. None when ``n`` is 0."""
    if n < 0 or not 0 <= successes <= n:
        raise ValueError("need 0 <= successes <= n")
    if n == 0:
        return None
    z = _z(confidence)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    # Exact at the ends: rounding must not put 0 of n above 0 or n of n below 1.
    low = 0.0 if successes == 0 else max(0.0, centre - half)
    high = 1.0 if successes == n else min(1.0, centre + half)
    return (low, high)


def newcombe_unpaired(
    successes_a: int, n_a: int, successes_b: int, n_b: int, confidence: float
) -> Interval | None:
    """Newcombe's hybrid score interval (his method 10, 1998) for p_b - p_a, from independent
    samples. None when either sample is empty."""
    wa = wilson_interval(successes_a, n_a, confidence)
    wb = wilson_interval(successes_b, n_b, confidence)
    if wa is None or wb is None:
        return None
    pa, pb = successes_a / n_a, successes_b / n_b
    d = pb - pa
    low = d - math.sqrt((pb - wb[0]) ** 2 + (wa[1] - pa) ** 2)
    high = d + math.sqrt((wb[1] - pb) ** 2 + (pa - wa[0]) ** 2)
    return (max(-1.0, low), min(1.0, high))


def newcombe_paired(a: Sequence[bool], b: Sequence[bool], confidence: float) -> Interval | None:
    """Newcombe's score interval for p_b - p_a from paired outcomes (his method 10 for paired
    data, 1998), with the continuity-corrected correlation he recommends. None when empty."""
    if len(a) != len(b):
        raise ValueError("paired samples differ in length")
    n = len(a)
    if n == 0:
        return None
    # 2x2 table with b as the first measurement: e = both, f = b only, g = a only, h = neither.
    e = sum(x and y for x, y in zip(a, b, strict=True))
    f = sum(y and not x for x, y in zip(a, b, strict=True))
    g = sum(x and not y for x, y in zip(a, b, strict=True))
    h = n - e - f - g
    w1 = wilson_interval(e + f, n, confidence)
    w2 = wilson_interval(e + g, n, confidence)
    assert w1 is not None and w2 is not None
    p1, p2 = (e + f) / n, (e + g) / n
    product = (e + f) * (g + h) * (e + g) * (f + h)
    if product == 0:
        phi = 0.0
    else:
        cross = e * h - f * g
        numerator = max(cross - n / 2, 0.0) if cross > 0 else float(cross)
        phi = numerator / math.sqrt(product)
    d = p1 - p2
    dl2 = (p1 - w1[0]) ** 2 - 2 * phi * (p1 - w1[0]) * (w2[1] - p2) + (w2[1] - p2) ** 2
    du2 = (w1[1] - p1) ** 2 - 2 * phi * (w1[1] - p1) * (p2 - w2[0]) + (p2 - w2[0]) ** 2
    low = d - math.sqrt(max(dl2, 0.0))
    high = d + math.sqrt(max(du2, 0.0))
    return (max(-1.0, low), min(1.0, high))
