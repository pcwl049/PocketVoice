import math
import unittest

from pv_next_stats import (
    ClusterTotals,
    bounded_cluster_ratio_interval,
    paired_cluster_bootstrap,
    poisson_rate_upper_bound,
    zero_event_poisson_upper_bound,
)


class PairedClusterBootstrapTests(unittest.TestCase):
    def test_uses_pooled_ratios_and_reports_percentage_points(self):
        rows = [
            ClusterTotals("a", 1, 1, 0, 1),
            ClusterTotals("b", 0, 9, 2, 9),
        ]
        result = paired_cluster_bootstrap(rows)
        self.assertEqual(result.baseline_rate, 0.1)
        self.assertEqual(result.candidate_rate, 0.2)
        self.assertEqual(result.point_difference, 0.1)
        self.assertEqual(result.point_difference_pp, 10)
        self.assertEqual(result.ci_low, -1)
        self.assertAlmostEqual(result.ci_high, 2 / 9)
        self.assertEqual(result.ci_low_pp, -100)
        self.assertAlmostEqual(result.ci_high_pp, 200 / 9)
        self.assertEqual(result.n_clusters, 2)

    def test_pairing_removes_artificial_difference_and_is_deterministic(self):
        rows = [
            ClusterTotals("a", 1, 1, 1, 1),
            ClusterTotals("b", 0, 23, 0, 23),
            ClusterTotals("c", 17, 4, 17, 4),
        ]
        result = paired_cluster_bootstrap(rows, resamples=200)
        self.assertEqual((result.point_difference, result.ci_low, result.ci_high), (0, 0, 0))
        self.assertEqual(result, paired_cluster_bootstrap(reversed(rows), resamples=200))

    def test_different_denominators_are_supported(self):
        rows = [ClusterTotals("a", 1, 2, 2, 3), ClusterTotals("b", 4, 3, 3, 4)]
        result = paired_cluster_bootstrap(rows, resamples=200)
        self.assertAlmostEqual(result.point_difference, 5 / 7 - 1)

    def test_rejects_small_or_invalid_samples(self):
        row = ClusterTotals("a", 1, 1, 1, 1)
        other = ClusterTotals("b", 1, 1, 1, 1)
        with self.assertRaisesRegex(ValueError, "need at least"):
            paired_cluster_bootstrap([])
        with self.assertRaisesRegex(ValueError, "need at least"):
            paired_cluster_bootstrap([row, other], min_clusters=3)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            paired_cluster_bootstrap([row, row])
        with self.assertRaisesRegex(ValueError, "denominator"):
            paired_cluster_bootstrap([row, ClusterTotals("b", 0, 1, 0, 0)])
        with self.assertRaisesRegex(ValueError, "nonnegative integers"):
            paired_cluster_bootstrap([row, ClusterTotals("b", -1, 1, 0, 1)])
        with self.assertRaisesRegex(ValueError, "nonempty string"):
            paired_cluster_bootstrap([row, ClusterTotals(" ", 0, 1, 0, 1)])
        for bad in (
            {"min_clusters": 1}, {"seed": True}, {"resamples": 99},
            {"confidence": math.nan}, {"confidence": 1},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                paired_cluster_bootstrap([row, other], **bad)


class ZeroEventPoissonTests(unittest.TestCase):
    def test_rate_and_confidence(self):
        self.assertAlmostEqual(zero_event_poisson_upper_bound(0, 100), 0.02995732273554)
        self.assertAlmostEqual(
            zero_event_poisson_upper_bound(0, 10, confidence=0.99), math.log(100) / 10,
        )

    def test_invalid_inputs(self):
        for exposure in (0, -1, math.inf, math.nan, True, 1e-320):
            with self.subTest(exposure=exposure), self.assertRaises(ValueError):
                zero_event_poisson_upper_bound(0, exposure)
        for events in (1, -1, False, 0.0):
            with self.subTest(events=events), self.assertRaises(ValueError):
                zero_event_poisson_upper_bound(events, 1)
        for confidence in (0, 1, math.inf):
            with self.subTest(confidence=confidence), self.assertRaises(ValueError):
                zero_event_poisson_upper_bound(0, 1, confidence=confidence)

    def test_nonzero_exact_upper_bounds(self):
        bounds = (2.99573227355399, 4.74386451839058, 6.29579362187199, 7.75365652793273)
        for count, expected in enumerate(bounds):
            with self.subTest(count=count):
                self.assertAlmostEqual(poisson_rate_upper_bound(count, 1), expected)
                self.assertAlmostEqual(poisson_rate_upper_bound(count, 2), expected / 2)
        for invalid in (-1, 0.0, True):
            with self.subTest(events=invalid), self.assertRaises(ValueError):
                poisson_rate_upper_bound(invalid, 1)


class BoundedClusterRatioTests(unittest.TestCase):
    def test_all_success_is_nondegenerate_and_uses_largest_weight(self):
        alpha = 0.0125
        lower, upper = bounded_cluster_ratio_interval([(9, 0, 9), (1, 0, 1)], tail_probability=alpha)
        self.assertAlmostEqual(lower, alpha ** 0.9)
        self.assertEqual(upper, 1)
        for target, clusters in ((0.95, 86), (0.9, 42)):
            prior, _ = bounded_cluster_ratio_interval([(1, 0, 1)] * (clusters - 1), tail_probability=alpha)
            current, _ = bounded_cluster_ratio_interval([(1, 0, 1)] * clusters, tail_probability=alpha)
            self.assertLess(prior, target)
            self.assertGreaterEqual(current, target)

    def test_unknowns_widen_and_internal_endpoints_solve_kl(self):
        alpha = 0.025
        lower, upper = bounded_cluster_ratio_interval([(3, 0, 4)] * 20, tail_probability=alpha)
        for endpoint in (lower, upper):
            kl = 0.75 * math.log(0.75 / endpoint) + 0.25 * math.log(0.25 / (1 - endpoint))
            self.assertAlmostEqual(kl, -math.log(alpha) / 20)
        widened = bounded_cluster_ratio_interval([(2, 2, 4)] * 20, tail_probability=alpha)
        self.assertLess(widened[0], lower)
        self.assertEqual(widened[1], 1)
        self.assertEqual(bounded_cluster_ratio_interval([(0, 4, 4)], tail_probability=alpha), (0, 1))

    def test_rejects_invalid_cluster_counts(self):
        for rows in ([], [(1, 1, 1)], [(1, -1, 2)], [(True, 0, 2)], [(0, 0, 0)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                bounded_cluster_ratio_interval(rows, tail_probability=0.025)


if __name__ == "__main__":
    unittest.main()
