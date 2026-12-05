import unittest

from pv_next_clock_probe import clock_sample
from pv_next_queue_clock import anchors, reconcile


def probe(request, android, low, high, boot_delta=20):
    raw = f"{request} {android - 2} {android} {android + 2} {android + 2 + boot_delta} {android + 12}"
    return clock_sample(request, raw, android + low, android + high)


class QueueClockTests(unittest.TestCase):
    def setUp(self):
        self.pc = dict(clock="windows_qpc_ns", qpc_frequency_hz=10_000_000, queue_events=[
            dict(queue="pc_audio_samples", ns=1_400_000_000, qpc_ticks=14_000_000, id="1:2", event="admitted"),
            dict(queue="pc_audio_samples", ns=1_600_000_000, qpc_ticks=16_000_000, id="1:2", event="completed"),
        ])
        self.android = dict(clock="android_steady_monotonic_ns", pid=7, run_us=1_000_000,
                            queue_events=[dict(queue="android_audio_jobs", ns=1_500_000_000, id="7:1000000:2",
                                               event="admitted", sequence=1)])
        self.clock = dict(pc_clock="QueryPerformanceCounter()",
                          android_clock="libc++ steady_clock bracketed by CLOCK_MONOTONIC",
                          boot_id="fixture-boot",
                          batches=[[probe(1, 1_000_000_000, 100, 200), probe(2, 2_000_000_000, 110, 190)]])
        self.policy = dict(maximum_relative_skew_ppb=100, maximum_anchor_gap_ns=1_000_000_000,
                           maximum_event_width_ns=200)

    def report(self):
        return reconcile(self.pc, self.android, self.clock, self.policy)

    def test_keeps_interval_and_device_order_separate(self):
        report = self.report()
        row, = report["android_queue_events"]
        self.assertEqual((row["pc_qpc_lower_ns"], row["pc_qpc_upper_ns"]), (1_500_000_060, 1_500_000_240))
        self.assertEqual((row["ns"], row["sequence"]), (1_500_000_000, 1))
        self.assertEqual(report["pc_queue_events"], self.pc["queue_events"])
        self.assertTrue(report["within_width_limit"])
        self.policy["maximum_event_width_ns"] = 100
        self.assertFalse(self.report()["within_width_limit"])

    def test_rejects_extrapolation_from_either_source(self):
        self.android["queue_events"][0]["ns"] = 2_000_000_001
        with self.assertRaisesRegex(ValueError, "Android event lies outside"):
            self.report()
        self.android["queue_events"][0]["ns"] = 1_500_000_000
        self.pc["queue_events"][0]["ns"] = 42
        with self.assertRaisesRegex(ValueError, "PC queue event lies outside"):
            self.report()

    def test_rejects_unsupported_gap_skew_and_suspend(self):
        self.policy["maximum_anchor_gap_ns"] -= 1
        with self.assertRaisesRegex(ValueError, "leave a gap"):
            self.report()
        self.policy["maximum_anchor_gap_ns"] += 1
        self.clock["batches"][0][1] = probe(2, 2_000_000_000, 1110, 1190)
        with self.assertRaisesRegex(ValueError, "disagree"):
            self.report()
        self.clock["batches"][0][1] = probe(2, 2_000_000_000, 110, 190, boot_delta=40)
        with self.assertRaisesRegex(ValueError, "disagree"):
            self.report()

    def test_recomputes_each_bracket(self):
        self.clock["batches"][0][0]["pc_minus_android_lower_ns"] += 1
        with self.assertRaisesRegex(ValueError, "disagree with the raw bracket"):
            self.report()

    def test_requires_original_pc_ticks_and_android_run_key(self):
        self.pc["queue_events"][0]["qpc_ticks"] += 1
        with self.assertRaisesRegex(ValueError, "PC queue event"):
            self.report()
        self.pc["queue_events"][0]["qpc_ticks"] -= 1
        self.android["queue_events"][0]["id"] = "7:1000001:2"
        with self.assertRaisesRegex(ValueError, "declared run or order"):
            self.report()

    def test_subnanosecond_skew_does_not_round_up_at_each_anchor(self):
        self.clock["batches"] = [[probe(1, 1000, 0, 1), probe(2, 1001, 2, 3), probe(3, 1002, 4, 5)]]
        with self.assertRaisesRegex(ValueError, "disagree"):
            anchors(self.clock, skew=1, max_gap=10)


if __name__ == "__main__":
    unittest.main()
