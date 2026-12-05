from io import StringIO
from itertools import count
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pv_next_android_resources as resources
from pv_next_android_resource_verify import verify
from pv_next_android_resources import memory_sample, service_snapshot


def stat(pid, start):
    return f"{pid} (ordinary ) process) S " + " ".join(["0"] * 18 + [str(start)])


def memory(first, last):
    return (f"__PV_STAT__\n{first}\n__PV_STATUS__\nUid:\t10497\t10497\t10497\t10497\n"
            f"VmHWM:\t240 kB\n__PV_PSS__\nPss: 100 kB\n__PV_END__\n{last}")


def service(component, *, pid=17, foreground="true", notification=27000):
    return (f"  * ServiceRecord{{abc u0 {component} c:com.stt.mobile}}\n"
            "    packageName=com.stt.mobile\n"
            "    processName=com.stt.mobile\n"
            f"    app=ProcessRecord{{def {pid}:com.stt.mobile/u0a497}}\n"
            f"    isForeground={foreground} foregroundId={notification} types=0x00000001\n")


ACTIVE = "  User 0 active services:\n"


class AndroidResourceTests(unittest.TestCase):
    def test_same_process_counter_bracket_and_kib_conversion(self):
        before = stat(17, 504)
        sample = memory_sample(memory(before, before), 17, 504)
        self.assertEqual(sample["android_peak_rss_bytes"], 240 * 1024)
        self.assertEqual(sample["android_pss_bytes"], 100 * 1024)
        self.assertEqual(sample["uid"], 10497)

    def test_rejects_pid_reuse_and_wrong_units(self):
        before = stat(17, 504)
        with self.assertRaisesRegex(ValueError, "changed during memory read"):
            memory_sample(memory(before, stat(17, 505)), 17, 504)
        with self.assertRaisesRegex(ValueError, "changed during memory read"):
            memory_sample(memory(before, before), 17, 505)
        with self.assertRaisesRegex(ValueError, "resource field"):
            memory_sample(memory(before, before).replace("240 kB", "240 B"), 17, 504)

    def test_checks_exact_service_record_pid_and_foreground_state(self):
        component = "com.stt.mobile/.SttForegroundService"
        source = ACTIVE + service("com.stt.mobile/.OtherService", pid=19) + service(component)
        self.assertTrue(service_snapshot(source, 17, 10497)["android_foreground_service"])
        crlf = service_snapshot(source.replace("\n", "\r\n"), 17, 10497)
        self.assertTrue(crlf["android_foreground_service"])
        self.assertNotEqual(crlf["raw_sha256"], service_snapshot(source, 17)["raw_sha256"])
        with self.assertRaisesRegex(ValueError, "another process"):
            service_snapshot(source, 19)
        with self.assertRaisesRegex(ValueError, "another process"):
            service_snapshot(source, 17, 10498)
        for raw in (service(component, foreground="false"), service(component, notification=13)):
            with self.assertRaisesRegex(ValueError, "not foreground"):
                service_snapshot(ACTIVE + raw, 17)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            service_snapshot(source + service(component), 17)

    def test_does_not_take_foreground_fields_from_another_section(self):
        raw = ACTIVE + service("com.stt.mobile/.SttForegroundService")
        raw, foreground = raw.split("    isForeground", 1)
        raw += "  User 10 active services:\n    isForeground" + foreground
        with self.assertRaisesRegex(ValueError, "resource field"):
            service_snapshot(raw, 17)

    def capture(self, output, *, foreground_missing=False, fgs_each_sample=True, samples=2, **coordination):
        boot = "1b26adca-5cbd-43b9-87e5-33ea1f647a20"
        service_reads = count(1)
        process = stat(17, 504)

        def shell(*args):
            if args[0] == "cat":
                return boot
            if args[0] == "pidof":
                return "17"
            if args[0] == "dumpsys":
                state = "false" if next(service_reads) == 3 and foreground_missing else "true"
                return ACTIVE + service("com.stt.mobile/.SttForegroundService", foreground=state)
            if "__PV_STAT__" in args[0]:
                return memory(process, process)
            self.assertTrue(args[0].startswith("su -c "))
            return process + "\nUid:\t10497\t10497\t10497\t10497"

        with (patch.object(resources, "inspect_device", return_value={"status": "candidate_installed"}),
              patch.object(resources.time, "get_clock_info",
                           return_value=SimpleNamespace(implementation="QueryPerformanceCounter()")),
              patch.object(resources.time, "perf_counter", return_value=0),
              patch.object(resources.time, "perf_counter_ns", side_effect=count(1)),
              patch.object(resources.time, "sleep")):
            resources.collect(shell, 17, "a" * 64, samples, 15, not fgs_each_sample, output,
                              fgs_each_sample=fgs_each_sample, **coordination)
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def test_periodic_fgs_capture_has_closed_and_recomputable_pairs(self):
        rows = self.capture(StringIO())
        report = verify(rows)
        self.assertEqual(report["pid"], 17)
        self.assertEqual(report["foreground_opening_qpc_ns"], [1, 2])
        self.assertEqual(report["foreground_closing_qpc_ns"], [11, 12])
        self.assertEqual(report["samples"], [
            dict(sequence=1, memory_qpc_ns=[3, 4], foreground_qpc_ns=[5, 6],
                 android_peak_rss_bytes=245760, android_pss_bytes=102400),
            dict(sequence=2, memory_qpc_ns=[7, 8], foreground_qpc_ns=[9, 10],
                 android_peak_rss_bytes=245760, android_pss_bytes=102400),
        ])
        rows[2]["android_pss_bytes"] += 1024
        with self.assertRaisesRegex(ValueError, "differs from its raw process record"):
            verify(rows)

    def test_missing_periodic_fgs_does_not_close_the_capture(self):
        output = StringIO()
        with self.assertRaisesRegex(ValueError, "not foreground"):
            self.capture(output, foreground_missing=True)
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(rows[-1]["type"], "memory")
        with self.assertRaisesRegex(ValueError, "Missing closure"):
            verify(rows)
        legacy = self.capture(StringIO(), fgs_each_sample=False)
        self.assertEqual([row["phase"] for row in legacy if row["type"] == "fgs_snapshot"], ["opening", "closing"])
        with self.assertRaisesRegex(ValueError, "per-sample"):
            verify(legacy)

    def test_coordinated_replay_takes_a_fresh_sample_after_pc_finishes(self):
        output = StringIO()

        def ready():
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual([(row["type"], row.get("phase")) for row in rows], [
                ("header", None), ("fgs_snapshot", "opening"), ("memory", None), ("fgs_snapshot", "periodic"),
            ])

        def finished():
            self.assertEqual(len(output.getvalue().splitlines()), 4)
            return True

        rows = self.capture(output, samples=4, capture_ready=ready, playback_closed=finished)
        report = verify(rows)
        self.assertEqual(len(report["samples"]), 2)
        self.assertEqual(report["samples"][-1]["memory_qpc_ns"], [7, 8])
        self.assertEqual(report["foreground_closing_qpc_ns"], [11, 12])

    def test_replay_without_closure_keeps_the_android_capture_open(self):
        output = StringIO()
        with self.assertRaisesRegex(ValueError, "sample budget"):
            self.capture(output, capture_ready=lambda: None, playback_closed=lambda: False)
        last = json.loads(output.getvalue().splitlines()[-1])
        self.assertEqual((last["type"], last["phase"]), ("fgs_snapshot", "periodic"))

    def test_replay_boundary_waits_for_a_matching_successful_footer(self):
        digest = "e" * 64
        binding = {"planned_samples": 16000, "inputs": {"wav": {"sha256": digest}}}
        rows = [
            dict(type="header", input="realtime_wav", content_hashes=1),
            dict(type="replay_source", samples=16000, wav_sha256=digest),
            dict(type="replay_resource", phase="opening"),
            dict(type="replay_progress", samples=0),
            dict(type="replay_progress", samples=16000),
            dict(type="replay_resource", phase="closing"),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "timing.jsonl"
            self.assertFalse(resources.replay_closed(path, binding))
            body = "".join(json.dumps(row) + "\n" for row in rows)
            path.write_text(body + '{"type":"end","capture_ok":1}', encoding="utf-8")
            self.assertFalse(resources.replay_closed(path, binding))
            path.write_text(body + '{"type":"end","capture_ok":0}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "did not close successfully"):
                resources.replay_closed(path, binding)
            path.write_text(body + '{"type":"end","capture_ok":1}\n', encoding="utf-8")
            self.assertTrue(resources.replay_closed(path, binding))
            binding["planned_samples"] = 32000
            with self.assertRaisesRegex(ValueError, "does not match"):
                resources.replay_closed(path, binding)


if __name__ == "__main__":
    unittest.main()
