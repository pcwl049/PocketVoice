from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pv_next_bounded_resources import observe
import test_pv_next_android_resources as android_fixture


class BoundedResourceTests(unittest.TestCase):
    def put(self, name, rows):
        raw = b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        (self.root / name).write_bytes(raw)
        return dict(path=name, sha256=sha256(raw).hexdigest())

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.android = android_fixture.AndroidResourceTests().capture(StringIO())
        for row, (before, after) in zip(self.android[1:-1], [(1, 2), (3, 4), (5, 6),
                                                               (94, 95), (96, 97), (98, 99)], strict=True):
            row.update(pc_before_ns=before, pc_after_ns=after)
        self.android[-1]["observed_ns"] = 100
        self.pc = [dict(type="header", clock="windows_qpc_ns", pid=91, creation_filetime=123,
                        file_sha256_at_attach="b" * 64),
                   dict(type="sample", pc_before_ns=3, pc_after_ns=4, pc_working_set_bytes=100,
                        pc_peak_working_set_bytes=200),
                   dict(type="sample", pc_before_ns=80, pc_after_ns=81, pc_working_set_bytes=200,
                        pc_peak_working_set_bytes=300),
                   dict(type="process_exit", observed_ns=101, samples=2)]
        self.identity = dict(run_id="fixture-run", configuration_sha256="c" * 64,
                             pc_instance="fixture-pc", android_instance="fixture-android")
        self.context = dict(self.identity, pc_sha256="b" * 64, pc_pid=91, pc_creation_filetime=123,
                            android_sha256="a" * 64, android_pid=17, android_uid=10497, android_process_start_ticks=504,
                            android_boot_id=self.android[0]["boot_id"])
        self.settings = dict(maximum_sample_gap_ns=100)
        self.workload = dict(playback_start_ns=10, playback_end_ns=90, pc_replay_peak_working_set_bytes=400,
                             pc_replay_memory_qpc_ns=[(1, 2), (91, 92)])

    def report(self):
        audit = dict(self.identity, pc_log=self.put("pc.jsonl", self.pc),
                     android_log=self.put("android.jsonl", self.android))
        return observe(self.root, audit, self.settings, self.context, 0, 100, self.workload)

    def test_reuses_pc_replay_bookends_and_keeps_raw_capture_digests(self):
        peaks, summary, trace = self.report()
        self.assertEqual(peaks, dict(pc_peak_working_set_bytes=400, android_peak_rss_bytes=245760,
                                     android_pss_bytes=102400))
        self.assertEqual(summary["pc_memory_observations"], 4)
        self.assertEqual(summary["android_foreground_snapshots"], 4)
        self.assertEqual(summary["maximum_possible_gap_ns"]["Android memory"], 92)
        self.assertEqual(trace["pc_resource_capture_sha256"], sha256((self.root/"pc.jsonl").read_bytes()).hexdigest())
        self.workload["pc_replay_memory_qpc_ns"].pop()
        with self.assertRaisesRegex(ValueError, "Windows memory observations do not bracket"):
            self.report()

    def test_rejects_wrong_process_and_worst_case_sample_gap(self):
        self.context["pc_creation_filetime"] += 1
        with self.assertRaisesRegex(ValueError, "different executable, process or clock"):
            self.report()
        self.context["pc_creation_filetime"] -= 1
        self.context["android_process_start_ticks"] += 1
        with self.assertRaisesRegex(ValueError, "different APK, boot or process"):
            self.report()
        self.context["android_process_start_ticks"] -= 1
        self.settings["maximum_sample_gap_ns"] = 91
        with self.assertRaisesRegex(ValueError, "Android memory observations leave an unmeasured interval"):
            self.report()

    def test_incomplete_pc_observation_is_rejected(self):
        self.pc.pop()
        with self.assertRaisesRegex(ValueError, "did not close"):
            self.report()


if __name__ == "__main__":
    unittest.main()
