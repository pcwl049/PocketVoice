from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pv_next_android_overload import METHOD
from pv_next_bounded import NANOSECONDS, observed_queues, overload_observation
from test_pv_next_android_queue import event, log
from test_pv_next_pc_queues import audio, header, text
from test_pv_next_queue_clock import probe


class BoundedQueueClockTests(unittest.TestCase):
    def put(self, name, raw):
        if not isinstance(raw, bytes):
            raw = json.dumps(raw).encode()
        (self.root / name).write_bytes(raw)
        return dict(path=name, sha256=sha256(raw).hexdigest())

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        base = NANOSECONDS
        self.pc = [
            header(base), audio(base + 800, "connection_opened"),
            audio(base + 900, "queued", 1, 160), audio(base + 1000, "expired", 1, 160),
            audio(base + 1100, "connection_closed"), text(base + 950, "planned", 1),
            text(base + 1050, "admitted", 1), text(base + 1150, "expired", 1),
            dict(type="end", capture_ok=1),
        ]
        self.context = dict(run_id="test", configuration_sha256="0" * 64,
                            pc_instance="pc", android_instance="android", android_boot_id="boot", android_pid=42)
        device = [log("PV_QUEUE_BEGIN run_us=100 capacity=1"),
                  event(1, 1, "enqueued", 1, tick=base + 1000),
                  event(2, 1, "dequeued", 0, tick=base + 1300),
                  log("PV_QUEUE_END run_us=100 events=2 pending=0")]
        self.clock = dict(pc_clock="QueryPerformanceCounter()",
                          android_clock="libc++ steady_clock bracketed by CLOCK_MONOTONIC",
                          boot_id="boot", endpoint="10.144.0.2:5555", device="onyx",
                          temporary_probe_removed=True,
                          batches=[[probe(1, base, 100, 200), probe(2, base + 3000, 100, 200)]])
        self.settings = dict(queue_clock=dict(maximum_relative_skew_ppb=1,
                                             maximum_anchor_gap_ns=3000, maximum_event_width_ns=200))
        self.audit = dict(**self.context, android_run_us=100,
                          android_log=self.put("queue.log", ("\n".join(device) + "\n").encode()))
        self.record = dict(queue_clock_audit=self.audit)
        self.limits = dict(pc_audio_samples=200, pc_text_fragments=200, android_audio_jobs=300)
        self.final = dict.fromkeys(self.limits, 0)

    def verify(self, *, closed=2 * NANOSECONDS):
        self.audit["pc_log"] = self.put("timing.jsonl", b"".join(json.dumps(row).encode() + b"\n" for row in self.pc))
        self.audit["clock"] = self.put("clock.json", self.clock)
        return observed_queues(self.root, self.record, self.settings, self.context, 0, closed, self.limits, self.final)

    def test_recomputes_all_queues_without_cross_source_order_or_midpoints(self):
        report, trace = self.verify()
        self.assertEqual(report["peaks"], {"pc_audio_samples": 160, "pc_text_fragments": 1, "android_audio_jobs": 1})
        self.assertEqual(report["final_pending"], self.final)
        self.assertEqual(report["max_age_lower_ns"]["android_audio_jobs"], 198)
        self.assertEqual(report["max_age_upper_ns"]["android_audio_jobs"], 402)
        self.assertEqual(report["age_limit_ambiguous"]["android_audio_jobs"], 1)
        self.assertEqual(report["age_overruns"]["android_audio_jobs"], 0)
        self.assertEqual(trace["queue_clock_capture_sha256"], self.audit["clock"]["sha256"])
        for cap, expected in ((197, 1), (402, 0)):
            self.limits["android_audio_jobs"] = cap
            report, _ = self.verify()
            self.assertEqual(report["age_limit_ambiguous"]["android_audio_jobs"], 0)
            self.assertEqual(report["age_overruns"]["android_audio_jobs"], expected)

    def test_rejects_source_mismatch_and_intervals_crossing_observation_edge(self):
        with self.assertRaisesRegex(ValueError, "outside the observation window"):
            self.verify(closed=NANOSECONDS + 1450)
        self.clock["boot_id"] = "different-boot"
        with self.assertRaisesRegex(ValueError, "another boot"):
            self.verify()
        self.clock["boot_id"] = "boot"
        self.record["replay_audit"] = dict(log=dict(sha256="a" * 64))
        with self.assertRaisesRegex(ValueError, "differs from the workload audit"):
            self.verify()

    def test_rejects_unclosed_or_overwide_capture_and_handwritten_projection(self):
        self.pc[-1]["capture_ok"] = 0
        with self.assertRaisesRegex(ValueError, "close successfully"):
            self.verify()
        self.pc[-1]["capture_ok"] = 1
        self.settings["queue_clock"]["maximum_event_width_ns"] = 99
        with self.assertRaisesRegex(ValueError, "exceeds the frozen width"):
            self.verify()
        self.record["queue_events"] = {}
        with self.assertRaisesRegex(ValueError, "Use original queue and clock"):
            self.verify()

    def test_binds_android_burst_into_the_same_sustained_capture(self):
        base = NANOSECONDS
        self.settings.update(overload_capture=METHOD, overload_queue="android_audio_jobs", overload_capacity_units=1)
        with self.assertRaisesRegex(ValueError, "supply a negotiated Android burst"):
            self.verify()
        device = [
            log("PV_QUEUE_BEGIN run_us=100 capacity=1"),
            event(1, 1, "enqueued", 1, segment=10, tick=base + 1000),
            event(2, 2, "rejected", 1, segment=11, tick=base + 1100),
            event(3, 1, "dequeued", 0, segment=10, tick=base + 1300),
            event(4, 3, "enqueued", 1, segment=12, tick=base + 1600),
            event(5, 3, "dequeued", 0, segment=12, tick=base + 1700),
            log("PV_QUEUE_END run_us=100 events=5 pending=0"),
        ]
        self.audit["android_log"] = self.put("queue.log", "\n".join(device).encode())
        peer = [dict(kind="capacity", segment=0, samples=160000)]
        samples = dict(samples=8000, pcm_sha256="0" * 64)
        text_hash = dict(body_sha256="1" * 64)
        peer.extend([dict(kind="offered", segment=10, **samples), dict(kind="offered", segment=11, **samples),
                     dict(kind="accepted", segment=10), dict(kind="busy", segment=11),
                     dict(kind="text", segment=10, **text_hash), dict(kind="offered", segment=12, **samples),
                     dict(kind="accepted", segment=12), dict(kind="text", segment=12, **text_hash)])
        peer_receipt = self.put("peer.jsonl", b"".join(
            json.dumps(dict(row, clock_ns=i)).encode() + b"\n" for i, row in enumerate(peer)))
        self.record["overload_peer"] = dict(**peer_receipt, **self.context, android_run_us=100, connection=4)
        self.record["overload_peer"]["android_boot_id"] = "different-boot"
        with self.assertRaisesRegex(ValueError, "peer capture belongs to another run"):
            self.verify()
        self.record["overload_peer"]["android_boot_id"] = self.context["android_boot_id"]
        report, trace = self.verify()
        self.assertEqual(trace["overload_peer_log_sha256"], self.record["overload_peer"]["sha256"])
        self.assertEqual(trace["overload_android_connection"], 4)
        self.assertEqual(report["raw_overload_observation"]["busy_segments"], [11])
        assets = dict(device_id="onyx-fixture", pc_sha256="2" * 64, android_sha256="3" * 64)
        summary = dict(run_id=self.context["run_id"], configuration_sha256=self.context["configuration_sha256"],
                       **assets, queue="android_audio_jobs", capacity_units=1, offered_units=2, rejected_units=1,
                       deferred_units=0, recovered=True, pending_at_close=self.final)
        self.assertFalse(overload_observation(summary, dict(self.context, **assets), self.settings,
                                              self.limits, report))
        summary["rejected_units"] = 2
        with self.assertRaisesRegex(ValueError, "summary disagrees"):
            overload_observation(summary, dict(self.context, **assets), self.settings, self.limits, report)


if __name__ == "__main__":
    unittest.main()
