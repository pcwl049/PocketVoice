import unittest

from pv_next_android_startup import summarize


BOOT = "2d235b60-40e9-47da-b329-39e5a378b846"


def marker(phase, elapsed, *, pid=42, tid=43, run=1000):
    return (f"12-05 01:02:03.456 {pid} {tid} I PocketVoiceService: "
            f"PV_START run_boottime_ns={run} phase={phase} elapsed_ns={elapsed}")


class AndroidStartupTests(unittest.TestCase):
    def test_ready_requires_explicit_observation_and_runs_are_separate(self):
        report = summarize([
            marker("foreground_requested", 10),
            marker("foreground_promoted", 30),
            marker("native_start_requested", 130),
            marker("native_start_returned", 150),
            marker("ready", 210, pid=47),
            marker("ready", 205, run=2000),
        ], 42, BOOT)
        one, two = report["attempts"]
        self.assertEqual(report["capture_boot_id"], BOOT)
        self.assertIsNone(one["terminal_phase"])
        self.assertEqual(one["last_observed_phase"], "native_start_returned")
        self.assertEqual(one["intervals_ns"], {"foreground_promotion": 20, "native_start_call": 20})
        self.assertEqual(two["terminal_phase"], "ready")
        self.assertFalse(two["opening_observed"])

    def test_cancelled_run_can_log_worker_activity_later(self):
        run, = summarize([
            marker("foreground_requested", 10),
            marker("stop_requested", 30, tid=42),
            marker("prepare_entered", 20),
            marker("prepare_exception", 40),
        ], 42, BOOT)["attempts"]
        self.assertEqual(run["terminal_phase"], "stop_requested")
        self.assertEqual(run["terminal_elapsed_ns"], 30)
        self.assertEqual(run["last_observed_phase"], "prepare_exception")
        self.assertEqual([r["source_line"] for r in run["events"]], [1, 3, 2, 4])

    def test_legacy_no_marker_capture_preserves_absence(self):
        frame = "12-05 01:02:03.456 42 42 I PocketVoice: 本机识别引擎不可用"
        self.assertEqual(summarize([frame, marker("ready", 8, pid=47)], 42, BOOT)["attempts"], [])

    def test_rejects_invalid_pinned_markers(self):
        tests = [
            ([marker("ready", 1), marker("ready", 2)], "Repeated"),
            ([marker("ready", 1), marker("stop_requested", 2)], "Multiple"),
            ([marker("native_init_requested", 10), marker("native_init_complete", 9)], "regressed"),
            ([marker("ready", -1)], "Malformed"),
            ([marker("unexpected", 1)], "Unknown"),
        ]
        for lines, message in tests:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                summarize(lines, 42, BOOT)


if __name__ == "__main__":
    unittest.main()
