from hashlib import sha256
from io import StringIO
from itertools import count
from pathlib import Path
from queue import Empty, Queue
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pv_next_clock_probe as probe


class ClockProbeTests(unittest.TestCase):
    def test_batch_cadence_subtracts_work_and_keeps_request_numbers(self):
        stream = StringIO()
        wall = Mock(side_effect=[0, 0, 0, 0.25, 2, 2.5, 4])
        ticks = count(100)
        responses = Queue()
        for request in range(1, 7):
            responses.put(f"{request} 8 9 10 20 21")
        progress = Mock()
        with (patch.object(probe.time, "perf_counter", wall),
              patch.object(probe.time, "perf_counter_ns", side_effect=ticks),
              patch.object(probe.time, "sleep") as sleep):
            batches = probe.sample_batches(stream, responses, 3, 2, 2, progress)
        self.assertEqual([[row["request"] for row in batch] for batch in batches], [[1, 2], [3, 4], [5, 6]])
        self.assertEqual([call.args for call in sleep.call_args_list], [(1.75,), (1.5,)])
        self.assertEqual([call.args for call in progress.call_args_list], [(1, 3), (2, 3), (3, 3)])
        self.assertEqual(stream.getvalue(), "1\n2\n3\n4\n5\n6\n")

    def test_timeout_and_eof_are_distinct_invalid_captures(self):
        for response, message in ((Mock(side_effect=Empty), "timed out"), (Mock(return_value=""), "exited")):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                probe.sample_batches(StringIO(), SimpleNamespace(get=response), 3, 2, 1)

    def test_finished_replay_gets_a_new_closing_batch(self):
        stream = StringIO()
        responses = Queue()
        for request in range(1, 5):
            responses.put(f"{request} 8 9 10 20 21")
        finished = Event()

        def progress(index, _):
            if index == 1:
                finished.set()

        with (patch.object(probe.time, "perf_counter", return_value=0),
              patch.object(probe.time, "perf_counter_ns", side_effect=count(100))):
            batches = probe.sample_batches(stream, responses, 260, 2, 15, progress, finished)
        self.assertEqual([[row["request"] for row in batch] for batch in batches], [[1, 2], [3, 4]])
        self.assertEqual(stream.getvalue(), "1\n2\n3\n4\n")

    def test_interrupted_probe_uses_pinned_transport_and_attempts_cleanup(self):
        with TemporaryDirectory() as tmp:
            local = Path(tmp) / "probe"
            local.write_bytes(b"fixture")
            outputs = iter(["onyx", "aarch64", "boot", "", "", sha256(b"fixture").hexdigest(), "", "", ""])

            def adb(args, **kwargs):
                self.assertEqual(args[:3], ["adb", "-s", probe.SERIAL])
                return subprocess.CompletedProcess(args, 0, stdout=next(outputs))

            with (patch.object(probe.time, "get_clock_info",
                               return_value=SimpleNamespace(implementation="QueryPerformanceCounter()")),
                  patch.object(probe.subprocess, "run", side_effect=adb) as run,
                  patch.object(probe.subprocess, "Popen") as popen,
                  patch.object(probe, "sample_batches", side_effect=ValueError("probe disconnected"))):
                process = popen.return_value.__enter__.return_value
                process.poll.return_value = None
                with self.assertRaisesRegex(ValueError, "probe disconnected"):
                    probe.collect("adb", local, batch_count=3, samples_per_batch=2, interval_seconds=1)
                process.kill.assert_called_once()
                remote = run.call_args_list[-2].args[0][-1]
                self.assertTrue(remote.startswith("/data/local/tmp/pv-clock-"))
                self.assertEqual(run.call_args_list[-2].args[0][3:], ["shell", "rm", "-f", remote])
                self.assertEqual(run.call_args_list[-1].args[0][3:], ["shell", "test", "!", "-e", remote])


if __name__ == "__main__":
    unittest.main()
