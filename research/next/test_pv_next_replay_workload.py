import unittest

from pv_next_replay_workload import verify


class ReplayWorkloadTests(unittest.TestCase):
    def setUp(self):
        self.binding = dict(planned_samples=640_000, sample_rate=16000,
                            inputs={"wav": {"sha256": "d" * 64}})
        self.timeline = dict(rate=16000, total_samples=640_000, blocks=[
            dict(kind="long", start_sample=0, end_sample=600_000, pause_after_samples=40_000,
                 rttm_marked_spans=[[0, 400_000], [460_000, 540_000]]),
        ])
        self.rows = [
            dict(type="header", schema_version=3, input="realtime_wav", content_hashes=1, target_rate=16000,
                 qpc_frequency_hz=10_000_000, audio_provenance=0),
            dict(type="replay_source", samples=640_000, wav_sha256="d" * 64),
            dict(type="replay_progress", samples=0, qpc_ticks=100),
            dict(type="replay_progress", samples=480_000, qpc_ticks=300_000_100),
            dict(type="replay_progress", samples=640_000, qpc_ticks=400_000_100),
            dict(type="end", capture_ok=1),
        ]

    def test_splits_frozen_speech_spans_at_observed_progress(self):
        report = verify(self.rows, self.binding, self.timeline, 10_000)
        self.assertEqual(report["annotated_speech_samples"], 480_000)
        self.assertEqual(report["maximum_observed_playback_drift_ppm"], 0)
        self.assertEqual([row["voiced_samples"] for row in report["windows"]], [420_000, 60_000])
        self.assertEqual([row["segment_samples"]["long"] for row in report["windows"]], [480_000, 120_000])
        self.assertEqual([row["played_samples"] for row in report["windows"]], [480_000, 160_000])

    def test_rejects_partial_wrong_file_or_missing_checkpoint(self):
        with self.assertRaisesRegex(ValueError, "did not close"):
            verify(self.rows[:-1] + [dict(type="end", capture_ok=0)], self.binding, self.timeline, 10_000)
        wrong_file = dict(self.rows[1], wav_sha256="e" * 64)
        with self.assertRaisesRegex(ValueError, "WAV differs"):
            verify(self.rows[:1] + [wrong_file] + self.rows[2:], self.binding, self.timeline, 10_000)
        with self.assertRaisesRegex(ValueError, "exact input end"):
            verify(self.rows[:-2] + self.rows[-1:], self.binding, self.timeline, 10_000)
        with self.assertRaisesRegex(ValueError, "Missing, unordered or too widely spaced"):
            verify(self.rows[:3] + self.rows[4:], self.binding, self.timeline, 10_000)
        self.rows[3]["qpc_ticks"] -= 3_000_100
        with self.assertRaisesRegex(ValueError, "exceeds the frozen"):
            verify(self.rows, self.binding, self.timeline, 10_000)


if __name__ == "__main__":
    unittest.main()
