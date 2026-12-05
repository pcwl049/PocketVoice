import unittest

from pv_next_android_queue import reconcile


def log(message, pid=42):
    return f"12-05 01:02:03.456 {pid} 59 I STT_Native: {message}"


def event(sequence, job, kind, depth, *, segment=7, tick=None):
    tick = tick if tick is not None else 100000 + sequence
    return log(f"PV_QUEUE run_us=100 seq={sequence} job={job} connection=4 segment={segment} "
               f"final=1 event={kind} pending={depth} mono_ns={tick}")


class AndroidQueueTests(unittest.TestCase):
    def setUp(self):
        self.begin = log("PV_QUEUE_BEGIN run_us=100 capacity=1")
        self.end = log("PV_QUEUE_END run_us=100 events=5 pending=0")
        self.rows = [
            self.begin, event(1, 1, "enqueued", 1), event(2, 2, "rejected", 1),
            event(3, 1, "dequeued", 0), event(4, 3, "enqueued", 1),
            event(5, 3, "cancelled", 0), self.end,
        ]

    def test_sorts_interleaving_and_keeps_rejected_attempts_out(self):
        rows = [self.begin, *reversed(self.rows[1:-1]), log("PV_QUEUE malformed", pid=43), self.end]
        report = reconcile(rows, 42, 100)
        self.assertEqual(report["clock"], "android_steady_monotonic_ns")
        self.assertEqual(report["peak_pending"], 1)
        self.assertEqual([row["sequence"] for row in report["rejected_attempts"]], [2])
        self.assertEqual([(row["id"], row["event"]) for row in report["queue_events"]], [
            ("42:100:1", "admitted"), ("42:100:1", "completed"),
            ("42:100:3", "admitted"), ("42:100:3", "cancelled"),
        ])

    def test_rejects_missing_or_duplicated_native_records(self):
        for rows, message in (
            (self.rows[1:], "opening is missing"),
            (self.rows[:-1], "closing marker"),
            (self.rows[:2] + self.rows[3:], "closing marker"),
            (self.rows[:2] + self.rows[1:], "repeated Android queue sequence"),
            (self.rows[:3] + self.rows[4:-1] + [log("PV_QUEUE_END run_us=100 events=4 pending=0")],
             "Gap in Android queue sequence"),
            (self.rows + [self.rows[1]], "follows its closing marker"),
            (self.rows + [log("PV_QUEUE run_us=100 seq=broken")], "follows its closing marker"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                reconcile(rows, 42, 100)

    def test_rejects_invalid_clock_depth_and_attribution(self):
        for replacement, message in (
            (event(3, 1, "dequeued", 0, tick=100000), "clock regressed"),
            (event(3, 1, "dequeued", 1), "inconsistent pending depth"),
            (event(3, 1, "dequeued", 0, segment=8), "no matching admission"),
            (event(3, 4, "rejected", 0), "job sequence is inconsistent"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                reconcile(self.rows[:3] + [replacement] + self.rows[4:], 42, 100)

    def test_open_prefix_reports_observed_depth_without_claiming_final_state(self):
        report = reconcile(self.rows[:2], 42, 100, allow_open_prefix=True)
        self.assertFalse(report["closed"])
        self.assertEqual(report["observed_pending"], 1)
        self.assertNotIn("final_pending", report)
        empty = reconcile(self.rows[:-1], 42, 100, allow_open_prefix=True)
        self.assertEqual(empty["observed_pending"], 0)
        self.assertNotIn("final_pending", empty)
        with self.assertRaisesRegex(ValueError, "closing marker"):
            reconcile(self.rows[:-1] + [log("PV_QUEUE_END run_us=100 events=3 pending=0")],
                      42, 100, allow_open_prefix=True)
        with self.assertRaisesRegex(ValueError, "Gap"):
            reconcile(self.rows[:3] + self.rows[4:-1], 42, 100, allow_open_prefix=True)

    def test_inactive_job_can_leave_from_middle_and_cancellation_prevents_admission(self):
        begin = log("PV_QUEUE_BEGIN run_us=100 capacity=2")
        rows = [begin, event(1, 1, "enqueued", 1), event(2, 2, "enqueued", 2),
                event(3, 2, "inactive", 1), event(4, 3, "enqueued", 2),
                event(5, 1, "cancelled", 1), event(6, 3, "cancelled", 0),
                event(7, 4, "rejected", 0), log("PV_QUEUE_END run_us=100 events=7 pending=0")]
        self.assertEqual(reconcile(rows, 42, 100)["peak_pending"], 2)
        rows[7] = event(7, 4, "enqueued", 1)
        with self.assertRaisesRegex(ValueError, "changed after cancellation"):
            reconcile(rows, 42, 100)


if __name__ == "__main__":
    unittest.main()
