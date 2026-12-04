"""Statistics for PocketVoice Next paired experiments (stdlib only)."""

from dataclasses import dataclass
import math
import random
from typing import Iterable


@dataclass(frozen=True)
class ClusterTotals:
    """Additive paired totals for one independent recording/session/speaker."""

    cluster_id: str
    baseline_numerator: int
    baseline_denominator: int
    candidate_numerator: int
    candidate_denominator: int


@dataclass(frozen=True)
class BootstrapResult:
    baseline_rate: float
    candidate_rate: float
    point_difference: float
    ci_low: float
    ci_high: float
    n_clusters: int
    resamples: int
    seed: int
    confidence: float

    @property
    def point_difference_pp(self) -> float:
        return 100 * self.point_difference

    @property
    def ci_low_pp(self) -> float:
        return 100 * self.ci_low

    @property
    def ci_high_pp(self) -> float:
        return 100 * self.ci_high


def _confidence(confidence: float) -> float:
    if (type(confidence) not in (int, float)
            or not 0 < confidence < 1):
        raise ValueError("confidence must be between 0 and 1")
    return float(confidence)


def _percentile(sorted_values: list[float], p: float) -> float:
    rank = p * (len(sorted_values) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    return sorted_values[low] + (rank - low) * (
        sorted_values[high] - sorted_values[low]
    )


def paired_cluster_bootstrap(
    clusters: Iterable[ClusterTotals],
    *,
    min_clusters: int = 2,
    resamples: int = 10_000,
    seed: int = 1729,
    confidence: float = 0.95,
) -> BootstrapResult:
    """Return candidate minus baseline for two pooled ratios and a percentile CI.

    Supply one row per independent cluster after aggregating its observations.
    Positive denominators in both arms are required for every cluster, so
    all resamples have defined ratios. Numerators may exceed denominators
    (e.g. insertions in MER). Cluster IDs are sorted before drawing; a single
    seeded stream samples both arms together, with replacement. min_clusters
    is a computational floor, not a substitute for a preregistered sample gate.
    """
    confidence = _confidence(confidence)
    if type(min_clusters) is not int or min_clusters < 2:
        raise ValueError("min_clusters must be an integer of at least 2")
    if type(resamples) is not int or resamples < 100:
        raise ValueError("resamples must be an integer of at least 100")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")

    rows = {}
    for row in clusters:
        if not isinstance(row, ClusterTotals):
            raise ValueError("expected ClusterTotals rows")
        key = row.cluster_id
        if not isinstance(key, str) or not key.strip():
            raise ValueError("cluster_id must be a nonempty string")
        if key in rows:
            raise ValueError("duplicate cluster_id; aggregate each cluster first")
        totals = (
            row.baseline_numerator, row.baseline_denominator,
            row.candidate_numerator, row.candidate_denominator,
        )
        if any(type(value) is not int or value < 0 for value in totals):
            raise ValueError("cluster totals must be nonnegative integers")
        if not totals[1] or not totals[3]:
            raise ValueError("a cluster denominator is zero in at least one arm")
        rows[key] = totals
    count = len(rows)
    if count < min_clusters:
        raise ValueError(f"need at least {min_clusters} independent clusters; got {count}")

    ordered = [rows[key] for key in sorted(rows)]
    bn, bd, cn, cd = (sum(col) for col in zip(*ordered))
    baseline, candidate = bn / bd, cn / cd
    point = (cn * bd - bn * cd) / (cd * bd)

    rng = random.Random(seed)
    pick = rng.randrange
    samples = []
    for _ in range(resamples):
        bn = bd = cn = cd = 0
        for _ in range(count):
            bnum, bden, cnum, cden = ordered[pick(count)]
            bn += bnum
            bd += bden
            cn += cnum
            cd += cden
        samples.append((cn * bd - bn * cd) / (cd * bd))
    samples.sort()
    tail = (1 - confidence) / 2
    return BootstrapResult(
        baseline, candidate, point,
        _percentile(samples, tail), _percentile(samples, 1 - tail),
        count, resamples, seed, confidence,
    )


def zero_event_poisson_upper_bound(
    events: int, exposure: float, *, confidence: float = 0.95,
) -> float:
    """Return the one-sided upper rate per exposure unit for zero events.

    Assumes Poisson counts at the supplied exposure. For exposure in hours,
    the result is events/hour. Nonzero event counts require a different method.
    """
    if type(events) is not int or events != 0:
        raise ValueError("this bound requires exactly zero observed events")
    return poisson_rate_upper_bound(events, exposure, confidence=confidence)


def poisson_rate_upper_bound(events: int, exposure: float, *, confidence: float = 0.95) -> float:
    """Invert the Poisson lower-tail probability for a one-sided rate bound."""
    confidence = _confidence(confidence)
    if type(events) is not int or events < 0:
        raise ValueError("events must be a nonnegative integer")
    if type(exposure) not in (int, float) or exposure <= 0:
        raise ValueError("exposure must be positive and finite")
    try:
        finite = math.isfinite(exposure)
        log_tail = math.log1p(-confidence)
        if events == 0:
            bound = -log_tail / exposure
        else:
            low, high = 0.0, float(events + 1)
            while _poisson_log_cdf(events, high) > log_tail:
                high *= 2
            for _ in range(55):
                midpoint = (low + high) / 2
                if _poisson_log_cdf(events, midpoint) > log_tail:
                    low = midpoint
                else:
                    high = midpoint
            bound = high / exposure
    except OverflowError as exc:
        raise ValueError("exposure must be representable as a finite float") from exc
    if not finite or not math.isfinite(bound):
        raise ValueError("exposure and calculated bound must be finite")
    return bound


def poisson_rate_lower_bound(events: int, exposure: float, *, confidence: float = 0.95) -> float:
    """Invert the Poisson upper tail for a one-sided rate bound."""
    confidence = _confidence(confidence)
    if type(events) is not int or events < 0:
        raise ValueError("events must be a nonnegative integer")
    if type(exposure) not in (int, float) or exposure <= 0:
        raise ValueError("exposure must be positive and finite")
    try:
        if not math.isfinite(exposure):
            raise ValueError("exposure must be positive and finite")
        if events == 0:
            return 0.0
        target = math.log(confidence)
        low, high = 0.0, float(events)
        while _poisson_log_cdf(events - 1, high) > target:
            high *= 2
        for _ in range(55):
            midpoint = (low + high) / 2
            if _poisson_log_cdf(events - 1, midpoint) > target:
                low = midpoint
            else:
                high = midpoint
        bound = low / exposure
    except OverflowError as exc:
        raise ValueError("exposure must be representable as a finite float") from exc
    if not math.isfinite(bound):
        raise ValueError("exposure and calculated bound must be finite")
    return bound


def _poisson_log_cdf(events: int, mean: float) -> float:
    # Scale the included probabilities by their largest term to avoid underflow.
    mode = min(events, int(mean))
    total = term = 1.0
    for count in range(mode, 0, -1):
        term *= count / mean
        total += term
    term = 1.0
    for count in range(mode + 1, events + 1):
        term *= mean / count
        total += term
    return mode * math.log(mean) - mean - math.lgamma(mode + 1) + math.log(total)


def bounded_cluster_ratio_interval(
    counts: Iterable[tuple[int, int, int]], *, tail_probability: float,
) -> tuple[float, float]:
    """Bound a pooled usable fraction from independent, fixed-size clusters.

    Rows are (usable, unresolved, total). Within-cluster dependence is allowed.
    Missing outcomes contribute zero to the lower and one to the upper bound.
    Each bound has the supplied one-sided error probability.
    """
    tail_probability = _confidence(tail_probability)
    rows = list(counts)
    if not rows or any(type(yes) is not int or type(unknown) is not int or type(total) is not int
                       or yes < 0 or unknown < 0 or total <= 0 or yes + unknown > total
                       for yes, unknown, total in rows):
        raise ValueError("Require bounded integer counts for each nonempty cluster")
    total = sum(size for _, _, size in rows)
    max_weight = max(size for _, _, size in rows) / total
    # A bounded cluster's moment-generating function is dominated by that of a
    # Bernoulli with the same mean. Convex scaling to the largest weight and
    # Jensen's inequality give the Chernoff exponent KL / max_weight.
    limit = -math.log(tail_probability) * max_weight
    usable = sum(yes for yes, _, _ in rows)
    possible = usable + sum(unknown for _, unknown, _ in rows)

    def lower_bound(successes):
        if successes == 0:
            return 0.0
        if successes == total:
            return math.exp(-limit)
        observed = successes / total
        low, high = 0.0, observed
        for _ in range(52):
            probability = (low + high) / 2
            divergence = (observed * math.log(observed / probability) + (1 - observed) *
                          (math.log1p(-observed) - math.log1p(-probability)))
            if divergence > limit:
                low = probability
            else:
                high = probability
        return low

    return lower_bound(usable), 1 - lower_bound(total - possible)
