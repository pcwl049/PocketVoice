import unittest

from ordinary_native_replay_plan import plan_windows
from ordinary_native_replay_report import summarize_requests, summarize_resources


class ReplayTests(unittest.TestCase):
    def test_padded_union_does_not_repeat_audio_and_reaches_cutoff(self):
        source = ["segment 100 129900", "segment 130400 6000", "segment 137900 120000",
                  "coverage 57600000 57599680"]
        windows = plan_windows(source, 250000)
        self.assertEqual(windows, [(0, 125000), (125000, 250000)])

    def test_terminal_counts_and_plan_deadline_are_checked(self):
        plan = ["16000", "0 16000"]
        observations = [
            "pid=123 planned_samples=16000 planned_requests=1",
            "# LIBNATIVE: runtime informational line",
            "backend=sensevoice_qnn origin_ns=10 init_ns=5",
            "request=0 begin=0 end=16000 deadline_ns=1000000010 start_ns=1000000015 "
            "finish_ns=1000000020 ok=1 nonempty=1 peak_rss_kib=64",
            "complete=1 failures=0 nonempty=1 elapsed_ns=1000000012",
        ]
        measured = summarize_requests(plan, observations)
        self.assertEqual((measured["terminal_requests"], measured["p95_start_lag_ns"]), (1, 5))
        partial = summarize_requests(plan, observations[:-1])
        self.assertIsNone(partial["elapsed_ns"])
        self.assertEqual(partial["observed_through_sample"], 16000)
        self.assertEqual(partial["observed_to_last_terminal_ns"], 1000000010)
        wrong_deadline = observations.copy()
        wrong_deadline[3] = wrong_deadline[3].replace("deadline_ns=1000000010", "deadline_ns=1000000000")
        with self.assertRaisesRegex(ValueError, "Invalid request pacing"):
            summarize_requests(plan, wrong_deadline)
        wrong_count = observations[:-1] + ["complete=1 failures=1 nonempty=1 elapsed_ns=1000000012"]
        with self.assertRaisesRegex(ValueError, "Terminal counts"):
            summarize_requests(plan, wrong_count)

    def test_resource_samples_must_belong_to_the_probe(self):
        samples = ["uptime=1 pid= rss_kib=unavailable pss_kib=unavailable battery_pct=29 "
                   "temp_deci_c=393 thermal=0 wakefulness=Awake",
                   "uptime=16 pid=123 rss_kib=200 pss_kib=100 battery_pct=28 temp_deci_c=394 "
                   "thermal=0 wakefulness=Dozing request=0"]
        measured = summarize_resources(samples, 123)
        self.assertEqual((measured["max_gap_s"], measured["peak_pss_kib"]), (15, 100))
        with self.assertRaisesRegex(ValueError, "Resource sample process mismatch"):
            summarize_resources(samples, 124)


if __name__ == "__main__":
    unittest.main()
