"""Synthetic hardware clock and resampling controls; no microphone data."""
import json
from pathlib import Path
import tempfile
import unittest

from pv_next_capture_clock import map_sample, read_audit, summarize


def packet(index, **changes):
    row = dict(type="packet", stream=1, generation=2, converter_epoch=0,
               app_first=index * 160, samples=160, source_first=index * 441,
               normalized_first=index * 160, device_frame=1000 + index * 441,
               qpc_100ns=10_000_000 + index * 100_000, qpc_read_before=10_000_250 + index * 100_000,
               qpc_read_after=10_000_350 + index * 100_000, generation_at_read=2,
               source_rate=44100, source_frames=441, timestamp_valid=1, discontinuity=0, silent=0, admitted=1)
    row.update(changes)
    return row


class CaptureClockTests(unittest.TestCase):
    header = dict(type="header", schema_version=1, input="wasapi_input", qpc_frequency_hz=10_000_000,
                  target_rate=16000)
    trailer = dict(type="end", capture_ok=1)

    def test_fractional_capture_clock_uses_device_anchors(self):
        result = map_sample(self.header, [packet(i) for i in range(4)], 2, 200)
        self.assertEqual(result["source_frame"], [2205, 4])
        self.assertEqual(result["interpolated_qpc_100ns"], [10_125_000, 1])
        self.assertEqual([row["device_frame"] for row in result["anchors"]], [1441, 1882])

    def test_invalid_timestamps_dropped_frames_and_epoch_are_not_bridged(self):
        for changed in (dict(timestamp_valid=0), dict(generation_at_read=1), dict(device_frame=1442),
                        dict(converter_epoch=1), dict(qpc_100ns=20_000_000)):
            with self.subTest(changed=changed):
                with self.assertRaisesRegex(ValueError, "valid hardware anchors"):
                    map_sample(self.header, [packet(0), packet(1, **changed), packet(2)], 2, 80)
        with self.assertRaisesRegex(ValueError, "invalid capture packet"):
            map_sample(self.header, [packet(0), packet(1, timestamp_valid=0), packet(2)], 2, 200)
        with self.assertRaisesRegex(ValueError, "no adjacent"):
            map_sample(self.header, [packet(0), packet(1)], 2, 240)

    def test_resumed_window_coordinates_and_footer(self):
        rows = [packet(0), packet(1), packet(2, generation=3, generation_at_read=3, app_first=0),
                packet(3, generation=3, generation_at_read=3, app_first=160)]
        result = map_sample(self.header, rows, 3, 80)
        self.assertEqual(result["source_frame"], [2205, 2])
        self.assertEqual(result["interpolated_qpc_100ns"], [10_250_000, 1])
        with tempfile.TemporaryDirectory() as temp:
            audit = Path(temp) / "audit.jsonl"
            values = [self.header, *rows, dict(type="stage", event="text_committed", segment=4, qpc_ticks=10_200_000)]
            audit.write_text("".join(json.dumps(row) + "\n" for row in values), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "closed timing audit"):
                read_audit(audit)
            with audit.open("a", encoding="utf-8") as file:
                file.write(json.dumps(self.trailer) + "\n")
            report = summarize(*read_audit(audit))
            self.assertEqual(report["raw_packets"], 4)
            self.assertEqual(report["valid_anchor_edges"], 2)
            self.assertEqual(report["stage_counts"], {"text_committed": 1})
            self.assertEqual(report["input"], "wasapi_input")

    def test_delayed_output_does_not_use_anchors_before_a_packet_gap(self):
        rows = [packet(0), packet(1, samples=0),
                packet(2, app_first=160, normalized_first=160, samples=0),
                packet(3, app_first=160, normalized_first=160, device_frame=2400, samples=320),
                packet(4, app_first=480, normalized_first=480, device_frame=2841)]
        with self.assertRaisesRegex(ValueError, "no adjacent"):
            map_sample(self.header, rows, 2, 200)

    def test_rejected_packet_and_implausible_drift_cannot_bridge(self):
        rows = [packet(0), packet(1, admitted=0, app_first=0)]
        with self.assertRaisesRegex(ValueError, "no adjacent"):
            map_sample(self.header, rows, 2, 80)
        rows = [packet(0), packet(1, qpc_100ns=10_000_002)]
        with self.assertRaisesRegex(ValueError, "no adjacent"):
            map_sample(self.header, rows, 2, 80, max_drift_ppm=50_000)


if __name__ == "__main__":
    unittest.main()
