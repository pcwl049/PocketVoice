import random
import unittest

from pv_next_capacity import Span, UnsafeCutError, plan_spans


SR = 16000


class CapacityTests(unittest.TestCase):
    def test_16k_8s_24s(self):
        self.assertEqual(
            plan_spans(24 * SR, pcm_cap_samples=24 * SR, context_pcm_cap_samples=8 * SR),
            (Span(0, 8 * SR), Span(8 * SR, 16 * SR), Span(16 * SR, 24 * SR)),
        )
        self.assertEqual(
            plan_spans(8 * SR, pcm_cap_samples=8 * SR, context_pcm_cap_samples=24 * SR,
                       safe_cuts=[4 * SR]),
            (Span(0, 8 * SR),),
        )

    def test_18s_plus_30s(self):
        self.assertEqual(
            plan_spans(48 * SR, pcm_cap_samples=24 * SR, context_pcm_cap_samples=30 * SR,
                       safe_cuts=[18 * SR]),
            (Span(0, 18 * SR), Span(18 * SR, 42 * SR), Span(42 * SR, 48 * SR)),
        )
        self.assertEqual(
            plan_spans(48 * SR, pcm_cap_samples=32 * SR, context_pcm_cap_samples=30 * SR,
                       safe_cuts=[18 * SR], fallback="reject"),
            (Span(0, 18 * SR), Span(18 * SR, 48 * SR)),
        )

    def test_included_roll_and_padding_can_cross_cap_by_one(self):
        cap = 8 * SR
        self.assertEqual(
            plan_spans(cap + 1, pcm_cap_samples=24 * SR, context_pcm_cap_samples=cap,
                       pre_roll_samples=80, post_roll_samples=160, padding_samples=1),
            (Span(0, cap), Span(cap, cap + 1)),
        )

    def test_latest_safe_cut_and_atomic_reject(self):
        caps = dict(pcm_cap_samples=10, context_pcm_cap_samples=8)
        self.assertEqual(
            plan_spans(15, **caps, safe_cuts=[7, 5, 8, 7], fallback="reject"),
            (Span(0, 8), Span(8, 15)),
        )
        with self.assertRaisesRegex(UnsafeCutError, r"\(7, 15\]"):
            plan_spans(19, **caps, safe_cuts=[7], fallback="reject")

    def test_validation(self):
        caps = dict(pcm_cap_samples=10, context_pcm_cap_samples=8)
        self.assertEqual(plan_spans(0, **caps), ())
        for parent, opts in [
            (-1, {}), (False, {}), (1.0, {}),
            (1, dict(pcm_cap_samples=0)), (1, dict(context_pcm_cap_samples=True)),
            (1, dict(padding_samples=2)), (1, dict(post_roll_samples=-1)),
            (1, dict(fallback="truncate")), (1, dict(safe_cuts=[0])),
            (2, dict(safe_cuts=[2])), (2, dict(safe_cuts=[0.5])),
        ]:
            with self.subTest(parent=parent, opts=opts), self.assertRaises(ValueError):
                plan_spans(parent, **(caps | opts))

    def test_random_exact_coverage_boundary_choice_and_repeatability(self):
        rng = random.Random(706)
        for _ in range(500):
            parent = rng.randrange(160)
            pcm_cap = rng.randrange(1, 42)
            ctx_cap = rng.randrange(1, 42)
            cap = min(pcm_cap, ctx_cap)
            cuts = [i for i in range(1, parent) if rng.randrange(4) == 0]
            rng.shuffle(cuts)
            kwargs = dict(pcm_cap_samples=pcm_cap, context_pcm_cap_samples=ctx_cap)
            spans = plan_spans(parent, **kwargs, safe_cuts=cuts)
            self.assertEqual(spans, plan_spans(parent, **kwargs, safe_cuts=cuts[::-1]))
            samples = list(range(parent))
            self.assertEqual([x for span in spans for x in samples[span.start:span.end]], samples)
            pos = 0
            hard = False
            for span in spans:
                self.assertEqual(span.start, pos)
                self.assertGreater(span.end, pos)
                limit = min(pos + cap, parent)
                self.assertLessEqual(span.end, limit)
                reachable = [c for c in cuts if pos < c <= limit]
                if limit < parent:
                    hard |= not reachable
                    self.assertEqual(span.end, max(reachable, default=limit))
                else:
                    self.assertEqual(span.end, parent)
                pos = span.end
            self.assertEqual(pos, parent)
            if hard:
                with self.assertRaises(UnsafeCutError):
                    plan_spans(parent, **kwargs, safe_cuts=cuts, fallback="reject")
            else:
                self.assertEqual(
                    plan_spans(parent, **kwargs, safe_cuts=cuts, fallback="reject"), spans,
                )


if __name__ == "__main__":
    unittest.main()
