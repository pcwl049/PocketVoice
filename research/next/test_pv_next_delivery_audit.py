"""Synthetic delivery accounting; no live sockets or real text."""
import unittest

from pv_next_delivery_audit import reconcile


def fixtures(hashes):
    digest_a, digest_b, digest_folded = (character * 64 if hashes else "" for character in "abc")
    events = [dict(type="header", schema_version=3, content_hashes=int(hashes), qpc_frequency_hz=1000)]
    for identifier, digest in [(1, digest_a), (2, digest_b)]:
        events.extend([
            dict(type="fragment", event="planned", id=identifier, segment=7, paired_id=0,
                 qpc_ticks=100 + identifier, packet_sha256=digest),
            dict(type="fragment", event="admitted", id=identifier, segment=7, paired_id=0,
                 qpc_ticks=110 + identifier, packet_sha256=""),
        ])
    for send_id, sent in enumerate((False, True), 1):
        for kind, fields in (
            ("fragment", dict(event="eligible")),
            ("datagram", dict(send_id=send_id, sent=int(sent), bytes=48)),
            ("fragment", dict(event="completed" if sent else "retry_pending")),
        ):
            events.append(dict(type=kind, id=1, paired_id=2, segment=7, qpc_ticks=200 + len(events),
                               packet_sha256=digest_folded if kind == "datagram" or fields["event"] == "eligible"
                               else "", **fields))
    for offset, event in enumerate(("queued", "send_begin", "sent", "accepted", "reply_available", "text")):
        events.append(dict(type="audio_flow", connection=1, segment=7, qpc_ticks=offset + 10, event=event))
    events.append(dict(type="stable_text", segment=7, qpc_ticks=14, bytes=11, text_sha256=digest_a))
    events.append(dict(type="end", capture_ok=1))
    return events


def provenance_fixture():
    events = fixtures(True)
    events[0]["audio_provenance"] = 1
    for row in events:
        if row["type"] == "audio_flow":
            row["samples"] = 10
    plan = dict(type="audio_plan", generation=2, segment=7, qpc_ticks=9, samples=10, pcm_sha256="d" * 64,
                spans=[dict(kind="capture", chunk_offset=0, samples=8, capture_first=10, window_id=1),
                       dict(kind="silence", chunk_offset=8, samples=2)])
    events[1:1] = [
        dict(type="packet", admitted=1, generation=2, app_first=8, samples=16),
        dict(type="vad_window", generation=2, window_id=1, padded_first=10, speech_first=12,
             speech_end=16, padded_end=18),
        plan,
    ]
    return events, plan


