import unittest

from pv_next_android_overload import reconcile
from pv_next_android_queue import reconcile as android_queue
from test_pv_next_android_queue import event, log


class AndroidOverloadTests(unittest.TestCase):
    def setUp(self):
        pcm = "0" * 64
        text = "1" * 64
        rows = [
            dict(kind="capacity", segment=0, samples=160000),
            dict(kind="offered", segment=10, samples=8000, pcm_sha256=pcm),
            dict(kind="offered", segment=11, samples=8000, pcm_sha256=pcm),
            dict(kind="busy", segment=11),
            dict(kind="accepted", segment=10),
            dict(kind="text", segment=10, body_sha256=text),
            dict(kind="offered", segment=12, samples=8000, pcm_sha256=pcm),
            dict(kind="accepted", segment=12),
            dict(kind="text", segment=12, body_sha256=text),
        ]
        self.peer = [dict(row, clock_ns=clock) for clock, row in enumerate(rows)]
        self.android = [
            log("PV_QUEUE_BEGIN run_us=100 capacity=1"),
            event(1, 1, "enqueued", 1, segment=10),
            event(2, 2, "rejected", 1, segment=11),
            event(3, 1, "dequeued", 0, segment=10),
            event(4, 3, "enqueued", 1, segment=12),
            event(5, 3, "dequeued", 0, segment=12),
            log("PV_QUEUE_END run_us=100 events=5 pending=0"),
        ]

    def test_full_queue_and_same_connection_recovery(self):
        result = reconcile(self.peer, android_queue(self.android, 42, 100), 4)
        self.assertEqual(result["offered_units"], 2)
        self.assertEqual(result["busy_segments"], [11])
        self.assertEqual(result["android_pending_at_close"], 0)
        self.assertTrue(result["recovered"])

    def test_busy_does_not_prove_saturation_at_zero_depth(self):
        self.android[2] = event(2, 1, "dequeued", 0, segment=10)
        self.android[3] = event(3, 2, "rejected", 0, segment=11)
        with self.assertRaisesRegex(ValueError, "full native queue"):
            reconcile(self.peer, android_queue(self.android, 42, 100), 4)

    def test_recovery_across_connections_does_not_qualify(self):
        self.android[4:6] = [row.replace("connection=4", "connection=5") for row in self.android[4:6]]
        with self.assertRaisesRegex(ValueError, "events disagree"):
            reconcile(self.peer, android_queue(self.android, 42, 100), 4)

    def test_another_connection_can_reuse_segment_ids(self):
        extra = [event(6, 4, "enqueued", 1, segment=10), event(7, 4, "dequeued", 0, segment=10)]
        rows = self.android[:-1] + [row.replace("connection=4", "connection=5") for row in extra]
        rows.append(log("PV_QUEUE_END run_us=100 events=7 pending=0"))
        self.assertTrue(reconcile(self.peer, android_queue(rows, 42, 100), 4)["recovered"])

    def test_missing_response_or_queue_footer_does_not_qualify(self):
        with self.assertRaisesRegex(ValueError, "Incomplete burst"):
            reconcile(self.peer[:-1], android_queue(self.android, 42, 100), 4)
        with self.assertRaisesRegex(ValueError, "closing marker"):
            android_queue(self.android[:-1], 42, 100)

    def test_no_text_is_observed_recovery_failure(self):
        self.peer[-1].update(kind="no_text", body_sha256=None)
        result = reconcile(self.peer, android_queue(self.android, 42, 100), 4)
        self.assertEqual(result["recovery_terminal"], "no_text")
        self.assertFalse(result["recovered"])
