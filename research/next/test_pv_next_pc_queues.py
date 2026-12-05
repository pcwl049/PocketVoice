import unittest

from pv_next_pc_queues import reconcile


def record(kind, ticks, **fields):
    return dict(type=kind, qpc_ticks=ticks, **fields)


def audio(ticks, event, segment=0, samples=0):
    return record("audio_flow", ticks, event=event, connection=1, segment=segment, samples=samples)


def text(ticks, event, identifier, paired=0):
    return record("fragment", ticks, event=event, id=identifier, segment=9, paired_id=paired, packet_sha256="")


def datagram(ticks, send_id, sent):
    return record("datagram", ticks, id=1, segment=9, paired_id=2, packet_sha256="", send_id=send_id,
                  sent=sent, bytes=48)


def header(frequency=100, hashes=0):
    return dict(type="header", schema_version=3, qpc_frequency_hz=frequency, content_hashes=hashes)


class PcPendingQueueTests(unittest.TestCase):
    def test_request_outcomes_keep_timeout_distinct_from_disconnect_cleanup(self):
        rows = [header(), audio(10, "connection_opened")]
        ticks = 11
        outcomes = (
            ("accepted", "text"), ("accepted", "no_text"), ("device_busy",),
            ("accepted", "disconnected_inflight"), ("accepted", "timeout", "disconnected_inflight"),
        )
        for segment, events in enumerate(outcomes, start=1):
            rows.extend(audio(ticks + i, name, segment, 4800)
                        for i, name in enumerate(("queued", "send_begin", "sent")))
            ticks += 3
            rows.extend(audio(ticks + i, name, segment) for i, name in enumerate(events))
            ticks += len(events)
        rows.extend([audio(ticks, "connection_closed"), dict(type="end", capture_ok=1)])
        report = reconcile(rows)["request_lifecycle"]
        self.assertTrue(report["complete"])
        self.assertEqual(report["accepted"], 4)
        self.assertEqual(report["outcomes"], {
            "text": 1, "no_text": 1, "device_busy": 1, "disconnected_inflight": 1, "timeout": 1,
        })

    def test_zero_pending_does_not_hide_missing_or_wrong_connection_outcomes(self):
        rows = [header(), audio(10, "connection_opened"), audio(11, "queued", 1, 4800),
                audio(12, "send_begin", 1, 4800), audio(13, "sent", 1, 4800), audio(14, "accepted", 1),
                audio(15, "connection_closed"),
                dict(audio(16, "connection_opened"), connection=2),
                dict(audio(17, "text", 1), connection=2),
                dict(audio(18, "connection_closed"), connection=2), dict(type="end", capture_ok=1)]
        report = reconcile(rows)
        self.assertEqual(report["accounted_pending_at_close"]["pc_audio_samples"], 0)
        lifecycle = report["request_lifecycle"]
        self.assertFalse(lifecycle["complete"])
        self.assertEqual(lifecycle["missing"], [{"connection": 1, "segment": 1}])
        self.assertEqual(lifecycle["unexpected"], [{"connection": 2, "segment": 1, "event": "text"}])
        rows[6:10] = [audio(15, "text", 1), audio(16, "no_text", 1), audio(17, "connection_closed")]
        lifecycle = reconcile(rows)["request_lifecycle"]
        self.assertFalse(lifecycle["complete"])
        self.assertEqual(lifecycle["unexpected"], [{"connection": 1, "segment": 1, "event": "no_text"}])

    def test_staged_audio_stays_pending_and_pair_completes_only_on_success(self):
        rows = [
            header(10_000_000), audio(10, "connection_opened"),
            audio(11, "queued", 1, 16000), audio(12, "queued", 2, 8000),
            audio(13, "send_begin", 1, 16000), audio(13, "sent", 1, 16000),
            audio(14, "staged", 2, 8000), audio(15, "text", 1), audio(16, "disconnected_pending", 2, 8000),
            audio(17, "connection_closed"), text(12, "planned", 1), text(13, "admitted", 1),
            text(14, "planned", 2), text(15, "admitted", 2), text(18, "eligible", 1, 2),
            datagram(19, 1, 0), text(20, "retry_pending", 1, 2),
            text(21, "eligible", 1, 2), datagram(22, 2, 1), text(23, "completed", 1, 2),
            dict(type="end", capture_ok=1),
        ]
        report = reconcile(rows)
        pcm = [event for event in report["queue_events"] if event["queue"] == "pc_audio_samples"]
        fragments = [event for event in report["queue_events"] if event["queue"] == "pc_text_fragments"]
        self.assertEqual([(event["event"], event["id"]) for event in pcm], [
            ("admitted", "1:1"), ("admitted", "1:2"), ("completed", "1:1"), ("cancelled", "1:2"),
        ])
        self.assertEqual([event["ns"] for event in fragments], [1300, 1500, 2300, 2300])
        self.assertEqual([event["id"] for event in fragments if event["event"] == "completed"], ["1", "2"])
        self.assertEqual(report["peak_pending"], {"pc_audio_samples": 24000, "pc_text_fragments": 2})
        self.assertEqual(report["accounted_pending_at_close"], {"pc_audio_samples": 0, "pc_text_fragments": 0})

    def test_accounts_expiry_and_marks_text_still_pending_at_audit_close(self):
        rows = [
            header(), audio(10, "connection_opened"),
            audio(11, "queued", 1, 4800), audio(12, "expired", 1, 4800), audio(13, "connection_closed"),
            text(14, "planned", 1), text(15, "admitted", 1), text(16, "planned", 2),
            text(17, "queue_full", 2), dict(type="end", capture_ok=0),
        ]
        report = reconcile(rows)
        self.assertFalse(report["capture_ok"])
        self.assertEqual(report["pending_text_at_close"], [1])
        self.assertEqual(report["declined_text"][0]["id"], "2")
        with self.assertRaisesRegex(ValueError, "unaccounted pending"):
            reconcile(rows[:3] + rows[4:])

    def test_rejects_completion_without_successful_datagram(self):
        rows = [
            header(), text(10, "planned", 1),
            text(11, "admitted", 1), text(12, "eligible", 1), text(13, "completed", 1),
            dict(type="end", capture_ok=1),
        ]
        with self.assertRaisesRegex(ValueError, "disagrees with its datagram"):
            reconcile(rows)

    def test_failed_write_does_not_authorize_sent(self):
        rows = [header(), audio(10, "connection_opened"), audio(11, "queued", 1, 4800),
                audio(12, "send_begin", 1, 4800), audio(13, "write_failed", 1, 4800),
                audio(14, "disconnected_pending", 1, 4800), audio(15, "connection_closed"),
                dict(type="end", capture_ok=0)]
        self.assertEqual(reconcile(rows)["queue_events"][-1]["event"], "cancelled")
        rows[5] = audio(14, "sent", 1, 4800)
        with self.assertRaisesRegex(ValueError, "without a write start"):
            reconcile(rows)

    def test_hashed_single_fragment_must_match_its_plan_after_no_datagram_retry(self):
        rows = [header(hashes=1), dict(text(10, "planned", 1), packet_sha256="a" * 64),
                text(11, "admitted", 1), dict(text(12, "eligible", 1), packet_sha256="a" * 64),
                text(13, "retry_pending", 1), dict(text(14, "eligible", 1), packet_sha256="b" * 64),
                dict(type="end", capture_ok=0)]
        with self.assertRaisesRegex(ValueError, "differs from its plan"):
            reconcile(rows)
        self.assertEqual(reconcile(rows[:5] + rows[-1:])["pending_text_at_close"], [1])


if __name__ == "__main__":
    unittest.main()