class DeliveryAuditTests(unittest.TestCase):
    def test_capture_plan_matches_window_and_actual_pcm(self):
        events, _ = provenance_fixture()
        receipt = [dict(segment=7, samples=10, pcm_sha256="d" * 64)]
        report = reconcile(events, received_audio=receipt)
        self.assertTrue(report["complete_audio_span_coverage"])
        self.assertTrue(report["audio_receiver_matches"])
        self.assertEqual(report["captured_samples"], 8)
        self.assertEqual(report["inserted_silence_samples"], 2)
        receipt[0]["pcm_sha256"] = "e" * 64
        with self.assertRaisesRegex(ValueError, "differs from the planned PCM"):
            reconcile(events, received_audio=receipt)

    def test_capture_plan_rejects_wrong_coordinates_or_missing_spans(self):
        for key, value, problem in [
            ("capture_first", 7, "outside admitted capture"),
            ("capture_first", 11, "outside its VAD window"),
            ("window_id", 2, "outside its VAD window"),
        ]:
            with self.subTest(key=key, value=value):
                events, plan = provenance_fixture()
                plan["spans"][0][key] = value
                with self.assertRaisesRegex(ValueError, problem):
                    reconcile(events)
        events, plan = provenance_fixture()
        events[2]["generation"] += 1
        with self.assertRaisesRegex(ValueError, "outside its VAD window"):
            reconcile(events)
        events, plan = provenance_fixture()
        plan["spans"].pop()
        with self.assertRaisesRegex(ValueError, "do not cover"):
            reconcile(events)
        events, plan = provenance_fixture()
        first = plan["spans"][0]
        first["samples"] = 4
        plan["spans"].insert(1, dict(first, chunk_offset=4))
        with self.assertRaisesRegex(ValueError, "repeats or reorders"):
            reconcile(events)

    def test_retry_and_coalescing_preserve_two_admitted_fragments(self):
        events = fixtures(True)
        receipt = [{"sha256": "c" * 64, "bytes": 48}]
        report = reconcile(events, receipt)
        self.assertEqual(report["datagram_attempts"], 2)
        self.assertEqual(report["successful_datagrams"], 1)
        self.assertEqual(report["delivered_fragments"], 2)
        self.assertEqual(report["unresolved_fragments"], 0)
        self.assertEqual(report["max_audio_admission_to_write_ms"], 2)
        self.assertTrue(report["complete_pc_delivery"])
        with self.assertRaisesRegex(ValueError, "receipt differs"):
            reconcile(events, [{"sha256": "a" * 64, "bytes": 48}])
        with self.assertRaisesRegex(ValueError, "actual nonempty"):
            reconcile(events, [])

    def test_known_missing_send_and_mismatched_packet(self):
        events = fixtures(True)
        sliced = [row for row in events if row.get("sent") != 1]
        self.assertEqual(reconcile(sliced)["unresolved_fragments"], 2)
        self.assertFalse(reconcile(sliced)["complete_pc_delivery"])
        physical = next(row for row in events if row["type"] == "datagram")
        physical["packet_sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "eligible attempt"):
            reconcile(events)

    def test_closure_and_privacy_mode(self):
        events = fixtures(False)
        self.assertFalse(reconcile(events)["content_hashes"])
        planned = next(row for row in events if row.get("event") == "planned")
        planned["packet_sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "outside its opted-in"):
            reconcile(events)
        with self.assertRaisesRegex(ValueError, "closure"):
            reconcile(fixtures(False)[:-1])

    def test_realtime_replay_progress_cannot_claim_capture_provenance(self):
        events = fixtures(True)
        events[0].update(input="realtime_wav", audio_provenance=0)
        progress = [dict(type="replay_progress", samples=0, qpc_ticks=1),
                    dict(type="replay_progress", samples=89784, qpc_ticks=8)]
        events[1:1] = progress
        self.assertTrue(reconcile(events)["complete_pc_delivery"])
        with self.assertRaisesRegex(ValueError, "lacks measured progress"):
            reconcile(events[:2] + events[3:])
        progress[1]["samples"] = 0
        with self.assertRaisesRegex(ValueError, "Unordered replay progress"):
            reconcile(events)
        progress[1]["samples"] = 89784
        events[0]["audio_provenance"] = 1
        with self.assertRaisesRegex(ValueError, "Invalid replay progress"):
            reconcile(events)

    def test_replay_resource_pair_brackets_the_last_datagram(self):
        events = fixtures(True)
        events[0].update(input="realtime_wav", audio_provenance=0)
        opening = dict(type="replay_resource", phase="opening", qpc_before=1, qpc_after=2,
                       pc_working_set_bytes=100, pc_peak_working_set_bytes=150)
        closing = dict(opening, phase="closing", qpc_before=1000, qpc_after=1001, pc_peak_working_set_bytes=200)
        events[1:1] = [opening, dict(type="replay_progress", samples=0, qpc_ticks=3),
                       dict(type="replay_progress", samples=16, qpc_ticks=8)]
        events.insert(-1, closing)
        self.assertTrue(reconcile(events)["complete_pc_delivery"])
        closing.update(qpc_before=100, qpc_after=101)
        with self.assertRaisesRegex(ValueError, "do not bracket"):
            reconcile(events)


if __name__ == "__main__":
    unittest.main()
