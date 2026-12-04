from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pv_next_bounded import NANOSECONDS, observed_workload


class BoundedReplayTests(unittest.TestCase):
    def put(self, name, data):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        (self.root / name).write_bytes(data)
        return dict(path=name, sha256=sha256(data).hexdigest())

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.context = dict(run_id="run", pc_instance="pc-start", configuration_sha256="a" * 64,
                            pc_sha256="b" * 64, android_sha256="c" * 64, model_archive_sha256="d" * 64)
        total = 960_000
        timeline = dict(rate=16000, total_samples=total, blocks=[
            dict(kind=kind, start_sample=i * 320_000, end_sample=(i + 1) * 320_000, pause_after_samples=0,
                 rttm_marked_spans=[[i * 320_000, (i + 1) * 320_000]])
            for i, kind in enumerate(("short", "medium", "long"))
        ])
        timeline_receipt = self.put("timeline.json", timeline)
        binding = dict(planned_samples=total, sample_rate=16000,
                       artifacts=dict(pc={"sha256": self.context["pc_sha256"]},
                                      candidate_apk={"sha256": self.context["android_sha256"]},
                                      model_archive={"sha256": self.context["model_archive_sha256"]}),
                       inputs=dict(wav={"sha256": "e" * 64}, timeline={"sha256": timeline_receipt["sha256"]}))
        self.settings = dict(mode="continuous", minimum_voice_duty_ppm=700_000, maximum_playback_drift_ppm=1000,
                             minimum_segment_mix_ppm=dict(short=300_000, medium=300_000, long=300_000),
                             replay_input=dict(binding=self.put("binding.json", binding), timeline=timeline_receipt,
                                               maximum_preroll_ns=NANOSECONDS, maximum_drain_ns=NANOSECONDS))
        self.rows = [
            dict(type="header", schema_version=3, input="realtime_wav", content_hashes=1, target_rate=16000,
                 qpc_frequency_hz=NANOSECONDS, audio_provenance=0),
            dict(type="replay_source", samples=total, wav_sha256="e" * 64),
            dict(type="replay_resource", phase="opening", qpc_before=50_000_000, qpc_after=60_000_000,
                 pc_working_set_bytes=50, pc_peak_working_set_bytes=60),
            dict(type="replay_progress", samples=0, qpc_ticks=100_000_000),
            dict(type="replay_progress", samples=480_000, qpc_ticks=30_100_000_000),
            dict(type="replay_progress", samples=total, qpc_ticks=60_100_000_000),
            dict(type="replay_resource", phase="closing", qpc_before=60_200_000_000, qpc_after=60_210_000_000,
                 pc_working_set_bytes=50, pc_peak_working_set_bytes=65),
            dict(type="end", capture_ok=1),
        ]
        self.record = dict(replay_audit={key: self.context[key] for key in
                                         ("run_id", "pc_instance", "configuration_sha256")})

    def verify(self, minimum=60, closed=61 * NANOSECONDS):
        self.record["replay_audit"]["log"] = self.put(
            "timing.jsonl", "".join(json.dumps(row) + "\n" for row in self.rows).encode())
        return observed_workload(self.root, self.record, self.settings, self.context, 0, closed, minimum)

    def test_derives_windows_inside_bounded_preroll_and_drain(self):
        workload, custody = self.verify()
        self.assertEqual(workload["played_samples"], 960_000)
        self.assertEqual(workload["playback_start_ns"], 100_000_000)
        self.assertEqual(workload["playback_end_ns"], 60_100_000_000)
        self.assertEqual(custody["replay_audit_sha256"], self.record["replay_audit"]["log"]["sha256"])

    def test_padding_and_hand_written_minutes_cannot_substitute_for_replay(self):
        with self.assertRaisesRegex(ValueError, "shorter than required"):
            self.verify(minimum=61)
        with self.assertRaisesRegex(ValueError, "outside its frozen observation"):
            self.verify(closed=62 * NANOSECONDS)
        self.record["workload"] = self.put("manual.jsonl", b"{}\n")
        with self.assertRaisesRegex(ValueError, "original PC timing audit"):
            self.verify()
        self.settings.pop("replay_input")
        with self.assertRaisesRegex(ValueError, "Freeze the actual real-time"):
            self.verify()

    def test_rejects_other_process_or_model_and_faked_end(self):
        self.record["replay_audit"]["pc_instance"] = "another-pc"
        with self.assertRaisesRegex(ValueError, "another PC process"):
            self.verify()
        self.record["replay_audit"]["pc_instance"] = self.context["pc_instance"]
        self.context["model_archive_sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "does not bind"):
            self.verify()
        self.context["model_archive_sha256"] = "d" * 64
        self.rows[-3]["samples"] -= 1
        with self.assertRaisesRegex(ValueError, "exact input end"):
            self.verify()

    def test_requires_memory_at_both_playback_endpoints(self):
        self.rows[-2]["qpc_before"] = 60_000_000_000
        with self.assertRaisesRegex(ValueError, "do not bracket"):
            self.verify()
        self.rows.pop(-2)
        with self.assertRaisesRegex(ValueError, "Missing PC memory"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
