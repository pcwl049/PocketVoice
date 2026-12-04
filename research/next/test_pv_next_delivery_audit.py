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


class DeliveryAuditTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
